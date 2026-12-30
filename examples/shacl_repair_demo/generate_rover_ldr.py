"""Generate the LDraw model of the validated climbing rover (attempt_2_valid.ttl).

    uv run python examples/shacl_repair_demo/generate_rover_ldr.py

The design graph says which parts are used and how many; this script only adds
positions. It talks to the lego-kg-mcp server as an MCP client: it refuses to run
unless validate_design_shacl conforms, and takes every LDraw ID, colour and tooth
count from query_kg_sparql. No part IDs are written here, except the Studio
differences in STUDIO_PARTS.

Axes (LDraw, 20 LDU = 1 stud): +X right, -Y up, +Z forward. The chassis frame is
centred on the origin. Hole positions come from the official LDraw part files,
because the knowledge graph does not record part geometry.
"""

import asyncio
import json
import math
from collections import Counter
from pathlib import Path

from fastmcp import Client
from rdflib import Graph, Namespace, RDF

HERE = Path(__file__).resolve().parent
SERVER = HERE.parents[1] / "server.py"
DESIGN = HERE / "attempt_2_valid.ttl"
OUT = HERE / "climbing_rover_valid.ldr"
OUT_STUDIO = HERE / "climbing_rover_valid.studio.ldr"

LR = Namespace("https://rupam-tinkers.github.io/lego-robotics-kg/ontology#")
STUD = 20

# BrickLink Studio 2.0 (checked: 2.26.11_1) ships some parts under another file
# name, and two sensors under the same name with another origin. Maps the official
# ID to (Studio file, Studio origin in the official part's frame). Used only for
# climbing_rover_valid.studio.ldr.
STUDIO_PARTS = {
    "45601": ("67718-bl", (0, 0, 0)),        # hub
    "54696p01c01": ("54696", (0, 0, 0)),     # medium motor, without cable
    "39367p01": ("39367pb01", (0, 0, 0)),    # wheel
    "61332": ("2780", (0, 0, 0)),            # 2L friction pin
    "37316c01": ("37316c01", (0, 0, -60)),   # distance sensor
    "37308c01": ("37308c01", (0, 0, -49)),   # colour sensor
}

# --- Orientations: rows of the rotation matrix -------------------------------
IDENTITY = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
PIN_UP = ((0, -1, 0), (1, 0, 0), (0, 0, 1))            # pin along X -> vertical
BEAM_FORWARD = ((0, 1, 0), (-1, 0, 0), (0, 0, 1))      # beam along Z, holes along X
BEAM_UPRIGHT = ((0, 1, 0), (0, 0, 1), (1, 0, 0))       # beam along Y, holes along X
SPIN_TO_X = ((0, 0, 1), (1, 0, 0), (0, 1, 0))          # gear/bush/wheel axis Z -> X
REAR_BRACKET = ((0, 1, 0), (1, 0, 0), (0, 0, -1))      # L: long leg forward, short leg down at the rear
FRONT_BRACKET = ((0, -1, 0), (1, 0, 0), (0, 0, 1))     # L: long leg rearward, short leg down at the front
FACE_FORWARD = ((-1, 0, 0), (0, 1, 0), (0, 0, -1))     # sensor looking along +Z
MOTOR = {-1: ((0, 1, 0), (-1, 0, 0), (0, 0, 1)),       # output facing left
         +1: ((0, -1, 0), (1, 0, 0), (0, 0, 1))}       # output facing right

# --- Layout ------------------------------------------------------------------
AXLE_Y = 2 * STUD            # height of all axles below the frame centre
MOTOR_Z = -2 * STUD
IDLE_Z = 6 * STUD
MAST_Z = 4 * STUD
SIDE_HOLE_X = 70             # outer face of the 7-wide frame and hub
GEAR_X, BEAM_X, BUSH_X, WHEEL_X = 100, 120, 140, 160   # one stud per layer
BRACKET_X = 80
DISTANCE_Y, SIDE_SENSOR_Y = -120, -80


def matmul(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3))


def rot(axis: str, deg: float):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return ((1, 0, 0), (0, c, -s), (0, s, c)) if axis == "x" else ((c, -s, 0), (s, c, 0), (0, 0, 1))


