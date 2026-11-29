import { useCallback, useEffect, useState } from 'react'
import Skeleton3D from './Skeleton3D'

const API = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8080/api'

const DEVICE_ICON = {
  'This PC': '▣',
  Router: '⇄',
  ESP32: '▤',
  Phone: '▯',
  Computer: '▥',
  TV: '▬',
  Device: '●',
}

const DEMO_SEED = [
  { id: 'demo-a', label: 'Person A', x: 4.5, z: 4.5, heading: 0.5 },
  { id: 'demo-b', label: 'Person B', x: 14, z: 7, heading: 2.1 },
  { id: 'demo-c', label: 'Person C', x: 8, z: 14.5, heading: -1.2 },
]

/**
 * RuView movement view: a 3D skeleton scene for the people detected from
 * measured Wi-Fi perturbation, plus the named devices on this Wi-Fi network.
 */
export default function PeopleMovement() {
  const [snapshot, setSnapshot] = useState(null)
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState('')
  const [demo, setDemo] = useState(false)
  const [demoPeople, setDemoPeople] = useState([])
  const [busy, setBusy] = useState(false)

  const [devices, setDevices] = useState([])
  const [network, setNetwork] = useState(null)
  const [scanning, setScanning] = useState(false)
  const [devicesError, setDevicesError] = useState('')

  useEffect(() => {
    let closed = false
    const source = new EventSource(`${API}/ruview/stream`)

    source.addEventListener('open', () => { if (!closed) { setConnected(true); setError('') } })
    source.addEventListener('snapshot', (event) => {
      if (closed) return
      try {
        setSnapshot(JSON.parse(event.data))
        setConnected(true)
        setError('')
      } catch { /* ignore malformed frame */ }
    })
    source.addEventListener('error', () => {
      if (closed) return
      setConnected(false)
      setError('Live stream reconnecting…')
    })

    return () => {
      closed = true
      source.close()
    }
  }, [])

  const loadDevices = useCallback(async () => {
    try {
      const response = await fetch(`${API}/ruview/lan-devices`)
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const json = await response.json()
      setDevices(json.devices || [])
      setNetwork(json.network || null)
      setDevicesError(json.error || '')
    } catch (err) {
      setDevicesError(`Device list unavailable: ${err.message}`)
    }
  }, [])

  useEffect(() => {
    loadDevices()
    const timer = setInterval(loadDevices, 15000)
    return () => clearInterval(timer)
  }, [loadDevices])

  const scanNetwork = async () => {
    setScanning(true)
    try {
      const response = await fetch(`${API}/ruview/lan-scan`, { method: 'POST' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const json = await response.json()
      setDevices(json.devices || [])
      setNetwork(json.network || null)
      setDevicesError('')
    } catch (err) {
      setDevicesError(`Network scan failed: ${err.message}`)
    } finally {
      setScanning(false)
    }
  }

  useEffect(() => {
    if (!demo) { setDemoPeople([]); return }
    setDemoPeople(DEMO_SEED.map(person => ({
      ...person,
      trail: [],
      presence: 'MOVING',
      energy: 0.6,
      confidence: 74,
      is_human: true,
      ssid: 'demo',
    })))
    const timer = setInterval(() => {
      setDemoPeople(previous => previous.map((person, index) => {
        let heading = person.heading + Math.sin(Date.now() / 1100 + index) * 0.06
        let x = person.x + Math.cos(heading) * 0.1
        let z = person.z + Math.sin(heading) * 0.1
        if (x < 1 || x > 18) { heading = Math.PI - heading; x = Math.min(18, Math.max(1, x)) }
        if (z < 1 || z > 18) { heading = -heading; z = Math.min(18, Math.max(1, z)) }
        return { ...person, x, z, heading, trail: [...person.trail, [x, z]].slice(-24) }
      }))
    }, 90)
    return () => clearInterval(timer)
  }, [demo])

  const scanNow = async () => {
    setBusy(true)
    try {
      await fetch(`${API}/ruview/scan`, { method: 'POST' })
    } catch (err) {
      setError(err.message)
    } finally {
      setTimeout(() => setBusy(false), 400)
    }
  }

  const livePeople = snapshot?.people || []
  const people = demo ? demoPeople : livePeople
  const motion = snapshot?.pipeline?.motion
  const level = motion?.level || 'NONE'
  const breathing = snapshot?.pipeline?.breathing
  const quality = snapshot?.pipeline?.signal_quality
  const movingCount = demo ? people.length : (snapshot?.people_summary?.moving ?? 0)

  return (
    <div className="pm-root">
      <div className="pm-bar">
        <span className={`pm-live ${connected ? 'on' : ''}`} />
        <b>{connected ? 'LIVE' : 'CONNECTING'}</b>
        <span className="pm-chip">Motion {level}</span>
        <span className="pm-chip">{people.length} {people.length === 1 ? 'person' : 'people'} on map</span>
        <span className="pm-chip">{devices.length} devices on Wi-Fi</span>
        <span className="pm-spacer" />
        <label className="pm-toggle">
          <input type="checkbox" checked={demo} onChange={event => setDemo(event.target.checked)} />
          Demo movement
        </label>
        <button className="s-ghost" onClick={scanNow} disabled={busy}>{busy ? 'Scanning…' : '↻ Scan now'}</button>
      </div>

      {error && <div className="s-notice">{error}</div>}

      <div className="pm-layout">
        <div className="pm-stage">
          <Skeleton3D people={people} field={snapshot?.signal_field?.values || []} />
          <div className="pm-legend">
            <span><i className="pm-key person" /> moving</span>
            <span><i className="pm-key present" /> present</span>
            <span><i className="pm-key still" /> still</span>
            <span><i className="pm-key heat" /> signal strength</span>
            <span>{demo ? 'Demo: illustrative movement, not measured' : 'Live: position follows measured motion'}</span>
          </div>
        </div>

        <aside className="pm-side">
          <div className="pm-stats">
            <div className="s-stat">
              <span>Moving now</span>
              <b>{movingCount}</b>
              <small>of {people.length} tracked</small>
            </div>
            <div className="s-stat">
              <span>Motion</span>
              <b>{Math.round((motion?.score || 0) * 100)}%</b>
              <small>{level}</small>
            </div>
            <div className="s-stat">
              <span>Breathing</span>
              <b>{breathing ? `${breathing.rate_bpm.toFixed(0)} bpm` : '—'}</b>
              <small>{breathing ? `${Math.round(breathing.confidence * 100)}% confidence` : 'needs a still person'}</small>
            </div>
            <div className="s-stat">
              <span>Signal quality</span>
              <b>{Math.round((quality?.score || 0) * 100)}%</b>
              <small>{quality?.mean_rssi_dbm ?? '—'} dBm</small>
            </div>
          </div>

          <h3 className="pm-side-title">People on the map</h3>
          {people.length === 0 && <p className="s-muted">Nobody is moving right now. Turn on demo movement to preview the skeleton map.</p>}
          <div className="pm-people">
            {people.map(person => (
              <div key={person.id} className="pm-person-row">
                <span className={`pm-avatar ${(person.presence || 'still').toLowerCase()}`} />
                <div>
                  <b>{person.label}</b>
                  <small>{person.ssid ? `via ${person.ssid}` : 'Wi-Fi perturbation'} · {person.presence}</small>
                </div>
                <div className="pm-energy">
                  <span style={{ width: `${Math.round((person.energy || 0) * 100)}%` }} />
                </div>
                <b className="pm-conf">{person.confidence ?? 0}%</b>
              </div>
            ))}
          </div>

          <p className="pm-note">
            RuView measures how much each Wi-Fi signal is disturbed. Skeletons are an
            illustrative 3D view of that movement — not a camera, pose estimate, identity or
            exact position.
          </p>
        </aside>
      </div>

      <section className="pm-devices">
        <div className="pm-devices-head">
          <div>
            <p className="s-eyebrow">On this Wi-Fi</p>
            <h3>Connected devices <span className="pm-count">{devices.length}</span></h3>
            <p className="s-muted">
              {network?.ssid ? `“${network.ssid}” · ` : ''}
              your address {network?.local_ip || '—'}
              {network?.subnet ? ` · ${network.subnet}` : ''}
            </p>
          </div>
          <button className="s-ghost" onClick={scanNetwork} disabled={scanning}>
            {scanning ? 'Scanning network…' : '↻ Scan network'}
          </button>
        </div>

        {devicesError && <p className="pm-device-error">{devicesError}</p>}

        <div className="pm-device-grid">
          {devices.map(device => (
            <article key={device.ip} className={`pm-device ${device.is_self ? 'self' : ''}`}>
              <span className="pm-device-icon">{DEVICE_ICON[device.kind] || '●'}</span>
              <div className="pm-device-body">
                <b>{device.name}</b>
                <small>{device.ip}{device.mac ? ` · ${device.mac}` : ''}</small>
                <div className="pm-device-tags">
                  <span>{device.kind}</span>
                  {device.vendor && device.vendor !== device.name && <span>{device.vendor}</span>}
                  {device.name_source === null && <span className="warn">name not advertised</span>}
                </div>
              </div>
              <span className={`s-dot ${device.online ? 'on' : ''}`} />
            </article>
          ))}
        </div>

        {devices.length === 0 && !devicesError && (
          <p className="s-muted">No devices found yet. Press “Scan network” to sweep this subnet.</p>
        )}

        <p className="pm-note">
          Windows exposes access points, not their client lists, so devices are discovered on
          the local network (ARP + ping sweep) and named through reverse DNS / NetBIOS. A device
          that does not advertise a name is shown by vendor and IP.
        </p>
      </section>
    </div>
  )
}
