"""Central registry: BACKGROUNDS + OVERLAYS, composed into scene documents.

Two building blocks, one place to manage them:

  * BACKGROUNDS — the base of a scene (a gif, image, or solid color). Add a new
    background here in ONE entry and it shows up everywhere.
  * OVERLAYS   — reusable things drawn ON TOP of any background (a clock, a date,
    a label). Add one here and it can be layered onto every background.

`compose(background, overlays)` builds a daemon Scene document: the background's
layers first, then each overlay's layers on top. The daemon composites layers
back-to-front, so overlays draw over the background.

Overlays are tunable: each exposes an editable-parameter spec (text / color /
font / position) derived from its layer, and callers can pass per-overlay overrides
that get applied before compositing. The daemon re-validates everything.

Things the ask box has made live in library.py, not here. They are merged in at
lookup time; the built-ins below always win and can't be replaced or deleted.

Everything here must stay expressible in matrix/panel/schema.py (the contract).
Backgrounds are pure black where unlit -> those pixels stay OFF (a dark tint
would dimly light the whole panel).
"""
from __future__ import annotations

import logging
import os
import threading
import time

import flights
import library

log = logging.getLogger(__name__)

# Fonts available on the panel (must match matrix/panel/schema.py FontName).
FONTS = ["4x6", "5x7", "6x10", "7x13", "9x18", "10x20"]

# Panel size. Overlay positions are tuned as a percentage of it: every overlay
# layer is `anchor: center`, so x/y name the centre of what's drawn, and 50/50 is
# the middle of the panel whatever the font, text, or overlay type.
W, H = 128, 64

# Layer fields a user may tune. `_params_for` derives a spec from a layer so the
# client knows which controls to show; `_apply_params` writes overrides back.
_TUNABLE = ("content", "color", "font", "x", "y")

# Longest `content` each layer type accepts (matrix/panel/schema.py). We clamp to
# it here so an over-long message shortens instead of the daemon rejecting the
# whole scene.
_MAX_CONTENT = {"text": 256, "scroll": 512}


def _clean_text(value, limit: int) -> str:
    """User-typed content -> something the panel can draw. One line (the fonts
    have no notion of a newline), no control characters, length-capped."""
    text = value if isinstance(value, str) else str(value)
    text = "".join(" " if c in "\t\r\n" else c for c in text if c.isprintable() or c in "\t\r\n")
    return text[:limit]


def _params_for(layer: dict, *, dynamic: bool = False) -> dict:
    """Editable-parameter spec for a layer: what to tune and how to present it.

    A `dynamic` overlay fills its own `content` from live data, so that field is
    not the user's to type — everything else about it still is.
    """
    spec: dict = {}
    if "content" in layer and not dynamic:
        spec["content"] = {"type": "text",
                           "max_length": _MAX_CONTENT.get(layer.get("type"), 256),
                           "default": layer["content"]}
    if "color" in layer:
        spec["color"] = {"type": "color", "default": layer["color"]}
    if "font" in layer:
        spec["font"] = {"type": "font", "options": FONTS, "default": layer["font"]}
    if "x" in layer:
        spec["x"] = {"type": "int", "min": 0, "max": 100, "unit": "%",
                     "default": round(layer["x"] * 100 / W)}
    if "y" in layer:
        spec["y"] = {"type": "int", "min": 0, "max": 100, "unit": "%",
                     "default": round(layer["y"] * 100 / H)}
    return spec


