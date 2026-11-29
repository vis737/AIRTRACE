import { useEffect, useRef, useMemo } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

const colourFor = (rssi) => new THREE.Color().setHSL(0.01 + Math.max(0, Math.min(1, (rssi + 90) / 55)) * 0.38, 0.72, 0.47)

function labelSprite(text) {
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d')
  canvas.width = 256
  canvas.height = 72
  context.fillStyle = 'rgba(8, 15, 24, .92)'
  context.roundRect(4, 4, 248, 64, 11)
  context.fill()
  context.fillStyle = '#e7f2fb'
  context.font = '600 24px system-ui, sans-serif'
  context.textAlign = 'center'
  context.fillText(text, 128, 44)
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(canvas), transparent: true, depthTest: false, depthWrite: false }))
  sprite.scale.set(2.4, .64, 1)
  return sprite
}

function deadzoneSprite(text) {
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d')
  canvas.width = 256
  canvas.height = 56
  context.fillStyle = 'rgba(180, 70, 60, .92)'
  context.roundRect(4, 4, 248, 48, 10)
  context.fill()
  context.fillStyle = '#fff4f2'
  context.font = '600 22px system-ui, sans-serif'
  context.textAlign = 'center'
  context.fillText(text, 128, 36)
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(canvas), transparent: true, depthTest: false, depthWrite: false }))
  sprite.scale.set(1.6, .36, 1)
  return sprite
}

const DEFAULT_BOUNDS = { min_x: 0, max_x: 12, min_y: 0, max_y: 8 }

