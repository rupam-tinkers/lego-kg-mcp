"""lego-kg-mcp: ground LEGO robotics designs in the lego-robotics-kg knowledge graph.

A FastMCP server (stdio by default) exposing four tools over the
lego-robotics-kg repository, two over the lego-subassemblies-ldr library and one for programs:

* load_inventory        choose the parts: one set, several sets plus loose parts, or unlimited
* query_kg_sparql       read-only SPARQL SELECT / ASK over ontology + inventory
* validate_design_shacl pySHACL validation of a candidate lr:RobotDesign
* list_remaining_parts  the inventory, optionally net of a candidate design
* list_subassemblies    pre-built modules and their attachment ports
* assemble_and_collide  snap modules together, then check SHACL, collisions and gravity
* generate_pybricks_stub  a first Pybricks program for a finished robot

The checkouts are located via the LEGO_KG_DIR and LEGO_SUBASSEMBLIES_DIR environment
variables, defaulting to sibling directories named after the repositories. LDRAW_DIR
(default ~/.ldraw) is the LDraw parts library, only needed for the SimStudio copies.
assemble_and_collide also needs bricknet and brickagent (assembler.py); without them the
other six tools still work.

The server starts without an inventory, and the tools that need one say so. The choice lives in this
process: one server serves one builder, and a restart forgets it.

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

from inventory import COMBINED, KIT_DATA, LR, MODES, Catalogue, Inventory, InventoryError, local_name, read_kits, read_parts_file

import starter_code
from starter_code import Device, Robot, StarterCodeError

try:
    import assembler
except ImportError as exc:  # e.g. the uv environment without the "assembly" extra
    assembler, ASSEMBLER_MISSING = None, str(exc)

LRSH = Namespace("https://rupam-tinkers.github.io/lego-robotics-kg/shapes#")
SH = Namespace("http://www.w3.org/ns/shacl#")

# Canonical project prefixes (lego-robotics-kg CLAUDE.md). lrdata: is added by prefixes(), because
# it stands for the parts of the inventory in use.
FIXED_PREFIXES = {
    "lr": str(LR),
    "lrsh": str(LRSH),
    "owl": str(OWL),
    "rdf": str(RDF),
    "rdfs": str(RDFS),
    "sh": str(SH),
    "xsd": str(XSD),
}

ONTOLOGY_FILE = Path("ontology") / "robotics_ontology.ttl"
DATA_DIR = Path("data")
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
    shapes: Graph
    catalogue: Catalogue  # Every kit file, whichever kits the builder has.


@dataclass(frozen=True)
class Active:
    inventory: Inventory
    graph: Graph  # ontology + inventory: the read-only base graph


def resolve_kg_dir() -> Path:
    default = Path(__file__).resolve().parent.parent / "lego-robotics-kg"
    return Path(os.environ.get("LEGO_KG_DIR", default)).expanduser().resolve()


def load_kg(kg_dir: Path) -> KnowledgeGraph:
    """Parse the ontology, SHACL shapes and kit files, failing clearly if any is missing."""
    hint = f"Set LEGO_KG_DIR to a lego-robotics-kg checkout (currently {kg_dir})."
    paths = [kg_dir / f for f in (ONTOLOGY_FILE, SHAPES_FILE)]
    missing = [str(p) for p in (*paths, kg_dir / DATA_DIR) if not p.exists()]
    if missing:
        raise FileNotFoundError("lego-kg-mcp cannot start: missing knowledge-graph file(s): "
                                + ", ".join(missing) + f". {hint}")
    graphs = []
    for path in paths:
        try:
            graphs.append(Graph().parse(path, format="turtle"))
        except Exception as exc:
            raise RuntimeError(f"lego-kg-mcp cannot start: {path} is not valid Turtle: {exc}") from exc
    kits = read_kits(kg_dir / DATA_DIR)
    if not kits:
        raise FileNotFoundError(f"lego-kg-mcp cannot start: no kit file in {kg_dir / DATA_DIR}. {hint}")
    return KnowledgeGraph(kg_dir, *graphs, Catalogue(kits))


def activate(inventory: Inventory) -> Active:
    graph = Graph()
    for prefix, ns in {**FIXED_PREFIXES, "lrdata": inventory.namespace}.items():
        graph.bind(prefix, ns)
    graph += KG.ontology
    graph += inventory.graph
    return Active(inventory, graph)


KG = load_kg(resolve_kg_dir())
ACTIVE: Active | None = None  # Until load_inventory is called.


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
        "Ground LEGO robotics designs against an RDF Knowledge Graph of LEGO sets "
        "and SHACL physics/inventory constraints. Never assume a LEGO set: before designing, ask the user "
        "which LEGO set or sets they have, whether they have loose parts too, or whether any part is "
        "allowed. Then call load_inventory; the other tools need it. To build a whole robot, call list_subassemblies, "
        "then assemble_and_collide, and fix every entry in its problems list."
    ),
)


# --- helpers ----------------------------------------------------------------------

def prefixes() -> dict[str, str]:
    return {**FIXED_PREFIXES, "lrdata": ACTIVE.inventory.namespace if ACTIVE else str(COMBINED)}


def inventory_in_use() -> dict | None:
    return ACTIVE.inventory.describe() if ACTIVE else None


def no_inventory() -> str:
    sets = ", ".join(k.name for k in KG.catalogue.kits.values())
    return ("No LEGO set is chosen yet. Do not guess: ask the user which LEGO set or sets they have, whether "
            f"they have loose parts too, or whether any part is allowed. Sets with data: {sets}. "
            "Then call load_inventory.")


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
    for prefix, ns in prefixes().items():
        if text.startswith(ns) and len(text) > len(ns):
            return f"{prefix}:{text[len(ns):]}"
    return text


def with_sparql_prefixes(query: str) -> str:
    return "".join(f"PREFIX {p}: <{ns}>\n" for p, ns in prefixes().items()
                   if not re.search(rf"\bPREFIX\s+{p}\s*:", query, re.IGNORECASE)) + query


def parse_candidate(turtle: str) -> Graph:
    """Parse candidate Turtle. Default prefixes are declared on the first line, so
    undeclared lr:/lrdata: work and parser line numbers stay those of the input."""
    header = " ".join(f"@prefix {p}: <{ns}> ." for p, ns in prefixes().items())
    return Graph().parse(data=f"{header} {turtle}", format="turtle")


def protected_triples(design: Graph) -> list[str]:
    offending = []
    for s, p, o in design:
        if p in PROTECTED_PREDICATES or str(s).startswith((str(LR), KIT_DATA, str(COMBINED))):
            offending.append(f"{compact(s)} {compact(p)} {compact(o) if isinstance(o, URIRef) else o.n3()}")
    return sorted(offending)


def violation(source_shape: str, message: str, focus_node: str | None = None) -> dict:
    return {"source_shape": source_shape, "focus_node": focus_node, "result_path": None,
            "value_node": None, "message": message}


def failed_validation(source_shape: str, message: str) -> dict:
    return {"conforms": False, "violation_count": 1, "inventory": inventory_in_use(),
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
def load_inventory(mode: str | None = None, kit_ids: list[str] | None = None,
                   parts_file: str | None = None, extra_parts: dict[str, int] | None = None) -> dict:
    """Choose which LEGO parts the designs may use. Call this before designing.

    Ask the user which LEGO sets they have, or whether any part is allowed, instead of guessing.
    The other tools need this choice and use it until the next call or a server restart. Without a
    mode nothing changes, and the answer shows the inventory in use and the sets that have data.

    After a change, lrdata: stands for the new inventory, so lrdata:part_<num> always means a part
    the builder can use. A part that is in several sets counts as one part with the total stock.

    Args:
        mode: "single_kit" (exactly the parts of one set), "custom_inventory" (one or more sets,
            loose parts, or both) or "unlimited" (any number of any part of the sets with data;
            hub ports, plugs, gears and motor mounts are still checked).
        kit_ids: LEGO set numbers, e.g. ["45678-1"] or ["45678", "31313"]. With custom_inventory a
            number may be listed twice for two copies of the set.
        parts_file: For custom_inventory, the full path of a parts list: a Rebrickable .csv, a
            BrickLink .xml, an LDraw .ldr or .mpd, or a BrickLink Studio .io file.
        extra_parts: For custom_inventory, loose parts as {part number: quantity}, e.g.
            {"32316": 4}. Rebrickable, LDraw and BrickLink numbers work.

    Returns:
        {"ok": True, "inventory": {"mode", "name", "kit_ids", "parts_file", "extra_parts"},
        "unique_parts": int, "pieces": int | None (None when unlimited), "unrecognised_parts":
        {part number: quantity}, "available_kits": [{"kit_id", "name", "unique_parts",
        "pieces"}]}. Before the first choice "inventory" is None. Tell the user about unrecognised_parts: nothing is known about them, so
        designs cannot use them. On bad input {"ok": False, "error": str, "inventory",
        "available_kits"}, and the inventory in use does not change.
    """
    global ACTIVE
    available = []
    for kit in KG.catalogue.kits.values():
        stock = kit.quantities()
        available.append({"kit_id": kit.kit_id, "name": kit.name,
                          "unique_parts": len(stock), "pieces": stock.total()})
    if mode is None and (kit_ids or parts_file or extra_parts):
        return {"ok": False, "error": f"Give a mode too: {', '.join(MODES)}.",
                "inventory": inventory_in_use(), "available_kits": available}
    if mode is not None:
        try:
            ACTIVE = activate(KG.catalogue.load(mode, kit_ids, parts_file, extra_parts))
        except InventoryError as exc:
            return {"ok": False, "error": str(exc), "inventory": inventory_in_use(),
                    "available_kits": available}
    if ACTIVE is None:
        return {"ok": True, "inventory": None, "unique_parts": 0, "pieces": 0, "unrecognised_parts": {},
                "available_kits": available}
    inventory = ACTIVE.inventory
    stock = [int(q) for q in inventory.graph.objects(None, LR.inKitQuantity)]
    return {"ok": True, "inventory": inventory.describe(), "unique_parts": len(stock),
            "pieces": None if inventory.unlimited else sum(stock),
            "unrecognised_parts": inventory.unrecognised, "available_kits": available}


@mcp.tool
def query_kg_sparql(sparql_query: str) -> dict:
    """Run a read-only SPARQL 1.1 SELECT or ASK query over the knowledge graph.

    The graph is ontology/robotics_ontology.ttl merged with the parts chosen with load_inventory
    (which must be called first). Its parts are lrdata:part_<num> nodes typed with lr: robotics classes (e.g.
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
        "rows": [{variable: value}], "inventory"} with an extra "answer" for ASK, or
        {"ok": False, "error": str}.
    """
    if ACTIVE is None:
        return {"ok": False, "error": no_inventory()}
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
        result = ACTIVE.graph.query(prepared)
    except Exception as exc:
        return {"ok": False, "error": f"SPARQL evaluation error: {exc}"}

    if form == "ASK":
        answer = bool(result.askAnswer)
        return {"ok": True, "type": "ASK", "variables": ["answer"], "row_count": 1,
                "rows": [{"answer": answer}], "answer": answer, "inventory": ACTIVE.inventory.describe()}
    variables = [str(v) for v in result.vars]
    rows = [{v: to_json(row[v]) for v in variables} for row in result]
    return {"ok": True, "type": "SELECT", "variables": variables, "row_count": len(rows), "rows": rows,
            "inventory": ACTIVE.inventory.describe()}


@mcp.tool
def validate_design_shacl(candidate_turtle: str) -> dict:
    """Validate a candidate robot design against the inventory and the SHACL constraints.

    Checks the stock chosen with load_inventory, the hub's ports and plugs, connector/socket family matches,
    gear-mesh centre distances, two-point motor mounts and symmetric drive wheels
    (ontology/constraints.shacl.ttl). Fix every violation and validate again until
    "conforms" is true.

    Describe the design with an lr:RobotDesign node linked to lr:PartUsage
    (lr:usesPart lrdata:part_<num>, lr:usedQuantity), lr:PortConnection
    (lr:fromUsage, lr:toUsage, lr:connectorFamily, lr:targetSocketFamily), lr:GearMesh
    (lr:driverPart, lr:drivenPart, lr:centerDistanceLDU), lr:MotorMount
    (lr:motorUsage, lr:anchorCount) and lr:DriveWheel (lr:side, lr:wheelPart,
    lr:effectiveGearRatio) nodes. Part names of any kit are understood. Kit facts come from the knowledge graph only, so
    the design must not assert catalogue properties (e.g. lr:inKitQuantity,
    lr:hasToothCount, lr:hasHubProfile), lr:inventoryMode or schema axioms. Default prefixes need not be declared.

    Args:
        candidate_turtle: The candidate design as a Turtle document.

    Returns:
        {"conforms": bool, "violation_count": int, "violations": [{"source_shape": str,
        "focus_node": str | None, "result_path": str | None, "value_node": str | None,
        "message": str}], "report_text": str, "inventory": what it was checked against}. Turtle errors, a missing lr:RobotDesign
        or kit-catalogue assertions are reported as single violations with
        source_shape "TurtleSyntaxError", "MissingRobotDesign" or "KitGraphOverride", and a call
        before load_inventory as "NoInventoryChosen".
    """
    if ACTIVE is None:
        return failed_validation("NoInventoryChosen", no_inventory())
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

    active = ACTIVE
    data = active.graph + KG.catalogue.resolve(design, active.inventory)
    if active.inventory.unlimited:
        for robot in design.subjects(RDF.type, LR.RobotDesign):
            data.add((robot, LR.inventoryMode, Literal("unlimited")))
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
            "violations": violations, "report_text": report_text, "inventory": active.inventory.describe()}


@mcp.tool
def list_remaining_parts(candidate_turtle: str = "", category: str | None = None) -> dict:
    """List the parts of the inventory chosen with load_inventory, with quantities still available.

    Without a candidate design this is the full inventory. With one, the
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
        "totals": {"in_kit", "used", "remaining"}, "inventory"}, plus "error" on bad input. With an
        unlimited inventory the in-kit and remaining quantities are None.
    """
    def failure(message: str, **extra) -> dict:
        return {"total_unique_parts": 0, "category": category, "parts": [],
                "over_allocated_parts": [], "unknown_parts": [], "error": message,
                "inventory": inventory_in_use(), **extra}

    if ACTIVE is None:
        return failure(no_inventory())
    if category is not None:
        valid = part_categories()
        match = next((c for c in valid if c.lower() == category.strip().lower()), None)
        if match is None:
            return failure(f"Unknown category {category!r}.", valid_categories=valid)
        category = match

    used: dict[URIRef, int] = {}
    if candidate_turtle.strip():
        try:
            design = KG.catalogue.resolve(parse_candidate(candidate_turtle), ACTIVE.inventory)
        except Exception as exc:
            return failure(f"TurtleSyntaxError: {exc}")
        for usage in design.subjects(LR.usesPart, None):
            part = design.value(usage, LR.usesPart)
            quantity = design.value(usage, LR.usedQuantity)
            number = 1 if quantity is None else quantity.toPython()
            if not isinstance(number, int) or number < 1:
                return failure(f"{usage} has the quantity {quantity}. Use a whole number of 1 or more.")
            used[part] = used.get(part, 0) + number

    kit, unlimited = ACTIVE.inventory.graph, ACTIVE.inventory.unlimited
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
            "in_kit_quantity": None if unlimited else in_kit,
            "used_quantity": n_used,
            "remaining_quantity": None if unlimited else in_kit - n_used,
            "over_allocated": not unlimited and n_used > in_kit,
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
            "in_kit": None if unlimited else sum(p["in_kit_quantity"] for p in parts),
            "used": sum(p["used_quantity"] for p in parts),
            "remaining": None if unlimited else sum(p["remaining_quantity"] for p in parts),
        },
        "inventory": ACTIVE.inventory.describe(),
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


def part_uri(ldraw_id: str) -> URIRef:
    """The part in the inventory, or in any kit if the builder does not have it."""
    if local := KG.catalogue.find(ldraw_id):
        return ACTIVE.inventory.uri(local) or KG.catalogue.nodes[local][0]
    return URIRef(f"urn:ldraw:{quote(ldraw_id, safe='')}")  # Unknown everywhere: the inventory cap rejects it.


def is_motor(ldraw_id: str) -> bool:
    local = KG.catalogue.find(ldraw_id)
    return local is not None and "Motor" in class_chain(KG.catalogue.value(local, RDF.type))


def connecting_pin() -> tuple[str, str]:
    """(LDraw id, colour) of the most plentiful two-stud friction pin, which joins two pin holes."""
    parts = ACTIVE.inventory.graph
    pins = [(int(parts.value(p, LR.inKitQuantity)), str(parts.value(p, LR.ldrawId)),
             str(parts.value(p, LR.ldrawColorCode))) for p in parts.subjects(RDF.type, LR.FrictionPin)]
    pins = [p for p in pins if assembler.is_two_stud_pin(p[1])]
    if not pins:
        raise assembler.AssemblyError("The inventory has no two-stud friction pin to join modules with.")
    _, ldraw_id, color = max(pins)
    return ldraw_id, color


def named_parts(counts: Counter) -> tuple[list[dict], list[dict]]:
    """What the inventory is short of for these LDraw parts, and where it has another version of one."""
    needed, drawn = Counter(), {}
    missing, versions = [], []
    for ldraw_id, quantity in sorted(counts.items()):
        local = KG.catalogue.find(ldraw_id)
        if local is None:
            missing.append({"part": ldraw_id, "name": None, "needed": quantity, "available": 0})
            continue
        uri = ACTIVE.inventory.uri(local)
        key = local if uri is None else local_name(uri)
        needed[key] += quantity
        drawn[key] = local
        if key != local:
            versions.append({"drawn": part_number(local), "use": part_number(key),
                             "name": to_json(KG.catalogue.value(key, LR.partName))})
    for key, quantity in needed.items():
        available = ACTIVE.inventory.available(key)
        if available is not None and available < quantity:
            missing.append({"part": part_number(drawn[key]), "name": to_json(KG.catalogue.value(key, LR.partName)),
                            "needed": quantity, "available": available})
    return missing, versions


def part_number(local: str) -> str:
    return str(KG.catalogue.value(local, LR.rebrickablePartNum))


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
    d = Namespace(f"urn:lego-kg-mcp:design:{quote(name, safe='')}#")
    g = Graph()
    for prefix, ns in {"d": d, "lr": LR, "lrdata": ACTIVE.inventory.namespace}.items():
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

    usages = {}
    # Every motor needs its own mount, so motors get one usage each and other parts one per kind.
    for n, (ldraw_id, anchors) in enumerate(motor_anchors, 1):
        usage = node(f"motor_{n}", LR.PartUsage, LR.hasPartUsage, usesPart=part_uri(ldraw_id), usedQuantity=1)
        node(f"mount_{n}", LR.MotorMount, LR.hasMotorMount, motorUsage=usage, anchorCount=anchors)
        usages.setdefault(ldraw_id, usage)
    motors = Counter(ldraw_id for ldraw_id, _ in motor_anchors)
    for ldraw_id, total in sorted((Counter(p.ldraw_id for m in modules for p in m.parts) - motors).items()):
        usages[ldraw_id] = node(f"part_{ldraw_id}", LR.PartUsage, LR.hasPartUsage,
                                usesPart=part_uri(ldraw_id), usedQuantity=total)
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
    """List the pre-built, collision-checked sub-assemblies and their attachment ports.

    Each module says whether the parts chosen with load_inventory can build it. Pick modules with
    "buildable": true, and remember that modules used together share the stock.

    Use the module and port names with assemble_and_collide. Positions are in LDraw units in the
    module's own frame (20 LDU = 1 stud, +X right, +Y down, +Z front); axis points out of the port.
    "Pin" ports are round holes and "Axle" ports are protruding axle ends.

    Returns:
        {"ok": True, "library_dir": str, "count": int, "subassemblies": [{"name", "title",
        "ldr_path", "part_count", "unique_parts", "port_count", "ports": [{"port_name",
        "connector_family", "position_ldu", "axis"}], "buildable": bool | None (None before
        load_inventory), "missing_parts": [{"part", "name", "needed", "available"}],
        "other_versions": [{"drawn", "use", "name"}] (the drawing shows one version of a part and
        the user has another that does the same job)}], "inventory", "note"}, or {"ok": False, "error": str}.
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
        missing, versions = named_parts(read_parts_file(path)) if ACTIVE else ([], [])
        modules.append({
            "name": name,
            "title": lines[0].removeprefix("0 "),
            "ldr_path": str(path),
            "part_count": len(parts),
            "unique_parts": len(set(parts)),
            "port_count": len(entry["ports"]),
            "ports": [{k: p[k] for k in ("port_name", "connector_family", "position_ldu", "axis")}
                      for p in entry["ports"]],
            "buildable": not missing if ACTIVE else None,
            "missing_parts": missing,
            "other_versions": versions,
        })
    return {"ok": True, "library_dir": str(LEGO_SUBASSEMBLIES_DIR), "count": len(modules),
            "subassemblies": modules, "inventory": inventory_in_use(), "note": None if ACTIVE else no_inventory()}


