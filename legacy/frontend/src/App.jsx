import { useCallback, useEffect, useRef, useState } from 'react'
import './App.css'
import PeopleMovement from './ruview/PeopleMovement'
import Predictions from './Predictions'

const API = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8080/api'

const TABS = [
  ['map', 'Map'],
  ['ruview', 'RuView'],
  ['predictions', 'Predictions'],
  ['models', 'AI models'],
]

const EMPTY_SENSOR = { name: '', x_coordinate: 1, y_coordinate: 1, room_id: 'My room', ssid: '' }

function rssiColor(rssi) {
  if (rssi == null || Number.isNaN(rssi)) return '#121b27'
  if (rssi > -50) return '#33d6a6'
  if (rssi > -63) return '#8edb57'
  if (rssi > -72) return '#f5c34e'
  if (rssi > -80) return '#ed8a4c'
  return '#ec5f70'
}

function firmwareSketch(device) {
  return `#include <WiFi.h>
#include <HTTPClient.h>

const char* WIFI_NAME = "YOUR_WIFI";
const char* WIFI_PASS = "YOUR_PASSWORD";
const char* AIRTRACE_URL = "${device.ingest_url}";
const char* DEVICE_KEY  = "${device.device_key}";

void setup() {
  Serial.begin(115200);
  WiFi.begin(WIFI_NAME, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) { delay(500); Serial.print("."); }
  Serial.println("\\nWi-Fi connected");
}

void loop() {
  long rssi = WiFi.RSSI();
  HTTPClient http;
  http.begin(AIRTRACE_URL);
  http.addHeader("Content-Type", "application/json");
  String body = String("{\\"device_key\\":\\"") + DEVICE_KEY +
                "\\",\\"rssi\\":" + String(rssi) + "}";
  int code = http.POST(body);
  Serial.printf("RSSI %ld dBm -> HTTP %d\\n", rssi, code);
  http.end();
  delay(1000);
}
`
}

