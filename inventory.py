"""Which LEGO parts the builder has: one set, several sets plus loose parts, or any number of any part.

The catalogue is every kit file in lego-robotics-kg/data. An Inventory is a new graph derived from
it; the kit graphs themselves are never changed.
"""

import csv
import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD

LR = Namespace("https://rupam-tinkers.github.io/lego-robotics-kg/ontology#")
KIT_DATA = "https://rupam-tinkers.github.io/lego-robotics-kg/data/"
# Parts of a combined inventory get their own namespace, because one part can come from several kits.
COMBINED = Namespace("urn:lego-kg-mcp:inventory#")

MODES = ("single_kit", "custom_inventory", "unlimited")
MAX_FILE_BYTES = 20_000_000

# BrickLink numbers that differ from both the Rebrickable and the LDraw number of a part in
# 45678-1 or 31313-1 (Rebrickable's part_mappings.csv), and Studio's own number for the SPIKE hub,
# bb1142c01. All others match without help.
BRICKLINK_IDS = {
    "14769pb0209": "14769pr0080", "32209": "59426", "32269": "18575", "3648": "3648b",
    "39367pb01": "39367pat0001", "39881c01": "39881", "4032": "4032a", "4265c": "32123b",
    "50945": "50951", "53444c01": "45601", "54696c01": "54696", "55422c01": "55422",
    "6538c": "59443", "6628a": "6628", "98138pb066": "98138pr0062", "98138pb074": "98138pr0076",
    "98568pb02": "98568pat0002", "bb0601": "11145", "bb1142c01": "45601", "x1681": "53992", "x224": "41751",
    "x346": "41669", "x37": "85544", "x90": "85546",
}

# Versions of one part that do the same job (Rebrickable's part_relationships.csv, checked by hand).
# Rebrickable also relates pins with and without friction; those are left out, because a pin without
# friction turns freely.
SAME_PART = [
    ("61332", "2780", "4459"), ("6558", "42924"), ("66906", "6628", "6628b"), ("48267", "41669"),
    ("18575", "32269", "69779"), ("32270", "69778"), ("3648b", "3648a"), ("32905", "4716"),
    ("32062", "3704"), ("3705", "3705b"), ("59426", "32209"), ("32123b", "32123a", "4265a", "4265b"),
    ("41678", "69819"), ("32039", "42135"), ("32138", "65098"), ("62462", "75535"), ("55615", "49130"),
    ("48989", "65489"), ("32054", "65304"), ("87082", "44874"), ("59443", "6538a", "6538b"),
    ("56145", "54087"), ("4032a", "4032b"), ("39367pat0001", "39367pat0002"),
]


class InventoryError(ValueError):
    """The requested inventory cannot be loaded; the message says why."""


@dataclass(frozen=True)
class Kit:
    kit_id: str
    name: str
    namespace: str
    graph: Graph

    def quantities(self) -> Counter:
        return Counter({local_name(part): int(q.toPython())
                        for part, q in self.graph.subject_objects(LR.inKitQuantity)})


@dataclass(frozen=True)
class Inventory:
    mode: str
    name: str
    kit_ids: tuple[str, ...]
    namespace: str  # What the lrdata: prefix stands for.
    graph: Graph
    parts_file: str | None = None
    extra_parts: dict[str, int] = field(default_factory=dict)
    unrecognised: dict[str, int] = field(default_factory=dict)
    same: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)  # Catalogue.same

    @property
    def unlimited(self) -> bool:
        return self.mode == "unlimited"

    def uri(self, local: str) -> URIRef | None:
        """The builder's part for a local name: the part itself, or else another version of it."""
        for version in (local, *self.same.get(local, ())):
            uri = URIRef(self.namespace + version)
            if (uri, LR.inKitQuantity, None) in self.graph:
                return uri
        return None

    def available(self, local: str) -> int | None:
        """How many of a part the builder has, or None for any number."""
        uri = self.uri(local)
        if uri is None:
            return 0
        return None if self.unlimited else int(self.graph.value(uri, LR.inKitQuantity).toPython())

    def describe(self) -> dict:
        return {"mode": self.mode, "name": self.name, "kit_ids": list(self.kit_ids),
                "parts_file": self.parts_file, "extra_parts": self.extra_parts}


