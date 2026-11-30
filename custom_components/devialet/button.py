"""Buttons for Devialet IP Control."""
from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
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
    """Add a restart button if the firmware supports it."""
    if entry.runtime_data.reboot_supported:
        async_add_entities([DevialetRestartButton(entry.runtime_data)])


class DevialetRestartButton(DevialetEntity, ButtonEntity):
    """Restarts the device."""

    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the button."""
        super().__init__(coordinator, "restart")

    @devialet_command
    async def async_press(self) -> None:
        """Restart the device."""
        await self.coordinator.api.reboot_device()
