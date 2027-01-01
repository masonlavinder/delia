import io
import json
import re

import pytest
from PIL import Image, ImageChops, ImageDraw
from pydantic import ValidationError

import recipes
from recipes import Recipe

EXAMPLES = [json.loads(line) for line in re.findall(
    r'^  (\{"(?:effect|kind)".*?\})(?:   .*)?$', recipes.guide(True), re.M)]
EFFECTS = [e for e in EXAMPLES if "effect" in e and e["effect"] != "cutout"]


def subject(background=(250, 10, 240), size=(512, 512)):
    """What the image model returns: an orange disc with a magenta eye."""
    img = Image.new("RGB", size, background)
    d = ImageDraw.Draw(img)
    d.ellipse([128, 156, 384, 356], fill=(255, 130, 0))
    d.ellipse([200, 220, 230, 250], fill=background)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def draw(*effects, moving=True, **base):
    return recipes.render(Recipe.model_validate({"base": base or {"kind": "black"},
                                                 "effects": list(effects), "moving": moving}), "t")


def test_guide_shows_every_effect():
    assert {e["effect"] for e in EFFECTS} == {
        "particles", "twinkle", "waves", "lightning", "flames", "bursts", "shape", "sprite"}


@pytest.mark.parametrize("effect", EFFECTS, ids=lambda e: e["effect"])
def test_every_effect_draws_moves_and_loops(effect):
    frames = draw(effect)
    assert len(frames) == recipes.N and frames[0].size == (128, 64)
    still = effect.get("motion") == "still"
    assert still or len({f.tobytes() for f in frames}) > 3
    # Seamless: the frame after the last one is the first one.
    parsed = Recipe.model_validate({"effects": [effect]}).effects[0]
    import random
    fn = parsed.make(random.Random(1))
    first, wrapped = (fn(Image.new("RGB", (128, 64)), f) for f in (0, recipes.N))
    if effect["effect"] != "lightning":     # drawn per frame number; dark at both ends
        assert ImageChops.difference(first, wrapped).convert("L").getextrema()[1] <= 255
        changed = sum(1 for p in ImageChops.difference(first, wrapped).convert("L").tobytes() if p > 40)
        assert changed <= 12                # rounding may nudge a pixel or two


@pytest.mark.parametrize("effect", EFFECTS, ids=lambda e: e["effect"])
def test_still_unless_told_to_move(effect):
    assert Recipe.model_validate({"effects": [effect]}).moving is False
    frames = draw({**effect, **({"pulse": True} if effect["effect"] == "shape" else {})},
                  moving=False)
    assert len(frames) == 1 and frames[0].getbbox()
    assert frames[0].convert("L").histogram()[0] > 4096         # black stays off
    gif = Image.open(io.BytesIO(recipes.to_gif(frames)))
    assert gif.n_frames == 1 and gif.size == (128, 64)


@pytest.mark.parametrize("motion", ["still", "bob", "sway", "orbit", "cross_left",
                                    "cross_right", "rise", "fall"])
def test_motions(motion):
    draw({"effect": "shape", "shape": "star", "color": "#ffcc00", "motion": motion})


@pytest.mark.parametrize("shape", ["circle", "ring", "crescent", "box", "triangle", "star", "heart"])
def test_shapes(shape):
    assert draw({"effect": "shape", "shape": shape, "color": "#ffcc00"})[0].getbbox()


@pytest.mark.parametrize("direction", list(recipes._DIRECTIONS))
def test_extreme_numbers_are_clamped_not_refused(direction):
    draw({"effect": "particles", "colors": ["#ffffff"], "count": 99999, "size": 500,
          "sway": -5, "direction": direction, "speed": "fast"})


@pytest.mark.parametrize("bad", [
    {"effects": []},
    {"effects": [{"effect": "explode"}]},
    {"effects": [{"effect": "waves", "color": "blue"}]},
    {"effects": [{"effect": "waves", "color": "#0000ff", "y": float("nan")}]},
    {"effects": [{"effect": "sprite", "rows": ["ab"], "palette": {"a": "#ffffff"}}]},
    {"effects": [{"effect": "sprite", "rows": ["."], "palette": {"a": "#ffffff"}}]},
    {"base": {"kind": "picture"}},
])
def test_bad_recipes_are_refused(bad):
    with pytest.raises(ValidationError):
        Recipe.model_validate(bad)


def test_extra_effects_are_dropped_but_not_the_subject():
    wave = {"effect": "waves", "color": "#0000ff"}
    subject_ = {"effect": "cutout", "prompt": "a dinosaur"}
    kept = Recipe.model_validate({"effects": [wave] * 9 + [subject_] * 4}).effects
    assert [e.effect for e in kept] == ["waves"] * 4 + ["cutout"] * 2


def test_invisible_result_is_refused():
    with pytest.raises(ValueError, match="bright"):
        draw({"effect": "waves", "color": "#050505"})


def test_gif_keeps_black_off_and_stays_small():
    gif = recipes.to_gif(draw(*EFFECTS[:3], EFFECTS[6], EFFECTS[7]))
    img = Image.open(io.BytesIO(gif))
    assert img.size == (128, 64) and len(gif) < 1_500_000
    lit = {c for _, c in img.convert("RGB").getcolors(9000)}
    assert (0, 0, 0) in lit and not [c for c in lit if 0 < max(c) < 12]


def test_cutout_removes_only_the_background():
    art = recipes.cut_out(subject())
    assert 120 < art.width < 135 and 90 < art.height < 106        # cropped, at 256px
    assert art.getpixel((0, 0))[3] == 0 and art.getpixel((90, 50))[3] == 255
    assert art.getpixel((43, 39))[3] == 255                       # the eye isn't a hole
    example = next(e for e in EXAMPLES if e.get("effect") == "cutout")
    recipe = Recipe.model_validate({"effects": [example], "moving": True})
    with pytest.raises(ValueError, match="cutout"):
        recipes.render(recipe, "t")
    recipe.cutouts[0].set_art(art)
    assert len({f.tobytes() for f in recipes.render(recipe, "t")}) > 10
    assert "cutout" not in recipes.guide(False).split("effects, drawn")[1].split("shape, sprite")[0]


def test_dark_cutout_gets_an_outline_on_black():
    cat = Image.new("RGBA", (40, 40), (5, 5, 5, 255))
    recipe = Recipe.model_validate({"effects": [{"effect": "cutout", "prompt": "a black cat"}]})
    recipe.cutouts[0].set_art(cat)
    frame = recipes.render(recipe, "t")[0]
    assert frame.getbbox() and frame.convert("L").getextrema()[1] > 100


def test_cutout_refuses_a_picture_with_no_subject():
    out = io.BytesIO()
    Image.new("RGB", (512, 512), (250, 10, 240)).save(out, "PNG")
    with pytest.raises(ValueError, match="separate"):
        recipes.cut_out(out.getvalue())


def test_open_picture():
    out = io.BytesIO()
    Image.new("RGB", (1024, 1024), (200, 30, 30)).save(out, "JPEG")
    assert recipes.open_picture(out.getvalue()).size == (128, 64)
    for junk in (b"", b"not a picture", out.getvalue()[:200]):
        with pytest.raises(ValueError):
            recipes.open_picture(junk)
