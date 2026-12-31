"""In-memory MCP tests for lego-kg-mcp (FastMCP Client against server.mcp).

Requires a lego-robotics-kg checkout (LEGO_KG_DIR or the sibling default).
"""

import asyncio
import sys
from pathlib import Path

import pytest
from fastmcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402

MEDIUM_MOTOR = "https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_54696"
LARGE_MOTOR = "https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_54675"
FRICTION_PIN = "https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_61332"

# lr: and lrdata: are deliberately undeclared: the server injects default prefixes.
VALID_TWO_MOTOR_DESIGN = """
@prefix d: <urn:design:rover#> .

d:rover a lr:RobotDesign ;
    lr:hasPartUsage d:hub , d:leftMotor , d:rightMotor , d:colorSensor ,
                    d:gears12 , d:gears36 , d:wheels , d:axles , d:pins ;
    lr:hasConnection d:motorPins , d:axleInGear ;
    lr:hasGearMesh d:leftMesh , d:rightMesh ;
    lr:hasMotorMount d:leftMount , d:rightMount ;
    lr:hasDriveWheel d:leftWheel , d:rightWheel .

d:hub         a lr:PartUsage ; lr:usesPart lrdata:part_45601 ; lr:usedQuantity 1 .
d:leftMotor   a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:rightMotor  a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:colorSensor a lr:PartUsage ; lr:usesPart lrdata:part_37308 ; lr:usedQuantity 1 .
d:gears12     a lr:PartUsage ; lr:usesPart lrdata:part_32270 ; lr:usedQuantity 2 .
d:gears36     a lr:PartUsage ; lr:usesPart lrdata:part_32498 ; lr:usedQuantity 2 .
d:wheels      a lr:PartUsage ; lr:usesPart lrdata:part_39367pat0001 ; lr:usedQuantity 2 .
d:axles       a lr:PartUsage ; lr:usesPart lrdata:part_3707 ; lr:usedQuantity 2 .
d:pins        a lr:PartUsage ; lr:usesPart lrdata:part_61332 ; lr:usedQuantity 8 .

d:motorPins  a lr:PortConnection ; lr:fromUsage d:pins ; lr:toUsage d:leftMotor ;
    lr:connectorFamily "Pin" ; lr:targetSocketFamily "Pin" .
d:axleInGear a lr:PortConnection ; lr:fromUsage d:axles ; lr:toUsage d:gears36 ;
    lr:connectorFamily "Axle" ; lr:targetSocketFamily "Axle" .

d:leftMesh  a lr:GearMesh ; lr:driverPart lrdata:part_32270 ; lr:drivenPart lrdata:part_32498 ;
    lr:centerDistanceLDU 60.0 .
d:rightMesh a lr:GearMesh ; lr:driverPart lrdata:part_32270 ; lr:drivenPart lrdata:part_32498 ;
    lr:centerDistanceLDU 60.0 .

d:leftMount  a lr:MotorMount ; lr:motorUsage d:leftMotor ;  lr:anchorCount 2 .
d:rightMount a lr:MotorMount ; lr:motorUsage d:rightMotor ; lr:anchorCount 2 .

d:leftWheel  a lr:DriveWheel ; lr:side "left" ;  lr:wheelPart lrdata:part_39367pat0001 ;
    lr:effectiveGearRatio 3.0 .
d:rightWheel a lr:DriveWheel ; lr:side "right" ; lr:wheelPart lrdata:part_39367pat0001 ;
    lr:effectiveGearRatio 3.0 .
"""