def _pct_to_px(value, size: int) -> int | None:
    """A 0-100 slider value -> a pixel centre on an axis `size` long."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(max(0.0, min(float(value), 100.0)) * size / 100)


def _apply_params(layer: dict, params: dict | None) -> dict:
    """Write caller overrides onto a layer, ignoring anything not tunable."""
    for key, val in (params or {}).items():
        if key not in _TUNABLE or key not in layer:
            continue
        if key == "content":
            val = _clean_text(val, _MAX_CONTENT.get(layer.get("type"), 256))
        elif key in ("x", "y"):
            val = _pct_to_px(val, W if key == "x" else H)
            if val is None:
                continue
        layer[key] = val
    return layer


# --- weather (Open-Meteo, no API key) ---------------------------------------
# The location is deliberately NOT in this file. A home latitude/longitude is
# personal data, and it would be committed and permanent; the repo is meant to
# be shareable. Set PANEL_WEATHER_LAT / PANEL_WEATHER_LON in the Pi's
# ~/delia/.env — gitignored and rsync-excluded, the same place the API key
# lives, so the Pi owns its own copy. `.env.example` (repo root) is the
# template and explains how to find your coordinates.
#
# Unset or unparseable -> the overlay renders "--", exactly the placeholder it
# already shows when the network is down. No scene breaks and nothing else
# changes; the reason is in the journal.


def _env_number(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        log.warning("%s is not a number — ignoring it", name)
        return None


def _env_coord(name: str) -> float | None:
    """Two decimals, about 1 km: plenty for weather and planes, and it's all the
    services we ask ever learn about where this is."""
    value = _env_number(name)
    return None if value is None else round(value, 2)


WEATHER_LAT = _env_coord("PANEL_WEATHER_LAT")
WEATHER_LON = _env_coord("PANEL_WEATHER_LON")
WEATHER_UNIT = os.environ.get("PANEL_WEATHER_UNIT", "fahrenheit")      # or "celsius"

if WEATHER_LAT is None or WEATHER_LON is None:
    log.warning(
        "no weather location — set PANEL_WEATHER_LAT and PANEL_WEATHER_LON in "
        "~/delia/.env (see .env.example). The weather overlay will show '--'."
    )

# Position/font/color of the weather readout; `content` is filled in live.
_WEATHER_TEMPLATE = {"type": "text", "content": "--", "font": "7x13",
                     "color": [255, 255, 255], "anchor": "center", "x": 110, "y": 7}


_FORECAST_TTL_S = 600
_forecast_lock = threading.Lock()
_forecast: dict = {"until": 0.0, "value": None}


def _fetch_forecast() -> dict:
    """Now's temperature and the day's weather code."""
    if WEATHER_LAT is None or WEATHER_LON is None:
        raise RuntimeError("no weather location configured (PANEL_WEATHER_LAT/LON)")
    import requests  # server-only dep; not needed by the schema/daemon
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={WEATHER_LAT}&longitude={WEATHER_LON}"
        f"&current=temperature_2m&temperature_unit={WEATHER_UNIT}"
        "&daily=weather_code&forecast_days=1&timezone=auto"
    )
    body = requests.get(url, timeout=8).json()
    return {"temp": round(body["current"]["temperature_2m"]),
            "code": int(body["daily"]["weather_code"][0])}


def _weather() -> dict | None:
    """The forecast, shared by both weather overlays and kept for ten minutes, so
    dragging a slider doesn't ask again on every step. None when unavailable."""
    with _forecast_lock:
        if time.monotonic() >= _forecast["until"]:
            try:
                _forecast.update(value=_fetch_forecast(),
                                 until=time.monotonic() + _FORECAST_TTL_S - 10)
            except Exception:       # network hiccup -> placeholder, never crash a scene
                _forecast.update(value=None, until=time.monotonic() + 30)
        return _forecast["value"]


def _weather_layers(params: dict | None = None) -> list[dict]:
    layer = _apply_params(dict(_WEATHER_TEMPLATE), params)
    unit = "F" if WEATHER_UNIT == "fahrenheit" else "C"
    now = _weather()
    layer["content"] = f"{now['temp']}{unit}" if now else "--"
    return [layer]


# The day's weather as a picture, across from the temperature.
_FORECAST_TEMPLATE = {"type": "icon", "name": "partly", "x": 10, "y": 9}


def _weather_icon(code: int) -> str:
    """WMO weather code -> one of our icons."""
    if code <= 1:
        return "sun"
    if code == 2:
        return "partly"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    return "storm" if code >= 95 else "rain"


def _forecast_layers(params: dict | None = None) -> list[dict]:
    day = _weather()
    if day is None:
        return []       # the temperature beside it already shows "--"
    layer = _apply_params(dict(_FORECAST_TEMPLATE), params)
    layer["name"] = _weather_icon(day["code"])
    return [layer]


# --- flights ----------------------------------------------------------------
# Same location as the weather. See flights.py for where the data comes from.
FLIGHT_MILES = max(1.0, min(_env_number("PANEL_FLIGHT_MILES") or 15.0, 100.0))


def _flight_layers() -> list[dict]:
    return flights.layers(WEATHER_LAT is not None and WEATHER_LON is not None,
                          FLIGHT_MILES, metric=WEATHER_UNIT != "fahrenheit")


