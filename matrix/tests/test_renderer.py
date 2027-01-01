"""Renderer tests against the mock backend — no GPIO, no fonts on disk."""
import pytest
from PIL import Image

from panel.backends.mock import MockBackend
from panel.renderer import Renderer, fit_image, scroll_x
from panel.schema import Direction, Fit, PANEL_CAPABILITIES, Scene


def renderer(assets_dir="/nonexistent"):
    return Renderer(MockBackend(128, 64), PANEL_CAPABILITIES, assets_dir=assets_dir)


def scene(layers, **kw):
    return Scene.model_validate({"name": "s", "layers": layers, **kw})


def test_solid_fills_whole_panel():
    r = renderer()
    r.set_scene(scene([{"type": "solid", "color": [10, 20, 30]}]))
    r.render_frame(0.0)
    img = r.backend.last_frame
    assert img.getpixel((0, 0)) == (10, 20, 30)
    assert img.getpixel((127, 63)) == (10, 20, 30)


def test_text_draws_blocks_in_color():
    r = renderer()
    r.set_scene(scene([
        {"type": "solid", "color": [0, 0, 0]},
        {"type": "text", "content": "A", "color": [255, 0, 0], "x": 0, "y": 13, "font": "7x13"},
    ]))
    r.render_frame(0.0)
    img = r.backend.last_frame
    assert img.getpixel((3, 6)) == (255, 0, 0)    # inside the 7x13 cell at (0..6, 0..12)
    assert img.getpixel((100, 6)) == (0, 0, 0)    # elsewhere is off


def test_layers_composite_back_to_front():
    r = renderer()
    r.set_scene(scene([
        {"type": "solid", "color": [0, 0, 255]},   # back
        {"type": "solid", "color": [255, 0, 0]},   # front overwrites
    ]))
    r.render_frame(0.0)
    assert r.backend.last_frame.getpixel((10, 10)) == (255, 0, 0)


def test_text_align_right():
    r = renderer()
    r.set_scene(scene([
        {"type": "text", "content": "AB", "color": [0, 255, 0], "align": "right", "y": 13, "font": "7x13"},
    ]))
    r.render_frame(0.0)
    img = r.backend.last_frame
    assert img.getpixel((116, 6)) == (0, 255, 0)   # "AB" is 14px wide -> starts at x=114
    assert img.getpixel((113, 6)) == (0, 0, 0)


def test_clock_renders_nonblank():
    r = renderer()
    r.set_scene(scene([
        {"type": "clock", "format": "%H:%M", "color": [255, 255, 255], "x": 0, "y": 20, "font": "10x20"},
    ]))
    r.render_frame(0.0)
    assert any(p == (255, 255, 255) for p in r.backend.last_frame.getdata())


# --- scroll: pure function of elapsed time ---------------------------------

def test_scroll_x_is_pure_and_periodic():
    assert scroll_x(128, 70, 30, Direction.LEFT, 1.0) == scroll_x(128, 70, 30, Direction.LEFT, 1.0)
    assert scroll_x(128, 70, 30, Direction.LEFT, 0.0) == 128
    period = (128 + 70) / 30.0
    assert scroll_x(128, 70, 30, Direction.LEFT, 0.0) == scroll_x(128, 70, 30, Direction.LEFT, period)


def test_scroll_moves_over_time():
    r = renderer()
    r.set_scene(scene([
        {"type": "scroll", "content": "X", "color": [255, 255, 255], "speed_px_s": 30,
         "direction": "left", "y": 13, "font": "7x13"},
    ]))
    r.render_frame(0.0)          # scene applied here; start = 0
    r.render_frame(0.5)
    f1 = list(r.backend.last_frame.getdata())
    r.render_frame(1.5)
    f2 = list(r.backend.last_frame.getdata())
    assert f1 != f2


# --- image + asset safety --------------------------------------------------

def test_image_layer_renders(tmp_path):
    Image.new("RGB", (20, 20), (0, 255, 0)).save(tmp_path / "logo.png")
    r = renderer(assets_dir=str(tmp_path))
    r.set_scene(scene([{"type": "image", "asset_id": "logo", "x": 0, "y": 0, "fit": "none"}]))
    r.render_frame(0.0)
    assert r.backend.last_frame.getpixel((5, 5)) == (0, 255, 0)


def test_load_asset_refuses_escape(tmp_path):
    # defense in depth: even a traversal id (schema would already reject it) is refused
    r = renderer(assets_dir=str(tmp_path))
    with pytest.raises(FileNotFoundError):
        r._load_asset("../../../etc/passwd", Fit.NONE)


