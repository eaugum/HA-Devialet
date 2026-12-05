"""Playback controls follow what the current source supports."""
from __future__ import annotations

from custom_components.devialet.const import API_CURRENT_SOURCE, API_PAUSE
from homeassistant.components.media_player import MediaPlayerEntityFeature as F
from homeassistant.core import HomeAssistant

from .conftest import BASE, PLAYBACK
from .test_init import PLAYER, _posts, _setup

ALWAYS = (
    F.VOLUME_STEP
    | F.VOLUME_SET
    | F.VOLUME_MUTE
    | F.STOP
    | F.SELECT_SOURCE
    | F.SELECT_SOUND_MODE
    | F.PLAY_MEDIA
    | F.MEDIA_ANNOUNCE
    | F.BROWSE_MEDIA
)
PLAYBACK_CONTROLS = F.PLAY | F.PAUSE | F.NEXT_TRACK | F.PREVIOUS_TRACK | F.SEEK


def _features(hass: HomeAssistant) -> F:
    return F(hass.states.get(PLAYER).attributes["supported_features"])


async def test_optical_only_offers_play(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """A Phantom I on optical reports availableOperations ["play"]."""
    device_state[API_CURRENT_SOURCE] = {**PLAYBACK, "availableOperations": ["play"]}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert _features(hass) & PLAYBACK_CONTROLS == F.PLAY
    assert _features(hass) & ALWAYS == ALWAYS


async def test_streaming_source_offers_its_operations(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_CURRENT_SOURCE] = {
        **PLAYBACK,
        "availableOperations": ["play", "pause", "next", "previous", "seek", "somethingNew"],
    }
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert _features(hass) == ALWAYS | PLAYBACK_CONTROLS


async def test_all_controls_when_operations_are_unknown(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """Without availableOperations, keep the controls earlier versions had."""
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert _features(hass) == ALWAYS | F.PLAY | F.PAUSE | F.NEXT_TRACK | F.PREVIOUS_TRACK


async def test_stop_works_on_optical(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """Automations that stop every player must not fail on this one."""
    device_state[API_CURRENT_SOURCE] = {**PLAYBACK, "availableOperations": ["play"]}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_PAUSE}", json={})
    await hass.services.async_call(
        "media_player", "media_stop", {"entity_id": [PLAYER]}, blocking=True
    )
    assert _posts(aioclient_mock) == [(API_PAUSE, {})]


async def test_seek_without_operations_when_track_has_length(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_CURRENT_SOURCE] = {
        **PLAYBACK,
        "metadata": {**PLAYBACK["metadata"], "duration": 200000},
    }
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert _features(hass) & F.SEEK
