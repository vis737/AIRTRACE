# M4 requirements (collection, training, evaluation)

**Status: implemented, never run on measured data.** The tools and the evaluation
logic exist and are tested on constructed sessions; with no hardware data recorded
yet, every number they can produce is a property of a fixture. See the deviations at
the end for the two places where implementation differs from the first draft.

## 1. One capture protocol, saved in every session

Every session's `meta.json` gains a `capture` block:

```json
"capture": {
  "tx":        {"x": 0.5, "y": 0.5, "z": 1.2, "orientation": "vertical"},
  "rx":        {"x": 3.0, "y": 2.5, "z": 1.0, "orientation": "vertical"},
  "doors":     "closed",
  "furniture": "desk at south wall, two chairs",
  "person":    "absent",
  "notes":     ""
}
```

Rules that the collector must enforce or warn about:

* The RX **height and orientation are fixed for the whole survey**. Moving them
  between cells trains the model on how the board was held, not on the room.
* The TX position is written down per session and never inferred.
* A cell is only valid if nobody moved in the room while it was recorded.
* **Doors and furniture are compared within a day.** Before the next cell the
  collector compares the protocol with every session already recorded that day and
  warns when they differ; the conflict is written into the new session's warnings,
  so training skips a mixed-state survey instead of pooling two rooms. Different
  days may legitimately differ - that is what the sealed day measures.

## 2. Static-capture variance check

During a "static" capture the collector watches the presence motion score and the
per-subcarrier temporal variance. If motion is high, the cell is flagged
(`"warnings": ["motion during static capture"]`) and the operator is told to
re-record it. A flagged cell may be kept for analysis but must be excluded from
training by default.

## 3. Mode A evaluation (coverage map)

* **Leave-one-cell-out** cross-validation: every cell is predicted by a model that
  never saw it.
* **Spatial block hold-out**: a whole corner (2×2 cells) is removed at once. Random
  hold-out flatters the result because neighbouring cells are correlated, so this is
  the honest number.
* Errors are reported in **dB** against two baselines: global mean RSSI and
  nearest-cell (inverse-distance) interpolation.
* A cell that cannot be predicted better than the baseline is reported as such; the
  dashboard's "dead zone" advice uses the measured value, not a model fantasy.

## 4. Mode C evaluation (zone localization)

* **One session is sealed**: it is recorded, checksummed and never used for tuning,
  feature choice or threshold setting. It is opened once, at the end.
* Report **zone accuracy next to the majority-class baseline** (predicting the most
  frequent zone), plus the confusion matrix.
* Confidence interval from **bootstrapping across sessions**, not across windows: two
  windows from the same session are not independent samples.
* The position remains `experimental: true` and is a zone, never a point.

## 5. Presence detector evaluation

* Record labelled **empty** and **occupied** sessions (several of each, ideally on
  different days).
* Choose `onset_sigma` / `release_sigma` / `baseline_seconds` on one session, then
  test on a different one. Reporting the threshold's own session is not a result.
* Report precision, recall, false-positive rate per hour of empty room, and detection
  latency, with the empty-room false-positive rate stated first — a single link is
  most likely to look strong here, so it gets measured properly.

## 6. Collection plan

| Step | Effort | Notes |
|---|---|---|
| 1.0 m grid survey, 30 cells × 30 s | ~15 min | the default plan in `config.yaml` |
| repeat on a second day | ~15 min | same protocol, different session |
| second pass on the training day | ~15 min | `--tag -pass2`; the label's day stays the same |
| two empty-room sessions | 2 × 15 min | false positives per hour need hours, not minutes |
| refine to 0.5 m | only if time allows | 6×5 → 12×10 = 120 cells |

The ordered plan, including which sessions to record on which day and what each
result may claim, is `docs/DATA_DAYS.md`.

Prerequisite for all of it: `docs/HARDWARE_CHECKLIST.md` step 5 (subcarrier plot)
must pass. If the null bins are not where the table says, the feature code is
describing the wrong subcarriers and any model trained on that data is worthless.

## Deviations from the first draft

1. **The sealed unit may be a day.** Sessions are recorded per cell, so sealing one
   cell leaves a single zone and zone accuracy is undefined. `--sealed` therefore
   accepts either a session id or a day (`--sealed 2026-12-02` seals every session
   recorded that day). With one cell sealed, the tool refuses to report accuracy
   instead of reporting 1.0 from one class.
2. **The zone classifier's `min_samples_leaf` is chosen by cross-validation.** Five
   candidates (2, 5, 10, 20, 40) are scored with 5-fold CV grouped by **training
   session**, and the best leaf is used for the final fit; ties go to the larger,
   more regularised leaf. The sealed sessions are not an argument to the selector,
   so the choice cannot quietly become a second test-set tuning step. The old fixed
   `CLASSIFIER_MIN_LEAF = 2` survives only as the fallback when there are fewer than
   two training sessions or two zones; sklearn's default of 20 would flatten a small
   survey into "always predict the majority zone". The chosen value and every CV
   score are written to the model sidecar under `metrics.min_leaf_selection`.
3. **Zone accuracy is `unavailable` below six surveyed cells**: the corner block
   hold-out needs a real 2x2 corner plus neighbours to extrapolate from.
4. **A second grid pass needs `--tag`.** Session ids are `<day>-cell<NN>`, so
   `tools/collect_data.py --tag -pass2` records `<day>-pass2-cell<NN>` while the
   label's `day` stays the same. The sealed unit is still the whole day.

## Already in place from M3

* `backend/recorder.py` writes an exclusive session with `source`, firmware version,
  room and wifi config, frame counts and sequence range.
* `tools/replay.py` and `tools/plot_subcarriers.py` operate on a session directory.
* `backend/features.py` implements the frozen feature v1 vector; anything trained in
  M4 records `FEATURE_VERSION`.
* `backend/provenance.py` refuses metrics derived from simulated frames.
