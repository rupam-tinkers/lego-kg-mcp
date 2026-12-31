"""Geometry and physics behind the assemble_and_collide tool.

Pure placement math (SE(3) port mating, LDraw reading and writing) plus the BrickNet
collision, joint-graph and PyBullet gravity checks. Nothing here touches RDF: server.py
owns the knowledge graph and passes in plain values.

Frame (LDraw, LDU): +X right, +Y down, +Z front; 20 LDU = 1 stud. Poses are 4x4 matrices
mapping a part's or module's own frame into the robot frame, which is the base module's.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import brickagent as ba
import numpy as np
import pybullet as pb
# Private, hence the pinned version in pyproject.toml: collider vertices and mass moments per part.
# brickagent's own gravity test is not used because its masses cannot be set (see MASS_GRAMS).
from brickagent.physics import LDU, _mesh
from bricknet import parse_ldr
from bricknet.collision import colliding_pairs, data_dir, penetration
from bricknet.data import load_catalog
from scipy.spatial import ConvexHull, QhullError
from scipy.spatial.transform import Rotation

GRAVITY_SECONDS = 2
TIME_STEP = 1 / 1000
MAX_DISPLACEMENT = 4.0  # LDU any point may move in that time before the robot counts as falling.
GROUND_TOLERANCE = 0.5  # LDU
CONTACT_TOLERANCE = 0.05  # LDU; a larger one would count part of a wheel's curve as touching the ground.
NARROW_MARGIN = 10.0  # LDU (half a stud) between the centre of mass and the tipping edge
PORT_TOLERANCE = 0.01  # LDU

# SPIKE Prime's motors and Color Sensor are LDraw shortcuts "body + coiled cable", and BrickNet only
# ships colliders for the rigid bodies: {LDraw id: (BrickNet stem, body origin along the part's Z)}.
# The cable is flexible, so it is not collision-checked.
COLLIDER_BODY = {
    "54696p01c01": ("54696p01", 0.0),
    "54675c01": ("54675", 0.0),
    "37308c01": ("37308", -49.0),
    "39370": ("39370c01", 0.0),  # The castor socket's collider includes its ball ...
    "95646c01": ("95646", 0.0),  # EV3 Brick with six AA batteries; the rechargeable one is 18 LDU thicker.
}
IDENTITY = np.eye(4)

# Collider volume x ABS density is close for beams, gears and wheels, but electronics are hollow
# shells in BrickNet: the hub would weigh 35 g and front-heavy robots would wrongly tip over.
# Catalogue weights from bricklink.com; LEGO's hub fact sheet also says 63 g without battery.
MASS_GRAMS = {
    "45601": 63.1 + 86.7,  # Hub plus its battery (45610)
    "54696p01c01": 49.5,
    "54675c01": 71.0,
    "37308c01": 12.9,
    "95646c01": 180.0 + 6 * 23,  # EV3 Brick plus six AA alkaline batteries
    "95658": 80.7,
    "99455": 38.3,
    "95650": 13.7,
}
CASTOR_BALL, CASTOR_SOCKET, CASTOR_DROP = "52629", "39370", 46.0  # ... seated this far down its Y.


class AssemblyError(ValueError):
    """The request cannot be turned into a placed robot."""


@dataclass(frozen=True, eq=False)  # Compared by identity: two lines may be equal, and poses are arrays.
class Part:
    """One LDraw type-1 line."""

    ldraw_id: str
    color: str
    pose: np.ndarray

    def moved(self, by: np.ndarray) -> "Part":
        return Part(self.ldraw_id, self.color, by @ self.pose)


@dataclass
class Module:
    """One placed copy of a sub-assembly, with the connecting pins that attach it."""

    name: str  # Unique in the robot, e.g. "GearBox_3to1" or "GearBox_3to1#2"
    source: str  # Key in ports.json
    pose: np.ndarray
    ports: dict[str, dict]  # In the robot frame
    steps: list[list[Part]]  # In the robot frame
    pins: list[Part] = field(default_factory=list)

    @property
    def parts(self) -> list[Part]:
        return [*self.pins, *(p for step in self.steps for p in step)]


# --- SE(3) --------------------------------------------------------------------------


def rotation(axis: np.ndarray, degrees: float) -> np.ndarray:
    """Right-handed rotation about a unit axis (Rodrigues), exact for quarter turns."""
    quarter = degrees / 90
    if quarter == round(quarter):
        s, c = [(0, 1), (1, 0), (0, -1), (-1, 0)][round(quarter) % 4]
    else:
        s, c = np.sin(np.radians(degrees)), np.cos(np.radians(degrees))
    x, y, z = axis
    cross = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + s * cross + (1 - c) * cross @ cross


def align(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Smallest rotation taking unit vector a to b. A half turn is made about the vertical, so a
    module swung round to the other side stays upright (about X if the axis itself is vertical)."""
    cosine = float(a @ b)
    if cosine < -1 + 1e-9:
        hinge = np.array([0.0, 1.0, 0.0]) if abs(a[1]) < 0.9 else np.array([1.0, 0.0, 0.0])
        hinge = hinge - (hinge @ a) * a
        hinge /= np.linalg.norm(hinge)
        return 2 * np.outer(hinge, hinge) - np.eye(3)
    v = np.cross(a, b)
    cross = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + cross + cross @ cross / (1 + cosine)


