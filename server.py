"""lego-kg-mcp: ground LEGO robotics designs in the SPIKE Prime knowledge graph.

A FastMCP server (stdio by default) exposing three tools over the
lego-robotics-kg repository and two over the lego-subassemblies-ldr library:

* query_kg_sparql       read-only SPARQL SELECT / ASK over ontology + kit graph
* validate_design_shacl pySHACL validation of a candidate lr:RobotDesign
* list_remaining_parts  kit inventory, optionally net of a candidate design
* list_subassemblies    pre-built modules and their attachment ports
* assemble_and_collide  snap modules together, then check SHACL, collisions and gravity

The checkouts are located via the LEGO_KG_DIR and LEGO_SUBASSEMBLIES_DIR environment
variables, defaulting to sibling directories named after the repositories. LDRAW_DIR
(default ~/.ldraw) is the LDraw parts library, only needed for the SimStudio copies.
assemble_and_collide also needs bricknet and brickagent (assembler.py); without them the
other four tools still work.

    python server.py                 # stdio
"""

import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastmcp import FastMCP
from pyshacl import validate
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD
from rdflib.plugins.sparql import prepareQuery

try:
    import assembler
except ImportError as exc:  # e.g. the uv environment without the "assembly" extra
    assembler, ASSEMBLER_MISSING = None, str(exc)

LR = Namespace("https://rupam-tinkers.github.io/lego-robotics-kg/ontology#")
LRDATA = Namespace("https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#")
LRSH = Namespace("https://rupam-tinkers.github.io/lego-robotics-kg/shapes#")
SH = Namespace("http://www.w3.org/ns/shacl#")

# Canonical project prefixes (lego-robotics-kg CLAUDE.md).
DEFAULT_PREFIXES = {
    "lr": str(LR),
    "lrdata": str(LRDATA),
    "lrsh": str(LRSH),
    "owl": str(OWL),
    "rdf": str(RDF),
    "rdfs": str(RDFS),
    "sh": str(SH),
    "xsd": str(XSD),
}

ONTOLOGY_FILE = Path("ontology") / "robotics_ontology.ttl"
KIT_FILE = Path("data") / "spike_prime_45678.ttl"
SHAPES_FILE = Path("ontology") / "constraints.shacl.ttl"

# SPARQL Update operations, plus SERVICE (federated queries would reach the network).
FORBIDDEN_SPARQL = re.compile(
    r"(?<![?$\w:])(INSERT|DELETE|DROP|CLEAR|LOAD|CREATE|COPY|MOVE|ADD|SERVICE)\b", re.IGNORECASE
)
# Strings, IRIs and comments, blanked before keyword scanning so `"DELETE"` or
# `<http://x/#create>` in a read-only query is not mistaken for an operation.
SPARQL_INERT = re.compile(
    r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\''
    r'|<[^<>"{}|^`\\\s]*>|#[^\n]*'
)
READ_QUERY_FORMS = {"SelectQuery": "SELECT", "AskQuery": "ASK"}

# A candidate design may only describe its own design nodes. These predicates
# state kit-catalogue facts or schema axioms; asserting them could fake stock,
# tooth counts, hub ports or class membership, or lift the stock limits, and so
# bypass the SHACL guardrails.
PROTECTED_PREDICATES = {
    LR.inKitQuantity, LR.rebrickablePartNum, LR.ldrawId, LR.partName, LR.colorName,
    LR.ldrawColorCode, LR.hasToothCount, LR.hasLengthStuds, LR.portCount, LR.hasPortType,
    LR.acceptsConnector, LR.meshesWith,
    LR.inKit, LR.setNumber, LR.portProtocol, LR.hasHubProfile, LR.hasPortGroup,
    LR.groupPortType, LR.acceptsDevice, LR.portLabel, LR.inventoryMode,
    RDFS.subClassOf, RDFS.subPropertyOf, RDFS.domain, RDFS.range,
    OWL.equivalentClass, OWL.equivalentProperty, OWL.sameAs,
}


@dataclass(frozen=True)
class KnowledgeGraph:
    kg_dir: Path
    ontology: Graph
    kit: Graph
    shapes: Graph
    merged: Graph  # ontology + kit: the read-only base graph


def resolve_kg_dir() -> Path:
    default = Path(__file__).resolve().parent.parent / "lego-robotics-kg"
    return Path(os.environ.get("LEGO_KG_DIR", default)).expanduser().resolve()


