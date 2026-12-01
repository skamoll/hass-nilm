# Contributing

Use the [README](README.md) for installation and usage, the [architecture guide](docs/architecture.md) for design and runtime contracts, and [docs/](docs/) for detailed guides and validation reports. Update the relevant document when a change affects configuration, entities, events, or behavior.

## Local development

Run the engine and structural checks with Python 3.12 or 3.13, matching the standalone CI jobs.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install pytest pytest-asyncio ruff
ruff check .
ruff format --check .
python -m pytest -v
```

For changes to the Home Assistant adapter, use a separate Python 3.14 environment and install the same dependencies as the integration job.

```bash
python3.14 -m venv ~/.venvs/hass-nilm-ha
source ~/.venvs/hass-nilm-ha/bin/activate
python -m pip install -e ".[dev]"
python tests/ha_test_requirements.py > ha-requirements.txt
if [ -s ha-requirements.txt ]; then python -m pip install -r ha-requirements.txt; fi
python -m pytest -v
```

Run `python -m pytest tests/test_engine.py` for the core engine or add `-k <substring>` to select tests by name. Home Assistant tests are skipped when the host package is absent. See the [CI workflow](.github/workflows/ci.yml) and [tool configuration](pyproject.toml).

## Code and compatibility

- Put detection, filtering, attribution, and numeric models in `engine/`. Keep its inputs explicit and its calculations deterministic. Put Home Assistant state access, timers, Recorder, registries, and persistence in the integration layer.
- Use typed fields and include units in identifiers where they matter, such as `power_w`, `energy_kwh`, and `min_on_s`. Use timezone-aware timestamps and pass elapsed time through samples for calculations.
- Keep work on the live path bounded and move historical scans off the Home Assistant event loop. Keep public action names, config keys, entity unique IDs, and cycle event payloads stable.
- Keep configuration schemas, defaults, service descriptions and translations aligned when changing an option. Update `strings.json` and both translation files when adding or changing UI strings.
- Use deterministic samples for detector regressions. Use Home Assistant tests for setup and reload, entities, service schemas, or events. For changes to attribution, measure false and missed cycles as well as energy and timing errors. Include overlaps or missing samples when they are relevant.

## Upgrade compatibility

Every release must load existing installations with their configuration, appliance profiles, entity identities, historical statistics, and accumulated energy intact. Prefer additive changes with defaults that preserve existing behavior. Keep the existing public contract available when adding a replacement for an action, entity, or event field.

If existing data needs conversion, include a versioned migration in the release that introduces the new schema. Run it before the new code uses the data. Use Home Assistant's `async_migrate_entry` for config-entry data and options, and versioned loading for the discovery store. Validate the converted data before saving it or advancing its schema version. Preserve the original data on failure and make the conversion safe to retry. Keep storage schema versions separate from release versions. [Home Assistant config-entry versioning](https://contributors.home-assistant.io/blog/2023/12/18/config-entry-minor-version/)

Before releasing a schema change, test a fresh install and upgrades from each affected schema, including an upgrade that skips intermediate releases. Verify that a failed or repeated migration leaves a recoverable installation and check that entity identities and energy totals survive. Document the affected versions, any steps a user must take before installing the update, and the rollback procedure. If the previous release cannot read the converted data, require a pre-upgrade backup and document restoring it as part of rollback. Publish only after the upgrade checks pass.

## Documentation

- Write public documentation in English. Use repository-relative links and link to the implementation or test when describing a contract.
- Keep explanations of module boundaries in the architecture guide. Put task-specific instructions and field reports in `docs/` and link to them from the relevant section of the README.
- In validation reports, state the tested version, setup, measurement method, and limits. Separate observed results from proposed changes.

## Pull requests and releases

- Keep each pull request focused. Describe the affected behavior, the verification performed, and any migration a user needs. Use a short commit subject such as `docs: document compressor validation` or `fix: preserve cycle energy on reload`.
- Use synthetic fixtures or sanitized aggregates in public reports. Remove installation identifiers, absolute timestamps, local paths, and raw household histories from examples, logs, and diagnostics before sharing.
- Keep the version in the Home Assistant [manifest](custom_components/hass_nilm/manifest.json) aligned with [project metadata](pyproject.toml). The current [release workflow](.github/workflows/release.yml) can publish and, when needed, bump the patch version on a push to `main`, including documentation-only changes. It also handles explicit `v*` tags and manual runs. Review release effects before merging.
