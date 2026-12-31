"""Tests for load_inventory: which parts the designs may use, and what every tool does with them."""

import zipfile

import pytest
from rdflib.compare import to_isomorphic

import server
from inventory import InventoryError, read_parts_file
from test_mcp_server import VALID_TWO_MOTOR_DESIGN, by_uri, call

SPIKE = "https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#"
EV3 = "https://rupam-tinkers.github.io/lego-robotics-kg/data/31313-1#"
STOCK, PORTS = "lrsh:InventoryCapShape", "lrsh:HubPortBudgetShape"
PLUGS, ANCHORS = "lrsh:ProtocolCompatibilityShape", "lrsh:MotorDualAnchorShape"

HEADER = f"@prefix d: <urn:design:t#> .\n@prefix s: <{SPIKE}> .\n@prefix e: <{EV3}> .\nd:bot a lr:RobotDesign .\n"
SPIKE_HUB, SPIKE_MOTOR, SPIKE_SENSOR = "s:part_45601", "s:part_54696", "s:part_37308"
EV3_HUB, EV3_MOTOR, EV3_SENSOR = "e:part_95646c01", "e:part_95658", "e:part_95648"


def design(*parts: tuple[str, int], anchors: int = 2) -> str:
    return HEADER + "".join(
        f"d:bot lr:hasPartUsage d:u{i} ; lr:hasMotorMount d:m{i} .\n"
        f"d:u{i} a lr:PartUsage ; lr:usesPart {part} ; lr:usedQuantity {quantity} .\n"
        f"d:m{i} a lr:MotorMount ; lr:motorUsage d:u{i} ; lr:anchorCount {anchors} .\n"
        for i, (part, quantity) in enumerate(parts))


def check(*parts, **kwargs) -> dict[str, list[str]]:
    """{source_shape: messages} for a design with these parts."""
    result = call("validate_design_shacl", candidate_turtle=design(*parts, **kwargs))
    found: dict = {}
    for v in result["violations"]:
        found.setdefault(v["source_shape"], []).append(v["message"])
    assert result["conforms"] is (not found)
    return found


def load(mode: str, *kit_ids: str, **kwargs) -> dict:
    result = call("load_inventory", mode=mode, kit_ids=list(kit_ids), **kwargs)
    assert result["ok"], result
    return result


# --- choosing ---------------------------------------------------------------------

def test_without_a_mode_the_inventory_is_only_shown():
    result = call("load_inventory")
    assert result["ok"] and result["inventory"]["name"] == "SPIKE Prime 45678-1"
    assert (result["unique_parts"], result["pieces"]) == (94, 524)
    kits = {k["kit_id"]: (k["name"], k["unique_parts"], k["pieces"]) for k in result["available_kits"]}
    assert kits["45678-1"] == ("SPIKE Prime 45678-1", 94, 524)
    assert kits["31313-1"] == ("MINDSTORMS EV3 31313-1", 101, 601)


@pytest.mark.parametrize("tool, arguments", [
    ("query_kg_sparql", {"sparql_query": "ASK { ?s ?p ?o }"}),
    ("validate_design_shacl", {"candidate_turtle": VALID_TWO_MOTOR_DESIGN}),
    ("list_remaining_parts", {}),
    ("assemble_and_collide", {"base_module": "DriveBase_2Wheel", "attachments": []}),
])
def test_tools_ask_for_the_sets_first(monkeypatch, tool, arguments):
    monkeypatch.setattr(server, "ACTIVE", None)
    result = call(tool, **arguments)
    if tool == "assemble_and_collide" and server.assembler is None:
        pytest.skip("bricknet / brickagent not installed")
    assert not result.get("ok") and not result.get("conforms") and not result.get("parts")
    text = str(result)
    assert "ask the user which LEGO set or sets they have" in text and "load_inventory" in text
    assert "SPIKE Prime 45678-1" in text and "MINDSTORMS EV3 31313-1" in text
    if tool == "validate_design_shacl":
        assert result["violations"][0]["source_shape"] == "NoInventoryChosen"


