"""Exercise the electrical topology with a representative household."""

import json
from dataclasses import replace

import pytest

from custom_components.hass_nilm.engine.electrical import (
    Diagram,
    DiagramAnalysis,
    Feed,
    Meter,
    Node,
    ProfileEvidence,
    ProfileLink,
    infer_technology,
)
from custom_components.hass_nilm.engine.electrical_proposal import (
    ConfiguredLine,
    ConfiguredProfile,
    MeterSource,
    propose_diagram,
)
from custom_components.hass_nilm.engine.known_loads import KnownLoad


@pytest.fixture
def house() -> Diagram:
    id1 = ("p02", "p04", "p05", "p06", "p09", "p12")
    id2 = ("p01", "p03", "p07", "p08", "p10", "p11")
    panels = [
        Node("grid", "grid", "Red"),
        Node("icp", "main_switch", "ICP"),
        Node("surge", "surge_protector", "Sobretensiones"),
        Node("id1", "rcd", "ID1 piso y cocina", line_id="id1"),
        Node("id2", "rcd", "ID2 bajo y servicios", line_id="id2"),
        Node("solar_board", "subpanel", "Subcuadro inversor"),
        Node("trydan", "ev_charger", "Trydan"),
        Node("inverter", "inverter", "Inversor"),
        Node("pv", "solar_panels", "Placas"),
        Node("battery", "battery", "Batería"),
        Node("garage", "subpanel", "Subcuadro garaje"),
        Node("portable", "meter_wifi", "Shelly EM Gen1 portátil", x=38, y=-24, free=True),
    ]
    breaker_labels = {
        "p01": "Alumbrado bajo",
        "p02": "Alumbrado piso",
        "p03": "Potencia bajo",
        "p04": "Potencia cocina",
        "p05": "Lavavajillas",
        "p06": "Potencia piso",
        "p07": "Subcuadro garaje",
        "p08": "Potencia galería",
        "p09": "Inducción y horno",
        "p10": "Termo",
        "p11": "Barrera parking",
        "p12": "Auxiliar",
    }
    breakers = [
        Node(breaker, "breaker", f"{breaker.upper()} {name}", line_id=breaker)
        for breaker, name in breaker_labels.items()
    ]
    loads = [
        (
            "p04",
            Node(
                "combi",
                "combi_fridge",
                "Nevera combi",
                profiles=(
                    ProfileLink("p04", "combi"),
                    ProfileLink("p04", "desescarche"),
                ),
            ),
        ),
        ("p04", Node("micro", "microwave", "Microondas", profiles=(ProfileLink("p04", "micro"),))),
        ("p04", Node("fryer", "air_fryer", "Freidora", profiles=(ProfileLink("p04", "fryer"),))),
        ("p06", Node("fridge", "fridge", "Nevera piso")),
        ("p03", Node("freezer", "freezer", "Congelador")),
        ("p05", Node("dishwasher", "dishwasher", "Lavavajillas")),
        ("p05", Node("filter", "water_treatment", "Filtro de agua")),
        ("p08", Node("softener", "water_treatment", "Descalcificador")),
        ("p08", Node("washer", "washing_machine", "Lavadora")),
        ("garage", Node("server", "network_rack", "Servidor")),
        ("garage", Node("parking", "lighting", "Luz parking")),
    ]
    feeds = [
        Feed("grid", "icp"),
        Feed("icp", "surge"),
        Feed("surge", "id1"),
        Feed("surge", "id2"),
        Feed("surge", "solar_board"),
        Feed("solar_board", "trydan"),
        Feed("solar_board", "inverter"),
        Feed("pv", "inverter"),
        Feed("inverter", "battery"),
        Feed("p07", "garage"),
        *(Feed("id1", breaker) for breaker in id1),
        *(Feed("id2", breaker) for breaker in id2),
        *(Feed(parent, load.id) for parent, load in loads),
    ]
    meters = [
        Meter("sensor.shelly_em3_ch1", "id1", True, "wifi", "meter_wifi", "ID1 Shelly"),
        Meter("sensor.shelly_em3_ch0", "id2", True, "wifi", "meter_wifi", "ID2 Shelly"),
        *(
            Meter(f"sensor.tongou_{p}", p, False, "zigbee", "meter_zigbee", f"{p.upper()} Tongou")
            for p in (*id1, *id2)
        ),
        Meter("sensor.shelly_1pm", "p01", False, "wifi", "meter_wifi"),
        Meter("sensor.washer_plug", "washer", False, "zigbee", "smart_plug"),
        Meter("sensor.server_plug", "server", False, "zigbee", "smart_plug"),
        Meter("sensor.shelly_em1_portable", "portable", False, "wifi", "meter_wifi"),
    ]
    return Diagram(
        tuple([*panels, *breakers, *(load for _, load in loads)]), tuple(feeds), tuple(meters)
    )


