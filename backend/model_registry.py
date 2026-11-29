"""Model registry: what exists, what it expects, and whether live data can use it.

The reasons here are the decisions argued in ``docs/MODEL_CONTRACTS.md``; they are
data so the API and the dashboard cannot drift from the document.
"""

from __future__ import annotations

import json
from pathlib import Path

from backend.config import AppConfig

SUPPLIED_MODELS: tuple[dict[str, object], ...] = (
    {
        "id": "lab3d_localization",
        "artifact": "lab3d/airtrace_localization_models.joblib",
        "task": "localization (UJIIndoorLoc)",
        "expected_input": "520 per-AP RSSI columns",
        "usable_for_live": False,
        "reason": "One ESP-NOW link yields one RSSI, not 520 phone-observed APs.",
    },
    {
        "id": "rssi_regression",
        "artifact": "lab3d/airtrace_rssi_model.joblib",
        "task": "rssi regression (placeholder)",
        "expected_input": "2 undocumented features",
        "usable_for_live": False,
        "reason": "Placeholder bundle (bssids AA:BB:CC:DD:EE:01/02); outputs are unlabeled.",
    },
    {
        "id": "lofi_localization",
        "artifact": "lofi_localization/airtrace_lofi_localization.joblib",
        "task": "localization (lofi)",
        "expected_input": "64 undocumented fingerprint values",
        "usable_for_live": False,
        "reason": "Reported 1.3 cm error is not physically plausible; under leakage audit.",
    },
    {
        "id": "person_presence",
        "artifact": "person_presence/airtrace_presence_model.joblib",
        "task": "presence classification",
        "expected_input": "1536 features (24 x 64), 25-frame window",
        "usable_for_live": False,
        "reason": "1536 is not divisible by our 52 used subcarriers; layout unrecoverable.",
    },
    {
        "id": "activity",
        "artifact": "rf_activity/airtrace_activity_model.joblib",
        "task": "10-class activity classification",
        "expected_input": "416 features (52 x 8), 30-frame window",
        "usable_for_live": False,
        "reason": "Geometry matches, but the eight statistics are undocumented; retrain.",
    },
)


def trained_models(config: AppConfig) -> list[dict[str, object]]:
    """Every trained model with a sidecar, newest first; broken sidecars are listed too."""
    directory = config.paths.resolve(config.paths.models_trained)
    entries: list[dict[str, object]] = []
    if not directory.is_dir():
        return entries
    for sidecar in sorted(directory.glob("*.json")):
        entry: dict[str, object] = {"sidecar": sidecar.name, "usable_for_live": True}
        try:
            payload = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            entry["usable_for_live"] = False
            entry["reason"] = f"unreadable sidecar: {error}"
            entries.append(entry)
            continue
        entry.update(payload)
        entries.append(entry)
    return entries


def registry(config: AppConfig) -> dict[str, object]:
    supplied = [dict(model) for model in SUPPLIED_MODELS]
    trained = trained_models(config)
    return {
        "supplied": supplied,
        "trained": trained,
        "any_usable_for_live": any(model["usable_for_live"] for model in trained),
        "feature_version": config.features.version,
    }


def sidecar_path(config: AppConfig, name: str) -> Path:
    return config.paths.resolve(config.paths.models_trained) / f"{name}.json"
