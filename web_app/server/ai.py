"""Natural-language scene requests: pick from the shelf, or ask for something new.

The model's answer is one of a few bounded things:

  * a PICK from the live registry, with the params those overlays already expose.
    The vocabulary is derived from the registry at call time, so a background
    added to `scenes.py` — or made here last week — needs no change in this file.
  * `new_overlay`, a saved text / scroll / clock preset. We build its layer; the
    model only fills in the words and the look.
  * `new_background`, a name and a BRIEF. maker.py and recipes.py do the making.

It never writes a scene document, a file path or code. Whatever it says is
checked in `_to_request` and goes through the same `compose()` -> daemon path as
a button tap, and the daemon re-validates it like any other scene.

Optional. With no credentials the feature reports itself disabled and the box
explains why; nothing else changes. Which service answers is llm.py's business.
"""
from __future__ import annotations

import re

import llm
from llm import AiError  # noqa: F401  (server.py catches ai.AiError)
from scenes import (FONTS, H, MAX_LAYERS, W, _clean_text, _pct_to_px,
                    list_backgrounds, list_overlays)

MAX_PROMPT = 500


def enabled() -> bool:
    """True when credentials are present. Checked per call, so adding them and
    restarting is enough."""
    return llm.provider() is not None


# --- schema, derived from the registry -------------------------------------
# Neither provider enforces `minimum`, `maximum` or `maxLength`. Ranges are
# therefore documented in prose here and applied by _to_request() below, so an
# out-of-range number is clamped rather than rejected by the daemon as a whole
# broken scene.


def _nullable(inner: dict) -> dict:
    """An optional field: null means 'leave this one alone'."""
    return {"anyOf": [inner, {"type": "null"}]}


def _param_schema(spec: dict) -> dict:
    """One tunable param, from the same spec `_params_for` hands the client."""
    if spec["type"] == "text":
        return _nullable({"type": "string",
                          "description": f"one line, up to {spec['max_length']} characters"})
    if spec["type"] == "color":
        return _nullable({"type": "string", "description": "hex, e.g. #ff8800"})
    if spec["type"] == "font":
        return _nullable({"type": "string", "enum": spec["options"]})
    return _nullable({"type": "integer", "description": f"{spec['min']}..{spec['max']}"})


def _overlay_schema(overlay: dict) -> dict:
    """One overlay variant. Each overlay gets its OWN param shape, so the model
    can't set `x` on a scroll layer (which has no x, and would make the daemon
    reject the scene)."""
    props = {key: _param_schema(spec) for key, spec in overlay["params"].items()}
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"const": overlay["name"]},
            "params": {
                "type": "object",
                "additionalProperties": False,
                "properties": props,
                "required": list(props),
            },
        },
        "required": ["name", "params"],
    }


# What a made clock can show. A closed list: a free-form strftime string is an
# easy thing for a model to get subtly wrong.
CLOCK_FORMATS = {
    "12 hour": "%-I:%M", "12 hour with am/pm": "%-I:%M %p", "24 hour": "%H:%M",
    "with seconds": "%-I:%M:%S", "weekday": "%A", "month and day": "%B %-d",
    "weekday and date": "%a %b %-d",
}

_NEW_OVERLAY = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "description": "one or two lowercase words"},
        "emoji": {"type": "string"},
        "kind": {"type": "string", "enum": ["text", "scroll", "clock"]},
        "content": {"type": "string", "description": "the words; empty for a clock"},
        "clock_format": {"type": "string", "enum": list(CLOCK_FORMATS)},
        "font": {"type": "string", "enum": FONTS},
        "color": {"type": "string", "description": "hex, e.g. #ff8800"},
        "x": {"type": "integer", "description": "0..100"},
        "y": {"type": "integer", "description": "0..100"},
        "scroll_speed": {"type": "integer", "description": "pixels a second, 10..80"},
    },
}
_NEW_OVERLAY["required"] = list(_NEW_OVERLAY["properties"])

_NEW_BACKGROUND = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "description": "one or two lowercase words"},
        "emoji": {"type": "string"},
        "movement_words": _nullable({"type": "string", "description": "the words in the "
                                     "request that ask for movement, copied exactly. null "
                                     "when it only names a subject, which is usual"}),
        "brief": {"type": "string", "description": "two or three sentences: what is in "
                  "the picture, its colours and where things are; and only with "
                  "movement_words, what moves and how. Set it on black"},
    },
    "required": ["name", "emoji", "movement_words", "brief"],
}


def _schema() -> dict:
    names = [b["name"] for b in list_backgrounds()] + ["color"]
    variants = [_overlay_schema(o) for o in list_overlays()]
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "background": {"type": "string", "enum": names},
            "color": _nullable(
                {"type": "string", "description": 'hex; only used when background is "color"'}
            ),
            "brightness": _nullable({"type": "integer", "description": "1..100"}),
            "overlays": {"type": "array", "items": {"anyOf": variants}},
            "new_background": _nullable(_NEW_BACKGROUND),
            "new_overlay": _nullable(_NEW_OVERLAY),
            "note": {"type": "string", "description": "one short line for the app"},
        },
        "required": ["background", "color", "brightness", "overlays",
                     "new_background", "new_overlay", "note"],
    }


