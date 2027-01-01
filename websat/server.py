"""Web server: the page, the REST API and the WebSocket that keeps every page looking at the same."""
from __future__ import annotations

import asyncio
import base64
import colorsys
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import WSMsgType, web

from . import elements, export, passes
from .mcp import http as mcp
from .orbit import Elements, Satellite, Station, body_look
from .radio import Transmitter
from .store import Source, Store
from .view import Pages

log = logging.getLogger("websat")
STATIC = Path(__file__).parent / "static"
LOCAL = {"localhost", "127.0.0.1", "::1"}
MIME = {".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
        ".wasm": "application/wasm", ".glb": "model/gltf-binary", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
        ".xml": "application/xml"}
TILES = ("https://*.arcgisonline.com https://tile.openstreetmap.org https://*.tile.openstreetmap.org "
         "https://*.basemaps.cartocdn.com https://gibs.earthdata.nasa.gov")
MAX_SATELLITES = 400                            # in one request of passes
MAX_HOURS = 24 * 31
MAX_CONFLICTS = 1000
MAX_WS = 20 * 1024 * 1024
MAX_UPLOAD = 20 * 1024 * 1024
DEBOUNCE = 0.2
HOUR, DAY = 3_600_000, 86_400_000
TELL = {"settings": ("sources", "catalog", "passes"), "catalog": ("catalog", "passes"), "sources": ("sources",), "transmitters": ("catalog",)}


def error(status: int, text: str) -> web.Response:
    return web.json_response({"error": text}, status=status)


def color(sat_id: int) -> str:
    """The same as in Lizard Sat for Android."""
    r, g, b = colorsys.hls_to_rgb((sat_id * 137.508) % 360 / 360, 0.68, 0.75)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


def public(source: Source) -> dict:
    d = asdict(source)
    d["has_password"] = bool(d.pop("password"))
    return d


def pass_json(p: passes.Pass) -> dict:
    return {**asdict(p), "key": p.key}


def parse_time(text: str) -> float:
    """Unix ms, or ISO 8601 (UTC when it has no zone)."""
    try:
        t = float(text)
    except ValueError:
        d = datetime.fromisoformat(text.strip().replace(" ", "+").replace("Z", "+00:00"))       # "+" arrives as a space
        t = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp() * 1000
    if not -4e11 <= t <= 4.1e12:
        raise ValueError("time out of range")
    return t


def number(query, name: str, default: float, low: float, high: float) -> float:
    v = float(query.get(name, default))
    if not low <= v <= high:
        raise ValueError(f"{name} must be between {low:g} and {high:g}")
    return v


def orbit_summary(e: Elements) -> dict:
    perigee, apogee = elements.heights(e)
    period = 1440 / e.mean_motion
    if e.eccentricity >= 0.25:
        kind = "HEO"
    elif 0.99 <= e.mean_motion <= 1.01:
        kind = "GEO" if e.inclination < 5 and e.eccentricity < 0.01 else "GSO"
    elif period >= 128:
        kind = "MEO" if apogee < 35786 else "HEO"
    else:
        kind = "SSO" if 96 <= e.inclination <= 100 else "LEO"
    return {"period_min": period, "apogee_km": apogee, "perigee_km": perigee, "type": kind}


def make_elements(d: dict) -> Elements:
    known = {f.name: f for f in fields(Elements)}
    if not isinstance(d, dict) or d.keys() - known.keys():
        raise ValueError(f"elements must be an object with {', '.join(known)}")
    kinds = {"str": str, "int": int, "float": float}
    e = Elements(**{k: kinds[known[k].type](v) for k, v in d.items()})
    if not all(math.isfinite(v) for v in asdict(e).values() if isinstance(v, float)):
        raise ValueError("the elements must be finite numbers")
    if not (0 < e.id <= 999_999_999 and 0 < e.mean_motion < 20 and 0 <= e.eccentricity < 1 and 0 <= e.inclination <= 180):
        raise ValueError("elements out of range: id, mean_motion (rev/day), eccentricity or inclination")
    return e


