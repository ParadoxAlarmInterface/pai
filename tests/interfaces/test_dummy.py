from types import SimpleNamespace
from unittest import mock

from paradox.event import EventLevel
from paradox.interfaces.text import dummy


async def test_notification_respects_configured_minimum_level(mocker):
    mocker.patch.object(dummy.cfg, "DUMMY_MIN_EVENT_LEVEL", "WARN")
    log = mocker.patch.object(dummy.logger, "log")
    interface = dummy.DummyInterface(None)

    interface.handle_notify(
        SimpleNamespace(sender="other", message="info", level=EventLevel.INFO)
    )
    log.assert_not_called()

    interface.handle_notify(
        SimpleNamespace(sender="other", message="warning", level=EventLevel.WARN)
    )
    log.assert_called_once_with(EventLevel.WARN, mock.ANY)