def test_gif_layer_animates(tmp_path):
    frames = [Image.new("RGB", (128, 64), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    frames[0].save(tmp_path / "anim.gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
    r = renderer(assets_dir=str(tmp_path))
    r.set_scene(scene([{"type": "gif", "asset_id": "anim", "fit": "none", "fps": 10}]))
    r.render_frame(0.0)                          # elapsed 0 -> frame 0 (red)
    assert r.backend.last_frame.getpixel((10, 10)) == (255, 0, 0)
    r.render_frame(0.1)                          # 0.1s * 10fps = frame 1 (green)
    assert r.backend.last_frame.getpixel((10, 10)) == (0, 255, 0)


def test_brightness_per_scene_and_restore():
    backend = MockBackend(128, 64)           # default brightness 40
    r = Renderer(backend, PANEL_CAPABILITIES, assets_dir="/nonexistent")
    r.set_scene(Scene.model_validate({"name": "dim", "brightness": 20,
                                      "layers": [{"type": "solid", "color": [1, 1, 1]}]}))
    r.render_frame(0.0)
    assert backend.brightness == 20
    r.set_scene(Scene.model_validate({"name": "norm",
                                      "layers": [{"type": "solid", "color": [1, 1, 1]}]}))
    r.render_frame(1.0)
    assert backend.brightness == 40          # restored to default, not stuck at 20


def test_fit_contain_and_cover():
    img = Image.new("RGB", (200, 50), (255, 0, 0))
    assert fit_image(img, Fit.CONTAIN, 128, 64).size[0] <= 128
    assert fit_image(img, Fit.COVER, 128, 64).size == (128, 64)


# --- anchor: center --------------------------------------------------------

def _lit_box(img, color):
    xs = [x for x in range(img.width) for y in range(img.height) if img.getpixel((x, y)) == color]
    ys = [y for x in range(img.width) for y in range(img.height) if img.getpixel((x, y)) == color]
    return min(xs), max(xs), min(ys), max(ys)


def test_center_anchor_centres_text_on_xy():
    r = renderer()
    r.set_scene(scene([
        {"type": "text", "content": "ABCD", "color": [255, 0, 0], "font": "7x13",
         "anchor": "center", "x": 64, "y": 32},
    ]))
    r.render_frame(0.0)
    x0, x1, _, _ = _lit_box(r.backend.last_frame, (255, 0, 0))
    assert (x0, x1) == (50, 77)          # 28px wide, centred on 64
    # baseline = 32 + 11//2 = 37 -> ascent rows 26..36 straddle 32
    assert r.backend.last_frame.getpixel((60, 26)) == (255, 0, 0)
    assert r.backend.last_frame.getpixel((60, 25)) == (0, 0, 0)


def test_same_center_for_different_fonts():
    centres = []
    for font, content in (("4x6", "AB"), ("10x20", "ABCDEF")):
        r = renderer()
        r.set_scene(scene([
            {"type": "text", "content": content, "color": [255, 255, 255], "font": font,
             "anchor": "center", "x": 40, "y": 20},
        ]))
        r.render_frame(0.0)
        x0, x1, _, _ = _lit_box(r.backend.last_frame, (255, 255, 255))
        centres.append((x0 + x1 + 1) / 2)
    assert centres == [40, 40]


def test_center_anchor_stays_on_panel():
    r = renderer()
    r.set_scene(scene([
        {"type": "clock", "format": "%H:%M", "color": [255, 255, 255], "font": "10x20",
         "anchor": "center", "x": 128, "y": 0},
    ]))
    r.render_frame(0.0)
    x0, x1, y0, _ = _lit_box(r.backend.last_frame, (255, 255, 255))
    assert x1 == 127 and x0 == 78 and y0 == 0


def _gif(path, frames, **kw):
    path.parent.mkdir(exist_ok=True)
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=80, loop=0, **kw)


def test_library_gifs_load_but_never_replace_shipped_ones(tmp_path):
    red, blue = (Image.new("RGB", (128, 64), c) for c in ((255, 0, 0), (0, 0, 255)))
    _gif(tmp_path / "shipped" / "a.gif", [red])
    _gif(tmp_path / "library" / "a.gif", [blue])
    _gif(tmp_path / "library" / "gen_b.gif", [blue])
    _gif(tmp_path / "secret.gif", [blue])
    (tmp_path / "library" / "link.gif").symlink_to(tmp_path / "secret.gif")
    r = Renderer(MockBackend(128, 64), PANEL_CAPABILITIES, assets_dir=str(tmp_path / "shipped"),
                 library_dir=str(tmp_path / "library"))
    assert r._load_gif_frames("a", Fit.COVER)[0].getpixel((0, 0))[0] > 200
    assert r._load_gif_frames("gen_b", Fit.COVER)[0].getpixel((0, 0))[2] > 200
    with pytest.raises(FileNotFoundError):
        r._load_gif_frames("link", Fit.COVER)       # points outside the library


def test_gif_pauses_keep_their_length(tmp_path):
    """Pillow stores a run of identical frames as one long frame."""
    dark, flash = Image.new("RGB", (128, 64)), Image.new("RGB", (128, 64), (255, 255, 255))
    _gif(tmp_path / "storm.gif", [dark] * 10 + [flash] + [dark] * 5)
    frames = renderer(str(tmp_path))._load_gif_frames("storm", Fit.COVER)
    lit = [i for i, f in enumerate(frames) if f.getpixel((0, 0))[0] > 200]
    assert len(frames) == 16 and lit == [10]


def test_icons_are_see_through_and_clip_at_the_edges():
    from panel import icons
    from panel.schema import IconName
    assert {i.value for i in IconName} == set(icons.NAMES)
    for name in icons.NAMES:
        r = renderer()
        r.set_scene(scene([{"type": "solid", "color": [1, 2, 3]},
                           {"type": "icon", "name": name, "x": 64, "y": 32},
                           {"type": "icon", "name": name, "x": 0, "y": 64}]))
        r.render_frame(0.0)
        near = r.backend.last_frame.crop((54, 22, 74, 42))
        colors = {c for _, c in near.getcolors()}
        assert (1, 2, 3) in colors and len(colors) > 1


def test_same_scene_updated_keeps_its_place():
    r = renderer()
    def scroll(name, color):
        return Scene.model_validate({"name": name, "layers": [
            {"type": "scroll", "content": "hi", "color": color, "speed_px_s": 20}]})
    r.set_scene(scroll("a", [255, 0, 0]))
    r.render_frame(0.0)
    r.set_scene(scroll("a", [0, 255, 0]))
    r.render_frame(3.0)
    assert r._active_start == 0.0 and r.backend.last_frame.getbbox()
    r.set_scene(scroll("b", [0, 255, 0]))
    r.render_frame(4.0)
    assert r._active_start == 4.0
