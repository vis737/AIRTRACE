# Data days

**Status: plan. Nothing in this file has been recorded yet**, so no number here is a
measurement. Every command is the one already implemented in `tools/collect_data.py`
and `tools/bench_report.py`.

Training on day 1 and testing on day 2 is the harshest honest test this project can
run. One link, one antenna, a room that is never quite the same two days in a row.
If Mode C lands near the majority baseline, that is a legitimate result for a mini
project - as long as it is shown next to the baseline and explained.

## 0. Before day 1 (about 30 minutes, no capture yet)

1. **Bench report passes.** `python tasks.py bench-report --port COM5` must print
   `overall: PASS`, including the null-subcarrier row. Copy that table into the bench
   log (`docs/HARDWARE_CHECKLIST.md`); a survey captured on a link that fails it is
   wasted.
2. **Measure the room, not the drawing.** `config.yaml` `room.width_m`,
   `room.depth_m` are what you measure with a tape. The 30 cell centres follow from
   them (`grid_cell_m: 1.0`), and the collector prints each centre as it goes, e.g.
   `[1/30] cell 0 at (0.5, 0.5) zone A1`. Tape those centres on the floor and write
   the cell index on the tape. Do not invent a second coordinate system in code.
3. **TX on a fixed shelf.** Write down its exact position and height. It stays there
   for both days; it is the geometry every fingerprint is measured against.
4. **RX on a stand at one fixed height**, with a taped arrow showing which way it
   points. Change the height or rotate the board between cells and the model learns
   your handling, not the room.
5. **Room state written down**: doors (`open` / `closed` / `mixed`) and furniture as
   one fixed string (`"desk at south wall, two chairs"`). The collector compares
   these with every session already recorded that day and warns before the next
   cell, but it can only compare what was written down.
6. **A backup destination ready**: a USB stick or another machine, empty, that is
   not the laptop. `data/raw` cannot be regenerated.

## 1. Day 1 - training

Roughly 45-50 minutes of capture, plus walking between cells.

| Step | Command sketch | Time |
|---|---|---|
| Grid pass 1 | `--plan grid --seconds 30 --day 2026-12-01` | ~15 min |
| Grid pass 2, later in the day | same, `--tag -pass2` | ~15 min |
| Empty room 1 | `--plan presence --kind empty --seconds 900 --tag -empty1` | 15 min |
| Empty room 2 | same, `--tag -empty2` | 15 min |
| Walking | `--plan presence --kind occupied --seconds 300 --tag -walk` | 5 min |
| Sitting | same, `--tag -sit` | 5 min |
| Standing still | same, `--tag -stand` | 5 min |

Both grid passes reuse the same tape and the same protocol; the `--tag` only keeps
the session ids apart (`2026-12-01-pass2-cell07`), while the label's `day` stays
`2026-12-01`, so the whole day is still one training unit.

```bash
python tools/collect_data.py --port COM5 --plan grid --seconds 30 --day 2026-12-01 \
    --tx-x 0.5 --tx-y 0.5 --tx-z 1.2 --rx-x 3.0 --rx-y 2.5 --rx-z 1.1 \
    --doors closed --furniture "desk at south wall, two chairs" \
    --notes "operator standing 1 m behind the RX, same spot every cell"
```

Rules that make the numbers mean something:

* **Nobody moves during a cell.** The static check flags a capture whose variability
  peaks at 2.5x its own quiet floor, and a flagged cell is skipped by training. If it
  fires, re-record the cell: a person walking through is the room changing, not signal.
* **Stand at the same offset from the RX for every cell**, and write that offset in
  `--notes`. Your body is part of the radio environment; moving it between cells is
  the same mistake as moving the receiver.
* **Two empty-room sessions of 15+ minutes each**, not one of five. False positives
  per hour from five minutes of data means nothing; the evaluation reports
  `false_positive_rate_per_hour` and needs the hours.
* A second empty session matters for a second reason: the presence threshold must be
  chosen on one session and tested on another.

Before you leave the room, back it up:

```bash
python tasks.py data-manifest
python tasks.py data-verify
python tasks.py data-backup D:/airtrace-raw     # a path on the other device
```

`data-backup` copies, then re-hashes the copy and fails if a single byte differs.

## 2. Day 2 - sealed

One grid pass, one 15-minute empty session, and the three occupied sessions again
(walking, sitting, standing still). Same tape, same TX shelf, same RX height and
arrow. Doors and furniture may differ *from day 1* - that is what makes it a real
test - but not within the day.

```bash
python tools/collect_data.py --port COM5 --plan grid --seconds 30 --day 2026-12-02 \
    --tx-x 0.5 --tx-y 0.5 --tx-z 1.2 --rx-x 3.0 --rx-y 2.5 --rx-z 1.1 \
    --doors closed --furniture "desk at south wall, two chairs"
```

**Do not look at the results until the day is finished and backed up.** Concretely:
no `tasks.py train` and no `tasks.py evaluate` with `--sealed 2026-12-02` until then,
and no feature, threshold or leaf-size change afterwards. Mode C is honest only if
the sealed day had no influence on any choice. If you do look early and then change
something, the day is no longer sealed - say so in the report.

The sealed unit is the **day**: `--sealed 2026-12-02` reserves every session with
that label, so zone accuracy has more than one zone to be wrong about.

## 3. Then evaluate, once

```bash
python tools/train_localization.py --data data/raw --mode all --sealed 2026-12-02
python tools/evaluate.py --data data/raw --sealed 2026-12-02 \
    --presence-calibration 2026-12-01-empty1-<time>
```

What each result can and cannot say:

* **Mode A (coverage map)** - leave-one-cell-out and a whole-corner hold-out, in dB
  against the training mean and inverse-distance baselines. This is the strongest
  demo, and it is also the one where a baseline beating the model is a real finding
  (a dead zone), reported as such.
* **Mode C (zones)** - accuracy next to the majority-class baseline, with a bootstrap
  interval across sessions. Expect it to be weak: one link, one antenna, a room that
  changed between days. Do not present a point accuracy without the baseline.
* **Presence** - empty versus walking should work well. Sitting may be detected.
  **Standing still will probably be missed**, because breathing moves the channel
  less than one ESP32 link can resolve. That is a documented limitation, not
  something to tune around: report it (`docs/KNOWN_LIMITATIONS.md`, ML section).
* **Security (evil twin)** - detection is rule-based and does not need the survey;
  it is a good second demo.

## 4. If the room changes mid-survey

The collector prints a warning naming the earlier session and the field that
changed, and records it in the new session's `warnings`. Training then skips that
session with a printed reason, so a survey cannot quietly become two rooms. If the
change is intended, start a new `--day` instead of continuing the old one.
