// Small canvas charts: an RSSI strip chart over 60 s and a CSI amplitude waterfall.
const RSSI_WINDOW_MS = 60000;

export class RssiChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.samples = [];
  }

  push(tsIso, rssi) {
    const stamp = Date.parse(tsIso);
    if (Number.isFinite(stamp) && typeof rssi === "number") {
      this.samples.push({ t: stamp, rssi });
    }
    const cutoff = Date.now() - RSSI_WINDOW_MS;
    this.samples = this.samples.filter((sample) => sample.t >= cutoff);
    this.draw();
  }

  draw() {
    const ctx = this.canvas.getContext("2d");
    const width = this.canvas.clientWidth || 320;
    const height = this.canvas.clientHeight || 90;
    if (this.canvas.width !== width) this.canvas.width = width;
    if (this.canvas.height !== height) this.canvas.height = height;

    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#0a1017";
    ctx.fillRect(0, 0, width, height);

    ctx.strokeStyle = "rgba(76,201,240,0.16)";
    ctx.lineWidth = 1;
    for (let i = 1; i < 4; i += 1) {
      const y = (height * i) / 4;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }

    if (this.samples.length < 2) {
      ctx.fillStyle = "#54657a";
      ctx.font = "12px sans-serif";
      ctx.fillText("waiting for samples…", 10, height / 2);
      return;
    }

    const values = this.samples.map((sample) => sample.rssi);
    const min = Math.min(-95, Math.min(...values) - 2);
    const max = Math.max(-30, Math.max(...values) + 2);
    const now = Date.now();
    const toX = (t) => width - ((now - t) / RSSI_WINDOW_MS) * width;
    const toY = (rssi) => height - ((rssi - min) / (max - min)) * height;

    ctx.strokeStyle = "#4cc9f0";
    ctx.lineWidth = 2;
    ctx.beginPath();
    this.samples.forEach((sample, index) => {
      const x = toX(sample.t);
      const y = toY(sample.rssi);
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.fillStyle = "#93a4b8";
    ctx.font = "11px sans-serif";
    ctx.fillText(`${Math.round(values[values.length - 1])} dBm`, 6, 14);
  }
}

export class Waterfall {
  constructor(canvas) {
    this.canvas = canvas;
  }

  draw(payload) {
    if (!payload || !payload.values?.length) return;
    const rows = payload.values.length;
    const cols = payload.values[0].length;
    if (!rows || !cols) return;

    const offscreen = document.createElement("canvas");
    offscreen.width = cols;
    offscreen.height = rows;
    const offCtx = offscreen.getContext("2d");
    const image = offCtx.createImageData(cols, rows);
    for (let row = 0; row < rows; row += 1) {
      for (let col = 0; col < cols; col += 1) {
        const value = Math.min(1, Math.max(0, payload.values[row][col] / 90));
        const offset = (row * cols + col) * 4;
        image.data[offset] = Math.round(255 * value);
        image.data[offset + 1] = Math.round(160 * value * value);
        image.data[offset + 2] = Math.round(90 * (1 - value));
        image.data[offset + 3] = 255;
      }
    }
    offCtx.putImageData(image, 0, 0);

    const ctx = this.canvas.getContext("2d");
    const width = this.canvas.clientWidth || 320;
    const height = this.canvas.clientHeight || 130;
    if (this.canvas.width !== width) this.canvas.width = width;
    if (this.canvas.height !== height) this.canvas.height = height;
    ctx.imageSmoothingEnabled = false;
    ctx.clearRect(0, 0, width, height);
    ctx.drawImage(offscreen, 0, 0, cols, rows, 0, 0, width, height);
  }
}