def mating_pose(from_port: dict, to_port: dict, roll_deg: float = 0.0) -> np.ndarray:
    """Pose of a module whose from_port (module frame) meets to_port (robot frame) face to face:
    equal positions, opposite axes, then rolled about to_port's axis."""
    facing = np.array(to_port["axis"], float)
    turn = rotation(facing, roll_deg) @ align(np.array(from_port["axis"], float), -facing)
    pose = np.eye(4)
    pose[:3, :3] = turn
    pose[:3, 3] = np.array(to_port["position_ldu"], float) - turn @ np.array(from_port["position_ldu"], float)
    return pose


def place_port(port: dict, pose: np.ndarray) -> dict:
    """A port carried into the robot frame."""
    return {
        "port_name": port["port_name"],
        "connector_family": port["connector_family"],
        "position_ldu": pose[:3, :3] @ np.array(port["position_ldu"], float) + pose[:3, 3],
        "axis": pose[:3, :3] @ np.array(port["axis"], float),
    }


def meets(a: dict, b: dict) -> bool:
    """Whether two ports in the robot frame coincide and face each other."""
    return (np.linalg.norm(a["position_ldu"] - b["position_ldu"]) < PORT_TOLERANCE
            and float(a["axis"] @ b["axis"]) < -1 + 1e-6)


# --- LDraw --------------------------------------------------------------------------


def read_steps(text: str) -> list[list[Part]]:
    """The type-1 lines of a flat LDraw model, split at 0 STEP. Empty steps are dropped."""
    steps: list[list[Part]] = [[]]
    for raw in text.splitlines():
        token = raw.split()
        if token[:1] == ["1"] and len(token) >= 15:
            values = np.array(token[2:14], float)
            pose = np.eye(4)
            pose[:3, 3], pose[:3, :3] = values[:3], values[3:].reshape(3, 3)
            steps[-1].append(Part(" ".join(token[14:]).removesuffix(".dat"), token[1], pose))
        elif token[:2] == ["0", "STEP"]:
            steps.append([])
    return [s for s in steps if s]


def write_line(part: Part) -> str:
    values = (*part.pose[:3, 3], *part.pose[:3, :3].ravel())
    numbers = " ".join(f"{round(float(v), 9) + 0.0:.9f}".rstrip("0").rstrip(".") for v in values)
    return f"1 {part.color} {numbers} {part.ldraw_id}.dat"