# --- BACKGROUNDS -----------------------------------------------------------
# Add a new background (gif/image/solid) here. `brightness` is optional per-bg.
# `build` in place of `layers` makes one from live data, and `about` tells the ask
# box what it is when the name alone doesn't.
BACKGROUNDS: dict[str, dict] = {
    "black": {"emoji": "⬛", "layers": [
        {"type": "solid", "color": [0, 0, 0]},
    ]},
    "flights": {"emoji": "✈️", "brightness": 40, "build": _flight_layers,
                "about": "live flight tracker: the nearest plane overhead, its airline, "
                         "route, type, altitude and speed"},
    "plasma": {"emoji": "🌀", "brightness": 20, "layers": [
        {"type": "gif", "asset_id": "plasma", "fit": "cover", "fps": 15},
    ]},
    "rocket": {"emoji": "🚀", "layers": [
        {"type": "gif", "asset_id": "rocket", "fit": "cover", "fps": 15},
    ]},
    "starfield": {"emoji": "✨", "layers": [
        {"type": "gif", "asset_id": "starfield", "fit": "cover", "fps": 12},
    ]},
    "matrix": {"emoji": "🟩", "layers": [
        {"type": "gif", "asset_id": "matrix", "fit": "cover", "fps": 14},
    ]},
    "aurora": {"emoji": "🌌", "layers": [
        {"type": "gif", "asset_id": "aurora", "fit": "cover", "fps": 14},
    ]},
    "snoopy": {"emoji": "🐶", "brightness": 30, "layers": [
        {"type": "gif", "asset_id": "snoopy", "fit": "cover", "fps": 8},
    ]},
    "fireworks": {"emoji": "🎆", "brightness": 35, "layers": [
        {"type": "gif", "asset_id": "fireworks", "fit": "cover", "fps": 15},
    ]},
    "bounce": {"emoji": "📺", "brightness": 35, "layers": [
        {"type": "gif", "asset_id": "bounce", "fit": "cover", "fps": 12},
    ]},
    "fireflies": {"emoji": "🐝", "layers": [
        {"type": "gif", "asset_id": "fireflies", "fit": "cover", "fps": 14},
    ]},
    "pumpkin": {"emoji": "🎃", "brightness": 30, "layers": [
        {"type": "gif", "asset_id": "pumpkin", "fit": "cover", "fps": 14},
    ]},
    "leaves": {"emoji": "🍂", "layers": [
        {"type": "gif", "asset_id": "leaves", "fit": "cover", "fps": 12},
    ]},
    "ghost": {"emoji": "👻", "brightness": 35, "layers": [
        {"type": "gif", "asset_id": "ghost", "fit": "cover", "fps": 14},
    ]},
    "snow": {"emoji": "❄️", "layers": [
        {"type": "gif", "asset_id": "snow", "fit": "cover", "fps": 12},
    ]},
    "tree": {"emoji": "🎄", "brightness": 35, "layers": [
        {"type": "gif", "asset_id": "tree", "fit": "cover", "fps": 12},
    ]},
    "lights": {"emoji": "💡", "brightness": 35, "layers": [
        {"type": "gif", "asset_id": "lights", "fit": "cover", "fps": 12},
    ]},
}

# --- OVERLAYS --------------------------------------------------------------
# Drawn on top of whatever background is chosen. Keep them readable on any bg
# (bright colors, near the panel edges). Their color/font/position are tunable.
# Every one is `anchor: center` with x/y the pixel centre — the UI shows those as
# 0-100% of the panel (see `_params_for`).
OVERLAYS: dict[str, dict] = {
    "clock": {"emoji": "🕐", "layers": [
        {"type": "clock", "format": "%-I:%M", "font": "10x20",
         "color": [255, 255, 255], "anchor": "center", "x": 64, "y": 30},
    ]},
    "date": {"emoji": "📅", "layers": [
        {"type": "clock", "format": "%a %b %-d", "font": "6x10",
         "color": [255, 255, 255], "anchor": "center", "x": 64, "y": 56},
    ]},
    # Type your own line. Same shape as "label" — the difference is that this one
    # exists to be edited, so it starts blank-ish and sits mid-panel.
    "message": {"emoji": "💬", "layers": [
        {"type": "scroll", "content": "type a message", "font": "7x13",
         "color": [255, 255, 255], "anchor": "center", "y": 32, "speed_px_s": 25,
         "direction": "left"},
    ]},
    "label": {"emoji": "🔤", "layers": [
        {"type": "scroll", "content": "delia", "font": "7x13",
         "color": [255, 255, 255], "anchor": "center", "y": 7, "speed_px_s": 25,
         "direction": "left"},
    ]},
    # Dynamic: `build(params)` is called at compose time (fetches live data) and
    # applies the same tunable overrides. `template` describes its editable params
    # without a network round-trip. The server re-composes weather-bearing scenes
    # periodically so the temp stays fresh.
    "weather": {"emoji": "🌡️", "build": _weather_layers, "template": _WEATHER_TEMPLATE,
                "about": "the temperature now"},
    "forecast": {"emoji": "🌤️", "build": _forecast_layers, "template": _FORECAST_TEMPLATE,
                 "about": "an icon of today's weather"},
}


