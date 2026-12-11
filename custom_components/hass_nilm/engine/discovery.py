"""Unsupervised appliance discovery from a single power series (Hart-style NILM).

Pure Python, no Home Assistant imports. Pipeline:

1. Clean: drop gaps, median-filter single-sample glitches (compressor inrush).
2. Edges: merge consecutive same-sign changes that happen within a short ramp
   window into one step; keep steps of at least ``min_edge_w``.
3. Pairing: match every falling edge with the open rising edge of the most
   similar magnitude (tolerance relative to the step), producing ON/OFF events.
4. Clustering: group events by power and duration on a log scale.
5. Describe: robust statistics (median and percentiles), events per day,
   periodicity (median gap between starts and its dispersion), hour-of-day
   profile and a non-binding hint of what kind of appliance it resembles.

The output are *candidates*: patterns the line repeats. Naming them is the
user's job; deriving detector parameters from them is not.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median

RECENT_RUNS = 20


@dataclass(frozen=True, slots=True)
class DiscoveryConfig:
    """Tuning knobs for pattern discovery. Defaults fit Tongou/Shelly-class meters."""

    min_edge_w: float = 30.0
    noise_k: float = 4.0
    noise_min_samples: int = 50
    noise_cap_w: float = 50.0
    ramp_window_s: float = 20.0
    # Settle window = max(settle_min_s, settle_factor x median report interval).
    # Fixed 60 s by default: on 30 real days a shorter window (37 s) lost the
    # kettle, and scaling it up for sparse meters (x3.1) swallowed short loads.
    # settle_factor is kept as an opt-in for meters that report every minute.
    settle_min_s: float = 60.0
    settle_factor: float = 0.0
    settle_max_s: float = 600.0
    settle_max_samples: int = 9
    merge_window_max_s: float = 60.0
    # Pair validation recovers fused fridge cycles on fast meters (+2/day) but on
    # 30 real days it halved the defrost heater on a slower meter: opt-in.
    validate_pairs: bool = False
    min_hold_fraction: float = 0.6
    bound_windows: bool = False
    validate_only_ambiguous: bool = True
    prefer_recent: bool = True
    median_window: int = 3
    offline_gap_s: float = 6 * 3600.0
    pair_tolerance_rel: float = 0.25
    pair_tolerance_abs_w: float = 20.0
    max_event_duration_s: float = 6 * 3600.0
    min_event_duration_s: float = 20.0
    power_bin_log10: float = 0.05
    power_radius_bins: int = 1
    duration_bin_log10: float = 0.15
    duration_radius_bins: int = 2
    min_events: int = 6
    min_days_seen: int = 2


@dataclass(frozen=True, slots=True)
class Edge:
    """A step change in the (filtered) power level."""

    timestamp: datetime
    delta_w: float
    level_before_w: float
    level_after_w: float


@dataclass(frozen=True, slots=True)
class PairedEvent:
    """An ON edge matched with its OFF edge: one run of one load."""

    start: datetime
    end: datetime
    power_w: float

    @property
    def duration_s(self) -> float:
        return (self.end - self.start).total_seconds()

    @property
    def energy_kwh(self) -> float:
        return self.power_w * self.duration_s / 3_600_000.0


@dataclass(frozen=True, slots=True)
class PatternCandidate:
    """A recurring load pattern found on a line, waiting for a human name."""

    candidate_id: str
    events: int
    days_seen: int
    events_per_day: float
    power_w: float
    power_p10_w: float
    power_p90_w: float
    duration_min: float
    duration_p10_min: float
    duration_p90_min: float
    energy_kwh_per_event: float
    energy_kwh_per_day: float
    period_min: float | None
    period_cv: float | None
    hours_profile: tuple[int, ...]
    hint: str
    first_seen: datetime
    last_seen: datetime
    examples: tuple[tuple[datetime, float, float], ...] = field(default_factory=tuple)
    weekday_profile: tuple[int, ...] = (0,) * 7
    # (start, end) of the most recent runs, for clue lookups (not persisted)
    recent_runs: tuple[tuple[datetime, datetime], ...] = field(default_factory=tuple)

    @property
    def is_periodic(self) -> bool:
        return self.period_cv is not None and self.period_cv < 0.6


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def clean_series(
    samples: Iterable[tuple[datetime, float]], cfg: DiscoveryConfig
) -> list[list[tuple[datetime, float]]]:
    """Split into gap-free runs and median-filter each run."""
    runs: list[list[tuple[datetime, float]]] = []
    cur: list[tuple[datetime, float]] = []
    prev_ts: datetime | None = None
    for ts, w in samples:
        if w is None or math.isnan(w):
            continue
        # Event-driven meters stay silent while the level holds, so short silences
        # are not gaps. Only a silence longer than offline_gap_s cuts the run.
        if prev_ts is not None and (ts - prev_ts).total_seconds() > cfg.offline_gap_s:
            if cur:
                runs.append(cur)
            cur = []
        cur.append((ts, max(0.0, float(w))))
        prev_ts = ts
    if cur:
        runs.append(cur)

    half = max(1, cfg.median_window) // 2
    if half == 0:
        return runs
    out = []
    for run in runs:
        vals = [w for _, w in run]
        filt = []
        for i in range(len(run)):
            window = vals[max(0, i - half) : i + half + 1]
            filt.append((run[i][0], float(median(window))))
        out.append(filt)
    return out


def _steady_level(
    run: Sequence[tuple[datetime, float]],
    idx: int,
    window_s: float,
    forward: bool,
    max_samples: int = 9,
    stop: int | None = None,
) -> float:
    """Median level over ``window_s`` before (or after) ``run[idx]``, including it,
    never crossing index ``stop`` (the neighbouring significant step)."""
    t0 = run[idx][0]
    vals = [run[idx][1]]
    step = 1 if forward else -1
    k = idx + step
    while (
        0 <= k < len(run)
        and (stop is None or (k < stop if forward else k > stop))
        and len(vals) < max_samples
        and abs((run[k][0] - t0).total_seconds()) <= window_s
    ):
        vals.append(run[k][1])
        k += step
    return float(median(vals))


def line_profile(
    run: Sequence[tuple[datetime, float]], cfg: DiscoveryConfig
) -> tuple[float, float]:
    """Return (settle_window_s, edge_threshold_w) adapted to this meter and line.

    The settle window scales with the meter's typical reporting interval (a 5 s
    breaker and a report-on-change plug need different windows); the threshold
    rises with the line's own noise (robust MAD of sample-to-sample changes).
    """
    if len(run) < 3:
        return cfg.settle_min_s, cfg.min_edge_w
    gaps = [
        (run[i][0] - run[i - 1][0]).total_seconds()
        for i in range(1, len(run))
        if run[i][0] > run[i - 1][0]
    ]
    med_gap = median(gaps) if gaps else cfg.settle_min_s
    win = min(cfg.settle_max_s, max(cfg.settle_min_s, cfg.settle_factor * med_gap))
    if len(run) < cfg.noise_min_samples:
        return win, cfg.min_edge_w
    diffs = [abs(run[i][1] - run[i - 1][1]) for i in range(1, len(run))]
    noise = 1.4826 * median(diffs)
    return win, min(cfg.noise_cap_w, max(cfg.min_edge_w, cfg.noise_k * noise))


def detect_edges(run: Sequence[tuple[datetime, float]], cfg: DiscoveryConfig) -> list[Edge]:
    """Steady-state edge detection.

    A ramp of same-sign changes (within ``ramp_window_s``) is one candidate step.
    Its size is measured between the *steady* levels around it (median over
    ``settle_window_s`` on each side), not between two raw samples, so a load
    wobbling on top of the line cannot split a drop into partial steps. Same-sign
    steps that land within the settle window of each other are merged.
    """
    edges: list[Edge] = []
    if len(run) < 2:
        return edges
    raw: list[tuple[int, int]] = []
    i, n = 1, len(run)
    while i < n:
        d = run[i][1] - run[i - 1][1]
        if d == 0:
            i += 1
            continue
        sign = 1 if d > 0 else -1
        start_idx, j = i - 1, i
        while (
            j + 1 < n
            and (run[j + 1][1] - run[j][1]) * sign > 0
            and (run[j + 1][0] - run[start_idx][0]).total_seconds() <= cfg.ramp_window_s
        ):
            j += 1
        raw.append((start_idx, j))
        i = j + 1

    win, threshold = line_profile(run, cfg)
    merge_win = max(cfg.ramp_window_s, min(win, cfg.merge_window_max_s))
    # Steady windows stop at the neighbouring *significant* raw step, so a short
    # load (a 3-min kettle on a slow meter) is not averaged with its own OFF.
    big = [k for k, (a, b) in enumerate(raw) if abs(run[b][1] - run[a][1]) >= 0.5 * threshold]
    big_set = set(big)
    prev_big: dict[int, int | None] = {}
    next_big: dict[int, int | None] = {}
    last = None
    for k in range(len(raw)):
        prev_big[k] = last
        if k in big_set:
            last = k
    last = None
    for k in range(len(raw) - 1, -1, -1):
        next_big[k] = last
        if k in big_set:
            last = k
    for k, (start_idx, end_idx) in enumerate(raw):
        pb, nb = (prev_big[k], next_big[k]) if cfg.bound_windows else (None, None)
        before = _steady_level(
            run,
            start_idx,
            win,
            False,
            cfg.settle_max_samples,
            stop=raw[pb][1] if pb is not None else None,
        )
        after = _steady_level(
            run,
            end_idx,
            win,
            True,
            cfg.settle_max_samples,
            stop=raw[nb][0] if nb is not None else None,
        )
        delta = after - before
        if abs(delta) < threshold:
            continue
        ts = run[end_idx][0]
        if (
            edges
            and (edges[-1].delta_w > 0) == (delta > 0)
            and (ts - edges[-1].timestamp).total_seconds() <= merge_win
        ):
            prev = edges.pop()
            edges.append(Edge(ts, after - prev.level_before_w, prev.level_before_w, after))
            continue
        if (
            edges
            and (edges[-1].delta_w > 0) != (delta > 0)
            and (ts - edges[-1].timestamp).total_seconds() <= merge_win
            and abs(edges[-1].delta_w + delta) < threshold
        ):
            # up-and-back-down within the settle window: a transient, not a load
            edges.pop()
            continue
        edges.append(Edge(ts, delta, before, after))
    return edges


def pair_edges(
    edges: Sequence[Edge],
    cfg: DiscoveryConfig,
    run: Sequence[tuple[datetime, float]] | None = None,
) -> list[PairedEvent]:
    """Match falling edges to open rising edges of similar magnitude.

    With ``run`` available, a pair is only accepted if the line actually held
    the load in between: the 10th percentile of power during the event must stay
    above ``level_before + min_hold_fraction x power``. This rejects phantom
    pairs such as an ON matched with the OFF of a *later* cycle after the real
    OFF was missed. Among similar-sized candidates the most recent ON is tried
    first.
    """
    times = [t for t, _ in run] if run else []
    open_on: list[Edge] = []
    events: list[PairedEvent] = []

    def holds(on: Edge, off: Edge, power: float) -> bool:
        if not run:
            return True
        lo, hi = bisect_right(times, on.timestamp), bisect_left(times, off.timestamp)
        inside = sorted(run[k][1] for k in range(lo, hi))
        if not inside:
            return True
        # Another load may stop while this one runs (a compressor halting when the
        # defrost heater starts): compare against the lower of the two baselines.
        base = min(on.level_before_w, off.level_after_w)
        return _percentile(inside, 0.1) >= base + cfg.min_hold_fraction * power

    for e in edges:
        if e.delta_w > 0:
            open_on.append(e)
            continue
        drop = -e.delta_w
        cands = []
        for idx, on in enumerate(open_on):
            if (e.timestamp - on.timestamp).total_seconds() > cfg.max_event_duration_s:
                continue
            tol = max(cfg.pair_tolerance_abs_w, cfg.pair_tolerance_rel * on.delta_w)
            err = abs(on.delta_w - drop)
            if err <= tol:
                if cfg.prefer_recent:
                    cands.append((round(err / max(5.0, tol / 3.0)), -on.timestamp.timestamp(), idx))
                else:
                    cands.append((err, 0.0, idx))
        # Validation only arbitrates *competing* ONs (where cycles get fused); a lone
        # candidate is trusted, since thermostatic loads dip inside a genuine run.
        validate = cfg.validate_pairs and (len(cands) > 1 or not cfg.validate_only_ambiguous)
        for _, _, idx in sorted(cands):
            on = open_on[idx]
            power = (on.delta_w + drop) / 2.0
            if not validate or holds(on, e, power):
                open_on.pop(idx)
                if (e.timestamp - on.timestamp).total_seconds() >= cfg.min_event_duration_s:
                    events.append(PairedEvent(on.timestamp, e.timestamp, power))
                break
        open_on = [
            o
            for o in open_on
            if (e.timestamp - o.timestamp).total_seconds() <= cfg.max_event_duration_s
        ]
    return events


def _density_clusters(
    values: list[tuple[float, int]], bin_log10: float, radius_bins: int, min_count: int
) -> list[list[int]]:
    """Mode-seeking clustering on a log10 histogram.

    Each local maximum of the smoothed histogram with enough mass becomes a
    cluster; values within ``radius_bins`` of a peak join it and the rest is
    treated as noise (overlapping loads, mis-paired edges). Unlike gap-based
    clustering this does not chain a continuum of powers into one group.
    """
    if not values:
        return []
    bins: dict[int, list[int]] = {}
    for v, idx in values:
        b = round(math.log10(max(v, 1e-6)) / bin_log10)
        bins.setdefault(b, []).append(idx)
    lo, hi = min(bins), max(bins)
    raw = {b: len(bins.get(b, ())) for b in range(lo - 1, hi + 2)}
    smooth = {b: raw.get(b - 1, 0) + 2 * raw[b] + raw.get(b + 1, 0) for b in range(lo, hi + 1)}
    peaks = []
    for b in range(lo, hi + 1):
        if smooth[b] == 0:
            continue
        if smooth[b] >= smooth.get(b - 1, 0) and smooth[b] > smooth.get(b + 1, 0):
            mass = sum(raw.get(b + k, 0) for k in range(-radius_bins, radius_bins + 1))
            if mass >= min_count:
                peaks.append(b)
    # keep the stronger of peaks that are too close to be different loads
    peaks.sort(key=lambda b: smooth[b], reverse=True)
    kept: list[int] = []
    for b in peaks:
        if all(abs(b - k) > radius_bins for k in kept):
            kept.append(b)
    clusters: dict[int, list[int]] = {k: [] for k in kept}
    for b, idxs in bins.items():
        near = [k for k in kept if abs(b - k) <= radius_bins]
        if near:
            best = min(near, key=lambda k: (abs(b - k), -smooth[k]))
            clusters[best].extend(idxs)
    return [c for c in clusters.values() if c]


def _hint(power_w: float, dur_min: float, per_day: float, period_cv: float | None) -> str:
    periodic = period_cv is not None and period_cv < 0.6
    if 40 <= power_w <= 200 and 4 <= dur_min <= 240 and per_day >= 6 and periodic:
        return "frío: compresor de nevera o congelador"
    if 150 <= power_w <= 450 and 8 <= dur_min <= 45 and 1 <= per_day <= 5:
        return "frío: resistencia de desescarche (No Frost)"
    if power_w >= 1500 and dur_min <= 6:
        return "calor rápido: hervidor, microondas o tostadora"
    if power_w >= 1500 and dur_min > 6:
        return "calor sostenido: horno, placa, termo o calefactor"
    if 600 <= power_w < 1500 and dur_min <= 10:
        return "pequeño electrodoméstico: microondas, cafetera o secador"
    if power_w < 40 and dur_min >= 30:
        return "carga pequeña y larga: iluminación, cargador o electrónica"
    return "sin pista clara"


def describe_cluster(
    candidate_id: str, events: Sequence[PairedEvent], cfg: DiscoveryConfig
) -> PatternCandidate | None:
    if len(events) < cfg.min_events:
        return None
    events = sorted(events, key=lambda e: e.start)
    days = {e.start.date() for e in events}
    if len(days) < cfg.min_days_seen:
        return None
    powers = sorted(e.power_w for e in events)
    durs = sorted(e.duration_s / 60.0 for e in events)
    span_days = max(1.0, (events[-1].end - events[0].start).total_seconds() / 86400.0)
    gaps = [
        (b.start - a.start).total_seconds() / 60.0 for a, b in zip(events, events[1:], strict=False)
    ]
    period = period_cv = None
    if len(gaps) >= 3:
        g = sorted(gaps)
        period = median(g)
        mad = median(abs(x - period) for x in g)
        period_cv = (1.4826 * mad / period) if period > 0 else None
    hours = [0] * 24
    weekdays = [0] * 7
    for e in events:
        hours[e.start.hour] += 1
        weekdays[e.start.weekday()] += 1
    energy = [e.energy_kwh for e in events]
    per_day = len(events) / span_days
    p_med = median(powers)
    d_med = median(durs)
    ex = tuple((e.start, round(e.power_w, 1), round(e.duration_s / 60.0, 1)) for e in events[-3:])
    return PatternCandidate(
        candidate_id=candidate_id,
        events=len(events),
        days_seen=len(days),
        events_per_day=round(per_day, 2),
        power_w=round(p_med, 1),
        power_p10_w=round(_percentile(powers, 0.1), 1),
        power_p90_w=round(_percentile(powers, 0.9), 1),
        duration_min=round(d_med, 1),
        duration_p10_min=round(_percentile(durs, 0.1), 1),
        duration_p90_min=round(_percentile(durs, 0.9), 1),
        energy_kwh_per_event=round(median(energy), 4),
        energy_kwh_per_day=round(median(energy) * per_day, 3),
        period_min=round(period, 1) if period is not None else None,
        period_cv=round(period_cv, 2) if period_cv is not None else None,
        hours_profile=tuple(hours),
        hint=_hint(p_med, d_med, per_day, period_cv),
        first_seen=events[0].start,
        last_seen=events[-1].start,
        examples=ex,
        weekday_profile=tuple(weekdays),
        recent_runs=tuple((e.start, e.end) for e in events[-RECENT_RUNS:]),
    )


def discover_patterns(
    samples: Iterable[tuple[datetime, float]],
    cfg: DiscoveryConfig | None = None,
) -> list[PatternCandidate]:
    """Full pipeline: samples -> recurring pattern candidates, biggest energy first."""
    cfg = cfg or DiscoveryConfig()
    events: list[PairedEvent] = []
    for run in clean_series(samples, cfg):
        events.extend(pair_edges(detect_edges(run, cfg), cfg, run))

    candidates: list[PatternCandidate] = []
    power_groups = _density_clusters(
        [(e.power_w, i) for i, e in enumerate(events)],
        cfg.power_bin_log10,
        cfg.power_radius_bins,
        cfg.min_events,
    )
    for pg in power_groups:
        dur_groups = _density_clusters(
            [(events[i].duration_s, i) for i in pg],
            cfg.duration_bin_log10,
            cfg.duration_radius_bins,
            cfg.min_events,
        )
        for dg in dur_groups:
            group = [events[i] for i in dg]
            p_med = round(median(e.power_w for e in group))
            d_med = round(median(e.duration_s for e in group) / 60)
            cand = describe_cluster(f"p{p_med}w_d{d_med}m", group, cfg)
            if cand is not None:
                candidates.append(cand)
    candidates.sort(key=lambda c: c.energy_kwh_per_day, reverse=True)
    return candidates


def to_dict(c: PatternCandidate) -> dict:
    """JSON-friendly view of a candidate (for storage, diagnostics and notifications)."""
    return {
        "candidate_id": c.candidate_id,
        "events": c.events,
        "days_seen": c.days_seen,
        "events_per_day": c.events_per_day,
        "power_w": c.power_w,
        "power_range_w": [c.power_p10_w, c.power_p90_w],
        "duration_min": c.duration_min,
        "duration_range_min": [c.duration_p10_min, c.duration_p90_min],
        "energy_kwh_per_event": c.energy_kwh_per_event,
        "energy_kwh_per_day": c.energy_kwh_per_day,
        "period_min": c.period_min,
        "period_cv": c.period_cv,
        "periodic": c.is_periodic,
        "hours_profile": list(c.hours_profile),
        "weekday_profile": list(c.weekday_profile),
        "hint": c.hint,
        "first_seen": c.first_seen.isoformat(),
        "last_seen": c.last_seen.isoformat(),
        "examples": [
            {"start": s.isoformat(), "power_w": p, "duration_min": d} for s, p, d in c.examples
        ],
    }


def same_pattern(a: dict, b: dict, power_rel: float = 0.2, duration_factor: float = 2.0) -> bool:
    """Whether two stored candidate dicts describe the same physical load.

    Used to recognise a pattern across daily runs so the user is asked once.
    """
    pa, pb = float(a["power_w"]), float(b["power_w"])
    da, db = max(float(a["duration_min"]), 0.1), max(float(b["duration_min"]), 0.1)
    return abs(pa - pb) <= power_rel * max(pa, pb) and max(da, db) / min(da, db) <= duration_factor


def covered_by_profile(cand: dict, profiles: Iterable[dict], margin: float = 0.1) -> str | None:
    """Return the appliance_id of an existing detector that already explains the
    candidate (median power inside its band), so we never ask about it."""
    p = float(cand["power_w"])
    for prof in profiles:
        lo, hi = float(prof.get("min_power_w", 0)), float(prof.get("max_power_w", 0))
        # 10 % margin: a learned median just outside a hand-made band is the same load
        if lo * (1 - margin) <= p <= hi * (1 + margin):
            return str(prof.get("appliance_id") or prof.get("name"))
    return None


def profile_from_candidate(cand: dict, name: str) -> dict:
    """Derive a step-detector profile (options dict) from a discovered pattern.

    Bands come from the observed spread (p10-p90) with a margin, never from
    guesses: the user only supplies the name.
    """
    p = float(cand["power_w"])
    p10, p90 = (float(x) for x in cand.get("power_range_w") or (p, p))
    d10, d90 = (float(x) for x in cand.get("duration_range_min") or (cand["duration_min"],) * 2)
    energy = float(cand.get("energy_kwh_per_event") or 0.0)
    min_power = max(10.0, round(min(p10, p) * 0.85, 1))
    max_power = round(max(p90, p) * 1.15, 1)
    return {
        "name": name.strip(),
        "archetype": "step",
        "min_power_w": min_power,
        "max_power_w": max(max_power, min_power + 10.0),
        "edge_tolerance_w": round(max(15.0, 0.15 * p), 1),
        "min_on_s": float(min(300.0, max(30.0, d10 * 60.0 * 0.5))),
        "max_on_s": float(min(14400.0, max(600.0, d90 * 60.0 * 3.0))),
        "idle_threshold_w": 15.0,
        "end_idle_hold_s": 180.0,
        "max_pause_s": 900.0,
        "high_block_threshold_w": 1000.0,
        "high_block_min_s": 60.0,
        "min_cycle_energy_kwh": round(max(0.0005, energy * 0.3), 4),
        "min_high_blocks": 0,
        "priority": 100,
        "dedicated_meter": False,
        "phases_json": "",
        "programs_json": "",
        "learned_from": cand.get("candidate_id"),
    }


def merge_candidate_into_profile(profile: dict, candidate: dict) -> dict | None:
    """Extend a step profile only when both power bands overlap."""
    if profile.get("archetype", "step") != "step" or profile.get("dedicated_meter"):
        return None
    learned = profile_from_candidate(candidate, profile["name"])
    low, high = float(profile["min_power_w"]), float(profile["max_power_w"])
    if learned["max_power_w"] < low or learned["min_power_w"] > high:
        return None
    max_duration = float(profile.get("max_duration_s", 0))
    duration_range = candidate.get("duration_range_min") or (candidate["duration_min"],) * 2
    if max_duration and duration_range[-1] * 60 >= max_duration:
        return None
    return {
        **profile,
        "min_power_w": min(low, learned["min_power_w"]),
        "max_power_w": max(high, learned["max_power_w"]),
        "min_on_s": min(float(profile.get("min_on_s", 15)), learned["min_on_s"]),
        "max_on_s": max(float(profile.get("max_on_s", 14400)), learned["max_on_s"]),
        "min_cycle_energy_kwh": min(
            float(profile.get("min_cycle_energy_kwh", 0.02)),
            learned["min_cycle_energy_kwh"],
        ),
    }


def coincidences(
    per_event: Sequence[set[str]],
    per_random: Sequence[set[str]],
    *,
    min_rate: float = 0.3,
    min_lift: float = 3.0,
    top: int = 3,
) -> list[tuple[str, float, float]]:
    """Entities that change around a pattern's runs far more often than at random.

    ``per_event``: for each run, the entity_ids that changed state near it.
    ``per_random``: the same for random instants (the base rate).
    Returns (entity_id, hit_rate, lift) sorted by hit rate; lift = rate / base.
    """
    if not per_event:
        return []
    n, m = len(per_event), max(1, len(per_random))
    counts: dict[str, int] = {}
    for changed in per_event:
        for ent in changed:
            counts[ent] = counts.get(ent, 0) + 1
    out = []
    for ent, k in counts.items():
        rate = k / n
        base = sum(1 for changed in per_random if ent in changed) / m
        lift = rate / max(base, 0.5 / m)
        if rate >= min_rate and lift >= min_lift:
            out.append((ent, round(rate, 2), round(lift, 1)))
    out.sort(key=lambda x: (-x[1], -x[2]))
    return out[:top]


def flow_share(
    runs: Sequence[tuple[datetime, datetime]],
    flow: Sequence[tuple[datetime, float]],
    *,
    min_flow: float = 0.3,
    max_window_s: float = 900.0,
) -> float | None:
    """Share of runs during which a flow meter (e.g. house water, L/min) showed
    flow. Washing machines and dishwashers take water; ovens and kettles don't."""
    if not runs or not flow:
        return None
    times = [t for t, _ in flow]
    hits = 0
    for start, end in runs:
        stop = min(end.timestamp(), start.timestamp() + max_window_s)
        i = max(0, bisect_right(times, start) - 1)  # level in force at start
        wet = False
        while i < len(flow) and flow[i][0].timestamp() <= stop:
            if flow[i][1] >= min_flow:
                wet = True
                break
            i += 1
        hits += wet
    return round(hits / len(runs), 2)