def write_ldr(title: str, filename: str, modules: Iterable[tuple[str, list[list[Part]]]]) -> str:
    """Flat LDraw text with a 0 STEP after every building step, so also between modules."""
    lines = [f"0 {title}", f"0 Name: {filename}", "0 Author: rupam-tinkers",
             "0 !LDRAW_ORG Unofficial_Model", "0 BFC CERTIFY CCW", ""]
    for name, steps in modules:
        lines.append(f"0 // Module: {name}")
        for step in steps:
            lines += [*map(write_line, step), "0 STEP"]
    return "\n".join(lines) + "\n"


# --- export for SimStudio -----------------------------------------------------------


@lru_cache(maxsize=512)
def library_part(library: Path, ldraw_id: str) -> tuple[str, str]:
    """(id, text) of an official part, following "~Moved to" redirects. Unknown parts have no text."""
    path = library / "parts" / f"{ldraw_id.replace(chr(92), '/').lower()}.dat"
    if not path.is_file():
        return ldraw_id, ""
    text = path.read_text(encoding="utf-8", errors="replace")
    moved = re.match(r"0 ~Moved to (\S+)", text)
    return library_part(library, moved[1]) if moved else (ldraw_id, text)


def rigid_components(library: Path, part: Part) -> list[Part]:
    """The part itself or, for an LDraw shortcut "rigid body + coiled cable", its rigid components.

    Motors come out as a body and a drive hub, so a physics engine can turn the hub. A motor body or
    a wheel with a moulded tyre is one rigid piece in LDraw as well, so it is left whole.
    """
    _, text = library_part(library, part.ldraw_id)
    if not re.search(r"^0 !LDRAW_ORG Shortcut\b", text, re.M):
        return [part]
    rigid, cabled = [], False
    for child in (p for step in read_steps(text) for p in step):
        ldraw_id, child_text = library_part(library, child.ldraw_id)
        if "Coiled Cable" in child_text.partition("\n")[0]:
            cabled = True
        else:
            color = part.color if child.color == "16" else child.color
            rigid.append(Part(ldraw_id, color, part.pose @ child.pose))
    return rigid if cabled else [part]


def flatten_for_simstudio(text: str, library: Path) -> str:
    """The model as plain type-1 lines that a rigid-body simulator can use.

    Submodels ("0 FILE" blocks) are multiplied out into robot coordinates, and shortcuts with a
    flexible cable are replaced by their rigid components. Steps and comments are kept.
    """
    sections: dict[str, list[str]] = {"": []}
    current = main = ""
    for line in text.splitlines():
        if match := re.match(r"\s*0\s+FILE\s+(.+?)\s*$", line, re.I):
            current = match[1].replace("\\", "/").lower()
            main = main or current
            sections[current] = []
        elif re.match(r"\s*0\s+NOFILE\b", line, re.I):
            current = ""
        else:
            sections[current].append(line)

    def expand(section: str, pose: np.ndarray, color: str, stack: tuple[str, ...]) -> list[str]:
        if section in stack:
            raise AssemblyError(f"Submodel {section!r} contains itself.")
        out = []
        for line in sections[section]:
            token = line.split()
            if token[:1] != ["1"] or len(token) < 15:
                if not stack or token[:2] == ["0", "STEP"]:  # Headers of submodels would be noise.
                    out.append(line)
                continue
            part = read_steps(line)[0][0].moved(pose)
            part = Part(part.ldraw_id, color if part.color == "16" else part.color, part.pose)
            name = " ".join(token[14:]).replace("\\", "/").lower()
            if name in sections:
                out += expand(name, part.pose, part.color, (*stack, section))
            else:
                out += map(write_line, rigid_components(library, part))
        return out

    return "\n".join(expand(main, IDENTITY, "16", ())) + "\n"


# --- connecting pins ----------------------------------------------------------------


def is_two_stud_pin(ldraw_id: str) -> bool:
    """Whether the part is a plain pin with one stud of length on each side of its origin."""
    if ldraw_id not in load_catalog().stem_to_id:
        return False
    lo, hi = ba.measure(ldraw_id)
    return bool(np.allclose((lo[0], hi[0]), (-20, 20), atol=0.1))


