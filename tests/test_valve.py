"""Test the PoolCop water valve."""

from unittest.mock import patch

import pytest
from aiopoolcop import (
    Pool,
    PoolCopClientError,
    PoolCopClientRateLimitError,
    PoolCopDevice,
    WaterValveOptions,
)
from homeassistant.components.valve.const import ValveState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError


async def _setup_integration(
    hass, mock_config_entry, mock_poolcop_api, device_data, pool_data
):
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


def _valve_states(hass: HomeAssistant):
    return [s for s in hass.states.async_all("valve") if "water_valve" in s.entity_id]


async def test_water_valve_closed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Not refilling: the valve is closed."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    states = _valve_states(hass)
    assert len(states) == 1
    assert states[0].state == ValveState.CLOSED
    assert states[0].attributes["device_class"] == "water"


async def test_water_valve_open_while_refilling(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Refilling: the valve is open."""
    mock_device_data["state"]["waterLevel"]["isRefilling"] = True
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    assert _valve_states(hass)[0].state == ValveState.OPEN


@pytest.mark.parametrize(("has_sensor", "can_refill"), [(False, True), (True, False)])
async def test_water_valve_needs_refill(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
    has_sensor,
    can_refill,
):
    """No valve without a water level system that can refill."""
    mock_device_data["equipmentsInfo"]["hasWaterLevelSensor"] = has_sensor
    mock_device_data["settings"]["waterLevel"]["canRefill"] = can_refill
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    assert _valve_states(hass) == []


async def test_water_valve_open_and_close(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Opening and closing send the command and show the requested state."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    entity_id = _valve_states(hass)[0].entity_id

    with patch("custom_components.poolcop.coordinator.asyncio.sleep"):
        await hass.services.async_call(
            "valve", "open_valve", {"entity_id": entity_id}, blocking=True
        )
    mock_poolcop_api.set_water_valve.assert_called_once_with(2478, open_valve=True)
    assert hass.states.get(entity_id).state == ValveState.OPEN

    mock_poolcop_api.set_water_valve.reset_mock()
    with patch("custom_components.poolcop.coordinator.asyncio.sleep"):
        await hass.services.async_call(
            "valve", "close_valve", {"entity_id": entity_id}, blocking=True
        )
    mock_poolcop_api.set_water_valve.assert_called_once_with(2478, open_valve=False)
    assert hass.states.get(entity_id).state == ValveState.CLOSED


async def test_water_valve_refused(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """A refused command is reported and the valve stays as it was."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    entity_id = _valve_states(hass)[0].entity_id
    mock_poolcop_api.set_water_valve.side_effect = PoolCopClientError(
        "Client error (400): Cannot open the water valve while a water level "
        "related alarm is active."
    )
    with (
        patch("custom_components.poolcop.coordinator.asyncio.sleep"),
        pytest.raises(HomeAssistantError, match="water level related alarm"),
    ):
        await hass.services.async_call(
            "valve", "open_valve", {"entity_id": entity_id}, blocking=True
        )
    assert hass.states.get(entity_id).state == ValveState.CLOSED


@pytest.mark.parametrize(
    ("service", "options", "message"),
    [
        (
            "open_valve",
            WaterValveOptions(
                can_close=True,
                open_blocked_reason="A water level alarm is active.",
            ),
            "can't open the water valve now: A water level alarm is active.",
        ),
        (
            "close_valve",
            WaterValveOptions(
                can_open=True, close_blocked_reason="The valve is measuring."
            ),
            "can't close the water valve now: The valve is measuring.",
        ),
    ],
)
async def test_water_valve_blocked(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
    service,
    options,
    message,
):
    """PoolCop's reason is shown and the command isn't sent."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    entity_id = _valve_states(hass)[0].entity_id
    mock_poolcop_api.get_water_valve_options.return_value = options
    with (
        patch("custom_components.poolcop.coordinator.asyncio.sleep"),
        pytest.raises(HomeAssistantError, match=message),
    ):
        await hass.services.async_call(
            "valve", service, {"entity_id": entity_id}, blocking=True
        )
    mock_poolcop_api.get_water_valve_options.assert_called_once_with(2478)
    mock_poolcop_api.set_water_valve.assert_not_called()


@pytest.mark.parametrize(
    "check",
    [
        {"side_effect": PoolCopClientError("Server error (502)")},
        {"return_value": WaterValveOptions()},
    ],
    ids=["check_failed", "no_reason"],
)
async def test_water_valve_check_inconclusive(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
    check,
):
    """A failed check, or a refusal without a reason, leaves it to the command."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    entity_id = _valve_states(hass)[0].entity_id
    mock_poolcop_api.get_water_valve_options.configure_mock(**check)
    with patch("custom_components.poolcop.coordinator.asyncio.sleep"):
        await hass.services.async_call(
            "valve", "open_valve", {"entity_id": entity_id}, blocking=True
        )
    mock_poolcop_api.set_water_valve.assert_called_once_with(2478, open_valve=True)


async def test_water_valve_rate_limited_once(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """A 429 on the command resends the command without checking again."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    entity_id = _valve_states(hass)[0].entity_id
    mock_poolcop_api.set_water_valve.side_effect = [
        PoolCopClientRateLimitError("Rate limit", retry_after=1),
        None,
    ]
    with patch("custom_components.poolcop.coordinator.asyncio.sleep"):
        await hass.services.async_call(
            "valve", "open_valve", {"entity_id": entity_id}, blocking=True
        )
    mock_poolcop_api.get_water_valve_options.assert_called_once_with(2478)
    assert mock_poolcop_api.set_water_valve.call_count == 2
    assert hass.states.get(entity_id).state == ValveState.OPEN
