"""The shelf of things the ask box has made: GIF backgrounds and overlay presets.

Lives in PANEL_LIBRARY_DIR (/var/lib/delia on the Pi, created by panel-api's
StateDirectory=), outside the repo, so a deploy never touches it:

    index.json          every item: its layers, emoji, and the recipe it came from
    assets/gen_*.gif    the backgrounds, which the renderer also reads
    assets/logo_*.gif   airline logos flights.py has downloaded; safe to delete

`scenes.py` merges these with the built-in registry. Names share one namespace
with the built-ins, and a taken name gets a suffix, so nothing here can replace
or hide a built-in. Asset names are derived from our own cleaned name, never
from a caller's path.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import threading
from pathlib import Path

log = logging.getLogger(__name__)

MAX_ITEMS = 200
# No dashes: scene names join their parts with them, and clients split on them.
_NAME = re.compile(r"^[a-z0-9][a-z0-9_]{0,23}$")
_lock = threading.RLock()
_cache: tuple[str, int, dict] | None = None     # (path, mtime_ns, data)


class LibraryError(RuntimeError):
    """The library couldn't be read or changed. Message is safe to show."""


def _root() -> Path:
    return Path(os.environ.get("PANEL_LIBRARY_DIR", "/var/lib/delia"))


def _index() -> Path:
    return _root() / "index.json"


def _empty() -> dict:
    return {"items": {}, "made": {}}


def _load() -> dict:
    global _cache
    with _lock:
        path = _index()
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return _empty()
        if _cache and _cache[:2] == (str(path), stamp):
            return _cache[2]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data["items"], dict) or not isinstance(data["made"], dict):
                raise ValueError("unexpected shape")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Built-ins keep working. _save refuses to write over this file.
            log.error("library index unreadable, ignoring it: %s", exc)
            return {**_empty(), "broken": True}
        _cache = (str(path), stamp, data)
        return data


def _write(path: Path, data: bytes) -> None:
    """Whole file or nothing — the Pi loses power without warning."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _save(data: dict) -> None:
    global _cache
    if data.get("broken"):
        raise LibraryError("the library index is damaged — see the panel-api log")
    try:
        _write(_index(), json.dumps(data, indent=1).encode())
    except OSError as exc:
        raise LibraryError(f"can't write the library: {exc.strerror}") from exc
    _cache = None


def _copy() -> dict:
    data = _load()
    return {**data, "items": dict(data["items"]), "made": dict(data["made"])}


# --- reading ----------------------------------------------------------------


def items(kind: str) -> dict[str, dict]:
    """name -> registry entry, for "background" or "overlay"."""
    return {n: i for n, i in _load()["items"].items() if i.get("kind") == kind}


def clean_name(text: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:24].strip("_")
    return name or "scene"


def free_name(wanted: str, taken: set[str]) -> str:
    """`wanted`, cleaned, with _2, _3… when something already has it."""
    base = clean_name(wanted)
    taken = taken | set(_load()["items"])
    name, n = base, 2
    while name in taken:
        suffix = f"_{n}"
        name, n = base[:24 - len(suffix)] + suffix, n + 1
    return name


# --- the daily allowance ----------------------------------------------------


def _today() -> str:
    return datetime.date.today().isoformat()


def made_today() -> int:
    return _load()["made"].get(_today(), 0)


def count_one() -> None:
    """Record an attempt. Kept on disk, and separate from the items, so neither
    a restart nor a delete hands the allowance back."""
    with _lock:
        data = _copy()
        data["made"] = {_today(): data["made"].get(_today(), 0) + 1}
        _save(data)


# --- changing ---------------------------------------------------------------


def _add(name: str, item: dict) -> None:
    data = _copy()
    if not _NAME.match(name) or name in data["items"]:
        raise LibraryError(f"can't use the name {name!r}")
    if len(data["items"]) >= MAX_ITEMS:
        raise LibraryError(f"the library is full ({MAX_ITEMS} items) — delete some first")
    data["items"][name] = {**item, "created": datetime.datetime.now().isoformat("T", "seconds")}
    _save(data)


def _asset(name: str) -> Path:
    return _root() / "assets" / f"gen_{name}.gif"


def add_background(name: str, *, emoji: str | None, gif: bytes, fps: int,
                   brightness: int, recipe: dict) -> None:
    with _lock:
        if not _NAME.match(name):
            raise LibraryError(f"can't use the name {name!r}")
        try:
            _write(_asset(name), gif)       # before the index, which then points at it
        except OSError as exc:
            raise LibraryError(f"can't write the library: {exc.strerror}") from exc
        try:
            _add(name, {"kind": "background", "emoji": emoji, "brightness": brightness,
                        "recipe": recipe,
                        "layers": [{"type": "gif", "asset_id": f"gen_{name}",
                                    "fit": "cover", "fps": fps}]})
        except LibraryError:
            if name not in _load()["items"]:
                _asset(name).unlink(missing_ok=True)
            raise


def logo(code: str) -> str | None:
    """The asset id of an airline's logo, if we have it."""
    asset = f"logo_{code.lower()}"
    return asset if (_root() / "assets" / f"{asset}.gif").is_file() else None


def add_logo(code: str, gif: bytes) -> None:
    if not re.fullmatch(r"[A-Z0-9]{2}", code):
        raise LibraryError("not an airline code")
    try:
        _write(_root() / "assets" / f"logo_{code.lower()}.gif", gif)
    except OSError as exc:
        raise LibraryError(f"can't write the library: {exc.strerror}") from exc


def add_overlay(name: str, *, emoji: str | None, layer: dict) -> None:
    with _lock:
        _add(name, {"kind": "overlay", "emoji": emoji, "layers": [layer]})


def remove(name: str) -> bool:
    """Delete an item. False when there's no such made item (built-ins included)."""
    with _lock:
        data = _copy()
        if data["items"].pop(name, None) is None:
            return False
        _save(data)
        _asset(name).unlink(missing_ok=True)
        return True