def test_round_trip(house):
    assert Diagram.from_dict(json.loads(json.dumps(house.as_dict()))) == house
    assert Diagram.from_dict(Diagram().as_dict()) == Diagram()


@pytest.mark.parametrize(
    ("key", "changed", "error"),
    [
        ("version", 2, "unsupported_version"),
        ("version", True, "invalid_diagram"),
        ("nodes", [{"id": "p", "type": "breaker"}], "invalid_diagram"),
        ("nodes", [{"id": "p", "type": "breaker", "name": "P", "x": False}], "invalid_diagram"),
        ("nodes", [{"id": "p", "type": "breaker", "name": " "}], "invalid_node"),
        (
            "nodes",
            [{"id": "p", "type": "breaker", "name": "P", "icon": "javascript:x"}],
            "invalid_icon",
        ),
        (
            "nodes",
            [{"id": "p", "type": "breaker", "name": "P", "profiles": None}],
            "invalid_diagram",
        ),
    ],
)
def test_input_validation(key, changed, error):
    with pytest.raises(ValueError, match=error):
        Diagram.from_dict({**Diagram().as_dict(), key: changed})


def test_graph_rejects_bad_feeds_and_meters(house):
    with pytest.raises(ValueError, match="duplicate_node"):
        replace(house, nodes=(*house.nodes, house.nodes[0]))
    with pytest.raises(ValueError, match="feed_cycle"):
        replace(house, feeds=(*house.feeds, Feed("p04", "surge")))
    with pytest.raises(ValueError, match="invalid_feed"):
        replace(house, feeds=(*house.feeds, Feed("id2", "p04")))
    with pytest.raises(ValueError, match="invalid_feed"):
        replace(house, feeds=(*house.feeds, Feed("grid", "unknown")))
    with pytest.raises(ValueError, match="invalid_meter_point"):
        replace(house, meters=(*house.meters, Meter("sensor.grid", "grid", True)))
    with pytest.raises(ValueError, match="invalid_meter_entity"):
        replace(house, meters=(*house.meters, house.meters[0]))
    with pytest.raises(ValueError, match="profiles_need_load"):
        Diagram((Node("rcd", "rcd", "RCD", profiles=(ProfileLink("a", "b"),)),))


@pytest.mark.parametrize(
    ("platform", "identifiers", "kind"),
    [
        ("zha", [], "zigbee"),
        ("mqtt-zigbee2mqtt", [], "zigbee"),
        ("mqtt", ["mqtt:zigbee2mqtt_0x10"], "zigbee"),
        ("mqtt", ["mqtt:solar_assistant"], "unknown"),
        ("shelly", [], "wifi"),
        ("tuya-wifi", [], "wifi"),
        ("tuya", [], "unknown"),
    ],
)
def test_meter_inference(platform, identifiers, kind):
    assert infer_technology(platform, identifiers) == kind


def test_recommend_appliance_and_list_upstream_meters(house):
    result = DiagramAnalysis(house).recommend("combi")
    assert result["reason"] == "own_lead"
    assert result["placement"] == {
        "node_id": "combi",
        "name": "Nevera combi",
        "parent_name": "P04 Potencia cocina",
        "access": "unknown",
        "other_loads": [],
    }
    breaker, differential = result["existing"]
    assert breaker["name"] == "P04 Tongou"
    assert breaker["other_loads"] == ["Microondas", "Freidora"]
    assert differential["name"] == "ID1 Shelly"
    assert "Nevera piso" in differential["other_loads"]
    assert "Congelador" not in differential["other_loads"]
    assert "Nevera combi" not in differential["other_loads"]


