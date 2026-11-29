import { useCallback, useEffect, useRef, useState } from 'react'
import ObservatoryScene, { estimatePersons } from './observatoryScene'
import './observatory.css'

const API = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8085/api'
const HISTORY = 80

/**
 * RuView's observatory view: the wireframe WiFi dome, the 20x20 signal-field
 * floor, the 20x4x20 presence-cartography volume, the HUD panels and the
 * capabilities bar from `ui/observatory`.
 *
 * The scene is the upstream renderer ported to this project; the data is the
 * live feed from `GET /ruview/stream` (netsh multi-BSSID scan at 2 Hz).
 */
export default function ObservatoryMap() {
  const canvasRef = useRef(null)
  const sceneRef = useRef(null)
  const historyRef = useRef([])
  const sparkRef = useRef(null)
  const [snapshot, setSnapshot] = useState(null)
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState(null)
  const [fps, setFps] = useState(60)
  const [showInfo, setShowInfo] = useState(false)

  // ---- SSE feed ----
  useEffect(() => {
    let cancelled = false
    let src = null

    const connect = () => {
      if (cancelled) return
      src = new EventSource(`${API}/ruview/stream`)
      src.addEventListener('open', () => { setConnected(true); setError(null) })
      src.addEventListener('snapshot', ev => {
        try {
          const snap = JSON.parse(ev.data)
          const rssi = snap.connected?.rssi ?? snap.pipeline?.signal_quality?.mean_rssi_dbm
          if (typeof rssi === 'number') {
            const h = historyRef.current
            h.push(rssi)
            if (h.length > HISTORY) h.shift()
          }
          setSnapshot(snap)
          setConnected(true)
          setError(null)
        } catch { /* malformed frame — EventSource will deliver the next one */ }
      })
      src.addEventListener('error', () => {
        setConnected(false)
        setError('Live stream interrupted — reconnecting…')
      })
    }

    connect()
    return () => {
      cancelled = true
      src?.close()
    }
  }, [])

  // ---- Three.js scene ----
  useEffect(() => {
    if (!canvasRef.current) return undefined
    const scene = new ObservatoryScene(canvasRef.current, {
      onTick: ({ fps: f }) => setFps(f),
    })
    sceneRef.current = scene

    const host = canvasRef.current.parentElement
    const ro = new ResizeObserver(() => scene.resize())
    if (host) ro.observe(host)

    return () => {
      ro.disconnect()
      scene.dispose()
      sceneRef.current = null
    }
  }, [])

  useEffect(() => {
    sceneRef.current?.update(snapshot)
  }, [snapshot])

  // ---- RSSI sparkline (hud-controller.js draws the same thing) ----
  useEffect(() => {
    const canvas = sparkRef.current
    if (!canvas) return
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    const w = canvas.clientWidth || 186
    const h = canvas.clientHeight || 44
    if (canvas.width !== w * dpr) {
      canvas.width = w * dpr
      canvas.height = h * dpr
    }
    const ctx = canvas.getContext('2d')
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.clearRect(0, 0, w, h)

    const data = historyRef.current
    const min = -100
    const max = -30
    ctx.beginPath()
    ctx.strokeStyle = 'rgba(32, 144, 255, 0.85)'
    ctx.lineWidth = 1.5
    data.forEach((v, i) => {
      const x = (i / Math.max(1, HISTORY - 1)) * w
      const y = h - ((Math.max(min, Math.min(max, v)) - min) / (max - min)) * h
      if (i === 0) ctx.moveTo(x, y)
      else ctx.lineTo(x, y)
    })
    ctx.stroke()

    ctx.strokeStyle = 'rgba(255,255,255,0.05)'
    ctx.lineWidth = 1
    for (let i = 1; i < 3; i++) {
      const y = (h / 3) * i
      ctx.beginPath()
      ctx.moveTo(0, y)
      ctx.lineTo(w, y)
      ctx.stroke()
    }
  }, [snapshot])

  const forceScan = useCallback(async () => {
    try {
      await fetch(`${API}/ruview/scan`, { method: 'POST' })
    } catch (err) {
      setError(err.message)
    }
  }, [])

  const pipeline = snapshot?.pipeline
  const motion = pipeline?.motion
  const breathing = pipeline?.breathing
  const quality = pipeline?.signal_quality
  const connectedAp = snapshot?.connected
  const bssidCount = snapshot?.bssid_count || 0
  const persons = estimatePersons(pipeline)

  const level = motion?.level || 'NONE'
  const motionScore = motion?.score || 0
  const presence =
    level === 'NONE' ? 'ABSENT' : level === 'MINIMAL' ? 'PRESENT' : 'ACTIVE'
  const presenceClass =
    presence === 'ABSENT' ? 'is-absent' : presence === 'PRESENT' ? 'is-present' : 'is-active'

  const connectedDevice = (snapshot?.devices || []).find(d => d.is_connected_router)
  const variance = connectedDevice?.variance ?? 0
  const confidence = Math.round((quality?.score || 0) * 100)
  const breathingRpm = breathing ? breathing.rate_bpm : null
  const posture = pipeline?.posture

  return (
    <div className="ob-root">
      <canvas ref={canvasRef} className="ob-canvas" />

      <div className="ob-hud">
        <div className="ob-brand">
          <div className="ob-brand-logo">
            <span className="pi">π</span>RuView
          </div>
          <div className="ob-brand-tagline">AirTrace WiFi sensing observatory</div>
        </div>

        <div className="ob-status">
          <div className={`ob-badge ${connected ? '' : 'is-off'}`}>
            <span className="ob-dot" />
            <span>{connected ? 'LIVE' : 'WAITING'}</span>
          </div>
          <div className="ob-chip">
            {connectedAp?.ssid
              ? `${connectedAp.ssid} · CH ${connectedAp.channel ?? '—'}`
              : 'no associated AP'}
          </div>
          <button
            className="ob-gear"
            title="Scene source and limits"
            aria-label="Scene source and limits"
            onClick={() => setShowInfo(v => !v)}
          >
            ⚙
          </button>
        </div>

        {/* Left: vital signs */}
        <div className="ob-panel ob-panel--vitals">
          <div className="ob-panel-h">Vital Signs</div>
          <div className="ob-vital-row">
            <div className="ob-vital-icon">♡</div>
            <div className="ob-vital-data">
              <div className="ob-vital-label">Heart Rate</div>
              <div className="ob-vital-value">
                -- <span className="ob-vital-unit">BPM</span>
              </div>
              <div className="ob-vital-bar">
                <div className="ob-vital-bar-fill is-hr" style={{ width: '0%' }} />
              </div>
            </div>
          </div>
          <div className="ob-vital-row">
            <div className="ob-vital-icon">☼</div>
            <div className="ob-vital-data">
              <div className="ob-vital-label">Respiration</div>
              <div className="ob-vital-value">
                {breathingRpm != null ? breathingRpm.toFixed(1) : '--'}{' '}
                <span className="ob-vital-unit">RPM</span>
              </div>
              <div className="ob-vital-bar">
                <div
                  className="ob-vital-bar-fill is-br"
                  style={{ width: breathingRpm ? `${Math.min(100, breathingRpm * 4)}%` : '0%' }}
                />
              </div>
            </div>
          </div>
          <div className="ob-vital-row">
            <div className="ob-vital-icon">⚖</div>
            <div className="ob-vital-data">
              <div className="ob-vital-label">Confidence</div>
              <div className="ob-vital-value">
                {confidence}<span className="ob-vital-unit">%</span>
              </div>
              <div className="ob-vital-bar">
                <div className="ob-vital-bar-fill is-conf" style={{ width: `${confidence}%` }} />
              </div>
            </div>
          </div>
        </div>

        {/* Right: signal + presence */}
        <div className="ob-panel ob-panel--signal">
          <div className="ob-panel-h">WiFi Signal</div>
          <div className="ob-sig-row">
            <span className="ob-sig-label">RSSI</span>
            <span className="ob-sig-val">
              {connectedAp?.rssi != null ? `${connectedAp.rssi.toFixed(0)} dBm` : '-- dBm'}
            </span>
          </div>
          <div className="ob-sig-row">
            <span className="ob-sig-label">Variance</span>
            <span className="ob-sig-val">{variance.toFixed(2)}</span>
          </div>
          <div className="ob-sig-row">
            <span className="ob-sig-label">Motion</span>
            <span className="ob-sig-val">{motionScore.toFixed(3)}</span>
          </div>
          <div className="ob-sig-row">
            <span className="ob-sig-label">Persons</span>
            <span className="ob-sig-val">
              {persons}
              <span className="ob-persons">
                {[0, 1, 2, 3].map(i => (
                  <span key={i} className={`ob-person-dot ${i < persons ? 'is-on' : ''}`} />
                ))}
              </span>
            </span>
          </div>
          <canvas ref={sparkRef} className="ob-spark" />

          <div className="ob-panel-h is-spaced">Presence</div>
          <div className={`ob-presence ${presenceClass}`}>{presence}</div>
          {posture === 'FALL' && <div className="ob-alert">FALL DETECTED</div>}
        </div>

        {/* Bottom: capabilities */}
        <div className="ob-caps">
          <div className="ob-cap is-off">
            <span className="ob-cap-icon">◉</span>
            <span>Human Pose Estimation</span>
            <span className="ob-cap-tag">CSI ONLY</span>
          </div>
          <div className="ob-cap-divider" />
          <div className="ob-cap">
            <span className="ob-cap-icon">♥</span>
            <span>Vital Sign Monitoring</span>
          </div>
          <div className="ob-cap-divider" />
          <div className="ob-cap">
            <span className="ob-cap-icon">◮</span>
            <span>Presence Detection</span>
          </div>
        </div>

        <div className="ob-hints">
          <span className="ob-hint">DRAG ORBIT</span>
          <span className="ob-hint">SCROLL ZOOM</span>
          <span className="ob-hint">{fps} FPS</span>
          <span className="ob-hint" onClick={forceScan} role="button" tabIndex={0}>
            ↻ SCAN
          </span>
          <span className="ob-hint">
            TICK {snapshot?.tick ?? 0} · {(snapshot?.scan_ms ?? 0).toFixed(0)} MS
          </span>
        </div>
      </div>

      {error && (
        <div className="ob-overlay">
          <b>Stream interrupted</b>
          <p>{error} The observatory renders only measured values, so it stays dark until the
            backend answers. Check that the AirTrace API is running and that Wi-Fi is on.</p>
        </div>
      )}

      {!error && bssidCount === 0 && (
        <div className="ob-overlay">
          <b>No access points visible</b>
          <p>
            RuView reads real BSSID levels with <code>netsh wlan show networks mode=bssid</code>.
            Nothing is rendered until at least one network is in range — this scene has no
            synthetic fallback.
          </p>
        </div>
      )}

      {showInfo && (
        <div className="ob-overlay" onClick={() => setShowInfo(false)}>
          <b>What this scene is measuring</b>
          <p>
            Geometry and palette are RuView's observatory. The dome is the WiFi wave shells around
            the strongest measured cell, the floor dots are the 20×20 signal field, and the
            translucent volume is the 20×4×20 presence-cartography grid.
          </p>
          <p>
            {bssidCount} BSSID{bssidCount === 1 ? '' : 's'} visible · verdict{' '}
            {pipeline?.verdict || '—'} · posture {posture || 'UNKNOWN'}. Commodity RSSI carries no
            subcarrier phase, so skeletons and heart rate stay unavailable; a presence beacon marks
            each measured disturbance region instead.
          </p>
          <p>Click anywhere to close.</p>
        </div>
      )}
    </div>
  )
}
