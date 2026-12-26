import ast
import runpy
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools import mblock

CYBERPI_ROOT = Path(__file__).resolve().parent.parent / "cyberpi"
if str(CYBERPI_ROOT) not in sys.path:
    sys.path.insert(0, str(CYBERPI_ROOT))

SMART_ROVER = CYBERPI_ROOT / "apps" / "smart-rover" / "main.py"
SHARED_MODULES = ("shared", "shared.motion", "shared.servos")

BLUE = (0, 100, 255)
GREEN = (0, 255, 120)
RED = (255, 0, 0)
READY = ("READY!", 24, 20, 42, 1)
WALL = ("STOP WALL!", 24, 4, 42, 1)
POLICE = ("POLICE!", 24, 14, 42, 1)
WORKSITE = ("WORKSITE", 24, 8, 42, 1)
K2000 = ("K2000", 24, 24, 42, 1)
LINE = ("LINE!", 24, 20, 42, 1)
SPIN = ("SPIN!", 24, 20, 42, 1)

OFF = (0, 0, 0)
DIM = (40, 0, 0)
WHITE = (255, 255, 255)
AMBER = (255, 120, 0)
YELLOW = (255, 220, 0)
CYAN = (0, 220, 255)
PURPLE = (180, 0, 255)
SIREN_BLUE = (0, 60, 255)

ALL_RED = (RED,) * 5

POLICE_BARS = [
    (RED, RED, OFF, SIREN_BLUE, SIREN_BLUE),
    (RED, RED, WHITE, SIREN_BLUE, SIREN_BLUE),
    (SIREN_BLUE, SIREN_BLUE, OFF, RED, RED),
    (SIREN_BLUE, SIREN_BLUE, WHITE, RED, RED),
]
WORKSITE_BARS = [
    (AMBER, OFF, AMBER, OFF, AMBER),
    (OFF, AMBER, OFF, AMBER, OFF),
]
K2000_BARS = [
    (RED, DIM, OFF, OFF, OFF),
    (DIM, RED, DIM, OFF, OFF),
    (OFF, DIM, RED, DIM, OFF),
    (OFF, OFF, DIM, RED, DIM),
    (OFF, OFF, OFF, DIM, RED),
    (OFF, OFF, DIM, RED, DIM),
    (OFF, DIM, RED, DIM, OFF),
    (DIM, RED, DIM, OFF, OFF),
]
RAINBOW_BARS = [
    (RED, YELLOW, GREEN, CYAN, PURPLE),
    (YELLOW, GREEN, CYAN, PURPLE, RED),
    (GREEN, CYAN, PURPLE, RED, YELLOW),
    (CYAN, PURPLE, RED, YELLOW, GREEN),
    (PURPLE, RED, YELLOW, GREEN, CYAN),
]

Event = tuple
Phase = list[Event]
Color = tuple[int, int, int]
Bar = tuple[Color, ...]


class ScriptFinished(BaseException):
    pass


@dataclass(frozen=True)
class Inputs:
    keys: tuple[str, ...]
    sticks: dict[str, int]
    distance: float
    line: int | None


def hold(*keys: str, distance: float = 100, line: int | None = 0, **sticks: int) -> Inputs:
    return Inputs(keys, sticks, distance, line)


class FakeRobot:
    def __init__(self, script: tuple[Inputs, ...]):
        self.script = script
        self.phases: list[Phase] = [[]]

    def inputs(self) -> Inputs:
        in_startup = len(self.phases) == 1
        if in_startup:
            self.phases.append([])
        return self.script[len(self.phases) - 2]

    def record(self, name: str, *args: object) -> None:
        self.phases[-1].append((name, *args))

    def led_on(self, r: int, g: int, b: int, id: int | None = None) -> None:
        target = () if id is None else (id,)
        self.record("led.on", r, g, b, *target)

    def sleep(self, seconds: float) -> None:
        self.record("sleep", seconds)
        if len(self.phases) == 1:
            return
        if len(self.phases) > len(self.script):
            raise ScriptFinished
        self.phases.append([])

    def modules(self) -> dict[str, SimpleNamespace]:
        return {
            "cyberpi": SimpleNamespace(
                audio=SimpleNamespace(
                    set_vol=lambda vol: self.record("audio.set_vol", vol),
                    play=lambda name: self.record("audio.play", name),
                ),
                led=SimpleNamespace(on=self.led_on),
                display=SimpleNamespace(
                    show_label=lambda text, size, x, y, index: self.record(
                        "display.show_label", text, size, x, y, index
                    ),
                ),
            ),
            "gamepad": SimpleNamespace(
                is_key_pressed=lambda key: key in self.inputs().keys,
                get_joystick=lambda axis: self.inputs().sticks.get(axis, 0),
            ),
            "mbot2": SimpleNamespace(
                EM_stop=lambda port: self.record("stop", port),
                servo_set=lambda angle, port: self.record("servo_set", angle, port),
                drive_power=lambda left, right: self.record("drive_power", left, right),
            ),
            "mbuild": SimpleNamespace(
                quad_rgb_sensor=SimpleNamespace(
                    is_line=lambda zone, index: {("any", 1): self.inputs().line is not None}[zone, index],
                    get_offset_track=lambda index: {1: self.inputs().line}[index],
                ),
                ultrasonic2=SimpleNamespace(get=lambda index: {1: self.inputs().distance}[index]),
            ),
            "time": SimpleNamespace(sleep=self.sleep),
        }


