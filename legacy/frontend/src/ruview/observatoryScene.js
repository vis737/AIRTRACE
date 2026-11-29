import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js'
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js'
import { UnrealBloomPass } from 'three/examples/jsm/postprocessing/UnrealBloomPass.js'
import { OutputPass } from 'three/examples/jsm/postprocessing/OutputPass.js'

/**
 * AirTrace Observatory — a port of RuView's `ui/observatory` 3D scene.
 *
 * Everything here mirrors the upstream renderer geometry and palette:
 *   main.js                 -> floor, grid, router, WiFi wave shells, 20x20
 *                              signal-field point cloud, lights, camera
 *   presence-cartography.js -> 20x4x20 InstancedMesh voxel volume + room
 *                              wireframe + per-person point lights
 *
 * The difference is the data source: upstream's observatory consumes CSI
 * frames, this one consumes the live RSSI snapshot from
 * `GET /ruview/stream`. Nothing is synthesised — if the pipeline sees no
 * motion the scene shows an empty room, because that is the measurement.
 */

// ---- Palette (ui/observatory/js/main.js) ----
const C = {
  greenGlow: 0x00d878,
  greenBright: 0x3eff8a,
  greenDim: 0x0a6b3a,
  amber: 0xffb020,
  blueSignal: 0x2090ff,
  redAlert: 0xff3040,
  bgDeep: 0x080c14,
}

const FIELD_GRID = 20
const FIELD_STEP_X = 0.6
const FIELD_STEP_Z = 0.5
const VOXEL_GRID_X = 20
const VOXEL_GRID_Y = 4
const VOXEL_GRID_Z = 20
const VOXEL_SIZE = 0.22
const VOXEL_SPACING = VOXEL_SIZE * 1.1

/**
 * RuView's `_updateSignalField` colour ramp: green -> amber -> red.
 * (Deliberately different from the cartography ramp, exactly as upstream.)
 */
function fieldColor(v, out) {
  let r, g, b
  if (v < 0.3) {
    r = 0
    g = v * 1.5
    b = v * 0.3
  } else if (v < 0.6) {
    const t = (v - 0.3) / 0.3
    r = t * 0.3
    g = 0.45 + t * 0.4
    b = 0.09 - t * 0.05
  } else {
    const t = (v - 0.6) / 0.4
    r = 0.3 + t * 0.7
    g = 0.85 - t * 0.2
    b = 0.04
  }
  out.setRGB(r, g, b)
  return out
}

/** RuView's presence-cartography ramp: blue -> cyan -> amber. */
function voxelColor(v, out) {
  let r, g, b
  if (v < 0.3) {
    const t = v / 0.3
    r = 0.02
    g = 0.06 + t * 0.6
    b = 0.2 + t * 0.6
  } else if (v < 0.6) {
    const t = (v - 0.3) / 0.3
    r = t * 0.8
    g = 0.66 + t * 0.2
    b = 0.8 - t * 0.5
  } else {
    const t = (v - 0.6) / 0.4
    r = 0.8 + t * 0.2
    g = 0.86 - t * 0.5
    b = 0.3 - t * 0.3
  }
  out.setRGB(r, g, b)
  return out
}

/**
 * Occupancy estimate. RuView's HUD labels this "Estimating room occupancy
 * count from aggregate CSI variance"; with RSSI we use the motion-score
 * magnitude from the ported motion estimator. Zero motion means zero people
 * as far as the radio can tell — never a decorative minimum.
 */
export function estimatePersons(pipeline) {
  const score = pipeline?.motion?.score || 0
  const level = pipeline?.motion?.level
  if (!level || level === 'NONE' || score < 0.02) return 0
  return Math.max(1, Math.min(4, Math.round(score / 0.18)))
}

/** Cluster the strongest field cells so beacons sit on measured peaks. */
function presenceClusters(field, max) {
  if (!field || field.length < FIELD_GRID * FIELD_GRID) return []
  let peak = 0
  for (const v of field) if (v > peak) peak = v
  if (peak <= 0.05) return []
  const cells = []
  for (let iz = 0; iz < FIELD_GRID; iz++) {
    for (let ix = 0; ix < FIELD_GRID; ix++) {
      const v = field[iz * FIELD_GRID + ix]
      if (v >= peak * 0.82) cells.push({ ix, iz, v })
    }
  }
  cells.sort((a, b) => b.v - a.v)
  const picked = []
  for (const c of cells) {
    if (picked.some(p => Math.hypot(p.ix - c.ix, p.iz - c.iz) < 4)) continue
    picked.push(c)
    if (picked.length >= max) break
  }
  return picked.map(c => ({
    x: (c.ix - FIELD_GRID / 2) * FIELD_STEP_X,
    z: (c.iz - FIELD_GRID / 2) * FIELD_STEP_Z,
    v: c.v,
  }))
}

