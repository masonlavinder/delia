"""Flights and weather, with every network answer faked."""
import io

import pytest
import requests
from PIL import Image

import flights
import scenes
import server
from panel.schema import PANEL_CAPABILITIES, validate_scene
from test_ask import Panel

NEAR = {"hex": "a1", "flight": "DAL100  ", "t": "B738", "alt_baro": 34000, "gs": 420.0,
        "baro_rate": 0, "track": 359.8, "dst": 3.0, "seen_pos": 0.2}
ROUTE = {"response": {"flightroute": {"callsign_iata": "DL100", "airline": {"name": "Delta Air Lines", "iata": "DL"},
         "origin": {"iata_code": "JFK"}, "destination": {"iata_code": "GVA"}}}}


def png(color, mode="RGBA", size=70):
    img = Image.new("RGBA", (size, size), color if mode == "tile" else (0, 0, 0, 0))
    img.paste(color, (10, 10, 60, 60))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.ok = body, status, status < 400

    @property
    def content(self):
        return self.body

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.body


@pytest.fixture
def net(monkeypatch):
    """net["planes"] / ["route"] / ["weather"]: what each service says. An
    exception is raised instead. net["asked"] collects the hosts."""
    now = [1000.0]
    net = {"planes": [NEAR], "route": ROUTE, "weather": RuntimeError(),
           "logo": Reply(png((200, 20, 40, 255))), "asked": [], "now": now}

    def get(url, **kwargs):
        host = url.split("/")[2]
        net["asked"].append(host)
        answer = net["logo" if "gstatic" in host else "route" if "adsbdb" in host else "weather" if "meteo" in host else "planes"]
        if isinstance(answer, dict) and host in answer:
            answer = answer[host]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, Reply) else Reply(
            {"ac": answer} if isinstance(answer, list) else answer)

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(flights.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(flights, "_state", {"at": 0.0, "tried": 0.0, "plane": None})
    monkeypatch.setattr(flights, "_routes", {})
    monkeypatch.setattr(flights, "_no_logo", set())
    monkeypatch.setattr(scenes, "_forecast", {"until": 0.0, "value": None})
    monkeypatch.setattr(scenes, "WEATHER_LAT", 40.64)
    monkeypatch.setattr(scenes, "WEATHER_LON", -73.78)
    monkeypatch.setattr(scenes, "WEATHER_UNIT", "fahrenheit")
    return net


def words(metric=False):
    layers = flights.layers(True, 15, metric)
    validate_scene({"name": "flights", "layers": layers}, PANEL_CAPABILITIES)
    return [layer["content"] for layer in layers if layer["type"] == "text"]


def poll(net, after=20):
    net["now"][0] += after
    flights.poll(40.64, -73.78, 15)


def test_shows_the_nearest_flight(net):
    assert words() == ["flights", "looking up..."]
    net["planes"] = [{**NEAR, "hex": "b2", "flight": "UAL5", "dst": 9.0}, NEAR]
    poll(net)
    assert words() == ["Delta Air Lines", "JFK > GVA", "DL100  737-800", "34,000ft 483mph 3mi"]
    assert words(metric=True)[-1] == "34,000ft 778km/h 6km"


@pytest.mark.parametrize("plane", [
    {"flight": "N12345", "t": "C172", "alt_baro": 900, "dst": 1},
    {"flight": "", "r": "N1", "alt_baro": -50, "dst": 1, "baro_rate": -900},
    {"flight": "DAL1\n\x00é", "alt_baro": 1000, "dst": 1, "t": None, "track": 360, "gs": "fast"},
])
def test_odd_planes_still_draw(net, plane):
    net["planes"], net["route"] = [plane], Reply({"response": "unknown callsign"}, 404)
    poll(net)
    assert len(words()) >= 3


def test_a_route_that_goes_nowhere_near_is_not_shown(net):
    def route(a, b):
        flight = {**ROUTE["response"]["flightroute"],
                  "origin": {"iata_code": "AAA", "latitude": a[0], "longitude": a[1]},
                  "destination": {"iata_code": "BBB", "latitude": b[0], "longitude": b[1]}}
        return {"response": {"flightroute": flight}}
    net["route"] = route((29.6, -95.3), (30.2, -97.7))      # Houston to Austin, over New York
    poll(net)
    assert words()[:3] == ["Delta Air Lines", "DL100", "737-800"]
    flights._routes.clear()
    net["route"] = route((42.4, -71.0), (25.8, -80.3))      # Boston to Miami
    poll(net)
    assert words()[1] == "AAA > BBB"


def test_ignores_parked_stale_and_malformed(net):
    net["planes"] = [{**NEAR, "alt_baro": "ground"}, {**NEAR, "seen_pos": 90}, {"flight": "X"}, 7, None]
    poll(net)
    assert words() == ["clear skies", "no planes within 15 mi"]


def test_sticks_with_a_plane_until_another_is_clearly_nearer(net):
    poll(net)
    other = {**NEAR, "hex": "b2", "flight": "UAL5"}
    net["planes"] = [{**other, "dst": 2.8}, NEAR]
    poll(net)
    assert flights._state["plane"]["id"] == "a1"
    net["planes"] = [{**other, "dst": 1.0}, NEAR]
    poll(net)
    assert flights._state["plane"]["id"] == "b2"


def test_is_gentle_with_the_services(net):
    for _ in range(10):
        poll(net, after=1)
    assert net["asked"] == ["api.adsb.lol", "api.adsbdb.com", "www.gstatic.com"]
    poll(net)
    assert net["asked"].count("api.adsbdb.com") == net["asked"].count("www.gstatic.com") == 1


def kinds():
    return [layer["type"] for layer in flights.layers(True, 15, False)]


def test_logo_shows_and_is_kept(net):
    poll(net)
    doc = validate_scene({"name": "f", "layers": flights.layers(True, 15, False)}, PANEL_CAPABILITIES)
    assert doc.layers[1].asset_id == "logo_dl" and "icon" in kinds()
    panel = Panel()
    panel.set_scene(doc.model_dump())           # the renderer can load it
    flights._routes.clear()
    poll(net)
    assert net["asked"].count("www.gstatic.com") == 1


@pytest.mark.parametrize("logo", [
    Reply(png((150, 150, 150, 255))),           # the grey tail: they have no logo
    Reply(b"<html>"), Reply(b"", 404)])
def test_no_logo_means_the_plane_icon(net, logo):
    net["logo"] = logo
    poll(net), poll(net)
    assert "gif" not in kinds() and net["asked"].count("www.gstatic.com") == 1


def test_logo_is_retried_after_a_network_hiccup(net):
    net["logo"] = requests.Timeout()
    poll(net)
    assert "gif" not in kinds()
    net["logo"] = Reply(png((200, 20, 40, 255)))
    poll(net)
    assert "gif" in kinds()


def test_dark_logos_are_lifted_only_on_black():
    def brightest(data):
        return max(max(p) for _, p in Image.open(io.BytesIO(flights.draw_logo(data)))
                   .convert("RGB").getcolors())
    assert brightest(png((5, 20, 70, 255))) > 180
    assert brightest(png((5, 20, 70, 255), "tile")) < 90


def test_second_source_then_stale_then_gone(net, caplog):
    net["planes"] = {"api.adsb.lol": requests.Timeout("lat/40.64"), "opendata.adsb.fi": [NEAR]}
    poll(net)
    assert words()[1] == "JFK > GVA"
    net["planes"] = requests.ConnectionError("lat/40.64")
    poll(net)
    assert words()[1] == "JFK > GVA"            # one bad minute doesn't blank it
    for _ in range(6):
        poll(net)
    assert words() == ["flights", "no flight data"]
    assert "40.64" not in caplog.text


def test_flights_go_up_at_once_and_fill_in(net, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(server, "client", panel)
    web = server.app.test_client()
    assert web.post("/api/scene", json={"background": "flights"}).status_code == 200
    assert not net["asked"] and server._wake.is_set()
    server._refresh_once()
    assert "JFK > GVA" in [getattr(layer, "content", None) for layer in panel.scene.layers]
    before = panel.scene
    server._refresh_once()
    assert panel.scene is before                # nothing new, nothing sent
    tile = next(b for b in web.get("/api/backgrounds").json["backgrounds"] if b["name"] == "flights")
    assert tile["dynamic"] and not tile["made"]


def test_refresh_never_undoes_a_change(net, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(server, "client", panel)
    web = server.app.test_client()
    web.post("/api/scene", json={"background": "flights"})
    monkeypatch.setattr(server, "fetch_live",
                        lambda _: web.post("/api/scene", json={"background": "snow"}))
    server._refresh_once()
    assert panel.scene.name == "snow"


def test_without_a_location(net, monkeypatch):
    monkeypatch.setattr(scenes, "WEATHER_LAT", None)
    scenes.fetch_live("flights")
    assert not net["asked"]
    assert "set a location" in scenes.compose("flights")["layers"][-1]["content"]
    assert [l["type"] for l in scenes.compose("black", ["weather", "forecast"])["layers"]] == ["solid", "text"]


def test_weather_and_icon_share_one_request(net):
    net["weather"] = {"current": {"temperature_2m": 41.6}, "daily": {"weather_code": [63]}}
    doc = scenes.compose("snow", ["weather", {"name": "forecast", "params": {"x": 50}}])
    validate_scene(doc, PANEL_CAPABILITIES)
    text, icon = doc["layers"][1:]
    assert text["content"] == "42F" and icon["name"] == "rain" and icon["x"] == 64
    assert len(net["asked"]) == 1
    assert scenes._FORECAST_TEMPLATE["x"] < 20 and scenes._WEATHER_TEMPLATE["x"] > 100


def test_every_weather_code_has_an_icon():
    from panel import icons
    for code in range(100):
        assert scenes._weather_icon(code) in icons.NAMES


def test_coordinates_are_coarse(monkeypatch):
    monkeypatch.setenv("X", "12.345678")
    assert scenes._env_coord("X") == 12.35


def test_white_tiles_become_black():
    img = Image.new("RGB", (70, 70), (255, 255, 255))
    img.paste((20, 60, 140), (20, 20, 50, 50))
    out = io.BytesIO()
    img.save(out, "PNG")
    logo = Image.open(io.BytesIO(flights.draw_logo(out.getvalue()))).convert("RGB")
    assert logo.getpixel((0, 0)) == (0, 0, 0)
    assert max(logo.getpixel((14, 14))) > 100


@pytest.mark.parametrize("known", [True, False])
def test_regional_airlines_wear_the_big_ones_logo(net, known):
    net["planes"] = [{**NEAR, "flight": "JIA5123", "t": "CRJ9"}]
    psa = {**ROUTE["response"]["flightroute"], "callsign_iata": "US5123",
           "airline": {"name": "PSA Airlines", "iata": "US"}}
    net["route"] = ({"response": {"flightroute": psa}} if known
                    else Reply({"response": "unknown callsign"}, 404))
    poll(net)
    assert flights._state["plane"]["logo"] == "logo_aa"
    if known:
        assert words()[:3] == ["PSA Airlines", "JFK > GVA", "AA5123  CRJ-900"]
    assert set(flights._FLIES_FOR.values()) <= set(flights._IATA)