def run_app(
    *script: Inputs, source: Path = SMART_ROVER, block_shared: bool = False
) -> list[Phase]:
    robot = FakeRobot(script)
    with mock.patch.dict(sys.modules, robot.modules()):
        for name in SHARED_MODULES:
            sys.modules.pop(name, None)
            if block_shared:
                sys.modules[name] = None
        try:
            runpy.run_path(str(source), run_name="__main__")
        except ScriptFinished:
            return robot.phases
    raise AssertionError("the app stopped before the end of the script")


def run_ticks(*script: Inputs) -> list[Phase]:
    return run_app(*script)[1:]


def led_bars(ticks: list[Phase]) -> list[Bar]:
    lit = dict.fromkeys(range(1, 6), BLUE)
    bars = []
    for tick in ticks:
        for name, *args in tick:
            if name == "led.on":
                color, target = tuple(args[:3]), args[3:]
                lit.update(dict.fromkeys(target or lit, color))
        bars.append(tuple(lit.values()))
    return bars


def each_for(ticks_per_bar: int, bars: list[Bar]) -> list[Bar]:
    return [bar for bar in bars for _ in range(ticks_per_bar)]


class SmartRoverTestCase(unittest.TestCase):
    def assert_events(self, phase: Phase, name: str, *expected: Event) -> None:
        self.assertCountEqual([event[1:] for event in phase if event[0] == name], expected)

    def assert_drive(self, cases: dict[str, tuple[Inputs, tuple[int, int]]]) -> None:
        for label, (inputs, expected) in cases.items():
            with self.subTest(label):
                [tick] = run_ticks(inputs)
                self.assert_events(tick, "drive_power", expected)

    def assert_silent(self, ticks: list[Phase]) -> None:
        for tick in ticks:
            self.assert_events(tick, "audio.play")

    def assert_toggles(self, button: str, label: Event) -> None:
        on, held, released, off, held_off = run_ticks(
            hold(button), hold(button), hold(), hold(button), hold(button)
        )
        self.assert_events(on, "display.show_label", label)
        self.assert_events(held, "display.show_label")
        self.assert_events(released, "display.show_label")
        self.assert_events(off, "display.show_label", READY)
        self.assert_events(off, "led.on", BLUE)
        self.assert_events(held_off, "display.show_label")
        self.assert_events(held_off, "led.on")

    def assert_animation(self, button: str, ticks_per_bar: int, bars: list[Bar]) -> None:
        cycle = each_for(ticks_per_bar, bars)
        ticks = run_ticks(hold(button), *[hold()] * (2 * len(cycle) - 1))
        self.assertEqual(led_bars(ticks), cycle * 2)
        for index, tick in enumerate(ticks):
            writes = [event for event in tick if event[0] == "led.on"]
            self.assertEqual(bool(writes), index % ticks_per_bar == 0, f"tick {index}")


class StartupTest(SmartRoverTestCase):
    def test_startup_announces_the_robot_and_centers_the_servos(self):
        startup, _ = run_app(hold())
        self.assertEqual(
            startup,
            [
                ("audio.set_vol", 25),
                ("led.on", *BLUE),
                ("display.show_label", "SMART ROVER", 16, 12, 6, 0),
                ("display.show_label", *READY),
                ("audio.play", "start"),
                ("servo_set", 35, "S4"),
                ("sleep", 0.05),
                ("servo_set", 95, "S3"),
                ("display.show_label", "A:35 C:95", 16, 10, 95, 2),
            ],
        )

    def test_volume_is_set_before_the_start_sound(self):
        startup, _ = run_app(hold())
        audio = [event for event in startup if event[0].startswith("audio.")]
        self.assertEqual(audio, [("audio.set_vol", 25), ("audio.play", "start")])


