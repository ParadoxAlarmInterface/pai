# Digiplex panel support (DGP-48 / DGP-848 / DGP-NE96)

This package adds a driver for the older **Digiplex** family, which is the
predecessor of Spectra/EVO and speaks a related but incompatible variant of the
PC protocol. It was reverse engineered against a **DGP-848, firmware build
A095**, and cross-checked with two independent implementations:

- [tonyrog/digiplex](https://github.com/tonyrog/digiplex) (Erlang)
- [adumat/paradox-dgp-mqtt](https://github.com/adumat/paradox-dgp-mqtt) (.NET, DGP-848)

## Why a separate driver

The family differs from EVO in ways that make the generic panel code unusable:

- `InitiateCommunication` (0x72) is **ignored silently**; the panel only answers
  `StartCommunication` (0x5F), and only with `source_id=0`.
- The panel identifies itself in the `StartCommunication` **response**
  (`product_id=0` → `DIGIPLEX_v13`), which the generic `Panel.parse_message`
  rejects (`message[4] > 0`).
- Login is done by **echoing that response** with the PC password (BCD) in bytes
  `[10..11]` and a recalculated checksum. Bytes `[8..9]` hold the panel's module
  ID and are copied unchanged. No installer code is required.
- Frames are fixed 37 bytes (36 payload + checksum), never variable length.
- The panel never broadcasts anything; status must be polled from RAM (`READ 0x5x`).
- Only one PC session is allowed. After a connection loss the panel keeps the
  session and releases it only after ~15–25 s of **absolute line silence** —
  every request, even a rejected one, restarts that timer. Reconnection
  therefore has to wait ~30 s between attempts.

## Memory map

The DGP-848 entries were verified live on firmware build A095; the DGP-NE96
partition, zone and label maps come from the reporter's captures in issue #668.

| Address | Meaning |
|---|---|
| `0x0153..0x0158` | DGP-848 zone status 1–48, bit 0 = zone 1, `1` = open |
| `0x0159..0x015E` | DGP-848 tamper status 1–48, same bit layout |
| `0x013C..0x0147` | DGP-NE96 zone status 1–96, same bit layout |
| `0x0148..0x0153` | DGP-NE96 tamper status 1–96, same bit layout |
| `0x0195..0x019E` | DGP-848 partition status 1–2, 5-byte blocks per partition (see below) |
| `0x01C0..0x01EF` | DGP-NE96 partition status 1–8, 6-byte blocks per partition (see below) |
| `0x000B` | unfiltered AC sample per poll — not a usable voltage, not published |
| `0x000C` | PSU / AUX voltage |
| `0x000D` | battery voltage |
| `0x0150` | DGP-848 AC voltage (inside the `0x8144` page) |
| `0x8139` | DGP-NE96 AC voltage (inside the `0x8120` page) |
| `0x0430..0x0A2F` | DGP-NE96 zone labels 1–96, 16 bytes per zone |
| `0x2000..0x22FF` | DGP-848 zone labels 1–48, 16 bytes per zone |

Zone labels are 16-byte slots, `\0` or spaces separate words; trailing spaces
are stripped. On the tested DGP-NE96 the label address is
`0x0430 + (zone - 1) * 0x10`, so Z61 is at `0x07F0` (`DOMA RADAR`).

Partition block layout (DGP-848: partition 1 at `0x0195`, partition 2 at
`0x019A`, read with the 32 byte `READ 0x8185`; DGP-NE96: partition 1 at
`0x01C0`, 6-byte stride, read in two pages — `0x81C0` for P1–P5 and `0x81DE`
for P6–P8):

```
+0  arm/alarm flags: bit0 armed, bit1 force, bit2 stay, bit3 no entry,
                     bit4 strobe alarm, bit5 silent alarm, bit6 audible alarm
+1  status flags:    bit0 ready, bit1 exit delay, bit2 entry delay,
                     bit3 unknown (set on adumat's panel, clear on ours),
                     bit4 alarm in memory
```

The DGP-NE96 6-byte block uses the same first two bytes; bytes `+2..+5` are
reserved. Verified on the reporter's DGP-NE96 (issue #668): ready `00 11`,
full arm `01 01`, stay arm `05 01`, entry delay `01 05` / `05 05`, alarm
`51 11` / `55 11`.

Measured values on the reference panel:

| Situation | Byte |
|---|---|
| disarmed | `0x00` |
| armed (full) | `0x01` |
| armed (perimeter / stay) | `0x05` |
| garage armed | `0x019A = 0x01` |
| exit delay running | `+1` bit1 set (`0x02`) |
| entry delay running | `+1` bit2 set (`0x04`) |

## Voltage calibration

Calibrated against a multimeter on the reference installation (2026-10):

| Reading | Raw byte | Scale |
|---|---|---|
| battery terminals 13.68 V | `0x53` (83) | `0.16482 V/step` |
| PSU / AUX output 13.66 V | `0xF2` (242) | `0.05645 V/step` |

A flat 0.1 V/step (the initial guess) produced the impossible pair
"PSU 24.2 V / battery 8.3 V", hence the per-register scales.

DGP-NE96 uses its own scales in the same `0x800B` block: captured data
`87 FC EC` gives PSU `13.69 V` (`0xFC × 0.05433`) and battery `13.32 V`
(`0xEC × 0.05645`), matching WinLoad's 13.7 V DC and 13.3 V. The `0x8144`
block is all zeros on the tested NE96, so it is not used there.

AC voltage is read from the DGP-848 `0x8144` page at `0x0150` and from the
DGP-NE96 `0x8120` page at `0x8139`. Nine paired WinLoad readings on the NE96
matched `round(raw * 0.088, 1)`; the DGP-848 raw `0xC0` also gives 16.9 V with
the same scale. The exact coefficient and any averaging still need more
samples, so AC is published at 0.1 V. The first byte of the NE96 `0x800B`
block is not used.

## Partition commands (`MONITOR`, 0x40)

```
40 00 | P1:P2 | P3:P4 | P5:P6 | P7:P8
```

One command nibble per partition, `NOP` in the slots that are not addressed:

| Value | Command | Home Assistant |
|---|---|---|
| `0x0` | NOP | — |
| `0x2` | full arm | `armed_away` |
| `0x3` | stay arm | `armed_home` (after the exit delay) |
| `0x4` | instant arm | — (see limitations) |
| `0x5` | force arm (`arm_force`) | — |
| `0x6` | disarm | `disarmed` |
| `0x8` | beep (`beep_keypads`) | — |

No user code is sent: authority comes from the PC session. The DGP-848 answers
with an **echo** of the frame; the DGP-NE96 answers with a generic
`42 00 ... 00 42` ack, or a partial echo for DISARM ALL (`66 66 00 00` for
`66 66 66 66`). An `ErrorMessage` (0x70) means the command was rejected.

## Limitations (all measured, not assumed)

- **Zone and partition counts depend on the panel.** DGP-848/48: zones 1–48
  (`0x8153`, labels `0x2000`) and partitions 1–2 (`0x8185`). DGP-NE96: zones
  1–96 (`0x813C` open, `0x8148` tamper, labels `0x0430`) and partitions 1–8
  (`0x81C0` / `0x81DE`). Zones or partitions beyond the supported range in
  `LIMITS` / `DIGIPLEX_PARTITION_NAMES` are logged as unsupported instead of
  being silently dropped.
- **Which zones exist is not read from the panel.** The zone definition
  layout in EEPROM is unknown, so all zones in range are published unless
  `LIMITS["zone"]` restricts them. Unlabelled zones are named `Zone <n>`;
  their keys are allocated after the labelled zones, so they never change the
  key of a labelled zone. If a label block cannot be read on reconnect, the
  zone keeps the key and label it already has.
- **No serial number.** The recorded panels report an all-zero serial, so the
  Home Assistant device identity is derived from the configured connection
  (`digiplex_<hash>`). Changing the serial port or IP address creates a new
  device; two panels on one broker need different connection settings.
- **No event history.** The panel does not broadcast `0xE0` frames, and event
  log requests (`0xE` + number) are answered with an echo of the request. The
  event buffer exists (it is readable by WinLoad), but its protocol is not
  publicly documented.
  Notifications therefore only see status changes (tag `change`, not `live`),
  so the default `live,alarm,-restore` filters never fire. Add
  `"change,alarm"` (and `"change,tamper"`) to the `*_EVENT_FILTERS` of the
  notification interfaces to be alerted of partition alarms.
- **No PGM / siren control.** The command set for outputs is undocumented for
  this family; `control_outputs`, `control_zones` and `send_panic` remain
  `NotImplementedError`.
- **Arming from the PC goes through the panel's auto-arm path**: the keypad
  shows "auto-exit" and the configured exit delay (60 s on the reference
  installation) runs in full, for both partitions. Arming from the keypad uses
  the programmed delays instead (20 s for the house, none for the garage).
- **Instant arm is reported as a full arm** (no stay bit), so Home Assistant's
  "night" mode is mapped to stay arm to keep `armed_home` meaningful.

## Configuration

The panel does not expose the physical type of a zone: zone definitions only
describe behaviour (instant, entry delay, 24h fire, ...), not whether a zone is
a PIR, a contact or a glass-break detector. The Home Assistant type is
therefore set explicitly, per zone key, with the generic MQTT option
`ZONE_DEVICE_CLASS` (it works for every panel family) and never guessed from
the label text — a panel programmed in any language behaves the same.

```python
# Zone key -> Home Assistant binary_sensor device_class of the "open" sensor.
# Unlisted zones default to "motion". When any zone names or ZONE_TYPES are
# configured, tamper is published only for types with a tamper switch (motion,
# vibration, tamper), and a "tamper" zone exposes only its tamper entity. A
# stock configuration keeps publishing every property, as merged upstream.
ZONE_DEVICE_CLASS = {
    "garazas": "motion",
    "fasado_durys": "door",
    "garazo_vartai": "garage_door",
    "miegamojo_langas": "window",
    "miegamojo_duzis": "vibration",
    "gaisras": "smoke",
    "sirena_deze_tamp": "tamper",
}

# Partition number -> partition name shown in Home Assistant. Only supplies
# labels: missing entries default to "Partition <number>". Partitions 1-2 are
# published unless LIMITS["partition"] restricts them.
DIGIPLEX_PARTITION_NAMES = {1: "House", 2: "Garage"}

# Optional: publish only these zones / partitions (default: zones 1-48,
# partitions 1-2).
LIMITS = {"zone": "1-26,30", "partition": [1]}
```

The zone key is the normalised EEPROM label (see `sanitize_key`), for example
`vaiku rytu lang.` → `vaiku_rytu_lang`.

If you configured `PARTITION_NAMES` in an earlier version of this branch, rename
it to `DIGIPLEX_PARTITION_NAMES`.

### Naming and zone types

`ZONE_TYPES` (add-on friendly) is a list of `zone_key=device_class` strings:

```
ZONE_TYPES = ["fasado_durys=door", "vaiku_rytu_lang=window"]
```

The same tables can be kept in a YAML file loaded with `NAMES_FILE`, for
configurations that cannot hold maps:

```yaml
zones:
  garazas:
    name: Garage
    area: Garage
    device_class: motion
    open: Motion
    tamper: Tamper
  fasado_durys:
    name: Front door
    open: ""
partitions:
  1: House
system:
  power_battery: Battery voltage
  pai_status: PAI status
```

- `name` - device name; `area` - Home Assistant area **name** (not its id);
  `device_class` - zone type.
- a property key (`open`, `tamper`, …) — entity name. An empty value means the
  entity takes the device name (single-sensor zones).
- `partitions` goes to `DIGIPLEX_PARTITION_NAMES`, `system` keys are
  `<key>_<property>` or `pai_status`.
- Zones listed in `ZONE_NAMES`/`NAMES_FILE` get short, stable entity ids
  (`binary_sensor.<zone>_<property>`) via MQTT `default_entity_id`; this needs
  Home Assistant 2025.9 or newer and only affects newly created entities.
- When zone names are configured, unlabelled EEPROM zones and duplicate labels
  (unless the suffixed key is listed) are not published.

`pai_names.example.yaml` next to this README is a complete template.

## Tested environment

| | |
|---|---|
| Panel | Paradox Digiplex **DGP-848**, firmware build **A095** (software 4.13) |
| Partitions | 2 — house (perimeter/stay arming) and garage |
| Zones | 48 on board, 26 assigned, labels read from EEPROM |
| Transport | ESP8266 (NodeMCU) running an ESPHome `uart_tcp` bridge (UART ↔ TCP), 19200 8N1 |
| PAI connection | `IP_CONNECTION_BARE`, 4-digit PC password |
| PAI version | 3.9.0-dev, Python 3.15, Home Assistant OS (aarch64) |
| Reference meter | battery 13.68 V, PSU/AUX 13.66 V — used for the calibration above |

Notes:

- The bridge adds latency (tens of milliseconds) and accepts a single TCP
  client, which is enough for the polling driver; a direct serial connection
  should behave the same or better.
- The panel was exercised with real keypad actions: arming and disarming both
  partitions, perimeter arming, entry/exit delays and a door contact opening.

## Testing

- `tests/hardware/digiplex/test_parsers.py` — recorded frames (checksums, INIT,
  login, READ), RAM block parsers (zones, partitions, voltages) and the MONITOR
  frame builder.
- `tests/hardware/digiplex/test_adapters.py` — bit order of the zone and
  partition decoders.
- `tests/hardware/digiplex/test_panel.py` — which zones and partitions are
  published, and that tamper is kept for every zone.
- Live verification on a DGP-848: two partitions armed/disarmed independently,
  entry delay reported as HA `pending`, exit delay as `arming`, voltages
  matching the multimeter, 26 zone labels read from EEPROM.
