"""Translated exceptions."""
from __future__ import annotations

from unittest.mock import patch

import aiohttp
import pytest

from custom_components.devialet.const import (
    API_DEVICES_CURRENT,
    API_SYSTEMS_CURRENT,
    API_VOLUME,
    DOMAIN,
)
from custom_components.devialet.devialet_api import (
    DevialetApiError,
    DevialetConnectionError,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import UpdateFailed

from .conftest import BASE, HOST
from .test_init import PLAYER, _setup


def _check(exc, key, placeholders=None) -> None:
    assert exc.translation_domain == DOMAIN
    assert exc.translation_key == key
    assert exc.translation_placeholders == placeholders


async def test_unknown_source_is_validation_error(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError) as exc:
        await config_entry.runtime_data.async_select_source("Nope")
    _check(exc.value, "unknown_source", {"source": "Nope"})


async def test_unknown_sound_mode_is_validation_error(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    entity = hass.data["entity_components"]["media_player"].get_entity(PLAYER)
    with pytest.raises(ServiceValidationError) as exc:
        await entity.async_select_sound_mode("Nope")
    _check(exc.value, "unknown_sound_mode", {"sound_mode": "Nope"})


async def test_night_mode_unsupported(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_SYSTEMS_CURRENT]["availableFeatures"] = []
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "set_night_mode",
            {"entity_id": PLAYER, "night_mode": True}, blocking=True,
        )
    _check(exc.value, "night_mode_unsupported")


async def test_reboot_unsupported(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_DEVICES_CURRENT]["release"] = {"canonicalVersion": "2.9.0"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "reboot_system", {"entity_id": PLAYER}, blocking=True
        )
    _check(exc.value, "reboot_unsupported", {"version": "2.9.0"})


async def test_reboot_unsupported_unknown_version(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    device_state[API_DEVICES_CURRENT]["release"] = {}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN, "reboot_system", {"entity_id": PLAYER}, blocking=True
        )
    _check(exc.value, "reboot_unsupported", {"version": "unknown"})


async def test_command_failed(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    aioclient_mock.post(f"{BASE}{API_VOLUME}", json={"error": {"code": "Busy"}})
    with pytest.raises(HomeAssistantError) as exc:
        await hass.services.async_call(
            "media_player", "volume_set",
            {"entity_id": PLAYER, "volume_level": 0.5}, blocking=True,
        )
    assert not isinstance(exc.value, ServiceValidationError)
    assert exc.value.translation_domain == DOMAIN
    assert exc.value.translation_key == "command_failed"
    placeholders = exc.value.translation_placeholders
    assert placeholders["command"] == "set_volume_level"
    assert "Busy" in placeholders["error"]


async def test_setup_cannot_connect(
    hass: HomeAssistant, aioclient_mock, config_entry
) -> None:
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", exc=aiohttp.ClientError("boom"))
    aioclient_mock.get(f"{BASE}{API_SYSTEMS_CURRENT}", exc=aiohttp.ClientError("boom"))
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_domain == DOMAIN
    assert config_entry.error_reason_translation_key == "cannot_connect"
    placeholders = config_entry.error_reason_translation_placeholders
    assert placeholders["host"] == HOST
    assert "boom" in placeholders["error"]


async def test_update_cannot_connect(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    coordinator = config_entry.runtime_data
    with (
        patch.object(
            coordinator.api, "get_volume", side_effect=DevialetConnectionError("boom")
        ),
        pytest.raises(UpdateFailed) as exc,
    ):
        await coordinator._async_update_data()
    assert exc.value.translation_domain == DOMAIN
    assert exc.value.translation_key == "cannot_connect"
    assert exc.value.translation_placeholders["host"] == HOST


async def test_update_failed(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    coordinator = config_entry.runtime_data
    with patch.object(
        coordinator, "async_fetch_static_info", side_effect=DevialetApiError("odd")
    ), patch.object(coordinator, "device_info", {}):
        with pytest.raises(UpdateFailed) as exc:
            await coordinator._async_update_data()
    _check(exc.value, "update_failed", {"error": "odd"})