def test_nothing_is_chosen_at_the_start(monkeypatch):
    monkeypatch.setattr(server, "ACTIVE", None)
    result = call("load_inventory")
    assert result["ok"] and result["inventory"] is None and len(result["available_kits"]) >= 2
    modules = call("list_subassemblies")
    assert modules["ok"] and "ask the user" in modules["note"]
    assert {m["buildable"] for m in modules["subassemblies"]} == {None}
    assert "ask the user" in server.mcp.instructions


@pytest.mark.parametrize("arguments, text", [
    ({"mode": "everything"}, "Unknown mode"),
    ({"kit_ids": ["31313-1"]}, "Give a mode too"),
    ({"mode": "single_kit"}, "exactly one"),
    ({"mode": "single_kit", "kit_ids": ["45678-1", "31313-1"]}, "exactly one"),
    ({"mode": "single_kit", "kit_ids": ["45678-1"], "extra_parts": {"32316": 1}}, "no loose parts"),
    ({"mode": "single_kit", "kit_ids": ["99999-1"]}, "31313-1 (MINDSTORMS EV3 31313-1)"),
    ({"mode": "single_kit", "kit_ids": ["99999-1"]}, "--kit <number> --download"),
    ({"mode": "custom_inventory"}, "needs at least one"),
    ({"mode": "custom_inventory", "extra_parts": {"32316": 0}}, "whole number of 1 or more"),
    ({"mode": "custom_inventory", "extra_parts": {"nonsense": 1}}, "None of the parts are known: nonsense"),
    ({"mode": "custom_inventory", "parts_file": "/no/such/file.csv"}, "Give the full path"),
    ({"mode": "unlimited", "kit_ids": ["45678-1"]}, "takes no"),
])
def test_bad_requests_leave_the_inventory_alone(arguments, text):
    load("single_kit", "31313-1")
    result = call("load_inventory", **arguments)
    assert result["ok"] is False and text in result["error"], result
    assert result["inventory"]["name"] == "MINDSTORMS EV3 31313-1" and result["available_kits"]
    assert call("load_inventory")["inventory"]["kit_ids"] == ["31313-1"]


def test_kit_files_never_change():
    before = {k: to_isomorphic(kit.graph) for k, kit in server.KG.catalogue.kits.items()}
    ontology = len(server.KG.ontology)
    for arguments in (("single_kit", "31313-1"), ("custom_inventory", "45678-1", "31313-1"), ("unlimited",)):
        load(*arguments)
        check((SPIKE_MOTOR, 1), (EV3_MOTOR, 1), ("s:part_unknown", 1))
        call("list_remaining_parts", candidate_turtle=design(("s:part_32278", 2)))
    assert {k: to_isomorphic(kit.graph) for k, kit in server.KG.catalogue.kits.items()} == before
    assert len(server.KG.ontology) == ontology


# --- one set ----------------------------------------------------------------------

def test_single_kit_blocks_overflow():
    assert check(("s:part_32278", 6)) == {}
    found = check(("s:part_32278", 7))
    assert set(found) == {STOCK} and "the SPIKE Prime 45678-1 kit provides 6" in found[STOCK][0]


def test_ev3_alone():
    assert load("single_kit", "31313")["pieces"] == 601
    assert check((EV3_HUB, 1), (EV3_MOTOR, 2), (EV3_SENSOR, 1), ("lrdata:part_32278", 4)) == {}
    assert check(("s:part_32278", 4)) == {}  # The same beam, named as in the other set.
    assert call("list_remaining_parts")["total_unique_parts"] == 101
    result = call("query_kg_sparql", sparql_query="SELECT ?n WHERE { lrdata:part_95658 lr:inKitQuantity ?n }")
    assert result["rows"] == [{"n": 2}] and result["inventory"]["kit_ids"] == ["31313-1"]


def test_a_part_of_another_set_is_named_in_the_message():
    found = check((SPIKE_HUB, 1), (EV3_MOTOR, 1))
    assert set(found) == {STOCK, PLUGS}
    assert "Motor, Large, EV3" in found[STOCK][0] and "SPIKE Prime 45678-1 kit provides 0" in found[STOCK][0]


# --- several sets and loose parts ---------------------------------------------------

