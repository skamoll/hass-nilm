# Architecture

`hass-nilm` is a Home Assistant custom integration for non-intrusive load monitoring. A configured source line reads a power meter and optional child loads, estimates appliance power from the remaining demand, and publishes appliance state, energy, and completed cycles. Each line is a Home Assistant config entry. This guide describes the implementation and its extension points. [Integration overview](../README.md) · [Manifest](../custom_components/hass_nilm/manifest.json)

## System context

```mermaid
flowchart LR
    Meters["Power meters and switches"] --> HA["Home Assistant states"]
    HA --> Coordinator["Line coordinator"]
    Coordinator --> Engine["Deterministic NILM engine"]
    Engine --> Coordinator
    Coordinator --> Outputs["Entities and cycle events"]
    HA --> Recorder["Home Assistant Recorder"]
    Recorder --> Discovery["History scans and pattern discovery"]
    Discovery --> Repairs["Repairs and appliance config"]
```

The integration runs inside Home Assistant. The engine is Python with standard-library dependencies. Home Assistant supplies the event loop, config entries, device and entity registries, Recorder, and local storage. HACS declares Home Assistant 2026.11.0 as its minimum. The project metadata and standalone engine checks support Python from 3.12, while the CI job that installs Home Assistant uses Python 3.14. [Project metadata](../pyproject.toml) · [HACS metadata](../hacs.json) · [CI workflow](../.github/workflows/ci.yml)

## Modules

| Area | Responsibility |
| --- | --- |
| [`__init__.py`](../custom_components/hass_nilm/__init__.py), [`config_flow.py`](../custom_components/hass_nilm/config_flow.py) | Entry lifecycle, configuration forms and administrative actions |
| [`coordinator.py`](../custom_components/hass_nilm/coordinator.py) | Config deserialization, subscriptions, normalization, live engine calls and cycle events |
| [`engine/`](../custom_components/hass_nilm/engine/) | Typed samples and profiles, residual power, detector state, attribution, energy and history algorithms |
| [`entity.py`](../custom_components/hass_nilm/entity.py), [`sensor.py`](../custom_components/hass_nilm/sensor.py), [`binary_sensor.py`](../custom_components/hass_nilm/binary_sensor.py) | Device topology, entity identity and published readings |
| [`discovery_manager.py`](../custom_components/hass_nilm/discovery_manager.py), [`recorder_scanner.py`](../custom_components/hass_nilm/recorder_scanner.py), [`repairs.py`](../custom_components/hass_nilm/repairs.py) | Historical input, pattern persistence and naming, and on-demand scans |
| [`panel.py`](../custom_components/hass_nilm/panel.py), [`frontend/`](../custom_components/hass_nilm/frontend/) | Sidebar catalog with an administrator-only data endpoint and bundled web assets |
| [`tests/`](../tests/) and [`.github/workflows/`](../.github/workflows/) | Engine, structural and Home Assistant checks, plus HACS release packaging |

## Live evaluation

1. Entry setup creates a coordinator, registers the line device, loads discovery state, forwards the entity platforms and registers listeners. Options changes reload the entry. Unload stops state listeners and discovery timers, saves pending discovery data, and unloads the platforms. [Entry lifecycle](../custom_components/hass_nilm/__init__.py)
2. The coordinator evaluates on relevant state changes and on a 15-second heartbeat so timers can advance when readings stay flat. It converts power to watts, reads child meters and known switched loads, and creates a timestamped `LineSample`. If parent power is unavailable, the coordinator retains the previous frame. [Coordinator](../custom_components/hass_nilm/coordinator.py) · [Constants](../custom_components/hass_nilm/const.py) · [Engine models](../custom_components/hass_nilm/engine/models.py)
3. The engine evaluates the silent-submeter check, subtracts child loads and the configured baseline, and filters the residual. With skew protection enabled, it can hold the previous stable residual while asynchronous parent and child readings reconcile. Detectors evaluate in priority order, and total attributed power is capped at the filtered residual. Integration uses elapsed time between samples and respects the maximum integration gap. [Residual tracker](../custom_components/hass_nilm/engine/residual.py) · [Line engine](../custom_components/hass_nilm/engine/engine.py) · [Detectors](../custom_components/hass_nilm/engine/detectors.py)
4. The resulting `LineFrame` provides appliance statuses, line diagnostics and completed cycles. Entities read the frame through the coordinator. Each completed cycle produces a `hass_nilm_cycle_finished` event. Appliances appear as devices linked to their source-line device. [Coordinator](../custom_components/hass_nilm/coordinator.py) · [Entity identity](../custom_components/hass_nilm/entity.py)

