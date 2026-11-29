"""Generate dashboard/js/contracts.js from backend/contracts.py + config.yaml.

The dashboard has no build step, so its copy of the shared contract is generated
rather than hand-written. ``--check`` fails when the generated file is stale,
which the test suite enforces.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import contracts  # noqa: E402
from backend.config import PROJECT_ROOT, AppConfig, load_config  # noqa: E402

OUTPUT = PROJECT_ROOT / "dashboard" / "js" / "contracts.js"


def _num(value: float) -> str:
    """Render a float without a trailing .0 so the JS stays readable."""
    return repr(float(value))


def render_js(config: AppConfig) -> str:
    room = config.room
    nulls = ", ".join(str(i) for i in contracts.NULL_SUBCARRIER_INDICES)
    used = ", ".join(str(i) for i in contracts.USED_SUBCARRIER_INDICES)
    keys = ", ".join(f'"{key}"' for key in contracts.WS_TOP_LEVEL_KEYS)
    modes = ", ".join(f'"{mode}"' for mode in contracts.WS_MODES)
    sources = ", ".join(f'"{source}"' for source in contracts.WS_SOURCES)
    lines = [
        "// GENERATED FILE - do not edit.",
        "// Source of truth: backend/contracts.py + config.yaml.",
        "// Regenerate with: python tasks.py contracts",
        "",
        f"export const SCHEMA_VERSION = {contracts.WS_SCHEMA_VERSION};",
        f"export const FEATURE_VERSION = {contracts.FEATURE_VERSION};",
        f"export const FRAME_VERSION = {contracts.FRAME_VERSION};",
        "export const FRAME_MAGIC = [0xa5, 0x5a];",
        f"export const CSI_SUBCARRIERS = {contracts.CSI_SUBCARRIERS};",
        f"export const CSI_BYTES = {contracts.CSI_BYTES};",
        f"export const NULL_SUBCARRIER_INDICES = [{nulls}];",
        f"export const USED_SUBCARRIER_INDICES = [{used}];",
        f"export const WS_TOP_LEVEL_KEYS = [{keys}];",
        f"export const MODES = [{modes}];",
        f"export const SOURCES = [{sources}];",
        f"export const CHANNEL = {config.wifi.channel};",
        f"export const TX_RATE_HZ = {config.wifi.tx_rate_hz};",
        f"export const WS_HZ = {_num(config.api.ws_hz)};",
        "export const ROOM = {",
        f"  width: {_num(room.width_m)},",
        f"  depth: {_num(room.depth_m)},",
        f"  height: {_num(room.height_m)},",
        f"  gridCell: {_num(room.grid_cell_m)},",
        "};",
        "export const TX = {",
        f"  x: {_num(config.tx.x)}, y: {_num(config.tx.y)}, z: {_num(config.tx.z)},",
        "};",
        "export const RX = {",
        f"  x: {_num(config.rx.x)}, y: {_num(config.rx.y)}, z: {_num(config.rx.z)},",
        "};",
        f'export const POSITION_DISCLAIMER = "{contracts.POSITION_DISCLAIMER}";',
        f'export const SECURITY_DISCLAIMER = "{contracts.SECURITY_DISCLAIMER}";',
        "",
        "// Room (x, y, z) -> three.js Y-up. Mirrors contracts.room_to_three().",
        "export function toThree(x, y, z) {",
        "  return [x - ROOM.width / 2, z, y - ROOM.depth / 2];",
        "}",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the file is stale")
    args = parser.parse_args(argv)

    config = load_config()
    rendered = render_js(config)
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != rendered:
            print(f"stale: {OUTPUT.relative_to(PROJECT_ROOT)} - run python tasks.py contracts")
            return 1
        print("dashboard contract file is up to date")
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(rendered, encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