def test_recommend_dedicated_existing_meter(house):
    result = DiagramAnalysis(house).recommend("washer")
    assert result["reason"] == "dedicated_meter"
    assert result["dedicated"]["entity_id"] == "sensor.washer_plug"
    assert not result["placement"]
    assert [meter["node_id"] for meter in result["existing"]] == ["washer", "p08", "id2"]


def test_recommend_smallest_available_unmetered_subtree(house):
    nodes = tuple(
        replace(node, clamp_access="unavailable") if node.id == "parking" else node
        for node in house.nodes
    )
    result = DiagramAnalysis(replace(house, nodes=nodes)).recommend("parking")
    assert result["reason"] == "smallest_branch"
    assert result["placement"]["node_id"] == "garage"
    assert result["placement"]["other_loads"] == ["Servidor"]
    nodes = tuple(replace(node, clamp_access="unavailable") for node in house.nodes)
    result = DiagramAnalysis(replace(house, nodes=nodes)).recommend("parking")
    assert result["reason"] == "no_point"
    with pytest.raises(ValueError, match="unknown_appliance"):
        DiagramAnalysis(house).recommend("p07")


def test_suggestions_use_evidence_and_common_meter(house):
    evidence = {
        ProfileLink("p04", "combi"): ProfileEvidence((100, 200), 50, 9),
        ProfileLink("p04", "desescarche"): ProfileEvidence((150, 300), 100, 2),
        ProfileLink("p04", "micro"): ProfileEvidence((900, 1400), observed_cycles=20),
        ProfileLink("p04", "fryer"): ProfileEvidence((1400, 1700), observed_cycles=20),
    }
    results = {
        item["node_id"]: item["triggers"] for item in DiagramAnalysis(house, evidence).suggestions()
    }
    assert results == {
        "combi": ["low_confirmation", "few_cycles"],
        "micro": ["overlap"],
        "fryer": ["overlap"],
    }
    assert DiagramAnalysis(house).suggestions() == []


def test_proposal_preserves_two_meter_levels_profiles_and_known_loads():
    lines = [
        ConfiguredLine("id2", "ID2 bajo", "sensor.shelly", ("sensor.p03", "sensor.p08")),
        ConfiguredLine(
            "p03",
            "P03 Potencia bajo",
            "sensor.p03",
            profiles=(ConfiguredProfile("freezer", "Congelador"),),
        ),
        ConfiguredLine(
            "p08",
            "P08 Potencia galería",
            "sensor.p08",
            ("sensor.washer",),
            known_loads=(KnownLoad("switch.softener", 24),),
        ),
    ]
    sources = {
        "sensor.shelly": MeterSource("Shelly EM", "wifi"),
        "sensor.p03": MeterSource("Tongou", "zigbee"),
        "sensor.p08": MeterSource("Tongou galería", "zigbee"),
        "sensor.washer": MeterSource("Enchufe lavadora", "zigbee", True),
    }
    diagram, warnings = propose_diagram(lines, sources, {"switch.softener": "Descalcificador"})
    assert warnings == []
    assert diagram.feeds == (
        Feed("line/id2", "line/p03"),
        Feed("line/id2", "line/p08"),
        Feed("line/p03", "profile/p03/freezer"),
        Feed("line/p08", "meter/sensor.washer"),
        Feed("line/p08", "known/p08/switch.softener"),
    )
    nodes = {node.id: node for node in diagram.nodes}
    assert nodes["line/id2"].type == "rcd"
    assert nodes["line/p03"].type == "breaker"
    assert nodes["profile/p03/freezer"].profiles == (ProfileLink("p03", "freezer"),)
    assert nodes["profile/p03/freezer"].type == "freezer"
    assert nodes["known/p08/switch.softener"].type == "water_treatment"
    assert nodes["meter/sensor.washer"].type == "smart_plug"
    assert {meter.entity_id: meter.technology for meter in diagram.meters} == {
        entity: source.technology for entity, source in sources.items()
    }


