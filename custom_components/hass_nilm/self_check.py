"""Replay a line daily against its independent upstream meter."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TypedDict

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry, ConfigEntryChange
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .engine import ApplianceProfile, ReplayReport
from .engine.self_check import CheckCounts, reference_degraded, summarize_reference
from .replay_service import async_replay_history, find_reference_entity

_LOGGER = logging.getLogger(__name__)
DAILY_RUN = (4, 20, 0)
HISTORY_DAYS = 14
BASELINE_DAYS = 7
_STORE_VERSION = 1
_REPLAY_LOCK = f"{DOMAIN}_reference_replay_lock"


class CheckResult(TypedDict):
    line: str
    reference_entity: str
    start: str
    end: str
    appliances: dict[str, CheckCounts]
    totals: CheckCounts


class CheckStore(TypedDict):
    history: dict[str, CheckResult]
    alerts: dict[str, dict[str, str]]


def _store(hass: HomeAssistant, entry: ConfigEntry) -> Store[CheckStore]:
    return Store(hass, _STORE_VERSION, f"{DOMAIN}.reference_check.{entry.entry_id}")


def _issue_prefix(entry_id: str) -> str:
    return f"reference_confirmation_{entry_id}_"


async def async_remove_self_check(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a deleted line's check history and warnings."""
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(_issue_prefix(entry.entry_id)):
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    await _store(hass, entry).async_remove()


def _summarize(
    report: ReplayReport, profiles: list[ApplianceProfile]
) -> tuple[dict[str, CheckCounts], CheckCounts]:
    return summarize_reference(report, (profile.appliance_id for profile in profiles))


class ReferenceSelfCheck(DataUpdateCoordinator[CheckResult | None]):
    """Publish and retain a daily snapshot for one config entry."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, profiles: dict[str, ApplianceProfile]
    ) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=f"{entry.title} reference check")
        self.entry = entry
        self.profiles = profiles
        self.reference_entity: str | None = None
        self.data = None
        self._store = _store(hass, entry)
        self._saved: CheckStore = {"history": {}, "alerts": {}}
        self._closed = False
        self._unsub_daily: CALLBACK_TYPE | None = None
        self._save_lock = asyncio.Lock()
        # Several line timers fire together. Keep only one line's samples in memory.
        self._replay_lock: asyncio.Lock = hass.data.setdefault(_REPLAY_LOCK, asyncio.Lock())

    async def async_setup_check(self) -> None:
        """Restore the last snapshot, then follow topology changes and the daily clock."""
        if saved := await self._store.async_load():
            self._saved = saved
        self._set_reference(find_reference_entity(self.hass, self.entry))
        self.entry.async_on_unload(
            async_dispatcher_connect(self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, self._entry_changed)
        )

    async def async_shutdown(self) -> None:
        """Stop publishing on unload and let an in-flight save finish."""
        self._closed = True
        self._cancel_daily()
        async with self._save_lock:
            await super().async_shutdown()

    @callback
    def _cancel_daily(self) -> None:
        if self._unsub_daily is not None:
            self._unsub_daily()
            self._unsub_daily = None

    @callback
    def _entry_changed(self, _change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if entry.domain == DOMAIN and not self._closed:
            reference = find_reference_entity(self.hass, self.entry)
            if reference != self.reference_entity:
                self._set_reference(reference)

    @callback
    def _set_reference(self, reference: str | None) -> None:
        self.reference_entity = reference
        if reference is None:
            self._cancel_daily()
        elif self._unsub_daily is None:
            hour, minute, second = DAILY_RUN
            self._unsub_daily = async_track_time_change(
                self.hass, self._scheduled_run, hour=hour, minute=minute, second=second
            )
        history = self._saved["history"]
        latest = history[max(history)] if history else None
        if latest and latest["reference_entity"] != reference:
            latest = None
        self._sync_issues(self._saved["alerts"] if latest else {})
        self.async_set_updated_data(latest)

    async def _scheduled_run(self, now: datetime) -> None:
        try:
            await self.async_run(now)
        except Exception:
            _LOGGER.exception("Reference check failed for %s", self.entry.title)

    async def async_run(self, end: datetime | None = None) -> CheckResult | dict[str, str]:
        """Check the previous 24 hours, persist the result, and publish it."""
        end = dt_util.as_utc(end) if end else dt_util.utcnow()
        start = end - timedelta(hours=24)
        async with self._replay_lock:
            if self._closed:
                return {"skipped": "line unloaded"}
            reference = find_reference_entity(self.hass, self.entry)
            if reference is None:
                return {"skipped": "no reference meter"}
            if "recorder" not in self.hass.config.components:
                return {"skipped": "recorder unavailable"}
            appliances, totals = await async_replay_history(
                self.hass,
                self.entry,
                start=start,
                end=end,
                reference=reference,
                summarize=_summarize,
                check_coverage=True,
            )
            result: CheckResult = {
                "line": self.entry.title,
                "reference_entity": reference,
                "start": dt_util.as_local(start).isoformat(timespec="seconds"),
                "end": dt_util.as_local(end).isoformat(timespec="seconds"),
                "appliances": appliances,
                "totals": totals,
            }
            async with self._save_lock:
                if self._closed or reference != find_reference_entity(self.hass, self.entry):
                    return {"skipped": "line or reference changed during replay"}
                await self._async_publish(result, end)
            return result

    async def _async_publish(self, result: CheckResult, end: datetime) -> None:
        day = dt_util.as_local(end).date()
        oldest = (day - timedelta(days=HISTORY_DAYS - 1)).isoformat()
        baseline_start = (day - timedelta(days=BASELINE_DAYS)).isoformat()
        today = day.isoformat()
        history = {d: r for d, r in self._saved["history"].items() if oldest <= d < today}
        reference = result["reference_entity"]
        baseline = [
            r["appliances"]
            for d, r in history.items()
            if d >= baseline_start and r["reference_entity"] == reference
        ]
        latest = self.data
        previous_alerts = self._saved["alerts"] if latest else {}
        alerts = {}
        for aid, counts in result["appliances"].items():
            status = reference_degraded(counts, (r[aid] for r in baseline if aid in r))
            if status:
                alerts[aid] = {
                    "appliance": self.profiles[aid].name,
                    "line": self.entry.title,
                    "rate": str(counts["confirmation_pct"]),
                    "confirmed": str(counts["confirmed"]),
                    "checked": str(counts["confirmed"] + counts["not_confirmed"]),
                }
            elif status is None and aid in previous_alerts:
                alerts[aid] = previous_alerts[aid]

        saved: CheckStore = {"history": {**history, today: result}, "alerts": alerts}
        await self._store.async_save(saved)
        self._saved = saved
        if not self._closed and reference == self.reference_entity:
            self._sync_issues(alerts)
            self.async_set_updated_data(result)

    @callback
    def _sync_issues(self, alerts: dict[str, dict[str, str]]) -> None:
        prefix = _issue_prefix(self.entry.entry_id)
        active = {
            f"{prefix}{aid}": details for aid, details in alerts.items() if aid in self.profiles
        }
        for domain, issue_id in list(ir.async_get(self.hass).issues):
            if domain == DOMAIN and issue_id.startswith(prefix) and issue_id not in active:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        for issue_id, details in active.items():
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                config_entry_id=self.entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="reference_confirmation_low",
                translation_placeholders=details,
            )
