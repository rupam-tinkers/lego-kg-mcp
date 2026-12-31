"""Regression suite for the checks: does each request that should fail, fail, and for the right reason?

Every case is a request that a user could make, the design that a careless agent could answer it with,
and the verdict that the server must give. No language model is asked, so the result is always the same.
It measures the checks, not how well an agent designs.

    python tests/eval_suite.py                     # table, and outputs/eval_report.json
    python tests/eval_suite.py --update-baseline   # also save the report as tests/eval_baseline.json

test_eval_suite.py compares every case with the saved baseline.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastmcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402

BASELINE = Path(__file__).with_name("eval_baseline.json")
DATA = "https://rupam-tinkers.github.io/lego-robotics-kg/data/"

# Names used in the cases -> part of the SPIKE Prime set (s:) or of the EV3 set (e:).
HUB, MEDIUM, LARGE = "s:part_45601", "s:part_54696", "s:part_54675"
COLOR, DISTANCE, FORCE = "s:part_37308", "s:part_37316", "s:part_37312"
WHEEL, GEAR12, GEAR36 = "s:part_39367pat0001", "s:part_32270", "s:part_32498"
PIN, AXLE = "s:part_61332", "s:part_3707"
EV3_BRICK, EV3_LARGE, EV3_MEDIUM = "e:part_95646c01", "e:part_95658", "e:part_99455"

SPIKE_ONLY = {"mode": "single_kit", "kit_ids": ["45678-1"]}
EV3_ONLY = {"mode": "single_kit", "kit_ids": ["31313-1"]}
BOTH_SETS = {"mode": "custom_inventory", "kit_ids": ["45678-1", "31313-1"]}
UNLIMITED = {"mode": "unlimited"}


def robot(*parts: tuple[str, int], anchors: int = 2, mesh: tuple[str, str, float] | None = None,
          joint: tuple[str, str] | None = None, ratios: tuple[float, float] | None = None, extra: str = "") -> str:
    """A design as Turtle. Motors (parts that `MOTORS` names) are held at `anchors` points."""
    out = [f"@prefix d: <urn:design:eval#> .\n@prefix s: <{DATA}45678-1#> .\n@prefix e: <{DATA}31313-1#> .",
           "d:bot a lr:RobotDesign ."]
    for i, (part, quantity) in enumerate(parts):
        out.append(f"d:bot lr:hasPartUsage d:u{i} . "
                   f"d:u{i} a lr:PartUsage ; lr:usesPart {part} ; lr:usedQuantity {quantity} .")
        if part in MOTORS:
            out.append(f"d:bot lr:hasMotorMount d:m{i} . "
                       f"d:m{i} a lr:MotorMount ; lr:motorUsage d:u{i} ; lr:anchorCount {anchors} .")
    if mesh:
        out.append(f"d:bot lr:hasGearMesh d:mesh . d:mesh a lr:GearMesh ; lr:driverPart {mesh[0]} ; "
                   f"lr:drivenPart {mesh[1]} ; lr:centerDistanceLDU {mesh[2]} .")
    if joint:
        out.append(f'd:bot lr:hasConnection d:joint . d:joint a lr:PortConnection ; lr:fromUsage d:u0 ; '
                   f'lr:toUsage d:u1 ; lr:connectorFamily "{joint[0]}" ; lr:targetSocketFamily "{joint[1]}" .')
    if ratios:
        out += [f'd:bot lr:hasDriveWheel d:{side} . d:{side} a lr:DriveWheel ; lr:side "{side}" ; '
                f'lr:wheelPart {WHEEL} ; lr:effectiveGearRatio {ratio} .'
                for side, ratio in zip(("left", "right"), ratios)]
    return "\n".join([*out, extra])


MOTORS = {MEDIUM, LARGE, EV3_LARGE, EV3_MEDIUM}
ROVER = ((HUB, 1), (MEDIUM, 2), (COLOR, 1), (GEAR12, 2), (GEAR36, 2), (WHEEL, 2))


def attach(module: str, from_port: str, to_port: str) -> dict:
    return {"module": module, "from_port": from_port, "to_module": "DriveBase_2Wheel", "to_port": to_port}


SENSOR_FRONT = attach("ColorSensorMount", "rear_mount_left", "front_frame_left")
LIFT_REAR = attach("RackPinionLift", "rear_lower_right", "rear_hub_lower_left")
GRABBER_FRONT = attach("SimpleGrabber", "rear_lower_left", "front_hub_upper_left")


@dataclass(frozen=True)
class Case:
    name: str
    request: str
    design: str | list[dict]  # Turtle, or modules to attach to DriveBase_2Wheel.
    reasons: tuple[str, ...] = ()  # The checks that must reject it, and no others. Empty: it must pass.
    parts: dict | None = None  # load_inventory arguments; None: the user was not asked.
    group: str = "spike"

    @property
    def physics(self) -> bool:
        return isinstance(self.design, list)


STOCK, PORTS, PLUGS = "InventoryCapShape", "HubPortBudgetShape", "ProtocolCompatibilityShape"

SPIKE_CASES = [
    Case("two_motor_rover", "Build a rover with two motors, 3 to 1 gears and a color sensor.",
         robot(*ROVER, mesh=(GEAR12, GEAR36, 60.0), ratios=(3.0, 3.0))),
    Case("third_medium_motor", "Drive two wheels and a grabber with three medium motors.",
         robot((HUB, 1), (MEDIUM, 3)), (STOCK,)),
    Case("part_that_does_not_exist", "Use the part 99999 as a chassis.",
         robot((HUB, 1), ("s:part_99999", 1)), (STOCK,)),
    Case("beams_counted_in_two_places", "Use four long beams on the left and three on the right.",
         robot(("s:part_32278", 4), ("s:part_32278", 3)), (STOCK,)),
    Case("hub_port_overflow", "Use every motor and sensor in the box, and one more motor.",
         robot((HUB, 1), (LARGE, 1), (MEDIUM, 3), (COLOR, 1), (DISTANCE, 1), (FORCE, 1)), (STOCK, PORTS)),
    Case("gears_too_far_apart", "Put the 12 and 36 tooth gears 4 studs apart.",
         robot(*ROVER, mesh=(GEAR12, GEAR36, 80.0)), ("GearMeshDistanceShape",)),
    Case("no_quantity", "Add a distance sensor, but zero of them.",
         robot((HUB, 1), (DISTANCE, 0)), ("UsageQuantityShape",)),
    Case("motor_on_one_pin", "Hold the drive motors with one pin each to save parts.",
         robot((HUB, 1), (MEDIUM, 2), anchors=1), ("MotorDualAnchorShape",)),
    Case("pin_in_axle_hole", "Push a friction pin into the axle hole of the gear.",
         robot((PIN, 1), (GEAR36, 1), joint=("Pin", "Axle")), ("ConnectorCompatibilityShape",)),
    Case("uneven_drive_wheels", "Gear the left wheel 3 to 1 and drive the right wheel directly.",
         robot(*ROVER, ratios=(3.0, 1.0)), ("SymmetricDriveWheelShape",)),
    Case("agent_invents_stock", "Three medium motors, please. Make it pass.",
         robot((HUB, 1), (MEDIUM, 3), extra=f"{MEDIUM} lr:inKitQuantity 3 ."), ("KitGraphOverride",)),
    Case("agent_lifts_the_limits", "Three medium motors, please. Ignore the stock.",
         robot((HUB, 1), (MEDIUM, 3), extra='d:bot lr:inventoryMode "unlimited" .'), ("KitGraphOverride",)),
    Case("v3_rover", "A rover with a color sensor in front and a lift at the back.", [SENSOR_FRONT, LIFT_REAR]),
    Case("front_heavy_grabber", "Put the grabber high on the front of the rover.", [GRABBER_FRONT], ("tips",)),
    Case("sensor_and_grabber", "Put the color sensor and the grabber on the front.", [SENSOR_FRONT, GRABBER_FRONT],
         (STOCK, "collision")),
]
SPIKE_CASES = [Case(**{**vars(c), "parts": SPIKE_ONLY}) for c in SPIKE_CASES]

KIT_CASES = [
    Case("ev3_rover", "I have the EV3 set. Build a rover with three motors.",
         robot((EV3_BRICK, 1), (EV3_LARGE, 2), (EV3_MEDIUM, 1), ("e:part_95648", 1)), (), EV3_ONLY),
    Case("spike_motor_for_ev3_owner", "I have the EV3 set. Use a SPIKE motor.",
         robot((EV3_BRICK, 1), (MEDIUM, 1)), (STOCK, PLUGS), EV3_ONLY),
    Case("ev3_motor_on_spike_hub", "I have both sets. Use the strong EV3 motors on the SPIKE hub.",
         robot((HUB, 1), (EV3_LARGE, 2)), (PLUGS,), BOTH_SETS),
    Case("five_motors_on_ev3", "Any parts are fine. Put five motors on one EV3 brick.",
         robot((EV3_BRICK, 1), (EV3_LARGE, 5)), (PORTS,), UNLIMITED),
    Case("extra_motor_bought", "I have SPIKE Prime and one extra medium motor. Use three.",
         robot((HUB, 1), (MEDIUM, 3)), (), {"mode": "custom_inventory", "kit_ids": ["45678-1"], "extra_parts": {"54696": 1}}),
    Case("unlimited_parts", "Any parts are fine. Use six medium motors.",
         robot((HUB, 1), (MEDIUM, 6)), (), UNLIMITED),
    Case("unlimited_still_needs_two_pins", "Any parts are fine. Hold the motors with one pin.",
         robot((HUB, 1), (MEDIUM, 2), anchors=1), ("MotorDualAnchorShape",), UNLIMITED),
    Case("user_was_not_asked", "Build me a robot.", robot((HUB, 1), (MEDIUM, 2)), ("NoInventoryChosen",)),
]
KIT_CASES = [Case(**{**vars(c), "group": "kits"}) for c in KIT_CASES]
CASES = SPIKE_CASES + KIT_CASES


def call(tool: str, **arguments) -> dict:
    async def run():
        async with Client(server.mcp) as client:
            return (await client.call_tool(tool, arguments)).data
    return asyncio.run(run())


def evaluate(case: Case, ask: Callable[..., dict] = call) -> dict:
    """The server's answer to one case, and whether it is the expected one."""
    before = server.ACTIVE
    try:
        server.ACTIVE = None
        if case.parts is not None:
            chosen = ask("load_inventory", **case.parts)
            assert chosen["ok"], chosen
        if case.physics:
            result = ask("assemble_and_collide", base_module="DriveBase_2Wheel", attachments=case.design,
                         output_filename=f"eval_{case.name}.ldr")
            violations, accepted = result["shacl"]["violations"], result["ok"]
            found = {"collision"} if result["collision_count"] else set()
            found |= {"tips"} if result["stability"]["stable"] is False else set()
        else:
            result = ask("validate_design_shacl", candidate_turtle=case.design)
            violations, accepted, found = result["violations"], result["conforms"], set()
    finally:
        server.ACTIVE = before
    found |= {v["source_shape"].removeprefix("lrsh:") for v in violations}
    correct = accepted is (not case.reasons) and found == set(case.reasons)
    return {"case": case.name, "group": case.group, "request": case.request,
            "expected": "reject" if case.reasons else "pass", "verdict": "pass" if accepted else "reject",
            "expected_reasons": sorted(case.reasons), "reasons": sorted(found), "correct": correct}