def residual_series(
    parent: Sequence[tuple[datetime, float]],
    submeters: Sequence[Sequence[tuple[datetime, float]]],
) -> list[tuple[datetime, float]]:
    """Rebuild the historical residual (parent minus metered children).

    Meters report on change at their own pace, so every report of any of them is a
    point in time where the residual may change: each meter holds its last value
    until it reports again. Lets discovery learn from what is *not* already metered
    (e.g. a server or a washing machine on their own plugs)."""
    if not submeters:
        return list(parent)
    events: list[tuple[datetime, int, float]] = [(t, -1, w) for t, w in parent]
    for idx, series in enumerate(submeters):
        events.extend((t, idx, w) for t, w in series)
    events.sort(key=lambda e: e[0])
    level_parent: float | None = None
    levels = [0.0] * len(submeters)
    out: list[tuple[datetime, float]] = []
    i = 0
    while i < len(events):
        t = events[i][0]
        while i < len(events) and events[i][0] == t:  # same instant: apply all first
            _, idx, w = events[i]
            if idx < 0:
                level_parent = w
            else:
                levels[idx] = w
            i += 1
        if level_parent is not None:
            out.append((t, max(0.0, level_parent - sum(levels))))
    return out


__all__ = [
    "DiscoveryConfig",
    "Edge",
    "PairedEvent",
    "PatternCandidate",
    "clean_series",
    "coincidences",
    "covered_by_profile",
    "detect_edges",
    "flow_share",
    "line_profile",
    "merge_candidate_into_profile",
    "discover_patterns",
    "pair_edges",
    "profile_from_candidate",
    "residual_series",
    "same_pattern",
    "to_dict",
]
