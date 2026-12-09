"""Support for PoolCop DMX lighting."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from aiopoolcop import DmxState, RGBWColor
from homeassistant.components.light import LightEntity
from homeassistant.components.light.const import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGBW_COLOR,
    EFFECT_OFF,
    ColorMode,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import PoolCopConfigEntry, PoolCopDataUpdateCoordinator
from .entity import PoolCopEntity

# Send one command at a time per platform
PARALLEL_UPDATES = 1

STATIC_COLOR = "StaticColor"
RAINBOW = "RainbowSynced"

# Rainbow effect per PoolCop cycle duration (Fast 20 s, Normal 1 min, Slow 5 min)
RAINBOW_EFFECTS = {
    "Normal": "rainbow",
    "Slow": "rainbow_slow",
    "Fast": "rainbow_fast",
}
EFFECT_CYCLE_DURATIONS = {effect: cycle for cycle, effect in RAINBOW_EFFECTS.items()}

# Used when turning on in static color mode without a color ever set
DEFAULT_COLOR = RGBWColor(white=255)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PoolCopConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the DMX lighting if the PoolCop has it."""
    coordinator = entry.runtime_data
    device = coordinator.data.device
    dmx_settings = device.settings.dmx
    if device.equipments_info.has_dmx_lights or (
        dmx_settings is not None and dmx_settings.installed
    ):
        async_add_entities([PoolCopDmxLight(coordinator)])


def _to_ha_brightness(percent: float) -> int:
    """Convert PoolCop's 1-100 % to Home Assistant's 0-255."""
    return round(max(0.0, min(percent, 100.0)) * 255 / 100)


def _to_percent(brightness: int) -> int:
    """Convert Home Assistant's 0-255 to PoolCop's 1-100 %."""
    return max(1, min(100, round(brightness * 100 / 255)))


class PoolCopDmxLight(PoolCopEntity, LightEntity):  # type: ignore[misc]
    """The DMX RGBW lighting of the pool."""

    _attr_has_entity_name = True
    _attr_supported_features = LightEntityFeature.EFFECT

    def __init__(self, coordinator: PoolCopDataUpdateCoordinator) -> None:
        """Initialize the light."""
        super().__init__(
            coordinator=coordinator,
            description=EntityDescription(key="dmx_light", translation_key="dmx_light"),
        )
        self._attr_supported_color_modes = {ColorMode.RGBW}
        self._attr_effect_list = [EFFECT_OFF, *RAINBOW_EFFECTS.values()]

    @property
    def _dmx(self) -> DmxState:
        """Return the requested state while a command is pending, else PoolCop's.

        Without a state from PoolCop the light is unavailable, so the default
        is only a placeholder.
        """
        actual = self.coordinator.data.device.state.dmx
        return self.coordinator.resolve_pending("dmx", actual) or DmxState()

    @property
    def available(self) -> bool:
        """Return True while PoolCop reports the lighting."""
        return super().available and self.coordinator.data.device.state.dmx is not None

    @property
    def is_on(self) -> bool:
        """Return true if the lights are on."""
        return self._dmx.state

    @property
    def brightness(self) -> int:
        """Return the brightness (0-255)."""
        return _to_ha_brightness(self._dmx.brightness)

    @property
    def rgbw_color(self) -> tuple[int, int, int, int]:
        """Return the static color."""
        color = self._dmx.color
        return (color.red, color.green, color.blue, color.white)

    @property
    def color_mode(self) -> ColorMode:
        """Return RGBW, or brightness only while the rainbow runs."""
        if self._dmx.mode == RAINBOW:
            return ColorMode.BRIGHTNESS
        return ColorMode.RGBW

    @property
    def effect(self) -> str:
        """Return the rainbow effect, or off for a static color."""
        dmx = self._dmx
        if dmx.mode == RAINBOW:
            return RAINBOW_EFFECTS.get(dmx.cycle_duration, "rainbow")
        return EFFECT_OFF

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the lights on, keeping what isn't asked for."""
        current = self._dmx
        requested = replace(current, state=True)
        if ATTR_BRIGHTNESS in kwargs:
            requested = replace(
                requested, brightness=_to_percent(kwargs[ATTR_BRIGHTNESS])
            )
        elif not current.brightness:
            requested = replace(requested, brightness=100)
        if ATTR_RGBW_COLOR in kwargs:
            red, green, blue, white = kwargs[ATTR_RGBW_COLOR]
            requested = replace(
                requested,
                mode=STATIC_COLOR,
                color=RGBWColor(red=red, green=green, blue=blue, white=white),
            )
        elif (effect := kwargs.get(ATTR_EFFECT)) is not None:
            if effect == EFFECT_OFF:
                requested = replace(requested, mode=STATIC_COLOR)
            else:
                requested = replace(
                    requested,
                    mode=RAINBOW,
                    cycle_duration=EFFECT_CYCLE_DURATIONS[effect],
                )
        if requested.mode != RAINBOW and requested.color == RGBWColor():
            requested = replace(requested, mode=STATIC_COLOR, color=DEFAULT_COLOR)
        await self.coordinator.set_dmx(requested)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the lights off."""
        await self.coordinator.set_dmx(replace(self._dmx, state=False))
        self.async_write_ha_state()
