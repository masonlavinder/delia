#!/usr/bin/env python3
"""Generate assets/lights.gif — strands of old-fashioned colored Christmas
bulbs swagged across the panel, chasing and twinkling. Regenerate:
    python3 tools/make_lights_gif.py

Seamless loop: the chase advances a whole number of bulbs per loop and every
twinkle uses integer cycles, so f=N matches f=0.
Strands hang along the top and bottom, leaving the middle clear for an overlay.
"""
import math
import os
import random

from PIL import Image, ImageDraw

W, H, N = 128, 64, 96
OUT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "lights.gif")
)

WIRE = (20, 45, 20)
CAP = (90, 90, 70)
COLORS = [(255, 25, 25), (30, 200, 60), (40, 110, 255), (255, 160, 0), (230, 50, 230)]
CHASE = 4                   # wave periods (of 3 bulbs) the chase moves per loop


def scale(c, s):
    return tuple(max(0, min(255, int(v * s))) for v in c)


def swag(y_anchor, sag, swags, x):
    """Wire height at x: a run of drooping arcs between `swags + 1` anchors."""
    span = W / swags
    u = (x % span) / span
    return y_anchor + sag * math.sin(math.pi * u)


# Each strand: anchor height, droop, number of swags, bulbs per swag, whether
# bulbs hang down (top strand) or stand up (bottom strand).
STRANDS = [
    {"y": 2, "sag": 9, "swags": 3, "per": 5, "dir": 1},
    {"y": 61, "sag": -8, "swags": 4, "per": 4, "dir": -1},
]

random.seed(9)
bulbs = []
for s_i, s in enumerate(STRANDS):
    span = W / s["swags"]
    for sw in range(s["swags"]):
        for k in range(s["per"]):
            x = sw * span + span * (k + 0.5) / s["per"]
            bulbs.append({"strand": s_i, "x": x, "y": swag(s["y"], s["sag"], s["swags"], x),
                          "dir": s["dir"], "c": COLORS[len(bulbs) % len(COLORS)],
                          "idx": len([b for b in bulbs if b["strand"] == s_i]),
                          "tw": random.choice([3, 5, 7]), "ph": random.uniform(0, 2 * math.pi)})


def bulb(d, x, y, direction, col):
    """A C9-style bulb: a socket cap on the wire, then a fat teardrop."""
    cx = round(x)
    cy = round(y)
    d.point((cx, cy + direction), fill=CAP)
    body = [(cx, cy + 2 * direction), (cx - 1, cy + 3 * direction), (cx, cy + 3 * direction),
            (cx + 1, cy + 3 * direction), (cx, cy + 4 * direction), (cx - 1, cy + 4 * direction),
            (cx + 1, cy + 4 * direction), (cx, cy + 5 * direction)]
    for p in body:
        d.point(p, fill=col)


frames = []
for f in range(N):
    t = 2 * math.pi * f / N
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for s in STRANDS:
        pts = [(x, swag(s["y"], s["sag"], s["swags"], x)) for x in range(W)]
        d.line(pts, fill=WIRE)
    for b in bulbs:
        # Chase: a brightness wave three bulbs long travelling along the strand
        # (opposite directions on the two strands), plus a quick private twinkle.
        # It moves 3*CHASE bulbs per loop — whole wave periods, so it closes.
        pos = b["idx"] - (1 if b["strand"] == 0 else -1) * 3 * CHASE * f / N
        wave = 0.5 + 0.5 * math.cos(2 * math.pi * pos / 3)
        twinkle = 0.85 + 0.15 * math.sin(b["tw"] * t + b["ph"])
        lvl = (0.3 + 0.7 * wave) * twinkle
        bulb(d, b["x"], b["y"], b["dir"], scale(b["c"], lvl))
    frames.append(img)

os.makedirs(os.path.dirname(OUT), exist_ok=True)
frames[0].save(OUT, save_all=True, append_images=frames[1:], duration=80, loop=0)
print(f"wrote {OUT} ({N} frames, {len(bulbs)} bulbs)")
