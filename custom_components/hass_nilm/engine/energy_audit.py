"""Energy audit for a SourceLine: silent sub-meters and the daily energy balance.

Two problems seen with real Zigbee sub-meters (Tongou TS011F) under a fast parent meter
(Shelly EM Gen3), on 2026-12-01:

* A child can stop reporting power for many minutes while its energy counter keeps
  advancing (a 2.3 kW hob read as 6 W for 13 minutes). ``SilentSubmeterDetector`` compares
  the average power implied by the energy counter with the power the child reports over
  a window and, when they disagree, supplies the energy-derived power instead.
* Sub-meters can read a few percent high or low against the parent. A residual clamped
  at 0 W hides that, so ``DailyEnergyBalance`` keeps a signed balance in kWh per day.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta


@dataclass(frozen=True, slots=True)
class SilenceVerdict:
    """Result for one sub-meter after a new reading."""

    silent: bool
    reported_w: float
    energy_w: float | None


class SilentSubmeterDetector:
    """Flag a sub-meter whose reported power disagrees with its own energy counter.

    Energy counters on these meters have 0.01 kWh resolution, so the window must be long
    enough for that step to be small in watts: 0.01 kWh over 600 s is 60 W.
    """

    def __init__(
        self,
        *,
        window_s: float = 600.0,
        min_diff_w: float = 150.0,
        min_diff_ratio: float = 0.3,
    ) -> None:
        self._window = timedelta(seconds=window_s)
        self._min_diff_w = min_diff_w
        self._min_diff_ratio = min_diff_ratio
        # (timestamp, reported_w, energy_kwh)
        self._samples: deque[tuple[datetime, float, float]] = deque()

    def update(self, ts: datetime, reported_w: float, energy_kwh: float | None) -> SilenceVerdict:
        """Add a reading (power as the child reports it now, plus its energy counter)."""
        if energy_kwh is None:
            return SilenceVerdict(False, reported_w, None)
        if self._samples and energy_kwh < self._samples[-1][2]:
            # Counter reset (power cut on a Tongou): start over.
            self._samples.clear()
        self._samples.append((ts, reported_w, energy_kwh))
        while len(self._samples) > 2 and ts - self._samples[1][0] >= self._window:
            self._samples.popleft()

        first_ts, _, first_kwh = self._samples[0]
        span_s = (ts - first_ts).total_seconds()
        if span_s < self._window.total_seconds():
            return SilenceVerdict(False, reported_w, None)

        energy_w = (energy_kwh - first_kwh) * 3_600_000.0 / span_s
        reported_avg_w = self._time_weighted_reported(ts)
        diff = abs(energy_w - reported_avg_w)
        silent = diff >= self._min_diff_w and diff >= self._min_diff_ratio * max(
            energy_w, reported_avg_w
        )
        return SilenceVerdict(silent, reported_w, round(energy_w, 1))

    def _time_weighted_reported(self, now: datetime) -> float:
        total_s = 0.0
        acc = 0.0
        items = list(self._samples)
        for (t0, w0, _), (t1, _, _) in zip(items, items[1:], strict=False):
            dt = (t1 - t0).total_seconds()
            acc += w0 * dt
            total_s += dt
        return acc / total_s if total_s > 0 else items[-1][1]


@dataclass(frozen=True, slots=True)
class BalanceSnapshot:
    """Daily energy balance of a line."""

    day: date
    parent_kwh: float
    submeters_kwh: float

    @property
    def imbalance_kwh(self) -> float:
        """Parent minus sub-meters: positive means energy no child explains."""
        return round(self.parent_kwh - self.submeters_kwh, 4)

    @property
    def closure_pct(self) -> float | None:
        """Sub-meters as a percentage of the parent; None until there is energy to compare."""
        if self.parent_kwh < 0.01:
            return None
        return round(100.0 * self.submeters_kwh / self.parent_kwh, 1)


class DailyEnergyBalance:
    """Integrate parent and sub-meter power per day (left-hold, gaps skipped)."""

    def __init__(self, *, max_gap_s: float = 900.0) -> None:
        self._max_gap_s = max_gap_s
        self._day: date | None = None
        self._last: tuple[datetime, float, float] | None = None
        self._parent_kwh = 0.0
        self._subs_kwh = 0.0

    def update(
        self, ts: datetime, day: date, parent_w: float, submeters_w: float
    ) -> BalanceSnapshot:
        """Add a sample; ``day`` is the local calendar day the caller wants to report on."""
        if day != self._day:
            self._day = day
            self._parent_kwh = 0.0
            self._subs_kwh = 0.0
            self._last = None
        if self._last is not None:
            t0, p0, s0 = self._last
            dt = (ts - t0).total_seconds()
            if 0 < dt <= self._max_gap_s:
                self._parent_kwh += max(0.0, p0) * dt / 3_600_000.0
                self._subs_kwh += max(0.0, s0) * dt / 3_600_000.0
        self._last = (ts, parent_w, submeters_w)
        return BalanceSnapshot(day, round(self._parent_kwh, 4), round(self._subs_kwh, 4))
