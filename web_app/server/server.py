#!/usr/bin/env python3
"""Web control server — talks to the panel renderer daemon over its Unix socket.

Performs NO privileged operation: it starts no other program, no sudo. Switching a scene is a
single JSON message to the daemon, which validates and renders it. The daemon is
the trust boundary; this process only needs `panel` group membership to reach the
socket.

Serves two things:
  * `/api/*`     — the JSON control API consumed by the React client
  * everything else — the built client from `web_app/client/dist`

`/api/ai/scene` turns a typed sentence into a scene (see ai.py), and can start
making a new background when nothing on the shelf fits (maker.py). It is a
front-end to the same compose() path as the buttons, not a second way in — and
it is optional: with no AI credentials it reports disabled.

The client is a Vite/React app built ahead of time on a dev machine (the Pi 3 A+
has 512 MB — see web_app/README.md). Same origin, so no CORS.

Run:   python3 server/server.py     (or the panel-api systemd unit)
Open:  http://delia.local:8080
"""
import os
import threading
import time
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory

# The panel package is installed system-wide; the client is pure Python (no GPIO).
from panel.client import PanelClient

import ai
import library
import llm
import maker
from scenes import (all_overlays, compose, list_backgrounds, list_overlays,
                    norm_overlays, refresh_every, fetch_live, reserved_names)

CLIENT_DIST = Path(__file__).resolve().parent.parent / "client" / "dist"

client = PanelClient(sock_path=os.environ.get("PANEL_SOCK", "/run/panel/panel.sock"))

app = Flask(__name__, static_folder=str(CLIENT_DIST), static_url_path="")

# The last scene inputs we applied. The live refresher re-composes from THIS
# (not the scene name) so the user's per-overlay params — color, font, position —
# survive a refresh. Cleared on /api/off.
_last_request: dict = {}
_last_sent: dict | None = None     # the document those made, to skip sending it twice
# Counts every change someone made to the scene. A background that took a while
# to make only goes up if this hasn't moved since it was asked for.
_changes = 0
_scene_lock = threading.Lock()


# Set when the scene changes, so that live data is fetched right away.
_wake = threading.Event()


def _refresh_once() -> None:
    """Rebuild the playing scene with fresh data, and send it if that changed it."""
    global _last_sent
    seen, req = _changes, dict(_last_request)
    if not req or refresh_every(req["background"], req["overlays"]) is None:
        return
    fetch_live(req["background"])
    scene = compose(**req)
    with _scene_lock:
        # Someone may have changed the scene while that was fetched.
        if seen == _changes and scene != _last_sent and client.set_scene(scene).get("ok"):
            _last_sent = scene


def _refresh_loop() -> None:
    while True:
        req = dict(_last_request)
        every = refresh_every(req["background"], req["overlays"]) if req else None
        _wake.wait(every)       # None waits until something changes
        _wake.clear()
        try:
            _refresh_once()
        except Exception as exc:    # daemon or network trouble -> next time
            app.logger.warning("live refresh failed: %s", type(exc).__name__)
            time.sleep(1)


# ---------------------------------------------------------------- control API

def _current_scene():
    try:
        state = client.get_state()
        return state.get("scene") if state.get("ok") else None
    except OSError:
        return None  # daemon down -> report nothing playing


def _apply(background, overlays, brightness=None, color=None,
           only_if: int | None = None) -> tuple[dict, int]:
    """Compose, send, remember. The single write path — a button tap and an AI
    request both land here, so neither can skip validation or the bookkeeping
    the live refresher depends on. With `only_if`, does nothing unless the
    scene is still at that change count."""
    global _changes, _last_sent
    try:
        scene = compose(background, overlays, brightness=brightness, color=color)
    except (KeyError, ValueError) as exc:
        return {"ok": False, "error": str(exc.args[0])}, 400
    with _scene_lock:       # not held while composing, which may fetch the weather
        if only_if is not None and only_if != _changes:
            return {"ok": False, "error": "the scene changed meanwhile"}, 409
        try:
            result = client.set_scene(scene)
        except OSError as exc:
            return {"ok": False, "error": f"renderer unreachable: {exc}"}, 503
        if result.get("ok"):
            _changes += 1
            _last_sent = scene
            # Remember exactly what we applied so the live refresher can rebuild it.
            _last_request.clear()
            _last_request.update(background=background, overlays=overlays,
                                 brightness=brightness, color=color)
            _wake.set()
    return result, (200 if result.get("ok") else 400)


