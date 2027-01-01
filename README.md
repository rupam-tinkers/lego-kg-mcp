# lego-kg-mcp

Model Context Protocol (MCP) server for LEGO robotics: SPARQL querying, SHACL validation, and kit inventory tracking over the [lego-robotics-kg](../lego-robotics-kg) knowledge graph of LEGO sets: SPIKE Prime (45678-1) and MINDSTORMS EV3 (31313-1).

It lets an LLM ground a robot design in real parts and real physics: look parts up, check a candidate design against deterministic SHACL constraints, read back structured violations, and fix them until the design conforms. It can also snap the pre-built modules of [lego-subassemblies-ldr](../lego-subassemblies-ldr) into a whole robot and check that for collisions and tipping.

## Tools

| Tool | Purpose | Returns |
|---|---|---|
| `load_inventory(mode=None, kit_ids=None, parts_file=None, extra_parts=None)` | Chooses which parts designs may use. See [Choosing your parts](#choosing-your-parts). | `{ok, inventory, unique_parts, pieces, unrecognised_parts, available_kits}` |
| `query_kg_sparql(sparql_query)` | Read-only SPARQL 1.1 `SELECT` / `ASK` over the ontology + chosen parts. Default prefixes are added when missing; updates, `SERVICE`, `CONSTRUCT` and `DESCRIBE` are rejected. | `{ok, type, variables, row_count, rows}` or `{ok: false, error}` |
| `validate_design_shacl(candidate_turtle)` | Validates a Turtle `lr:RobotDesign` with pySHACL against `constraints.shacl.ttl`: stock, hub ports and plugs, connector/socket families, gear-mesh centre distance, two-point motor mounts, symmetric drive wheels. | `{conforms, violation_count, violations: [{source_shape, focus_node, result_path, value_node, message}], report_text}` |
| `list_remaining_parts(candidate_turtle="", category=None)` | The chosen parts with `in_kit` / `used` / `remaining` per part, over-allocation flags, and an optional robotics-class filter (`Motor`, `Sensor`, `Transmission`, `KinematicLink`, `JointConnector`, …). | `{total_unique_parts, category, parts, over_allocated_parts, unknown_parts, totals}` |
| `list_subassemblies()` | The pre-built modules with their `.ldr` paths, part counts and attachment ports, and whether your parts can build them. | `{ok, library_dir, count, subassemblies: [{name, title, ldr_path, part_count, unique_parts, port_count, ports, buildable, missing_parts, other_versions}], inventory, note}` |
| `assemble_and_collide(base_module, attachments, output_filename="assembled_robot.ldr", run_gravity_check=True)` | Mates modules port to port, then checks SHACL rules, part collisions and stability, and writes a multi-step `.ldr`. See [Assembling a robot](#assembling-a-robot). | `{ok, shacl, collision_count, collisions, stability, ldr_path, studio_ldr_path, simstudio_ldr_path, connections, problems, warnings, other_versions}` |
| `generate_pybricks_stub(design, port_map=None, axle_track_mm=None, gear_ratio=None, attachment_limit_deg=90, output_filename="starter.py")` | Writes a first Pybricks program for a finished robot. See [Starter program](#starter-program). | `{ok, code, path, hub, ports, wheel_diameter_mm, axle_track_mm, gears, notes}` |

Bad input comes back as data, not exceptions: SPARQL errors as `ok: false`, Turtle errors as a `TurtleSyntaxError` violation, a design with no `lr:RobotDesign` as `MissingRobotDesign`, a design that tries to assert kit facts (e.g. its own `lr:inKitQuantity` or hub ports) or lift the stock limits (`lr:inventoryMode`) as `KitGraphOverride`, and an assembly request with an unknown module, port or file name as `AssemblyRequestError`.

Every answer about a design has an `inventory` field that says which parts it was checked against.

## Choosing your parts

The agent asks which LEGO sets you have before it designs anything, and calls `load_inventory`:

| You have | Call |
|---|---|
| One set | `load_inventory("single_kit", ["31313-1"])` |
| Several sets | `load_inventory("custom_inventory", ["45678-1", "31313-1"])` |
| A set and some loose parts | `load_inventory("custom_inventory", ["45678-1"], extra_parts={"32316": 4})` |
| Your own parts list | `load_inventory("custom_inventory", parts_file="/full/path/parts.csv")` |
| Any part you want | `load_inventory("unlimited")` |

- **Parts lists** can be a Rebrickable `.csv`, a BrickLink `.xml`, an LDraw `.ldr` or `.mpd`, or a BrickLink Studio `.io` file without a password. Colours are added together.
- **Same part in two sets:** the stock is added up, and `lrdata:part_<num>` stands for both.
- **Unknown parts** come back in `unrecognised_parts`. Only parts of a set in `lego-robotics-kg/data/` are known, so designs cannot use the others.
- **Another set:** run `uv run python etl/build_kg.py --kit <number> --download` in `lego-robotics-kg`, then restart the server.
- **Unlimited** lifts the quantities only. Ports, plugs, gears and motor mounts are still checked.
- **Nothing is assumed:** until a choice is made, the other tools answer that the agent has to ask you. The choice lasts until the next call or a server restart, and a server has one choice at a time.
- **Older and newer versions** of a part that do the same job count as one part, for example the friction pins 61332 and 2780. Pins with and without friction do not. `other_versions` says where a drawing shows a different version than you have.
- **Modules:** `list_subassemblies` says which pre-built modules your parts can build, and what is missing for the others. Modules whose names start with `EV3_` are made from the EV3 set; the others are made from SPIKE Prime parts, and of those the EV3 set can build only the gearbox.

## Setup

Requires Python 3.11+ and checkouts of `lego-robotics-kg` and `lego-subassemblies-ldr`:

```
BuildInPublic/
├── lego-robotics-kg/        # ontology, kit graph, SHACL shapes
├── lego-subassemblies-ldr/  # pre-built modules and ports.json
└── lego-kg-mcp/             # this repo
```

`assemble_and_collide` also needs `bricknet`, `brickagent` and BrickNet's colliders. Use one Python environment that has everything, such as the `lego-ai` conda environment:

```bash
pip install "fastmcp>=2.10" "pyshacl>=0.40.2" "rdflib>=7.6.0" pytest brickagent==0.1.0 bricknet==0.1.1
python -m bricknet fetch-meshes
pytest
```

With [uv](https://docs.astral.sh/uv/), `uv sync --extra assembly` installs the same packages. A plain `uv sync` leaves out the physics packages: the other six tools work, `assemble_and_collide` says what is missing, and its tests are skipped.

| Variable | Default | Used for |
|---|---|---|
| `LEGO_KG_DIR` | `../lego-robotics-kg` | Ontology, kit graph and shapes, read once at startup |
| `LEGO_SUBASSEMBLIES_DIR` | `../lego-subassemblies-ldr` | `ports.json` and module files, read on every call |
| `LDRAW_DIR` | `~/.ldraw` | LDraw parts library (the folder with `parts/`), for the SimStudio copies. Without it, `simstudio_ldr_path` is null |

Both defaults are relative to `server.py`, so the MCP client's working directory does not matter. The server reads `ontology/robotics_ontology.ttl`, `ontology/constraints.shacl.ttl` and every kit file in `data/` from `$LEGO_KG_DIR`. It refuses to start without the ontology, the shapes or any kit file.

## Running

```bash
uv run python server.py                 # stdio
uv run fastmcp run fastmcp.json         # same, via the FastMCP config
uv run fastmcp list server.py           # list tools over stdio
uv run fastmcp call server.py load_inventory    # sets with data
```

## Assembling a robot

```python
assemble_and_collide(
    base_module="DriveBase_2Wheel",
    attachments=[
        {"module": "ColorSensorMount", "from_port": "rear_mount_left",
         "to_module": "DriveBase_2Wheel", "to_port": "front_frame_left"},
        {"module": "RackPinionLift", "from_port": "rear_lower_right",
         "to_module": "DriveBase_2Wheel", "to_port": "rear_hub_lower_left"},
    ],
    output_filename="rover.ldr",
)
```

1. **Placement.** Each module is moved so `from_port` meets `to_port` face to face: same position, opposite axes. `roll_deg` then turns it about the mating axis (right-handed about `to_port`'s axis). A module that has to face the other way is swung about the vertical, so it stays upright and its left and right swap.
2. **Connecting pins.** `Pin` ports are holes, so a friction pin is added at each mated pair. Other ports that line up are mated automatically: one attachment usually pins a module at two or more points. List each module once; repeating it adds a second copy called `<module>#2`.
3. **SHACL.** All parts, connecting pins included, go through `validate_design_shacl` with one `lr:PortConnection` per mated pair and the motor anchor counts measured from the model. Gear meshes and drive wheels are not declared here; the library's own tests cover them.
4. **Collisions.** BrickNet's convex colliders report each overlapping pair and its depth. Overlaps up to 1 LDU are tolerated, which covers pins and axles seated in their holes.
5. **Gravity.** PyBullet drops the robot on a ground plane for two seconds. `support_margin_ldu` is how far the centre of mass lies inside the ground contacts; a negative value means it tips.
6. **Output.** `outputs/<output_filename>` has a `0 STEP` after every building step and between modules. Open `outputs/StudioCompatible/<output_filename>` in BrickLink Studio: it is the same robot with Studio's part ids. Import `outputs/<name>_simstudio.ldr` into SimStudio's physics simulator: it has no cables (LDraw's are rigid), and each motor is split into a body and a drive hub that can turn.

`ok` is true only if every check passes, and `problems` lists each reason when it is not. The files are written either way, so a failed robot can be inspected.

### Which modules go together

With the current library, on `DriveBase_2Wheel`:

| Modules | Result |
|---|---|
| `ColorSensorMount` front + `RackPinionLift` rear | Passes every check |
| Any single module | Fits the kit; passes with the mounting below |
| `ColorSensorMount` + `SimpleGrabber` | Rejected: two `6558` pins and two `32316` beams short, and they collide in every front or rear mounting |
| `SimpleGrabber` on `front_hub_upper_*`, or `RackPinionLift` on `front_hub_lower_*` | Tips forward: the centre of mass is up to 2 LDU past the wheels |
| `SimpleGrabber` `rear_lower_*` on `front_hub_middle_*` | Passes: the grabber rests on the ground |

For the EV3 set, on `EV3_DriveBase`: `EV3_ArmLift` (`rear_right` on `rear_left`) and `EV3_ColorSensorMount` (`rear_left` on `front_lower_left`) together pass every check. This rover was [built with real bricks](https://rupam-tinkers.github.io/lego-robotics-ai/story.html#ev3-build) and went together as designed. It has not run a program yet.

For a full example, see the [closed-loop demo](examples/closed_loop_demo/visual_critique_log.md): a rover rejected by the checks, fixed, then improved after looking at a Blender render.

### What the checks do not cover

- **Joint strength.** Joined parts count as one rigid body, so the gravity check finds tipping and loose parts, not joints that would bend or pull out.
- **Motion.** Modules are checked in the pose they are drawn in, not over the stroke of a lift or grabber, and not while driving or carrying a load.
- **Exact weight.** The hubs, motors and Color Sensors use BrickLink catalogue weights, with six AA batteries in the EV3 Brick; other parts are estimated from their volume. Treat a margin under 10 LDU as undecided.
- **Cables.** They are in the drawings but not in the collision check. Render the robot and look: LDraw draws them in one fixed shape, and a motor needs room for its cable to turn. The EV3 modules have no cables drawn at all. On the real EV3 rover, the builder had to keep the motor cables clear of the arm by hand.

## Starter program

```python
generate_pybricks_stub(design="/full/path/outputs/rover.ldr", port_map={"color_sensor": "D"}, attachment_limit_deg=120)
```

The program beeps, prints each sensor once and drives 30 cm forward. It is written to `outputs/<output_filename>` and replaces an older file with that name.

- **Hubs:** SPIKE Prime, Robot Inventor and MINDSTORMS EV3, with the [Pybricks](https://pybricks.com) firmware. It does not run with LEGO's own software.
- **Input:** a drawing from `assemble_and_collide`, or a Turtle design. The wheel size, wheel distance and gears are read from it. A Turtle design has no positions, so it needs `axle_track_mm`.
- **Ports:** drive motors get B and C, other motors and sensors the first free port that fits. Use `port_map` to match your cables.
- **Safety:** the robot drives at 200 mm/s at most. Attachment motors do not move by themselves; `move_to()` keeps them within `attachment_limit_deg` of where they start and lets go when they are stuck. For `RackPinionLift` use at most 120: turning it further breaks the lift. For `EV3_ArmLift` start with the arm level and use 50.
- **First run:** hold the robot with its wheels off the ground. If it spins on the spot, change the direction of one motor, as the comment in the program says.

The tests run every program against a stand-in for Pybricks. That shows the program is valid, not that a robot drives well.

## Test suite for the checks

`python tests/eval_suite.py` runs 23 requests through the server: 15 for SPIKE Prime, 8 for the EV3 set, combined sets, loose parts and unlimited mode. Each has a design that an agent could answer it with, and the verdict it must get, such as a third medium motor (not enough stock) or a grabber too high in front (tips over). It prints a table and writes `outputs/eval_report.json`.

`pytest` compares every case with `tests/eval_baseline.json`. After a wanted change, save a new baseline with `--update-baseline`. No language model is asked, so the suite measures the checks and not how well an agent designs.

## Register with Claude Code

### Standalone (this repo cloned on its own)

These `uv` commands register the server without `assemble_and_collide`'s physics packages. For all seven tools, use the Python environment from [Setup](#setup) as in the multi-repo example below.

From the root of this repo, with the [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) installed and a `lego-robotics-kg` checkout somewhere on disk:

```bash
uv sync
uv run fastmcp install claude-code server.py \
  --name lego-kg-mcp \
  --project "$PWD" \
  --env LEGO_KG_DIR=/absolute/path/to/lego-robotics-kg
```

This runs `claude mcp add lego-kg-mcp -e LEGO_KG_DIR=… -- uv run --with fastmcp --project <this repo> fastmcp run <this repo>/server.py` in Claude Code's default (local) scope, i.e. for the directory you run it from. Use absolute paths: Claude Code launches the server from its own working directory, and `--project` / `LEGO_KG_DIR` are stored exactly as given. `fastmcp install` looks for the `claude` executable on `PATH`, in `~/.claude/local/claude`, or in `/usr/local/bin/claude`; a shell alias is not enough.

To register it for every project instead, call `claude mcp add` directly with `-s user`:

```bash
claude mcp add lego-kg-mcp -s user -e LEGO_KG_DIR=/absolute/path/to/lego-robotics-kg -- \
  uv run --project "$PWD" fastmcp run "$PWD/server.py"
```

Check it with `claude mcp list` (should show `✔ Connected`) or `claude mcp get lego-kg-mcp`.

### Multi-repo workspace (shared `.mcp.json`)

When this repo sits next to `lego-robotics-kg` and `lego-subassemblies-ldr` in a parent workspace directory, the server can instead be declared once in `<workspace>/.mcp.json` (project scope). Point `command` at the Python that has `bricknet` and `brickagent`:

```json
{
  "mcpServers": {
    "lego-kg-mcp": {
      "type": "stdio",
      "command": "/abs/conda/envs/lego-ai/bin/python",
      "args": ["/abs/workspace/lego-kg-mcp/server.py"],
      "env": {
        "LEGO_KG_DIR": "/abs/workspace/lego-robotics-kg",
        "LEGO_SUBASSEMBLIES_DIR": "/abs/workspace/lego-subassemblies-ldr"
      }
    }
  }
}
```

Project-scoped servers need a one-time approval: accept the prompt (or use `/mcp`) when Claude Code starts in that directory, or list the server in `<workspace>/.claude/settings.local.json` as `"enabledMcpjsonServers": ["lego-kg-mcp"]`, which takes effect once the folder itself is trusted. Sessions started inside a child repo find the parent `.mcp.json` but need their own approval.

## Example design

```turtle
@prefix d: <urn:design:rover#> .      # lr: and lrdata: are injected automatically

d:rover a lr:RobotDesign ;
    lr:hasPartUsage d:leftMotor , d:rightMotor ;
    lr:hasMotorMount d:leftMount , d:rightMount .
d:leftMotor  a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:rightMotor a lr:PartUsage ; lr:usesPart lrdata:part_54696 ; lr:usedQuantity 1 .
d:leftMount  a lr:MotorMount ; lr:motorUsage d:leftMotor  ; lr:anchorCount 2 .
d:rightMount a lr:MotorMount ; lr:motorUsage d:rightMotor ; lr:anchorCount 1 .
```

`validate_design_shacl` rejects this with one `lrsh:MotorDualAnchorShape` violation (focus node `d:rover`, value node `d:rightMotor`) whose message says to add a second anchor point.