def load_kg(kg_dir: Path) -> KnowledgeGraph:
    """Parse the ontology, kit graph and SHACL shapes, failing clearly if any is missing."""
    paths = [kg_dir / f for f in (ONTOLOGY_FILE, KIT_FILE, SHAPES_FILE)]
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        raise FileNotFoundError(
            "lego-kg-mcp cannot start: missing knowledge-graph file(s): "
            + ", ".join(missing)
            + f". Set LEGO_KG_DIR to a lego-robotics-kg checkout (currently {kg_dir})."
        )
    graphs = []
    for path in paths:
        try:
            graphs.append(Graph().parse(path, format="turtle"))
        except Exception as exc:
            raise RuntimeError(f"lego-kg-mcp cannot start: {path} is not valid Turtle: {exc}") from exc
    ontology, kit, shapes = graphs
    merged = Graph()
    for prefix, ns in DEFAULT_PREFIXES.items():
        merged.bind(prefix, ns)
    merged += ontology
    merged += kit
    return KnowledgeGraph(kg_dir, ontology, kit, shapes, merged)


KG = load_kg(resolve_kg_dir())


def resolve_subassemblies_dir() -> Path:
    default = Path(__file__).resolve().parent.parent / "lego-subassemblies-ldr"
    return Path(os.environ.get("LEGO_SUBASSEMBLIES_DIR", default)).expanduser().resolve()


# Read on every call, so regenerating the library needs no server restart.
LEGO_SUBASSEMBLIES_DIR = resolve_subassemblies_dir()
LDRAW_DIR = Path(os.environ.get("LDRAW_DIR", "~/.ldraw")).expanduser()
OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"

mcp = FastMCP(
    name="lego-kg-mcp",
    instructions=(
        "Ground LEGO robotics designs against the SPIKE Prime RDF Knowledge Graph "
        "and SHACL physics/inventory constraints. To build a whole robot, call list_subassemblies, "
        "then assemble_and_collide, and fix every entry in its problems list."
    ),
)


# --- helpers ----------------------------------------------------------------------

def to_json(term: Any) -> Any:
    """Convert an RDF term to a JSON-friendly value."""
    if term is None:
        return None
    if isinstance(term, Literal):
        value = term.toPython()
        if isinstance(value, Decimal):
            return float(value)
        if isinstance(value, (bool, int, float, str)):
            return value
        return str(term)
    return str(term)


def compact(term: Any) -> str | None:
    if term is None:
        return None
    text = str(term)
    for prefix, ns in DEFAULT_PREFIXES.items():
        if text.startswith(ns) and len(text) > len(ns):
            return f"{prefix}:{text[len(ns):]}"
    return text


def with_sparql_prefixes(query: str) -> str:
    missing = [p for p in DEFAULT_PREFIXES
               if not re.search(rf"\bPREFIX\s+{p}\s*:", query, re.IGNORECASE)]
    return "".join(f"PREFIX {p}: <{DEFAULT_PREFIXES[p]}>\n" for p in missing) + query


def parse_candidate(turtle: str) -> Graph:
    """Parse candidate Turtle. Default prefixes are declared on the first line, so
    undeclared lr:/lrdata: work and parser line numbers stay those of the input."""
    header = " ".join(f"@prefix {p}: <{ns}> ." for p, ns in DEFAULT_PREFIXES.items())
    return Graph().parse(data=f"{header} {turtle}", format="turtle")


def protected_triples(design: Graph) -> list[str]:
    offending = []
    for s, p, o in design:
        if p in PROTECTED_PREDICATES or str(s).startswith((str(LR), str(LRDATA))):
            offending.append(f"{compact(s)} {compact(p)} {compact(o) if isinstance(o, URIRef) else o.n3()}")
    return sorted(offending)


def violation(source_shape: str, message: str, focus_node: str | None = None) -> dict:
    return {"source_shape": source_shape, "focus_node": focus_node, "result_path": None,
            "value_node": None, "message": message}


def failed_validation(source_shape: str, message: str) -> dict:
    return {"conforms": False, "violation_count": 1,
            "violations": [violation(source_shape, message)], "report_text": message}


def class_chain(cls: URIRef) -> list[str]:
    """Local names of a class and all its superclasses, most specific first."""
    chain, seen, frontier = [], set(), [cls]
    while frontier:
        current = frontier.pop(0)
        if current in seen or not isinstance(current, URIRef):
            continue
        seen.add(current)
        chain.append(str(current).removeprefix(str(LR)))
        frontier += sorted(KG.ontology.objects(current, RDFS.subClassOf), key=str)
    return chain


def part_categories() -> list[str]:
    classes = KG.ontology.transitive_subjects(RDFS.subClassOf, LR.Part)
    return sorted(str(c).removeprefix(str(LR)) for c in classes if isinstance(c, URIRef))


