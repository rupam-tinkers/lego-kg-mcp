# CLAUDE.md — lego-kg-mcp

## Repository Purpose
Standalone FastMCP server (`server.py`, stdio) that grounds LEGO robotics designs in the **lego-robotics-kg** semantic layer: LEGO Technic / SPIKE Prime (`45678-1`) modelled as modular robotics hardware. It is read-only over that repo's Turtle files and exposes three tools:
- `query_kg_sparql` — SELECT/ASK over `ontology/robotics_ontology.ttl` + `data/spike_prime_45678.ttl`.
- `validate_design_shacl` — pySHACL validation of a candidate `:RobotDesign` against `ontology/constraints.shacl.ttl`, returning structured violations.
- `list_remaining_parts` — kit inventory (94 unique parts, 524 pieces), optionally net of a candidate design.

## Layout & Knowledge Graph Location
- `server.py` — FastMCP server; loads the three KG files once at startup and fails with a clear error if any is missing.
- `fastmcp.json` — FastMCP run/install config (stdio, uv project environment).
- `tests/test_mcp_server.py` — in-memory `fastmcp.Client` tests for all tools.
- The KG checkout is `$LEGO_KG_DIR`, defaulting to the sibling `../lego-robotics-kg` (resolved from `server.py`, not the working directory). Never copy KG files into this repo.

## Canonical Namespaces & Vocabulary
Prefixes (auto-injected into SPARQL and candidate Turtle when undeclared): `lr:` `<https://rupam-tinkers.github.io/lego-robotics-kg/ontology#>`, `lrdata:` `<https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#>`, `lrsh:` `<https://rupam-tinkers.github.io/lego-robotics-kg/shapes#>`, plus `owl`, `rdf`, `rdfs`, `sh`, `xsd`.
- **Hardware Classes:** `:KinematicLink` (`:Beam`, `:Frame`, `:Panel`), `:JointConnector` (`:Pin`, `:Axle`, `:StudConnector`, `:Hinge`, `:BallJoint`), `:Transmission` (`:SpurGear`, `:BevelGear`, `:WormGear`, `:Rack`, `:WheelHub`), `:Actuator` (`:Motor`), `:Sensor`, `:ControllerHub`
- **Candidate Design Classes:** `:RobotDesign`, `:PartUsage`, `:PortConnection`, `:GearMesh`, `:MotorMount`, `:DriveWheel`
- **Core Properties:** `:hasToothCount`, `:hasPortType`, `:connectorFamily` (`"Stud" | "Pin" | "Axle" | "Hinge" | "Ball"`), `:hasLengthStuds`, `:inKitQuantity`, `:ldrawId`

## Engineering Rules & Guardrails
1. **Never hardcode LEGO part IDs:** design recommendations and `.ldr` generation must query the KG first and keep used counts `<= :inKitQuantity` (`list_remaining_parts`, `validate_design_shacl`).
2. **The KG is read-only:** `query_kg_sparql` rejects SPARQL Update operations and `SERVICE`; `validate_design_shacl` rejects candidates that assert kit-catalogue facts (`:inKitQuantity`, `:hasToothCount`, …), schema axioms, or triples about `lr:`/`lrdata:` subjects (`KitGraphOverride`). Keep these guards when adding tools.
3. **Structured, deterministic results:** tools return plain `dict`s with stable key sets and sorted lists so an LLM can self-correct; report bad input as data (`ok: false`, `TurtleSyntaxError`), not exceptions.
4. **LDraw conventions:** `:ldrawId` values are bare IDs; append `.dat` when emitting LDraw lines; grid spacing `20 LDU = 1 stud`; `.ldr` files include `0 STEP` markers for BrickLink Studio.
5. **Schema changes belong upstream:** ontology/SHACL edits go to lego-robotics-kg (additive only), then re-run this repo's tests.

## Common Commands
- Run tests: `uv run pytest`
- Run the server (stdio): `uv run python server.py` or `uv run fastmcp run fastmcp.json`
- List / call tools over stdio: `uv run fastmcp list server.py`, `uv run fastmcp call server.py query_kg_sparql sparql_query='ASK { ?h a lr:ControllerHub }'`
- Point at another KG checkout: `LEGO_KG_DIR=/path/to/lego-robotics-kg uv run pytest`