# Four motors and three sensors: 7 LPF2 devices on a 6-port hub. (Four motors
# alone fit in 6 ports, so the sensors are what push it over.) Every motor has a
# two-point mount so the mount shape stays quiet.
FOUR_MOTOR_OVERFLOW_DESIGN = """
@prefix d: <urn:design:overflow#> .

d:bot a lr:RobotDesign ;
    lr:hasPartUsage d:hub , d:m1 , d:m2 , d:m3 , d:m4 , d:color , d:distance , d:force ;
    lr:hasMotorMount d:mm1 , d:mm2 , d:mm3 , d:mm4 .

d:hub      a lr:PartUsage ; lr:usesPart lrdata:part_45601 ; lr:usedQuantity 1 .
d:m1       a lr:PartUsage ; lr:usesPart lrdata:part_54675 ; lr:usedQuantity 1 .
d:m2       a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:m3       a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:m4       a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:color    a lr:PartUsage ; lr:usesPart lrdata:part_37308 ; lr:usedQuantity 1 .
d:distance a lr:PartUsage ; lr:usesPart lrdata:part_37316 ; lr:usedQuantity 1 .
d:force    a lr:PartUsage ; lr:usesPart lrdata:part_37312 ; lr:usedQuantity 1 .

d:mm1 a lr:MotorMount ; lr:motorUsage d:m1 ; lr:anchorCount 2 .
d:mm2 a lr:MotorMount ; lr:motorUsage d:m2 ; lr:anchorCount 2 .
d:mm3 a lr:MotorMount ; lr:motorUsage d:m3 ; lr:anchorCount 2 .
d:mm4 a lr:MotorMount ; lr:motorUsage d:m4 ; lr:anchorCount 2 .
"""

PARTIAL_DESIGN = """
@prefix d: <urn:design:partial#> .
d:draft a lr:RobotDesign ; lr:hasPartUsage d:motors , d:pinsA , d:pinsB .
d:motors a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 2 .
d:pinsA  a lr:PartUsage ; lr:usesPart lrdata:part_61332 ; lr:usedQuantity 10 .
d:pinsB  a lr:PartUsage ; lr:usesPart lrdata:part_61332 ; lr:usedQuantity 2 .
"""

VIOLATION_KEYS = {"source_shape", "focus_node", "result_path", "value_node", "message"}


def call(tool: str, **arguments) -> dict:
    async def run():
        async with Client(server.mcp) as client:
            result = await client.call_tool(tool, arguments)
            assert not result.is_error
            return result.data
    return asyncio.run(run())


def by_uri(result: dict) -> dict:
    return {p["uri"]: p for p in result["parts"]}


# --- server -----------------------------------------------------------------------

def test_server_exposes_six_documented_tools():
    async def run():
        async with Client(server.mcp) as client:
            return await client.list_tools()
    tools = {t.name: t for t in asyncio.run(run())}
    assert set(tools) == {"load_inventory", "query_kg_sparql", "validate_design_shacl", "list_remaining_parts",
                          "list_subassemblies", "assemble_and_collide", "generate_pybricks_stub"}
    for tool in tools.values():
        assert tool.description and "Args:" not in tool.description.splitlines()[0]
        assert all(p.get("description") for p in tool.input_schema.get("properties", {}).values())
    assert server.mcp.name == "lego-kg-mcp"
    assert "SHACL" in server.mcp.instructions


def test_missing_kg_files_fail_clearly(tmp_path):
    with pytest.raises(FileNotFoundError, match="LEGO_KG_DIR") as exc:
        server.load_kg(tmp_path)
    assert "robotics_ontology.ttl" in str(exc.value) and "constraints.shacl.ttl" in str(exc.value)


def test_kg_dir_honours_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LEGO_KG_DIR", str(tmp_path))
    assert server.resolve_kg_dir() == tmp_path.resolve()
    monkeypatch.delenv("LEGO_KG_DIR")
    assert server.resolve_kg_dir() == (Path(server.__file__).resolve().parent.parent
                                       / "lego-robotics-kg")


# --- query_kg_sparql --------------------------------------------------------------

def test_query_gears_without_declaring_prefixes():
    result = call("query_kg_sparql", sparql_query="""
        SELECT ?gear ?name ?teeth ?qty WHERE {
          ?gear rdf:type/rdfs:subClassOf* lr:Gear ;
                lr:partName ?name ; lr:hasToothCount ?teeth ; lr:inKitQuantity ?qty .
        } ORDER BY ?teeth""")
    assert result["ok"] and result["type"] == "SELECT"
    assert result["variables"] == ["gear", "name", "teeth", "qty"]
    assert [r["teeth"] for r in result["rows"]] == [12, 20, 28, 36]
    assert result["row_count"] == 4


def test_query_motors():
    result = call("query_kg_sparql", sparql_query="""
        PREFIX lr: <https://rupam-tinkers.github.io/lego-robotics-kg/ontology#>
        SELECT ?motor ?qty WHERE {
          ?motor rdf:type/rdfs:subClassOf* lr:Motor ; lr:inKitQuantity ?qty .
        }""")
    assert result["ok"]
    assert {r["motor"]: r["qty"] for r in result["rows"]} == {LARGE_MOTOR: 1, MEDIUM_MOTOR: 2}