@mcp.tool
def assemble_and_collide(base_module: str, attachments: list[dict],
                         output_filename: str = "assembled_robot.ldr",
                         run_gravity_check: bool = True) -> dict:
    """Snap sub-assemblies together by their ports and check the whole robot.

    Each attached module is moved so that from_port meets to_port face to face (same position,
    opposite axes). Any other ports that line up are mated too, and a connecting friction pin is
    added at every pair of Pin ports and counted against the inventory. The combined robot is then
    checked for the stock chosen with load_inventory, hub ports, connector families and motor mounts (SHACL), for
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
        "problems": [every reason ok is false], "warnings": [str], "other_versions": [{"drawn", "use",
        "name"}] (where the drawing shows another version of a part than the user has), "inventory"}. The file is written even when
        checks fail, so the problem can be looked at. If the request itself is invalid, nothing is
        written and shacl has one "AssemblyRequestError" violation, or "NoInventoryChosen" before
        load_inventory.
    """
    def rejected(message: str, reason: str = "AssemblyRequestError") -> dict:
        return {"ok": False, "shacl": failed_validation(reason, message),
                "collision_count": None, "collisions": [],
                "stability": {"checked": False, "stable": None, "message": "Not assembled."},
                "ldr_path": None, "studio_ldr_path": None, "simstudio_ldr_path": None, "connections": [],
                "problems": [message], "warnings": [], "other_versions": [], "inventory": inventory_in_use()}

    if ACTIVE is None:
        return rejected(no_inventory(), "NoInventoryChosen")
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
    motors = [(b.part.ldraw_id, assembler.anchor_count(bodies, graph, i)) for i, b in enumerate(bodies)
              if is_motor(b.part.ldraw_id)]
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
            "connections": matings, "problems": problems, "warnings": warnings,
            "other_versions": named_parts(Counter(p.ldraw_id for m in modules for p in m.parts))[1],
            "inventory": shacl["inventory"]}


