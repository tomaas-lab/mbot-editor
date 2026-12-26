# --- Smart World arm and claw servos (mBot2 shield) ---
# Each servo takes an angle in degrees. Mechanical stops depend on how your
# arm and claw are assembled: exceeding them can stall or damage the servo.
# These values are conservative starter defaults. Override them locally for
# your robot at ~/.local/share/mbot-editor/shared/servos.py (or
# $MBOT_EDITOR_HOME/shared/servos.py) without modifying tracked files.
ARM_PORT = "S4"
ARM_UP = 10          # Upper arm stop (smaller angle lifts the arm higher).
ARM_DOWN = 65        # Lower arm stop.
ARM_START = 35       # Startup rest position.

CLAW_PORT = "S3"
CLAW_OPEN = 95       # Open claw stop.
CLAW_CLOSED = 145    # Closed claw stop.
CLAW_START = 95      # Startup rest position.
