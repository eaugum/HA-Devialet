"""EQ preset select for Devialet IP Control."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import EQ_PRESETS
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .entity import DevialetEntity, devialet_command

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the EQ preset select if the device has an equalizer."""
    if entry.runtime_data.equalizer:
        async_add_entities([DevialetEqPresetSelect(entry.runtime_data)])


class DevialetEqPresetSelect(DevialetEntity, SelectEntity):
    """The equalizer preset."""

    _attr_translation_key = "eq_preset"

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the select."""
        super().__init__(coordinator, "eq_preset")
        available = coordinator.equalizer.get("availablePresets")
        self._attr_options = [
            preset for preset in EQ_PRESETS if not available or preset in available
        ]

    @property
    def current_option(self) -> str | None:
        """Return the current preset, or None while the equalizer is off."""
        equalizer = self.coordinator.equalizer
        if equalizer.get("enabled") is False:
            return None
        preset = equalizer.get("preset")
        return preset if preset in self.options else None

    @devialet_command
    async def async_select_option(self, option: str) -> None:
        """Select a preset."""
        await self.coordinator.api.set_eq_preset(option)
