"""Recipes: how the ask box makes a NEW background without running model code.

The model fills in a `Recipe` — a base (black, gradient or a still picture) and
up to MAX_EFFECTS effects from a fixed list — and this module draws it with
Pillow into a 128x64 GIF: one still frame, or a loop when `moving` is set. Language models are bad at pixel art, so
animals and objects are `cutout`s: an image model draws the subject on a plain
background, `cut_out` removes that, and we move the result around. The model's answer is only ever data:
nothing in it is evaluated, and every count and size is bounded, so the worst a
strange recipe can do is look bad.

Numbers out of range are clamped rather than refused (one silly size shouldn't
sink a good idea); wrong types, colours and effect names are refused, with a
reason the model can act on.

Every effect repeats a whole number of times in N frames, so loops are seamless.

To add an effect: a model with a `make` method, its entry in `Effect`, and a
line in GUIDE. tests/test_recipes.py checks that GUIDE's examples all validate.
"""
from __future__ import annotations

import io
import math
import random
import zlib
from typing import Annotated, Callable, Literal, Union

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageStat
from pydantic import BaseModel, BeforeValidator, Field, PrivateAttr, model_validator

W, H = 128, 64
FPS = 12
N = 96                      # frames per loop: 8 seconds
MAX_EFFECTS = 6
MAX_CUTOUTS = 2             # each is a call to the image model
TAU = 2 * math.pi

RGB = tuple[int, int, int]
# Draws one effect's frame `f` onto the image and returns the result.
Draw = Callable[[Image.Image, int], Image.Image]


