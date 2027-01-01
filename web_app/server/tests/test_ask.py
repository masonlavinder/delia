"""The ask box end to end, with a fake model and a fake panel that runs the
daemon's real validation."""
import base64
import io
import json
import time

import pytest
from PIL import Image

import library
import llm
import maker
import recipes
import scenes
import server
from panel.backends.mock import MockBackend
from panel.renderer import Renderer
from panel.schema import PANEL_CAPABILITIES, validate_scene

RECIPE = {"base": {"kind": "black"}, "brightness": 30, "effects": [
    {"effect": "particles", "shape": "streak", "colors": ["#5090ff"], "speed": "fast"},
    {"effect": "lightning", "strikes": 2}]}


def pick(**over):
    return {"background": "snow", "color": None, "brightness": None, "overlays": [],
            "new_background": None, "new_overlay": None, "note": "ok", **over}


STORM = {"name": "Thunder Storm!", "emoji": "⛈️", "brief": "rain and lightning"}


class Panel:
    """Validates and renders like the daemon does."""
    def __init__(self):
        self.scene = None

    def set_scene(self, doc):
        scene = validate_scene(doc, PANEL_CAPABILITIES)
        assets = str(server.CLIENT_DIST.parents[2] / "matrix" / "assets")
        Renderer(MockBackend(), PANEL_CAPABILITIES, assets_dir=assets,
                 library_dir=str(library._root() / "assets")).prepare(scene)
        self.scene = scene
        return {"ok": True, "scene": scene.name}

    def get_state(self):
        return {"ok": True, "scene": self.scene.name if self.scene else None}

    def clear(self):
        self.scene = None


@pytest.fixture
def panel(monkeypatch):
    panel = Panel()
    monkeypatch.setattr(server, "client", panel)
    monkeypatch.setattr(maker, "_job", None)
    server._last_request.clear()
    return panel


@pytest.fixture
def web(panel):
    return server.app.test_client()


@pytest.fixture
def model(monkeypatch):
    """Queue replies with model(reply, ...). A callable reply is called first."""
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")
    replies, asked = [], []

    def fake(system, prompt, schema, max_tokens, think):
        asked.append((system, prompt))
        reply = replies.pop(0)
        reply = reply() if callable(reply) else reply
        return reply if isinstance(reply, str) else json.dumps(reply)

    monkeypatch.setattr(llm, "_ask_cloudflare", fake)

    def queue(*more):
        replies.extend(more)
        return asked
    return queue


def ask(web, prompt="x"):
    return web.post("/api/ai/scene", json={"prompt": prompt})


def wait():
    for _ in range(500):
        if maker.job()["state"] != "making":
            return maker.job()
        time.sleep(0.02)
    raise AssertionError("job never finished")


def names(web, route="backgrounds"):
    return {b["name"]: b["made"] for b in web.get(f"/api/{route}").json[route]}


def test_disabled_without_credentials(web):
    assert web.get("/api/ai").json == {"enabled": False, "model": None}
    assert ask(web).status_code == 503


