"""Hierarchical residual power computation with parent-child skew protection."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .filters import MedianFilter
from .models import LineSample, SourceLineConfig


@dataclass(frozen=True, slots=True)
class ResidualResult:
    """Computed residual metrics for one LineSample."""

    parent_power_w: float
    submeters_power_w: float
    raw_residual_w: float
    filtered_residual_w: float
    skew_guard_active: bool
    submeter_scale: float = 1.0


# Calibration window: ~1 day time constant, needs 500 Wh of sub-meter energy first.
_CAL_TAU_S = 86_400.0
_CAL_MIN_WH = 500.0
_CAL_MAX_GAP_S = 900.0


class ResidualTracker:
    """Subtract known child sub-meters from a parent meter while guarding against polling skew."""

    def __init__(self, config: SourceLineConfig) -> None:
        self._config = config
        self._filter = MedianFilter(config.median_window)
        # (timestamp, parent_w, submeters_sum_w) within skew_hold_s plus one older baseline
        self._history: deque[tuple[datetime, float, float]] = deque(maxlen=256)
        self._prev_parent_w: float | None = None
        self._prev_submeters_sum_w: float = 0.0
        self._stable_residual_w: float = 0.0
        self._skew_until: datetime | None = None
        self._skew_anchor_parent_w: float = 0.0
        self._skew_anchor_sub_w: float = 0.0
        self._submeter_scale: float = 1.0
        # Energy-weighted calibration: parent and sub-meter energy with exponential
        # forgetting. Instant comparisons mostly measure reporting lag between meters,
        # not a gain error; over hours the lag cancels out and only the gain remains.
        self._cal_ts: datetime | None = None
        self._cal_parent_w: float = 0.0
        self._cal_sub_w: float = 0.0
        self._cal_parent_wh: float = 0.0
        self._cal_sub_wh: float = 0.0

    def update(self, sample: LineSample) -> ResidualResult:
        """Process a LineSample and return raw + skew-safe filtered residual power."""
        parent_w = max(0.0, float(sample.parent_power_w))
        sub_sum_w = sum(max(0.0, float(s.power_w)) for s in sample.submeters)

        if self._prev_parent_w is not None and self._config.skew_hold_s > 0:
            parent_delta = parent_w - self._prev_parent_w
            sub_delta = sub_sum_w - self._prev_submeters_sum_w
            children_jumped = abs(sub_delta) >= self._config.skew_delta_threshold_w
            # Only arm skew hold if parent did NOT move in lockstep with the child transition
            # and the child is not simply catching up with an earlier parent move.
            if (
                children_jumped
                and abs(parent_delta - sub_delta) >= self._config.skew_delta_threshold_w
                and not self._is_child_catch_up(parent_w, sub_sum_w)
            ):
                self._skew_until = sample.timestamp + timedelta(seconds=self._config.skew_hold_s)
                self._skew_anchor_parent_w = self._prev_parent_w
                self._skew_anchor_sub_w = self._prev_submeters_sum_w

        skew_active = False
        if self._skew_until is not None:
            if sample.timestamp < self._skew_until:
                total_parent_move = parent_w - self._skew_anchor_parent_w
                total_sub_move = sub_sum_w - self._skew_anchor_sub_w
                if abs(total_parent_move - total_sub_move) < self._config.skew_delta_threshold_w:
                    # Parent caught up with child transition early; release skew hold immediately.
                    self._skew_until = None
                else:
                    skew_active = True
            else:
                self._skew_until = None

        if self._config.auto_calibrate_submeters:
            self._update_scale(sample.timestamp, parent_w, sub_sum_w)

        scaled_sub_w = (
            sub_sum_w * self._submeter_scale if self._config.auto_calibrate_submeters else sub_sum_w
        )
        raw_residual_w = max(0.0, parent_w - scaled_sub_w - self._config.baseline_floor_w)
        effective_residual_w = self._stable_residual_w if skew_active else raw_residual_w
        filtered_w = self._filter.update(effective_residual_w)

        if not skew_active:
            self._stable_residual_w = filtered_w
        self._prev_parent_w = parent_w
        self._prev_submeters_sum_w = sub_sum_w
        self._remember(sample.timestamp, parent_w, sub_sum_w)

        return ResidualResult(
            parent_power_w=round(parent_w, 2),
            submeters_power_w=round(scaled_sub_w, 2),
            raw_residual_w=round(raw_residual_w, 2),
            filtered_residual_w=round(max(0.0, filtered_w), 2),
            skew_guard_active=skew_active,
            submeter_scale=round(self._submeter_scale, 4),
        )

    def _update_scale(self, ts: datetime, parent_w: float, sub_sum_w: float) -> None:
        """Scale = parent energy / sub-meter energy over ~a day, within [0.85, 1.0]."""
        if self._cal_ts is not None:
            dt_s = (ts - self._cal_ts).total_seconds()
            if 0.0 < dt_s <= _CAL_MAX_GAP_S:
                keep = math.exp(-dt_s / _CAL_TAU_S)
                self._cal_parent_wh = self._cal_parent_wh * keep + self._cal_parent_w * dt_s / 3600
                self._cal_sub_wh = self._cal_sub_wh * keep + self._cal_sub_w * dt_s / 3600
        self._cal_ts = ts
        self._cal_parent_w = parent_w
        self._cal_sub_w = sub_sum_w
        if self._cal_sub_wh >= _CAL_MIN_WH and self._cal_parent_wh > 0.0:
            self._submeter_scale = max(0.85, min(1.0, self._cal_parent_wh / self._cal_sub_wh))

    def snapshot_calibration(self) -> dict[str, Any]:
        """Return JSON-serializable energy-weighted sub-meter calibration state."""
        return {
            "submeter_scale": self._submeter_scale,
            "cal_ts": self._cal_ts.isoformat() if self._cal_ts is not None else None,
            "cal_parent_w": self._cal_parent_w,
            "cal_sub_w": self._cal_sub_w,
            "cal_parent_wh": self._cal_parent_wh,
            "cal_sub_wh": self._cal_sub_wh,
        }

    def restore_calibration(self, state: Any, *, age_s: float = 0.0) -> bool:
        """Restore sub-meter calibration, decaying accumulated energy by age_s."""
        if not isinstance(state, dict):
            return False
        try:
            scale = float(state["submeter_scale"])
            parent_wh = float(state["cal_parent_wh"])
            sub_wh = float(state["cal_sub_wh"])
            parent_w = float(state.get("cal_parent_w", 0.0))
            sub_w = float(state.get("cal_sub_w", 0.0))
            cal_ts_raw = state.get("cal_ts")
            cal_ts = datetime.fromisoformat(cal_ts_raw) if cal_ts_raw is not None else None
        except (KeyError, TypeError, ValueError):
            return False
        if not (0.85 <= scale <= 1.0) or parent_wh < 0.0 or sub_wh < 0.0:
            return False
        keep = math.exp(-max(0.0, age_s) / _CAL_TAU_S)
        self._submeter_scale = scale
        self._cal_parent_wh = parent_wh * keep
        self._cal_sub_wh = sub_wh * keep
        self._cal_parent_w = parent_w
        self._cal_sub_w = sub_w
        self._cal_ts = cal_ts
        return True

    def _remember(self, ts: datetime, parent_w: float, sub_sum_w: float) -> None:
        """Keep samples inside skew_hold_s plus the latest older one as baseline."""
        self._history.append((ts, parent_w, sub_sum_w))
        cutoff = ts - timedelta(seconds=self._config.skew_hold_s)
        while len(self._history) >= 2 and self._history[1][0] <= cutoff:
            self._history.popleft()

    def _is_child_catch_up(self, parent_w: float, sub_sum_w: float) -> bool:
        """True when parent already moved by the same amount within skew_hold_s."""
        threshold = self._config.skew_delta_threshold_w
        return any(
            abs((parent_w - hist_parent) - (sub_sum_w - hist_sub)) < threshold
            for _, hist_parent, hist_sub in self._history
        )
