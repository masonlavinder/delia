"""Renderer: a render loop that composites a Scene's layers onto the backend.

- Fixed ~60 FPS timestep; on a slow frame it skips the sleep rather than
  accumulating lag. Animated layers derive state from elapsed wall time, so a
  dropped frame never causes drift.
- Layers composite back-to-front over a black-cleared canvas (backgrounds are
  OFF unless a solid layer paints them).
- Scene switches are atomic: the new scene is fully prepared (fonts + images
  loaded once), then swapped in at a frame boundary.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image

from .backends.base import LoadedFont, MatrixBackend
from . import icons
from .schema import Align, Anchor, Capabilities, Direction, Fit, Scene

DEFAULT_ASSETS_DIR = "/home/mlavinder/delia/matrix/assets"
DEFAULT_LIBRARY_DIR = "/var/lib/delia/assets"   # GIFs the ask box made; written by panel-api
# Frames are held decoded (24 KB each on this panel) and the Pi has 512 MB. The
# library is written by an unprivileged process, so this root one bounds it.
MAX_GIF_FRAMES = 600
MAX_GIF_PIXELS = 1024 * 1024
_UNSET = object()


# --- pure helpers (unit-testable without a backend) ------------------------

def scroll_x(width: int, text_px: int, speed_px_s: int, direction: Direction,
             elapsed_s: float) -> int:
    """Scroll head x as a pure function of elapsed time. Loops every
    (width + text_px) pixels so it never accumulates state."""
    total = width + text_px
    dist = (speed_px_s * elapsed_s) % total
    if direction == Direction.LEFT:
        return width - int(dist)
    return -text_px + int(dist)


def fit_image(img: Image.Image, fit: Fit, W: int, H: int) -> Image.Image:
    if fit == Fit.NONE:
        return img
    if fit == Fit.CONTAIN:
        im = img.copy()
        im.thumbnail((W, H))
        return im
    ratio = max(W / img.width, H / img.height)          # cover
    nw, nh = max(1, round(img.width * ratio)), max(1, round(img.height * ratio))
    im = img.resize((nw, nh))
    left, top = (nw - W) // 2, (nh - H) // 2
    return im.crop((left, top, left + W, top + H))


def _unmerge(frames: list, durations: list[int]) -> list:
    """Undo GIF frame merging. Encoders store a run of identical frames as one
    long one, but playback here is by frame index at the layer's fps, so without
    this a held pause would flash past in a single tick."""
    tick = min(durations)
    if tick <= 0:
        return frames
    out: list = []
    for frame, duration in zip(frames, durations):
        out += [frame] * round(duration / tick)     # the same object, so no extra memory
    return out[:MAX_GIF_FRAMES]


# --- prepared scene --------------------------------------------------------

@dataclass
class _Item:
    layer: Any
    font: LoadedFont | None
    image: Image.Image | None
    frames: list | None = None   # pre-fitted GIF frames


@dataclass
class _Prepared:
    scene: Scene
    items: list[_Item]


# --- per-layer render functions --------------------------------------------

def _r_solid(c, item, elapsed, caps):
    c.fill(item.layer.color.as_tuple())


def _center_x(cx: int, tw: int, caps) -> int:
    """Left edge that puts a `tw`-wide run's centre at `cx`, kept on the panel."""
    return max(0, min(cx - tw // 2, caps.width - tw)) if tw <= caps.width else 0


def _center_baseline(cy: int, font: LoadedFont, caps) -> int:
    """Baseline that puts the ascent rows (caps, digits) centred on `cy`, kept on
    the panel."""
    return max(font.ascent, min(cy + font.ascent // 2, caps.height))


def _r_text(c, item, elapsed, caps):
    L = item.layer
    tw = len(L.content) * item.font.char_w
    x, y = L.x, L.y
    if L.anchor == Anchor.CENTER:
        x, y = _center_x(L.x, tw, caps), _center_baseline(L.y, item.font, caps)
    elif L.align == Align.CENTER:
        x = (caps.width - tw) // 2
    elif L.align == Align.RIGHT:
        x = caps.width - tw
    c.draw_text(item.font, x, y, L.color.as_tuple(), L.content)


def _r_scroll(c, item, elapsed, caps):
    L = item.layer
    tw = len(L.content) * item.font.char_w
    x = scroll_x(caps.width, tw, L.speed_px_s, L.direction, elapsed)
    y = _center_baseline(L.y, item.font, caps) if L.anchor == Anchor.CENTER else L.y
    c.draw_text(item.font, x, y, L.color.as_tuple(), L.content)


def _r_clock(c, item, elapsed, caps):
    L = item.layer
    text = time.strftime(L.format, time.localtime())
    x, y = L.x, L.y
    if L.anchor == Anchor.CENTER:   # re-measured every frame: "9:59" -> "10:00" stays centred
        x = _center_x(L.x, len(text) * item.font.char_w, caps)
        y = _center_baseline(L.y, item.font, caps)
    c.draw_text(item.font, x, y, L.color.as_tuple(), text)


def _r_image(c, item, elapsed, caps):
    if item.image is not None:
        c.set_image(item.image, item.layer.x, item.layer.y)


def _r_gif(c, item, elapsed, caps):
    frames = item.frames
    if frames:
        idx = int(elapsed * item.layer.fps) % len(frames)   # pure function of elapsed
        c.set_image(frames[idx], item.layer.x, item.layer.y)


def _r_icon(c, item, elapsed, caps):
    L = item.layer
    color = L.color.as_tuple() if L.color else (255, 255, 255)
    for dx, dy, rgb in icons.pixels(L.name.value, color, L.heading):
        x, y = L.x + dx, L.y + dy
        if 0 <= x < caps.width and 0 <= y < caps.height:
            c.set_pixel(x, y, rgb)


_RENDERERS = {
    "solid": _r_solid, "text": _r_text, "scroll": _r_scroll,
    "clock": _r_clock, "image": _r_image, "gif": _r_gif, "icon": _r_icon,
}


# --- renderer --------------------------------------------------------------

class Renderer:
    def __init__(self, backend: MatrixBackend, caps: Capabilities,
                 assets_dir: str | None = None, library_dir: str | None = None):
        self.backend = backend
        self.caps = caps
        self.assets_dir = assets_dir or os.environ.get("PANEL_ASSETS_DIR", DEFAULT_ASSETS_DIR)
        self.library_dir = library_dir or os.environ.get("PANEL_LIBRARY_ASSETS_DIR",
                                                         DEFAULT_LIBRARY_DIR)
        # brightness a scene reverts to when it doesn't set its own
        self.default_brightness = getattr(backend, "brightness", 100)
        self._lock = threading.Lock()
        self._active: _Prepared | None = None
        self._pending: Any = _UNSET          # _UNSET=no change, None=clear, _Prepared=set
        self._scene_name: str | None = None  # reported state (set synchronously, not render-timed)
        self._active_start = 0.0
        self._canvas = None
        self._running = False
        self._thread: threading.Thread | None = None
        self._start_mono: float | None = None
        self._fps = 0.0

    # -- asset resolution (security boundary; asset_id is regex-checked already) --
    def _load_asset(self, asset_id: str, fit: Fit) -> Image.Image:
        base = os.path.realpath(self.assets_dir)
        for ext in (".png", ".gif", ".jpg", ".jpeg", ".bmp"):
            path = os.path.realpath(os.path.join(base, asset_id + ext))
            if not (path == base or path.startswith(base + os.sep)):
                continue  # escaped the asset dir -> refuse
            if os.path.isfile(path):
                return fit_image(Image.open(path).convert("RGB"), fit,
                                 self.caps.width, self.caps.height)
        raise FileNotFoundError(f"asset not found: {asset_id}")

    def _load_gif_frames(self, asset_id: str, fit: Fit) -> list[Image.Image]:
        gif = Image.open(self._find_gif(asset_id), formats=("GIF",))
        if gif.width * gif.height > MAX_GIF_PIXELS:
            raise ValueError(f"gif too large: {asset_id}")
        frames: list[Image.Image] = []
        durations: list[int] = []
        try:
            while len(frames) < MAX_GIF_FRAMES:
                frames.append(fit_image(gif.copy().convert("RGB"), fit,
                                        self.caps.width, self.caps.height))
                durations.append(gif.info.get("duration") or 0)
                gif.seek(gif.tell() + 1)
        except EOFError:
            pass
        if not frames:
            raise ValueError(f"gif has no frames: {asset_id}")
        return _unmerge(frames, durations)

    def _find_gif(self, asset_id: str) -> str:
        """Shipped assets first, so nothing in the library can stand in for one."""
        for directory in (self.assets_dir, self.library_dir):
            base = os.path.realpath(directory)
            path = os.path.realpath(os.path.join(base, asset_id + ".gif"))
            if path.startswith(base + os.sep) and os.path.isfile(path):
                return path
        raise FileNotFoundError(f"gif asset not found: {asset_id}")

    def prepare(self, scene: Scene) -> _Prepared:
        items = []
        for layer in scene.layers:
            font = self.backend.load_font(layer.font) if hasattr(layer, "font") else None
            image = self._load_asset(layer.asset_id, layer.fit) if layer.type == "image" else None
            frames = self._load_gif_frames(layer.asset_id, layer.fit) if layer.type == "gif" else None
            items.append(_Item(layer=layer, font=font, image=image, frames=frames))
        return _Prepared(scene=scene, items=items)

    # -- control (thread-safe) --
    def set_scene(self, scene: Scene) -> None:
        prepared = self.prepare(scene)   # build fully BEFORE taking the lock
        with self._lock:
            self._pending = prepared
            self._scene_name = scene.name

    def clear(self) -> None:
        with self._lock:
            self._pending = None
            self._scene_name = None

    def set_brightness(self, pct: int) -> None:
        self.backend.set_brightness(pct)

    def state(self) -> dict:
        return {
            "scene": self._scene_name,
            "uptime_s": round(time.monotonic() - self._start_mono, 1) if self._start_mono else 0.0,
            "fps": round(self._fps, 1),
        }

    # -- frame + loop --
    def _apply_pending(self, now: float) -> None:
        with self._lock:
            if self._pending is _UNSET:
                return
            before, self._active = self._active, self._pending
            self._pending = _UNSET
            # The same scene with new details (a slider, fresh live data) carries
            # on from where it was, rather than restarting its animation.
            if not (before and self._active and before.scene.name == self._active.scene.name):
                self._active_start = now
        if self._active is not None:
            b = self._active.scene.brightness   # per-scene override, else default (no stick)
            self.backend.set_brightness(b if b is not None else self.default_brightness)

    def render_frame(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._apply_pending(now)
        if self._canvas is None:
            self._canvas = self.backend.create_canvas()
        canvas = self._canvas
        canvas.fill((0, 0, 0))
        active = self._active
        if active is not None:
            elapsed = now - self._active_start
            for item in active.items:
                _RENDERERS[item.layer.type](canvas, item, elapsed, self.caps)
        self._canvas = self.backend.swap(canvas)

    def _loop(self) -> None:
        target = 1.0 / 60.0
        frames, window_start = 0, time.monotonic()
        while self._running:
            frame_start = time.monotonic()
            self.render_frame(frame_start)
            frames += 1
            if frame_start - window_start >= 1.0:
                self._fps = frames / (frame_start - window_start)
                frames, window_start = 0, frame_start
            slack = target - (time.monotonic() - frame_start)
            if slack > 0:
                time.sleep(slack)   # behind? skip sleep, don't accumulate lag

    def start(self) -> None:
        self._running = True
        self._start_mono = time.monotonic()
        self._thread = threading.Thread(target=self._loop, name="panel-renderer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.backend.close()