class LoopTest(SmartRoverTestCase):
    def test_idle_ticks_only_stop_the_wheels(self):
        for tick in run_ticks(hold(), hold(), hold()):
            self.assertCountEqual(tick, [("drive_power", 0, 0), ("sleep", 0.03)])

    def test_busy_ticks_keep_the_same_cadence(self):
        ticks = run_ticks(
            hold("Up", "L1", "N1", "N2", "Start"),
            hold("Up", distance=5),
            hold("Down", Rx=100, Ry=-100),
            hold("N4"),
            hold(),
        )
        for tick in ticks:
            self.assert_events(tick, "sleep", (0.03,))


class DrivingTest(SmartRoverTestCase):
    def test_dpad(self):
        self.assert_drive(
            {
                "up": (hold("Up"), (-55, 55)),
                "down": (hold("Down"), (55, -55)),
                "left": (hold("Left"), (-19, -19)),
                "right": (hold("Right"), (19, 19)),
                "up left": (hold("Up", "Left"), (-74, 35)),
                "up right": (hold("Up", "Right"), (-35, 74)),
                "down left": (hold("Down", "Left"), (35, -74)),
                "down right": (hold("Down", "Right"), (74, -35)),
                "up wins over down": (hold("Up", "Down"), (-55, 55)),
                "left wins over right": (hold("Left", "Right"), (-19, -19)),
            }
        )

    def test_dpad_overrides_the_left_stick(self):
        self.assert_drive(
            {
                "up": (hold("Up", Lx=100, Ly=-100), (-55, 55)),
                "left": (hold("Left", Lx=100, Ly=100), (-19, -19)),
            }
        )

    def test_left_stick(self):
        self.assert_drive(
            {
                "forward": (hold(Ly=100), (-55, 55)),
                "backward": (hold(Ly=-100), (55, -55)),
                "right": (hold(Lx=100), (24, 24)),
                "left": (hold(Lx=-100), (-24, -24)),
                "half forward": (hold(Ly=50), (-27, 27)),
                "half forward right": (hold(Lx=50, Ly=50), (-15, 39)),
            }
        )

    def test_left_stick_deadzone_applies_to_each_axis(self):
        self.assert_drive(
            {
                "Ly 15": (hold(Ly=15), (0, 0)),
                "Ly -15": (hold(Ly=-15), (0, 0)),
                "Lx 15": (hold(Lx=15), (0, 0)),
                "Lx -15": (hold(Lx=-15), (0, 0)),
                "Ly 16": (hold(Ly=16), (-8, 8)),
                "Ly -16": (hold(Ly=-16), (8, -8)),
                "Lx 16": (hold(Lx=16), (3, 3)),
                "Lx -16": (hold(Lx=-16), (-3, -3)),
                "Lx 15 while Ly drives": (hold(Lx=15, Ly=50), (-27, 27)),
                "Ly 15 while Lx turns": (hold(Lx=100, Ly=15), (24, 24)),
            }
        )

    def test_turbo_drives_at_full_scale_and_clamps(self):
        self.assert_drive({
            "up": (hold("L1", "Up"), (-100, 100)),
            "left": (hold("L1", "Left"), (-36, -36)),
            "up left": (hold("L1", "Up", "Left"), (-100, 64)),
            "up right": (hold("L1", "Up", "Right"), (-64, 100)),
            "down left": (hold("L1", "Down", "Left"), (64, -100)),
            "down right": (hold("L1", "Down", "Right"), (100, -64)),
            "half stick": (hold("L1", Ly=50), (-50, 50)),
        })

    def test_led_turns_green_once_when_turbo_starts_and_blue_once_when_it_ends(self):
        turbo, held, released, idle = run_ticks(hold("L1"), hold("L1"), hold(), hold())
        self.assert_events(turbo, "led.on", GREEN)
        self.assert_events(held, "led.on")
        self.assert_events(released, "led.on", BLUE)
        self.assert_events(idle, "led.on")


