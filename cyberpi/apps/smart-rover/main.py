# mBot2 example app (CyberPi + Bluetooth gamepad + Smart World add-on).
#
# This file holds everything specific to Smart Rover: screen labels, sound
# effects, LED animations, and operating modes. Motion helpers (driving,
# ultrasonic wall braking, line following, spinning, arm, and claw) come from
# shared/motion.py so other apps can reuse them.
#
# On CyberPi, the whole program runs from one Python file embedded in an
# .mblock project or uploaded over USB. "tools/mblock.py pack" bundles
# shared/motion.py, shared/servos.py, and this file into one standalone script.
#
# Robot libraries imported here:
# - cyberpi : CyberPi screen, RGB LEDs, and speaker.
# - gamepad : Makeblock Bluetooth Gamepad buttons and joysticks.
# - mbot2   : wheel stop commands when switching driving modes.
# - time    : short delay between main-loop ticks.

import cyberpi
import gamepad
import mbot2
import time

# Driving, sensor, and servo settings live in shared/motion.py and
# shared/servos.py (overridable in your user data directory).
from shared.motion import (
    ARM_START,
    CLAW_START,
    LOOP_DELAY_S,
    apply_drive,
    apply_spin,
    follow_line,
    is_wall_blocking,
    read_drive,
    read_servo_targets,
    set_servos,
)

# --- CyberPi audio and LED colors ---
VOLUME = 25                 # Speaker volume (0 to 100).
# Each color is an (R, G, B) tuple with values from 0 to 255.
LED_IDLE = (0, 100, 255)    # Blue: normal driving.
LED_TURBO = (0, 255, 120)   # Green: turbo active.
LED_BLOCKED = (255, 0, 0)   # Red: obstacle detected ahead.

# Colors used by mode animations.
LED_OFF = (0, 0, 0)         # LED off.
LED_RED = (255, 0, 0)
LED_RED_DIM = (40, 0, 0)    # Dim red: scanner trailing glow.
LED_BLUE = (0, 60, 255)
LED_WHITE = (255, 255, 255)
LED_AMBER = (255, 120, 0)   # Amber worksite beacon.
LED_YELLOW = (255, 220, 0)
LED_CYAN = (0, 220, 255)
LED_PURPLE = (180, 0, 255)

# --- Operating modes (gamepad buttons N1..N4 and R1) ---
# One `mode` variable acts as a state machine so two modes can never activate
# at the same time.
MODE_NORMAL = "normal"
MODE_POLICE = "police"
MODE_WORKSITE = "worksite"
MODE_K2000 = "k2000"
MODE_SPIN = "spin"
MODE_LINE = "line"
LINE_DELAY_S = 0.015
LED_TRACK = (0, 255, 80)
LED_SEARCH = (255, 160, 0)

# Mapping from button to mode. When several buttons are pressed on the same
# tick, the earliest entry wins (N1, then N2, then N3, then N4).
MODE_BUTTONS = (
    ("N1", MODE_POLICE),
    ("N2", MODE_WORKSITE),
    ("N3", MODE_K2000),
    ("N4", MODE_SPIN),
)

# Buttons that act once per press (rising edge) even if held down.
EDGE_BUTTONS = ("N1", "N2", "N3", "N4", "Start", "R1")

# Screen line 1 text: (text, font_size, x, y).
# "blocked" is not a mode: wall braking temporarily overrides the current mode
# text and restores it once the path clears.
STATUS_BLOCKED = "blocked"
STATUS_LABELS = {
    STATUS_BLOCKED: ("STOP WALL!", 24, 4, 42),
    MODE_NORMAL: ("READY!", 24, 20, 42),
    MODE_POLICE: ("POLICE!", 24, 14, 42),
    MODE_WORKSITE: ("WORKSITE", 24, 8, 42),
    MODE_K2000: ("K2000", 24, 24, 42),
    MODE_SPIN: ("SPIN!", 24, 20, 42),
    MODE_LINE: ("LINE!", 24, 20, 42),
}