def place(mesh_ldu: float, driven_teeth: int) -> list[tuple[str, list[tuple]]]:
    """Build steps as (title, [(usage, position, rotation), ...])."""
    drive_z = MOTOR_Z - mesh_ldu
    # Both gears have a tooth pointing at the other one, so the driven shaft is
    # turned by half a tooth to mesh; its axle, bushes and wheel turn with it.
    half_tooth = 180 / driven_teeth
    shaft = rot("x", half_tooth)
    spin = matmul(SPIN_TO_X, rot("z", half_tooth))
    sides = ((-1, "left"), (+1, "right"))

    motors, hub, brackets, drive, idle, outer, wheels, masts, sensors = ([] for _ in range(9))
    for s, side in sides:
        # Motor hangs under the frame; its upper face touches the frame.
        motors.append((f"{side}Motor", (s * 40, AXLE_Y, MOTOR_Z), MOTOR[s]))
        motors.append(("shortPins", (s * 60, 10, -20), PIN_UP))
        # 3L pins through motor, frame and hub; 2L pins through frame and hub.
        hub += [("longPins", (s * x, 0, z), PIN_UP) for x, z in ((60, -60), (60, 100), (20, 100))]
        hub += [("shortPins", (s * x, -10, z), PIN_UP) for x, z in ((60, -100), (60, 60), (20, -100))]

        brackets += [
            ("axleBrackets", (s * BRACKET_X, 0, drive_z + 80), REAR_BRACKET),
            ("axleBrackets", (s * BRACKET_X, 0, IDLE_Z - 80), FRONT_BRACKET),
            ("spacerBeams", (s * BRACKET_X, 20, 0), BEAM_UPRIGHT),
            *[("shortPins", (s * SIDE_HOLE_X, 0, z), IDENTITY) for z in (-80, -40, 0, 40, 80)],
        ]
        drive += [
            ("motorAxles", (s * 80, AXLE_Y, MOTOR_Z), IDENTITY),
            ("driverGears", (s * GEAR_X, AXLE_Y, MOTOR_Z), SPIN_TO_X),
            ("driveAxles", (s * 100, AXLE_Y, drive_z), shaft),
            ("bushes", (s * 60, AXLE_Y, drive_z), spin),
            ("drivenGears", (s * GEAR_X, AXLE_Y, drive_z), spin),
        ]
        idle += [
            ("idleAxles", (s * 120, AXLE_Y, IDLE_Z), IDENTITY),
            ("bushes", (s * GEAR_X, AXLE_Y, IDLE_Z), SPIN_TO_X),
        ]
        outer += [
            ("sideBeams", (s * BEAM_X, AXLE_Y, 0), BEAM_FORWARD),
            ("longPins", (s * 100, AXLE_Y, 0), IDENTITY),
        ]
        for z, r in ((drive_z, spin), (IDLE_Z, SPIN_TO_X)):
            wheels += [("bushes", (s * BUSH_X, AXLE_Y, z), r), ("wheels", (s * WHEEL_X, AXLE_Y, z), r)]
        masts += [
            ("sensorMasts", (s * BRACKET_X, -80, MAST_Z), BEAM_UPRIGHT),
            ("shortPins", (s * SIDE_HOLE_X, -20, MAST_Z), IDENTITY),
            ("shortPins", (s * SIDE_HOLE_X, DISTANCE_Y - 20, MAST_Z), IDENTITY),
            # hub + mast + side sensor, and distance sensor + mast + side sensor
            ("longPins", (s * BRACKET_X, SIDE_SENSOR_Y + 20, MAST_Z), IDENTITY),
            ("longPins", (s * BRACKET_X, SIDE_SENSOR_Y - 20, MAST_Z), IDENTITY),
        ]
    # Offsets put each sensor's side mounting holes at the masts.
    sensors += [
        ("distanceSensor", (0, DISTANCE_Y, MAST_Z - 60), FACE_FORWARD),
        ("colorSensor", (-120, SIDE_SENSOR_Y, MAST_Z - 49), FACE_FORWARD),
        ("forceSensor", (120, SIDE_SENSOR_Y, MAST_Z + 40), FACE_FORWARD),
    ]
    return [
        ("chassis frame", [("chassisFrame", (0, 0, 0), IDENTITY)]),
        ("two motors under the frame", motors),
        ("hub on top; 3L pins tie hub, frame and motors together",
         [("hub", (0, -10, 0), IDENTITY), *hub]),
        ("axle brackets and spacer beams", brackets),
        ("gear trains", drive),
        ("front idle axles", idle),
        ("outer side beams", outer),
        ("wheels", wheels),
        ("sensor masts", masts),
        ("sensors", sensors),
    ]


