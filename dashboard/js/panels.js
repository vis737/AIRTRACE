// Panel rendering: everything in the right-hand column is updated from one snapshot.
const SEVERITY_LABEL = { info: "info", low: "low", medium: "medium", high: "high" };

const byId = (id) => document.getElementById(id);

export class Panels {
  constructor() {
    this.sortKey = "rssi";
    this.sortAscending = true;
    this.aps = [];
    this.acknowledged = new Set();

    document.querySelectorAll("[data-sort]").forEach((button) => {
      button.addEventListener("click", () => {
        const key = button.dataset.sort;
        if (this.sortKey === key) this.sortAscending = !this.sortAscending;
        else {
          this.sortKey = key;
          this.sortAscending = key === "ssid" || key === "bssid" || key === "security";
        }
        this.renderAps();
      });
    });
  }

  update(snapshot) {
    this.renderLink(snapshot.link);
    this.renderPresence(snapshot.presence, snapshot.health);
    this.renderActivity(snapshot.activity, snapshot.health);
    this.renderPosition(snapshot.position);
    this.renderDeadZones(snapshot.heatmap);
    this.renderAps(snapshot.aps);
    this.renderAlerts(snapshot.alerts);
    this.renderFooter(snapshot);
  }

  renderLink(link) {
    byId("metric-rssi").textContent = link.rssi === null ? "–" : Math.round(link.rssi);
    byId("metric-pps").textContent = link.pps.toFixed(0);
    byId("metric-loss").textContent = link.loss_pct.toFixed(1);
    byId("link-hint").textContent = `channel ${link.channel} · last frame ${Math.round(
      link.age_ms,
    )} ms ago`;
  }

  renderPresence(presence, health) {
    const pill = byId("presence-pill");
    const hint = byId("presence-hint");
    if (!health.calibrated) {
      pill.textContent = "calibrating";
      pill.className = "pill absent";
      hint.textContent = "keep the room empty so the baseline is real";
    } else if (presence.present) {
      pill.textContent = "present";
      pill.className = "pill present";
      hint.textContent = "CSI variation above the empty-room baseline";
    } else {
      pill.textContent = "empty";
      pill.className = "pill absent";
      hint.textContent = "no motion above the calibrated baseline";
    }
    byId("motion-fill").style.width = `${Math.round(presence.motion_score)}%`;
    byId("motion-score").textContent = Math.round(presence.motion_score);
  }

  renderActivity(activity, health) {
    byId("activity-label").textContent = activity.label ?? activity.status;
    byId("activity-reason").textContent =
      activity.reason ?? `model status: ${health.models.activity}`;
  }

  renderPosition(position) {
    const value = byId("position-value");
    const hint = byId("position-hint");
    if (!position) {
      value.textContent = "unavailable";
      hint.textContent =
        "no model trained on this room yet. Zone estimation only, single link, coarse.";
      return;
    }
    value.textContent = `zone ${position.zone} · ${position.x.toFixed(2)}, ${position.y.toFixed(
      2,
    )} m`;
    hint.textContent = `confidence ${Math.round(position.confidence * 100)}% · experimental, ${
      position.experimental ? "not a measurement-grade fix" : ""
    }`;
  }

  renderDeadZones(heatmap) {
    const list = byId("dead-zone-list");
    list.innerHTML = "";
    const zones = heatmap?.dead_zones ?? [];
    if (!zones.length) {
      const item = document.createElement("li");
      item.textContent = heatmap ? "no dead zones predicted" : "run a survey to predict coverage";
      list.appendChild(item);
      return;
    }
    zones.slice(0, 6).forEach((zone) => {
      const item = document.createElement("li");
      item.textContent = `cell (${zone.col}, ${zone.row}) ${zone.rssi.toFixed(0)} dBm — ${zone.advice}`;
      list.appendChild(item);
    });
  }

  renderAps(aps = []) {
    this.aps = aps;
    const rows = byId("ap-rows");
    rows.innerHTML = "";
    const sorted = [...aps].sort((a, b) => {
      const left = a[this.sortKey] ?? "";
      const right = b[this.sortKey] ?? "";
      const result = typeof left === "number" ? left - right : String(left).localeCompare(String(right));
      return this.sortAscending ? result : -result;
    });

    sorted.forEach((ap) => {
      const row = document.createElement("tr");
      const ssid = document.createElement("td");
      ssid.textContent = ap.ssid ?? "(hidden)";
      if (!ap.ssid) ssid.className = "open";
      const bssid = document.createElement("td");
      bssid.textContent = ap.bssid;
      const channel = document.createElement("td");
      channel.textContent = ap.channel;
      const security = document.createElement("td");
      security.textContent = ap.security;
      if (ap.security === "open") security.className = "open";
      const rssi = document.createElement("td");
      rssi.textContent = `${ap.rssi}`;
      row.append(ssid, bssid, channel, security, rssi);
      rows.appendChild(row);
    });
  }

  renderAlerts(alerts = []) {
    const list = byId("alert-list");
    list.innerHTML = "";
    if (!alerts.length) {
      const item = document.createElement("li");
      item.className = "alert alert-info";
      item.textContent = "no alerts";
      list.appendChild(item);
      return;
    }
    alerts.forEach((alert) => {
      const item = document.createElement("li");
      item.className = `alert alert-${alert.severity}`;

      const head = document.createElement("div");
      head.className = "alert-head";
      const title = document.createElement("span");
      title.textContent = `${SEVERITY_LABEL[alert.severity] ?? alert.severity} · ${alert.rule.replaceAll(
        "_",
        " ",
      )}`;
      head.appendChild(title);

      if (alert.acknowledged || this.acknowledged.has(alert.id)) {
        const done = document.createElement("span");
        done.className = "hint";
        done.textContent = "acknowledged";
        head.appendChild(done);
      } else {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "alert-ack";
        button.textContent = "ack";
        button.addEventListener("click", async () => {
          button.disabled = true;
          try {
            const response = await fetch("/api/alerts/ack", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id: alert.id }),
            });
            if (response.ok) this.acknowledged.add(alert.id);
          } finally {
            button.disabled = false;
          }
        });
        head.appendChild(button);
      }

      const evidence = document.createElement("div");
      evidence.textContent = alert.evidence;
      item.append(head, evidence);
      list.appendChild(item);
    });
  }

  renderFooter(snapshot) {
    const meta = byId("footer-meta");
    const scenario = snapshot.health.scenario ? ` · ${snapshot.health.scenario}` : "";
    const impairment = snapshot.health.impairment ? ` · impairment: ${snapshot.health.impairment}` : "";
    meta.textContent = `schema ${snapshot.schema_version} · mode ${snapshot.mode} · ${snapshot.source}${scenario}${impairment}`;
  }
}
