import asyncio
import importlib
import json
import sys
import threading
import types
from types import SimpleNamespace
from unittest import mock

import pytest

from paradox.event import EventLevel
from paradox.lib import ps


@pytest.fixture
def pushbullet(mocker):
    try:
        importlib.import_module("pushbullet")
        importlib.import_module("ws4py.client")
    except ModuleNotFoundError:
        package = types.ModuleType("ws4py")
        package.__path__ = []
        client = types.ModuleType("ws4py.client")
        client.WebSocketBaseClient = type("WebSocketBaseClient", (), {})
        manager = types.ModuleType("ws4py.manager")
        manager.WebSocketManager = mock.Mock()
        dependency = types.ModuleType("pushbullet")
        dependency.Pushbullet = mock.Mock()
        mocker.patch.dict(
            sys.modules,
            {
                "pushbullet": dependency,
                "ws4py": package,
                "ws4py.client": client,
                "ws4py.manager": manager,
            },
        )
    module = importlib.import_module("paradox.interfaces.text.pushbullet")
    yield module
    sys.modules.pop("paradox.interfaces.text.pushbullet", None)


def test_ignores_own_push_with_custom_device_name(pushbullet, mocker):
    ws = object.__new__(pushbullet.PushBulletWSClient)
    ws._api_lock = threading.Lock()
    ws.pb = mock.Mock()
    ws.pb.get_pushes.return_value = [
        {"direction": "self", "title": "custom", "body": "alarm"}
    ]
    ws.interface = mock.Mock()
    mocker.patch.object(pushbullet.cfg, "PUSHBULLET_DEVICE", "custom")

    ws.received_message(json.dumps({"type": "tickle", "subtype": "push"}))

    ws.interface.handle_command.assert_not_called()


def test_new_device_uses_configured_name(pushbullet, mocker):
    mocker.patch.object(pushbullet.WebSocketBaseClient, "__init__", return_value=None)
    api = mocker.patch.object(pushbullet, "Pushbullet").return_value
    api.devices = []
    mocker.patch.object(pushbullet, "WebSocketManager")
    mocker.patch.object(pushbullet.cfg, "PUSHBULLET_DEVICE", "custom")

    pushbullet.PushBulletWSClient(mock.Mock(), "wss://example.test")

    api.new_device.assert_called_once_with(nickname="custom", icon="system")


async def test_connect_and_send_do_not_block_event_loop(pushbullet, mocker):
    started = threading.Event()
    release = threading.Event()
    client = mocker.patch.object(pushbullet, "PushBulletWSClient").return_value

    def connect():
        started.set()
        if not release.wait(5):
            raise TimeoutError("test timed out")

    client.connect.side_effect = connect
    interface = pushbullet.PushbulletTextInterface(None)
    notification = SimpleNamespace(
        level=EventLevel.WARN, sender="other", message="alarm"
    )
    task = asyncio.create_task(interface.run())
    try:
        assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        sending = asyncio.create_task(interface.handle_notify(notification))
        await asyncio.sleep(0)
        client.send_message.assert_not_called()
        release.set()
        await asyncio.gather(task, sending)
        client.send_message.assert_called_once_with("alarm")
    finally:
        release.set()
        interface.stop()
        ps.pub.unsubscribe(interface.handle_panel_event, ps.PREFIX + "events")
        ps.pub.unsubscribe(interface.handle_notify, ps.PREFIX + "notifications")


async def test_stopping_during_connect_closes_late_connection(pushbullet, mocker):
    started = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    client = mocker.patch.object(pushbullet, "PushBulletWSClient").return_value

    def connect():
        started.set()
        if not release.wait(5):
            raise TimeoutError("test timed out")

    client.connect.side_effect = connect
    client.stop.side_effect = closed.set
    interface = pushbullet.PushbulletTextInterface(None)
    interface.start()
    try:
        assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        interface.stop()
        await asyncio.sleep(0)
        release.set()
        assert await asyncio.get_running_loop().run_in_executor(None, closed.wait, 2)
    finally:
        release.set()
        ps.pub.unsubscribe(interface.handle_panel_event, ps.PREFIX + "events")
        ps.pub.unsubscribe(interface.handle_notify, ps.PREFIX + "notifications")


async def test_sending_does_not_block_event_loop_or_send_after_stop(pushbullet, caplog):
    started = threading.Event()
    release = threading.Event()
    interface = pushbullet.PushbulletTextInterface(None)
    interface.pb_ws = mock.Mock()
    client = interface.pb_ws

    def send(message):
        started.set()
        if not release.wait(5):
            raise TimeoutError("test timed out")

    interface.pb_ws.send_message.side_effect = send
    notification = SimpleNamespace(
        level=EventLevel.WARN, sender="other", message="alarm"
    )
    task = asyncio.create_task(interface.handle_notify(notification))
    try:
        assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        assert not task.done()
        queued = asyncio.create_task(interface.handle_notify(notification))
        await asyncio.sleep(0)
        interface.stop()
    finally:
        release.set()
        await task
    await queued
    client.send_message.assert_called_once_with("alarm")
    assert "Pushbullet not available" in caplog.text
