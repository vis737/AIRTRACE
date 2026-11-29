# Supplied model contracts

The five artifacts in `models/supplied/` are **benchmark prototypes trained on
public datasets**, not models of this room. This document records what each one
declares about its input and output, and the decision taken for AirTrace: use it
through an honest adapter, keep it as a reference point, or retrain on our own
ESP32 data. A model is never fed features it was not trained on.

Regenerate the factual half with `python tasks.py inspect-models`; the decisions
below are made by hand and are not overwritten.

Manifest of the exact bytes inspected: `models/SUPPLIED_MODELS.sha256`
(the `.joblib` files themselves are not committed, see `.gitignore`).

<!-- BEGIN INSPECTION -->

Inspected with Python 3.12.10 and scikit-learn 1.6.1 on Windows.

| Artifact | Kind | Features in | Output | Classes / outputs | Pickled with | Load error |
|---|---|---|---|---|---|---|
| `lab3d/airtrace_localization_models.joblib` | regressor | 520 | 3 | not declared | not declared | none |
| `lab3d/airtrace_rssi_model.joblib` | regressor | 2 | 3 | not declared | not declared | none |
| `lofi_localization/airtrace_lofi_localization.joblib` | regressor | 64 | 2 | not declared | not declared | none |
| `person_presence/airtrace_presence_model.joblib` | pipeline | 1536 | 4 | 0, 1, 2, 3 | not declared | none |
| `rf_activity/airtrace_activity_model.joblib` | pipeline | 416 | 10 | 0, 1, 2, 3, 4, 5, ... (10 total) | not declared | none |

### Artifact detail

**`lab3d/airtrace_localization_models.joblib`**

- Structure: sklearn.ExtraTreesRegressor
- Non-default params: `max_depth=None`, `min_samples_leaf=1`, `n_estimators=200`
- ensemble_size: 200
- ensemble_member: sklearn.ExtraTreeRegressor
- feature_importances_len: 520

**`lab3d/airtrace_rssi_model.joblib`**

- Structure: model -> sklearn.ExtraTreesRegressor
- Non-default params: `max_depth=None`, `min_samples_leaf=1`, `n_estimators=200`
- bundle_keys: bssids, model
- ensemble_size: 200
- ensemble_member: sklearn.ExtraTreeRegressor
- feature_importances_len: 2
- bssids_len: 2
- bssids_sample: AA:BB:CC:DD:EE:01, AA:BB:CC:DD:EE:02

**`lofi_localization/airtrace_lofi_localization.joblib`**

- Structure: sklearn.ExtraTreesRegressor
- Non-default params: `max_depth=None`, `min_samples_leaf=1`, `n_estimators=200`
- ensemble_size: 200
- ensemble_member: sklearn.ExtraTreeRegressor
- feature_importances_len: 64

**`person_presence/airtrace_presence_model.joblib`**

- Structure: model -> sklearn.Pipeline; model -> imp -> sklearn.SimpleImputer; model -> sc -> sklearn.RobustScaler; model -> clf -> sklearn.VotingClassifier; label_encoder -> sklearn.LabelEncoder
- Non-default params: `voting='soft'`, `weights=None`
- bundle_keys: label_encoder, model, window_size
- window_size: 25

**`rf_activity/airtrace_activity_model.joblib`**

- Structure: model -> sklearn.Pipeline; model -> imp -> sklearn.SimpleImputer; model -> sc -> sklearn.RobustScaler; model -> clf -> sklearn.VotingClassifier; label_encoder -> sklearn.LabelEncoder
- Non-default params: `voting='soft'`, `weights=None`
- bundle_keys: label_encoder, model, window_size
- window_size: 30

<!-- END INSPECTION -->

## Notes on the inspection

* **"Pickled with" is `not declared` for all five artifacts.** scikit-learn no
  longer stores `_sklearn_version` inside fitted estimators, so the pickle
  version cannot be read back from the file. The bundle's own report/README says
  1.6.1, and 1.6.1 is the only version tried here that loads all five, which is
  why `requirements.txt` pins it. This is a compatibility pin, not proof of the
  training version.
