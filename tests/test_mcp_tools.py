"""The tools for assistants, with a real store in a temporary folder and no network."""
from __future__ import annotations

import asyncio
import base64
import json
import socket

import pytest

from websat import elements, store as store_module
from websat.mcp import tools as tools_module
from websat.mcp.protocol import ToolError, check
from websat.mcp.schemas import TOOLS
from websat.mcp.tools import Toolbox, parse_time, public_address, shown_url
from websat.orbit import DAY_MS
from websat.radio import Transmitter
from websat.store import Store
from websat.view import Pages

BASE = "http://localhost:8070"
EPOCH = parse_time("2026-12-20T00:00:00Z")
NOW = "2026-12-21T00:00:00Z"
SVALBARD = {"lat": 78.23, "lon": 15.39, "alt_m": 450, "name": "Svalbard"}
PNG = b"\x89PNG fake"
SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}


class FakePages(Pages):
    """The real view and its checks, without sockets."""
    count = 0

    async def screenshot(self, timeout: float = 20.0) -> bytes:
        return PNG


def satellites() -> list:
    def make(name, number, height, **kw):
        return elements.design(name, number, EPOCH, height, **kw)
    return [make("FOSSASAT-2E21", 90001, 525, ltan_hours=10.5), make("FOSSASAT-2E22", 90002, 525, ltan_hours=10.5, mean_anomaly=120),
            make("ISS (ZARYA)", 25544, 420, inclination=51.64, raan=80), make("GEOSAT", 90003, 35786, inclination=0.05, raan=0),
            make("FALLING", 90004, 130, inclination=51, bstar=0.01)]


def run(tmp_path, monkeypatch, scenario):
    monkeypatch.setattr(store_module, "DEFAULT_SOURCES", ())

    async def main():
        store = Store(tmp_path, auto=False)
        await store.start()
        await store.add_manual(satellites())
        store.change(follow="all")
        pages = FakePages()
        box = Toolbox(store, pages)

        async def call(tool, /, **args):
            check(SCHEMAS[tool], args)
            out = await box.call(tool, args, None, BASE)
            if out[0]["type"] == "image":
                return out
            return out[0]["text"], json.loads(out[1]["text"])

        try:
            await scenario(call, store, pages, box)
        finally:
            await store.close()

    asyncio.run(main())


def test_every_tool_has_a_method_and_every_method_a_tool():
    assert {t["name"] for t in TOOLS} == {n[2:] for n in dir(Toolbox) if n.startswith("t_")}


def test_times():
    assert parse_time("2026-12-24T15:32:10+01:00") == parse_time("2026-12-24T14:32:10Z") == parse_time("2026-12-24 14:32:10")
    assert parse_time("+2h") - parse_time("now") == pytest.approx(7_200_000, abs=100)
    assert parse_time("now-1d") - parse_time("now") == pytest.approx(-DAY_MS, abs=100)
    for bad in ("tomorrow", "+999999999w", "1800-01-01"):
        with pytest.raises(ToolError):
            parse_time(bad)


def test_status_and_find(tmp_path, monkeypatch):
    async def scenario(call, store, pages, box):
        summary, data = await call("status")
        assert "No page is open" in summary and BASE in summary
        assert data["stations"][0]["name"] == "Madrid" and data["view"]["camera"] == "free" and "station_note" in data
        store.save_transmitter(Transmitter("", 90002, "LoRa beacon", downlink=401_700_000, mode="LoRa"))
        summary, data = await call("find_satellites", query="2E22")
        found = data["satellites"][0]
        assert found["id"] == 90002 and found["orbit"]["type"] == "LEO" and found["transmitters"][0]["downlink_hz"] == 401_700_000
        assert found["orbit"]["perigee_km"] == pytest.approx(525, abs=15)
        summary, data = await call("find_satellites", limit=2, offset=2)
        assert len(data["satellites"]) == 2 and "offset=4" in summary
        assert [c["ok"] for c in box.log] == [True, True, True]

    run(tmp_path, monkeypatch, scenario)


def test_passes_and_detail(tmp_path, monkeypatch):
    async def scenario(call, store, pages, box):
        summary, data = await call("passes", satellites=["FOSSASAT-2E22"], **{"from": NOW}, hours=48, sort="max_el")
        found = data["passes"]
        assert found and found == sorted(found, key=lambda p: -p["max_el_deg"]) and "Best:" in summary and "old elements" not in summary
        assert found[0]["aos"] < found[0]["tca"] < found[0]["los"] and found[0]["aos"].endswith("Z")
        best = found[0]
        summary, data = await call("pass_detail", satellite=90002, when=best["tca"], downlink_hz=401_700_000)
        assert data["pass"]["tca"] == best["tca"] and data["previous"]["los"] < best["aos"] and data["next"]["aos"] > best["los"]
        assert data["columns"].endswith("receive Hz") and 10 <= len(data["table"]) <= 60
        assert data["table"][0][-1] > 401_700_000 > data["table"][-1][-1]
        _, data = await call("pass_detail", satellite=90002, when="best", **{"from": NOW}, hours=48)
        assert data["pass"]["tca"] == best["tca"]
        summary, _ = await call("passes", satellites=[90002], **{"from": "2027-01-10T00:00:00Z"}, hours=24)
        assert "WARNING: old elements" in summary

    run(tmp_path, monkeypatch, scenario)


