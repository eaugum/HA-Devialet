"""Buttons for Devialet IP Control."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .devialet_api import DevialetAPI
from .entity import DevialetEntity, devialet_command

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class DevialetButtonDescription(ButtonEntityDescription):
    """Describes a Devialet button."""

    press_fn: Callable[[DevialetAPI], Awaitable[None]]
    supported_fn: Callable[[DevialetCoordinator], bool] = lambda _: True


BUTTONS: tuple[DevialetButtonDescription, ...] = (
    DevialetButtonDescription(
        # Key kept as "restart" so the unique ID matches 1.2.0. The
        # translation key gives it the English name "Reboot" rather than the
        # device class name, which HA would translate to the UI language.
        key="restart",
        translation_key="reboot",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda api: api.reboot_device(),
        supported_fn=lambda coordinator: coordinator.reboot_supported,
    ),
    DevialetButtonDescription(
        key="power_off",
        translation_key="power_off",
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda api: api.power_off_system(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the buttons the device supports."""
    coordinator = entry.runtime_data
    async_add_entities(
        DevialetButton(coordinator, description)
        for description in BUTTONS
        if description.supported_fn(coordinator)
    )


class DevialetButton(DevialetEntity, ButtonEntity):
    """A Devialet button."""

    entity_description: DevialetButtonDescription

    def __init__(
        self, coordinator: DevialetCoordinator, description: DevialetButtonDescription
    ) -> None:
        """Initialize the button."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @devialet_command
    async def async_press(self) -> None:
        """Press the button."""
        await self.entity_description.press_fn(self.coordinator.api)