# --- tools ------------------------------------------------------------------------

@mcp.tool
def query_kg_sparql(sparql_query: str) -> dict:
    """Run a read-only SPARQL 1.1 SELECT or ASK query over the SPIKE Prime knowledge graph.

    The graph is ontology/robotics_ontology.ttl merged with data/spike_prime_45678.ttl.
    Kit parts are lrdata:part_<num> nodes typed with lr: robotics classes (e.g.
    lr:MediumMotor, lr:BevelGear, lr:StraightBeam) carrying lr:partName, lr:ldrawId,
    lr:inKitQuantity, lr:hasToothCount, lr:hasLengthStuds and lr:connectorFamily.
    Use `?x rdf:type/rdfs:subClassOf* lr:Motor` to match a class and its subclasses.
    The prefixes lr, lrdata, lrsh, owl, rdf, rdfs, sh and xsd are added when not declared.

    Args:
        sparql_query: A SPARQL SELECT or ASK query. Update operations (INSERT, DELETE,
            DROP, CLEAR, LOAD, CREATE, COPY, MOVE, ADD), SERVICE, CONSTRUCT and DESCRIBE
            are rejected.

    Returns:
        {"ok": True, "type": "SELECT" | "ASK", "variables": [...], "row_count": int,
        "rows": [{variable: value}]} with an extra "answer" for ASK, or
        {"ok": False, "error": str}.
    """
    scanned = SPARQL_INERT.sub(" ", sparql_query)
    if m := FORBIDDEN_SPARQL.search(scanned):
        return {"ok": False, "error": f"{m.group(1).upper()} is not allowed: the knowledge "
                                      "graph is read-only (SELECT and ASK queries only)."}
    try:
        prepared = prepareQuery(with_sparql_prefixes(sparql_query))
    except Exception as exc:
        return {"ok": False, "error": f"SPARQL syntax error: {exc}"}
    form = READ_QUERY_FORMS.get(prepared.algebra.name)
    if form is None:
        return {"ok": False, "error": f"{prepared.algebra.name} is not supported; use SELECT or ASK."}
    try:
        result = KG.merged.query(prepared)
    except Exception as exc:
        return {"ok": False, "error": f"SPARQL evaluation error: {exc}"}

    if form == "ASK":
        answer = bool(result.askAnswer)
        return {"ok": True, "type": "ASK", "variables": ["answer"], "row_count": 1,
                "rows": [{"answer": answer}], "answer": answer}
    variables = [str(v) for v in result.vars]
    rows = [{v: to_json(row[v]) for v in variables} for row in result]
    return {"ok": True, "type": "SELECT", "variables": variables, "row_count": len(rows), "rows": rows}


@mcp.tool
def validate_design_shacl(candidate_turtle: str) -> dict:
    """Validate a candidate robot design against the kit and the SHACL constraints.

    Checks inventory caps, the hub's ports, connector/socket family matches,
    gear-mesh centre distances, two-point motor mounts and symmetric drive wheels
    (ontology/constraints.shacl.ttl). Fix every violation and validate again until
    "conforms" is true.

    Describe the design with an lr:RobotDesign node linked to lr:PartUsage
    (lr:usesPart lrdata:part_<num>, lr:usedQuantity), lr:PortConnection
    (lr:fromUsage, lr:toUsage, lr:connectorFamily, lr:targetSocketFamily), lr:GearMesh
    (lr:driverPart, lr:drivenPart, lr:centerDistanceLDU), lr:MotorMount
    (lr:motorUsage, lr:anchorCount) and lr:DriveWheel (lr:side, lr:wheelPart,
    lr:effectiveGearRatio) nodes. Kit facts come from the knowledge graph only, so
    the design must not assert catalogue properties (e.g. lr:inKitQuantity,
    lr:hasToothCount, lr:hasHubProfile), lr:inventoryMode or schema axioms. Default prefixes need not be declared.

    Args:
        candidate_turtle: The candidate design as a Turtle document.

    Returns:
        {"conforms": bool, "violation_count": int, "violations": [{"source_shape": str,
        "focus_node": str | None, "result_path": str | None, "value_node": str | None,
        "message": str}], "report_text": str}. Turtle errors, a missing lr:RobotDesign
        or kit-catalogue assertions are reported as single violations with
        source_shape "TurtleSyntaxError", "MissingRobotDesign" or "KitGraphOverride".
    """
    try:
        design = parse_candidate(candidate_turtle)
    except Exception as exc:
        return failed_validation("TurtleSyntaxError", str(exc))
    if (None, RDF.type, LR.RobotDesign) not in design:
        return failed_validation(
            "MissingRobotDesign",
            "No node is typed lr:RobotDesign, so no design constraint can apply. "
            "Add `<your-design> a lr:RobotDesign` and link its parts with lr:hasPartUsage.",
        )
    if offending := protected_triples(design):
        return failed_validation(
            "KitGraphOverride",
            "The design asserts kit-catalogue facts or schema axioms, which must come from "
            "the knowledge graph only. Remove: " + "; ".join(offending[:10])
            + (f"; and {len(offending) - 10} more" if len(offending) > 10 else ""),
        )

    data = KG.merged + design
    conforms, results, report_text = validate(
        data, shacl_graph=KG.shapes, ont_graph=KG.ontology, advanced=True
    )
    violations = sorted(
        (
            {
                "source_shape": compact(results.value(r, SH.sourceShape)),
                "focus_node": to_json(results.value(r, SH.focusNode)),
                "result_path": compact(results.value(r, SH.resultPath)),
                "value_node": to_json(results.value(r, SH.value)),
                "message": str(results.value(r, SH.resultMessage) or ""),
            }
            for r in results.subjects(RDF.type, SH.ValidationResult)
        ),
        key=lambda v: (v["source_shape"] or "", v["focus_node"] or "", v["message"]),
    )
    return {"conforms": bool(conforms), "violation_count": len(violations),
            "violations": violations, "report_text": report_text}


