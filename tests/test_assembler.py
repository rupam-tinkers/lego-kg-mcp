"""Tests for list_subassemblies and assemble_and_collide (FastMCP Client against server.mcp).

Requires lego-robotics-kg and lego-subassemblies-ldr checkouts (LEGO_KG_DIR / LEGO_SUBASSEMBLIES_DIR
or the sibling defaults). The assembly tests also need bricknet, brickagent and BrickNet's colliders.
"""

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

needs_physics = pytest.mark.skipif(server.assembler is None, reason="bricknet / brickagent not installed")
needs_ldraw = pytest.mark.skipif(not (server.LDRAW_DIR / "parts").is_dir(), reason="no LDraw parts library")
BASE = "DriveBase_2Wheel"
HAS_EV3 = "EV3_DriveBase" in json.loads((server.LEGO_SUBASSEMBLIES_DIR / "ports.json").read_text())
needs_ev3 = pytest.mark.skipif(not HAS_EV3, reason="this lego-subassemblies-ldr has no EV3 modules yet")
PIN = "61332"


def attach(module, from_port, to_port, to_module=BASE, **extra) -> dict:
    return {"module": module, "from_port": from_port, "to_module": to_module, "to_port": to_port, **extra}


SENSOR_FRONT = attach("ColorSensorMount", "rear_mount_left", "front_frame_left")
LIFT_REAR = attach("RackPinionLift", "rear_lower_right", "rear_hub_lower_left")
LIFT_FRONT = attach("RackPinionLift", "rear_lower_left", "front_hub_lower_left")
GRABBER_FRONT = attach("SimpleGrabber", "rear_lower_left", "front_hub_upper_left")
GEARBOX_FRONT = attach("GearBox_3to1", "rear_frame_left", "front_frame_left")


def call(tool: str, **arguments) -> dict:
    async def run():
        async with Client(server.mcp) as client:
            return (await client.call_tool(tool, arguments)).data
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def output_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "OUTPUT_DIR", tmp_path / "outputs")
    return tmp_path / "outputs"


def assemble(*attachments, **options) -> dict:
    return call("assemble_and_collide", base_module=BASE, attachments=list(attachments), **options)


def shapes(result) -> set[str]:
    return {v["source_shape"] for v in result["shacl"]["violations"]}


def ids(path) -> Counter:
    return Counter(line.split()[14].removesuffix(".dat")
                   for line in Path(path).read_text().splitlines() if line.startswith("1 "))


def library_ids(*modules) -> Counter:
    return sum((ids(server.LEGO_SUBASSEMBLIES_DIR / "subassemblies" / f"{m}.ldr") for m in modules), Counter())


# --- list_subassemblies -------------------------------------------------------------

def test_list_subassemblies_mirrors_the_manifest():
    result = call("list_subassemblies")
    manifest = json.loads((server.LEGO_SUBASSEMBLIES_DIR / "ports.json").read_text())
    assert result["ok"] and result["count"] == len(manifest) >= 5
    for module in result["subassemblies"]:
        assert module["ports"] == manifest[module["name"]]["ports"]
        assert module["port_count"] == len(module["ports"])
        assert Path(module["ldr_path"]).is_file()
        assert module["part_count"] == library_ids(module["name"]).total()
    assert {m["name"]: m["part_count"] for m in result["subassemblies"]}[BASE] == 33


def test_library_dir_honours_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LEGO_SUBASSEMBLIES_DIR", str(tmp_path))
    assert server.resolve_subassemblies_dir() == tmp_path.resolve()
    monkeypatch.delenv("LEGO_SUBASSEMBLIES_DIR")
    assert server.resolve_subassemblies_dir() == ROOT.parent / "lego-subassemblies-ldr"


def test_missing_library_is_reported_as_data(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "LEGO_SUBASSEMBLIES_DIR", tmp_path)
    listed = call("list_subassemblies")
    assert listed["ok"] is False and "LEGO_SUBASSEMBLIES_DIR" in listed["error"]
    built = assemble(SENSOR_FRONT)
    assert built["ok"] is False and built["ldr_path"] is None


# --- valid robot --------------------------------------------------------------------

