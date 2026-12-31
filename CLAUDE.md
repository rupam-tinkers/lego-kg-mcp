# CLAUDE.md — lego-kg-mcp

## Repository Purpose
Standalone FastMCP server (`server.py`, stdio) that grounds LEGO robotics designs in the **lego-robotics-kg** semantic layer: LEGO Technic sets (SPIKE Prime `45678-1`, MINDSTORMS EV3 `31313-1`) modelled as modular robotics hardware. It is read-only over that repo's Turtle files and over the **lego-subassemblies-ldr** module library, and exposes seven tools:
- `load_inventory` — chooses the parts: `single_kit`, `custom_inventory` (sets, a parts file, loose parts) or `unlimited`. Until it is called, the tools that need parts answer `NoInventoryChosen` or an error that tells the agent to ask the user. Never add a default set.
- `query_kg_sparql` — SELECT/ASK over `ontology/robotics_ontology.ttl` + the chosen inventory.
- `validate_design_shacl` — pySHACL validation of a candidate `:RobotDesign` against `ontology/constraints.shacl.ttl`, returning structured violations.
- `list_remaining_parts` — the chosen inventory, optionally net of a candidate design.
- `list_subassemblies` — the library's modules, part counts and attachment ports from `ports.json`, and whether the chosen parts can build each.
- `assemble_and_collide` — mates modules by port, runs whole-robot SHACL, BrickNet collision and PyBullet gravity checks, and writes `outputs/<name>.ldr` plus a BrickLink Studio copy in `outputs/StudioCompatible/` and a cable-free `outputs/<name>_simstudio.ldr` for SimStudio's physics (needs the LDraw library, `$LDRAW_DIR`, default `~/.ldraw`).
- `generate_pybricks_stub` — a first Pybricks program for a finished robot (`.ldr` or Turtle), written to `outputs/`.

## Layout & Knowledge Graph Location
- `server.py` — FastMCP server: all tools, RDF and file access. Loads the ontology, shapes and every `data/*.ttl` kit once at startup and fails with a clear error if one it needs is missing. `ACTIVE` is the chosen inventory plus the ontology, or `None` before the first choice; only `load_inventory` replaces it.
- `inventory.py` — the catalogue of all kits, the three modes, the parts-file readers, and `SAME_PART` (versions of one part that do the same job; never put pins with and without friction together). Kit graphs are never changed: a combined inventory is a new graph in `urn:lego-kg-mcp:inventory#`.
- `assembler.py` — port-mating math, LDraw read/write, collisions, joint graph and gravity check. No RDF. Needs `bricknet` + `brickagent`; `server.py` sets `assembler = None` without them and the other six tools keep working.
- `starter_code.py` — hub, sensor and wheel tables, port choice and program text for `generate_pybricks_stub`. No RDF. A new hub needs an entry in `HUBS`, `SENSORS` and, for wheels whose name gives no tyre size, `WHEEL_DIAMETER_MM`. Attachment motors must keep their angle limit and stall stop.
- `outputs/` — generated robots and programs (git-ignored).
- `examples/` — saved agent runs: `shacl_repair_demo/` (SHACL repair) and `closed_loop_demo/` (assemble, render, critique). They are records of real tool output; do not edit the reports by hand.
- `fastmcp.json` — FastMCP run/install config (stdio, uv project environment).
- `tests/test_mcp_server.py` — in-memory `fastmcp.Client` tests for the KG tools; `tests/test_inventory.py` — modes and parts files; `tests/test_assembler.py` — library, assembly and stdio tests; `tests/test_starter_code.py` — runs generated programs against a stand-in for Pybricks.
- `tests/eval_suite.py` — requests with a design and the verdict the checks must give; `tests/eval_baseline.json` is the saved result. A new SHACL rule needs a case here (`tests/test_eval_suite.py` checks this). Never update the baseline to hide a changed verdict; say in the PR why it changed.
- The KG checkout is `$LEGO_KG_DIR`, defaulting to the sibling `../lego-robotics-kg` (resolved from `server.py`, not the working directory). Never copy KG files into this repo.
- The module library is `$LEGO_SUBASSEMBLIES_DIR`, defaulting to the sibling `../lego-subassemblies-ldr`. Read it only through `ports.json` and the `.ldr` files, never import its Python, and never modify it.

## Python Runtime
Use the `lego-ai` conda interpreter, which has `bricknet`, `brickagent`, `pybullet`, `fastmcp`, `rdflib` and `pyshacl`: `/opt/homebrew/Caskroom/miniconda/base/envs/lego-ai/bin/python`. The workspace `.mcp.json` starts the server with it. The `uv` environment has no physics packages unless synced with `--extra assembly`.