def test_proposal_flags_conflicting_ancestry_and_pins_dedicated_meter():
    lines = [
        ConfiguredLine("a", "A", "sensor.a", ("sensor.b",)),
        ConfiguredLine("b", "B", "sensor.b", ("sensor.a",)),
        ConfiguredLine("c", "C", "sensor.c", ("sensor.b",)),
        ConfiguredLine("d", "D", "sensor.d", profiles=(ConfiguredProfile("tv", "TV", True),)),
        ConfiguredLine("dup", "Duplicate", "sensor.d"),
    ]
    diagram, warnings = propose_diagram(lines, {}, {})
    assert warnings == ["sensor.d", "sensor.a", "sensor.b"]
    assert Feed("line/a", "line/b") in diagram.feeds
    meter = next(meter for meter in diagram.meters if meter.entity_id == "sensor.d")
    assert meter.node_id == "profile/d/tv"


def test_proposal_distinguishes_a_breaker_from_the_subpanel_it_feeds():
    lines = [
        ConfiguredLine("p07", "P07 Subcuadro garaje", "sensor.p07", ("sensor.garage",)),
        ConfiguredLine("garage", "Subcuadro garaje", "sensor.garage"),
    ]
    diagram, warnings = propose_diagram(lines, {}, {})
    assert warnings == []
    assert [node.type for node in diagram.nodes] == ["breaker", "subpanel"]
    assert diagram.feeds == (Feed("line/p07", "line/garage"),)


def test_surge_protector_and_inverter_allow_multiple_inputs():
    diagram = Diagram(
        nodes=(
            Node("icp", "main_switch", "ICP"),
            Node("pv", "solar_panels", "Placas"),
            Node("rcd_fv", "rcd", "Diferencial FV"),
            Node("surge", "surge_protector", "Protector"),
            Node("inv", "inverter", "Inversor"),
            Node("bus", "junction", "Derivación FV/VE"),
        ),
        feeds=(
            Feed("icp", "surge"),
            Feed("rcd_fv", "surge"),
            Feed("pv", "inv"),
            Feed("rcd_fv", "inv"),
            Feed("icp", "bus"),
            Feed("rcd_fv", "bus"),
        ),
    )
    assert len(diagram.feeds) == 6
    with pytest.raises(ValueError, match="invalid_feed"):
        Diagram(
            nodes=(
                Node("a", "rcd", "A"),
                Node("b", "rcd", "B"),
                Node("c", "breaker", "C"),
            ),
            feeds=(Feed("a", "c"), Feed("b", "c")),
        )
    with pytest.raises(ValueError, match="invalid_feed"):
        Diagram(
            nodes=(Node("inv", "inverter", "Inv"), Node("pv", "solar_panels", "Placas")),
            feeds=(Feed("inv", "pv"),),
        )


def test_surge_protector_allows_multiple_inputs_and_detects_cycles():
    nodes = (
        Node("grid", "grid", "Red"),
        Node("icp", "main_switch", "ICP"),
        Node("inv", "inverter", "Inversor"),
        Node("surge", "surge_protector", "Sobretensiones"),
        Node("p01", "breaker", "P01"),
        Node("pow", "inline_meter", "Sonoff POW"),
        Node("oven", "oven", "Horno"),
    )
    feeds = (
        Feed("grid", "icp"),
        Feed("icp", "surge"),
        Feed("inv", "surge"),
        Feed("surge", "p01"),
        Feed("p01", "pow"),
        Feed("pow", "oven"),
    )
    meters = (
        Meter(
            "sensor.icp_surge",
            "surge",
            True,
            "wifi",
            "meter_generic",
            "Pinza ICP",
            "icp",
            "clamp",
        ),
        Meter("sensor.pow", "pow", False, "wifi", "inline_meter", "Sonoff POW", "", "inline"),
    )
    diagram = Diagram(nodes, feeds, meters)
    assert Diagram.from_dict(json.loads(json.dumps(diagram.as_dict()))) == diagram

    with pytest.raises(ValueError, match="feed_cycle"):
        replace(diagram, feeds=(*feeds, Feed("oven", "surge")))
    with pytest.raises(ValueError, match="feed_cycle"):
        replace(diagram, feeds=(*feeds, Feed("surge", "surge")))
    with pytest.raises(ValueError, match="invalid_feed"):
        replace(diagram, feeds=(*feeds, Feed("inv", "p01")))
    legacy = replace(diagram, meters=(Meter("sensor.legacy", "surge", True),))
    assert Diagram.from_dict(legacy.as_dict()) == legacy
    with pytest.raises(ValueError, match="invalid_meter_point"):
        replace(diagram, meters=(Meter("sensor.invalid", "surge", True, parent_id="grid"),))
    with pytest.raises(ValueError, match="invalid_meter_type"):
        replace(
            diagram,
            meters=(
                Meter(
                    "sensor.bad_mount",
                    "surge",
                    True,
                    "wifi",
                    "meter_generic",
                    "",
                    "icp",
                    "inline",
                ),
            ),
        )


