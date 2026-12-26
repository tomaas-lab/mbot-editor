# Reusable motion helpers for an mBot2 with the Smart World add-on:
# - manual driving with the left stick or D-pad;
# - ultrasonic wall braking;
# - in-place spin;
# - arm and claw control with the right stick or Start + button shortcuts;
# - line following with the Quad RGB sensor.
#
# This module never touches the screen, LEDs, or audio: each app owns its own
# display, lights, and sound effects.
#
# To use it in an app, import the names you need:
#     from shared.motion import read_drive, apply_drive
# The CyberPi runs a single Python file. "tools/mblock.py pack" bundles this
# module together with the app into one standalone script. Every top-level name
# shares one namespace, so an app must not redefine any name defined here.
#
# Robot modules used here:
# - gamepad : Makeblock Bluetooth Gamepad buttons and joysticks.
# - mbot2   : wheel encoder motors and shield servo ports (S1..S4).
# - mbuild  : daisy-chained external sensors (ultrasonic and Quad RGB).

import gamepad
import mbot2
import mbuild

from shared.servos import (
    ARM_PORT, ARM_UP, ARM_DOWN, ARM_START,
    CLAW_PORT, CLAW_OPEN, CLAW_CLOSED, CLAW_START,
)

# --- Driving settings ---
# Joysticks and motors operate in the -100 to 100 range.
DEADZONE = 15        # Ignore small resting drift below 15.
DPAD_FORWARD = 100   # Target drive speed for Up/Down D-pad buttons.
DPAD_TURN = 80       # Target turn speed for Left/Right D-pad buttons.
NORMAL_SCALE = 0.55  # Default power scale (55%) for smoother control.
TURBO_SCALE = 1.0    # Full power scale (100%) while L1 is held.
INVERT_FWD = True    # Invert forward/reverse to match chassis orientation.
INVERT_TURN = False  # Invert left/right steering if needed.
TURN_SCALE = 0.45    # Dampen turning to avoid overly sharp spins.
LOOP_DELAY_S = 0.03  # 30 ms loop tick (~33 polls per second).

# --- Ultrasonic wall braking (mBuild sensor) ---
ANTI_WALL = True
ULTRASONIC_PORT = 1  # Index 1 = first chained ultrasonic sensor on the mBot2.
STOP_CM = 15         # Minimum clearance in cm before blocking forward motion.

# The right stick uses a wider dead zone than the driving stick.
SERVO_DEADZONE = 30
SERVO_STEP_DEG = 5

# --- Quad RGB line following ---
LINE_SPEED = 32
LINE_KP = 0.55           # Higher gain corrects steering faster.
LINE_SEARCH = 28         # In-place turn power when searching for a lost line.
INVERT_LINE_STEER = True # Set to False if the robot steers away from the line.


def clamp(value, low, high):
    # Keep a value inside [low, high] to protect motors and servos.
    return max(low, min(high, value))


def read_drive():
    # Read manual driving commands from the gamepad.
    # The D-pad takes priority over the left joystick.
    forward = 0
    turn = 0

    if gamepad.is_key_pressed("Up"):
        forward = DPAD_FORWARD
    elif gamepad.is_key_pressed("Down"):
        forward = -DPAD_FORWARD

    if gamepad.is_key_pressed("Left"):
        turn = -DPAD_TURN
    elif gamepad.is_key_pressed("Right"):
        turn = DPAD_TURN

    # Fall back to the left stick (Lx, Ly) when no D-pad arrow is pressed.
    if forward == 0 and turn == 0:
        stick_y = gamepad.get_joystick("Ly")
        stick_x = gamepad.get_joystick("Lx")
        if abs(stick_y) > DEADZONE:
            forward = stick_y
        if abs(stick_x) > DEADZONE:
            turn = stick_x

    # L1 activates turbo. R1 is reserved for line-following mode.
    turbo = gamepad.is_key_pressed("L1")
    return forward, turn, turbo


