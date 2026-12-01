"""Media duration, position and seek."""
from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.devialet.const import API_CURRENT_SOURCE, API_POSITION
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import BASE, PLAYBACK, FakePush, mock_device, wait_for_poll
from .test_init import PLAYER, _posts, _setup
from .test_push import _settle

TRACK = {
    **PLAYBACK,
    "availableOperations": ["play", "pause", "previous", "next", "seek"],
    "metadata": {**PLAYBACK["metadata"], "duration": 200000},
}


def _track(device_state, position_ms: int) -> None:
    device_state[API_CURRENT_SOURCE] = TRACK
    device_state[API_POSITION] = {"position": position_ms}


async def test_duration_position_and_seek_support(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, freezer: FrozenDateTimeFactory
) -> None:
    _track(device_state, 30000)
    await _setup(hass, aioclient_mock, config_entry, device_state)

    state = hass.states.get(PLAYER)
    assert state.attributes["media_duration"] == 200
    assert state.attributes["media_position"] == 30
    assert state.attributes["media_position_updated_at"] == dt_util.utcnow()
    assert state.attributes["supported_features"] & MediaPlayerEntityFeature.SEEK


async def test_no_position_for_live_sources(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """Optical has duration 0, no position and no seek."""
    device_state[API_CURRENT_SOURCE] = {
        **PLAYBACK,
        "availableOperations": ["play"],
        "metadata": {**PLAYBACK["metadata"], "duration": 0},
    }
    await _setup(hass, aioclient_mock, config_entry, device_state)

    state = hass.states.get(PLAYER)
    assert "media_duration" not in state.attributes
    assert "media_position" not in state.attributes
    assert not state.attributes["supported_features"] & MediaPlayerEntityFeature.SEEK


async def test_seek(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    _track(device_state, 30000)
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_POSITION}", json={})
    await hass.services.async_call(
        "media_player", "media_seek",
        {"entity_id": PLAYER, "seek_position": 42.5}, blocking=True,
    )
    assert _posts(aioclient_mock) == [(API_POSITION, {"position": 42500})]


async def test_pushed_position_only_updates_on_jumps(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    push: FakePush,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The device pushes the position every second; only seeks should write state."""
    push.available = True
    _track(device_state, 30000)
    await _setup(hass, aioclient_mock, config_entry, device_state)
    started = dt_util.utcnow()
    reported = hass.states.get(PLAYER).last_reported

    freezer.tick(timedelta(seconds=5))
    push.send(API_POSITION, {"position": 35100})
    await _settle()
    state = hass.states.get(PLAYER)
    assert state.last_reported == reported
    assert state.attributes["media_position_updated_at"] == started

    push.send(API_POSITION, {"position": 120000})
    await _settle()
    state = hass.states.get(PLAYER)
    assert state.attributes["media_position"] == 120
    assert state.attributes["media_position_updated_at"] == dt_util.utcnow()


async def test_pause_keeps_the_position_reached(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    push: FakePush,
    freezer: FrozenDateTimeFactory,
) -> None:
    push.available = True
    _track(device_state, 30000)
    await _setup(hass, aioclient_mock, config_entry, device_state)

    freezer.tick(timedelta(seconds=10))
    push.send(API_CURRENT_SOURCE, {**TRACK, "playingState": "paused"})
    await _settle()
    state = hass.states.get(PLAYER)
    assert state.state == "paused"
    assert state.attributes["media_position"] == 40
    assert state.attributes["media_position_updated_at"] == dt_util.utcnow()


async def test_paused_position_is_whole_milliseconds(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    push: FakePush,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The estimate has sub-ms float noise (149.37124599999999 on a real device)."""
    push.available = True
    _track(device_state, 30000)
    await _setup(hass, aioclient_mock, config_entry, device_state)

    freezer.tick(timedelta(seconds=10, microseconds=123456))
    push.send(API_CURRENT_SOURCE, {**TRACK, "playingState": "paused"})
    await _settle()
    assert hass.states.get(PLAYER).attributes["media_position"] == 40.123


async def test_poll_keeps_position_when_on_track(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    freezer: FrozenDateTimeFactory,
) -> None:
    _track(device_state, 30000)
    await _setup(hass, aioclient_mock, config_entry, device_state)
    started = dt_util.utcnow()

    freezer.tick(timedelta(seconds=11))
    device_state[API_POSITION] = {"position": 41500}
    mock_device(aioclient_mock, device_state)
    async_fire_time_changed(hass)
    await wait_for_poll(hass)
    assert hass.states.get(PLAYER).attributes["media_position_updated_at"] == started

    freezer.tick(timedelta(seconds=11))
    device_state[API_POSITION] = {"position": 5000}
    mock_device(aioclient_mock, device_state)
    async_fire_time_changed(hass)
    await wait_for_poll(hass)
    state = hass.states.get(PLAYER)
    assert state.attributes["media_position"] == 5
    assert state.attributes["media_position_updated_at"] == dt_util.utcnow()