def test_converging_paths_deduplicate_reachable_meters_and_loads():
    nodes = (
        Node("grid", "grid", "Red"),
        Node("main", "main_switch", "ICP"),
        Node("backup", "inverter", "Inversor"),
        Node("surge", "surge_protector", "Sobretensiones"),
        Node("p01", "breaker", "P01"),
        Node("oven", "oven", "Horno", profiles=(ProfileLink("p01", "oven"),)),
        Node("hob", "induction_hob", "Inducción", profiles=(ProfileLink("p01", "hob"),)),
    )
    feeds = (
        Feed("grid", "main"),
        Feed("grid", "backup"),
        Feed("main", "surge"),
        Feed("backup", "surge"),
        Feed("surge", "p01"),
        Feed("p01", "oven"),
        Feed("p01", "hob"),
    )
    meters = (Meter("sensor.grid_clamp", "grid", False, "zigbee", "meter_generic", "Pinza red"),)
    diagram = Diagram(nodes, feeds, meters)
    evidence = {
        ProfileLink("p01", "oven"): ProfileEvidence((1000, 2000), observed_cycles=20),
        ProfileLink("p01", "hob"): ProfileEvidence((1500, 2500), observed_cycles=20),
    }
    advice = DiagramAnalysis(diagram, evidence).recommend("oven")
    assert [m["entity_id"] for m in advice["existing"]] == ["sensor.grid_clamp"]
    assert advice["existing"][0]["other_loads"] == ["Inducción"]
    assert advice["placement"]["node_id"] == "oven"
    suggestions = DiagramAnalysis(diagram, evidence).suggestions()
    assert {item["node_id"]: item["triggers"] for item in suggestions} == {
        "oven": ["overlap"],
        "hob": ["overlap"],
    }


def test_technology_does_not_infer_ambiguous_mounting():
    zigbee_unknown = MeterSource("Medidor Zigbee", "zigbee")
    wifi_unknown = MeterSource("Medidor WiFi", "wifi")
    plug = MeterSource("Enchufe lavadora", "zigbee", smart_plug=True)
    assert zigbee_unknown.resolved_mounting == "unknown"
    assert wifi_unknown.resolved_mounting == "unknown"
    assert plug.resolved_mounting == "inline"
    assert plug.kind == "smart_plug"


