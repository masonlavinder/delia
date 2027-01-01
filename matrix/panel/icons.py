"""Built-in icons: a closed set a scene can name, like fonts, so an `icon` layer
never carries pixels or a path. Unlike an `image`, an icon is see-through where
it isn't drawn, so it can sit on any background.

Weather icons are pixel art, one character per pixel. The plane is drawn from an
outline instead, so that it can point along its heading.
"""
from __future__ import annotations

from functools import lru_cache

from PIL import Image, ImageDraw

RGB = tuple[int, int, int]

_PALETTE: dict[str, RGB] = {
    "y": (255, 200, 0),      # sun
    "w": (235, 240, 255),    # cloud
    "g": (130, 145, 175),    # cloud, shaded
    "b": (40, 130, 255),     # rain
    "i": (170, 220, 255),    # snow
    "z": (255, 230, 60),     # lightning
}

_CLOUD = [
    "......wwww......",
    "....wwwwwwww....",
    "...wwwwwwwwwww..",
    ".wwwwwwwwwwwwww.",
    "wwwwwwwwwwwwwwww",
    "wwwwwwwwwwwwwwww",
    ".gggggggggggggg.",
]

_ROWS: dict[str, list[str]] = {
    "sun": [
        ".......yy.......",
        ".......yy.......",
        "..yy........yy..",
        "..yy..yyyy..yy..",
        ".....yyyyyy.....",
        "....yyyyyyyy....",
        "...yyyyyyyyyy...",
        "yy.yyyyyyyyyy.yy",
        "yy.yyyyyyyyyy.yy",
        "...yyyyyyyyyy...",
        "....yyyyyyyy....",
        ".....yyyyyy.....",
        "..yy..yyyy..yy..",
        "..yy........yy..",
        ".......yy.......",
        ".......yy.......",
    ],
    "partly": [
        "..........y.....",
        "......y.......y.",
        ".........yyy....",
        "........yyyyy...",
        ".......yyyyyyy.y",
        ".......yyyyyyy..",
        "....wwwwyyyyyy..",
        "..wwwwwwwwyyy...",
        ".wwwwwwwwwwwy.y.",
        "wwwwwwwwwwwwww..",
        "wwwwwwwwwwwwww..",
        ".gggggggggggg...",
    ],
    "cloud": _CLOUD,
    "fog": [
        "..wwwwwwwwwwww..",
        "................",
        "gggggggggggg....",
        "................",
        "...wwwwwwwwwwwww",
        "................",
        "gggggggggggggg..",
        "................",
        "..wwwwwwwwwww...",
    ],
    "rain": _CLOUD + [
        "................",
        "..b...b...b...b.",
        ".b...b...b...b..",
        "................",
        "....b...b...b...",
        "...b...b...b....",
    ],
    "snow": _CLOUD + [
        "................",
        "..i....i....i...",
        ".iii..iii..iii..",
        "..i....i....i...",
        ".....i....i.....",
        "....iii..iii....",
        ".....i....i.....",
    ],
    "storm": _CLOUD + [
        ".......zzz......",
        "..b...zzz....b..",
        ".b...zzzzz..b...",
        "........zz......",
        ".b.....zz....b..",
        "b.....zz....b...",
        "......z.........",
    ],
}

NAMES = (*_ROWS, "plane")

# Seen from above, nose up, in a unit square.
_PLANE = [(.50, .00), (.56, .10), (.57, .34), (1.0, .60), (1.0, .70), (.57, .58),
          (.55, .82), (.70, .93), (.70, 1.0), (.50, .95),
          (.30, 1.0), (.30, .93), (.45, .82), (.43, .58), (.00, .70), (.00, .60),
          (.43, .34), (.44, .10)]


def _plane(size: int, color: RGB, heading: int) -> Image.Image:
    k = 8       # drawn large and shrunk, so every angle comes out clean
    big = Image.new("L", (size * k, size * k))
    ImageDraw.Draw(big).polygon([(x * size * k, y * size * k) for x, y in _PLANE], fill=255)
    mask = big.rotate(-heading, resample=Image.Resampling.BICUBIC).resize(
        (size, size), Image.Resampling.BOX).point(lambda v: 255 if v > 100 else 0)
    out = Image.new("RGBA", (size, size))
    out.paste((*color, 255), (0, 0), mask)
    return out


@lru_cache(maxsize=64)
def pixels(name: str, color: RGB = (255, 255, 255), heading: int = 0) -> tuple:
    """((dx, dy, rgb), ...) for an icon, offsets from its centre."""
    if name == "plane":
        img = _plane(19, color, round(heading / 15) * 15 % 360)
        cells = [(x, y, img.getpixel((x, y))) for y in range(img.height) for x in range(img.width)]
        lit = [(x, y, p[:3]) for x, y, p in cells if p[3]]
        w, h = img.size
    else:
        rows = _ROWS[name]
        w, h = len(rows[0]), len(rows)
        lit = [(x, y, _PALETTE[c]) for y, row in enumerate(rows) for x, c in enumerate(row)
               if c != "."]
    return tuple((x - w // 2, y - h // 2, rgb) for x, y, rgb in lit)