def _clamp(low: int, high: int):
    def fix(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return value                                # wrong type: pydantic says so
        if not math.isfinite(value):
            raise ValueError("must be a finite number")
        return round(max(low, min(high, value)))
    return BeforeValidator(fix)


Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Colors = Annotated[list[Color], Field(min_length=1, max_length=6)]
Percent = Annotated[int, _clamp(0, 100)]
Speed = Literal["slow", "medium", "fast"]
_CYCLES = {"slow": 1, "medium": 2, "fast": 4}


def rgb(value: str) -> RGB:
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


def scale(color: RGB, amount: float) -> RGB:
    return tuple(max(0, min(255, round(c * amount))) for c in color)  # type: ignore[return-value]


def _glow(img: Image.Image, paint: Callable[[ImageDraw.ImageDraw], None]) -> Image.Image:
    """Paint light: brightens what's underneath, and never darkens it."""
    layer = Image.new("RGB", (W, H))
    paint(ImageDraw.Draw(layer))
    return ImageChops.lighter(img, layer)


# --- effects ----------------------------------------------------------------

_DIRECTIONS = {"down": (0, 1), "up": (0, -1), "left": (-1, 0), "right": (1, 0),
               "down_left": (-1, 1), "down_right": (1, 1)}


class Particles(BaseModel):
    """Many small things crossing the panel: rain, snow, embers, bubbles, stars."""
    effect: Literal["particles"]
    shape: Literal["dot", "streak", "flake", "bubble"] = "dot"
    colors: Colors
    count: Annotated[int, _clamp(1, 80)] = 30
    size: Annotated[int, _clamp(1, 6)] = 1
    direction: Literal["down", "up", "left", "right", "down_left", "down_right"] = "down"
    speed: Speed = "medium"
    sway: Annotated[int, _clamp(0, 12)] = 0

    def make(self, rnd: random.Random) -> Draw:
        if self.shape == "bubble":
            self.size = max(4, self.size)               # smaller than this is a square
        m = self.size * 3 + 2                           # start and end off the panel
        dw, dh = W + 2 * m, H + 2 * m
        ux, uy = _DIRECTIONS[self.direction]
        laps = {"slow": 1, "medium": 2, "fast": 5}[self.speed]
        lx, ly = (ux * laps, 0) if uy == 0 else (ux, uy * max(laps, 2 if ux else 1))
        vx, vy = lx * dw, ly * dh
        length = math.hypot(vx, vy)
        tx, ty = (self.size * 2 + 1) * vx / length, (self.size * 2 + 1) * vy / length
        bits = [(rnd.uniform(0, dw), rnd.uniform(0, dh), rgb(rnd.choice(self.colors)),
                 rnd.uniform(0.45, 1.0), rnd.choice((1, 2)), rnd.uniform(0, TAU))
                for _ in range(self.count)]

        def draw(img: Image.Image, f: int) -> Image.Image:
            d, p, s = ImageDraw.Draw(img), f / N, self.size
            for x0, y0, color, light, freq, phase in bits:
                wave = self.sway * math.sin(TAU * freq * p + phase)
                x = (x0 + vx * p + (wave if uy else 0)) % dw - m
                y = (y0 + vy * p + (0 if uy else wave)) % dh - m
                c, ix, iy = scale(color, light), round(x), round(y)
                if self.shape == "streak":
                    d.line([(x - tx, y - ty), (x, y)], fill=c)
                elif self.shape == "flake" and s > 1:
                    r = s // 2
                    d.line([(ix - r, iy), (ix + r, iy)], fill=scale(c, 0.6))
                    d.line([(ix, iy - r), (ix, iy + r)], fill=scale(c, 0.6))
                    d.point((ix, iy), fill=c)
                elif self.shape == "bubble" and s > 2:
                    d.ellipse([ix, iy, ix + s - 1, iy + s - 1], outline=c)
                elif s > 2:
                    d.ellipse([ix, iy, ix + s - 1, iy + s - 1], fill=c)
                else:
                    d.rectangle([ix, iy, ix + s - 1, iy + s - 1], fill=c)
            return img
        return draw


class Twinkle(BaseModel):
    """Points that fade in and out where they are: stars, fairy lights."""
    effect: Literal["twinkle"]
    colors: Colors
    count: Annotated[int, _clamp(1, 100)] = 40
    top: Percent = 0
    bottom: Percent = 100
    speed: Speed = "slow"

    def make(self, rnd: random.Random) -> Draw:
        low, high = sorted((self.top, self.bottom))
        y0, y1 = low * (H - 1) // 100, high * (H - 1) // 100
        base = _CYCLES[self.speed]
        points = [(rnd.randrange(W), rnd.randint(y0, y1), rgb(rnd.choice(self.colors)),
                   base * rnd.choice((1, 2)), rnd.uniform(0, TAU)) for _ in range(self.count)]

        def draw(img: Image.Image, f: int) -> Image.Image:
            def paint(d):
                for x, y, color, freq, phase in points:
                    light = (0.5 + 0.5 * math.sin(TAU * freq * f / N + phase)) ** 2
                    d.point((x, y), fill=scale(color, light))
            return _glow(img, paint)
        return draw


class Waves(BaseModel):
    """A rolling wave, as a line or filled to the bottom edge: sea, hills, dunes."""
    effect: Literal["waves"]
    color: Color
    y: Percent = 70
    height: Annotated[int, _clamp(0, 20)] = 4
    ripples: Annotated[int, _clamp(1, 6)] = 2
    filled: bool = True
    speed: Speed = "slow"

    def make(self, rnd: random.Random) -> Draw:
        color, phase, base = rgb(self.color), rnd.uniform(0, TAU), self.y * H / 100
        cycles = _CYCLES[self.speed]

        def draw(img: Image.Image, f: int) -> Image.Image:
            d = ImageDraw.Draw(img)
            line = [(x, base + self.height * math.sin(
                TAU * (self.ripples * x / W - cycles * f / N) + phase)) for x in range(W)]
            if self.filled:
                d.polygon([(0, H), *line, (W - 1, H)], fill=color)
            else:
                d.line(line, fill=color)
            return img
        return draw


class Lightning(BaseModel):
    """Bolts from the top, a few per loop. Capped low: this is a bedside panel."""
    effect: Literal["lightning"]
    color: Color = "#cfe4ff"
    strikes: Annotated[int, _clamp(1, 4)] = 2
    _flash: bool = PrivateAttr(True)        # light up the sky behind a bolt

    def make(self, rnd: random.Random) -> Draw:
        color, gap = rgb(self.color), N // self.strikes
        frames: dict[int, tuple[float, list, list]] = {}
        for i in range(self.strikes):
            start = i * gap + rnd.randrange(gap - 8)
            x, y = rnd.uniform(20, W - 20), 0.0
            bolt = [(x, y)]
            while y < H * 0.85:
                x, y = x + rnd.uniform(-9, 9), y + rnd.uniform(5, 10)
                bolt.append((x, y))
            fx, fy = bolt[len(bolt) // 2]
            fork = [(fx, fy), (fx + rnd.choice((-9, 9)), fy + 8),
                    (fx + rnd.choice((-14, 14)), fy + 15)]
            for offset, light in enumerate((1.0, 0.8, 0.5, 0.25, 0.1)):
                frames[start + offset] = (light, bolt, fork)

        def draw(img: Image.Image, f: int) -> Image.Image:
            if f not in frames:
                return img
            light, bolt, fork = frames[f]
            if self._flash:
                img = Image.blend(img, Image.new("RGB", (W, H), color), 0.18 * light)

            def paint(d):
                d.line(fork, fill=scale(color, light * 0.6))
                d.line(bolt, fill=scale(color, light), width=2 if light > 0.7 else 1)
            return _glow(img, paint)
        return draw


class Flames(BaseModel):
    """Fire along the bottom edge. Colours run from the base to the tips."""
    effect: Literal["flames"]
    colors: Colors = ["#fff0a0", "#ff9000", "#d02000"]
    height: Annotated[int, _clamp(6, 56)] = 26

    def make(self, rnd: random.Random) -> Draw:
        bands = [rgb(c) for c in self.colors]
        # Different widths, or they add up to a row of identical spikes.
        waves = [(k, rnd.choice((-5, -4, -3, 3, 4, 5)), rnd.uniform(0, TAU))
                 for k in (2, 3, 5, 8, 13)]

        def draw(img: Image.Image, f: int) -> Image.Image:
            d = ImageDraw.Draw(img)
            for x in range(W):
                n = sum(math.sin(TAU * (k * x / W + c * f / N) + p) for k, c, p in waves)
                tall = self.height * max(0.12, 0.58 + n * 0.16)
                for i in reversed(range(len(bands))):       # tips first, base on top
                    top = H - tall * ((i + 1) / len(bands)) ** 0.8
                    d.line([(x, top), (x, H)], fill=bands[i])
            return img
        return draw


class Bursts(BaseModel):
    """Sparks flying out from a point and falling: fireworks."""
    effect: Literal["bursts"]
    colors: Colors
    count: Annotated[int, _clamp(1, 10)] = 5
    size: Annotated[int, _clamp(6, 32)] = 18

    def make(self, rnd: random.Random) -> Draw:
        life = 32
        shells = [(rnd.uniform(18, W - 18), rnd.uniform(10, H * 0.6), rgb(rnd.choice(self.colors)),
                   round(i * N / self.count), rnd.uniform(0, TAU)) for i in range(self.count)]
        sparks = 20

        def draw(img: Image.Image, f: int) -> Image.Image:
            def paint(d):
                for x, y, color, start, turn in shells:
                    age = ((f - start) % N) / life
                    if age >= 1:
                        continue
                    for k in range(sparks):
                        a = turn + TAU * k / sparks
                        for lag, light in ((0.0, 1.0), (0.06, 0.45)):   # spark, then its tail
                            t = max(0.0, age - lag)
                            r = self.size * (1 - (1 - t) ** 3)
                            d.point((round(x + r * math.cos(a)),
                                     round(y + r * math.sin(a) + 10 * t * t)),
                                    fill=scale(color, light * (1 - age ** 3)))
            return _glow(img, paint)
        return draw


class _Mover(BaseModel):
    """Shared by the single objects: where they sit and how they move."""
    x: Percent = 50
    y: Percent = 50
    motion: Literal["still", "bob", "sway", "orbit", "cross_left", "cross_right",
                    "rise", "fall"] = "still"
    speed: Speed = "slow"
    travel: Annotated[int, _clamp(1, 40)] = 5

    def centre(self, f: int, w: int, h: int) -> tuple[float, float]:
        x, y = self.x * W / 100, self.y * H / 100
        turn = _CYCLES[self.speed] * f / N
        wave, other = math.sin(TAU * turn) * self.travel, math.cos(TAU * turn) * self.travel
        across, along = W + w + 2, H + h + 2
        if self.motion == "bob":
            y += wave
        elif self.motion == "sway":
            x += wave
        elif self.motion == "orbit":
            x, y = x + other, y + wave
        elif self.motion in ("cross_left", "cross_right"):
            step = across * turn * (1 if self.motion == "cross_right" else -1)
            x = (x + w / 2 + 1 + step) % across - w / 2 - 1
        elif self.motion in ("rise", "fall"):
            step = along * turn * (1 if self.motion == "fall" else -1)
            y = (y + h / 2 + 1 + step) % along - h / 2 - 1
        return x, y


class Shape(_Mover):
    """One simple solid object: a moon, a sun, a heart, a star."""
    effect: Literal["shape"]
    shape: Literal["circle", "ring", "crescent", "box", "triangle", "star", "heart"]
    color: Color
    size: Annotated[int, _clamp(2, 60)] = 16
    pulse: bool = False

    def _mask(self, size: int) -> Image.Image:
        # Drawn large and shrunk, so small curves stay round.
        k, s = 8, size * 8
        big = Image.new("L", (s, s))
        d, box = ImageDraw.Draw(big), [0, 0, s - 1, s - 1]
        if self.shape in ("circle", "crescent"):
            d.ellipse(box, fill=255)
            if self.shape == "crescent":
                d.ellipse([s * 0.32, -s * 0.08, s * 1.22, s * 0.82], fill=0)
        elif self.shape == "ring":
            d.ellipse(box, outline=255, width=max(k, s // 7))
        elif self.shape == "box":
            d.rectangle(box, fill=255)
        elif self.shape == "triangle":
            d.polygon([(s / 2, 0), (s, s), (0, s)], fill=255)
        elif self.shape == "star":
            d.polygon([(s / 2 + s / 2 * (1 if i % 2 == 0 else 0.42) * math.sin(math.pi * i / 5),
                        s / 2 - s / 2 * (1 if i % 2 == 0 else 0.42) * math.cos(math.pi * i / 5))
                       for i in range(10)], fill=255)
        else:                                           # heart
            d.ellipse([0, s * 0.05, s * 0.54, s * 0.55], fill=255)
            d.ellipse([s * 0.46, s * 0.05, s, s * 0.55], fill=255)
            d.polygon([(s * 0.05, s * 0.42), (s * 0.95, s * 0.42), (s / 2, s * 0.98)], fill=255)
        return big.resize((size, size), Image.Resampling.BOX)

    def make(self, rnd: random.Random) -> Draw:
        color = rgb(self.color)
        masks: dict[int, Image.Image] = {}

        def draw(img: Image.Image, f: int) -> Image.Image:
            size = self.size
            if self.pulse:
                beat = math.sin(TAU * _CYCLES[self.speed] * f / N)
                size = max(2, round(size * (0.88 + 0.12 * beat)))
            if size not in masks:
                masks[size] = self._mask(size)
            x, y = self.centre(f, size, size)
            img.paste(color, (round(x - size / 2), round(y - size / 2)), masks[size])
            return img
        return draw


class Cutout(_Mover):
    """A subject drawn by the image model, cut from its background, and moved."""
    effect: Literal["cutout"]
    prompt: Annotated[str, Field(min_length=3, max_length=400)]
    size: Annotated[int, _clamp(8, 60)] = 30
    _art: Image.Image | None = PrivateAttr(None)
    _on_dark: bool = PrivateAttr(False)

    def set_art(self, art: Image.Image) -> None:
        self._art = art

    def make(self, rnd: random.Random) -> Draw:
        if self._art is None:
            raise ValueError("this recipe needs its cutout drawn first")
        ratio = self.size / max(self._art.size)
        size = tuple(max(1, round(v * ratio)) for v in self._art.size)
        # RGBa is premultiplied: shrinking in plain RGBA would bleed the removed
        # background's colour back in around the edges.
        art = self._art.convert("RGBa").resize(size, Image.Resampling.BOX).convert("RGBA")
        art.putalpha(art.getchannel("A").point(lambda a: 255 if a > 110 else 0))
        if self._on_dark:
            art = _outline_if_dark(art)

        def draw(img: Image.Image, f: int) -> Image.Image:
            x, y = self.centre(f, art.width, art.height)
            img.paste(art, (round(x - art.width / 2), round(y - art.height / 2)), art)
            return img
        return draw


def _outline_if_dark(art: Image.Image) -> Image.Image:
    """A black cat on a black panel is no cat at all: give it a moonlit edge."""
    mask = art.getchannel("A")
    light = art.convert("L").histogram(mask)
    if sum(light[70:]) > 0.35 * max(1, sum(light)):
        return art
    size = (art.width + 2, art.height + 2)
    padded = Image.new("L", size)
    padded.paste(mask, (1, 1))
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    out.paste((130, 150, 210, 255), (0, 0), padded.filter(ImageFilter.MaxFilter(3)))
    out.paste(art, (1, 1), art)
    return out


_Row = Annotated[str, Field(max_length=48)]


class Sprite(_Mover):
    """Pixel art, one character per pixel: animals, characters, objects."""
    effect: Literal["sprite"]
    rows: Annotated[list[_Row], Field(min_length=1, max_length=40)]
    rows2: Annotated[list[_Row], Field(max_length=40)] | None = None
    palette: Annotated[dict[str, Color], Field(min_length=1, max_length=16)]
    scale: Annotated[int, _clamp(1, 4)] = 1

    @model_validator(mode="after")
    def _known_characters(self):
        used = set("".join(self.rows + (self.rows2 or []))) - {".", " "}
        if unknown := used - set(self.palette):
            raise ValueError(f"palette has no colour for {sorted(unknown)[:8]}")
        if not used:
            raise ValueError("rows are all transparent")
        return self

    def _image(self, rows: list[str]) -> Image.Image:
        img = Image.new("RGBA", (max(1, max(map(len, rows))), len(rows)))
        for y, row in enumerate(rows):
            for x, char in enumerate(row):
                if char in self.palette and char not in ". ":
                    img.putpixel((x, y), (*rgb(self.palette[char]), 255))
        return img.resize((img.width * self.scale, img.height * self.scale),
                          Image.Resampling.NEAREST)

    def make(self, rnd: random.Random) -> Draw:
        poses = [self._image(rows) for rows in (self.rows, self.rows2) if rows]

        def draw(img: Image.Image, f: int) -> Image.Image:
            pose = poses[(f // 6) % len(poses)]         # 6 frames each; 12 divides N
            x, y = self.centre(f, pose.width, pose.height)
            img.paste(pose, (round(x - pose.width / 2), round(y - pose.height / 2)), pose)
            return img
        return draw


Effect = Annotated[
    Union[Particles, Twinkle, Waves, Lightning, Flames, Bursts, Shape, Sprite, Cutout],
    Field(discriminator="effect"),
]


# --- the recipe -------------------------------------------------------------


class Base(BaseModel):
    kind: Literal["black", "gradient", "picture"] = "black"
    top: Color = "#000000"
    bottom: Color = "#000000"
    prompt: Annotated[str, Field(max_length=600)] = ""

    @model_validator(mode="after")
    def _complete(self):
        if self.kind == "picture" and not self.prompt.strip():
            raise ValueError("a picture base needs a prompt")
        return self


class Recipe(BaseModel):
    base: Base = Base()
    effects: Annotated[list[Effect], Field(max_length=MAX_EFFECTS)] = []
    brightness: Annotated[int, _clamp(5, 70)] = 35
    moving: bool = False        # set by maker.py from the request, never by the designer

    @model_validator(mode="before")
    @classmethod
    def _trim(cls, raw):
        """Too many effects: drop the extras, as a number out of range is clamped.
        Cutouts are what the scene is about, so they're the last to go."""
        effects = raw.get("effects") if isinstance(raw, dict) else None
        if not isinstance(effects, list):
            return raw
        cutouts = [i for i, e in enumerate(effects)
                   if isinstance(e, dict) and e.get("effect") == "cutout"]
        others = [i for i in range(len(effects)) if i not in cutouts]
        cutouts = cutouts[:MAX_CUTOUTS]
        keep = sorted(cutouts + others[:MAX_EFFECTS - len(cutouts)])    # still in order
        return {**raw, "effects": [effects[i] for i in keep]}

    @model_validator(mode="after")
    def _something(self):
        if self.base.kind == "black" and not self.effects:
            raise ValueError("a black base needs at least one effect")
        return self

    @model_validator(mode="after")
    def _hold_still(self):
        if not self.moving:
            for effect in self.effects:
                if isinstance(effect, _Mover):
                    effect.motion = "still"
                if isinstance(effect, Shape):
                    effect.pulse = False
                if isinstance(effect, Lightning):
                    effect._flash = False       # frozen, it's a panel full of grey
        return self

    @property
    def cutouts(self) -> list[Cutout]:
        return [e for e in self.effects if isinstance(e, Cutout)]

    @property
    def needs_pictures(self) -> bool:
        return self.base.kind == "picture" or bool(self.cutouts)


def guide(pictures: bool) -> str:
    """What the model is told a recipe is."""
    picture = """
  {"kind":"picture","prompt":"..."}   a still image from an image model. Use it for
      places and scenery (a mountain sunset, a city skyline). Ask for a simple, bold
      composition glowing against a pure black background, mostly black, no text:
      "neon outline of mountains with a small orange sun, on pure black". Effects
      still move on top of it.""" if pictures else ""
    cutout = _CUTOUT if pictures else ""
    return _GUIDE.replace("@PICTURE@", picture).replace("@CUTOUT@", cutout).replace(
        "@KINDS@", "black, gradient, picture" if pictures else "black, gradient")


_CUTOUT = """
  {"effect":"cutout","prompt":"an orange goldfish, side view, facing right","size":34,"x":50,"y":50,"motion":"cross_right","speed":"slow"}
      an image model draws the subject and it is placed on the scene. Use this, not
      sprite, for every animal, character, vehicle, plant or object. Describe ONE
      whole subject and nothing around it, in bright colours. For something that
      crosses, say which way it faces: "facing right" with cross_right. size 20-50
      is its longest side in pixels. At most 2."""

_GUIDE = """A recipe is one JSON object: {"base":{...},"effects":[...],"brightness":35}
Colours are always "#rrggbb". x and y are percentages of the panel naming the
centre: 50,50 is the middle, y 0 is the top. Sizes are in pixels; the panel is
128 wide and 64 tall. speed is "slow", "medium" or "fast".

base, one of (@KINDS@):
  {"kind":"black"}                    almost always this: unlit pixels are truly off
  {"kind":"gradient","top":"#000020","bottom":"#401060"}   lights the whole panel, so only
      when a full panel of colour was asked for@PICTURE@

effects, drawn in order, later ones in front. At most 6:
  {"effect":"particles","shape":"streak","colors":["#5090ff"],"count":45,"size":1,"direction":"down_left","speed":"fast","sway":0}
      shape: dot, streak, flake, bubble. size 1-6. count up to 80. sway 0-12.
      direction: down, up, left, right, down_left, down_right
      rain = fast streaks going down or down_left; snow = slow flakes with sway; embers = dots going up
  {"effect":"twinkle","colors":["#ffffff","#a0c0ff"],"count":40,"top":0,"bottom":60,"speed":"slow"}
  {"effect":"waves","color":"#0050c0","y":70,"height":4,"ripples":2,"filled":false,"speed":"slow"}
      a thin line; "filled":true colours everything below it, so then keep y over 85
  {"effect":"lightning","color":"#cfe4ff","strikes":2}
  {"effect":"flames","colors":["#fff0a0","#ff9000","#d02000"],"height":26}
      colours run from the base of the fire to its tips
  {"effect":"bursts","colors":["#ff4060","#40ff90"],"count":5,"size":18}
  {"effect":"shape","shape":"crescent","color":"#fff0c0","size":18,"x":80,"y":28,"motion":"still","pulse":false}
      shape: circle, ring, crescent, box, triangle, star, heart
      only for things really that shape, like a moon; never to stand in for a plant
  {"effect":"sprite","rows":[".oo.","oooo",".oo."],"rows2":["oooo",".oo.","oooo"],"palette":{"o":"#ffcc00"},"scale":2,"x":50,"y":60,"motion":"cross_right","speed":"slow"}
      pixel art, one character per pixel, "." is see-through. Keep rows the same
      length. rows2 is an optional second pose. Only for very simple icons.@CUTOUT@
  shape, sprite and cutout take motion: still, bob, sway, orbit, cross_left,
  cross_right, rise, fall; and travel 1-40, the distance in pixels for bob,
  sway and orbit."""


# --- drawing ----------------------------------------------------------------


def _gradient(top: RGB, bottom: RGB) -> Image.Image:
    column = Image.new("RGB", (1, H))
    for y in range(H):
        t = y / (H - 1)
        column.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return column.resize((W, H))


def _decode(data: bytes) -> Image.Image:
    """Untrusted encoded image -> RGB. Raises ValueError."""
    try:
        img = Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP"))
        if img.width * img.height > 4096 * 4096:        # before any pixels are decoded
            raise ValueError("picture too large")
        return img.convert("RGB")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("not a readable picture") from exc


def cutout_prompt(subject: str) -> str:
    return (f"{subject}. Simple bold flat cartoon icon, thick clean shapes, bright saturated "
            "colours, the whole subject visible and centred. Plain solid flat magenta "
            "background, no shadow, no ground, no text, nothing else.")


def cut_out(data: bytes) -> Image.Image:
    """A subject on a plain background -> just the subject, RGBA, cropped.

    Floods inward from the edges rather than removing one colour everywhere, so
    it works whatever shade the background came out, and a subject may share it.
    """
    img = _decode(data)
    img.thumbnail((256, 256), Image.Resampling.LANCZOS)
    hole = (1, 254, 3)                                  # a colour nothing will be
    flood = img.copy()
    w, h = img.size
    corner = img.getpixel((2, 2))
    for xy in [(x, y) for x in range(0, w, 16) for y in (1, h - 2)] + \
              [(x, y) for y in range(0, h, 16) for x in (1, w - 2)]:
        here = flood.getpixel(xy)
        if here != hole and sum(abs(a - b) for a, b in zip(here, corner)) < 90:
            ImageDraw.floodfill(flood, xy, hole, thresh=90)
    r, g, b = (band.point(lambda v, t=t: 255 if v == t else 0)
               for band, t in zip(flood.split(), hole))
    gone = ImageChops.darker(ImageChops.darker(r, g), b)
    alpha = ImageChops.invert(gone).filter(ImageFilter.MinFilter(3))    # trim the fringe
    kept = sum(alpha.histogram()[128:]) / (w * h)
    if not 0.03 < kept < 0.9:
        raise ValueError("couldn't separate the subject from its background")
    img = ImageEnhance.Color(img).enhance(1.2)
    img.putalpha(alpha)
    return img.crop(alpha.getbbox())


def open_picture(data: bytes) -> Image.Image:
    """Untrusted encoded image -> a 128x64 base. Raises ValueError."""
    img = _decode(data)
    ratio = max(W / img.width, H / img.height)
    img = img.resize((max(W, round(img.width * ratio)), max(H, round(img.height * ratio))),
                     Image.Resampling.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    img = img.crop((left, top, left + W, top + H))
    # LEDs wash out what a screen shows as subtle.
    return ImageEnhance.Contrast(ImageEnhance.Color(img).enhance(1.3)).enhance(1.15)


def render(recipe: Recipe, name: str, picture: Image.Image | None = None) -> list[Image.Image]:
    """Every frame of the loop, or the one frame of a still. The same recipe and name always draw the same thing."""
    rnd = random.Random(zlib.crc32(name.encode()))
    if recipe.base.kind == "gradient":
        base = _gradient(rgb(recipe.base.top), rgb(recipe.base.bottom))
    elif recipe.base.kind == "picture":
        if picture is None:
            raise ValueError("this recipe needs its picture")
        base = picture
    else:
        base = Image.new("RGB", (W, H))
    for cutout in recipe.cutouts:
        cutout._on_dark = recipe.base.kind != "picture"
    draws = [effect.make(rnd) for effect in recipe.effects]
    frames = []
    for f in range(N if draws else 1):
        img = base.copy()
        for draw in draws:
            img = draw(img, f)
        frames.append(img)
    if not any(a.convert("L").point(lambda v: 255 if v > 24 else 0).getbbox()
               for a in frames[::4]):
        raise ValueError("nothing bright enough to see was drawn — use brighter colours")
    if not recipe.moving:
        # The fullest moment: a bolt mid-strike, fireworks open.
        return [max(frames, key=lambda a: ImageStat.Stat(a.convert("L")).sum[0])]
    return frames


def to_gif(frames: list[Image.Image]) -> bytes:
    """Encode with ONE palette for the whole loop, so a still picture behind
    moving effects doesn't shimmer, and with near-black forced to true black:
    on this panel a dark tint lights the pixel, and off is the point."""
    sample = frames[::max(1, len(frames) // 12)][:12]
    sheet = Image.new("RGB", (W, H * len(sample)))
    for i, frame in enumerate(sample):
        sheet.paste(frame, (0, i * H))
    source = sheet.quantize(255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    flat = (source.getpalette() or [])[:255 * 3]
    colors = [tuple(flat[i:i + 3]) for i in range(0, len(flat), 3)]
    colors = [(0, 0, 0)] + [c for c in colors if max(c) >= 12]
    colors += [(0, 0, 0)] * (256 - len(colors))
    palette = Image.new("P", (1, 1))
    palette.putpalette([v for c in colors for v in c])
    out = io.BytesIO()
    first, *rest = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    first.save(out, format="GIF", save_all=True, append_images=rest,
               duration=round(1000 / FPS / 10) * 10, loop=0, optimize=False)
    return out.getvalue()
