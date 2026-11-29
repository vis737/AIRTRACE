import { useEffect, useRef } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

const GRID = 20
const HALF = GRID / 2

const BONE_PAIRS = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [2, 5], [5, 6], [6, 7],
  [2, 8], [8, 9], [9, 10],
  [0, 11], [11, 12], [12, 13],
  [0, 14], [14, 15], [15, 16],
]

const COLORS = {
  MOVING: 0x91e957,
  PRESENT: 0x7fc9ff,
  STILL: 0x8294a6,
}

function paintLabel(sprite, text) {
  const { canvas, texture } = sprite.userData
  const context = canvas.getContext('2d')
  context.clearRect(0, 0, canvas.width, canvas.height)
  context.fillStyle = 'rgba(8, 15, 24, .9)'
  context.beginPath()
  context.roundRect(6, 8, 244, 48, 12)
  context.fill()
  context.strokeStyle = 'rgba(145, 233, 87, .5)'
  context.lineWidth = 2
  context.stroke()
  context.fillStyle = '#eaf5ff'
  context.font = '600 24px system-ui, sans-serif'
  context.textAlign = 'center'
  context.fillText(String(text).slice(0, 22), 128, 41)
  texture.needsUpdate = true
}

function makeLabel(text) {
  const canvas = document.createElement('canvas')
  canvas.width = 256
  canvas.height = 64
  const texture = new THREE.CanvasTexture(canvas)
  const sprite = new THREE.Sprite(
    new THREE.SpriteMaterial({ map: texture, transparent: true, depthTest: false, depthWrite: false }),
  )
  sprite.scale.set(2.2, 0.55, 1)
  sprite.userData = { canvas, texture }
  paintLabel(sprite, text)
  return sprite
}

/**
 * 3D RuView map: a room with one articulated skeleton per detected person.
 *
 * The skeleton's posture and gait are illustrative — RuView measures Wi-Fi
 * perturbation, not pose. Its floor position, facing and whether it walks or
 * stands still follow the live movement track.
 */
