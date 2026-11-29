import { useEffect, useState } from 'react'

const API = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8080/api'

export default function Predictions() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let alive = true
    const load = async () => {
      try {
        const response = await fetch(`${API}/inference/latest`)
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const json = await response.json()
        if (!alive) return
        setData(json)
        setError('')
      } catch (err) {
        if (alive) setError(`Predictions unavailable: ${err.message}`)
      }
    }
    load()
    const timer = setInterval(load, 2500)
    return () => { alive = false; clearInterval(timer) }
  }, [])

  const runNow = async () => {
    setBusy(true)
    try {
      const response = await fetch(`${API}/inference/run`, { method: 'POST' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      setData(await response.json())
      setError('')
    } catch (err) {
      setError(`Prediction run failed: ${err.message}`)
    } finally {
      setBusy(false)
    }
  }

  const ready = Boolean(data?.ready)
  const signal = data?.signal || {}
  const wifi = signal.wifi || {}
  const models = data?.models || []

  return (
    <div className="pr-root">
      <div className="pr-bar">
        <span className={`pr-live ${ready ? 'on' : ''}`} />
        <b>{ready ? 'AUTO' : 'WARMING UP'}</b>
        <span className="pr-chip">updates on every ESP32 reading</span>
        {ready && data?.timestamp && (
          <span className="pr-chip">
            run #{data.run} · {new Date(data.timestamp).toLocaleTimeString()}
          </span>
        )}
        <span className="pr-spacer" />
        <button className="s-ghost" onClick={runNow} disabled={busy}>
          {busy ? 'Running…' : '↻ Predict now'}
        </button>
      </div>

      {error && <div className="s-notice">{error}</div>}

      <div className="pr-signals">
        <div className="s-stat">
          <span>Wi-Fi speed</span>
          <b>{wifi.receive_mbps != null ? `${Math.round(wifi.receive_mbps)} Mbps` : '—'}</b>
          <small>{wifi.transmit_mbps != null ? `↑ ${Math.round(wifi.transmit_mbps)} Mbps link rate` : 'link rate'}</small>
        </div>
        <div className="s-stat">
          <span>Signal</span>
          <b>{wifi.signal_pct != null ? `${wifi.signal_pct}%` : '—'}</b>
          <small>{wifi.ssid || 'not connected'}</small>
        </div>
        <div className="s-stat">
          <span>RSSI</span>
          <b>{signal.rssi_mean != null ? `${signal.rssi_mean} dBm` : '—'}</b>
          <small>σ {signal.rssi_std ?? 0} dB</small>
        </div>
        <div className="s-stat">
          <span>ESP32 sensors</span>
          <b>{signal.esp32_count ?? 0}</b>
          <small>{signal.sources?.length ?? 0} live sources</small>
        </div>
      </div>

      {!ready && (
        <div className="s-empty">
          <b>Warming up the models</b>
          <p>{data?.message || 'The first run loads all five artifacts, which takes a few seconds.'}</p>
        </div>
      )}

      <div className="pr-grid">
        {models.map(model => <ModelCard key={model.id} model={model} />)}
      </div>

      <p className="pr-note">
        Predictions run automatically from the ESP32 readings and this PC's Wi-Fi link speed.
        Activity, presence and LoFi were trained on CSI/fingerprint data, so their inputs are
        projected from live signal statistics; Lab3D consumes a real RSSI fingerprint and the RSSI
        regressor uses the sensor's position. Projected outputs are live indicators, not validated
        measurements.
      </p>
    </div>
  )
}

function ModelCard({ model }) {
  const ok = model.status === 'ok'
  const confidence = Math.round((model.confidence || 0) * 100)

  return (
    <article className={`pr-card ${ok ? '' : 'pr-card-muted'}`}>
      <header>
        <div>
          <b>{model.name}</b>
          <small>{model.task === 'classification' ? 'Classification' : 'Regression'}</small>
        </div>
        <span className={`pr-tag ${model.projected ? 'projected' : 'direct'}`}>
          {ok ? (model.projected ? 'auto · projected' : 'auto · direct') : model.status}
        </span>
      </header>

      {!ok && <p className="pr-muted">{model.detail}</p>}

      {ok && model.task === 'classification' && (
        <>
          <div className="pr-label">{model.label}</div>
          <div className="pr-conf">
            <div className="pr-meter"><i style={{ width: `${Math.max(2, confidence)}%` }} /></div>
            <b>{confidence}%</b>
          </div>
          <div className="pr-probs">
            {Object.entries(model.probabilities || {}).slice(0, 3).map(([label, probability]) => (
              <div key={label}>
                <span>{label}</span>
                <b>{Math.round(probability * 100)}%</b>
              </div>
            ))}
          </div>
        </>
      )}

      {ok && model.task === 'regression' && (
        <div className="pr-outputs">
          {Object.entries(model.outputs || {}).map(([name, value]) => (
            <div key={name}>
              <span>{name}</span>
              <b>
                {typeof value === 'number'
                  ? value.toLocaleString(undefined, { maximumFractionDigits: 3 })
                  : value}
              </b>
            </div>
          ))}
        </div>
      )}

      {ok && model.in_domain === false && (
        <p className="pr-flag">outside the model's training range</p>
      )}
      {ok && model.note && <p className="pr-note-small">{model.note}</p>}
      {ok && (
        <small className="pr-foot">{model.latency_ms} ms · {model.input_kind}</small>
      )}
    </article>
  )
}
