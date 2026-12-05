import asyncio
import json
import logging
import threading
import time

from pushbullet import Pushbullet
from ws4py.client import WebSocketBaseClient
from ws4py.manager import WebSocketManager

from paradox.config import config as cfg
from paradox.event import EventLevel, Notification
from paradox.interfaces.text.core import (
    AsyncConfiguredTextInterface,
    strip_command_prefix,
)
from paradox.lib import ps

# Pushbullet interface.
# Only exposes critical status changes and accepts commands

logger = logging.getLogger("PAI").getChild(__name__)


class PushBulletWSClient(WebSocketBaseClient):
    name = "pushbullet"

    def __init__(self, interface, url):
        """Initializes the PB WS Client"""
        super().__init__(url)

        self.pb = Pushbullet(cfg.PUSHBULLET_KEY)
        self._api_lock = threading.Lock()
        self.manager = WebSocketManager()
        self.interface = interface

        self.device = None
        for device in self.pb.devices:
            if device.nickname == cfg.PUSHBULLET_DEVICE:
                logger.debug("Device found")
                self.device = device
                break
        else:
            logger.warning("Device not found. Creating Pushbullet device")
            self.device = self.pb.new_device(
                nickname=cfg.PUSHBULLET_DEVICE, icon="system"
            )

    def stop(self):
        self.terminate()
        self.manager.stop()

    def handshake_ok(self):
        """Callback trigger when connection succeeded"""
        logger.info("Handshake OK")
        self.manager.add(self)
        self.manager.start()
        for chat in self.pb.chats:
            logger.debug(f"Associated contacts: {chat}")

        # Receiving pending messages
        self.received_message(json.dumps({"type": "tickle", "subtype": "push"}))

        self.send_message("Active")

    def received_message(self, message):
        """Handle Pushbullet message. It should be a command"""
        logger.debug(f"Received Message {message}")

        try:
            message = json.loads(str(message))
        except Exception:
            logger.exception("Unable to parse message")
            return

        if message["type"] == "tickle" and message["subtype"] == "push":
            now = time.time()
            with self._api_lock:
                pushes = self.pb.get_pushes(
                    modified_after=int(now) - 20, limit=1, filter_inactive=True
                )
            for p in pushes:

                # Ignore messages send by us
                if (
                    p.get("direction") == "self"
                    and p.get("title") == cfg.PUSHBULLET_DEVICE
                ):
                    # logger.debug('Ignoring message sent')
                    continue

                if p.get("direction") == "outgoing" or p.get("dismissed"):
                    # logger.debug('Ignoring outgoing dismissed')
                    continue

                command = strip_command_prefix(
                    p.get("body"), cfg.PUSHBULLET_COMMAND_PREFIX
                )
                if command is None:
                    logger.debug("Ignoring push without command prefix")
                    continue

                if (
                    p.get("sender_email_normalized") in cfg.PUSHBULLET_CONTACTS
                    or p.get("direction") == "self"
                ):
                    future = asyncio.run_coroutine_threadsafe(
                        self.interface.handle_command(command),
                        self.interface.alarm.work_loop,
                    )
                    ret = future.result(10)

                    m = "PB {}: {}".format(p.get("sender_email_normalized"), ret)
                    logger.info(m)
                else:
                    m = "PB {} (UNK): {}".format(
                        p.get("sender_email_normalized"), p.get("body")
                    )
                    logger.warning(m)

                self.send_message(m)
                ps.sendNotification(
                    Notification(sender=self.name, message=m, level=EventLevel.INFO)
                )

    def unhandled_error(self, error):
        logger.error(f"{error}")

        try:
            self.terminate()
        except Exception:
            logger.exception("Closing Pushbullet WS")

        self.close()

    def send_message(self, msg, dstchat=None):
        if dstchat is None:
            dstchat = self.pb.chats

        if not isinstance(dstchat, list):
            dstchat = [dstchat]
        # Push to self
        with self._api_lock:
            self.device.push_note(cfg.PUSHBULLET_DEVICE, msg)

        for chat in dstchat:
            if chat.email in cfg.PUSHBULLET_CONTACTS:
                try:
                    with self._api_lock:
                        self.pb.push_note(cfg.PUSHBULLET_DEVICE, msg, chat=chat)
                except Exception:
                    logger.exception("Sending message")
                    time.sleep(5)


class PushbulletTextInterface(AsyncConfiguredTextInterface):
    """Interface Class using Pushbullet"""

    def __init__(self, alarm):
        super().__init__(
            alarm,
            cfg.PUSHBULLET_EVENT_FILTERS,
            cfg.PUSHBULLET_ALLOW_EVENTS,
            cfg.PUSHBULLET_IGNORE_EVENTS,
            cfg.PUSHBULLET_MIN_EVENT_LEVEL,
        )
        self.name = PushBulletWSClient.name
        self.pb_ws = None

    async def run(self):
        await super().run()
        async with self._send_lock:
            future = asyncio.get_running_loop().run_in_executor(None, self._connect)
            try:
                self.pb_ws = await asyncio.shield(future)
            except asyncio.CancelledError:
                future.add_done_callback(self._close_pending_connection)
                raise
            except Exception:
                logger.exception("Could not connect to Pushbullet service")

        logger.info("Pushbullet Interface Started")

    def _connect(self):
        client = PushBulletWSClient(
            self, f"wss://stream.pushbullet.com/websocket/{cfg.PUSHBULLET_KEY}"
        )
        try:
            client.connect()
        except Exception:
            client.stop()
            raise
        return client

    @staticmethod
    def _close_pending_connection(future):
        try:
            future.result().stop()
        except Exception:
            logger.exception("Could not close pending Pushbullet connection")

    def stop(self):
        """Stops the Pushbullet interface"""
        super().stop()
        client, self.pb_ws = self.pb_ws, None
        if client is not None:
            client.stop()

    def send_message(self, message: str, level: EventLevel):
        client = self.pb_ws
        if client is not None:
            client.send_message(message)
        else:
            logger.warning("Pushbullet not available when sending message")