* `person_presence` and `rf_activity` are bundles: `{model, label_encoder,
  window_size}`. Their `classes_` are `0..3` and `0..9`; the `LabelEncoder` was
  fitted on the string digits, so **readable class names (empty/moving/present,
  standing/walking/...) cannot be recovered from the artifacts**. Any UI label for
  those classes would be invented, so AirTrace reports the numeric class instead.
* `label_encoder` is what makes the reported class an index rather than a name.

## Decisions

| Model | Expected input (declared) | Can an ESP32 produce it? | Decision |
|---|---|---|---|
| `lab3d/airtrace_localization_models.joblib` | 520 floats: per-AP RSSI columns of the UJIIndoorLoc dataset, missing encoded as `+100` | **No.** One ESP-NOW link yields one RSSI, not 520 phone-observed APs. Padding 519 columns with the missing sentinel would produce a valid-looking but meaningless prediction. | **Reference only.** Baseline to quote (12.15 m, floor accuracy 0.78) and to compare against in the report. Never wired to live data. |
| `lab3d/airtrace_rssi_model.joblib` | 2 floats -> 3 unlabeled outputs, with `bssids = [AA:BB:CC:DD:EE:01, AA:BB:CC:DD:EE:02]` | **No.** The MACs are obvious placeholders and the two features have no documented meaning; the three outputs are unnamed, so nothing can be validated against them. | **Reference only (inspection artifact).** Kept to show what an early placeholder looks like; excluded from the model registry's usable set. |
| `lofi_localization/airtrace_lofi_localization.joblib` | 64 floats -> `(x, y)`; reported 0.0126 m mean error, R² 0.997 | **Partial, and not trusted.** 64 values could plausibly be 64 subcarrier amplitudes, but the artifact does not say what the 64 values are, how they were scaled, or how they were positioned. | **Reference only, with a leakage audit (M4).** 1.3 cm from Wi-Fi is not physically plausible; the number is treated as suspected train/test leakage until `tools/evaluate.py` reproduces or withdraws it. Not used for Mode C. |
| `person_presence/airtrace_presence_model.joblib` | 1536 floats = 24 statistics x 64 subcarriers over a 25-packet window | **No (shape mismatch).** 1536 is not divisible by 52, the number of used subcarriers, so the feature layout cannot be reconstructed for our null-dropped 52-subcarrier data. Our `FEATURE_VERSION 1` vector is 221 long. | **Reference only.** Mode B ships the rule-based baseline (empty-room calibration + variance threshold + hysteresis), which needs no training. Retrain only if labelled data is collected. |
| `rf_activity/airtrace_activity_model.joblib` | 416 floats = 52 used subcarriers x 8 statistics, 30-packet window, 10 classes | **Partial.** The arithmetic `416 = 52 x 8` is consistent with 8 per-subcarrier statistics on the 52 used subcarriers, which is exactly the geometry an ESP32 can produce. But the eight statistics are not documented and cannot be recovered from the pickle, so a matching vector is a guess. | **Reference only.** The dashboard reports activity as `unavailable` with this reason. Retrain on our data with `FEATURE_VERSION 1` if Mode B activity is wanted. |

## Why not "just reshape it"

A classifier trained on 52 x 8 features will happily accept any 416 numbers and
return a confident label. That is the failure mode this project must avoid: the
answer would look like a measurement and mean nothing. Adapters are therefore
allowed only where the feature definition is documented in the artifact, which is
true for none of the five supplied models.

## What replaces them

| Need | Supplied model | AirTrace path |
|---|---|---|
| Presence / motion (Mode B) | `person_presence` | Rule-based detector: empty-room baseline, adaptive threshold, hysteresis, motion score 0-100. No training, works from day one. |
| Activity labels | `rf_activity` | `unavailable` until a model trained on our features exists in `models/trained/`. |
| Coverage map (Mode A) | none | `tools/train_spatial.py` on collected cells: ExtraTrees vs kNN/IDW vs Gaussian process, leave-one-cell-out, reported in dB. |
| Zone localization (Mode C) | `lofi_localization`, `lab3d` | `tools/train_localization.py` on our sessions, grouped split, reported as zone accuracy and metres, labelled experimental. |

Every trained model is written to `models/trained/` with a `.json` sidecar
recording `feature_version`, `sklearn_version`, the room config, metrics, the
training session ids and the date. Inference refuses a sidecar whose
`feature_version` does not match `FEATURE_VERSION`.
