"""Source and EQ preset selects for Devialet IP Control."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import EQ_PRESET_NIGHT, EQ_PRESETS
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .entity import DevialetEntity, devialet_command

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the source select, and the EQ preset select if there is an equalizer."""
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = [DevialetSourceSelect(coordinator)]
    if coordinator.equalizer:
        entities.append(DevialetEqPresetSelect(coordinator))
    async_add_entities(entities)


class DevialetSourceSelect(DevialetEntity, SelectEntity):
    """The source to play, as offered by the media player."""

    _attr_translation_key = "source"

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the select."""
        super().__init__(coordinator, "source")

    @property
    def options(self) -> list[str]:
        """Return the sources that can be selected."""
        return list(self.coordinator.sources)

    @property
    def current_option(self) -> str | None:
        """Return the current source, or None if it can't be selected."""
        source = self.coordinator.current_source
        return source if source in self.coordinator.sources else None

    @devialet_command
    async def async_select_option(self, option: str) -> None:
        """Switch to a source."""
        await self.coordinator.async_select_source(option)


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
        if coordinator.night_mode_supported:
            self._attr_options.append(EQ_PRESET_NIGHT)

    @property
    def current_option(self) -> str | None:
        """Return the current preset, night in night mode, or None while the EQ is off."""
        preset = self.coordinator.eq_preset
        return preset if preset in self.options else None

    @devialet_command
    async def async_select_option(self, option: str) -> None:
        """Select a preset or night mode."""
        await self.coordinator.async_set_eq_preset(option)