@mcp.tool
def list_remaining_parts(candidate_turtle: str = "", category: str | None = None) -> dict:
    """List SPIKE Prime kit parts with quantities still available.

    Without a candidate design this is the full kit inventory. With one, the
    lr:usedQuantity of every lr:PartUsage is summed per lr:usesPart and subtracted
    (a usage without lr:usedQuantity counts as 1); parts used beyond kit stock are
    flagged over_allocated, and used parts not in the kit are listed in unknown_parts.

    Args:
        candidate_turtle: Optional Turtle with lr:PartUsage nodes; default prefixes
            need not be declared.
        category: Optional robotics class to filter by, matching the part's class or any
            superclass, case-insensitively, e.g. "Motor", "Sensor", "Transmission",
            "KinematicLink", "JointConnector", "Gear", "Pin".

    Returns:
        {"total_unique_parts": int, "category": str | None, "parts": [{"uri", "label",
        "type", "categories", "ldraw_id", "in_kit_quantity", "used_quantity",
        "remaining_quantity", "over_allocated", "connector_families", "tooth_count",
        "length_studs"}], "over_allocated_parts": [uri], "unknown_parts": [uri],
        "totals": {"in_kit", "used", "remaining"}}, plus "error" on bad input.
    """
    def failure(message: str, **extra) -> dict:
        return {"total_unique_parts": 0, "category": category, "parts": [],
                "over_allocated_parts": [], "unknown_parts": [], "error": message, **extra}

    if category is not None:
        valid = part_categories()
        match = next((c for c in valid if c.lower() == category.strip().lower()), None)
        if match is None:
            return failure(f"Unknown category {category!r}.", valid_categories=valid)
        category = match

    used: dict[URIRef, int] = {}
    if candidate_turtle.strip():
        try:
            design = parse_candidate(candidate_turtle)
        except Exception as exc:
            return failure(f"TurtleSyntaxError: {exc}")
        for usage in design.subjects(LR.usesPart, None):
            part = design.value(usage, LR.usesPart)
            quantity = design.value(usage, LR.usedQuantity)
            used[part] = used.get(part, 0) + (int(quantity.toPython()) if quantity is not None else 1)

    kit = KG.kit
    parts = []
    for part in kit.subjects(LR.inKitQuantity, None):
        cls = next(iter(kit.objects(part, RDF.type)), LR.Part)
        chain = class_chain(cls)
        if category is not None and category not in chain:
            continue
        in_kit = int(kit.value(part, LR.inKitQuantity).toPython())
        n_used = used.get(part, 0)
        parts.append({
            "uri": str(part),
            "label": to_json(kit.value(part, LR.partName)),
            "type": compact(cls),
            "categories": chain,
            "ldraw_id": to_json(kit.value(part, LR.ldrawId)),
            "in_kit_quantity": in_kit,
            "used_quantity": n_used,
            "remaining_quantity": in_kit - n_used,
            "over_allocated": n_used > in_kit,
            "connector_families": sorted(str(f) for f in kit.objects(part, LR.connectorFamily)),
            "tooth_count": to_json(kit.value(part, LR.hasToothCount)),
            "length_studs": to_json(kit.value(part, LR.hasLengthStuds)),
        })
    parts.sort(key=lambda p: (p["type"], p["label"] or "", p["uri"]))
    kit_parts = set(kit.subjects(LR.inKitQuantity, None))
    return {
        "total_unique_parts": len(parts),
        "category": category,
        "parts": parts,
        "over_allocated_parts": [p["uri"] for p in parts if p["over_allocated"]],
        "unknown_parts": sorted(str(p) for p in used if p not in kit_parts),
        "totals": {
            "in_kit": sum(p["in_kit_quantity"] for p in parts),
            "used": sum(p["used_quantity"] for p in parts),
            "remaining": sum(p["remaining_quantity"] for p in parts),
        },
    }