export default class ObservatoryScene {
  constructor(canvas, { onTick } = {}) {
    this.canvas = canvas
    this.onTick = onTick
    this.snapshot = null
    this._lastT = performance.now()
    this.elapsed = 0
    this.frames = 0
    this.fpsAt = 0
    this.fps = 60
    this._tmpColor = new THREE.Color()
    this._tmpMatrix = new THREE.Object3D()
    this._beaconsOn = 0
    this._peak = { x: 0, z: 0 }

    const renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: false,
      powerPreference: 'high-performance',
    })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    renderer.toneMapping = THREE.ACESFilmicToneMapping
    renderer.toneMappingExposure = 0.9
    this.renderer = renderer

    const scene = new THREE.Scene()
    scene.background = new THREE.Color(C.bgDeep)
    scene.fog = new THREE.FogExp2(C.bgDeep, 0.005)
    this.scene = scene

    this.camera = new THREE.PerspectiveCamera(44, 1, 0.1, 300)
    this.camera.position.set(11.5, 9.5, 15)
    this.camera.lookAt(0, 1.2, 0)

    this.controls = new OrbitControls(this.camera, canvas)
    this.controls.enableDamping = true
    this.controls.dampingFactor = 0.08
    this.controls.minDistance = 3
    this.controls.maxDistance = 45
    this.controls.maxPolarAngle = Math.PI * 0.88
    this.controls.target.set(0, 1.2, 0)
    this.controls.update()

    this._buildLights()
    this._buildFloor()
    this._buildRouter()
    this._buildWifiWaves()
    this._buildSignalField()
    this._buildCartography()
    this._buildPresence()

    const size = this._size()
    const composer = new EffectComposer(renderer)
    composer.addPass(new RenderPass(scene, this.camera))
    this.bloom = new UnrealBloomPass(
      new THREE.Vector2(size.w, size.h),
      0.34, // strength — upstream default is far hotter; this keeps the HUD legible
      0.5, // radius
      0.55, // threshold
    )
    composer.addPass(this.bloom)
    composer.addPass(new OutputPass())
    this.composer = composer
    this.resize()

    this._loop = this._loop.bind(this)
    this._raf = requestAnimationFrame(this._loop)
  }

  _size() {
    const rect = this.canvas.parentElement?.getBoundingClientRect()
    return {
      w: Math.max(1, Math.floor(rect?.width || 1)),
      h: Math.max(1, Math.floor(rect?.height || 1)),
    }
  }

  _buildLights() {
    this.scene.add(new THREE.AmbientLight(0xccccdd, 1.4))
    this.scene.add(new THREE.HemisphereLight(0x6688bb, 0x203040, 1.2))

    const key = new THREE.DirectionalLight(0xffeedd, 1.2)
    key.position.set(6, 10, 6)
    this.scene.add(key)

    const fill = new THREE.DirectionalLight(0x8899bb, 0.7)
    fill.position.set(-8, 6, -4)
    this.scene.add(fill)

    const rim = new THREE.DirectionalLight(0x6699cc, 0.5)
    rim.position.set(0, 4, -10)
    this.scene.add(rim)

    const overhead = new THREE.PointLight(0x8899aa, 1.0, 20, 1.0)
    overhead.position.set(0, 6, 0)
    this.scene.add(overhead)
  }

  _buildFloor() {
    const grid = new THREE.GridHelper(12, 24, 0x2a6f4a, 0x143a26)
    grid.position.y = 0.002
    this.scene.add(grid)

    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(12, 10),
      new THREE.MeshStandardMaterial({
        color: 0x0b1410,
        emissive: 0x010202,
        roughness: 0.92,
        metalness: 0.1,
      }),
    )
    floor.rotation.x = -Math.PI / 2
    this.scene.add(floor)
  }

  _buildRouter() {
    const group = new THREE.Group()
    const bodyMat = new THREE.MeshStandardMaterial({
      color: 0x505060,
      roughness: 0.2,
      metalness: 0.7,
      emissive: 0x101018,
      emissiveIntensity: 0.2,
    })
    const body = new THREE.Mesh(new THREE.BoxGeometry(0.34, 0.1, 0.22), bodyMat)
    body.position.y = 0.05
    group.add(body)

    const antMat = new THREE.MeshStandardMaterial({
      color: 0x606068,
      roughness: 0.3,
      metalness: 0.6,
      emissive: 0x101018,
      emissiveIntensity: 0.15,
    })
    for (const dx of [-0.12, 0.12]) {
      const ant = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.2, 6), antMat)
      ant.position.set(dx, 0.2, -0.06)
      group.add(ant)
    }

    this.routerLed = new THREE.Mesh(
      new THREE.SphereGeometry(0.025, 8, 8),
      new THREE.MeshBasicMaterial({ color: C.greenBright, transparent: true, opacity: 0.9 }),
    )
    this.routerLed.position.set(0, 0.12, 0.1)
    group.add(this.routerLed)

    this.routerLight = new THREE.PointLight(C.greenGlow, 0.4, 3)
    this.routerLight.position.set(0, 0.5, 0)
    group.add(this.routerLight)

    this.routerGroup = group
    this.scene.add(group)
  }

  _buildWifiWaves() {
    this.waves = []
    const geoCache = []
    for (let i = 0; i < 5; i++) {
      const radius = 0.8 + i * 1.0
      const geo = new THREE.SphereGeometry(radius, 18, 10, 0, Math.PI * 2, 0, Math.PI * 0.55)
      geoCache.push(geo)
      const mat = new THREE.MeshBasicMaterial({
        color: C.blueSignal,
        transparent: true,
        opacity: 0,
        side: THREE.DoubleSide,
        blending: THREE.AdditiveBlending,
        depthWrite: false,
        wireframe: true,
      })
      const shell = new THREE.Mesh(geo, mat)
      shell.position.copy(this.routerGroup.position)
      shell.position.y += 0.5
      this.scene.add(shell)
      this.waves.push({ mesh: shell, mat, phase: i * 0.7 })
    }
  }

  _buildSignalField() {
    const count = FIELD_GRID * FIELD_GRID
    const positions = new Float32Array(count * 3)
    this.fieldColors = new Float32Array(count * 3)
    for (let iz = 0; iz < FIELD_GRID; iz++) {
      for (let ix = 0; ix < FIELD_GRID; ix++) {
        const idx = iz * FIELD_GRID + ix
        positions[idx * 3] = (ix - FIELD_GRID / 2) * FIELD_STEP_X
        positions[idx * 3 + 1] = 0.02
        positions[idx * 3 + 2] = (iz - FIELD_GRID / 2) * FIELD_STEP_Z
      }
    }
    const geo = new THREE.BufferGeometry()
    geo.setAttribute('position', new THREE.BufferAttribute(positions, 3))
    geo.setAttribute('color', new THREE.BufferAttribute(this.fieldColors, 3))
    this.fieldMat = new THREE.PointsMaterial({
      size: 0.26,
      vertexColors: true,
      transparent: true,
      opacity: 0.95,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      sizeAttenuation: true,
    })
    this.fieldPoints = new THREE.Points(geo, this.fieldMat)
    this.scene.add(this.fieldPoints)
  }

  _buildCartography() {
    const total = VOXEL_GRID_X * VOXEL_GRID_Y * VOXEL_GRID_Z
    const geo = new THREE.BoxGeometry(VOXEL_SIZE, VOXEL_SIZE, VOXEL_SIZE)
    const mat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.42,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    })
    this.voxelMesh = new THREE.InstancedMesh(geo, mat, total)
    this.voxelMesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage)
    this.voxelMesh.count = total
    this.voxelHalfX = (VOXEL_GRID_X * VOXEL_SPACING) / 2
    this.voxelHalfZ = (VOXEL_GRID_Z * VOXEL_SPACING) / 2

    const white = new THREE.Color(0xffffff)
    for (let i = 0; i < total; i++) this.voxelMesh.setColorAt(i, white)

    const dummy = new THREE.Object3D()
    for (let y = 0; y < VOXEL_GRID_Y; y++) {
      for (let z = 0; z < VOXEL_GRID_Z; z++) {
        for (let x = 0; x < VOXEL_GRID_X; x++) {
          const idx = y * VOXEL_GRID_Z * VOXEL_GRID_X + z * VOXEL_GRID_X + x
          dummy.position.set(
            x * VOXEL_SPACING - this.voxelHalfX + VOXEL_SPACING / 2,
            y * VOXEL_SPACING,
            z * VOXEL_SPACING - this.voxelHalfZ + VOXEL_SPACING / 2,
          )
          dummy.scale.setScalar(0.01)
          dummy.updateMatrix()
          this.voxelMesh.setMatrixAt(idx, dummy.matrix)
        }
      }
    }
    this.voxelMesh.instanceMatrix.needsUpdate = true
    if (this.voxelMesh.instanceColor) this.voxelMesh.instanceColor.needsUpdate = true
    this.scene.add(this.voxelMesh)

    // Room wireframe (presence-cartography.js: 0x00d4ff @ 0.15)
    const roomH = VOXEL_GRID_Y * VOXEL_SPACING
    const boxGeo = new THREE.BoxGeometry(
      VOXEL_GRID_X * VOXEL_SPACING,
      roomH,
      VOXEL_GRID_Z * VOXEL_SPACING,
    )
    const edges = new THREE.EdgesGeometry(boxGeo)
    const wire = new THREE.LineSegments(
      edges,
      new THREE.LineBasicMaterial({ color: 0x00d4ff, transparent: true, opacity: 0.15 }),
    )
    wire.position.y = roomH / 2
    this.scene.add(wire)
    boxGeo.dispose()
  }

  _buildPresence() {
    this.beacons = []
    for (let i = 0; i < 4; i++) {
      const group = new THREE.Group()
      const tube = new THREE.Mesh(
        new THREE.CylinderGeometry(0.07, 0.11, 1.0, 12, 1, true),
        new THREE.MeshBasicMaterial({
          color: C.greenBright,
          transparent: true,
          opacity: 0.55,
          side: THREE.DoubleSide,
          blending: THREE.AdditiveBlending,
          depthWrite: false,
        }),
      )
      tube.position.y = 0.5
      group.add(tube)

      const light = new THREE.PointLight(C.greenGlow, 0, 3)
      light.position.set(0, 0.9, 0)
      group.add(light)

      group.visible = false
      this.scene.add(group)
      this.beacons.push({ group, tube, light })
    }
  }

  /** Push a fresh `/ruview/stream` snapshot into the scene. */
  update(snapshot) {
    this.snapshot = snapshot
  }

  _applySnapshot() {
    const snap = this.snapshot
    if (!snap) return

    // ---- Signal field ----
    const values = snap.signal_field?.values
    if (values && values.length >= FIELD_GRID * FIELD_GRID) {
      for (let i = 0; i < FIELD_GRID * FIELD_GRID; i++) {
        const v = values[i] || 0
        fieldColor(v, this._tmpColor)
        this.fieldColors[i * 3] = this._tmpColor.r
        this.fieldColors[i * 3 + 1] = this._tmpColor.g
        this.fieldColors[i * 3 + 2] = this._tmpColor.b
      }
      this.fieldPoints.geometry.attributes.color.needsUpdate = true

      let peakIdx = 0
      for (let i = 0; i < values.length; i++) if (values[i] > values[peakIdx]) peakIdx = i
      const px = (peakIdx % FIELD_GRID - FIELD_GRID / 2) * FIELD_STEP_X
      const pz = (Math.floor(peakIdx / FIELD_GRID) - FIELD_GRID / 2) * FIELD_STEP_Z
      this._peak = { x: px, z: pz }
      this.routerGroup.position.set(px, 0, pz)
      for (const w of this.waves) w.mesh.position.set(px, 0.5, pz)
    }

    // ---- Cartography volume ----
    const voxels = snap.cartography?.voxels
    if (voxels && voxels.length) {
      const dummy = this._tmpMatrix
      const seen = new Set()
      for (const vox of voxels) {
        const idx =
          vox.y * VOXEL_GRID_Z * VOXEL_GRID_X + vox.z * VOXEL_GRID_X + vox.x
        seen.add(idx)
        const s = vox.v > 0.05 ? 0.3 + vox.v * 0.7 : 0.01
        dummy.position.set(
          vox.x * VOXEL_SPACING - this.voxelHalfX + VOXEL_SPACING / 2,
          vox.y * VOXEL_SPACING,
          vox.z * VOXEL_SPACING - this.voxelHalfZ + VOXEL_SPACING / 2,
        )
        dummy.scale.setScalar(s)
        dummy.updateMatrix()
        this.voxelMesh.setMatrixAt(idx, dummy.matrix)
        voxelColor(vox.v, this._tmpColor)
        this.voxelMesh.setColorAt(idx, this._tmpColor)
      }
      // Clear voxels the backend no longer reports.
      dummy.scale.setScalar(0.01)
      dummy.updateMatrix()
      for (let y = 0; y < VOXEL_GRID_Y; y++) {
        for (let z = 0; z < VOXEL_GRID_Z; z++) {
          for (let x = 0; x < VOXEL_GRID_X; x++) {
            const idx = y * VOXEL_GRID_Z * VOXEL_GRID_X + z * VOXEL_GRID_X + x
            if (!seen.has(idx)) this.voxelMesh.setMatrixAt(idx, dummy.matrix)
          }
        }
      }
      this.voxelMesh.instanceMatrix.needsUpdate = true
      if (this.voxelMesh.instanceColor) this.voxelMesh.instanceColor.needsUpdate = true
    }

    // ---- Presence beacons ----
    const persons = estimatePersons(snap.pipeline)
    const clusters = persons > 0 ? presenceClusters(values, persons) : []
    this._beaconsOn = clusters.length
    for (let i = 0; i < this.beacons.length; i++) {
      const b = this.beacons[i]
      const c = clusters[i]
      if (!c) {
        b.group.visible = false
        b.light.intensity = 0
        continue
      }
      b.group.visible = true
      b.group.position.set(c.x, 0, c.z)
      b.tube.scale.setScalar(0.7 + c.v * 0.6)
    }
  }

  _loop() {
    this._raf = requestAnimationFrame(this._loop)
    const now = performance.now()
    const dt = Math.min((now - this._lastT) / 1000, 0.1)
    this._lastT = now
    this.elapsed += dt

    this._applySnapshot()

    // WiFi waves — main.js `_updateWifiWaves`
    for (const w of this.waves) {
      const t = (this.elapsed * 0.8 + w.phase) % 4.5
      const life = t / 4.5
      w.mat.opacity = Math.max(0, 0.13 * (1 - life))
      const scale = 1 + life * 0.6
      w.mesh.scale.set(scale, scale, scale)
      w.mesh.rotation.y = this.elapsed * 0.05
    }

    // Router LED + presence pulse
    if (this.routerLed) {
      this.routerLed.material.opacity = 0.5 + 0.5 * Math.sin(this.elapsed * 8)
      this.routerLight.intensity = 0.3 + 0.2 * Math.sin(this.elapsed * 3)
    }
    for (let i = 0; i < this.beacons.length; i++) {
      const b = this.beacons[i]
      if (!b.group.visible) continue
      b.light.intensity = 1.5 + Math.sin(this.elapsed * 3 + i * 1.5) * 0.5
      const pulse = 1 + Math.sin(this.elapsed * 2 + i) * 0.12
      b.tube.scale.set(pulse, 1, pulse)
    }

    this.controls.update()
    this.composer.render()

    this.frames++
    if (this.elapsed - this.fpsAt >= 1) {
      this.fps = Math.round(this.frames / (this.elapsed - this.fpsAt))
      this.frames = 0
      this.fpsAt = this.elapsed
      this.onTick?.({ fps: this.fps, persons: this._beaconsOn })
    }
  }

  resize() {
    const { w, h } = this._size()
    this.renderer.setSize(w, h, false)
    this.composer.setSize(w, h)
    this.bloom.setSize(w, h)
    this.camera.aspect = w / h
    this.camera.updateProjectionMatrix()
  }

  dispose() {
    cancelAnimationFrame(this._raf)
    this.controls.dispose()
    this.composer.dispose?.()
    this.scene.traverse(obj => {
      if (obj.geometry) obj.geometry.dispose()
      if (obj.material) {
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material]
        for (const m of mats) m.dispose()
      }
    })
    this.renderer.dispose()
  }
}
