"""What each tool does. The assistant changes the same view as the page, so the user sees everything that happens."""
from __future__ import annotations

import asyncio
import base64
import collections
import logging
import math
import re
import socket
import time
from datetime import datetime, timedelta, timezone

import numpy as np

from .. import elements, fetch, orbit, passes, radio
from ..orbit import DAY_MS, Satellite, Station
from .protocol import ToolError, text

log = logging.getLogger(__name__)

ASSISTANT = "assistant"
MAX_SATS = 50
MAX_POINTS = 500
MAX_INTERVALS = 100
OLD_DAYS = 7
SETTLE_S = 1.5                  # the page needs this to draw a change before it is photographed
LEAD_MS = 30_000
RENAMED = {"from": "start", "to": "end", "pass": "which"}
NICE_STEPS = (1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600, 86400)
UNITS = {"s": 1e3, "m": 60e3, "h": 3600e3, "d": DAY_MS, "w": 7 * DAY_MS}


def now_ms() -> float:
    return time.time() * 1000


def parse_time(value: str | None, default: float | None = None) -> float:
    """Unix ms of an ISO 8601 text (UTC if it has no zone) or of "now", "+2h", "now-1d"."""
    if value is None:
        return now_ms() if default is None else default
    s = value.strip()
    if s.lower() == "now":
        return now_ms()
    ms = math.nan
    try:
        if m := re.fullmatch(r"(?:now)?\s*([+-])\s*(\d+(?:\.\d+)?)\s*([smhdw])", s, re.I):
            ms = now_ms() + (-1 if m[1] == "-" else 1) * float(m[2]) * UNITS[m[3].lower()]
        else:
            d = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", s))
            ms = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp() * 1000
    except (ValueError, OverflowError):
        pass
    if not -4e11 < ms < 4.1e12:
        raise ToolError(f"{value!r} is not a time: use ISO 8601 (2026-12-24T14:32:10Z) or \"now\", \"+2h\", \"-1d\" (years 1958 to 2099).")
    return ms


def utc(ms: float) -> str:
    return (datetime(1970, 1, 1) + timedelta(milliseconds=ms + 500)).strftime("%Y-%m-%dT%H:%M:%SZ")


def local(ms: float, form: str = "%Y-%m-%d %H:%M:%S") -> str:
    d = datetime.fromtimestamp((ms + 500) / 1000).astimezone()
    offset = d.strftime("%z")
    return f"{d.strftime(form)} {offset[:3]}:{offset[3:5]}"


def minutes(ms: float) -> str:
    seconds = round(ms / 1000)
    return f"{seconds // 60} min {seconds % 60:02d} s"


def rnd(x, digits: int = 1):
    """For JSON: rounded, lists from arrays, None for what could not be computed."""
    if np.ndim(x):
        return [rnd(v, digits) for v in x]
    x = float(x)
    return (round(x, digits) if digits else round(x)) if math.isfinite(x) else None


def nice_step(seconds: float) -> float:
    return next((s for s in NICE_STEPS if s >= seconds), NICE_STEPS[-1])


def look_dict(look, rate: bool = True) -> dict:
    return {"az_deg": rnd(look.az), "el_deg": rnd(look.el), "range_km": rnd(look.range), **({"range_rate_km_s": rnd(look.rate, 3)} if rate else {})}


def station_dict(s: Station) -> dict:
    return {"name": s.name, "lat": rnd(s.lat, 4), "lon": rnd(s.lon, 4), "alt_m": rnd(s.alt_m, 0)}


def plain(name: str) -> str:
    return re.sub(r"[\W_]+", "", name.casefold())


def short(value: str, size: int = 80) -> str:
    return value if len(value) <= size else value[:size] + "…"


def orbit_dict(e) -> dict:
    period = 1440 / e.mean_motion
    perigee, apogee = elements.heights(e)
    kind = "HEO" if e.eccentricity > 0.25 else "GEO" if abs(period - 1436) < 30 else "LEO" if apogee < 2000 else "MEO" if apogee < 35000 else "high"
    return {"type": kind, "period_min": rnd(period, 2), "perigee_km": rnd(perigee, 0), "apogee_km": rnd(apogee, 0),
            "inclination_deg": rnd(e.inclination, 3)}


def transmitter_dict(t: radio.Transmitter) -> dict:
    fields = {"description": short(t.description), "downlink_hz": t.downlink, "downlink_high_hz": t.downlink_high, "uplink_hz": t.uplink,
              "uplink_high_hz": t.uplink_high, "mode": short(t.mode, 20), "uplink_mode": short(t.uplink_mode, 20), "baud": t.baud,
              "inverting": t.inverting or None, "status": None if t.alive else "inactive"}
    return {k: v for k, v in fields.items() if v not in (None, "")}


def shown_url(address: str) -> str:
    """Without what looks like a secret."""
    return re.sub(r"(?i)([?&][^=&]*(?:key|token|pass|secret|auth|pwd)[^=&]*=)[^&]*", r"\1***", re.sub(r"//[^/@]*@", "//", address))


def age_warning(sats: list[Satellite], *times: float) -> list[str]:
    old = []
    for s in sats:
        days = max(abs(t - s.elements.epoch_ms) for t in times) / DAY_MS
        if days > OLD_DAYS:
            old.append(f"{s.name} {days:.0f} days (epoch {utc(s.elements.epoch_ms)[:10]})")
    if not old:
        return []
    more = f" and {len(old) - 5} more" if len(old) > 5 else ""
    return [f"WARNING: old elements for the requested time: {', '.join(old[:5])}{more}. The prediction is less exact, roughly 1-3 km of error "
            "per day in LEO."]


def reply(summary: list[str], data) -> list[dict]:
    return [text("\n".join(summary)), text(data)]


