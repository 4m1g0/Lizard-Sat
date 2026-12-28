import asyncio
import json
import socket
import time

import aiohttp
import pytest
from aiohttp import web

from websat import fetch, store as module
from websat.elements import to_tle
from websat.orbit import Elements, Station
from websat.radio import Transmitter
from websat.store import HOUR_MS, Store

EPOCH = 1_766_000_000_000.0


def elements(number=66779, name="FOSSASAT-2E22", age=0.0, intl="2025-009AB"):
    return Elements(name, number, EPOCH - age, 15.2, 0.001, 97.4, 10.0, 20.0, 30.0, intl_des=intl)


def tle(*items):
    return "\n".join(to_tle(e) for e in items or [elements()]) + "\n"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No test may reach Celestrak or SatNOGS."""
    monkeypatch.setattr(module, "DEFAULT_SOURCES", ())
    monkeypatch.setattr(module, "SATNOGS_URL", "http://127.0.0.1:1/none")


class Server:
    """Answers each path with what `pages[path]` returns for the request."""

    def __init__(self, host="127.0.0.1"):
        self.host, self.pages, self.requests = host, {}, []

    async def __aenter__(self):
        async def handle(request):
            self.requests.append(request)
            return await self.pages[request.path](request)
        app = web.Application()
        app.router.add_route("GET", "/{path:.*}", handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, 0).start()
        self.port = self.runner.addresses[0][1]
        return self

    async def __aexit__(self, *_):
        await self.runner.cleanup()

    def url(self, path, host=None):
        return f"http://{host or self.host}:{self.port}{path}"

    def text(self, path, body, status=200, **headers):
        async def page(_):
            return web.Response(text=body, status=status, headers=headers)
        self.pages[path] = page

    def redirect(self, path, location):
        self.text(path, "", 302, Location=location)


def run(test, tmp_path, **options):
    async def main():
        async with Server() as server:
            store = Store(tmp_path, **options)
            try:
                await store.start()
                await test(server, store)
            finally:
                await store.close()
    asyncio.run(main())


def test_first_run_has_the_default_sources(tmp_path, monkeypatch):
    monkeypatch.undo()
    store = Store(tmp_path)
    assert list(store.sources) == ["stations", "amateur", "weather", "fossa", "manual"]
    assert store.sources["fossa"].url == "https://celestrak.org/NORAD/elements/gp.php?NAME=FOSSA&FORMAT=json"
    assert store.settings.follow == "source:stations" and store.station.name == "Madrid"
    assert (tmp_path / "sources.json").stat().st_mode & 0o777 == 0o600


def test_download_conditional_and_wrong_content_keeps_the_old(tmp_path):
    async def test(server, store):
        async def page(request):
            if request.headers.get("If-None-Match") == '"v1"':
                return web.Response(status=304)
            return web.Response(text=tle(), headers={"ETag": '"v1"'})
        server.pages["/a"] = page
        source = await store.add_url("Mine", server.url("/a"), 3)
        assert await store.update(source.id) is None
        assert (source.id, source.count, source.error) == ("mine", 1, None)
        assert source.newest_epoch == pytest.approx(EPOCH, abs=1) and 66779 in store.satellites
        first, satellite = source.fetched, store.satellites[66779]
        assert (tmp_path / "sources" / "mine.txt").read_text() == tle()

        await asyncio.sleep(0.01)
        assert await store.update(source.id, force=True) is None
        assert len(server.requests) == 2 and store.sources["mine"].fetched > first
        assert store.satellites[66779] is satellite

        server.text("/a", "<html>oops</html>")
        reason = await store.update(source.id, force=True)
        assert reason.startswith("No satellites") and store.sources["mine"].error == reason
        assert store.satellites[66779] is satellite and (tmp_path / "sources" / "mine.txt").read_text() == tle()

        server.text("/a", "Server broke\nsecond line", 500)
        assert await store.update(source.id, force=True) == "HTTP 500: Server broke"
    run(test, tmp_path, auto=False)


def test_automatic_update_waits(tmp_path):
    async def test(server, store):
        server.text("/a", tle())
        source = await store.add_url("a", server.url("/a"), 3)
        await store.update(source.id)
        await store.update(source.id)
        assert len(server.requests) == 1
        source.fetched -= 4 * HOUR_MS
        server.text("/a", "no", 404)
        assert await store.update(source.id) == "HTTP 404: no"
        assert await store.update(source.id) is None and len(server.requests) == 2
        source.tried -= 11 * 60_000
        assert await store.update(source.id) and len(server.requests) == 3
    run(test, tmp_path, auto=False)


def test_start_downloads_the_due_sources(tmp_path):
    async def main():
        async with Server() as server:
            server.text("/a", tle())
            (tmp_path / "sources.json").write_text(json.dumps([{"id": "a", "name": "A", "kind": "url", "url": server.url("/a"), "unknown": 1}]))
            server.text("/db", json.dumps([]))
            module.SATNOGS_URL = server.url("/db")
            store = Store(tmp_path)
            await store.start()
            for _ in range(200):
                if store.satellites and store.transmitters_error:
                    break
                await asyncio.sleep(0.02)
            await store.close()
            assert 66779 in store.satellites and store.transmitters_error
    asyncio.run(main())


def test_celestrak_limit_also_when_forced(tmp_path):
    (tmp_path / "sources.json").write_text(json.dumps([{"id": "c", "name": "C", "kind": "url", "url": module.GP + "?GROUP=x",
                                                        "fetched": time.time() * 1000}]))
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "c.txt").write_text(tle())

    async def test(server, store):
        assert "next download possible at" in await store.update("c", force=True)
        assert await store.update("c") is None
    run(test, tmp_path, auto=False)
    assert module.min_hours("https://celestrak.org/x") == 2 and module.min_hours("https://notcelestrak.org/x") == 1


def test_one_download_per_host(tmp_path):
    async def test(server, store):
        running, most = 0, 0

        async def slow(_):
            nonlocal running, most
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.05)
            running -= 1
            return web.Response(text=tle())
        server.pages["/a"] = server.pages["/b"] = slow
        a = await store.add_url("a", server.url("/a"))
        b = await store.add_url("b", server.url("/b"))
        await asyncio.gather(store.update(a.id), store.update(a.id), store.update(b.id))
        assert most == 1 and len(server.requests) == 2
    run(test, tmp_path, auto=False)


def test_size_limit_after_decompression_and_redirect_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "MAX_BYTES", 100_000)

    async def test(server, store):
        async def bomb(_):
            response = web.Response(text="x" * 1_000_000)
            response.enable_compression(web.ContentCoding.gzip)
            return response
        server.pages["/big"] = bomb
        server.redirect("/loop", "/loop")
        with pytest.raises(fetch.FetchError, match="Larger than"):
            await fetch.get(server.url("/big"))
        with pytest.raises(fetch.FetchError, match="Too many redirects"):
            await fetch.get(server.url("/loop"))
        assert len(server.requests) == 1 + 6
        server.redirect("/file", "file:///etc/passwd")
        with pytest.raises(fetch.FetchError, match="only http"):
            await fetch.get(server.url("/file"))
        for bad in ("ftp://x/y", "http://", "https://host:99999999/"):
            with pytest.raises(ValueError):
                await store.add_url("bad", bad)
    run(test, tmp_path, auto=False)


def test_credentials_only_to_the_same_host(tmp_path):
    async def test(server, store):
        server.redirect("/same", server.url("/target"))
        server.redirect("/other", server.url("/target", "localhost"))
        server.text("/target", tle())
        await fetch.get(server.url("/same"), "u", "p")
        assert server.requests[-1].headers["Authorization"] == "Basic dTpw"
        await fetch.get(server.url("/other"), "u", "p")
        assert server.requests[-2].headers["Authorization"] == "Basic dTpw" and "Authorization" not in server.requests[-1].headers
        source = await store.add_url("s", f"http://me:secret@127.0.0.1:{server.port}/target")
        await store.update(source.id)
        assert (source.user, source.password, source.url) == ("me", "secret", server.url("/target"))
        assert "Authorization" in server.requests[-1].headers
        edited = await store.edit_source(source.id, url=server.url("/target", "localhost"))
        assert (edited.user, edited.password) == ("", "")
        await store.update(source.id)
        assert "Authorization" not in server.requests[-1].headers
    run(test, tmp_path, auto=False)
    from yarl import URL
    assert not fetch.keep_credentials(URL("https://a/"), URL("http://a/"))
    assert fetch.keep_credentials(URL("http://a/"), URL("https://a/"))


def test_edited_while_downloading(tmp_path):
    async def test(server, store):
        async def slow(_):
            await asyncio.sleep(0.1)
            return web.Response(text=tle(elements(1, "OLD")))
        server.pages["/old"] = slow
        server.text("/new", tle(elements(2, "NEW")))
        source = await store.add_url("s", server.url("/old"))
        await asyncio.sleep(0.03)
        await store.edit_source(source.id, url=server.url("/new"))
        for _ in range(100):
            if store.satellites:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.1)
        assert list(store.satellites) == [2]
    run(test, tmp_path, auto=False)


def test_files_manual_follow_find(tmp_path):
    async def test(server, store):
        with pytest.raises(ValueError, match="No satellites"):
            await store.add_file("x", "nothing here")
        first, parsed = await store.add_file("Fossa ñ/..", "\ufeff" + tle(elements(), elements(66780, "FOSSASAT-2E23")))
        assert first.id == "fossa-n" and len(parsed.elements) == 2
        older, _ = await store.add_file("fossa n", tle(elements(age=HOUR_MS), elements(5, "A FOSSASAT", intl="1958-002B")))
        assert older.id == "fossa-n-2" and len(store.satellites) == 3
        assert store.source_of(66779).id == first.id

        for query in ("FOSSASAT 2E22", "fossasat-2e22", "66779", 66779, "2e22"):
            assert [s.elements.id for s in store.find(query)] == [66779], query
        assert [s.elements.id for s in store.find("fossasat")] == [66779, 66780, 5]
        assert store.find("1958-002")[0].elements.id == 5 and store.find("  ") == [] and len(store.find("fossa", limit=2)) == 2

        store.change(follow=f"source:{older.id}")
        assert [s.elements.id for s in store.followed()] == [5, 66779]
        assert store.followed()[1].elements.epoch_ms < store.satellites[66779].elements.epoch_ms
        store.change(follow="source:gone")
        assert len(store.followed()) == 3
        store.change(follow="favourites", favourites=[66780, 1])
        assert [s.elements.id for s in store.followed()] == [66780]
        store.change(follow="group:g", groups={"g": {"name": "G", "members": [5]}})
        assert [s.elements.id for s in store.followed()] == [5]

        await store.add_file("ignored", tle(elements(7, "SEVEN")), replace=older.id)
        assert sorted(store.satellites) == [7, 66779, 66780]
        await store.add_manual([elements(8, "HAND")])
        assert store.source_of(8).id == "manual" and store.sources["manual"].count == 1
        with pytest.raises(ValueError):
            await store.remove_manual(9)
        await store.edit_source(first.id, enabled=False)
        assert sorted(store.satellites) == [7, 8]
        with pytest.raises(ValueError):
            await store.remove_source("manual")
        await store.remove_source(older.id)
        await store.remove_manual(8)
        assert not store.satellites and not (tmp_path / "sources" / f"{older.id}.txt").exists()
    run(test, tmp_path, auto=False)


@pytest.mark.parametrize("bad", [
    {"mask": -1}, {"mask": float("nan")}, {"station": 1}, {"station": True}, {"second_station": 3}, {"pass_hours": 0}, {"pass_hours": 1.5},
    {"stations": []}, {"stations": [{"name": "x", "lat": 91, "lon": 0}]}, {"follow": "nothing"}, {"favourites": ["1"]},
    {"groups": {"g": {}}}, {"utc": 1}, {"nonsense": 1},
])
def test_change_validates(tmp_path, bad):
    store = Store(tmp_path)
    with pytest.raises(ValueError):
        store.change(**bad)
    assert store.settings == module.Settings() and not (tmp_path / "settings.json").exists()


def test_shorter_station_list(tmp_path):
    store = Store(tmp_path)
    store.change(stations=[Station("a", 0, 0), {"name": "b", "lat": 1, "lon": 2}], station=1, second_station=1)
    assert store.station.name == "b"
    store.change(stations=[Station("c", 0, 0)])
    assert (store.station.name, store.settings.second_station) == ("c", None)


def test_restart_keeps_everything(tmp_path):
    heard = Transmitter("", 66779, "mine", downlink=401_700_000)

    async def first(server, store):
        server.text("/a", tle(), ETag='"v1"')
        store.change(stations=[Station("Home", 1.0, 2.0, 3.0)], favourites=[66779], follow="favourites", utc=True)
        source = await store.add_url("web", server.url("/a"), 6, "u", "p")
        await store.update(source.id)
        await store.add_file("file", tle(elements(2, "TWO")))
        await store.add_manual([elements(3, "THREE")])
        store.save_transmitter(heard)

    async def second(server, store):
        assert sorted(store.satellites) == [2, 3, 66779] and [s.elements.id for s in store.followed()] == [66779]
        web_source = store.sources["web"]
        assert (web_source.password, web_source.update_hours, web_source.count) == ("p", 6, 1) and web_source.fetched > 0
        assert store.station == Station("Home", 1.0, 2.0, 3.0) and store.settings.utc
        assert [t.description for t in store.transmitters[66779]] == ["mine"]
        saved = {r["id"]: r for r in json.loads((tmp_path / "sources.json").read_text())}
        assert saved["web"]["etag"] == '"v1"'
    run(first, tmp_path, auto=False)
    run(second, tmp_path, auto=False)


def test_corrupt_files(tmp_path):
    (tmp_path / "sources").mkdir()
    for name, content in [("settings.json", "{"), ("manual.json", "[1]"), ("transmitters_user.json", "3"), ("transmitters.json", "zz")]:
        (tmp_path / name).write_text(content)
    (tmp_path / "sources" / "f.txt").write_text("garbage")
    (tmp_path / "sources.json").write_text(json.dumps([{"id": "f", "name": "F", "kind": "file", "fetched": 5, "count": 1}]))

    async def test(server, store):
        assert store.settings == module.Settings() and not store.satellites
        assert store.sources["f"].error and store.sources["f"].count == 0
    run(test, tmp_path, auto=False)
    for name in ("settings.json", "manual.json", "transmitters_user.json", "transmitters.json", "sources/f.txt"):
        assert (tmp_path / f"{name}.bad").exists(), name
    (tmp_path / "sources.json").write_text(json.dumps([{"id": "../x", "name": "x", "kind": "file"}]))
    assert list(Store(tmp_path).sources) == ["manual"] and (tmp_path / "sources.json.bad").exists()


def test_transmitters(tmp_path, monkeypatch):
    entry = {"uuid": "abc", "norad_cat_id": 66779, "description": "Telemetry", "downlink_low": 401700000, "mode": "LoRa", "alive": True,
             "type": "Transmitter", "status": "active"}

    async def test(server, store):
        server.text("/db", json.dumps([entry]))
        monkeypatch.setattr(module, "SATNOGS_URL", server.url("/db"))
        assert await store.update_transmitters() is None
        assert await store.update_transmitters() is None and len(server.requests) == 1
        assert [t.uid for t in store.transmitters[66779]] == ["abc"]
        store.save_transmitter(Transmitter("abc", 66779, "corrected"))
        assert [(t.description, t.manual) for t in store.transmitters[66779]] == [("corrected", True)]
        store.remove_transmitter("abc")
        assert store.transmitters[66779][0].description == "Telemetry"
        with pytest.raises(ValueError):
            store.remove_transmitter("abc")
        server.text("/db", "<html>")
        assert await store.update_transmitters(force=True) and store.transmitters_error
        assert store.transmitters[66779][0].description == "Telemetry"
    run(test, tmp_path, auto=False)

    async def restarted(server, store):
        assert [t.uid for t in store.transmitters[66779]] == ["abc"] and store.transmitters_fetched > 0
    run(restarted, tmp_path, auto=False)


class Names(aiohttp.abc.AbstractResolver):
    """A resolver that knows the names of the test; each look up of a name takes its next address, the last one stays."""

    def __init__(self, table):
        self.table = table

    async def resolve(self, host, port=0, family=0):
        ips = self.table[host]
        ip = ips.pop(0) if len(ips) > 1 else ips[0]
        return [{"hostname": host, "host": ip, "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass


def test_is_public():
    for bad in ("127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::", "::1",
                "fe80::1%eth0", "fc00::1", "fec0::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::127.0.0.1", "::ffff:0:127.0.0.1",
                "64:ff9b::7f00:1", "2002:c0a8:101::1", "localhost", "127.1"):
        assert not fetch.is_public(bad), bad
    for good in ("8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"):
        assert fetch.is_public(good), good


def test_public_only_refuses_local_addresses(tmp_path):
    async def test(server, store):
        server.text("/secret", "password of the router")
        for host in ("127.0.0.1", "localhost", "[::1]", "[::ffff:127.0.0.1]", "127.1", "2130706433", "0.0.0.0", "127.0.0.1."):
            with pytest.raises(fetch.FetchError) as error:
                await fetch.get(f"http://{host}:{server.port}/secret", public_only=True)
            assert "router" not in str(error.value), host
        assert not server.requests
        source = await store.add_url("s", server.url("/secret"), public_only=True)
        assert await store.update(source.id) == fetch.REFUSED and not server.requests
    run(test, tmp_path, auto=False)


def test_public_only_at_every_hop(tmp_path, monkeypatch):
    """127.0.0.1 stands for the internet and 127.0.0.2 for the local network."""
    monkeypatch.setattr(fetch, "is_public", lambda ip: ip == "127.0.0.1")
    names = {"public.example": ["127.0.0.1"], "inside.example": ["127.0.0.2"], "rebind.example": ["127.0.0.1", "127.0.0.2"]}
    monkeypatch.setattr(fetch, "resolver_factory", lambda: Names(names))

    async def test(server, store):
        async with Server("127.0.0.2") as inside:
            inside.text("/secret", "password of the router", 500)
            server.text("/tle", tle())
            server.redirect("/literal", inside.url("/secret"))
            server.redirect("/name", inside.url("/secret", "inside.example"))
            server.redirect("/bad", "http://host:password-of-the-router/")
            for path in ("/literal", "/name"):
                with pytest.raises(fetch.FetchError, match="^Refused"):
                    await fetch.get(server.url(path, "public.example"), public_only=True)
            with pytest.raises(fetch.FetchError, match=r"^HTTP 302: redirect to an invalid address \(only http and https\)$"):
                await fetch.get(server.url("/bad", "public.example"), public_only=True)
            source = await store.add_url("s", inside.url("/tle", "rebind.example").replace(str(inside.port), str(server.port)), public_only=True)
            assert await store.update(source.id) is None and store.satellites
            # The name points now to the local network
            assert await store.update(source.id, force=True) == fetch.REFUSED
            assert not inside.requests

            # Kept after a restart; another address given by the user lifts the limit
            assert Store(tmp_path, auto=False).sources["s"].public_only
            assert (await store.edit_source("s", name="S", url=source.url)).public_only
            edited = await store.edit_source("s", url=inside.url("/secret"))
            assert not edited.public_only
            assert await store.update("s") == "HTTP 500: password of the router" and len(inside.requests) == 1
    run(test, tmp_path, auto=False)
