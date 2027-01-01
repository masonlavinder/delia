#!/usr/bin/env python3
"""Generate assets/snow.gif — snowflakes drifting down a black panel, swaying
and slowly turning, with a drift of settled snow along the bottom. Regenerate:
    python3 tools/make_snow_gif.py

Built like make_leaves_gif.py. Seamless loop: each flake falls the whole drop
(H + margin) an integer number of times per loop, and its sway and spin use
integer frequencies -> every flake is back where it started at f=N.
Three depths for parallax: far flakes are single dim pixels falling once per
loop, mid flakes are small plus-shaped crystals, near flakes are full six-armed
crystals that fall twice and turn.
"""
import math
import os
import random

from PIL import Image, ImageDraw

W, H, N = 128, 64, 240
MARGIN = 8                 # flakes start/end fully off-panel
DROP = H + MARGIN * 2
OUT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "snow.gif")
)

WHITE = (235, 245, 255)    # a hair of blue so it reads as snow, not paper
ICE = (150, 200, 255)

random.seed(12)
flakes = []
for i in range(46):
    depth = "near" if i % 6 == 0 else ("mid" if i % 3 == 0 else "far")
    flakes.append({
        "depth": depth,
        "x0": random.uniform(0, W),
        "y0": random.uniform(0, DROP),
        "laps": 2 if depth == "near" else 1,
        "size": random.uniform(4.0, 5.0) if depth == "near" else 1.5,
        "dim": {"near": 1.0, "mid": 0.7, "far": random.uniform(0.3, 0.5)}[depth],
        "sway": random.uniform(4, 8) if depth != "far" else random.uniform(1, 3),
        "sf": random.choice([1, 2, 3]),     # sway cycles per loop
        "sp": random.uniform(0, 2 * math.pi),
        "spin": random.choice([-1, 1]),     # turns per loop (one sixth is a full look)
    })

# Settled snow: a gently rolling drift along the bottom edge (static).
random.seed(4)
_bumps = [(random.uniform(0, W), random.uniform(6, 14), random.uniform(1, 2.5)) for _ in range(9)]


def drift_height(x):
    return 1.5 + sum(h * math.exp(-((x - c) / w) ** 2) for c, w, h in _bumps)


def scale(c, s):
    return tuple(int(v * s) for v in c)


def crystal(d, cx, cy, r, angle, col):
    """A six-armed snowflake: three crossing spokes, each with a small V of
    side branches two-thirds of the way out."""
    tip = scale(col, 0.75)
    for k in range(6):
        a = angle + k * math.pi / 3
        ex, ey = cx + r * math.cos(a), cy + r * math.sin(a)
        d.line([(cx, cy), (ex, ey)], fill=col)
        bx, by = cx + 0.6 * r * math.cos(a), cy + 0.6 * r * math.sin(a)
        for side in (-1, 1):
            b = a + side * 0.75
            d.line([(bx, by), (bx + 0.4 * r * math.cos(b), by + 0.4 * r * math.sin(b))], fill=tip)
    d.point((round(cx), round(cy)), fill=WHITE)


frames = []
for f in range(N):
    t = 2 * math.pi * f / N
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    # Far first so nearer flakes pass in front.
    for fl in sorted(flakes, key=lambda x: ("far", "mid", "near").index(x["depth"])):
        y = (fl["y0"] + DROP * fl["laps"] * f / N) % DROP - MARGIN
        x = (fl["x0"] + fl["sway"] * math.sin(fl["sf"] * t + fl["sp"])) % W
        col = scale(WHITE, fl["dim"])
        if fl["depth"] == "far":
            d.point((round(x), round(y)), fill=col)
        elif fl["depth"] == "mid":
            cx, cy = round(x), round(y)
            d.point((cx, cy), fill=col)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                d.point((cx + dx, cy + dy), fill=scale(ICE, 0.45))
        else:
            # A crystal looks identical every 60 degrees, so a slow 1/6 turn
            # per loop reads as continuous rotation and still closes the loop.
            crystal(d, x, y, fl["size"], fl["sp"] + fl["spin"] * t / 6, col)
    # The drift goes on top so flakes land "into" it.
    for x in range(W):
        top = H - drift_height(x)
        for y in range(max(0, int(top)), H):
            shade = 0.55 if y == int(top) else 0.35   # brighter crust, dimmer body
            d.point((x, y), fill=scale(WHITE, shade))
    frames.append(img)

os.makedirs(os.path.dirname(OUT), exist_ok=True)
frames[0].save(OUT, save_all=True, append_images=frames[1:], duration=80, loop=0)
print(f"wrote {OUT} ({N} frames, {len(flakes)} flakes)")