# The daemon accepts 12 layers a scene (matrix/panel/schema.py).
MAX_LAYERS = 12


def all_backgrounds() -> dict[str, dict]:
    """Built-ins first, then what the ask box has made."""
    made = library.items("background")
    return {**BACKGROUNDS, **{n: b for n, b in made.items() if n not in BACKGROUNDS}}


def all_overlays() -> dict[str, dict]:
    made = library.items("overlay")
    return {**OVERLAYS, **{n: o for n, o in made.items() if n not in OVERLAYS}}


def reserved_names() -> set[str]:
    """Names a made item can't take. One namespace for both kinds, because a
    scene's name joins them and clients split it back apart."""
    return {"color", *BACKGROUNDS, *OVERLAYS}


def _slug(text: str) -> str:
    out = "".join(c if (c.isalnum() or c in "-_") else "-" for c in text.lower())
    return out[:64].strip("-_") or "scene"      # 64: the schema's limit


def norm_overlays(overlays: list | None) -> list[tuple[str, dict]]:
    """Accept overlays as bare names or {"name", "params"} objects -> pairs."""
    pairs: list[tuple[str, dict]] = []
    for o in (overlays or []):
        if isinstance(o, str):
            pairs.append((o, {}))
        elif isinstance(o, dict) and o.get("name"):
            pairs.append((o["name"], o.get("params") or {}))
    return pairs


def compose(background: str, overlays: list | None = None,
            brightness: int | None = None, color: list[int] | None = None) -> dict:
    """Build a Scene document: background layers, then overlay layers on top.

    The special background "color" is a generic solid of the given RGB `color`.
    Each overlay may carry per-overlay `params` (color/font/x/y overrides).
    """
    pairs = norm_overlays(overlays)
    if background == "color":
        layers = [{"type": "solid", "color": color or [0, 0, 0]}]
        bg_brightness = None
    else:
        bg = all_backgrounds().get(background)
        if bg is None:
            raise KeyError(f"unknown background: {background!r}")
        layers = bg["build"]() if "build" in bg else [dict(layer) for layer in bg["layers"]]
        bg_brightness = bg.get("brightness")
    registry = all_overlays()
    for name, params in pairs:
        ov = registry.get(name)
        if ov is None:
            raise KeyError(f"unknown overlay: {name!r}")
        if "build" in ov:
            ov_layers = ov["build"](params)
        else:
            ov_layers = [dict(layer) for layer in ov["layers"]]
            if ov_layers:
                _apply_params(ov_layers[0], params)  # overrides land on the primary layer
        layers += ov_layers
    if len(layers) > MAX_LAYERS:
        raise ValueError("too many overlays at once — turn one off")

    names = [name for name, _ in pairs]
    scene = {"name": _slug("-".join([background, *names])), "layers": layers}
    b = brightness if brightness is not None else bg_brightness
    if b is not None:
        scene["brightness"] = b
    return scene


def list_backgrounds() -> list[dict]:
    """`made` marks what the ask box created, which the UI can delete."""
    return [{"name": n, "emoji": b.get("emoji"), "made": n not in BACKGROUNDS,
             "dynamic": "build" in b, "about": b.get("about")}
            for n, b in all_backgrounds().items()]


def list_overlays() -> list[dict]:
    """Overlays plus each one's editable-parameter spec (for the UI editors).

    `dynamic` marks an overlay that fetches live data off the network. The UI
    colours those differently, so which ones they are stays declared here with
    the overlay rather than as a hardcoded name in the client.
    """
    out = []
    for n, o in all_overlays().items():
        dynamic = "build" in o
        template = o["template"] if "template" in o else o["layers"][0]
        out.append({"name": n, "emoji": o.get("emoji"),
                    "params": _params_for(template, dynamic=dynamic),
                    "dynamic": dynamic, "made": n not in OVERLAYS,
                    "about": o.get("about")})
    return out


def refresh_every(background: str, overlays: list | None) -> int | None:
    """Seconds between updates for a scene with live data; None without any."""
    if "build" in BACKGROUNDS.get(background, {}):
        return flights.POLL_S
    # Only built-ins can be dynamic; a made item is always plain layers.
    if any("build" in OVERLAYS.get(n, {}) for n, _ in norm_overlays(overlays)):
        return _FORECAST_TTL_S
    return None


def fetch_live(background: str) -> None:
    """Do a live background's network work, ahead of compose(). Slow."""
    if background == "flights" and WEATHER_LAT is not None and WEATHER_LON is not None:
        flights.poll(WEATHER_LAT, WEATHER_LON, FLIGHT_MILES)