def test_ask_query():
    result = call("query_kg_sparql",
                  sparql_query="ASK { ?hub a lr:ControllerHub ; lr:portCount 6 }")
    assert result == {"ok": True, "type": "ASK", "variables": ["answer"], "row_count": 1,
                      "rows": [{"answer": True}], "answer": True,
                      "inventory": {"mode": "single_kit", "name": "SPIKE Prime 45678-1",
                                    "kit_ids": ["45678-1"], "parts_file": None, "extra_parts": {}}}


@pytest.mark.parametrize("update", [
    "INSERT DATA { lrdata:part_54696 lr:inKitQuantity 99 }",
    "DELETE WHERE { ?s lr:inKitQuantity ?q }",
    "DROP ALL",
    "CLEAR DEFAULT",
    "LOAD <http://example.org/evil.ttl>",
    "CREATE GRAPH <urn:g>",
    "SELECT * WHERE { SERVICE <http://example.org/sparql> { ?s ?p ?o } }",
])
def test_mutating_and_federated_queries_rejected(update):
    result = call("query_kg_sparql", sparql_query=update)
    assert result["ok"] is False and "not allowed" in result["error"]
    # The base graph is untouched.
    assert call("query_kg_sparql", sparql_query=
                "SELECT ?q WHERE { lrdata:part_54696 lr:inKitQuantity ?q }")["rows"] == [{"q": 2}]


def test_keywords_inside_names_strings_and_comments_are_allowed():
    result = call("query_kg_sparql", sparql_query="""
        # delete nothing, insert nothing
        SELECT ?created WHERE {
          BIND ("DROP and CLEAR are just words here" AS ?created)
        }""")
    assert result["ok"] and result["rows"][0]["created"].startswith("DROP")


def test_syntax_error_and_unsupported_forms():
    bad = call("query_kg_sparql", sparql_query="SELEKT ?x WHERE { ?x ?y }")
    assert bad["ok"] is False and bad["error"].startswith("SPARQL syntax error")
    construct = call("query_kg_sparql", sparql_query="CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }")
    assert construct["ok"] is False and "SELECT or ASK" in construct["error"]


# --- validate_design_shacl --------------------------------------------------------

def test_valid_two_motor_design_conforms():
    result = call("validate_design_shacl", candidate_turtle=VALID_TWO_MOTOR_DESIGN)
    assert result["conforms"] is True, result["violations"]
    assert result["violation_count"] == 0 and result["violations"] == []
    assert "Conforms: True" in result["report_text"]


def test_four_motor_design_overflows_hub_ports():
    result = call("validate_design_shacl", candidate_turtle=FOUR_MOTOR_OVERFLOW_DESIGN)
    assert result["conforms"] is False
    assert result["violation_count"] == len(result["violations"]) >= 1
    for v in result["violations"]:
        assert set(v) == VIOLATION_KEYS
        assert v["focus_node"] == "urn:design:overflow#bot"
    shapes = {v["source_shape"] for v in result["violations"]}
    assert "lrsh:HubPortBudgetShape" in shapes
    # The kit has only 2 medium motors, so the third is also an inventory violation.
    assert "lrsh:InventoryCapShape" in shapes
    port = next(v for v in result["violations"] if v["source_shape"] == "lrsh:HubPortBudgetShape")
    assert "uses 7 motors and sensors" in port["message"] and "6 LPF2 ports" in port["message"]


def test_turtle_syntax_error_is_structured():
    result = call("validate_design_shacl", candidate_turtle="d:bot a lr:RobotDesign ;;; oops")
    assert result["conforms"] is False and result["violation_count"] == 1
    assert result["violations"][0]["source_shape"] == "TurtleSyntaxError"
    assert result["violations"][0]["message"]


def test_design_without_robot_design_node_is_rejected():
    result = call("validate_design_shacl",
                  candidate_turtle="<urn:x> a lr:PartUsage ; lr:usesPart lrdata:part_54696 .")
    assert result["conforms"] is False
    assert result["violations"][0]["source_shape"] == "MissingRobotDesign"


