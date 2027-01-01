import asyncio
import socket
from unittest.mock import AsyncMock

import pytest

from paradox.connections.ip import connection as ip_conn
from paradox.connections.ip.connection import BareIPConnection
from paradox.connections.protocol_base import ConnectionProtocol


@pytest.mark.asyncio
async def test_connect(mocker):
    connection = BareIPConnection(host="localhost", port=1000)

    protocol = mocker.Mock(spec=ConnectionProtocol)
    protocol.is_active.return_value = True

    create_connection_mock = AsyncMock(return_value=(None, protocol))
    mocker.patch.object(
        asyncio.get_event_loop(), "create_connection", create_connection_mock
    )

    assert connection.connected is False

    await connection.connect()

    create_connection_mock.assert_called_once()

    assert connection.connected is True


@pytest.mark.asyncio
async def test_connect_enables_tcp_keepalive(mocker):
    connection = BareIPConnection(host="localhost", port=1000)

    sock = mocker.MagicMock()
    transport = mocker.MagicMock()
    transport.get_extra_info.return_value = sock
    protocol = mocker.Mock(spec=ConnectionProtocol)
    protocol.is_active.return_value = True

    mocker.patch.object(
        asyncio.get_running_loop(),
        "create_connection",
        AsyncMock(return_value=(transport, protocol)),
    )

    assert await connection.connect() is True
    sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)


@pytest.mark.asyncio
async def test_connect_times_out_when_create_connection_hangs(monkeypatch, mocker):
    monkeypatch.setattr(ip_conn, "TCP_CONNECT_TIMEOUT", 0.01)
    connection = BareIPConnection(host="localhost", port=1000)

    async def hang(*args, **kwargs):
        await asyncio.sleep(10)

    mocker.patch.object(asyncio.get_running_loop(), "create_connection", hang)

    assert await connection.connect() is False
    assert connection.connected is False
