"""AirTrace entry point: ``python -m backend.main [--simulate]``.

Without ``--simulate`` the API and dashboard still start, but the frame source is
the (not yet wired) serial reader, so the UI shows the disconnected state. That is
deliberate: M3 adds ``serial_reader`` and the overlay is already honest.
"""

from __future__ import annotations

import argparse
import logging

import uvicorn

from backend.api import create_app
from backend.config import get_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the AirTrace API and dashboard")
    parser.add_argument("--simulate", action="store_true", help="generate simulated CSI")
    parser.add_argument("--host", default=None, help="bind address (default from config)")
    parser.add_argument("--port", type=int, default=None, help="port (default from config)")
    parser.add_argument("--log-level", default="info")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    config = get_config()
    app = create_app(config, simulate=args.simulate)
    host = args.host or config.api.host
    port = args.port or config.api.port
    if not args.simulate:
        logging.getLogger("airtrace").warning(
            "serial input arrives in M3; serving the disconnected state"
        )
    uvicorn.run(app, host=host, port=port, log_level=args.log_level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
