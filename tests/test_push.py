"""Push notifications: state updates, fallback polling and reconnects."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from custom_components.devialet import coordinator as coordinator_module
from custom_components.devialet.const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_NIGHT_MODE,
    API_POSITION,
    API_SOURCES,
    API_SYSTEMS_CURRENT,
    API_VOLUME,
)
from homeassistant.core import HomeAssistant

from .conftest import BASE, FakePush
from .test_init import PLAYER, _setup


def _gets(aioclient_mock) -> int:
    return sum(1 for method, *_ in aioclient_mock.mock_calls if method == "GET")


async def _settle() -> None:
    """Let the listener task run (it never finishes, so it can't be awaited)."""
    for _ in range(10):
        await asyncio.sleep(0)


async def test_subscribes_to_everything_it_polls(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert set(push.subscriptions) == {
        API_DEVICES_CURRENT,
        API_SYSTEMS_CURRENT,
        API_CURRENT_SOURCE,
        API_VOLUME,
        API_SOURCES,
        API_NIGHT_MODE,
        API_EQUALIZER,
        API_POSITION,
    }


async def test_notification_updates_state_without_polling(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    gets = _gets(aioclient_mock)

    push.send(API_VOLUME, {"volume": 60})
    push.send(API_CURRENT_SOURCE, {"playingState": "paused", "muteState": "muted"})
    push.send(API_NIGHT_MODE, {"nightMode": "on"})
    await _settle()
    await hass.async_block_till_done()

    state = hass.states.get(PLAYER)
    assert state.attributes["volume_level"] == 0.6
    assert state.state == "paused"
    assert state.attributes["is_volume_muted"] is True
    assert hass.states.get("switch.living_room_night_mode").state == "on"
    assert _gets(aioclient_mock) == gets


async def test_device_info_notification_updates_firmware(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)

    info = {**device_state[API_DEVICES_CURRENT], "release": {"canonicalVersion": "2.19.1"}}
    push.send(API_DEVICES_CURRENT, info)
    await _settle()
    await hass.async_block_till_done()
    assert hass.states.get(PLAYER).attributes["firmware_version"] == "2.19.1"


async def test_unknown_notification_is_ignored(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    push.send("/ipcontrol/v1/somethingNew", {"volume": 1})
    push.send(API_VOLUME, {"volume": 7})
    await _settle()
    await hass.async_block_till_done()
    assert hass.states.get(PLAYER).attributes["volume_level"] == 0.07


async def test_polls_slowly_while_push_is_connected(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    coordinator = config_entry.runtime_data
    assert coordinator.update_interval == timedelta(seconds=10)

    push.available = True
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    await _settle()
    coordinator = config_entry.runtime_data
    assert coordinator.push_connected
    assert coordinator.update_interval == timedelta(
        seconds=coordinator_module.PUSH_SCAN_INTERVAL
    )


async def test_drop_falls_back_to_polling_and_refreshes(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    coordinator = config_entry.runtime_data
    gets = _gets(aioclient_mock)

    push.available = False
    push.drop()
    await _settle()
    await hass.async_block_till_done()

    assert not coordinator.push_connected
    assert coordinator.update_interval == timedelta(seconds=10)
    # Anything missed while the connection was down is fetched right away.
    assert _gets(aioclient_mock) > gets


async def test_reconnects_after_drop(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    push: FakePush,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(coordinator_module, "RECONNECT_MIN", 0)
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert push.connects == 1

    push.drop()
    await _settle()
    await hass.async_block_till_done()
    assert push.connects == 2
    assert config_entry.runtime_data.push_connected

    push.send(API_VOLUME, {"volume": 11})
    await _settle()
    assert hass.states.get(PLAYER).attributes["volume_level"] == 0.11


async def test_retries_when_push_is_refused(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    push: FakePush,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(coordinator_module, "RECONNECT_MIN", 0)
    monkeypatch.setattr(coordinator_module, "RECONNECT_MAX", 0)
    await _setup(hass, aioclient_mock, config_entry, device_state)
    await _settle()
    assert push.connects > 1
    assert not config_entry.runtime_data.push_connected

    push.available = True
    await _settle()
    assert config_entry.runtime_data.push_connected


async def test_commands_do_not_refresh_while_push_is_connected(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    """A GET right after a command can return the old value and undo it in HA."""
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_VOLUME}", json={})
    gets = _gets(aioclient_mock)

    await hass.services.async_call(
        "media_player", "volume_set", {"entity_id": PLAYER, "volume_level": 0.3}, blocking=True
    )
    await hass.async_block_till_done()
    assert _gets(aioclient_mock) == gets


async def test_commands_refresh_without_push(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_VOLUME}", json={})
    gets = _gets(aioclient_mock)

    await hass.services.async_call(
        "media_player", "volume_set", {"entity_id": PLAYER, "volume_level": 0.3}, blocking=True
    )
    await hass.async_block_till_done()
    assert _gets(aioclient_mock) > gets


async def test_unload_stops_listening(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await _settle()
    assert push.cancelled


async def test_system_info_notification_is_stored_and_unknown_endpoint_ignored(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    coordinator = config_entry.runtime_data

    push.send(API_SYSTEMS_CURRENT, {"systemName": "Den", "availableFeatures": []})
    push.send("/ipcontrol/v1/something/else", {"x": 1})
    await _settle()
    await hass.async_block_till_done()

    assert coordinator.system_info["systemName"] == "Den"
    assert hass.states.get(PLAYER).state == "playing"
