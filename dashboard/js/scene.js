// three.js scene: a to-scale room, a floor heatmap, TX/RX markers and (when a
// model exists) an estimated-position marker with a trail and confidence ring.
import * as THREE from "three";
import { OrbitControls } from "../vendor/three/OrbitControls.js";
import { ROOM, RX, TX, toThree } from "./contracts.js";

const DB_MIN = -95;
const DB_MAX = -35;

export function colorFor(value, min = DB_MIN, max = DB_MAX) {
  const t = Math.min(1, Math.max(0, (value - min) / (max - min)));
  const stops = [
    [48, 18, 89],
    [31, 96, 141],
    [44, 158, 148],
    [126, 205, 96],
    [250, 226, 54],
  ];
  const scaled = t * (stops.length - 1);
  const index = Math.min(stops.length - 2, Math.floor(scaled));
  const local = scaled - index;
  const a = stops[index];
  const b = stops[index + 1];
  return a.map((channel, i) => Math.round(channel + (b[i] - channel) * local));
}

export function cssGradient(steps = 12) {
  const colors = [];
  for (let i = 0; i < steps; i += 1) {
    const [r, g, b] = colorFor(DB_MIN + ((DB_MAX - DB_MIN) * i) / (steps - 1));
    colors.push(`rgb(${r},${g},${b})`);
  }
  return `linear-gradient(90deg, ${colors.join(",")})`;
}

function labelSprite(text, color = "#e6edf5") {
  const canvas = document.createElement("canvas");
  canvas.width = 128;
  canvas.height = 64;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "rgba(10,16,23,0.72)";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = color;
  ctx.font = "bold 34px sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, canvas.width / 2, canvas.height / 2);
  const texture = new THREE.CanvasTexture(canvas);
  texture.needsUpdate = true;
  const material = new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false });
  const sprite = new THREE.Sprite(material);
  sprite.scale.set(0.7, 0.35, 1);
  return sprite;
}

export class RoomScene {
  constructor(canvas) {
    this.canvas = canvas;
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
    if (!this.renderer.getContext()) {
      throw new Error("no WebGL context");
    }
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x070a0e, 1);

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(50, 1, 0.05, 200);
    this.camera.position.set(ROOM.width * 0.95, ROOM.height * 1.85, ROOM.depth * 1.45);

    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.target.set(0, ROOM.height * 0.35, 0);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.maxPolarAngle = Math.PI * 0.49;
    this.controls.minDistance = 1.2;
    this.controls.maxDistance = Math.max(ROOM.width, ROOM.depth) * 4;
    this.controls.update();

    this._buildRoom();
    this._buildMarkers();
    this._buildHeatmap();
    this._buildPosition();

    this.axes = new THREE.AxesHelper(Math.max(ROOM.width, ROOM.depth) * 0.45);
    this.axes.position.set(-ROOM.width / 2, 0.01, -ROOM.depth / 2);
    this.axes.visible = false;
    this.scene.add(this.axes);

