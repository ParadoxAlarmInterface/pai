import asyncio
import logging
import os

import requests

from paradox.config import config as cfg
from paradox.event import EventLevel
from paradox.interfaces.text.core import ConfiguredAbstractTextInterface

logger = logging.getLogger("PAI").getChild(__name__)


class HomeAssistantNotificationsTextInterface(ConfiguredAbstractTextInterface):
    """Interface Class using Home Assistant"""

    def __init__(self, alarm):
        super().__init__(
            alarm,
            cfg.HOMEASSISTANT_NOTIFICATIONS_EVENT_FILTERS,
            cfg.HOMEASSISTANT_NOTIFICATIONS_ALLOW_EVENTS,
            cfg.HOMEASSISTANT_NOTIFICATIONS_IGNORE_EVENTS,
            cfg.HOMEASSISTANT_NOTIFICATIONS_MIN_EVENT_LEVEL,
        )

        self.api_url = "http://supervisor/core/api/services/:domain/:service"
        if cfg.HOMEASSISTANT_NOTIFICATIONS_API_URL:
            self.api_url = cfg.HOMEASSISTANT_NOTIFICATIONS_API_URL

        self.token = os.environ.get("SUPERVISOR_TOKEN")
        if cfg.HOMEASSISTANT_NOTIFICATIONS_API_TOKEN:
            self.token = cfg.HOMEASSISTANT_NOTIFICATIONS_API_TOKEN
        if not self.token:
            logger.error(
                f'"SUPERVISOR_TOKEN" environment variable must be set to use {__class__.__name__}'
            )
        self._send_lock = asyncio.Lock()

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
                logger.exception("Error sending Home Assistant notification")

    def send_message(self, message: str, level: EventLevel):
        if not self.token:
            logger.warning(
                "Unable to send a notification to Home Assistant. No token is set."
            )
            return

        url = self.api_url.replace(":domain", "notify").replace(
            ":service", cfg.HOMEASSISTANT_NOTIFICATIONS_NOTIFIER_NAME
        )

        data = {}

        if cfg.HOMEASSISTANT_NOTIFICATIONS_LOVELACE_URI:
            # iOS
            data["url"] = cfg.HOMEASSISTANT_NOTIFICATIONS_LOVELACE_URI
            # Android
            data["clickAction"] = cfg.HOMEASSISTANT_NOTIFICATIONS_LOVELACE_URI

        if level == EventLevel.CRITICAL:
            data.update(
                {
                    # iOS
                    "push": {
                        "interruption-level": "critical",
                    },
                    # Android
                    "ttl": 0,
                    "priority": "high",
                    "channel": "alarm_stream",
                }
            )

        payload = {
            "message": message,
            "title": cfg.HOMEASSISTANT_NOTIFICATIONS_TITLE,
            "data": data,
        }

        headers = {"Authorization": f"Bearer {self.token}"}

        res = requests.post(url, json=payload, headers=headers, timeout=10)
        if res.status_code == 200:
            logger.info(f"Notification sent: {message}, level={level}")
        else:
            logger.error(
                f"Failed to send notification: code={res.status_code}, text: {res.text}"
            )
