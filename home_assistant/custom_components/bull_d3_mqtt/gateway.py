"""MQTT transport between Home Assistant and the serial BLE gateway."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from homeassistant.components import mqtt
from homeassistant.components.mqtt import ReceiveMessage
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .cloud import AuthenticationError, CloudError, MosHomeClient, NetworkError
from .const import (
    COMMAND_TIMEOUT,
    CONF_DEVICE_NAME,
    GATEWAY_TIMEOUT,
    PROTOCOL_VERSION,
    TOPIC_PREFIX,
)

_LOGGER = logging.getLogger(__name__)


class GatewayError(HomeAssistantError):
    """A gateway command failed or timed out."""


class D3Gateway:
    """Own the authenticated MQTT bridge for one charger."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        cloud: MosHomeClient,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.cloud = cloud
        self.device_name = str(entry.data[CONF_DEVICE_NAME]).upper()
        self.topic_up = f"{TOPIC_PREFIX}/{self.device_name}/up"
        self.topic_down = f"{TOPIC_PREFIX}/{self.device_name}/down"
        self.state: dict[str, Any] = {}
        self.gateway_online = False
        self.authenticated = False
        self.last_seen = 0.0
        self._listeners: set[Callable[[], None]] = set()
        self._unsubscribe: Callable[[], None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._auth_random: dict[str, str] = {}
        self._auth_cipher: dict[str, bytes] = {}
        self._auth_key: dict[str, str] = {}
        self._auth_session: str | None = None
        self._auth_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._command_lock = asyncio.Lock()
        self._stopped = False

    @property
    def available(self) -> bool:
        return (
            self.gateway_online
            and self.authenticated
            and time.monotonic() - self.last_seen <= GATEWAY_TIMEOUT
        )

    async def async_start(self) -> None:
        self._stopped = False
        self._unsubscribe = await mqtt.async_subscribe(
            self.hass, self.topic_up, self._async_message, qos=1
        )
        self._watchdog_task = self.hass.async_create_task(
            self._watchdog(), f"Bull D3 MQTT watchdog {self.device_name}"
        )
        await self._publish({"type": "hello_request"})

    async def async_stop(self) -> None:
        self._stopped = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._watchdog_task
            self._watchdog_task = None
        for future in self._pending.values():
            if not future.done():
                future.set_exception(GatewayError("gateway stopped"))
        self._pending.clear()
        self._auth_random.clear()
        self._auth_cipher.clear()
        self._auth_key.clear()
        self._auth_session = None
        self.gateway_online = False
        self.authenticated = False
        self._notify()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(listener)

        @callback
        def remove() -> None:
            self._listeners.discard(listener)

        return remove

    @callback
    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()

    async def _watchdog(self) -> None:
        while not self._stopped:
            await asyncio.sleep(15)
            was_online = self.gateway_online
            if time.monotonic() - self.last_seen > GATEWAY_TIMEOUT:
                self.gateway_online = False
                self.authenticated = False
            if was_online != self.gateway_online:
                self._notify()

    async def _publish(self, message: dict[str, Any]) -> None:
        payload = {
            "v": PROTOCOL_VERSION,
            "dn": self.device_name,
            **message,
        }
        # A newline gives the UART receiver an unambiguous boundary after the
        # DTU has delivered one MQTT payload. No key-bearing payload is logged.
        encoded = json.dumps(payload, separators=(",", ":")) + "\n"
        await mqtt.async_publish(
            self.hass, self.topic_down, encoded, qos=1, retain=False
        )

    async def _async_message(self, mqtt_message: ReceiveMessage) -> None:
        try:
            payload = mqtt_message.payload
            if isinstance(payload, bytes):
                payload = payload.decode()
            message = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            _LOGGER.warning("Ignoring invalid D3 gateway JSON on %s", self.topic_up)
            return
        if not isinstance(message, dict) or message.get("v") != PROTOCOL_VERSION:
            _LOGGER.warning("Ignoring unsupported D3 gateway message")
            return
        message_dn = message.get("dn")
        if message_dn is not None and str(message_dn).upper() != self.device_name:
            _LOGGER.warning("Ignoring D3 gateway message for another device")
            return

        self.last_seen = time.monotonic()
        self.gateway_online = True
        message_type = message.get("type")
        _LOGGER.debug("Received D3 gateway message type=%s", message_type)
        if message_type == "heartbeat":
            if "authenticated" in message:
                self.authenticated = bool(message["authenticated"])
            self._notify()
            return
        if message_type == "availability":
            self.gateway_online = bool(message.get("online", True))
            self.authenticated = bool(message.get("authenticated", False))
            self._notify()
            return
        if message_type == "state":
            self.authenticated = True
            self.state.update(
                {
                    key: value
                    for key, value in message.items()
                    if key not in {"v", "type", "dn"}
                }
            )
            self._notify()
            return
        if message_type == "result":
            request_id = message.get("id")
            if not isinstance(request_id, str):
                return
            future = self._pending.get(request_id)
            if future is not None and not future.done():
                future.set_result(message)
            return
        if message_type == "auth_request":
            session_id = message.get("session")
            if isinstance(session_id, str) and session_id:
                if session_id != self._auth_session:
                    _LOGGER.debug("Starting a fresh D3 BLE authentication exchange")
                    self._auth_session = session_id
                    self._auth_random.clear()
                    self._auth_cipher.clear()
                    self._auth_key.clear()
                self.hass.async_create_task(self._async_send_random(session_id))
            return
        if message_type == "auth_cipher":
            session_id = message.get("session")
            cipher = message.get("cipher")
            if isinstance(session_id, str) and isinstance(cipher, str):
                self.hass.async_create_task(self._async_send_key(session_id, cipher))
            return

    async def _async_send_random(self, session_id: str) -> None:
        async with self._auth_lock:
            if self._stopped or session_id != self._auth_session:
                return
            try:
                random_value = self._auth_random.get(session_id)
                if random_value is None:
                    random_value = await self.cloud.async_confirm_random(
                        self.device_name
                    )
                    if self._stopped or session_id != self._auth_session:
                        return
                    self._auth_random = {session_id: random_value}
                    self._auth_cipher.clear()
                    self._auth_key.clear()
                    _LOGGER.debug("Obtained the D3 BLE cloud challenge")
                await self._publish(
                    {
                        "type": "auth_random",
                        "session": session_id,
                        "random": random_value,
                    }
                )
            except AuthenticationError:
                self.entry.async_start_reauth(self.hass)
                await self._publish_auth_error(session_id, "invalid_auth")
            except (CloudError, NetworkError) as error:
                _LOGGER.warning("Could not obtain BLE random: %s", error)
                await self._publish_auth_error(session_id, "cloud_unavailable")

    async def _async_send_key(self, session_id: str, cipher_hex: str) -> None:
        async with self._auth_lock:
            if self._stopped or session_id != self._auth_session:
                return
            random_value = self._auth_random.get(session_id)
            if random_value is None:
                await self._publish_auth_error(session_id, "unknown_session")
                return
            try:
                cipher = bytes.fromhex(cipher_hex)
            except ValueError:
                await self._publish_auth_error(session_id, "invalid_cipher")
                return
            if len(cipher) != 16:
                await self._publish_auth_error(session_id, "invalid_cipher")
                return
            previous_cipher = self._auth_cipher.get(session_id)
            if previous_cipher is not None and previous_cipher != cipher:
                await self._publish_auth_error(session_id, "cipher_changed")
                return
            try:
                key = self._auth_key.get(session_id)
                if key is None:
                    key = await self.cloud.async_confirm_device(
                        self.device_name, random_value, cipher
                    )
                    if self._stopped or session_id != self._auth_session:
                        return
                    self._auth_cipher = {session_id: cipher}
                    self._auth_key = {session_id: key}
                    _LOGGER.debug("Cloud confirmed the D3 BLE device cipher")
                await self._publish(
                    {
                        "type": "auth_key",
                        "session": session_id,
                        "random": random_value,
                        "ble_key": key,
                    }
                )
            except AuthenticationError:
                self.entry.async_start_reauth(self.hass)
                await self._publish_auth_error(session_id, "invalid_auth")
            except (CloudError, NetworkError) as error:
                _LOGGER.warning("Could not confirm BLE device: %s", error)
                await self._publish_auth_error(session_id, "cloud_unavailable")

    async def _publish_auth_error(self, session_id: str, error: str) -> None:
        await self._publish(
            {"type": "auth_error", "session": session_id, "error": error}
        )

    async def async_command(
        self, command: str, value: int | None = None
    ) -> dict[str, Any]:
        """Send one serialized control command and await its correlated result."""
        if not self.available:
            raise GatewayError("D3 MQTT gateway is not authenticated")
        async with self._command_lock:
            request_id = uuid.uuid4().hex
            future: asyncio.Future[dict[str, Any]] = (
                asyncio.get_running_loop().create_future()
            )
            self._pending[request_id] = future
            message: dict[str, Any] = {
                "type": "command",
                "id": request_id,
                "command": command,
            }
            if value is not None:
                message["value"] = value
            try:
                await self._publish(message)
                result = await asyncio.wait_for(future, COMMAND_TIMEOUT)
            except TimeoutError as error:
                raise GatewayError(f"{command} timed out") from error
            finally:
                self._pending.pop(request_id, None)
            if not result.get("ok"):
                raise GatewayError(str(result.get("error") or f"{command} failed"))
            return result
