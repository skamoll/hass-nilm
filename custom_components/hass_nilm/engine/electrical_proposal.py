"""Build a draft topology from configured source lines and load names."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from .electrical import Diagram, Feed, Meter, Node, ProfileLink
from .known_loads import KnownLoad


@dataclass(frozen=True, slots=True)
class MeterSource:
    name: str
    technology: str = "unknown"
    smart_plug: bool = False
    mounting: str = "unknown"

    @property
    def resolved_mounting(self) -> str:
        if self.smart_plug:
            return "inline"
        return self.mounting

    @property
    def kind(self) -> str:
        if self.smart_plug:
            return "smart_plug"
        if self.resolved_mounting == "inline":
            return "inline_meter"
        return f"meter_{self.technology}" if self.technology != "unknown" else "meter_generic"


@dataclass(frozen=True, slots=True)
class ConfiguredProfile:
    id: str
    name: str
    dedicated: bool = False


@dataclass(frozen=True, slots=True)
class ConfiguredLine:
    id: str
    name: str
    meter: str
    submeters: tuple[str, ...] = ()
    profiles: tuple[ConfiguredProfile, ...] = ()
    known_loads: tuple[KnownLoad, ...] = ()


def _normalize(label: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", label.lower())
        if not unicodedata.combining(char)
    )


_LOAD_PATTERNS = {
    "hair_dryer": r"secador (?:de )?(?:pelo|cabello)|hair.?dryer",
    "air_conditioner": r"aire acondicionado|air.condition|climate\.",
    "dishwasher": r"lavavajillas|dishwasher",
    "washing_machine": r"lavadora|washing.machine|washer",
    "dryer": r"secadora|tumble.dryer|\bdryer\b",
    "water_heater": r"calentador|termo|water.heater|water.boiler",
    "combi_fridge": r"combi|fridge.freezer",
    "fridge": r"nevera|fridge|frigorifico|refrigerator",
    "freezer": r"congelador|freezer",
    "induction_hob": r"induccion|induction|vitro",
    "oven": r"horno|\boven\b",
    "microwave": r"microondas|microwave",
    "air_fryer": r"freidora|air.?fryer",
    "lighting": r"alumbrado|\bluz\b|\blights?\b|lighting",
    "network_rack": r"\bnas\b|\bserver\b|servidor|\brack\b",
    "water_treatment": r"filtro.*agua|descalcifica|osmosis|water.(?:filter|softener|treatment)",
    "tv": r"\btv\b|televisi",
    "ev_charger": r"cargador.*(?:coche|\bve\b)|\bev.charger\b",
}


def _load_type(name: str) -> str:
    name = _normalize(name.replace("_", " "))
    return next(
        (kind for kind, pattern in _LOAD_PATTERNS.items() if re.search(pattern, name)), "load"
    )


def _distribution_type(label: str) -> str | None:
    name = _normalize(label.replace("_", " ")).strip()
    if re.search(r"^p\d+\b|magnetotermico|breaker", name):
        return "breaker"
    if re.search(r"diferencial|\brcd\b|\bid\s*\d", name):
        return "rcd"
    if re.search(r"subcuadro|sub.?panel", name):
        return "subpanel"
    if re.search(r"\bp\d+\b", name):
        return "breaker"
    return None


def propose_diagram(
    lines: Sequence[ConfiguredLine],
    meter_sources: Mapping[str, MeterSource],
    entity_names: Mapping[str, str],
) -> tuple[Diagram, list[str]]:
    """Propose a forest and flag conflicting meter relationships for review."""
    nodes: list[Node] = []
    parents: dict[str, str] = {}
    meters: dict[str, Meter] = {}
    warnings: list[str] = []
    points: dict[str, Node] = {}
    submeters = {entity for line in lines for entity in line.submeters}

    def pin(entity: str, point: str) -> None:
        if entity in meters:
            return
        source = meter_sources.get(entity, MeterSource(entity_names.get(entity, entity)))
        meters[entity] = Meter(
            entity,
            point,
            technology=source.technology,
            kind=source.kind,
            name=source.name,
            mounting=source.resolved_mounting,
        )

    def connect(child: str, parent: str, label: str) -> None:
        if parents.get(child) == parent:
            return
        upstream = parent
        while upstream in parents and upstream != child:
            upstream = parents[upstream]
        if upstream == child or child in parents:
            if label not in warnings:
                warnings.append(label)
            return
        parents[child] = parent

    for line in lines:
        kind = _distribution_type(line.name) or (
            "rcd" if line.submeters and line.meter not in submeters else "breaker"
        )
        point = Node(f"line/{line.id}", kind, line.name, line_id=line.id)
        if line.meter in points:
            warnings.append(line.meter)
        else:
            points[line.meter] = point
            pin(line.meter, point.id)
        nodes.append(point)

    for line in lines:
        line_id = f"line/{line.id}"
        for entity in line.submeters:
            if entity not in points:
                source = meter_sources.get(entity, MeterSource(entity_names.get(entity, entity)))
                kind = _distribution_type(source.name)
                if kind is None:
                    kind = "breaker" if points[line.meter].type == "rcd" else source.kind
                point = Node(f"meter/{entity}", kind, source.name)
                points[entity] = point
                nodes.append(point)
                pin(entity, point.id)
            connect(points[entity].id, line_id, entity)
        for profile in line.profiles:
            point = Node(
                f"profile/{line.id}/{profile.id}",
                _load_type(profile.name),
                profile.name,
                profiles=(ProfileLink(line.id, profile.id),),
            )
            nodes.append(point)
            connect(point.id, line_id, profile.id)
            if (
                profile.dedicated
                and len(line.profiles) == 1
                and not (line.submeters or line.known_loads)
                and meters[line.meter].node_id == line_id
            ):
                meters[line.meter] = replace(meters[line.meter], node_id=point.id)
        for load in line.known_loads:
            name = entity_names.get(load.entity_id, load.entity_id)
            point = Node(
                f"known/{line.id}/{load.entity_id}",
                _load_type(f"{name} {load.entity_id}"),
                name,
                state_entity=load.entity_id,
            )
            nodes.append(point)
            connect(point.id, line_id, load.entity_id)

    feeds = tuple(Feed(parent, child) for child, parent in parents.items())
    return Diagram(tuple(nodes), feeds, tuple(meters.values())), warnings
