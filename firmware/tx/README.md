# AirTrace TX (ESP32 DevKit V1)

Broadcasts a 12-byte ESP-NOW payload at a fixed OFDM rate on a fixed channel.
Needs power only: it is **not** connected to the Raspberry Pi. Its serial log is
for the rate report and bring-up.

Pinned toolchain: **ESP-IDF v5.5.6**, target `esp32`.

## Build and flash

```bash
idf.py set-target esp32
idf.py menuconfig     # "AirTrace TX": channel, rate, TX power
idf.py build
idf.py -p <PORT> flash monitor
```

Expected log (every 10 s):

```
I (10000) airtrace_tx: achieved 50.0 pps (target 50), seq=500, send_errors=0
```

If `achieved` is well below the target, the TX is not the problem — check that
the RX is on the same channel and that nothing else is transmitting on it.

## DevKit V1 notes

* **Driver:** CP2102 or CH340 depending on the clone. Install the matching driver;
  the board appears as `COMx` (Windows) or `/dev/ttyUSB0` (Linux/Pi).
* **Cable:** use a data-capable USB cable. Charge-only cables power the board but
  never enumerate a port — a very common hour-long detour.
* **Auto-reset fails:** hold **BOOT**, tap **EN**, release **BOOT** while
  `Connecting...` appears, then flash again.
* **Power:** the TX can run from any USB charger or power bank once flashed.

## Rate choice

The default is **50 Hz**. Move to 100 Hz only after the RX checklist shows a stable
packet rate and low loss, because 100 Hz ESP-NOW with CSI is the setting most
likely to misbehave on a plain ESP32.

## Why the rate is set explicitly

ESP-NOW defaults to 1 Mbps (802.11b), which produces no usable CSI. This firmware
calls `esp_now_set_peer_rate_config()` with `WIFI_PHY_MODE_HT20` and
`WIFI_PHY_RATE_MCS0_LGI`. The deprecated `esp_wifi_config_espnow_rate()` is not
used; the prototype and constants were checked against the installed headers.