def pin_at(port: dict, ldraw_id: str, color: str) -> Part:
    """A pin centred on the port and lying along its axis (LDraw pins lie along X)."""
    x = port["axis"]
    up = np.array([0.0, 1.0, 0.0]) if abs(x[1]) < 0.9 else np.array([0.0, 0.0, 1.0])
    z = np.cross(x, up)
    z /= np.linalg.norm(z)
    pose = np.eye(4)
    pose[:3, :3] = np.column_stack([x, np.cross(z, x), z])
    pose[:3, 3] = port["position_ldu"]
    return Part(ldraw_id, color, pose)


# --- physical checks ----------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class Body:
    """A part as BrickNet collides it."""

    part: Part
    module: str
    stem: str
    pose: np.ndarray


def to_bodies(modules: list[Module]) -> tuple[list[Body], list[dict]]:
    """Collider bodies for every part, and descriptions of the parts that have none."""
    parts = [(p, m.name) for m in modules for p in m.parts]
    seats = [p.pose @ np.array([0, CASTOR_DROP, 0, 1]) for p, _ in parts if p.ldraw_id == CASTOR_SOCKET]
    out, unchecked = [], []
    for part, module in parts:
        if part.ldraw_id == CASTOR_BALL and any(np.linalg.norm(s - part.pose[:, 3]) < 0.01 for s in seats):
            continue  # Already part of its socket's collider.
        stem, along = COLLIDER_BODY.get(part.ldraw_id, (part.ldraw_id, 0.0))
        if stem not in load_catalog().stem_to_id or not (data_dir() / "cvx" / f"{stem}.cvx.obj").is_file():
            unchecked.append(describe(part, module))
            continue
        offset = np.eye(4)
        offset[2, 3] = along
        out.append(Body(part, module, stem, part.pose @ offset))
    return out, unchecked


def describe(part: Part, module: str) -> dict:
    return {"ldraw_id": part.ldraw_id, "module": module,
            "position_ldu": [round(float(v), 3) + 0.0 for v in part.pose[:3, 3]]}


def find_collisions(bodies: list[Body]) -> list[dict]:
    """Part pairs overlapping by more than BrickNet's 1 LDU tolerance, deepest first. A pin or axle
    seated in its hole stays within that tolerance, so mated joints need no exemption."""
    ids = [load_catalog().stem_to_id[b.stem] for b in bodies]
    found = []
    for i, j in colliding_pairs(ids, [b.pose for b in bodies]):
        a, b = bodies[i], bodies[j]
        found.append({
            "part_a": describe(a.part, a.module),
            "part_b": describe(b.part, b.module),
            "penetration_ldu": round(penetration(ids[i], a.pose, ids[j], b.pose), 2),
        })
    return sorted(found, key=lambda c: (-c["penetration_ldu"], str(c["part_a"]), str(c["part_b"])))


def joint_graph(bodies: list[Body]):
    """BrickNet's detected connections; indices are positions in `bodies`."""
    lines = (write_line(Part(b.stem, "16", b.pose)) for b in bodies)
    return parse_ldr("0 robot\n" + "\n".join(lines) + "\n")


def loose_modules(modules: list[Module], bodies: list[Body], graph) -> list[str]:
    """Modules with no chain of typed joints to the base module."""
    reached = {modules[0].name}
    groups = [{bodies[i].module for i in component} for component in graph.components]
    while True:
        grown = reached.union(*(g for g in groups if g & reached))
        if grown == reached:
            return [m.name for m in modules if m.name not in reached]
        reached = grown


def on_output_hub(motor: str, hole) -> bool:
    """Whether a motor's pin hole turns with its output instead of being part of the housing."""
    x, y, z = hole.at
    if motor == "95658":  # EV3 large: four holes around the shaft, which runs along X.
        return abs(hole.axis[0]) > 0.9 and np.hypot(y, z) < 25
    if motor == "99455":  # EV3 medium: only the cross hole turns.
        return False
    return y < -35 and abs(hole.axis[1]) > 0.9  # SPIKE: holes along the shaft at y = -40.


