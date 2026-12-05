"""Custom EQ gains and the max volume for Devialet IP Control."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode, RestoreNumber
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfSoundPressure
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ATTR_EQ_HIGH,
    ATTR_EQ_LOW,
    EQ_GAIN_MAX,
    EQ_GAIN_MIN,
    EQ_GAIN_STEP,
    EQ_PRESET_CUSTOM,
)
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .devialet_api import DevialetError
from .entity import DevialetEntity, devialet_command
from .volume import MAX_VOLUME

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

BANDS = (ATTR_EQ_LOW, ATTR_EQ_HIGH)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the max volume, and a gain for each custom EQ band if the device has an equalizer."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = [DevialetMaxVolume(coordinator)]
    if coordinator.equalizer:
        entities.extend(DevialetEqGain(coordinator, band) for band in BANDS)
    async_add_entities(entities)


def _gain(custom: dict[str, Any], band: str) -> float:
    gain = (custom.get(band) or {}).get("gain")
    return 0.0 if gain is None else float(gain)


class DevialetEqGain(DevialetEntity, NumberEntity):
    """The gain of one band of the custom EQ. Setting it selects the custom preset."""

    _attr_native_unit_of_measurement = UnitOfSoundPressure.DECIBEL
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: DevialetCoordinator, band: str) -> None:
        """Initialize the gain."""
        super().__init__(coordinator, f"eq_{band}")
        self._band = band
        self._attr_translation_key = f"eq_{band}"

    @property
    def _range(self) -> dict[str, Any]:
        """The gain range the device reports, if any."""
        return self.coordinator.equalizer.get("gainRange") or {}

    @property
    def native_min_value(self) -> float:
        """Return the lowest gain."""
        return float(self._range.get("min", EQ_GAIN_MIN))

    @property
    def native_max_value(self) -> float:
        """Return the highest gain."""
        return float(self._range.get("max", EQ_GAIN_MAX))

    @property
    def native_step(self) -> float:
        """Return the gain step."""
        step = self._range.get("stepPrecision")
        return float(step) if isinstance(step, int | float) and step > 0 else EQ_GAIN_STEP

    @property
    def native_value(self) -> float:
        """Return the gain of this band in the custom EQ."""
        return _gain(self.coordinator.equalizer.get("customEqualization") or {}, self._band)

    @devialet_command
    async def async_set_native_value(self, value: float) -> None:
        """Set this band's gain, keep the other band's, and select custom."""
        equalizer = self.coordinator.equalizer
        custom = equalizer.get("customEqualization") or {}
        gains = {band: _gain(custom, band) for band in BANDS}
        gains[self._band] = value
        await self.coordinator.api.set_custom_eq(gains[ATTR_EQ_LOW], gains[ATTR_EQ_HIGH])

        # Show the change now. Setting the other band right away must not
        # send this band's old gain, and the device reports back late.
        self.coordinator.async_set_updated_data(
            {
                **self.coordinator.data,
                "equalizer": {
                    **equalizer,
                    "preset": EQ_PRESET_CUSTOM,
                    "customEqualization": {
                        band: {"gain": gain} for band, gain in gains.items()
                    },
                },
            }
        )


class DevialetMaxVolume(DevialetEntity, RestoreNumber):
    """The highest volume HA allows. It is kept across restarts."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "max_volume"
    _attr_native_min_value = 1
    _attr_native_max_value = MAX_VOLUME
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the max volume."""
        super().__init__(coordinator, "max_volume")

    async def async_added_to_hass(self) -> None:
        """Restore the cap, lowering the volume if it's above it."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is None or last.native_value is None:
            return
        try:
            await self.coordinator.volume.async_set_cap(int(last.native_value))
        except DevialetError as err:
            _LOGGER.warning("Could not lower the volume to the restored cap: %s", err)

    @property
    def native_value(self) -> int:
        """Return the cap."""
        return self.coordinator.volume.cap

    @devialet_command
    async def async_set_native_value(self, value: float) -> None:
        """Set the cap, and lower the volume if it's above it."""
        try:
            await self.coordinator.volume.async_set_cap(int(value))
        finally:
            # The cap is stored even when lowering the volume fails.
            self.async_write_ha_state()
