import ast
import unittest
from pathlib import Path

from tools import mblock

try:
    from test_smart_rover import Event, Inputs, Phase, hold, run_app
except ImportError:
    from tests.test_smart_rover import Event, Inputs, Phase, hold, run_app

ARM_DIAGNOSTICS = Path(__file__).resolve().parent.parent / "cyberpi" / "apps" / "arm-diagnostics" / "main.py"

BLUE = (0, 100, 255)
GREEN = (0, 255, 120)
AMBER = (255, 120, 0)
PURPLE = (180, 0, 255)

IDLE_TICK = [("sleep", 0.03)]


def run_ticks(*script: Inputs) -> list[Phase]:
    return run_app(*script, source=ARM_DIAGNOSTICS)[1:]


def taps(button: str, count: int) -> list[Inputs]:
    return [hold(button), hold()] * count


def stick_label(rx: int, ry: int) -> Event:
    return (f"Rx:{rx} Ry:{ry}", 16, 8, 32, 1)


def angle_label(port: str, angle: int) -> Event:
    return (f"{port} ANG:{angle}", 16, 8, 60, 2)


def status_label(text: str) -> Event:
    return (text, 16, 8, 88, 3)


def events(phase: Phase, name: str) -> list[Event]:
    return [event[1:] for event in phase if event[0] == name]


def all_events(ticks: list[Phase], name: str) -> list[Event]:
    return [event for tick in ticks for event in events(tick, name)]


def events_by_tick(ticks: list[Phase], name: str) -> dict[int, list[Event]]:
    return {index: events(tick, name) for index, tick in enumerate(ticks) if events(tick, name)}


def labels(phase: Phase, line: int) -> list[Event]:
    return [label for label in events(phase, "display.show_label") if label[-1] == line]


class StartupTest(unittest.TestCase):
    def test_startup_centers_the_arm_and_describes_the_screen(self):
        startup, tick = run_app(hold(), source=ARM_DIAGNOSTICS)
        self.assertCountEqual(
            startup,
            [
                ("audio.set_vol", 25),
                ("led.on", *BLUE),
                ("display.show_label", "ARM TEST", 16, 12, 4, 0),
                ("display.show_label", *stick_label(0, 0)),
                ("display.show_label", *angle_label("S4", 35)),
                ("display.show_label", *status_label("START:TEST")),
                ("audio.play", "start"),
                ("servo_set", 35, "S4"),
            ],
        )
        self.assertEqual(tick, IDLE_TICK)

    def test_volume_is_set_before_the_start_sound(self):
        startup, _ = run_app(hold(), source=ARM_DIAGNOSTICS)
        audio = [event for event in startup if event[0].startswith("audio.")]
        self.assertEqual(audio, [("audio.set_vol", 25), ("audio.play", "start")])


class JoystickDisplayTest(unittest.TestCase):
    def test_values_are_shown_only_when_they_change(self):
        ticks = run_ticks(
            hold(),
            hold(Rx=7, Ry=-3),
            hold(Rx=7, Ry=-3),
            hold(Rx=8, Ry=-3),
            hold(Rx=8, Ry=4),
            hold(),
        )
        self.assertEqual(
            [labels(tick, 1) for tick in ticks],
            [
                [],
                [stick_label(7, -3)],
                [],
                [stick_label(8, -3)],
                [stick_label(8, 4)],
                [stick_label(0, 0)],
            ],
        )

    def test_horizontal_axis_never_moves_a_servo(self):
        ticks = run_ticks(hold(Rx=100), hold(Rx=-100))
        self.assertEqual(all_events(ticks, "servo_set"), [])


