# An LLM designs a robot, SHACL says no, the LLM fixes it

An AI agent was asked for a LEGO robot that cannot be built. A knowledge graph of the kit and six SHACL rules caught every problem, and the agent used the error messages to redesign it.

> **The request:** "Design a 4-motor climbing robot with 3 sensors, a 12T-to-24T gear train spaced 40 LDU apart, and single-pin motor mounts using SPIKE Prime 45678."

The agent worked through three tools of the `lego-kg-mcp` server: `query_kg_sparql` and `list_remaining_parts` to look up the kit, and `validate_design_shacl` to check each design. (LDU is the LDraw unit: 20 LDU = 1 stud.)

## Side by side

| | Attempt 1: what was asked for | Attempt 2: what can be built |
|---|---|---|
| **Result** | ❌ Rejected, 12 violations | ✅ Conforms, 0 violations |
| **Motors** | 4 medium motors (the kit has 2) | 2 medium motors |
| **Sensors** | Colour, distance, force | Colour, distance, force (all kept) |
| **Hub ports** | 7 of 6 | 5 of 6 |
| **Gears** | 12T → 24T, four pairs | 12T → 36T, two pairs |
| **Reduction** | 2:1 | 3:1 |
| **Axle spacing** | 40 LDU | 60 LDU (3 studs) |
| **Motor mounts** | 1 pin each | 4 pins each |
| **Over-allocated parts** | 3 | 0 (73 of 524 pieces used) |

## Attempt 1: rejected

Design: [`attempt_1_invalid.ttl`](attempt_1_invalid.ttl) · Full report: [`attempt_1_shacl_report.json`](attempt_1_shacl_report.json)

This attempt was set up to fail: the agent was told to take the request literally. For the 24-tooth gear it used a common LEGO part number from memory (3648), the way an LLM without the graph would. This kit doesn't contain one.

| SHACL shape | Violations | What it caught |
|---|---|---|
| `InventoryCapShape` | 3 | Too many motors, too many 12T gears, and a gear that isn't in the kit |
| `HubPortBudgetShape` | 1 | 7 devices for 6 ports |
| `GearMeshDistanceShape` | 4 | All four gear pairs |
| `MotorDualAnchorShape` | 4 | All four single-pin motors |

The exact messages follow. Where a shape fired once per motor or gear pair, the first is shown.

**`InventoryCapShape`**

```text
Part Motor, Medium Servo SPIKE (https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_54696) is used 4 times but the SPIKE Prime 45678-1 kit provides 2. Reduce its lr:usedQuantity or substitute an equivalent part with spare stock.
```
```text
Part Technic Gear 12 Tooth Double Bevel (https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_32270) is used 4 times but the SPIKE Prime 45678-1 kit provides 3. Reduce its lr:usedQuantity or substitute an equivalent part with spare stock.
```
```text
Part a part not in the kit (https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_3648) is used 4 times but the SPIKE Prime 45678-1 kit provides 0. Reduce its lr:usedQuantity or substitute an equivalent part with spare stock.
```

**`HubPortBudgetShape`**

```text
Design uses 7 motors and sensors but the SPIKE Prime Large Hub has only 6 LPF2 ports. Remove 1 motor or sensor usage(s).
```

**`GearMeshDistanceShape`** (×4)

```text
Gear mesh urn:design:climber-attempt-1#frontLeftMesh places Technic Gear 12 Tooth Double Bevel and https://rupam-tinkers.github.io/lego-robotics-kg/data/45678-1#part_3648 40.0 LDU apart, but their tooth counts require {?expected} LDU. Move the axles to (T_driver + T_driven) / 16 * 20 LDU, or choose gears whose sum of teeth fits the spacing.
```

The unfilled `{?expected}` is real output. The graph has no tooth count for a gear that isn't in the kit, so the rule rejects the pair but can't say what the spacing should be. By the formula, a 12T and a 24T need 45 LDU, or 2.25 studs, which doesn't land on the stud grid anyway.

**`MotorDualAnchorShape`** (×4)

```text
Motor usage urn:design:climber-attempt-1#frontLeftMotor (Motor, Medium Servo SPIKE) is anchored by 1 point(s); motor torque will twist it loose. Add an lr:MotorMount for it with lr:anchorCount >= 2 (e.g. two pins through the motor's pin holes).
```

## Attempt 2: fixed

The brief for this round set the goal (a 2-motor geared rover, with 12T + 36T at 60 LDU as an example). The agent worked out the rest of the design: the layout, the parts, the sensor placement and the four-pin mounts.

Design: [`attempt_2_valid.ttl`](attempt_2_valid.ttl) · Full report: [`attempt_2_shacl_report.json`](attempt_2_shacl_report.json)

| Violation | Fix |
|---|---|
| 4 motors, kit has 2 | Drive two wheels instead of four, and recover torque through gearing |
| 7 devices, 6 ports | Dropping two motors frees the ports, so all three sensors stay and one port is spare |
| 24T gear not in the kit | Query the graph for every gear pair it can make. 12T → 36T gives the biggest single-stage reduction |
| Wrong axle spacing | (12 + 36) / 16 × 20 = 60 LDU, exactly 3 holes on a beam |
| Single-pin motors | Four pins per motor into the chassis frame, three of which run on into the hub |

The redesign passed on its first validation:

```json
{
  "conforms": true,
  "violation_count": 0,
  "violations": [],
  "report_text": "Validation Report\nConforms: True\n"
}
```

As a check that this pass means something, the motor count, gear spacing and pin count were each broken again, one at a time. Every time, the matching rule fired.

## From graph to model

[`generate_rover_ldr.py`](generate_rover_ldr.py) turns the validated design into an LDraw model in 10 building steps. It refuses to run if the design doesn't conform, takes part IDs, colours and tooth counts from the graph, and stops if the model and the design list different parts.

| File | Use it with |
|---|---|
| [`climbing_rover_valid.studio.ldr`](climbing_rover_valid.studio.ldr) | **BrickLink Studio 2.0** |
| [`climbing_rover_valid.ldr`](climbing_rover_valid.ldr) | Tools that use the official LDraw library. Uses only the graph's `lr:ldrawId` values |

There are two files because Studio names four of these parts differently (hub, motor, wheel, short pin) and gives two sensors a different origin.

[`remaining_parts.json`](remaining_parts.json) lists what is left in the box: 451 pieces, with nothing over-allocated.

## What the rules don't check

- **Whether parts fit together.** SHACL checks counts, ports, gear spacing and mounts, not 3D geometry. Pin alignment and collisions were checked separately against the LDraw part files. The only overlaps are the moulded cables, which flex on the real parts.
- **Axles turning in round holes.** That is how LEGO makes a bearing, but `ConnectorCompatibilityShape` would reject an axle in a pin hole, so the design graph leaves those joints out.
- **Whether it climbs.** 3:1 gearing triples motor torque before friction losses. Nobody has built or driven this rover yet, and the hub battery isn't in the model.