def test_two_sets_share_beams_but_not_plugs():
    result = load("custom_inventory", "45678-1", "31313-1")
    assert result["pieces"] == 524 + 601
    assert result["inventory"]["name"] == "SPIKE Prime 45678-1 + MINDSTORMS EV3 31313-1"
    robot = (EV3_HUB, 1), (EV3_MOTOR, 2)
    assert check(*robot, ("s:part_32278", 6), ("e:part_32278", 4)) == {}  # 6 + 4 beams of 15 studs.
    found = check(*robot, ("s:part_32278", 6), ("e:part_32278", 5))
    assert set(found) == {STOCK} and "is used 11 times" in found[STOCK][0] and "provides 10" in found[STOCK][0]
    assert set(check(*robot, (SPIKE_MOTOR, 1))) == {PLUGS}
    assert check(*robot, (SPIKE_HUB, 1), (SPIKE_MOTOR, 1)) == {}


def test_remaining_parts_of_two_sets():
    load("custom_inventory", "45678-1", "31313-1")
    result = call("list_remaining_parts", candidate_turtle=design(("s:part_32278", 6), ("e:part_32278", 3)))
    beam = by_uri(result)["urn:lego-kg-mcp:inventory#part_32278"]
    assert (beam["in_kit_quantity"], beam["used_quantity"], beam["remaining_quantity"]) == (10, 9, 1)
    assert result["unknown_parts"] == [] and result["totals"]["in_kit"] == 1125


def test_existing_designs_work_with_a_larger_inventory():
    load("custom_inventory", "45678-1", "31313-1")
    result = call("validate_design_shacl", candidate_turtle=VALID_TWO_MOTOR_DESIGN)
    assert result["conforms"] is True, result["violations"]
    assert result["inventory"]["kit_ids"] == ["45678-1", "31313-1"]


def test_two_copies_of_a_set():
    result = load("custom_inventory", "45678-1", "45678-1")
    assert result["pieces"] == 1048 and result["inventory"]["name"] == "2 x SPIKE Prime 45678-1"


def test_extra_parts_add_to_the_stock():
    result = load("custom_inventory", "45678-1", extra_parts={"32278": 2, "3648": 1, "999999": 3})
    assert result["unrecognised_parts"] == {"999999": 3}
    assert check(("s:part_32278", 8)) == {}
    assert "SPIKE Prime 45678-1 + extra parts kit provides 8" in check(("s:part_32278", 9))[STOCK][0]


# --- versions of the same part ------------------------------------------------------

def test_versions_of_a_part_share_the_stock():
    """SPIKE Prime has 92 friction pins 61332, the EV3 set 95 of the version 2780."""
    load("single_kit", "31313-1")
    assert check(("s:part_61332", 95)) == {}
    assert set(check(("s:part_61332", 90), ("e:part_2780", 6))) == {STOCK}
    load("custom_inventory", "45678-1", "31313-1")
    assert check(("s:part_61332", 187)) == {} and check(("s:part_61332", 92), ("e:part_2780", 95)) == {}
    assert set(check(("e:part_2780", 188))) == {STOCK}
    pins = [p for p in call("list_remaining_parts", category="FrictionPin")["parts"] if "part_2780" in p["uri"]]
    assert pins == []  # Listed once, as 61332.


def test_pins_without_friction_are_not_the_same_part():
    load("single_kit", "31313-1")
    assert set(check(("e:part_2780", 95), ("e:part_3673", 5))) == {STOCK}
    assert check(("e:part_2780", 95), ("e:part_3673", 4)) == {}


def test_an_older_version_in_a_parts_list_is_recognised():
    result = load("custom_inventory", extra_parts={"4459": 10, "3648a": 1})
    assert result["unrecognised_parts"] == {}
    assert check(("e:part_2780", 10), ("e:part_3648b", 1)) == {}


# --- which modules can be built -----------------------------------------------------

def modules() -> dict[str, dict]:
    return {m["name"]: m for m in call("list_subassemblies")["subassemblies"]}


def test_spike_prime_builds_every_spike_module():
    assert all(m["buildable"] and not m["missing_parts"] and not m["other_versions"]
               for name, m in modules().items() if not name.startswith("EV3_"))


