"""Headless check that the dashboard actually renders and stays error-free.

Starts the simulator server on a loopback port, opens the dashboard in headless
Chromium, waits for real WebSocket snapshots, asserts that the 3D canvas drew and
that the console is clean, and saves screenshots (including one with the stale
overlay forced on) to ``reports/``.

Requires Playwright: ``pip install playwright && playwright install chromium``.
"""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import PROJECT_ROOT  # noqa: E402

REPORTS = PROJECT_ROOT / "reports"
DEFAULT_PORT = 8123


def free_port(start: int) -> int:
    for port in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError("no free port found")


def wait_for_http(url: str, timeout_s: float = 30.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            time.sleep(0.25)
    raise RuntimeError(f"server did not answer at {url}")


def pixel_spread(png_bytes: bytes) -> float:
    """Standard deviation of the greyscale viewport, to catch a blank canvas."""
    import io

    import numpy as np
    from PIL import Image

    image = Image.open(io.BytesIO(png_bytes)).convert("L")
    return float(np.asarray(image).std())


def post_json(url: str, payload: dict) -> None:
    request = urllib.request.Request(
        url,
        data=__import__("json").dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5.0):
        pass


def run(port: int, headful: bool) -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "playwright is not installed: pip install playwright && playwright install chromium",
            file=sys.stderr,
        )
        return 2

    REPORTS.mkdir(parents=True, exist_ok=True)
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "backend.main",
            "--simulate",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=PROJECT_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    failures: list[str] = []
    try:
        wait_for_http(f"http://127.0.0.1:{port}/api/health")
        with sync_playwright() as playwright:
            # Software WebGL: current Chrome refuses a real GPU in headless mode
            # and needs this flag before it will rasterise a WebGL canvas.
            browser = playwright.chromium.launch(
                headless=not headful,
                args=["--enable-unsafe-swiftshader", "--use-gl=angle", "--use-angle=swiftshader"],
            )
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            console_errors: list[str] = []
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda error: console_errors.append(str(error)))

            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            page.wait_for_function(
                "() => window.__airtrace && window.__airtrace.messages >= 3", timeout=30_000
            )

            state = page.evaluate("() => window.__airtrace")
            print(f"snapshots received: {state['messages']}")
            print(f"source: {state['source']} mode: {state['mode']}")
            print(f"heatmap present: {state['hasHeatmap']} alerts: {state['alertCount']}")

            if state["source"] != "simulated":
                failures.append(f"expected the simulated source, got {state['source']}")
            if not state["hasHeatmap"]:
                failures.append("the heatmap is missing from the payload")
            if state["alertCount"] < 1:
                failures.append("no alerts in the simulated evil-twin scenario")

            # The scene must have constructed (renderer + first frame) and the
            # WebGL failure panel must stay hidden. Asking the canvas for a
            # context here would create one and hide a real failure.
            drew = page.evaluate(
                """() => {
                    const canvas = document.getElementById('scene');
                    const error = document.getElementById('webgl-error');
                    return Boolean(
                        window.__airtrace &&
                        window.__airtrace.sceneReady &&
                        canvas &&
                        !canvas.hidden &&
                        canvas.width > 0 &&
                        canvas.height > 0 &&
                        error &&
                        error.hidden
                    );
                }"""
            )
            if not drew:
                failures.append("the three.js scene did not initialise (see #webgl-error)")

            canvas_size = state.get("canvasSize") or [0, 0]
            print(f"canvas drawing buffer: {canvas_size[0]}x{canvas_size[1]}")
            print(f"draw calls: {state.get('drawCalls')} triangles: {state.get('triangles')}")
            if not state.get("drawCalls"):
                failures.append("the renderer submitted no draw calls")
            if canvas_size[0] < 200 or canvas_size[1] < 200:
                failures.append(f"renderer buffer is too small: {canvas_size}")

            # First establish whether this browser can rasterise WebGL at all,
            # otherwise a blank buffer says nothing about our scene.
            probe = page.evaluate(
                """() => {
                    const canvas = document.createElement('canvas');
                    canvas.width = 32;
                    canvas.height = 32;
                    const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
                    if (!gl) return 'no-context';
                    gl.clearColor(1, 0, 0, 1);
                    gl.clear(gl.COLOR_BUFFER_BIT);
                    const pixel = new Uint8Array(4);
                    gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
                    return Array.from(pixel).join(',');
                }"""
            )
            print(f"WebGL probe (clear to red): {probe}")
            if probe != "255,0,0,255":
                failures.append(f"this browser cannot rasterise WebGL (probe: {probe})")

            camera_state = page.evaluate(
                """() => {
                    const scene = window.__airtraceScene;
                    if (!scene) return null;
                    const nan = (array) =>
                        Array.from(array).some((value) => !Number.isFinite(value));
                    return {
                        position: scene.camera.position.toArray(),
                        target: scene.controls.target.toArray(),
                        aspect: scene.camera.aspect,
                        projectionNaN: nan(scene.camera.projectionMatrix.elements),
                        worldNaN: nan(scene.camera.matrixWorld.elements),
                        children: scene.scene.children.length,
                        visibleMeshes: scene.scene.children.filter((child) => child.visible).length,
                    };
                }"""
            )
            print(f"camera state: {camera_state}")

            # Read back real pixels from the drawing buffer: this proves the
            # scene rendered, independent of screenshot compositing.
            samples = page.evaluate(
                """() => {
                    const scene = window.__airtraceScene;
                    if (!scene) return null;
                    scene.renderer.render(scene.scene, scene.camera);
                    const gl = scene.renderer.getContext();
                    const width = gl.drawingBufferWidth;
                    const height = gl.drawingBufferHeight;
                    const points = [
                        [width * 0.5, height * 0.55],
                        [width * 0.3, height * 0.35],
                        [width * 0.7, height * 0.3],
                        [width * 0.5, height * 0.8],
                    ];
                    return points.map(([x, y]) => {
                        const pixel = new Uint8Array(4);
                        gl.readPixels(
                            Math.floor(x), Math.floor(y), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel
                        );
                        return [pixel[0], pixel[1], pixel[2]];
                    });
                }"""
            )
            print(f"drawing-buffer samples: {samples}")
            if not samples:
                failures.append("could not read pixels from the drawing buffer")
            elif len({tuple(sample) for sample in samples}) < 2:
                failures.append("the drawing buffer is a single flat colour")

            # A blank canvas would still pass every DOM check, so look at pixels.
            viewport_png = page.screenshot(clip={"x": 0, "y": 60, "width": 900, "height": 700})
            spread = pixel_spread(viewport_png)
            print(f"viewport pixel spread: {spread:.1f}")
            if spread < 6.0:
                failures.append(f"the 3D viewport looks blank (pixel spread {spread:.1f})")

            normal = REPORTS / "dashboard_m2.png"
            page.screenshot(path=str(normal))
            print(f"screenshot: {normal.relative_to(PROJECT_ROOT)}")

            # Force a dropout and wait past the stale threshold so the overlay is real.
            post_json(
                f"http://127.0.0.1:{port}/api/simulate/impairment",
                {"kind": "dropout", "seconds": 6},
            )
            page.wait_for_selector("#overlay-stale:not([hidden])", timeout=15_000)
            stale = REPORTS / "dashboard_m2_stale.png"
            page.screenshot(path=str(stale))
            print(f"screenshot: {stale.relative_to(PROJECT_ROOT)}")

            if console_errors:
                failures.extend(f"console error: {line}" for line in console_errors)

            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

    if failures:
        print("\nFAILED:", file=sys.stderr)
        for failure in failures:
            print(f" - {failure}", file=sys.stderr)
        return 1
    print("\nheadless dashboard check passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--headful", action="store_true", help="show the browser window")
    args = parser.parse_args(argv)
    port = args.port or free_port(DEFAULT_PORT)
    return run(port, args.headful)


if __name__ == "__main__":
    raise SystemExit(main())