class WallBrakingTest(SmartRoverTestCase):
    def assert_braking_starts(self, tick: Phase) -> None:
        self.assert_events(tick, "audio.play", ("warning",))
        self.assert_events(tick, "display.show_label", WALL)
        self.assert_events(tick, "led.on", RED)

    def assert_not_braking(self, tick: Phase) -> None:
        self.assert_events(tick, "audio.play")
        self.assert_events(tick, "display.show_label")
        self.assert_events(tick, "led.on")

    def test_wall_stops_forward_motion_and_keeps_the_turn(self):
        cases = {
            "dpad": (hold("Up", distance=14), (0, 0)),
            "stick": (hold(Ly=100, distance=14), (0, 0)),
            "dpad with turn": (hold("Up", "Left", distance=14), (-19, -19)),
            "stick with turn": (hold(Lx=100, Ly=100, distance=14), (24, 24)),
            "turbo": (hold("Up", "L1", distance=14), (0, 0)),
            "turbo with turn": (hold("Up", "Left", "L1", distance=14), (-36, -36)),
        }
        for label, (inputs, drive) in cases.items():
            with self.subTest(label):
                [tick] = run_ticks(inputs)
                self.assert_events(tick, "drive_power", drive)
                self.assert_braking_starts(tick)

    def test_wall_brakes_only_below_15_cm(self):
        [at_limit] = run_ticks(hold("Up", distance=15))
        self.assert_events(at_limit, "drive_power", (-55, 55))
        self.assert_not_braking(at_limit)

        [below_limit] = run_ticks(hold("Up", distance=14.9))
        self.assert_events(below_limit, "drive_power", (0, 0))
        self.assert_braking_starts(below_limit)

    def test_wall_does_not_brake_without_forward_motion(self):
        cases = {
            "stopped": (hold(distance=5), (0, 0)),
            "dpad reverse": (hold("Down", distance=5), (55, -55)),
            "stick reverse": (hold(Ly=-100, distance=5), (55, -55)),
            "turn in place": (hold("Right", distance=5), (19, 19)),
        }
        for label, (inputs, drive) in cases.items():
            with self.subTest(label):
                [tick] = run_ticks(inputs)
                self.assert_events(tick, "drive_power", drive)
                self.assert_not_braking(tick)

    def test_staying_blocked_does_not_repeat_the_warning(self):
        _, *still_blocked = run_ticks(*[hold("Up", distance=14)] * 3)
        for tick in still_blocked:
            self.assert_events(tick, "audio.play")
            self.assert_events(tick, "display.show_label")
            self.assert_events(tick, "led.on")
            self.assert_events(tick, "drive_power", (0, 0))

    def test_leaving_the_wall_restores_the_ready_state_once(self):
        cases = {
            "path cleared": (hold("Up", distance=15), BLUE),
            "path cleared with turbo": (hold("Up", "L1", distance=15), GREEN),
            "forward released": (hold(distance=14), BLUE),
            "reversing": (hold("Down", distance=14), BLUE),
        }
        for label, (inputs, led) in cases.items():
            with self.subTest(label):
                _, cleared, later = run_ticks(hold("Up", distance=14), inputs, inputs)
                self.assert_events(cleared, "display.show_label", READY)
                self.assert_events(cleared, "led.on", led)
                self.assert_events(later, "display.show_label")
                self.assert_events(later, "led.on")
                self.assert_silent([cleared, later])

    def test_returning_to_the_wall_warns_again(self):
        _, _, blocked_again = run_ticks(
            hold("Up", distance=14), hold("Up"), hold("Up", distance=14)
        )
        self.assert_braking_starts(blocked_again)