def local_name(uri: URIRef) -> str:
    return str(uri).rsplit("#", 1)[-1]


class Catalogue:
    """Every part of every kit file, whichever kits the builder has."""

    def __init__(self, kits: list[Kit]):
        self.kits = {k.kit_id: k for k in kits}
        self.nodes: dict[str, tuple[URIRef, Graph]] = {}
        self.numbers: dict[str, str] = {}
        for kit in kits:
            for part in kit.graph.subjects(LR.rebrickablePartNum, None):
                self.nodes.setdefault(local_name(part), (part, kit.graph))
        # A Rebrickable number wins over an LDraw number, and both win over a BrickLink number.
        for predicate in (LR.rebrickablePartNum, LR.ldrawId):
            for local, (part, graph) in self.nodes.items():
                if (number := graph.value(part, predicate)) is not None:
                    self.numbers.setdefault(str(number).lower(), local)
        self.same: dict[str, tuple[str, ...]] = {}
        for versions in SAME_PART:
            known = tuple(dict.fromkeys(self.numbers[v] for v in versions if v in self.numbers))
            for local in known:
                self.same[local] = tuple(k for k in known if k != local)
            for version in versions if known else ():
                self.numbers.setdefault(version, known[0])
        for number, rebrickable in BRICKLINK_IDS.items():
            if rebrickable in self.numbers:
                self.numbers.setdefault(number, self.numbers[rebrickable])

    def find(self, number: str) -> str | None:
        """The local name (part_<num>) for a Rebrickable, LDraw or BrickLink part number."""
        return self.numbers.get(number.strip().lower().removesuffix(".dat"))

    def local(self, uri) -> str | None:
        """The local name of a part URI of any kit or of a combined inventory."""
        if isinstance(uri, URIRef) and str(uri).startswith((KIT_DATA, str(COMBINED))):
            name = local_name(uri)
            return name if name in self.nodes else None
        return None

    def value(self, local: str, predicate: URIRef):
        part, graph = self.nodes[local]
        return graph.value(part, predicate)

    def facts(self, local: str, subject: URIRef) -> Graph:
        """What is known about a part except its stock, stated about `subject`."""
        part, graph = self.nodes[local]
        out = Graph()
        for predicate, value in graph.predicate_objects(part):
            if predicate not in (LR.inKit, LR.inKitQuantity):
                out.add((subject, predicate, value))
        return out

    def kit(self, kit_id: str) -> Kit:
        wanted = str(kit_id).strip()
        found = [k for k in self.kits if wanted == k or wanted == k.rsplit("-", 1)[0]]
        if len(found) != 1:
            raise InventoryError(f"Unknown set {wanted!r}. Sets with data: "
                                 + "; ".join(f"{k.kit_id} ({k.name})" for k in self.kits.values())
                                 + ". To add another set, run in lego-robotics-kg: uv run python etl/build_kg.py "
                                   "--kit <number> --download. Then restart this server.")
        return self.kits[found[0]]

    def load(self, mode: str, kit_ids: list[str] | None = None, parts_file: str | None = None,
             extra_parts: dict[str, int] | None = None) -> Inventory:
        if mode not in MODES:
            raise InventoryError(f"Unknown mode {mode!r}. Choose one of: {', '.join(MODES)}.")
        kits = [self.kit(k) for k in kit_ids or []]
        loose = bool(parts_file or extra_parts)
        if mode == "single_kit":
            if len(kits) != 1 or loose:
                raise InventoryError("single_kit takes exactly one entry in kit_ids and no loose parts. "
                                     "For several sets or loose parts use custom_inventory.")
            [kit] = kits
            return Inventory(mode, kit.name, (kit.kit_id,), kit.namespace, kit.graph, same=self.same)
        if mode == "unlimited":
            if kits or loose:
                raise InventoryError("unlimited allows any number of every known part, so it takes no "
                                     "kit_ids, parts_file or extra_parts.")
            everything = sum((k.quantities() for k in self.kits.values()), Counter())
            name = f"unlimited ({', '.join(k.name for k in self.kits.values())})"
            return Inventory(mode, name, tuple(self.kits), str(COMBINED), self._combine(name, everything),
                             same=self.same)

        if not kits and not loose:
            raise InventoryError("custom_inventory needs at least one set in kit_ids, a parts_file or extra_parts.")
        for number, quantity in (extra_parts or {}).items():
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
                raise InventoryError(f"extra_parts: {number!r} needs a whole number of 1 or more, not {quantity!r}.")
        numbered: Counter = Counter(extra_parts or {})
        path = None
        if parts_file:
            path = Path(parts_file).expanduser()
            numbered += read_parts_file(path)
        stock, unrecognised = sum((k.quantities() for k in kits), Counter()), Counter()
        for number, quantity in numbered.items():
            if local := self.find(number):
                stock[local] += quantity
            else:
                unrecognised[number] += quantity
        if not stock:
            raise InventoryError("None of the parts are known: "
                                 + ", ".join(sorted(unrecognised)[:20]) + ".")
        copies = Counter(k.kit_id for k in kits)
        names = [f"{n} x {self.kits[k].name}" if n > 1 else self.kits[k].name for k, n in copies.items()]
        names += [f"parts from {path.name}"] if path else []
        names += ["extra parts"] if extra_parts else []
        name = " + ".join(names)
        return Inventory(mode, name, tuple(k.kit_id for k in kits), str(COMBINED), self._combine(name, stock),
                         str(path) if path else None, dict(sorted((extra_parts or {}).items())),
                         dict(sorted(unrecognised.items())), self.same)

    def _combine(self, name: str, stock: Counter) -> Graph:
        """A new graph with this stock. Versions of the same part are counted together as the first one."""
        graph, kit = Graph(), COMBINED.kit
        pooled: Counter = Counter()
        for local, quantity in stock.items():
            pooled[next((v for v in self.same.get(local, ()) if v in pooled), local)] += quantity
        graph.add((kit, RDF.type, LR.Kit))
        graph.add((kit, RDFS.label, Literal(name)))
        for local, quantity in pooled.items():
            part = COMBINED[local]
            graph += self.facts(local, part)
            graph.add((part, LR.inKit, kit))
            graph.add((part, LR.inKitQuantity, Literal(quantity, datatype=XSD.integer)))
        return graph

    def resolve(self, design: Graph, inventory: Inventory) -> Graph:
        """The design with every part named as in the inventory, whichever kit's name it used.

        A known part that the builder does not have keeps its own kit's name, and its facts are added
        without any stock, so the design rules can say what is missing and check the rest.
        """
        out = Graph()
        for s, p, o in design:
            if local := self.local(o):
                uri = inventory.uri(local)
                if uri is None:
                    uri = self.nodes[local][0]
                    out += self.facts(local, uri)
                o = uri
            out.add((s, p, o))
        return out


