"""Plot mean CSI amplitude per subcarrier from a recording.

This is the first real hardware check for the CSI geometry: the 12 subcarriers in
``NULL_SUBCARRIER_INDICES`` are DC and guard bins, so they must sit near zero while
the 52 used ones carry real amplitude. If the flat bins appear somewhere else, the
array ordering assumption in ``docs/CONTRACTS.md`` is wrong and this plot is the
evidence needed to correct the table.

Usage:
    python tools/plot_subcarriers.py data/raw/<session>
    python tools/plot_subcarriers.py data/raw/<session> --out reports/subcarriers.png
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402

from backend import contracts  # noqa: E402
from backend.config import PROJECT_ROOT  # noqa: E402
from backend.features import frame_amplitude  # noqa: E402
from tools.replay import load_frames  # noqa: E402

#: The null bins must average below this share of the used bins' mean amplitude.
#: A capture that fails it means the subcarrier table does not describe this board,
#: and every feature vector built from the recording is describing the wrong bins.
NULL_RATIO_LIMIT = 0.25


@dataclass(frozen=True)
class NullVerdict:
    """Whether the DC/guard bins are as flat as ``contracts.py`` claims."""

    passed: bool
    null_mean: float
    null_max: float
    used_mean: float
    used_min: float
    ratio: float
    message: str


def null_verdict(means: np.ndarray) -> NullVerdict:
    """Judge one capture's mean amplitude per subcarrier.

    One definition, used by the recorded-session plot and by the live bench report,
    so the two cannot disagree about the same capture.
    """
    means = np.asarray(means, dtype=float)
    if means.size != contracts.CSI_SUBCARRIERS:
        raise ValueError(f"expected {contracts.CSI_SUBCARRIERS} mean amplitudes, got {means.size}")
    nulls = means[list(contracts.NULL_SUBCARRIER_INDICES)]
    used = means[list(contracts.USED_SUBCARRIER_INDICES)]
    null_mean = float(nulls.mean())
    used_mean = float(used.mean())
    ratio = null_mean / used_mean if used_mean > 0 else float("inf")
    if used_mean <= 0:
        passed = False
        message = "every subcarrier is zero: no amplitude to judge, check the RX and TX"
    elif ratio < NULL_RATIO_LIMIT:
        passed = True
        message = (
            f"null bins flat: mean {null_mean:.2f} vs used {used_mean:.2f} "
            f"(ratio {ratio:.3f} < {NULL_RATIO_LIMIT})"
        )
    else:
        passed = False
        message = (
            f"null bins NOT flat: mean {null_mean:.2f} vs used {used_mean:.2f} "
            f"(ratio {ratio:.2f} >= {NULL_RATIO_LIMIT}); check LLTF_BIN_OFFSET / array order"
        )
    return NullVerdict(
        passed=passed,
        null_mean=null_mean,
        null_max=float(nulls.max()),
        used_mean=used_mean,
        used_min=float(used.min()),
        ratio=ratio,
        message=message,
    )


def mean_amplitude(directory: Path, limit: int | None = None) -> np.ndarray:
    frames, _, _ = load_frames(directory, as_source="replay")
    if limit is not None:
        frames = frames[:limit]
    if not frames:
        raise SystemExit(f"no CSI frames in {directory}")
    return np.vstack([frame_amplitude(frame, drop_null=False) for frame in frames]).mean(axis=0)


def report(means: np.ndarray) -> str:
    lines = ["index  bin  mean_amplitude  meaning"]
    for index, value in enumerate(means):
        bin_index = index - contracts.LLTF_BIN_OFFSET
        meaning = (
            "used"
            if index in contracts.USED_SUBCARRIER_INDICES
            else ("DC" if bin_index == 0 else "guard")
        )
        lines.append(f"{index:5d} {bin_index:4d}  {value:14.2f}  {meaning}")
    verdict = null_verdict(means)
    lines.append("")
    lines.append(f"null bins  mean {verdict.null_mean:.2f} max {verdict.null_max:.2f}")
    lines.append(f"used bins  mean {verdict.used_mean:.2f} min {verdict.used_min:.2f}")
    lines.append(
        "verdict: "
        + (
            "null bins look flat - table consistent with this capture"
            if verdict.passed
            else "null bins are NOT flat - check LLTF_BIN_OFFSET / array order"
        )
    )
    return "\n".join(lines)


def plot(means: np.ndarray, output: Path, title: str) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axis = plt.subplots(figsize=(11, 4.2))
    indexes = np.arange(means.size)
    axis.plot(indexes, means, marker="o", markersize=3, color="#4cc9f0", label="mean amplitude")
    nulls = list(contracts.NULL_SUBCARRIER_INDICES)
    axis.scatter(nulls, means[nulls], color="#ef476f", zorder=3, label="null / guard")
    for index in nulls:
        axis.axvspan(index - 0.5, index + 0.5, color="#ef476f", alpha=0.12)
    axis.set_title(title)
    axis.set_xlabel("CSI array index (bin = index - 32)")
    axis.set_ylabel("mean |H| (int8 units)")
    axis.grid(alpha=0.2)
    axis.legend(loc="upper right")
    figure.tight_layout()
    output.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output, dpi=130)
    plt.close(figure)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--limit", type=int, default=None, help="use the first N frames")
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "reports" / "subcarriers.png")
    parser.add_argument("--no-plot", action="store_true")
    args = parser.parse_args(argv)

    means = mean_amplitude(args.directory, args.limit)
    print(report(means))
    if not args.no_plot:
        plot(means, args.out, f"CSI subcarriers - {Path(args.directory).name}")
        print(f"\nplot: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