# --- starter program ----------------------------------------------------------------

def is_a(local: str, cls: str) -> bool:
    return cls in class_chain(KG.catalogue.value(local, RDF.type))


def robot_parts(design: str) -> tuple[Counter, list[tuple[str, tuple]], Graph | None]:
    """({part: quantity}, [(part, position)] for a drawing, graph for a Turtle design), with parts as local names."""
    if design.strip().lower().endswith(".ldr") and "\n" not in design.strip():
        path = Path(design.strip()).expanduser()
        found = Counter({local: n for number, n in read_parts_file(path).items()
                         if (local := KG.catalogue.find(number))})
        placed = []
        for words in (line.split(None, 14) for line in path.read_text(errors="replace").splitlines()):
            if len(words) == 15 and words[0] == "1" and (local := KG.catalogue.find(words[14])):
                placed.append((local, tuple(float(n) for n in words[2:5])))
        return found, placed, None
    graph = parse_candidate(design)
    if (None, RDF.type, LR.RobotDesign) not in graph:
        raise StarterCodeError("Give the full path of an .ldr file, or a Turtle design with an lr:RobotDesign node.")
    found = Counter()
    for usage, part in graph.subject_objects(LR.usesPart):
        if local := KG.catalogue.local(part):
            quantity = graph.value(usage, LR.usedQuantity)
            found[local] += int(quantity.toPython()) if quantity is not None else 1
    return found, [], graph