@needs_physics
def test_valid_three_module_robot():
    """Drive base + sensor + lift. With SimpleGrabber instead, the kit runs out of parts (see below)."""
    result = assemble(SENSOR_FRONT, LIFT_REAR, output_filename="rover.ldr")
    assert result["ok"] is True, result["problems"]
    assert result["shacl"]["conforms"] is True
    assert result["collision_count"] == 0 and result["collisions"] == []
    assert result["problems"] == [] and result["warnings"] == []

    stability = result["stability"]
    assert stability["checked"] and stability["stable"] and stability["rigid_bodies"] == 1
    assert stability["max_displacement_ldu"] < 1 and stability["support_margin_ldu"] > 20
    assert stability["ground_clearance_ldu"] == {BASE: 0, "ColorSensorMount": 21, "RackPinionLift": 60}

    # Every part of the three modules plus one connecting pin per mated port pair.
    pins = [c for c in result["connections"] if c["connecting_pin"] == PIN]
    assert len(pins) == len(result["connections"]) == 3 + 4
    assert ids(result["ldr_path"]) == library_ids(BASE, "ColorSensorMount", "RackPinionLift") + Counter({PIN: 7})


@needs_physics
def test_output_has_headers_and_steps_between_modules(output_dir):
    result = assemble(SENSOR_FRONT, LIFT_REAR, output_filename="rover.ldr", run_gravity_check=False)
    assert Path(result["ldr_path"]) == output_dir / "rover.ldr"
    lines = Path(result["ldr_path"]).read_text().splitlines()
    assert "0 Name: rover.ldr" in lines and "0 !LDRAW_ORG Unofficial_Model" in lines
    starts = [i for i, line in enumerate(lines) if line.startswith("0 // Module: ")]
    assert [lines[i].removeprefix("0 // Module: ") for i in starts] == [BASE, "ColorSensorMount", "RackPinionLift"]
    assert all(lines[i - 1] == "0 STEP" for i in starts[1:]) and lines[-1] == "0 STEP"
    body = [line for line in lines if line.startswith("1 ") or line == "0 STEP"]
    assert not any(a == b == "0 STEP" for a, b in zip(body, body[1:])), "empty step"
    assert result["stability"] == {"checked": False, "stable": None, "message": "Gravity check not requested."}


@needs_physics
def test_studio_copy_uses_studio_ids():
    result = assemble(SENSOR_FRONT, LIFT_REAR)
    studio = ids(result["studio_ldr_path"])
    assert Path(result["studio_ldr_path"]).parent.name == "StudioCompatible"
    assert studio.total() == ids(result["ldr_path"]).total()
    copies = server.LEGO_SUBASSEMBLIES_DIR / "subassemblies" / "StudioCompatible"
    known = sum((ids(p) for p in copies.glob("*.ldr")), Counter())
    assert set(studio) <= set(known) and PIN not in studio  # Connecting pins are translated too.


@needs_physics
@needs_ldraw
def test_simstudio_copy_has_no_cables_and_split_motors():
    result = assemble(SENSOR_FRONT, LIFT_REAR, output_filename="rover.ldr", run_gravity_check=False)
    assert Path(result["simstudio_ldr_path"]).name == "rover_simstudio.ldr"
    expected = ids(result["ldr_path"])
    assert (expected.pop("54696p01c01"), expected.pop("54675c01"), expected.pop("37308c01")) == (2, 1, 1)
    assert ids(result["simstudio_ldr_path"]) == expected + Counter(
        {"u9364c01": 2, "u9367c01": 1, "u9363p01": 3, "37308": 1})
    original, copy = (Path(result[key]).read_text().splitlines() for key in ("ldr_path", "simstudio_ldr_path"))
    assert copy.count("0 STEP") == original.count("0 STEP")
    assert "0 Name: rover_simstudio.ldr" in copy and not any(line.startswith("0 FILE") for line in copy)


@needs_physics
def test_simstudio_copy_needs_the_ldraw_library(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "LDRAW_DIR", tmp_path)
    result = assemble(SENSOR_FRONT, LIFT_REAR, run_gravity_check=False)
    assert result["ok"] is True and result["simstudio_ldr_path"] is None


