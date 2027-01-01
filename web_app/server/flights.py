"""The nearest plane overhead, as a full-panel scene.

Positions come from adsb.lol, or adsb.fi when that fails; airline and route are
looked up by callsign at adsbdb.com. All three are community services, free for
personal use and without keys, so this is gentle with them: one position request
every POLL_S at most, only while the scene is up, and each callsign looked up
once.

Airline logos are Google Flights' set, which has no official API: if it goes away,
new airlines just get the plane icon. Each is downloaded once, redrawn at
LOGO_PX as a GIF, and kept in the library for good.

`poll` does the network work, on the server's refresh thread. `layers` only
reads what it found, so putting the scene up never waits on anyone.
"""
from __future__ import annotations

import io
import logging
import math
import re
import threading
import time

from PIL import Image

import library

log = logging.getLogger(__name__)

POLL_S = 15
STALE_S = 90            # keep showing the last answer this long when requests fail
_TIMEOUT = 8
_HEADERS = {"User-Agent": "delia-panel/1.0"}
_SOURCES = ("https://api.adsb.lol/v2/point/{lat}/{lon}/{nm}",
            "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{nm}")

LOGO_PX = 28
_LOGOS = "https://www.gstatic.com/flights/airline_logos/70px/{code}.png"

WHITE, DIM = [255, 255, 255], [140, 150, 180]
UP, DOWN = [70, 230, 120], [255, 160, 50]

# Brand colours, lifted where the real one is too dark to read on LEDs.
_AIRLINES = {
    "AAL": [90, 170, 255], "ACA": [255, 60, 60], "AFR": [90, 130, 255], "ASA": [60, 190, 220],
    "BAW": [110, 150, 255], "DAL": [255, 60, 90], "DLH": [255, 190, 0], "FDX": [255, 120, 20],
    "FFT": [60, 220, 110], "HAL": [200, 110, 255], "JBU": [70, 150, 255], "KLM": [0, 190, 255],
    "NKS": [255, 235, 0], "QTR": [220, 70, 130], "RYR": [255, 210, 40], "SWA": [255, 180, 30],
    "UAE": [255, 70, 70], "UAL": [80, 140, 255], "UPS": [255, 180, 40], "VIR": [255, 50, 80],
}
# Two-letter codes, for when a flight's route isn't known but its airline is clear.
_IATA = {
    "AAL": "AA", "ACA": "AC", "AFR": "AF", "ASA": "AS", "BAW": "BA", "DAL": "DL", "DLH": "LH",
    "FFT": "F9", "HAL": "HA", "JBU": "B6", "KLM": "KL", "NKS": "NK", "QTR": "QR", "RYR": "FR",
    "SWA": "WN", "UAE": "EK", "UAL": "UA", "VIR": "VS",
}
# Regional airlines that fly in one big airline's colours, under its flight
# numbers. SkyWest and Republic fly for several, so there's no telling whose.
_FLIES_FOR = {
    "JIA": "AAL", "ENY": "AAL", "PDT": "AAL",       # PSA, Envoy, Piedmont
    "EDV": "DAL",                                   # Endeavor
    "ASH": "UAL", "GJS": "UAL", "UCA": "UAL",       # Mesa, GoJet, CommuteAir
    "QXE": "ASA", "JZA": "ACA",                     # Horizon, Jazz
}
_TYPES = {
    "A19N": "A319neo", "A20N": "A320neo", "A21N": "A321neo", "A319": "A319", "A320": "A320",
    "A321": "A321", "A332": "A330-200", "A333": "A330-300", "A339": "A330neo",
    "A359": "A350-900", "A35K": "A350-1000", "A388": "A380", "B38M": "737 MAX 8",
    "B39M": "737 MAX 9", "B712": "717", "B737": "737-700", "B738": "737-800",
    "B739": "737-900", "B744": "747-400", "B748": "747-8", "B752": "757-200",
    "B753": "757-300", "B763": "767-300", "B764": "767-400", "B772": "777-200",
    "B77L": "777F", "B77W": "777-300", "B788": "787-8", "B789": "787-9", "B78X": "787-10",
    "BCS1": "A220-100", "BCS3": "A220-300", "CRJ2": "CRJ-200", "CRJ7": "CRJ-700",
    "CRJ9": "CRJ-900", "E145": "ERJ-145", "E170": "E170", "E75L": "E175", "E75S": "E175",
    "E190": "E190", "E195": "E195", "E290": "E190-E2", "E295": "E195-E2", "C172": "Cessna 172",
    "B06": "Bell 206", "B407": "Bell 407", "EC35": "EC135", "R44": "Robinson 44",
}

