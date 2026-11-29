"""Copy the supplied model bundle into models/supplied and pin it by checksum.

The 447 MB of joblibs are not committed (see .gitignore); this script copies them
from the local bundle and writes ``models/SUPPLIED_MODELS.sha256`` so every later
result can be tied to the exact artifacts that were inspected.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import PROJECT_ROOT, get_config  # noqa: E402

LOG = logging.getLogger("airtrace.copy_models")
DEFAULT_SOURCE = Path("E:/Airtrace/AirTrace_Complete_Models_v2/models")
MANIFEST = PROJECT_ROOT / "models" / "SUPPLIED_MODELS.sha256"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_bundle(source: Path, destination: Path) -> list[Path]:
    if not source.is_dir():
        raise SystemExit(f"supplied model bundle not found: {source}")
    destination.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for artifact in sorted(source.rglob("*.joblib")):
        target = destination / artifact.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(artifact, target)
        copied.append(target)
        LOG.info("copied %s -> %s", artifact, target)
    return copied


def write_manifest(files: list[Path], manifest: Path) -> None:
    lines = [f"{sha256(path)}  {path.relative_to(PROJECT_ROOT).as_posix()}" for path in files]
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args()

    config = get_config()
    destination = config.paths.resolve(config.paths.models_supplied)
    files = copy_bundle(args.source, destination)
    if not files:
        raise SystemExit(f"no .joblib artifacts under {args.source}")
    write_manifest(files, MANIFEST)
    print(f"copied {len(files)} artifacts into {destination}")
    print(f"wrote {MANIFEST.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