@needs_physics
def test_flatten_multiplies_out_submodels(tmp_path):
    """A part in a submodel in a submodel: both turns and offsets apply, and colour 16 is inherited."""
    flat = server.assembler.flatten_for_simstudio("\n".join([
        "0 FILE main.ldr", "0 Robot",
        "1 4 100 0 0 0 -1 0 1 0 0 0 0 1 arm.ldr", "0 STEP",
        "1 7 0 0 0 1 0 0 0 1 0 0 0 1 32523.dat",
        "0 FILE arm.ldr", "0 Arm", "1 16 20 0 0 0 -1 0 1 0 0 0 0 1 Tip.ldr",
        "0 FILE tip.ldr", "0 Tip", "1 16 0 20 0 1 0 0 0 1 0 0 0 1 3713.dat",
    ]), tmp_path)
    assert flat.splitlines() == [
        "0 Robot", "1 4 100 0 0 -1 0 0 0 -1 0 0 0 1 3713.dat", "0 STEP",
        "1 7 0 0 0 1 0 0 0 1 0 0 0 1 32523.dat"]


@needs_physics
def test_flatten_rejects_a_submodel_inside_itself(tmp_path):
    text = "0 FILE a.ldr\n1 16 0 0 0 1 0 0 0 1 0 0 0 1 a.ldr"
    with pytest.raises(server.assembler.AssemblyError, match="contains itself"):
        server.assembler.flatten_for_simstudio(text, tmp_path)


# --- placement math -----------------------------------------------------------------

@needs_physics
@pytest.mark.parametrize("attachment", [
    SENSOR_FRONT,                                                                # Already facing: pure translation.
    LIFT_REAR,                                                                   # Half turn.
    attach("GearBox_3to1", "rear_frame_left", "top_rear_left"),                  # Quarter turn.
    attach("GearBox_3to1", "front_frame_right", "front_hub_upper_left", roll_deg=30),
], ids=["translate", "half_turn", "quarter_turn", "roll"])
def test_written_parts_carry_the_mating_transform(attachment):
    """Recover the module's rigid motion from the written file and apply it to the ports by hand."""
    np = pytest.importorskip("numpy")
    result = assemble(attachment, run_gravity_check=False)
    name = attachment["module"]
    source = (server.LEGO_SUBASSEMBLIES_DIR / "subassemblies" / f"{name}.ldr").read_text()
    before = [p.pose for step in server.assembler.read_steps(source) for p in step]
    written = Path(result["ldr_path"]).read_text().split(f"0 // Module: {name}\n")[1]
    after = [p.pose for step in server.assembler.read_steps(written) for p in step][-len(before):]
    motion = after[0] @ np.linalg.inv(before[0])
    assert all(np.allclose(motion @ b, a, atol=1e-5) for a, b in zip(after, before))
    assert np.allclose(motion[:3, :3] @ motion[:3, :3].T, np.eye(3), atol=1e-6)
    assert np.linalg.det(motion[:3, :3]) == pytest.approx(1)

    manifest = json.loads((server.LEGO_SUBASSEMBLIES_DIR / "ports.json").read_text())
    port = {(m, p["port_name"]): p for m, entry in manifest.items() for p in entry["ports"]}
    a, b = port[name, attachment["from_port"]], port[BASE, attachment["to_port"]]
    assert motion[:3, :3] @ a["position_ldu"] + motion[:3, 3] == pytest.approx(np.array(b["position_ldu"]), abs=1e-5)
    assert motion[:3, :3] @ a["axis"] == pytest.approx(-np.array(b["axis"]), abs=1e-6)


@needs_physics
def test_roll_turns_the_module_about_the_mating_axis():
    np = pytest.importorskip("numpy")
    out = {"position_ldu": [10, 20, 30], "axis": [0, 0, 1]}
    own = {"position_ldu": [1, 2, 3], "axis": [0, 0, -1]}
    flat, rolled = (server.assembler.mating_pose(own, out, roll) for roll in (0, 90))
    assert np.allclose(flat[:3, :3], np.eye(3))
    assert np.allclose(rolled[:3, :3], [[0, -1, 0], [1, 0, 0], [0, 0, 1]])  # Right-handed about +Z.
    assert np.allclose(rolled @ [1, 2, 3, 1], [10, 20, 30, 1])