def test_ev3_builds_its_own_modules_and_the_gearbox():
    """Counted by hand from the module files and the 31313-1 parts list."""
    load("single_kit", "31313-1")
    found = modules()
    ev3 = {name: found.pop(name) for name in list(found) if name.startswith("EV3_")}
    assert all(m["buildable"] and not m["other_versions"] for m in ev3.values())
    short = {name: {p["part"]: (p["needed"], p["available"]) for p in m["missing_parts"]} for name, m in found.items()}
    assert short == {
        "ColorSensorMount": {"37308": (1, 0), "14720": (1, 0)},
        "DriveBase_2Wheel": {"54696": (2, 0), "39370": (1, 0), "52629": (1, 0), "39794": (1, 0),
                             "45601": (1, 0), "39367pat0001": (2, 0)},
        "GearBox_3to1": {},
        # The EV3 set has the 3749 axle pin only with friction (43093).
        "RackPinionLift": {"54675": (1, 0), "23948": (2, 0), "39793": (2, 0), "64781": (1, 0), "3749": (1, 0)},
        "SimpleGrabber": {"54675": (1, 0), "14720": (1, 0), "46372": (2, 0)},
    }
    assert [name for name, m in found.items() if m["buildable"]] == ["GearBox_3to1"]
    assert {v["drawn"]: v["use"] for v in found["ColorSensorMount"]["other_versions"]} == {"61332": "2780"}


def test_loose_parts_can_make_a_module_buildable():
    load("custom_inventory", "31313-1", extra_parts={"37308": 1, "14720": 1})
    assert modules()["ColorSensorMount"]["buildable"] is True
    load("unlimited")
    assert all(m["buildable"] for m in modules().values())


# --- unlimited ----------------------------------------------------------------------

def test_unlimited_lifts_the_stock_limit_only():
    assert load("unlimited")["pieces"] is None
    assert check(("s:part_32278", 500), (EV3_HUB, 1), (EV3_MOTOR, 4)) == {}
    assert set(check((EV3_HUB, 1), (EV3_MOTOR, 5))) == {PORTS}
    assert set(check((SPIKE_HUB, 1), (SPIKE_MOTOR, 7))) == {PORTS}
    assert set(check((EV3_HUB, 1), (SPIKE_MOTOR, 1))) == {PLUGS}
    assert set(check((SPIKE_HUB, 1), (SPIKE_MOTOR, 1), anchors=1)) == {ANCHORS}
    assert set(check(("s:part_unknown", 1))) == {STOCK}


def test_unlimited_has_no_remaining_quantities():
    load("unlimited")
    result = call("list_remaining_parts", candidate_turtle=design(("s:part_32278", 500)))
    beam = by_uri(result)["urn:lego-kg-mcp:inventory#part_32278"]
    assert (beam["used_quantity"], beam["remaining_quantity"], beam["over_allocated"]) == (500, None, False)
    assert result["totals"] == {"in_kit": None, "used": 500, "remaining": None}


def test_a_design_cannot_switch_the_mode_itself():
    result = call("validate_design_shacl",
                  candidate_turtle=design(("s:part_32278", 7)) + 'd:bot lr:inventoryMode "unlimited" .')
    assert result["violations"][0]["source_shape"] == "KitGraphOverride"


@pytest.mark.parametrize("subject", ["urn:lego-kg-mcp:inventory#part_32278", EV3 + "part_32278"])
def test_a_design_cannot_describe_inventory_parts(subject):
    result = call("validate_design_shacl", candidate_turtle=design() + f"<{subject}> a lr:LargeMotor .")
    assert result["violations"][0]["source_shape"] == "KitGraphOverride"


@pytest.mark.parametrize("quantity", ["0", "-4", "0.5", '"two"'])
def test_remaining_parts_refuses_bad_quantities(quantity):
    result = call("list_remaining_parts", candidate_turtle=design(("s:part_32278", quantity)))
    assert "whole number of 1 or more" in result["error"]


# --- parts files --------------------------------------------------------------------

