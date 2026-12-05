import asyncio
import importlib
import sys
import threading
import types
from types import SimpleNamespace
from unittest import mock

import pytest

from paradox.event import EventLevel


@pytest.fixture
def signal_module(mocker):
    gi = types.ModuleType("gi")
    repository = types.ModuleType("gi.repository")
    repository.GLib = mock.Mock()
    gi.repository = repository
    pydbus = types.ModuleType("pydbus")
    pydbus.SystemBus = mock.Mock()
    mocker.patch.dict(
        sys.modules, {"gi": gi, "gi.repository": repository, "pydbus": pydbus}
    )
    module = importlib.import_module("paradox.interfaces.text.signal")
    yield module
    sys.modules.pop("paradox.interfaces.text.signal", None)


async def test_notification_send_does_not_block_loop_or_send_after_stop(signal_module):
    interface = signal_module.SignalTextInterface(None)
    interface.signal = mock.Mock()
    client = interface.signal
    started = threading.Event()
    release = threading.Event()

    def send(*args):
        started.set()
        if not release.wait(5):
            raise TimeoutError("test timed out")

    client.sendMessage.side_effect = send
    notification = SimpleNamespace(
        sender="other", level=EventLevel.WARN, message="alarm"
    )
    first = asyncio.create_task(interface.handle_notify(notification))
    try:
        assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        assert not first.done()
        second = asyncio.create_task(interface.handle_notify(notification))
        await asyncio.sleep(0)
        interface.stop()
    finally:
        release.set()
        await first
    await second
    client.sendMessage.assert_called_once_with(
        "alarm", [], signal_module.cfg.SIGNAL_CONTACTS
    )