def anchor_count(bodies: list[Body], graph, motor: int) -> int:
    """Pins that fix a motor's housing to at least one other part (its output hub does not count)."""
    neighbours: dict[int, list[tuple[int, int]]] = {}  # part -> (own connector, other part)
    for e in graph.edges:
        neighbours.setdefault(e["a"], []).append((e["a_conn"], e["b"]))
        neighbours.setdefault(e["b"], []).append((e["b_conn"], e["a"]))
    holes = ba.connectors(bodies[motor].stem)
    anchors = set()
    for own, pin in neighbours.get(motor, ()):
        hole = holes[own]
        if hole.type == "socket" and not on_output_hub(bodies[motor].stem, hole) and any(j != motor for _, j in neighbours[pin]):
            anchors.add(pin)
    return len(anchors)


def part_at_port(module: Module, port: dict) -> str | None:
    """LDraw id of the module part whose connector opens at the port."""
    best = None
    for body in to_bodies([module])[0]:
        if body.part in module.pins:
            continue
        rot, at = body.pose[:3, :3], body.pose[:3, 3]
        for c in ba.connectors(body.stem):
            if c.kind != "axle" or abs(float(rot @ np.array(c.axis) @ port["axis"])) < 1 - 1e-6:
                continue
            mouth = rot @ np.array(c.at) + at + c.length * port["axis"]
            gap = float(np.linalg.norm(mouth - port["position_ldu"]))
            if gap < 2 and (best is None or gap < best[0]):  # An axle's connector stops short of its tip.
                best = gap, body.part.ldraw_id
    return best and best[1]


def moments(body: Body) -> np.ndarray:
    """Second, first and zeroth mass moments about the robot origin, in kg and LDU."""
    own = _mesh(body.stem)[3]
    if grams := MASS_GRAMS.get(body.part.ldraw_id):
        own = own * (grams / 1000 / own[3, 3])
    return body.pose @ own @ body.pose.T


def vertices(body: Body) -> np.ndarray:
    return _mesh(body.stem)[0] @ body.pose[:3, :3].T + body.pose[:3, 3]


def support_margin(points: np.ndarray, ground: float, center: np.ndarray) -> float | None:
    """Horizontal distance in LDU from the centre of mass to the nearest edge of the support
    polygon: negative when it lies outside, so the robot tips. None without a polygon."""
    feet = points[points[:, 1] > ground - CONTACT_TOLERANCE][:, [0, 2]]
    try:
        edges = ConvexHull(feet).equations
    except (QhullError, ValueError):
        return None
    return round(-float((edges[:, :2] @ center[[0, 2]] + edges[:, 2]).max()), 1)


