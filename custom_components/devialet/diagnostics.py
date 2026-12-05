"""Diagnostics for Devialet IP Control."""
from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import DevialetConfigEntry

# Identify the speaker. They also appear nested, e.g. in the system's device
# list and on every source.
TO_REDACT = {"deviceId", "serial", "serialNumber"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DevialetConfigEntry
) -> dict[str, Any]:
    """Return device and system info and the latest state."""
    coordinator = entry.runtime_data
    return async_redact_data(
        {
            "entry": {"data": dict(entry.data), "options": dict(entry.options)},
            "push_connected": coordinator.push_connected,
            "volume_cap": coordinator.volume.cap,
            "renderer_location": coordinator.renderer.location,
            "last_update_success": coordinator.last_update_success,
            "device_info": coordinator.device_info,
            "system_info": coordinator.system_info,
            "data": coordinator.data,
        },
        TO_REDACT,
    )