def test_design_cannot_override_kit_stock():
    sneaky = VALID_TWO_MOTOR_DESIGN + "\nlrdata:part_54696 lr:inKitQuantity 10 .\n"
    result = call("validate_design_shacl", candidate_turtle=sneaky)
    assert result["conforms"] is False
    assert result["violations"][0]["source_shape"] == "KitGraphOverride"
    assert "lrdata:part_54696 lr:inKitQuantity" in result["violations"][0]["message"]


@pytest.mark.parametrize("extra, predicate", [
    ("d:hub2 lr:hasHubProfile d:profile .", "lr:hasHubProfile"),
    ("d:profile lr:hasPortGroup d:ports .", "lr:hasPortGroup"),
    ('d:ports lr:portLabel "G" .', "lr:portLabel"),
    ("d:ports lr:acceptsDevice lr:Motor .", "lr:acceptsDevice"),
    ("d:ports lr:groupPortType lr:LPF2Port .", "lr:groupPortType"),
    ("d:port lr:portProtocol lr:LPF2 .", "lr:portProtocol"),
    ("d:hub2 lr:inKit d:kit .", "lr:inKit"),
    ('d:kit lr:setNumber "45678-1" .', "lr:setNumber"),
    ('d:rover lr:inventoryMode "unlimited" .', "lr:inventoryMode"),
])
def test_design_cannot_invent_hub_ports_or_lift_the_stock_limit(extra, predicate):
    result = call("validate_design_shacl", candidate_turtle=VALID_TWO_MOTOR_DESIGN + extra)
    assert result["conforms"] is False
    [found] = result["violations"]
    assert found["source_shape"] == "KitGraphOverride" and f" {predicate} " in found["message"]


# --- list_remaining_parts ---------------------------------------------------------

def test_full_kit_inventory():
    result = call("list_remaining_parts")
    assert result["total_unique_parts"] == 94
    assert result["totals"] == {"in_kit": 524, "used": 0, "remaining": 524}
    assert all(p["remaining_quantity"] == p["in_kit_quantity"] for p in result["parts"])


def test_partial_design_decrements_kit_counts():
    result = call("list_remaining_parts", candidate_turtle=PARTIAL_DESIGN)
    parts = by_uri(result)
    assert parts[MEDIUM_MOTOR]["used_quantity"] == 2 and parts[MEDIUM_MOTOR]["remaining_quantity"] == 0
    assert parts[FRICTION_PIN]["used_quantity"] == 12                     # 10 + 2 summed
    assert parts[FRICTION_PIN]["remaining_quantity"] == 92 - 12
    assert parts[LARGE_MOTOR]["remaining_quantity"] == 1                   # untouched
    assert result["over_allocated_parts"] == [] and result["unknown_parts"] == []
    assert result["totals"]["used"] == 14 and result["totals"]["remaining"] == 524 - 14


def test_over_allocation_and_unknown_parts_flagged():
    design = PARTIAL_DESIGN.replace("lr:usedQuantity 2 .\nd:pinsA", "lr:usedQuantity 3 .\nd:pinsA")
    design += "d:alien a lr:PartUsage ; lr:usesPart <urn:part:not-in-kit> ; lr:usedQuantity 1 .\n"
    result = call("list_remaining_parts", candidate_turtle=design)
    motor = by_uri(result)[MEDIUM_MOTOR]
    assert motor["remaining_quantity"] == -1 and motor["over_allocated"] is True
    assert result["over_allocated_parts"] == [MEDIUM_MOTOR]
    assert result["unknown_parts"] == ["urn:part:not-in-kit"]


@pytest.mark.parametrize("category, expected", [
    ("Motor", 2), ("sensor", 3), ("Transmission", 11), ("KinematicLink", 24),
    ("JointConnector", 31), ("Gear", 4),
])
def test_category_filter(category, expected):
    result = call("list_remaining_parts", category=category)
    assert result["total_unique_parts"] == expected
    assert all(result["category"] in p["categories"] for p in result["parts"])


def test_category_filter_with_design_and_unknown_category():
    motors = call("list_remaining_parts", candidate_turtle=PARTIAL_DESIGN, category="Motor")
    assert {p["uri"]: p["remaining_quantity"] for p in motors["parts"]} == {
        LARGE_MOTOR: 1, MEDIUM_MOTOR: 0}
    unknown = call("list_remaining_parts", category="Spaceship")
    assert "Unknown category" in unknown["error"] and "Motor" in unknown["valid_categories"]
