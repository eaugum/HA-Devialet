"""Stream detail sensors."""
from __future__ import annotations

from custom_components.devialet.const import API_CURRENT_SOURCE
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .test_init import _setup

DETAILS = {
    "sample_rate": "sensor.living_room_sample_rate",
    "bit_depth": "sensor.living_room_bit_depth",
    "channels": "sensor.living_room_channels",
}


async def _setup_enabled(hass: HomeAssistant, aioclient_mock, config_entry, device_state) -> None:
    """Set up, then enable the sensors as a user would."""
    await _setup(hass, aioclient_mock, config_entry, device_state)
    registry = er.async_get(hass)
    for entity_id in DETAILS.values():
        registry.async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_stream_details_are_hidden_diagnostics(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    registry = er.async_get(hass)
    for entity_id in DETAILS.values():
        entry = registry.async_get(entity_id)
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_codec_is_a_visible_diagnostic(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """The codec sits with the other stream details, but is on by default."""
    await _setup(hass, aioclient_mock, config_entry, device_state)
    entry = er.async_get(hass).async_get("sensor.living_room_codec")
    assert entry.disabled_by is None
    assert entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_stream_details(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    """As a Phantom I reports them for optical PCM."""
    device_state[API_CURRENT_SOURCE]["streamInfo"] = {
        "bitDepth": 16,
        "channels": "2.0",
        "codec": "pcm",
        "lossless": False,
        "samplingRate": 48000,
        "supported": True,
    }
    await _setup_enabled(hass, aioclient_mock, config_entry, device_state)

    sample_rate = hass.states.get(DETAILS["sample_rate"])
    assert float(sample_rate.state) == 48.0
    assert sample_rate.attributes["unit_of_measurement"] == "kHz"
    assert sample_rate.attributes["friendly_name"] == "Living Room Sample rate"
    assert hass.states.get(DETAILS["bit_depth"]).state == "16"
    assert hass.states.get(DETAILS["channels"]).state == "2.0"


async def test_stream_details_unknown_without_stream(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_CURRENT_SOURCE]["streamInfo"] = {"samplingRate": 0, "bitDepth": 0}
    await _setup_enabled(hass, aioclient_mock, config_entry, device_state)
    for entity_id in DETAILS.values():
        assert hass.states.get(entity_id).state == "unknown"


async def test_track_sensors(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    registry = er.async_get(hass)
    for name in ("artist", "track", "album"):
        registry.async_update_entity(f"sensor.living_room_{name}", disabled_by=None)
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.living_room_artist").state == "Artist"
    assert hass.states.get("sensor.living_room_track").state == "Song"
    assert hass.states.get("sensor.living_room_album").state == "Album"