class ArmAndClawTest(SmartRoverTestCase):
    def test_only_the_moving_servo_gets_a_command(self):
        up, down, close, opened, still = run_ticks(
            hold(Ry=31), hold(Ry=-31), hold(Rx=31), hold(Rx=-31), hold()
        )
        self.assert_events(up, "servo_set", (30, "S4"))
        self.assert_events(down, "servo_set", (35, "S4"))
        self.assert_events(close, "servo_set", (100, "S3"))
        self.assert_events(opened, "servo_set", (95, "S3"))
        self.assert_events(still, "servo_set")

    def test_right_stick_deadzone_leaves_the_servos_alone(self):
        for tick in run_ticks(hold(Rx=30, Ry=-30), hold(Rx=-30, Ry=30)):
            self.assert_events(tick, "servo_set")

    def test_mode_buttons_do_not_move_the_servos(self):
        for button in ("N1", "N2", "N3", "N4"):
            with self.subTest(button):
                for tick in run_ticks(hold(button), hold(button), hold(button)):
                    self.assert_events(tick, "servo_set")

    def test_right_stick_works_in_every_manual_mode(self):
        for button in ("N1", "N2", "N3", "N4"):
            with self.subTest(button):
                _, moved = run_ticks(hold(button), hold(Rx=100, Ry=100))
                self.assert_events(moved, "servo_set", (30, "S4"), (100, "S3"))

    def test_default_arm_and_claw_limits_and_no_writes_at_rest(self):
        ticks = run_ticks(*[hold(Ry=100, Rx=100)] * 12, *[hold(Ry=-100, Rx=-100)] * 14)

        def angles(port):
            return [e[1] for tick in ticks for e in tick if e[0] == "servo_set" and e[2] == port]

        self.assertEqual(angles("S4"), [*range(30, 9, -5), *range(15, 66, 5)])
        self.assertEqual(angles("S3"), [*range(100, 146, 5), *range(140, 94, -5)])
        for tick in (ticks[11], ticks[-1]):
            self.assert_events(tick, "servo_set")

    def test_angle_display_is_throttled_and_keeps_the_last_position(self):
        ticks = run_ticks(hold(Ry=100), hold(Rx=100), *[hold()] * 14)
        for i, tick in enumerate(ticks):
            labels = [("A:30 C:100", 16, 10, 95, 2)] if i == 7 else []
            self.assert_events(tick, "display.show_label", *labels)

    def test_start_combinations_override_stick_without_starting_modes_or_laser(self):
        ticks = run_ticks(
            hold("Start"), hold("Start", "N1", "N2", Ry=-100, Rx=-100),
            hold("Start", "N3", "N4", Ry=100, Rx=100), hold("N4"), hold()
        )
        self.assert_events(ticks[1], "servo_set", (30, "S4"), (100, "S3"))
        self.assert_events(ticks[2], "servo_set", (35, "S4"), (95, "S3"))
        for tick in ticks:
            self.assert_events(tick, "display.show_label")
            self.assert_events(tick, "drive_power", (0, 0))
        self.assert_silent(ticks)

    def test_start_and_a_number_held_move_every_tick(self):
        first, second, released = run_ticks(hold("Start", "N3"), hold("Start", "N3"), hold())
        self.assert_events(first, "servo_set", (40, "S4"))
        self.assert_events(second, "servo_set", (45, "S4"))
        self.assert_events(released, "servo_set")
        self.assert_silent([first, second, released])


class BonusSoundTest(SmartRoverTestCase):
    def test_laser_plays_once_on_release_of_start_alone_in_each_manual_mode(self):
        for button in ("N1", "N2", "N3", "N4", "Start"):
            with self.subTest(button):
                _, pressed, held, released, idle = run_ticks(
                    hold(button), hold("Start"), hold("Start"), hold(), hold()
                )
                self.assert_silent([pressed, held, idle])
                self.assert_events(released, "audio.play", ("laser",))


class LineModeTest(SmartRoverTestCase):
    def test_r1_toggles_once_and_driving_resumes_with_the_same_angles(self):
        moved, entered, held, followed, left = run_ticks(
            hold(Ry=100), hold("R1", "N4", "Up", Rx=100), hold("R1", "L1"),
            hold("N1", Ry=-100), hold("R1", "Up")
        )
        self.assert_events(moved, "servo_set", (30, "S4"))
        self.assert_events(entered, "display.show_label", LINE, ("L:1 O:0", 16, 10, 95, 2))
        for tick in (entered, held, followed):
            self.assert_events(tick, "drive_power", (-32, 32))
            self.assert_events(tick, "sleep", (0.015,))
            self.assert_events(tick, "servo_set")
        for tick in (entered, left):
            self.assert_events(tick, "stop", ("all",))
            self.assert_events(tick, "audio.play", ("beeps",))
        self.assert_silent([held, followed])
        self.assert_events(left, "display.show_label", READY, ("A:30 C:95", 16, 10, 95, 2))
        self.assert_events(left, "drive_power", (-55, 55))

    def test_corners_slow_down_and_search_remembers_the_last_side(self):
        ticks = run_ticks(hold("R1", line=-50), hold(line=None), hold(line=50), hold(line=None))
        for tick, drive in zip(ticks, [(1, 53), (28, 28), (-53, -1), (-28, -28)], strict=True):
            self.assert_events(tick, "drive_power", drive)
        self.assertEqual(led_bars(ticks), [((0, 255, 80),) * 5, ((255, 160, 0),) * 5] * 2)

    def test_wall_stops_line_following_on_entry_and_during_search(self):
        entered, blocked, clear, again, exit_tick = run_ticks(
            hold("R1", distance=5), hold(distance=5), hold(distance=15), hold(distance=4, line=None),
            hold("R1", "Down", distance=4)
        )
        for tick in (entered, blocked, again):
            self.assert_events(tick, "drive_power")
            self.assertIn(("stop", "all"), tick)
        self.assertIn(("display.show_label", *WALL), entered)
        self.assert_events(blocked, "audio.play")
        self.assertIn(("display.show_label", *LINE), clear)
        self.assert_events(clear, "drive_power", (-32, 32))
        self.assert_events(again, "audio.play", ("warning",))
        self.assert_events(exit_tick, "drive_power", (55, -55))

    def test_missing_sensor_stops_wheels_before_reporting_the_error(self):
        robot = FakeRobot((hold("R1"), hold()))
        modules = robot.modules()
        modules["mbuild"].quad_rgb_sensor.is_line = mock.Mock(side_effect=[True, None])
        with mock.patch.dict(sys.modules, modules):
            for name in SHARED_MODULES:
                sys.modules.pop(name, None)
            with self.assertRaises(ValueError):
                runpy.run_path(str(SMART_ROVER), run_name="__main__")
        self.assert_events(robot.phases[-2], "drive_power", (-32, 32))
        self.assert_events(robot.phases[-1], "stop", ("all",))
        self.assert_events(robot.phases[-1], "drive_power")

    def test_entering_line_mode_cancels_spin(self):
        spin, entered, following, left = run_ticks(hold("N4"), hold("R1"), hold(), hold("R1"))
        self.assert_events(spin, "drive_power", (75, 75))
        self.assert_events(entered, "drive_power", (-32, 32))
        self.assert_events(following, "drive_power", (-32, 32))
        self.assert_events(left, "drive_power", (0, 0))


