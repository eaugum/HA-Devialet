"""Setup, entities, availability and services."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.devialet.const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_MUTE,
    API_NEXT,
    API_NIGHT_MODE,
    API_PAUSE,
    API_PLAY,
    API_PLAY_SOURCE,
    API_PREVIOUS,
    API_SYSTEM_POWER_OFF,
    API_SYSTEM_REBOOT,
    API_SYSTEMS_CURRENT,
    API_UNMUTE,
    API_VOLUME,
    API_VOLUME_DOWN,
    API_VOLUME_UP,
    DOMAIN,
)
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import BASE, mock_device, wait_for_poll

PLAYER = "media_player.living_room"


async def _setup(hass, aioclient_mock, entry, state) -> None:
    mock_device(aioclient_mock, state)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _posts(aioclient_mock: AiohttpClientMocker) -> list[tuple[str, object]]:
    return [
        (str(url).removeprefix(BASE), data)
        for method, url, data, _ in aioclient_mock.mock_calls
        if method == "POST"
    ]


async def test_setup_creates_entities(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get(PLAYER)
    assert state.state == "playing"
    assert state.attributes["device_class"] == "speaker"
    assert state.attributes["volume_level"] == 0.42
    assert state.attributes["media_title"] == "Song"
    assert state.attributes["source"] == "Spotify Connect"
    assert state.attributes["source_list"] == ["Spotify Connect", "AirPlay", "Optical"]
    assert state.attributes["sound_mode"] == "Flat"
    assert state.attributes["sound_mode_list"] == ["Flat", "Voice", "Custom"]
    assert state.attributes["entity_picture"]
    assert state.attributes["reboot_supported"] is True

    features = state.attributes["supported_features"]
    # Power off can't be undone over IP, so it's a config button, not turn_off.
    assert not features & MediaPlayerEntityFeature.TURN_OFF
    assert not features & MediaPlayerEntityFeature.TURN_ON
    assert not features & MediaPlayerEntityFeature.BROWSE_MEDIA

    assert hass.states.get("switch.living_room_night_mode").state == "off"
    registry = er.async_get(hass)
    for entity_id, name in (
        ("button.living_room_reboot", "Living Room Reboot"),
        ("button.living_room_power_off", "Living Room Power off"),
    ):
        assert hass.states.get(entity_id).attributes["friendly_name"] == name
        assert registry.async_get(entity_id).entity_category is EntityCategory.CONFIG
    assert hass.states.get("sensor.living_room_playback_state").state == "playing"
    assert hass.states.get("sensor.living_room_stream_info").state == "aac"


async def test_unique_ids_are_unchanged(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """Unique IDs match 1.1.0 so existing entities survive the upgrade."""
    await _setup(hass, aioclient_mock, config_entry, device_state)
    registry = er.async_get(hass)
    eid = config_entry.entry_id
    assert registry.async_get(PLAYER).unique_id == eid
    assert registry.async_get("switch.living_room_night_mode").unique_id == f"{eid}_night_mode"
    assert registry.async_get("sensor.living_room_volume").unique_id == f"{eid}_volume"
    assert registry.async_get("button.living_room_reboot").unique_id == f"{eid}_restart"


@pytest.mark.parametrize("version", ["2.9.0", "2.15.4"])
async def test_old_firmware_has_no_restart(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, version
) -> None:
    """2.9.0 must not count as >= 2.16.0 (it did with string comparison)."""
    device_state[API_DEVICES_CURRENT]["release"] = {"canonicalVersion": version}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get("button.living_room_reboot") is None
    assert hass.states.get("button.living_room_power_off") is not None
    assert hass.states.get(PLAYER).attributes["reboot_supported"] is False

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "reboot_system", {"entity_id": PLAYER}, blocking=True
        )
    assert exc.value.translation_key == "reboot_unsupported"
    assert _posts(aioclient_mock) == []


async def test_no_night_mode_switch_without_feature(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_SYSTEMS_CURRENT]["availableFeatures"] = []
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get("switch.living_room_night_mode") is None


async def test_not_ready_when_unreachable(
    hass: HomeAssistant, aioclient_mock, config_entry
) -> None:
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", exc=aiohttp.ClientError())
    aioclient_mock.get(f"{BASE}{API_SYSTEMS_CURRENT}", exc=aiohttp.ClientError())
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unavailable_when_device_goes_away(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(PLAYER).state == "playing"

    aioclient_mock.clear_requests()
    for endpoint in device_state:
        aioclient_mock.get(f"{BASE}{endpoint}", exc=aiohttp.ClientError())
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await wait_for_poll(hass)
    assert hass.states.get(PLAYER).state == STATE_UNAVAILABLE

    # Comes back, and device info is re-read (it may have been updated).
    device_state[API_DEVICES_CURRENT]["release"] = {"canonicalVersion": "2.17.0"}
    mock_device(aioclient_mock, device_state)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=22))
    await wait_for_poll(hass)
    state = hass.states.get(PLAYER)
    assert state.state == "playing"
    assert state.attributes["firmware_version"] == "2.17.0"


async def test_idle_when_no_current_source(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """An error from one endpoint means 'nothing there', not 'device down'."""
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.clear_requests()
    for endpoint, body in device_state.items():
        if endpoint == API_CURRENT_SOURCE:
            aioclient_mock.get(f"{BASE}{endpoint}", json={"error": {"code": "NoCurrentSource"}})
        else:
            aioclient_mock.get(f"{BASE}{endpoint}", json=body)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await wait_for_poll(hass)
    state = hass.states.get(PLAYER)
    assert state.state == "idle"
    assert "media_title" not in state.attributes
    assert hass.states.get("sensor.living_room_playback_state").state == "unknown"


async def test_commands(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    for endpoint in (API_VOLUME, API_EQUALIZER, API_NIGHT_MODE, API_SYSTEM_REBOOT, API_SYSTEM_POWER_OFF,
                     API_PLAY_SOURCE.format(source_id="src-airplay")):
        aioclient_mock.post(f"{BASE}{endpoint}", json={})

    async def call(domain, service, data):
        await hass.services.async_call(domain, service, data, blocking=True)

    await call("media_player", "volume_set", {"entity_id": PLAYER, "volume_level": 0.29})
    await call("media_player", "select_source", {"entity_id": PLAYER, "source": "AirPlay"})
    await call("media_player", "select_sound_mode", {"entity_id": PLAYER, "sound_mode": "Voice"})
    await call(DOMAIN, "set_custom_eq", {"entity_id": PLAYER, "low": 3, "high": -1.5})
    await call(DOMAIN, "set_night_mode", {"entity_id": PLAYER, "night_mode": True})
    await call("button", "press", {"entity_id": "button.living_room_reboot"})
    await call("button", "press", {"entity_id": "button.living_room_power_off"})
    await call(DOMAIN, "power_off_system", {"entity_id": PLAYER})

    assert _posts(aioclient_mock) == [
        (API_VOLUME, {"volume": 29}),
        (API_PLAY_SOURCE.format(source_id="src-airplay"), {}),
        (API_EQUALIZER, {"preset": "voice"}),
        (API_EQUALIZER, {"preset": "custom", "customEqualization": {"low": {"gain": 3.0}, "high": {"gain": -1.5}}}),
        (API_NIGHT_MODE, {"nightMode": "on"}),
        (API_SYSTEM_REBOOT, {}),
        (API_SYSTEM_POWER_OFF, {}),
        (API_SYSTEM_POWER_OFF, {}),
    ]


async def test_command_error_is_reported(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_VOLUME}", json={"error": {"code": "Busy"}})
    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "media_player", "volume_set",
            {"entity_id": PLAYER, "volume_level": 0.5}, blocking=True,
        )
    assert exc.value.translation_key == "command_failed"


async def test_services_only_hit_targeted_device(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """Calling a service on one speaker must not touch another."""
    other_host = "192.168.1.51"
    mock_device(aioclient_mock, device_state)
    for endpoint, body in device_state.items():
        if endpoint == API_DEVICES_CURRENT:
            body = {**body, "deviceId": "other", "deviceName": "Kitchen"}
        aioclient_mock.get(f"http://{other_host}{endpoint}", json=body)
    config_entry.add_to_hass(hass)
    other = MockConfigEntry(domain=DOMAIN, unique_id="other", data={"host": other_host})
    other.add_to_hass(hass)
    # Setting up one entry sets up the domain, which loads both.
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert other.state is ConfigEntryState.LOADED

    aioclient_mock.post(f"http://{other_host}{API_EQUALIZER}", json={})
    aioclient_mock.post(f"{BASE}{API_EQUALIZER}", json={})
    await hass.services.async_call(
        DOMAIN, "set_eq_preset",
        {"entity_id": "media_player.kitchen", "preset": "voice"}, blocking=True,
    )
    posts = [str(url) for m, url, _, _ in aioclient_mock.mock_calls if m == "POST"]
    assert posts == [f"http://{other_host}{API_EQUALIZER}"]


async def test_unload(hass: HomeAssistant, aioclient_mock, config_entry, device_state) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_button_names_are_english_in_other_languages(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """With HA in Norwegian, the restart button must not become 'Omstart'."""
    hass.config.language = "nb"
    await _setup(hass, aioclient_mock, config_entry, device_state)
    state = hass.states.get("button.living_room_reboot")
    assert state.attributes["friendly_name"] == "Living Room Reboot"


async def test_actions_exist_without_entries(hass: HomeAssistant) -> None:
    """The actions are registered when the integration loads, not per entry."""
    assert await async_setup_component(hass, DOMAIN, {})
    for name in (
        "set_night_mode",
        "set_eq_preset",
        "set_custom_eq",
        "power_off_system",
        "reboot_system",
    ):
        assert hass.services.has_service(DOMAIN, name)


async def test_one_endpoint_unreachable_makes_entities_unavailable(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}{API_VOLUME}", exc=aiohttp.ClientError())
    mock_device(aioclient_mock, {k: v for k, v in device_state.items() if k != API_VOLUME})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await wait_for_poll(hass)
    assert hass.states.get(PLAYER).state == STATE_UNAVAILABLE

    # Still down: the device info is fetched again first and fails too.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", exc=aiohttp.ClientError())
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=22))
    await wait_for_poll(hass)
    assert hass.states.get(PLAYER).state == STATE_UNAVAILABLE


async def test_unexpected_poll_error_makes_entities_unavailable(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with patch(
        "custom_components.devialet.devialet_api.DevialetAPI.get_equalizer",
        side_effect=RuntimeError("boom"),
    ):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await wait_for_poll(hass)
    assert hass.states.get(PLAYER).state == STATE_UNAVAILABLE


async def test_source_device_attribute(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_CURRENT_SOURCE]["peerDeviceName"] = "Phone"
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(PLAYER).attributes["source_device"] == "Phone"


@pytest.mark.parametrize("release", [{"canonicalVersion": "not a version"}, {}])
async def test_unusable_firmware_version_has_no_restart(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, release
) -> None:
    device_state[API_DEVICES_CURRENT]["release"] = release
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(PLAYER).attributes["reboot_supported"] is False


@pytest.mark.parametrize(
    ("domain", "service", "data", "endpoint", "body"),
    [
        ("media_player", "volume_up", {}, API_VOLUME_UP, {}),
        ("media_player", "volume_down", {}, API_VOLUME_DOWN, {}),
        ("media_player", "volume_mute", {"is_volume_muted": True}, API_MUTE, {}),
        ("media_player", "volume_mute", {"is_volume_muted": False}, API_UNMUTE, {}),
        ("media_player", "media_play", {}, API_PLAY, {}),
        ("media_player", "media_pause", {}, API_PAUSE, {}),
        ("media_player", "media_stop", {}, API_PAUSE, {}),
        ("media_player", "media_next_track", {}, API_NEXT, {}),
        ("media_player", "media_previous_track", {}, API_PREVIOUS, {}),
        ("media_player", "select_sound_mode", {"sound_mode": "Voice"}, API_EQUALIZER, {"preset": "voice"}),
        (DOMAIN, "set_night_mode", {"night_mode": False}, API_NIGHT_MODE, {"nightMode": "off"}),
        (DOMAIN, "set_eq_preset", {"preset": "voice"}, API_EQUALIZER, {"preset": "voice"}),
        (
            DOMAIN,
            "set_custom_eq",
            {"low": 1, "high": 2},
            API_EQUALIZER,
            {"preset": "custom", "customEqualization": {"low": {"gain": 1.0}, "high": {"gain": 2.0}}},
        ),
        (DOMAIN, "reboot_system", {}, API_SYSTEM_REBOOT, {}),
        (DOMAIN, "power_off_system", {}, API_SYSTEM_POWER_OFF, {}),
    ],
)
async def test_every_command_posts_its_endpoint(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state,
    domain, service, data, endpoint, body,
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{endpoint}", json={})
    await hass.services.async_call(
        domain, service, {"entity_id": PLAYER, **data}, blocking=True
    )
    assert _posts(aioclient_mock) == [(endpoint, body)]


async def test_night_mode_switch(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_NIGHT_MODE}", json={})
    switch = {"entity_id": "switch.living_room_night_mode"}
    await hass.services.async_call("switch", "turn_on", switch, blocking=True)
    await hass.services.async_call("switch", "turn_off", switch, blocking=True)
    assert _posts(aioclient_mock) == [
        (API_NIGHT_MODE, {"nightMode": "on"}),
        (API_NIGHT_MODE, {"nightMode": "off"}),
    ]


async def test_unknown_sound_mode_is_rejected(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            "media_player", "select_sound_mode",
            {"entity_id": PLAYER, "sound_mode": "Nope"}, blocking=True,
        )
    assert exc.value.translation_key == "unknown_sound_mode"
    assert _posts(aioclient_mock) == []


async def test_night_mode_service_needs_the_feature(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_SYSTEMS_CURRENT]["availableFeatures"] = []
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "set_night_mode",
            {"entity_id": PLAYER, "night_mode": True}, blocking=True,
        )
    assert exc.value.translation_key == "night_mode_unsupported"


async def test_changing_options_reloads_the_entry(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        hass.config_entries.async_update_entry(config_entry, options={"scan_interval": 30})
        await hass.async_block_till_done()
    reload.assert_called_once_with(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
