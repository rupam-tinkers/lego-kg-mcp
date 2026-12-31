"""Pybricks starter programs: read a robot's layout and write a first program for it. No RDF and no physics."""

import keyword
import re
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction

LDU_MM = 0.4  # 20 LDU = 1 stud = 8 mm
MAX_SPEED_MM_S = 200
ATTACHMENT_SPEED_DEG_S = 200

# Hub profile in the ontology -> (Pybricks hub class, module of its motors and sensors).
HUBS = {
    "SpikePrimeHubProfile": ("PrimeHub", "pupdevices"),
    "EV3BrickProfile": ("EV3Brick", "ev3devices"),
}
# Same profile as SPIKE Prime, but its own class in Pybricks.
HUB_CLASS_BY_PART = {"67718": "InventorHub"}

# (module, ontology class) -> (Pybricks class, a reading to print).
SENSORS = {
    ("pupdevices", "ColorSensor"): ("ColorSensor", "reflection()"),
    ("pupdevices", "DistanceSensor"): ("UltrasonicSensor", "distance()"),
    ("pupdevices", "ForceSensor"): ("ForceSensor", "force()"),
    ("ev3devices", "ColorSensor"): ("ColorSensor", "reflection()"),
    ("ev3devices", "DistanceSensor"): ("UltrasonicSensor", "distance()"),
    ("ev3devices", "InfraredSensor"): ("InfraredSensor", "distance()"),
    ("ev3devices", "TouchSensor"): ("TouchSensor", "pressed()"),
}
SENSOR_BY_PART = {"99380": ("GyroSensor", "angle()")}

# Tyre included, measured on the LDraw models. The name of the SPIKE wheel says 57, but the wheel is
# 56 mm: LEGO's app counts 17.5 cm for one turn.
WHEEL_DIAMETER_MM = {"39367pat0001": 56.0, "39367pat0002": 56.0}


class StarterCodeError(ValueError):
    """No program can be written for this robot; the message says why."""


@dataclass
class Device:
    role: str  # Variable name in the program, e.g. "left_motor" or "color_sensor".
    name: str
    motor: bool
    port: str = ""
    code: tuple[str, str] | None = None  # Sensors: (Pybricks class, reading).


@dataclass
class Robot:
    hub_class: str
    module: str
    devices: list[Device]
    wheel_diameter_mm: float | None = None
    axle_track_mm: float | None = None
    gears: tuple[int, int] = (1, 1)
    notes: list[str] = field(default_factory=list)


def wheel_diameter(parts: list[tuple[str, str]], wheel: tuple[str, str]) -> float | None:
    """Outer diameter in mm for a wheel (number, name), from its name or from that of a tyre in `parts`."""
    if wheel[0] in WHEEL_DIAMETER_MM:
        return WHEEL_DIAMETER_MM[wheel[0]]
    tyres = [name for _, name in parts if name.startswith("Tyre")]
    if "Tire" not in wheel[1] and "Tyre" not in wheel[1]:
        if len(set(tyres)) != 1:
            return None  # A rim without its tyre, or several kinds of tyres.
        return _first_size(tyres[0])
    return _first_size(wheel[1])


def _first_size(name: str) -> float | None:
    found = re.search(r"(\d+(?:\.\d+)?) x \d", name)
    return float(found.group(1)) if found else None


def drive_wheels(wheels: list[tuple[str, tuple]], motors: list[tuple[str, tuple]]) -> tuple | None:
    """(wheel number, axle track in LDU, indexes of the left and right motor or None) for the pair of equal
    wheels that share an axle line. Positions are LDraw (x, y, z) with +X right and +Z front."""
    pairs = []
    for i, (kind, (x1, y1, z1)) in enumerate(wheels):
        for other, (x2, y2, z2) in wheels[i + 1:]:
            if kind == other and abs(y1 - y2) < 1 and abs(z1 - z2) < 1 and abs(x1 - x2) > 20:
                on_axle = sorted((m[1][0], n) for n, m in enumerate(motors)
                                 if abs(m[1][1] - y1) < 1 and abs(m[1][2] - z1) < 1)
                direct = (on_axle[0][1], on_axle[-1][1]) if len(on_axle) == 2 else None
                pairs.append((direct is not None, abs(x1 - x2), kind, direct))
    if not pairs:
        return None
    driven = [p for p in pairs if p[0]] or pairs
    if len(driven) > 1:
        raise StarterCodeError("The robot has several pairs of wheels that could drive it. Describe it as a "
                               "Turtle design with lr:DriveWheel nodes instead.")
    _, track, kind, direct = driven[0]
    return kind, track, direct


def gears_for(ratio: float, meshes: list[tuple[int, int]]) -> tuple[int, int]:
    """Teeth (motor gear, wheel gear) for a reduction, from the design's own gears if they match."""
    for driver, driven in meshes:
        if abs(driven / driver - ratio) <= 0.01:
            return driver, driven
    simple = Fraction(ratio).limit_denominator(40)
    return simple.denominator, simple.numerator