# --- Mode timings measured in loop ticks ---
# One manual tick lasts ~30 ms (LOOP_DELAY_S). Counting ticks avoids extra
# time.sleep() calls that would delay gamepad reads and wall checks.
POLICE_STEP_TICKS = 4       # 4 x 30 ms = 120 ms per frame.
WORKSITE_STEP_TICKS = 6     # 6 x 30 ms = 180 ms per frame.
K2000_STEP_TICKS = 3        # 3 x 30 ms = 90 ms per frame.
SPIN_STEP_TICKS = 2         # 2 x 30 ms = 60 ms per frame.

# Reverse beep in worksite mode. Uses the built-in CyberPi "warning" sound
# (or set to None to mute).
WORKSITE_REVERSE_SOUND = "warning"
WORKSITE_BEEP_TICKS = 25    # 25 x 30 ms = ~0.75 s between beeps.

# Spin mode: rotate in place, then stop automatically.
SPIN_TICKS = 40             # 40 x 30 ms = ~1.2 s spin.
SPIN_POWER = 75             # Wheel power (0 to 100).
# Uses the built-in CyberPi "wow" sound (or set to None for a silent spin).
SPIN_SOUND = "wow"

# --- 5-LED bar animations ---
# CyberPi has 5 LEDs numbered 1 to 5. Each frame lists 5 colors in order.
LED_COUNT = 5

# Alternating red and blue bars with a white center strobe.
POLICE_FRAMES = (
    (LED_RED, LED_RED, LED_OFF, LED_BLUE, LED_BLUE),
    (LED_RED, LED_RED, LED_WHITE, LED_BLUE, LED_BLUE),
    (LED_BLUE, LED_BLUE, LED_OFF, LED_RED, LED_RED),
    (LED_BLUE, LED_BLUE, LED_WHITE, LED_RED, LED_RED),
)

# Odd (1, 3, 5) and even (2, 4) LEDs alternate in amber.
WORKSITE_FRAMES = (
    (LED_AMBER, LED_OFF, LED_AMBER, LED_OFF, LED_AMBER),
    (LED_OFF, LED_AMBER, LED_OFF, LED_AMBER, LED_OFF),
)

# Bright red scanner sweeping from LED 1 to LED 5 and back with dim tails.
K2000_FRAMES = (
    (LED_RED, LED_RED_DIM, LED_OFF, LED_OFF, LED_OFF),
    (LED_RED_DIM, LED_RED, LED_RED_DIM, LED_OFF, LED_OFF),
    (LED_OFF, LED_RED_DIM, LED_RED, LED_RED_DIM, LED_OFF),
    (LED_OFF, LED_OFF, LED_RED_DIM, LED_RED, LED_RED_DIM),
    (LED_OFF, LED_OFF, LED_OFF, LED_RED_DIM, LED_RED),
    (LED_OFF, LED_OFF, LED_RED_DIM, LED_RED, LED_RED_DIM),
    (LED_OFF, LED_RED_DIM, LED_RED, LED_RED_DIM, LED_OFF),
    (LED_RED_DIM, LED_RED, LED_RED_DIM, LED_OFF, LED_OFF),
)

# Rainbow: each frame rotates the 5 colors by one position toward LED 1.
SPIN_COLORS = (LED_RED, LED_YELLOW, LED_TURBO, LED_CYAN, LED_PURPLE)
SPIN_FRAMES = tuple(SPIN_COLORS[i:] + SPIN_COLORS[:i] for i in range(LED_COUNT))

# For each animated mode: (ticks_per_frame, frame_tuple).
# MODE_NORMAL displays a solid color instead.
MODE_ANIMATIONS = {
    MODE_POLICE: (POLICE_STEP_TICKS, POLICE_FRAMES),
    MODE_WORKSITE: (WORKSITE_STEP_TICKS, WORKSITE_FRAMES),
    MODE_K2000: (K2000_STEP_TICKS, K2000_FRAMES),
    MODE_SPIN: (SPIN_STEP_TICKS, SPIN_FRAMES),
}


