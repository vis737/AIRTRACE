import { useCallback, useEffect, useRef, useState } from 'react'
import OccupancyGridMap from './OccupancyGridMap'
import PresenceCartography3D from './PresenceCartography3D'
import './ruview.css'

const API = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8080/api'

/**
 * Live RuView maps, driven by the server's SSE stream (`GET /ruview/stream`).
 * The server scans `netsh wlan show networks mode=bssid` at 2 Hz, runs the
 * 7-stage RuView pipeline and pushes a snapshot per tick. No simulation.
 */
export default function RuViewMaps() {
  const [snapshot, setSnapshot] = useState(null)
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const sourceRef = useRef(null)

  useEffect(() => {
    let cancelled = false
    let retry

    const connect = () => {
      if (cancelled) return
      const src = new EventSource(`${API}/ruview/stream`)
      sourceRef.current = src

      src.addEventListener('open', () => { setConnected(true); setError(null) })
      src.addEventListener('snapshot', ev => {
        try {
          setSnapshot(JSON.parse(ev.data))
          setConnected(true)
          setError(null)
        } catch { /* ignore malformed frame */ }
      })
      src.addEventListener('error', () => {
        setConnected(false)
        // EventSource auto-retries; surface it, don't spam.
        setError('stream reconnecting…')
      })
    }

    connect()
    return () => {
      cancelled = true
      clearTimeout(retry)
      sourceRef.current?.close()
    }
  }, [])

  const forceScan = useCallback(async () => {
    setBusy(true)
    try {
      await fetch(`${API}/ruview/scan`, { method: 'POST' })
      // The SSE stream delivers the new snapshot; nothing else to do.
    } catch (err) {
      setError(err.message)
    } finally {
      setTimeout(() => setBusy(false), 400)
    }
  }, [])

  const reset = useCallback(async () => {
    try {
      await fetch(`${API}/ruview/reset`, { method: 'POST' })
    } catch (err) {
      setError(err.message)
    }
  }, [])

  const pipeline = snapshot?.pipeline
  const motion = pipeline?.motion
  const breathing = pipeline?.breathing
  const quality = pipeline?.signal_quality
  const routers = snapshot?.routers || []
  const devices = snapshot?.devices || []
  const connectedAp = snapshot?.connected
  const bssidCount = snapshot?.bssid_count || 0

  const motionPct = Math.round((motion?.score || 0) * 100)
  const level = motion?.level || 'NONE'

  return (
    <div className="rv-root">
      <div className="rv-bar">
        <span className={`rv-dot ${connected ? 'on' : ''}`} />
        <b>{connected ? 'LIVE' : 'CONNECTING'}</b>
        <span className="rv-bar-meta">
          netsh scan · {(snapshot?.scan_ms ?? 0).toFixed(0)} ms · tick {snapshot?.tick ?? 0}
        </span>
        <span className="rv-bar-meta">
          {bssidCount} BSSIDs · {routers.length} routers · {devices.length} devices
        </span>
        <span className="rv-bar-spacer" />
        {connectedAp?.ssid && (
          <span className="rv-chip">
            connected: {connectedAp.ssid} · {connectedAp.rssi ?? '—'} dBm
          </span>
        )}
        <span className={`rv-verdict ${pipeline?.verdict || 'DENY'}`}>{pipeline?.verdict || '—'}</span>
        <button className="rv-btn" onClick={forceScan} disabled={busy}>
          {busy ? '…' : '↻ Scan now'}
        </button>
        <button className="rv-btn ghost" onClick={reset}>Reset</button>
      </div>

      {error && <div className="rv-error">{error}</div>}

      {bssidCount === 0 && (
        <div className="rv-empty">
          <b>No Wi-Fi networks visible.</b>
          <p>
            RuView reads real BSSID signal levels from this PC's Wi-Fi adapter with
            <code> netsh wlan show networks mode=bssid</code>. Make sure Wi-Fi is enabled and at
            least three access points are in range — with fewer than three the pipeline reports
            <code> DENY / insufficient BSSIDs</code> instead of inventing a reading.
          </p>
        </div>
      )}

      {/* Pipeline readouts — the RuView sensing verdicts */}
      <div className="rv-metrics">
        <div className={`rv-metric lvl-${level}`}>
          <span className="rv-metric-k">Motion</span>
          <span className="rv-metric-v">{level}</span>
          <span className="rv-metric-sub">{motionPct}% · {motion?.contributing_bssids ?? 0} APs</span>
          <div className="rv-gauge"><i style={{ width: `${Math.min(100, motionPct)}%` }} /></div>
        </div>
        <div className="rv-metric">
          <span className="rv-metric-k">Breathing</span>
          <span className="rv-metric-v">
            {breathing ? `${breathing.rate_bpm.toFixed(1)} bpm` : '—'}
          </span>
          <span className="rv-metric-sub">
            {breathing ? `conf ${Math.round(breathing.confidence * 100)}% · ${breathing.bssid_count} APs` : 'needs a still subject'}
          </span>
        </div>
        <div className="rv-metric">
          <span className="rv-metric-k">Posture</span>
          <span className="rv-metric-v">{pipeline?.posture || 'UNKNOWN'}</span>
          <span className="rv-metric-sub">fingerprint match</span>
        </div>
        <div className="rv-metric">
          <span className="rv-metric-k">Signal quality</span>
          <span className="rv-metric-v">{Math.round((quality?.score || 0) * 100)}%</span>
          <span className="rv-metric-sub">
            mean {quality?.mean_rssi_dbm ?? '—'} dBm · corr {(quality?.spectral_gap ?? 0).toFixed(2)}
          </span>
        </div>
      </div>

      <div className="rv-maps">
        <section className="rv-panel">
          <header>
            <h3>Occupancy grid</h3>
            <span>20 × 20 signal field · <code>generate_signal_field</code></span>
          </header>
          <OccupancyGridMap field={snapshot?.signal_field} />
        </section>

        <section className="rv-panel">
          <header>
            <h3>Presence cartography</h3>
            <span>20 × 4 × 20 voxels · <code>presence-cartography</code></span>
          </header>
          <PresenceCartography3D cartography={snapshot?.cartography} />
        </section>

        <section className="rv-panel rv-panel-wide">
          <header>
            <h3>Routers and devices</h3>
            <span>device count per router, live from the scan</span>
          </header>
          {routers.length === 0 ? (
            <p className="rv-muted">No access points observed yet.</p>
          ) : (
            <div className="rv-routers">
              {routers.map(r => (
                <div key={r.ssid} className="rv-router">
                  <div className="rv-router-top">
                    <b>{r.ssid}</b>
                    <span className="rv-count">{r.device_count}</span>
                  </div>
                  <span className="rv-router-sub">
                    {r.best_rssi ?? '—'} dBm · {(r.bands || []).join(', ') || '—'}
                  </span>
                  <div className="rv-router-bssids">
                    {(r.bssids || []).map(b => (
                      <code key={b}>{b}</code>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          <table className="rv-table">
            <thead>
              <tr>
                <th>SSID</th>
                <th>BSSID</th>
                <th>RSSI</th>
                <th>Ch</th>
                <th>Band</th>
                <th>Var</th>
                <th>Samples</th>
              </tr>
            </thead>
            <tbody>
              {devices.map(d => (
                <tr key={d.bssid} className={d.is_connected_router ? 'is-connected' : ''}>
                  <td>
                    {d.ssid || '(hidden)'}
                    {d.is_connected_router && <span className="rv-tag">this PC</span>}
                  </td>
                  <td><code>{d.bssid}</code></td>
                  <td>{d.rssi ?? '—'}</td>
                  <td>{d.channel ?? '—'}</td>
                  <td>{d.band ?? '—'}</td>
                  <td>{d.variance ?? 0}</td>
                  <td>{d.samples ?? 0}</td>
                </tr>
              ))}
              {devices.length === 0 && (
                <tr><td colSpan={7} className="rv-muted">No devices observed.</td></tr>
              )}
            </tbody>
          </table>
        </section>
      </div>

      <p className="rv-foot">
        RuView pipeline ported from the <code>wifi-densepose-wifiscan</code> crate — the same
        pipeline RuView runs with <code>--source wifi</code> on Windows. It reads RSSI per BSSID via
        <code> netsh</code>; it is not CSI and cannot estimate pose. Presence, motion, coarse
        breathing, posture and signal quality are derived from multi-BSSID signal perturbation.
      </p>
    </div>
  )
}
