"""Test PoolCop coordinator functionality."""

import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from aiopoolcop import (
    Pool,
    PoolCopClientAuthError,
    PoolCopClientConnectionError,
    PoolCopClientRateLimitError,
    PoolCopDevice,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import ConfigEntryAuthFailed, UpdateFailed
from homeassistant.util import dt as dt_util

from custom_components.poolcop.const import (
    AUTH_REAUTH_NOTICE_AFTER,
    MAX_UPDATE_INTERVAL,
)
from custom_components.poolcop.coordinator import (
    DATA_AUTH_FAILING_SINCE,
    PoolCopData,
    PoolCopDataUpdateCoordinator,
    _fingerprint,
)


def _make_coordinator(hass, api, config_entry):
    """Create a coordinator with mocked storage."""
    coordinator = PoolCopDataUpdateCoordinator(hass, api, 2478, config_entry)
    coordinator._store.async_save = AsyncMock()
    coordinator._store.async_load = AsyncMock(return_value=None)
    return coordinator


async def test_coordinator_update(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Test the coordinator update method."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    data = await coordinator._async_update_data()

    assert isinstance(data, PoolCopData)
    assert data.device.id == 2478
    assert data.device.state.water_temperature == 27.2
    mock_poolcop_api.get_device.assert_called_once_with(2478)


async def test_coordinator_update_learns_flow_rate(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """An update records the flow meter's rate for the running speed."""
    mock_device_data["equipmentsInfo"]["hasFlowMeter"] = True
    mock_device_data["state"]["flowVis"] = [{"pumpId": 0, "flowRate": 12.5}]
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)
    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)

    await coordinator._async_update_data()
    assert coordinator.measured_flow_rates == {1: 12.5}
    assert coordinator.flow_rates[1] == 10.0


async def test_coordinator_update_time_zone(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """The update carries the PoolCop's timezone, or UTC if it is unknown."""
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)
    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)

    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    data = await coordinator._async_update_data()
    assert str(data.time_zone) == "Europe/Amsterdam"

    mock_device_data["timezone"] = "Not/AZone"
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    data = await coordinator._async_update_data()
    assert data.time_zone is dt_util.UTC


