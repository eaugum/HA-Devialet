"""Config flow tests."""
from __future__ import annotations

from ipaddress import ip_address
from unittest.mock import patch

import aiohttp
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.devialet.const import API_DEVICES_CURRENT, DOMAIN
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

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
        result["flow_id"], {"scan_interval": 30, "announce_volume": 35}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {"scan_interval": 30, "announce_volume": 35}


async def test_options_flow_announce_volume_defaults_to_keep(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 30}
    )
    assert config_entry.options == {"scan_interval": 30, "announce_volume": 0}


def _zeroconf(host: str = HOST) -> ZeroconfServiceInfo:
    """What the speaker announces (a Phantom I on DOS 2.19.1)."""
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        hostname="Phantom108dB-SN0001.local.",
        name="Living Room._devialet-http._tcp.local.",
        port=80,
        type="_devialet-http._tcp.local.",
        properties={
            "firmwareFamily": "DOS",
            "firmwareVersion": "2.19.1.49152",
            "ipControlVersion": "1",
            "manufacturer": "Devialet",
            "model": "Phantom 108 dB",
            "path": "/ipcontrol/v1",
            "serialNumber": "SN0001",
        },
    )


async def _discover(hass: HomeAssistant, info: ZeroconfServiceInfo):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=info
    )


async def test_zeroconf_asks_before_adding(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, device_state
) -> None:
    mock_device(aioclient_mock, device_state)
    result = await _discover(hass, _zeroconf())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["description_placeholders"] == {"name": "Living Room", "model": "Phantom I"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Living Room"
    assert result["data"] == {"host": HOST}
    # Same unique ID as a manually added speaker.
    assert result["result"].unique_id == DEVICE_INFO["deviceId"]


async def test_zeroconf_updates_address_of_configured_speaker(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, device_state
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DEVICE_INFO["deviceId"], data={"host": "192.168.1.9"}
    )
    entry.add_to_hass(hass)
    mock_device(aioclient_mock, device_state)
    result = await _discover(hass, _zeroconf())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["host"] == HOST


async def test_zeroconf_unreachable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", exc=aiohttp.ClientError())
    result = await _discover(hass, _zeroconf())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_zeroconf_ignores_ipv6(hass: HomeAssistant, aioclient_mock) -> None:
    """The API client builds http://<host> URLs, which don't work with IPv6."""
    result = await _discover(hass, _zeroconf("fe80::1"))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_ipv4"
    assert aioclient_mock.call_count == 0


async def test_user_flow_unexpected_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.devialet.config_flow._async_probe", side_effect=RuntimeError
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": HOST}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}


async def test_reconfigure_cannot_connect_shows_form_again(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{BASE}{API_DEVICES_CURRENT}", exc=aiohttp.ClientError())
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": HOST}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reconfigure_updates_host(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry, device_state
) -> None:
    config_entry.add_to_hass(hass)
    mock_device(aioclient_mock, device_state)
    new_host = "192.168.1.60"
    for endpoint, body in device_state.items():
        aioclient_mock.get(f"http://{new_host}{endpoint}", json=body)
    result = await config_entry.start_reconfigure_flow(hass)
    with patch("custom_components.devialet.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": f" {new_host} "}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {"host": new_host}
