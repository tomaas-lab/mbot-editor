import cyberpi
import gamepad
import mbot2
import time

from shared.servos import (
    ARM_PORT, ARM_UP, ARM_DOWN, ARM_START,
    CLAW_PORT, CLAW_OPEN, CLAW_CLOSED, CLAW_START,
)

# ARM DIAGNOSTICS: isolate gamepad, cable, port, and servo issues on the Smart
# World arm and claw. The wheels never spin. Run checks in this order:
# 1. Push the right stick. If "Ry" stays at 0 on screen, the issue is the
#    gamepad stick or Bluetooth link rather than the servo.
# 2. Press Start. If the servo sweeps, the servo, cable, and port work.
# 3. With power off, check wiring: arm on S4 and claw on S3. Their angle ranges
#    do not overlap, so do not swap the two cables.
# 4. If nothing moves, check battery charge and the servo itself.

VOLUME = 25
LOOP_DELAY_S = 0.03   # One loop tick lasts ~30 ms.
DEADZONE = 15         # Ignore resting stick drift below 15.
BUTTON_STEP = 5       # Degrees per Up or Down press.
STICK_STEP = 2        # Degrees per tick with the right stick.

# Per-port limits: (min_angle, max_angle, start_angle).
# Exceeding these stops can stall a servo. Lower angles raise the arm on S4.
PORT_LIMITS = {
    "S1": (80, 145, 90),
    "S2": (80, 145, 90),
    CLAW_PORT: (CLAW_OPEN, CLAW_CLOSED, CLAW_START),
    ARM_PORT: (ARM_UP, ARM_DOWN, ARM_START),
}
PORT_BUTTONS = (("N1", "S1"), ("N2", "S2"), ("N3", "S3"), ("N4", "S4"))
BUTTONS = ("N1", "N2", "N3", "N4", "Start", "Up", "Down")

# Automatic sweep: short movement around the arm center, or open/close on other
# ports, returning to the start angle at the end.
ARM_SWEEP = {0: (25, "TEST 25"), 20: (45, "TEST 45"), 40: (ARM_START, "TEST DONE")}
CLAW_SWEEP = {0: (CLAW_OPEN, "TEST OPEN"), 20: (120, "TEST 120"), 40: (CLAW_START, "TEST DONE")}
SWEEP_LAST_TICK = 40

LED_IDLE = (0, 100, 255)    # Blue: idle.
LED_UP = (0, 255, 120)      # Green: move toward lower angle / up.
LED_DOWN = (255, 120, 0)    # Amber: move toward higher angle / down.
LED_SWEEP = (180, 0, 255)   # Purple: automatic sweep running.

# Screen coordinates (x, y) for the 4 text lines and cached line contents.
LINES = ((12, 4), (8, 32), (8, 60), (8, 88))
shown = ["", "", "", ""]


def show(line, text):
    # Redraw a screen line only when its text changes.
    if shown[line] != text:
        x, y = LINES[line]
        cyberpi.display.show_label(text, 16, x, y, index=line)
        shown[line] = text


def show_leds(color):
    r, g, b = color
    cyberpi.led.on(r, g, b)


def move_servo(port, angle):
    # Display the commanded angle. If it updates on screen while the servo stays
    # still, the command is being sent: check the port, cable, or servo.
    mbot2.servo_set(angle, port)
    show(2, "{} ANG:{}".format(port, angle))


def step_angle(port, angle, delta):
    low, high, _ = PORT_LIMITS[port]
    return max(low, min(high, angle + delta))


def main():
    port = ARM_PORT
    angle = PORT_LIMITS[port][2]
    sweep_tick = None    # None = no automatic sweep in progress.
    prev_held = []
    last_led = LED_IDLE

    cyberpi.audio.set_vol(VOLUME)
    show_leds(LED_IDLE)
    show(0, "ARM TEST")
    show(1, "Rx:0 Ry:0")
    show(2, "{} ANG:{}".format(port, angle))
    show(3, "START:TEST")
    cyberpi.audio.play("start")
    move_servo(port, angle)

    while True:
        # Raw right-stick readings confirm that the gamepad is responding.
        rx = gamepad.get_joystick("Rx")
        ry = gamepad.get_joystick("Ry")
        show(1, "Rx:{} Ry:{}".format(rx, ry))

        # "pressed" contains only buttons newly pressed on this tick.
        held = [button for button in BUTTONS if gamepad.is_key_pressed(button)]
        pressed = [button for button in held if button not in prev_held]
        prev_held = held
        chosen = [target for button, target in PORT_BUTTONS if button in pressed]

        if chosen:
            # N1..N4 select a servo port with its own angle limits.
            sweep_tick = None
            port = chosen[0]
            angle = PORT_LIMITS[port][2]
            move_servo(port, angle)
            show(3, "PORT {}".format(port))
        elif "Up" in pressed:
            # Up and Down test the servo independently of the right stick.
            sweep_tick = None
            angle = step_angle(port, angle, -BUTTON_STEP)
            move_servo(port, angle)
            show(3, "UP -5")
        elif "Down" in pressed:
            sweep_tick = None
            angle = step_angle(port, angle, BUTTON_STEP)
            move_servo(port, angle)
            show(3, "DOWN +5")
        elif "Start" in pressed:
            sweep_tick = 0
            cyberpi.audio.play("laser")

        sweeping = sweep_tick is not None
        if sweeping:
            # Sweep runs without blocking sleeps so any button can cancel it.
            steps = ARM_SWEEP if port == ARM_PORT else CLAW_SWEEP
            if sweep_tick in steps:
                angle, text = steps[sweep_tick]
                move_servo(port, angle)
                show(3, text)
            sweep_tick = sweep_tick + 1 if sweep_tick < SWEEP_LAST_TICK else None
        elif not pressed and abs(ry) > DEADZONE:
            # If Up/Down move the servo but this does not, inspect the right stick.
            new_angle = step_angle(port, angle, -STICK_STEP if ry > 0 else STICK_STEP)
            show(3, "RY UP" if ry > 0 else "RY DOWN")
            if new_angle != angle:
                angle = new_angle
                move_servo(port, angle)

        if sweeping:
            led = LED_SWEEP
        elif ry > DEADZONE or "Up" in held:
            led = LED_UP
        elif ry < -DEADZONE or "Down" in held:
            led = LED_DOWN
        else:
            led = LED_IDLE
        if led != last_led:
            show_leds(led)
            last_led = led

        time.sleep(LOOP_DELAY_S)


# Call main() directly so the app starts regardless of how mBlock loads it.
main()