def test_doppler_position_and_coordinates(tmp_path, monkeypatch):
    async def scenario(call, store, pages, box):
        with pytest.raises(ToolError, match="downlink_hz"):
            await call("doppler", satellite=90002)
        summary, data = await call("doppler", satellite=90002, downlink_hz=401_700_000, **{"pass": "next", "from": NOW})
        aos, tca, los = (m["frequencies"][0] for m in data["key_moments"])
        assert aos["receive_hz"] > 401_700_000 > los["receive_hz"] and abs(tca["receive_shift_hz"]) < 500
        assert "receive at" in summary

        t = "2026-12-20T14:32:10Z"
        _, data = await call("position", satellites=["ISS"], time=t)
        state = data["satellites"][0]
        assert data["time"] == t and len(state["ecef"]["r_km"]) == 3 and len(state["teme"]["v_km_s"]) == 3
        _, back = await call("convert_coordinates", input="teme", time=t, **dict(zip("xyz", state["teme"]["r_km"])))
        assert back["ecef"]["r_km"] == pytest.approx(state["ecef"]["r_km"], abs=0.01)
        assert back["from_station"]["az_deg"] == pytest.approx(state["az_deg"], abs=0.2)
        _, seen = await call("convert_coordinates", input="azel", az=90, el=45, range_km=1000)
        assert seen["from_station"]["el_deg"] == 45 and seen["from_station"]["az_deg"] == 90
        with pytest.raises(ToolError, match="needs lon"):
            await call("convert_coordinates", input="geodetic", lat=1)

        _, data = await call("position", satellites=[90001, 90002], time=NOW, to="2026-12-21T01:00:00Z", step_s=60, frame="ecef")
        assert len(data["satellites"][0]["rows"]) == 61 and len(data["satellites"][0]["rows"][0]) == 15
        with pytest.raises(ToolError, match="limit is 500"):
            await call("position", satellites=[90001], time=NOW, to="2026-12-22T00:00:00Z", step_s=1)

    run(tmp_path, monkeypatch, scenario)


def test_sky_windows_eclipses(tmp_path, monkeypatch):
    async def scenario(call, store, pages, box):
        summary, data = await call("mutual_windows", satellite=90002, station_b=SVALBARD, **{"from": NOW}, hours=72)
        assert data["station_b"]["name"] == "Svalbard" and data["windows"]
        assert all(w["max_el_a_deg"] >= -0.1 and w["max_el_b_deg"] >= -0.1 for w in data["windows"])
        _, data = await call("overhead", time=NOW, min_el=-90, all=True)
        elevations = [s["el_deg"] for s in data["satellites"]]
        assert elevations == sorted(elevations, reverse=True) and len(elevations) == 4    # the fallen one is not there
        summary, data = await call("eclipses", satellite=90002, **{"from": NOW}, hours=12)
        assert 6 <= len(data["eclipses"]) <= 9 and "in shadow" in summary
        summary, data = await call("sun_moon", time="2026-12-21T12:00:00Z")
        assert data["sky"] == "day" and data["sun"]["el_deg"] == pytest.approx(26, abs=2)

    run(tmp_path, monkeypatch, scenario)


def test_errors_are_explained(tmp_path, monkeypatch):
    async def scenario(call, store, pages, box):
        with pytest.raises(ToolError, match=r"fits several.*90001.*|fits several.*90002"):
            await call("position", satellites=["FOSSA"])
        with pytest.raises(ToolError, match="add_satellites"):
            await call("position", satellites=["NOTHING"])
        with pytest.raises(ToolError, match="decayed"):
            await call("position", satellites=["FALLING"], time="2027-03-01")
        with pytest.raises(ToolError, match="Saved: Madrid"):
            await call("passes", satellites=[25544], station="Atlantis")
        assert box.log[-1]["ok"] is False

    run(tmp_path, monkeypatch, scenario)


