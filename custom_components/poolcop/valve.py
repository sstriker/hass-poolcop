"""Support for the PoolCop water (refill) valve."""

from __future__ import annotations

from homeassistant.components.valve.const import (
    ValveDeviceClass,
    ValveEntityFeature,
)
from homeassistant.components.valve.entity import ValveEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PoolCopConfigEntry, PoolCopDataUpdateCoordinator
from .entity import PoolCopEntity

# Send one command at a time per platform
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PoolCopConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the water valve if the PoolCop can refill the pool."""
    coordinator = entry.runtime_data
    device = coordinator.data.device
    if (
        device.equipments_info.has_water_level_sensor
        and device.settings.water_level.can_refill
    ):
        async_add_entities([PoolCopWaterValve(coordinator)])


class PoolCopWaterValve(PoolCopEntity, ValveEntity):  # type: ignore[misc]
    """The valve that refills the pool, part of the water level system."""

    _attr_has_entity_name = True
    _attr_device_class = ValveDeviceClass.WATER
    _attr_reports_position = False
    _attr_supported_features = ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE

    def __init__(self, coordinator: PoolCopDataUpdateCoordinator) -> None:
        """Initialize the water valve."""
        super().__init__(
            coordinator=coordinator,
            description=EntityDescription(
                key="water_valve", translation_key="water_valve"
            ),
        )

    @property
    def is_closed(self) -> bool:
        """Return true if the valve is closed (not refilling)."""
        actual = self.coordinator.data.device.state.water_level.is_refilling
        return not self.coordinator.resolve_pending("water_valve", actual)

    async def async_open_valve(self) -> None:
        """Open the valve to refill the pool."""
        await self.coordinator.set_water_valve(open_valve=True)
        self.async_write_ha_state()

    async def async_close_valve(self) -> None:
        """Close the valve."""
        await self.coordinator.set_water_valve(open_valve=False)
        self.async_write_ha_state()
