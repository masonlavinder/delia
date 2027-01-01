#!/usr/bin/env python3
"""A/B test for the bright lines that flash across lit areas.

Fills the panel with solid white and shows it under a few timing settings,
SECONDS_PER_STEP (default 25) each, nothing else running. Watch the panel and
count flashes per step. Stops panel-renderer for the duration and restarts it.

    sudo python3 tune-lines.py              # all steps
    sudo python3 tune-lines.py 1 2          # just those steps
    SECONDS_PER_STEP=60 sudo -E python3 tune-lines.py

What is being tested. With the plain adafruit-hat mapping (no GPIO4->18 PWM
jumper) the library times each row's on-period in software (lib/gpio.cc,
TimerBasedPinPulser + Timers::sleep_nanos). On a Pi 3, any on-period longer
than 52 us is timed with nanosleep(): the row is lit, the thread asks the
kernel to wake it, and if the wake-up is more than 47 us late the row has
already been lit too long ("darn, missed it" in the source). That is a bright
line for one frame. At the default pwm_lsb_nanoseconds=130 the two longest
bitplanes (66 us and 133 us) take that path — about 5,600 kernel sleeps a
second.

pwm_lsb_nanoseconds=50 makes the longest on-period 51.2 us, under the
threshold, so EVERY on-period is busy-waited and no row ever waits on the
kernel. The cost is a dimmer panel per unit brightness (compensated here by
raising brightness) and a refresh thread that never sleeps — which the
kernel's realtime throttle would pause for 10 ms every second, so the
throttle is lifted for those steps and restored afterwards.
"""
import os
import subprocess
import sys
import time

SECONDS = int(os.environ.get("SECONDS_PER_STEP", "25"))
MAPPING = os.environ.get("PANEL_HARDWARE_MAPPING", "adafruit-hat")
RT_THROTTLE = "/proc/sys/kernel/sched_rt_runtime_us"

# (label, option overrides, refresh thread never sleeps -> lift the RT throttle)
STEPS = [
    ("A: current settings (long on-periods wait on the kernel)", {}, False),
    ("B: no kernel sleeps (pwm_lsb_nanoseconds 50), brightness 80",
     {"pwm_lsb_nanoseconds": 50, "brightness": 80}, True),
    ("C: same as B at 9-bit colour",
     {"pwm_lsb_nanoseconds": 50, "pwm_bits": 9, "brightness": 80}, True),
    # Tells a timing fault from a signal fault. One lit row, everything else
    # black. If the row is held lit too long (timing / OE) that ONE line pulses
    # brighter and nothing else ever lights. If a row-address or latch line
    # glitches, the row's data is shown at the wrong address: a line flashes
    # somewhere ELSE, 1/2/4/8/16 rows away depending on which address bit.
    # If nothing happens at all, the fault needs a heavily lit panel: power.
    ("D: ONE white row on a black panel, current settings", {"_pattern": "line"}, False),
    # D is a weak test: a glitch only shows if it lands on the one lit row's
    # address, 1 time in 32. This one lights EVERY row, so a timing or signal
    # glitch has the same chance to show as on full white — but only 8 of 128
    # columns, so the panel draws a sixteenth of the current. Dashes still
    # flashing in the bar = not power. A steady bar = the fault needs load.
    ("E: 8-px white bar, full height, on black", {"_pattern": "bar", "_seconds": 45}, False),
    # The load ladder. Every row lit full width each time, so a streak is
    # equally easy to see in all three; only the current changes — one, two,
    # then all three LED colours per pixel. Streaks that grow from red to
    # yellow to white follow current (power / ground). Streaks at the same
    # rate in all three do not.
    ("F: full RED    (1/3 current)", {"_color": (255, 0, 0), "_seconds": 20}, False),
    ("G: full YELLOW (2/3 current)", {"_color": (255, 255, 0), "_seconds": 20}, False),
    ("H: full WHITE  (full current)", {"_color": (255, 255, 255), "_seconds": 20}, False),
]
LINE_ROW = 20


def show(n):
    """Run one step. Its own process, so the library's timing tables (built
    once per process) really are rebuilt for each setting."""
    from rgbmatrix import RGBMatrix, RGBMatrixOptions

    overrides = dict(STEPS[n - 1][1])
    pattern = overrides.pop("_pattern", "fill")
    seconds = overrides.pop("_seconds", SECONDS)
    color = overrides.pop("_color", (255, 255, 255))
    o = RGBMatrixOptions()
    o.rows, o.cols, o.chain_length, o.parallel = 64, 128, 1, 1
    o.hardware_mapping = MAPPING
    o.gpio_slowdown = 2
    o.brightness = 40
    o.pwm_bits = 11
    o.led_rgb_sequence = "BGR"
    o.drop_privileges = False
    o.show_refresh_rate = True        # prints the measured Hz
    for k, v in overrides.items():
        setattr(o, k, v)
    m = RGBMatrix(options=o)
    if pattern == "line":
        m.Clear()
        for x in range(m.width):
            m.SetPixel(x, LINE_ROW, 255, 255, 255)
    elif pattern == "bar":
        m.Clear()
        for y in range(m.height):
            for x in range(60, 68):
                m.SetPixel(x, y, 255, 255, 255)
    else:
        m.Fill(*color)
    time.sleep(seconds)
    m.Clear()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--step":
        show(int(sys.argv[2]))
        return
    if os.geteuid() != 0:
        sys.exit("run with sudo")
    pick = [int(a) for a in sys.argv[1:]] or list(range(1, len(STEPS) + 1))
    with open(RT_THROTTLE) as fh:
        throttle = fh.read().strip()
    subprocess.run(["systemctl", "stop", "panel-renderer"], check=False)
    try:
        for n in pick:
            label, _, busy = STEPS[n - 1]
            print(f"\n\n[{n}/{len(STEPS)}] {label}  ({STEPS[n - 1][1].get('_seconds', SECONDS)}s)",
                  flush=True)
            if busy:
                with open(RT_THROTTLE, "w") as fh:
                    fh.write("-1")
            try:
                subprocess.run([sys.executable, os.path.abspath(__file__), "--step", str(n)],
                               check=False)
            finally:
                with open(RT_THROTTLE, "w") as fh:
                    fh.write(throttle)
            time.sleep(2)
    finally:
        # panel-api Requires= the renderer, so stopping the renderer stopped it
        # too, and starting the renderer does not bring it back.
        subprocess.run(["systemctl", "start", "panel-renderer", "panel-api"], check=False)
        print("\n\npanel-renderer and panel-api restarted.")


if __name__ == "__main__":
    main()
