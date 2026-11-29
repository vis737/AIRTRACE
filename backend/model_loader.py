"""Checksum-gated loading for the supplied artifacts.

``joblib.load`` unpickles, which executes code from the file. The supplied bundle
came from elsewhere, so nothing is loaded until its SHA256 matches
``models/SUPPLIED_MODELS.sha256``; a mismatch is a hard refusal, not a warning.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import joblib

from backend.config import PROJECT_ROOT

MANIFEST_PATH = PROJECT_ROOT / "models" / "SUPPLIED_MODELS.sha256"


class ModelIntegrityError(RuntimeError):
    """Raised when an artifact is missing from or disagrees with the manifest."""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(manifest: Path = MANIFEST_PATH) -> dict[str, str]:
    """Map project-relative path -> expected sha256."""
    if not manifest.is_file():
        raise ModelIntegrityError(
            f"no checksum manifest at {manifest}; run: python tools/copy_supplied_models.py"
        )
    entries: dict[str, str] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        digest, _, relative = line.partition("  ")
        if len(digest) != 64 or not relative:
            raise ModelIntegrityError(f"malformed manifest line: {line!r}")
        entries[relative] = digest.lower()
    return entries


def verify(path: Path, manifest: dict[str, str]) -> None:
    """Refuse unless ``path`` is listed in the manifest with a matching digest."""
    try:
        relative = path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError as error:  # outside the project entirely
        raise ModelIntegrityError(f"{path} is outside the project root") from error

    expected = manifest.get(relative)
    if expected is None:
        raise ModelIntegrityError(f"{relative} is not listed in SUPPLIED_MODELS.sha256")
    actual = sha256_of(path)
    if actual != expected:
        raise ModelIntegrityError(
            f"checksum mismatch for {relative}: expected {expected}, got {actual}"
        )


def load_supplied(
    path: Path,
    *,
    manifest_path: Path = MANIFEST_PATH,
) -> Any:
    """Verify then load one supplied artifact."""
    verify(path, read_manifest(manifest_path))
    return joblib.load(path)
