"""Checksum gate tests: a tampered or unlisted artifact must never be unpickled."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend import model_loader
from backend.config import PROJECT_ROOT, get_config
from backend.model_loader import ModelIntegrityError, read_manifest, sha256_of, verify


def supplied_artifact() -> Path:
    config = get_config()
    artifacts = sorted(config.paths.resolve(config.paths.models_supplied).rglob("*.joblib"))
    if not artifacts:
        pytest.skip("supplied artifacts are not copied in (run: python tasks.py copy-models)")
    return artifacts[0]


def test_manifest_lists_every_artifact() -> None:
    manifest = read_manifest()
    assert len(manifest) >= 5
    assert all(len(digest) == 64 for digest in manifest.values())


def test_real_artifact_matches_its_digest() -> None:
    artifact = supplied_artifact()
    manifest = read_manifest()
    verify(artifact, manifest)
    relative = artifact.resolve().relative_to(PROJECT_ROOT).as_posix()
    assert manifest[relative] == sha256_of(artifact)


def test_tampered_artifact_is_refused(tmp_path: Path) -> None:
    artifact = supplied_artifact()
    relative = artifact.resolve().relative_to(PROJECT_ROOT).as_posix()
    manifest = tmp_path / "manifest.sha256"
    manifest.write_text(f"{'0' * 64}  {relative}\n", encoding="utf-8")
    with pytest.raises(ModelIntegrityError, match="checksum mismatch"):
        model_loader.load_supplied(artifact, manifest_path=manifest)


def test_unlisted_artifact_is_refused() -> None:
    artifact = supplied_artifact()
    with pytest.raises(ModelIntegrityError, match="not listed"):
        verify(artifact, {})


def test_missing_manifest_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ModelIntegrityError, match="no checksum manifest"):
        read_manifest(tmp_path / "missing.sha256")


def test_malformed_manifest_is_refused(tmp_path: Path) -> None:
    manifest = tmp_path / "broken.sha256"
    manifest.write_text("not-a-digest  some/file.joblib\n", encoding="utf-8")
    with pytest.raises(ModelIntegrityError, match="malformed"):
        read_manifest(manifest)
