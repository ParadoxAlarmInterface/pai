import asyncio
from binascii import hexlify
from collections import defaultdict
import hashlib
import inspect
import logging
import time
import typing

from construct import Construct, Container

from paradox.config import config as cfg, get_limits_for_type
from paradox.data.model import DetectedPanel
from paradox.exceptions import AuthenticationFailed, StatusRequestException
from paradox.interfaces.mqtt.entities.binary_sensors import zone_device_class
from paradox.lib.utils import describe_connection

from . import parsers
from ..binary import BinaryPanel as PanelBase
from .adapters import DGP848_PARTITION_COUNT, NE96_PARTITION_COUNT
from .property import DGP848_RAMDataParserMap, NE96_RAMDataParserMap, property_map

logger = logging.getLogger("PAI").getChild(__name__)

DIGIPLEX_PRODUCTS = ("DIGIPLEX_v13", "DIGIPLEX_v2", "DIGIPLEX_NE")

# Only these zone types physically have a tamper switch on this installation:
# motion (PIR) and glass-break detectors, plus the siren/cabinet tamper zone.
# Window/door contacts, garage-door contacts and the fire detector do not,
# so publishing tamper entities for them would only add noise.
TAMPER_DEVICE_CLASSES = ("motion", "vibration", "tamper")


def publishes_tamper(device_class: str) -> bool:
    """Should this zone type expose a tamper binary sensor?"""
    return device_class in TAMPER_DEVICE_CLASSES


def publishes_open(device_class: str) -> bool:
    """Should this zone type expose an open binary sensor?

    A pure tamper contact (siren box, cabinet) reports its state through the
    tamper bit; its open bit would describe the same thing, so it is skipped.
    """
    return device_class != "tamper"


# How many bytes to request per status block (READ count, 1..32).
DGP848_STATUS_READ_LENGTHS = {
    0x8153: 12,  # zones 1-48 + tamper 1-48
    0x8185: 32,  # 0x0185..0x01A4 (partition status blocks at 0x0195)
    0x8144: 32,  # system info; AC voltage at 0x0150
    0x800B: 3,  # PSU / battery voltages
}

# DGP-NE96: zones 1-96 use 12-byte bitmaps at 0x013C (open) and 0x0148
# (tamper). Partitions 1-8 are 6-byte blocks at 0x01C0; two 32-byte reads
# cover the range (see adapters.NE96_PARTITION_READS).
NE96_STATUS_READ_LENGTHS = {
    0x813C: 12,  # zone open 1-96
    0x8148: 12,  # zone tamper 1-96
    0x81C0: 32,  # P1-P5 (the last 2 bytes are the start of P6)
    0x81DE: 32,  # P6-P8
    0x8120: 32,  # AC voltage at 0x8139
    0x800B: 3,
}

# Zones 1-48 (DGP-848).
DGP848_ZONES = 48
# DGP-NE96: 96 zones, same bit layout as the 48-zone block.
NE96_ZONES = 96

# EEPROM: zone label table (16 byte slots, \0 separates words).
# DGP-848 verified live on 2026-10-24: z.1='vaiku rytu lang.' ... z.48='gaisras'.
DGP848_ZONE_LABELS_BASE = 0x2000
# DGP-NE96: 16-byte slots for zones 1-96 starting at 0x0430 (issue #668).
NE96_ZONE_LABELS_BASE = 0x0430

# The panel releases a stale PC session only after ~15-25 s of line silence.
SESSION_RELEASE_SILENCE = 30
DETECT_DEADLINE = 120


