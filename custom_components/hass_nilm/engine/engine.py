"""Line-level NILM coordinator engine enforcing conservation and Riemann integration."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from .detectors import (
    BaseApplianceDetector,
    DetectorStepOutput,
    build_detector,
    match_program_fingerprint,
)
from .energy_audit import DailyEnergyBalance, SilentSubmeterDetector
from .models import (
    ApplianceProfile,
    ApplianceStatus,
    CompletedCycle,
    LineFrame,
    LineSample,
    SourceLineConfig,
    SubmeterReading,
)
from .residual import ResidualTracker

RUNTIME_SNAPSHOT_VERSION = 1
RUNTIME_SNAPSHOT_MAX_AGE_S = 15 * 60
CALIBRATION_SNAPSHOT_MAX_AGE_S = 7 * 86_400
_SWITCH_RAMP_WINDOW_S = 60.0


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


def _clamp_powers_by_priority(
    raw_powers: dict[str, float],
    priorities: dict[str, int],
    ceiling_w: float,
) -> dict[str, float]:
    """Allocate residual power across active appliances so sum(attributed) <= ceiling_w."""
    remaining_w = max(0.0, ceiling_w)
    tiers: dict[int, list[str]] = defaultdict(list)
    for app_id, pw in raw_powers.items():
        if pw > 0.0:
            tiers[priorities[app_id]].append(app_id)

    allocated: dict[str, float] = {app_id: 0.0 for app_id in raw_powers}
    for prio in sorted(tiers):
        tier_ids = sorted(tiers[prio])
        tier_demand = sum(raw_powers[aid] for aid in tier_ids)
        if tier_demand <= 0.0 or remaining_w <= 0.0:
            continue
        if tier_demand <= remaining_w:
            for aid in tier_ids:
                allocated[aid] = raw_powers[aid]
            remaining_w -= tier_demand
        else:
            scale = remaining_w / tier_demand
            for aid in tier_ids:
                allocated[aid] = raw_powers[aid] * scale
            remaining_w = 0.0
    return allocated


class NilmLineEngine:
    """Pure deterministic NILM engine for one monitored electrical line."""

    def __init__(
        self,
        config: SourceLineConfig,
        profiles: Iterable[ApplianceProfile] = (),
        *,
        source_inputs: tuple[Any, ...] = (),
    ) -> None:
        self.config = config
        self._line_fingerprint = _fingerprint((asdict(config), source_inputs))
        self._residual = ResidualTracker(config)
        self._silence: dict[str, SilentSubmeterDetector] = {}
        self._balance = DailyEnergyBalance(max_gap_s=config.max_integration_gap_s)
        self._upstream_recent: deque[tuple[datetime, float]] = deque(maxlen=240)
        self._prev_parent_ts: datetime | None = None
        self._prev_parent_w: float | None = None
        self._anchored_starts: dict[str, datetime] = {}
        self._prev_filtered_residual_w: float | None = None
        self._was_active: set[str] = set()
        self._prev_raw_powers: dict[str, float] = {}
        self._recent_jumps: deque[tuple[datetime, float, frozenset[str]]] = deque(maxlen=64)
        self._detectors: dict[str, BaseApplianceDetector] = {}
        for prof in profiles:
            self.add_or_update_profile(prof)

    @property
    def profiles(self) -> dict[str, ApplianceProfile]:
        """Return registered appliance profiles keyed by appliance_id."""
        return {aid: det.profile for aid, det in self._detectors.items()}

    def add_or_update_profile(self, profile: ApplianceProfile) -> None:
        """Register a new appliance detector or replace config while keeping total energy."""
        prev_energy = (
            self._detectors[profile.appliance_id].total_energy_kwh
            if profile.appliance_id in self._detectors
            else 0.0
        )
        prev_last_cycle = (
            self._detectors[profile.appliance_id].last_cycle
            if profile.appliance_id in self._detectors
            else None
        )
        det = build_detector(profile, line_skew_hold_s=self.config.skew_hold_s)
        det.restore_total_energy(prev_energy)
        det.last_cycle = prev_last_cycle
        self._detectors[profile.appliance_id] = det

    def adopt_runtime_state(self, previous: NilmLineEngine) -> tuple[str, ...]:
        """Carry live state over from the engine this one replaces (config entry reload).

        A reload builds a fresh engine, so every detector would start ``off`` with no
        history: a compressor already running becomes part of the baseline and its cycle
        is lost. Detectors whose profile is unchanged keep their whole state; changed ones
        keep only energy and last cycle. Residual history, silent-meter windows and the
        daily balance carry over when the line config is unchanged.

        Returns the appliance ids whose full state was kept.
        """
        same_line = previous.config == self.config
        if same_line:
            self._residual = previous._residual
            self._silence = previous._silence
            self._balance = previous._balance
            self._upstream_recent = previous._upstream_recent
            self._prev_parent_ts = previous._prev_parent_ts
            self._prev_parent_w = previous._prev_parent_w
            self._anchored_starts = previous._anchored_starts
            self._prev_filtered_residual_w = previous._prev_filtered_residual_w
            self._was_active = set(previous._was_active)
            self._prev_raw_powers = dict(previous._prev_raw_powers)
            self._recent_jumps = deque(previous._recent_jumps, maxlen=64)
        elif self.config.auto_calibrate_submeters and previous.config.auto_calibrate_submeters:
            self._residual.restore_calibration(previous._residual.snapshot_calibration())
        same_skew = previous.config.skew_hold_s == self.config.skew_hold_s
        kept: list[str] = []
        for aid, old in previous._detectors.items():
            new = self._detectors.get(aid)
            if new is None:
                continue
            if same_skew and old.profile == new.profile:
                self._detectors[aid] = old
                kept.append(aid)
            else:
                new.restore_total_energy(old.total_energy_kwh)
                new.last_cycle = old.last_cycle
        return tuple(kept)

    def snapshot_runtime_state(self, *, saved_at: float) -> dict[str, Any]:
        """Capture a versioned, JSON-serializable snapshot of the line's detectors."""
        return {
            "version": RUNTIME_SNAPSHOT_VERSION,
            "saved_at": saved_at,
            "line_fingerprint": self._line_fingerprint,
            "calibration": self._residual.snapshot_calibration(),
            "appliances": {
                aid: {
                    "profile_fingerprint": _fingerprint(asdict(det.profile)),
                    "state": det.snapshot_runtime_state(),
                }
                for aid, det in self._detectors.items()
            },
        }

    def restore_runtime_state(self, snapshot: Any, *, now: float) -> tuple[str, ...]:
        """Restore compatible detectors, returning the appliance ids that resumed."""
        if (
            not isinstance(snapshot, dict)
            or snapshot.get("version") != RUNTIME_SNAPSHOT_VERSION
            or snapshot.get("line_fingerprint") != self._line_fingerprint
        ):
            return ()
        saved_at = snapshot.get("saved_at")
        if not isinstance(saved_at, int | float) or now < saved_at:
            return ()
        age_s = now - saved_at
        if self.config.auto_calibrate_submeters and age_s <= CALIBRATION_SNAPSHOT_MAX_AGE_S:
            self._residual.restore_calibration(snapshot.get("calibration"), age_s=age_s)
        if age_s > RUNTIME_SNAPSHOT_MAX_AGE_S:
            return ()
        appliances = snapshot.get("appliances")
        if not isinstance(appliances, dict):
            return ()

        restored: list[str] = []
        for aid, det in self._detectors.items():
            saved = appliances.get(aid)
            if not isinstance(saved, dict) or saved.get("profile_fingerprint") != _fingerprint(
                asdict(det.profile)
            ):
                continue
            replacement = build_detector(det.profile, line_skew_hold_s=self.config.skew_hold_s)
            try:
                replacement.restore_runtime_state(saved["state"])
            except (KeyError, TypeError, ValueError):
                continue
            replacement.restore_total_energy(det.total_energy_kwh)
            self._detectors[aid] = replacement
            restored.append(aid)
        return tuple(restored)

    def remove_profile(self, appliance_id: str) -> None:
        """Remove an appliance detector from the line."""
        self._detectors.pop(appliance_id, None)

    def restore_appliance_energy(self, appliance_id: str, total_energy_kwh: float) -> None:
        """Restore cumulative kWh for an appliance (used on Home Assistant startup)."""
        if appliance_id in self._detectors:
            self._detectors[appliance_id].restore_total_energy(total_energy_kwh)

    def _record_upstream(self, ts: datetime, power_w: float | None) -> None:
        if power_w is None:
            return
        if self._upstream_recent and (
            ts <= self._upstream_recent[-1][0] and abs(power_w - self._upstream_recent[-1][1]) < 1.0
        ):
            return
        cutoff = ts - timedelta(seconds=180.0)
        while len(self._upstream_recent) >= 2 and self._upstream_recent[1][0] <= cutoff:
            self._upstream_recent.popleft()
        self._upstream_recent.append((ts, float(power_w)))

    def _find_upstream_edge(
        self, window_start: datetime, window_end: datetime, expected_delta_w: float
    ) -> datetime | None:
        """Find an earlier fast upstream edge matching expected_delta_w inside the window."""
        if len(self._upstream_recent) < 2 or window_end <= window_start:
            return None
        need_min = max(20.0, 0.58 * abs(expected_delta_w))
        need_max = max(need_min + 40.0, 1.50 * abs(expected_delta_w))
        sign = 1.0 if expected_delta_w >= 0 else -1.0
        pts = list(self._upstream_recent)
        for i in range(1, len(pts)):
            t_cur, w_cur = pts[i]
            if t_cur <= window_start or t_cur >= window_end:
                continue
            # Compare against level up to 6 s earlier to capture multi-sample 1 s transitions
            w_ref = pts[i - 1][1]
            for j in range(i - 1, -1, -1):
                if (t_cur - pts[j][0]).total_seconds() > 6.0:
                    break
                w_ref = (
                    pts[j][1]
                    if sign > 0 and pts[j][1] < w_ref
                    else (pts[j][1] if sign < 0 and pts[j][1] > w_ref else w_ref)
                )
            delta = sign * (w_cur - w_ref)
            if need_min <= delta <= need_max:
                return t_cur
        return None

    def process_sample(self, sample: LineSample) -> LineFrame:
        """Feed one telemetry snapshot and return conservation-bounded statuses and events."""
        self._record_upstream(
            sample.upstream_timestamp or sample.timestamp, sample.upstream_power_w
        )
        prev_parent_ts = self._prev_parent_ts
        if self._prev_parent_w is None or abs(sample.parent_power_w - self._prev_parent_w) >= 5.0:
            self._prev_parent_ts = sample.timestamp
            self._prev_parent_w = sample.parent_power_w
        # A sub-meter whose power disagrees with its own energy counter is silent:
        # subtract the power its counter implies instead of the stale reading.
        silent: list[str] = []
        fixed: list[SubmeterReading] = []
        for sub in sample.submeters:
            det = self._silence.setdefault(sub.submeter_id, SilentSubmeterDetector())
            verdict = det.update(sample.timestamp, sub.power_w, sub.energy_kwh)
            if verdict.silent and verdict.energy_w is not None:
                silent.append(sub.submeter_id)
                fixed.append(replace(sub, power_w=verdict.energy_w))
            else:
                fixed.append(sub)
        if silent:
            sample = replace(sample, submeters=tuple(fixed))

        res = self._residual.update(sample)
        balance = self._balance.update(
            sample.timestamp,
            sample.day or sample.timestamp.date(),
            res.parent_power_w,
            res.submeters_power_w,
        )

        step_outputs: dict[str, DetectorStepOutput] = {}
        raw_powers: dict[str, float] = {}
        priorities: dict[str, int] = {}

        cutoff = sample.timestamp - timedelta(seconds=_SWITCH_RAMP_WINDOW_S)
        while self._recent_jumps and self._recent_jumps[0][0] < cutoff:
            self._recent_jumps.popleft()
        if self._prev_filtered_residual_w is not None and self._was_active:
            line_jump_w = abs(res.filtered_residual_w - self._prev_filtered_residual_w)
            min_active_w = min(
                (
                    self._detectors[a].profile.min_power_w
                    for a in self._was_active
                    if a in self._detectors
                ),
                default=0.0,
            )
            if line_jump_w > 0.0 and line_jump_w >= min_active_w * 0.5:
                self._recent_jumps.append(
                    (sample.timestamp, line_jump_w, frozenset(self._was_active))
                )

        # Step higher-priority detectors first and subtract dedicated/higher-tier demand
        ordered_detectors = sorted(
            self._detectors.values(),
            key=lambda d: (d.profile.priority, d.profile.appliance_id),
        )
        available_for_next_w = res.filtered_residual_w
        for det in ordered_detectors:
            aid = det.profile.appliance_id
            max_own_jump = det.profile.max_power_w + det.profile.edge_tolerance_w
            suppress_new_start = any(
                j_w > max_own_jump and any(other != aid for other in active_aids)
                for _, j_w, active_aids in self._recent_jumps
            )
            out = det.step(
                sample.timestamp,
                available_for_next_w,
                max_gap_s=self.config.max_integration_gap_s,
                reactive_var=sample.reactive_power_var,
                suppress_new_start=suppress_new_start,
            )
            if (
                out.is_running
                and out.cycle_start_time == sample.timestamp
                and prev_parent_ts is not None
                and 2.0 <= (sample.timestamp - prev_parent_ts).total_seconds() <= 150.0
                and aid not in self._anchored_starts
            ):
                fast_on = self._find_upstream_edge(
                    prev_parent_ts, sample.timestamp, out.raw_power_w
                )
                if fast_on is not None:
                    self._anchored_starts[aid] = fast_on
            elif (
                out.is_running
                and out.provisional_energy_commit_kwh > 0.0
                and out.cycle_start_time is not None
                and aid not in self._anchored_starts
            ):
                win_start = out.cycle_start_time - timedelta(seconds=120.0)
                fast_on = self._find_upstream_edge(win_start, out.cycle_start_time, out.raw_power_w)
                if fast_on is not None:
                    self._anchored_starts[aid] = fast_on
            step_outputs[aid] = out
            raw_powers[aid] = max(0.0, out.raw_power_w)
            priorities[aid] = det.profile.priority
            if not det.profile.dedicated_meter:
                raw_jump_w = abs(raw_powers[aid] - self._prev_raw_powers.get(aid, 0.0))
                if (
                    (out.is_running or aid in self._was_active)
                    and raw_jump_w >= det.profile.min_power_w * 0.5
                ):
                    self._recent_jumps.append((sample.timestamp, raw_jump_w, frozenset({aid})))
            if out.is_running and out.raw_power_w > 0.0 and not det.profile.dedicated_meter:
                available_for_next_w = max(0.0, available_for_next_w - out.raw_power_w)

        self._prev_filtered_residual_w = res.filtered_residual_w
        self._was_active = {
            aid
            for aid, out in step_outputs.items()
            if out.is_running and not self._detectors[aid].profile.dedicated_meter
        }
        self._prev_raw_powers = dict(raw_powers)

        clamped = _clamp_powers_by_priority(
            raw_powers,
            priorities,
            ceiling_w=res.filtered_residual_w,
        )

        statuses: dict[str, ApplianceStatus] = {}
        completed_cycles: list[CompletedCycle] = []

        for aid, det in self._detectors.items():
            out = step_outputs[aid]
            attr_w = round(clamped[aid], 2)
            tail_kwh = det.integrate_clamped_power(
                sample.timestamp,
                attr_w,
                is_running=out.is_running,
                max_gap_s=self.config.max_integration_gap_s,
                just_confirmed=out.provisional_energy_commit_kwh > 0.0,
            )
            if out.completed_cycle is not None:
                cc = out.completed_cycle
                extra_kwh = (
                    tail_kwh if (tail_kwh > 0.0 and cc.end_time == sample.timestamp) else 0.0
                )
                anchored_start = self._anchored_starts.pop(aid, None)
                start_ts = cc.start_time
                end_ts = cc.end_time
                avg_w = (
                    (cc.energy_kwh * 3_600_000.0) / max(1.0, cc.duration_min * 60.0)
                    if cc.duration_min > 0
                    else det.profile.min_power_w
                )
                if anchored_start is not None and anchored_start < start_ts:
                    lead_s = min(150.0, (start_ts - anchored_start).total_seconds())
                    lead_kwh = (avg_w * lead_s) / 3_600_000.0
                    det.total_energy_kwh += lead_kwh
                    extra_kwh += lead_kwh
                    start_ts = anchored_start
                if (
                    prev_parent_ts is not None
                    and 2.0 <= (end_ts - prev_parent_ts).total_seconds() <= 150.0
                ):
                    fast_off = self._find_upstream_edge(prev_parent_ts, end_ts, -avg_w)
                    if fast_off is not None and fast_off > start_ts:
                        end_ts = fast_off
                if extra_kwh > 0.0 or start_ts != cc.start_time or end_ts != cc.end_time:
                    new_kwh = round(cc.energy_kwh + extra_kwh, 4)
                    new_dur = round(max(0.01, (end_ts - start_ts).total_seconds() / 60.0), 2)
                    prog, conf = match_program_fingerprint(
                        det.profile.programs,
                        energy_kwh=new_kwh,
                        duration_min=new_dur,
                        high_blocks=cc.high_blocks,
                    )
                    cc = replace(
                        cc,
                        start_time=start_ts,
                        end_time=end_ts,
                        duration_min=new_dur,
                        energy_kwh=new_kwh,
                        matched_program=prog,
                        confidence=conf,
                    )
                    det.last_cycle = cc
                completed_cycles.append(cc)
            elif not out.is_running:
                self._anchored_starts.pop(aid, None)

            # Gate published state after integration so the candidate keeps its start,
            # energy and share of the residual while it is still below the threshold.
            is_running = (
                out.is_running
                and det.current_cycle_energy_kwh >= det.profile.min_running_energy_kwh
            )
            dur_min = (
                round(max(0.0, (sample.timestamp - out.cycle_start_time).total_seconds() / 60.0), 2)
                if is_running and out.cycle_start_time is not None
                else 0.0
            )
            statuses[aid] = ApplianceStatus(
                appliance_id=aid,
                name=det.profile.name,
                archetype=det.profile.archetype,
                is_running=is_running,
                phase=out.phase if is_running else "off",
                attributed_power_w=attr_w if is_running else 0.0,
                total_energy_kwh=round(det.total_energy_kwh, 4),
                current_cycle_energy_kwh=round(det.current_cycle_energy_kwh, 4)
                if is_running
                else 0.0,
                current_cycle_duration_min=dur_min,
                high_blocks_in_cycle=out.high_blocks_in_cycle if is_running else 0,
                last_cycle=det.last_cycle,
            )

        total_inferred_w = round(
            sum(power_w for aid, power_w in clamped.items() if statuses[aid].is_running), 2
        )
        unexplained_w = round(max(0.0, res.filtered_residual_w - total_inferred_w), 2)

        return LineFrame(
            timestamp=sample.timestamp,
            parent_power_w=res.parent_power_w,
            submeters_power_w=res.submeters_power_w,
            raw_residual_w=res.raw_residual_w,
            filtered_residual_w=res.filtered_residual_w,
            skew_guard_active=res.skew_guard_active,
            total_inferred_power_w=total_inferred_w,
            unexplained_power_w=unexplained_w,
            appliances=statuses,
            completed_cycles=tuple(completed_cycles),
            imbalance_w=round(res.parent_power_w - res.submeters_power_w, 2),
            silent_submeters=tuple(sorted(silent)),
            energy_parent_today_kwh=balance.parent_kwh,
            energy_submeters_today_kwh=balance.submeters_kwh,
            energy_imbalance_today_kwh=balance.imbalance_kwh,
            energy_closure_pct=balance.closure_pct,
            submeter_scale=res.submeter_scale,
        )
