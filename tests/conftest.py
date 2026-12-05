"""Fixtures for the Devialet tests."""
from __future__ import annotations

import asyncio
from collections.abc import Iterator
import copy
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.devialet.const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_NIGHT_MODE,
    API_POSITION,
    API_SOURCES,
    API_SYSTEMS_CURRENT,
    API_VOLUME,
    DOMAIN,
)
from custom_components.devialet.devialet_api import DevialetAPI, DevialetConnectionError
from custom_components.devialet.renderer import DevialetRenderer
from homeassistant.core import HomeAssistant

HOST = "192.168.1.50"
BASE = f"http://{HOST}"

DEVICE_INFO = {
    "deviceId": "abc-123",
    "deviceName": "Living Room",
    "model": "Phantom I",
    "serial": "SN0001",
    "release": {"canonicalVersion": "2.16.1", "version": "2.16.1"},
}
SYSTEM_INFO = {"systemName": "Living Room", "availableFeatures": ["nightMode"]}
PLAYBACK = {
    "playingState": "playing",
    "muteState": "unmuted",
    "source": {"type": "spotifyconnect", "sourceId": "src-spotify"},
    "metadata": {
        "title": "Song",
        "artist": "Artist",
        "album": "Album",
        "coverArtUrl": "http://example.invalid/cover.jpg",
    },
    "streamInfo": {"codec": "AAC", "lossless": False, "supported": True},
}
SOURCES = {
    "sources": [
        {"type": "spotifyconnect", "sourceId": "src-spotify"},
        {"type": "airplay2", "sourceId": "src-airplay"},
        {"type": "optical", "sourceId": "src-optical"},
        {"type": "bluetooth", "sourceId": "src-bt"},
    ]
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture(autouse=True)
def ssdp_network() -> Iterator[None]:
    """Keep the ssdp integration, a dependency, off the network."""
    with (
        patch("homeassistant.components.ssdp.Scanner", autospec=True),
        patch("homeassistant.components.ssdp.Server", autospec=True),
    ):
        yield


@pytest.fixture
def device_state() -> dict[str, Any]:
    """Responses served by the fake device, keyed by endpoint."""
    return {
        API_DEVICES_CURRENT: copy.deepcopy(DEVICE_INFO),
        API_SYSTEMS_CURRENT: copy.deepcopy(SYSTEM_INFO),
        API_CURRENT_SOURCE: copy.deepcopy(PLAYBACK),
        API_VOLUME: {"volume": 42},
        API_SOURCES: copy.deepcopy(SOURCES),
        API_NIGHT_MODE: {"nightMode": "off"},
        API_EQUALIZER: {"enabled": True, "preset": "flat"},
        API_POSITION: {"error": {"code": "PositionNotAvailable"}},
    }


def mock_device(aioclient_mock: AiohttpClientMocker, state: dict[str, Any]) -> None:
    """Register GET responses for every endpoint in state."""
    aioclient_mock.clear_requests()
    for endpoint, body in state.items():
        aioclient_mock.get(f"{BASE}{endpoint}", json=body)


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A config entry for the fake device."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Living Room",
        unique_id=DEVICE_INFO["deviceId"],
        data={"host": HOST},
    )


class FakePush:
    """Stands in for the device's notification websocket.

    Refuses connections until `available` is set. While connected, `send`
    delivers a notification and `drop` closes the connection.
    """

    def __init__(self) -> None:
        self.available = False
        self.connects = 0
        self.subscriptions: list[str] = []
        self.cancelled = False
        self._queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def listen(self, subscriptions, on_connected, on_notification) -> None:
        self.connects += 1
        if not self.available:
            raise DevialetConnectionError("refused")
        self.subscriptions = list(subscriptions)
        on_connected()
        try:
            while (item := await self._queue.get()) is not None:
                on_notification(*item)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise DevialetConnectionError("closed")

    def send(self, endpoint: str, data: dict[str, Any]) -> None:
        self._queue.put_nowait((endpoint, data))

    def drop(self) -> None:
        self._queue.put_nowait(None)


@pytest.fixture(autouse=True)
def push() -> Iterator[FakePush]:
    """Replace the notification websocket. Unavailable unless a test enables it."""
    fake = FakePush()
    with patch.object(
        DevialetAPI, "listen_notifications", new=lambda _api, *args: fake.listen(*args)
    ):
        yield fake


class FakeRenderer:
    """Stands in for the speaker's UPnP renderer.

    `plays` records (url, title, mime_type), `didls` the DIDL properties
    sent with each. `async_wait_finished` blocks until
    `finish()`. Set `play_error` or `wait_error` to make those calls raise.
    """

    def __init__(self) -> None:
        self.plays: list[tuple[str, str, str | None]] = []
        self.didls: list[dict[str, str] | None] = []
        self.stops = 0
        self.play_error: Exception | None = None
        self.wait_error: Exception | None = None
        self._finished = asyncio.Event()

    async def async_play(
        self,
        url: str,
        title: str,
        mime_type: str | None,
        didl: dict[str, str] | None = None,
    ) -> None:
        if self.play_error:
            raise self.play_error
        self._finished.clear()
        self.plays.append((url, title, mime_type))
        self.didls.append(didl)

    async def async_wait_finished(self, timeout: float) -> None:
        if self.wait_error:
            raise self.wait_error
        await self._finished.wait()

    async def async_stop(self) -> None:
        self.stops += 1

    def finish(self) -> None:
        self._finished.set()


@pytest.fixture
def renderer() -> Iterator[FakeRenderer]:
    """Replace the UPnP renderer client."""
    fake = FakeRenderer()
    with (
        patch.object(
            DevialetRenderer, "async_play", new=lambda _r, *a: fake.async_play(*a)
        ),
        patch.object(
            DevialetRenderer,
            "async_wait_finished",
            new=lambda _r, *a: fake.async_wait_finished(*a),
        ),
        patch.object(DevialetRenderer, "async_stop", new=lambda _r: fake.async_stop()),
    ):
        yield fake


async def wait_for_poll(hass: HomeAssistant) -> None:
    """Wait for polls started by a time change.

    Like async_block_till_done(wait_background_tasks=True), but that never
    returns because the push listener runs until the entry is unloaded.
    """
    await hass.async_block_till_done()
    tasks = [
        task
        for task in hass._background_tasks  # noqa: SLF001
        if not task.get_name().startswith(f"{DOMAIN} push")
    ]
    if tasks:
        await asyncio.wait(tasks)
    await hass.async_block_till_done()