export default function App() {
  const [active, setActive] = useState('map')
  const [online, setOnline] = useState(false)
  const [notice, setNotice] = useState('')
  const [overview, setOverview] = useState(null)
  const [mapData, setMapData] = useState(null)
  const [sensors, setSensors] = useState([])
  const [sensorForm, setSensorForm] = useState(EMPTY_SENSOR)
  const [sensorBusy, setSensorBusy] = useState(false)
  const [newSensor, setNewSensor] = useState(null)
  const [scanBusy, setScanBusy] = useState(false)

  const [models, setModels] = useState([])
  const [modelsError, setModelsError] = useState('')
  const [modelsReload, setModelsReload] = useState(0)
  const [selectedModelId, setSelectedModelId] = useState('')
  const [modelInput, setModelInput] = useState('')
  const [modelResult, setModelResult] = useState(null)
  const [modelNote, setModelNote] = useState('')
  const [modelBusy, setModelBusy] = useState(false)
  const csvInputRef = useRef(null)

  const fetchJson = useCallback(async (path, options = {}) => {
    const response = await fetch(`${API}${path}`, options)
    if (!response.ok) {
      const text = await response.text().catch(() => '')
      throw new Error(text || `HTTP ${response.status}`)
    }
    return response.json()
  }, [])

  const refresh = useCallback(async () => {
    const [overviewData, heatmap, sensorData] = await Promise.all([
      fetchJson('/dashboard/overview').catch(() => null),
      fetchJson('/mapping/heatmap').catch(() => null),
      fetchJson('/esp32/devices').catch(() => null),
    ])
    if (overviewData) setOverview(overviewData)
    setOnline(Boolean(overviewData))
    if (heatmap) setMapData(heatmap)
    if (sensorData) setSensors(sensorData.devices || [])
  }, [fetchJson])

  useEffect(() => {
    refresh()
    const timer = setInterval(refresh, 5000)
    return () => clearInterval(timer)
  }, [refresh])

  useEffect(() => {
    if (active !== 'models' || models.length) return
    let cancelled = false
    fetchJson('/models')
      .then(data => {
        if (cancelled) return
        const list = data.models || []
        setModels(list)
        setModelsError('')
        if (list.length) setSelectedModelId(current => current || list[0].id)
      })
      .catch(err => {
        if (!cancelled) setModelsError(`Model registry unavailable: ${err.message}`)
      })
    return () => { cancelled = true }
  }, [active, models.length, modelsReload, fetchJson])

  const scanNow = async () => {
    setScanBusy(true)
    try {
      const result = await fetchJson('/ruview/scan', { method: 'POST' })
      await refresh()
      setNotice(`Scan complete · ${result.bssid_count ?? 0} Wi-Fi signals · motion ${result.pipeline?.motion?.level ?? 'NONE'}`)
    } catch (err) {
      setNotice(`Scan failed: ${err.message}`)
    } finally {
      setScanBusy(false)
    }
  }

  const addSensor = async (event) => {
    event.preventDefault()
    if (!sensorForm.name.trim()) {
      setNotice('Give the sensor a name first.')
      return
    }
    setSensorBusy(true)
    try {
      const data = await fetchJson('/esp32/devices', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: sensorForm.name.trim(),
          x_coordinate: Number(sensorForm.x_coordinate),
          y_coordinate: Number(sensorForm.y_coordinate),
          room_id: sensorForm.room_id || 'My room',
          ssid: sensorForm.ssid || null,
        }),
      })
      setNewSensor(data.device)
      setSensorForm({ ...EMPTY_SENSOR, room_id: sensorForm.room_id })
      await refresh()
      setNotice(`${data.device.name} added. Flash the sketch below to start mapping.`)
    } catch (err) {
      setNotice(`Could not add sensor: ${err.message}`)
    } finally {
      setSensorBusy(false)
    }
  }

  const removeSensor = async (id, name) => {
    try {
      await fetchJson(`/esp32/devices/${id}`, { method: 'DELETE' })
      setSensors(current => current.filter(sensor => sensor.id !== id))
      if (newSensor?.id === id) setNewSensor(null)
      setNotice(`${name} removed.`)
    } catch (err) {
      setNotice(`Could not remove sensor: ${err.message}`)
    }
  }

  const copy = async (text, label) => {
    try {
      await navigator.clipboard.writeText(text)
      setNotice(`${label} copied.`)
    } catch {
      setNotice('Copy failed — select the text and copy it manually.')
    }
  }

  const selectModel = (id) => {
    setSelectedModelId(id)
    setModelInput('')
    setModelResult(null)
    setModelNote('')
  }

  const loadModelSample = async () => {
    if (!selectedModelId) return
    setModelBusy(true)
    try {
      const data = await fetchJson(`/models/${selectedModelId}/sample`)
      setModelInput((data.features || []).join(', '))
      setModelNote(`Sample generated ${data.basis}.`)
      setModelResult(null)
    } catch (err) {
      setModelNote(`Sample failed: ${err.message}`)
    } finally {
      setModelBusy(false)
    }
  }

  const runModel = async () => {
    if (!selectedModelId) return
    const features = parseFeatureVector(modelInput)
    if (!features.length) {
      setModelNote('Load a sample vector or paste one first.')
      return
    }
    setModelBusy(true)
    try {
      const data = await fetchJson(`/models/${selectedModelId}/predict`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ features }),
      })
      setModelResult(data)
      setModelNote('')
    } catch (err) {
      setModelNote(`Prediction failed: ${err.message}`)
    } finally {
      setModelBusy(false)
    }
  }

  const uploadModelCsv = async (event) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file || !selectedModelId) return
    setModelBusy(true)
    try {
      const body = new FormData()
      body.append('file', file)
      const data = await fetchJson(`/models/${selectedModelId}/predict/csv`, { method: 'POST', body })
      setModelResult(data)
      setModelNote(`Scored ${data.count} row(s) from ${file.name}.`)
    } catch (err) {
      setModelNote(`CSV scoring failed: ${err.message}`)
    } finally {
      setModelBusy(false)
    }
  }

  const selectedModel = models.find(model => model.id === selectedModelId) || null
  const parsedFeatures = parseFeatureVector(modelInput)
  const onlineSensors = sensors.filter(sensor => sensor.online).length

  return (
    <main className="s-app">
      <header className="s-header">
        <div className="s-brand"><span>AT</span><b>AirTrace</b></div>
        <nav className="s-tabs">
          {TABS.map(([id, label]) => (
            <button
              key={id}
              className={active === id ? 'active' : ''}
              onClick={() => setActive(id)}
            >
              {label}
            </button>
          ))}
        </nav>
        <div className="s-head-right">
          <span className={`s-status ${online ? 'on' : ''}`}><i />{online ? 'Connected' : 'Offline'}</span>
          <button className="s-ghost" onClick={scanNow} disabled={scanBusy}>
            {scanBusy ? 'Scanning…' : '↻ Scan now'}
          </button>
        </div>
      </header>

      <div className="s-content">
        {notice && (
          <div className="s-notice">
            <span>{notice}</span>
            <button onClick={() => setNotice('')}>×</button>
          </div>
        )}

        {active === 'map' && (
          <>
            <div className="s-heading">
              <div>
                <p className="s-eyebrow">Coverage map</p>
                <h1>Your room, from real ESP32 readings</h1>
                <p className="s-sub">Place a sensor, flash the sketch, and its RSSI draws the map.</p>
              </div>
              <div className="s-stats">
                <div className="s-stat">
                  <span>Sensors online</span>
                  <b>{onlineSensors}/{sensors.length}</b>
                </div>
                <div className="s-stat">
                  <span>Map points</span>
                  <b>{mapData?.grid_points?.length || 0}</b>
                </div>
                <div className="s-stat">
                  <span>Average RSSI</span>
                  <b>{overview?.average_rssi != null ? `${Math.round(overview.average_rssi)} dBm` : '—'}</b>
                </div>
              </div>
            </div>

            <div className="s-grid">
              <section className="s-card">
                <div className="s-card-head">
                  <div>
                    <p className="s-eyebrow">Live coverage</p>
                    <h2>Signal map</h2>
                  </div>
                  <span className="s-muted">
                    {mapData?.grid_points?.length ? 'ESP32 + PC readings · 1 m grid' : 'waiting for data'}
                  </span>
                </div>
                <CoverageMap map={mapData} sensors={sensors} />
                <div className="cm-legend">
                  <span><i style={{ background: '#33d6a6' }} />strong</span>
                  <span><i style={{ background: '#f5c34e' }} />ok</span>
                  <span><i style={{ background: '#ec5f70' }} />weak</span>
                  <span><b className="cm-pin-key" />ESP32 sensor</span>
                </div>
              </section>

              <aside className="s-card">
                <div className="s-card-head">
                  <div>
                    <p className="s-eyebrow">Add a mapping</p>
                    <h2>ESP32 sensor</h2>
                  </div>
                </div>

                <form className="s-form" onSubmit={addSensor}>
                  <label className="s-field">
                    <span>Sensor name</span>
                    <input
                      value={sensorForm.name}
                      onChange={event => setSensorForm(form => ({ ...form, name: event.target.value }))}
                      placeholder="ESP32 · desk"
                      required
                    />
                  </label>
                  <div className="s-row">
                    <label className="s-field">
                      <span>X position (m)</span>
                      <input
                        type="number"
                        step="0.1"
                        value={sensorForm.x_coordinate}
                        onChange={event => setSensorForm(form => ({ ...form, x_coordinate: event.target.value }))}
                        required
                      />
                    </label>
                    <label className="s-field">
                      <span>Y position (m)</span>
                      <input
                        type="number"
                        step="0.1"
                        value={sensorForm.y_coordinate}
                        onChange={event => setSensorForm(form => ({ ...form, y_coordinate: event.target.value }))}
                        required
                      />
                    </label>
                  </div>
                  <label className="s-field">
                    <span>Room</span>
                    <input
                      value={sensorForm.room_id}
                      onChange={event => setSensorForm(form => ({ ...form, room_id: event.target.value }))}
                    />
                  </label>
                  <label className="s-field">
                    <span>Wi-Fi it watches (optional)</span>
                    <input
                      value={sensorForm.ssid}
                      onChange={event => setSensorForm(form => ({ ...form, ssid: event.target.value }))}
                      placeholder="My home Wi-Fi"
                    />
                  </label>
                  <button type="submit" className="s-primary" disabled={sensorBusy}>
                    {sensorBusy ? 'Adding…' : 'Add ESP32 sensor'}
                  </button>
                </form>

                {newSensor && (
                  <div className="s-setup">
                    <div className="s-setup-head">
                      <b>{newSensor.name} is ready</b>
                      <button onClick={() => setNewSensor(null)}>×</button>
                    </div>
                    <p>Flash this sketch to the ESP32. It sends its RSSI once a second.</p>
                    <div className="s-kv"><span>Ingest URL</span><code>{newSensor.ingest_url}</code></div>
                    <div className="s-kv"><span>Device key</span><code>{newSensor.device_key}</code></div>
                    <pre className="s-code">{firmwareSketch(newSensor)}</pre>
                    <p className="s-hint">
                      The ESP32 must reach this PC on your Wi-Fi network. Replace
                      127.0.0.1 with this PC's IPv4 address if the board cannot connect.
                    </p>
                    <div className="s-setup-actions">
                      <button className="s-ghost" onClick={() => copy(firmwareSketch(newSensor), 'Sketch')}>Copy sketch</button>
                      <button className="s-ghost" onClick={() => copy(newSensor.device_key, 'Device key')}>Copy key</button>
                    </div>
                  </div>
                )}

                <h3 className="s-list-title">Your sensors</h3>
                {sensors.length === 0 ? (
                  <p className="s-muted">No sensors yet. Add one above to start the map.</p>
                ) : (
                  <div className="s-sensors">
                    {sensors.map(sensor => (
                      <div key={sensor.id} className="s-sensor">
                        <span className={`s-dot ${sensor.online ? 'on' : ''}`} />
                        <div className="s-sensor-name">
                          <b>{sensor.name}</b>
                          <small>{sensor.room_id} · ({sensor.x_coordinate}, {sensor.y_coordinate}) m</small>
                        </div>
                        <div className="s-sensor-value">
                          <b>{sensor.last_rssi != null ? `${Math.round(sensor.last_rssi)} dBm` : '—'}</b>
                          <small>{sensor.reading_count} readings</small>
                        </div>
                        <button
                          className="s-remove"
                          title={`Remove ${sensor.name}`}
                          onClick={() => removeSensor(sensor.id, sensor.name)}
                        >×</button>
                      </div>
                    ))}
                  </div>
                )}
              </aside>
            </div>
          </>
        )}

        {active === 'ruview' && (
          <>
            <div className="s-heading">
              <div>
                <p className="s-eyebrow">RuView</p>
                <h1>Movement in the room</h1>
                <p className="s-sub">People show up as their Wi-Fi signal is disturbed.</p>
              </div>
            </div>
            <section className="s-card s-card-flush">
              <PeopleMovement />
            </section>
          </>
        )}

        {active === 'predictions' && (
          <>
            <div className="s-heading">
              <div>
                <p className="s-eyebrow">Automatic inference</p>
                <h1>Every model, predicting live</h1>
                <p className="s-sub">ESP32 readings and Wi-Fi link speed feed all five models automatically.</p>
              </div>
            </div>
            <section className="s-card s-card-flush">
              <Predictions />
            </section>
          </>
        )}

        {active === 'models' && (
          <>
            <div className="s-heading">
              <div>
                <p className="s-eyebrow">AI models</p>
                <h1>Trained models</h1>
                <p className="s-sub">Run any of the five trained artifacts on the backend.</p>
              </div>
            </div>

            <section className="s-card">
              {modelsError && (
                <div className="s-empty">
                  <p>{modelsError}</p>
                  <button
                    className="s-ghost"
                    onClick={() => { setModelsError(''); setModelsReload(value => value + 1) }}
                  >Retry</button>
                </div>
              )}

              {!modelsError && models.length === 0 && <p className="s-muted">Loading model registry…</p>}

              {models.length > 0 && (
                <>
                  <div className="ml-cards">
                    {models.map(model => (
                      <button
                        key={model.id}
                        type="button"
                        className={`ml-card ${selectedModelId === model.id ? 'active' : ''} ${model.available ? '' : 'missing'}`}
                        onClick={() => selectModel(model.id)}
                      >
                        <div className="ml-card-top">
                          <b>{model.name}</b>
                          <span className={`source-tag ${model.available ? '' : 'bad'}`}>
                            {model.available ? (model.loaded ? 'loaded' : 'ready') : 'file missing'}
                          </span>
                        </div>
                        <p>
                          {model.task === 'classification' ? 'Classification' : 'Regression'}
                          {' · '}{model.input_dim.toLocaleString()} in → {model.outputs.join(', ')}
                        </p>
                        <small>{model.input_kind}</small>
                        <div className="ml-metrics">
                          {model.metrics.map(metric => (
                            <span key={metric.label}><i>{metric.label}</i><b>{metric.value}</b></span>
                          ))}
                        </div>
                      </button>
                    ))}
                  </div>

                  {selectedModel && (
                    <div className="ml-tester">
                      <div className="ml-tester-head">
                        <div>
                          <h3>{selectedModel.name}</h3>
                          <p>{selectedModel.notes}</p>
                        </div>
                        <div className="ml-actions">
                          <button className="s-ghost" onClick={loadModelSample} disabled={modelBusy || !selectedModel.available}>
                            Load sample vector
                          </button>
                          <button
                            className="s-ghost"
                            onClick={() => csvInputRef.current?.click()}
                            disabled={modelBusy || !selectedModel.available}
                          >Upload CSV</button>
                          <input
                            ref={csvInputRef}
                            type="file"
                            accept=".csv,text/csv"
                            onChange={uploadModelCsv}
                            style={{ display: 'none' }}
                          />
                          <button className="s-primary" onClick={runModel} disabled={modelBusy || !selectedModel.available}>
                            {modelBusy ? 'Working…' : 'Run prediction'}
                          </button>
                        </div>
                      </div>

                      {selectedModel.classes.length > 0 && (
                        <div className="ml-classes">
                          {selectedModel.classes.map(label => <span key={label}>{label}</span>)}
                        </div>
                      )}

                      <label className="s-field ml-input">
                        <span>Feature vector · {selectedModel.input_dim} numbers</span>
                        <textarea
                          className="ml-textarea"
                          value={modelInput}
                          onChange={event => setModelInput(event.target.value)}
                          spellCheck={false}
                          placeholder={`Paste ${selectedModel.input_dim} numeric features, or use "Load sample vector".`}
                        />
                      </label>
                      <div className="ml-count">
                        {parsedFeatures.length} / {selectedModel.input_dim} values parsed
                      </div>

                      {modelNote && <p className="ml-note">{modelNote}</p>}
                      {modelResult && <ModelResult result={modelResult} />}
                    </div>
                  )}
                </>
              )}
            </section>
          </>
        )}
      </div>
    </main>
  )
}

