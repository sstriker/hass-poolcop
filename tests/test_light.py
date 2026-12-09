"""Test the PoolCop DMX lighting."""

from unittest.mock import patch

import pytest
from aiopoolcop import Pool, PoolCopDevice, RGBWColor
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ATTR_EFFECT,
    ATTR_EFFECT_LIST,
    ATTR_RGBW_COLOR,
    EFFECT_OFF,
    ColorMode,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant

DMX_ON = {
    "state": True,
    "mode": "StaticColor",
    "brightness": 80,
    "color": {"red": 255, "green": 0, "blue": 128, "white": 0},
    "cycleDuration": "Normal",
}


@pytest.fixture
def dmx_device_data(mock_device_data):
    """Device data of a PoolCop with DMX lighting, switched on."""
    mock_device_data["equipmentsInfo"]["hasDMXLights"] = True
    mock_device_data["settings"]["dmx"] = {
        "installed": True,
        "type": "EVAOpticsA12RGBW",
    }
    mock_device_data["state"]["dmx"] = dict(DMX_ON)
    return mock_device_data


async def _setup(hass, mock_config_entry, mock_poolcop_api, device_data, pool_data):
    """Set up the integration and return the coordinator."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(pool_data)]
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.poolcop.helpers.PoolCopClientAPI",
        return_value=mock_poolcop_api,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    return mock_config_entry.runtime_data


def _entity_id(hass: HomeAssistant) -> str:
    (state,) = hass.states.async_all(LIGHT_DOMAIN)
    return state.entity_id


async def _turn_on(hass: HomeAssistant, **data) -> None:
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: _entity_id(hass), **data},
        blocking=True,
    )


async def test_no_light_without_dmx(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """No light on a PoolCop without DMX lighting."""
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    assert hass.states.async_all(LIGHT_DOMAIN) == []


async def test_light_from_settings_only(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Installed in the settings is enough; without a state it is unavailable."""
    mock_device_data["settings"]["dmx"] = {"installed": True, "type": "x"}
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    assert hass.states.get(_entity_id(hass)).state == STATE_UNAVAILABLE


async def test_static_color(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """A static color shows as RGBW with its brightness."""
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    state = hass.states.get(_entity_id(hass))
    assert state.entity_id == "light.poolcop_2478_lighting"
    assert state.state == STATE_ON
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.RGBW
    assert state.attributes[ATTR_RGBW_COLOR] == (255, 0, 128, 0)
    assert state.attributes[ATTR_BRIGHTNESS] == 204
    assert state.attributes[ATTR_EFFECT] == EFFECT_OFF
    assert state.attributes[ATTR_EFFECT_LIST] == [
        EFFECT_OFF,
        "rainbow",
        "rainbow_slow",
        "rainbow_fast",
    ]


async def test_rainbow(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """The rainbow shows as an effect, with brightness only."""
    dmx_device_data["state"]["dmx"].update(mode="RainbowSynced", cycleDuration="Fast")
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    state = hass.states.get(_entity_id(hass))
    assert state.attributes[ATTR_EFFECT] == "rainbow_fast"
    assert state.attributes[ATTR_COLOR_MODE] == ColorMode.BRIGHTNESS


async def test_off(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """Off is off."""
    dmx_device_data["state"]["dmx"]["state"] = False
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    assert hass.states.get(_entity_id(hass)).state == STATE_OFF


async def test_turn_on_with_color_and_brightness(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """A color and brightness are sent as a static color."""
    dmx_device_data["state"]["dmx"]["state"] = False
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    await _turn_on(hass, **{ATTR_RGBW_COLOR: (0, 0, 255, 10), ATTR_BRIGHTNESS: 128})
    mock_poolcop_api.set_dmx.assert_awaited_once_with(
        2478,
        on=True,
        mode="StaticColor",
        brightness=50,
        color=RGBWColor(blue=255, white=10),
        cycle_duration=None,
    )
    # Shown straight away while the command reaches PoolCop
    state = hass.states.get(_entity_id(hass))
    assert state.state == STATE_ON
    assert state.attributes[ATTR_RGBW_COLOR] == (0, 0, 255, 10)
    assert state.attributes[ATTR_BRIGHTNESS] == 128


async def test_turn_on_keeps_current_settings(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """Turning on without arguments keeps the mode, color and brightness."""
    dmx_device_data["state"]["dmx"]["state"] = False
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    await _turn_on(hass)
    mock_poolcop_api.set_dmx.assert_awaited_once_with(
        2478,
        on=True,
        mode="StaticColor",
        brightness=80,
        color=RGBWColor(red=255, blue=128),
        cycle_duration=None,
    )


async def test_turn_on_first_time_defaults(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """Never used: full brightness, white."""
    dmx_device_data["state"]["dmx"] = {
        "state": False,
        "mode": "StaticColor",
        "brightness": 0,
        "color": {"red": 0, "green": 0, "blue": 0, "white": 0},
        "cycleDuration": "Normal",
    }
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    await _turn_on(hass)
    mock_poolcop_api.set_dmx.assert_awaited_once_with(
        2478,
        on=True,
        mode="StaticColor",
        brightness=100,
        color=RGBWColor(white=255),
        cycle_duration=None,
    )


@pytest.mark.parametrize(
    ("effect", "cycle_duration"),
    [("rainbow", "Normal"), ("rainbow_slow", "Slow"), ("rainbow_fast", "Fast")],
)
async def test_turn_on_rainbow(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
    effect,
    cycle_duration,
):
    """An effect starts the rainbow at its speed; no color is sent."""
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    await _turn_on(hass, **{ATTR_EFFECT: effect})
    mock_poolcop_api.set_dmx.assert_awaited_once_with(
        2478,
        on=True,
        mode="RainbowSynced",
        brightness=80,
        color=None,
        cycle_duration=cycle_duration,
    )
    assert hass.states.get(_entity_id(hass)).attributes[ATTR_EFFECT] == effect


async def test_effect_off_returns_to_color(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """Turning the effect off goes back to the static color."""
    dmx_device_data["state"]["dmx"]["mode"] = "RainbowSynced"
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    await _turn_on(hass, **{ATTR_EFFECT: EFFECT_OFF})
    mock_poolcop_api.set_dmx.assert_awaited_once_with(
        2478,
        on=True,
        mode="StaticColor",
        brightness=80,
        color=RGBWColor(red=255, blue=128),
        cycle_duration=None,
    )


async def test_turn_off(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    dmx_device_data,
    mock_pool_data,
):
    """Turning off sends off and shows off straight away."""
    await _setup(
        hass, mock_config_entry, mock_poolcop_api, dmx_device_data, mock_pool_data
    )
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: _entity_id(hass)},
        blocking=True,
    )
    assert mock_poolcop_api.set_dmx.await_args.kwargs["on"] is False
    assert hass.states.get(_entity_id(hass)).state == STATE_OFF
