# The checks say yes, the picture says not quite

An AI agent was asked to build a competition rover from pre-built LEGO SPIKE Prime modules. Rules and physics rejected the first version. The second version passed every automated check, and then a render showed a problem none of them could see.

> **The request:** a rover on `DriveBase_2Wheel` with `ColorSensorMount` and `SimpleGrabber`, plus the gearbox or the lift if the kit has enough parts. It must pass every check, and look right too.

The agent worked in a loop with two MCP servers: `lego-kg-mcp` (`list_subassemblies`, `assemble_and_collide`) to build and check, and `ldraw` (`check_renderer`, `render_ldraw_file`, `bill_of_materials`) to render in Blender and look at the result. Sizes are in LDraw units: 20 LDU = 1 stud = 8 mm.

## Side by side

| | v1: as requested | v2: lift instead of grabber | v3: final |
|---|---|---|---|
| **Result** | ❌ Rejected | ⚠️ Passes, but looks wrong | ✅ Passes and looks right |
| **Front** | Sensor and grabber | Sensor | Sensor |
| **Rear** | Nothing | Lift on `rear_hub_lower_*` | Lift on `rear_hub_upper_*` |
| **SHACL violations** | 2 | 0 | 0 |
| **Colliding part pairs** | 21 (up to 7.9 LDU deep) | 0 | 0 |
| **Gravity check** | Not run: parts collide | Stands | Stands |
| **Margin before tipping** | – | 63.5 LDU (25 mm) | 63.5 LDU (25 mm) |
| **Room under the lift motor for its cable** | – | 1 stud | 3 studs |
| **Pins holding the lift** | – | 4 | 2 |
| **Report** | [`v1_report.json`](v1_report.json) | [`v2_report.json`](v2_report.json) | [`v3_report.json`](v3_report.json) |

## v1: rejected by the rules

![v1 render](v1_render.png)

It looks like a working robot, but it can't be built:

- **Not enough parts.** It needs 7 of the 1×5 beam `32316` (the kit has 5) and 16 of the 3-long pin `6558` (the kit has 14).
- **Overlapping modules.** The grabber and the sensor mount take up the same space in 21 places.

Other ports or a different `roll_deg` might fix the overlaps, but not the parts shortage. So one module had to go, and the agent swapped the grabber for `RackPinionLift`. The gearbox was not an option either: the sensor and lift already use all 14 `6558` pins.

**Why the lift is on the back:** on the front, above the sensor, it fits and uses no extra parts, but the robot tips forward. Its centre of mass is 8.6 LDU (3 mm) past the wheels ([`front_lift_report.json`](front_lift_report.json)).

## v2: passes every check, fails the visual one

![v2 render](v2_render.png)

| What the agent looked for | What it saw |
|---|---|
| Floating modules | None. Both modules sit flush against the drive base. |
| Wrong orientation | None. The lift is upright and the sensor points down, so no `roll_deg` is needed. |
| Wheels on the ground | Yes: wheels and rear castor. The sensor is 21 LDU (about 1 stud) above the mat. |
| Sensor alignment | Centred, ahead of the wheels. |
| Hub access | Ports, buttons and charging socket are all free. |
| **Cables** | **Wrong.** A plug sits inside the lift frame, where the carriage moves, and a cable coil cuts through the lift motor. |

`assemble_and_collide` does not check cables, because BrickNet has no collision shapes for them. A separate measurement confirmed what the picture showed: the lift motor's own cable ran 22 LDU into the castor mount and ended 64 LDU below the floor.

LDraw draws every cable in one fixed shape, and real cables bend, so overlaps in the drawing don't prove a robot can't be built. The space does matter: the cable leaves the bottom of the motor, and v2 left it 1 stud (8 mm) to turn in.

## v3: the fix

One port changed: the lift moved up two studs, from `rear_hub_lower_*` to `rear_hub_upper_*`.

![The lift motor in v2 and v3](v2_vs_v3_motor_cable.png)

The motor now has 3 studs of space below it, and the plug is out of the carriage's path. The same checks were run again and still pass.

![v3 render](v3_render.png)

![v3 from the other two corners](v3_render_angles_30_210.png)

**The trade-off:** higher up, only two pins line up instead of four. That meets the library's minimum of two, but it is a weaker joint. If the lift has to carry real weight, use v2 and route the cable carefully, or add a brace.

**Still to do by hand:** route the cables. In the drawing, the lift motor's cable still touches the castor mount and ends 24 LDU below the floor, and one drive motor's cable still overlaps the lift frame by up to 6.5 LDU.

## The final robot

- **Model:** [`competition_rover_v3.ldr`](competition_rover_v3.ldr). For BrickLink Studio, open [`competition_rover_v3.studio.ldr`](competition_rover_v3.studio.ldr), which uses Studio's part numbers.
- **Parts:** 90, including the 5 pins that join the modules ([`bill_of_materials.json`](bill_of_materials.json)). It uses every `6558` pin and every `32316` beam in the kit, so there are no spares of either.
- **Weight:** about 426 g with the hub battery.

| Connection | Pins |
|---|---|
| `ColorSensorMount.rear_mount_left/center/right` → `DriveBase_2Wheel.front_frame_left/center/right` | 3 |
| `RackPinionLift.rear_lower_right/left` → `DriveBase_2Wheel.rear_hub_upper_left/right` | 2 |

Left and right swap on the lift because it faces backwards. The robot therefore senses going forwards and lifts in reverse.

## What each check caught

| Problem | SHACL rules | Collision check | Gravity check | Looking at the render |
|---|---|---|---|---|
| Too few parts (v1) | ✅ | | | |
| Modules overlapping (v1) | | ✅ | | Missed: it looked fine |
| Tipping forward (lift on the front) | | | ✅ | Not rendered |
| Cables in the way (v2) | | Not covered | | ✅ |

Neither side is enough alone. The picture made v1 look buildable, and the checks passed v2 without a word about the cables.

## What was not checked

- **A real build.** Everything here is simulated. The rover has since been built from a real kit, and it drives and lifts: see the [physical audit](https://github.com/rupam-tinkers/lego-robotics-kg/blob/main/docs/physical_audit_v3.md).
- **Joint strength.** The gravity check treats joined parts as one solid piece.
- **The lift under load.** Separately from the tools above, the carriage was moved through its full travel (40 LDU up and down) and hit nothing on v2 or v3. Nothing was tested with a payload.

## How this was run

- The reports, renders and parts list are the MCP tools' own output from this session, with local folder paths shortened. The close-up is cropped from two of the renders. The cable and carriage measurements were one-off scripts and are not part of either server.
- Renderer: Blender 5.3.1 with the ImportLDraw add-on and the LDraw library in `~/.ldraw`.
- Extra views: [v2 side and front](v2_render_side_front.png), [v3 side and front](v3_render_side_front.png).

To repeat it, send the `request` block of any report to `assemble_and_collide`, then render the file it returns:

```text
render_ldraw_file(path="<ldr_path from the report>", azimuths="-60,120", resolution=800, samples=32)
```
