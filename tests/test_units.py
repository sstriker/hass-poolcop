"""Test unit handling from the API's units header."""

from unittest.mock import patch

import pytest
from aiopoolcop import Pool, PoolCopDevice
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import METRIC_SYSTEM

from custom_components.poolcop.units import (
    FLOW_RATE,
    PRESSURE,
    TEMPERATURE,
    VOLUME,
    ha_unit,
    to_metric,
)

IMPERIAL = {
    TEMPERATURE: "[degF]",
    PRESSURE: "[psi]",
    VOLUME: "[gal_us]",
    FLOW_RATE: "[gal_us]/min",
}


@pytest.mark.parametrize(
    ("kind", "code", "expected"),
    [
        (TEMPERATURE, "Cel", "°C"),
        (TEMPERATURE, "[degF]", "°F"),
        (PRESSURE, "bar", "bar"),
        (PRESSURE, "[psi]", "psi"),
        (VOLUME, "L", "L"),
        (FLOW_RATE, "L/min", "L/min"),
    ],
)
def test_ha_unit(kind, code, expected):
    """UCUM codes map to Home Assistant units."""
    assert ha_unit({kind: code}, kind) == expected


def test_ha_unit_defaults_to_metric(caplog):
    """Missing or unknown codes fall back to metric, warning once."""
    assert ha_unit({}, PRESSURE) == "kPa"
    assert ha_unit({PRESSURE: "[atm]"}, PRESSURE) == "kPa"
    assert ha_unit({PRESSURE: "[atm]"}, PRESSURE) == "kPa"
    assert caplog.text.count("Unknown PoolCop pressure unit") == 1


@pytest.mark.parametrize(
    ("units", "kind", "value", "expected"),
    [
        ({}, PRESSURE, 62.7, 62.7),
        ({PRESSURE: "kPa"}, PRESSURE, 62.7, 62.7),
        ({PRESSURE: "bar"}, PRESSURE, 0.641, 64.1),
        (IMPERIAL, TEMPERATURE, 77.0, 25.0),
        (IMPERIAL, VOLUME, 20341.0, 77.0),
        (IMPERIAL, FLOW_RATE, 44.0, 9.99),
    ],
)
def test_to_metric(units, kind, value, expected):
    """Values convert from the header's unit to metric."""
    assert to_metric(units, kind, value) == pytest.approx(expected, rel=1e-3)


async def test_sensors_follow_account_units(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Values are in the account's units, which are also used for display."""
    hass.config.units = METRIC_SYSTEM
    mock_poolcop_api.units = IMPERIAL
    mock_device_data["state"]["waterTemperature"] = 77.0
    mock_device_data["state"]["pumpsInfo"][0]["pumpPressure"] = 9.09
    mock_device_data["settings"]["pool"]["volume"] = 20341
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.poolcop.helpers.PoolCopClientAPI",
        return_value=mock_poolcop_api,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    def state(suffix: str):
        return next(
            s for s in hass.states.async_all("sensor") if s.entity_id.endswith(suffix)
        )

    water = state("_water_temperature")
    assert water.attributes["unit_of_measurement"] == "°F"
    assert float(water.state) == pytest.approx(77.0)
    pressure = state("_pressure")
    assert pressure.attributes["unit_of_measurement"] == "psi"
    assert float(pressure.state) == pytest.approx(9.09, abs=0.01)
    volume = state("_pool_volume")
    assert volume.attributes["unit_of_measurement"] == "gal"
    assert float(volume.state) == pytest.approx(20341, rel=1e-3)

    coordinator = mock_config_entry.runtime_data
    assert coordinator._pool_volume_m3() == pytest.approx(77, rel=1e-3)


async def test_pressure_in_bar(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """An account set to bar gets bar values (seen live in December 2026)."""
    hass.config.units = METRIC_SYSTEM
    mock_poolcop_api.units = {
        TEMPERATURE: "Cel",
        PRESSURE: "bar",
        VOLUME: "m3",
        FLOW_RATE: "m3/h",
    }
    mock_device_data["state"]["pumpsInfo"][0]["pumpPressure"] = 0.641
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.poolcop.helpers.PoolCopClientAPI",
        return_value=mock_poolcop_api,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    pressure = next(
        s for s in hass.states.async_all("sensor") if s.entity_id.endswith("_pressure")
    )
    assert pressure.attributes["unit_of_measurement"] == "bar"
    assert float(pressure.state) == pytest.approx(0.641)


async def test_flow_meter_converted_to_metric(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Calculations use the flow meter reading in m³/h."""
    mock_poolcop_api.units = IMPERIAL
    mock_device_data["equipmentsInfo"]["hasFlowMeter"] = True
    mock_device_data["state"]["flowVis"] = [{"flowRate": 44.0}]
    device = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_device.return_value = device
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.poolcop.helpers.PoolCopClientAPI",
        return_value=mock_poolcop_api,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator._flow_meter_rate(device) == pytest.approx(9.99, rel=1e-3)


async def test_sensors_without_units_header(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Without a units header HA's own unit system decides."""
    hass.config.units = METRIC_SYSTEM
    mock_device_data["state"]["pumpsInfo"][0]["pumpPressure"] = 62.7
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)
    with patch(
        "custom_components.poolcop.helpers.PoolCopClientAPI",
        return_value=mock_poolcop_api,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    pressure = next(
        s for s in hass.states.async_all("sensor") if s.entity_id.endswith("_pressure")
    )
    assert pressure.attributes["unit_of_measurement"] == "kPa"
    assert float(pressure.state) == pytest.approx(62.7)
