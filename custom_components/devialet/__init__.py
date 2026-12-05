"""The Devialet IP Control integration."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.components.media_player import (
    ATTR_MEDIA_VOLUME_LEVEL,
    DOMAIN as MEDIA_PLAYER_DOMAIN,
)
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.helpers.typing import ConfigType

from .const import (
    ATTR_DURATION,
    ATTR_EQ_HIGH,
    ATTR_EQ_LOW,
    ATTR_EQ_PRESET,
    ATTR_NIGHT_MODE,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EQ_PRESETS,
    SERVICE_FADE_VOLUME,
    SERVICE_POWER_OFF_SYSTEM,
    SERVICE_REBOOT_SYSTEM,
    SERVICE_SET_CUSTOM_EQ,
    SERVICE_SET_EQ_PRESET,
    SERVICE_SET_NIGHT_MODE,
)
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .devialet_api import DevialetAPI, DevialetError
from .stream import DevialetStreamView
from .track_info import DevialetCoverView

PLATFORMS = [
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

EQ_GAIN = vol.All(vol.Coerce(float), vol.Range(min=-12.0, max=12.0))


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions, so they exist even before an entry is loaded."""
    hass.http.register_view(DevialetCoverView())
    hass.http.register_view(DevialetStreamView())
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_NIGHT_MODE,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={vol.Required(ATTR_NIGHT_MODE): cv.boolean},
        func="async_set_night_mode",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_EQ_PRESET,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={vol.Required(ATTR_EQ_PRESET): vol.In(EQ_PRESETS)},
        func="async_set_eq_preset",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_CUSTOM_EQ,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={
            vol.Optional(ATTR_EQ_LOW, default=0.0): EQ_GAIN,
            vol.Optional(ATTR_EQ_HIGH, default=0.0): EQ_GAIN,
        },
        func="async_set_custom_eq",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_POWER_OFF_SYSTEM,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema=None,
        func="async_power_off",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_REBOOT_SYSTEM,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema=None,
        func="async_reboot",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_FADE_VOLUME,
        entity_domain=MEDIA_PLAYER_DOMAIN,
        schema={
            vol.Required(ATTR_MEDIA_VOLUME_LEVEL): vol.All(
                vol.Coerce(float), vol.Range(0, 1)
            ),
            vol.Required(ATTR_DURATION): vol.All(
                vol.Coerce(float), vol.Range(0, 3600)
            ),
        },
        func="async_fade_volume",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DevialetConfigEntry) -> bool:
    """Set up Devialet IP Control from a config entry."""
    api = DevialetAPI(entry.data[CONF_HOST], async_get_clientsession(hass))
    coordinator = DevialetCoordinator(
        hass,
        entry,
        api,
        entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )

    # Platforms decide which entities to create from device and system info,
    # so it must be loaded before any of them are set up.
    try:
        await coordinator.async_fetch_static_info()
    except DevialetError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"host": api.host, "error": str(err)},
        ) from err
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    entry.async_on_unload(
        coordinator.async_add_listener(coordinator.volume.async_handle_update)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    # Cancelled automatically when the entry is unloaded.
    entry.async_create_background_task(
        hass, coordinator.async_listen(), f"{entry.domain} push {api.host}"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DevialetConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_options_updated(hass: HomeAssistant, entry: DevialetConfigEntry) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
