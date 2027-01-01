#!/usr/bin/env python3
"""Generate assets/tree.gif — a Christmas tree with twinkling lights, a pulsing
star on top, and light snow falling behind it. Regenerate:
    python3 tools/make_tree_gif.py

Seamless loop: every bulb's twinkle and the star's pulse use integer cycles per
loop, and each snowflake falls the drop an integer number of times.
The tree sits at x~40 so a clock or message overlay has the right side.
"""
import math
import os
import random

from PIL import Image, ImageDraw

W, H, N = 128, 64, 120
OUT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "tree.gif")
)

CX = 40                    # tree centre line
TOP, BASE = 9, 55          # star centre / bottom of the lowest tier
GREEN = (10, 110, 30)
GREEN_EDGE = (20, 160, 45)
TRUNK = (90, 45, 15)
STAR = (255, 200, 40)
BULBS = [(255, 30, 30), (40, 120, 255), (255, 170, 0), (40, 230, 70), (220, 60, 255), (255, 255, 255)]

# Three overlapping tiers, each a triangle (apex y, base y, half-width at base).
TIERS = [(12, 28, 11), (20, 42, 17), (30, 55, 23)]


def scale(c, s):
    return tuple(max(0, min(255, int(v * s))) for v in c)


def inside_tree(x, y):
    for ay, by, hw in TIERS:
        if ay <= y <= by and abs(x - CX) <= hw * (y - ay) / (by - ay):
            return True
    return False


# Bulbs along a few sagging garland lines across the tree, plus the odd one
# scattered in between.
random.seed(21)
bulbs = []
for row, (y0, span) in enumerate([(20, 7), (28, 11), (36, 14), (44, 18), (51, 21)]):
    n = 3 + row
    for k in range(n):
        u = (k + 0.5) / n
        x = CX - span + 2 * span * u
        y = y0 + 3 * math.sin(math.pi * u) - row % 2   # a gentle droop
        if inside_tree(round(x), round(y)):
            bulbs.append({"x": round(x), "y": round(y), "c": BULBS[(k + row * 2) % len(BULBS)],
                          "freq": random.choice([1, 2, 3]), "ph": random.uniform(0, 2 * math.pi)})

random.seed(5)
snow = [{"x": random.uniform(0, W), "y0": random.uniform(0, H + 4),
         "laps": random.choice([1, 1, 2]), "sp": random.uniform(0, 2 * math.pi),
         "dim": random.uniform(0.25, 0.55)} for _ in range(30)]


def star_points(cx, cy, r_out, r_in):
    pts = []
    for k in range(10):
        r = r_out if k % 2 == 0 else r_in
        a = -math.pi / 2 + k * math.pi / 5
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


frames = []
for f in range(N):
    t = 2 * math.pi * f / N
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)

    # Snow behind everything (dim so it never competes with the tree).
    for s in snow:
        y = (s["y0"] + (H + 4) * s["laps"] * f / N) % (H + 4) - 2
        x = (s["x"] + 2 * math.sin(t * 2 + s["sp"])) % W
        if not inside_tree(round(x), round(y)):
            d.point((round(x), round(y)), fill=scale((235, 245, 255), s["dim"]))

    # Ground: a thin line of snow.
    d.rectangle([0, H - 3, W - 1, H - 1], fill=(70, 75, 80))
    d.line([(0, H - 3), (W - 1, H - 3)], fill=(130, 135, 140))

    # Trunk, then tiers (back to front: top tier last so it overlaps).
    d.rectangle([CX - 3, BASE, CX + 3, H - 4], fill=TRUNK)
    for ay, by, hw in reversed(TIERS):
        d.polygon([(CX, ay), (CX - hw, by), (CX + hw, by)], fill=GREEN)
        d.line([(CX - hw, by), (CX + hw, by)], fill=GREEN_EDGE)

    # Bulbs: each breathes between dim and full at its own rate.
    for b in bulbs:
        lvl = 0.5 + 0.5 * (0.5 + 0.5 * math.sin(b["freq"] * t + b["ph"])) ** 2
        d.point((b["x"], b["y"]), fill=scale(b["c"], lvl))
        if lvl > 0.85:   # at its brightest a bulb blooms into its neighbours
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if inside_tree(b["x"] + dx, b["y"] + dy):
                    d.point((b["x"] + dx, b["y"] + dy), fill=scale(b["c"], 0.35))

    # Star: pulses, and throws four short sparkle rays at the peak.
    pulse = 0.65 + 0.35 * (0.5 + 0.5 * math.sin(2 * t))
    d.polygon(star_points(CX, TOP, 5, 2.2), fill=scale(STAR, pulse))
    if pulse > 0.9:
        for a in (0, math.pi / 2, math.pi, 3 * math.pi / 2):
            d.point((round(CX + 7 * math.cos(a)), round(TOP + 7 * math.sin(a))), fill=scale(STAR, 0.6))

    frames.append(img)

os.makedirs(os.path.dirname(OUT), exist_ok=True)
frames[0].save(OUT, save_all=True, append_images=frames[1:], duration=80, loop=0)
print(f"wrote {OUT} ({N} frames, {len(bulbs)} bulbs)")
