from contextlib import closing
import http.client
import json
import logging
import re
import time

from paradox.config import config as cfg
from paradox.event import EventLevel
from paradox.interfaces.text.core import AsyncConfiguredTextInterface

logger = logging.getLogger("PAI").getChild(__name__)


def _accepted(result):
    return (
        isinstance(result, dict)
        and result.get("code") == 1000
        and result.get("success", True) is True
    )


class WxPusherTextInterface(AsyncConfiguredTextInterface):
    """Send severity-only reminders to one WxPusher Simple Push recipient."""

    def __init__(self, alarm):
        super().__init__(
            alarm,
            cfg.WXPUSHER_EVENT_FILTERS,
            cfg.WXPUSHER_ALLOW_EVENTS,
            cfg.WXPUSHER_IGNORE_EVENTS,
            cfg.WXPUSHER_MIN_EVENT_LEVEL,
        )
        self._spt = cfg.WXPUSHER_SPT.strip()
        if not re.fullmatch(r"SPT_[A-Za-z0-9_-]+", self._spt):
            raise ValueError("WxPusher requires a valid WXPUSHER_SPT")
        self._retry_after = 0

    def send_message(self, message: str, level: EventLevel):
        if time.monotonic() < self._retry_after:
            logger.warning("WxPusher notification skipped during API cooldown")
            return

        # The original message can contain zone labels, user names or command text.
        payload = {
            "spt": self._spt,
            "contentType": 1,
            "content": f"PAI {level.name} alert. Check your local event log.",
        }
        try:
            with closing(
                http.client.HTTPSConnection("wxpusher.zjiecode.com", timeout=10)
            ) as conn:
                conn.request(
                    "POST",
                    "/api/send/message/simple-push",
                    json.dumps(payload),
                    {"Content-Type": "application/json"},
                )
                response = conn.getresponse()
                if response.status != 200:
                    if response.status == 429:
                        self._retry_after = time.monotonic() + 300
                    elif response.status >= 500:
                        self._retry_after = time.monotonic() + 5
                    logger.error("WxPusher returned HTTP %s", response.status)
                    return
                body = response.read(65537)
                if len(body) > 65536:
                    raise ValueError("Oversized WxPusher response")
                result = json.loads(body)
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            self._retry_after = time.monotonic() + 5
            logger.error("WxPusher request failed or returned an invalid response")
            return

        # A successful request can still have a rejected recipient.
        recipients = result.get("data") if _accepted(result) else None
        if (
            not isinstance(recipients, list)
            or len(recipients) != 1
            or not _accepted(recipients[0])
        ):
            logger.error("WxPusher did not confirm acceptance for the recipient")
            return

        logger.info("WxPusher accepted the notification")