# --- sub-assemblies ---------------------------------------------------------------

def load_library() -> dict[str, dict]:
    """ports.json as {module: {"ldr_file", "ports"}}, failing clearly if it is missing or incomplete."""
    path = LEGO_SUBASSEMBLIES_DIR / "ports.json"
    try:
        library = json.loads(path.read_text())
    except FileNotFoundError:
        raise FileNotFoundError(f"{path} not found. Set LEGO_SUBASSEMBLIES_DIR to a "
                                "lego-subassemblies-ldr checkout.") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from None
    for name, entry in library.items():
        if not (LEGO_SUBASSEMBLIES_DIR / entry["ldr_file"]).is_file():
            raise FileNotFoundError(f"{name}: {LEGO_SUBASSEMBLIES_DIR / entry['ldr_file']} not found.")
    return library


def kit_by_ldraw_id() -> dict[str, URIRef]:
    return {str(ldraw_id): part for part, ldraw_id in KG.kit.subject_objects(LR.ldrawId)}


def connecting_pin() -> tuple[str, str]:
    """(LDraw id, colour) of the kit's most plentiful two-stud friction pin, which joins two pin holes."""
    pins = [(int(KG.kit.value(p, LR.inKitQuantity)), str(KG.kit.value(p, LR.ldrawId)),
             str(KG.kit.value(p, LR.ldrawColorCode))) for p in KG.kit.subjects(RDF.type, LR.FrictionPin)]
    _, ldraw_id, color = max(p for p in pins if assembler.is_two_stud_pin(p[1]))
    return ldraw_id, color


def pick(options: dict, key: Any, what: str) -> Any:
    if key not in options:
        raise assembler.AssemblyError(f"Unknown {what} {key!r}. Choose one of: {', '.join(options)}.")
    return options[key]


def place_modules(base_module: str, attachments: list[dict], library: dict) -> tuple[list, list[dict]]:
    """The placed modules, base first, and every mated port pair.

    Ports of the new module that land face to face on other free ports are mated too, so one
    attachment is enough to pin a module at two or more points.
    """
    def instantiate(source: str, pose) -> Any:
        entry = pick(library, source, "module")
        steps = assembler.read_steps((LEGO_SUBASSEMBLIES_DIR / entry["ldr_file"]).read_text())
        copies = sum(m.source == source for m in modules)
        return assembler.Module(
            name=source if not copies else f"{source}#{copies + 1}", source=source, pose=pose,
            ports={p["port_name"]: assembler.place_port(p, pose) for p in entry["ports"]},
            steps=[[part.moved(pose) for part in step] for step in steps])

    modules: list = []  # Read by instantiate() to number repeated modules.
    modules.append(instantiate(base_module, assembler.IDENTITY))
    pin_id, pin_color = connecting_pin()
    matings, occupied = [], set()
    for n, item in enumerate(attachments, 1):
        where = f"attachments[{n - 1}]"
        if not isinstance(item, dict) or (
                missing := [k for k in ("module", "from_port", "to_module", "to_port") if k not in item]):
            raise assembler.AssemblyError(
                f"{where} must be an object with module, from_port, to_module and to_port"
                + (f"; missing: {', '.join(missing)}." if isinstance(item, dict) else "."))
        try:
            roll = float(item.get("roll_deg") or 0.0)
        except (TypeError, ValueError):
            roll = math.nan
        if not math.isfinite(roll):
            raise assembler.AssemblyError(f"{where}: roll_deg must be a finite number of degrees.")
        source_ports = {p["port_name"]: p for p in pick(library, item["module"], "module")["ports"]}
        from_port = pick(source_ports, item["from_port"], f"port on {item['module']}")
        target = pick({m.name: m for m in modules}, item["to_module"],
                      "to_module (it must be the base or an earlier attachment)")
        to_port = pick(target.ports, item["to_port"], f"port on {target.name}")
        if (target.name, item["to_port"]) in occupied:
            raise assembler.AssemblyError(
                f"{where}: {target.name}.{item['to_port']} is already in use. Ports that line up are mated "
                "automatically, so list each module once; listing it again adds a second copy.")
        module = instantiate(item["module"], assembler.mating_pose(from_port, to_port, roll))
        pairs = [(item["from_port"], target, item["to_port"])]
        pairs += [(own, other, name) for own, port in module.ports.items() for other in modules
                  for name, facing in other.ports.items()
                  if own != item["from_port"] and (other.name, name) not in occupied
                  and assembler.meets(port, facing)]
        for own, other, name in pairs:
            families = module.ports[own]["connector_family"], other.ports[name]["connector_family"]
            pinned = families == ("Pin", "Pin")  # Both are holes, so a separate pin has to join them.
            if pinned:
                module.pins.append(assembler.pin_at(other.ports[name], pin_id, pin_color))
            occupied |= {(module.name, own), (other.name, name)}
            matings.append({
                "from": f"{module.name}.{own}", "to": f"{other.name}.{name}",
                "connector_family": families[0], "target_socket_family": families[1],
                "requested": (own, other, name) == pairs[0], "connecting_pin": pin_id if pinned else None,
                "from_part": assembler.part_at_port(module, module.ports[own]),
                "to_part": assembler.part_at_port(other, other.ports[name]),
            })
        modules.append(module)
    return modules, matings