@needs_physics
def test_chained_and_repeated_modules():
    second = attach("GearBox_3to1", "rear_frame_left", "front_frame_left", to_module="GearBox_3to1")
    result = assemble(GEARBOX_FRONT, second, run_gravity_check=False)
    assert {c["from"].split(".")[0] for c in result["connections"]} == {"GearBox_3to1", "GearBox_3to1#2"}
    assert ids(result["ldr_path"]) == (library_ids(BASE, "GearBox_3to1", "GearBox_3to1")
                                       + Counter({PIN: len(result["connections"])}))


# --- rejected robots ----------------------------------------------------------------

@needs_physics
def test_port_family_mismatch_is_rejected_by_shacl():
    result = assemble(attach("GearBox_3to1", "input_axle", "front_frame_center"))
    assert result["ok"] is False and result["shacl"]["conforms"] is False
    assert shapes(result) == {"lrsh:ConnectorCompatibilityShape"}
    assert "family Axle into a socket that only accepts Pin" in result["shacl"]["violations"][0]["message"]
    assert result["connections"][0]["connecting_pin"] is None
    # Physics agrees: nothing holds the gearbox.
    assert "GearBox_3to1 is not joined to the rest of the robot." in result["problems"]
    assert result["stability"]["stable"] is False and result["stability"]["unstable_modules"] == ["GearBox_3to1"]


@needs_physics
def test_over_allocated_kit_is_rejected_by_shacl():
    """Each module fits the kit, but drive base + sensor + grabber needs more 3L pins and 1x5 beams than it has."""
    result = assemble(SENSOR_FRONT, GRABBER_FRONT)
    assert result["ok"] is False and result["shacl"]["conforms"] is False
    assert shapes(result) == {"lrsh:InventoryCapShape"}
    messages = " ".join(v["message"] for v in result["shacl"]["violations"])
    assert "part_6558) is used 16 times but the SPIKE Prime 45678-1 kit provides 14" in messages
    assert "part_32316) is used 7 times but the SPIKE Prime 45678-1 kit provides 5" in messages


def choose_inventory(**arguments) -> dict:
    return call("load_inventory", **arguments)


@needs_physics
@pytest.mark.parametrize("inventory", [
    {"mode": "custom_inventory", "kit_ids": ["45678-1"], "extra_parts": {"6558": 2, "32316": 2}},
    {"mode": "custom_inventory", "kit_ids": ["45678-1", "31313-1"]},
    {"mode": "unlimited"},
], ids=["loose-parts", "two-sets", "unlimited"])
def test_more_parts_lift_only_the_stock_limit(inventory):
    """The robot above has enough parts now, but its modules still collide."""
    name = choose_inventory(**inventory)["inventory"]["name"]
    result = assemble(SENSOR_FRONT, GRABBER_FRONT)
    assert result["shacl"]["conforms"] is True, result["shacl"]["violations"]
    assert result["ok"] is False and result["collision_count"] > 0
    assert result["inventory"]["name"] == name


@needs_physics
def test_missing_parts_are_named_for_another_set():
    choose_inventory(mode="single_kit", kit_ids=["31313-1"])
    result = assemble(SENSOR_FRONT)
    assert result["ok"] is False and "lrsh:InventoryCapShape" in shapes(result)
    assert any("Motor, Medium" in p and "MINDSTORMS EV3 31313-1 kit provides 0" in p for p in result["problems"])
    assert "lrsh:MotorDualAnchorShape" not in shapes(result)  # The motors are still recognised as motors.


@needs_physics
def test_no_connecting_pin_in_the_inventory():
    choose_inventory(mode="custom_inventory", extra_parts={"32316": 1})
    result = assemble(SENSOR_FRONT)
    assert result["ok"] is False and "no two-stud friction pin" in result["problems"][0]


