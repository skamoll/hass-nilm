"""Editable electrical feed topology and meter-placement advice."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, fields
from typing import Any

from .self_check import MIN_CHECKED_CYCLES, MIN_CONFIRMATION_PCT

SUPPLY_TYPES = frozenset({"grid", "solar_panels", "inverter", "battery"})
SOURCE_ONLY_TYPES = frozenset({"grid", "solar_panels"})
PROTECTION_TYPES = frozenset({"main_switch", "surge_protector", "rcd", "breaker"})
MULTI_INPUT_TYPES = frozenset({"surge_protector", "inverter", "junction"})
DISTRIBUTION_TYPES = frozenset({"subpanel", "junction"})
METER_TYPES = frozenset(
    {"meter_zigbee", "meter_wifi", "meter_generic", "smart_plug", "inline_meter"}
)
LOAD_TYPES = frozenset(
    {
        "ev_charger",
        "hair_dryer",
        "air_conditioner",
        "washing_machine",
        "dryer",
        "dishwasher",
        "water_heater",
        "tv",
        "combi_fridge",
        "fridge",
        "freezer",
        "oven",
        "induction_hob",
        "microwave",
        "air_fryer",
        "lighting",
        "network_rack",
        "computer",
        "water_treatment",
        "load",
    }
)
NODE_TYPES = SUPPLY_TYPES | PROTECTION_TYPES | DISTRIBUTION_TYPES | METER_TYPES | LOAD_TYPES
COLORS = frozenset({"", "blue", "green", "amber", "red", "purple", "slate"})
TECHNOLOGIES = frozenset({"unknown", "zigbee", "wifi"})
MOUNTINGS = frozenset({"unknown", "clamp", "inline"})
SCHEMA_VERSION = 1
ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
NODE_ID = re.compile(r"[A-Za-z0-9.:_/-]{1,250}")
PLACEMENT_VALUES = frozenset({"unknown", "available", "unavailable"})
_NOTE_WATTS_RE = re.compile(r"(?:^|[+~≈\s])(\d+(?:[.,]\d+)?)\s*W\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ProfileLink:
    line_id: str
    appliance_id: str


@dataclass(frozen=True, slots=True)
class Node:
    id: str
    type: str
    name: str
    line_id: str = ""
    profiles: tuple[ProfileLink, ...] = ()
    state_entity: str = ""
    icon: str = ""
    color: str = ""
    notes: str = ""
    free: bool = False
    x: int = 0
    y: int = 0
    collapsed: bool = False
    clamp_access: str = "unknown"


@dataclass(frozen=True, slots=True)
class Feed:
    parent: str
    child: str
    source_handle: str = ""
    target_handle: str = ""


@dataclass(frozen=True, slots=True)
class Meter:
    entity_id: str
    node_id: str
    on_feed: bool = False
    technology: str = "unknown"
    kind: str = "meter_generic"
    name: str = ""
    parent_id: str = ""
    mounting: str = "unknown"


@dataclass(frozen=True, slots=True)
class Diagram:
    nodes: tuple[Node, ...] = ()
    feeds: tuple[Feed, ...] = ()
    meters: tuple[Meter, ...] = ()

    def __post_init__(self) -> None:
        nodes = {node.id: node for node in self.nodes}
        if len(nodes) != len(self.nodes):
            raise ValueError("duplicate_node")
        for node in self.nodes:
            if (
                not node.name.strip()
                or not NODE_ID.fullmatch(node.id)
                or node.type not in NODE_TYPES
            ):
                raise ValueError("invalid_node")
            if node.profiles and node.type not in LOAD_TYPES:
                raise ValueError("profiles_need_load")
            if len(set(node.profiles)) != len(node.profiles) or any(
                not p.line_id.strip() or not p.appliance_id.strip() for p in node.profiles
            ):
                raise ValueError("invalid_profile")
            if node.state_entity and not ENTITY_ID.fullmatch(node.state_entity):
                raise ValueError("invalid_entity")
            if node.icon and not re.fullmatch(r"mdi:[a-z0-9-]+", node.icon):
                raise ValueError("invalid_icon")
            if node.color not in COLORS or node.clamp_access not in PLACEMENT_VALUES:
                raise ValueError("invalid_node")
        parents: dict[str, list[str]] = defaultdict(list)
        children: dict[str, list[str]] = defaultdict(list)
        seen_feeds: set[tuple[str, str]] = set()
        for feed in self.feeds:
            pair = (feed.parent, feed.child)
            if feed.parent == feed.child:
                raise ValueError("feed_cycle")
            if (
                feed.parent not in nodes
                or feed.child not in nodes
                or pair in seen_feeds
                or nodes[feed.child].type in SOURCE_ONLY_TYPES
            ):
                raise ValueError("invalid_feed")
            seen_feeds.add(pair)
            parents[feed.child].append(feed.parent)
            children[feed.parent].append(feed.child)
        if any(
            len(values) > 1 and nodes[node_id].type not in MULTI_INPUT_TYPES
            for node_id, values in parents.items()
        ):
            raise ValueError("invalid_feed")
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node_id: str) -> None:
            if node_id in visiting:
                raise ValueError("feed_cycle")
            if node_id in visited:
                return
            visiting.add(node_id)
            for child_id in children[node_id]:
                visit(child_id)
            visiting.remove(node_id)
            visited.add(node_id)

        for node_id in nodes:
            visit(node_id)
        entities: set[str] = set()
        for meter in self.meters:
            if meter.node_id not in nodes:
                raise ValueError("invalid_meter_point")
            if meter.on_feed:
                if meter.parent_id:
                    if (meter.parent_id, meter.node_id) not in seen_feeds:
                        raise ValueError("invalid_meter_point")
                elif not parents[meter.node_id]:
                    raise ValueError("invalid_meter_point")
                if meter.mounting == "inline":
                    raise ValueError("invalid_meter_type")
            elif meter.parent_id:
                raise ValueError("invalid_meter_point")
            if not ENTITY_ID.fullmatch(meter.entity_id) or meter.entity_id in entities:
                raise ValueError("invalid_meter_entity")
            if (
                meter.technology not in TECHNOLOGIES
                or meter.kind not in METER_TYPES
                or meter.mounting not in MOUNTINGS
            ):
                raise ValueError("invalid_meter_type")
            entities.add(meter.entity_id)

    def as_dict(self) -> dict[str, Any]:
        """Return the versioned representation shared by storage and JSON export."""
        return {"version": SCHEMA_VERSION, **asdict(self)}

    @classmethod
    def from_dict(cls, raw: Any) -> Diagram:
        """Validate untrusted JSON without coercing types."""
        if not isinstance(raw, dict) or type(raw.get("version")) is not int:
            raise ValueError("invalid_diagram")
        if raw["version"] != SCHEMA_VERSION:
            raise ValueError("unsupported_version")
        if set(raw) != {"version", "nodes", "feeds", "meters"}:
            raise ValueError("invalid_diagram")
        if any(not isinstance(raw[key], list | tuple) for key in ("nodes", "feeds", "meters")):
            raise ValueError("invalid_diagram")
        return cls(
            tuple(_read_record(Node, node) for node in raw["nodes"]),
            tuple(_read_record(Feed, feed) for feed in raw["feeds"]),
            tuple(_read_record(Meter, meter) for meter in raw["meters"]),
        )


def _read_record[T](record: type[T], raw: Any) -> T:
    if not isinstance(raw, dict):
        raise ValueError("invalid_diagram")
    field_types = {field.name: field.type for field in fields(record)}
    data = {}
    for key, value in raw.items():
        expected = field_types.get(key)
        if key == "profiles" and expected and isinstance(value, list | tuple):
            data[key] = tuple(_read_record(ProfileLink, link) for link in value)
        elif (
            (expected == "str" and isinstance(value, str))
            or (expected == "bool" and type(value) is bool)
            or (expected == "int" and type(value) is int and abs(value) <= 1_000_000)
        ):
            data[key] = value
        else:
            raise ValueError("invalid_diagram")
    try:
        return record(**data)
    except TypeError as err:
        raise ValueError("invalid_diagram") from err


def infer_technology(integration: str = "", device_identifiers: Iterable[str] = ()) -> str:
    """Use registry evidence for the transport of a power entity."""
    identifiers = " ".join(device_identifiers).lower()
    platform = integration.lower().replace("_", "-")
    if platform in {"zha", "zigbee2mqtt", "mqtt-zigbee2mqtt"} or (
        platform == "mqtt" and "zigbee2mqtt" in identifiers
    ):
        return "zigbee"
    if platform in {"shelly", "tuya-wifi"} or (platform == "tuya" and "wifi" in identifiers):
        return "wifi"
    return "unknown"


@dataclass(frozen=True, slots=True)
class ProfileEvidence:
    power_range: tuple[float, float]
    confirmation: float | None = None
    checked_cycles: int | None = None
    observed_cycles: int | None = None


class DiagramAnalysis:
    """Index the topology once for selected and automatic recommendations."""

    def __init__(
        self, diagram: Diagram, evidence: Mapping[ProfileLink, ProfileEvidence] | None = None
    ) -> None:
        self.nodes = {node.id: node for node in diagram.nodes}
        self.parents: dict[str, list[str]] = defaultdict(list)
        self.children: dict[str, list[str]] = defaultdict(list)
        for feed in diagram.feeds:
            self.parents[feed.child].append(feed.parent)
            self.children[feed.parent].append(feed.child)
        self.meters: dict[str, list[Meter]] = defaultdict(list)
        for meter in diagram.meters:
            self.meters[meter.node_id].append(meter)
        self.evidence = evidence or {}

    def _ancestry(self, node_id: str) -> Iterable[str]:
        pending = [node_id]
        visited: set[str] = set()
        while pending:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            yield current
            pending.extend(reversed(self.parents[current]))

    def _other_loads(self, point: str, target: str) -> list[Node]:
        pending = [point]
        seen: set[str] = {point}
        loads = []
        while pending:
            node_id = pending.pop()
            node = self.nodes[node_id]
            if node_id != target and (
                node.type in LOAD_TYPES
                or (
                    node.type in {"breaker", "subpanel", "smart_plug", "inline_meter"}
                    and not self.children[node_id]
                )
            ):
                loads.append(node)
            for child in reversed(self.children[node_id]):
                if child not in seen:
                    seen.add(child)
                    pending.append(child)
        return loads

    def _closest_metered_ancestors(self, node_id: str) -> list[str]:
        found: list[str] = []
        seen: set[str] = {node_id}
        queue: deque[str] = deque([node_id])
        while queue:
            current = queue.popleft()
            if self.meters[current]:
                found.append(current)
                continue
            for parent in self.parents[current]:
                if parent not in seen:
                    seen.add(parent)
                    queue.append(parent)
        return found

    def recommend(self, node_id: str) -> dict[str, Any]:
        """Locate the best depicted feed and describe what existing meters see."""
        target = self.nodes.get(node_id)
        if target is None or target.type not in LOAD_TYPES:
            raise ValueError("unknown_appliance")
        ancestry = list(self._ancestry(node_id))
        existing = []
        seen_meters: set[str] = set()
        for point in ancestry:
            if not self.meters[point]:
                continue
            others = self._other_loads(point, node_id)
            for meter in self.meters[point]:
                if meter.entity_id in seen_meters:
                    continue
                seen_meters.add(meter.entity_id)
                existing.append(
                    {
                        **asdict(meter),
                        "point_name": self.nodes[point].name,
                        "other_loads": [node.name for node in others],
                    }
                )

        point_id = next(
            (
                point
                for point in ancestry
                if self.parents[point]
                and self.nodes[point].clamp_access != "unavailable"
                and not self.meters[point]
            ),
            None,
        )
        if point_id is None and target.clamp_access != "unavailable" and not self.meters[node_id]:
            # A detached appliance can still have a lead, but its upstream path is unknown.
            point_id = node_id if not self.parents[node_id] else None
        # A dedicated existing meter can verify the fingerprint without adding a clamp.
        dedicated = next(
            (
                meter
                for meter in existing
                if meter["node_id"] == node_id and not meter["other_loads"]
            ),
            None,
        )
        placement = None
        if dedicated is not None:
            reason = "dedicated_meter"
        elif point_id is None:
            reason = "no_point"
        else:
            point_node = self.nodes[point_id]
            others = self._other_loads(point_id, node_id)
            parent_ids = self.parents.get(point_id, [])
            placement = {
                "node_id": point_id,
                "name": point_node.name,
                "parent_name": (
                    ", ".join(self.nodes[parent_id].name for parent_id in parent_ids)
                    if parent_ids
                    else None
                ),
                "access": point_node.clamp_access,
                "other_loads": [node.name for node in others],
            }
            reason = "own_lead" if point_id == node_id and not others else "smallest_branch"
        return {
            "node_id": node_id,
            "name": target.name,
            "reason": reason,
            "placement": placement,
            "existing": existing,
            "dedicated": dedicated,
        }

    def suggestions(self) -> list[dict[str, Any]]:
        """Flag weak evidence and power bands that overlap at a common meter."""
        suggestions = []
        for node in self.nodes.values():
            profiles = [self.evidence[link] for link in node.profiles if link in self.evidence]
            if not profiles:
                continue
            reasons = []
            if any(
                p.confirmation is not None and p.confirmation < MIN_CONFIRMATION_PCT
                for p in profiles
            ):
                reasons.append("low_confirmation")
            if any(
                (p.checked_cycles is not None and p.checked_cycles < MIN_CHECKED_CYCLES)
                or (p.observed_cycles is not None and p.observed_cycles < MIN_CHECKED_CYCLES)
                for p in profiles
            ):
                reasons.append("few_cycles")
            if any(
                left.power_range[0] <= right.power_range[1]
                and right.power_range[0] <= left.power_range[1]
                for point in self._closest_metered_ancestors(node.id)
                for other in self._other_loads(point, node.id)
                for link in other.profiles
                if (right := self.evidence.get(link)) is not None
                for left in profiles
            ):
                reasons.append("overlap")
            if reasons:
                suggestions.append({**self.recommend(node.id), "triggers": reasons})
        return suggestions

    def derive_line_inputs(
        self,
        line_id: str,
        parent_meter_entity: str,
        *,
        dedicated_appliances: set[str] | None = None,
    ) -> dict[str, Any] | None:
        """Compute minimum-cut sub-meters, HA known loads and fast upstream meter for a line."""
        dedicated = dedicated_appliances or set()
        root_id = next(
            (
                item.node_id
                for m in self.meters.values()
                for item in m
                if item.entity_id == parent_meter_entity
            ),
            None,
        )
        if root_id is None:
            root_id = next(
                (
                    n.id
                    for n in self.nodes.values()
                    if n.line_id == line_id and n.type not in LOAD_TYPES
                ),
                None,
            )
        if root_id is None:
            return None

        submeters: list[str] = []
        known_loads: list[dict[str, Any]] = []
        seen_subs: set[str] = set()
        seen_known: set[str] = set()
        visited: set[str] = {root_id}
        queue: list[str] = list(self.children[root_id])

        while queue:
            nid = queue.pop(0)
            if nid in visited:
                continue
            visited.add(nid)
            node = self.nodes[nid]
            # Do not subtract a verification clamp placed on an appliance this line disaggregates
            disaggregated_here = any(
                link.line_id == line_id and link.appliance_id not in dedicated
                for link in node.profiles
            )
            real_meters = [
                m.entity_id
                for m in self.meters[nid]
                if m.entity_id != parent_meter_entity and not m.entity_id.endswith("_inferido")
            ]
            if real_meters and not disaggregated_here:
                for eid in real_meters:
                    if eid not in seen_subs:
                        seen_subs.add(eid)
                        submeters.append(eid)
                # Stop descending: this sub-meter already accounts for its entire branch.
                continue

            if node.type in LOAD_TYPES and node.state_entity and not disaggregated_here:
                match = _NOTE_WATTS_RE.search(node.notes)
                if match:
                    watts = float(match.group(1).replace(",", "."))
                    if watts > 0.0 and node.state_entity not in seen_known:
                        seen_known.add(node.state_entity)
                        known_loads.append({"entity_id": node.state_entity, "power_w": watts})

            queue.extend(self.children[nid])

        upstream_entity: str | None = None
        for anc_id in self._ancestry(root_id):
            if anc_id == root_id:
                continue
            anc_node = self.nodes[anc_id]
            if anc_node.type in {"grid", "meter_generic"}:
                continue
            cand = next(
                (
                    m.entity_id
                    for m in self.meters[anc_id]
                    if m.entity_id != parent_meter_entity and not m.entity_id.endswith("_inferido")
                ),
                None,
            )
            if cand is not None:
                upstream_entity = cand
                break

        virtual_meter: dict[str, str] | None = None
        if submeters:
            uncovered = [
                self.nodes[cid]
                for cid in self.children[root_id]
                if not self._branch_is_covered(
                    cid,
                    line_id=line_id,
                    parent_meter_entity=parent_meter_entity,
                    dedicated=dedicated,
                )
            ]
            if len(uncovered) == 1:
                virtual_meter = {"node_id": uncovered[0].id, "name": uncovered[0].name}

        return {
            "node_id": root_id,
            "submeter_entities": submeters,
            "known_loads": known_loads,
            "upstream_power_entity": upstream_entity,
            "virtual_meter": virtual_meter,
        }

    def _branch_is_covered(
        self,
        start_id: str,
        *,
        line_id: str,
        parent_meter_entity: str,
        dedicated: set[str],
    ) -> bool:
        """True when every path down from start_id hits a real meter or known load."""
        stack = [start_id]
        visited: set[str] = set()
        while stack:
            nid = stack.pop()
            if nid in visited:
                continue
            visited.add(nid)
            node = self.nodes[nid]
            disaggregated_here = any(
                link.line_id == line_id and link.appliance_id not in dedicated
                for link in node.profiles
            )
            real_meters = [
                m.entity_id
                for m in self.meters[nid]
                if m.entity_id != parent_meter_entity and not m.entity_id.endswith("_inferido")
            ]
            if real_meters and not disaggregated_here:
                continue
            if (
                node.type in LOAD_TYPES
                and node.state_entity
                and not disaggregated_here
                and _NOTE_WATTS_RE.search(node.notes)
            ):
                continue
            children = self.children[nid]
            if not children:
                return False
            stack.extend(children)
        return True
