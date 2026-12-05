import asyncio
import json
import logging
import threading
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs

import pytest

from paradox.config import Config
from paradox.event import EventLevel
from paradox.interfaces.text import pushover


@pytest.fixture
async def interface():
    return pushover.PushoverTextInterface(mock.Mock())


@pytest.fixture
def api(mocker):
    connection = mocker.patch.object(
        pushover.http.client, "HTTPSConnection"
    ).return_value
    response = connection.getresponse.return_value
    response.status = 200
    response.reason = "OK"
    response.read.return_value = b'{"status":1,"request":"test-request"}'
    return connection, response


def test_devices_and_emergency_parameters(interface, api, mocker):
    connection, _ = api
    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "token")
    mocker.patch.object(
        pushover.cfg,
        "PUSHOVER_BROADCAST_KEYS",
        [{"user_key": "user", "devices": "phone, tablet"}, {"user_key": "group"}],
    )

    interface.send_message("alarm", EventLevel.CRITICAL)

    payloads = [parse_qs(call.args[2]) for call in connection.request.call_args_list]
    assert [payload.get("device") for payload in payloads] == [
        ["phone"],
        ["tablet"],
        None,
    ]
    assert all(
        payload["priority"] == ["2"]
        and payload["retry"] == ["30"]
        and payload["expire"] == ["10800"]
        for payload in payloads
    )
    assert all(payload["title"] == ["Alarm"] for payload in payloads)
    assert connection.close.call_count == 3
    pushover.http.client.HTTPSConnection.assert_called_with(
        "api.pushover.net", timeout=10
    )


def test_configured_title_is_sent(interface, api, mocker, monkeypatch):
    connection, _ = api
    config = Config()
    monkeypatch.setattr(config, "_find_config", lambda loc=None: None)
    monkeypatch.setattr(
        config, "_read_config", lambda: {"PUSHOVER_TITLE": "Home \U0001f3e0"}
    )
    monkeypatch.delenv("PAI_PUSHOVER_TITLE", raising=False)
    config.load()
    mocker.patch.object(pushover, "cfg", config)

    interface._send_pushover_message("user", "alarm", EventLevel.WARN)

    assert parse_qs(connection.request.call_args.args[2])["title"] == [
        "Home \U0001f3e0"
    ]


def test_rejected_user_is_suppressed_but_other_users_continue(
    interface, api, mocker, caplog
):
    connection, response = api
    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "token")
    mocker.patch.object(
        pushover.cfg,
        "PUSHOVER_BROADCAST_KEYS",
        [{"user_key": "invalid", "devices": "phone,tablet"}, {"user_key": "valid"}],
    )
    response.read.return_value = json.dumps(
        {"status": 0, "user": "invalid", "errors": ["invalid user"], "request": "id"}
    ).encode()
    response.status = 400
    connection.getresponse.side_effect = [
        response,
        mock.Mock(status=200, reason="OK", read=lambda: b'{"status":1}'),
        mock.Mock(status=200, reason="OK", read=lambda: b'{"status":1}'),
    ]

    interface.send_message("alarm", EventLevel.WARN)
    interface.send_message("another", EventLevel.WARN)

    payloads = [parse_qs(call.args[2]) for call in connection.request.call_args_list]
    assert [payload["user"] for payload in payloads] == [
        ["invalid"],
        ["valid"],
        ["valid"],
    ]
    assert "invalid user" in caplog.text
    assert "request=id" in caplog.text
    assert "message=alarm, level=WARN, device=tablet" in caplog.text


def test_invalid_token_and_quota_limit_requests(interface, api, mocker, caplog):
    connection, response = api
    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "token")
    clock = mocker.patch.object(pushover.time, "monotonic", return_value=100)
    response.status = 429
    response.reason = "Too Many Requests"
    response.read.return_value = b'{"status":0,"errors":["quota exceeded"]}'

    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    interface._send_pushover_message("other", "alarm", EventLevel.WARN, "phone")
    assert connection.request.call_count == 1
    assert "message=alarm, level=WARN, device=phone" in caplog.text

    clock.return_value = 400
    response.status = 400
    response.read.return_value = b'{"status":0,"token":"invalid"}'
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    interface._send_pushover_message("other", "alarm", EventLevel.WARN)
    assert connection.request.call_count == 2

    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "new-token")
    response.status = 200
    response.read.return_value = b'{"status":1}'
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    assert connection.request.call_count == 3


def test_transport_failure_closes_and_delays_further_sends(interface, api, mocker):
    connection, _ = api
    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "token")
    clock = mocker.patch.object(pushover.time, "monotonic", return_value=10)
    connection.request.side_effect = [OSError("network error"), None]

    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    assert connection.request.call_count == 1
    assert connection.close.call_count == 1

    clock.return_value = 15
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    assert connection.request.call_count == 2


def test_server_error_pauses_but_does_not_invalidate_credentials(
    interface, api, mocker
):
    connection, response = api
    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "token")
    clock = mocker.patch.object(pushover.time, "monotonic", return_value=10)
    response.status = 500
    response.read.return_value = b'{"status":0,"token":"invalid"}'

    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    assert connection.request.call_count == 1

    clock.return_value = 15
    response.status = 200
    response.read.return_value = b'{"status":1}'
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    assert connection.request.call_count == 2


@pytest.mark.parametrize("body", [b'{"status":0,"errors":["invalid"]}', b"not-json"])
def test_invalid_success_response_is_not_logged_as_sent(
    interface, api, mocker, caplog, body
):
    _, response = api
    caplog.set_level(logging.INFO)
    mocker.patch.object(pushover.cfg, "PUSHOVER_KEY", "token")
    response.read.return_value = body
    interface._send_pushover_message("user", "alarm", EventLevel.WARN)
    assert "Notification sent" not in caplog.text
    assert "Pushover" in caplog.text


async def test_sending_does_not_block_event_loop_and_is_serialized(interface, mocker):
    started = threading.Event()
    release = threading.Event()
    sends = []

    def send(message, level):
        sends.append(message)
        started.set()
        if not release.wait(5):
            raise TimeoutError("test timed out")

    mocker.patch.object(interface, "send_message", side_effect=send)
    notification = SimpleNamespace(
        level=EventLevel.WARN, sender="other", message="first"
    )
    second = SimpleNamespace(level=EventLevel.WARN, sender="other", message="second")

    first_task = asyncio.create_task(interface.handle_notify(notification))
    try:
        assert await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        second_task = asyncio.create_task(interface.handle_notify(second))
        await asyncio.sleep(0)
        assert sends == ["first"]
    finally:
        release.set()
    await asyncio.gather(first_task, second_task)
    assert sends == ["first", "second"]
