"""Cross-platform task runner (replaces a Makefile).

Works identically in Git Bash on Windows and on the Raspberry Pi:

    python tasks.py test
    python tasks.py lint
    python tasks.py fmt
    python tasks.py contracts
    python tasks.py copy-models
    python tasks.py inspect-models
    python tasks.py replay data/raw/<session>
    python tasks.py plot-subcarriers data/raw/<session>
    python tasks.py flash-tx --port COM5 --monitor
    python tasks.py flash-rx --port COM5
    python tasks.py bench-report --port COM5        # 30 s, one pass/fail table
    python tasks.py collect --port COM5 --plan grid ...   (see tools/collect_data.py)
    python tasks.py data-manifest                  # hash every file under data/raw
    python tasks.py data-verify                    # recompute and compare
    python tasks.py data-backup D:/airtrace-raw    # copy, then verify the copy
    python tasks.py train --data data/raw --mode all --sealed 2026-12-02
    python tasks.py evaluate --data data/raw --sealed 2026-12-02

``run-sim`` needs no hardware; ``run`` opens the RX board through
``backend/serial_reader.py`` and waits for a HELLO record before trusting it.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence

from backend.config import PROJECT_ROOT


def run(command: Sequence[str]) -> int:
    print(f"$ {' '.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=PROJECT_ROOT, check=False)
    return completed.returncode


COMMANDS: dict[str, list[list[str]]] = {
    "test": [[sys.executable, "-m", "pytest", "-q"]],
    "lint": [
        [sys.executable, "-m", "ruff", "check", "."],
        [sys.executable, "-m", "ruff", "format", "--check", "."],
    ],
    "fmt": [
        [sys.executable, "-m", "ruff", "format", "."],
        [sys.executable, "-m", "ruff", "check", "--fix", "."],
    ],
    "contracts": [[sys.executable, "tools/gen_contracts.py"]],
    "check-contracts": [[sys.executable, "tools/gen_contracts.py", "--check"]],
    "copy-models": [[sys.executable, "tools/copy_supplied_models.py"]],
    "inspect-models": [[sys.executable, "tools/inspect_models.py"]],
    "run": [[sys.executable, "-m", "backend.main"]],
    "run-sim": [[sys.executable, "-m", "backend.main", "--simulate"]],
    "browser-check": [[sys.executable, "tools/browser_check.py"]],
    "replay": [[sys.executable, "tools/replay.py"]],
    "plot-subcarriers": [[sys.executable, "tools/plot_subcarriers.py"]],
    "flash-tx": [[sys.executable, "tools/flash_firmware.py", "--target", "tx"]],
    "flash-rx": [[sys.executable, "tools/flash_firmware.py", "--target", "rx"]],
    "bench-report": [[sys.executable, "tools/bench_report.py"]],
    "collect": [[sys.executable, "tools/collect_data.py"]],
    "data-manifest": [[sys.executable, "tools/data_manifest.py"]],
    "data-verify": [[sys.executable, "tools/data_manifest.py", "--verify"]],
    "data-backup": [[sys.executable, "tools/data_manifest.py", "--copy"]],
    "train": [[sys.executable, "tools/train_localization.py"]],
    "evaluate": [[sys.executable, "tools/evaluate.py"]],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=sorted(COMMANDS))
    parser.add_argument("args", nargs=argparse.REMAINDER, help="passed to the task")
    args = parser.parse_args(argv)

    for command in COMMANDS[args.task]:
        code = run([*command, *args.args])
        if code != 0:
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