class PoliceModeTest(SmartRoverTestCase):
    def test_n1_toggles_the_mode_once_per_press(self):
        self.assert_toggles("N1", POLICE)

    def test_light_bar_changes_every_4_ticks(self):
        self.assert_animation("N1", 4, POLICE_BARS)

    def test_mode_is_silent(self):
        self.assert_silent(
            run_ticks(
                hold("N1"),
                hold("Up", "L1"),
                *[hold("Down")] * 30,
                hold("Left", Rx=100, Ry=100),
                hold("N1"),
            )
        )


class WorksiteModeTest(SmartRoverTestCase):
    def assert_beeps(self, ticks: list[Phase], *beeping: int) -> None:
        for index, tick in enumerate(ticks):
            with self.subTest(tick=index):
                expected = [("warning",)] if index in beeping else []
                self.assert_events(tick, "audio.play", *expected)

    def test_n2_toggles_the_mode_once_per_press(self):
        self.assert_toggles("N2", WORKSITE)

    def test_beacon_alternates_every_6_ticks(self):
        self.assert_animation("N2", 6, WORKSITE_BARS)

    def test_reversing_beeps_at_once_and_then_every_25_ticks(self):
        for label, reverse in {"dpad": hold("Down"), "stick": hold(Ly=-100)}.items():
            with self.subTest(label):
                _, *reversing = run_ticks(hold("N2"), *[reverse] * 51)
                self.assert_beeps(reversing, 0, 25, 50)

    def test_reversing_again_beeps_at_once(self):
        for label, pause in {"stopped": hold(), "forward": hold("Up")}.items():
            with self.subTest(label):
                _, *ticks = run_ticks(
                    hold("N2"), hold("Down"), hold("Down"), pause, hold("Down"), hold("Down")
                )
                self.assert_beeps(ticks, 0, 3)

    def test_mode_is_silent_without_reversing(self):
        self.assert_silent(
            run_ticks(
                hold("N2"), *[hold()] * 30, *[hold("Up")] * 30, *[hold("Left")] * 30, hold("N2")
            )
        )

    def test_reversing_is_silent_after_the_mode_ends(self):
        _, *ticks = run_ticks(hold("N2"), hold("Down"), hold("Down", "N2"), *[hold("Down")] * 30)
        self.assert_beeps(ticks, 0)


class K2000ModeTest(SmartRoverTestCase):
    def test_n3_toggles_the_mode_once_per_press(self):
        self.assert_toggles("N3", K2000)

    def test_scanner_moves_every_3_ticks(self):
        self.assert_animation("N3", 3, K2000_BARS)

    def test_mode_is_silent(self):
        self.assert_silent(
            run_ticks(hold("N3"), hold("Up", "L1"), *[hold("Down")] * 30, hold("N3"))
        )


