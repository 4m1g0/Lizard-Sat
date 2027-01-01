"""REST, WebSocket, pages, who may enter, and the command: without network."""
import asyncio
import base64
import json
import os
import subprocess
import sys
import time

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from websat import elements, server, store
from websat.cli import lock

NOW = time.time() * 1000
SATS = [elements.design(name, 90001 + i, NOW, 550 + 20 * i, raan=40 * i) for i, name in enumerate(("ALPHA", "BETA", "GAMMA"))]
TLE = "".join(elements.to_tle(e).rstrip("\n") + "\n" for e in SATS)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No default source of Celestrak: nothing here may reach the network."""
    monkeypatch.setattr(store, "DEFAULT_SOURCES", ())


def run(tmp_path, body, token: str = "", follow: bool = True):
    """body(app, client) with a server that has a file source of three satellites and downloads nothing."""
    async def main():
        app = server.App(tmp_path, token, auto=False)
        async with TestClient(TestServer(app.build())) as client:
            if follow:
                source, _ = await app.store.add_file("test", TLE)
                app.store.change(follow=f"source:{source.id}")
                await asyncio.sleep(0.3)                  # the debounced messages
            await body(app, client)
    asyncio.run(main())


async def get(client, path, status=200, **kwargs):
    async with client.get(path, **kwargs) as r:
        assert r.status == status, (path, r.status, await r.text())
        return await r.json()


async def send(client, method, path, status=200, **kwargs):
    async with client.request(method, path, **kwargs) as r:
        assert r.status == status, (path, r.status, await r.text())
        return await r.json()


def test_state_satellites_and_position(tmp_path):
    async def body(app, client):
        state = await get(client, "/api/state")
        assert state["counts"] == {"satellites": 3, "followed": 3, "pages": 0}
        assert state["station"]["name"] == "Madrid" and state["view"]["live"]
        assert all("password" not in s and s["has_password"] is False for s in state["sources"])
        sats = await get(client, "/api/satellites")
        assert [s["name"] for s in sats] == ["ALPHA", "BETA", "GAMMA"]
        assert sats[0]["source"] == "test" and sats[0]["color"].startswith("#") and sats[0]["omm"]["NORAD_CAT_ID"] in (90001, "90001")
        assert len(await get(client, "/api/satellites?view=0")) == 3
        one = await get(client, "/api/satellites/90001")
        assert one["tle"].splitlines()[1].startswith("1 90001") and one["orbit"]["type"] in ("SSO", "LEO")
        assert 500 < one["orbit"]["perigee_km"] < 600 and 94 < one["orbit"]["period_min"] < 97
        await get(client, "/api/satellites/1", 404)
        p = await get(client, f"/api/position?id=90001&t={NOW}")
        assert 500 < p["alt"] < 620 and "az" in p["look"]
        assert (await get(client, "/api/position?id=90001&t=2030-01-01T00:00:00Z&station=0,0,0"))["t"] == 1893456000000
        await get(client, "/api/position?id=90001&t=yesterday", 400)
        assert "error" in await get(client, "/api/position", 400)
    run(tmp_path, body)


def test_passes_pass_and_export(tmp_path, monkeypatch):
    calls = []
    real = server.passes.predict
    monkeypatch.setattr(server.passes, "predict", lambda sat, *a: calls.append(sat.id) or real(sat, *a))

    async def body(app, client):
        start = NOW
        found = await get(client, f"/api/passes?from={start}&hours=48&min_el=5")
        assert found["passes"] and not found["truncated"] and len(calls) == 3
        assert all(p["los"] >= start and p["aos"] <= start + 48 * 3600e3 and p["max_el"] >= 5 for p in found["passes"])
        keys = {p["key"] for p in found["passes"]}
        assert all(a in keys and b in keys for a, b in found["conflicts"])
        high = await get(client, f"/api/passes?from={start + 1000}&hours=48&min_el=40")
        assert len(calls) == 3 and len(high["passes"]) < len(found["passes"])          # from the cache
        only = await get(client, f"/api/passes?from={start}&hours=48&ids=90002&station=40.4,-3.7,600&mask=10")
        assert {p["id"] for p in only["passes"]} <= {90002}
        monkeypatch.setattr(server, "MAX_SATELLITES", 2)
        assert (await get(client, "/api/passes"))["truncated"]
        await get(client, "/api/passes?ids=5", 404)
        await get(client, "/api/passes?station=7", 400)
        await get(client, "/api/passes?hours=100000", 400)

        p = found["passes"][1]
        one = await get(client, f"/api/pass?id={p['id']}&tca={p['tca']}")
        assert one["pass"]["key"] == p["key"] and one["mutual"] == []
        assert one["track"][0]["t"] == pytest.approx(one["pass"]["aos"]) and set(one["track"][0]) == {"t", "az", "el", "range", "rate", "sunlit"}
        assert "el" in one["sun"] and "az" in one["moon"]
        assert one["next"] is None or one["next"]["aos"] > one["pass"]["los"]
        assert one["previous"] is None or one["previous"]["los"] < one["pass"]["aos"]
        app.store.change(stations=[{"name": "A", "lat": 40.4, "lon": -3.7}, {"name": "B", "lat": 41.4, "lon": 2.2}], second_station=1)
        assert isinstance((await get(client, f"/api/pass?id={p['id']}&tca={p['tca']}"))["mutual"], list)
        await get(client, f"/api/pass?id={p['id']}&tca={p['los'] + 1800e3}", 404)

        async with client.get("/api/export?format=ics&hours=48") as r:
            assert r.status == 200 and r.content_type == "text/calendar" and "passes.ics" in r.headers["Content-Disposition"]
            assert (await r.text()).startswith("BEGIN:VCALENDAR")
        async with client.get("/api/export?format=csv") as r:
            assert r.status == 200 and r.content_type == "text/csv" and "satellite" in await r.text()
        await get(client, "/api/export?format=pdf", 400)
    run(tmp_path, body)


def test_sources_manual_and_transmitters(tmp_path):
    async def body(app, client):
        form = aiohttp.FormData()
        form.add_field("file", TLE.encode(), filename="mine.tle")
        added = await send(client, "POST", "/api/sources/file", data=form)
        assert added["count"] == 3 and added["source"]["name"] == "mine" and added["format"] == "tle"
        bad = aiohttp.FormData()
        bad.add_field("file", b"nothing here", filename="x.txt")
        await send(client, "POST", "/api/sources/file", 400, data=bad)
        sid = added["source"]["id"]
        assert (await send(client, "PATCH", f"/api/sources/{sid}", json={"name": "Other", "enabled": False}))["name"] == "Other"
        await send(client, "PATCH", f"/api/sources/{sid}", 400, json={"count": 5})
        await send(client, "PATCH", "/api/sources/nothing", 404, json={})
        await send(client, "DELETE", f"/api/sources/{sid}")
        await send(client, "DELETE", "/api/sources/manual", 400)
        assert await get(client, "/api/presets")

        hand = elements.to_tle(elements.design("BY HAND", 99001, NOW, 700)).rstrip("\n")
        assert (await send(client, "POST", "/api/manual", json={"text": hand}))["added"] == [{"id": 99001, "name": "BY HAND"}]
        given = {"name": "OBJECT", "id": 99002, "epoch_ms": NOW, "mean_motion": 15.2, "eccentricity": 0.001, "inclination": 97.5,
                 "raan": 10, "arg_perigee": 0, "mean_anomaly": 0}
        await send(client, "POST", "/api/manual", json={"elements": given})
        assert app.store.satellites[99002].elements.name == "OBJECT"
        planned = {"name": "PLANNED", "id": 99003, "perigee_km": 500, "apogee_km": "800", "raan": "123", "arg_perigee": "45", "ltan_hours": ""}
        await send(client, "POST", "/api/manual", json={"design": planned})
        e = app.store.satellites[99003].elements
        assert (e.raan, e.arg_perigee) == (123, 45) and e.eccentricity > 0.02 * 0.5
        await send(client, "POST", "/api/manual", 400, json={"elements": {**given, "eccentricity": 2}})
        await send(client, "POST", "/api/manual", 400, json={"elements": {**given, "mean_motion": "nan"}})
        await send(client, "POST", "/api/manual", 400, json={"text": "rubbish"})
        await send(client, "POST", "/api/manual", 400, data=b"{")
        await send(client, "DELETE", "/api/manual/99001")
        await send(client, "DELETE", "/api/manual/90001", 400)

        t = await send(client, "POST", "/api/transmitters", json={"sat": 90001, "description": "beacon", "downlink": 401700000})
        assert t["manual"] and t["uid"]
        assert (await get(client, "/api/satellites/90001"))["transmitters"][0]["downlink"] == 401700000
        await send(client, "DELETE", f"/api/transmitters/{t['uid']}")
        await send(client, "DELETE", f"/api/transmitters/{t['uid']}", 400)
        assert (await send(client, "POST", "/api/settings", json={"utc": True}))["utc"] is True
        await send(client, "POST", "/api/settings", 400, json={"nothing": 1})
    run(tmp_path, body)


def test_the_password_of_a_source_is_in_no_answer(tmp_path):
    secret = "s3cr3t-pass"

    async def tle(request):
        if request.headers.get("Authorization") != "Basic " + base64.b64encode(f"me:{secret}".encode()).decode():
            raise web.HTTPUnauthorized()
        return web.Response(text=TLE)

    async def body(app, client):
        remote = web.Application()
        remote.router.add_get("/tle", tle)
        async with TestServer(remote) as other:
            url = str(other.make_url("/tle")).replace("//", f"//me:{secret}@")
            answers = [await send(client, "POST", "/api/sources", json={"name": "private", "url": url})]
            answers.append(await send(client, "POST", "/api/sources/private/update"))
            assert answers[-1]["reason"] is None and answers[-1]["count"] == 3 and answers[-1]["has_password"]
            answers.append(await send(client, "PATCH", "/api/sources/private", json={"name": "still private", "url": answers[0]["url"]}))
            assert app.store.sources["private"].password == secret
            answers.append(await get(client, "/api/state"))
            answers.append(await get(client, "/api/satellites/90001"))
        assert secret not in json.dumps(answers)
    run(tmp_path, body, follow=False)


async def until(ws, kind):
    while True:
        m = json.loads((await ws.receive(timeout=5)).data)
        if m["type"] == kind:
            return m


def test_websocket(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + bytes(6_000_000)                 # larger than the default limit of aiohttp

    async def body(app, client):
        a, b = await client.ws_connect("/ws"), await client.ws_connect("/ws")
        assert (await until(a, "view"))["view"]["selected"] is None and await until(b, "view")
        await a.send_json({"type": "set", "selected": 90001, "live": False, "simMs": NOW, "rate": 10})
        for ws in (a, b):
            m = await until(ws, "view")
            assert m["view"]["selected"] == 90001 and m["view"]["rate"] == 10 and m["by"] == "user"
        await b.send_json({"type": "set", "camera": "nowhere"})
        assert "camera" in (await until(b, "error"))["error"]
        await b.send_str("not json")
        await until(b, "error")

        app.store.change(mask=3)
        app.store.change(mask=4)
        assert {(await a.receive_json(timeout=5))["type"] for _ in range(3)} == {"catalog", "passes", "sources"}
        with pytest.raises(asyncio.TimeoutError):
            await a.receive(timeout=0.4)

        await a.send_json({"type": "active"})
        await asyncio.sleep(0.1)
        shot = asyncio.ensure_future(app.pages.screenshot(10))
        n = (await until(a, "screenshot"))["id"]
        await a.send_json({"type": "screenshot", "id": n, "png": base64.b64encode(png).decode()})
        assert await shot == png
        shot = asyncio.ensure_future(app.pages.screenshot(10))
        await until(a, "screenshot")
        await a.close()
        with pytest.raises(LookupError):
            await shot
        await b.close()
        await asyncio.sleep(0.1)
        assert app.pages.count == 0
    run(tmp_path, body)


def test_who_may_enter(tmp_path):
    async def body(app, client):
        own = f"http://{client.host}:{client.port}"
        await get(client, "/api/state", headers={"Origin": own})
        for headers in ({"Origin": "http://evil.example"}, {"Origin": "null"}, {"Host": "evil.example"},
                        {"Host": "evil.example", "Origin": "http://evil.example"}):
            for method, path in (("GET", "/api/state"), ("POST", "/api/settings"), ("POST", "/mcp"), ("GET", "/ws"), ("GET", "/")):
                async with client.request(method, path, headers=headers, json={"utc": True}) as r:
                    assert r.status == 403, (method, path, headers)
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await client.ws_connect("/ws", headers={"Origin": "http://evil.example"})
        assert not app.store.settings.utc
    run(tmp_path, body)


def test_token(tmp_path):
    async def body(app, client):
        await get(client, "/api/state", 401)
        await get(client, "/api/state", 401, headers={"Authorization": "Bearer wrong"})
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await client.ws_connect("/ws")
        await get(client, "/api/state", headers={"Authorization": "Bearer t0ken", "Host": "my-computer:8070"})
        async with client.get("/static/globe/index.html?token=t0ken") as r:
            assert r.status == 200 and "websat=t0ken" in r.headers["Set-Cookie"] and "HttpOnly" in r.headers["Set-Cookie"]
        await get(client, "/api/state", headers={"Cookie": "websat=t0ken"})
    run(tmp_path, body, token="t0ken")


def test_static_files_and_headers(tmp_path, monkeypatch):
    static = tmp_path / "static"
    for name, text in (("index.html", "<script>var a = 1;</script><script src='static/app.js'></script>"), ("app.js", ""),
                       ("globe/lib/x.wasm", ""), ("globe/lib/x.json", "{}"), ("globe/lib/x.glb", "")):
        (static / name).parent.mkdir(parents=True, exist_ok=True)
        (static / name).write_text(text)
    (tmp_path / "secret.txt").write_text("no")
    monkeypatch.setattr(server, "STATIC", static)

    async def body(app, client):
        for path, mime, cache in (("/", "text/html", "no-cache"), ("/static/app.js", "text/javascript", "no-cache"),
                                  ("/static/globe/lib/x.wasm", "application/wasm", "max-age"),
                                  ("/static/globe/lib/x.json", "application/json", "max-age"),
                                  ("/static/globe/lib/x.glb", "model/gltf-binary", "max-age")):
            async with client.get(path) as r:
                assert r.status == 200 and r.content_type == mime and cache in r.headers["Cache-Control"], path
        async with client.get("/") as r:
            policy = r.headers["Content-Security-Policy"]
        assert "'sha256-" in policy and "'unsafe-eval'" not in policy and "worker-src 'self' blob:" in policy
        async with client.get("/static/globe/lib/x.json") as r:
            assert "'unsafe-eval'" in r.headers["Content-Security-Policy"]              # CesiumJS, only there
        for path in ("/static/..%2Fsecret.txt", "/static/%2e%2e/secret.txt", "/static/%2Fetc%2Fpasswd", "/static/nothing"):
            async with client.get(path) as r:
                assert r.status == 404, path
    run(tmp_path / "data", body, follow=False)


def test_pages_have_the_name_and_the_icon(tmp_path):
    async def body(app, client):
        for page, icon in (("/", "static/favicon.svg"), ("/static/globe/index.html", "../favicon.svg")):
            async with client.get(page) as r:
                html = await r.text()
            assert "Lizard Sat</title>" in html and f'type="image/svg+xml" href="{icon}"' in html, page
        for path, mime in (("/static/favicon.svg", "image/svg+xml"), ("/static/logo.svg", "image/svg+xml")):
            async with client.get(path) as r:
                assert r.status == 200 and r.content_type == mime, path
        async with client.get("/favicon.ico") as r:
            assert (await r.read())[:4] == b"\0\0\1\0"
    run(tmp_path, body, follow=False)


def test_only_one_server_in_a_folder(tmp_path):
    held, other = lock(tmp_path, "http://localhost:1234/?token=abc")
    assert held and other is None
    with held:
        r = subprocess.run([sys.executable, "-m", "websat", "--folder", str(tmp_path), "--no-browser", "--port", "0"], capture_output=True,
                           text=True, timeout=60, env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path)})
        assert r.returncode == 1 and "already running: http://localhost:1234/?token=abc" in r.stderr
    held, other = lock(tmp_path, "x")
    assert held
    held.close()
