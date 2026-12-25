"""Digiplex RAM block parsers and property -> event mapping.

``DGP848_RAMDataParserMap`` is keyed by the RAM address (``address | 0x8000``) and
returns the flat status dict consumed by ``convert_raw_status()``:

    {"zone_open": {1: bool, ...}, "partition_status": {1: {...}}, "system": {...}}

Memory map:
    0x0153..0x0158  DGP-848 zone status 1-48 (bit0=LSB=zone 1, 1=open)
    0x0159..0x015E  DGP-848 tamper status 1-48
    0x013C..0x0147  DGP-NE96 zone status 1-96
    0x0148..0x0153  DGP-NE96 tamper status 1-96
    0x0195..0x019E  DGP-848 partition status 1-2, 5-byte blocks
    0x01C0..0x01EF  DGP-NE96 partition status 1-8, 6-byte blocks
    0x000C          PSU voltage
    0x000D          battery voltage
"""

from construct import Byte, Padding, Struct

from paradox.event import EventLevel

from .adapters import (
    DGP848_BATTERY_V_PER_STEP,
    DGP848_PARTITION_COUNT,
    DGP848_PARTITION_OFFSET,
    DGP848_PARTITION_STRIDE,
    DGP848_PSU_V_PER_STEP,
    DIGIPLEX_AC_V_PER_STEP,
    NE96_BATTERY_V_PER_STEP,
    NE96_PARTITION_READS,
    NE96_PARTITION_STRIDE,
    NE96_PSU_V_PER_STEP,
    VoltageAdapter,
    partition_status,
    zone_flags,
)

DGP848_RAMDataParserMap = {
    0x8153: Struct(
        "zone_open" / zone_flags(48),
        "zone_tamper" / zone_flags(48),
        Padding(20),
    ),
    0x8185: Struct(
        Padding(DGP848_PARTITION_OFFSET),  # 0x0185..0x0194
        "partition_status" / partition_status(DGP848_PARTITION_COUNT),
        Padding(
            32
            - DGP848_PARTITION_OFFSET
            - DGP848_PARTITION_COUNT * DGP848_PARTITION_STRIDE
        ),
    ),
    0x800B: Struct(
        Padding(1),  # 0x000B: unfiltered AC sample - intentionally unpublished
        "system"
        / Struct(
            "power"
            / Struct(
                "psu" / VoltageAdapter(Byte, DGP848_PSU_V_PER_STEP),  # 0x000C
                "battery" / VoltageAdapter(Byte, DGP848_BATTERY_V_PER_STEP),  # 0x000D
            )
        ),
        Padding(29),
    ),
    0x8144: Struct(
        Padding(12),  # 0x0144..0x014F: time and flags
        "system"
        / Struct(
            "power"
            / Struct("ac" / VoltageAdapter(Byte, DIGIPLEX_AC_V_PER_STEP, precision=1))
        ),
        Padding(19),  # 0x0151..0x0163: battery/DC tail is read from 0x800B
    ),
}

# DGP-NE96 adds its own zone, partition and voltage parsers.
NE96_RAMDataParserMap = dict(DGP848_RAMDataParserMap)
NE96_RAMDataParserMap[0x813C] = Struct(
    "zone_open" / zone_flags(96),
    Padding(20),
)
NE96_RAMDataParserMap[0x8148] = Struct(
    "zone_tamper" / zone_flags(96),
    Padding(20),
)

# DGP-NE96 partition pages (see adapters.py).
for _address, (_count, _first_index) in NE96_PARTITION_READS.items():
    NE96_RAMDataParserMap[_address] = Struct(
        "partition_status"
        / partition_status(_count, NE96_PARTITION_STRIDE, _first_index),
        Padding(32 - _count * NE96_PARTITION_STRIDE),
    )

# DGP-NE96 reports PSU and battery in the same 0x800B block, with its own
# scales. Captured on the reporter's panel (issue #668): data 87 FC EC
# -> PSU 13.69 V (0xFC * 0.05433), battery 13.32 V (0xEC * 0.05645);
# WinLoad showed 13.7 V DC and 13.3 V battery.
NE96_RAMDataParserMap[0x800B] = Struct(
    Padding(1),
    "system"
    / Struct(
        "power"
        / Struct(
            "psu" / VoltageAdapter(Byte, NE96_PSU_V_PER_STEP),
            "battery" / VoltageAdapter(Byte, NE96_BATTERY_V_PER_STEP),
        )
    ),
    Padding(29),
)

# DGP-NE96 AC voltage at 0x8139 (inside the 0x8120 page).
NE96_RAMDataParserMap[0x8120] = Struct(
    Padding(0x19),  # 0x0120..0x0138
    "system"
    / Struct(
        "power"
        / Struct("ac" / VoltageAdapter(Byte, DIGIPLEX_AC_V_PER_STEP, precision=1))
    ),
    Padding(32 - 0x19 - 1),
)

# Property changes -> synthesized events (see paradox.event.ChangeEvent).
property_map = {
    "open": {
        "level": EventLevel.INFO,
        "message": {
            "True": "{Type} {label} is open",
            "False": "{Type} {label} is closed",
        },
    },
    "tamper": {
        "level": EventLevel.CRITICAL,
        "tags": ["trouble", "tamper"],
        "message": {
            "True": "{Type} {label} tamper",
            "False": "{Type} {label} tamper restored",
        },
    },
    "arm": {
        "level": EventLevel.CRITICAL,
        "message": {
            "True": "{Type} {label} is armed",
            "False": "{Type} {label} is disarmed",
        },
    },
    "audible_alarm": {
        "level": EventLevel.CRITICAL,
        "tags": ["alarm"],
        "message": {
            "True": "{Type} {label} in alarm",
            "False": "{Type} {label} alarm stopped",
        },
    },
    "silent_alarm": {
        "level": EventLevel.CRITICAL,
        "tags": ["alarm"],
        "message": {
            "True": "{Type} {label} in silent alarm",
            "False": "{Type} {label} silent alarm stopped",
        },
    },
}