    this._resize();
    this._observer = new ResizeObserver(() => this._resize());
    this._observer.observe(canvas.parentElement ?? canvas);
    this._animate();
  }

  _buildRoom() {
    const ambient = new THREE.HemisphereLight(0xbfd8ff, 0x0a0f14, 1.1);
    this.scene.add(ambient);
    const key = new THREE.DirectionalLight(0xffffff, 1.2);
    key.position.set(ROOM.width, ROOM.height * 1.6, ROOM.depth);
    this.scene.add(key);

    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(ROOM.width, ROOM.depth),
      new THREE.MeshStandardMaterial({ color: 0x16212c, roughness: 0.95, metalness: 0.05 }),
    );
    floor.rotation.x = -Math.PI / 2;
    this.scene.add(floor);

    const grid = new THREE.GridHelper(
      Math.max(ROOM.width, ROOM.depth),
      Math.max(Math.round(ROOM.width), Math.round(ROOM.depth)),
      0x2c3d4f,
      0x1d2a37,
    );
    grid.position.y = 0.005;
    this.scene.add(grid);

    const shell = new THREE.LineSegments(
      new THREE.EdgesGeometry(new THREE.BoxGeometry(ROOM.width, ROOM.height, ROOM.depth)),
      new THREE.LineBasicMaterial({ color: 0x37536d }),
    );
    shell.position.y = ROOM.height / 2;
    this.scene.add(shell);
  }

  _buildMarkers() {
    const tx = toThree(TX.x, TX.y, TX.z);
    this.tx = new THREE.Mesh(
      new THREE.SphereGeometry(0.09, 20, 16),
      new THREE.MeshStandardMaterial({ color: 0xf4b942, emissive: 0x6b4a00 }),
    );
    this.tx.position.set(tx[0], tx[1], tx[2]);
    this.scene.add(this.tx);
    const txLabel = labelSprite("TX", "#f4b942");
    txLabel.position.set(tx[0], tx[1] + 0.3, tx[2]);
    this.scene.add(txLabel);

    const rx = toThree(RX.x, RX.y, RX.z);
    this.rx = new THREE.Mesh(
      new THREE.BoxGeometry(0.16, 0.1, 0.16),
      new THREE.MeshStandardMaterial({ color: 0x4cc9f0, emissive: 0x0b3a49 }),
    );
    this.rx.position.set(rx[0], rx[1], rx[2]);
    this.scene.add(this.rx);
    const rxLabel = labelSprite("RX", "#4cc9f0");
    rxLabel.position.set(rx[0], rx[1] + 0.3, rx[2]);
    this.scene.add(rxLabel);
  }

  _buildHeatmap() {
    this.heatCanvas = document.createElement("canvas");
    this.heatCanvas.width = 8;
    this.heatCanvas.height = 8;
    this.heatTexture = new THREE.CanvasTexture(this.heatCanvas);
    this.heatTexture.magFilter = THREE.LinearFilter;
    this.heatTexture.minFilter = THREE.LinearFilter;

    this.heatMesh = new THREE.Mesh(
      new THREE.PlaneGeometry(ROOM.width, ROOM.depth),
      new THREE.MeshBasicMaterial({
        map: this.heatTexture,
        transparent: true,
        opacity: 0.82,
      }),
    );
    this.heatMesh.rotation.x = -Math.PI / 2;
    this.heatMesh.position.y = 0.02;
    this.heatMesh.visible = false;
    this.scene.add(this.heatMesh);

    this.measuredPoints = new THREE.Points(
      new THREE.BufferGeometry(),
      new THREE.PointsMaterial({ color: 0xffffff, size: 0.07, sizeAttenuation: true }),
    );
    this.measuredPoints.position.y = 0.05;
    this.measuredPoints.visible = false;
    this.scene.add(this.measuredPoints);

    this.heatMode = "rssi";
    this._lastHeatSignature = "";
  }

  _buildPosition() {
    this.positionGroup = new THREE.Group();
    this.positionGroup.visible = false;

    const marker = new THREE.Mesh(
      new THREE.ConeGeometry(0.11, 0.26, 18),
      new THREE.MeshStandardMaterial({ color: 0x43d17c, emissive: 0x0d3a22 }),
    );
    marker.position.y = 0.14;
    this.positionGroup.add(marker);

    this.confidenceRing = new THREE.Mesh(
      new THREE.RingGeometry(0.2, 0.26, 32),
      new THREE.MeshBasicMaterial({ color: 0x43d17c, transparent: true, opacity: 0.6, side: THREE.DoubleSide }),
    );
    this.confidenceRing.rotation.x = -Math.PI / 2;
    this.confidenceRing.position.y = 0.03;
    this.positionGroup.add(this.confidenceRing);

    this.trail = new THREE.Line(
      new THREE.BufferGeometry(),
      new THREE.LineBasicMaterial({ color: 0x43d17c, transparent: true, opacity: 0.5 }),
    );
    this.trailPoints = [];
    this.scene.add(this.trail);
    this.scene.add(this.positionGroup);
  }

  setHeatmapMode(mode) {
    this.heatMode = mode;
    if (this._lastSnapshot) this.update(this._lastSnapshot);
  }

  toggleAxes() {
    this.axes.visible = !this.axes.visible;
    return this.axes.visible;
  }

  update(snapshot) {
    this._lastSnapshot = snapshot;
    this._updateHeatmap(snapshot.heatmap);
    this._updatePosition(snapshot.position);
  }

  _updateHeatmap(heatmap) {
    if (!heatmap || !heatmap.cells?.length) {
      this.heatMesh.visible = false;
      this.measuredPoints.visible = false;
      return;
    }
    const rows = heatmap.cells.length;
    const cols = heatmap.cells[0].length;
    const signature = `${this.heatMode}:${rows}x${cols}:${heatmap.cells[0][0]}:${heatmap.cells[rows - 1][cols - 1]}`;
    if (signature !== this._lastHeatSignature) {
      this._lastHeatSignature = signature;
      this.heatCanvas.width = cols;
      this.heatCanvas.height = rows;
      const ctx = this.heatCanvas.getContext("2d");
      const image = ctx.createImageData(cols, rows);
      for (let row = 0; row < rows; row += 1) {
        for (let col = 0; col < cols; col += 1) {
          const offset = (row * cols + col) * 4;
          let color;
          if (this.heatMode === "confidence") {
            const confidence = heatmap.confidence?.[row]?.[col] ?? 0;
            const value = Math.round(40 + confidence * 200);
            color = [value, value, value];
          } else {
            color = colorFor(heatmap.cells[row][col]);
          }
          image.data[offset] = color[0];
          image.data[offset + 1] = color[1];
          image.data[offset + 2] = color[2];
          image.data[offset + 3] = 235;
        }
      }
      ctx.putImageData(image, 0, 0);
      this.heatTexture.needsUpdate = true;
    }
    this.heatMesh.visible = true;

    const signaturePoints = heatmap.measured.map((row) => row.join("")).join("|");
    if (signaturePoints !== this._lastPointSignature) {
      this._lastPointSignature = signaturePoints;
      const positions = [];
      const cellW = ROOM.width / cols;
      const cellD = ROOM.depth / rows;
      heatmap.measured.forEach((row, rowIndex) => {
        row.forEach((isMeasured, colIndex) => {
          if (!isMeasured) return;
          const point = toThree((colIndex + 0.5) * cellW, (rowIndex + 0.5) * cellD, 0.05);
          positions.push(point[0], point[1], point[2]);
        });
      });
      this.measuredPoints.geometry.dispose();
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
      this.measuredPoints.geometry = geometry;
      this.measuredPoints.visible = positions.length > 0;
    }
  }

  _updatePosition(position) {
    if (!position) {
      this.positionGroup.visible = false;
      this.trail.visible = false;
      return;
    }
    const point = toThree(position.x, position.y, 0.1);
    this.positionGroup.position.set(point[0], point[1], point[2]);
    this.positionGroup.visible = true;
    const scale = 0.6 + position.confidence * 0.9;
    this.confidenceRing.scale.set(scale, scale, 1);

    this.trailPoints.push(new THREE.Vector3(point[0], 0.06, point[2]));
    if (this.trailPoints.length > 80) this.trailPoints.shift();
    this.trail.geometry.dispose();
    this.trail.geometry = new THREE.BufferGeometry().setFromPoints(this.trailPoints);
    this.trail.visible = this.trailPoints.length > 1;
  }

  _resize() {
    const parent = this.canvas.parentElement ?? this.canvas;
    const width = Math.max(1, parent.clientWidth);
    const height = Math.max(1, parent.clientHeight);
    this._width = width;
    this._height = height;
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
  }

  _animate() {
    this._frame = requestAnimationFrame(() => this._animate());

    // The first layout pass can run after construction, which leaves a 1x1
    // drawing buffer; re-check every frame so the room is actually drawn.
    const parent = this.canvas.parentElement ?? this.canvas;
    if (parent.clientWidth !== this._width || parent.clientHeight !== this._height) {
      this._resize();
    }

    this.controls.update();
    this.renderer.render(this.scene, this.camera);
  }
}
