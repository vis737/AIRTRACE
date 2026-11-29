import { useMemo, useState } from 'react'
import './DeviceThermal3D.css'

export default function DeviceThermal3D({ data, pollMs = 3000 }) {
  const [rotX, setRotX] = useState(-25)
  const [rotY, setRotY] = useState(35)
  const [dragging, setDragging] = useState(false)
  const [lastX, setLastX] = useState(0)
  const [lastY, setLastY] = useState(0)

  const points = data?.points || []
  const gridW = data?.grid_width || 13
  const gridD = data?.grid_depth || 9
  const routerCounts = data?.router_device_counts || {}

  // auto-rotate when not dragging
  useMemo(() => {
    if (!dragging) {
      const id = setInterval(() => setRotY(r => r + 0.12), 30)
      return () => clearInterval(id)
    }
  }, [dragging])

  const handleMouseDown = (e) => {
    setDragging(true)
    setLastX(e.clientX)
    setLastY(e.clientY)
  }
  const handleMouseMove = (e) => {
    if (!dragging) return
    const dx = e.clientX - lastX
    const dy = e.clientY - lastY
    setRotY(r => r + dx * 0.3)
    setRotX(r => Math.max(-80, Math.min(80, r - dy * 0.3)))
    setLastX(e.clientX)
    setLastY(e.clientY)
  }
  const handleMouseUp = () => setDragging(false)

  const thermalColor = (intensity) => {
    const t = Math.min(1, Math.max(0, intensity))
    let r, g, b
    if (t < 0.25) { const p = t / 0.25; r = 0; g = Math.round(p * 200); b = 255 }
    else if (t < 0.5) { const p = (t - 0.25) / 0.25; r = 0; g = 220; b = Math.round((1 - p) * 200) }
    else if (t < 0.75) { const p = (t - 0.5) / 0.25; r = Math.round(p * 220); g = 220; b = 0 }
    else { const p = (t - 0.75) / 0.25; r = 255; g = Math.round((1 - p) * 200); b = 0 }
    return `rgb(${r},${g},${b})`
  }

  const maxIntensity = Math.max(0.01, ...points.map(p => p.thermal_intensity))

  return (
    <div className="thermal3d-wrap">
      <div className="thermal3d-toolbar">
        <span>Drag to rotate · scroll to zoom</span>
        <span>{data?.source === 'DEVICE_THERMAL' ? '◉ Live thermal · RuView movement heat' : '◌ ' + (data?.source || 'DEVICE_THERMAL')}</span>
      </div>

      {/* Stats bar */}
      <div className="thermal-stats">
        <div className="thermal-stat">
          <span className="thermal-stat-num">{points.length}</span>
          <span className="thermal-stat-label">Devices tracked</span>
        </div>
        <div className="thermal-stat">
          <span className="thermal-stat-num">{Object.keys(routerCounts).length}</span>
          <span className="thermal-stat-label">Routers</span>
        </div>
        {Object.entries(routerCounts).map(([ssid, count]) => (
          <div key={ssid} className="thermal-stat router-stat" title={`${ssid}: ${count} device(s) connected to this router`}>
            <span className="thermal-stat-num">{count}</span>
            <span className="thermal-stat-label">{ssid}</span>
          </div>
        ))}
        <div className="thermal-legend">
          <span>Cold (stationary)</span>
          <span className="legend-gradient" />
          <span>Hot (rapid motion)</span>
        </div>
      </div>

      {/* 3D scene */}
      <div
        className="thermal3dscene"
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        onMouseUp={handleMouseUp}
        onMouseLeave={handleMouseUp}
      >
        <div
          className="thermal3d-stage"
          style={{
            transform: `rotateX(${rotX}deg) rotateY(${rotY}deg)`,
            transformStyle: 'preserve-3d',
            position: 'relative',
            width: '100%',
            height: '420px',
          }}
        >
          {/* Ground plane */}
          <div
            className="thermal-ground"
            style={{
              position: 'absolute',
              left: '50%',
              top: '50%',
              width: `${gridW * 30}px`,
              height: `${gridD * 30}px`,
              marginLeft: -(gridW * 30 / 2),
              marginTop: -(gridD * 30 / 2),
              background: 'rgba(8,14,24,0.65)',
              border: '1px solid rgba(60,90,130,0.3)',
              borderRadius: 4,
              transform: 'translateZ(-30px)',
            }}
          >
            {/* Grid lines X */}
            {Array.from({ length: Math.ceil(gridW) + 1 }, (_, i) => (
              <div key={`vx${i}`} style={{
                position: 'absolute',
                left: i * 30,
                top: 0,
                width: '1px',
                height: '100%',
                background: 'rgba(80,120,170,0.1)',
              }} />
            ))}
            {/* Grid lines Y */}
            {Array.from({ length: Math.ceil(gridD) + 1 }, (_, i) => (
              <div key={`vy${i}`} style={{
                position: 'absolute',
                top: i * 30,
                left: 0,
                height: '1px',
                width: '100%',
                background: 'rgba(80,120,170,0.1)',
              }} />
            ))}
            {/* Center crosshair */}
            <div style={{
              position: 'absolute',
              left: '50%',
              top: '50%',
              width: 4,
              height: 4,
              marginLeft: -2,
              marginTop: -2,
              background: 'rgba(120,200,255,0.25)',
              borderRadius: '50%',
              boxShadow: '0 0 8px rgba(120,200,255,0.3)',
            }} />
            {/* Dimension labels */}
            <div style={{ position: 'absolute', left: 4, top: 2, font: '9px DM Mono, monospace', color: '#4a5a6a' }}>
              0,0
            </div>
            <div style={{ position: 'absolute', right: 4, bottom: 2, font: '9px DM Mono, monospace', color: '#4a5a6a' }}>
              {gridW}m × {gridD}m
            </div>
          </div>

          {/* Device thermal columns — positioned relative to ground center */}
          {points.map((p, i) => {
            const intensity = p.thermal_intensity
            const height = 8 + intensity * 60
            const color = thermalColor(intensity)
            const isHuman = p.is_human_detected
            // Position: x goes right from center, y goes down from center (in 3D, y is depth)
            const leftPx = p.x * 30
            const topPx = p.y * 30
            return (
              <div
                key={i}
                className={`thermal-column ${isHuman ? 'thermal-human-detected' : ''}`}
                style={{
                  position: 'absolute',
                  left: `calc(50% + ${leftPx}px)`,
                  top: `calc(50% + ${topPx}px)`,
                  transform: 'translate(-50%, -100%)',
                  pointerEvents: 'none',
                }}
              >
                {/* Column body */}
                <div
                  className="thermal-column-body"
                  style={{
                    width: 18,
                    height: `${height}px`,
                    background: `linear-gradient(180deg, ${color}aa, ${color}cc)`,
                    borderRadius: '3px 3px 2px 2px',
                    boxShadow: `0 0 ${4 + intensity * 12}px ${color}`,
                    position: 'relative',
                    border: `1px solid ${color}80`,
                    opacity: 0.8 + intensity * 0.2,
                  }}
                >
                  {/* Glow cap */}
                  <div style={{
                    position: 'absolute',
                    top: -5,
                    left: '50%',
                    width: 10,
                    height: 10,
                    marginLeft: -5,
                    background: color,
                    borderRadius: '50%',
                    boxShadow: `0 0 ${6 + intensity * 14}px ${color}`,
                  }} />
                  {/* Movement type label on column */}
                  <div style={{
                    position: 'absolute',
                    top: '50%',
                    left: '50%',
                    marginLeft: -14,
                    marginTop: -7,
                    font: '7px DM Mono, monospace',
                    color: '#fff',
                    textAlign: 'center',
                    textShadow: '0 0 4px #000',
                    whiteSpace: 'nowrap',
                    fontSize: intensity > 0.5 ? 'bold 8px' : '7px',
                  }}>
                    {p.human_movement_type || p.movement_type || 'STATIONARY'}
                    {isHuman && <span style={{ color: '#ff8844', marginLeft: 2 }}>●H</span>}
                  </div>
                  {/* Intensity % */}
                  <div style={{
                    position: 'absolute',
                    bottom: -16,
                    left: '50%',
                    marginLeft: -12,
                    font: '7px DM Mono, monospace',
                    color: '#8b9aa8',
                    whiteSpace: 'nowrap',
                  }}>
                    {Math.round(intensity * 100)}% heat
                  </div>
                  {/* Device name below */}
                  <div style={{
                    position: 'absolute',
                    bottom: -28,
                    left: '50%',
                    marginLeft: -28,
                    font: '8px DM Mono, monospace',
                    color: '#b0c4d8',
                    whiteSpace: 'nowrap',
                    textShadow: '0 0 3px #000',
                  }}>
                    {p.ssid || p.bssid}
                  </div>
                </div>
              </div>
            )
          })}

          {/* Z-axis suggestion line */}
          <div style={{
            position: 'absolute',
            left: `calc(50% + ${gridW * 30 / 2 + 16}px)`,
            top: '50%',
            height: `${gridD * 30}px`,
            width: '1px',
            background: 'linear-gradient(180deg, transparent, rgba(100,180,255,0.12), transparent)',
            transform: 'translateY(-50%)',
          }} />
        </div>
      </div>

      {/* Legend */}
      <div className="thermal-legend-bar">
        <div className="thermal-legend-item">
          <span className="thermal-dot thermal-dot-cold" />
          <span>Stationary / ABSENT</span>
        </div>
        <div className="thermal-legend-item">
          <span className="thermal-dot thermal-dot-warm" />
          <span>LOW / MICRO motion</span>
        </div>
        <div className="thermal-legend-item">
          <span className="thermal-dot thermal-dot-hot" />
          <span>ACTIVE / RAPID motion</span>
        </div>
        <div className="thermal-legend-item">
          <span className="thermal-dot thermal-dot-human" />
          <span>Human detected (●H)</span>
        </div>
      </div>

      <p className="disclaimer">
        3D thermal map of device movement intensity from RuView RSSI sensing.
        Column height and color = movement heat (blue=cold/stationary → red=hot/rapid motion).
        Device positions are from survey coordinates (x,y in meters); the real-time poller device
        is at (0,0) = this PC's location.
        "Devices connected to router" = number of distinct BSSIDs per SSID/router.
        This is Wi-Fi sensing, not camera or tracking. See RuView ADR-021 / ADR-039.
      </p>
    </div>
  )
}