_lock = threading.Lock()        # one poll at a time
_state: dict = {"at": 0.0, "tried": 0.0, "plane": None}
_routes: dict[str, dict | None] = {}
_no_logo: set[str] = set()       # asked for and not there; asked again after a restart


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _clean(value, limit: int) -> str:
    """Text off the air or a community database -> what the fonts can draw."""
    text = value if isinstance(value, str) else ""
    return "".join(c for c in text if 32 <= ord(c) < 127).strip()[:limit]


def _flying(raw: list) -> list[dict]:
    """Airborne planes with a fresh position, nearest first."""
    out = []
    for a in raw if isinstance(raw, list) else []:
        if not isinstance(a, dict):
            continue
        away, altitude = _number(a.get("dst")), _number(a.get("alt_baro"))  # "ground" -> None
        if away is None or altitude is None or (_number(a.get("seen_pos")) or 0) > 30:
            continue
        name = _clean(a.get("flight"), 8) or _clean(a.get("r"), 8)
        if not name:
            continue
        out.append({"id": _clean(a.get("hex"), 8), "name": name, "nm": away, "feet": altitude,
                    "type": _clean(a.get("t"), 4), "knots": _number(a.get("gs")),
                    "climb": _number(a.get("baro_rate")) or 0.0,
                    "track": _number(a.get("track")) or 0.0})
    return sorted(out, key=lambda p: p["nm"])


def _choose(planes: list[dict], current: dict | None) -> dict | None:
    """The nearest, but don't flicker between two that are about as far away."""
    if not planes:
        return None
    nearest = planes[0]
    for p in planes:
        if current and p["id"] == current["id"] and p["nm"] <= nearest["nm"] * 1.3 + 0.3:
            return p
    return nearest


def _miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = (tuple(map(math.radians, p)) for p in (a, b))
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
    return 7918 * math.asin(min(1.0, math.sqrt(h)))


def _passes(route: dict, here: tuple[float, float]) -> bool:
    """Could a plane on this route be overhead? Airlines reuse flight numbers and
    the route data lags, so some answers are for a different trip entirely."""
    start, end = route["start"], route["end"]
    if start is None or end is None:
        return True
    return _miles(start, here) + _miles(here, end) <= 1.25 * _miles(start, end) + 150


def _brand(callsign: str) -> str:
    """The airline whose name is on the plane, as a three-letter code."""
    return _FLIES_FOR.get(callsign[:3], callsign[:3])


def _route(callsign: str) -> dict | None:
    """Airline and route for a flight, or None (private planes have neither)."""
    import requests
    if not re.fullmatch(r"[A-Z]{3}\d[A-Z0-9]{0,4}", callsign):
        return None
    if callsign in _routes:
        return _routes[callsign]
    try:
        res = requests.get(f"https://api.adsbdb.com/v0/callsign/{callsign}",
                           headers=_HEADERS, timeout=_TIMEOUT)
        if res.status_code != 404:      # 404: they don't know it, which is an answer
            res.raise_for_status()
        found = res.json()["response"]["flightroute"] if res.ok else None
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        log.info("no route for a flight: %s", type(exc).__name__)
        return None                     # not remembered, so it's tried again
    route = None
    if isinstance(found, dict):
        def part(key, field, limit):
            return _clean((found.get(key) or {}).get(field), limit)
        def place(key):
            spot = found.get(key) or {}
            lat, lon = _number(spot.get("latitude")), _number(spot.get("longitude"))
            return None if lat is None or lon is None else (lat, lon)
        route = {"start": place("origin"), "end": place("destination"), "airline": part("airline", "name", 19),
                 "code": part("airline", "iata", 2),
                 "flight": _clean(found.get("callsign_iata"), 8),
                 "from": part("origin", "iata_code", 3), "to": part("destination", "iata_code", 3)}
        if callsign[:3] in _FLIES_FOR:
            number = callsign[3:]
            route["code"] = _IATA[_brand(callsign)]
            route["flight"] = route["code"] + number if number.isdigit() else callsign
    if len(_routes) > 500:
        _routes.clear()
    _routes[callsign] = route
    return route


