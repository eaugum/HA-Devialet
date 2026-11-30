"""Async API client for Devialet IP Control."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
import json
import logging
from typing import Any

import aiohttp

from .const import (
    API_BASE,
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_MUTE,
    API_NEXT,
    API_NIGHT_MODE,
    API_NOTIFICATIONS,
    API_PAUSE,
    API_PLAY,
    API_PLAY_SOURCE,
    API_POSITION,
    API_PREVIOUS,
    API_SOURCES,
    API_SYSTEM_POWER_OFF,
    API_SYSTEM_REBOOT,
    API_SYSTEMS_CURRENT,
    API_UNMUTE,
    API_VOLUME,
    API_VOLUME_DOWN,
    API_VOLUME_UP,
    EQ_PRESET_CUSTOM,
    EQ_PRESETS,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=5)
WS_CONNECT_TIMEOUT = 5
WS_HEARTBEAT = 30


class DevialetError(Exception):
    """Base error for the Devialet API."""


class DevialetConnectionError(DevialetError):
    """The device could not be reached."""


class DevialetApiError(DevialetError):
    """The device answered, but with an error."""


class DevialetAPI:
    """Client for the Devialet IP Control HTTP API."""

    def __init__(self, host: str, session: aiohttp.ClientSession) -> None:
        """Initialize the client."""
        self.host = host
        self._session = session
        self._base_url = f"http://{host}"

    async def _request(
        self, method: str, endpoint: str, json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Send a request and return the decoded JSON body.

        Raises DevialetConnectionError when the device can't be reached and
        DevialetApiError when it answers with an error.
        """
        url = f"{self._base_url}{endpoint}"
        try:
            async with self._session.request(
                method, url, json=json, timeout=REQUEST_TIMEOUT
            ) as response:
                try:
                    data = await response.json(content_type=None)
                except ValueError as err:
                    raise DevialetApiError(
                        f"{method} {endpoint}: invalid JSON (HTTP {response.status})"
                    ) from err
                status = response.status
        except (TimeoutError, aiohttp.ClientError) as err:
            raise DevialetConnectionError(f"{method} {endpoint}: {err}") from err

        if isinstance(data, dict) and "error" in data:
            raise DevialetApiError(f"{method} {endpoint}: {data['error']}")
        if status != 200:
            raise DevialetApiError(f"{method} {endpoint}: HTTP {status}")
        return data if isinstance(data, dict) else {}

    async def get(self, endpoint: str) -> dict[str, Any]:
        """GET an endpoint."""
        return await self._request("GET", endpoint)

    async def post(self, endpoint: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST to an endpoint."""
        return await self._request("POST", endpoint, json=data or {})

    # Push notifications

    async def listen_notifications(
        self,
        endpoints: Iterable[str],
        on_connected: Callable[[], None],
        on_notification: Callable[[str, dict[str, Any]], None],
    ) -> None:
        """Subscribe to endpoints and deliver their notifications until disconnected.

        on_connected is called once subscribed. on_notification gets the
        endpoint and its data, which has the same form as a GET of it. The
        device sends the current data of every endpoint right after
        subscribing. Always ends with DevialetConnectionError, or cancellation.
        """
        url = f"ws://{self.host}{API_NOTIFICATIONS}"
        try:
            async with asyncio.timeout(WS_CONNECT_TIMEOUT):
                websocket = await self._session.ws_connect(url, heartbeat=WS_HEARTBEAT)
            async with websocket:
                await websocket.send_json(
                    {
                        "messageType": "subscriptionManagement",
                        "messageData": {
                            "requiredSubscriptions": [
                                endpoint.removeprefix(API_BASE) for endpoint in endpoints
                            ]
                        },
                    }
                )
                on_connected()
                async for message in websocket:
                    if message.type is aiohttp.WSMsgType.TEXT:
                        self._handle_message(message.data, on_notification)
        except (TimeoutError, aiohttp.ClientError) as err:
            raise DevialetConnectionError(f"notifications: {err!r}") from err
        raise DevialetConnectionError("notifications: connection closed")

    def _handle_message(
        self, raw: str, on_notification: Callable[[str, dict[str, Any]], None]
    ) -> None:
        """Handle one websocket message."""
        try:
            message = json.loads(raw)
        except ValueError:
            _LOGGER.debug("%s: invalid notification: %s", self.host, raw)
            return
        if not isinstance(message, dict):
            _LOGGER.debug("%s: unexpected notification: %s", self.host, message)
            return

        message_type = message.get("messageType")
        data = message.get("messageData")
        if message_type == "subscriptionManagement":
            if failed := (data or {}).get("failedSubscriptions"):
                _LOGGER.warning("%s: subscriptions failed: %s", self.host, failed)
            if "error" in message:
                _LOGGER.warning("%s: subscription error: %s", self.host, message["error"])
            return
        subscription = message.get("subscription")
        if (
            message_type != "notification"
            or not isinstance(subscription, str)
            or not isinstance(data, dict)
        ):
            _LOGGER.debug("%s: unexpected notification: %s", self.host, message)
            return
        on_notification(f"{API_BASE}{subscription}", data)

    # Reads

    async def get_device_info(self) -> dict[str, Any]:
        """Return device info (deviceId, serial, model, release, ...)."""
        return await self.get(API_DEVICES_CURRENT)

    async def get_system_info(self) -> dict[str, Any]:
        """Return system info (availableFeatures, systemName, ...)."""
        return await self.get(API_SYSTEMS_CURRENT)

    async def get_volume(self) -> dict[str, Any]:
        """Return the current volume."""
        return await self.get(API_VOLUME)

    async def get_current_source(self) -> dict[str, Any]:
        """Return the current playback state."""
        return await self.get(API_CURRENT_SOURCE)

    async def get_position(self) -> dict[str, Any]:
        """Return the playback position in ms. An error if the source has none."""
        return await self.get(API_POSITION)

    async def get_sources(self) -> dict[str, Any]:
        """Return the available sources."""
        return await self.get(API_SOURCES)

    async def get_night_mode(self) -> dict[str, Any]:
        """Return the night mode state."""
        return await self.get(API_NIGHT_MODE)

    async def get_equalizer(self) -> dict[str, Any]:
        """Return the equalizer settings."""
        return await self.get(API_EQUALIZER)

    # Commands

    async def set_volume(self, volume: int) -> None:
        """Set the volume (0-100)."""
        await self.post(API_VOLUME, {"volume": max(0, min(100, int(volume)))})

    async def volume_up(self) -> None:
        """Step the volume up."""
        await self.post(API_VOLUME_UP)

    async def volume_down(self) -> None:
        """Step the volume down."""
        await self.post(API_VOLUME_DOWN)

    async def play(self) -> None:
        """Resume playback."""
        await self.post(API_PLAY)

    async def pause(self) -> None:
        """Pause playback."""
        await self.post(API_PAUSE)

    async def mute(self) -> None:
        """Mute."""
        await self.post(API_MUTE)

    async def unmute(self) -> None:
        """Unmute."""
        await self.post(API_UNMUTE)

    async def next_track(self) -> None:
        """Skip to the next track."""
        await self.post(API_NEXT)

    async def previous_track(self) -> None:
        """Go to the previous track."""
        await self.post(API_PREVIOUS)

    async def seek(self, position: float) -> None:
        """Seek to a position in seconds."""
        await self.post(API_POSITION, {"position": round(position * 1000)})

    async def play_source(self, source_id: str) -> None:
        """Switch to and play a source."""
        await self.post(API_PLAY_SOURCE.format(source_id=source_id))

    async def set_night_mode(self, enabled: bool) -> None:
        """Turn night mode on or off."""
        await self.post(API_NIGHT_MODE, {"nightMode": "on" if enabled else "off"})

    async def set_eq_preset(self, preset: str) -> None:
        """Select an equalizer preset."""
        if preset not in EQ_PRESETS:
            raise ValueError(f"Invalid EQ preset: {preset}")
        await self.post(API_EQUALIZER, {"preset": preset})

    async def set_custom_eq(self, low: float = 0.0, high: float = 0.0) -> None:
        """Select the custom preset with the given low/high gains (dB)."""
        await self.post(
            API_EQUALIZER,
            {
                "preset": EQ_PRESET_CUSTOM,
                "customEqualization": {
                    "low": {"gain": low},
                    "high": {"gain": high},
                },
            },
        )

    async def power_off_system(self) -> None:
        """Power off the system. It can't be powered on again over IP."""
        await self.post(API_SYSTEM_POWER_OFF)

    async def reboot_device(self) -> None:
        """Restart the device. Requires DOS >= 2.16; the caller checks that."""
        await self.post(API_SYSTEM_REBOOT)
