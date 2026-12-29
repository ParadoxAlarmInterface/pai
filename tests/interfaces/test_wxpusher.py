import json
import logging

import pytest

from paradox.config import Config
from paradox.event import Event, EventLevel, LiveEvent, Notification
from paradox.interfaces.interface_manager import InterfaceManager
from paradox.interfaces.text import wxpusher


@pytest.fixture
async def interface(mocker):
    mocker.patch.object(wxpusher.cfg, "WXPUSHER_SPT", " SPT_test ")
    return wxpusher.WxPusherTextInterface(None)


@pytest.fixture
def api(mocker):
    connection = mocker.patch.object(
        wxpusher.http.client, "HTTPSConnection"
    ).return_value
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"code":1000,"success":true,"data":[{"code":1000}]}'
    return connection, response


async def test_configuration_and_registration(monkeypatch, mocker):
    cfg = Config()
    assert cfg.WXPUSHER_ENABLE is False
    monkeypatch.setattr(wxpusher, "cfg", cfg)
    manager = InterfaceManager(None, cfg)
    register = mocker.patch.object(manager, "register")
    manager.start()
    register.assert_not_called()

    values = {"WXPUSHER_ENABLE": True, "WXPUSHER_MIN_EVENT_LEVEL": "ERROR"}
    monkeypatch.setattr(cfg, "_find_config", lambda loc=None: None)
    monkeypatch.setattr(cfg, "_read_config", lambda: values)
    monkeypatch.setenv("PAI_WXPUSHER_SPT", "SPT_test")
    cfg.load()
    manager.start()
    register.assert_called_once()
    channel = register.call_args.args[0]
    assert isinstance(channel, wxpusher.WxPusherTextInterface)
    assert channel.min_level == EventLevel.ERROR


@pytest.mark.parametrize("spt", ["", "  ", "SPT_", "SPT_a,b", "invalid"])
async def test_invalid_spt_is_not_registered(mocker, spt, api):
    mocker.patch.object(wxpusher.cfg, "WXPUSHER_SPT", spt)
    with pytest.raises(ValueError, match="WXPUSHER_SPT"):
        wxpusher.WxPusherTextInterface(None)
    wxpusher.http.client.HTTPSConnection.assert_not_called()


async def test_opt_in_live_event_filter(mocker, api):
    mocker.patch.object(wxpusher.cfg, "WXPUSHER_SPT", "SPT_test")
    mocker.patch.object(wxpusher.cfg, "WXPUSHER_EVENT_FILTERS", [])
    mocker.patch.object(wxpusher.cfg, "WXPUSHER_ALLOW_EVENTS", [(1, -1)])
    mocker.patch.object(wxpusher.cfg, "WXPUSHER_IGNORE_EVENTS", [(1, 2)])
    channel = wxpusher.WxPusherTextInterface(None)
    event = mocker.Mock(spec=LiveEvent, level=EventLevel.WARN, major=1, minor=2)
    await channel.handle_panel_event(event)
    connection, _ = api
    connection.request.assert_not_called()
    event.minor = 3
    await channel.handle_panel_event(event)
    connection.request.assert_called_once()


async def test_filters_and_redacted_payload(interface, api, caplog):
    connection, _ = api
    caplog.set_level(logging.INFO)
    event = Event()
    event.tags = ["trouble", "clock"]
    event.level = EventLevel.ERROR
    await interface.handle_panel_event(event)
    await interface.handle_notify(Notification("other", "secret", EventLevel.INFO))
    await interface.handle_notify(
        Notification(interface.name, "secret", EventLevel.CRITICAL)
    )
    connection.request.assert_not_called()

    event.tags = ["trouble"]
    await interface.handle_panel_event(event)
    await interface.handle_notify(Notification("other", "secret", EventLevel.WARN))
    assert connection.close.call_count == connection.request.call_count == 2
    wxpusher.http.client.HTTPSConnection.assert_called_with(
        "wxpusher.zjiecode.com", timeout=10
    )
    for call, level in zip(connection.request.call_args_list, ["ERROR", "WARN"]):
        method, path, body, headers = call.args
        assert (method, path) == ("POST", "/api/send/message/simple-push")
        assert headers == {"Content-Type": "application/json"}
        assert json.loads(body) == {
            "spt": "SPT_test",
            "contentType": 1,
            "content": f"PAI {level} alert. Check your local event log.",
        }
    assert "WxPusher accepted" in caplog.text
    assert "SPT_test" not in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        pytest.param(b"x" * 65537, id="oversized"),
        b"null",
        b'{"code":1001,"msg":"secret","data":[{"code":1000}]}',
        b'{"code":1000,"success":false,"data":[{"code":1000}]}',
        b'{"code":1000,"data":[]}',
        b'{"code":1000,"data":[null]}',
        b'{"code":1000,"data":[{"code":1000},{"code":1000}]}',
        b'{"code":1000,"data":[{"code":1001,"msg":"secret"}]}',
        b'{"code":1000,"data":[{"code":1000,"success":false}]}',
    ],
)
def test_unconfirmed_recipient(interface, api, caplog, body):
    connection, response = api
    caplog.set_level(logging.INFO)
    response.read.return_value = body
    interface.send_message("secret", EventLevel.ERROR)
    connection.close.assert_called_once()
    assert "WxPusher" in caplog.text
    assert "accepted" not in caplog.text
    assert "SPT_test" not in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.parametrize("status,delay", [(429, 300), (503, 5), (None, 5)])
def test_cooldown(interface, api, mocker, caplog, status, delay):
    connection, response = api
    clock = mocker.patch.object(wxpusher, "time").monotonic
    clock.return_value = 100
    if status is None:
        connection.request.side_effect = [TimeoutError("secret"), None]
    else:
        response.status = status
    interface.send_message("secret", EventLevel.WARN)
    clock.return_value += delay - 1
    interface.send_message("secret", EventLevel.WARN)
    assert connection.request.call_count == connection.close.call_count == 1
    clock.return_value += 1
    response.status = 200
    interface.send_message("secret", EventLevel.WARN)
    assert connection.request.call_count == connection.close.call_count == 2
    assert "secret" not in caplog.text


def test_redirect_is_not_followed(interface, api, caplog):
    connection, response = api
    response.status = 307
    interface.send_message("secret", EventLevel.WARN)
    connection.request.assert_called_once()
    connection.close.assert_called_once()
    assert "HTTP 307" in caplog.text
