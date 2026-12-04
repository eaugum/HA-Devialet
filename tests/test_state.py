"""The player state follows what the device can actually tell."""
from __future__ import annotations

from custom_components.devialet.const import API_CURRENT_SOURCE
from homeassistant.core import HomeAssistant

from .conftest import PLAYBACK
from .test_init import PLAYER, _setup

OPTICAL = {
    **PLAYBACK,
    "availableOperations": ["play"],
    "metadata": {"title": "", "artist": "", "album": "", "duration": 0},
    "source": {"type": "optical", "sourceId": "src-optical"},
    "streamLock": True,
}


async def test_optical_is_on_not_playing(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """A TV on optical sends silence when paused, and the device still says playing."""
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(PLAYER).state == "on"


async def test_streaming_source_is_playing(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(PLAYER).state == "playing"
