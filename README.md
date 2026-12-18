<p align="center">
  <a href="https://www.poolcop.com"><picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/sstriker/hass-poolcop/main/custom_components/poolcop/brand/dark_logo.png">
    <img alt="PoolCop" src="https://raw.githubusercontent.com/sstriker/hass-poolcop/main/custom_components/poolcop/brand/logo.png" height="64">
  </picture></a>
</p>

<h1 align="center">PoolCop for Home Assistant</h1>

<p align="center">
  <a href="https://github.com/sstriker/hass-poolcop/releases"><img alt="Release" src="https://img.shields.io/github/v/release/sstriker/hass-poolcop"></a>
  <a href="https://www.home-assistant.io/integrations/marketplace/"><img alt="Marketplace Default" src="https://img.shields.io/badge/Marketplace-Default-41BDF5.svg"></a>
  <img alt="Home Assistant 2026.9+" src="https://img.shields.io/badge/Home%20Assistant-2026.9%2B-41BDF5.svg">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/sstriker/hass-poolcop"></a>
</p>

Monitor and control your [PoolCop](https://www.poolcop.com) pool controller
from Home Assistant, using the official PoolCop Client API. This is an
independent community project, not an official PoolCop product (see the
[disclaimer](#disclaimer)).

- **Water quality:** temperature, pH, ORP, salt, chlorine, pressure and water
  level.
- **Control:** pump on/off and speed, valve position, filtration mode and
  cycles, forced filtration, auxiliary outputs, jet stream, backwash, water
  refill, DMX lighting, clearing alarms.
- **Filtration insight:** flow rate, filtered volume and turnovers today, and
  what the rest of the day's cycles will add.
- **Alarms** with PoolCop's own label and severity, the pool on the map,
  diagnostics.
- English and Dutch.

> [!IMPORTANT]
> **Upgrading from 2.x?** PoolCopilot shut down in November 2026. Version 3
> needs a new API key; see [Upgrading from 2.x](#upgrading-from-2x).

## Installation

<a name="getting-an-api-key"></a>
**1. Get an API key.** In [MyPoolCop](https://my.poolcop.com/profile/apikey),
go to **Profile → Manage my key → Generate a key** and copy the key. One key
covers every PoolCop on your account.

<!-- ha-marketplace:exclude-start -->
**2. Install from the Marketplace.**

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=sstriker&repository=hass-poolcop&category=integration)

Download **PoolCop** and restart Home Assistant. The button also works on
Home Assistant 2026.9 and 2026.10, where it opens HACS.

<details>
<summary>Without the button</summary>

- **Marketplace** (Home Assistant 2026.11 and newer): **Settings →
  Marketplace**, search for **PoolCop** and download it.
- **HACS** (Home Assistant 2026.9 and 2026.10): open HACS, search for
  **PoolCop** and download it.
- **Manual:** copy `custom_components/poolcop` from the
  [latest release](https://github.com/sstriker/hass-poolcop/releases/latest)
  into your `config/custom_components` folder.

Restart Home Assistant afterwards.
</details>
<!-- ha-marketplace:exclude-end -->

**3. Add the integration.**

[![Open your Home Assistant instance and start setting up PoolCop.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=poolcop)

Or go to **Settings → Devices & services → Add integration → PoolCop**. Enter
the key, pick the PoolCop if your account has several, and check the pump's
flow rate per speed (used for filtered volume and turnovers).

Requires Home Assistant 2026.9 or newer and a PoolCop with active cloud access.

## Configuration

**Settings → Devices & services → PoolCop → Configure:**

| Option | Description |
| --- | --- |
| Pool on the map | Always show the pool on the map, or only when it needs attention. |
| Flow rate at speed 1–3 | The pump's flow rate per speed, in m³/h. |

With a flow meter, the integration learns the flow rate at each speed from
it, once the pump has run at that speed with water flowing. Run the pump at
each speed for a few minutes, for example with the pump speed selector; until
then, the rates above are used. If a speed has neither, PoolCop's estimated
flow rate is used, then the rate learned at the nearest speed.

To change the API key, choose **Reconfigure** on the entry.

## Entities

Entities only appear for equipment your PoolCop has.

| Platform | Entities |
| --- | --- |
| Sensor | Water and air temperature, pH, ORP, pressure, water level (and its height in cm with an analog sensor), salt, chlorine, pump speed, valve position, running status, filtration mode and cycles, forced filtration time left, backwash and refill history, alarm severity, firmware |
| Sensor (calculated) | Flow rate, filtered volume and turnovers today, planned remaining volume and turnovers, cycle elapsed and remaining time, predicted cycle end |
| Binary sensor | Pump running, active alarm, inputs, water level, pool cover, read-only auxiliary outputs, installed equipment |
| Switch | Pump, jet stream, auxiliary outputs (named after their PoolCop label, such as Pool Light) |
| Select | Pump speed, valve position, filtration mode, forced filtration (24, 48 or 72 hours) |
| Valve | Water valve (refill), with a water level system that can refill |
| Light | DMX lighting (PoolCop Infinity, Core and SPACE), with colour, brightness and a slow, normal or fast rainbow effect |
| Button | Clear alarms, stop backwash |
| Map | Pool location, named after the pool (a diagnostic entity; its state is the distance from home) |

Temperatures, pressures and volumes start out in the units of your PoolCop app;
you can change each sensor's unit in Home Assistant. Durations show as hours
and minutes (2h 10m).

The **Active alarm** sensor is on while PoolCop reports an alarm, and lists the
current alarms in its attributes, each with its code, label, severity
(`remind`, `warning`, `error` or `failure`) and description. Labels and
descriptions come from PoolCop, in the language set in your MyPoolCop (or
ProPoolCop) account, not Home Assistant's language. The
**Alarm severity** sensor shows the most serious one (`none` without alarms),
for example to be notified only of errors and failures. PoolCop's list of
alarms is read at startup and daily, and the last one read is kept for when
PoolCop can't be reached.

## Dashboard

![A PoolCop dashboard in Home Assistant](https://raw.githubusercontent.com/sstriker/hass-poolcop/main/docs/dashboard.png)

[`docs/dashboard.yaml`](docs/dashboard.yaml) is a ready-made dashboard: water
quality with 24-hour trends, the pump and filtration controls, the water valve
and the lighting. An Alarm section appears while PoolCop reports an alarm.

1. **Settings → Dashboards → Add dashboard → New dashboard from scratch**, and
   name it, for example Pool.
2. Open it, then **✏️ → ⋮ → Raw configuration editor**, and paste the file.
3. Replace every `1234` with your PoolCop's number, as in its device name
   (PoolCop 1234).
4. Remove the Water level or Lighting section if your PoolCop doesn't have
   that equipment, and save.

## Actions

| Action | What it does |
| --- | --- |
| `poolcop.set_pump_speed` | Set the pump speed (0–8, 0 = off). |
| `poolcop.toggle_pump` | Turn the pump on or off. |
| `poolcop.toggle_aux` | Toggle an auxiliary output. |
| `poolcop.set_valve_position` | Turn the valve to filter, waste, closed, backwash, bypass or rinse. Backwash starts a full filter cleaning (see below). |
| `poolcop.set_filtration_mode` | Set the filtration mode, keeping the cycle times. |
| `poolcop.set_filtration_timers` | Change the filtration cycles; fields left out keep their value. |
| `poolcop.clear_alarm` | Clear one alarm, or all of them. |
| `poolcop.stop_backwash` | Stop a backwash in progress. |

With more than one PoolCop, pass `config_entry_id` to choose one. Each action's
fields are described in **Developer tools → Actions**.

<details>
<summary>Examples</summary>

Run filtration cycle 1 from 08:00 to 12:00:

```yaml
action: poolcop.set_filtration_timers
data:
  mode: timer
  cycle_1_enabled: true
  cycle_1_start: "08:00:00"
  cycle_1_end: "12:00:00"
```

Start 24 hours of forced filtration after a storm warning:

```yaml
automation:
  - alias: Forced filtration after storm
    triggers:
      - trigger: state
        entity_id: binary_sensor.storm_warning
        to: "on"
    actions:
      - action: select.select_option
        target:
          entity_id: select.my_pool_forced_filtration
        data:
          option: forced_24h
```
</details>

## Good to know

- **Updates:** the PoolCop is read every 15 seconds.
- **Commands take 30 seconds to 2 minutes** to reach the PoolCop. Switches,
  selects and the light show the new state straight away, and the PoolCop can
  refuse a command that doesn't fit what it's doing (such as a valve change
  during a backwash).
- **Cleaning the filter:** setting the valve position to **Backwash**, with
  the **Valve Position** select or `poolcop.set_valve_position`, starts the
  full automatic filter cleaning, the same as **Clean filter** in the
  MyPoolCop app. PoolCop runs the backwash and rinse with its programmed
  settings, then returns to normal. **Stop backwash** ends it early.
- **Outages:** if the PoolCop cloud is down, entities become unavailable and
  come back by themselves. You only need to re-enter the key if you replaced
  or deleted it in MyPoolCop; Home Assistant asks after an hour, and not while
  PoolCop reports an outage.
- **Limitations:** ioniser and AutoChlor data aren't available in the Client
  API, and only the first pump and filtration system are supported. Filtered
  volume is as accurate as the flow rates you enter, unless a flow meter is
  installed. With a flow meter, the planned volume for a speed becomes
  accurate once the pump has run at that speed.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| Entities unavailable | Check the [PoolCop status page](https://status.poolcop.net/status/poolcop-cloud) and whether your PoolCop is online in MyPoolCop. Outages clear by themselves. |
| "Invalid API key" | Generate a key in [MyPoolCop](https://my.poolcop.com/profile/apikey). Keys from the old PoolCopilot don't work. |
| "This API key cannot access this PoolCop" | Use a key from the account that owns the PoolCop. |
| "This API key may view this PoolCop but not control it" | The account the key belongs to may only view this PoolCop. Use a key from an account that may control it, such as the owner's. |
| Repair: "PoolCop cloud access expired" | Renew cloud access in MyPoolCop or with your dealer. |
| A command doesn't seem to work | Wait 2 minutes, then check the command history in MyPoolCop. |

To report a problem, [open an issue](https://github.com/sstriker/hass-poolcop/issues)
with the diagnostics (device page → ⋮ → **Download diagnostics**; the key and
location are removed) and a debug log:

```yaml
logger:
  logs:
    custom_components.poolcop: debug
    aiopoolcop: debug
```

## Upgrading from 2.x

<details>
<summary>What changes in version 3</summary>

1. Get a Client API key (see [Installation](#installation)).
2. Update to version 3 and restart Home Assistant.
3. A repair notice appears; re-authenticate with the new key.

Your device, entity IDs and history stay. Changes:

- Removed, because the Client API doesn't provide them: ioniser, AutoChlor,
  ORP hyper-chlorination and next-injection times, water valve, refill status,
  water level cable status, filter mode and the old forced filtration
  sensors.
- **Operation Mode** is now **Running Status**, with new states such as
  `timer_mode`.
- Select options are lower-case keys (`filter`, `speed_2`, `forced_24h`,
  `not_forced`); update automations that use them.
- Actions take an optional `config_entry_id`; `set_pump_speed` takes 0–8.
</details>

## Removal

**Settings → Devices & services → PoolCop → ⋮ → Delete.** To revoke the key,
generate a new one in MyPoolCop.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and [DEVELOPMENT.md](DEVELOPMENT.md).
The integration uses the [aiopoolcop](https://pypi.org/project/aiopoolcop/)
library.

## Disclaimer

This integration is an independent, community-maintained project. It is not
affiliated with, endorsed by or supported by PCFR, the maker of PoolCop. For
help with the integration, use this repository's
[issues](https://github.com/sstriker/hass-poolcop/issues), not PoolCop
support.

PoolCop, the PoolCop logo and related names are trademarks of PCFR. They are
used here only to identify the products this integration works with.

The integration can control pool equipment (pump, valve, filtration). It is
provided "as is", without warranty of any kind, under the
[Apache License 2.0](LICENSE); you use it at your own risk.
