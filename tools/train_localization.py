"""Train the two localization models, and report what they are worth.

    python tools/train_localization.py --data data/raw --mode a
    python tools/train_localization.py --data data/raw --mode c --sealed 2026-12-01-cell07

Mode A is a signal-strength map: an RSSI per grid cell, interpolated everywhere.
Mode C is zone classification from feature v1 windows, scored on a session that was
sealed before any tuning. Simulated data is refused outright: these models may only
be trained on measured frames.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import ExtraTreesRegressor, HistGradientBoostingClassifier

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import contracts  # noqa: E402
from backend.capture import StateEntry, room_state_conflicts  # noqa: E402
from backend.config import get_config  # noqa: E402
from backend.dataset import cell_samples, window_samples  # noqa: E402
from backend.evaluate import (  # noqa: E402
    CLASSIFIER_MAX_ITER,
    evaluate_mode_a,
    evaluate_mode_c,
    select_min_samples_leaf,
)
from backend.provenance import describe_for_report, require_measured  # noqa: E402
from backend.sessions import Session, discover_sessions  # noqa: E402

SIDECAR_KEYS = ("name", "task", "target", "feature_version", "sessions", "metrics")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def sealed_sessions(sessions: list[Session], selector: str) -> list[Session]:
    """Sessions matching a session id or a whole day.

    A final test set has to contain more than one place to say anything about zone
    accuracy, so sealing a day (every session recorded that day) is the normal way to
    do it; sealing one cell is allowed but will refuse to report zone accuracy.
    """
    return [
        session
        for session in sessions
        if session.id == selector or (session.label is not None and session.label.day == selector)
    ]


def _room_state_conflicts(sessions: list[Session]):
    """Room-state changes inside one survey day, as printed warnings."""
    entries = [
        StateEntry(session.id, session.label.day, session.capture)
        for session in sessions
        if session.label is not None
        and session.label.kind == "survey"
        and session.capture is not None
    ]
    return room_state_conflicts(entries)


def usable(sessions: list[Session]) -> list[Session]:
    """Measured sessions whose protocol and label are complete and unflagged."""
    kept: list[Session] = []
    for session in sessions:
        if session.warnings:
            print(f"skip {session.id}: {'; '.join(session.warnings)}", flush=True)
            continue
        kept.append(session)
    return kept


def write_artifact(directory: Path, name: str, payload: dict, sidecar: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.joblib"
    joblib.dump(payload, path)
    (directory / f"{name}.json").write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
    return path


def train_mode_a(sessions: list[Session], config, out: Path, cells_per_side: int) -> int:
    samples = cell_samples(sessions, config)
    cells = sorted({sample.cell for sample in samples})
    if len(cells) < 6:
        print(
            f"mode A needs at least 6 surveyed cells (a 3x2 corner block plus neighbours), "
            f"have {len(cells)}; record more cells with tools/collect_data.py",
            file=sys.stderr,
        )
        return 1

    metrics = evaluate_mode_a(samples, config, cells_per_side=cells_per_side)
    print(f"mode A: {len(cells)} cells, {len(samples)} sessions")
    print(
        f"  leave-one-cell-out  MAE {metrics['loco']['model']['mae_db']:.2f} dB "
        f"(mean baseline {metrics['loco']['mean_baseline']['mae_db']:.2f}, "
        f"IDW {metrics['loco']['idw_baseline']['mae_db']:.2f})"
    )
    print(
        f"  corner block        MAE {metrics['block']['model']['mae_db']:.2f} dB "
        f"(mean baseline {metrics['block']['mean_baseline']['mae_db']:.2f}, "
        f"IDW {metrics['block']['idw_baseline']['mae_db']:.2f}), "
        f"cells {metrics['block']['held_out_cells']}"
    )
    if metrics["loco"]["cells_beaten_by_baseline"]:
        print(
            "  cells where a baseline is as good or better: "
            f"{metrics['loco']['cells_beaten_by_baseline']} (reported, not hidden)",
            flush=True,
        )

    model = ExtraTreesRegressor(
        n_estimators=config.spatial.n_estimators,
        random_state=config.spatial.random_state,
        min_samples_leaf=1,
        n_jobs=1,
    ).fit(
        np.asarray([[sample.x, sample.y] for sample in samples], dtype=float),
        np.asarray([sample.rssi for sample in samples], dtype=float),
    )
    path = write_artifact(
        out,
        "coverage_map",
        {
            "model": model,
            "cells": [
                {"cell": sample.cell, "x": sample.x, "y": sample.y, "rssi": sample.rssi}
                for sample in samples
            ],
            "feature_version": contracts.FEATURE_VERSION,
        },
        {
            "name": "coverage_map",
            "task": "mode A signal-strength map",
            "target": "rssi_dbm",
            "feature_version": contracts.FEATURE_VERSION,
            "created_at": now(),
            "sessions": sorted({sample.session_id for sample in samples}),
            "cells": cells,
            "metrics": metrics,
            "provenance": describe_for_report(
                [frame for session in sessions for frame in session.frames],
                context="train_localization mode A",
            ),
        },
    )
    print(f"  wrote {path}")
    return 0


def train_mode_c(sessions: list[Session], config, out: Path, sealed_id: str, bootstrap: int) -> int:
    test_sessions = sealed_sessions(sessions, sealed_id)
    test_ids = {session.id for session in test_sessions}
    train_sessions = [session for session in sessions if session.id not in test_ids]
    if not test_sessions:
        print(f"sealed session {sealed_id!r} is not among the usable recordings", file=sys.stderr)
        return 2
    if not train_sessions:
        print("nothing is left to train on once the sealed data is removed", file=sys.stderr)
        return 2

    train_samples = window_samples(train_sessions, config)
    test_samples = window_samples(test_sessions, config)
    zones = sorted({sample.zone for sample in train_samples if sample.zone})
    if len(zones) < 2:
        print(
            "mode C needs windows from at least two zones; record survey cells in "
            "different zones first",
            file=sys.stderr,
        )
        return 1

    # Chosen on the training sessions only: the sealed session is not an argument
    # here, so the leaf size cannot turn into a second, hidden test-set metric.
    leaf = select_min_samples_leaf(train_samples, config)
    if leaf["reason"]:
        print(f"  leaf size {leaf['chosen']} (fallback: {leaf['reason']})")
    else:
        scores = ", ".join(f"{name}: {value:.3f}" for name, value in leaf["scores"].items())
        print(f"  leaf size {leaf['chosen']} by {leaf['method']} (CV accuracy {scores})")

    try:
        metrics = evaluate_mode_c(
            train_samples,
            test_samples,
            config,
            sealed_id=sealed_id,
            bootstrap_iterations=bootstrap,
            min_leaf=int(leaf["chosen"]),
            min_leaf_selection=leaf,
        )
    except ValueError as error:
        print(f"mode C not trained: {error}", file=sys.stderr)
        return 2
    print(
        f"mode C: trained on {len({s.session_id for s in train_samples})} sessions, "
        f"tested on sealed {sealed_id} ({len(test_sessions)} sessions)"
    )
    print(
        f"  accuracy {metrics['accuracy']:.3f} vs majority baseline "
        f"{metrics['majority_baseline']:.3f} (zones {metrics['zones']})"
    )
    ci = metrics["bootstrap_ci"]
    if ci["reported"]:
        print(f"  bootstrap {ci['level']:.0%} CI {ci['low']:.3f}..{ci['high']:.3f}")
    else:
        print(f"  no interval reported: {ci['reason']}")

    classifier = HistGradientBoostingClassifier(
        max_iter=CLASSIFIER_MAX_ITER,
        min_samples_leaf=int(leaf["chosen"]),
        random_state=config.spatial.random_state,
    ).fit(
        np.vstack([sample.features for sample in train_samples]),
        [sample.zone for sample in train_samples],
    )
    path = write_artifact(
        out,
        "zone_classifier",
        {
            "model": classifier,
            "labels": zones,
            "feature_version": contracts.FEATURE_VERSION,
        },
        {
            "name": "zone_classifier",
            "task": "mode C zone classification",
            "target": "zone",
            "feature_version": contracts.FEATURE_VERSION,
            "created_at": now(),
            "sealed_session": sealed_id,
            "sealed_sessions": sorted(test_ids),
            "sessions": sorted({sample.session_id for sample in train_samples}),
            "metrics": metrics,
            "provenance": describe_for_report(
                [frame for session in train_sessions for frame in session.frames],
                context="train_localization mode C",
            ),
            "retrain_note": (
                "This model never saw the sealed session. To retrain on it, seal a new one."
            ),
        },
    )
    print(f"  wrote {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=None, help="session root (default data/raw)")
    parser.add_argument("--out", type=Path, default=None, help="default models/trained")
    parser.add_argument("--mode", choices=("a", "c", "all"), default="all")
    parser.add_argument("--sealed", default=None, help="session id never used for tuning (mode C)")
    parser.add_argument("--cells-per-side", type=int, default=2)
    parser.add_argument("--bootstrap", type=int, default=2000)
    args = parser.parse_args(argv)

    data_root = args.data or config.paths.resolve(config.paths.data_raw)
    out = args.out or config.paths.resolve(config.paths.models_trained)
    sessions = discover_sessions(data_root)
    if not sessions:
        print(
            f"no sessions under {data_root}; record some with tools/collect_data.py",
            file=sys.stderr,
        )
        return 2

    kept = usable(sessions)
    if not kept:
        reasons = "; ".join(f"{session.id}: {', '.join(session.warnings)}" for session in sessions)
        print(f"no usable sessions ({reasons})", file=sys.stderr)
        return 2

    for conflict in _room_state_conflicts(kept):
        print(f"WARNING: {conflict.message()}")
        print("  one survey must keep doors and furniture fixed; that change is geometry")

    frames = [frame for session in kept for frame in session.frames]
    try:
        require_measured(frames, context="train_localization")
    except Exception as error:  # ProvenanceError
        print(str(error), file=sys.stderr)
        return 2

    if args.mode == "c" and not args.sealed:
        print(
            "mode C requires --sealed <session id>: one session must be reserved for the "
            "final test before any tuning",
            file=sys.stderr,
        )
        return 2

    status = 0
    if args.mode in ("a", "all"):
        status |= train_mode_a(kept, config, out, args.cells_per_side)
    if args.mode in ("c", "all"):
        status |= train_mode_c(kept, config, out, args.sealed or "", args.bootstrap)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