def robot_turtle(name: str, modules: list, matings: list[dict], motor_anchors: list[tuple[str, int]]) -> str:
    """The assembled robot as an lr:RobotDesign: part totals, mated ports and measured motor mounts."""
    uris = kit_by_ldraw_id()
    d = Namespace(f"urn:lego-kg-mcp:design:{quote(name, safe='')}#")
    g = Graph()
    for prefix, ns in {"d": d, "lr": LR, "lrdata": LRDATA}.items():
        g.bind(prefix, ns)
    robot = d.robot
    g.add((robot, RDF.type, LR.RobotDesign))

    def node(local: str, cls: URIRef, link: URIRef, **properties) -> URIRef:
        subject = d[quote(local, safe="")]
        g.add((subject, RDF.type, cls))
        g.add((robot, link, subject))
        for key, value in properties.items():
            g.add((subject, LR[key], value if isinstance(value, URIRef) else Literal(value)))
        return subject

    def kit_uri(ldraw_id: str) -> URIRef:  # An unknown part keeps a non-kit URI, so the inventory cap rejects it.
        return uris.get(ldraw_id, URIRef(f"urn:ldraw:{quote(ldraw_id, safe='')}"))

    usages = {}
    # Every motor needs its own mount, so motors get one usage each and other parts one per kind.
    for n, (ldraw_id, anchors) in enumerate(motor_anchors, 1):
        usage = node(f"motor_{n}", LR.PartUsage, LR.hasPartUsage, usesPart=kit_uri(ldraw_id), usedQuantity=1)
        node(f"mount_{n}", LR.MotorMount, LR.hasMotorMount, motorUsage=usage, anchorCount=anchors)
        usages.setdefault(ldraw_id, usage)
    motors = Counter(ldraw_id for ldraw_id, _ in motor_anchors)
    for ldraw_id, total in sorted((Counter(p.ldraw_id for m in modules for p in m.parts) - motors).items()):
        usages[ldraw_id] = node(f"part_{ldraw_id}", LR.PartUsage, LR.hasPartUsage,
                                usesPart=kit_uri(ldraw_id), usedQuantity=total)
    for mating in matings:
        ends = {key: usages[mating[part]] for key, part in (("fromUsage", "from_part"), ("toUsage", "to_part"))
                if mating[part]}
        node(f"{mating['from']}--{mating['to']}", LR.PortConnection, LR.hasConnection,
             connectorFamily=mating["connector_family"], targetSocketFamily=mating["target_socket_family"], **ends)
    return g.serialize(format="turtle")


def write_simstudio(path: Path) -> Path | None:
    """Write a copy of the robot for SimStudio's physics as <name>_simstudio.ldr, next to the original.
    Splitting motors needs the LDraw parts library; without it there is no copy."""
    copy = path.with_name(f"{path.stem}_simstudio.ldr")
    copy.unlink(missing_ok=True)
    if not (LDRAW_DIR / "parts").is_dir():
        return None
    text = assembler.flatten_for_simstudio(path.read_text(), LDRAW_DIR)
    copy.write_text(text.replace(f"0 Name: {path.name}", f"0 Name: {copy.name}", 1), newline="\n")
    return copy