def read_kits(data_dir: Path) -> list[Kit]:
    """Every kit file in the folder: the Turtle files with an lr:Kit node."""
    kits = []
    for path in sorted(data_dir.glob("*.ttl")):
        try:
            graph = Graph().parse(path, format="turtle")
        except Exception as exc:
            raise RuntimeError(f"{path} is not valid Turtle: {exc}") from exc
        for node in graph.subjects(RDF.type, LR.Kit):
            kits.append(Kit(str(graph.value(node, LR.setNumber)),
                            str(graph.value(node, RDFS.label)).removeprefix("LEGO "),
                            str(node).rsplit("#", 1)[0] + "#", graph))
    return kits


# --- parts files ------------------------------------------------------------------

def read_parts_file(path: Path) -> Counter:
    """{part number: quantity} from a Rebrickable CSV, BrickLink XML, LDraw or Studio file.
    Colours are added together, because the rules count parts per shape."""
    readers = {".csv": read_csv, ".xml": read_bricklink_xml, ".ldr": read_ldraw, ".mpd": read_ldraw}
    suffix = path.suffix.lower()
    if suffix not in (*readers, ".io"):
        raise InventoryError(f"{path.name}: use a Rebrickable .csv, a BrickLink .xml, an LDraw .ldr or .mpd, "
                             "or a Studio .io file.")
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise InventoryError(f"{path.name} is larger than {MAX_FILE_BYTES // 1_000_000} MB.")
        if suffix == ".io":
            text, reader = read_studio(path), read_ldraw
        else:
            text, reader = path.read_text(encoding="utf-8-sig", errors="replace"), readers[suffix]
    except OSError as exc:
        raise InventoryError(f"Cannot read {path}: {exc.strerror}. Give the full path.") from None
    counts = reader(text, path.name)
    if not counts:
        raise InventoryError(f"{path.name} lists no parts.")
    return counts


