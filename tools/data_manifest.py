"""Pin every raw file by hash, and make a verified copy off the laptop.

``data/raw`` cannot be regenerated: it is the only copy of the measurements every
number in the project comes from. Three commands cover it:

    python tasks.py data-manifest                 # write data/raw/MANIFEST.sha256
    python tasks.py data-verify                   # recompute and compare
    python tasks.py data-backup D:/airtrace-raw   # copy, then verify the copy

The manifest is plain ``sha256sum`` text, so ``sha256sum -c MANIFEST.sha256`` also
works on any machine that has the data. A file added after the manifest was
written is reported as new but does not fail verification - only a missing or
changed file does. Nothing here deletes or repairs anything.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.config import get_config  # noqa: E402

MANIFEST_NAME = "MANIFEST.sha256"
CHUNK = 1 << 20


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def raw_files(root: Path) -> list[Path]:
    """Every recorded file, excluding the manifest itself and hidden files."""
    root = Path(root)
    manifest = root / MANIFEST_NAME
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path != manifest and not path.name.startswith(".")
    )


def write_manifest(root: Path, path: Path | None = None) -> tuple[Path, int]:
    """Write ``sha256  relative/path`` for every raw file; return (path, count)."""
    root = Path(root)
    files = raw_files(root)
    target = Path(path) if path is not None else root / MANIFEST_NAME
    lines = [f"{sha256_file(file)}  {file.relative_to(root).as_posix()}" for file in files]
    target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return target, len(files)


def parse_manifest(path: Path) -> dict[str, str]:
    """Read a ``sha256sum``-style manifest into ``{relative path: digest}``."""
    entries: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        if len(digest) != 64 or not name:
            raise ValueError(f"{path}: line is not 'sha256  path': {line!r}")
        entries[name] = digest
    return entries


def verify(root: Path, manifest_path: Path | None = None) -> dict:
    """Recompute hashes and report missing, changed and new files.

    ``ok`` is False only for a missing or changed file. A file recorded after the
    manifest was written is new data, not corruption, so it is reported separately.
    """
    root = Path(root)
    manifest_path = Path(manifest_path) if manifest_path is not None else root / MANIFEST_NAME
    expected = parse_manifest(manifest_path)
    actual = {file.relative_to(root).as_posix(): sha256_file(file) for file in raw_files(root)}
    missing = sorted(set(expected) - set(actual))
    changed = sorted(name for name in set(expected) & set(actual) if expected[name] != actual[name])
    extra = sorted(set(actual) - set(expected))
    return {
        "ok": not missing and not changed,
        "missing": missing,
        "changed": changed,
        "extra": extra,
        "files": len(expected),
        "manifest": str(manifest_path),
    }


def copy_verified(source: Path, destination: Path) -> dict:
    """Copy the raw tree to ``destination`` and verify the copy against the manifest.

    The destination must not exist or must be empty: merging two copies would make
    it impossible to say which file is the measurement.
    """
    source = Path(source)
    destination = Path(destination)
    manifest = source / MANIFEST_NAME
    if not manifest.is_file():
        raise FileNotFoundError(f"{manifest} is missing; write the manifest before copying")
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"{destination} is not empty; refusing to mix it with this copy")
    if destination.exists():
        destination.rmdir()
    shutil.copytree(source, destination)
    result = verify(destination, destination / MANIFEST_NAME)
    result["destination"] = str(destination)
    result["bytes"] = sum(path.stat().st_size for path in raw_files(destination))
    return result


def _print_verify(result: dict) -> None:
    print(f"manifest: {result['manifest']} ({result['files']} file(s))")
    if result["missing"]:
        print(f"missing ({len(result['missing'])}): {', '.join(result['missing'])}")
    if result["changed"]:
        print(f"changed ({len(result['changed'])}): {', '.join(result['changed'])}")
    if result["extra"]:
        print(
            f"new since the manifest ({len(result['extra'])}): "
            f"{', '.join(result['extra'])}; re-run the manifest step"
        )
    print("verify: OK" if result["ok"] else "verify: FAILED - the raw data does not match")


def main(argv: list[str] | None = None) -> int:
    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=None, help="session root (default data/raw)")
    parser.add_argument("--verify", action="store_true", help="recompute and compare")
    parser.add_argument(
        "--copy", type=Path, default=None, metavar="DEST", help="copy to DEST, then verify"
    )
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.data or config.paths.resolve(config.paths.data_raw)
    if not root.is_dir() or not raw_files(root):
        print(f"no raw files under {root}; record a session first", file=sys.stderr)
        return 2

    if args.copy is not None:
        try:
            result = copy_verified(root, args.copy)
        except (OSError, ValueError) as error:
            print(f"copy failed: {error}", file=sys.stderr)
            return 2
        _print_verify(result)
        print(f"\ncopied {result['bytes'] / 1e6:.1f} MB to {result['destination']}")
        print("this destination must be a different device from the laptop that recorded it")
        return 0 if result["ok"] else 1

    if args.verify:
        path = args.manifest or (root / MANIFEST_NAME)
        if not path.is_file():
            print(f"no manifest at {path}; run without --verify to write one", file=sys.stderr)
            return 2
        result = verify(root, path)
        _print_verify(result)
        return 0 if result["ok"] else 1

    target, count = write_manifest(root, args.manifest)
    print(f"wrote {target}: {count} file(s)")
    print("now copy it: python tasks.py data-backup <a path on another device>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
