"""Construct helpers that turn Digiplex RAM bytes into ``convert_raw_status()`` values."""

from construct import (
    Adapter,
    BitsSwapped,
    BitStruct,
    Bitwise,
    Computed,
    Flag,
    Padding,
    this,
)

from ..common import DictArray, StatusFlags


def zone_flags(count: int):
    """``count`` bits -> {zone: bool}; bit 0 (LSB) of the first byte is zone 1."""
    return BitsSwapped(Bitwise(StatusFlags(count)))


# Calibrated 2026-10-25 against a multimeter (see VoltageAdapter docstring):
#   battery 13.68 V   -> raw 0x53 (83)   => 0.16482 V/step
#   PSU     13.66 V   -> raw 0xF2 (242)  => 0.05645 V/step
DGP848_PSU_V_PER_STEP = 0.05645
DGP848_BATTERY_V_PER_STEP = 0.16482

# DGP-NE96 calibrated against WinLoad (issue #668):
#   PSU / DC 13.7 V -> raw 0xFC (252) => 0.05433 V/step
#   battery  13.3 V -> raw 0xEC (236) => 0.05645 V/step
NE96_PSU_V_PER_STEP = 0.05433
NE96_BATTERY_V_PER_STEP = 0.05645

# AC voltage: 9 paired WinLoad readings on DGP-NE96 (raw 0x8139) match
# round(raw * 0.088, 1); the same scale fits the DGP-848 0x0150 reading.
# The exact coefficient and any averaging still need more samples.
DIGIPLEX_AC_V_PER_STEP = 0.088


class VoltageAdapter(Adapter):
    """Raw byte -> volts, using a per-register scale.

    Calibrated 2026-10-25 against a multimeter on this installation:

        battery terminals 13.68 V -> raw 83   => 0.16482 V/step
        PSU / AUX output  13.66 V -> raw 242  => 0.05645 V/step

    Before calibration a flat 0.1 V/step was used, which produced the
    impossible pair "PSU 24.2 V / battery 8.3 V".
    """

    def __init__(self, subcon, step: float, precision: int = 2):
        super().__init__(subcon)
        self.step = step
        self.precision = precision

    def _decode(self, obj, context, path):
        return round(obj * self.step, self.precision)

    def _encode(self, obj, context, path):
        return int(round(obj / self.step))


# Partition status: 5-byte blocks starting at RAM 0x0195 (see README.md),
# read as part of the 32 byte block at 0x0185. Layout cross-checked against
# adumat/paradox-dgp-mqtt (2026-08) and against our own captures:
#
#   block +0 (arm/alarm flags):
#       bit0 armed, bit1 force arm, bit2 stay arm, bit3 no entry,
#       bit4 strobe alarm, bit5 silent alarm, bit6 audible alarm
#   block +1 (status flags):
#       bit0 ready, bit1 exit delay, bit2 entry delay,
#       bit3 unknown (set on adumat's panel, clear on ours), bit4 alarm in memory
#
# Measured on our panel:
#   armed full    0x0195 = 0x01   (armed)
#   armed partial 0x0195 = 0x05   (armed + stay)  -> partial arm (stay)
#   garage armed  0x019A = 0x01   (armed)
#   0x0196 goes 1 -> 3 -> 1 during the 20 s exit delay (bit1).
#
# DGP-848: 5-byte blocks starting at RAM 0x0195 (see README.md), read as part
# of the 32 byte block at 0x0185. Only partitions 1 and 2 are covered by our
# captures, so only those two are decoded.
DGP848_PARTITION_OFFSET = 0x0195 - 0x0185  # 16
DGP848_PARTITION_STRIDE = 5
DGP848_PARTITION_COUNT = 2

# DGP-NE96: 8 partitions, 6-byte blocks starting at RAM 0x01C0. A READ is
# limited to 32 bytes, so two pages cover the range:
#   0x81C0: P1-P5 (30 bytes; the last 2 bytes are the start of P6)
#   0x81DE: P6-P8 (18 bytes, starting at P6)
# Verified with the reporter's P4/P6 captures in issue #668:
#   full arm 01 01, stay arm 05 01, entry delay 01 05 / 05 05,
#   alarm 51 11 / 55 11, ready 00 11.
NE96_PARTITION_COUNT = 8
NE96_PARTITION_STRIDE = 6
NE96_PARTITION_READS = {
    0x81C0: (5, 1),
    0x81DE: (3, 6),
}


def _partition_block(stride: int, first_index: int):
    """One partition block.

    The first two bytes are the same on DGP-848 and DGP-NE96; the remaining
    ``stride - 2`` bytes are reserved.
    """
    return BitStruct(
        "_index" / Computed(this._index + first_index),
        # +0, MSB first
        Padding(1),
        "audible_alarm" / Flag,  # bit6
        "silent_alarm" / Flag,  # bit5
        Padding(2),
        "arm_stay" / Flag,  # bit2
        Padding(1),
        "arm" / Flag,  # bit0
        # +1, MSB first
        Padding(5),
        "entry_delay" / Flag,  # bit2
        "exit_delay" / Flag,  # bit1
        Padding(1),
        # +2..+(stride-1): no known meaning
        Padding((stride - 2) * 8),
    )


def partition_status(
    count: int,
    stride: int = DGP848_PARTITION_STRIDE,
    first_index: int = 1,
):
    """``count`` partition blocks of ``stride`` bytes -> {partition: {...}}."""
    return DictArray(count, first_index, _partition_block(stride, first_index))