### Detector lifecycle

A `step` detector records the candidate timestamp at the rising edge and accumulates provisional energy during the configured confirmation hold. It closes the cycle on a qualifying falling edge, sustained low power, or the maximum run time. An optional maximum duration can discard an overlong match. The `cycling` detector groups recurring active bursts separated by thermal pauses. The `multiphase` detector tracks ordered phases and can compare a completed cycle with configured program fingerprints. [Detector implementation](../custom_components/hass_nilm/engine/detectors.py) · [Field validation](refrigerator-compressor-validation.md)

The line engine applies the optional minimum running energy after allocation and integration. Until the confirmed session reaches the threshold, the published appliance status is off and its allocated power is reported as unexplained at the line level. Allocation to other detectors and cycle accounting continue from the candidate's original start. Replay reads the same published running status as the live entities. [Line engine](../custom_components/hass_nilm/engine/engine.py) · [Replay](../custom_components/hass_nilm/engine/replay.py)

## History and persistence

- **Discovery** reads Recorder history in chunks, derives historical residual power from parent and metered child series, and runs pattern extraction in an executor. It runs daily and schedules an initial run when discovery state is absent or outdated. Accepted patterns become appliance profiles in config-entry options. Ignored and accepted patterns are persisted in a versioned per-line Home Assistant Store. [Discovery manager](../custom_components/hass_nilm/discovery_manager.py) · [Discovery algorithms](../custom_components/hass_nilm/engine/discovery.py) · [Repairs](../custom_components/hass_nilm/repairs.py)
- **Recorder scan** is an on-demand action over a selected entity. It reports candidate signatures without creating profiles. The integration registers administrative actions once and resolves a source line where the action needs one. [Recorder scanner](../custom_components/hass_nilm/recorder_scanner.py) · [Action registration](../custom_components/hass_nilm/__init__.py)
- **Energy** is accumulated by the engine. Appliance totals are restored through Home Assistant's sensor restore mechanism. The line's daily audit totals are maintained in memory. Treat diagnostic exports as installation data because they include configuration, profiles and the latest frame. [Energy sensor](../custom_components/hass_nilm/sensor.py) · [Energy audit](../custom_components/hass_nilm/engine/energy_audit.py) · [Diagnostics](../custom_components/hass_nilm/diagnostics.py)

Configuration and discovery data have independent schemas. The coordinator currently reads older profile fields with defaults and accepts JSON or structured values for phases and programs. A future incompatible config-entry schema must migrate before coordinator setup. A discovery-store schema change must migrate before the learner reads or saves patterns. [Config flow](../custom_components/hass_nilm/config_flow.py) · [Coordinator](../custom_components/hass_nilm/coordinator.py) · [Upgrade compatibility](../CONTRIBUTING.md#upgrade-compatibility)

The sidebar catalog combines profiles from config-entry options with observed power and duration bands from the discovery store. It reads live state from the existing Home Assistant entities. It opens native entity settings for profile management. The options flow keeps the existing appliance ID on edit and reuses the options reload path, so entity identity remains stable. [Sidebar adapter](../custom_components/hass_nilm/panel.py) · [Catalog options flow](../custom_components/hass_nilm/config_flow.py) · [Entity identity](../custom_components/hass_nilm/entity.py)

## Extension points

| Change | Entry point | Verification |
| --- | --- | --- |
| Detection rule or energy calculation | `engine/detectors.py`, `engine/engine.py` | Replay deterministic power samples and check attribution, timing, and energy |
| Configurable parameter | Engine model, adapter defaults and deserialization, config flow, and action schema where applicable | Load old and new configs and test the public entry point |
| Published sensor or event | Entity platform or cycle event in the coordinator | Check units, identity, translation keys, and payload compatibility |
| History feature | Recorder adapter, pure history algorithm, and discovery manager if it persists results | Run synthetic replay and exercise lifecycle or storage behavior in Home Assistant |

Keep the dependency direction from the Home Assistant adapter into the engine. An AST-based structural test checks that the engine does not import Home Assistant. Tests also check translation parity and manifest expectations. CI runs lint, formatting, engine and integration tests, Hassfest, and HACS validation where applicable. Merge enforcement depends on repository settings. [Structural tests](../tests/test_integration_structure.py) · [CI workflow](../.github/workflows/ci.yml) · [Contribution guide](../CONTRIBUTING.md)