async def test_coordinator_connection_error(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """Test error handling on connection failure."""
    mock_poolcop_api.get_device.side_effect = PoolCopClientConnectionError(
        "Connection error"
    )
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_coordinator_auth_error_triggers_reauth(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """Test that auth error triggers ConfigEntryAuthFailed."""
    mock_poolcop_api.get_device.side_effect = PoolCopClientAuthError("Invalid key")
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def _working_coordinator(hass, mock_config_entry, mock_poolcop_api, device_data):
    """Return a coordinator whose key has worked once."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(device_data)
    mock_config_entry.add_to_hass(hass)
    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()
    coordinator._last_device_call = None
    return coordinator


async def test_auth_error_unverified_key_asks_at_once(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """A key that has never worked is asked for straight away."""
    mock_poolcop_api.get_device.side_effect = PoolCopClientAuthError("401")
    mock_config_entry.add_to_hass(hass)
    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_auth_error_working_key_keeps_polling(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api, mock_device_data
):
    """A rejected key that worked before is treated as an outage."""
    coordinator = await _working_coordinator(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data
    )
    device = coordinator.data.device
    mock_poolcop_api.get_device.side_effect = PoolCopClientAuthError("401")

    with pytest.raises(UpdateFailed) as err:
        await coordinator._async_update_data()
    assert err.value.translation_key == "auth_retrying"
    assert coordinator.update_interval == timedelta(seconds=MAX_UPDATE_INTERVAL)
    assert coordinator._auth_failing_since is not None
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()

    # Still rejected after an hour: offer reauth, but keep polling.
    hass.data[DATA_AUTH_FAILING_SINCE][mock_config_entry.entry_id] = (
        time.monotonic() - AUTH_REAUTH_NOTICE_AFTER
    )
    coordinator._last_device_call = None
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]

    # The key works again: the offer is withdrawn and polling is normal.
    mock_poolcop_api.get_device.side_effect = None
    mock_poolcop_api.get_device.return_value = device
    coordinator._last_device_call = None
    await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()
    assert coordinator._auth_failing_since is None
    assert coordinator.update_interval == coordinator._poll_interval


async def test_auth_error_during_reported_outage(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api, mock_device_data
):
    """While PoolCop reports an outage, a rejected key is never questioned."""
    coordinator = await _working_coordinator(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data
    )
    mock_poolcop_api.get_device.side_effect = PoolCopClientAuthError("403")
    mock_poolcop_api.check_health.return_value = False
    hass.data.setdefault(DATA_AUTH_FAILING_SINCE, {})[mock_config_entry.entry_id] = (
        time.monotonic() - 2 * AUTH_REAUTH_NOTICE_AFTER
    )

    with pytest.raises(UpdateFailed) as err:
        await coordinator._async_update_data()
    assert err.value.translation_key == "api_outage"
    assert coordinator.update_interval == timedelta(seconds=MAX_UPDATE_INTERVAL)
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()

    # Once PoolCop reports itself up again, the key is questioned as before.
    mock_poolcop_api.check_health.return_value = True
    coordinator._last_device_call = None
    with pytest.raises(UpdateFailed) as err:
        await coordinator._async_update_data()
    assert err.value.translation_key == "auth_retrying"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_user_started_reauth_is_not_withdrawn(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api, mock_device_data
):
    """Only a reauth offered during an outage is withdrawn on success."""
    coordinator = await _working_coordinator(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data
    )
    mock_config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    await coordinator._async_update_data()
    await hass.async_block_till_done()
    assert len(hass.config_entries.flow.async_progress()) == 1


async def test_verified_key_is_stored(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api, mock_device_data
):
    """The fingerprint of a working key is saved and loaded, not the key."""
    coordinator = await _working_coordinator(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data
    )
    await hass.async_block_till_done()
    saved = coordinator._store.async_save.call_args.args[0]
    key = mock_config_entry.data[CONF_API_KEY]
    assert saved["verified_key"] == _fingerprint(key)
    assert key not in str(saved)

    other = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    other._store.async_load = AsyncMock(return_value=saved)
    await other.async_load_learned_data()
    assert other._verified_key_fingerprint == _fingerprint(key)


async def test_coordinator_rate_limit_raises_update_failed(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """Rate limit raises UpdateFailed."""
    mock_poolcop_api.get_device.side_effect = PoolCopClientRateLimitError(
        "Rate limit", retry_after=60
    )
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    # Should adjust update_interval based on retry_after
    assert coordinator.update_interval.total_seconds() == 60


async def test_coordinator_flow_rates_from_options(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """Test that coordinator reads flow rates from options."""
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)

    assert coordinator.flow_rates[1] == 10.0
    assert coordinator.flow_rates[2] == 15.0
    assert coordinator.flow_rates[3] == 20.0


async def test_coordinator_set_pump(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Test set_pump delegates to API."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()

    await coordinator.set_pump(on=False)
    mock_poolcop_api.set_pump.assert_called_once_with(2478, on=False)


async def test_coordinator_set_valve_position(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Test set_valve_position delegates to API."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()

    await coordinator.set_valve_position("Backwash")
    mock_poolcop_api.set_valve_position.assert_called_once_with(2478, "Backwash")


async def test_coordinator_clear_all_alarms(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Test clear_all_alarms delegates to API."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()

    await coordinator.clear_all_alarms()
    mock_poolcop_api.clear_all_alarms.assert_called_once_with(2478)


async def test_save_load_learned_data(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """Learned data round-trips through mocked storage; flow rates don't."""
    mock_config_entry.add_to_hass(hass)
    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)

    # Save
    coordinator._daily_volume = 1.234
    coordinator._daily_volume_date = "2026-03-15"
    await coordinator.async_save_learned_data()
    coordinator._store.async_save.assert_called_once()
    saved = coordinator._store.async_save.call_args[0][0]
    assert "cycle_durations" in saved
    # The options are the only source of the flow rates
    assert "flow_rates" not in saved
    assert saved["daily_volume"] == 1.234
    assert saved["daily_volume_date"] == "2026-03-15"

    # Load
    today = datetime.now().strftime("%Y-%m-%d")
    coordinator._store.async_load = AsyncMock(
        return_value={
            "cycle_durations": {"1": 9999},
            "flow_rates": {"2": 18.0},
            "daily_volume": 2.567,
            "daily_volume_date": today,
        }
    )
    await coordinator.async_load_learned_data()
    assert coordinator._cycle_durations[1] == 9999
    # Rates stored by older versions don't override the options
    assert coordinator.flow_rates[2] == 15.0
    assert coordinator._daily_volume == 2.567


async def test_load_stale_daily_volume_discarded(
    hass: HomeAssistant, mock_config_entry, mock_poolcop_api
):
    """Daily volume from a previous day is not restored."""
    mock_config_entry.add_to_hass(hass)
    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)

    coordinator._store.async_load = AsyncMock(
        return_value={
            "cycle_durations": {},
            "flow_rates": {},
            "daily_volume": 5.0,
            "daily_volume_date": "2020-01-01",
        }
    )
    await coordinator.async_load_learned_data()
    assert coordinator._daily_volume == 0.0


async def test_daily_volume_date_exception(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """datetime.now() exception does not crash _update_daily_volume."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()

    with patch("custom_components.poolcop.coordinator.datetime") as mock_dt:
        mock_dt.now.side_effect = RuntimeError("broken clock")
        coordinator._update_daily_volume()

    assert coordinator._last_flow_update is not None


async def test_set_forced_filtration(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Test set_forced_filtration delegates to API."""
    mock_poolcop_api.get_device.return_value = PoolCopDevice.from_dict(mock_device_data)
    mock_poolcop_api.get_pools.return_value = [Pool.from_dict(mock_pool_data)]
    mock_config_entry.add_to_hass(hass)

    coordinator = _make_coordinator(hass, mock_poolcop_api, mock_config_entry)
    coordinator.data = await coordinator._async_update_data()

    await coordinator.set_forced_filtration("Forced24H")
    mock_poolcop_api.set_pump_forced.assert_called_once_with(2478, "Forced24H")