def read_robot(design: str, axle_track_mm: float | None, gear_ratio: float | None) -> tuple[Robot, list]:
    """The robot's layout, and its hub's port groups as (labels, takes motors, takes sensors)."""
    parts, placed, graph = robot_parts(design)
    number, name = part_number, lambda local: to_json(KG.catalogue.value(local, LR.partName))
    hubs = [local for local in parts if is_a(local, "ControllerHub")]
    if len(hubs) != 1 or parts[hubs[0]] != 1:
        raise StarterCodeError(f"The robot needs exactly one hub; it has {sum(parts[h] for h in hubs)}.")
    profile = KG.catalogue.value(hubs[0], LR.hasHubProfile)
    profile_name = str(profile).rsplit("#", 1)[-1]
    if profile_name not in starter_code.HUBS:
        raise StarterCodeError(f"There is no starter program for {name(hubs[0])} yet. Supported: SPIKE Prime, "
                               "Robot Inventor and MINDSTORMS EV3.")
    hub_class, module = starter_code.HUBS[profile_name]
    robot = Robot(starter_code.HUB_CLASS_BY_PART.get(number(hubs[0]), hub_class), module, [])
    groups, hub_plugs = [], set()
    for group in KG.ontology.objects(profile, LR.hasPortGroup):
        takes = set(KG.ontology.objects(group, LR.acceptsDevice))
        groups.append(({str(p) for p in KG.ontology.objects(group, LR.portLabel)}, LR.Motor in takes, LR.Sensor in takes))
        hub_plugs |= set(KG.ontology.objects(group, LR.groupPortType))
    for local in parts:
        if is_a(local, "Motor") or is_a(local, "Sensor"):
            part, graph_of_part = KG.catalogue.nodes[local]
            if not hub_plugs & set(graph_of_part.objects(part, LR.hasPortType)):
                raise StarterCodeError(f"{name(local)} does not fit the plugs of this hub.")

    motors = sorted(local for local in parts.elements() if is_a(local, "Motor"))
    wheel, drive = None, []
    if graph is None:
        at = {kind: [(p, xyz) for p, xyz in placed if is_a(p, kind)] for kind in ("Motor", "WheelHub")}
        if pair := starter_code.drive_wheels(at["WheelHub"], at["Motor"]):
            wheel, track, direct = pair
            axle_track_mm = axle_track_mm or round(track * starter_code.LDU_MM, 1)
            if direct:
                drive = [at["Motor"][i][0] for i in direct]
            elif gear_ratio is None:
                raise StarterCodeError("The motors do not sit on the wheel axles, so the drawing does not show the "
                                       "gear ratio. Give gear_ratio (3 for a 12-tooth gear driving a 36-tooth gear).")
    else:
        sides = {str(graph.value(w, LR.side)): w for w in graph.subjects(RDF.type, LR.DriveWheel)}
        if {"left", "right"} <= set(sides):
            wheel = KG.catalogue.local(graph.value(sides["left"], LR.wheelPart))
            stated = graph.value(sides["left"], LR.effectiveGearRatio)
            gear_ratio = gear_ratio or (float(stated) if stated is not None else None)
            if axle_track_mm is None:
                raise StarterCodeError("Give axle_track_mm: the distance between the middles of the left and right "
                                       "wheel in millimetres. One stud is 8 mm.")
    if wheel:
        if not drive:  # The design does not say which motors drive: take two of the same kind.
            pairs = [m for m, n in Counter(motors).items() if n >= 2]
            if len(pairs) != 1:
                raise StarterCodeError("It is not clear which two motors drive the wheels: "
                                       f"the robot has {len(motors)} motor(s), {len(pairs)} kind(s) in pairs.")
            drive = pairs * 2
        meshes = []
        for mesh in graph.subjects(RDF.type, LR.GearMesh) if graph is not None else ():
            ends = [KG.catalogue.local(graph.value(mesh, p)) for p in (LR.driverPart, LR.drivenPart)]
            teeth = [to_json(KG.catalogue.value(e, LR.hasToothCount)) for e in ends if e]
            if len(teeth) == 2 and all(teeth):
                meshes.append(tuple(teeth))
        if gear_ratio is not None and not 0.02 <= gear_ratio <= 50:
            raise StarterCodeError("gear_ratio must be between 0.02 and 50: turns of the motor for one turn of the wheel.")
        if not 10 <= axle_track_mm <= 1000:
            raise StarterCodeError("axle_track_mm must be between 10 and 1000.")
        robot.gears = starter_code.gears_for(gear_ratio or 1.0, sorted(set(meshes)))
        robot.axle_track_mm = axle_track_mm
        robot.wheel_diameter_mm = starter_code.wheel_diameter(
            [(number(p), name(p)) for p in parts], (number(wheel), name(wheel)))
        if robot.wheel_diameter_mm is None:
            raise StarterCodeError(f"The diameter of {name(wheel)} is not known. Add its tyre to the design.")
        for role, local in zip(("left_motor", "right_motor"), drive):
            motors.remove(local)
            robot.devices.append(Device(role, name(local), True))
    else:
        robot.notes.append("No pair of drive wheels found, so the program does not drive.")
    for n, local in enumerate(motors, 1):
        robot.devices.append(Device(f"attachment_{n}", name(local), True))
    seen: Counter = Counter()
    for local in sorted(local for local in parts.elements() if is_a(local, "Sensor")):
        cls = class_chain(KG.catalogue.value(local, RDF.type))[0]
        code = starter_code.SENSOR_BY_PART.get(number(local)) or starter_code.SENSORS.get((module, cls))
        role = re.sub(r"(?<!^)(?=[A-Z])", "_", code[0] if code else cls).lower()
        seen[role] += 1
        role += f"_{seen[role]}" if seen[role] > 1 else ""
        if not code:
            robot.notes.append(f"{name(local)} is not used in the program: its Pybricks class is not known.")
        robot.devices.append(Device(role, name(local), False, code=code))
    return robot, groups


