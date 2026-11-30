"""Run every M4 evaluation on recorded sessions and write a report.

    python tools/evaluate.py --data data/raw --sealed 2026-12-01-cell07 \\
        --presence-calibration 2026-12-01-empty-101500

Writes ``reports/m4_evaluation.md`` and a JSON twin. Every section names its
baseline and the sessions it used; a section that cannot be computed says why
instead of being omitted, because a missing result is a finding too.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.capture import StateEntry, room_state_conflicts  # noqa: E402
from backend.config import get_config  # noqa: E402
from backend.dataset import cell_samples, window_samples  # noqa: E402
from backend.evaluate import (  # noqa: E402
    evaluate_mode_a,
    evaluate_mode_c,
    evaluate_presence,
    presence_trace,
)
from backend.provenance import ProvenanceError, describe_for_report, require_measured  # noqa: E402
from backend.sessions import Session, discover_sessions  # noqa: E402


def usable(sessions: list[Session]) -> list[Session]:
    kept: list[Session] = []
    for session in sessions:
        if session.warnings:
            print(f"skip {session.id}: {'; '.join(session.warnings)}", flush=True)
            continue
        kept.append(session)
    return kept


def md_mode_a(result: dict[str, Any]) -> str:
    loco = result["loco"]
    block = result["block"]
    lines = [
        "### Mode A - signal-strength map",
        "",
        "| split | folds | model MAE (dB) | mean baseline (dB) | IDW baseline (dB) |",
        "|---|---|---|---|---|",
        f"| leave-one-cell-out | {loco['folds']} | {loco['model']['mae_db']:.2f} | "
        f"{loco['mean_baseline']['mae_db']:.2f} | {loco['idw_baseline']['mae_db']:.2f} |",
        f"| corner block | {block['folds']} | {block['model']['mae_db']:.2f} | "
        f"{block['mean_baseline']['mae_db']:.2f} | {block['idw_baseline']['mae_db']:.2f} |",
        "",
    ]
    if loco["cells_beaten_by_baseline"]:
        lines.append(
            "Cells where a baseline is as good or better: "
            + ", ".join(str(cell) for cell in loco["cells_beaten_by_baseline"])
            + ". These are reported as-is; they are the honest dead zones."
        )
        lines.append("")
    lines.append(f"The block hold-out removed cells {block['held_out_cells']}.")
    return "\n".join(lines) + "\n"


def md_mode_c(result: dict[str, Any]) -> str:
    ci = result["bootstrap_ci"]
    interval = (
        f"{ci['low']:.3f}..{ci['high']:.3f} ({ci['level']:.0%}, {ci['sessions']} sessions)"
        if ci["reported"]
        else f"not reported - {ci['reason']}"
    )
    labels = result["confusion"]["labels"]
    header = "| true \\ predicted | " + " | ".join(labels) + " |"
    separator = "|---" * (len(labels) + 1) + "|"
    rows = [
        "| " + labels[row] + " | " + " | ".join(str(value) for value in values) + " |"
        for row, values in enumerate(result["confusion"]["matrix"])
    ]
    return "\n".join(
        [
            "### Mode C - zone classification",
            "",
            f"Sealed test session: `{result['sealed_session']}` (never used for tuning).",
            "",
            f"- accuracy **{result['accuracy']:.3f}**",
            f"- majority-class baseline **{result['majority_baseline']:.3f}** "
            f"(always predict `{result['majority_label']}`)",
            f"- macro F1 {result['macro_f1']:.3f} over {result['windows']} windows",
            f"- bootstrap 95% interval across sessions: {interval}",
            "",
            header,
            separator,
            *rows,
            "",
        ]
    )


def md_presence(result: dict[str, Any]) -> str:
    fpr = result["false_positive_rate_per_hour"]
    latency = result["detection_latency_s"]
    return "\n".join(
        [
            "### Presence",
            "",
            f"Threshold chosen on `{result['calibration_session']}` "
            f"({result['threshold']['threshold']:.3f}, from baseline "
            f"{result['threshold']['baseline']:.3f} + 3 x spread "
            f"{result['threshold']['spread']:.3f}).",
            "",
            f"- precision **{result['precision']:.3f}**, recall **{result['recall']:.3f}**",
            f"- false positives per hour of empty room: "
            f"{'n/a' if fpr is None else f'{fpr:.2f}'} "
            f"({result['false_positives']} of {result['empty_hours']:.3f} h)",
            f"- detection latency: {'n/a' if latency is None else f'{latency:.1f} s'}",
            f"- test sessions: {', '.join(result['test_sessions'])}",
            "",
            "A single link is most likely to look strong here. Read the empty-room "
            "false-positive rate before the recall.",
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    config = get_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=None)
    parser.add_argument("--sealed", default=None, help="session id kept out of Mode C tuning")
    parser.add_argument("--presence-calibration", default=None, help="empty session for threshold")
    parser.add_argument(
        "--out", type=Path, default=None, help="report path (default reports/m4_evaluation.md)"
    )
    args = parser.parse_args(argv)

    data_root = args.data or config.paths.resolve(config.paths.data_raw)
    sessions = discover_sessions(data_root)
    if not sessions:
        print(f"no sessions under {data_root}", file=sys.stderr)
        return 2
    kept = usable(sessions)
    if not kept:
        print("no usable sessions", file=sys.stderr)
        return 2

    frames = [frame for session in kept for frame in session.frames]
    provenance = describe_for_report(frames, context="M4 evaluation")
    try:
        require_measured(frames, context="evaluate")
    except ProvenanceError as error:
        print(f"{error}\n{provenance}", file=sys.stderr)
        return 2

    sections: list[str] = []
    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "provenance": provenance,
        "sessions": [session.id for session in kept],
    }

    state_conflicts = room_state_conflicts(
        [
            StateEntry(session.id, session.label.day, session.capture)
            for session in kept
            if session.label is not None
            and session.label.kind == "survey"
            and session.capture is not None
        ]
    )
    payload["room_state_conflicts"] = [conflict.message() for conflict in state_conflicts]
    if state_conflicts:
        sections.append(
            "### Capture consistency\n\n"
            + "\n".join(f"- {conflict.message()}" for conflict in state_conflicts)
            + "\n\nDoors or furniture changed inside one survey day. These sessions are two "
            "different rooms; do not pool them into one accuracy figure.\n"
        )
    else:
        sections.append(
            "### Capture consistency\n\nDoors and furniture are identical across the "
            "survey sessions of each day.\n"
        )

    cell_data = cell_samples(kept, config)
    if len({sample.cell for sample in cell_data}) >= 6:
        result = evaluate_mode_a(cell_data, config)
        payload["mode_a"] = result
        sections.append(md_mode_a(result))
    else:
        message = (
            f"Mode A not computed: {len({sample.cell for sample in cell_data})} surveyed cells, "
            "at least 6 are needed for the corner block."
        )
        payload["mode_a"] = {"error": message}
        sections.append(f"### Mode A - signal-strength map\n\n{message}\n")

    if args.sealed:
        sealed_sessions = [
            session
            for session in kept
            if session.id == args.sealed
            or (session.label is not None and session.label.day == args.sealed)
        ]
        sealed_ids = {session.id for session in sealed_sessions}
        train_sessions = [session for session in kept if session.id not in sealed_ids]
        if not sealed_sessions:
            payload["mode_c"] = {"error": f"sealed session {args.sealed!r} not found"}
            sections.append(
                f"### Mode C - zone classification\n\nSealed session {args.sealed!r} "
                "is not among the usable recordings.\n"
            )
        else:
            try:
                result = evaluate_mode_c(
                    window_samples(train_sessions, config),
                    window_samples(sealed_sessions, config),
                    config,
                    sealed_id=args.sealed,
                )
            except ValueError as error:
                payload["mode_c"] = {"error": str(error)}
                sections.append(f"### Mode C - zone classification\n\nNot computed: {error}\n")
            else:
                payload["mode_c"] = result
                sections.append(md_mode_c(result))
    else:
        message = "Mode C not computed: pass --sealed <session id>."
        payload["mode_c"] = {"error": message}
        sections.append(f"### Mode C - zone classification\n\n{message}\n")

    empty = [session for session in kept if session.label and session.label.kind == "empty"]
    occupied = [session for session in kept if session.label and session.label.kind == "occupied"]
    calibration_id = args.presence_calibration or (empty[0].id if empty else None)
    if calibration_id and empty and occupied:
        calibration_session = next(
            (session for session in kept if session.id == calibration_id), None
        )
        if calibration_session is None:
            payload["presence"] = {"error": f"calibration session {calibration_id!r} not found"}
            sections.append(
                "### Presence\n\nCalibration session "
                f"{calibration_id!r} is not among the usable recordings.\n"
            )
        else:
            calibration = presence_trace(calibration_session, config)
            try:
                result = evaluate_presence(
                    calibration,
                    [
                        trace
                        for trace in (presence_trace(session, config) for session in empty)
                        if trace.session_id != calibration.session_id
                    ],
                    [presence_trace(session, config) for session in occupied],
                    sigma=config.presence.onset_sigma,
                )
            except ValueError as error:
                payload["presence"] = {"error": str(error)}
                sections.append(f"### Presence\n\nNot computed: {error}\n")
            else:
                payload["presence"] = result
                sections.append(md_presence(result))
    else:
        message = (
            "Presence not computed: needs at least one empty and one occupied session "
            "(tools/collect_data.py --plan presence)."
        )
        payload["presence"] = {"error": message}
        sections.append(f"### Presence\n\n{message}\n")

    out = args.out or (config.paths.resolve(config.paths.reports) / "m4_evaluation.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "# AirTrace M4 evaluation\n\n"
        f"{provenance}\n\n"
        f"Sessions: {', '.join(session.id for session in kept)}\n\n" + "\n".join(sections),
        encoding="utf-8",
    )
    out.with_suffix(".json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"provenance: {provenance}")
    print(f"report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