def _selection() -> dict | None:
    """What the last applied scene was made of, overlay params included. The
    daemon only knows the composed scene NAME; this is the rest, so a client
    that reloads (or a second phone) picks up the overlays as they are — and a
    background change then carries them over instead of resetting them."""
    if not _last_request:
        return None
    return {"background": _last_request["background"],
            "overlays": [{"name": n, "params": p}
                         for n, p in norm_overlays(_last_request.get("overlays"))],
            "color": _last_request.get("color")}


@app.get("/api/backgrounds")
def api_backgrounds():
    current = _current_scene()
    # Only vouch for the remembered selection while it's still what's playing
    # (the daemon may have been restarted or cleared behind our back).
    sel = _selection()
    if sel is None or current is None:
        sel = None
    return jsonify(backgrounds=list_backgrounds(), current=current, selection=sel,
                   job=maker.job())


@app.get("/api/overlays")
def api_overlays():
    return jsonify(overlays=list_overlays())


@app.get("/api/scenes")
def api_scenes():
    # Back-compat alias: older clients treat each background as a tappable "scene".
    return jsonify(scenes=list_backgrounds(), current=_current_scene())


@app.post("/api/scene")
def api_scene():
    """Set a scene = a background + optional overlays.

    Body: {"background": "plasma", "overlays": ["clock"]}
    ({"name": "plasma"} is still accepted and means the background alone.)
    """
    body = request.get_json(silent=True) or {}
    background = body.get("background") or body.get("name")
    overlays = body.get("overlays") or []
    if not background:
        return jsonify(ok=False, error="background required"), 400
    if not isinstance(overlays, list):
        return jsonify(ok=False, error="overlays must be a list"), 400
    payload, status = _apply(background, overlays,
                             body.get("brightness"), body.get("color"))
    return jsonify(payload), status


@app.post("/api/brightness")
def api_brightness():
    """Set the panel brightness live (1-100). The client also rides brightness
    along in scene compositions so it persists across scene switches."""
    value = (request.get_json(silent=True) or {}).get("value")
    if not isinstance(value, int) or isinstance(value, bool) or not (1 <= value <= 100):
        return jsonify(ok=False, error="value must be an integer 1..100"), 400
    try:
        result = client.set_brightness(value)
    except OSError as exc:
        return jsonify(ok=False, error=str(exc)), 503
    return jsonify(result), (200 if result.get("ok") else 400)


@app.post("/api/off")
def api_off():
    global _changes
    with _scene_lock:
        try:
            client.clear()
        except OSError as exc:
            return jsonify(ok=False, error=str(exc)), 503
        _changes += 1
        _last_request.clear()  # nothing playing -> nothing for the refresher to rebuild
    return jsonify(ok=True)


# ------------------------------------------------------------------- ask ai

@app.get("/api/ai")
def api_ai():
    """Whether the ask-box should exist at all. Fetched once on mount."""
    return jsonify(enabled=ai.enabled(), model=llm.model())


