import binascii

from construct import ValidationError
import pytest

from paradox.hardware import create_panel
from paradox.hardware.evo.parsers import (
    ErrorMessage,
    ReadEEPROMResponse,
    WriteEEPROM,
    WriteEEPROMResponse,
)
from paradox.hardware.parsers import StartCommunicationResponse

ADDRESS = 0x01F2
DATA = b"\x11\x0a"


def with_checksum(packet: str) -> bytes:
    raw = binascii.unhexlify(packet)
    return raw + bytes([sum(raw) & 0xFF])


write_request = with_checksum("6009000001f2110a")
write_response = with_checksum("6207000001f2")
write_error = with_checksum("720400")


def read_response(data: bytes, address=ADDRESS) -> bytes:
    return with_checksum(
        f"52{7 + len(data):02x}0000{address:04x}" + binascii.hexlify(data).decode()
    )


def create_evo192_panel(core=None):
    payload = b"\x00\x00\x00\x00\x05" + b"\x00" * 31 + b"\x05"
    return create_panel(core, StartCommunicationResponse.parse(payload))


class ScriptedCore:
    """Answers like Paradox.send_wait: the first reply that reply_expected accepts."""

    def __init__(self, *replies):
        self.replies = [list(r) for r in replies]
        self.sent = []

    async def send_wait(self, message_type=None, args=None, reply_expected=None, **_):
        self.sent.append(message_type.build(dict(fields=dict(value=args))))
        panel = create_evo192_panel()
        for raw in self.replies.pop(0):
            message = panel.parse_message(raw, direction="frompanel")
            if reply_expected(message):
                return message
        raise TimeoutError()


def build(address, data):
    return WriteEEPROM.build(dict(fields=dict(value=dict(address=address, data=data))))


def test_build_protocol_document_example():
    data = bytes(range(64))
    packet = build(0x10, data)

    assert packet[:6] == binascii.unhexlify("604700000010")
    assert packet[6:70] == data
    assert len(packet) == 71
    assert packet[70] == sum(packet[:70]) & 0xFF


def test_build_short_write():
    assert build(ADDRESS, DATA) == write_request


def test_build_high_address():
    packet = build(0x2ABCD, DATA)

    assert packet[2] == 0x02  # control byte: address bits 17 and 16
    assert packet[4:6] == b"\xab\xcd"
    assert WriteEEPROM.parse(packet).fields.value.address == 0x2ABCD


def test_build_rejects_address_out_of_range():
    with pytest.raises(ValidationError):
        build(0x40000, DATA)


def test_parse_messages():
    panel = create_evo192_panel()

    request = panel.parse_message(write_request).fields.value
    assert request.address == ADDRESS
    assert request.data == DATA
    assert request.control.ram_access is False

    response = panel.parse_message(write_response, direction="frompanel").fields.value
    assert response.po.command == 0x6
    assert response.po.status.Winload_connected
    assert response.address == ADDRESS


def test_parse_confirmation_control_byte_comes_first():
    """As in recorded read replies. The protocol document swaps these two bytes."""
    response = WriteEEPROMResponse.parse(with_checksum("620702050010")).fields.value

    assert response.bus_address == 0x05
    assert response.address == 0x20010


@pytest.mark.parametrize("packet", ["6003", "60ff000001f2110a", "6207"])
def test_malformed_messages_are_dropped(packet):
    panel = create_evo192_panel()

    assert panel.parse_message(with_checksum(packet)) is None
    assert panel.parse_message(with_checksum(packet), direction="frompanel") is None


@pytest.mark.asyncio
async def test_write_is_confirmed_and_read_back():
    core = ScriptedCore([write_response], [read_response(DATA)])

    assert await create_evo192_panel(core).write_eeprom(ADDRESS, DATA) is True
    assert core.sent == [write_request, binascii.unhexlify("5008000001f2024d")]


@pytest.mark.asyncio
async def test_write_ignores_confirmation_of_another_address():
    core = ScriptedCore([with_checksum("620700000010")])

    with pytest.raises(TimeoutError):
        await create_evo192_panel(core).write_eeprom(ADDRESS, DATA)


@pytest.mark.asyncio
async def test_write_refused_by_panel():
    assert ErrorMessage.parse(write_error).fields.value.po.command == 0x7
    core = ScriptedCore([write_error])

    assert await create_evo192_panel(core).write_eeprom(ADDRESS, DATA) is False
    assert len(core.sent) == 1


@pytest.mark.asyncio
async def test_write_read_back_differs():
    assert ReadEEPROMResponse.parse(read_response(b"\x11\x0e"))
    core = ScriptedCore([write_response], [read_response(b"\x11\x0e")])

    assert await create_evo192_panel(core).write_eeprom(ADDRESS, DATA) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address,data",
    [
        (ADDRESS, b""),
        (ADDRESS, bytes(65)),
        (-1, DATA),
        (0x40000, DATA),
        (0x3FFFF, DATA),
        (0x0FFFF, DATA),
    ],
)
async def test_write_rejects_bad_range_without_sending(address, data):
    core = ScriptedCore()

    with pytest.raises(ValueError):
        await create_evo192_panel(core).write_eeprom(address, data)
    assert core.sent == []