## Canonical Namespaces & Vocabulary
Prefixes (auto-injected into SPARQL and candidate Turtle when undeclared): `lr:` `<https://rupam-tinkers.github.io/lego-robotics-kg/ontology#>`, `lrdata:` (the parts of the chosen inventory), `lrsh:` `<https://rupam-tinkers.github.io/lego-robotics-kg/shapes#>`, plus `owl`, `rdf`, `rdfs`, `sh`, `xsd`.
- **Hardware Classes:** `:KinematicLink` (`:Beam`, `:Frame`, `:Panel`), `:JointConnector` (`:Pin`, `:Axle`, `:StudConnector`, `:Hinge`, `:BallJoint`), `:Transmission` (`:SpurGear`, `:BevelGear`, `:WormGear`, `:Rack`, `:WheelHub`), `:Actuator` (`:Motor`), `:Sensor`, `:ControllerHub`
- **Candidate Design Classes:** `:RobotDesign`, `:PartUsage`, `:PortConnection`, `:GearMesh`, `:MotorMount`, `:DriveWheel`
- **Core Properties:** `:hasToothCount`, `:hasPortType`, `:connectorFamily` (`"Stud" | "Pin" | "Axle" | "Hinge" | "Ball"`), `:hasLengthStuds`, `:inKitQuantity`, `:ldrawId`

## Engineering Rules & Guardrails
1. **Never hardcode LEGO part IDs:** design recommendations and `.ldr` generation must query the KG first and keep used counts `<= :inKitQuantity` (`list_remaining_parts`, `validate_design_shacl`).
2. **The KG is read-only:** `query_kg_sparql` rejects SPARQL Update operations and `SERVICE`; `validate_design_shacl` rejects candidates that assert kit-catalogue facts (`:inKitQuantity`, `:hasToothCount`, hub profiles, …), `:inventoryMode`, schema axioms, or triples about `lr:` or kit subjects (`KitGraphOverride`). Keep these guards when adding tools.
3. **Structured, deterministic results:** tools return plain `dict`s with stable key sets and sorted lists so an LLM can self-correct; report bad input as data (`ok: false`, `TurtleSyntaxError`), not exceptions.
4. **LDraw conventions:** `:ldrawId` values are bare IDs; append `.dat` when emitting LDraw lines; grid spacing `20 LDU = 1 stud`; `.ldr` files include `0 STEP` markers for BrickLink Studio.
5. **No kit is special:** read parts from `ACTIVE.inventory` (what the builder has) or `KG.catalogue` (what is known), never from one kit's namespace. Part names of any kit are resolved by `Catalogue.resolve`.
6. **Schema changes belong upstream:** ontology/SHACL edits go to lego-robotics-kg (additive only), then re-run this repo's tests.
7. **`Pin` ports are holes:** two mated `Pin` ports need a connecting pin. `place_modules` adds one per mated pair, chosen from the KG, and it counts against the kit. Ports that line up are mated automatically.
8. **`ok` means every check passed:** anything that makes a robot unbuildable goes in `problems`; advice goes in `warnings`. Unchecked is `None`, never `0` or `True`.
9. **Collider and mass tables:** `COLLIDER_BODY` maps kit parts whose LDraw file includes a cable to BrickNet's rigid body, and `MASS_GRAMS` gives real weights for electronics, which BrickNet models as hollow shells. A new motor, sensor or hub in the library needs an entry in both where it applies, and a motor whose output has pin holes one in `on_output_hub`.
10. **Verified robot:** `DriveBase_2Wheel` + `ColorSensorMount` (front) + `RackPinionLift` (rear) passes everything. `ColorSensorMount` + `SimpleGrabber` exceeds the kit and collides. For EV3: `EV3_DriveBase` + `EV3_ArmLift` (rear) + `EV3_ColorSensorMount` (front).
11. **Look at the render before calling a robot done:** cables are not collision-checked. Prefer `rear_hub_upper_*` for the lift, which leaves 3 studs for its motor cable.

## Common Commands
- Run tests: `/opt/homebrew/Caskroom/miniconda/base/envs/lego-ai/bin/pytest` (`uv run pytest` skips the assembly tests)
- Run the server (stdio): `/opt/homebrew/Caskroom/miniconda/base/envs/lego-ai/bin/python server.py`, or without assembly `uv run fastmcp run fastmcp.json`
- List / call tools over stdio: `uv run fastmcp list server.py`, `uv run fastmcp call server.py query_kg_sparql sparql_query='ASK { ?h a lr:ControllerHub }'`
- Point at other checkouts: set `LEGO_KG_DIR`, `LEGO_SUBASSEMBLIES_DIR` and `LDRAW_DIR`
