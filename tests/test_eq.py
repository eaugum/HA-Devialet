"""EQ preset select and custom EQ numbers."""
from __future__ import annotations

import pytest

from custom_components.devialet.const import (
    API_EQUALIZER,
    API_NIGHT_MODE,
    API_SYSTEMS_CURRENT,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .conftest import BASE, FakePush
from .test_init import _posts, _setup

SELECT = "select.living_room_eq_preset"
LOW = "number.living_room_eq_low"
HIGH = "number.living_room_eq_high"

EQUALIZER = {
    "availablePresets": ["custom", "flat", "voice"],
    "currentEqualization": {"high": {"gain": 0}, "low": {"gain": 0}},
    "customEqualization": {"high": {"gain": 2}, "low": {"gain": 1}},
    "enabled": True,
    "gainRange": {"max": 6, "min": -6, "stepPrecision": 1},
    "preset": "flat",
}


async def test_entities(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = EQUALIZER
    await _setup(hass, aioclient_mock, config_entry, device_state)

    select = hass.states.get(SELECT)
    assert select.state == "flat"
    assert select.attributes["options"] == ["flat", "voice", "custom", "night"]
    assert select.attributes["friendly_name"] == "Living Room EQ preset"

    low = hass.states.get(LOW)
    assert low.state == "1.0"
    assert low.attributes["friendly_name"] == "Living Room EQ low"
    assert low.attributes["unit_of_measurement"] == "dB"
    # The range comes from the device.
    assert (low.attributes["min"], low.attributes["max"], low.attributes["step"]) == (-6, 6, 1)
    assert hass.states.get(HIGH).state == "2.0"

    eid = config_entry.entry_id
    registry = er.async_get(hass)
    assert registry.async_get(SELECT).unique_id == f"{eid}_eq_preset"
    assert registry.async_get(LOW).unique_id == f"{eid}_eq_low"
    assert registry.async_get(HIGH).unique_id == f"{eid}_eq_high"


async def test_default_range_without_gain_range(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = {"enabled": True, "preset": "flat"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    low = hass.states.get(LOW)
    assert low.state == "0.0"
    assert (low.attributes["min"], low.attributes["max"], low.attributes["step"]) == (-12, 12, 0.5)


async def test_no_preset_while_eq_is_disabled(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = {**EQUALIZER, "enabled": False}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(SELECT).state == "unknown"


async def test_no_eq_entities_without_equalizer(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = {"error": {"code": "NotSupported"}}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    for entity_id in (SELECT, LOW, HIGH):
        assert hass.states.get(entity_id) is None


async def test_select_preset(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = EQUALIZER
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_EQUALIZER}", json={})
    await hass.services.async_call(
        "select", "select_option", {"entity_id": SELECT, "option": "voice"}, blocking=True
    )
    assert _posts(aioclient_mock) == [(API_EQUALIZER, {"preset": "voice"})]


async def test_setting_gains_selects_custom(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, push: FakePush
) -> None:
    """Each band keeps the other's value, even before the device reports back."""
    push.available = True
    device_state[API_EQUALIZER] = EQUALIZER
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_EQUALIZER}", json={})

    await hass.services.async_call(
        "number", "set_value", {"entity_id": LOW, "value": 3}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": HIGH, "value": -2}, blocking=True
    )

    def custom(low: float, high: float) -> dict:
        return {
            "preset": "custom",
            "customEqualization": {"low": {"gain": low}, "high": {"gain": high}},
        }

    assert _posts(aioclient_mock) == [
        (API_EQUALIZER, custom(3.0, 2.0)),
        (API_EQUALIZER, custom(3.0, -2.0)),
    ]
    # Shown right away; the device's own report follows by push.
    assert hass.states.get(SELECT).state == "custom"
    assert hass.states.get(LOW).state == "3.0"
    assert hass.states.get(HIGH).state == "-2.0"


async def test_names_are_english_in_other_languages(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    hass.config.language = "nb"
    device_state[API_EQUALIZER] = EQUALIZER
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(SELECT).attributes["friendly_name"] == "Living Room EQ preset"
    assert hass.states.get(LOW).attributes["friendly_name"] == "Living Room EQ low"


async def test_night_mode_is_a_preset(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """The speaker turns the EQ off in night mode, so it shows as its own preset."""
    device_state[API_EQUALIZER] = {**EQUALIZER, "enabled": False}
    device_state[API_NIGHT_MODE] = {"nightMode": "on"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(SELECT).state == "night"
    assert hass.states.get("media_player.living_room").attributes["sound_mode"] == "Night mode"


async def test_select_night_mode(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = EQUALIZER
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_NIGHT_MODE}", json={})
    await hass.services.async_call(
        "select", "select_option", {"entity_id": SELECT, "option": "night"}, blocking=True
    )
    assert _posts(aioclient_mock) == [(API_NIGHT_MODE, {"nightMode": "on"})]


async def test_select_preset_turns_night_mode_off(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """Otherwise the preset would have no effect."""
    device_state[API_EQUALIZER] = {**EQUALIZER, "enabled": False}
    device_state[API_NIGHT_MODE] = {"nightMode": "on"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_NIGHT_MODE}", json={})
    aioclient_mock.post(f"{BASE}{API_EQUALIZER}", json={})
    await hass.services.async_call(
        "media_player", "select_sound_mode",
        {"entity_id": "media_player.living_room", "sound_mode": "Voice"}, blocking=True,
    )
    assert _posts(aioclient_mock) == [
        (API_NIGHT_MODE, {"nightMode": "off"}),
        (API_EQUALIZER, {"preset": "voice"}),
    ]


async def test_no_night_preset_without_night_mode(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = EQUALIZER
    device_state[API_SYSTEMS_CURRENT]["availableFeatures"] = []
    await _setup(hass, aioclient_mock, config_entry, device_state)
    assert hass.states.get(SELECT).attributes["options"] == ["flat", "voice", "custom"]


async def test_night_sound_mode_rejected_without_night_mode(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_EQUALIZER] = EQUALIZER
    device_state[API_SYSTEMS_CURRENT]["availableFeatures"] = []
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "media_player", "select_sound_mode",
            {"entity_id": "media_player.living_room", "sound_mode": "Night mode"}, blocking=True,
        )
