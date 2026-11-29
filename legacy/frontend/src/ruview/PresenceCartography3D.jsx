import { useEffect, useRef, useState } from 'react'
import { valueToCss } from './colorMap'

/**
 * RuView "Presence Cartography" — the 20x4x20 voxel volume from
 * `ui/observatory/js/presence-cartography.js`, rendered with CSS 3D
 * transforms (additive glow, depth-sorted painter's algorithm).
 *
 * Each non-negligible voxel is one translucent cube; colour comes from the
 * same `valueToColor` ramp RuView uses, alpha from intensity.
 */
export default function PresenceCartography3D({ cartography }) {
  const [rotX, setRotX] = useState(-32)
  const [rotY, setRotY] = useState(38)
  const [autoRotate, setAutoRotate] = useState(true)
  const drag = useRef(null)

  const grid = cartography?.grid_size || [20, 4, 20]
  const voxelSize = cartography?.voxel_size || 0.22
  const voxels = cartography?.voxels || []

  useEffect(() => {
    if (!autoRotate) return undefined
    const id = setInterval(() => setRotY(r => r + 0.25), 40)
    return () => clearInterval(id)
  }, [autoRotate])

  const onDown = e => {
    setAutoRotate(false)
    drag.current = { x: e.clientX, y: e.clientY }
  }
  const onMove = e => {
    if (!drag.current) return
    const dx = e.clientX - drag.current.x
    const dy = e.clientY - drag.current.y
    setRotY(r => r + dx * 0.35)
    setRotX(r => Math.max(-85, Math.min(-2, r - dy * 0.35)))
    drag.current = { x: e.clientX, y: e.clientY }
  }
  const onUp = () => { drag.current = null }

  const cell = 16
  const halfX = (grid[0] * cell) / 2
  const halfZ = (grid[2] * cell) / 2

  // Painter's algorithm: sort back-to-front on the rotated axes.
  const sorted = [...voxels].sort((a, b) => (a.z - b.z) || (a.y - b.y) || (a.x - b.x))

  return (
    <div className="rv-carto">
      <div
        className="rv-carto-stage"
        onMouseDown={onDown}
        onMouseMove={onMove}
        onMouseUp={onUp}
        onMouseLeave={onUp}
        style={{ perspective: '1100px' }}
      >
        <div
          className="rv-carto-space"
          style={{
            transform: `rotateX(${rotX}deg) rotateY(${rotY}deg)`,
            transformStyle: 'preserve-3d',
            height: `${grid[2] * cell + 120}px`,
          }}
        >
          <div
            className="rv-carto-floor"
            style={{
              width: `${grid[0] * cell}px`,
              height: `${grid[2] * cell}px`,
              left: `calc(50% - ${halfX}px)`,
              top: `calc(50% - ${halfZ}px)`,
            }}
          />
          {sorted.map((v, i) => {
            const x = v.x * cell - halfX
            const z = v.z * cell - halfZ
            const y = v.y * cell
            return (
              <div
                key={i}
                className="rv-voxel"
                style={{
                  width: `${cell - 2}px`,
                  height: `${cell - 2}px`,
                  left: `calc(50% + ${x}px)`,
                  top: `calc(50% + ${z}px)`,
                  transform: `translateZ(${y}px)`,
                  background: valueToCss(v.v, 0.18 + v.v * 0.55),
                  boxShadow: `0 0 ${6 + v.v * 16}px ${valueToCss(v.v, 0.55)}`,
                }}
              />
            )
          })}
        </div>
      </div>
      <div className="rv-carto-meta">
        <span>{grid[0]} × {grid[1]} × {grid[2]} voxels · {voxelSize} m</span>
        <span>{voxels.length} lit · drag to rotate</span>
      </div>
    </div>
  )
}
