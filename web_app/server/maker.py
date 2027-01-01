"""Makes a new background from a brief, in the background.

brief -> the model fills in a recipe -> recipes.py draws it -> library.py keeps
it -> the scene goes on the panel, unless someone changed the scene meanwhile.

One job at a time and PANEL_AI_DAILY a day (20 unless set): the site has no
login, so the limit is what stops a stuck phone or a curious guest from running
up the bill. Failed attempts count — they cost the same.
"""
from __future__ import annotations

import io
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

from PIL import Image, ImageOps

import library
import llm
import recipes
import scenes

log = logging.getLogger(__name__)

T = TypeVar("T")

# Reasoning first made designs 5-10x slower and no better when compared.
THINK = os.environ.get("PANEL_AI_THINK", "0") == "1"
DAILY = int(os.environ.get("PANEL_AI_DAILY", "20"))

_lock = threading.Lock()
_job: dict | None = None
_seq = 0


class Busy(RuntimeError):
    """Can't start one now. Message is safe to show."""


def job() -> dict | None:
    """The current or most recent job, for the UI. Forgotten on restart."""
    with _lock:
        return dict(_job) if _job else None


_STILL = """This one is a STILL picture: one frame is drawn and nothing moves. Compose it as a
picture, with every subject placed where it should be seen. Leave out motion, pulse,
speed and travel; rain, flames and the rest are drawn frozen."""
_MOVING = """This one MOVES, as a seamless loop. Move what the brief says moves and keep the
rest still or slow, with something slow behind and something livelier in front."""


def _system(moving: bool) -> str:
    return f"""You design backgrounds for a 128x64 RGB LED matrix, a bedside panel read from
across a room. You answer with one JSON recipe and
nothing else: no explanation, no code fence.

{_MOVING if moving else _STILL}

{recipes.guide(llm.can_draw_pictures())}

What looks good here:
- Bold, saturated, bright colours. Dark or greyish ones look muddy or vanish.
- A few clear things. It is 128 by 64 dots: fine detail is lost.
- BLACK behind everything. Black LEDs are off, so bright things on black look crisp
  and glow; a large area of colour looks flat and floods a dark room with light.
  This goes for the sea, the sky, grass and snow too. Suggest a place with a few
  bright details on black, never by filling it in: the sea is bubbles and a thin
  wave line, a field is a few blades along the bottom edge, a sky is its stars.
- Aim for at least three quarters of the panel black. Only fill it with colour if
  the brief says outright that the whole panel should be filled.
- The subject is the bright part. Never a dark silhouette against a coloured sky,
  even if the brief says so: light the subject up and leave the sky black.
- brightness 20-40 for most scenes, lower when a lot of the panel is lit."""


def _draw(prompt: str, width: int, height: int, use: Callable[[bytes], T]) -> T:
    """Have a picture drawn and run `use` on it. An image model's misses are
    random, so one that can't be used is worth one more go."""
    try:
        return use(llm.draw_picture(prompt, width, height))
    except ValueError as exc:
        log.warning("unusable picture, trying again: %s", exc)
    try:
        return use(llm.draw_picture(prompt, width, height))
    except ValueError as exc:
        raise llm.AiError(f"the picture didn't work out: {exc}") from exc


def _cutout(cutout: recipes.Cutout) -> None:
    """Draw a cutout's subject, turned to face the way it's going."""
    art = _draw(recipes.cutout_prompt(cutout.prompt), 512, 512, recipes.cut_out)
    going = {"cross_left": "left", "cross_right": "right"}.get(cutout.motion)
    if going:
        seen = Image.new("RGB", art.size, (128, 128, 128))
        seen.paste(art, (0, 0), art)
        png = io.BytesIO()
        seen.save(png, "PNG")
        if llm.facing(png.getvalue()) not in (going, None):
            art = ImageOps.mirror(art)
    cutout.set_art(art)


def _design(brief: str, name: str, moving: bool) -> tuple[recipes.Recipe, bytes]:
    def parse(raw: dict) -> tuple[recipes.Recipe, bytes | None]:
        recipe = recipes.Recipe.model_validate(
            # Not the designer's call: it is what the person asked for.
            {**raw, "moving": moving} if isinstance(raw, dict) else raw)
        if not recipe.needs_pictures:
            # Draw now, so "nothing visible" gets the same second try as bad JSON.
            return recipe, recipes.to_gif(recipes.render(recipe, name))
        if not llm.can_draw_pictures():
            raise ValueError("pictures and cutouts are not available here")
        return recipe, None

    recipe, gif = llm.ask_json(_system(moving), f"Make this background: {brief}", parse,
                               max_tokens=6000, think=THINK)
    if gif is None:
        with ThreadPoolExecutor(3) as pool:
            art = [pool.submit(_cutout, c) for c in recipe.cutouts]
            picture = (pool.submit(_draw, recipe.base.prompt, 1024, 512, recipes.open_picture)
                       if recipe.base.kind == "picture" else None)
            for drawn in art:
                drawn.result()      # raises what went wrong, if it did
            try:
                gif = recipes.to_gif(recipes.render(recipe, name, picture and picture.result()))
            except ValueError as exc:
                raise llm.AiError(f"it didn't work out: {exc}") from exc
    return recipe, gif


def start(wanted: str, emoji: str | None, brief: str, moving: bool,
          show: Callable[[str], bool]) -> dict:
    """Begin making a background. `show(name)` puts the result on the panel and
    says whether it did. Returns the job; raises Busy or LibraryError."""
    global _job, _seq
    with _lock:
        if _job and _job["state"] == "making":
            raise Busy(f"still making {_job['name']} — try again when it's done")
        if library.made_today() >= DAILY:
            raise Busy(f"that's {DAILY} new things today — the limit resets at midnight")
        library.count_one()
        _seq += 1
        name = library.free_name(wanted, scenes.reserved_names())
        _job = {"id": _seq, "name": name, "emoji": emoji, "state": "making",
                "shown": False, "error": None}
        started = dict(_job)
    threading.Thread(target=_run, args=(started, brief, moving, show),
                     name="maker", daemon=True).start()
    return started


def _finish(number: int, **changes) -> None:
    with _lock:
        if _job and _job["id"] == number:
            _job.update(changes)


def _run(started: dict, brief: str, moving: bool, show: Callable[[str], bool]) -> None:
    name, number = started["name"], started["id"]
    try:
        recipe, gif = _design(brief, name, moving)
        library.add_background(name, emoji=started["emoji"], gif=gif, fps=recipes.FPS,
                               brightness=recipe.brightness,
                               recipe={"brief": brief, **recipe.model_dump()})
    except (llm.AiError, library.LibraryError) as exc:
        log.warning("couldn't make %s: %s", name, exc)
        _finish(number, state="failed", error=str(exc))
        return
    except Exception:
        log.exception("couldn't make %s", name)
        _finish(number, state="failed", error="something went wrong — see the panel-api log")
        return
    log.info("made %s (%d bytes)", name, len(gif))
    try:
        shown = show(name)
    except Exception:
        log.exception("made %s but couldn't show it", name)
        shown = False
    _finish(number, state="done", shown=shown)
