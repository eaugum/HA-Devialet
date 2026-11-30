"""Switches for Devialet IP Control."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .entity import DevialetEntity, devialet_command

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a night mode switch if the system supports it."""
    if entry.runtime_data.night_mode_supported:
        async_add_entities([DevialetNightModeSwitch(entry.runtime_data)])


class DevialetNightModeSwitch(DevialetEntity, SwitchEntity):
    """Night mode (dynamic range compression)."""

    _attr_translation_key = "night_mode"

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, "night_mode")

    @property
    def is_on(self) -> bool | None:
        """Return True if night mode is on."""
        night_mode = (self.coordinator.data or {}).get("night_mode") or {}
        state = night_mode.get("nightMode")
        return None if state is None else state == "on"

    @devialet_command
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn night mode on."""
        await self.coordinator.api.set_night_mode(True)

    @devialet_command
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn night mode off."""
        await self.coordinator.api.set_night_mode(False)