class PanelDGP848(PanelBase):
    """Paradox Digiplex panel (DGP-48 / DGP-848 / DGP-NE96).

    Protocol facts (all verified live against a DGP-848, firmware A095):

    - The panel ignores InitiateCommunication (0x72) and identifies itself in
      the StartCommunication (0x5F) response. Only ``source_id=0`` is accepted.
    - Login echoes that response with the PC password (BCD) in bytes [10..11].
    - The panel never broadcasts; status is polled from RAM (READ 0x5x).
    - Only one PC session at a time. After a connection loss the panel keeps
      the session and releases it only after ~15-25 s of absolute line silence
      - every request, even a rejected one, resets that timer. Retries must
      therefore be slow (see detect()).
    """

    property_map = property_map

    # Fixed 37 byte frames
    # (variable_message_length=False is passed by create_panel)

    # EEPROM label layout is unknown for this family; labels are synthesized
    # in load_labels() instead (same approach as the PRT3 panel).
    mem_map = {}

    def __init__(
        self, core, start_communication_response=None, variable_message_length=False
    ):
        super().__init__(core, variable_message_length)

        self.settings = (
            start_communication_response.fields.value
            if start_communication_response is not None
            else Container()
        )
        # Keep the raw init response: the login frame is built by echoing it.
        self.init_response_raw = (
            bytes(start_communication_response.fields.data)
            if start_communication_response is not None
            else b""
        )
        # Zones / partitions published by this installation (see load_labels)
        self._zones: set = set()
        self._partitions: set = set()
        # Zone number -> device_class, used for tamper/open filtering
        self._zone_device_class: dict = {}
        # Filter properties by zone type only when naming/types are configured,
        # so a stock configuration keeps the upstream behaviour.
        self._filter_properties = False
        # Last published partition state, for change-only logging
        self._last_partitions: dict | None = None

        self._is_ne96 = self.settings.get("product_id") == "DIGIPLEX_NE"
        self._partition_count = (
            NE96_PARTITION_COUNT if self._is_ne96 else DGP848_PARTITION_COUNT
        )
        self._zone_count = NE96_ZONES if self._is_ne96 else DGP848_ZONES
        self._zone_labels_base = (
            NE96_ZONE_LABELS_BASE if self._is_ne96 else DGP848_ZONE_LABELS_BASE
        )
        self._status_read_lengths = (
            NE96_STATUS_READ_LENGTHS if self._is_ne96 else DGP848_STATUS_READ_LENGTHS
        )
        self._parser_map = (
            NE96_RAMDataParserMap if self._is_ne96 else DGP848_RAMDataParserMap
        )

    @classmethod
    async def detect(cls, core):
        """Discovery when InitiateCommunication went unanswered (issue #257).

        The panel identifies itself in the StartCommunication response, which
        it only accepts with source_id=0. A reply other than 0x0 means the
        panel still holds a previous session; it is released only after line
        silence, so retries are slow and silent.
        """
        core.install_panel(cls(core))
        reply = await cls._wait_for_session(core)

        value = reply.fields.value
        if value.product_id not in DIGIPLEX_PRODUCTS:
            raise ConnectionError(
                "Unsupported Digiplex product_id: %s" % value.product_id
            )

        serial_number = hexlify(value.serial_number).decode()
        if not any(value.serial_number):
            # Recorded panels report no serial: derive a stable per-installation
            # identity so two panels on one MQTT broker do not merge.
            digest = hashlib.sha256(describe_connection().encode()).hexdigest()
            serial_number = f"digiplex_{digest[:8]}"

        panel = cls(core, reply)
        core.install_panel(panel)
        return panel, DetectedPanel(
            product_id=value.product_id,
            model="Digiplex DGP",
            firmware_version="{}.{} build {:#06x}".format(
                value.firmware.version, value.firmware.revision, value.firmware_build
            ),
            serial_number=serial_number,
        )

    @staticmethod
    async def _wait_for_session(core):
        """Send StartCommunication until the panel accepts it (command 0x00)."""
        deadline = time.monotonic() + DETECT_DEADLINE
        while True:
            try:
                reply = await core.send_wait(
                    parsers.StartCommunication,
                    args={"source_id": 0},
                    reply_expected=[0x0, 0x7],
                    retries=1,
                )
            except asyncio.TimeoutError:
                reply = None

            if reply is not None and reply.fields.value.po.command == 0x0:
                return reply

            if reply is None:
                logger.info(
                    "Digiplex panel did not reply. Waiting %ds before retry",
                    SESSION_RELEASE_SILENCE,
                )
            else:
                logger.info(
                    "Digiplex panel reports a busy session. Waiting %ds of "
                    "line silence for the panel to release it",
                    SESSION_RELEASE_SILENCE,
                )

            if time.monotonic() + SESSION_RELEASE_SILENCE >= deadline:
                raise ConnectionError("Panel did not release its previous session")
            await asyncio.sleep(SESSION_RELEASE_SILENCE)

    def build_close_connection(self):
        # No logout command: the generic CloseConnection frame is an error
        # and would reset the panel's session release timer.
        return None

    @property
    def status_request_addresses(self):
        return list(self._status_read_lengths.keys())

    def get_message(self, name: str) -> Construct:
        try:
            clsmembers = dict(inspect.getmembers(parsers))
            if name in clsmembers:
                return clsmembers[name]
        except ResourceWarning:
            pass

        return super().get_message(name)

    def parse_message(
        self, message: bytes, direction="topanel"
    ) -> typing.Optional[Container]:
        if message is None or len(message) < 2:
            return None

        if direction == "frompanel":
            # NOTE: the init response has product_id 0 (DIGIPLEX_v13), which
            # the generic Panel.parse_message rejects ("message[4] > 0") -
            # issue #257 root cause number two.
            if message[0] == 0x00:
                return parsers.StartCommunicationResponse.parse(message)
            if message[0] >> 4 == 0x1:
                return parsers.InitializeCommunicationResponse.parse(message)
            if message[0] >> 4 == 0x7:
                return parsers.ErrorMessage.parse(message)
            if message[0] >> 4 == 0x5:
                return parsers.ReadRAMResponse.parse(message)

            # 0x4 = MONITOR response (the panel echoes the command frame)
            if message[0] >> 4 == 0x4:
                return parsers.PerformPartitionAction.parse(message)

            # 0xE = event frames. We do not interpret them yet (offsets still
            # being confirmed) - just log the raw bytes so a single keypad
            # action reveals the real layout.
            if message[0] >> 4 == 0xE:
                logger.info("Digiplex: event frame %s", message.hex(" "))
                return parsers.EventResponse.parse(message)

        return super().parse_message(message, direction)

    async def initialize_communication(self, password) -> bool:
        """Digiplex login: echo the init response with the PC password (BCD)
        in bytes [10..11]. Bytes [8..9] carry the panel module ID and are
        copied unchanged. Verified live - no installer code is needed."""
        if not self.init_response_raw:
            logger.error("Digiplex login impossible: no StartCommunication response")
            return False

        payload = parsers.build_login(
            self.init_response_raw, self.encode_password(password)
        )
        reply = await self.core.send_wait(message=payload, reply_expected=[0x1, 0x7])

        if reply is None:
            logger.error("Digiplex login failed: no reply")
            return False

        if reply.fields.value.po.command == 0x1:
            logger.info("Authentication Success")
            return True

        error = self.get_error_message(reply.fields.value.message)
        logger.error("Digiplex login rejected: %s", error)
        raise AuthenticationFailed("Wrong PASSWORD")

    async def load_definitions(self) -> dict:
        """The DGP EEPROM definition layout is unknown; no definitions."""
        return {}

    async def load_labels(self) -> dict:
        """Zone labels are read straight from EEPROM: 16 byte slots, \0
        separates words (e.g. 'vaiku\\0pietu\\0lang'). DGP-848 uses 0x2000
        for zones 1-48; DGP-NE96 uses 0x0430 for zones 1-96. Read in 32 byte
        blocks (two zones per block), which proved the most reliable way (no
        timeouts during the EEPROM dump).

        The zone definition layout of this family is unknown, so which zones
        are in use cannot be read from the panel: zones 1-<zone count> are
        published unless ``LIMITS["zone"]`` restricts them. Unlabelled zones
        get a "Zone <n>" fallback; their keys are allocated after the labelled
        zones, so a fallback never changes the key of a labelled zone.
        Partitions 1-<partition count> are published unless
        ``LIMITS["partition"]`` restricts them; ``DIGIPLEX_PARTITION_NAMES``
        only supplies their labels.
        """
        data = defaultdict(dict)
        raw = bytearray()
        failed = set()
        label_base = self._zone_labels_base
        zone_count = self._zone_count
        for base in range(label_base, label_base + zone_count * 16, 32):
            chunk = await self._read_eeprom(base, 32)
            if len(chunk) != 32:
                first = (base - label_base) // 16 + 1
                failed.update((first, first + 1))
                chunk = bytes(32)
            raw.extend(chunk)

        labels = {
            i: self.decode_label(bytes(raw[(i - 1) * 16 : i * 16])).strip()
            for i in range(1, zone_count + 1)
        }
        # A failed read on reconnect keeps the zone already published (key
        # reserved first), so its MQTT topics do not change.
        known = self.core.storage.get_container("zone")
        elements = {}
        for i in failed & set(known):
            elements[i] = self.label_element("zone", i, known[i]["label"])
            elements[i]["key"] = known[i]["key"]

        # Keys are allocated over all zones (labelled first) before LIMITS is
        # applied, so neither fallbacks nor LIMITS change a labelled zone's key.
        rest = [i for i in range(1, zone_count + 1) if i not in elements]
        named = [i for i in rest if labels[i]]
        unnamed = [i for i in rest if not labels[i]]
        for i in named + unnamed:
            elements[i] = self.label_element("zone", i, labels[i])
            elements[i]["label"] = labels[i] or f"Zone {i}"

        # A duplicate label gets a suffixed key. When explicit zone names are
        # configured, a spare duplicate is only published if it is named there.
        original_keys = defaultdict(list)
        for i, element in elements.items():
            original_keys[element["key"].lower()].append(i)
        duplicate_ids = {
            i for ids in original_keys.values() if len(ids) > 1 for i in ids[1:]
        }

        self._make_keys_unique(elements.values())

        configured = set(cfg.ZONE_NAMES or {})
        only_labelled = bool(configured)
        self._filter_properties = bool(configured or cfg.ZONE_TYPES)
        for i in self._selected("zone", zone_count):
            element = elements[i]
            if only_labelled:
                if not labels[i] and i not in known:
                    continue
                if i in duplicate_ids and element["key"] not in configured:
                    continue
            data["zone"][i] = element
            self._zone_device_class[i] = zone_device_class(element["key"])
        self._zones = set(data["zone"])

        partition_names = {
            int(k): v for k, v in (cfg.DIGIPLEX_PARTITION_NAMES or {}).items()
        }
        partition_elements = {
            i: self.label_element(
                "partition", i, partition_names.get(i) or f"Partition {i}"
            )
            for i in range(1, self._partition_count + 1)
        }
        self._make_keys_unique(partition_elements.values())
        for i in self._selected("partition", self._partition_count, partition_names):
            data["partition"][i] = partition_elements[i]
        self._partitions = set(data["partition"])

        logger.info(
            "Digiplex: labels loaded from EEPROM - zones %s, partitions %s",
            sorted(self._zones),
            sorted(self._partitions),
        )
        return dict(data)

    @staticmethod
    def _make_keys_unique(elements) -> None:
        """Suffix a key already taken by an earlier element with the element
        ID (e.g. zones 7 and 24 are both 'garazo vartai' -> 'garazo_vartai_24')."""
        keys = set()  # case-insensitive: HA lowercases entity IDs
        for element in elements:
            while element["key"].lower() in keys:
                element["key"] = f"{element['key']}_{element['id']}"
            keys.add(element["key"].lower())

    @staticmethod
    def _selected(elem_type: str, supported: int, configured=()) -> list:
        """IDs 1..supported, restricted by ``LIMITS[elem_type]``. Configured IDs
        beyond what this driver reads are reported instead of silently dropped."""
        selected = get_limits_for_type(elem_type, list(range(1, supported + 1)))
        unsupported = sorted(
            {i for i in [*selected, *configured] if not 1 <= i <= supported}
        )
        if unsupported:
            logger.warning(
                "Digiplex: %s %s not supported (only 1-%d are read)",
                elem_type,
                unsupported,
                supported,
            )
        return sorted({i for i in selected if 1 <= i <= supported})

    async def _read_eeprom(self, address: int, count: int) -> bytes:
        """EEPROM read (address without the 0x8000 bit). A longer timeout is
        used because EEPROM reads are occasionally slow; on failure an empty
        result is returned."""
        try:
            reply = await self.core.send_wait(
                message=parsers.build_read_ram(address, count),
                reply_expected=lambda m, a=address: m.fields.value.po.command == 0x5
                and m.fields.value.address == a,
                timeout=3.0,
                retries=2,
            )
        except asyncio.TimeoutError:
            logger.warning("Digiplex EEPROM read at %#x timed out", address)
            return b""
        return reply.fields.value.data[:count] if reply is not None else b""

    async def request_status(self, nr: int):
        count = self._status_read_lengths[nr]
        reply = await self.core.send_wait(
            message=parsers.build_read_ram(nr, count),
            reply_expected=lambda m, a=nr: m.fields.value.po.command == 0x5
            and m.fields.value.address == a,
            timeout=2.0,  # weak WiFi link: latency spikes up to ~1 s
            retries=2,  # fewer retries means fewer late replies
        )
        if reply is None:
            raise StatusRequestException("No reply to status request: %#x" % nr)

        result = self.handle_status(reply, self._parser_map)
        if result is None:
            return None

        self._keep_published(result)
        self._log_partition_changes(result)
        return result

    def _keep_published(self, result):
        """Publish only the zones, partitions and properties this zone type has.

        Property filtering is opt-in: when zone names or ZONE_TYPES are
        configured, tamper is published only for zone types with a tamper
        switch (motion, glass break, siren/cabinet), and a pure tamper zone
        exposes only the tamper bit. A stock configuration keeps every
        property, as published by the merged driver.
        """
        selections = (
            ("zone_open", self._zones),
            ("zone_tamper", self._zones),
            ("partition_status", self._partitions),
        )
        for key, published in selections:
            if key not in result:
                continue

            kept = {i: v for i, v in result[key].items() if i in published}
            if self._filter_properties and key == "zone_tamper":
                kept = {
                    i: v
                    for i, v in kept.items()
                    if publishes_tamper(self._zone_device_class.get(i, "motion"))
                }
            elif self._filter_properties and key == "zone_open":
                kept = {
                    i: v
                    for i, v in kept.items()
                    if publishes_open(self._zone_device_class.get(i, "motion"))
                }
            result[key] = kept

    def _log_partition_changes(self, result):
        """Log partition changes only when they happen, so the add-on log
        alone shows every arm/disarm without extra tooling."""
        if "partition_status" not in result:
            return

        # NE96 polls partitions in two pages; merge each page into the cached
        # state before comparing so unchanged pages do not log repeatedly.
        partitions = dict(self._last_partitions or {})
        partitions.update(
            {
                key: self._partition_state(value)
                for key, value in result["partition_status"].items()
            }
        )
        if partitions != self._last_partitions:
            logger.info("Digiplex: partitions %s", partitions)
            self._last_partitions = partitions

    @staticmethod
    def _partition_state(value) -> str:
        if not value.get("arm"):
            return "disarmed"
        return "perimeter" if value.get("arm_stay") else "armed"

    # control_zones / control_outputs / send_panic / dump_memory stay
    # NotImplementedError: the PGM/siren command set of this family is not
    # documented yet (control of partitions is implemented above).

    def _is_partition_ack(self, reply, request: bytes) -> bool:
        """Is ``reply`` an acknowledgement of the MONITOR ``request``?

        DGP-848 echoes the four partition bytes; DGP-NE96 answers with a
        generic ``42 00 ... 00 42`` frame and zero partition bytes, or with a
        partial echo for DISARM ALL (``66 66 00 00`` for request ``66 66 66 66``).
        """
        command = reply.fields.value.po.command
        if command == 0x7:
            return True
        if command != 0x4:
            return False

        partitions = reply.fields.value.partitions
        if partitions == request[2:6]:
            return True
        if not self._is_ne96:
            return False
        if partitions == bytes(4):
            return True

        # Recorded DISARM ALL partial echo: request 66 66 66 66 -> 66 66 00 00.
        # Keep this exact so a delayed echo of another partition selection is
        # not taken as an acknowledgement.
        return request[2:6] == b"\x66\x66\x66\x66" and partitions == b"\x66\x66\x00\x00"

    async def control_partitions(self, partitions: list, command: str) -> bool:
        """Arm/disarm partitions via the MONITOR (0x40) frame.

        The DGP-848 echoes the frame; the DGP-NE96 answers with a generic
        ``42 00 ... 00 42`` ack. An ErrorMessage (0x70) means the command was
        rejected.
        """
        code = parsers.PARTITION_ACTION_COMMANDS.get(command)
        if code is None:
            logger.warning('Partition command "%s" is not supported', command)
            return False

        try:
            selected = [int(partition) for partition in partitions]
        except (TypeError, ValueError):
            logger.warning("Invalid Digiplex partition selection: %r", partitions)
            return False
        if not selected or any(
            not 1 <= partition <= self._partition_count for partition in selected
        ):
            logger.warning(
                "Unsupported Digiplex partition selection: %r (supported: 1-%d)",
                partitions,
                self._partition_count,
            )
            return False

        message = parsers.build_partition_action(dict.fromkeys(selected, code))
        # Match the echo to this frame: a late echo of an earlier command must
        # not be taken as this command's acknowledgement. The DGP-NE96 answers
        # with a generic 0x42 ack and zero partition bytes instead of echoing
        # the request, so accept that form only on NE panels.
        reply = await self.core.send_wait(
            message=message,
            reply_expected=lambda m: self._is_partition_ack(m, message),
            timeout=2.0,
            retries=1,
        )

        if reply is None:
            logger.warning('Partition command "%s" failed: no reply', command)
            return False

        if reply.fields.value.po.command == 0x7:
            error = self.get_error_message(reply.fields.value.message)
            logger.warning('Partition command "%s" rejected: %s', command, error)
            return False

        logger.info(
            'Partition command "%s" accepted for partitions %s', command, partitions
        )
        return True


# Keep the original name available for integrations importing it directly.
Panel_DGP848 = PanelDGP848