def _about(item: dict) -> str:
    return f" — {item['about']}" if item.get("about") else ""


def _system() -> str:
    """The menu plus what this physical panel is actually like. The registry is
    rendered in, so a new background is described to the model automatically."""
    backgrounds = "\n".join(
        f"  {b['emoji'] or ' '} {b['name']}{_about(b)}" for b in list_backgrounds()
    )
    overlays = "\n".join(
        f"  {o['emoji'] or ' '} {o['name']}{_about(o)}  (tunable: {', '.join(o['params']) or 'nothing'})"
        for o in list_overlays()
    )
    return f"""You dress a 128x64 RGB LED matrix — a bedside panel, read from across a room.

Pick ONE background and any number of overlays from this menu. When nothing on
it fits, you can have something new made instead.

backgrounds:
{backgrounds}
  🎨 color   a solid fill of any colour you choose

overlays (drawn on top, in the order you list them):
{overlays}

What this panel is actually like:
- It is a grid of physical LEDs, not a screen. Saturated, bright colours read
  well; dark or desaturated ones just look muddy.
- Text vanishes without hard contrast. Over a busy animated background, prefer
  white or one very bright colour.
- x and y are 0..100, a percentage of the panel, and name the CENTRE of the
  overlay: x=50 y=50 is dead centre, x=0 the left edge, y=0 the top. It is the
  same for every overlay and font, and the panel keeps text on screen at the
  edges.
- brightness is 1..100 and should stay modest: 15-40 in a dark room, up to 70
  in daylight. Animated backgrounds want the lower end.

Making something new:
- Use what's on the menu when it fits. "snow", "something festive" or "space"
  are already there. Only an exact subject that isn't, or words like "make",
  "create", "new" or "design", call for a new one.
- new_background: for a subject the menu doesn't have. Describe it in `brief`.
  Describe bright things on a black background, not a filled-in scene ("a goldfish
  and bubbles on black", not "a deep blue sea"), unless they ask for it filled.
  It is a STILL picture unless they ask for movement in their own words
  ("animated", "moving", "swimming across", "flickering"): then copy those words
  into `movement_words`. A subject that could move is not a request for it: for "a
  goldfish", "a campfire" or "a thunderstorm" `movement_words` is null and the
  brief describes a picture, with no swimming, flickering or flashing in it.
  Never a dark silhouette against a coloured sky: the subject is what's lit, in
  its own bright colours (a city is its glowing windows, a palm is vivid green).
  It takes a moment to make and then replaces the background by itself, so set
  `background` to "black"; any overlays you list go on top of it. Words and
  clocks are overlays: never ask for them in a brief.
- new_overlay: ONLY to keep a piece of text or a clock style for later ("save a
  good night banner"). It is shown right away; don't also list it in `overlays`.
  To show some words once, use the "message" overlay instead.
- Otherwise both are null.

Rules:
- "the weather" means both the "weather" and "forecast" overlays.
- The "flights" background fills the panel with text, so add no overlays to it
  unless asked.
- An overlay with a `content` param is one you write the words for — put the
  user's message in it verbatim, and don't invent one they didn't ask for.
- You are told what is on the panel now. When the request only adds, removes or
  changes one part ("add a clock", "make the clock red", "save a banner"), repeat
  the rest as it is, with null params. Otherwise start fresh.
- Set a param only when the request implies it. Leave the others null and the
  panel keeps its current, hand-tuned value.
- "off", "dark", or "nothing" means the "black" background with no overlays.
- `note` is one short lowercase line shown in the app — what you picked, in a
  few words, no trailing punctuation.
"""


# --- the call ---------------------------------------------------------------


def plan_scene(prompt: str, playing: dict | None = None) -> dict:
    """Ask for a scene. `playing` is the selection on the panel now, so "add a
    clock" can keep the rest. Returns a body `/api/scene` accepts, plus `note`,
    `new_background` and `new_overlay`. Raises AiError for anything that went
    wrong."""
    if playing:
        names = ", ".join(o["name"] for o in playing["overlays"]) or "none"
        now = f"background {playing['background']}, overlays: {names}"
    else:
        now = "nothing, it is off"
    return llm.ask_json(_system(), f"On the panel now: {now}\n\nRequest: {prompt}",
                        lambda plan: _to_request(plan, prompt), schema=_schema())


# --- model output -> an /api/scene body -------------------------------------


def _hex_to_rgb(value: str) -> list[int] | None:
    text = value.strip().lstrip("#")
    if len(text) != 6:
        return None
    try:
        return [int(text[i:i + 2], 16) for i in (0, 2, 4)]
    except ValueError:
        return None


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _name_and_emoji(raw: dict, what: str) -> dict:
    name = raw.get("name")
    if not isinstance(name, str) or not any(c.isalnum() for c in name):
        raise ValueError(f"{what} needs a name")
    emoji = raw.get("emoji")
    return {"name": name, "emoji": emoji[:8] if isinstance(emoji, str) and emoji else "✨"}


