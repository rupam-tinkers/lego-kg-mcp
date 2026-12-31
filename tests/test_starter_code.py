"""Tests for generate_pybricks_stub: every program is run against a small stand-in for Pybricks."""

import enum
import sys
from pathlib import Path
from types import ModuleType

import pytest

import server
import starter_code
from test_inventory import EV3, EV3_HUB, EV3_MOTOR, EV3_SENSOR, SPIKE_HUB, SPIKE_MOTOR, SPIKE_SENSOR, design
from test_mcp_server import VALID_TWO_MOTOR_DESIGN, call

ROVER_V3 = Path(__file__).resolve().parents[1] / "examples/closed_loop_demo/competition_rover_v3.ldr"
KIT_FIXTURES = server.resolve_kg_dir() / "tests/fixtures"


@pytest.fixture(autouse=True)
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_DIR", tmp_path)
    return tmp_path


def run(code: str, monkeypatch, stuck: bool = False) -> tuple[dict, list]:
    """Run a program; returns its variables and what it told the hub, motors and sensors to do."""
    log: list = []

    class Device:
        def __init__(self, port, *args, **kwargs):
            assert port not in ports, f"{port} is used twice"
            ports.append(port)
            self.port, self.args, self.kwargs = port, args, kwargs

    ports: list = []

    class Motor(Device):
        def reset_angle(self, angle): log.append(("reset", self.port.name, angle))
        def run_target(self, speed, angle, then, wait): log.append(("run_target", self.port.name, angle))
        def done(self): return not stuck
        def stalled(self): return stuck
        def stop(self): log.append(("stop", self.port.name))
        def angle(self): return 7

    class DriveBase:
        def __init__(self, left, right, wheel_diameter, axle_track):
            log.append(("drive_base", left.port.name, right.port.name, wheel_diameter, axle_track))

        def settings(self, straight_speed): log.append(("speed", straight_speed))
        def straight(self, distance): log.append(("straight", distance))

    def sensor(*readings):
        return type("Sensor", (Device,), {r: lambda self, r=r: log.append((r, self.port.name)) for r in readings})

    hub = type("Hub", (), {"speaker": type("Speaker", (), {"beep": staticmethod(lambda: log.append(("beep",)))})})
    # Only what the real modules have: https://docs.pybricks.com
    modules = {
        "hubs": {"PrimeHub": hub, "InventorHub": hub, "EV3Brick": hub},
        "pupdevices": {"Motor": Motor, "ColorSensor": sensor("reflection"), "UltrasonicSensor": sensor("distance"),
                       "ForceSensor": sensor("force")},
        "ev3devices": {"Motor": Motor, "ColorSensor": sensor("reflection"), "UltrasonicSensor": sensor("distance"),
                       "InfraredSensor": sensor("distance"), "TouchSensor": sensor("pressed"),
                       "GyroSensor": sensor("angle")},
        "parameters": {"Port": enum.Enum("Port", "A B C D E F S1 S2 S3 S4"), "Stop": enum.Enum("Stop", "HOLD"),
                       "Direction": enum.Enum("Direction", "CLOCKWISE COUNTERCLOCKWISE")},
        "robotics": {"DriveBase": DriveBase},
        "tools": {"wait": lambda ms: None},
    }
    monkeypatch.setitem(sys.modules, "pybricks", ModuleType("pybricks"))
    for name, contents in modules.items():
        module = ModuleType(f"pybricks.{name}")
        vars(module).update(contents)
        monkeypatch.setitem(sys.modules, module.__name__, module)
    program: dict = {}
    exec(compile(code, "starter.py", "exec"), program)
    return program, log


def make(design_text, **kwargs) -> dict:
    result = call("generate_pybricks_stub", design=str(design_text), **kwargs)
    assert result["ok"], result
    return result


def ports(result: dict) -> dict[str, str]:
    return {role: d["port"] for role, d in result["ports"].items()}


# --- robots that work -------------------------------------------------------------

def test_v3_rover_drawing_gives_the_real_robots_numbers(monkeypatch, outputs):
    """The build of 29 December 2026: lift on A, drive on B and C, sensor on D, 17.5 cm per wheel turn."""
    result = make(ROVER_V3, attachment_limit_deg=120, port_map={"color_sensor": "D"})
    assert ports(result) == {"left_motor": "B", "right_motor": "C", "attachment_1": "A", "color_sensor": "D"}
    assert (result["wheel_diameter_mm"], result["axle_track_mm"], result["gears"]) == (56.0, 80.0, [1, 1])
    assert result["wheel_diameter_mm"] * 3.14159 == pytest.approx(175, abs=1.5)
    assert Path(result["path"]) == outputs / "starter.py"
    assert Path(result["path"]).read_text() == result["code"]
    program, log = run(result["code"], monkeypatch)
    assert log == [("drive_base", "B", "C", 56, 80), ("speed", 200), ("reset", "A", 0), ("beep",),
                   ("reflection", "D"), ("straight", 300)]
    # The motors point outwards, so they must turn opposite ways.
    assert [program[m].args[0].name for m in ("left_motor", "right_motor")] == ["COUNTERCLOCKWISE", "CLOCKWISE"]


def test_attachment_motor_stays_in_its_limit_and_lets_go_when_stuck(monkeypatch):
    code = make(ROVER_V3, attachment_limit_deg=120)["code"]
    program, log = run(code, monkeypatch)
    log.clear()
    assert program["move_to"](program["attachment_1"], 900) and program["move_to"](program["attachment_1"], -900)
    assert log == [("run_target", "A", 120), ("run_target", "A", -120)]
    program, log = run(code, monkeypatch, stuck=True)
    log.clear()
    assert program["move_to"](program["attachment_1"], 45) is False
    assert log[-1] == ("stop", "A")