@needs_physics
def test_connecting_pins_count_against_the_kit():
    modules, matings = server.place_modules(BASE, [SENSOR_FRONT], server.load_library())
    design = server.parse_candidate(server.robot_turtle("r", modules, matings, []))
    used = {str(design.value(u, server.LR.usesPart)).rsplit("_", 1)[-1]: int(design.value(u, server.LR.usedQuantity))
            for u in design.subjects(server.RDF.type, server.LR.PartUsage)}
    assert used[PIN] == library_ids(BASE, "ColorSensorMount")[PIN] + 3
    connections = list(design.subjects(server.RDF.type, server.LR.PortConnection))
    assert len(connections) == len(matings) == 3
    assert all((c, p, None) in design for c in connections for p in (server.LR.fromUsage, server.LR.toUsage))


@needs_physics
def test_overlapping_modules_are_reported_with_depth():
    result = assemble(SENSOR_FRONT, LIFT_FRONT)
    assert result["ok"] is False and result["shacl"]["conforms"] is True
    assert result["collision_count"] == len(result["collisions"]) > 0
    for hit in result["collisions"]:
        assert {hit["part_a"]["module"], hit["part_b"]["module"]} == {"ColorSensorMount", "RackPinionLift"}
        assert hit["penetration_ldu"] > 1
    depths = [hit["penetration_ldu"] for hit in result["collisions"]]
    assert depths == sorted(depths, reverse=True)
    assert result["stability"]["checked"] is False


@needs_physics
def test_front_heavy_robot_tips_over():
    result = assemble(LIFT_FRONT)
    assert result["shacl"]["conforms"] and result["collision_count"] == 0
    assert result["ok"] is False and result["stability"]["stable"] is False
    assert result["stability"]["support_margin_ldu"] < 0 and "tips over" in result["stability"]["message"]


# --- EV3 ----------------------------------------------------------------------------

EV3_LIFT = attach("EV3_ArmLift", "rear_right", "rear_left", "EV3_DriveBase")
EV3_SENSOR = attach("EV3_ColorSensorMount", "rear_left", "front_lower_left", "EV3_DriveBase")


@needs_physics
@needs_ev3
def test_ev3_rover_passes_every_check_with_one_ev3_set():
    assert call("load_inventory", mode="single_kit", kit_ids=["31313-1"])["ok"]
    result = call("assemble_and_collide", base_module="EV3_DriveBase", attachments=[EV3_LIFT, EV3_SENSOR],
                  output_filename="ev3_rover.ldr")
    assert result["ok"] and result["problems"] == [] and result["warnings"] == [], result["problems"]
    assert {c["connecting_pin"] for c in result["connections"]} == {"2780"} and len(result["connections"]) == 5
    assert 550 < result["stability"]["mass_g"] < 650 and result["stability"]["support_margin_ldu"] > 60

    program = call("generate_pybricks_stub", design=result["ldr_path"], attachment_limit_deg=50)
    assert program["ok"], program
    assert (program["hub"], program["wheel_diameter_mm"], program["axle_track_mm"]) == ("EV3Brick", 43.2, 112.0)
    assert {role: d["port"] for role, d in program["ports"].items()} == {
        "left_motor": "B", "right_motor": "C", "attachment_1": "A", "color_sensor": "1"}


@needs_physics
@needs_ev3
def test_spike_set_cannot_build_the_ev3_rover():
    result = call("assemble_and_collide", base_module="EV3_DriveBase", attachments=[])
    assert result["ok"] is False and "lrsh:InventoryCapShape" in shapes(result)


@needs_physics
def test_output_hub_holes_of_ev3_motors_do_not_hold_the_motor():
    ba, hub = pytest.importorskip("brickagent"), server.assembler.on_output_hub
    large = [c for c in ba.connectors("95658") if c.type == "socket"]
    assert sorted(tuple(map(round, c.at)) for c in large if hub("95658", c)) == [
        (x, y, z) for x in (-20, 20) for y, z in ((-20, 0), (0, -20), (0, 20), (20, 0))]
    assert not any(hub("99455", c) for c in ba.connectors("99455"))