class SweepTest(unittest.TestCase):
    def test_sweep_moves_the_arm_three_times_then_stops(self):
        ticks = run_ticks(hold("Start"), *[hold()] * 90)
        self.assertEqual(
            events_by_tick(ticks, "servo_set"),
            {0: [(25, "S4")], 20: [(45, "S4")], 40: [(35, "S4")]},
        )
        self.assertEqual(
            events_by_tick(ticks, "display.show_label"),
            {
                0: [angle_label("S4", 25), status_label("TEST 25")],
                20: [angle_label("S4", 45), status_label("TEST 45")],
                40: [angle_label("S4", 35), status_label("TEST DONE")],
            },
        )
        self.assertEqual(events_by_tick(ticks, "audio.play"), {0: [("laser",)]})
        self.assertEqual(events_by_tick(ticks, "led.on"), {0: [PURPLE], 41: [BLUE]})
        self.assertEqual(all_events(ticks, "sleep"), [(0.03,)] * 91)

    def test_holding_start_runs_one_sweep(self):
        ticks = run_ticks(*[hold("Start")] * 90)
        self.assertEqual(all_events(ticks, "servo_set"), [(25, "S4"), (45, "S4"), (35, "S4")])
        self.assertEqual(all_events(ticks, "audio.play"), [("laser",)])

    def test_sweep_runs_again_on_a_new_press(self):
        sweep = [hold("Start"), *[hold()] * 41]
        ticks = run_ticks(*sweep, *sweep)
        self.assertEqual([angle for angle, _ in all_events(ticks, "servo_set")], [25, 45, 35] * 2)

    def test_sweep_runs_on_the_selected_port(self):
        for button, port in (("N1", "S1"), ("N2", "S2"), ("N3", "S3"), ("N4", "S4")):
            with self.subTest(port):
                _, *ticks = run_ticks(hold(button), hold("Start"), *[hold()] * 45)
                angles = [25, 45, 35] if port == "S4" else [95, 120, 95]
                self.assertEqual(all_events(ticks, "servo_set"), [(a, port) for a in angles])

    def test_buttons_cancel_the_sweep(self):
        cases = {
            "Up": (20, "S4"),
            "Down": (30, "S4"),
            "N1": (90, "S1"),
            "N2": (90, "S2"),
            "N3": (95, "S3"),
            "N4": (35, "S4"),
        }
        for button, move in cases.items():
            with self.subTest(button):
                ticks = run_ticks(hold("Start"), *[hold()] * 9, hold(button), *[hold()] * 60)
                self.assertEqual(
                    events_by_tick(ticks, "servo_set"), {0: [(25, "S4")], 10: [move]}
                )

    def test_stick_waits_for_the_end_of_the_sweep(self):
        ticks = run_ticks(hold("Start", Ry=100), *[hold(Ry=100)] * 41)
        self.assertEqual(
            events_by_tick(ticks, "servo_set"),
            {0: [(25, "S4")], 20: [(45, "S4")], 40: [(35, "S4")], 41: [(33, "S4")]},
        )


class PortTest(unittest.TestCase):
    def test_buttons_select_a_port_at_its_start_angle(self):
        cases = {"N1": ("S1", 90), "N2": ("S2", 90), "N3": ("S3", 95), "N4": ("S4", 35)}
        for button, (port, start) in cases.items():
            with self.subTest(button):
                _, _, selected, held = run_ticks(
                    hold("Down"), hold(), hold(button), hold(button)
                )
                self.assertEqual(events(selected, "servo_set"), [(start, port)])
                self.assertEqual(labels(selected, 2), [angle_label(port, start)])
                self.assertEqual(labels(selected, 3), [status_label(f"PORT {port}")])
                self.assertEqual(held, IDLE_TICK)

    def test_every_control_stays_inside_the_port_limits(self):
        limits = {
            "N1": ("S1", 80, 145),
            "N2": ("S2", 80, 145),
            "N3": ("S3", 95, 145),
            "N4": ("S4", 10, 65),
        }
        for button, (port, low, high) in limits.items():
            controls = {
                "Up": (taps("Up", 30), low),
                "Down": (taps("Down", 30), high),
                "stick up": ([hold(Ry=100)] * 60, low),
                "stick down": ([hold(Ry=-100)] * 60, high),
            }
            for control, (script, limit) in controls.items():
                with self.subTest(port=port, control=control):
                    moves = all_events(run_ticks(hold(button), *script), "servo_set")
                    self.assertEqual({target for _, target in moves}, {port})
                    self.assertEqual(moves[-1], (limit, port))
                    self.assertTrue(all(low <= angle <= high for angle, _ in moves))


