"""The Devialet IP Control integration."""
from __future__ import annotations

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .devialet_api import DevialetAPI, DevialetError

PLATFORMS = [
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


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
        raise ConfigEntryNotReady(f"Cannot reach {api.host}: {err}") from err
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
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
