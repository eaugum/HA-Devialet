"""Base entity for Devialet IP Control."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from typing import Any, Concatenate

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_MODEL, DOMAIN, MANUFACTURER
from .coordinator import DevialetCoordinator
from .devialet_api import DevialetError


class DevialetEntity(CoordinatorEntity[DevialetCoordinator]):
    """An entity belonging to one Devialet device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DevialetCoordinator, key: str | None) -> None:
        """Initialize the entity. A key of None gives the device's main entity."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        # Unique IDs match earlier versions so existing entities are kept.
        self._attr_unique_id = entry_id if key is None else f"{entry_id}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        info = self.coordinator.device_info
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.config_entry.entry_id)},
            name=info.get("deviceName") or MANUFACTURER,
            manufacturer=MANUFACTURER,
            model=info.get("model") or DEFAULT_MODEL,
            sw_version=self.coordinator.firmware_version,
            serial_number=info.get("serial"),
        )


def devialet_command[E: DevialetEntity, **P](
    func: Callable[Concatenate[E, P], Awaitable[Any]],
) -> Callable[Concatenate[E, P], Coroutine[Any, Any, None]]:
    """Run a command, report API errors to the user, then refresh unless pushed."""

    @wraps(func)
    async def wrapper(self: E, *args: P.args, **kwargs: P.kwargs) -> None:
        try:
            await func(self, *args, **kwargs)
        except DevialetError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={
                    "command": func.__name__.removeprefix("async_"),
                    "error": str(err),
                },
            ) from err
        # With push, the device reports the change once it's done. A GET now
        # could return the old value and briefly undo the change in HA.
        if not self.coordinator.push_connected:
            await self.coordinator.async_request_refresh()

    return wrapper