async def public_address(address: str) -> str:
    """The address, if the assistant may make this computer ask it: the answer would otherwise open the local network to it."""
    url = fetch.parse_url(address)
    if url.user or url.password:
        raise ToolError("Passwords are not accepted here: the user can add this source, with its user and password, in the page (Sources).")
    host = url.host.rstrip(".").lower()
    refused = ToolError(f"{url.host} is an address of this computer or of the local network, which is not added on behalf of an assistant. "
                        "If it is right, the user can add it in the page (Sources).")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise refused
    try:
        found = await asyncio.get_running_loop().getaddrinfo(url.host, url.port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise ToolError(f"Cannot resolve {url.host}: {e}") from None
    for *_, address_info in found:
        if not fetch.is_public(address_info[0]):
            raise refused
    return str(url)


class Toolbox:
    def __init__(self, store, pages) -> None:
        self.store, self.pages = store, pages
        self.log: collections.deque = collections.deque(maxlen=30)
        self._changed = -SETTLE_S                               # monotonic time of my last change of the view

    async def call(self, name: str, args: dict, progress=None, base: str = "") -> list[dict]:
        entry = {"t": time.time(), "tool": name, "ok": None}
        self.log.append(entry)
        kwargs = {RENAMED.get(k, k): v for k, v in args.items()}
        try:
            out = await getattr(self, "t_" + name)(progress or (lambda *_: None), base.rstrip("/") + "/", **kwargs)
            entry["ok"] = True
            return out
        except (ToolError, asyncio.CancelledError):
            entry["ok"] = False
            raise
        except ValueError as e:                                     # what Store, Pages and the parsers say about a bad value
            entry["ok"] = False
            raise ToolError(str(e)) from None
        except Exception as e:
            log.exception("tool %s failed", name)
            entry["ok"] = False
            raise ToolError(f"internal error in {name}: {e!r}") from e

    # ---------------------------------------------------------------- arguments
    def station_of(self, value=None) -> Station:
        saved = self.store.settings.stations
        if value is None:
            return self.store.station
        if isinstance(value, dict):
            return Station(value.get("name") or f"{value['lat']:.4f}, {value['lon']:.4f}", value["lat"], value["lon"], value.get("alt_m", 0.0))
        if found := next((s for s in saved if s.name.casefold() == value.strip().casefold()), None):
            return found
        try:
            return Station(value.strip(), *orbit.from_locator(value))
        except ValueError:
            raise ToolError(f"There is no station {value!r}. Saved: {', '.join(s.name for s in saved)}. "
                            "Give {\"lat\", \"lon\"} or a locator for another place.") from None

    def satellite(self, query: str | int) -> Satellite:
        if isinstance(query, float):
            query = int(query)
        found = self.store.find(query, 12)
        if not found:
            if not self.store.satellites:
                raise ToolError("The catalogue is empty: no source has elements yet. See status and sources (update).")
            raise ToolError(f"No satellite matches {query!r}: there are no elements for it. Search with find_satellites (part of the name), "
                            "add a list with sources (add) or its TLE with add_satellites.")
        asked = str(query).strip()
        if asked.isdigit() and found[0].id == int(asked):
            return found[0]
        for same in (lambda s: s.name.casefold() == asked.casefold(), lambda s: plain(s.name) == plain(asked)):
            exact = [s for s in found if same(s)]
            if len(exact) == 1:
                return exact[0]
        if len(found) == 1:
            return found[0]
        raise ToolError(f"{query!r} fits several satellites; use the number: " + ", ".join(f"{s.name} ({s.id})" for s in found)
                        + (" …" if len(found) == 12 else ""))

    def satellites(self, queries: list | None) -> list[Satellite]:
        sats = [self.satellite(q) for q in queries] if queries else self.store.followed()
        if not sats:
            raise ToolError("No satellites are followed (see status): name them in `satellites`, or choose what to follow with sources (follow).")
        sats = list({s.id: s for s in sats}.values())
        if len(sats) > MAX_SATS:
            raise ToolError(f"{len(sats)} satellites are too many for one call: name up to {MAX_SATS} in `satellites`, or follow a smaller source.")
        return sats

    def alive(self, sat: Satellite, t: float) -> dict:
        state = sat.now(None, t)
        if state is None:
            raise ToolError(f"{sat.name} ({sat.id}) cannot be computed at {utc(t)}: "
                            f"by its elements (epoch {utc(sat.elements.epoch_ms)}) it has decayed. "
                            "Newer elements may say otherwise (sources, update); for a past time ask closer to the epoch.")
        return state

    def set_view(self, **changes) -> None:
        self.pages.set(ASSISTANT, **changes)
        self._changed = time.monotonic()

    # ---------------------------------------------------------------- passes
    async def predict(self, sat: Satellite, station: Station, start: float, end: float, mask: float, min_el: float = 0.0) -> list:
        return await asyncio.to_thread(passes.predict, sat, station, start, end, mask, min_el)

    async def find_pass(self, sat: Satellite, station: Station, mask: float, when: str = "next", start: str | None = None, hours: float = 24):
        low, kind = self.store.settings.min_max_el, when.strip().lower()
        if kind in ("next", "best"):
            t0 = parse_time(start)
            self.alive(sat, t0)
            for h in (hours,) if kind == "best" else (48, 240):
                end = t0 + h * 3600e3
                found = [p for p in await self.predict(sat, station, t0, end, mask, low) if p.los > t0 and p.aos < end]
                if found:
                    return max(found, key=lambda p: p.max_el) if kind == "best" else min(found, key=lambda p: p.aos)
            raise ToolError(f"{sat.name} has no pass over {station.name} reaching {low:g}° in the {h:g} h from {utc(t0)} "
                            "(its orbit may never rise there). Try a longer `hours`, another time or a lower mask.")
        t = parse_time(when)
        self.alive(sat, t)
        for days in (2, 10):
            found = await self.predict(sat, station, t - days * DAY_MS, t + days * DAY_MS, mask)
            if found:
                return min(found, key=lambda p: (max(p.aos - t, t - p.los, 0), abs(p.tca - t)))
        raise ToolError(f"{sat.name} does not rise over {station.name} within 10 days of {utc(t)}.")

    @staticmethod
    def pass_dict(p) -> dict:
        form = "%H:%M:%S"
        return {"satellite": p.name, "id": p.id, "aos": utc(p.aos), "tca": utc(p.tca), "los": utc(p.los),
                "local": f"{local(p.aos)[:-7]} → {local(p.los, form)[:-7]} (TCA {local(p.tca, form)})", "duration_s": rnd((p.los - p.aos) / 1000, 0),
                "max_el_deg": rnd(p.max_el), "aos_az_deg": rnd(p.aos_az, 0), "tca_az_deg": rnd(p.tca_az, 0), "los_az_deg": rnd(p.los_az, 0),
                "path": f"{orbit.compass(p.aos_az)} → {orbit.compass(p.tca_az)} → {orbit.compass(p.los_az)}", "visible": bool(p.visible),
                "orbit": p.orbit, **({"element_age_days": rnd(p.age_days)} if p.age_days > OLD_DAYS else {}),
                **({"never_sets": True} if p.continuous else {})}

    @staticmethod
    def pass_line(p) -> str:
        if p.continuous:
            return f"{p.name}: does not set from {utc(p.aos)} to {utc(p.los)} (the limits are those of the search), max {p.max_el:.0f}°"
        return (f"{p.name}: AOS {utc(p.aos)} (local {local(p.aos)}), max {p.max_el:.0f}° at az {p.tca_az:.0f}°, LOS {utc(p.los)}, "
                f"{minutes(p.los - p.aos)}{', visible' if p.visible else ''}")

    async def points(self, sat: Satellite, station: Station, p, step_s: float | None) -> tuple[list[dict], float]:
        length = (p.los - p.aos) / 1000
        step = max(step_s or nice_step(length / 20), length / (MAX_POINTS - 5))
        return await asyncio.to_thread(passes.track, sat, station, p, step * 1000), step

    def frequencies(self, sat: Satellite, down: float | None, up: float | None, limit: int = 4) -> list[dict]:
        """[{label, down, up}]: those given, or those of the transmitters that are known."""
        if down or up:
            return [{"label": "given", "down": down, "up": up}]

        def middle(low, high):
            return (low + high) // 2 if low and high else low
        out = []
        for t in self.store.transmitters.get(sat.id, []):
            if t.alive and (t.downlink or t.uplink):
                passband = " (centre of the passband)" if t.downlink_high or t.uplink_high else ""
                out.append({"label": short(t.description, 60) + passband, "down": middle(t.downlink, t.downlink_high),
                            "up": middle(t.uplink, t.uplink_high)})
        return out[:limit]

    @staticmethod
    def tuned(f: dict, rate: float, range_km: float | None = None) -> dict:
        out = {}
        if f["down"]:
            out["receive_hz"] = round(radio.downlink(f["down"], rate))
            out["receive_shift_hz"] = out["receive_hz"] - round(f["down"])
        if f["up"]:
            out["transmit_hz"] = round(radio.uplink(f["up"], rate))
            out["transmit_shift_hz"] = out["transmit_hz"] - round(f["up"])
        if range_km is not None:
            for key, name in (("down", "downlink"), ("up", "uplink")):
                if f[key]:
                    out[f"{name}_path_loss_db"] = rnd(radio.path_loss(f[key], range_km))
        return out

    def table(self, points: list[dict], f: dict | None) -> tuple[str, list]:
        keys = [k for k, use in (("receive_hz", f and f["down"]), ("transmit_hz", f and f["up"])) if use]
        rows = []
        for x in points:
            values = self.tuned(f, x["rate"]) if keys else {}
            rows.append([utc(x["t"]), rnd(x["az"]), rnd(x["el"]), rnd(x["range"]), rnd(x["rate"], 3), bool(x["sunlit"]), *(values[k] for k in keys)])
        columns = ["time UTC, az deg, el deg, range km, range rate km/s, sunlit", *(k.replace("_hz", " Hz") for k in keys)]
        return ", ".join(columns), rows

    def source_list(self) -> list[dict]:
        t = now_ms()
        return [{"id": x.id, "name": short(x.name, 60), "kind": x.kind, "enabled": x.enabled, "satellites": x.count,
                 **({"url": shown_url(x.url), "update_hours": x.update_hours} if x.kind == "url" else {}),
                 **({"fetched": utc(x.fetched)} if x.fetched else {}),
                 **({"element_age_days": [rnd((t - x.newest_epoch) / DAY_MS), rnd((t - x.oldest_epoch) / DAY_MS)]} if x.newest_epoch else {}),
                 **({"error": short(x.error, 200)} if x.error else {})} for x in self.store.sources.values()]

    # ---------------------------------------------------------------- tools
    async def t_status(self, _progress, base) -> list[dict]:
        store, t = self.store, now_ms()
        s, followed, sources = store.settings, store.followed(), self.source_list()
        view = self.pages.view.json()
        for key in ("simMs", "atMs", "seq"):
            view.pop(key, None)
        view["time"] = utc(self.pages.view.now())
        if view.get("pass"):
            view["pass"] = {"id": view["pass"]["id"], **{k[:-2]: utc(view["pass"][k]) for k in ("fromMs", "tcaMs", "toMs")}}
        age = [f"{x['name']} {x['element_age_days'][0]:g} d" for x in sources if x["enabled"] and "element_age_days" in x]
        summary = [f"Now {utc(t)} (local {local(t)}). Station: {store.station.name}. {len(followed)} satellites followed of {len(store.satellites)}.",
                   f"Age of the newest elements: {', '.join(age) or 'none downloaded yet'}.",
                   f"{self.pages.count} page(s) open at {base}" if self.pages.count else f"No page is open: the user can open {base}"]
        return reply(summary, {
            "now": {"utc": utc(t), "local": local(t)},
            "stations": [{**station_dict(x), **({"active": True} if i == s.station else {})} for i, x in enumerate(s.stations)],
            **({} if s.station_chosen else {"station_note": "The user has not chosen a station: this is the default one. Confirm where they are."}),
            "settings": {"mask_deg": s.mask, "min_max_el_deg": s.min_max_el, "pass_hours": s.pass_hours},
            "follow": s.follow, "followed": [f"{x.name} ({x.id})" for x in followed[:30]] + (["…"] if len(followed) > 30 else []),
            "groups": {k: v["name"] for k, v in s.groups.items()}, "sources": sources, "pages_open": self.pages.count, "view": view})

    async def t_find_satellites(self, _progress, _base, query=None, limit=20, offset=0) -> list[dict]:
        found = self.store.find(query, 100_000) if query else self.store.followed()
        if not found:
            raise ToolError(f"Nothing matches {query!r}. Add its elements with sources (add) or add_satellites." if query else
                            "No satellites are followed: give a query.")
        limit, offset = int(limit), int(offset)
        page = found[offset:offset + limit]
        t = now_ms()
        out = []
        for sat in page:
            e = sat.elements
            item = {"id": e.id, "name": e.name}
            if len(page) <= 5:
                source = self.store.source_of(e.id)
                item |= {"intl_des": e.intl_des, "orbit": orbit_dict(e), "epoch": utc(e.epoch_ms), "element_age_days": rnd((t - e.epoch_ms) / DAY_MS),
                         "source": source and short(source.name, 60), "decayed": sat.now(None, t) is None,
                         "tle": elements.to_tle(e), "transmitters": [transmitter_dict(x) for x in self.store.transmitters.get(e.id, [])[:12]]}
            out.append(item)
        rest = len(found) - offset - len(page)
        summary = [f"{len(found)} satellites{f' match {query!r}' if query else ' followed'}; {len(page)} listed"
                   + (f", {rest} more (use offset={offset + len(page)})." if rest > 0 else ".")]
        return reply(summary + age_warning(page if len(page) <= 5 else [], t), {"satellites": out})

    async def t_passes(self, progress, _base, satellites=None, station=None, start=None, hours=None, min_el=None, mask=None, visible_only=False,
                       sort="time", limit=20, offset=0) -> list[dict]:
        sats, where, s = self.satellites(satellites), self.station_of(station), self.store.settings
        t0 = parse_time(start)
        hours = hours or s.pass_hours
        end = t0 + hours * 3600e3
        mask, min_el = s.mask if mask is None else mask, s.min_max_el if min_el is None else min_el
        found, decayed = [], []
        for i, sat in enumerate(sats):
            progress(i, len(sats), sat.name)
            if sat.now(None, t0) is None:
                decayed.append(sat)
                continue
            found += await self.predict(sat, where, t0, end, mask, min_el)
        if len(decayed) == len(sats):
            self.alive(sats[0], t0)
        found = [p for p in found if p.visible or not visible_only]
        found.sort(key=(lambda p: -p.max_el) if sort == "max_el" else (lambda p: p.aos))
        limit, offset = int(limit), int(offset)
        page = found[offset:offset + limit]
        summary = [f"{len(found)} {'visible ' if visible_only else ''}passes over {where.name} from {utc(t0)} to {utc(end)} "
                   f"(local {local(t0)} to {local(end)}), {len(sats)} satellite(s), max elevation ≥ {min_el:g}°, horizon {mask:g}°."]
        summary.append("Best: " + self.pass_line(max(found, key=lambda p: p.max_el)) if found else "None: try more hours or a lower min_el.")
        if (rest := len(found) - offset - len(page)) > 0:
            summary.append(f"{len(page)} listed, {rest} more: use offset={offset + len(page)}.")
        if decayed:
            summary.append("Left out, decayed by their elements: " + ", ".join(f"{x.name} ({x.id})" for x in decayed))
        listed = [x for x in sats if any(p.id == x.id for p in page)]
        if listed:
            times = [p.tca for p in page if len(listed) == 1] or [t0]
            summary += age_warning(listed, *times)
        return reply(summary, {"station": station_dict(where), "passes": [self.pass_dict(p) for p in page]})

    async def t_pass_detail(self, _progress, _base, satellite, station=None, when="next", start=None, hours=24, mask=None, step_s=None,
                            downlink_hz=None, uplink_hz=None) -> list[dict]:
        sat, where = self.satellite(satellite), self.station_of(station)
        mask = self.store.settings.mask if mask is None else mask
        p = await self.find_pass(sat, where, mask, when, start, hours)
        points, step = await self.points(sat, where, p, step_s)
        f = next(iter(self.frequencies(sat, downlink_hz, uplink_hz, 1)), None)
        columns, rows = self.table(points, f)
        low = self.store.settings.min_max_el
        around = await self.predict(sat, where, p.aos - 3 * DAY_MS, p.los + 3 * DAY_MS, mask, low)
        before = next((q for q in reversed(around) if q.los < p.aos), None)
        after = next((q for q in around if q.aos > p.los), None)
        others = [x for x in self.store.followed() if x.id != sat.id]
        overlaps = []
        for other in others[:MAX_SATS]:
            if other.now(None, p.tca) is not None:
                overlaps += [q for q in await self.predict(other, where, p.aos, p.los, mask, low) if q.aos < p.los and q.los > p.aos]
        lit = sum(bool(x["sunlit"]) for x in points) / len(points)
        summary = [f"Pass over {where.name}. {self.pass_line(p)}. Azimuth {p.aos_az:.0f}° → {p.tca_az:.0f}° → {p.los_az:.0f}°.",
                   f"Sunlit about {lit:.0%} of it. {len(overlaps)} other followed pass(es) overlap"
                   + (f" (only the first {MAX_SATS} followed satellites were checked)." if len(others) > MAX_SATS else ".")]
        if f:
            summary.append(f"Frequencies of: {f['label']} (downlink {f['down']} Hz, uplink {f['up']} Hz); table every {step:g} s.")
        summary += age_warning([sat], p.tca)
        return reply(summary, {"station": station_dict(where), "pass": self.pass_dict(p), "columns": columns, "table": rows,
                               "previous": before and self.pass_dict(before), "next": after and self.pass_dict(after),
                               "overlaps": [self.pass_dict(q) for q in sorted(overlaps, key=lambda q: q.aos)[:20]]})

    async def t_position(self, _progress, _base, satellites, time=None, end=None, step_s=None, station=None, frame="station") -> list[dict]:
        if not satellites:
            raise ToolError("Name at least one satellite.")
        sats, where, t0 = self.satellites(satellites), self.station_of(station), parse_time(time)
        if end is not None:
            return await self._series(sats, where, t0, parse_time(end), step_s, frame)
        out, summary, gone = [], [f"At {utc(t0)} (local {local(t0)}), seen from {where.name}."], []
        for sat in sats:
            state = sat.now(where, t0)
            if state is None:
                gone.append(sat)
                continue
            look = state["look"]
            item = {"satellite": sat.name, "id": sat.id, "az_deg": rnd(look["az"]), "el_deg": rnd(look["el"]), "range_km": rnd(look["range"]),
                    "range_rate_km_s": rnd(look["rate"], 3), "lat": rnd(state["lat"], 4), "lon": rnd(state["lon"], 4), "height_km": rnd(state["alt"]),
                    "speed_km_s": rnd(state["speed"], 4), "sunlit": state["sunlit"], "orbit": state["orbit"],
                    "element_age_days": rnd(state["age_days"]), "locator": orbit.to_locator(state["lat"], state["lon"])}
            for name in ("ecef", "teme"):
                if len(sats) == 1 or frame == name:
                    item[name] = {"r_km": rnd(state[name][0], 3), "v_km_s": rnd(state[name][1], 6)}
            out.append(item)
            summary.append(f"{sat.name}: {'above' if look['el'] > 0 else 'below'} the horizon, el {look['el']:.1f}°, az {look['az']:.1f}°, "
                           f"range {look['range']:.0f} km; over {state['lat']:.2f}, {state['lon']:.2f} at {state['alt']:.0f} km, "
                           f"{'sunlit' if state['sunlit'] else 'in shadow'}.")
        if not out:
            self.alive(gone[0], t0)
        summary += [f"{s.name} ({s.id}) has decayed by its elements: no position." for s in gone]
        return reply(summary + age_warning(sats, t0), {"time": utc(t0), "station": station_dict(where), "satellites": out})

    async def _series(self, sats, where, t0, t1, step_s, frame) -> list[dict]:
        if t1 <= t0:
            raise ToolError("`to` must be after `time`.")
        length = (t1 - t0) / 1000
        step = step_s or nice_step(length / min(60, MAX_POINTS // len(sats) - 1))
        count = int(length // step) + 1
        if count * len(sats) > MAX_POINTS:
            raise ToolError(f"That is {count * len(sats)} points; the limit is {MAX_POINTS}: use step_s ≥ "
                            f"{math.ceil(length * len(sats) / (MAX_POINTS - len(sats)))}, a shorter window or fewer satellites.")
        t = t0 + np.arange(count) * step * 1000

        def compute(sat):
            r, v = sat.teme(t)
            er, ev = orbit.teme_to_ecef(r, v, t)
            lat, lon, alt = orbit.geodetic(er)
            look = orbit.look_at(where, er, ev)
            lit = np.atleast_1d(sat.sunlit(t))
            rows = []
            for i in range(count):
                if not np.isfinite(r[i]).all():
                    continue
                row = [utc(t[i]), rnd(look.az[i]), rnd(look.el[i]), rnd(look.range[i]), rnd(look.rate[i], 3), rnd(lat[i], 4), rnd(lon[i], 4),
                       rnd(alt[i]), bool(lit[i])]
                if frame != "station":
                    a, b = (er, ev) if frame == "ecef" else (r, v)
                    row += rnd(a[i], 3) + rnd(b[i], 6)
                rows.append(row)
            return rows

        out = [{"satellite": s.name, "id": s.id, "rows": await asyncio.to_thread(compute, s)} for s in sats]
        if not any(x["rows"] for x in out):
            self.alive(sats[0], t0)
        columns = "time UTC, az deg, el deg, range km, range rate km/s, lat, lon, height km, sunlit"
        if frame != "station":
            columns += f", {frame} x km, y km, z km, vx km/s, vy km/s, vz km/s"
        summary = [f"{utc(t0)} to {utc(t1)} every {step:g} s, seen from {where.name} (el < 0 is below the horizon)."]
        summary += [f"{s.name}: decayed during the window, rows are missing." for s, x in zip(sats, out) if len(x["rows"]) < count]
        return reply(summary + age_warning(sats, t0, t1), {"station": station_dict(where), "columns": columns, "satellites": out})

    async def t_convert_coordinates(self, _progress, _base, input, station=None, time=None, **v) -> list[dict]:
        where, t = self.station_of(station), parse_time(time)

        def need(*names):
            if missing := [n for n in names if n not in v]:
                raise ToolError(f"input={input} needs {', '.join(missing)}.")
            return [v[n] for n in names]

        velocity = None
        if input == "geodetic":
            position = orbit.ecef(*need("lat", "lon"), v.get("alt_m", 0) / 1000)
        elif input == "locator":
            position = orbit.ecef(*orbit.from_locator(need("locator")[0]))
        elif input == "azel":
            position = orbit.from_look(where, *need("az", "el", "range_km"))
        else:
            position = np.array(need("x", "y", "z"), float)
            if any(k in v for k in ("vx", "vy", "vz")):
                velocity = np.array(need("vx", "vy", "vz"), float)
            if np.linalg.norm(position) < 1:
                raise ToolError("x, y, z are km from the centre of the Earth.")
            if input == "teme":
                position, moving = orbit.teme_to_ecef(position, np.zeros(3) if velocity is None else velocity, t)
                velocity = None if velocity is None else moving
        lat, lon, alt = orbit.geodetic(position)
        teme, teme_v = orbit.ecef_to_teme(position, np.zeros(3) if velocity is None else velocity, t)
        out = {"time": utc(t), "geodetic": {"lat": rnd(lat, 6), "lon": rnd(lon, 6), "height_m": rnd(alt * 1000, 0)},
               "locator": orbit.to_locator(lat, lon), "ecef": {"r_km": rnd(position, 3)}, "teme": {"r_km": rnd(teme, 3)},
               "from_station": {"station": station_dict(where), **look_dict(orbit.look_at(where, position, velocity), velocity is not None)}}
        if velocity is not None:
            out["ecef"]["v_km_s"], out["teme"]["v_km_s"] = rnd(velocity, 6), rnd(teme_v, 6)
        summary = [f"{lat:.5f}, {lon:.5f}, {alt:.3f} km ({out['locator']}). ECEF is Earth fixed; TEME is the inertial frame of SGP4 at {utc(t)}."]
        return reply(summary, out)

    async def t_overhead(self, _progress, _base, station=None, time=None, min_el=0, all=False, limit=30) -> list[dict]:
        where, t = self.station_of(station), parse_time(time)
        sats = list(self.store.satellites.values()) if all else self.store.followed()
        if not sats:
            raise ToolError("No satellites to look at: use all=true, or see sources.")

        def up():
            looks = ((sat.look(where, t), sat) for sat in sats)
            return sorted((x for x in looks if x[0].el >= min_el), key=lambda x: -x[0].el)         # NaN (decayed) is never >=

        found = await asyncio.to_thread(up)
        out = [{"satellite": s.name, "id": s.id, **look_dict(look), "sunlit": bool(s.sunlit(t)),
                "downlinks_hz": [x.downlink for x in self.store.transmitters.get(s.id, []) if x.alive and x.downlink][:4]}
               for look, s in found[:int(limit)]]
        summary = [f"{len(found)} of {len(sats)} {'catalogue' if all else 'followed'} satellites are above {min_el:g}° at {where.name}, "
                   f"{utc(t)} (local {local(t)}); {len(out)} listed."]
        return reply(summary + age_warning([s for _, s in found[:int(limit)]], t), {"station": station_dict(where), "satellites": out})

    async def t_mutual_windows(self, _progress, _base, satellite, station_b, station_a=None, start=None, hours=72, mask=None) -> list[dict]:
        sat, a, b, t0 = self.satellite(satellite), self.station_of(station_a), self.station_of(station_b), parse_time(start)
        mask = self.store.settings.mask if mask is None else mask
        self.alive(sat, t0)
        end = t0 + hours * 3600e3

        def compute():
            found = passes.mutual(sat, a, b, t0, end, mask)
            times = [np.linspace(x, y, 121) for x, y in found[:MAX_INTERVALS]]
            return found, [[float(np.nanmax(sat.look(s, t).el)) for s in (a, b)] for t in times]

        found, peaks = await asyncio.to_thread(compute)
        rows = [{"from": utc(x), "to": utc(y), "local": f"{local(x)[:-7]} → {local(y)}", "duration_s": rnd((y - x) / 1000, 0),
                 "max_el_a_deg": rnd(p), "max_el_b_deg": rnd(q)} for (x, y), (p, q) in zip(found, peaks)]
        summary = [f"{sat.name}: {len(found)} windows seen by both {a.name} (a) and {b.name} (b) in {hours:g} h from {utc(t0)}, horizon {mask:g}°."]
        summary.append(f"First: {rows[0]['from']} (local {local(found[0][0])}), {minutes(found[0][1] - found[0][0])}." if rows else
                       "None: the stations may be too far apart for this height; try more hours.")
        if len(found) > MAX_INTERVALS:
            summary.append(f"Only the first {MAX_INTERVALS} are listed.")
        return reply(summary + age_warning([sat], t0, found[:MAX_INTERVALS][-1][1] if found else t0),
                     {"station_a": station_dict(a), "station_b": station_dict(b), "windows": rows})

    async def t_doppler(self, _progress, _base, satellite, downlink_hz=None, uplink_hz=None, time=None, which=None, start=None, hours=24,
                        station=None, step_s=None) -> list[dict]:
        sat, where = self.satellite(satellite), self.station_of(station)
        if time is not None and which is not None:
            raise ToolError("Give `time` (an instant) or `pass` (along a pass), not both.")
        found = self.frequencies(sat, downlink_hz, uplink_hz)
        if not found:
            raise ToolError(f"No frequencies are known for {sat.name}: give downlink_hz and/or uplink_hz.")
        if which is None:
            t = parse_time(time)
            self.alive(sat, t)
            look = sat.look(where, t)
            out = [{"transmitter": f["label"], "nominal_downlink_hz": f["down"], "nominal_uplink_hz": f["up"],
                    **self.tuned(f, look.rate, look.range)} for f in found]
            summary = [f"{sat.name} from {where.name} at {utc(t)} (local {local(t)}): el {look.el:.1f}°, range {look.range:.0f} km, range rate "
                       f"{look.rate:+.3f} km/s, one-way delay {radio.delay_ms(look.range):.1f} ms."]
            if look.el < 0:
                summary.append("It is BELOW the horizon: nothing can be heard then. Use pass=\"next\" for a pass.")
            summary += [self._tune_line(f["label"], x) for f, x in zip(found, out)]
            return reply(summary + age_warning([sat], t), {**look_dict(look), "delay_ms": rnd(radio.delay_ms(look.range), 2), "frequencies": out})
        p = await self.find_pass(sat, where, self.store.settings.mask, which, start, hours)
        points, step = await self.points(sat, where, p, step_s)
        moments = [(n, min(points, key=lambda x: abs(x["t"] - t))) for n, t in (("AOS", p.aos), ("TCA", p.tca), ("LOS", p.los))]
        key = [{"at": n, "time": utc(x["t"]), "el_deg": rnd(x["el"]), "range_km": rnd(x["range"]), "range_rate_km_s": rnd(x["rate"], 3),
                "delay_ms": rnd(radio.delay_ms(x["range"]), 2),
                "frequencies": [{"transmitter": f["label"], **self.tuned(f, x["rate"], x["range"])} for f in found]} for n, x in moments]
        columns, rows = self.table(points, found[0])
        summary = [f"Pass over {where.name}. {self.pass_line(p)}."]
        summary += [f"{m['at']} {m['time']}: " + "; ".join(self._tune_line(x["transmitter"], x) for x in m["frequencies"]) for m in key]
        summary.append(f"Table every {step:g} s for {found[0]['label']}.")
        return reply(summary + age_warning([sat], p.tca), {"pass": self.pass_dict(p), "key_moments": key, "columns": columns, "table": rows})

    @staticmethod
    def _tune_line(label: str, x: dict) -> str:
        parts = []
        if "receive_hz" in x:
            parts.append(f"receive at {x['receive_hz']} Hz ({x['receive_shift_hz']:+d} Hz)")
        if "transmit_hz" in x:
            parts.append(f"transmit at {x['transmit_hz']} Hz ({x['transmit_shift_hz']:+d} Hz)")
        return f"{label}: " + ", ".join(parts)

    async def t_eclipses(self, _progress, _base, satellite, start=None, hours=24) -> list[dict]:
        sat, t0 = self.satellite(satellite), parse_time(start)
        self.alive(sat, t0)
        end = t0 + hours * 3600e3
        found = await asyncio.to_thread(passes.eclipses, sat, t0, end)
        shadow = sum(max(0, min(y, end) - max(x, t0)) for x, y in found) / (end - t0)
        period = 1440 / sat.elements.mean_motion
        summary = [f"{sat.name}: {len(found)} eclipses in {hours:g} h from {utc(t0)}; in shadow {shadow:.1%} of the window, on average "
                   f"{shadow * period:.1f} min of each {period:.1f} min orbit."]
        if len(found) > MAX_INTERVALS:
            summary.append(f"Only the first {MAX_INTERVALS} are listed.")
        rows = [[utc(x), utc(y), rnd((y - x) / 60000)] for x, y in found[:MAX_INTERVALS]]
        return reply(summary + age_warning([sat], t0, end), {"columns": "from UTC, to UTC, minutes", "eclipses": rows,
                                                             "sunlit_at_start": bool(sat.sunlit(t0))})

    async def t_sun_moon(self, _progress, _base, station=None, time=None) -> list[dict]:
        where, t = self.station_of(station), parse_time(time)
        sun, moon = (orbit.body_look(where, body, t) for body in ("sun", "moon"))
        limits = ((-0.833, "day"), (-6, "civil twilight"), (-12, "nautical twilight"), (-18, "astronomical twilight"))
        sky = next((name for low, name in limits if sun.el > low), "night")
        summary = [f"{where.name} at {utc(t)} (local {local(t)}): {sky}. Sun el {sun.el:.1f}°, az {sun.az:.1f}°; Moon el {moon.el:.1f}°, "
                   f"az {moon.az:.1f}°."]
        return reply(summary, {"station": station_dict(where), "sky": sky, "sun": look_dict(sun, False), "moon": look_dict(moon, False)})

    async def t_design_orbit(self, _progress, _base, name, height_km, apogee_km=None, inclination=None, ltan=None, raan=None, epoch=None,
                             arg_perigee=0.0, mean_anomaly=0.0, add=True) -> list[dict]:
        name = name.strip()
        if not name:
            raise ToolError("Give a name.")
        if ltan is not None and raan is not None:
            raise ToolError("Give ltan or raan, not both.")
        hours = None
        if ltan is not None:
            m = re.fullmatch(r"\s*([01]?\d|2[0-3]):([0-5]\d)\s*", ltan)
            if not m:
                raise ToolError("ltan is a local time like \"10:30\".")
            hours = int(m[1]) + int(m[2]) / 60
        manual = self.store.sources[self.store.MANUAL]
        same = [s for s in self.store.find(name, 20) if s.name.casefold() == name.casefold()]
        if add and any(self.store.source_of(s.id) is not manual for s in same):
            raise ToolError(f"There is already a satellite called {name!r} in a source: use another name.")
        number = same[0].id if same else next(i for i in range(90000, 100000) if i not in self.store.satellites)
        e = elements.design(name, number, parse_time(epoch), height_km, apogee_km, inclination, raan, hours, arg_perigee, mean_anomaly)
        data = {"id": e.id, "name": e.name, "epoch": utc(e.epoch_ms), "orbit": orbit_dict(e), "raan_deg": rnd(e.raan, 3),
                "mean_motion_rev_day": rnd(e.mean_motion, 8), "eccentricity": rnd(e.eccentricity, 7), "tle": elements.to_tle(e)}
        if add:
            await self.store.add_manual([e])
        summary = [f"{name}: {data['orbit']['perigee_km']:.0f} x {data['orbit']['apogee_km']:.0f} km, inclination {e.inclination:.2f}°, "
                   f"period {data['orbit']['period_min']:.1f} min, RAAN {e.raan:.2f}°.",
                   f"Added to the catalogue as {e.id}: now use passes, position or show_pass with satellites=[{e.id}]." if add else "Not added.",
                   "It is a simulation with no drag: a real launch will differ."]
        return reply(summary, data)

    async def t_add_satellites(self, _progress, _base, text) -> list[dict]:
        parsed = await asyncio.to_thread(elements.parse, text)
        if not parsed.elements:
            raise ToolError("No elements found: " + ("; ".join(parsed.errors[:5]) or "give a TLE (2 or 3 lines) or OMM."))
        await self.store.add_manual(parsed.elements)
        t = now_ms()
        out = [{"id": e.id, "name": e.name, "epoch": utc(e.epoch_ms), "element_age_days": rnd((t - e.epoch_ms) / DAY_MS),
                "orbit": orbit_dict(e)} for e in parsed.elements[:MAX_SATS]]
        summary = [f"{len(parsed.elements)} satellite(s) added by hand."]
        if parsed.errors:
            summary.append(f"{len(parsed.errors)} errors: " + "; ".join(parsed.errors[:5]))
        added = [self.store.satellites[e.id] for e in parsed.elements[:MAX_SATS] if e.id in self.store.satellites]
        return reply(summary + age_warning(added, t), {"satellites": out})

    async def t_sources(self, progress, _base, action="list", id=None, url=None, name="", update_hours=12) -> list[dict]:
        store = self.store
        if action == "add":
            if not url:
                raise ToolError("add needs url.")
            source = await store.add_url(name, await public_address(url), int(update_hours), public_only=True)
            progress(0, 1, "downloading")
            error = await store.update(source.id)
            source = store.sources[source.id]
            summary = [f"Added source {source.id!r}: " + (f"but the download failed: {error}" if error else f"{source.count} satellites."),
                       f"To make them the default of the other tools: sources action=follow id={source.id}."]
        elif action == "follow":
            if not (id in ("all", "favourites") or id in store.sources or id in store.settings.groups):
                raise ToolError(f"follow needs id: all, favourites, a source ({', '.join(store.sources)})"
                                + (f" or a group ({', '.join(store.settings.groups)})." if store.settings.groups else "."))
            store.change(follow=id if id in ("all", "favourites") else f"{'source' if id in store.sources else 'group'}:{id}")
            summary = [f"Following {store.settings.follow}: {len(store.followed())} satellites."]
        elif action != "list":
            if id not in store.sources:
                raise ToolError(f"{action} needs id, one of: {', '.join(store.sources)}.")
            if action == "update":
                if store.sources[id].kind != "url":
                    raise ToolError(f"{id} is not downloaded from an address: there is nothing to update.")
                progress(0, 1, "downloading")
                error = await store.update(id, force=True)
                summary = [f"{id}: " + (error or f"updated, {store.sources[id].count} satellites.")]
            else:
                await store.edit_source(id, enabled=action == "enable")
                summary = [f"{id} {action}d."]
        else:
            summary = [f"{len(store.sources)} sources; following {store.settings.follow}. Ready-made lists (add them with their url) in `presets`."]
        data = {"sources": self.source_list()}
        if action == "list":
            data["presets"] = [{"name": p["name"], "url": p["url"]} for p in store.presets]
        return reply(summary, data)

    async def t_station(self, _progress, _base, action="list", name=None, lat=None, lon=None, alt_m=0.0, locator=None) -> list[dict]:
        store = self.store
        stations = store.settings.stations
        summary = []
        if action != "list":
            name = (name or "").strip()
            if not name:
                raise ToolError(f"{action} needs name.")
            index = next((i for i, s in enumerate(stations) if s.name.casefold() == name.casefold()), None)
            if action == "choose":
                if index is None:
                    raise ToolError(f"There is no station {name!r}. Saved: {', '.join(s.name for s in stations)}.")
                store.change(station=index, station_chosen=True)
            else:
                if index is not None:
                    raise ToolError(f"There is already a station {name!r}: use another name.")
                if locator:
                    lat, lon = orbit.from_locator(locator)
                if lat is None or lon is None:
                    raise ToolError("add needs lat and lon, or locator.")
                store.change(stations=[*stations, Station(name, lat, lon, alt_m)])
                summary.append(f"Added {name}; station action=choose makes it the active one.")
        summary.insert(0, f"Active station: {store.station.name}.")
        data = [{**station_dict(s), "locator": orbit.to_locator(s.lat, s.lon), **({"active": True} if i == store.settings.station else {})}
                for i, s in enumerate(store.settings.stations)]
        return reply(summary, {"stations": data})

    async def t_show(self, _progress, base, satellite=None, time=None, live=None, rate=None, camera=None, panel=None, note=...,
             **options) -> list[dict]:
        changes: dict = {}
        if live and (time is not None or rate not in (None, 1)):
            raise ToolError("live=true is the present at real speed: do not give a time or a rate with it.")
        if satellite is not None:
            sat = self.satellite(satellite)
            changes["selected"] = sat.id
            if (self.pages.view.pass_ or {}).get("id", sat.id) != sat.id:
                changes["pass"] = None
        if time is not None:
            changes["simMs"] = parse_time(time)
        elif live is not None:
            changes["live"] = live
        changes |= {k: v for k, v in (("rate", rate), ("camera", camera), ("panel", panel)) if v is not None}
        if options:
            changes["options"] = options
        if note is not ...:
            changes["note"] = note
        if changes:
            self.set_view(**changes)
        view = self.pages.view
        moment = view.now()
        summary = [f"The view is at {utc(moment)} (local {local(moment)}), {'live' if view.live else f'speed x{view.rate:g}'}, camera {view.camera}.",
                   f"Shown in the page ({base})." if self.pages.count else f"No page is open: the user can open {base}"]
        sat = self.store.satellites.get(view.selected)
        if sat:
            if sat.now(None, moment) is None:
                summary.append(f"{sat.name} has decayed by its elements at that time: it is not drawn.")
            summary += age_warning([sat], moment)
        return reply(summary, {"changed": list(changes), "selected": sat and {"id": sat.id, "name": sat.name}})

    async def t_show_pass(self, _progress, base, satellite, when="next", start=None, hours=24, station=None, rate=10, camera="free",
                          note=None) -> list[dict]:
        sat, where = self.satellite(satellite), self.station_of(station)
        p = await self.find_pass(sat, where, self.store.settings.mask, when, start, hours)
        summary = [self.pass_line(p) + f". Azimuth {p.aos_az:.0f}° → {p.tca_az:.0f}° → {p.los_az:.0f}°."]
        if where != self.store.station:
            saved = self.store.settings.stations
            if where in saved:
                self.store.change(station=saved.index(where), station_chosen=True)
                summary.append(f"The active station of the page is now {where.name}.")
            else:
                summary.append(f"Note: the page draws the station {self.store.station.name}; to see {where.name} in it, add it with station "
                               "(add, choose) and call show_pass again.")
        note = note or f"{sat.name} over {where.name} · AOS {utc(p.aos)[11:19]} UTC · max {p.max_el:.0f}°"
        # Without a page the simulation waits: running, it would be over before anybody sees it.
        self.set_view(**{"selected": sat.id, "pass": {"id": sat.id, "fromMs": p.aos, "tcaMs": p.tca, "toMs": p.los}, "live": False,
                         "simMs": p.aos - LEAD_MS, "rate": rate if self.pages.count else 0, "camera": camera, "panel": "globe",
                         "note": note})
        if self.pages.count:
            summary.append(f"The page shows it from 30 s before AOS at x{rate:g}, camera {camera} ({base}).")
        else:
            summary.append(f"No page is open: ask the user to open {base}. The simulation is ready, paused 30 s before AOS; "
                           f"once it is open, show(rate={rate:g}) starts it.")
        return reply(summary + age_warning([sat], p.tca), {"station": station_dict(where), "pass": self.pass_dict(p)})

    async def t_screenshot(self, _progress, base) -> list[dict]:
        missing = ToolError(f"No page is open: ask the user to open {base} and call again.")
        if not self.pages.count:
            raise missing
        await asyncio.sleep(max(0, self._changed + SETTLE_S - time.monotonic()))
        try:
            png = await self.pages.screenshot()
        except LookupError as e:                                    # the page was closed, or could not take it
            raise ToolError(f"{e}. Ask the user to open or reload {base} and call again.") from None
        except TimeoutError:
            raise ToolError(f"The page did not answer: its tab is probably in the background. Ask the user to bring {base} to the front.") from None
        moment = self.pages.view.now()
        return [{"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"},
                text(f"The globe at {utc(moment)} (local {local(moment)}), camera {self.pages.view.camera}.")]
