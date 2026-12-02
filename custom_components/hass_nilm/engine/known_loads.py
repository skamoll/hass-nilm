"""Known switched loads: entities whose on/off state Home Assistant already knows.

A light or relay controlled by Home Assistant does not need to be guessed by NILM: its
state is known and its power was measured once. Each known load becomes a virtual
sub-meter that reports ``power_w`` while the entity is on and 0 W while it is off, and
the residual tracker subtracts it like any other child meter.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

ON_STATES = frozenset({"on", "open", "playing", "heat", "cool"})
OFF_STATES = frozenset({"off", "closed", "idle", "standby"})
# A media player draws power whenever the device is awake: "idle" (home screen) and
# "paused" are on. Only off/standby mean off; unavailable says nothing.
MEDIA_OFF_STATES = frozenset({"off", "standby"})
MEDIA_UNKNOWN_STATES = frozenset({"unavailable", "unknown"})
VIRTUAL_PREFIX = "known:"


@dataclass(frozen=True, slots=True)
class KnownLoad:
    """One switched load with a measured power while on."""

    entity_id: str
    power_w: float


def parse_known_loads(raw: Any) -> tuple[KnownLoad, ...]:
    """Parse a list of {"entity_id", "power_w"} dicts, or its JSON text.

    Raises ValueError on malformed input so the options flow can show an error
    instead of storing something the coordinator cannot use.
    """
    if raw in (None, ""):
        return ()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as err:
            raise ValueError(f"invalid JSON: {err.msg}") from err
    if not isinstance(raw, list):
        raise ValueError("known loads must be a list")
    loads: list[KnownLoad] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or "entity_id" not in item or "power_w" not in item:
            raise ValueError("each known load needs entity_id and power_w")
        entity_id = str(item["entity_id"]).strip()
        if "." not in entity_id:
            raise ValueError(f"not an entity_id: {entity_id!r}")
        if entity_id in seen:
            raise ValueError(f"duplicated entity_id: {entity_id}")
        power_w = float(item["power_w"])
        if power_w <= 0:
            raise ValueError(f"power_w must be positive for {entity_id}")
        seen.add(entity_id)
        loads.append(KnownLoad(entity_id=entity_id, power_w=power_w))
    return tuple(loads)


def known_load_power(load: KnownLoad, state: str | None) -> float | None:
    """Watts drawn by ``load`` in ``state``; None when the state says nothing (unavailable)."""
    if state is None:
        return None
    s = state.lower()
    if load.entity_id.startswith("media_player."):
        if s in MEDIA_UNKNOWN_STATES:
            return None
        return 0.0 if s in MEDIA_OFF_STATES else load.power_w
    if s in ON_STATES:
        return load.power_w
    if s in OFF_STATES:
        return 0.0
    return None
