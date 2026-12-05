"""Config flow for Devialet IP Control."""
from __future__ import annotations

from ipaddress import IPv4Address
import logging
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_ANNOUNCE_VOLUME,
    CONF_SCAN_INTERVAL,
    DEFAULT_ANNOUNCE_VOLUME,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MANUFACTURER,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .devialet_api import DevialetAPI, DevialetConnectionError, DevialetError

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

_LOGGER = logging.getLogger(__name__)

HOST_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str})


async def _async_probe(hass: HomeAssistant, host: str) -> tuple[str, str]:
    """Return (unique_id, title) for the device at host."""
    api = DevialetAPI(host, async_get_clientsession(hass))
    return _device_identity(await api.get_device_info(), host)


def _device_identity(info: dict[str, Any], host: str) -> tuple[str, str]:
    """Return (unique_id, title) from device info."""
    unique_id = info.get("deviceId") or info.get("serial") or host
    title = info.get("deviceName") or info.get("model") or MANUFACTURER
    return unique_id, title


class DevialetConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Devialet IP Control."""

    VERSION = 1

    _host: str
    _title: str
    _placeholders: dict[str, str]

    async def _async_try_probe(
        self, host: str, errors: dict[str, str]
    ) -> tuple[str, str] | None:
        try:
            return await _async_probe(self.hass, host)
        except DevialetConnectionError:
            errors["base"] = "cannot_connect"
        except DevialetError:
            errors["base"] = "invalid_response"
        except Exception:
            _LOGGER.exception("Unexpected error probing %s", host)
            errors["base"] = "unknown"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the speaker's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            if probed := await self._async_try_probe(host, errors):
                unique_id, title = probed
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured(updates={CONF_HOST: host})
                return self.async_create_entry(title=title, data={CONF_HOST: host})

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(HOST_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a speaker found on the network.

        The announcement has the serial number but not the deviceId that
        entries are keyed on, so ask the speaker. A speaker that's already
        configured gets its address updated.
        """
        if not isinstance(discovery_info.ip_address, IPv4Address):
            return self.async_abort(reason="not_ipv4")
        host = str(discovery_info.ip_address)
        try:
            info = await DevialetAPI(host, async_get_clientsession(self.hass)).get_device_info()
        except DevialetError as err:
            _LOGGER.debug("Discovered %s, but can't read it: %s", host, err)
            return self.async_abort(reason="cannot_connect")

        unique_id, title = _device_identity(info, host)
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        self._host = host
        self._title = title
        model = info.get("model") or MANUFACTURER
        self.context["title_placeholders"] = {"name": title}
        self._placeholders = {"name": title, "model": model}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding a discovered speaker."""
        if user_input is not None:
            return self.async_create_entry(title=self._title, data={CONF_HOST: self._host})
        self._set_confirm_only()
        return self.async_show_form(
            step_id="zeroconf_confirm", description_placeholders=self._placeholders
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address of an existing speaker."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            if probed := await self._async_try_probe(host, errors):
                await self.async_set_unique_id(probed[0])
                self._abort_if_unique_id_mismatch(reason="wrong_device")
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_HOST: host}
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                HOST_SCHEMA, user_input or entry.data
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return DevialetOptionsFlow()


class DevialetOptionsFlow(OptionsFlow):
    """Handle Devialet options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SCAN_INTERVAL,
                    default=self.config_entry.options.get(
                        CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                    ),
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL),
                ),
                vol.Optional(
                    CONF_ANNOUNCE_VOLUME,
                    default=self.config_entry.options.get(
                        CONF_ANNOUNCE_VOLUME, DEFAULT_ANNOUNCE_VOLUME
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
