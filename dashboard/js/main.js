// Entry point: socket -> scene + panels + charts, plus stale/disconnected overlays.
import { LiveSocket } from "./net.js";
import { Panels } from "./panels.js";
import { RssiChart, Waterfall } from "./charts.js";
import { RoomScene, cssGradient } from "./scene.js";
import { POSITION_DISCLAIMER, SCHEMA_VERSION } from "./contracts.js";

const STALE_AFTER_MS = 3000;
const DISCONNECTED_AFTER_MS = 3000;

const byId = (id) => document.getElementById(id);
const state = { lastMessage: 0, snapshot: null, messages: 0, errors: 0 };

byId("footer-disclaimer").textContent = POSITION_DISCLAIMER;
byId("footer-meta").textContent = `schema ${SCHEMA_VERSION}`;
byId("legend-bar").style.background = cssGradient();

let scene = null;
try {
  scene = new RoomScene(byId("scene"));
} catch (error) {
  console.error("WebGL initialisation failed", error);
  byId("webgl-error").hidden = false;
  byId("scene").hidden = true;
}
const sceneReady = Boolean(scene);
if (scene) window.__airtraceScene = scene; // diagnostics for tools/browser_check.py

const panels = new Panels();
const rssiChart = new RssiChart(byId("chart-rssi"));
const waterfall = new Waterfall(byId("chart-waterfall"));

function setSourceBadge(source) {
  const badge = byId("source-badge");
  badge.className = `badge badge-${source}`;
  badge.textContent = source.toUpperCase();
}

function setOverlays(socketStatus) {
  const now = Date.now();
  const stale = byId("overlay-stale");
  const disconnected = byId("overlay-disconnected");
  const silence = now - state.lastMessage;

  if (socketStatus !== "open" && silence > DISCONNECTED_AFTER_MS) {
    disconnected.hidden = false;
    stale.hidden = true;
    return;
  }
  disconnected.hidden = true;

  const age = state.snapshot?.link?.age_ms ?? 0;
  if (age > STALE_AFTER_MS) {
    stale.hidden = false;
    byId("stale-detail").textContent = `last frame ${(age / 1000).toFixed(1)} s ago`;
  } else {
    stale.hidden = true;
  }
}

function applySnapshot(snapshot) {
  state.snapshot = snapshot;
  state.messages += 1;
  setSourceBadge(snapshot.source);
  panels.update(snapshot);
  rssiChart.push(snapshot.ts, snapshot.link.rssi);
  waterfall.draw(snapshot.waterfall);
  scene?.update(snapshot);

  document.querySelectorAll("[data-mode]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.mode === snapshot.mode));
  });
  setOverlays(socket.status);
  window.__airtrace = {
    messages: state.messages,
    errors: state.errors,
    source: snapshot.source,
    mode: snapshot.mode,
    hasHeatmap: Boolean(snapshot.heatmap),
    alertCount: snapshot.alerts.length,
    lastTs: snapshot.ts,
    sceneReady,
    webglErrorVisible: !byId("webgl-error").hidden,
    canvasSize: [byId("scene").width, byId("scene").height],
    drawCalls: scene?.renderer?.info?.render?.calls ?? 0,
    triangles: scene?.renderer?.info?.render?.triangles ?? 0,
  };
}

const socket = new LiveSocket({
  onSnapshot: applySnapshot,
  onStatus: (status) => {
    if (status !== "open") setOverlays(status);
  },
  onError: (error) => {
    state.errors += 1;
    console.error("snapshot error", error);
  },
});

document.querySelectorAll("[data-mode]").forEach((button) => {
  button.addEventListener("click", async () => {
    const mode = button.dataset.mode;
    try {
      await fetch("/api/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
    } catch (error) {
      console.error("mode switch failed", error);
    }
  });
});

byId("axes-toggle").addEventListener("click", (event) => {
  const visible = scene?.toggleAxes() ?? false;
  event.currentTarget.setAttribute("aria-pressed", String(visible));
});

byId("confidence-toggle").addEventListener("click", (event) => {
  const button = event.currentTarget;
  const showConfidence = button.getAttribute("aria-pressed") !== "true";
  button.setAttribute("aria-pressed", String(showConfidence));
  const mode = showConfidence ? "confidence" : "rssi";
  scene?.setHeatmapMode(mode);
  byId("legend-title").textContent = showConfidence ? "Confidence" : "RSSI";
  byId("legend-bar").style.background = showConfidence
    ? "linear-gradient(90deg,#222,#eee)"
    : cssGradient();
  byId("legend-min").textContent = showConfidence ? "0" : "-90";
  byId("legend-max").textContent = showConfidence ? "1" : "-40";
});

setInterval(() => setOverlays(socket.status), 1000);
socket.connect();