class SpinModeTest(SmartRoverTestCase):
    def assert_spinning(self, ticks: list[Phase]) -> None:
        for tick in ticks:
            self.assert_events(tick, "drive_power", (75, 75))

    def assert_back_to_normal(self, tick: Phase, drive: tuple[int, int]) -> None:
        self.assert_events(tick, "drive_power", drive)
        self.assert_events(tick, "display.show_label", READY)
        self.assert_events(tick, "led.on", BLUE)
        self.assert_silent([tick])

    def test_spin_lasts_40_ticks_and_then_stops(self):
        for label, later in {"N4 released": hold(), "N4 held": hold("N4")}.items():
            with self.subTest(label):
                ticks = run_ticks(hold("N4"), *[later] * 42)
                spinning, stopped, idle = ticks[:40], ticks[40], ticks[41:]
                self.assert_spinning(spinning)
                self.assert_events(spinning[0], "display.show_label", SPIN)
                self.assert_events(spinning[0], "audio.play", ("wow",))
                self.assert_silent(spinning[1:])
                for tick in spinning[1:]:
                    self.assert_events(tick, "display.show_label")
                self.assert_back_to_normal(stopped, (0, 0))
                for tick in idle:
                    self.assertCountEqual(tick, [("drive_power", 0, 0), ("sleep", 0.03)])

    def test_rainbow_rotates_every_2_ticks(self):
        self.assert_animation("N4", 2, RAINBOW_BARS)

    def test_driving_cancels_the_spin_on_the_same_tick(self):
        cases = {
            "dpad forward": (hold("Up"), (-55, 55)),
            "dpad reverse": (hold("Down"), (55, -55)),
            "dpad turn": (hold("Left"), (-19, -19)),
            "stick forward": (hold(Ly=100), (-55, 55)),
            "stick turn": (hold(Lx=100), (24, 24)),
        }
        for label, (inputs, drive) in cases.items():
            with self.subTest(label):
                *spinning, cancelled, after = run_ticks(hold("N4"), hold(), inputs, hold())
                self.assert_spinning(spinning)
                self.assert_back_to_normal(cancelled, drive)
                self.assert_events(after, "drive_power", (0, 0))

    def test_stick_drift_does_not_cancel_the_spin(self):
        self.assert_spinning(run_ticks(hold("N4"), hold(Lx=15, Ly=-15)))

    def test_second_press_cancels_the_spin(self):
        *spinning, cancelled, after = run_ticks(hold("N4"), hold(), hold("N4"), hold())
        self.assert_spinning(spinning)
        self.assert_back_to_normal(cancelled, (0, 0))
        self.assert_events(after, "drive_power", (0, 0))

    def test_new_press_after_a_cancelled_spin_runs_a_full_spin(self):
        ticks = run_ticks(hold("N4"), *[hold()] * 10, hold("Up"), hold("N4"), *[hold()] * 40)
        restarted = ticks[12:]
        self.assert_events(restarted[0], "audio.play", ("wow",))
        self.assert_spinning(restarted[:40])
        self.assert_back_to_normal(restarted[40], (0, 0))

    def test_spin_does_not_start_while_driving(self):
        [tick] = run_ticks(hold("N4", "Up"))
        self.assertCountEqual(tick, [("drive_power", -55, 55), ("sleep", 0.03)])

    def test_nearby_wall_does_not_brake_the_spin(self):
        started, spinning = run_ticks(hold("N4", distance=5), hold(distance=5))
        self.assert_spinning([started, spinning])
        self.assert_events(started, "display.show_label", SPIN)
        self.assert_events(spinning, "display.show_label")

    def test_driving_into_a_wall_cancels_the_spin_and_brakes(self):
        _, blocked = run_ticks(hold("N4"), hold("Up", distance=5))
        self.assert_events(blocked, "drive_power", (0, 0))
        self.assert_events(blocked, "display.show_label", WALL)
        self.assert_events(blocked, "led.on", RED)