class PassCache:
    """Passes of one satellite in a window of whole hours, so that the frequent requests with "from now" find them done."""

    def __init__(self, size: int = 1200) -> None:
        self.size = size
        self.kept: OrderedDict[tuple, list[passes.Pass]] = OrderedDict()
        self.lock = asyncio.Lock()              # one calculation at a time: the next request finds it done

    async def get(self, sats: list[Satellite], station: Station, start: float, end: float, mask: float) -> list[passes.Pass]:
        """Passes with some part between start and end, by AOS."""
        a, b = math.floor(start / HOUR) * HOUR, math.ceil(end / HOUR) * HOUR
        async with self.lock:
            keys = [(s.elements, station, mask, a, b) for s in sats]
            found = {k: self.kept[k] for k in keys if k in self.kept}
            missing = [(k, s) for k, s in zip(keys, sats) if k not in found]
            if missing:
                found.update(await asyncio.to_thread(lambda: [(k, passes.predict(s, station, a, b, mask)) for k, s in missing]))
            for k in keys:
                self.kept[k] = found[k]
                self.kept.move_to_end(k)
            while len(self.kept) > self.size:
                self.kept.popitem(last=False)
        return sorted((p for k in keys for p in found[k] if p.los >= start and p.aos <= end), key=lambda p: p.aos)