export default function Skeleton3D({ people = [], field = [] }) {
  const hostRef = useRef(null)
  const renderRef = useRef(null)
  const peopleRef = useRef(people)
  const fieldRef = useRef(field)
  peopleRef.current = people
  fieldRef.current = field

  useEffect(() => {
    const host = hostRef.current
    if (!host) return undefined

    const width = host.clientWidth || 640
    const height = host.clientHeight || 460

    const scene = new THREE.Scene()
    scene.fog = new THREE.Fog('#060a10', 26, 54)

    const camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 200)
    camera.position.set(0, 12, 17)

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    renderer.setSize(width, height)
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.setClearColor(0x060a10, 0)
    host.appendChild(renderer.domElement)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.08
    controls.enablePan = false
    controls.minDistance = 8
    controls.maxDistance = 32
    controls.maxPolarAngle = Math.PI * 0.47
    controls.target.set(0, 1.1, 0)
    controls.update()

    scene.add(new THREE.HemisphereLight('#b8eaff', '#07121c', 2.2))
    const keyLight = new THREE.DirectionalLight('#d8f7ff', 2.4)
    keyLight.position.set(6, 14, 8)
    scene.add(keyLight)
    const accent = new THREE.PointLight('#55dbad', 18, 28, 2)
    accent.position.set(-6, 5, -6)
    scene.add(accent)

    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(GRID, GRID),
      new THREE.MeshStandardMaterial({ color: '#0b1722', roughness: 0.95, metalness: 0 }),
    )
    floor.rotation.x = -Math.PI / 2
    floor.position.y = -0.02
    scene.add(floor)

    const grid = new THREE.GridHelper(GRID, GRID, '#2b4a5e', '#16262f')
    scene.add(grid)

    const heatCanvas = document.createElement('canvas')
    heatCanvas.width = GRID
    heatCanvas.height = GRID
    const heatContext = heatCanvas.getContext('2d')
    const heatTexture = new THREE.CanvasTexture(heatCanvas)
    heatTexture.magFilter = THREE.LinearFilter
    heatTexture.minFilter = THREE.LinearFilter
    heatTexture.flipY = false
    const heatPlane = new THREE.Mesh(
      new THREE.PlaneGeometry(GRID, GRID),
      new THREE.MeshBasicMaterial({
        map: heatTexture,
        transparent: true,
        opacity: 0.5,
        depthWrite: false,
      }),
    )
    heatPlane.rotation.x = -Math.PI / 2
    heatPlane.position.y = 0.006
    scene.add(heatPlane)

    let lastField = null
    const drawHeat = (values) => {
      if (values === lastField) return
      lastField = values
      const image = heatContext.createImageData(GRID, GRID)
      for (let index = 0; index < GRID * GRID; index += 1) {
        const t = Math.max(0, Math.min(1, values?.[index] ?? 0))
        image.data[index * 4 + 0] = Math.round(8 + t * 70)
        image.data[index * 4 + 1] = Math.round(24 + t * 200)
        image.data[index * 4 + 2] = Math.round(30 + t * 140)
        image.data[index * 4 + 3] = Math.round(80 + t * 160)
      }
      heatContext.putImageData(image, 0, 0)
      heatTexture.needsUpdate = true
    }

    const skeletons = new Map()

    const createSkeleton = (id, label) => {
      const group = new THREE.Group()

      const lineGeometry = new THREE.BufferGeometry()
      lineGeometry.setAttribute(
        'position',
        new THREE.BufferAttribute(new Float32Array(BONE_PAIRS.length * 6), 3),
      )
      const lineMaterial = new THREE.LineBasicMaterial({
        color: COLORS.STILL,
        transparent: true,
        opacity: 0.95,
      })
      const lines = new THREE.LineSegments(lineGeometry, lineMaterial)
      group.add(lines)

      const pointGeometry = new THREE.BufferGeometry()
      pointGeometry.setAttribute('position', new THREE.BufferAttribute(new Float32Array(17 * 3), 3))
      const pointMaterial = new THREE.PointsMaterial({
        color: COLORS.STILL,
        size: 0.11,
        sizeAttenuation: true,
      })
      const points = new THREE.Points(pointGeometry, pointMaterial)
      group.add(points)

      const ring = new THREE.Mesh(
        new THREE.RingGeometry(0.5, 0.64, 36),
        new THREE.MeshBasicMaterial({
          color: COLORS.STILL,
          transparent: true,
          opacity: 0.32,
          side: THREE.DoubleSide,
          depthWrite: false,
        }),
      )
      ring.rotation.x = -Math.PI / 2
      ring.position.y = 0.02
      group.add(ring)

      const labelSprite = makeLabel(label)
      labelSprite.position.set(0, 2.2, 0)
      group.add(labelSprite)

      scene.add(group)
      const skeleton = {
        group,
        lines,
        lineMaterial,
        points,
        pointMaterial,
        ring,
        labelSprite,
        lastPresence: null,
        lastLabel: label,
      }
      skeletons.set(id, skeleton)
      return skeleton
    }

    const setPresence = (skeleton, presence) => {
      const color = COLORS[presence] || COLORS.STILL
      skeleton.lineMaterial.color.setHex(color)
      skeleton.pointMaterial.color.setHex(color)
      skeleton.ring.material.color.setHex(color)
      skeleton.lastPresence = presence
    }

    const joints = Array.from({ length: 17 }, () => new THREE.Vector3())

    const posePerson = (time, moving, phase) => {
      const swing = moving ? Math.sin(time * 6.2 + phase) * 0.55 : 0
      const swingOpposite = moving ? Math.sin(time * 6.2 + phase + Math.PI) * 0.55 : 0
      const bob = moving
        ? Math.abs(Math.sin(time * 6.2 + phase)) * 0.03
        : Math.sin(time * 1.4 + phase) * 0.008
      const sway = moving ? Math.sin(time * 6.2 + phase) * 0.035 : 0
      const hipY = 0.95 + bob

      joints[0].set(sway, hipY, 0)
      joints[1].set(sway, hipY + 0.3, 0)
      joints[2].set(sway, hipY + 0.5, 0)
      joints[3].set(sway, hipY + 0.62, 0)
      joints[4].set(sway, hipY + 0.78, 0)

      joints[5].set(-0.22 + sway, hipY + 0.48, 0)
      joints[6].set(-0.35 + sway * 0.9, hipY + 0.22, -0.26 * Math.sin(swingOpposite))
      joints[7].set(-0.4 + sway * 0.8, hipY - 0.03, -0.46 * Math.sin(swingOpposite))
      joints[8].set(0.22 + sway, hipY + 0.48, 0)
      joints[9].set(0.35 + sway * 0.9, hipY + 0.22, -0.26 * Math.sin(swing))
      joints[10].set(0.4 + sway * 0.8, hipY - 0.03, -0.46 * Math.sin(swing))

      joints[11].set(-0.12, hipY, 0)
      joints[12].set(-0.14, hipY - 0.45 * Math.cos(swing), 0.45 * Math.sin(swing))
      joints[13].set(-0.15, hipY - 0.89 * Math.cos(swing), 0.89 * Math.sin(swing))
      joints[14].set(0.12, hipY, 0)
      joints[15].set(0.14, hipY - 0.45 * Math.cos(swingOpposite), 0.45 * Math.sin(swingOpposite))
      joints[16].set(0.15, hipY - 0.89 * Math.cos(swingOpposite), 0.89 * Math.sin(swingOpposite))
    }

    const applyPose = (skeleton) => {
      const linePosition = skeleton.lines.geometry.attributes.position
      const lineArray = linePosition.array
      for (let index = 0; index < BONE_PAIRS.length; index += 1) {
        const [from, to] = BONE_PAIRS[index]
        lineArray[index * 6 + 0] = joints[from].x
        lineArray[index * 6 + 1] = joints[from].y
        lineArray[index * 6 + 2] = joints[from].z
        lineArray[index * 6 + 3] = joints[to].x
        lineArray[index * 6 + 4] = joints[to].y
        lineArray[index * 6 + 5] = joints[to].z
      }
      linePosition.needsUpdate = true
      skeleton.lines.geometry.computeBoundingSphere()

      const pointPosition = skeleton.points.geometry.attributes.position
      for (let index = 0; index < 17; index += 1) {
        pointPosition.array[index * 3 + 0] = joints[index].x
        pointPosition.array[index * 3 + 1] = joints[index].y
        pointPosition.array[index * 3 + 2] = joints[index].z
      }
      pointPosition.needsUpdate = true
      skeleton.points.geometry.computeBoundingSphere()
    }

    const target = new THREE.Vector3()
    const startTime = performance.now()
    let frame = 0

    const renderFrame = (time) => {
      drawHeat(fieldRef.current)

      const list = peopleRef.current || []
      const seen = new Set()

      list.forEach((person, index) => {
        const id = person.id || `person-${index}`
        seen.add(id)

        let skeleton = skeletons.get(id)
        if (!skeleton) skeleton = createSkeleton(id, person.label || `Person ${index + 1}`)

        const presence = COLORS[person.presence] ? person.presence : 'STILL'
        if (skeleton.lastPresence !== presence) setPresence(skeleton, presence)
        const label = person.label || `Person ${index + 1}`
        if (skeleton.lastLabel !== label) {
          paintLabel(skeleton.labelSprite, label)
          skeleton.lastLabel = label
        }

        target.set((person.x ?? 0) - 9.5, 0, (person.z ?? 0) - 9.5)
        skeleton.group.position.lerp(target, 0.12)

        const trail = person.trail || []
        if (trail.length >= 2) {
          const [fromX, fromZ] = trail[trail.length - 2]
          const [toX, toZ] = trail[trail.length - 1]
          if (Math.abs(toX - fromX) + Math.abs(toZ - fromZ) > 1e-4) {
            const heading = Math.atan2(toX - fromX, toZ - fromZ)
            skeleton.group.rotation.y = THREE.MathUtils.lerp(skeleton.group.rotation.y, heading, 0.08)
          }
        }

        posePerson(time, presence === 'MOVING', index * 1.9)
        applyPose(skeleton)
      })

      for (const [id, skeleton] of skeletons) {
        if (seen.has(id)) continue
        scene.remove(skeleton.group)
        skeleton.lines.geometry.dispose()
        skeleton.lineMaterial.dispose()
        skeleton.points.geometry.dispose()
        skeleton.pointMaterial.dispose()
        skeleton.ring.geometry.dispose()
        skeleton.ring.material.dispose()
        skeleton.labelSprite.material.map?.dispose()
        skeleton.labelSprite.material.dispose()
        skeletons.delete(id)
      }

      const skeletonCount = String(skeletons.size)
      if (host.dataset.skeletons !== skeletonCount) host.dataset.skeletons = skeletonCount
      if (host.dataset.people !== String(list.length)) host.dataset.people = String(list.length)
      host.dataset.frames = String((Number(host.dataset.frames) || 0) + 1)

      controls.update()
      renderer.render(scene, camera)
    }

    const tick = () => {
      renderFrame((performance.now() - startTime) / 1000)
      frame = requestAnimationFrame(tick)
    }
    renderRef.current = () => renderFrame((performance.now() - startTime) / 1000)
    tick()

    const resize = () => {
      const nextWidth = host.clientWidth || 640
      const nextHeight = host.clientHeight || 460
      camera.aspect = nextWidth / nextHeight
      camera.updateProjectionMatrix()
      renderer.setSize(nextWidth, nextHeight)
    }
    const observer = new ResizeObserver(resize)
    observer.observe(host)

    return () => {
      cancelAnimationFrame(frame)
      renderRef.current = null
      observer.disconnect()
      controls.dispose()
      for (const skeleton of skeletons.values()) {
        scene.remove(skeleton.group)
        skeleton.lines.geometry.dispose()
        skeleton.lineMaterial.dispose()
        skeleton.points.geometry.dispose()
        skeleton.pointMaterial.dispose()
        skeleton.ring.geometry.dispose()
        skeleton.ring.material.dispose()
        skeleton.labelSprite.material.map?.dispose()
        skeleton.labelSprite.material.dispose()
      }
      skeletons.clear()
      heatTexture.dispose()
      heatPlane.geometry.dispose()
      heatPlane.material.dispose()
      floor.geometry.dispose()
      floor.material.dispose()
      grid.geometry.dispose()
      grid.material.dispose()
      renderer.dispose()
      if (renderer.domElement.parentNode === host) host.removeChild(renderer.domElement)
    }
  }, [])

  // Repaint on every data update too: animation frames are suspended while the
  // tab is hidden, and the scene should already be current when it reappears.
  useEffect(() => {
    renderRef.current?.()
  }, [people, field])

  return (
    <div className="sk3d" ref={hostRef}>
      <span className="sk3d-hint">Drag to rotate · scroll to zoom</span>
    </div>
  )
}
