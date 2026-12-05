import asyncio
import threading
from types import SimpleNamespace
from unittest import mock

import pytest
import requests

from paradox.config import Config
from paradox.event import EventLevel
from paradox.interfaces.text import homeassistant_notifications


@pytest.fixture
async def interface(mocker):
    config = Config()
    config.HOMEASSISTANT_NOTIFICATIONS_API_TOKEN = "test-token"
    config.HOMEASSISTANT_NOTIFICATIONS_NOTIFIER_NAME = "mobile_app_test"
    mocker.patch.object(homeassistant_notifications, "cfg", config)
    return homeassistant_notifications.HomeAssistantNotificationsTextInterface(None)


def test_default_and_configured_title_preserve_notification_payload(
    interface, mocker, monkeypatch
):
    post = mocker.patch.object(homeassistant_notifications.requests, "post")
    post.return_value.status_code = 200
    config = homeassistant_notifications.cfg
    config.HOMEASSISTANT_NOTIFICATIONS_LOVELACE_URI = "/dashboard/alarm"

    interface.send_message("Alarm", EventLevel.CRITICAL)
    args, kwargs = post.call_args
    assert args == ("http://supervisor/core/api/services/notify/mobile_app_test",)
    assert kwargs["headers"] == {"Authorization": "Bearer test-token"}
    assert kwargs["timeout"] == 10
    assert kwargs["json"] == {
        "message": "Alarm",
        "title": "Paradox",
        "data": {
            "url": "/dashboard/alarm",
            "clickAction": "/dashboard/alarm",
            "push": {"interruption-level": "critical"},
            "ttl": 0,
            "priority": "high",
            "channel": "alarm_stream",
        },
    }

    monkeypatch.delenv("PAI_HOMEASSISTANT_NOTIFICATIONS_TITLE", raising=False)
    mocker.patch.object(config, "_find_config")
    mocker.patch.object(
        config,
        "_read_config",
        return_value={"HOMEASSISTANT_NOTIFICATIONS_TITLE": "My home"},
    )
    config.load()
    interface.send_message("Armed", EventLevel.INFO)
    assert post.call_args.kwargs["json"] == {
        "message": "Armed",
        "title": "My home",
        "data": {"url": "/dashboard/alarm", "clickAction": "/dashboard/alarm"},
    }


async def test_requests_do_not_block_event_loop_and_are_serialized(interface, mocker):
    started = threading.Event()
    release = threading.Event()
    sent = []

    def post(url, json, headers, timeout):
        sent.append(json["message"])
        started.set()
        if not release.wait(5):
            raise TimeoutError("test timed out")
        return mock.Mock(status_code=200)

    mocker.patch.object(homeassistant_notifications.requests, "post", side_effect=post)
    mocker.patch.object(interface.event_filter, "match", return_value=True)
    notification = SimpleNamespace(
        level=EventLevel.WARN, sender="other", message="first"
    )
    event = SimpleNamespace(level=EventLevel.WARN, message="second")

    first_task = asyncio.create_task(interface.handle_notify(notification))
    try:
        assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        second_task = asyncio.create_task(interface.handle_panel_event(event))
        await asyncio.sleep(0)
        assert sent == ["first"]
    finally:
        release.set()
    await asyncio.gather(first_task, second_task)
    assert sent == ["first", "second"]


async def test_request_timeout_is_logged(interface, mocker, caplog):
    mocker.patch.object(
        homeassistant_notifications.requests, "post", side_effect=requests.Timeout()
    )
    notification = SimpleNamespace(
        level=EventLevel.WARN, sender="other", message="Alarm"
    )

    await interface.handle_notify(notification)

    assert (
        "Error sending notification from HomeAssistantNotificationsTextInterface"
        in caplog.text
    )