class App:
    def __init__(self, folder: Path, token: str = "", auto: bool = True) -> None:
        self.token = token
        self.store = Store(folder, self.changed, auto)
        self.pages = Pages()
        self.box = None                         # made at the first call of an assistant
        self.passes = PassCache()
        self.dirty: set[str] = set()
        self.sockets: set[web.WebSocketResponse] = set()

    def toolbox(self):
        from .mcp.tools import Toolbox
        self.box = Toolbox(self.store, self.pages)
        return self.box

    # ---------------------------------------------------------------- life
    async def start(self, _app) -> None:
        await self.store.start()

    async def shutdown(self, _app) -> None:
        for ws in list(self.sockets):
            await ws.close()

    async def cleanup(self, _app) -> None:
        await self.store.close()

    def changed(self, kind: str) -> None:
        """Several changes in a row make one message of each kind."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return                              # while loading there is no page to tell
        if not self.dirty:
            loop.call_later(DEBOUNCE, self.flush)
        self.dirty.update(TELL[kind])

    def flush(self) -> None:
        kinds, self.dirty = self.dirty, set()
        for kind in sorted(kinds):
            self.pages.tell(kind)

    # ---------------------------------------------------------------- arguments
    def satellite(self, sat_id) -> Satellite:
        sat = self.store.satellites.get(int(sat_id))
        if sat is None:
            raise web.HTTPNotFound(text=f"satellite {sat_id} is not in the catalogue")
        return sat

    def source(self, req) -> Source:
        s = self.store.sources.get(req.match_info["id"])
        if s is None:
            raise web.HTTPNotFound(text="that source does not exist")
        return s

    def station_of(self, query) -> Station:
        text = query.get("station", "")
        if not text:
            return self.store.station
        if "," in text:
            lat, lon, *alt = (float(x) for x in text.split(","))
            alt_m = alt[0] if alt else 0.0
            if not (-90 <= lat <= 90 and -180 <= lon <= 180 and -500 <= alt_m <= 100_000):
                raise ValueError("station must be lat,lon,alt in degrees and metres")
            return Station("", lat, lon, alt_m)
        stations, i = self.store.settings.stations, int(text)
        if not 0 <= i < len(stations):
            raise ValueError(f"there is no station {i}")
        return stations[i]

    async def filtered(self, query) -> tuple[list[passes.Pass], Station, bool]:
        """(passes, station, truncated) of the common filters."""
        settings, station = self.store.settings, self.station_of(query)
        start = parse_time(query["from"]) if query.get("from") else time.time() * 1000
        hours = number(query, "hours", settings.pass_hours, 0.01, MAX_HOURS)
        min_el = number(query, "min_el", settings.min_max_el, 0, 90)
        mask = number(query, "mask", settings.mask, -5, 90)
        if query.get("ids"):
            sats = [self.satellite(i) for i in dict.fromkeys(query["ids"].split(",")) if i]
        else:
            sats = self.store.followed()
        found = await self.passes.get(sats[:MAX_SATELLITES], station, start, start + hours * HOUR, mask)
        return [p for p in found if p.max_el >= min_el], station, len(sats) > MAX_SATELLITES

    # ---------------------------------------------------------------- state and satellites
    async def h_state(self, _req) -> web.Response:
        store = self.store
        return web.json_response({
            "settings": asdict(store.settings), "view": self.pages.view.json(),
            "sources": [{**public(s), "updating": s.id in store.updating} for s in store.sources.values()],
            "transmitters": {"fetched": store.transmitters_fetched, "error": store.transmitters_error},
            "station": asdict(store.station),
            "counts": {"satellites": len(store.satellites), "followed": len(store.followed()), "pages": self.pages.count}})

    async def h_settings(self, req) -> web.Response:
        body = await self.body(req)
        self.store.change(**body)
        return web.json_response(asdict(self.store.settings))

    async def h_satellites(self, req) -> web.Response:
        sats = self.store.followed() if req.query.get("view", "1") != "0" else sorted(self.store.satellites.values(), key=lambda s: s.elements.name)
        out = []
        for s in sats:
            e, source = s.elements, self.store.source_of(s.elements.id)
            out.append({"id": e.id, "name": e.name, "color": color(e.id), "epochMs": e.epoch_ms, "source": source.id if source else None,
                        "omm": elements.to_omm(e)})
        res = web.json_response(out)
        res.enable_compression()
        return res

    async def h_satellite(self, req) -> web.Response:
        e = self.satellite(req.match_info["id"]).elements
        source = self.store.source_of(e.id)
        return web.json_response({
            "id": e.id, "name": e.name, "color": color(e.id), "elements": asdict(e), "tle": elements.to_tle(e), "orbit": orbit_summary(e),
            "transmitters": [asdict(t) for t in self.store.transmitters.get(e.id, [])], "source": public(source) if source else None})

    # ---------------------------------------------------------------- passes
    async def h_passes(self, req) -> web.Response:
        found, _, truncated = await self.filtered(req.query)

        def build() -> str:
            pairs = passes.conflicts(found)[:MAX_CONFLICTS]
            return json.dumps({"passes": [pass_json(p) for p in found], "truncated": truncated, "conflicts": [[a.key, b.key] for a, b in pairs]})
        res = web.Response(text=await asyncio.to_thread(build), content_type="application/json")
        res.enable_compression()
        return res

    async def h_pass(self, req) -> web.Response:
        q, settings = req.query, self.store.settings
        sat, station, tca = self.satellite(q["id"]), self.station_of(q), parse_time(q["tca"])
        mask = number(q, "mask", settings.mask, -5, 90)
        min_el = number(q, "min_el", settings.min_max_el, 0, 90)
        around = await self.passes.get([sat], station, tca - 3 * DAY, tca + 3 * DAY, mask)
        p = min(around, key=lambda x: abs(x.tca - tca), default=None)
        if p is None or not p.aos - 60_000 <= tca <= p.los + 60_000:
            return error(404, "there is no pass of that satellite at that time")
        others = [x for x in around if x.max_el >= min_el]
        second = settings.second_station
        other = settings.stations[second] if second is not None and 0 <= second < len(settings.stations) else None

        def build() -> dict:
            look = {body: body_look(station, body, p.tca) for body in ("sun", "moon")}
            return {"pass": pass_json(p), "track": passes.track(sat, station, p),
                    **{body: {"az": float(x.az), "el": float(x.el)} for body, x in look.items()},
                    "previous": next((pass_json(x) for x in reversed(others) if x.los < p.aos), None),
                    "next": next((pass_json(x) for x in others if x.aos > p.los), None),
                    "mutual": passes.mutual(sat, station, other, p.aos, p.los, mask) if other else []}
        return web.json_response(await asyncio.to_thread(build))

    async def h_position(self, req) -> web.Response:
        sat = self.satellite(req.query["id"])
        t = parse_time(req.query["t"]) if req.query.get("t") else time.time() * 1000
        now = sat.now(self.station_of(req.query), t)
        return web.json_response(now) if now else error(422, "the orbit cannot be computed at that time (decayed)")

    async def h_export(self, req) -> web.Response:
        kind = req.query.get("format", "ics")
        if kind not in ("ics", "csv"):
            raise ValueError("format must be ics or csv")
        found, station, _ = await self.filtered(req.query)
        text = await asyncio.to_thread(getattr(export, kind), found, station)
        return web.Response(body=text.encode(), headers={"Content-Type": f"text/{'calendar' if kind == 'ics' else 'csv'}; charset=utf-8",
                                                         "Content-Disposition": f'attachment; filename="passes.{kind}"'})

    # ---------------------------------------------------------------- sources, satellites by hand, frequencies
    @staticmethod
    async def body(req) -> dict:
        m = await req.json()
        if not isinstance(m, dict):
            raise ValueError("a JSON object expected")
        return m

    async def h_presets(self, _req) -> web.Response:
        return web.json_response(self.store.presets)

    async def h_add_source(self, req) -> web.Response:
        m = await self.body(req)
        s = await self.store.add_url(str(m.get("name") or ""), str(m["url"]), m.get("update_hours", 12), str(m.get("user") or ""),
                                     str(m.get("password") or ""))
        return web.json_response(public(s))

    async def h_edit_source(self, req) -> web.Response:
        s, m = self.source(req), await self.body(req)
        return web.json_response(public(await self.store.edit_source(s.id, **m)))

    async def h_remove_source(self, req) -> web.Response:
        await self.store.remove_source(self.source(req).id)
        return web.json_response({})

    async def h_update_source(self, req) -> web.Response:
        s = self.source(req)
        reason = await self.store.update(s.id, force=True)
        return web.json_response({**public(self.store.sources[s.id]), "reason": reason})

    async def h_source_file(self, req) -> web.Response:
        """multipart: file, and optionally name and replace (the id of a source)."""
        if not req.content_type.startswith("multipart/"):
            raise ValueError("multipart/form-data with a file expected")
        form = await req.post()
        upload = form.get("file")
        if not isinstance(upload, web.FileField):
            raise ValueError("the file is missing")
        data = upload.file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise ValueError("the file is too large (20 MB at most)")
        replace = str(form.get("replace") or "") or None
        if replace and replace not in self.store.sources:
            raise web.HTTPNotFound(text="that source does not exist")
        name = str(form.get("name") or "").strip() or Path(upload.filename).stem
        source, parsed = await self.store.add_file(name, data.decode("utf-8-sig", "replace"), replace)
        return web.json_response({"source": public(source), "count": len(parsed.elements), "errors": parsed.errors[:20], "format": parsed.format})

    async def h_add_manual(self, req) -> web.Response:
        m, errors = await self.body(req), []
        if "text" in m:
            parsed = await asyncio.to_thread(elements.parse, str(m["text"]))
            found, errors = parsed.elements, parsed.errors[:20]
        elif "design" in m:
            d = m["design"]
            found = [elements.design(str(d["name"]), int(d["id"]), float(d.get("epoch_ms") or time.time() * 1000), float(d["perigee_km"]),
                                     *(None if d.get(k) in (None, "") else float(d[k]) for k in ("apogee_km", "inclination", "raan", "ltan_hours")),
                                     float(d.get("arg_perigee") or 0))]
        else:
            given = m["elements"]
            found = [make_elements(d) for d in (given if isinstance(given, list) else [given])]
        if not found:
            raise ValueError("no elements found" + (f": {'; '.join(errors[:3])}" if errors else ""))
        await self.store.add_manual(found)
        return web.json_response({"added": [{"id": e.id, "name": e.name} for e in found], "errors": errors})

    async def h_remove_manual(self, req) -> web.Response:
        await self.store.remove_manual(int(req.match_info["id"]))
        return web.json_response({})

    async def h_save_transmitter(self, req) -> web.Response:
        m = await self.body(req)
        known = {f.name for f in fields(Transmitter)}
        if m.keys() - known:
            raise ValueError(f"unknown field {', '.join(sorted(m.keys() - known))}")
        t = Transmitter(**{**m, "uid": str(m.get("uid") or f"manual-{secrets.token_hex(6)}"), "sat": int(m["sat"]),
                           "description": str(m.get("description") or ""), "manual": True})
        for k in ("downlink", "downlink_high", "uplink", "uplink_high"):
            if getattr(t, k) is not None:
                setattr(t, k, int(getattr(t, k)))
        t.baud = None if t.baud is None else float(t.baud)
        self.store.save_transmitter(t)
        return web.json_response(asdict(t))

    async def h_remove_transmitter(self, req) -> web.Response:
        self.store.remove_transmitter(req.match_info["uid"])
        return web.json_response({})

    async def h_update_transmitters(self, _req) -> web.Response:
        return web.json_response({"reason": await self.store.update_transmitters(force=True)})

    # ---------------------------------------------------------------- pages
    async def h_ws(self, req) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=MAX_WS)
        await ws.prepare(req)
        page = self.pages.join(ws.send_str)
        self.sockets.add(ws)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    self.received(page, msg.data)
        finally:
            self.sockets.discard(ws)
            self.pages.leave(page)
        return ws

    def received(self, page, data: str) -> None:
        try:
            m = json.loads(data)
            kind = m.pop("type")
            if kind == "screenshot":
                self.pages.answer(page, m.get("id"), m.get("png"), m.get("error"))
                return
            self.pages.used(page)               # any other message, also {"type": "active"}, means somebody is at this page
            if kind == "set":
                self.pages.set("user", **m)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            page.push("error", {"type": "error", "error": str(e)})
            page.push("view", self.pages.message())

    # ---------------------------------------------------------------- who may enter
    def refusal(self, req) -> web.HTTPException | None:
        host = urllib.parse.urlsplit("//" + (req.host or "")).hostname or ""
        origin = req.headers.get("Origin")
        if origin and (origin == "null" or urllib.parse.urlsplit(origin).netloc != req.host):
            return web.HTTPForbidden(text="request from another site")
        if self.token:
            given = req.query.get("token") or req.cookies.get("websat") or req.headers.get("Authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(given.encode(), self.token.encode()):
                return web.HTTPUnauthorized(text="Open the address that Lizard Sat printed when it started: it includes the access token.")
        elif host not in LOCAL:                 # another name for this computer: a page on the internet could use it
            return web.HTTPForbidden(text="unknown host name")
        return None

    @web.middleware
    async def guard(self, req, handler):
        api = req.path.startswith("/api/")
        if no := self.refusal(req):
            if api:
                return error(no.status, no.text)
            raise no
        try:
            res = await handler(req)
        except web.HTTPException as e:
            if not api or e.status < 400:
                raise
            res = error(e.status, e.text or e.reason)
        except (KeyError, ValueError, TypeError, OverflowError) as e:
            log.warning("bad request %s: %r", req.path, e)
            res = error(400, f"missing {e}" if isinstance(e, KeyError) else str(e))
        except Exception:
            log.exception("%s %s", req.method, req.path)
            res = error(500, "Lizard Sat failed to do that; see its log")
        if self.token and "token" in req.query and not res.prepared:
            res.set_cookie("websat", self.token, httponly=True, samesite="Strict", max_age=30 * 86400)
        return res

    # ---------------------------------------------------------------- the page
    async def h_index(self, _req) -> web.StreamResponse:
        return self.file("index.html")

    async def h_favicon(self, _req) -> web.StreamResponse:       # browsers without SVG icons ask for this one
        return self.file("favicon.ico")

    async def h_static(self, req) -> web.StreamResponse:
        return self.file(req.match_info["f"])

    @staticmethod
    def file(name: str) -> web.FileResponse:
        path = (STATIC / name).resolve()
        if path.is_dir():
            path /= "index.html"
        if not path.is_relative_to(STATIC.resolve()) or not path.is_file():
            raise web.HTTPNotFound()
        headers = {"Cache-Control": "public, max-age=2592000" if "globe/lib/" in path.as_posix() else "no-cache"}
        if path.suffix in MIME:
            headers["Content-Type"] = MIME[path.suffix] + ("; charset=utf-8" if MIME[path.suffix].startswith("text/") else "")
        return web.FileResponse(path, headers=headers)

    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=MAX_UPLOAD + (1 << 20))
        app.on_startup.append(self.start)
        app.on_shutdown.append(self.shutdown)
        app.on_cleanup.append(self.cleanup)
        policy, globe_policy = content_policy(), content_policy("'unsafe-eval'", "blob:")

        async def headers(req, res) -> None:
            res.headers["Content-Security-Policy"] = globe_policy if req.path.startswith("/static/globe/") else policy
            res.headers["X-Content-Type-Options"] = "nosniff"
            res.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"      # OpenStreetMap asks for a referrer
            if req.path.startswith("/api/"):
                res.headers.setdefault("Cache-Control", "no-store")
        app.on_response_prepare.append(headers)
        r = app.router
        r.add_get("/", self.h_index)
        r.add_get("/favicon.ico", self.h_favicon)
        r.add_get("/static/{f:.*}", self.h_static)
        r.add_get("/ws", self.h_ws)
        r.add_get("/api/state", self.h_state)
        r.add_post("/api/settings", self.h_settings)
        r.add_get("/api/satellites", self.h_satellites)
        r.add_get(r"/api/satellites/{id:\d+}", self.h_satellite)
        r.add_get("/api/passes", self.h_passes)
        r.add_get("/api/pass", self.h_pass)
        r.add_get("/api/position", self.h_position)
        r.add_get("/api/export", self.h_export)
        r.add_get("/api/presets", self.h_presets)
        r.add_post("/api/sources", self.h_add_source)
        r.add_post("/api/sources/file", self.h_source_file)
        r.add_patch("/api/sources/{id}", self.h_edit_source)
        r.add_delete("/api/sources/{id}", self.h_remove_source)
        r.add_post("/api/sources/{id}/update", self.h_update_source)
        r.add_post("/api/manual", self.h_add_manual)
        r.add_delete(r"/api/manual/{id:\d+}", self.h_remove_manual)
        r.add_post("/api/transmitters", self.h_save_transmitter)
        r.add_post("/api/transmitters/update", self.h_update_transmitters)
        r.add_delete("/api/transmitters/{uid}", self.h_remove_transmitter)
        mcp.mount(app, self)
        return app


def content_policy(*scripts: str) -> str:
    """The inline scripts of our own pages are allowed by their hash. CesiumJS needs WebAssembly, workers and inline styles; the Knockout inside
    Cesium.js also calls eval as it loads and its workers
    import scripts from blobs, so only the globe gets 'unsafe-eval' and blob: scripts."""
    hashes = {f"'sha256-{base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()}'"
              for page in STATIC.rglob("*.html") if "lib" not in page.parts
              for code in re.findall(r"<script(?![^>]*\ssrc=)[^>]*>(.*?)</script>", page.read_text(encoding="utf-8"), re.S)}
    return "; ".join((
        "default-src 'self'", " ".join(("script-src 'self' 'wasm-unsafe-eval'", *scripts, *sorted(hashes))), "worker-src 'self' blob:",
        "style-src 'self' 'unsafe-inline'", f"img-src 'self' data: blob: {TILES}", f"connect-src 'self' data: blob: {TILES}",
        "font-src 'self' data:", "object-src 'none'", "base-uri 'self'", "form-action 'self'", "frame-ancestors 'self'"))
