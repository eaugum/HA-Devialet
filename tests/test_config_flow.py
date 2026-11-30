"""Config flow tests."""
from __future__ import annotations

import aiohttp
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.devialet.const import API_DEVICES_CURRENT, DOMAIN
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import BASE, DEVICE_INFO, HOST, mock_device


async def test_user_flow_creates_entry(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, device_state, config_entry
) -> None:
    mock_device(aioclient_mock, device_state)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": f" {HOST} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Living Room"
    assert result["data"] == {"host": HOST}
    assert result["result"].unique_id == DEVICE_INFO["deviceId"]


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", exc=aiohttp.ClientError())
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_invalid_response(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", status=404, text="nope")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST}
    )
    assert result["errors"] == {"base": "invalid_response"}


async def test_user_flow_two_devices_without_device_id(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Devices without deviceId fall back to serial, not a shared 'unknown'."""
    MockConfigEntry(domain=DOMAIN, unique_id="SN-A", data={"host": "10.0.0.1"}).add_to_hass(hass)
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", json={"serial": "SN-B"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "SN-B"


async def test_user_flow_already_configured_updates_host(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, device_state
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DEVICE_INFO["deviceId"], data={"host": "10.0.0.9"}
    )
    entry.add_to_hass(hass)
    mock_device(aioclient_mock, device_state)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["host"] == HOST


async def test_reconfigure_rejects_other_device(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry, device_state
) -> None:
    config_entry.add_to_hass(hass)
    device_state[API_DEVICES_CURRENT]["deviceId"] = "someone-else"
    mock_device(aioclient_mock, device_state)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"


async def test_options_flow(hass: HomeAssistant, config_entry) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 30}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {"scan_interval": 30}
