"""Test PoolCop sensor platform."""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from aiopoolcop import AlarmCatalog, Pool, PoolCopDevice
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.poolcop.const import DOMAIN
from custom_components.poolcop.coordinator import PoolCopData
from custom_components.poolcop.sensor import (
    SENSORS,
    SETTINGS_SENSORS,
    _alarm_severity_fn,
    _aux_timer_enabled_fn,
    _aux_timer_time_fn,
    _cycle_elapsed_time_fn,
    _cycle_end_time_fn,
    _cycle_time_remaining_fn,
    _filtration,
    _filtration_timer_enabled_fn,
    _filtration_timer_time_fn,
    _is_cycle_mode,
    _local_timezone,
    _parse_datetime,
    _parse_duration_seconds,
    _setting_days,
    _setting_seconds,
    _slugify_enum,
    _speed_count,
    _time_str_to_time_today,
)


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


async def test_sensor_platform_setup(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Key sensors exist after setup."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = hass.states.async_all("sensor")
    sensor_keys = {s.entity_id for s in states}
    assert any("water_temperature" in s for s in sensor_keys)
    assert any("running_status" in s for s in sensor_keys)


async def test_water_temperature_value(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Water temperature should be 27.2."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "water_temperature" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "27.2"


async def test_ph_value(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """pH should be 7.5."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [s for s in hass.states.async_all("sensor") if s.entity_id.endswith("_ph")]
    assert len(states) >= 1
    assert states[0].state == "7.5"


async def test_running_status_value(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Running status should be timer_mode slug."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "running_status" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "timer_mode"


async def test_valve_position_sensor(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Valve position should be 'filter' slug."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if "valve_position" in s.entity_id and "select" not in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "filter"


async def test_planned_remaining_sensors_exist(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Planned remaining volume and turnovers sensors are created."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = hass.states.async_all("sensor")
    sensor_keys = {s.entity_id for s in states}
    assert any("planned_remaining" in s for s in sensor_keys)


async def test_cycle_time_remaining_fn_no_cycle_mode():
    """Returns None when not in cycle mode."""
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {
                "pumpsInfo": [{"runningStatus": "Stopped", "pumpState": False}],
            },
        }
    )
    data = PoolCopData(device=device, cycle_status={"remaining_time": 120})
    assert _cycle_time_remaining_fn(data) is None


async def test_cycle_time_remaining_fn_in_cycle():
    """Returns remaining time when in cycle mode."""
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {
                "pumpsInfo": [{"runningStatus": "TimerMode", "pumpState": True}],
            },
        }
    )
    data = PoolCopData(
        device=device,
        cycle_status={
            "remaining_time": 120.5,
            "elapsed_time": 300,
            "predicted_end": None,
        },
    )
    assert _cycle_time_remaining_fn(data) == 120.5


async def test_cycle_elapsed_time_fn():
    """Returns None when not in cycle, value when in cycle."""
    device_stopped = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "Stopped"}]},
        }
    )
    data_stopped = PoolCopData(
        device=device_stopped, cycle_status={"elapsed_time": 120}
    )
    assert _cycle_elapsed_time_fn(data_stopped) is None

    device_timer = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "TimerMode"}]},
        }
    )
    data_timer = PoolCopData(device=device_timer, cycle_status={"elapsed_time": 300})
    assert _cycle_elapsed_time_fn(data_timer) == 300


async def test_cycle_fns_prefer_api_times(freezer):
    """The API's cycle times win over the coordinator's own tracking."""
    freezer.move_to("2026-11-24T12:00:30+00:00")
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "TimerMode"}]},
            "settings": {
                "filtrations": [
                    {
                        "currentCycleElapsedTime": "01:30:00",
                        "currentCycleRemainingTime": "02:30:00",
                    }
                ]
            },
        }
    )
    data = PoolCopData(
        device=device,
        cycle_status={"elapsed_time": 5, "remaining_time": 5, "predicted_end": 5},
    )
    assert _cycle_elapsed_time_fn(data) == 5400
    assert _cycle_time_remaining_fn(data) == 9000
    assert _cycle_end_time_fn(data) == datetime(2026, 11, 24, 14, 30, tzinfo=UTC)


async def test_cycle_end_time_fn_not_in_cycle():
    """Returns None when not in cycle mode."""
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "Stopped"}]},
        }
    )
    data = PoolCopData(device=device, cycle_status={"predicted_end": 9999999999})
    assert _cycle_end_time_fn(data) is None


async def test_time_str_to_time_today_invalid_tz():
    """Invalid tz falls back to local timezone."""
    result = _time_str_to_time_today("14:00:00", "Invalid/Timezone")
    assert result is not None
    assert result.hour == 14


async def test_time_str_to_time_today_rolls_morning_to_tomorrow(freezer):
    """A past morning time means tomorrow; a past afternoon time stays today."""
    freezer.move_to("2026-12-05T20:00:00+00:00")
    assert _time_str_to_time_today("06:30:00", "UTC") == datetime(
        2026, 12, 6, 6, 30, tzinfo=UTC
    )
    assert _time_str_to_time_today("14:00:00", "UTC") == datetime(
        2026, 12, 5, 14, 0, tzinfo=UTC
    )
    assert _time_str_to_time_today("21:00:00", "UTC") == datetime(
        2026, 12, 5, 21, 0, tzinfo=UTC
    )


async def test_time_str_to_time_today_falsy_input():
    """Falsy or 00:00:00 returns None."""
    assert _time_str_to_time_today("", "UTC") is None
    assert _time_str_to_time_today("00:00:00", "UTC") is None
    assert _time_str_to_time_today(None, "UTC") is None


async def test_time_str_to_time_today_value_error():
    """Invalid time string returns None."""
    assert _time_str_to_time_today("invalid", "UTC") is None
    assert _time_str_to_time_today("not:a:time", "UTC") is None


async def test_parse_datetime_none_and_empty():
    """None and empty string return None."""
    assert _parse_datetime(None) is None
    assert _parse_datetime("") is None


async def test_parse_datetime_epoch_rejected():
    """Year < 2000 returns None."""
    assert _parse_datetime("1970-01-01T00:00:00") is None
    assert _parse_datetime("1999-12-31T23:59:59") is None


async def test_parse_datetime_invalid_string():
    """Non-ISO string returns None."""
    assert _parse_datetime("not-a-date") is None


async def test_parse_datetime_invalid_timezone():
    """Invalid tz name falls back to UTC."""
    result = _parse_datetime("2026-05-16T22:28:00", "Invalid/TZ")
    assert result is not None
    assert result.tzinfo is not None


async def test_parse_datetime_naive_gets_pool_tz():
    """Naive datetime gets pool timezone applied."""
    result = _parse_datetime("2026-05-16T22:28:00", "Europe/Amsterdam")
    assert result is not None
    assert str(result.tzinfo) == "Europe/Amsterdam"


async def test_parse_datetime_aware_kept():
    """Already-aware datetime is not changed."""
    result = _parse_datetime("2026-05-16T22:28:00+05:00", "Europe/Amsterdam")
    assert result is not None
    assert result.utcoffset().total_seconds() == 5 * 3600


async def test_slugify_enum_unknown_value():
    """Unknown value is reported as unknown."""
    assert _slugify_enum("UnknownNew", {"Known": "known"}) is None


async def test_slugify_enum_none():
    """None value returns None."""
    assert _slugify_enum(None, {"Known": "known"}) is None


async def test_is_cycle_mode_unknown_status():
    """Unknown running status returns False."""
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "BrandNewMode"}]},
        }
    )
    data = PoolCopData(device=device, cycle_status={})
    assert _is_cycle_mode(data) is False


async def test_is_cycle_mode_no_pumps():
    """No pumps returns False."""
    device = PoolCopDevice.from_dict({"id": 1, "state": {}})
    data = PoolCopData(device=device, cycle_status={})
    assert _is_cycle_mode(data) is False


async def test_cycle_end_time_fn_in_cycle():
    """Returns datetime when in cycle with predicted_end."""
    import time

    ts = time.time() + 3600
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "TimerMode", "pumpState": True}]},
        }
    )
    pool = Pool.from_dict({"id": 1, "timezone": "UTC"})
    data = PoolCopData(
        device=device,
        pool=pool,
        cycle_status={"predicted_end": ts, "elapsed_time": 100, "remaining_time": 3600},
    )
    result = _cycle_end_time_fn(data)
    assert result is not None
    assert result.tzinfo is not None


async def test_cycle_end_time_fn_invalid_tz():
    """Invalid pool timezone falls back to UTC."""
    import time

    ts = time.time() + 3600
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "TimerMode", "pumpState": True}]},
        }
    )
    pool = Pool.from_dict({"id": 1, "timezone": "Invalid/Zone"})
    data = PoolCopData(
        device=device,
        pool=pool,
        cycle_status={"predicted_end": ts, "elapsed_time": 100, "remaining_time": 3600},
    )
    result = _cycle_end_time_fn(data)
    assert result is not None
    assert result.tzinfo is not None


async def test_cycle_end_time_fn_no_pool():
    """No pool data uses UTC."""
    import time

    ts = time.time() + 3600
    device = PoolCopDevice.from_dict(
        {
            "id": 1,
            "state": {"pumpsInfo": [{"runningStatus": "TimerMode", "pumpState": True}]},
        }
    )
    data = PoolCopData(
        device=device,
        pool=None,
        cycle_status={"predicted_end": ts, "elapsed_time": 100, "remaining_time": 3600},
    )
    result = _cycle_end_time_fn(data)
    assert result is not None


# ------------------------------------------------------------------
# _filtration helpers
# ------------------------------------------------------------------


async def test_filtration_returns_none_no_filtrations():
    """No filtrations returns None."""
    device = PoolCopDevice.from_dict({"id": 1, "state": {}, "settings": {}})
    data = PoolCopData(device=device)
    assert _filtration(data) is None


async def test_filtration_timer_enabled_no_filtrations():
    """No filtrations returns 'disabled'."""
    device = PoolCopDevice.from_dict({"id": 1, "state": {}, "settings": {}})
    data = PoolCopData(device=device)
    fn = _filtration_timer_enabled_fn(0)
    assert fn(data) == "disabled"


async def test_filtration_timer_enabled_out_of_range():
    """Timer index out of range returns 'disabled'."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device)
    fn = _filtration_timer_enabled_fn(99)
    assert fn(data) == "disabled"


async def test_filtration_timer_time_no_filtrations():
    """No filtrations returns None."""
    device = PoolCopDevice.from_dict({"id": 1, "state": {}, "settings": {}})
    data = PoolCopData(device=device)
    fn = _filtration_timer_time_fn(0, "time_on")
    assert fn(data) is None


async def test_filtration_timer_time_out_of_range():
    """Timer index out of range returns None."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _filtration_timer_time_fn(99, "time_on")
    assert fn(data) is None


async def test_filtration_timer_time_disabled():
    """Disabled timer returns None."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device_data = deepcopy(MOCK_DEVICE_RESPONSE)
    device_data["settings"]["filtrations"][0]["timers"][0]["enabled"] = False
    device = PoolCopDevice.from_dict(device_data)
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _filtration_timer_time_fn(0, "time_on")
    assert fn(data) is None


async def test_filtration_timer_time_empty_string():
    """Empty time string returns None."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device_data = deepcopy(MOCK_DEVICE_RESPONSE)
    device_data["settings"]["filtrations"][0]["timers"][0]["timeOn"] = ""
    device = PoolCopDevice.from_dict(device_data)
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _filtration_timer_time_fn(0, "time_on")
    assert fn(data) is None


async def test_filtration_timer_time_valid():
    """Valid timer time returns datetime."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _filtration_timer_time_fn(0, "time_on")
    result = fn(data)
    # Timer 0 time_on is "23:59:00" — should return a datetime
    assert result is not None
    assert result.hour == 23


# ------------------------------------------------------------------
# _aux_timer helpers
# ------------------------------------------------------------------


async def test_aux_timer_enabled_active():
    """Aux with active timer returns 'enabled'."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device_data = deepcopy(MOCK_DEVICE_RESPONSE)
    device_data["settings"]["auxs"]["None"]["Aux4"]["timers"] = [
        {"id": 1, "timeOn": "08:00:00", "timeOff": "20:00:00"}
    ]
    device = PoolCopDevice.from_dict(device_data)
    data = PoolCopData(device=device)
    fn = _aux_timer_enabled_fn("Aux4")
    assert fn(data) == "enabled"


async def test_aux_timer_enabled_inactive():
    """Aux with 00:00:00 timer returns 'disabled'."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device)
    fn = _aux_timer_enabled_fn("Aux4")
    assert fn(data) == "disabled"


async def test_aux_timer_enabled_not_found():
    """Aux ID not found returns 'disabled'."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device)
    fn = _aux_timer_enabled_fn("NonExistent")
    assert fn(data) == "disabled"


async def test_aux_timer_time_valid():
    """Aux with valid timer returns datetime."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device_data = deepcopy(MOCK_DEVICE_RESPONSE)
    device_data["settings"]["auxs"]["None"]["Aux4"]["timers"] = [
        {"id": 1, "timeOn": "14:00:00", "timeOff": "18:00:00"}
    ]
    device = PoolCopDevice.from_dict(device_data)
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _aux_timer_time_fn("Aux4", 0, "time_on")
    result = fn(data)
    assert result is not None
    assert result.hour == 14


async def test_aux_timer_time_zero():
    """Aux with 00:00:00 timer returns None."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _aux_timer_time_fn("Aux4", 0, "time_on")
    assert fn(data) is None


async def test_aux_timer_time_out_of_range():
    """Timer index out of range returns None."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _aux_timer_time_fn("Aux4", 99, "time_on")
    assert fn(data) is None


async def test_aux_timer_time_not_found():
    """Aux ID not found returns None."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _aux_timer_time_fn("NonExistent", 0, "time_on")
    assert fn(data) is None


# ------------------------------------------------------------------
# _local_timezone
# ------------------------------------------------------------------


async def test_local_timezone_with_pool():
    """Pool with timezone returns it."""
    pool = Pool.from_dict({"id": 1, "timezone": "America/New_York"})
    data = PoolCopData(
        device=PoolCopDevice.from_dict({"id": 1, "state": {}}), pool=pool
    )
    assert _local_timezone(data) == "America/New_York"


async def test_local_timezone_no_pool():
    """No pool returns 'UTC'."""
    data = PoolCopData(
        device=PoolCopDevice.from_dict({"id": 1, "state": {}}), pool=None
    )
    assert _local_timezone(data) == "UTC"


async def test_local_timezone_prefers_device():
    """The device's own timezone wins over the pool's."""
    pool = Pool.from_dict({"id": 1, "timezone": "America/New_York"})
    data = PoolCopData(
        device=PoolCopDevice.from_dict({"id": 1, "timezone": "Europe/Paris"}),
        pool=pool,
    )
    assert _local_timezone(data) == "Europe/Paris"


# ------------------------------------------------------------------
# Aux timer sensor creation (integration test for lines 950/953)
# ------------------------------------------------------------------


async def test_aux_timer_sensors_created(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Aux with timers creates timer sensors (skip fixed-function labels)."""
    mock_device_data["settings"]["auxs"]["None"]["Aux4"]["timers"] = [
        {"id": 1, "timeOn": "08:00:00", "timeOff": "20:00:00"}
    ]
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = hass.states.async_all("sensor")
    # Aux timer sensors have entity IDs like poolcop_2478_transfer_pump_start_time
    aux_timer = [
        s
        for s in states
        if "transfer_pump" in s.entity_id and "start_time" in s.entity_id
    ]
    assert len(aux_timer) >= 1

    # Unique IDs match 2.x so upgraded installs keep these entities.
    registry = er.async_get(hass)
    for key in ("aux4_enabled", "aux4_start_time"):
        assert registry.async_get_entity_id("sensor", DOMAIN, f"{DOMAIN}_2478_{key}")


async def test_aux_timer_sensors_skip_fixed_function(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Fixed-function aux (ReservedWasteValve = Waste Valve) timers are skipped."""
    mock_device_data["settings"]["auxs"]["None"]["Aux4"]["label"] = "ReservedWasteValve"
    mock_device_data["settings"]["auxs"]["None"]["Aux4"]["timers"] = [
        {"id": 1, "timeOn": "08:00:00", "timeOff": "20:00:00"}
    ]
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = hass.states.async_all("sensor")
    # Fixed-function ReservedWasteValve (Waste Valve) sensors should not exist
    aux_timer = [
        s
        for s in states
        if "waste_valve" in s.entity_id and "start_time" in s.entity_id
    ]
    assert len(aux_timer) == 0


async def test_aux_no_timers_no_sensors(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Aux with empty timers creates no timer sensors."""
    mock_device_data["settings"]["auxs"]["None"]["Aux4"]["timers"] = []
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = hass.states.async_all("sensor")
    aux_timer = [
        s
        for s in states
        if "transfer_pump" in s.entity_id and "start_time" in s.entity_id
    ]
    assert len(aux_timer) == 0


# ------------------------------------------------------------------
# Exception handlers in timer time functions (sensor.py lines 298-300, 346-354)
# ------------------------------------------------------------------


async def test_filtration_timer_time_tz_error():
    """AttributeError in _time_str_to_time_today is caught, returns None."""
    from copy import deepcopy
    from unittest.mock import patch as _patch

    from conftest import MOCK_DEVICE_RESPONSE

    device = PoolCopDevice.from_dict(deepcopy(MOCK_DEVICE_RESPONSE))
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _filtration_timer_time_fn(0, "time_on")

    with _patch(
        "custom_components.poolcop.sensor._time_str_to_time_today",
        side_effect=AttributeError("tz error"),
    ):
        result = fn(data)
    assert result is None


async def test_aux_timer_time_tz_error():
    """AttributeError in _time_str_to_time_today for aux timer is caught."""
    from copy import deepcopy
    from unittest.mock import patch as _patch

    from conftest import MOCK_DEVICE_RESPONSE

    device_data = deepcopy(MOCK_DEVICE_RESPONSE)
    device_data["settings"]["auxs"]["None"]["Aux4"]["timers"] = [
        {"id": 1, "timeOn": "14:00:00", "timeOff": "18:00:00"}
    ]
    device = PoolCopDevice.from_dict(device_data)
    data = PoolCopData(device=device, pool=Pool.from_dict({"id": 1, "timezone": "UTC"}))
    fn = _aux_timer_time_fn("Aux4", 0, "time_on")

    with _patch(
        "custom_components.poolcop.sensor._time_str_to_time_today",
        side_effect=KeyError("tz error"),
    ):
        result = fn(data)
    assert result is None


# ---------------------------------------------------------------------------
# _parse_duration_seconds unit tests
# ---------------------------------------------------------------------------


def test_parse_duration_seconds_valid():
    """Valid HH:MM:SS -> seconds."""
    assert _parse_duration_seconds("00:05:30") == 330
    assert _parse_duration_seconds("01:00:00") == 3600
    assert _parse_duration_seconds("00:00:01") == 1


def test_parse_duration_seconds_none():
    """None -> None."""
    assert _parse_duration_seconds(None) is None


def test_parse_duration_seconds_zero():
    """Zero value -> None."""
    assert _parse_duration_seconds("00:00:00") is None


def test_parse_duration_seconds_empty():
    """Empty string -> None."""
    assert _parse_duration_seconds("") is None


def test_parse_duration_seconds_invalid():
    """Invalid string -> None."""
    assert _parse_duration_seconds("not-a-time") is None
    assert _parse_duration_seconds("ab:cd:ef") is None


# ---------------------------------------------------------------------------
# Free/total chlorine sensor tests
# ---------------------------------------------------------------------------


async def test_free_chlorine_sensor_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Free chlorine sensor exists when hasFCSensor=True."""
    mock_device_data["equipmentsInfo"]["hasFCSensor"] = True
    mock_device_data["state"]["freeChlorine"] = 1.5
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if "free_chlorine" in s.entity_id and "available" not in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 1.5


async def test_free_chlorine_not_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Free chlorine not shown when hasFCSensor=False."""
    # Default mock: hasFCSensor = False
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if s.entity_id.endswith("_free_chlorine")
    ]
    assert len(states) == 0


async def test_total_chlorine_sensor_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Total chlorine sensor exists when hasTCSensor=True."""
    mock_device_data["equipmentsInfo"]["hasTCSensor"] = True
    mock_device_data["state"]["totalChlorine"] = 2.0
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "total_chlorine" in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 2.0


async def test_total_chlorine_not_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Total chlorine not shown when hasTCSensor=False."""
    # Default mock: hasTCSensor = False
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if s.entity_id.endswith("_total_chlorine")
    ]
    assert len(states) == 0


# ---------------------------------------------------------------------------
# Injection duration sensor tests
# ---------------------------------------------------------------------------


async def test_ph_injection_duration_with_value(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """pH injection duration is in minutes (shown as 5m 30s)."""
    mock_device_data["history"]["pHLastInjectionDuration"] = "00:05:30"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "ph_last_injection" in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 5.5
    assert states[0].attributes["unit_of_measurement"] == "min"


async def test_ph_injection_duration_none(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """pH injection duration None -> unknown state."""
    # Default mock: pHLastInjectionDuration = None
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "ph_last_injection" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "unknown"


async def test_disinfection_injection_duration_with_value(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Disinfection injection duration shows seconds."""
    mock_device_data["history"]["disinfectionLastInjectionDuration"] = "00:03:00"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if "disinfection_last_injection" in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 3.0


async def test_disinfection_injection_not_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Disinfection injection not shown when hasORPSensor=False."""
    mock_device_data["equipmentsInfo"]["hasORPSensor"] = False
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if "disinfection_last_injection" in s.entity_id
    ]
    assert len(states) == 0


# ---------------------------------------------------------------------------
# pH threshold sensor tests
# ---------------------------------------------------------------------------


async def test_ph_low_threshold(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """pH low threshold shows value from settings."""
    # Default mock: lowValue = 6.8
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "ph_low_threshold" in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 6.8


async def test_ph_high_threshold(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """pH high threshold shows value from settings."""
    # Default mock: highValue = 8.2
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "ph_high_threshold" in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 8.2


async def test_ph_thresholds_not_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """pH thresholds gated by hasPHSensor."""
    mock_device_data["equipmentsInfo"]["hasPHSensor"] = False
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "ph_low_threshold" in s.entity_id
    ]
    assert len(states) == 0
    states = [
        s for s in hass.states.async_all("sensor") if "ph_high_threshold" in s.entity_id
    ]
    assert len(states) == 0


# ---------------------------------------------------------------------------
# Water level set point, backwash, filter type, speed 24H tests
# ---------------------------------------------------------------------------


async def test_waterlevel_set_point(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Water level set point from settings."""
    # Default mock: setPoint = "High"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if "waterlevel_set_point" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "high"


async def test_backwash_mode(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Backwash mode from filtration settings."""
    # Default mock: backwashMode = "Automatic"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "backwash_mode" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "automatic"


async def test_backwash_time(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Backwash time from filtration settings."""
    # Default mock: backwashTime = "11:00:00"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "backwash_time" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "11:00:00"


async def test_filter_type(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Filter type from filtration settings."""
    # Default mock: filterType = "Pressure"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s
        for s in hass.states.async_all("sensor")
        if s.entity_id.endswith("_filter_type")
    ]
    assert len(states) >= 1
    assert states[0].state == "pressure"


async def test_pump_speed_24h(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Speed 24H from filtration settings."""
    # Default mock: speed24 = "Speed1"
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [s for s in hass.states.async_all("sensor") if "speed_24h" in s.entity_id]
    assert len(states) >= 1
    assert states[0].state == "speed_1"


# ---------------------------------------------------------------------------
# Flow meter sensor tests
# ---------------------------------------------------------------------------


async def test_flow_meter_rate_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Flow meter rate shown when hasFlowMeter=True and flowVis populated."""
    mock_device_data["equipmentsInfo"]["hasFlowMeter"] = True
    mock_device_data["state"]["flowVis"] = [
        {"installed": True, "pumpId": 0, "flowRate": 12.5, "type": "Paddle"}
    ]
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "flow_meter_rate" in s.entity_id
    ]
    assert len(states) >= 1
    assert float(states[0].state) == 12.5


async def test_flow_meter_rate_empty_flowvis(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Flow meter rate with empty flowVis -> unknown."""
    mock_device_data["equipmentsInfo"]["hasFlowMeter"] = True
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "flow_meter_rate" in s.entity_id
    ]
    assert len(states) >= 1
    assert states[0].state == "unknown"


async def test_flow_meter_not_installed(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Flow meter not shown when hasFlowMeter=False."""
    # Default mock: hasFlowMeter = False
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )

    states = [
        s for s in hass.states.async_all("sensor") if "flow_meter_rate" in s.entity_id
    ]
    assert len(states) == 0


@pytest.mark.default_enabled_state
async def test_settings_sensors_disabled_by_default(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Rarely needed settings sensors are disabled by default."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    registry = er.async_get(hass)
    entries = {
        entry.translation_key: entry
        for entry in er.async_entries_for_config_entry(
            registry, mock_config_entry.entry_id
        )
    }
    assert entries["pump_type"].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entries["equip_flow_meter"].disabled_by is (
        er.RegistryEntryDisabler.INTEGRATION
    )
    assert entries["firmware_version"].disabled_by is None
    assert hass.states.get(entries["temperature_water"].entity_id) is not None


async def test_setting_durations():
    """Settings TimeSpans parse to seconds and days, zero included."""
    assert _setting_seconds("00:02:30") == 150
    assert _setting_seconds("00:00:00") == 0
    assert _setting_seconds("1.02:00:00") == 93600
    assert _setting_seconds("") is None
    assert _setting_seconds(None) is None
    assert _setting_seconds("bad") is None
    assert _setting_days("14.00:00:00") == 14
    assert _setting_days("12:00:00") == 0.5
    assert _setting_days(None) is None


async def test_speed_count():
    """Number of speeds 'SpeedN' becomes N."""
    assert _speed_count("Speed3") == 3
    assert _speed_count("None") is None
    assert _speed_count(None) is None


# ------------------------------------------------------------------
# Durations: minutes and hours, which the frontend shows as 2m 30s / 2h 10m
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "unit", "expected"),
    [
        ("filter_backwash_duration", "min", 2.5),  # 00:02:30
        ("filter_rinse_duration", "min", 20 / 60),  # 00:00:20
        ("ph_dosing_time", "min", 10),  # 00:10:00
        ("waterlevel_draining_duration", "min", 100 / 60),  # 00:01:40
        ("waterlevel_max_duration", "h", 130 / 60),  # 02:10:00
        ("api_cycle_elapsed_time", "h", (5 * 3600 + 47 * 60 + 22) / 3600),
        ("api_cycle_remaining_time", "h", (8 * 3600 + 11 * 60 + 38) / 3600),
    ],
)
async def test_duration_units(key, unit, expected):
    """Durations use minutes or hours, so the frontend splits them up."""
    from copy import deepcopy

    from conftest import MOCK_DEVICE_RESPONSE

    raw = deepcopy(MOCK_DEVICE_RESPONSE)
    filtration = raw["settings"]["filtrations"][0]
    filtration["backwashDuration"] = "00:02:30"
    filtration["rinseDuration"] = "00:00:20"
    filtration["currentCycleElapsedTime"] = "05:47:22"
    filtration["currentCycleRemainingTime"] = "08:11:38"
    raw["settings"]["pH"]["maxDosingDuration"] = "00:10:00"
    raw["settings"]["waterLevel"]["maxFillDuration"] = "02:10:00"
    raw["settings"]["waterLevel"]["drainingDuration"] = "00:01:40"
    data = PoolCopData(device=PoolCopDevice.from_dict(raw))

    description = next(d for d in (*SENSORS, *SETTINGS_SENSORS) if d.key == key)
    assert description.native_unit_of_measurement == unit
    assert description.value_fn(data) == pytest.approx(expected)


async def test_cycle_times_in_whole_minutes():
    """Cycle elapsed/remaining are hours rounded to whole minutes."""
    with (
        patch(
            "custom_components.poolcop.sensor._cycle_elapsed_time_fn",
            return_value=8222.0,  # 2 h 17 min 2 s
        ),
        patch(
            "custom_components.poolcop.sensor._cycle_time_remaining_fn",
            return_value=None,
        ),
    ):
        by_key = {d.key: d for d in SENSORS}
        data = PoolCopData(device=PoolCopDevice.from_dict({"id": 1}))
        assert by_key["cycle_elapsed_time"].value_fn(data) == 137 / 60
        assert by_key["cycle_remaining_time"].value_fn(data) is None
        assert by_key["cycle_elapsed_time"].native_unit_of_measurement == "h"


# ------------------------------------------------------------------
# Alarm severity
# ------------------------------------------------------------------


def _severity_data(codes: list[str]) -> PoolCopData:
    catalog = AlarmCatalog.from_dict(
        {
            "older": [
                {
                    "code": "Reminder",
                    "severity": "Remind",
                    "label": "",
                    "description": "",
                },
                {
                    "code": "ORPLow",
                    "severity": "Warning",
                    "label": "",
                    "description": "",
                },
                {
                    "code": "PumpFault",
                    "severity": "Failure",
                    "label": "",
                    "description": "",
                },
            ],
            "poolCopInfinityPoolCopCoreOrSpaceProSpaceSatellite": [],
        }
    )
    device = PoolCopDevice.from_dict({"id": 1, "state": {"alarms": codes}})
    return PoolCopData(device=device, alarms=catalog.for_model(""))


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        ([], "none"),
        (["Reminder"], "remind"),
        (["Reminder", "PumpFault", "ORPLow"], "failure"),
        (["Unlisted", "ORPLow"], "warning"),
        (["Unlisted"], None),  # active, but no known severity
    ],
)
async def test_alarm_severity(codes, expected):
    """The severity of the most serious active alarm."""
    assert _alarm_severity_fn(_severity_data(codes)) == expected


# ------------------------------------------------------------------
# Analog (hydrostatic pressure) water level
# ------------------------------------------------------------------


async def test_hydrostatic_water_level(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """An analog water level sensor adds its level and thresholds in cm."""
    mock_device_data["state"]["waterLevel"]["hydrostaticPressureWaterLevelMeasure"] = 77
    mock_device_data["settings"]["waterLevel"]["hydrostaticPressureThresholds"] = {
        "lowAlertOrRefillTrigger": 15,
        "targetedLevel": 44,
        "highAlertOrBackwashTrigger": 125,
    }
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    by_key = {
        key: next(
            s for s in hass.states.async_all("sensor") if s.entity_id.endswith(key)
        )
        for key in (
            "water_level_height",
            "water_level_refill_threshold",
            "water_level_target",
            "water_level_high_threshold",
        )
    }
    assert float(by_key["water_level_height"].state) == 77
    assert by_key["water_level_height"].attributes["unit_of_measurement"] == "cm"
    assert float(by_key["water_level_refill_threshold"].state) == 15
    assert float(by_key["water_level_target"].state) == 44
    assert float(by_key["water_level_high_threshold"].state) == 125


async def test_no_hydrostatic_water_level(
    hass: HomeAssistant,
    mock_config_entry,
    mock_poolcop_api,
    mock_device_data,
    mock_pool_data,
):
    """Without an analog sensor there are no cm sensors."""
    await _setup_integration(
        hass, mock_config_entry, mock_poolcop_api, mock_device_data, mock_pool_data
    )
    assert not any(
        "water_level_height" in s.entity_id or "water_level_target" in s.entity_id
        for s in hass.states.async_all("sensor")
    )
