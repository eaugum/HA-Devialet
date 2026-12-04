"""Source select."""
from __future__ import annotations

import pytest

from custom_components.devialet.const import API_CURRENT_SOURCE, API_PLAY_SOURCE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import BASE
from .test_init import _posts, _setup

SELECT = "select.living_room_source"


async def test_entity(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    hass.config.language = "nb"
    await _setup(hass, aioclient_mock, config_entry, device_state)

    state = hass.states.get(SELECT)
    assert state.state == "Spotify Connect"
    # Bluetooth can't be selected over IP Control.
    assert state.attributes["options"] == ["Spotify Connect", "AirPlay", "Optical"]
    assert state.attributes["friendly_name"] == "Living Room Source"

    entry = er.async_get(hass).async_get(SELECT)
    assert entry.unique_id == f"{config_entry.entry_id}_source"
    # Shown under Controls, not Configuration.
    assert entry.entity_category is None


async def test_unknown_while_on_a_source_that_cant_be_selected(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_CURRENT_SOURCE]["source"] = {"type": "bluetooth", "sourceId": "src-bt"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(SELECT).state == "unknown"


async def test_select_source(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    path = API_PLAY_SOURCE.format(source_id="src-optical")
    aioclient_mock.post(f"{BASE}{path}", json={})
    await hass.services.async_call(
        "select", "select_option", {"entity_id": SELECT, "option": "Optical"}, blocking=True
    )
    assert _posts(aioclient_mock) == [(path, {})]


async def test_rejects_unknown_source(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "select", "select_option", {"entity_id": SELECT, "option": "Bluetooth"}, blocking=True
        )
    assert _posts(aioclient_mock) == []
