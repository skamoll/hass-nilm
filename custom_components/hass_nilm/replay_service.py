"""Home Assistant bridge for ``hass_nilm.replay_line`` (backtest a line on Recorder history)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from math import isfinite
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from .const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCES,
    CONF_KNOWN_LOADS,
    CONF_KNOWN_LOADS_JSON,
    CONF_PARENT_POWER_ENTITY,
    CONF_SUBMETER_ENTITIES,
    CONF_UPSTREAM_POWER_ENTITY,
    DOMAIN,
)
from .coordinator import (
    build_line_config,
    compute_reactive_var,
    dict_to_appliance_profile,
    infer_apparent_entity,
    state_to_watts,
)
from .engine import ApplianceProfile, ReplayReport, known_load_power, parse_known_loads, replay_line

WARM_UP = timedelta(hours=1)
MAX_SPAN = timedelta(days=7)
CHUNK = timedelta(hours=6)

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
        meter = o.get(CONF_PARENT_POWER_ENTITY)
        if meter and meter != parent and parent in (o.get(CONF_SUBMETER_ENTITIES) or ()):
            return meter
    return None


def _profiles(
    entry: ConfigEntry, overrides: dict[str, dict[str, Any]], extra: list[dict[str, Any]]
) -> list[ApplianceProfile]:
    out = []
    for raw in _merged(entry).get(CONF_APPLIANCES, []):
        data = {**raw, **overrides.get(str(raw.get(CONF_APPLIANCE_ID)), {})}
        out.append(dict_to_appliance_profile(data))
    out.extend(dict_to_appliance_profile(item) for item in extra)
    return out


def _iter_states(
    hass: HomeAssistant, entity: str, start: datetime, end: datetime, *, no_attributes: bool
) -> Iterator[State]:
    from homeassistant.components.recorder import history as recorder_history

    t0 = start
    while t0 < end:
        t1 = min(end, t0 + CHUNK)
        # Recorder excludes both bounds. Include the exact seam in the later query.
        first = t0 == start
        yield from recorder_history.state_changes_during_period(
            hass,
            t0 if first else t0 - timedelta(microseconds=1),
            t1,
            entity,
            no_attributes=no_attributes,
            include_start_time_state=first,
        ).get(entity, [])
        t0 = t1


def _power_series(hass: HomeAssistant, entity: str, start: datetime, end: datetime) -> Series:
    out: Series = []
    for st in _iter_states(hass, entity, start, end, no_attributes=False):
        w = state_to_watts(st)
        if w is not None and isfinite(w):
            out.append((st.last_updated, w))
    return out


def _reference_series(
    hass: HomeAssistant, entity: str, start: datetime, end: datetime
) -> list[tuple[datetime, float | None]]:
    out: list[tuple[datetime, float | None]] = []
    for st in _iter_states(hass, entity, start, end, no_attributes=False):
        watts = state_to_watts(st)
        value = watts if watts is not None and isfinite(watts) else None
        out.append((st.last_updated, value))
    # Do not carry the last reading into offsets beyond the end of the history.
    out.append((end, None))
    return out


def _known_load_series(
    hass: HomeAssistant, merged: dict[str, Any], start: datetime, end: datetime
) -> dict[str, Series]:
    try:
        loads = parse_known_loads(merged.get(CONF_KNOWN_LOADS) or merged.get(CONF_KNOWN_LOADS_JSON))
    except ValueError:
        return {}
    out: dict[str, Series] = {}
    for load in loads:
        series: Series = []
        for st in _iter_states(hass, load.entity_id, start, end, no_attributes=True):
            w = known_load_power(load, st.state)
            if w is not None:
                series.append((st.last_changed, w))
        out[f"known:{load.entity_id}"] = series
    return out


def _iso(ts: datetime | None) -> str | None:
    return dt_util.as_local(ts).isoformat(timespec="seconds") if ts else None


async def async_replay_history[ResultT](
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    start: datetime,
    end: datetime,
    reference: str | None,
    summarize: Callable[[ReplayReport, list[ApplianceProfile]], ResultT],
    check_coverage: bool = False,
    overrides: dict[str, dict[str, Any]] | None = None,
    extra_appliances: list[dict[str, Any]] | None = None,
    upstream_entity: str | None = None,
) -> ResultT:
    """Run the Recorder reads, replay and report processing on its executor."""
    from homeassistant.components.recorder import get_instance

    start, end = dt_util.as_utc(start), dt_util.as_utc(end)
    if end <= start:
        raise ValueError("end must be after start")
    if end - start > MAX_SPAN:
        raise ValueError("replay at most 7 days at a time")
    merged = _merged(entry)
    config = build_line_config(entry)
    profiles = _profiles(entry, overrides or {}, extra_appliances or [])
    load_from = start - WARM_UP

    def job() -> ResultT:
        parent = _power_series(hass, merged[CONF_PARENT_POWER_ENTITY], load_from, end)
        subs = {
            s: _power_series(hass, s, load_from, end)
            for s in merged.get(CONF_SUBMETER_ENTITIES) or ()
        }
        subs.update(_known_load_series(hass, merged, load_from, end))
        read_reference = _reference_series if check_coverage else _power_series
        ref = read_reference(hass, reference, load_from, end) if reference else None
        # Edge anchoring and reactive power come from the line's own upstream meter (as
        # configured live, or passed to try it), never from the reference: anchoring edges
        # to the reference and then checking them against it would confirm itself.
        up_eid = upstream_entity or merged.get(CONF_UPSTREAM_POWER_ENTITY) or None
        up_series = (
            [(t, v) for t, v in _power_series(hass, up_eid, load_from, end) if v is not None]
            if up_eid and up_eid != merged[CONF_PARENT_POWER_ENTITY]
            else None
        )
        q_series: Series | None = None
        for base_eid, p_series in (
            (merged[CONF_PARENT_POWER_ENTITY], parent),
            (up_eid, up_series or []),
        ):
            app_eid = infer_apparent_entity(base_eid)
            if app_eid and hass.states.get(app_eid) is not None and p_series:
                s_series = _power_series(hass, app_eid, load_from, end)
                if s_series:
                    from bisect import bisect_right

                    p_times = [t for t, _ in p_series]
                    q_pts: Series = []
                    for ts_s, s_val in s_series:
                        idx = bisect_right(p_times, ts_s) - 1
                        if idx >= 0:
                            qv = compute_reactive_var(p_series[idx][1], s_val)
                            if qv is not None:
                                q_pts.append((ts_s, qv))
                    if q_pts:
                        q_series = q_pts
                        break
        report = replay_line(
            config,
            profiles,
            parent,
            subs,
            start=start,
            end=end,
            reference=ref,
            reactive=q_series,
            upstream=up_series,
        )
        return summarize(report, profiles)

    return await get_instance(hass).async_add_executor_job(job)


def _replay_details(report: ReplayReport, _profiles: list[ApplianceProfile]) -> dict[str, Any]:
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
        "start": _iso(report.start),
        "end": _iso(report.end),
        "evaluations": report.evaluations,
        "summary": summary,
        "cycles": cycles,
        "running_without_cycle": flickers,
        "still_running": list(report.still_running),
    }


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
    upstream_entity: str | None = None,
) -> dict[str, Any]:
    """Replay a line over [start, end] and return cycles, flickers and reference checks."""
    reference = reference_entity or (find_reference_entity(hass, entry) if use_reference else None)
    details = await async_replay_history(
        hass,
        entry,
        start=start,
        end=end,
        reference=reference,
        summarize=_replay_details,
        overrides=overrides,
        extra_appliances=extra_appliances,
        upstream_entity=upstream_entity,
    )
    return {"line": entry.title, "reference_entity": reference, **details}