@mcp.tool
def generate_pybricks_stub(design: str, port_map: dict[str, str] | None = None,
                           axle_track_mm: float | None = None, gear_ratio: float | None = None,
                           attachment_limit_deg: int = 90, output_filename: str = "starter.py") -> dict:
    """Write a first Pybricks program for a finished robot: ports, wheel size, drive base and sensors.

    The program beeps, prints each sensor once and drives 30 cm forward. Attachment motors do not
    move by themselves; move_to() keeps them within a limit and lets go when they are stuck. It
    works on SPIKE Prime, Robot Inventor and MINDSTORMS EV3 hubs with the Pybricks firmware, not
    with LEGO's own software: ask the user which one the hub has. This tool does not check the
    design; do that first with validate_design_shacl or assemble_and_collide.

    Args:
        design: The full path of an .ldr file from assemble_and_collide, or a Turtle lr:RobotDesign.
            A drawing also gives the distance between the wheels. Its front must be +Z.
        port_map: Ports by role, e.g. {"left_motor": "B", "right_motor": "C", "attachment_1": "A",
            "color_sensor": "D"}. Roles that are left out get a free port. Ask the user which cables
            go where, or tell them which ports to use.
        axle_track_mm: Distance between the middles of the left and right wheel. Needed for Turtle.
        gear_ratio: Motor turns for one wheel turn. Needed for a drawing whose motors are not on the
            wheel axles.
        attachment_limit_deg: How far attachment motors may turn each way from where they start, 1 to 360.
            For RackPinionLift use at most 120: turning it further breaks the lift. For EV3_ArmLift
            use 50, and start with the arm level.
        output_filename: Plain file name ending in .py, written to the server's outputs/ folder.

    Returns:
        {"ok": True, "code": str, "path": str, "hub": str, "ports": {role: {"port", "part"}},
        "wheel_diameter_mm": float | None, "axle_track_mm": float | None, "gears": [motor teeth,
        wheel teeth], "notes": [str]}, or {"ok": False, "error": str}.
    """
    if not re.fullmatch(r"[A-Za-z0-9][\w-]*\.py", output_filename, re.ASCII):
        return {"ok": False, "error": f"output_filename {output_filename!r} must be a plain file name ending in .py."}
    if not 1 <= attachment_limit_deg <= 360:
        return {"ok": False, "error": "attachment_limit_deg must be between 1 and 360."}
    try:
        robot, groups = read_robot(design, axle_track_mm, gear_ratio)
        starter_code.assign_ports(robot.devices, groups, port_map)
    except (StarterCodeError, InventoryError) as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # rdflib's Turtle parser raises several types.
        return {"ok": False, "error": f"The design cannot be read: {exc}"}
    single_line = design.strip()
    title = Path(single_line).name if "\n" not in single_line and single_line.endswith(".ldr") else "a robot design"
    code = starter_code.write_program(title, robot, attachment_limit_deg)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / output_filename
    path.write_text(code, newline="\n")
    notes = [*robot.notes, "The hub needs the Pybricks firmware; this program does not run with LEGO's own software.",
             "Not tested on a robot. Do the first run with the wheels off the ground."]
    if any(d.role.startswith("attachment") for d in robot.devices):
        notes.append("Put each attachment in the middle of its travel before starting the program.")
    return {"ok": True, "code": code, "path": str(path), "hub": robot.hub_class,
            "ports": {d.role: {"port": d.port, "part": d.name} for d in robot.devices},
            "wheel_diameter_mm": robot.wheel_diameter_mm, "axle_track_mm": robot.axle_track_mm,
            "gears": list(robot.gears), "notes": notes}


if __name__ == "__main__":
    mcp.run()