function CoverageMap({ map, sensors = [] }) {
  const points = map?.grid_points || []
  const values = map?.rssi_values || []

  if (!points.length) {
    return (
      <div className="s-empty">
        <b>No map data yet</b>
        <p>Add an ESP32 sensor and let it send a reading — the first point appears here automatically.</p>
      </div>
    )
  }

  const xs = points.map(point => point[0]).concat(sensors.map(sensor => sensor.x_coordinate))
  const ys = points.map(point => point[1]).concat(sensors.map(sensor => sensor.y_coordinate))
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs)
  const minY = Math.min(...ys)
  const maxY = Math.max(...ys)
  const spanX = Math.max(maxX - minX, 1)
  const spanY = Math.max(maxY - minY, 1)
  const step = map?.grid_size || 1

  return (
    <div className="cm-canvas" style={{ aspectRatio: `${spanX} / ${spanY}` }}>
      {points.map((point, index) => (
        <i
          key={`${point[0]}-${point[1]}-${index}`}
          className="cm-cell"
          style={{
            left: `${((point[0] - minX) / spanX) * 100}%`,
            top: `${((point[1] - minY) / spanY) * 100}%`,
            width: `${(step / spanX) * 100}%`,
            height: `${(step / spanY) * 100}%`,
            background: rssiColor(values[index]),
          }}
          title={`${point[0]}, ${point[1]} m · ${values[index] != null ? Math.round(values[index]) : '—'} dBm`}
        />
      ))}
      {sensors.map(sensor => (
        <span
          key={sensor.id}
          className={`cm-pin ${sensor.online ? 'on' : ''}`}
          style={{
            left: `${((sensor.x_coordinate - minX) / spanX) * 100}%`,
            top: `${((sensor.y_coordinate - minY) / spanY) * 100}%`,
          }}
          title={`${sensor.name} · ${sensor.last_rssi != null ? `${Math.round(sensor.last_rssi)} dBm` : 'no readings yet'}`}
        >
          <i />
          <em>{sensor.name}</em>
        </span>
      ))}
    </div>
  )
}