def write_outputs(filename: str, modules: list, library: dict) -> tuple[Path, Path | None]:
    """Write the robot with LDraw part ids and, if the library has Studio copies, with Studio's ids."""
    def steps(module, own: list[list]) -> tuple[str, list[list]]:
        return module.name, [module.pins, *own] if module.pins else own

    title = f"SPIKE Prime robot: {' + '.join(m.name for m in modules)}"
    path = OUTPUT_DIR / filename
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(assembler.write_ldr(title, filename, (steps(m, m.steps) for m in modules)), newline="\n")

    # BrickLink Studio has its own ids and origins for some parts. The library's StudioCompatible/
    # copies list the same parts in the same order, which also gives the pin's Studio id.
    studio_path = OUTPUT_DIR / "StudioCompatible" / filename
    studio_path.unlink(missing_ok=True)
    studio_steps, studio_id = {}, {}
    for module in modules:
        source = LEGO_SUBASSEMBLIES_DIR / library[module.source]["ldr_file"]
        copy = source.parent / "StudioCompatible" / source.name
        if not copy.is_file():
            return path, None
        own = [[p.moved(module.pose) for p in step] for step in assembler.read_steps(copy.read_text())]
        if [len(s) for s in own] != [len(s) for s in module.steps]:
            return path, None
        studio_steps[module.name] = own
        studio_id |= {a.ldraw_id: b.ldraw_id for s, t in zip(module.steps, own) for a, b in zip(s, t)}
    for module in modules:
        pins = [assembler.Part(studio_id.get(p.ldraw_id, p.ldraw_id), p.color, p.pose) for p in module.pins]
        studio_steps[module.name] = [pins, *studio_steps[module.name]] if pins else studio_steps[module.name]
    studio_path.parent.mkdir(exist_ok=True)
    studio_path.write_text(assembler.write_ldr(title, filename, studio_steps.items()), newline="\n")
    return path, studio_path


@mcp.tool
def list_subassemblies() -> dict:
    """List the pre-built, collision-checked SPIKE Prime sub-assemblies and their attachment ports.

    Use the module and port names with assemble_and_collide. Positions are in LDraw units in the
    module's own frame (20 LDU = 1 stud, +X right, +Y down, +Z front); axis points out of the port.
    "Pin" ports are round holes and "Axle" ports are protruding axle ends.

    Returns:
        {"ok": True, "library_dir": str, "count": int, "subassemblies": [{"name", "title",
        "ldr_path", "part_count", "unique_parts", "port_count", "ports": [{"port_name",
        "connector_family", "position_ldu", "axis"}]}]}, or {"ok": False, "error": str}.
    """
    try:
        library = load_library()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    modules = []
    for name, entry in library.items():
        path = LEGO_SUBASSEMBLIES_DIR / entry["ldr_file"]
        lines = path.read_text().splitlines()
        parts = [line.split()[14] for line in lines if line.startswith("1 ")]
        modules.append({
            "name": name,
            "title": lines[0].removeprefix("0 "),
            "ldr_path": str(path),
            "part_count": len(parts),
            "unique_parts": len(set(parts)),
            "port_count": len(entry["ports"]),
            "ports": [{k: p[k] for k in ("port_name", "connector_family", "position_ldu", "axis")}
                      for p in entry["ports"]],
        })
    return {"ok": True, "library_dir": str(LEGO_SUBASSEMBLIES_DIR), "count": len(modules),
            "subassemblies": modules}


