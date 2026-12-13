"""lego-kg-mcp: ground LEGO robotics designs in the SPIKE Prime knowledge graph.

A FastMCP server (stdio by default) exposing three tools over the
lego-robotics-kg repository:

* query_kg_sparql       read-only SPARQL SELECT / ASK over ontology + kit graph
* validate_design_shacl pySHACL validation of a candidate lr:RobotDesign
* list_remaining_parts  kit inventory, optionally net of a candidate design

The KG checkout is located via the LEGO_KG_DIR environment variable, defaulting
to a sibling directory named lego-robotics-kg.

    uv run python server.py          # stdio
    uv run fastmcp run fastmcp.json
"""

import os
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from pyshacl import validate
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD
from rdflib.plugins.sparql import prepareQuery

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
# tooth counts or class membership and so bypass the SHACL guardrails.
PROTECTED_PREDICATES = {
    LR.inKitQuantity, LR.rebrickablePartNum, LR.ldrawId, LR.partName, LR.colorName,
    LR.ldrawColorCode, LR.hasToothCount, LR.hasLengthStuds, LR.portCount, LR.hasPortType,
    LR.acceptsConnector, LR.meshesWith,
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

mcp = FastMCP(
    name="lego-kg-mcp",
    instructions=(
        "Ground LEGO robotics designs against the SPIKE Prime RDF Knowledge Graph "
        "and SHACL physics/inventory constraints."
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

    Checks inventory caps, the hub's 6 LPF2 ports, connector/socket family matches,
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
    lr:hasToothCount) or schema axioms. Default prefixes need not be declared.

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


if __name__ == "__main__":
    mcp.run()
