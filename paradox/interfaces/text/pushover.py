import asyncio
from contextlib import closing
import http.client
import json
import logging
import re
import threading
import time
import urllib

from paradox.config import config as cfg
from paradox.event import EventLevel
from paradox.interfaces.text.core import ConfiguredAbstractTextInterface

logger = logging.getLogger("PAI").getChild(__name__)

_level_2_priority = {
    EventLevel.NOTSET: -2,
    EventLevel.DEBUG: -2,
    EventLevel.INFO: -1,
    EventLevel.WARN: 0,
    EventLevel.ERROR: 1,
    EventLevel.CRITICAL: 2,
}


class PushoverTextInterface(ConfiguredAbstractTextInterface):
    """Interface Class using Pushover"""

    def __init__(self, alarm):
        super().__init__(
            alarm,
            cfg.PUSHOVER_EVENT_FILTERS,
            cfg.PUSHOVER_ALLOW_EVENTS,
            cfg.PUSHOVER_IGNORE_EVENTS,
            cfg.PUSHOVER_MIN_EVENT_LEVEL,
        )

        self._send_lock = asyncio.Lock()
        self._thread_lock = threading.Lock()
        self._invalid_tokens = set()
        self._invalid_users = set()
        self._retry_after = 0

    async def handle_notify(self, notification):
        if self.notification_filter(notification):
            await self._send_async(notification.message, notification.level)

    async def handle_panel_event(self, event):
        if self.event_filter.match(event):
            await self._send_async(event.message, event.level)

    async def _send_async(self, message, level):
        async with self._send_lock:
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, self.send_message, message, level
                )
            except Exception:
                logger.exception("Error sending Pushover notification")

    def send_message(self, message: str, level: EventLevel):
        with self._thread_lock:
            for settings in cfg.PUSHOVER_BROADCAST_KEYS:
                user_key = settings["user_key"]
                devices_raw = settings.get("devices")

                if devices_raw == "*" or devices_raw is None:
                    self._send_pushover_message(user_key, message, level)
                else:
                    for device in filter(bool, re.split(r"[\s]*,[\s]*", devices_raw)):
                        self._send_pushover_message(user_key, message, level, device)

    def _send_pushover_message(self, user_key, message, level, device=None):
        token = cfg.PUSHOVER_KEY
        if token in self._invalid_tokens or (token, user_key) in self._invalid_users:
            logger.warning(
                "Pushover notification skipped: credentials were rejected; "
                "message=%s, level=%s, device=%s",
                message,
                level,
                device or "all",
            )
            return
        if time.monotonic() < self._retry_after:
            logger.warning(
                "Pushover notification skipped during API cooldown: "
                "message=%s, level=%s, device=%s",
                message,
                level,
                device or "all",
            )
            return

        params = {
            "token": token,
            "user": user_key,
            "message": message,
            "priority": _level_2_priority.get(level, 0),
            "title": cfg.PUSHOVER_TITLE,
        }
        if device:
            params["device"] = device

        if params["priority"] == 2:
            params["retry"] = 30
            params["expire"] = 10800

        try:
            with closing(
                http.client.HTTPSConnection("api.pushover.net", timeout=10)
            ) as conn:
                conn.request(
                    "POST",
                    "/1/messages.json",
                    urllib.parse.urlencode(params),
                    {"Content-type": "application/x-www-form-urlencoded"},
                )
                response = conn.getresponse()
                status = response.status
                reason = response.reason
                body = response.read()
        except (OSError, http.client.HTTPException):
            self._retry_after = time.monotonic() + 5
            logger.exception("Failed to contact Pushover")
            return

        if self._handle_response(status, reason, body, token, user_key):
            logger.info(
                f"Notification sent: {message}, level={level}, device={device if device else 'all'}"
            )

    def _handle_response(self, status, reason, body, token, user_key):
        try:
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError("response is not an object")
        except ValueError:
            logger.error("Invalid Pushover response: HTTP %s %s", status, reason)
            if status == 429:
                self._retry_after = time.monotonic() + 300
            elif status < 400 or status >= 500:
                self._retry_after = time.monotonic() + 5
            return False

        if status == 200 and result.get("status") == 1:
            return True

        logger.error(
            "Pushover rejected notification: HTTP %s %s, errors=%s, request=%s",
            status,
            reason,
            result.get("errors"),
            result.get("request"),
        )
        if status == 429:
            self._retry_after = time.monotonic() + 300
        elif status < 400 and status != 200 or status >= 500:
            self._retry_after = time.monotonic() + 5
        elif result.get("token") == "invalid":
            self._invalid_tokens.add(token)
        elif result.get("user") == "invalid":
            self._invalid_users.add((token, user_key))
        return False