@needs_physics
@pytest.mark.parametrize("attachments", [[], [SENSOR_FRONT], [LIFT_FRONT], [LIFT_REAR], [GRABBER_FRONT]],
                         ids=["base", "sensor", "lift_front", "lift_rear", "grabber_front"])
def test_gravity_check_matches_brickagent_at_equal_masses(monkeypatch, attachments):
    """Only the masses differ from brickagent's own stability test."""
    ba = pytest.importorskip("brickagent")
    from brickagent.physics import _simulate
    a = server.assembler
    monkeypatch.setattr(a, "MASS_GRAMS", {})
    modules, _ = server.place_modules(BASE, attachments, server.load_library())
    bodies, unchecked = a.to_bodies(modules)
    assert unchecked == []
    graph = a.joint_graph(bodies)
    flat = [ba.Placed(b.stem, 16, tuple(b.pose[:3, :3].ravel()), tuple(b.pose[:3, 3]), (str(i),))
            for i, b in enumerate(bodies)]
    theirs = _simulate(flat, graph.components, max_displacement=a.MAX_DISPLACEMENT)[0].max()
    assert a.settle(modules, bodies, graph)["stable"] == (theirs <= a.MAX_DISPLACEMENT)


@needs_physics
@pytest.mark.parametrize("arguments, message", [
    ({"base_module": "Spaceship"}, "Unknown module 'Spaceship'"),
    ({"attachments": [attach("Spaceship", "a", "front_frame_left")]}, "Unknown module 'Spaceship'"),
    ({"attachments": [attach("ColorSensorMount", "nose", "front_frame_left")]}, "Unknown port on ColorSensorMount"),
    ({"attachments": [attach("ColorSensorMount", "rear_mount_left", "nose")]}, "Unknown port on DriveBase_2Wheel"),
    ({"attachments": [{**SENSOR_FRONT, "to_module": "SimpleGrabber"}]}, "earlier attachment"),
    ({"attachments": [{"module": "ColorSensorMount"}]}, "missing: from_port, to_module, to_port"),
    ({"attachments": [{**SENSOR_FRONT, "roll_deg": "sideways"}]}, "roll_deg"),
    ({"attachments": [SENSOR_FRONT, attach("ColorSensorMount", "rear_mount_right", "front_frame_right")]},
     "already in use"),
    ({"output_filename": "../escape.ldr"}, "plain file name"),
    ({"output_filename": "/tmp/escape.ldr"}, "plain file name"),
    ({"output_filename": "robot.txt"}, "plain file name"),
])
def test_invalid_requests_are_data_and_write_nothing(output_dir, arguments, message):
    result = call("assemble_and_collide", **{"base_module": BASE, "attachments": [SENSOR_FRONT], **arguments})
    assert result["ok"] is False and message in result["problems"][0]
    assert result["shacl"]["violations"][0]["source_shape"] == "AssemblyRequestError"
    assert result["collision_count"] is None and result["ldr_path"] is None
    assert not output_dir.exists()


# --- real server process ------------------------------------------------------------

@needs_physics
def test_assembly_over_stdio():
    """Bullet is a C library that can print: it must not corrupt the stdio protocol."""
    name = "pytest_stdio_check.ldr"

    async def run():
        transport = StdioTransport(sys.executable, [str(ROOT / "server.py")], env={
            "LEGO_KG_DIR": str(server.KG.kg_dir), "LEGO_SUBASSEMBLIES_DIR": str(server.LEGO_SUBASSEMBLIES_DIR)})
        async with Client(transport, timeout=120) as client:
            await client.call_tool("load_inventory", {"mode": "single_kit", "kit_ids": ["45678-1"]})
            listed = (await client.call_tool("list_subassemblies", {})).data
            built = (await client.call_tool("assemble_and_collide", {
                "base_module": BASE, "attachments": [SENSOR_FRONT, LIFT_REAR], "output_filename": name})).data
            return listed, built
    try:
        listed, built = asyncio.run(run())
        assert listed["ok"] and built["ok"], built["problems"]
        assert Path(built["ldr_path"]) == ROOT / "outputs" / name
    finally:
        for folder in (ROOT / "outputs", ROOT / "outputs" / "StudioCompatible"):
            (folder / name).unlink(missing_ok=True)