def fmt(x: float) -> str:
    x = round(x, 6) + 0.0
    return str(int(x)) if x == int(x) else f"{x:.6f}".rstrip("0")


def render(steps, parts: dict, filename: str, notes: list[str], overrides: dict) -> str:
    lines = ["0 Climbing Rover, 2 motors, 3:1 geared (LEGO SPIKE Prime 45678-1)",
             f"0 Name: {filename}", "0 Author: rupam-tinkers", "0 !LDRAW_ORG Unofficial_Model", "",
             *[f"0 // {n}" for n in notes], ""]
    for i, (title, items) in enumerate(steps, 1):
        lines.append(f"0 // Step {i}: {title}")
        for usage, pos, r in items:
            p = parts[usage]
            name, origin = overrides.get(p["ldraw"], (p["ldraw"], (0, 0, 0)))
            pos = tuple(pos[i] + sum(r[i][k] * origin[k] for k in range(3)) for i in range(3))
            nums = " ".join(fmt(n) for n in (*pos, *r[0], *r[1], *r[2]))
            lines.append(f"1 {p['color']} {nums} {name}.dat")
        lines += ["0 STEP", ""]
    return "\n".join(lines)


async def call(client: Client, tool: str, **args) -> dict:
    return json.loads((await client.call_tool(tool, args)).content[0].text)


async def main() -> None:
    turtle = DESIGN.read_text(encoding="utf-8")
    design = Graph().parse(data=turtle, format="turtle")
    usages = {str(u).split("#")[1]: (str(design.value(u, LR.usesPart)), int(design.value(u, LR.usedQuantity)))
              for u in design.subjects(RDF.type, LR.PartUsage)}

    async with Client(SERVER) as client:
        await call(client, "load_inventory", mode="single_kit", kit_ids=["45678-1"])
        report = await call(client, "validate_design_shacl", candidate_turtle=turtle)
        assert report["conforms"], f"design does not conform: {report['violation_count']} violation(s)"
        values = " ".join(f"<{uri}>" for uri in sorted({uri for uri, _ in usages.values()}))
        result = await call(client, "query_kg_sparql", sparql_query=f"""
            SELECT ?part ?ldraw ?color ?qty ?teeth WHERE {{
              VALUES ?part {{ {values} }}
              ?part lr:ldrawId ?ldraw ; lr:ldrawColorCode ?color ; lr:inKitQuantity ?qty .
              OPTIONAL {{ ?part lr:hasToothCount ?teeth }}
            }}""")
    kit = {row["part"]: row for row in result["rows"]}
    parts = {name: kit[uri] for name, (uri, _) in usages.items()}

    meshes = {float(d) for d in design.objects(None, LR.centerDistanceLDU)}
    driver, driven = parts["driverGears"]["teeth"], parts["drivenGears"]["teeth"]
    assert meshes == {(driver + driven) / 16 * STUD}, "gear spacing differs from the design graph"
    mesh_ldu = meshes.pop()
    steps = place(mesh_ldu, driven)

    # The model must contain exactly the parts the validated graph declares.
    placed = Counter(usage for _, items in steps for usage, *_ in items)
    assert placed == Counter({name: qty for name, (_, qty) in usages.items()}), "model and design graph differ"
    per_part = Counter()
    for name, n in placed.items():
        per_part[usages[name][0]] += n
    assert all(n <= kit[uri]["qty"] for uri, n in per_part.items()), "model exceeds kit stock"

    notes = ["Generated by generate_rover_ldr.py from attempt_2_valid.ttl via the lego-kg-mcp tools",
             f"{driver}T drives {driven}T: {driven / driver:g}:1, axles {mesh_ldu:g} LDU ({mesh_ldu / STUD:g} studs) apart"]
    OUT.write_text(render(steps, parts, OUT.name, notes, {}), encoding="utf-8")
    studio_note = "Same model for BrickLink Studio 2.0: " + ", ".join(
        f"{a} -> {b}" if a != b else f"{a} re-centred" for a, (b, _) in STUDIO_PARTS.items())
    OUT_STUDIO.write_text(render(steps, parts, OUT_STUDIO.name, [*notes, studio_note], STUDIO_PARTS), encoding="utf-8")
    print(f"Wrote {OUT.name} and {OUT_STUDIO.name}: {sum(placed.values())} parts "
          f"({len(per_part)} unique) in {len(steps)} steps, {driven / driver:g}:1 at {mesh_ldu:g} LDU")


if __name__ == "__main__":
    asyncio.run(main())