def test_turtle_design_uses_its_gears(monkeypatch):
    result = make(VALID_TWO_MOTOR_DESIGN, axle_track_mm=112)
    assert result["gears"] == [12, 36]
    program, log = run(result["code"], monkeypatch)
    assert program["left_motor"].kwargs == {"gears": [12, 36]}
    assert ("drive_base", "B", "C", 56, 112) in log


def test_ev3_rover_has_sensors_on_numbered_ports(monkeypatch):
    result = make((KIT_FIXTURES / "valid_ev3_rover.ttl").read_text(), axle_track_mm=120)
    assert result["hub"] == "EV3Brick" and result["wheel_diameter_mm"] == 43.2
    assert ports(result)["left_motor"] == "B" and ports(result)["touch_sensor"] == "1"
    program, _ = run(result["code"], monkeypatch)
    assert program["touch_sensor"].port.name == "S1"


def test_robot_without_wheels_does_not_drive(monkeypatch):
    result = make(design((EV3_HUB, 1), (EV3_MOTOR, 1), (EV3_SENSOR, 1)))
    assert result["wheel_diameter_mm"] is None and any("does not drive" in n for n in result["notes"])
    _, log = run(result["code"], monkeypatch)
    assert log == [("reset", "A", 0), ("beep",), ("pressed", "S1")]


def test_the_choice_of_sets_is_not_needed(monkeypatch):
    monkeypatch.setattr(server, "ACTIVE", None)
    make(ROVER_V3)


@pytest.mark.parametrize("port_map", [{"attachment_1": "F"}, {"left_motor": "Port.A", "right_motor": "e"}])
def test_port_map_moves_devices(port_map, monkeypatch):
    result = make(ROVER_V3, port_map=port_map)
    for role, port in port_map.items():
        assert ports(result)[role] == port[-1].upper()
    run(result["code"], monkeypatch)  # The stand-in refuses a port that is used twice.


# --- robots and input that are refused --------------------------------------------

@pytest.mark.parametrize("arguments, message", [
    ({"port_map": {"left_motor": "Z"}}, "no port Z"),
    ({"port_map": {"left_motor": "A", "right_motor": "A"}}, "used twice"),
    ({"port_map": {"wing": "A"}}, "unknown wing"),
    ({"output_filename": "../x.py"}, "plain file name"),
    ({"output_filename": "x.sh"}, "plain file name"),
    ({"attachment_limit_deg": 0}, "attachment_limit_deg"),
    ({"axle_track_mm": 3}, "axle_track_mm"),
    ({"gear_ratio": 0}, "gear_ratio"),
])
def test_bad_arguments(arguments, message, outputs):
    result = call("generate_pybricks_stub", design=str(ROVER_V3), **arguments)
    assert result["ok"] is False and message in result["error"]
    assert not list(outputs.iterdir())


@pytest.mark.parametrize("text, message", [
    (design((SPIKE_MOTOR, 1)), "exactly one hub"),
    (design((SPIKE_HUB, 2)), "exactly one hub"),
    (design((SPIKE_HUB, 1), (EV3_MOTOR, 1)), "does not fit the plugs"),
    (design((EV3_HUB, 1), (SPIKE_SENSOR, 1)), "does not fit the plugs"),
    (design((SPIKE_HUB, 1), (SPIKE_SENSOR, 7)), "no free port"),
    (VALID_TWO_MOTOR_DESIGN, "Give axle_track_mm"),
    ("not turtle", "cannot be read"),
    ("/no/such/robot.ldr", "robot.ldr"),
    ("", "lr:RobotDesign"),
])
def test_robots_without_a_program(text, message):
    result = call("generate_pybricks_stub", design=text)
    assert result["ok"] is False and message in result["error"], result


def test_ev3_motor_on_a_sensor_port_is_refused():
    result = call("generate_pybricks_stub", design=design((EV3_HUB, 1), (EV3_MOTOR, 1)), port_map={"attachment_1": "1"})
    assert result["ok"] is False and "does not take a motor" in result["error"]


# --- wheels and gears -------------------------------------------------------------

@pytest.mark.parametrize("wheel, tyres, diameter", [
    (("39367pat0001", "Wheel 57 x 14"), [], 56.0),
    (("1", "Wheel 30 x 14"), ["Tyre 43.2 x 14 Offset Tread"], 43.2),
    (("1", "Wheel 30 x 14"), [], None),
    (("1", "Wheel 30 x 14"), ["Tyre 43.2 x 14", "Tyre 56 x 28"], None),
])
def test_wheel_diameter_includes_the_tyre(wheel, tyres, diameter):
    assert starter_code.wheel_diameter([("t", t) for t in tyres], wheel) == diameter


def test_drawing_with_geared_motors_and_with_four_driven_wheels():
    wheels = [("w", (-100, -70, 80)), ("w", (100, -70, 80))]
    assert starter_code.drive_wheels(wheels, [("m", (40, -30, 80)), ("m", (-40, -30, 80))]) == ("w", 200, None)
    assert starter_code.drive_wheels(wheels, [("m", (40, -70, 80)), ("m", (-40, -70, 80))]) == ("w", 200, (1, 0))
    assert starter_code.drive_wheels(wheels[:1], []) is None
    with pytest.raises(starter_code.StarterCodeError, match="several pairs"):
        starter_code.drive_wheels(wheels + [("w", (-100, -70, -80)), ("w", (100, -70, -80))], [])


def test_gears_come_from_the_design_when_they_match():
    assert starter_code.gears_for(3.0, [(12, 20), (12, 36)]) == (12, 36)
    assert starter_code.gears_for(3.0, []) == (1, 3) and starter_code.gears_for(0.6, []) == (5, 3)