def show_status(status):
    # Reusing index=1 replaces only the status line without clearing the title
    # (index=0) or servo angles (index=2).
    text, size, x, y = STATUS_LABELS[status]
    cyberpi.display.show_label(text, size, x, y, index=1)


def choose_leds(blocked, mode, mode_tick, turbo):
    # Compute the LED target without writing to hardware yet.
    # Priority: wall alert, active mode animation, turbo, idle blue.
    if blocked:
        return LED_BLOCKED
    if mode in MODE_ANIMATIONS:
        step_ticks, frames = MODE_ANIMATIONS[mode]
        return frames[(mode_tick // step_ticks) % len(frames)]
    if turbo:
        return LED_TURBO
    return LED_IDLE


def show_leds(leds):
    if len(leds) == LED_COUNT:
        # Frame: address each LED from 1 to 5 individually.
        for index in range(LED_COUNT):
            r, g, b = leds[index]
            cyberpi.led.on(r, g, b, id=index + 1)
    else:
        # Solid color: omitting id updates all 5 LEDs at once.
        cyberpi.led.on(*leds)


def read_held_buttons():
    # List EDGE_BUTTONS currently held down.
    return [button for button in EDGE_BUTTONS if gamepad.is_key_pressed(button)]


def update_mode(mode, mode_tick, pressed, driving):
    # Compute the mode for this tick. Any mode switch resets mode_tick to 0 so
    # the new animation starts on its first frame.
    for button, target in MODE_BUTTONS:
        if button in pressed:
            # Pressing the active mode's button returns to normal mode.
            mode = MODE_NORMAL if mode == target else target
            mode_tick = 0
            break

    # Spin ends as soon as the driver steers or when SPIN_TICKS elapses.
    if mode == MODE_SPIN and (driving or mode_tick >= SPIN_TICKS):
        return MODE_NORMAL, 0
    return mode, mode_tick


def update_reverse_beep(mode, forward, reverse_tick):
    # Count reverse ticks in worksite mode and reset to 0 as soon as reverse
    # stops so the next reverse beeps immediately.
    if mode != MODE_WORKSITE or forward >= 0:
        return 0
    if WORKSITE_REVERSE_SOUND and reverse_tick % WORKSITE_BEEP_TICKS == 0:
        cyberpi.audio.play(WORKSITE_REVERSE_SOUND)
    return reverse_tick + 1


def show_angles(arm_angle, claw_angle):
    # Bottom line (index=2) shows target angles for arm (A) and claw (C).
    # .format() keeps compatibility with CyberPi MicroPython.
    cyberpi.display.show_label("A:{} C:{}".format(arm_angle, claw_angle), 16, 10, 95, index=2)


def main():
    # 1. Startup: set volume before playing audio, initialize screen, LEDs,
    #    and move arm and claw to their startup positions.
    cyberpi.audio.set_vol(VOLUME)
    cyberpi.led.on(*LED_IDLE)
    cyberpi.display.show_label("SMART ROVER", 16, 12, 6, index=0)
    show_status(MODE_NORMAL)
    cyberpi.audio.play("start")

    arm_angle = ARM_START
    claw_angle = CLAW_START
    # Space out the two startup servo commands to avoid a current spike.
    set_servos(arm_angle=arm_angle)
    time.sleep(0.05)
    set_servos(claw_angle=claw_angle)
    show_angles(arm_angle, claw_angle)

    mode = MODE_NORMAL
    mode_tick = 0
    reverse_tick = 0
    prev_held = []
    last_status = MODE_NORMAL
    last_led = LED_IDLE

    last_offset = 0
    laser_pending = False
    angles_dirty = False
    tick = 0

    # 2. Main loop: runs continuously while the robot is powered on.
    while True:
        # Rising-edge detection so holding a button triggers only once.
        held = read_held_buttons()
        pressed = [button for button in held if button not in prev_held]
        prev_held = held
        tick += 1

        # R1 takes priority over numbered buttons. In line-following mode, only
        # R1 switches back to manual control.
        if "R1" in pressed:
            mbot2.EM_stop("all")
            mode = MODE_NORMAL if mode == MODE_LINE else MODE_LINE
            mode_tick = 0
            reverse_tick = 0
            last_offset = 0
            laser_pending = False
            cyberpi.audio.play("beeps")
            if mode == MODE_NORMAL:
                show_angles(arm_angle, claw_angle)
                angles_dirty = False

        if mode == MODE_LINE:
            # Check clearance before moving and on every tick, even while
            # searching for a lost line.
            blocked = is_wall_blocking(1)
            if blocked:
                mbot2.EM_stop("all")
                led_state = LED_BLOCKED
                if mode_tick == 0 or last_status != STATUS_BLOCKED:
                    cyberpi.display.show_label("LINE", 16, 10, 95, index=2)
            else:
                seen, last_offset = follow_line(last_offset)
                led_state = LED_TRACK if seen else LED_SEARCH
                if mode_tick % 10 == 0 or last_status != MODE_LINE:
                    text = "L:{} O:{}".format(1 if seen else 0, last_offset)
                    cyberpi.display.show_label(text, 16, 10, 95, index=2)
            delay = LINE_DELAY_S
        else:
            forward, turn, turbo = read_drive()
            # Holding Start before a number routes N1..N4 to arm/claw control.
            # Releasing Start alone plays the laser sound.
            buttons = ()
            if "Start" in held:
                buttons = held
                if "Start" in pressed:
                    laser_pending = True
                if any(button in held for button, _ in MODE_BUTTONS):
                    laser_pending = False
            elif laser_pending:
                cyberpi.audio.play("laser")
                laser_pending = False

            driving = forward != 0 or turn != 0
            mode_keys = () if buttons or "R1" in pressed else pressed
            mode, mode_tick = update_mode(mode, mode_tick, mode_keys, driving)

            # audio.play() is non-blocking so the loop continues while playing.
            if mode == MODE_SPIN and mode_tick == 0 and SPIN_SOUND:
                cyberpi.audio.play(SPIN_SOUND)

            # Wall braking cuts forward drive while still allowing turns/reverse.
            blocked = is_wall_blocking(forward)
            if blocked:
                forward = 0
            if mode == MODE_SPIN:
                apply_spin(SPIN_POWER)
            else:
                apply_drive(forward, turn, turbo)
            reverse_tick = update_reverse_beep(mode, forward, reverse_tick)
            led_state = choose_leds(blocked, mode, mode_tick, turbo)

            # Only command the servo whose target changed. Throttle slower
            # screen redraws to every 8 ticks.
            new_arm, new_claw = read_servo_targets(arm_angle, claw_angle, buttons)
            if new_arm != arm_angle:
                arm_angle = new_arm
                set_servos(arm_angle=arm_angle)
                angles_dirty = True
            if new_claw != claw_angle:
                claw_angle = new_claw
                set_servos(claw_angle=claw_angle)
                angles_dirty = True
            if angles_dirty and tick % 8 == 0:
                show_angles(arm_angle, claw_angle)
                angles_dirty = False
            delay = LOOP_DELAY_S

        # Wall braking overrides screen text and LEDs without changing `mode`.
        # Play the warning sound only when blocking starts.
        status = STATUS_BLOCKED if blocked else mode
        if status != last_status:
            if blocked:
                cyberpi.audio.play("warning")
            show_status(status)
            last_status = status
        if led_state != last_led:
            show_leds(led_state)
            last_led = led_state

        mode_tick += 1
        time.sleep(delay)


# Call main() directly without a __name__ == "__main__" guard so the script
# starts regardless of how mBlock loads it on the CyberPi.
# Stop the wheels before letting CyberPi surface any unexpected error.
try:
    main()
except Exception:
    mbot2.EM_stop("all")
    raise