LINE = "1 0 0 0 0 1 0 0 0 1 0 0 0 1 "
CSV = "Part,Color,Quantity,Is Spare\n32278,71,3,False\n32278,0,2,False\n3648b,71,1,False\nabc123,0,2,False\n"
XML = """<?xml version="1.0"?><INVENTORY>
<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>32278</ITEMID><COLOR>11</COLOR><MINQTY>5</MINQTY></ITEM>
<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>3648</ITEMID><COLOR>11</COLOR><MINQTY>1</MINQTY></ITEM>
<ITEM><ITEMTYPE>P</ITEMTYPE><ITEMID>abc123</ITEMID><MINQTY>2</MINQTY></ITEM>
<ITEM><ITEMTYPE>S</ITEMTYPE><ITEMID>45678-1</ITEMID><MINQTY>1</MINQTY></ITEM></INVENTORY>"""
MPD = "\n".join(["0 FILE main.ldr", LINE + "arm.ldr", LINE + "arm.ldr", LINE + "32278.dat", LINE + "3648b.dat",
                 "0 FILE arm.ldr", LINE + "32278.DAT", LINE + "abc123.dat", LINE + "32278.dat",
                 "0 FILE unused.ldr", LINE + "32316.dat"])


def write_studio(path, encrypted=False):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("model.ldr", MPD)
    if encrypted:  # Set the encryption flag in both headers; the content does not matter.
        data = bytearray(path.read_bytes())
        data[6] |= 1
        data[data.rindex(b"PK\x01\x02") + 8] |= 1
        path.write_bytes(data)


@pytest.mark.parametrize("name, text", [("parts.csv", CSV), ("parts.xml", XML), ("robot.mpd", MPD), ("robot.io", None)])
def test_parts_files(tmp_path, name, text):
    path = tmp_path / name
    write_studio(path) if text is None else path.write_text(text)
    result = load("custom_inventory", parts_file=str(path))
    assert result["inventory"]["name"] == f"parts from {name}" and result["inventory"]["kit_ids"] == []
    assert (result["unique_parts"], result["pieces"]) == (2, 6)  # 5 beams and a 24-tooth gear.
    assert result["unrecognised_parts"] == {"abc123": 2}
    assert check(("s:part_32278", 5), ("e:part_3648b", 1)) == {}
    assert set(check(("s:part_32278", 6))) == {STOCK}
    load("custom_inventory", "45678-1", parts_file=str(path))
    assert check(("s:part_32278", 11)) == {}


@pytest.mark.parametrize("name, text, error", [
    ("a.txt", "x", "use a Rebrickable"),
    ("a.csv", "Name,Count\nx,1\n", "must name a Part"),
    ("a.csv", "Part,Quantity\n32278,-3\n", "line 2: the quantity must be a whole number"),
    ("a.csv", "Part,Quantity\n32278\n", "line 2: the part number or quantity is missing"),
    ("a.csv", "Part,Quantity\n", "lists no parts"),
    ("a.xml", "<INVENTORY>", "not valid XML"),
    ("a.xml", '<!DOCTYPE x [<!ENTITY a "b">]><INVENTORY/>', "DOCTYPE"),
    ("a.mpd", f"0 FILE a.ldr\n{LINE}b.ldr\n0 FILE b.ldr\n{LINE}a.ldr\n", "contains itself"),
    ("a.io", "not a zip", "not a Studio file"),
])
def test_unusable_parts_files(tmp_path, name, text, error):
    path = tmp_path / name
    path.write_text(text)
    with pytest.raises(InventoryError, match=error):
        read_parts_file(path)


@pytest.mark.parametrize("path", sorted(server.LEGO_SUBASSEMBLIES_DIR.glob("subassemblies/**/*.ldr")),
                         ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_every_part_of_the_library_is_recognised(path):
    """StudioCompatible/ has BrickLink Studio's part numbers, the other files have LDraw's."""
    counts = read_parts_file(path)
    assert counts and [n for n in counts if server.KG.catalogue.find(n) is None] == []


def test_locked_studio_file(tmp_path):
    path = tmp_path / "locked.io"
    write_studio(path, encrypted=True)
    with pytest.raises(InventoryError, match="export it as LDraw"):
        read_parts_file(path)