export default function Coverage3DMap({ map }) {
  const hostRef = useRef(null)

  const sceneData = useMemo(() => {
    if (!map || !map.grid_points?.length) return null
    const bounds = map.bounds || DEFAULT_BOUNDS
    const points = map.grid_points
    const values = map.rssi_values || []
    const routers = map.router_locations || []
    return { bounds, points, values, routers }
  }, [map])

  useEffect(() => {
    const host = hostRef.current
    if (!host || !sceneData) return undefined

    const { bounds, points, values, routers } = sceneData
    const minX = bounds.min_x ?? 0
    const maxX = bounds.max_x ?? 12
    const minY = bounds.min_y ?? 0
    const maxY = bounds.max_y ?? 8
    const width = Math.max(1, (maxX - minX) + 1)
    const depth = Math.max(1, (maxY - minY) + 1)
    const centerX = (minX + maxX) / 2
    const centerY = (minY + maxY) / 2

    const scene = new THREE.Scene()
    scene.fog = new THREE.Fog('#09111b', 16, 32)

    const camera = new THREE.PerspectiveCamera(42, host.clientWidth / host.clientHeight, .1, 100)
    const baseH = Math.max(width, depth)
    camera.position.set(width * .72, baseH * 1.12, depth * 1.28)
    camera.lookAt(centerX, 0, centerY)

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.setClearColor(0x070b12, 0)
    host.appendChild(renderer.domElement)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.enablePan = false
    controls.target.set(centerX, 0, centerY)
    controls.minDistance = 6
    controls.maxDistance = 28
    controls.update()

    scene.add(new THREE.HemisphereLight('#b8eaff', '#07121c', 2.1))
    const keyLight = new THREE.DirectionalLight('#d8f7ff', 2.6)
    keyLight.position.set(5, 12, 8)
    scene.add(keyLight)
    const accentLight = new THREE.PointLight('#55dbad', 22, 18, 2)
    accentLight.position.set(-width * .35, 5, -depth * .3)
    scene.add(accentLight)

    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(width + 1.4, depth + 1.4),
      new THREE.MeshStandardMaterial({ color: '#101e2a', roughness: .93, metalness: 0 }),
    )
    floor.rotation.x = -Math.PI / 2
    floor.position.y = -.06
    scene.add(floor)

    const grid = new THREE.GridHelper(Math.max(width, depth) + 1, Math.max(width, depth) + 1, '#375266', '#203344')
    grid.position.y = .02
    scene.add(grid)

    // axis indicators
    const axisLen = 0.6
    const xAxis = new THREE.ArrowHelper(new THREE.Vector3(1, 0, 0), new THREE.Vector3(minX - 0.6, 0, minY - 0.6), axisLen, '#72dd91')
    const yAxis = new THREE.ArrowHelper(new THREE.Vector3(0, 0, 1), new THREE.Vector3(minX - 0.6, 0, minY - 0.6), axisLen, '#72dd91')
    scene.add(xAxis)
    scene.add(yAxis)

    // bars
    const geometry = new THREE.BoxGeometry(.74, 1, .74)
    const barMat = new THREE.MeshStandardMaterial({ roughness: .42, metalness: .12, transparent: true, opacity: .94 })
    points.forEach((p, index) => {
      const rssi = values[index] ?? -75
      const height = .24 + Math.max(.04, (rssi + 90) / 55) * 5.0
      const bar = new THREE.Mesh(geometry, barMat.clone())
      bar.scale.y = height
      bar.position.set(p[0] - centerX, height / 2, p[1] - centerY)
      bar.material.color = colourFor(rssi)
      scene.add(bar)
    })

    // dead zone bar caps
    if (values.length) {
      const deadGeo = new THREE.CylinderGeometry(.18, .18, 0.06, 12)
      const deadMat = new THREE.MeshStandardMaterial({ color: '#ec5f70', emissive: '#7a2a26', emissiveIntensity: .5, transparent: true, opacity: .88 })
      points.forEach((p, index) => {
        const rssi = values[index]
        if (rssi == null || rssi > -80) return
        const dz = new THREE.Mesh(deadGeo, deadMat.clone())
        dz.position.set(p[0] - centerX, 0.03, p[1] - centerY)
        scene.add(dz)
      })
    }

    // router markers
    routers.forEach((router, index) => {
      const marker = new THREE.Group()
      const stem = new THREE.Mesh(
        new THREE.CylinderGeometry(.07, .07, 1.2, 16),
        new THREE.MeshStandardMaterial({ color: '#eaf8ff', emissive: '#31576c', emissiveIntensity: .5 }),
      )
      stem.position.y = .6
      marker.add(stem)

      const beacon = new THREE.Mesh(
        new THREE.ConeGeometry(.3, .5, 4),
        new THREE.MeshStandardMaterial({
          color: index === 0 ? '#80e65b' : '#6ccde8',
          emissive: index === 0 ? '#3c8a35' : '#1c5874',
          emissiveIntensity: .8,
        }),
      )
      beacon.position.y = 1.46
      beacon.rotation.y = Math.PI / 4
      marker.add(beacon)

      const label = labelSprite(`${router.ssid || 'Router'} · CH ${router.channel || '–'}`)
      label.position.y = 2.05
      marker.add(label)

      marker.position.set((router.x ?? 0) - centerX, 0, (router.y ?? 0) - centerY)
      scene.add(marker)
    })

    const resize = () => {
      const { width: w, height: h } = host.getBoundingClientRect()
      if (w <= 0 || h <= 0) return
      renderer.setSize(w, h, false)
      camera.aspect = w / Math.max(h, 1)
      camera.updateProjectionMatrix()
    }
    const observer = new ResizeObserver(resize)
    observer.observe(host)
    resize()

    let frame
    const animate = () => {
      frame = requestAnimationFrame(animate)
      controls.update()
      renderer.render(scene, camera)
    }
    animate()

    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      controls.dispose()
      geometry.dispose()
      renderer.dispose()
      host.replaceChildren()
    }
  }, [sceneData])

  return (
    <div className="three-map" ref={hostRef} role="img" aria-label="Interactive three-dimensional Wi-Fi RSSI coverage map. Drag to rotate and scroll to zoom.">
      {!sceneData && (
        <div className="map-empty">
          <p>No coverage data to render.</p>
          <p className="muted">Ingest router data or import a CSV, then return here.</p>
        </div>
      )}
    </div>
  )
}
