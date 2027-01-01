"""Real-hardware backend. Only imports on the Pi, as root.

Known-working config for this panel (do not change; see led-matrix-setup.md):
rows=64, cols=128, adafruit-hat (E on stock GPIO 24), gpio_slowdown=2,
Rotate:180 for the way it hangs in its frame.
Double-buffered via CreateFrameCanvas()/SwapOnVSync().
"""
from __future__ import annotations

import os
from typing import Any

from ..schema import FontName
from .base import LoadedFont, font_dimensions

# rgbmatrix imports successfully only as root, only on the device. Give a clear
# error off-device instead of a bare ImportError traceback.
try:
    from rgbmatrix import RGBMatrix, RGBMatrixOptions, graphics
except Exception as exc:  # noqa: BLE001 - want any import/runtime failure here
    raise RuntimeError(
        "rgbmatrix backend unavailable: the library imports only on the Pi and "
        "only as root. Off-device, use PANEL_BACKEND=mock."
    ) from exc

# Fonts live with the built library. Root's ~ is /root, so resolve explicitly;
# override with PANEL_FONTS_DIR if the library lives elsewhere.
FONTS_DIR = os.environ.get(
    "PANEL_FONTS_DIR", "/home/mlavinder/rpi-rgb-led-matrix/fonts"
)


class _RGBCanvas:
    def __init__(self, native):
        self.native = native

    def fill(self, color):
        self.native.Fill(int(color[0]), int(color[1]), int(color[2]))

    def set_pixel(self, x, y, color):
        self.native.SetPixel(int(x), int(y), int(color[0]), int(color[1]), int(color[2]))

    def draw_text(self, font: LoadedFont, x, y, color, text):
        gcolor = graphics.Color(int(color[0]), int(color[1]), int(color[2]))
        return graphics.DrawText(self.native, font.native, int(x), int(y), gcolor, text)

    def set_image(self, image: Any, x=0, y=0):
        self.native.SetImage(image.convert("RGB"), int(x), int(y))


class RGBMatrixBackend:
    def __init__(self):
        opts = RGBMatrixOptions()
        opts.rows = 64
        opts.cols = 128
        opts.chain_length = 1
        opts.parallel = 1
        # "adafruit-hat" times OE with a software loop on GPIO 4; any stall in that
        # loop (memory-bus contention from the other cores) holds a row lit too
        # long and it flashes as a bright line across lit areas, at any colour or
        # brightness. "adafruit-hat-pwm" drives OE from the hardware PWM on GPIO 18
        # instead, which fixes that — but ONLY with the GPIO4->18 jumper actually
        # conducting. Without it OE floats high and the panel is completely DARK.
        # Check the jumper first (led-matrix-setup.md, "PWM mod"), then set
        # PANEL_HARDWARE_MAPPING=adafruit-hat-pwm. Both mappings carry the E-on-24
        # patch; the PWM one also needs audio off, which it is.
        opts.hardware_mapping = os.environ.get("PANEL_HARDWARE_MAPPING", "adafruit-hat")
        # Optional cap: a steady refresh hides the odd late frame. 0 = uncapped.
        opts.limit_refresh_rate_hz = int(os.environ.get("PANEL_LIMIT_REFRESH_HZ", "0"))
        opts.gpio_slowdown = int(os.environ.get("PANEL_GPIO_SLOWDOWN", "2"))
        self.brightness = int(os.environ.get("PANEL_BRIGHTNESS", "40"))
        opts.brightness = self.brightness
        # Full color depth (11). Flashing lines that show ONLY on lit pixels are a
        # POWER issue (5V sag under load), not refresh -- lowering pwm_bits doesn't
        # fix it and costs color, so keep it high. Lower PANEL_BRIGHTNESS to reduce
        # current draw if the supply/wiring sags on full-panel scenes.
        opts.pwm_bits = int(os.environ.get("PANEL_PWM_BITS", "11"))
        # (pwm_dither_bits left off: temporal dithering added visible flicker/lines
        # on this panel. Enable via PANEL_PWM_DITHER only if you want to try it.)
        if os.environ.get("PANEL_PWM_DITHER"):
            opts.pwm_dither_bits = int(os.environ["PANEL_PWM_DITHER"])
        # This panel is wired BGR: without this, red<->blue are swapped. One
        # setting corrects Fill/DrawText/SetImage uniformly. Override if a future
        # panel differs.
        opts.led_rgb_sequence = os.environ.get("PANEL_RGB_SEQUENCE", "BGR")
        # The panel hangs in its frame upside down, so the whole image is turned
        # here, in the library's pixel mapper. Doing it at the bottom means every
        # scene keeps ordinary coordinates -- x from the left, y down from the
        # top -- and nothing above this file knows the mount is inverted.
        # Only 0 and 180 are usable: 90/270 would make the panel 64x128, and the
        # daemon validates every scene against a fixed 128x64 (schema.py
        # PANEL_CAPABILITIES), so they would render off the edge.
        rotate = os.environ.get("PANEL_ROTATE", "180")
        if rotate not in ("0", "180"):
            raise ValueError(f"PANEL_ROTATE must be 0 or 180, got {rotate!r}")
        if rotate != "0":
            opts.pixel_mapper_config = f"Rotate:{rotate}"
        opts.drop_privileges = False
        self._m = RGBMatrix(options=opts)
        self.width = self._m.width
        self.height = self._m.height
        self._font_cache: dict[FontName, LoadedFont] = {}

    def create_canvas(self) -> _RGBCanvas:
        return _RGBCanvas(self._m.CreateFrameCanvas())

    def swap(self, canvas: _RGBCanvas) -> _RGBCanvas:
        return _RGBCanvas(self._m.SwapOnVSync(canvas.native))

    def set_brightness(self, pct: int) -> None:
        self.brightness = max(1, min(100, int(pct)))
        self._m.brightness = self.brightness

    def load_font(self, name: FontName) -> LoadedFont:
        if name in self._font_cache:
            return self._font_cache[name]
        base = os.path.realpath(FONTS_DIR)
        path = os.path.realpath(os.path.join(base, name.value + ".bdf"))
        # containment check (enum already constrains this, but defense in depth)
        if not (path == base or path.startswith(base + os.sep)) or not os.path.isfile(path):
            raise FileNotFoundError(f"font not found: {name.value} (looked in {FONTS_DIR})")
        f = graphics.Font()
        f.LoadFont(path)
        w, h = font_dimensions(name)
        loaded = LoadedFont(name=name, char_w=w, char_h=h, native=f)
        self._font_cache[name] = loaded
        return loaded

    def close(self) -> None:
        try:
            self._m.Clear()
        except Exception:
            pass