def _off_white(p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """A pixel as it was before being laid on white: white itself turns clear."""
    a = 255 - min(p[:3])
    return (*(round(255 - (255 - v) * 255 / a) for v in p[:3]), a) if a else (0, 0, 0, 0)


def draw_logo(data: bytes) -> bytes | None:
    """A downloaded logo -> a small GIF for the panel. None for the grey tail that
    stands for "no logo". Raises ValueError for anything that isn't a picture."""
    try:
        img = Image.open(io.BytesIO(data), formats=("PNG",))
        if img.width * img.height > 1024 * 1024:
            raise ValueError("logo too large")
        img = img.convert("RGBA")
    except (OSError, SyntaxError) as exc:
        raise ValueError("not a readable logo") from exc
    img = img.convert("RGBa").resize((LOGO_PX, LOGO_PX), Image.Resampling.BOX).convert("RGBA")
    pixels = [img.getpixel((x, y)) for y in range(LOGO_PX) for x in range(LOGO_PX)]
    solid = [p[:3] for p in pixels if p[3] > 127]
    if not solid or all(max(p) - min(p) < 12 for p in solid):
        return None
    # A white tile would be the brightest thing on the panel, so take it off.
    corners = [pixels[i] for i in (0, LOGO_PX - 1, -LOGO_PX, -1)]
    if all(min(p) > 235 for p in corners):
        pixels = [_off_white(p) for p in pixels]
        solid = [p[:3] for p in pixels if p[3] > 127]
    # One with see-through parts sits straight on black, where navy disappears.
    bare = len(solid) < 0.9 * len(pixels)
    out = Image.new("RGB", img.size)
    for i, (r, g, b, a) in enumerate(pixels):
        if a > 90:
            lift = max(1.0, 190 / max(r, g, b, 1)) if bare and max(r, g, b) > 20 else 1.0
            out.putpixel((i % LOGO_PX, i // LOGO_PX),
                         tuple(min(255, round(v * lift)) for v in (r, g, b)))
    gif = io.BytesIO()
    out.quantize(255, dither=Image.Dither.NONE).save(gif, "GIF")
    return gif.getvalue()


def _logo(code: str) -> str | None:
    """The asset id of an airline's logo, downloading it the first time."""
    import requests
    if not re.fullmatch(r"[A-Z0-9]{2}", code) or code in _no_logo:
        return None
    if have := library.logo(code):
        return have
    try:
        res = requests.get(_LOGOS.format(code=code), headers=_HEADERS, timeout=_TIMEOUT)
        gif = draw_logo(res.content) if res.ok else None
        if gif:
            library.add_logo(code, gif)
            return library.logo(code)
    except requests.RequestException as exc:
        log.info("no logo for %s this time: %s", code, type(exc).__name__)
        return None                     # a network hiccup: try again next time
    except (ValueError, library.LibraryError) as exc:
        log.warning("no logo for %s: %s", code, exc)
    _no_logo.add(code)
    return None


def _positions(lat: float, lon: float, miles: float) -> list[dict]:
    import requests
    nm = max(1, round(miles / 1.151))
    for source in _SOURCES:
        try:
            res = requests.get(source.format(lat=lat, lon=lon, nm=nm),
                               headers=_HEADERS, timeout=_TIMEOUT)
            res.raise_for_status()
            return _flying(res.json()["ac"])
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            # Not the exception text: it has the URL, and so the location, in it.
            log.warning("no positions from %s: %s", source.split("/")[2], type(exc).__name__)
    raise ConnectionError("no flight data source answered")


def poll(lat: float, lon: float, miles: float) -> None:
    """Refresh what's overhead. Cheap to call often: it paces itself."""
    with _lock:
        now = time.monotonic()
        if _state["tried"] and now - _state["tried"] < POLL_S - 1:
            return
        _state["tried"] = now
        try:
            plane = _choose(_positions(lat, lon, miles), _state["plane"])
        except ConnectionError:
            return
        if plane:
            route = _route(plane["name"])
            if route and not _passes(route, (lat, lon)):
                route = {**route, "from": "", "to": ""}
            plane["route"] = route
            known = _IATA.get(_brand(plane["name"]), "") if plane["name"][3:4].isdigit() else ""
            plane["logo"] = _logo((route or {}).get("code") or known)
        _state.update(at=now, plane=plane)


# --- drawing ----------------------------------------------------------------


def _text(content: str, font: str, color: list[int], x: int, baseline: int) -> dict:
    return {"type": "text", "content": content, "font": font, "color": color,
            "x": x, "y": baseline}


def _centred(content: str, font: str, color: list[int], y: int) -> dict:
    return {"type": "text", "content": content, "font": font, "color": color,
            "anchor": "center", "x": 64, "y": y}


def _message(title: str, detail: str) -> list[dict]:
    return [{"type": "solid", "color": [0, 0, 0]},
            {"type": "icon", "name": "plane", "color": DIM, "heading": 45, "x": 64, "y": 15},
            _centred(title, "7x13", WHITE, 37), _centred(detail, "5x7", DIM, 53)]


def layers(configured: bool, miles: float, metric: bool) -> list[dict]:
    """The scene for what `poll` last found."""
    if not configured:
        return _message("flights", "set a location in .env")
    now = time.monotonic()
    if not _state["at"] or now - _state["at"] > STALE_S:
        # Not asked lately means the scene just went up and the answer is coming.
        waiting = not _state["tried"] or now - _state["tried"] > 3 * POLL_S
        return _message("flights", "looking up..." if waiting else "no flight data")
    plane = _state["plane"]
    if plane is None:
        reach = f"{miles * 1.609:.0f} km" if metric else f"{miles:.0f} mi"
        return _message("clear skies", f"no planes within {reach}")

    route = plane.get("route") or {}
    color = _AIRLINES.get(_brand(plane["name"]), [120, 190, 255])
    kind = _TYPES.get(plane["type"], plane["type"])
    if route.get("from") and route.get("to"):
        top, big = route["airline"] or plane["name"], f"{route['from']} > {route['to']}"
        small = f"{route['flight'] or plane['name']}  {kind}"
    else:
        top, small = route.get("airline") or "overhead", kind
        big = route.get("flight") or plane["name"]
    # Green climbing, orange descending.
    trend = UP if plane["climb"] > 300 else DOWN if plane["climb"] < -300 else WHITE
    speed, away = plane["knots"], plane["nm"]
    numbers = [f"{max(0, round(plane['feet'], -2)):,.0f}ft"]
    if speed is not None:
        numbers.append(f"{speed * 1.852:.0f}km/h" if metric else f"{speed * 1.151:.0f}mph")
    numbers.append(f"{away * 1.852:.0f}km" if metric else f"{away * 1.151:.0f}mi")
    # The logo takes the top corner and the plane moves below it.
    logo = plane.get("logo")
    return [
        {"type": "solid", "color": [0, 0, 0]},
        *([{"type": "gif", "asset_id": logo, "fit": "none", "x": 99, "y": 1, "fps": 1}]
          if logo else []),
        {"type": "icon", "name": "plane", "color": color, "x": 117 if logo else 115,
         "y": 42 if logo else 13, "heading": round(plane["track"]) % 360},
        _text(top, "5x7", color, 2, 9),
        _text(big, "10x20", WHITE, 2, 30),
        *([_text(small[:17], "6x10", DIM, 2, 45)] if small.strip() else []),
        _text(" ".join(numbers), "5x7", trend, 2, 58),
    ]