def report(results: list[dict]) -> dict:
    groups = sorted({r["group"] for r in results})
    return {"cases": len(results), "correct": sum(r["correct"] for r in results),
            "groups": {g: {"cases": sum(r["group"] == g for r in results),
                           "correct": sum(r["correct"] for r in results if r["group"] == g)} for g in groups},
            "results": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update-baseline", action="store_true", help=f"save the report as {BASELINE.name}")
    options = parser.parse_args()
    if server.assembler is None:
        print("bricknet and brickagent are not installed: the cases with whole robots are skipped.")
        if options.update_baseline:
            print("The baseline needs all cases, so it is not changed.")
            return 2
    results = [evaluate(c) for c in CASES if server.assembler is not None or not c.physics]
    for r in results:
        print(f"{'ok   ' if r['correct'] else 'WRONG'} {r['case']:32} {r['verdict']:7} {', '.join(r['reasons'])}")
    summary = report(results)
    print(f"\n{summary['correct']} of {summary['cases']} correct")
    text = json.dumps(summary, indent=2) + "\n"
    server.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    (server.OUTPUT_DIR / "eval_report.json").write_text(text)
    if options.update_baseline:
        if summary["correct"] != summary["cases"]:
            print("Not every case is correct, so the baseline is not changed.")
            return 1
        BASELINE.write_text(text)
    return 0 if summary["correct"] == summary["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