def test_design_add_and_stations(tmp_path, monkeypatch):
    async def scenario(call, store, pages, box):
        summary, data = await call("design_orbit", name="PLANNED", height_km=525, ltan="10:30", epoch=NOW)
        assert data["orbit"]["inclination_deg"] == pytest.approx(97.5, abs=0.2) and store.satellites[data["id"]].name == "PLANNED"
        _, again = await call("design_orbit", name="PLANNED", height_km=550, ltan="10:30", epoch=NOW)
        assert again["id"] == data["id"]
        _, passes = await call("passes", satellites=["PLANNED"], **{"from": NOW}, hours=168)
        assert passes["passes"]
        with pytest.raises(ToolError, match="ltan"):
            await call("design_orbit", name="X", height_km=500, ltan="25:00")
        tle = elements.to_tle(elements.design("BYHAND", 90009, EPOCH, 600))
        _, data = await call("add_satellites", text=tle)
        assert data["satellites"][0]["id"] == 90009 and 90009 in store.satellites
        with pytest.raises(ToolError, match="No elements"):
            await call("add_satellites", text="hello")
        await call("station", action="add", name="Svalbard", lat=78.23, lon=15.39)
        summary, data = await call("station", action="choose", name="svalbard")
        assert store.station.name == "Svalbard" and store.settings.station_chosen
        await call("sources", action="follow", id="manual")
        assert store.settings.follow == "source:manual"

    run(tmp_path, monkeypatch, scenario)


def test_show_pass_and_screenshot(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_module, "SETTLE_S", 0.05)

    async def scenario(call, store, pages, box):
        summary, data = await call("show_pass", satellite="2E22", **{"from": NOW})
        view = pages.view
        assert "No page is open" in summary and BASE in summary and view.rate == 0 and not view.live
        assert view.selected == 90002 and view.pass_["id"] == 90002 and view.sim_ms == view.pass_["fromMs"] - 30_000
        assert view.note["by"] == "assistant" and "FOSSASAT-2E22" in view.note["text"]
        with pytest.raises(ToolError, match="No page is open"):
            await call("screenshot")
        pages.count = 1
        await call("show_pass", satellite=90002, **{"from": NOW}, camera="sky", station=SVALBARD)
        assert view.rate == 10 and view.camera == "sky" and view.sim_ms == view.pass_["fromMs"] - 30_000
        image, caption = await call("screenshot")
        assert base64.b64decode(image["data"]) == PNG and "camera sky" in caption["text"]
        await call("show", note=None)
        assert view.note is None and view.selected == 90002
        await call("show", satellite="ISS", time=NOW, rate=60, orbits="all", mode="2D")
        assert view.selected == 25544 and view.pass_ is None and view.rate == 60 and view.options["orbits"] == "all"
        await call("show", live=True)
        assert view.live and view.rate == 1
        await call("show", rate=0)
        assert not view.live and view.rate == 0
        with pytest.raises(ToolError, match="live=true"):
            await call("show", live=True, time=NOW)

    run(tmp_path, monkeypatch, scenario)


def test_assistant_cannot_reach_the_local_network(monkeypatch):
    answers = {"inside.example": "192.168.1.5", "outside.example": "93.184.216.34", "mapped.example": "::ffff:127.0.0.1"}

    async def resolve(self, host, port, **kw):
        ip = answers.get(host, host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", resolve)

    async def main():
        for url in ("http://localhost/t", "http://127.0.0.1/t", "http://[::1]/t", "http://10.0.0.1/t", "http://169.254.169.254/latest",
                    "http://inside.example/t", "http://mapped.example/t", "http://0.0.0.0/t", "http://printer.local/t"):
            with pytest.raises(ToolError, match="page"):
                await public_address(url)
        with pytest.raises(ToolError, match="Passwords"):
            await public_address("https://me:secret@outside.example/t")
        with pytest.raises(ValueError):
            await public_address("file:///etc/passwd")
        assert await public_address("outside.example/fossa.txt") == "https://outside.example/fossa.txt"

    asyncio.run(main())


def test_sources_add_and_secrets(tmp_path, monkeypatch):
    tle = elements.to_tle(elements.design("REMOTE", 90020, EPOCH, 500))

    async def download(address, *a, **kw):
        return tools_module.fetch.Response(tle.encode())

    async def allow(address):
        return address

    monkeypatch.setattr(store_module.fetch, "get", download)
    monkeypatch.setattr(tools_module, "public_address", allow)

    async def scenario(call, store, pages, box):
        summary, data = await call("sources", action="add", url="https://example.org/t.txt?apikey=abc123", name="Mine")
        assert "1 satellites" in summary and 90020 in store.satellites and store.sources["mine"].public_only
        assert "abc123" not in json.dumps(data) and "apikey=***" in json.dumps(data)
        await store.edit_source("mine", user="me", password="hunter2", enabled=False)
        _, data = await call("sources")
        assert "hunter2" not in json.dumps(data) and data["presets"]
        summary, _ = await call("sources", action="enable", id="mine")
        assert store.sources["mine"].enabled
        with pytest.raises(ToolError, match="needs id"):
            await call("sources", action="update", id="nope")

    run(tmp_path, monkeypatch, scenario)


def test_url_masking():
    assert shown_url("https://u:p@host/x?GROUP=a&token=zz") == "https://host/x?GROUP=a&token=***"