def assign_ports(devices: list[Device], groups: list[tuple[set, bool, bool]], port_map: dict[str, str] | None) -> None:
    """Give every device a port. `groups` has (port labels, takes motors, takes sensors) of the hub."""
    accepts = {label: (motors, sensors) for labels, motors, sensors in groups for label in labels}
    roles = {d.role: d for d in devices}
    chosen = {role: str(port).strip().upper().removeprefix("PORT.").removeprefix("S") if str(port) else ""
              for role, port in (port_map or {}).items()}
    if unknown := sorted(set(chosen) - set(roles)):
        raise StarterCodeError(f"port_map: unknown {', '.join(unknown)}. This robot has: {', '.join(roles)}.")
    if twice := [p for p, n in Counter(chosen.values()).items() if n > 1]:
        raise StarterCodeError(f"port_map: port {twice[0]} is used twice.")
    for role, port in chosen.items():
        if port not in accepts:
            raise StarterCodeError(f"port_map: the hub has no port {port}. It has {', '.join(sorted(accepts))}.")
        if not accepts[port][0 if roles[role].motor else 1]:
            raise StarterCodeError(f"port_map: port {port} does not take a {'motor' if roles[role].motor else 'sensor'}.")
        roles[role].port = port
    taken = set(chosen.values())
    preferred = {"left_motor": "B", "right_motor": "C"}
    # Drive motors first, then attachments, then sensors; each gets the first free port that fits.
    for d in sorted(devices, key=lambda d: (d.role not in preferred, not d.motor)):
        if not d.port:
            free = [p for p in sorted(accepts) if p not in taken and accepts[p][0 if d.motor else 1]]
            if not free:
                raise StarterCodeError(f"The hub has no free port for {d.role} ({d.name}).")
            wanted = preferred.get(d.role)
            d.port = wanted if wanted in free else free[0]
            taken.add(d.port)


def port_code(label: str) -> str:
    return f"Port.S{label}" if label.isdigit() else f"Port.{label}"


def write_program(title: str, robot: Robot, limit_deg: int) -> str:
    """The Pybricks program as text."""
    drive = {d.role: d for d in robot.devices if d.role in ("left_motor", "right_motor")}
    attachments = [d for d in robot.devices if d.motor and d.role not in drive]
    sensors = [d for d in robot.devices if d.code]
    assert all(d.role.isidentifier() and not keyword.iskeyword(d.role) for d in robot.devices)

    title = re.sub(r"[^\w .,+()-]", " ", title).strip()
    out = [f'"""Starter program for {title}.', "",
           "Made by generate_pybricks_stub. It needs the Pybricks firmware (https://pybricks.com), not LEGO's own.",
           "For the first run, hold the robot with its wheels off the ground.", '"""', "",
           f"from pybricks.hubs import {robot.hub_class}"]
    classes = sorted({"Motor" for d in robot.devices if d.motor} | {d.code[0] for d in sensors})
    if classes:
        out.append(f"from pybricks.{robot.module} import {', '.join(classes)}")
    names = (["Direction"] if drive else []) + (["Port"] if classes else []) + (["Stop"] if attachments else [])
    if names:
        out.append(f"from pybricks.parameters import {', '.join(names)}")
    if drive:
        out.append("from pybricks.robotics import DriveBase")
    if attachments:
        out.append("from pybricks.tools import wait")
    out += ["", f"hub = {robot.hub_class}()", ""]

    if drive:
        # SPIKE motors point outwards, so the left one turns the other way round to drive forward.
        # EV3 large motors are normally both mounted the same way round.
        left = "COUNTERCLOCKWISE" if robot.module == "pupdevices" else "CLOCKWISE"
        gears = f", gears=[{robot.gears[0]}, {robot.gears[1]}]" if robot.gears[0] != robot.gears[1] else ""
        out += ["# Drive motors. If the robot turns on the spot instead of driving straight, change CLOCKWISE to",
                "# COUNTERCLOCKWISE (or back) for one motor. If it drives backwards, change both.",
                f"left_motor = Motor({port_code(drive['left_motor'].port)}, Direction.{left}{gears})",
                f"right_motor = Motor({port_code(drive['right_motor'].port)}, Direction.CLOCKWISE{gears})",
                "",
                f"WHEEL_DIAMETER = {robot.wheel_diameter_mm:g}  # mm. Drives too far? Make it a little larger.",
                f"AXLE_TRACK = {robot.axle_track_mm:g}  # mm between the middles of the wheels. Turns too far? Smaller.",
                f"MAX_SPEED = {MAX_SPEED_MM_S}  # mm/s",
                "robot = DriveBase(left_motor, right_motor, WHEEL_DIAMETER, AXLE_TRACK)",
                "robot.settings(straight_speed=MAX_SPEED)", ""]
    if attachments:
        out += ["# Attachment motors. Before you start the program, put each attachment in the middle of its travel:",
                "# that position is 0 degrees.",
                f"ATTACHMENT_LIMIT = {limit_deg}  # degrees each way. More can break the attachment.",
                f"ATTACHMENT_SPEED = {ATTACHMENT_SPEED_DEG_S}  # degrees per second"]
        for d in attachments:
            out += [f"{d.role} = Motor({port_code(d.port)})  # {d.name}", f"{d.role}.reset_angle(0)"]
        out += ["", "",
                "def move_to(motor, angle):",
                '    """Turn an attachment motor to an angle within the limit. Lets go if it gets stuck."""',
                "    angle = max(-ATTACHMENT_LIMIT, min(ATTACHMENT_LIMIT, angle))",
                "    motor.run_target(ATTACHMENT_SPEED, angle, Stop.HOLD, wait=False)",
                "    while not motor.done():",
                "        if motor.stalled():",
                "            motor.stop()",
                '            print("Attachment is stuck at", motor.angle(), "degrees")',
                "            return False",
                "        wait(10)",
                "    return True", "", ""]
    for d in sensors:
        out.append(f"{d.role} = {d.code[0]}({port_code(d.port)})  # {d.name}")
    out += [""] if sensors else []

    out += ["# --- Your program starts here ---", "hub.speaker.beep()"]
    out += [f'print("{d.role}:", {d.role}.{d.code[1]})' for d in sensors]
    if drive:
        out += ["robot.straight(300)  # 30 cm forward", "# robot.turn(90)  # Turn right"]
    out += [f"# move_to({d.role}, 45)" for d in attachments]
    return "\n".join(out) + "\n"
