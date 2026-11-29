import { GRID_SIZE, valueToCss } from './colorMap'

/**
 * RuView occupancy grid — the 20x20 `SignalField` rendered exactly like
 * `ui/mobile/src/screens/ZonesScreen/FloorPlanSvg.tsx`: one cell per field
 * value, coloured with `valueToColor`, with the peak cell marked.
 */
export default function OccupancyGridMap({ field, showPeak = true }) {
  const size = field?.grid_size?.[0] || GRID_SIZE
  const values = field?.values || []
  const grid = size * (field?.grid_size?.[2] || size)

  const cells = []
  let peakIndex = -1
  let peakValue = -Infinity
  for (let i = 0; i < grid; i += 1) {
    const v = typeof values[i] === 'number' && Number.isFinite(values[i]) ? values[i] : 0
    cells.push(Math.max(0, Math.min(1, v)))
    if (v > peakValue) {
      peakValue = v
      peakIndex = i
    }
  }

  const cols = size
  const rows = field?.grid_size?.[2] || size
  const peakX = peakIndex >= 0 ? peakIndex % cols : -1
  const peakY = peakIndex >= 0 ? Math.floor(peakIndex / cols) : -1

  return (
    <div className="rv-grid-wrap">
      <div
        className="rv-grid"
        style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }}
        role="img"
        aria-label={`Occupancy grid ${cols}x${rows}, peak ${Math.round(peakValue * 100)} percent`}
      >
        {cells.slice(0, cols * rows).map((v, i) => {
          const x = i % cols
          const y = Math.floor(i / cols)
          const isPeak = showPeak && x === peakX && y === peakY && peakValue > 0.05
          return (
            <div
              key={i}
              className={`rv-cell${isPeak ? ' rv-cell-peak' : ''}`}
              style={{ background: valueToCss(v, v > 0 ? 0.35 + v * 0.65 : 0.06) }}
              title={`(${x}, ${y}) · ${Math.round(v * 100)}%`}
            />
          )
        })}
      </div>
      <div className="rv-grid-axis">
        <span>0</span>
        <span>{cols} × {rows} field</span>
      </div>
    </div>
  )
}