def simulate(bodies: list[Body], components: list[list[int]], points: list[np.ndarray], ground: float) -> list[float]:
    """Furthest any point of each rigid component moves under gravity, in LDU, up to just past the limit.

    Components meet only the ground, not each other: one that merely rests on another is loose.
    """
    client = pb.connect(pb.DIRECT)
    try:
        pb.setPhysicsEngineParameter(fixedTimeStep=TIME_STEP, numSubSteps=1, deterministicOverlappingPairs=1,
                                     useSplitImpulse=0, contactSlop=0.01, contactERP=0.5, physicsClientId=client)
        pb.setGravity(0, 9.81 / LDU, 0, physicsClientId=client)
        plane = pb.createCollisionShape(pb.GEOM_PLANE, planeNormal=(0, -1, 0), physicsClientId=client)
        floor = pb.createMultiBody(0, plane, basePosition=(0, ground, 0), physicsClientId=client)
        pb.changeDynamics(floor, -1, lateralFriction=1, restitution=0, physicsClientId=client)
        pb.setCollisionFilterGroupMask(floor, -1, 2, 1, physicsClientId=client)
        placed = []
        for component in components:
            total = sum(moments(bodies[i]) for i in component)
            mass = float(total[3, 3])
            center = total[:3, 3] / mass
            second = total[:3, :3] - mass * np.outer(center, center)
            diagonal, axes = np.linalg.eigh(np.trace(second) * np.eye(3) - second)
            axes[:, 0] *= np.sign(np.linalg.det(axes))
            cloud = np.concatenate([points[i] for i in component])
            local = (cloud[ConvexHull(cloud).vertices] - center) @ axes
            shape = pb.createCollisionShape(pb.GEOM_MESH, vertices=local.tolist(), physicsClientId=client)
            body = pb.createMultiBody(mass, shape, basePosition=center,
                                      baseOrientation=Rotation.from_matrix(axes).as_quat(), physicsClientId=client)
            pb.changeDynamics(body, -1, localInertiaDiagonal=diagonal, lateralFriction=1, frictionAnchor=1,
                              linearDamping=0, angularDamping=0, physicsClientId=client)
            pb.setCollisionFilterGroupMask(body, -1, 1, 2, physicsClientId=client)
            placed.append((body, local, center, axes))
        peaks = [0.0] * len(placed)
        for step in range(1, round(GRAVITY_SECONDS / TIME_STEP) + 1):
            pb.stepSimulation(physicsClientId=client)
            if step % 10:
                continue
            for n, (body, local, center, axes) in enumerate(placed):
                if peaks[n] <= MAX_DISPLACEMENT:
                    at, spin = pb.getBasePositionAndOrientation(body, physicsClientId=client)
                    shift = local @ (Rotation.from_quat(spin).as_matrix() - axes).T + (np.array(at) - center)
                    peaks[n] = max(peaks[n], float(np.linalg.norm(shift, axis=1).max()))
            if min(peaks) > MAX_DISPLACEMENT:
                break
        return peaks
    finally:
        pb.disconnect(physicsClientId=client)


def settle(modules: list[Module], bodies: list[Body], graph) -> dict:
    """Simulated gravity with the robot standing on its lowest point. Parts joined to each other
    form one rigid body, so this finds tipping and loose parts, not weak joints."""
    points = [vertices(b) for b in bodies]
    ground = max(float(p[:, 1].max()) for p in points)  # +Y is down.
    clearance = {m.name: min((ground - float(p[:, 1].max()) for p, b in zip(points, bodies) if b.module == m.name),
                             default=None) for m in modules}
    peaks = simulate(bodies, graph.components, points, ground)
    falling = [c for c, peak in zip(graph.components, peaks) if peak > MAX_DISPLACEMENT]
    unstable = sorted({bodies[i].module for c in falling for i in c})
    total = sum(map(moments, bodies))
    center = total[:3, 3] / total[3, 3]
    margin = support_margin(np.concatenate(points), ground, center)
    if not falling:
        message = "The robot stands."
    elif len(graph.components) == 1:
        message = (f"The robot tips over: its centre of mass (x={center[0]:.0f}, z={center[2]:.0f} LDU) is not "
                   "over the ground contacts. Move heavy modules to the other side or add a counterweight.")
    else:
        message = f"Loose parts fall; they are in: {', '.join(unstable)}."
    return {
        "checked": True,
        "stable": not falling,
        "message": message,
        "max_displacement_ldu": round(max(peaks), 3),
        "displacement_limit_ldu": MAX_DISPLACEMENT,
        "simulated_seconds": GRAVITY_SECONDS,
        "rigid_bodies": len(graph.components),
        "unstable_modules": unstable,
        "mass_g": round(float(total[3, 3]) * 1000, 1),
        "center_of_mass_ldu": [round(float(v), 1) + 0.0 for v in center],
        "support_margin_ldu": margin,
        "ground_clearance_ldu": {k: None if v is None else round(v, 2) + 0.0 for k, v in clearance.items()},
    }
