"""The max volume cap."""
from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import (
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.devialet.const import API_VOLUME, API_VOLUME_DOWN, API_VOLUME_UP
from custom_components.devialet.volume import UNCONFIRMED_TTL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import BASE, FakePush, mock_device
from .test_init import PLAYER, _posts, _setup
from .test_push import _settle

CAP = "number.living_room_max_volume"


def _accept_posts(aioclient_mock: AiohttpClientMocker) -> None:
    for endpoint in (API_VOLUME, API_VOLUME_UP, API_VOLUME_DOWN):
        aioclient_mock.post(f"{BASE}{endpoint}", json={})


async def _set_cap(hass: HomeAssistant, cap: int) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": CAP, "value": cap}, blocking=True
    )


async def _call(hass: HomeAssistant, service: str, data: dict | None = None) -> None:
    await hass.services.async_call(
        "media_player", service, {"entity_id": PLAYER, **(data or {})}, blocking=True
    )


async def test_cap_entity(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    state = hass.states.get(CAP)
    assert state.state == "100"
    assert state.attributes["friendly_name"] == "Living Room Max volume"
    assert state.attributes["min"] == 1
    assert state.attributes["max"] == 100
    assert state.attributes["step"] == 1
    assert state.attributes["unit_of_measurement"] == "%"
    entry = er.async_get(hass).async_get(CAP)
    assert entry.entity_category is EntityCategory.CONFIG
    assert entry.unique_id == f"{config_entry.entry_id}_max_volume"


async def test_set_volume_above_cap_is_clamped(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_VOLUME] = {"volume": 30}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 40)
    assert hass.states.get(CAP).state == "40"
    await _call(hass, "volume_set", {"volume_level": 0.8})
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 40})]


async def test_volume_up_at_cap_sends_nothing(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 42)
    await _call(hass, "volume_up")
    assert _posts(aioclient_mock) == []
    # Down still works at the cap.
    await _call(hass, "volume_down")
    assert _posts(aioclient_mock) == [(API_VOLUME_DOWN, {})]


async def test_volume_up_below_cap_steps(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 50)
    await _call(hass, "volume_up")
    assert _posts(aioclient_mock) == [(API_VOLUME_UP, {})]


async def test_pushed_volume_above_cap_is_lowered(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    device_state[API_VOLUME] = {"volume": 30}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 40)

    # The second report arrives before the first lowering is confirmed.
    push.send(API_VOLUME, {"volume": 70})
    push.send(API_VOLUME, {"volume": 70})
    await _settle()
    await hass.async_block_till_done()
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 40})]

    # Once confirmed, a new report above the cap is lowered again.
    push.send(API_VOLUME, {"volume": 40})
    push.send(API_VOLUME, {"volume": 55})
    await _settle()
    await hass.async_block_till_done()
    assert _posts(aioclient_mock) == [
        (API_VOLUME, {"volume": 40}),
        (API_VOLUME, {"volume": 40}),
    ]


async def test_failed_lowering_is_retried_on_next_report(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    device_state[API_VOLUME] = {"volume": 30}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 40)
    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{BASE}{API_VOLUME}", json={"error": {"code": "Busy"}})

    push.send(API_VOLUME, {"volume": 70})
    await _settle()
    await hass.async_block_till_done()
    push.send(API_VOLUME, {"volume": 70})
    await _settle()
    await hass.async_block_till_done()
    assert _posts(aioclient_mock) == [
        (API_VOLUME, {"volume": 40}),
        (API_VOLUME, {"volume": 40}),
    ]


async def test_lowering_cap_lowers_volume(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    # With push, no poll follows the command (the fake device would report 42).
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 30)
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 30})]


def _restore_cap(hass: HomeAssistant, cap: int) -> None:
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(CAP, str(cap)),
                {
                    "native_value": cap,
                    "native_min_value": 1,
                    "native_max_value": 100,
                    "native_step": 1,
                    "native_unit_of_measurement": "%",
                },
            )
        ],
    )


async def _setup_with_volume_post(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, **post
) -> None:
    mock_device(aioclient_mock, device_state)
    aioclient_mock.post(f"{BASE}{API_VOLUME}", **post)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_cap_is_restored_after_restart(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    _restore_cap(hass, 30)
    device_state[API_VOLUME] = {"volume": 60}
    await _setup_with_volume_post(
        hass, aioclient_mock, config_entry, device_state, json={}
    )
    assert hass.states.get(CAP).state == "30"
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 30})]


async def test_restored_cap_is_kept_when_lowering_fails(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, caplog
) -> None:
    _restore_cap(hass, 30)
    device_state[API_VOLUME] = {"volume": 60}
    await _setup_with_volume_post(
        hass, aioclient_mock, config_entry, device_state,
        json={"error": {"code": "Busy"}},
    )
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(CAP).state == "30"
    assert "Could not lower the volume" in caplog.text


async def test_cap_is_kept_when_lowering_fails(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_VOLUME}", json={"error": {"code": "Busy"}})
    with pytest.raises(HomeAssistantError) as exc:
        await _set_cap(hass, 30)
    assert exc.value.translation_key == "command_failed"
    assert hass.states.get(CAP).state == "30"


async def test_cap_100_changes_nothing(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _call(hass, "volume_set", {"volume_level": 1.0})
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 100})]


async def test_unconfirmed_lowering_is_sent_again_later(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state,
    push: FakePush, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1000.0
    monkeypatch.setattr("custom_components.devialet.volume.monotonic", lambda: now)
    push.available = True
    device_state[API_VOLUME] = {"volume": 30}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 40)
    push.send(API_VOLUME, {"volume": 70})
    await _settle()
    await hass.async_block_till_done()

    # The lowering was accepted but never took effect (it landed on the
    # previous source, or a sender set the volume back).
    now += UNCONFIRMED_TTL + 1
    push.send(API_VOLUME, {"volume": 70})
    await _settle()
    await hass.async_block_till_done()
    assert _posts(aioclient_mock) == [
        (API_VOLUME, {"volume": 40}),
        (API_VOLUME, {"volume": 40}),
    ]


async def test_old_volume_after_cap_lowering_is_not_lowered_twice(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 30)
    # An unrelated report still carries the old volume.
    push.send(API_VOLUME, {"volume": 42})
    await _settle()
    await hass.async_block_till_done()
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 30})]


async def test_polled_volume_above_cap_is_lowered(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 50)
    device_state[API_VOLUME] = {"volume": 70}
    mock_device(aioclient_mock, device_state)
    _accept_posts(aioclient_mock)
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 50})]