class ModeSwitchingTest(SmartRoverTestCase):
    def test_each_button_switches_directly_to_its_mode(self):
        ticks = run_ticks(hold("N1"), hold("N2"), hold("N3"), hold("N4"), hold("N1"))
        labels = [POLICE, WORKSITE, K2000, SPIN, POLICE]
        bars = [POLICE_BARS, WORKSITE_BARS, K2000_BARS, RAINBOW_BARS, POLICE_BARS]
        drives = [(0, 0), (0, 0), (0, 0), (75, 75), (0, 0)]
        self.assertEqual(led_bars(ticks), [first for first, *_ in bars])
        for tick, label, drive in zip(ticks, labels, drives, strict=True):
            self.assert_events(tick, "display.show_label", label)
            self.assert_events(tick, "drive_power", drive)

    def test_switching_restarts_the_animation(self):
        ticks = run_ticks(hold("N1"), *[hold()] * 6, hold("N3"), *[hold()] * 5)
        self.assertEqual(led_bars(ticks)[7:], each_for(3, K2000_BARS[:2]))

    def test_lowest_button_wins_when_several_are_pressed_together(self):
        cases = {
            ("N4", "N3", "N2", "N1"): POLICE,
            ("N4", "N3", "N2"): WORKSITE,
            ("N4", "N3"): K2000,
        }
        for buttons, label in cases.items():
            with self.subTest(buttons):
                [tick] = run_ticks(hold(*buttons))
                self.assert_events(tick, "display.show_label", label)

    def test_driving_and_turbo_work_in_the_light_modes(self):
        for button in ("N1", "N2", "N3"):
            with self.subTest(button):
                _, normal, turbo = run_ticks(hold(button), hold("Up"), hold("Up", "L1"))
                self.assert_events(normal, "drive_power", (-55, 55))
                self.assert_events(turbo, "drive_power", (-100, 100))
                self.assert_events(turbo, "led.on")

    def test_wall_overrides_the_light_modes_until_the_path_is_clear(self):
        cases = {
            "N1": (POLICE, POLICE_BARS),
            "N2": (WORKSITE, WORKSITE_BARS),
            "N3": (K2000, K2000_BARS),
        }
        for button, (label, bars) in cases.items():
            with self.subTest(button):
                ticks = run_ticks(
                    hold(button), *[hold("Up", distance=5)] * 9, *[hold("Up")] * 12
                )
                blocked, cleared = ticks[1:10], ticks[10:]
                self.assert_events(blocked[0], "display.show_label", WALL)
                self.assert_events(blocked[0], "audio.play", ("warning",))
                self.assert_silent([*blocked[1:], *cleared])
                for tick in blocked:
                    self.assert_events(tick, "drive_power", (0, 0))
                self.assert_events(cleared[0], "display.show_label", label)
                self.assert_events(cleared[0], "drive_power", (-55, 55))

                shown = led_bars(ticks)
                self.assertEqual(shown[1:10], [ALL_RED] * 9)
                self.assertLessEqual(set(shown[10:]), set(bars))
                self.assertGreater(len(set(shown[10:])), 1)


class BundledArchiveTest(SmartRoverTestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        archive = mblock.pack_source(
            SMART_ROVER,
            Path(directory.name) / "app.mblock",
            shared_dir=mblock.DEFAULT_SHARED_DIR,
        )
        cls.code = mblock.extract_mblock(archive).code
        cls.script = Path(directory.name) / "bundled.py"
        cls.script.write_text(cls.code, encoding="utf-8")

    def test_bundle_imports_only_cyberpi_modules(self):
        modules = set()
        for node in ast.walk(ast.parse(self.code)):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.add(node.module)
        self.assertEqual(modules, {"cyberpi", "gamepad", "mbot2", "mbuild", "time"})

    def test_modular_app_needs_the_shared_package(self):
        with self.assertRaises(ImportError):
            run_app(hold(), block_shared=True)

    def test_bundle_sends_the_same_hardware_events_as_the_modular_app(self):
        drive = [
            hold("Up"),
            hold("Down", "Left"),
            hold("Right", "L1"),
            hold(Lx=60, Ly=80),
            hold("L1", Ly=-100),
            hold(Lx=15, Ly=-15),
        ]
        wall = [hold("Up", distance=14), hold("Up", "Left", distance=5), hold("Down", distance=5)]
        servos = [hold(Rx=100, Ry=100)] * 40 + [hold(Rx=-100, Ry=-100)] * 50
        scenarios = {
            "driving": drive,
            "wall": [*wall, hold("Up"), *wall],
            "servos": servos,
            "buttons": [hold("Start", "N3", "N2"), hold("N2"), hold()],
            "line": [hold("R1", line=20), hold(line=None), hold(distance=10), hold("R1")],
            "start sound": [hold("Start"), hold("Start"), hold(), hold("Start")],
            "police": [hold("N1"), *[hold()] * 20, *drive, *wall, hold("N1"), hold()],
            "worksite": [hold("N2"), *[hold("Down")] * 60, *drive, *wall, hold("N2"), hold()],
            "k2000": [hold("N3"), *[hold()] * 30, *drive, *wall, hold("N3"), hold()],
            "spin": [hold("N4"), *[hold(Rx=100)] * 42, hold("N4"), *drive, *wall],
            "every mode": [
                hold(button, *keys, Ry=50)
                for button in ("N1", "N2", "N3", "N4")
                for keys in ((), ("Down",), ("Up", "L1"))
            ],
        }
        for label, script in scenarios.items():
            with self.subTest(label):
                self.assertEqual(
                    run_app(*script, source=self.script, block_shared=True), run_app(*script)
                )


if __name__ == "__main__":
    unittest.main()
