"""Replay a line's recorded history through the detectors (backtest).

Feeds parent and sub-meter samples to a fresh ``NilmLineEngine`` the way the coordinator
does live: every sample is evaluated, and the 15 s heartbeat fires 15 s after the latest
sample (Home Assistant reschedules the refresh on every state event). Used to try profile
changes on past data before saving them, and to check detections against an independent
reference meter (for example a whole-RCD clamp meter upstream of the line's own meter).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median

from .engine import NilmLineEngine
from .models import ApplianceProfile, CompletedCycle, LineSample, SourceLineConfig, SubmeterReading

Series = Sequence[tuple[datetime, float]]
ReferenceSeries = Sequence[tuple[datetime, float | None]]

# Offsets (s) used to read the reference level before and after an edge. A start spike
# (1-6 s) lands between them, and the median of three ignores one stray reading.
_REF_BEFORE_S = (-45.0, -30.0, -15.0)
_REF_AFTER_S = (20.0, 35.0, 50.0)


@dataclass(frozen=True, slots=True)
class ReplayRun:
    """A period an appliance was shown as running, whether or not it became a cycle."""

    appliance_id: str
    start: datetime
    end: datetime | None
    became_cycle: bool

    @property
    def duration_min(self) -> float | None:
        if self.end is None:
            return None
        return round((self.end - self.start).total_seconds() / 60.0, 2)


@dataclass(frozen=True, slots=True)
class ReferenceCheck:
    """Step seen by the reference meter at a detected cycle's start and end (W, positive)."""

    start_step_w: float | None
    end_step_w: float | None
    expected_w: float

    @property
    def confirmed(self) -> bool | None:
        """Both edges show at least half the cycle's average power; None without data."""
        if self.start_step_w is None or self.end_step_w is None:
            return None
        need = 0.5 * self.expected_w
        return self.start_step_w >= need and self.end_step_w >= need


@dataclass(frozen=True, slots=True)
class ReplayReport:
    """Result of replaying one line over a period."""

    start: datetime
    end: datetime
    evaluations: int
    cycles: tuple[CompletedCycle, ...]
    runs: tuple[ReplayRun, ...]
    reference: tuple[ReferenceCheck | None, ...]
    still_running: tuple[str, ...]


def _value_at(series: ReferenceSeries, times: list[datetime], ts: datetime) -> float | None:
    """Last value at or before ts (Home Assistant states hold until they change)."""
    i = bisect_right(times, ts) - 1
    return series[i][1] if i >= 0 else None


def _level(
    series: ReferenceSeries, times: list[datetime], ts: datetime, offsets: Iterable[float]
) -> float | None:
    vals = [
        v
        for off in offsets
        if (v := _value_at(series, times, ts + timedelta(seconds=off))) is not None
    ]
    return median(vals) if vals else None


def reference_check(cycle: CompletedCycle, reference: ReferenceSeries) -> ReferenceCheck:
    """Measure the reference meter's rise at the start and fall at the end of a cycle."""
    return _reference_check(cycle, reference, [t for t, _ in reference])


def _reference_check(
    cycle: CompletedCycle, reference: ReferenceSeries, times: list[datetime]
) -> ReferenceCheck:
    hours = max(cycle.duration_min / 60.0, 1e-9)
    expected = cycle.energy_kwh * 1000.0 / hours

    def step(ts: datetime, sign: float) -> float | None:
        before = _level(reference, times, ts, _REF_BEFORE_S)
        after = _level(reference, times, ts, _REF_AFTER_S)
        if before is None or after is None:
            return None
        return round(sign * (after - before), 1)

    return ReferenceCheck(
        start_step_w=step(cycle.start_time, 1.0),
        end_step_w=step(cycle.end_time, -1.0),
        expected_w=round(expected, 1),
    )