def test_v1_json_compatibility_and_full_round_trip():
    legacy_v1 = {
        "version": 1,
        "nodes": [
            {"id": "grid", "type": "grid", "name": "Red"},
            {"id": "p01", "type": "breaker", "name": "P01", "line_id": "line_1"},
            {"id": "m1", "type": "meter_wifi", "name": "Shelly", "free": True, "x": 10, "y": 20},
            {
                "id": "oven",
                "type": "oven",
                "name": "Horno",
                "profiles": [{"line_id": "line_1", "appliance_id": "oven"}],
                "state_entity": "binary_sensor.oven",
            },
        ],
        "feeds": [
            {"parent": "grid", "child": "p01"},
            {"parent": "p01", "child": "oven"},
        ],
        "meters": [
            {
                "entity_id": "sensor.p01_clamp",
                "node_id": "p01",
                "on_feed": True,
                "technology": "wifi",
                "kind": "meter_wifi",
                "name": "Pinza P01",
            },
            {
                "entity_id": "sensor.m1",
                "node_id": "m1",
                "on_feed": False,
                "technology": "wifi",
                "kind": "meter_wifi",
                "name": "Shelly",
            },
        ],
    }
    parsed_legacy = Diagram.from_dict(legacy_v1)
    assert parsed_legacy.meters[0].parent_id == ""
    assert parsed_legacy.meters[0].mounting == "unknown"
    assert Diagram.from_dict(json.loads(json.dumps(parsed_legacy.as_dict()))) == parsed_legacy

    modern_v1 = Diagram(
        nodes=(
            Node("grid", "grid", "Red"),
            Node("icp", "main_switch", "ICP"),
            Node("inv", "inverter", "Inversor"),
            Node("surge", "surge_protector", "Sobretensiones"),
            Node("pow", "inline_meter", "Sonoff POW", line_id="line_pow"),
            Node("plug", "smart_plug", "Enchufe"),
            Node(
                "oven",
                "oven",
                "Horno",
                profiles=(ProfileLink("line_pow", "oven"),),
                state_entity="binary_sensor.oven",
            ),
        ),
        feeds=(
            Feed("grid", "icp"),
            Feed("icp", "surge"),
            Feed("inv", "surge"),
            Feed("surge", "pow"),
            Feed("pow", "plug"),
            Feed("plug", "oven"),
        ),
        meters=(
            Meter(
                "sensor.icp_clamp",
                "surge",
                True,
                "wifi",
                "meter_generic",
                "Pinza ICP",
                "icp",
                "clamp",
            ),
            Meter(
                "sensor.inv_clamp",
                "surge",
                True,
                "zigbee",
                "meter_generic",
                "Pinza Inversor",
                "inv",
                "clamp",
            ),
            Meter("sensor.pow", "pow", False, "wifi", "inline_meter", "Sonoff POW", "", "inline"),
            Meter("sensor.plug", "plug", False, "zigbee", "smart_plug", "Enchufe", "", "inline"),
        ),
    )
    exported = json.loads(json.dumps(modern_v1.as_dict()))
    assert exported["version"] == 1
    reimported = Diagram.from_dict(exported)
    assert reimported == modern_v1


def test_derive_line_inputs_virtual_meter_for_sole_unmetered_circuit():
    diagram = Diagram(
        nodes=(
            Node("id1", "rcd", "ID1 - Piso y cocina"),
            Node("p04", "breaker", "P04 - Potencia cocina"),
            Node("p06", "breaker", "P06 - Potencia piso"),
            Node("p12", "breaker", "P12 - Auxiliar"),
        ),
        feeds=(
            Feed("id1", "p04"),
            Feed("id1", "p06"),
            Feed("id1", "p12"),
        ),
        meters=(
            Meter("sensor.id1", "id1", False, "wifi", "meter_generic", "ID1"),
            Meter("sensor.p04", "p04", False, "zigbee", "inline_meter", "P04"),
            Meter("sensor.p06", "p06", False, "zigbee", "inline_meter", "P06"),
        ),
    )
    analysis = DiagramAnalysis(diagram)
    derived = analysis.derive_line_inputs("id1", "sensor.id1")
    assert derived is not None
    assert derived["submeter_entities"] == ["sensor.p04", "sensor.p06"]
    assert derived["virtual_meter"] == {"node_id": "p12", "name": "P12 - Auxiliar"}

    # With a second unmetered circuit, attribution is ambiguous -> no virtual meter.
    ambiguous = Diagram(
        nodes=(*diagram.nodes, Node("p13", "breaker", "P13 - Otro")),
        feeds=(*diagram.feeds, Feed("id1", "p13")),
        meters=diagram.meters,
    )
    derived_amb = DiagramAnalysis(ambiguous).derive_line_inputs("id1", "sensor.id1")
    assert derived_amb is not None
    assert derived_amb["virtual_meter"] is None