@mcp.tool
def assemble_and_collide(base_module: str, attachments: list[dict],
                         output_filename: str = "assembled_robot.ldr",
                         run_gravity_check: bool = True) -> dict:
    """Snap sub-assemblies together by their ports and check the whole robot.

    Each attached module is moved so that from_port meets to_port face to face (same position,
    opposite axes). Any other ports that line up are mated too, and a connecting friction pin is
    added at every pair of Pin ports and counted against the kit. The combined robot is then
    checked for kit inventory, hub ports, connector families and motor mounts (SHACL), for
    interpenetrating parts (BrickNet) and for tipping or falling apart (PyBullet), and written
    as a multi-step LDraw file. Call list_subassemblies first for module and port names.

    Args:
        base_module: Module that fixes the robot's frame, e.g. "DriveBase_2Wheel".
        attachments: Modules to add, in order, each {"module": str, "from_port": str (on module),
            "to_module": str (the base or an earlier attachment), "to_port": str,
            "roll_deg": float (optional, default 0, right-handed about to_port's axis)}. List each
            module once; a repeated module is a second copy, named "<module>#2".
        output_filename: Plain file name ending in .ldr, written to the server's outputs/ folder.
        run_gravity_check: Whether to simulate two seconds of gravity on a ground plane.

    Returns:
        {"ok": bool, "shacl": validate_design_shacl result, "collision_count": int | None,
        "collisions": [{"part_a", "part_b", "penetration_ldu"}], "stability": {"checked",
        "stable", "message", ...}, "ldr_path": str | None, "studio_ldr_path": str | None (same
        robot with BrickLink Studio's part ids), "simstudio_ldr_path": str | None (same robot for
        SimStudio's physics: cables removed, motor drive hubs as separate parts), "connections":
        [mated port pairs],
        "problems": [every reason ok is false], "warnings": [str]}. The file is written even when
        checks fail, so the problem can be looked at. If the request itself is invalid, nothing is
        written and shacl has one "AssemblyRequestError" violation.
    """
    def rejected(message: str) -> dict:
        return {"ok": False, "shacl": failed_validation("AssemblyRequestError", message),
                "collision_count": None, "collisions": [],
                "stability": {"checked": False, "stable": None, "message": "Not assembled."},
                "ldr_path": None, "studio_ldr_path": None, "simstudio_ldr_path": None, "connections": [],
                "problems": [message], "warnings": []}

    if assembler is None:
        return rejected(f"assemble_and_collide needs bricknet and brickagent in the server's Python "
                        f"environment ({ASSEMBLER_MISSING}).")
    if not re.fullmatch(r"[A-Za-z0-9][\w. -]*\.ldr", output_filename, re.ASCII):
        return rejected(f"output_filename {output_filename!r} must be a plain file name ending in .ldr.")
    try:
        library = load_library()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return rejected(f"{type(exc).__name__}: {exc}")
    try:
        modules, matings = place_modules(base_module, attachments, library)
    except (assembler.AssemblyError, OSError) as exc:
        return rejected(str(exc))

    bodies, unchecked = assembler.to_bodies(modules)
    graph = assembler.joint_graph(bodies)
    uris = kit_by_ldraw_id()
    motors = [(b.part.ldraw_id, assembler.anchor_count(bodies, graph, i)) for i, b in enumerate(bodies)
              if b.part.ldraw_id in uris
              and "Motor" in class_chain(KG.kit.value(uris[b.part.ldraw_id], RDF.type))]
    shacl = validate_design_shacl(
        robot_turtle(output_filename.removesuffix(".ldr"), modules, matings, motors))
    collisions = assembler.find_collisions(bodies)
    loose = assembler.loose_modules(modules, bodies, graph)

    problems = [v["message"] for v in shacl["violations"]]
    problems += [f"{c['part_a']['module']} {c['part_a']['ldraw_id']} overlaps {c['part_b']['module']} "
                 f"{c['part_b']['ldraw_id']} by {c['penetration_ldu']} LDU." for c in collisions]
    problems += [f"No collider for {u['ldraw_id']} in {u['module']}, so it was not checked." for u in unchecked]
    problems += [f"{name} is not joined to the rest of the robot." for name in loose]
    stability = {"checked": False, "stable": None, "message": "Gravity check not requested."}
    warnings = []
    if run_gravity_check and collisions:
        stability["message"] = "Not simulated: resolve the collisions first."
    elif run_gravity_check:
        stability = assembler.settle(modules, bodies, graph)
        if not stability["stable"]:
            problems.append(stability["message"])
        margin = stability["support_margin_ldu"]
        if stability["stable"] and margin is not None and margin < assembler.NARROW_MARGIN:
            warnings.append(f"Close to tipping: the centre of mass is only {margin} LDU inside the ground contacts.")
        lifted = stability["ground_clearance_ldu"].get(modules[0].name, 0)
        if lifted > assembler.GROUND_TOLERANCE:
            warnings.append(f"{modules[0].name} is {lifted} LDU off the ground: an attached module reaches "
                            "lower. Mount it higher.")
    for module in modules[1:]:
        if len(module.pins) == 1:
            warnings.append(f"{module.name} is held by a single pin and can swivel. Mate two or more ports.")

    path, studio_path = write_outputs(output_filename, modules, library)
    simstudio_path = write_simstudio(path)
    return {"ok": not problems, "shacl": shacl, "collision_count": len(collisions), "collisions": collisions,
            "stability": stability, "ldr_path": str(path),
            "studio_ldr_path": str(studio_path) if studio_path else None,
            "simstudio_ldr_path": str(simstudio_path) if simstudio_path else None,
            "connections": matings, "problems": problems, "warnings": warnings}


if __name__ == "__main__":
    mcp.run()