def test_provider_choice(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert llm.provider() == "anthropic" and not llm.can_draw_pictures()
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    assert llm.provider() == "anthropic"            # half a credential isn't one
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    assert llm.provider() == "cloudflare" and llm.model() == llm.CF_MODEL
    monkeypatch.setenv("PANEL_AI_PROVIDER", "anthropic")
    assert llm.provider() == "anthropic"


def test_picks_from_the_shelf(web, panel, model):
    model(pick(overlays=[{"name": "clock", "params": {"color": "#ff0000", "x": 900, "font": None}}],
               brightness=500))
    res = ask(web)
    assert res.status_code == 200 and res.json["background"] == "snow"
    assert res.json["overlays"] == [{"name": "clock", "params": {"color": [255, 0, 0], "x": 100}}]
    assert panel.scene.name == "snow-clock" and panel.scene.brightness == 100
    assert maker.job() is None


def test_bad_reply_gets_one_retry_with_the_reason(web, panel, model):
    asked = model(pick(background="lava"), "Sure!\n```json\n" + json.dumps(pick()) + "\n```")
    assert ask(web).status_code == 200
    assert "no background called 'lava'" in asked[1][1]
    model("nope", "still nope")
    res = ask(web)
    assert res.status_code == 503 and "rewording" in res.json["error"]


def test_makes_keeps_shows_and_deletes_a_background(web, panel, model):
    asked = model(pick(new_background=STORM, overlays=[{"name": "clock", "params": {}}]), RECIPE)
    res = ask(web)
    assert res.status_code == 202 and res.json["job"]["name"] == "thunder_storm"
    assert wait() == {"id": maker._seq, "name": "thunder_storm", "emoji": "⛈️",
                      "state": "done", "shown": True, "error": None}
    assert "rain and lightning" in asked[1][1]
    assert panel.scene.name == "thunder_storm-clock" and panel.scene.brightness == 30
    assert names(web)["thunder_storm"] is True and names(web)["snow"] is False
    # Later prompts can pick it.
    asked = model(pick(background="thunder_storm"))
    assert ask(web).status_code == 200 and "thunder_storm" in asked[2][0]
    # Deleting what's playing takes it off the panel, and its file with it.
    assert web.delete("/api/library/thunder_storm").status_code == 200
    assert panel.scene.name == "black" and "thunder_storm" not in names(web)
    assert not list((library._root() / "assets").iterdir())


def test_changing_the_scene_meanwhile_wins(web, panel, model):
    def tap_then_answer():
        assert web.post("/api/scene", json={"background": "aurora"}).status_code == 200
        return RECIPE
    model(pick(new_background=STORM), tap_then_answer)
    ask(web)
    job = wait()
    assert job["state"] == "done" and job["shown"] is False
    assert panel.scene.name == "aurora" and "thunder_storm" in names(web)


def test_off_meanwhile_stays_off(web, panel, model):
    model(pick(new_background=STORM), lambda: web.post("/api/off") and RECIPE)
    ask(web)
    assert wait()["shown"] is False and panel.scene is None


def test_picture_background(web, panel, model, monkeypatch):
    out = io.BytesIO()
    Image.new("RGB", (1024, 512), (240, 120, 40)).save(out, "JPEG")
    sent = {}

    def post(path, **kwargs):
        sent.update(path=path, **kwargs)
        return {"result": {"image": base64.b64encode(out.getvalue()).decode()}}
    monkeypatch.setattr(llm, "_cf_post", post)
    model(pick(new_background=STORM),
          {"base": {"kind": "picture", "prompt": "a sunset"}, "effects": []})
    ask(web)
    assert wait()["shown"] is True
    assert sent["files"]["prompt"] == (None, "a sunset") and "flux" in sent["path"]


def test_cutout_background_retries_a_bad_drawing(web, panel, model, monkeypatch):
    from test_recipes import subject
    blank = io.BytesIO()
    Image.new("RGB", (512, 512), (255, 0, 255)).save(blank, "PNG")
    drawn = [blank.getvalue(), subject()]
    monkeypatch.setattr(llm, "draw_picture", lambda *a: drawn.pop(0))
    monkeypatch.setattr(llm, "facing", lambda png: "left")
    flips, mirror = [], maker.ImageOps.mirror
    monkeypatch.setattr(maker.ImageOps, "mirror", lambda art: flips.append(1) or mirror(art))
    model(pick(new_background={**STORM, "movement_words": "rolling in"}), {"effects": [
        {"effect": "cutout", "prompt": "a fish", "size": 30, "motion": "cross_right"}]})
    ask(web, "make a storm rolling in")
    assert wait()["state"] == "done" and not drawn and flips == [1]
    assert panel.scene.name == "thunder_storm"


def test_model_knows_whats_playing_and_untouched_params_survive(web, panel, model):
    web.post("/api/scene", json={"background": "aurora", "overlays": [
        {"name": "clock", "params": {"color": [255, 0, 0]}}]})
    asked = model(pick(background="aurora", overlays=[
        {"name": "clock", "params": {"color": None, "y": 10}}, {"name": "date", "params": {}}]))
    res = ask(web, "add the date")
    assert "background aurora, overlays: clock" in asked[0][1]
    assert res.json["overlays"][0]["params"] == {"color": [255, 0, 0], "y": 10}


def test_failed_job_says_why_and_leaves_the_panel(web, panel, model):
    model(pick(new_background=STORM), {"effects": []}, {"effects": []})
    ask(web)
    job = wait()
    assert job["state"] == "failed" and job["error"] and panel.scene is None
    assert web.get("/api/backgrounds").json["job"] == job


def test_one_at_a_time_and_a_daily_limit(web, panel, model, monkeypatch):
    def second_ask():
        res = ask(web)
        assert res.status_code == 429 and "still making" in res.json["error"]
        return RECIPE
    model(pick(new_background=STORM), second_ask, pick(new_background=STORM))
    ask(web)
    assert wait()["state"] == "done"
    monkeypatch.setattr(maker, "DAILY", 1)
    web.delete("/api/library/thunder_storm")        # deleting doesn't refund
    model(pick(new_background=STORM))
    res = ask(web)
    assert res.status_code == 429 and "midnight" in res.json["error"]


OVERLAY = {"name": "good night", "emoji": "🌙", "kind": "text", "content": "good night",
           "clock_format": "24 hour", "font": "7x13", "color": "#ffaa00", "x": 50, "y": 50,
           "scroll_speed": 25}


def test_new_overlay_is_shown_kept_and_tunable(web, panel, model):
    model(pick(new_overlay=OVERLAY))
    res = ask(web)
    assert res.status_code == 200 and res.json["overlays"][-1]["name"] == "good_night"
    assert panel.scene.name == "snow-good_night"
    made = next(o for o in web.get("/api/overlays").json["overlays"] if o["name"] == "good_night")
    assert made["made"] and set(made["params"]) == {"content", "color", "font", "x", "y"}
    assert web.delete("/api/library/good_night").status_code == 200
    assert panel.scene.name == "snow"


@pytest.mark.parametrize("change", [
    {"content": "a line much too long to stand still on this panel"},
    {"kind": "scroll", "scroll_speed": 9000}, {"kind": "clock", "clock_format": "nonsense"},
    {"font": "comic", "color": "red", "x": None, "y": -40}])
def test_odd_overlays_still_validate(web, panel, model, change):
    model(pick(new_overlay={**OVERLAY, **change}))
    assert ask(web).status_code == 200


def test_names_never_collide_or_escape(web):
    taken = scenes.reserved_names()
    assert library.free_name("Snow", taken) == "snow_2"
    assert library.free_name("color", taken) == "color_2"
    assert library.free_name("../../etc/passwd", taken) == "etc_passwd"
    assert library.free_name("日本", taken) == "scene"
    assert len(library.free_name("x" * 99, taken)) == 24
    assert web.delete("/api/library/snow").status_code == 404   # built-ins are safe
    assert web.delete("/api/library/..%2Findex").status_code in (404, 405)


def test_damaged_index_keeps_builtins_and_is_not_overwritten(web):
    library._index().parent.mkdir(parents=True)
    library._index().write_text("{oops")
    assert "snow" in names(web)
    with pytest.raises(library.LibraryError, match="damaged"):
        library.add_overlay("hi", emoji=None, layer={})
    assert library._index().read_text() == "{oops"


def test_too_many_overlays_is_a_clear_error(web, panel):
    for i in range(12):
        library.add_overlay(f"o{i}", emoji=None, layer={
            "type": "text", "content": "x", "color": [255, 0, 0], "anchor": "center", "x": 9, "y": 9})
    res = web.post("/api/scene", json={"background": "snow", "overlays": [f"o{i}" for i in range(12)]})
    assert res.status_code == 400 and "too many overlays" in res.json["error"]


def test_cloudflare_errors_hide_credentials(monkeypatch):
    import requests
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-secret")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-secret")

    def boom(url, **kwargs):
        raise requests.ConnectionError(f"failed {url}")
    monkeypatch.setattr(requests, "post", boom)
    with pytest.raises(llm.AiError) as caught:
        llm.ask_json("s", "p", dict)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("words, frames", [
    (None, 1), ("", 1), (True, 1), ("flashing", 1), ("storm roll", 1), ("Rolling in!", recipes.N)])
def test_new_backgrounds_move_only_when_asked(web, panel, model, words, frames):
    """Whatever the designer answers: it says moving here, every time."""
    told = model(pick(new_background={**STORM, "movement_words": words}), {**RECIPE, "moving": True})
    job = ask(web, "make a storm rolling in").json["job"]
    assert wait()["state"] == "done"
    assert ("STILL picture" in told[1][0]) == (frames == 1)
    with Image.open(library._root() / "assets" / f"gen_{job['name']}.gif") as gif:
        assert gif.n_frames == frames
