"""Home Assistant bridge for ``hass_nilm.replay_line`` (backtest a line on Recorder history)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCES,
    CONF_KNOWN_LOADS,
    CONF_KNOWN_LOADS_JSON,
    CONF_PARENT_POWER_ENTITY,
    CONF_SUBMETER_ENTITIES,
    DOMAIN,
)
from .coordinator import build_line_config, dict_to_appliance_profile, state_to_watts
from .engine import known_load_power, parse_known_loads, replay_line

WARM_UP = timedelta(hours=1)
MAX_SPAN = timedelta(days=7)
CHUNK = timedelta(days=1)

Series = list[tuple[datetime, float]]


def _merged(entry: ConfigEntry) -> dict[str, Any]:
    return {**entry.data, **entry.options}


def find_reference_entity(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """Parent meter of another line that meters this line's parent as a sub-meter.

    For a circuit line fed by a Tongou breaker, that is the RCD-level clamp meter
    (Shelly EM) upstream: an independent instrument that sees the same steps.
    """
    parent = _merged(entry).get(CONF_PARENT_POWER_ENTITY)
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id == entry.entry_id:
            continue
        o = _merged(other)
        if parent in (o.get(CONF_SUBMETER_ENTITIES) or ()):
            return str(o[CONF_PARENT_POWER_ENTITY])
    return None


def _profiles(
    entry: ConfigEntry, overrides: dict[str, dict[str, Any]], extra: list[dict[str, Any]]
) -> list:
    out = []
    for raw in _merged(entry).get(CONF_APPLIANCES, []):
        data = {**raw, **overrides.get(str(raw.get(CONF_APPLIANCE_ID)), {})}
        out.append(dict_to_appliance_profile(data))
    out.extend(dict_to_appliance_profile(item) for item in extra)
    return out


def _load_states(hass: HomeAssistant, entity: str, start: datetime, end: datetime) -> list:
    from homeassistant.components.recorder import history as recorder_history

    states: list = []
    t0, first = start, True
    while t0 < end:
        t1 = min(end, t0 + CHUNK)
        states.extend(
            recorder_history.state_changes_during_period(
                hass, t0, t1, entity, no_attributes=True, include_start_time_state=first
            ).get(entity, [])
        )
        first = False
        t0 = t1
    return states


def _power_series(hass: HomeAssistant, entity: str, start: datetime, end: datetime) -> Series:
    out: Series = []
    for st in _load_states(hass, entity, start, end):
        w = state_to_watts(st)
        if w is not None:
            out.append((st.last_updated, w))
    return out


def _known_load_series(
    hass: HomeAssistant, entry: ConfigEntry, start: datetime, end: datetime
) -> dict[str, Series]:
    merged = _merged(entry)
    try:
        loads = parse_known_loads(merged.get(CONF_KNOWN_LOADS) or merged.get(CONF_KNOWN_LOADS_JSON))
    except ValueError:
        return {}
    out: dict[str, Series] = {}
    for load in loads:
        series: Series = []
        for st in _load_states(hass, load.entity_id, start, end):
            w = known_load_power(load, st.state)
            if w is not None:
                series.append((st.last_changed, w))
        out[f"known:{load.entity_id}"] = series
    return out


def _iso(ts: datetime | None) -> str | None:
    return dt_util.as_local(ts).isoformat(timespec="seconds") if ts else None


async def async_replay_line(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    start: datetime,
    end: datetime,
    reference_entity: str | None = None,
    use_reference: bool = True,
    overrides: dict[str, dict[str, Any]] | None = None,
    extra_appliances: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Replay a line over [start, end] and return cycles, flickers and reference checks."""
    from homeassistant.components.recorder import get_instance

    start, end = dt_util.as_utc(start), dt_util.as_utc(end)
    if end <= start:
        raise ValueError("end must be after start")
    if end - start > MAX_SPAN:
        raise ValueError("replay at most 7 days at a time")
    merged = _merged(entry)
    config = build_line_config(entry)
    profiles = _profiles(entry, overrides or {}, extra_appliances or [])
    reference = reference_entity or (find_reference_entity(hass, entry) if use_reference else None)
    load_from = start - WARM_UP

    def job() -> Any:
        parent = _power_series(hass, merged[CONF_PARENT_POWER_ENTITY], load_from, end)
        subs = {
            s: _power_series(hass, s, load_from, end)
            for s in merged.get(CONF_SUBMETER_ENTITIES) or ()
        }
        subs.update(_known_load_series(hass, entry, load_from, end))
        ref = _power_series(hass, reference, start - WARM_UP, end) if reference else None
        return replay_line(config, profiles, parent, subs, start=start, end=end, reference=ref)

    report = await get_instance(hass).async_add_executor_job(job)

    cycles = []
    summary: dict[str, dict[str, Any]] = {}
    for cyc, ref in zip(report.cycles, report.reference, strict=True):
        s = summary.setdefault(
            cyc.appliance_id,
            {"cycles": 0, "energy_kwh": 0.0, "confirmed": 0, "not_confirmed": 0, "flickers": 0},
        )
        s["cycles"] += 1
        s["energy_kwh"] = round(s["energy_kwh"] + cyc.energy_kwh, 4)
        if ref is not None and ref.confirmed is not None:
            s["confirmed" if ref.confirmed else "not_confirmed"] += 1
        cycles.append(
            {
                "appliance_id": cyc.appliance_id,
                "start": _iso(cyc.start_time),
                "end": _iso(cyc.end_time),
                "duration_min": cyc.duration_min,
                "energy_kwh": cyc.energy_kwh,
                "reference_start_step_w": ref.start_step_w if ref else None,
                "reference_end_step_w": ref.end_step_w if ref else None,
                "reference_confirmed": ref.confirmed if ref else None,
            }
        )
    flickers = []
    for run in report.runs:
        if run.became_cycle:
            continue
        summary.setdefault(
            run.appliance_id,
            {"cycles": 0, "energy_kwh": 0.0, "confirmed": 0, "not_confirmed": 0, "flickers": 0},
        )["flickers"] += 1
        flickers.append(
            {
                "appliance_id": run.appliance_id,
                "start": _iso(run.start),
                "end": _iso(run.end),
                "duration_min": run.duration_min,
            }
        )
    return {
        "line": entry.title,
        "start": _iso(start),
        "end": _iso(end),
        "reference_entity": reference,
        "evaluations": report.evaluations,
        "summary": summary,
        "cycles": cycles,
        "running_without_cycle": flickers,
        "still_running": list(report.still_running),
    }
