"""Fixtures for the Devialet tests."""
from __future__ import annotations

import copy
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.devialet.const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_NIGHT_MODE,
    API_SOURCES,
    API_SYSTEMS_CURRENT,
    API_VOLUME,
    DOMAIN,
)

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
