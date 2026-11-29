"""Load every supplied model artifact and record what it actually expects.

The point of this tool is to stop guesswork: for each joblib we record the type,
the declared input width, the declared output, the classes, the sklearn version
that pickled it, and any load error. It writes the factual table into
``docs/MODEL_CONTRACTS.md`` between the inspection markers and prints a summary.

It never feeds data to a model. Whether a model can accept live ESP32 features is
a judgement recorded by hand in the same document, because only a human can
accept the consequences of that call.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sklearn  # noqa: E402

from backend.config import PROJECT_ROOT, get_config  # noqa: E402
from backend.model_loader import ModelIntegrityError, load_supplied  # noqa: E402

DOC_PATH = PROJECT_ROOT / "docs" / "MODEL_CONTRACTS.md"
BEGIN = "<!-- BEGIN INSPECTION -->"
END = "<!-- END INSPECTION -->"

_INTERESTING_PARAMS = (
    "n_estimators",
    "max_depth",
    "min_samples_leaf",
    "kernel",
    "weights",
    "algorithm",
    "n_neighbors",
    "C",
    "voting",
    "max_iter",
    "alpha",
)


@dataclass
class ModelInfo:
    """Everything the artifact itself declares about its contract."""

    path: str
    kind: str = "unknown"
    sklearn_pickle_version: str | None = None
    n_features_in: int | None = None
    feature_names: list[str] | None = None
    output_dim: int | None = None
    classes: list[str] | None = None
    params: dict[str, Any] = field(default_factory=dict)
    structure: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    traceback: str | None = None


def _type_name(obj: Any) -> str:
    cls = type(obj)
    return f"{cls.__module__.split('.')[0]}.{cls.__name__}"


def _params(obj: Any) -> dict[str, Any]:
    if not hasattr(obj, "get_params"):
        return {}
    try:
        raw = obj.get_params(deep=False)
    except Exception:  # noqa: BLE001 - third-party estimators may raise
        return {}
    picked: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _INTERESTING_PARAMS:
            picked[key] = value
    return picked


def _describe_estimator(obj: Any, info: ModelInfo, prefix: str = "") -> None:
    info.structure.append(f"{prefix}{_type_name(obj)}")

    version = getattr(obj, "__dict__", {}).get("_sklearn_version")
    if version is not None and info.sklearn_pickle_version is None:
        info.sklearn_pickle_version = str(version)

    n_features = getattr(obj, "n_features_in_", None)
    if n_features is not None and info.n_features_in is None:
        info.n_features_in = int(n_features)

    names = getattr(obj, "feature_names_in_", None)
    if names is not None and info.feature_names is None:
        info.feature_names = [str(name) for name in names]

    classes = getattr(obj, "classes_", None)
    if classes is not None and info.classes is None:
        info.classes = [str(cls) for cls in classes]
        info.output_dim = len(info.classes)
        info.kind = "classifier"

    n_outputs = getattr(obj, "n_outputs_", None)
    if n_outputs is not None and info.output_dim is None:
        info.output_dim = int(n_outputs)
        info.kind = "regressor"

    for key, value in _params(obj).items():
        info.params.setdefault(key, value)

    steps = getattr(obj, "steps", None)
    if steps is not None:
        info.kind = "pipeline"
        for name, step in steps:
            _describe_estimator(step, info, prefix=f"{prefix}{name} -> ")

    estimators = getattr(obj, "estimators_", None)
    if isinstance(estimators, (list, tuple)) and estimators and info.kind != "pipeline":
        info.extra["ensemble_size"] = len(estimators)
        info.extra["ensemble_member"] = _type_name(estimators[0])

    importances = getattr(obj, "feature_importances_", None)
    if importances is not None:
        info.extra["feature_importances_len"] = int(len(importances))


def inspect_artifact(path: Path) -> ModelInfo:
    info = ModelInfo(path=path.as_posix())
    try:
        # Checksum first: joblib.load unpickles, so a tampered artifact is refused
        # before its code can run.
        loaded = load_supplied(path)
    except ModelIntegrityError as exc:
        info.error = f"integrity: {exc}"
        return info
    except Exception as exc:  # noqa: BLE001 - load errors are the point
        info.error = f"{type(exc).__name__}: {exc}"
        info.traceback = traceback.format_exc(limit=4)
        return info

    if isinstance(loaded, dict):
        info.kind = "bundle"
        info.extra["bundle_keys"] = sorted(str(key) for key in loaded)
        for key, value in loaded.items():
            if hasattr(value, "get_params") or hasattr(value, "steps"):
                _describe_estimator(value, info, prefix=f"{key} -> ")
            elif isinstance(value, (int, float, str, bool)):
                info.extra[key] = value
            elif isinstance(value, (list, tuple)):
                info.extra[f"{key}_len"] = len(value)
                if value:
                    info.extra[f"{key}_sample"] = [str(item) for item in value[:6]]
        return info

    _describe_estimator(loaded, info)
    return info


def _fmt(value: Any) -> str:
    if value is None:
        return "not declared"
    if isinstance(value, list):
        if not value:
            return "[]"
        shown = ", ".join(value[:6])
        suffix = "" if len(value) <= 6 else f", ... ({len(value)} total)"
        return f"{shown}{suffix}"
    return str(value)


def render_inspection(infos: list[ModelInfo]) -> str:
    lines = [
        BEGIN,
        "",
        f"Inspected with Python {platform.python_version()} and "
        f"scikit-learn {sklearn.__version__} on {platform.system()}.",
        "",
        "| Artifact | Kind | Features in | Output | Classes / outputs |"
        " Pickled with | Load error |",
        "|---|---|---|---|---|---|---|",
    ]
    for info in infos:
        name = info.path.split("models/supplied/", 1)[-1]
        lines.append(
            f"| `{name}` | {info.kind} | {_fmt(info.n_features_in)} | "
            f"{_fmt(info.output_dim)} | {_fmt(info.classes)} | "
            f"{_fmt(info.sklearn_pickle_version)} | {info.error or 'none'} |"
        )
    lines.append("")
    lines.append("### Artifact detail")
    lines.append("")
    for info in infos:
        name = info.path.split("models/supplied/", 1)[-1]
        lines.append(f"**`{name}`**")
        lines.append("")
        if info.error:
            lines.append(f"- Load error: `{info.error}`")
        if info.structure:
            lines.append(f"- Structure: {'; '.join(info.structure)}")
        if info.feature_names:
            lines.append(f"- `feature_names_in_`: {_fmt(info.feature_names)}")
        if info.params:
            rendered = ", ".join(f"`{key}={value!r}`" for key, value in info.params.items())
            lines.append(f"- Non-default params: {rendered}")
        for key, value in info.extra.items():
            lines.append(f"- {key}: {_fmt(value) if not isinstance(value, str) else value}")
        lines.append("")
    lines.append(END)
    return "\n".join(lines)


def write_document(infos: list[ModelInfo], doc_path: Path) -> None:
    generated = render_inspection(infos)
    if doc_path.exists():
        text = doc_path.read_text(encoding="utf-8")
        if BEGIN in text and END in text:
            head, rest = text.split(BEGIN, 1)
            _, tail = rest.split(END, 1)
            text = f"{head}{generated}{tail}"
        else:
            text = f"{text.rstrip()}\n\n{generated}\n"
        doc_path.write_text(text, encoding="utf-8")
        return
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(f"# Supplied model contracts\n\n{generated}\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument("--no-write", action="store_true", help="do not touch the document")
    args = parser.parse_args(argv)

    config = get_config()
    models_dir = config.paths.resolve(config.paths.models_supplied)
    artifacts = sorted(models_dir.rglob("*.joblib"))
    if not artifacts:
        print(
            f"no artifacts under {models_dir}\nrun: python tools/copy_supplied_models.py",
            file=sys.stderr,
        )
        return 2

    infos = [inspect_artifact(path) for path in artifacts]
    if args.json:
        print(json.dumps([info.__dict__ for info in infos], indent=2, default=str))
    else:
        print(render_inspection(infos))

    if not args.no_write:
        write_document(infos, DOC_PATH)
        print(f"\nwrote {DOC_PATH.relative_to(PROJECT_ROOT)}", file=sys.stderr)

    failures = [info for info in infos if info.error]
    print(
        f"{len(infos)} artifacts inspected, {len(failures)} failed to load",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