@app.post("/api/ai/scene")
def api_ai_scene():
    """Natural language -> a scene.

    The model chooses from the registry (see ai.py); the choice is applied
    through _apply like any other, and echoed back so the client can show what
    it picked without waiting for the next poll. When it asks for a new
    background instead, the reply carries `job` and the panel is left alone
    until that's made.
    """
    prompt = (request.get_json(silent=True) or {}).get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        return jsonify(ok=False, error="prompt required"), 400
    if len(prompt) > ai.MAX_PROMPT:
        return jsonify(ok=False, error=f"prompt over {ai.MAX_PROMPT} characters"), 400
    seen = _changes     # before the model thinks: a tap during that counts too
    try:
        plan = ai.plan_scene(prompt.strip(), _selection())
        _keep_current(plan)
        new_overlay, new_background = plan.pop("new_overlay"), plan.pop("new_background")
        if new_overlay:
            # A background being made has a name but isn't on the shelf yet.
            making = maker.job()
            taken = reserved_names() | ({making["name"]} if making else set())
            name = library.free_name(new_overlay["name"], taken)
            library.add_overlay(name, emoji=new_overlay["emoji"], layer=new_overlay["layer"])
            plan["overlays"].append({"name": name, "params": {}})
        if new_background:
            job = maker.start(new_background["name"], new_background["emoji"],
                              new_background["brief"], new_background["moving"],
                              lambda made: _show_made(made, plan, seen))
            return jsonify(ok=True, note=plan["note"], job=job), 202
    except maker.Busy as exc:
        return jsonify(ok=False, error=str(exc)), 429
    except (ai.AiError, library.LibraryError) as exc:
        return jsonify(ok=False, error=str(exc)), 503
    payload, status = _apply(plan["background"], plan["overlays"],
                             plan.get("brightness"), plan.get("color"))
    if status == 200:
        payload = {**payload, **plan}  # tell the client what was chosen
    return jsonify(payload), status


def _keep_current(plan: dict) -> None:
    """A param the model left alone keeps the value it has on the panel now, so
    "add a clock" doesn't undo a colour someone picked for the message."""
    current = dict(norm_overlays(_last_request.get("overlays")))
    for overlay in plan["overlays"]:
        overlay["params"] = {**current.get(overlay["name"], {}), **overlay["params"]}


def _show_made(name: str, plan: dict, seen: int) -> bool:
    """Put a just-made background up, with the overlays asked for alongside it —
    minus any deleted while it was being made."""
    overlays = [o for o in plan["overlays"] if o["name"] in all_overlays()]
    _, status = _apply(name, overlays, plan.get("brightness"), only_if=seen)
    return status == 200


@app.delete("/api/library/<name>")
def api_library_delete(name: str):
    """Delete something the ask box made. If it's on the panel, take it off."""
    try:
        if not library.remove(name):
            return jsonify(ok=False, error=f"nothing made here is called {name!r}"), 404
    except library.LibraryError as exc:
        return jsonify(ok=False, error=str(exc)), 503
    playing = dict(_last_request)
    if playing:
        overlays = [{"name": n, "params": p} for n, p in norm_overlays(playing["overlays"])]
        kept = [o for o in overlays if o["name"] != name]
        if playing["background"] == name or kept != overlays:
            background = "black" if playing["background"] == name else playing["background"]
            _apply(background, kept, playing["brightness"], playing["color"])
    return jsonify(ok=True)


# ------------------------------------------------------------- static client

@app.get("/")
def index():
    return _client_index()


@app.errorhandler(404)
def spa_fallback(_exc):
    """Unknown non-API path -> hand back the SPA shell so client routing works."""
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="not found"), 404
    return _client_index()


def _client_index():
    if not (CLIENT_DIST / "index.html").is_file():
        return Response(
            "Client not built.\n\n"
            "  cd web_app/client && pnpm install && pnpm build\n\n"
            f"Expected: {CLIENT_DIST / 'index.html'}\n",
            status=503,
            mimetype="text/plain",
        )
    return send_from_directory(CLIENT_DIST, "index.html")


if __name__ == "__main__":
    threading.Thread(target=_refresh_loop, name="live-refresh", daemon=True).start()
    app.run(host="0.0.0.0", port=8080)
