# Hardware checklist

Everything in this file is **NOT VERIFIED ON HARDWARE**. Nothing here has been run
on the bench yet, because the project has not been flashed. Do not copy any number
from this file into a report, README or slide as a measurement.

The order is deliberate: each step either passes and unlocks the next, or tells you
which assumption is wrong before you spend an hour capturing data on top of it.

## 0. Before touching a board

| Check | Command | Pass condition |
|---|---|---|
| ESP-IDF tag exists | `git -C <esp-idf> ls-remote --tags origin 'v5.5.6'` | prints `refs/tags/v5.5.6` |
| Both projects build | `python tasks.py test` and the build logs | exit 0, zero warnings |
| Adapter visible | `python -m serial.tools.list_ports` | one CP210x/CH340 port |

**Label the boards with tape before anything else.** They look identical, and
swapping them is the most common way to lose an afternoon. Write `TX` / `RX` and the
MAC on the label once you read it in step 1.

Two cables, not one: many USB cables are charge-only and will never flash. If
`Connecting...` never finishes, hold **BOOT** on the DevKit V1 while it says
`Connecting...`, then release after `Writing at 0x...`. If that also fails, change
the cable before changing anything else.

## 1. TX alone: MAC first, then rate

```bash
python tasks.py flash-tx --port COM5 --monitor
```

1. Read the MAC from the boot log and write it on both the label and the bench log.
2. Watch the 10-second achieved-rate line.
3. Pass: rate within ~5 % of `CONFIG_ATRACE_TX_RATE_HZ` (50).
4. If the rate is far below 50, stop here: the link budget or the rate config is
   wrong, and every CSI timing statistic downstream would be meaningless.

## 2. RX with the TX MAC baked in

Put the TX MAC into the RX config **before** flashing (menuconfig, *AirTrace RX* →
`ATRACE_TX_MAC`), then:

```bash
python tasks.py flash-rx --port COM5 --monitor
```

A wrong MAC is visible and unmistakable: frames arrive, `rejected` climbs, accepted
CSI stays at zero. If you see that, the MAC is wrong or you flashed the wrong board —
check the label before changing code.

## 3. Text mode first

In menuconfig set frame format to **Text**, flash, and read the raw lines in the
serial monitor:

* `ATHELLO` shows **channel 6** and the RX MAC.
* `ATSTATS` every second shows `rate` near 50 and `rejected` near 0.
* `ATCSI` lines have `len = 128`.

If `ATCSI` never appears, read the reject fields on `ATSTATS` (`rej_len`, `rej_mac`,
histogram) before touching the parser: they say whether frames are absent or being
refused.

## 4. Binary mode on the laptop

Set the format back to **Binary**, flash, and point the reader at the Windows port
so the Pi is not needed yet:

```yaml
serial:
  port: COM5
  baud: 921600
  frame_mode: binary
```

```bash
python tasks.py run
```

Then check these numbers (5 minutes of sitting still is enough):

| Check | Expected | If not |
|---|---|---|
| Accepted CSI length | 128 | read `rejected_len` / the histogram in `health.device` |
| pps at 50 Hz | ~45–50 | TX log rate, then channel mismatch |
| `unparsed_frames` | ~0 | the `ATX1` scan is not finding the header; loss is unreliable — capture one raw payload |
| `rejected` | ~0 | wrong TX MAC, or other ESP-NOW traffic nearby |
| CRC errors | ~0 | baud or cable, then try a lower baud |
| Loss | < 5 % | move the boards apart or change channel |

The same numbers, in one command (30 s, one table, and it fails any row that is
outside the table above):

```bash
python tasks.py bench-report --port COM5
```

Exit 0 means the link is ready for the survey day. It also prints the
null-subcarrier verdict, which is the step-5 check: run it in an empty room before
treating a verdict from this step as final. The output is the `bench report` section
of the bench log.

## 5. CSI geometry: 60 s of an empty room

1. Empty room, door closed, both boards still and powered.
2. Record 60 s with `source=live` (`backend/recorder.py`; one session directory).
3. Plot: `python tasks.py plot-subcarriers data/raw/<session>`.

Pass: the 12 indices in `NULL_SUBCARRIER_INDICES` (0–5, 32, 59–63) sit near zero and
the 52 used ones carry real amplitude.

**If the flat bins are anywhere else, stop.** The offset assumption in
`docs/CONTRACTS.md` is wrong, and every feature vector after it is describing the
wrong subcarriers. The recorded bytes stay usable (raw CSI is recorded in full):
correct `LLTF_BIN_OFFSET`/`NULL_SUBCARRIER_INDICES`, re-run
`python tasks.py contracts`, re-plot, and only then collect training data.

## 6. Only then: 100 Hz

100 Hz needs ~16 % of the theoretical 921600 baud capacity, and real adapters are
slower than theoretical. Set `CONFIG_ATRACE_TX_RATE_HZ=100` and
`wifi.tx_rate_hz: 100`, then watch `dropped_frames`, CRC errors and loss for five
minutes. If any of them move, go back to 50 Hz and record the ceiling you measured
rather than the theoretical one.

## 7. Direction, once and for all

A single receive antenna measures **no angle of arrival**. The dashboard shows a
zone, never a bearing, and `docs/KNOWN_LIMITATIONS.md` (HW-2) records why. Do not
"fix" this by adding an arrow to the UI.

## Bench log template

```
date:
board TX (model, MAC, firmware, tape label):
board RX (model, MAC, firmware, tape label):
IDF version:
channel / bandwidth / rate config:
cable used for flashing (and whether BOOT was needed):
TX measured rate (step 1):
text mode HELLO channel + STATS rate (step 3):
binary counters after 5 min (step 4): accepted_len= pps= unparsed= rejected= crc= loss=
rejected_len / histogram / mac if anything was rejected:
subcarrier plot verdict (step 5): flat bins at 0-5/32/59-63? yes/no
corrected null table if no:
100 Hz result (step 6), if attempted:
anything unexpected:
```