def whole_number(text: str | None, where: str) -> int:
    if not re.fullmatch(r"\d{1,6}", (text or "").strip()):
        raise InventoryError(f"{where}: the quantity must be a whole number, not {text!r}.")
    return int(text)


def read_csv(text: str, name: str) -> Counter:
    rows = csv.reader(io.StringIO(text))
    header = [re.sub(r"[^a-z]", "", h.lower()) for h in next(rows, [])]
    part = next((i for i, h in enumerate(header) if h in ("part", "partnum", "partnumber")), None)
    amount = next((i for i, h in enumerate(header) if h in ("quantity", "qty")), None)
    if part is None or amount is None:
        raise InventoryError(f"{name}: the first line must name a Part and a Quantity column, "
                             "as in a Rebrickable export.")
    counts: Counter = Counter()
    for row in rows:
        if any(cell.strip() for cell in row):
            if len(row) <= max(part, amount) or not row[part].strip():
                raise InventoryError(f"{name} line {rows.line_num}: the part number or quantity is missing.")
            counts[row[part].strip()] += whole_number(row[amount], f"{name} line {rows.line_num}")
    return +counts


def read_bricklink_xml(text: str, name: str) -> Counter:
    """A BrickLink wanted list (MINQTY) or inventory (QTY). Only parts count, not sets or minifigures."""
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise InventoryError(f"{name}: XML with a DOCTYPE or ENTITY is not read.")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise InventoryError(f"{name} is not valid XML: {exc}.") from None
    counts: Counter = Counter()
    for item in root.iter("ITEM"):
        number = (item.findtext("ITEMID") or "").strip()
        if number and (item.findtext("ITEMTYPE") or "P").strip().upper() == "P":
            amount = item.findtext("QTY") or item.findtext("MINQTY") or "1"
            counts[number] += whole_number(amount, f"{name}, part {number}")
    return +counts


def read_ldraw(text: str, name: str) -> Counter:
    """Parts of an LDraw model. Sub-models of a multi-part file count once per use."""
    models: dict[str, list[str]] = {}
    current = models.setdefault("", [])
    first = None
    for line in text.splitlines():
        words = line.split(None, 14)
        if words[:2] == ["0", "FILE"]:
            key = line.split(None, 2)[2].strip().lower() if len(words) > 2 else ""
            first = first if first is not None else key
            current = models.setdefault(key, [])
        elif len(words) == 15 and words[0] == "1":
            current.append(words[14].strip().lower().replace("\\", "/"))

    def count(model: str, inside: tuple[str, ...]) -> Counter:
        if model in inside:
            raise InventoryError(f"{name}: the sub-model {model!r} contains itself.")
        if model not in totals:
            total: Counter = Counter()
            for reference, uses in Counter(models[model]).items():
                if reference in models:
                    total.update({k: v * uses for k, v in count(reference, (*inside, model)).items()})
                else:
                    total[reference.removesuffix(".dat")] += uses
            totals[model] = total
        return totals[model]

    totals: dict[str, Counter] = {}
    return count("", ()) + (count(first, ()) if first else Counter())


def read_studio(path: Path) -> str:
    """The LDraw model inside a Studio file, which is a zip archive."""
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo("model.ldr")
            if info.flag_bits & 1:
                raise InventoryError(f"{path.name} is locked with a password. In Studio, export it as LDraw "
                                     "or as a BrickLink wanted list, and use that file.")
            if info.file_size > MAX_FILE_BYTES:
                raise InventoryError(f"{path.name}: the model is larger than {MAX_FILE_BYTES // 1_000_000} MB.")
            return archive.read(info).decode("utf-8-sig", errors="replace")
    except (zipfile.BadZipFile, KeyError):
        raise InventoryError(f"{path.name} is not a Studio file with a model.ldr inside.") from None
