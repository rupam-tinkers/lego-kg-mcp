# lego-kg-mcp

Model Context Protocol (MCP) server for LEGO robotics: SPARQL querying, SHACL validation, and kit inventory tracking over the [lego-robotics-kg](../lego-robotics-kg) knowledge graph of the LEGO Education SPIKE Prime kit (45678-1).

It lets an LLM ground a robot design in real parts and real physics: look parts up, check a candidate design against deterministic SHACL constraints, read back structured violations, and fix them until the design conforms.

## Tools

| Tool | Purpose | Returns |
|---|---|---|
| `query_kg_sparql(sparql_query)` | Read-only SPARQL 1.1 `SELECT` / `ASK` over the ontology + kit graph. Default prefixes are added when missing; updates, `SERVICE`, `CONSTRUCT` and `DESCRIBE` are rejected. | `{ok, type, variables, row_count, rows}` or `{ok: false, error}` |
| `validate_design_shacl(candidate_turtle)` | Validates a Turtle `lr:RobotDesign` with pySHACL against `constraints.shacl.ttl`: inventory caps, 6 hub ports, connector/socket families, gear-mesh centre distance, two-point motor mounts, symmetric drive wheels. | `{conforms, violation_count, violations: [{source_shape, focus_node, result_path, value_node, message}], report_text}` |
| `list_remaining_parts(candidate_turtle="", category=None)` | Kit inventory with `in_kit` / `used` / `remaining` per part, over-allocation flags, and an optional robotics-class filter (`Motor`, `Sensor`, `Transmission`, `KinematicLink`, `JointConnector`, …). | `{total_unique_parts, category, parts, over_allocated_parts, unknown_parts, totals}` |

Bad input comes back as data, not exceptions: SPARQL errors as `ok: false`, Turtle errors as a `TurtleSyntaxError` violation, a design with no `lr:RobotDesign` as `MissingRobotDesign`, and a design that tries to assert kit facts (e.g. its own `lr:inKitQuantity`) as `KitGraphOverride`.

## Setup

Requires Python 3.11+, [uv](https://docs.astral.sh/uv/), and a checkout of `lego-robotics-kg`:

```
BuildInPublic/
├── lego-robotics-kg/   # ontology, kit graph, SHACL shapes
└── lego-kg-mcp/        # this repo
```

```bash
uv sync
uv run pytest
```

The server reads `ontology/robotics_ontology.ttl`, `data/spike_prime_45678.ttl` and `ontology/constraints.shacl.ttl` from `$LEGO_KG_DIR`, defaulting to the sibling `../lego-robotics-kg` (resolved relative to `server.py`, so the MCP client's working directory does not matter). It refuses to start if any file is missing.

## Running

```bash
uv run python server.py                 # stdio
uv run fastmcp run fastmcp.json         # same, via the FastMCP config
uv run fastmcp list server.py           # list tools over stdio
uv run fastmcp call server.py query_kg_sparql \
  sparql_query='SELECT ?g ?t WHERE { ?g lr:hasToothCount ?t }'
```

## Register with Claude Code

### Standalone (this repo cloned on its own)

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

When this repo sits next to `lego-robotics-kg` in a parent workspace directory, the server can instead be declared once in `<workspace>/.mcp.json` (project scope):

```json
{
  "mcpServers": {
    "lego-kg-mcp": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--project", "/abs/workspace/lego-kg-mcp",
               "fastmcp", "run", "/abs/workspace/lego-kg-mcp/server.py"],
      "env": { "LEGO_KG_DIR": "/abs/workspace/lego-robotics-kg" }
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