class ButtonStepTest(unittest.TestCase):
    def test_each_press_moves_five_degrees_once(self):
        cases = {"Up": (30, 25, "UP -5", GREEN), "Down": (40, 45, "DOWN +5", AMBER)}
        for button, (first, second, text, color) in cases.items():
            with self.subTest(button):
                ticks = run_ticks(hold(button), hold(button), hold(button), hold(), hold(button))
                self.assertEqual(
                    events_by_tick(ticks, "servo_set"), {0: [(first, "S4")], 4: [(second, "S4")]}
                )
                self.assertEqual(
                    events(ticks[0], "display.show_label"),
                    [angle_label("S4", first), status_label(text)],
                )
                self.assertEqual(
                    events_by_tick(ticks, "led.on"), {0: [color], 3: [BLUE], 4: [color]}
                )


class StickTest(unittest.TestCase):
    def test_stick_moves_two_degrees_per_tick(self):
        cases = {16: ([33, 31, 29], "RY UP", GREEN), -16: ([37, 39, 41], "RY DOWN", AMBER)}
        for ry, (angles, text, color) in cases.items():
            with self.subTest(ry=ry):
                ticks = run_ticks(*[hold(Ry=ry)] * 3, hold())
                self.assertEqual(all_events(ticks, "servo_set"), [(a, "S4") for a in angles])
                self.assertEqual(
                    [label for tick in ticks for label in labels(tick, 2)],
                    [angle_label("S4", a) for a in angles],
                )
                self.assertEqual(labels(ticks[0], 3), [status_label(text)])
                self.assertEqual(events_by_tick(ticks, "led.on"), {0: [color], 3: [BLUE]})

    def test_deadzone_only_updates_the_joystick_line(self):
        for ry in (15, -15):
            with self.subTest(ry=ry):
                [tick] = run_ticks(hold(Ry=ry))
                self.assertEqual(tick, [("display.show_label", *stick_label(0, ry)), *IDLE_TICK])

    def test_button_press_wins_over_the_stick(self):
        ticks = run_ticks(hold("Down", Ry=100), hold("Down", Ry=100))
        self.assertEqual(
            events_by_tick(ticks, "servo_set"), {0: [(40, "S4")], 1: [(38, "S4")]}
        )


class MicroPythonTest(unittest.TestCase):
    def setUp(self):
        self.code = mblock.bundle_source(ARM_DIAGNOSTICS, shared_dir=mblock.DEFAULT_SHARED_DIR)
        self.tree = ast.parse(self.code)

    def test_script_imports_only_known_robot_modules(self):
        self.assertEqual(self.code.splitlines()[0], "import cyberpi")
        nodes = list(ast.walk(self.tree))
        self.assertFalse([node for node in nodes if isinstance(node, ast.ImportFrom)])
        modules = [a.name for node in nodes if isinstance(node, ast.Import) for a in node.names]
        self.assertCountEqual(modules, ["cyberpi", "gamepad", "mbot2", "time"])

    def test_script_avoids_unsupported_syntax(self):
        unsupported = (ast.JoinedStr, ast.AnnAssign, ast.NamedExpr, ast.Match)
        for node in ast.walk(self.tree):
            self.assertNotIsInstance(node, unsupported)
            if isinstance(node, ast.arg):
                self.assertIsNone(node.annotation)
            if isinstance(node, ast.FunctionDef):
                self.assertIsNone(node.returns)


if __name__ == "__main__":
    unittest.main()
