"""The Coordinator for PoolCop."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, tzinfo
from typing import Any, NoReturn, cast

from aiopoolcop import (
    Alarm,
    AlarmCatalog,
    DmxState,
    FiltrationTimer,
    Pool,
    PoolCopClientAccessExpiredError,
    PoolCopClientAPI,
    PoolCopClientAuthError,
    PoolCopClientConnectionError,
    PoolCopClientError,
    PoolCopClientNotFoundError,
    PoolCopClientRateLimitError,
    PoolCopDevice,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    AUTH_REAUTH_NOTICE_AFTER,
    CONF_FLOW_RATE_1,
    CONF_FLOW_RATE_2,
    CONF_FLOW_RATE_3,
    CONF_POLL_INTERVAL,
    DOMAIN,
    ENTITY_RATE_LIMIT,
    LOGGER,
    MAX_UPDATE_INTERVAL,
    MIN_UPDATE_INTERVAL,
    PENDING_COMMAND_TIMEOUT,
    RATE_LIMIT_RETRY_MARGIN,
    RATE_LIMIT_RETRY_MAX,
    STORAGE_KEY,
    STORAGE_VERSION,
    UPDATE_INTERVAL,
)
from .units import FLOW_RATE, VOLUME, to_metric

# Mode name -> numeric ID mapping for cycle tracking.
# The client API returns string running_status values; we map them to the
# same numeric codes that the legacy API used so all the cycle-duration
# prediction logic continues to work unchanged.
MODE_NAME_TO_ID: dict[str, int] = {
    "Stopped": 0,
    "FreezeProtection": 1,
    "ForcedMode": 2,
    "EcoPlusMode": 3,
    "TimerMode": 4,
    "Manual": 5,
    "Paused": 6,
    "ExternalRequest": 7,
    "WaterLevelManagement": 8,
    "Mode24H": 9,
}

# Valve position name -> numeric ID mapping.
VALVE_NAME_TO_ID: dict[str, int] = {
    "Filter": 0,
    "Waste": 1,
    "Closed": 2,
    "Backwash": 3,
    "Bypass": 4,
    "Rinse": 5,
}

# Speed name -> numeric level mapping.
SPEED_NAME_TO_LEVEL: dict[str, int] = {
    "None": 0,
    "Speed1": 1,
    "Speed2": 2,
    "Speed3": 3,
    "Speed4": 4,
    "Speed5": 5,
    "Speed6": 6,
    "Speed7": 7,
    "Speed8": 8,
}

# Default cycle durations (in seconds)
DEFAULT_CYCLE_DURATIONS: dict[int, int] = {
    0: 0,  # Idle - no duration
    1: 7200,  # Cycle 1 - start with 2 hours as default
    2: 600,  # Backwash - start with 10 minutes as default
    3: 3600,  # Cycle 2 - start with 1 hour as default
    4: 900,  # Waste - start with 15 minutes as default
    5: 300,  # Rinse - start with 5 minutes as default
    6: 0,  # Pause - no predictable duration
    7: 0,  # External Filter - no predictable duration
}

# Interval for refreshing pool info (lat/lon/timezone) — 30 minutes.
_POOL_REFRESH_INTERVAL = 1800

# The alarm catalog only changes with new firmware: read it at startup and
# once a day. The last one read is stored, and used while a read fails. A
# failed read is retried after 30 minutes, or 5 while there is none at all.
_ALARMS_REFRESH_INTERVAL = 86400
_ALARMS_RETRY_INTERVAL = 1800
_ALARMS_FIRST_RETRY_INTERVAL = 300

# Interval for saving learned data — 1 hour.
_SAVE_INTERVAL = 3600
# Weight of a new flow meter reading in the measured rate for its speed
_MEASURED_FLOW_WEIGHT = 0.2

ISSUE_ACCESS_EXPIRED = "cloud_access_expired"

type PoolCopConfigEntry = ConfigEntry[PoolCopDataUpdateCoordinator]


DATA_AUTH_FAILING_SINCE: HassKey[dict[str, float]] = HassKey(
    f"{DOMAIN}_auth_failing_since"
)


def _fingerprint(api_key: str) -> str:
    """Return a non-reversible fingerprint of an API key for storage."""
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


@dataclass
class PoolCopData:
    """Container for data returned by the coordinator."""

    device: PoolCopDevice
    pool: Pool | None = None
    cycle_status: dict[str, Any] | None = None
    # The alarms this PoolCop can raise, by code (empty until fetched)
    alarms: dict[str, Alarm] = field(default_factory=dict)
    # The PoolCop's time zone, resolved off the event loop (UTC if unknown)
    time_zone: tzinfo = dt_util.UTC


class PoolCopDataUpdateCoordinator(DataUpdateCoordinator[PoolCopData]):
    """Class to manage fetching PoolCop data from the Client API."""

    config_entry: PoolCopConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        api: PoolCopClientAPI,
        device_id: int,
        config_entry: PoolCopConfigEntry,
    ) -> None:
        """Initialize global PoolCop data updater."""
        # Determine polling interval: honour user option, fall back to default.
        poll_seconds = config_entry.options.get(CONF_POLL_INTERVAL, UPDATE_INTERVAL)
        poll_seconds = max(MIN_UPDATE_INTERVAL, min(MAX_UPDATE_INTERVAL, poll_seconds))

        self._poll_interval = timedelta(seconds=poll_seconds)
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=self._poll_interval,
        )
        self.api = api
        self.device_id = device_id

        # Requests on the same device must be ENTITY_RATE_LIMIT seconds apart
        # (pump state, valve position and auxiliary state are exempt).
        self._device_lock = asyncio.Lock()
        self._last_device_call: float | None = None
        # Fingerprint of this entry's key, and of the last key that worked
        # (persisted), to tell an outage from a wrong or revoked key.
        self._key_fingerprint = _fingerprint(config_entry.data[CONF_API_KEY])
        self._verified_key_fingerprint: str | None = None

        # Commands awaiting confirmation: key -> (requested value, deadline)
        self._pending: dict[str, tuple[Any, float]] = {}

        # Initialize pump flow rates from options (preferred) or data (pre-migration)
        self.flow_rates: dict[int, float] = {}
        for speed, key in (
            (1, CONF_FLOW_RATE_1),
            (2, CONF_FLOW_RATE_2),
            (3, CONF_FLOW_RATE_3),
        ):
            value = config_entry.options.get(key, config_entry.data.get(key))
            if value is not None:
                self.flow_rates[speed] = value

        # Flow meter rates measured per pump speed (m3/h), learned while the
        # pump runs at that speed; kept apart from the configured flow_rates
        self.measured_flow_rates: dict[int, float] = {}

        # Setup storage for persisting learned data
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{device_id}"
        )

        # Daily filtration volume tracking
        self._daily_volume: float = 0.0  # m3 filtered today
        self._daily_volume_date: str | None = None  # YYYY-MM-DD of current accumulation
        self._last_flow_update: float | None = (
            None  # monotonic timestamp of last update
        )

        # Cycle tracking
        self._last_operation_mode: int | None = None
        self._current_cycle_start: float | None = None
        self._cycle_durations: dict[int, int] = dict(DEFAULT_CYCLE_DURATIONS)
        self._cycle_transitions: list[dict[str, Any]] = []

        # Pool info cache
        self._pool: Pool | None = None
        # None until the first successful fetch; monotonic() counts from boot, so
        # a 0.0 sentinel would skip the first fetch on hosts up < 30 minutes.
        self._pool_last_fetch: float | None = None
        self._last_save_time: float | None = None

        # The PoolCop's timezone (None if unknown) and the name it came from
        self._time_zone: tzinfo | None = None
        self._time_zone_name: str | None = None

        # Alarm catalog cache; refreshed when monotonic() passes this
        self._alarm_catalog: AlarmCatalog | None = None
        self._alarms_next_fetch: float | None = None

    # ------------------------------------------------------------------
    # Helpers to extract numeric values from typed models
    # ------------------------------------------------------------------

    def _pump(self, device: PoolCopDevice) -> Any:
        """Return the first pump info, or None."""
        if device.state.pumps:
            return device.state.pumps[0]
        return None

    def _mode_id(self, device: PoolCopDevice) -> int | None:
        """Return numeric operation-mode ID from the device running_status."""
        pump = self._pump(device)
        if pump is None:
            return None
        return MODE_NAME_TO_ID.get(pump.running_status)

    def _speed_level(self, device: PoolCopDevice) -> int | None:
        """Return numeric speed level (0-8) from pump current_speed."""
        pump = self._pump(device)
        if pump is None:
            return None
        return SPEED_NAME_TO_LEVEL.get(pump.current_speed)

    def _valve_id(self, device: PoolCopDevice) -> int | None:
        """Return numeric valve position ID."""
        pump = self._pump(device)
        if pump is None:
            return None
        return VALVE_NAME_TO_ID.get(pump.valve_position)

    def _local_timezone(self) -> tzinfo | None:
        """Return the PoolCop's timezone, or None if unknown."""
        return self._time_zone

    async def _async_update_time_zone(self, device: PoolCopDevice) -> None:
        """Resolve the PoolCop's timezone, preferring the device's own.

        Loading a zone that isn't cached reads from disk, so this runs in
        the update instead of while entities compute their state.
        """
        name = device.timezone or (self._pool.timezone if self._pool else None)
        if name == self._time_zone_name:
            return
        self._time_zone_name = name
        self._time_zone = None
        if name:
            try:
                self._time_zone = await dt_util.async_get_time_zone(name)
            except ValueError:
                LOGGER.debug("Ignoring invalid timezone %r", name)

    # ------------------------------------------------------------------
    # Flow rate / volume
    # ------------------------------------------------------------------

    def _flow_meter_rate(self, device: PoolCopDevice) -> float | None:
        """Return flow meter reading if a physical meter is installed and reporting."""
        if not device.equipments_info.has_flow_meter:
            return None
        if device.state.flow_vis:
            rate = device.state.flow_vis[0].flow_rate
            if rate is not None and rate > 0:
                return to_metric(self.api.units, FLOW_RATE, rate)
        return None

    def _pool_volume_m3(self) -> float | None:
        """Return the pool volume in m³, or None if unknown."""
        if self.data is None:
            return None
        volume = self.data.device.settings.pool.volume
        if not volume or volume <= 0:
            return None
        return to_metric(self.api.units, VOLUME, volume)

    def get_current_flow_rate(self) -> float:
        """Return the current effective flow rate in m3/h.

        Prefers physical flow meter reading when available; falls back to
        configured speed-based rates.  Returns 0.0 if pump is off or valve
        is not in a flowing position.
        """
        if self.data is None:
            return 0.0

        device = self.data.device
        pump = self._pump(device)
        if pump is None:
            return 0.0

        # Pump must be on
        if not pump.pump_state:
            return 0.0

        # Valve must be in a position that moves water through the filter
        # 0=Filter, 4=Bypass (still flowing), 5=Rinse (flowing)
        valve_id = self._valve_id(device)
        if valve_id is not None and valve_id not in (0, 4, 5):
            return 0.0

        # Prefer physical flow meter when installed
        meter_rate = self._flow_meter_rate(device)
        if meter_rate is not None:
            return meter_rate

        # Fall back to configured speed-based rates
        speed_level = self._speed_level(device)
        if speed_level is None or speed_level == 0:
            return 0.0

        return self.flow_rates.get(speed_level, 0.0)

    def _update_daily_volume(self) -> None:
        """Accumulate filtered volume based on current flow rate and elapsed time."""
        now = time.monotonic()

        # Reset at midnight (check date string)
        try:
            today = datetime.now().strftime("%Y-%m-%d")
        except Exception:
            today = None

        if today and today != self._daily_volume_date:
            self._daily_volume = 0.0
            self._daily_volume_date = today

        if self._last_flow_update is not None:
            elapsed_seconds = now - self._last_flow_update
            # Sanity cap: skip if gap > 10 minutes (probably a restart)
            if 0 < elapsed_seconds <= 600:
                flow_rate = self.get_current_flow_rate()
                self._daily_volume += flow_rate * (elapsed_seconds / 3600.0)

        self._last_flow_update = now

    def _get_remaining_cycle_seconds(self, timer_index: int) -> float:
        """Return remaining filtration seconds for a cycle timer today.

        Uses the FiltrationTimer from device settings.  timer_index 0 = cycle 1,
        1 = cycle 2.
        """
        if not self.data or not self.data.device:
            return 0.0

        device = self.data.device
        # Get filtration settings for the first filtration group
        if not device.settings.filtrations:
            return 0.0
        filtration = device.settings.filtrations[0]

        if timer_index >= len(filtration.timers):
            return 0.0

        timer = filtration.timers[timer_index]
        if not timer.enabled:
            return 0.0

        start_str = timer.time_on
        stop_str = timer.time_off
        if (
            not start_str
            or not stop_str
            or start_str == "00:00:00"
            or stop_str == "00:00:00"
        ):
            return 0.0

        try:
            tz = self._local_timezone()
            now = datetime.now(tz=tz)

            sh, sm, ss = map(int, start_str.split(":"))
            eh, em, es = map(int, stop_str.split(":"))

            start_dt = now.replace(hour=sh, minute=sm, second=ss, microsecond=0)
            stop_dt = now.replace(hour=eh, minute=em, second=es, microsecond=0)
        except ValueError, TypeError:
            return 0.0

        if stop_dt == start_dt:
            return 0.0
        if stop_dt > start_dt:
            periods = [(start_dt, stop_dt)]
        else:
            # The cycle crosses midnight: today it runs until the stop time
            # and again from the start time until midnight.
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            periods = [(midnight, stop_dt), (start_dt, midnight + timedelta(days=1))]

        return sum(
            max(0.0, (end - max(begin, now)).total_seconds()) for begin, end in periods
        )

    def _record_measured_flow(self, device: PoolCopDevice) -> None:
        """Learn the flow meter's rate for the speed the pump runs at."""
        pump = self._pump(device)
        if pump is None or not pump.pump_state:
            return
        valve_id = self._valve_id(device)
        if valve_id is not None and valve_id not in (0, 4, 5):
            return
        speed = self._speed_level(device)
        if not speed:
            return
        rate = self._flow_meter_rate(device)
        if rate is None:
            return
        previous = self.measured_flow_rates.get(speed)
        self.measured_flow_rates[speed] = round(
            rate
            if previous is None
            else previous + _MEASURED_FLOW_WEIGHT * (rate - previous),
            3,
        )

    def _estimated_flow_rate(self) -> float | None:
        """Return PoolCop's own estimated flow rate in m3/h, if set."""
        if self.data is None:
            return None
        rate = self.data.device.settings.pool.estimated_flowrate
        if not rate or rate <= 0:
            return None
        return to_metric(self.api.units, FLOW_RATE, rate)

    def _nearest_measured_rate(self, speed: int | None) -> float | None:
        """Return the rate measured at the speed closest to the given one."""
        if not self.measured_flow_rates:
            return None
        nearest = min(
            self.measured_flow_rates,
            key=lambda measured: (abs(measured - (speed or 1)), measured),
        )
        return self.measured_flow_rates[nearest]

    def _get_flow_rate_for_speed(self, speed: int | None) -> float:
        """Return the flow rate to plan with for a pump speed.

        In order: the rate measured at that speed, the configured one, the
        live meter reading if the pump runs at that speed now, PoolCop's
        estimated flow rate, and the rate measured at the nearest speed.
        Without a speed, the one the pump runs at now is used.
        """
        meter_rate = None
        current_speed = None
        if self.data:
            meter_rate = self._flow_meter_rate(self.data.device)
            current_speed = self._speed_level(self.data.device)
        if speed is None:
            speed = current_speed
        if speed:
            if rate := self.measured_flow_rates.get(speed):
                return rate
            if (rate := self.flow_rates.get(speed, 0.0)) > 0:
                return rate
            if meter_rate is not None and speed == current_speed:
                return meter_rate
        elif meter_rate is not None:
            return meter_rate
        if (rate := self._estimated_flow_rate()) is not None:
            return rate
        return self._nearest_measured_rate(speed) or 0.0

    @property
    def planned_remaining_volume(self) -> float:
        """Return the planned remaining filtration volume in m3 for today."""
        if not self.data:
            return 0.0

        device = self.data.device
        op_mode = self._mode_id(device)
        if op_mode is None:
            return 0.0

        # Modes with no predictable planned filtration
        # 0=Stop, 1=Freeze, 5=Manual, 6=Paused, 7=External, 8=Water Level Mgmt
        if op_mode in (0, 1, 5, 6, 7, 8):
            return 0.0

        # Check the configured filter timer mode for modes that the
        # operating mode alone cannot distinguish.
        filtration = (
            device.settings.filtrations[0] if device.settings.filtrations else None
        )
        filter_timer_name = filtration.filtration_mode if filtration else None

        # Map filtration mode names to the legacy numeric filter-timer IDs
        # used below.  Only the two we need to distinguish here:
        is_always_on = filter_timer_name == "Mode24H"
        is_continuous = filter_timer_name == "Continuous" or op_mode == 9

        if is_always_on:
            return self._remaining_hours_volume()

        if is_continuous:
            return self._remaining_hours_volume()

        # Mode 2: Forced - use forced_remaining x flow rate
        if op_mode == 2:
            pump = self._pump(device)
            if pump is not None and pump.forced_remaining != "00:00:00":
                try:
                    parts = pump.forced_remaining.split(":")
                    remaining_hours = (
                        int(parts[0]) + int(parts[1]) / 60.0 + int(parts[2]) / 3600.0
                    )
                except ValueError, IndexError:
                    remaining_hours = 0.0
                if remaining_hours > 0:
                    speed = self._speed_level(device)
                    flow = self._get_flow_rate_for_speed(speed)
                    return round(flow * remaining_hours, 3)
            return 0.0

        # Modes 3 (Auto), 4 (Timer) - use cycle timers
        if op_mode in (3, 4):
            total = 0.0
            for timer_idx, speed_attr in (
                (0, "speed_cycle1"),
                (1, "speed_cycle2"),
            ):
                remaining_secs = self._get_remaining_cycle_seconds(timer_idx)
                if remaining_secs > 0:
                    speed_name = (
                        getattr(filtration, speed_attr, "Speed1")
                        if filtration
                        else "Speed1"
                    )
                    speed = SPEED_NAME_TO_LEVEL.get(speed_name)
                    flow = self._get_flow_rate_for_speed(speed)
                    total += flow * (remaining_secs / 3600.0)
            return round(total, 3)

        return 0.0

    def _remaining_hours_volume(self) -> float:
        """Calculate volume from remaining hours today x current flow rate."""
        try:
            tz = self._local_timezone()
            now = datetime.now(tz=tz) if tz else datetime.now()
            midnight = now.replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            remaining_hours = (midnight - now).total_seconds() / 3600.0
            # Cap at 23 hours
            remaining_hours = min(remaining_hours, 23.0)
        except Exception:
            return 0.0

        speed = self._speed_level(self.data.device) if self.data else None
        flow = self._get_flow_rate_for_speed(speed)
        return round(flow * remaining_hours, 3)

    @property
    def planned_remaining_turnovers(self) -> float | None:
        """Return planned remaining turnovers (volume / pool_volume)."""
        if (pool_volume := self._pool_volume_m3()) is None:
            return None
        return round(self.planned_remaining_volume / pool_volume, 2)

    @property
    def daily_volume(self) -> float:
        """Return the accumulated daily filtration volume in m3."""
        return round(self._daily_volume, 3)

    @property
    def daily_turnovers(self) -> float | None:
        """Return the number of pool turnovers today (1.0 = one full turnover)."""
        if (pool_volume := self._pool_volume_m3()) is None:
            return None
        return round(self._daily_volume / pool_volume, 2)

    # ------------------------------------------------------------------
    # Cycle tracking
    # ------------------------------------------------------------------

    def _update_cycle_tracking(self, device: PoolCopDevice) -> dict[str, Any]:
        """Track cycle changes and update predictions."""
        cycle_status: dict[str, Any] = {
            "previous_mode": self._last_operation_mode,
            "predicted_end": None,
            "elapsed_time": None,
            "remaining_time": None,
        }

        try:
            current_mode = self._mode_id(device)
            if current_mode is None:
                return cycle_status

            now = time.time()

            # Check if operation mode changed
            if (
                self._last_operation_mode != current_mode
                and self._last_operation_mode is not None
            ):
                # Record cycle transition data
                if self._current_cycle_start is not None:
                    cycle_duration = now - self._current_cycle_start

                    # Only update duration for non-idle/pause/external modes
                    if self._last_operation_mode in [1, 2, 3, 4, 5]:
                        # Update the average duration using exponential moving average
                        # Weight: 30% new, 70% old
                        old_duration = self._cycle_durations[self._last_operation_mode]
                        if old_duration > 0:
                            new_duration = int(
                                (0.3 * cycle_duration) + (0.7 * old_duration)
                            )
                            self._cycle_durations[self._last_operation_mode] = (
                                new_duration
                            )
                            LOGGER.debug(
                                "Updated duration for mode %s: %.1f minutes",
                                self._last_operation_mode,
                                new_duration / 60,
                            )

                    # Record transition for analysis
                    self._cycle_transitions.append(
                        {
                            "from_mode": self._last_operation_mode,
                            "to_mode": current_mode,
                            "duration": cycle_duration,
                            "timestamp": now,
                        }
                    )

                    # Keep only last 20 transitions
                    if len(self._cycle_transitions) > 20:
                        self._cycle_transitions.pop(0)

                # New cycle started
                self._current_cycle_start = now
                LOGGER.debug(
                    "Cycle transition detected: %s -> %s",
                    self._last_operation_mode,
                    current_mode,
                )

            # Update last mode
            self._last_operation_mode = current_mode

            # Calculate elapsed and predicted remaining time
            if self._current_cycle_start is not None:
                elapsed_time = now - self._current_cycle_start
                cycle_status["elapsed_time"] = elapsed_time

                # Only predict for cycles with known durations
                if (
                    current_mode in [1, 2, 3, 4, 5]
                    and self._cycle_durations[current_mode] > 0
                ):
                    expected_duration = self._cycle_durations[current_mode]
                    remaining_time = max(0, expected_duration - elapsed_time)
                    cycle_status["remaining_time"] = remaining_time
                    cycle_status["predicted_end"] = now + remaining_time

        except KeyError, TypeError:
            # Don't crash cycle tracking on data parsing errors
            pass

        return cycle_status

    def _seed_cycle_durations_from_settings(self, device: PoolCopDevice) -> None:
        """Seed cycle duration predictions from device settings."""
        if not device.settings.filtrations:
            return
        filtration = device.settings.filtrations[0]

        seeds: dict[int, str] = {
            2: filtration.backwash_duration,  # Backwash mode
            5: filtration.rinse_duration,  # Rinse mode
        }

        for mode, time_str in seeds.items():
            if not time_str or time_str == "00:00:00":
                continue
            try:
                parts = time_str.split(":")
                seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
            except ValueError, IndexError:
                continue
            if (
                seconds > 0
                and self._cycle_durations[mode] == DEFAULT_CYCLE_DURATIONS[mode]
            ):
                self._cycle_durations[mode] = seconds
                LOGGER.debug(
                    "Seeded mode %d duration from settings: %ds", mode, seconds
                )

    # ------------------------------------------------------------------
    # Data update
    # ------------------------------------------------------------------

    async def _async_device_call[T](
        self, func: Callable[[], Awaitable[T]], *, exempt: bool = False
    ) -> T:
        """Call the API for this device, respecting the per-device rate limit."""
        async with self._device_lock:
            if not exempt and self._last_device_call is not None:
                wait = self._last_device_call + ENTITY_RATE_LIMIT - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
            try:
                try:
                    return await func()
                except PoolCopClientRateLimitError as err:
                    if (
                        err.retry_after is None
                        or err.retry_after > RATE_LIMIT_RETRY_MAX
                    ):
                        raise
                    LOGGER.debug("Rate limited, retrying in %s s", err.retry_after)
                    await asyncio.sleep(err.retry_after + RATE_LIMIT_RETRY_MARGIN)
                    return await func()
            finally:
                self._last_device_call = time.monotonic()

    async def _async_get_device(self) -> PoolCopDevice:
        """Read the device, retrying once after a server error.

        The API occasionally answers a read with a 500; one retry avoids
        making every entity unavailable until the next update.
        """
        try:
            return await self._async_device_call(
                lambda: self.api.get_device(self.device_id)
            )
        except (
            PoolCopClientAccessExpiredError,
            PoolCopClientAuthError,
            PoolCopClientConnectionError,
            PoolCopClientNotFoundError,
            PoolCopClientRateLimitError,
        ):
            raise
        except PoolCopClientError as err:
            LOGGER.debug("Reading the PoolCop failed, retrying once: %s", err)
            return await self._async_device_call(
                lambda: self.api.get_device(self.device_id)
            )

    @property
    def _auth_failing_since(self) -> float | None:
        """When the key started being rejected (kept across setup retries)."""
        return self.hass.data.get(DATA_AUTH_FAILING_SINCE, {}).get(
            self.config_entry.entry_id
        )

    async def _async_handle_auth_failure(self, err: PoolCopClientAuthError) -> NoReturn:
        """Handle a rejected key without giving up on a key that worked.

        A key that has never worked (a typo, or a 2.x key after upgrading)
        needs replacing, so ask at once. A key that has worked before is most
        likely rejected because of an API outage: keep polling, and only offer
        reauth after a long time, and not while PoolCop's health check reports
        an outage. Polling continues meanwhile and the offer is withdrawn once
        the key works again.
        """
        if self._verified_key_fingerprint != self._key_fingerprint:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        failing = self.hass.data.setdefault(DATA_AUTH_FAILING_SINCE, {})
        since = failing.setdefault(self.config_entry.entry_id, time.monotonic())
        self.update_interval = timedelta(seconds=MAX_UPDATE_INTERVAL)
        if not await self.api.check_health():
            LOGGER.warning(
                "The PoolCop API reports an outage and rejected the API key; "
                "retrying every %d s (%s)",
                MAX_UPDATE_INTERVAL,
                err,
            )
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="api_outage"
            ) from err
        if time.monotonic() - since >= AUTH_REAUTH_NOTICE_AFTER:
            self.config_entry.async_start_reauth(self.hass)
        LOGGER.warning(
            "The PoolCop API rejected the API key, which worked before (%s); "
            "retrying every %d s",
            err,
            MAX_UPDATE_INTERVAL,
        )
        raise UpdateFailed(
            translation_domain=DOMAIN, translation_key="auth_retrying"
        ) from err

    @callback
    def _async_key_accepted(self) -> None:
        """Record a working key and withdraw a reauth offer from an outage."""
        failing = self.hass.data.get(DATA_AUTH_FAILING_SINCE, {})
        if failing.pop(self.config_entry.entry_id, None) is not None:
            for flow in self.config_entry.async_get_active_flows(
                self.hass, {SOURCE_REAUTH}
            ):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])
        if self._verified_key_fingerprint != self._key_fingerprint:
            self._verified_key_fingerprint = self._key_fingerprint
            self._last_save_time = None  # save with this update's learned data

    async def _async_refresh_pool(self) -> None:
        """Refresh pool info (location, timezone); failures keep stale data."""
        try:
            if self._pool is not None:
                self._pool = await self.api.get_pool(self._pool.id)
            else:
                pools = await self.api.get_pools()
                self._pool = next(
                    (
                        pool
                        for pool in pools
                        if any(dev.id == self.device_id for dev in pool.devices)
                    ),
                    None,
                )
            self._pool_last_fetch = time.monotonic()
        except PoolCopClientError:
            LOGGER.debug("Failed to refresh pool info", exc_info=True)

    async def _async_refresh_alarms(self) -> None:
        """Refresh the alarm catalog; failures keep the previous one."""
        try:
            catalog = await self.api.get_alarms()
        except PoolCopClientError:
            LOGGER.debug("Failed to read the alarm catalog", exc_info=True)
            self._alarms_next_fetch = time.monotonic() + (
                _ALARMS_RETRY_INTERVAL
                if self._alarm_catalog
                else _ALARMS_FIRST_RETRY_INTERVAL
            )
            return
        self._alarms_next_fetch = time.monotonic() + _ALARMS_REFRESH_INTERVAL
        if catalog != self._alarm_catalog:
            self._alarm_catalog = catalog
            self._last_save_time = None  # store it with this update

    async def _async_update_data(self) -> PoolCopData:
        """Fetch data from PoolCop Client API."""
        try:
            device = await self._async_get_device()
        except PoolCopClientAuthError as err:
            await self._async_handle_auth_failure(err)
        except PoolCopClientAccessExpiredError as err:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"{ISSUE_ACCESS_EXPIRED}_{self.config_entry.entry_id}",
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_ACCESS_EXPIRED,
                translation_placeholders={"title": self.config_entry.title},
                learn_more_url="https://my.poolcop.com",
            )
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="access_expired"
            ) from err
        except PoolCopClientRateLimitError as err:
            # Back off until the rate limit window resets
            retry_after = err.retry_after or MIN_UPDATE_INTERVAL
            self.update_interval = timedelta(
                seconds=max(retry_after, self._poll_interval.total_seconds())
            )
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="rate_limited"
            ) from err
        except PoolCopClientError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        self.update_interval = self._poll_interval
        self._async_key_accepted()
        ir.async_delete_issue(
            self.hass, DOMAIN, f"{ISSUE_ACCESS_EXPIRED}_{self.config_entry.entry_id}"
        )

        # Refresh pool info periodically (lat/lon/timezone)
        if (
            self._pool_last_fetch is None
            or time.monotonic() - self._pool_last_fetch >= _POOL_REFRESH_INTERVAL
        ):
            await self._async_refresh_pool()

        if (
            self._alarms_next_fetch is None
            or time.monotonic() >= self._alarms_next_fetch
        ):
            await self._async_refresh_alarms()

        await self._async_update_time_zone(device)

        # Seed cycle durations from settings (only overrides defaults)
        self._seed_cycle_durations_from_settings(device)

        data = PoolCopData(
            device=device,
            pool=self._pool,
            cycle_status=self._update_cycle_tracking(device),
            alarms=(
                self._alarm_catalog.for_model(device.version_info.model)
                if self._alarm_catalog
                else {}
            ),
            time_zone=self._time_zone or dt_util.UTC,
        )

        # Accumulate daily filtration volume
        self._update_daily_volume()
        self._record_measured_flow(device)

        # Save learned data periodically
        now = time.monotonic()
        if self._last_save_time is None or now - self._last_save_time > _SAVE_INTERVAL:
            self._last_save_time = now
            self.config_entry.async_create_background_task(
                self.hass, self.async_save_learned_data(), "poolcop_save_learned_data"
            )

        return data

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def async_save_learned_data(self) -> None:
        """Save learned data to storage."""
        data = {
            "cycle_durations": self._cycle_durations,
            "measured_flow_rates": self.measured_flow_rates,
            "daily_volume": self._daily_volume,
            "daily_volume_date": self._daily_volume_date,
            "verified_key": self._verified_key_fingerprint,
            "alarm_catalog": (
                asdict(self._alarm_catalog) if self._alarm_catalog else None
            ),
        }
        await self._store.async_save(data)
        LOGGER.debug("Saved learned data to persistent storage")

    async def async_load_learned_data(self) -> None:
        """Load learned data from storage."""
        stored_data = await self._store.async_load()
        if stored_data:
            self._verified_key_fingerprint = stored_data.get("verified_key")
            if catalog := stored_data.get("alarm_catalog"):
                try:
                    self._alarm_catalog = AlarmCatalog(
                        older=[Alarm(**alarm) for alarm in catalog["older"]],
                        newer=[Alarm(**alarm) for alarm in catalog["newer"]],
                    )
                except KeyError, TypeError:
                    LOGGER.debug("Ignoring a stored alarm catalog", exc_info=True)
            if "cycle_durations" in stored_data:
                # JSON serializes int keys as strings; convert back
                for k, v in stored_data["cycle_durations"].items():
                    self._cycle_durations[int(k)] = int(v)
                LOGGER.debug("Loaded saved cycle durations: %s", self._cycle_durations)

            if measured := stored_data.get("measured_flow_rates"):
                # JSON serializes int keys as strings; convert back
                try:
                    self.measured_flow_rates = {
                        int(k): float(v) for k, v in measured.items()
                    }
                except AttributeError, TypeError, ValueError:
                    LOGGER.debug("Ignoring stored measured flow rates", exc_info=True)

            if "daily_volume" in stored_data and "daily_volume_date" in stored_data:
                today = datetime.now().strftime("%Y-%m-%d")
                if stored_data["daily_volume_date"] == today:
                    self._daily_volume = float(stored_data["daily_volume"])
                    self._daily_volume_date = today
                    LOGGER.debug("Restored daily volume: %.3f m3", self._daily_volume)

    async def async_config_entry_first_refresh(self) -> None:
        """First refresh handling."""
        # Load stored data before first refresh
        await self.async_load_learned_data()
        await super().async_config_entry_first_refresh()

    # ------------------------------------------------------------------
    # Pending commands
    # ------------------------------------------------------------------

    def set_pending(self, key: str, value: Any) -> None:
        """Remember a requested state until the device reports it."""
        self._pending[key] = (value, time.monotonic() + PENDING_COMMAND_TIMEOUT)

    def resolve_pending[T](self, key: str, actual: T) -> T:
        """Return the requested state while a command is pending, else actual.

        A pending state is dropped once the device reports it or after
        PENDING_COMMAND_TIMEOUT seconds.
        """
        if (pending := self._pending.get(key)) is None:
            return actual
        value, deadline = pending
        if actual == value or time.monotonic() >= deadline:
            del self._pending[key]
            return actual
        return cast(T, value)

    # ------------------------------------------------------------------
    # Command methods
    # ------------------------------------------------------------------

    async def _async_command(
        self,
        func: Callable[[], Awaitable[None]],
        *,
        exempt: bool = False,
        pending: tuple[str, Any] | None = None,
    ) -> None:
        """Send a command, translating API errors for the user."""
        try:
            await self._async_device_call(func, exempt=exempt)
        except PoolCopClientAuthError as err:
            # A working key that is refused a command lacks write permission
            # on this PoolCop (it may only view it).
            key_works = (
                self._verified_key_fingerprint == self._key_fingerprint
                and self._auth_failing_since is None
            )
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_control_permission" if key_works else "auth_failed",
            ) from err
        except PoolCopClientAccessExpiredError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="access_expired"
            ) from err
        except PoolCopClientRateLimitError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="rate_limited"
            ) from err
        except PoolCopClientError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        if pending is not None:
            self.set_pending(*pending)

    async def set_pump(self, on: bool) -> None:
        """Turn the pump on or off."""
        await self._async_command(
            lambda: self.api.set_pump(self.device_id, on=on),
            exempt=True,
            pending=("pump", on),
        )

    async def set_pump_speed(self, speed: str) -> None:
        """Set the pump speed (None, Speed1-Speed8)."""
        await self._async_command(
            lambda: self.api.set_pump_speed(self.device_id, speed),
            pending=("pump_speed", speed),
        )

    async def set_valve_position(self, position: str) -> None:
        """Set the valve position (Filter, Waste, Closed, Backwash, Bypass, Rinse)."""
        await self._async_command(
            lambda: self.api.set_valve_position(self.device_id, position),
            exempt=True,
            pending=("valve_position", position),
        )

    async def stop_backwash(self) -> None:
        """Stop a backwash in progress."""
        await self._async_command(
            lambda: self.api.stop_backwash(self.device_id), exempt=True
        )

    async def clear_alarm(self, code: str) -> None:
        """Clear a specific alarm by code."""
        await self._async_command(lambda: self.api.clear_alarm(self.device_id, code))

    async def clear_all_alarms(self) -> None:
        """Clear all active alarms."""
        await self._async_command(lambda: self.api.clear_all_alarms(self.device_id))

    async def set_auxiliary(self, module: str, aux_id: int, *, on: bool) -> None:
        """Set an auxiliary output on or off."""
        await self._async_command(
            lambda: self.api.set_auxiliary(self.device_id, module, aux_id, on=on),
            exempt=True,
            pending=(f"aux_{module}_{aux_id}", on),
        )

    async def set_forced_filtration(self, mode: str) -> None:
        """Set forced filtration mode (NotForced, Forced24H, Forced48H, Forced72H)."""
        await self._async_command(
            lambda: self.api.set_pump_forced(self.device_id, mode),
            pending=("forced_filtration", mode),
        )

    async def set_filtration_mode(self, mode: str) -> None:
        """Set the filtration mode, keeping the current timers.

        The timers are sent along: the API refuses Timer mode without them.
        """
        timers = self.filtration_timers_with({}) or None
        await self._async_command(
            lambda: self.api.set_filtration_timer(self.device_id, mode, timers=timers),
            pending=("filtration_mode", mode),
        )

    async def set_filtration_timers(
        self, mode: str, timers: Sequence[FiltrationTimer] | None
    ) -> None:
        """Set the filtration mode and timers."""
        await self._async_command(
            lambda: self.api.set_filtration_timer(self.device_id, mode, timers=timers),
            pending=("filtration_mode", mode),
        )

    def filtration_timers_with(
        self, changes: dict[int, dict[str, Any]]
    ) -> list[FiltrationTimer]:
        """Return the current filtration timers with changes applied.

        ``changes`` maps a timer index (0 = cycle 1) to FiltrationTimer fields.
        Changes are refused when the current timers weren't read, since the
        timers left out would be sent as disabled.
        """
        filtrations = self.data.device.settings.filtrations
        if changes and not filtrations:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="filtration_timers_unknown"
            )
        timers = list(filtrations[0].timers) if filtrations else []
        for index in sorted(changes):
            while len(timers) <= index:
                timers.append(FiltrationTimer(id=len(timers) + 1))
            timers[index] = replace(timers[index], **changes[index])
        return timers

    async def set_heating_setpoint(
        self, setpoint: float, aux_id: int, module: str = "None"
    ) -> None:
        """Set the heating setpoint for an auxiliary."""
        await self._async_command(
            lambda: self.api.set_heating_setpoint(
                self.device_id, setpoint, aux_id, module
            )
        )

    async def set_water_valve(self, *, open_valve: bool) -> None:
        """Open (refill) or close the water valve.

        PoolCop is asked first whether the valve can move, so a refusal comes
        with its reason. The check and the command are one device call: the
        API allows the command 1 s after the check, but a 429 retry resends
        only the command.
        """
        checked = False

        async def check_and_send() -> None:
            nonlocal checked
            if not checked:
                checked = True
                await self._async_check_water_valve(open_valve=open_valve)
            await self.api.set_water_valve(self.device_id, open_valve=open_valve)

        await self._async_command(check_and_send, pending=("water_valve", open_valve))

    async def _async_check_water_valve(self, *, open_valve: bool) -> None:
        """Raise if PoolCop says the water valve can't move now."""
        try:
            options = await self.api.get_water_valve_options(self.device_id)
        except PoolCopClientError:
            # The check only explains refusals; the command still decides
            LOGGER.debug("Could not check the water valve", exc_info=True)
            return
        if open_valve:
            allowed, reason = options.can_open, options.open_blocked_reason
        else:
            allowed, reason = options.can_close, options.close_blocked_reason
        # Without a reason the command's own error says as much
        if allowed or not reason:
            return
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=(
                "water_valve_cannot_open" if open_valve else "water_valve_cannot_close"
            ),
            translation_placeholders={"reason": reason},
        )

    async def set_dmx(self, requested: DmxState) -> None:
        """Set the DMX lighting to the requested state.

        PoolCop wants the color only for a static color and the cycle
        duration only for the rainbow; turning off ignores everything else.
        """
        rainbow = requested.mode == "RainbowSynced"
        await self._async_command(
            lambda: self.api.set_dmx(
                self.device_id,
                on=requested.state,
                mode=requested.mode,
                brightness=round(requested.brightness),
                color=None if rainbow else requested.color,
                cycle_duration=requested.cycle_duration if rainbow else None,
            ),
            pending=("dmx", requested),
        )

    async def set_jet_stream(self, on: bool) -> None:
        """Turn the jet stream on or off."""
        await self._async_command(
            lambda: self.api.set_jet_stream(self.device_id, on=on),
            pending=("jet_stream", on),
        )