function ModelResult({ result }) {
  const predictions = result.predictions || []
  const first = predictions[0]
  const isClassification = result.task === 'classification'

  return (
    <div className="ml-result">
      <div className="ml-result-head">
        <b>{result.count} prediction{result.count === 1 ? '' : 's'}</b>
        <span>{result.latency_ms} ms · {result.model}</span>
      </div>

      {first && isClassification && (
        <div className="ml-top">
          <div>
            <span className="ml-label">Predicted class</span>
            <strong>{first.label}</strong>
          </div>
          <div>
            <span className="ml-label">Confidence</span>
            <strong>{first.confidence != null ? `${(first.confidence * 100).toFixed(1)}%` : '—'}</strong>
          </div>
        </div>
      )}

      {first && !isClassification && (
        <div className="ml-outputs">
          {Object.entries(first.outputs || {}).map(([name, value]) => (
            <div key={name}><span>{name}</span><b>{value}</b></div>
          ))}
        </div>
      )}

      {first && isClassification && Object.keys(first.probabilities || {}).length > 0 && (
        <div className="ml-probs">
          {Object.entries(first.probabilities).slice(0, 10).map(([label, probability]) => (
            <div className="ml-prob" key={label}>
              <span>{label}</span>
              <div className="ml-bar"><i style={{ width: `${Math.max(1, probability * 100)}%` }} /></div>
              <b>{(probability * 100).toFixed(1)}%</b>
            </div>
          ))}
        </div>
      )}

      {predictions.length > 1 && (
        <div className="ml-batch">
          <span className="ml-label">Batch results</span>
          {predictions.slice(0, 15).map((prediction, index) => (
            <div key={index} className="ml-batch-row">
              <span>#{index + 1}</span>
              <b>
                {isClassification
                  ? `${prediction.label}${prediction.confidence != null ? ` · ${(prediction.confidence * 100).toFixed(1)}%` : ''}`
                  : Object.entries(prediction.outputs || {}).map(([name, value]) => `${name} ${value}`).join(' · ')}
              </b>
            </div>
          ))}
          {predictions.length > 15 && <p className="s-muted">Showing 15 of {predictions.length}.</p>}
        </div>
      )}

      {result.error_count > 0 && (
        <p className="ml-note bad">
          {result.error_count} row(s) skipped · {result.errors?.[0]?.error}
        </p>
      )}
    </div>
  )
}

function parseFeatureVector(text) {
  return String(text || '')
    .split(/[\s,;]+/)
    .filter(Boolean)
    .map(Number)
    .filter(Number.isFinite)
}
