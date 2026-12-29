# NILM Appliance Disaggregator for Home Assistant (`hass-nilm`)

[![CI](https://github.com/skamoll/hass-nilm/actions/workflows/ci.yml/badge.svg)](https://github.com/skamoll/hass-nilm/actions/workflows/ci.yml)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A Home Assistant custom integration for **non-intrusive load monitoring (NILM)**. It estimates appliance power and energy from shared-circuit meters, subtracts known loads, and can classify multi-phase appliance cycles. The deterministic engine runs inside Home Assistant with no additional runtime dependencies.

---

## Architecture & Core Invariants

- **Pure Deterministic Engine (`custom_components/hass_nilm/engine/`):** Zero `homeassistant.*` imports, bounded `collections.deque` ring buffers, median edge-preserving filtering, and trapezoidal Riemann energy integration.
- **Hierarchical Residual Tree (`SourceLine`) with Skew Guard:** Subtracts known child sub-meters (`max(0, P_parent - ∑ P_children)`) while applying a configurable settling window (`skew_hold_s`) whenever a child load toggles, preventing phantom residual spikes caused by different sensor polling intervals.
- **Known switched loads (`known_loads_json`):** Lights or relays that Home Assistant already controls do not need to be guessed. List them in *Configure → Edit line* as `[{"entity_id": "switch.garage_light", "power_w": 110}]` (power measured once, while on). Each one becomes a virtual sub-meter that reports `power_w` while the entity is `on` and 0 W while it is `off`, and is subtracted from the residual like any other child meter. Unavailable states are ignored rather than read as 0 W.
- **Energy audit (v0.3.0):** each line now reports the signed *parent minus sub-meters* power (the residual clamps at 0 W and hides sub-meters that read high), plus today's parent and sub-meter energy, their imbalance and the closure percentage. Every power sub-meter named `…_power` is paired automatically with its `…_energy` counter; when the two disagree for 10 minutes (≥150 W and ≥30 %), the *Silent sub-meter* problem sensor turns on, lists it, and the line subtracts the power implied by the counter instead of the stale reading. Daily counters restart at midnight and after a Home Assistant restart.
- **Three Composable Appliance Archetypes:**
  1. **`step` (*NILM Blueprint* style):** Pairs rising and falling `ΔW` edges within `[min_power_w, max_power_w]` with `min_on_s` / `max_on_s` guards (resistive heaters, ovens, kettles, pumps).
  2. **`cycling` (Thermostatic / pulsed):** Groups repeated heating bursts separated by thermal off-gaps into a single active session while attributing power only during real active draws (ovens, hobs, fridges, irons).
  3. **`multiphase` (Finite-state cycle & program matcher):** Tracks ordered phases (e.g., `prewash` → `heating` → `wash_rinse` → `spin`) on shared circuits or dedicated smart plugs, closes cycles only after valid work + sustained idle, and matches labeled program fingerprints (returning `unknown_program` when ambiguous).
- **Power Conservation Ceiling:** Active inferred appliance powers on a `SourceLine` are proportionally or priority-clamped so `∑ P_inferred ≤ P_residual` at every instant.
- **Cycle recovery:** Home Assistant saves detector state for each line on orderly shutdown and config entry unload. On startup, a snapshot up to 15 minutes old can resume cycles when its format, line settings, and appliance profiles match. A config entry reload can also carry live state in memory. Cumulative energy uses the higher of the saved detector total and the restored energy sensor value.
- **On-Demand Recorder Scanner:** Service `hass_nilm.scan_recorder` inspects historical Recorder states on a background executor thread (`async_add_executor_job`) and suggests step signatures and recurring cycle profiles.

---

## Learning appliances (pattern discovery)

Each line learns from up to 30 days of Recorder power history. Discovery runs daily at 03:40 and five minutes after setup when the discovery state is missing or outdated.

1. **Discover** - steady-state edges are detected, ON/OFF edges are paired into runs, and runs are grouped by power and duration (density peaks on a log scale). Each group is a *pattern*: median power, run length, runs per day, periodicity and a hint (fridge compressor, No Frost defrost, kettle...).
2. **Ask** - every new pattern that no existing detector explains appears in **Settings > System > Repairs** as *"New load pattern on <line>: which appliance is it?"*. Open it to **name** it, **ignore** it, or **merge** it when a compatible target exists.
3. **Build** - naming a pattern creates its detector automatically, with power bands and timings taken from the observed spread. Patterns are matched across days, so each one is asked once.

Run it on demand with the `hass_nilm.discover_patterns` action (returns the learned patterns). History is read in 3-day chunks without attributes, off the event loop.

To stop these questions on a line (for example a main breaker that only adds up other lines), turn off **Look for new appliances and ask about them** in its source line settings. The line and its detectors keep measuring.

Use **Merge** when two observations describe the same appliance on the same line. Choose another pending pattern and enter a name to create one step detector for both, or choose an existing step profile and leave the name blank. The power bands must overlap. Merging extends the detector's power and timing bounds and lowers the minimum cycle energy if needed. An existing profile retains its ID, entities, name, and other settings. The original observations remain in the discovery store.

## Trying changes on past data (replay)

The `hass_nilm.replay_line` action runs a line's Recorder history through its detectors the way the live coordinator does, and returns:

- the cycles it would have detected;
- running periods that never became a cycle (short flickers);
- for each cycle, the step a **reference meter** saw at its start and end. By default this is the meter of the upstream line that lists this line's meter as a sub-meter, for example an RCD-level clamp meter above a circuit breaker meter, which gives an independent check of the detected edges.

Pass `appliance_overrides` (for example `{"nevera": {"priority": 50}}`) or `extra_appliances` to try profile changes without saving them. Periods of up to 7 days; one hour before the start is used to warm the detectors up.

## Daily reference confirmation

At 04:20 in Home Assistant's local time zone, Hass-NILM replays the previous 24 hours of Recorder history with the saved appliance profiles. A line qualifies when its parent meter is configured as a sub-meter on another Hass-NILM line. The parent meter of that upstream line supplies the independent reference, such as a clamp meter upstream of one or more breaker meters. Keep the line's meter, its configured sub-meters, and the reference meter in Recorder history.

The **Reference confirmation** diagnostic sensor on each appliance shows the percentage of checked cycles whose start and end steps were both visible on the reference meter. The line's diagnostic sensor pools the appliance counts to calculate one percentage. Each sensor includes the time interval, reference entity, counts of confirmed and unconfirmed cycles, cycles without usable reference data, ended runs that did not become cycles (flickers), and detected cycle energy in kWh. The percentage is unknown when no cycle could be checked.

With at least eight checked cycles, an appliance opens a Repairs warning if confirmation drops below 60% or more than 25 percentage points below its median for eligible checks in the previous seven local calendar days. An eligible check that meets both thresholds clears the warning. Results survive restarts, with one snapshot per local date for up to 14 days.

Run the same check any time from **Developer Tools → Actions**. The action returns the period, counts and percentage for each appliance and the line totals. An on-demand check publishes its result and updates the snapshot for that local date.

```yaml
action: hass_nilm.run_self_check
data:
  config_entry_id: your_line_entry_id
response_variable: reference_check
```

Omit `config_entry_id` if only one Hass-NILM line is loaded. A line without an upstream reference or an available Recorder reports that the check was skipped.

## Managing appliances

Open **Appliances** in the Home Assistant sidebar to browse profiles across all source lines. The panel shows observed power and duration bands, recent cycle energy, and pending patterns. Observed bands use a common scale and show P10, the median, and P90. Profiles without observations show their configured power range. **Open profile settings** leads to the native Home Assistant configuration for that profile's line.

Open **Settings → Devices & Services → Helpers** and look for a sensor created by hass-nilm on the relevant source line, such as its **Residual power** sensor. Open the sensor's settings (gear icon), choose the configuration option for **NILM Appliance Disaggregator**, and select **Appliances**. Home Assistant lists hass-nilm as a helper.

Select a profile to inspect its power band, upstream sensor and downstream sub-meters. Profiles linked to discovery results also show the observed P10, median and P90 for power and run duration.

Use **Edit profile** to rename or tune an appliance while keeping its detector ID and Home Assistant entity identities. **Delete profile** asks for confirmation before removing the detector. Manage unnamed patterns in **Settings → System → Repairs**.

Set **Minimum energy to show as running** (`min_running_energy_kwh`) to suppress short false starts. The running and phase sensors stay off and the power sensor reads 0 W until a confirmed run accumulates that many kWh. The default of 0 publishes the run as soon as the detector confirms it. For example, a threshold of 0.005 kWh takes about 72 seconds to reach at 250 W. Use a threshold below the energy of the shortest run you want to see.

The threshold affects live reporting. Cycle validation still uses `min_cycle_energy_kwh` and the detector's duration rules. Completed cycles keep their detected start and full energy. A run that crosses the reporting threshold can still be discarded later if it exceeds `max_duration_s`. Try the threshold on recorded data using `appliance_overrides` in the replay action.

## Electrical diagram

Open **Appliances → Electrical diagram** in the Home Assistant sidebar. Choose **Setup assistant** to start with a draft based on configured source lines, power meters, profiles, and known loads. Review the grid and main protection, solar equipment, EV charger, RCDs and breakers, sub-panels, appliances, and meter locations. Choose **Apply to editor** to lay out the draft and **Save diagram** to store it for this Home Assistant instance. You can reopen the assistant on an existing diagram. **Start from current Hass-NILM configuration** rebuilds the assistant draft from the current source lines.

Search the palette or drag a block beneath another block to connect it. Click a block to open its properties and use **Fed by** to change its upstream connection. Drag a branch to reparent it, or enable **Free layout** to position it manually. Select a block or a connection to attach a power entity. The meter can appear as a standalone block or as a live badge on a block or feed. Meter technology inferred from the Home Assistant registry can be edited. Link multiple profiles to the same appliance when they describe one physical device, such as a fridge compressor and its defrost cycle.

Use the mini-map or the canvas controls to navigate a large installation. Blocks can collapse their branches, and selected blocks or connections can be removed with Delete. Undo and redo apply to editor changes. **Export JSON** includes the installation and positions. **Import JSON** opens a draft for review before you save. The sidebar panel and its websocket API require a Home Assistant administrator.

Select an appliance and choose **Find placement** to see a suggested temporary meter location, each existing meter on its upstream path, and the other mapped loads on those branches. An existing dedicated meter can verify the fingerprint directly. **Review fingerprints** flags low reference confirmation, few cycles, and overlapping power ranges behind a shared meter. The diagram represents the mapped branch connections. A qualified electrician should confirm a proposed measurement point on the actual installation.

Rebuild the committed standalone editor with Node.js 24 and npm from the repository root.

```sh
cd frontend/diagram
npm ci
npm test
npm run build
```

The build produces `custom_components/hass_nilm/frontend/diagram.js`, including styles and dependencies. CI checks that rebuilding yields the same file.

## Entities Created per Appliance

| Platform | Entity Key | Device / State Class | Unit | Purpose |
|---|---|---|---|---|
| `binary_sensor` | `running` | `running` | — | True while the appliance session/cycle is active |
| `sensor` | `phase` | — | — | `off`, `running`, `paused_thermal`, or active phase name |
| `sensor` | `power` | `power` / `measurement` | `W` | Instantaneous attributed power (conservation-bounded) |
| `sensor` | `energy` | `energy` / `total_increasing` | `kWh` | Cumulative energy (trapezoidal Riemann + `RestoreEntity`, Energy Dashboard ready) |
| `sensor` | `last_cycle` | — | — | Summary of last completed cycle (`matched_program`, `duration_min`, `energy_kwh`, `peak_w`, `high_blocks`, `confidence`) |

Plus diagnostic line sensors (`residual_power` in `W`, `unexplained_power` in `W`) and bus event `hass_nilm_cycle_finished` whenever an appliance completes a valid cycle.

See the [refrigerator compressor validation](docs/refrigerator-compressor-validation.md) for a field comparison against a dedicated meter and a procedure for tuning a shared-circuit detector.

---

## Installation

1. Install via **HACS → Integrations → Custom repositories** (`https://github.com/skamoll/hass-nilm`, category **Integration**) or copy `custom_components/hass_nilm` into `<config>/custom_components/hass_nilm`.
2. Restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration → NILM Appliance Disaggregator** to configure a monitored source line (`parent_power_entity` + optional `known_submeters`), then add appliances via **Configure** (`OptionsFlow`).
4. Optional: Run action **`hass_nilm.scan_recorder`** in **Developer Tools → Actions** against any power sensor to discover step sizes and recurring multi-block cycles from your Recorder history.

---

## Contributing

Read the [architecture guide](docs/architecture.md) for the runtime and detector design, and the [contribution guide](CONTRIBUTING.md) for development, testing, and repository conventions.

## License

MIT © Andres Bestard. See [LICENSE](LICENSE).