def _asks_to_move(words, prompt: str) -> bool:
    """Checked against the request, since a model will happily decide that any fish
    swims: the words must really be there."""
    if not isinstance(words, str):
        return False
    said = " ".join(re.findall(r"\w+", words.lower()))
    return bool(said) and f" {said} " in f" {' '.join(re.findall(r'\w+', prompt.lower()))} "


def _new_background(raw, prompt: str) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("new_background must be an object or null")
    brief = raw.get("brief")
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("new_background needs a brief")
    return {**_name_and_emoji(raw, "new_background"), "brief": brief.strip()[:1000],
            "moving": _asks_to_move(raw.get("movement_words"), prompt)}


def _new_overlay(raw) -> dict | None:
    """The model's description -> a layer we build, every field bounded."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("new_overlay must be an object or null")
    kind = raw.get("kind")
    if kind not in ("text", "scroll", "clock"):
        raise ValueError('new_overlay.kind must be "text", "scroll" or "clock"')
    font = raw.get("font") if raw.get("font") in FONTS else "7x13"
    color = raw.get("color")
    layer: dict = {"type": kind, "font": font, "anchor": "center",
                   "color": (_hex_to_rgb(color) if isinstance(color, str) else None)
                   or [255, 255, 255]}
    x, y = _pct_to_px(raw.get("x"), W), _pct_to_px(raw.get("y"), H)
    layer["y"] = H // 2 if y is None else y
    if kind == "clock":
        layer["format"] = CLOCK_FORMATS.get(raw.get("clock_format"), "%-I:%M")
    else:
        words = raw.get("content")
        content = _clean_text(words, 256).strip() if isinstance(words, str) else ""
        if not content:
            raise ValueError("new_overlay needs its words in content")
        layer["content"] = content
        if len(content) * int(font.split("x")[0]) > W:
            kind = layer["type"] = "scroll"     # too wide to sit still
    if kind == "scroll":
        speed = raw.get("scroll_speed")
        layer["speed_px_s"] = _clamp(speed, 10, 80) if _is_int(speed) else 25
        layer["direction"] = "left"
    else:
        layer["x"] = W // 2 if x is None else x
    return {**_name_and_emoji(raw, "new_overlay"), "layer": layer}


def _to_request(plan: dict, prompt: str) -> dict:
    """Normalize the model's plan into the body the buttons already send.

    Nulls are dropped (= don't touch), hex becomes [r,g,b], and numbers are
    clamped to each param's declared range — the schema can't express bounds,
    so we do it here rather than let one bad coordinate sink the whole scene.
    Raises ValueError, with a reason the model can act on, for what can't be
    repaired.
    """
    new_background = _new_background(plan.get("new_background"), prompt)
    new_overlay = _new_overlay(plan.get("new_overlay"))
    background = plan.get("background")
    if new_background:
        background = "black"        # a stand-in; the made one replaces it
    elif background not in [b["name"] for b in list_backgrounds()] + ["color"]:
        raise ValueError(f"there is no background called {background!r}")
    specs = {o["name"]: o["params"] for o in list_overlays()}

    overlays = []
    listed = plan.get("overlays") or []
    if not isinstance(listed, list):
        raise ValueError("overlays must be a list")
    for item in listed:
        name = item.get("name") if isinstance(item, dict) else item
        if not isinstance(name, str) or name not in specs:
            raise ValueError(f"there is no overlay called {name!r}")
        if any(o["name"] == name for o in overlays):
            continue
        given = item.get("params") if isinstance(item, dict) else None
        params: dict = {}
        for key, raw in (given if isinstance(given, dict) else {}).items():
            spec = specs[name].get(key)
            if raw is None or spec is None:
                continue
            if spec["type"] == "text":
                if isinstance(raw, str) and raw.strip():
                    params[key] = raw[:spec["max_length"]]
            elif spec["type"] == "color":
                rgb = _hex_to_rgb(raw) if isinstance(raw, str) else None
                if rgb:
                    params[key] = rgb
            elif spec["type"] == "font":
                if raw in spec["options"]:
                    params[key] = raw
            elif _is_int(raw):
                params[key] = _clamp(raw, spec["min"], spec["max"])
        overlays.append({"name": name, "params": params})

    request: dict = {
        "background": background,
        "overlays": overlays[:MAX_LAYERS - 2],      # room for the background and a new overlay
        "note": str(plan.get("note") or "").strip()[:120],
        "new_background": new_background,
        "new_overlay": new_overlay,
    }
    if _is_int(plan.get("brightness")):
        request["brightness"] = _clamp(plan["brightness"], 1, 100)
    if isinstance(plan.get("color"), str):
        rgb = _hex_to_rgb(plan["color"])
        if rgb:
            request["color"] = rgb
    if request["background"] == "color" and not request.get("color"):
        request["color"] = [255, 255, 255]  # a colour scene with no colour is just off
    return request