def is_wall_blocking(forward):
    # mbuild.ultrasonic2.get(port) returns distance ahead in cm.
    # Only block forward motion (forward > 0) so the robot can always back up
    # or turn away from an obstacle.
    if not ANTI_WALL or forward <= 0:
        return False
    distance = mbuild.ultrasonic2.get(ULTRASONIC_PORT)
    return distance is None or distance < STOP_CM


def apply_drive(forward, turn, turbo):
    # Convert forward and turn inputs into differential wheel power
    # (left = forward + turn, right = forward - turn).
    fwd_cmd = -forward if INVERT_FWD else forward
    turn_cmd = (-turn if INVERT_TURN else turn) * TURN_SCALE
    scale = TURBO_SCALE if turbo else NORMAL_SCALE

    left = clamp(int((fwd_cmd + turn_cmd) * scale), -100, 100)
    right = clamp(int((fwd_cmd - turn_cmd) * scale), -100, 100)
    # Negating right compensates for the mirrored mounting of the two mBot2
    # encoder motors, which spin in opposite directions to drive straight.
    mbot2.drive_power(left, -right)


def apply_spin(power):
    # Spin in place: one wheel drives forward while the other reverses.
    # Because the motors are mirrored, equal signs rotate the robot in place.
    # power is in -100..100; a negative value reverses the spin direction.
    mbot2.drive_power(power, power)


def follow_line(last_offset):
    # Offset indicates which side the line lies on. In tight corners, slow down
    # as steering correction grows.
    seen = mbuild.quad_rgb_sensor.is_line("any", 1)
    if seen is None:
        raise ValueError("Quad RGB sensor unavailable")
    if seen:
        offset = mbuild.quad_rgb_sensor.get_offset_track(1)
        speed = LINE_SPEED - abs(offset) * 0.12
        forward = -speed if INVERT_FWD else speed
        turn = LINE_KP * offset
    else:
        # Search in place toward the last side where the line was seen.
        offset = last_offset
        forward = 0
        turn = -LINE_SEARCH if last_offset < 0 else LINE_SEARCH
    if INVERT_LINE_STEER:
        turn = -turn
    left = clamp(int(forward + turn), -100, 100)
    right = clamp(int(forward - turn), -100, 100)
    mbot2.drive_power(left, -right)
    return seen, offset


def step_angle(angle, decrease, increase, low, high):
    # Step a servo angle while staying within its stops.
    # If both directions are active at once, decrease takes priority.
    if decrease:
        angle -= SERVO_STEP_DEG
    elif increase:
        angle += SERVO_STEP_DEG
    return clamp(angle, low, high)


def read_servo_targets(arm_angle, claw_angle, buttons=()):
    # The app passes buttons only while Start is held.
    # Buttons override the right stick per axis:
    # - vertical axis (Ry): up raises the arm (S4), down lowers it.
    # - horizontal axis (Rx): left opens the claw (S3), right closes it.
    stick_y = gamepad.get_joystick("Ry")
    stick_x = gamepad.get_joystick("Rx")

    if "N1" in buttons or "N3" in buttons:
        raise_arm = "N1" in buttons
        lower_arm = "N3" in buttons
    else:
        raise_arm = stick_y > SERVO_DEADZONE
        lower_arm = stick_y < -SERVO_DEADZONE
    if "N4" in buttons or "N2" in buttons:
        open_claw = "N4" in buttons
        close_claw = "N2" in buttons
    else:
        open_claw = stick_x < -SERVO_DEADZONE
        close_claw = stick_x > SERVO_DEADZONE

    new_arm = step_angle(arm_angle, raise_arm, lower_arm, ARM_UP, ARM_DOWN)
    new_claw = step_angle(claw_angle, open_claw, close_claw, CLAW_OPEN, CLAW_CLOSED)
    return new_arm, new_claw


def set_servos(arm_angle=None, claw_angle=None):
    # Omitting an angle leaves that servo untouched. Zero is a valid arm angle,
    # so check explicitly against None.
    if arm_angle is not None:
        mbot2.servo_set(clamp(arm_angle, ARM_UP, ARM_DOWN), ARM_PORT)
    if claw_angle is not None:
        mbot2.servo_set(clamp(claw_angle, CLAW_OPEN, CLAW_CLOSED), CLAW_PORT)