def _evaluation_times(
    event_times: list[datetime], end: datetime, heartbeat_s: float
) -> Iterator[datetime]:
    """Every sample time, plus a heartbeat 15 s after the latest evaluation."""
    beat = timedelta(seconds=heartbeat_s)
    nxt = 0
    t = event_times[0]
    while t <= end:
        yield t
        while nxt < len(event_times) and event_times[nxt] <= t:
            nxt += 1
        tick = t + beat
        t = min(tick, event_times[nxt]) if nxt < len(event_times) else tick


def replay_line(
    config: SourceLineConfig,
    profiles: Iterable[ApplianceProfile],
    parent: Series,
    submeters: Mapping[str, Series] | None = None,
    *,
    start: datetime,
    end: datetime,
    heartbeat_s: float = 15.0,
    reference: ReferenceSeries | None = None,
    reactive: Series | None = None,
    upstream: Series | None = None,
) -> ReplayReport:
    """Replay recorded samples; history before ``start`` only warms the detectors up."""
    submeters = submeters or {}
    parent = sorted(parent)
    subs = {k: sorted(v) for k, v in submeters.items()}
    if not parent:
        return ReplayReport(start, end, 0, (), (), (), ())
    parent_times = [t for t, _ in parent]
    sub_times = {k: [t for t, _ in v] for k, v in subs.items()}
    q_series = sorted(reactive) if reactive else []
    q_times = [t for t, _ in q_series]
    up_series = sorted(upstream) if upstream else []
    up_times = [t for t, _ in up_series]
    events = sorted({*parent_times, *(t for ts in sub_times.values() for t in ts), *up_times})
    engine = NilmLineEngine(config, profiles)

    cycles: list[CompletedCycle] = []
    runs: list[ReplayRun] = []
    spans: list[tuple[str, datetime, datetime | None]] = []
    open_runs: dict[str, datetime] = {}
    evaluations = 0
    for ts in _evaluation_times(events, end, heartbeat_s):
        parent_w = _value_at(parent, parent_times, ts)
        if parent_w is None:
            continue
        readings = []
        for sub_id, series in subs.items():
            i = bisect_right(sub_times[sub_id], ts) - 1
            if i >= 0:
                readings.append(SubmeterReading(sub_id, series[i][1], series[i][0]))
        q_var = _value_at(q_series, q_times, ts) if q_series else None
        up_idx = bisect_right(up_times, ts) - 1 if up_series else -1
        up_w = up_series[up_idx][1] if up_idx >= 0 else None
        up_ts = up_series[up_idx][0] if up_idx >= 0 else None
        frame = engine.process_sample(
            LineSample(
                ts,
                parent_w,
                tuple(readings),
                reactive_power_var=q_var,
                upstream_power_w=up_w,
                upstream_timestamp=up_ts,
            )
        )
        if ts < start:
            continue
        evaluations += 1
        cycles.extend(frame.completed_cycles)
        for aid, status in frame.appliances.items():
            if status.is_running and aid not in open_runs:
                open_runs[aid] = ts
            elif not status.is_running and aid in open_runs:
                spans.append((aid, open_runs.pop(aid), ts))

    spans.extend((aid, since, None) for aid, since in open_runs.items())
    # A running period became a cycle if a completed cycle of that appliance overlaps it
    # (multiphase cycles close a little after the appliance stops showing as running).
    for aid, run_start, run_end in spans:
        stop = run_end or end
        became = any(
            c.appliance_id == aid and c.start_time <= stop and c.end_time >= run_start
            for c in cycles
        )
        runs.append(ReplayRun(aid, run_start, run_end, became))
    if reference:
        ref_times = [t for t, _ in reference]
        refs = tuple(_reference_check(c, reference, ref_times) for c in cycles)
    else:
        refs = (None,) * len(cycles)
    return ReplayReport(
        start=start,
        end=end,
        evaluations=evaluations,
        cycles=tuple(cycles),
        runs=tuple(sorted(runs, key=lambda r: r.start)),
        reference=refs,
        still_running=tuple(sorted(open_runs)),
    )
