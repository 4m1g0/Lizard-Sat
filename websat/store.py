"""What is kept: settings, sources of elements, catalogue and frequencies."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import tempfile
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field, fields, replace as copy_with
from pathlib import Path
from typing import Callable

from . import fetch
from .elements import Parsed, parse
from .orbit import Elements, Satellite, Station
from .radio import Transmitter, parse_satnogs

log = logging.getLogger(__name__)

HOUR_MS = 3_600_000
RETRY_MS = 600_000
TRANSMITTERS_MS = 7 * 24 * HOUR_MS
TICK_S = 60.0
SATNOGS_URL = "https://db.satnogs.org/api/transmitters/?format=json"
GP = "https://celestrak.org/NORAD/elements/gp.php"


@dataclass
class Source:
    id: str
    name: str
    kind: str                                   # url, file, manual
    url: str = ""
    user: str = ""
    password: str = ""                          # never sent to the page nor to the assistant
    enabled: bool = True
    update_hours: int = 12                      # 0: only by hand
    fetched: float = 0
    tried: float = 0
    error: str | None = None
    count: int = 0
    newest_epoch: float = 0
    oldest_epoch: float = 0
    public_only: bool = False                   # added by the assistant: never downloaded from this computer or the local network


@dataclass
class Settings:
    stations: list[Station] = field(default_factory=lambda: [Station("Madrid", 40.4168, -3.7038, 660.0)])
    station: int = 0
    station_chosen: bool = False
    second_station: int | None = None
    mask: float = 0.0
    min_max_el: float = 5.0
    pass_hours: int = 48
    utc: bool = False
    follow: str = "source:stations"             # all, favourites, source:<id>, group:<id>
    favourites: list[int] = field(default_factory=list)
    groups: dict[str, dict] = field(default_factory=dict)       # id → {name, members}
    mcp: bool = True


def _group(id: str, name: str) -> dict:
    return {"id": id, "name": name, "url": f"{GP}?GROUP={id}&FORMAT=json"}


PRESETS = [
    _group("stations", "Space Stations"), _group("amateur", "Amateur Radio"), {"id": "fossa", "name": "FOSSA", "url": f"{GP}?NAME=FOSSA&FORMAT=json"},
    _group("satnogs", "SatNOGS"), _group("weather", "Weather"), _group("cubesat", "CubeSats"), _group("education", "Education"),
    _group("last-30-days", "Last 30 Days' Launches"), _group("visual", "100 (or so) Brightest"), _group("active", "Active Satellites"),
    _group("analyst", "Analyst Satellites"), _group("resource", "Earth Resources"), _group("sar", "Synthetic Aperture Radar"),
    _group("sarsat", "Search & Rescue (SARSAT)"), _group("x-comm", "Experimental Comm"), _group("other-comm", "Other Comm"),
    _group("gnss", "GNSS"), _group("gps-ops", "GPS Operational"), _group("glo-ops", "GLONASS Operational"), _group("galileo", "Galileo"),
    _group("beidou", "Beidou"), _group("starlink", "Starlink"), _group("oneweb", "OneWeb"), _group("iridium-NEXT", "Iridium NEXT"),
    _group("orbcomm", "Orbcomm"), _group("globalstar", "Globalstar"), _group("geo", "Active Geosynchronous"),
    _group("science", "Space & Earth Science"), _group("engineering", "Engineering"), _group("geodetic", "Geodetic"),
    _group("military", "Miscellaneous Military"), _group("radar", "Radar Calibration"),
]
DEFAULT_SOURCES = ("stations", "amateur", "weather", "fossa")


def min_hours(url: str) -> int:
    """Celestrak asks for no more than one download of each list every 2 hours, and blocks who does not respect it."""
    host = fetch.parse_url(url).host or ""
    return 2 if re.search(r"(^|\.)celestrak\.(org|com)\.?$", host) else 1


def _now() -> float:
    return time.time() * 1000


def _within(since: float, length: float, now: float) -> bool:
    """A date in the future (the clock was changed) does not block anything."""
    return since > 0 and 0 <= now - since < length


def _number(value, low: float, high: float, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{what}: a number from {low:g} to {high:g}")
    return float(value)


def _integer(value, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{what}: an integer from {low} to {high}")
    return value


def _flag(value, what: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{what}: true or false")
    return value


def _text(value, what: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what}: a text")
    return value


def _ids(value, what: str) -> list[int]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{what}: a list of satellite numbers")
    return list(dict.fromkeys(_integer(v, 1, 999_999_999, what) for v in value))


def _station(value) -> Station:
    if isinstance(value, Station):
        value = asdict(value)
    if not isinstance(value, dict) or not {"name", "lat", "lon"} <= value.keys():
        raise ValueError("stations: each one needs name, lat and lon")
    name = _text(value["name"], "station name").strip()
    if not name:
        raise ValueError("station name: empty")
    return Station(name, _number(value["lat"], -90, 90, "lat"), _number(value["lon"], -180, 180, "lon"),
                   _number(value.get("alt_m", 0.0), -500, 10_000, "alt_m"))


def _settings(current: Settings, changes: dict) -> Settings:
    unknown = changes.keys() - {f.name for f in fields(Settings)}
    if unknown:
        raise ValueError(f"Unknown setting: {', '.join(sorted(unknown))}")
    new = copy_with(current, **changes)
    if not isinstance(new.stations, (list, tuple)) or not new.stations:
        raise ValueError("stations: at least one is needed")
    new.stations = [_station(s) for s in new.stations]
    last = len(new.stations) - 1
    # Indexes that were not given follow a list that became shorter
    if "station" not in changes and new.station > last:
        new.station = 0
    if "second_station" not in changes and new.second_station is not None and new.second_station > last:
        new.second_station = None
    new.station = _integer(new.station, 0, last, "station")
    if new.second_station is not None:
        new.second_station = _integer(new.second_station, 0, last, "second_station")
    new.station_chosen = _flag(new.station_chosen, "station_chosen")
    new.mask = _number(new.mask, 0, 90, "mask")
    new.min_max_el = _number(new.min_max_el, 0, 90, "min_max_el")
    new.pass_hours = _integer(new.pass_hours, 1, 720, "pass_hours")
    new.utc = _flag(new.utc, "utc")
    new.mcp = _flag(new.mcp, "mcp")
    if not re.fullmatch(r"all|favourites|(source|group):.+", _text(new.follow, "follow")):
        raise ValueError("follow: all, favourites, source:<id> or group:<id>")
    new.favourites = _ids(new.favourites, "favourites")
    if not isinstance(new.groups, dict) or not all(isinstance(g, dict) and {"name", "members"} <= g.keys() for g in new.groups.values()):
        raise ValueError("groups: id → {name, members}")
    new.groups = {_text(k, "group id"): {"name": _text(g["name"], "group name"), "members": _ids(g["members"], "members")}
                  for k, g in new.groups.items()}
    return new


def _source(data: dict) -> Source:
    s = Source(**{f.name: data[f.name] for f in fields(Source) if f.name in data})
    if not re.fullmatch(r"[a-z0-9-]+", s.id) or s.kind not in ("url", "file", "manual"):
        raise ValueError("bad source")
    for name in ("name", "url", "user", "password"):
        _text(getattr(s, name), name)
    for name in ("fetched", "tried", "newest_epoch", "oldest_epoch"):
        setattr(s, name, float(getattr(s, name)))
    s.enabled, s.update_hours, s.count, s.public_only = bool(s.enabled), int(s.update_hours), int(s.count), bool(s.public_only)
    if s.kind == "url":
        fetch.parse_url(s.url)
    return s


def _elements(data: dict) -> Elements:
    values = {f.name: data[f.name] for f in fields(Elements) if f.name in data}
    e = Elements(**values)
    _text(e.name, "name")
    _integer(e.id, 1, 999_999_999, "id")
    for name in ("epoch_ms", "mean_motion", "eccentricity", "inclination", "raan", "arg_perigee", "mean_anomaly", "bstar"):
        _number(getattr(e, name), -1e15, 1e15, name)
    return e


def _slug(name: str, taken) -> str:
    """A source id that is safe as a file name and is not taken."""
    plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:32].rstrip("-") or "source"
    result, n = base, 1
    while result in taken:
        n += 1
        result = f"{base}-{n}"
    return result


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _by_name(satellite: Satellite):
    return satellite.elements.name.casefold(), satellite.elements.id


def _newest(elements) -> dict[int, Elements]:
    result: dict[int, Elements] = {}
    for e in elements:
        if e.id not in result or e.epoch_ms > result[e.id].epoch_ms:
            result[e.id] = e
    return result


def _write(path: Path, data: bytes) -> None:
    """Atomic. The file is readable only by its owner: there can be passwords."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _set_aside(path: Path) -> None:
    log.warning("%s is not readable: renamed to .bad", path)
    path.replace(path.with_name(path.name + ".bad"))


def _read(path: Path, convert):
    """convert(json of the file), or None if there is no file or it is corrupt."""
    if not path.exists():
        return None
    try:
        return convert(json.loads(path.read_bytes()))
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        _set_aside(path)
        return None


def _write_json(path: Path, value) -> None:
    _write(path, json.dumps(value, indent=1, ensure_ascii=False).encode())


class Store:
    """All in the event loop; the heavy parts go to a thread. `changed(kind)` is called with settings, catalog, sources or transmitters."""
    MANUAL = "manual"
    presets: list[dict] = PRESETS               # {id, name, url}

    def __init__(self, folder: Path, changed: Callable[[str], None] = lambda kind: None, auto: bool = True) -> None:
        """Without auto nothing is downloaded unless it is asked for (add_url, edit_source, update)."""
        self.folder = Path(folder)
        self.changed = changed
        self.auto = auto
        self.satellites: dict[int, Satellite] = {}
        self.transmitters: dict[int, list[Transmitter]] = {}
        self.transmitters_fetched: float = 0
        self.transmitters_error: str | None = None
        self.updating: set[str] = set()                         # ids of the sources that are being downloaded
        self._elements: dict[str, list[Elements]] = {}          # of every source, also the disabled ones
        self._by_source: dict[str, dict[int, Satellite]] = {}   # of the enabled ones
        self._owner: dict[int, str] = {}                        # id of the source of each satellite
        self._validators: dict[str, tuple[str, str]] = {}       # ETag, Last-Modified
        self._database: list[Transmitter] = []
        self._transmitters_tried: float = 0
        self._transmitters_lock = asyncio.Lock()
        self._build_lock = asyncio.Lock()
        self._hosts: dict[str, asyncio.Lock] = {}
        self._downloads: dict[tuple, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()
        (self.folder / "sources").mkdir(parents=True, exist_ok=True, mode=0o700)
        self.settings = _read(self.folder / "settings.json", self._read_settings) or Settings()
        self.sources: dict[str, Source] = _read(self.folder / "sources.json", self._read_sources)
        first = self.sources is None
        if first:
            self.sources = {p["id"]: Source(p["id"], p["name"], "url", p["url"]) for i in DEFAULT_SOURCES for p in PRESETS if p["id"] == i}
        self.sources.setdefault(self.MANUAL, Source(self.MANUAL, "Manual", "manual", update_hours=0))
        if first:
            self._save_sources()
        self._elements[self.MANUAL] = _read(self.folder / "manual.json", lambda data: [_elements(e) for e in data]) or []
        self._user: list[Transmitter] = _read(self.folder / "transmitters_user.json", self._read_transmitters) or []
        self._merge_transmitters()

    @staticmethod
    def _read_settings(data) -> Settings:
        known = {f.name for f in fields(Settings)}
        return _settings(Settings(), {k: v for k, v in data.items() if k in known})

    def _read_sources(self, data) -> dict[str, Source]:
        sources = {}
        for item in data:
            s = _source(item)
            sources[s.id] = s
            self._validators[s.id] = (str(item.get("etag", "")), str(item.get("modified", "")))
        return sources

    @staticmethod
    def _read_transmitters(data) -> list[Transmitter]:
        known = {f.name for f in fields(Transmitter)}
        return [Transmitter(**{k: v for k, v in t.items() if k in known}) for t in data]

    def _save_sources(self) -> None:
        records = []
        for s in self.sources.values():
            etag, modified = self._validators.get(s.id, ("", ""))
            records.append(asdict(s) | {"etag": etag, "modified": modified})
        _write_json(self.folder / "sources.json", records)

    def _sources_changed(self) -> None:
        self._save_sources()
        self.changed("sources")

    def _file(self, id: str) -> Path:
        return self.folder / "sources" / f"{id}.txt"

    # Life

    async def start(self) -> None:
        """Loads, and begins the automatic updates."""
        for source in list(self.sources.values()):
            if source.kind != "manual":
                await self._load_source(source)
        database = self.folder / "transmitters.json"
        if database.exists():
            try:
                self._database = await asyncio.to_thread(lambda: parse_satnogs(database.read_text("utf-8-sig")))
                if not self._database:
                    raise ValueError("no transmitters")
                self.transmitters_fetched = database.stat().st_mtime * 1000
            except ValueError:
                _set_aside(database)
        self._merge_transmitters()
        await self._build()
        if self.auto:
            self._spawn(self._automatic())

    async def _load_source(self, source: Source) -> None:
        path = self._file(source.id)
        elements = []
        if path.exists():
            elements = (await asyncio.to_thread(lambda: parse(path.read_bytes().decode("utf-8-sig", "replace")))).elements
            if not elements:
                _set_aside(path)
        if elements:
            self._elements[source.id] = elements
        elif source.fetched:
            # Without its file a source must be downloaded again
            self._validators.pop(source.id, None)
            source.fetched = source.tried = source.count = 0
            source.error = "Stored data is missing or unreadable"
            self._sources_changed()

    async def close(self) -> None:
        tasks = [*self._tasks, *self._downloads.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _spawn(self, coroutine) -> None:
        def done(task: asyncio.Task) -> None:
            self._tasks.discard(task)
            if not task.cancelled() and task.exception():
                log.error("Background task failed", exc_info=task.exception())
        task = asyncio.get_running_loop().create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(done)

    async def _automatic(self) -> None:
        while True:
            for source in list(self.sources.values()):
                if source.kind == "url" and source.enabled:
                    self._begin(source.id, force=False)
            now = _now()
            if not _within(self.transmitters_fetched, TRANSMITTERS_MS, now) and not _within(self._transmitters_tried, HOUR_MS, now):
                self._spawn(self.update_transmitters())
            await asyncio.sleep(TICK_S)

    # Settings and catalogue

    def change(self, **settings) -> None:
        """Validates (ValueError), saves and tells."""
        self.settings = _settings(self.settings, settings)
        _write_json(self.folder / "settings.json", asdict(self.settings))
        self.changed("settings")

    @property
    def station(self) -> Station:
        return self.settings.stations[self.settings.station]

    async def _build(self) -> None:
        async with self._build_lock:
            snapshot = {s.id: self._elements.get(s.id, []) for s in self.sources.values() if s.enabled}
            cache = {sat.elements: sat for group in self._by_source.values() for sat in group.values()}

            def build():
                def satellite(e: Elements) -> Satellite:
                    if e not in cache:
                        cache[e] = Satellite(e)
                    return cache[e]
                by_source = {id: {i: satellite(e) for i, e in _newest(elements).items()} for id, elements in snapshot.items()}
                merged, owner = {}, {}
                for id, group in by_source.items():
                    for i, sat in group.items():
                        if i not in merged or sat.elements.epoch_ms > merged[i].elements.epoch_ms:
                            merged[i], owner[i] = sat, id
                return by_source, merged, owner

            self._by_source, self.satellites, self._owner = await asyncio.to_thread(build)
        self.changed("catalog")

    def followed(self) -> list[Satellite]:
        """Those of settings.follow, by name."""
        kind, _, id = self.settings.follow.partition(":")
        chosen = self.satellites.values()
        if kind == "favourites":
            chosen = [self.satellites[i] for i in self.settings.favourites if i in self.satellites]
        elif kind == "group" and id in self.settings.groups:
            chosen = [self.satellites[i] for i in self.settings.groups[id]["members"] if i in self.satellites]
        elif kind == "source" and id in self.sources:
            chosen = self._by_source.get(id, {}).values()
        return sorted(chosen, key=_by_name)

    def find(self, query: str | int, limit: int = 50) -> list[Satellite]:
        """By number, exact name, or part of the name or international designator; best first."""
        text = str(query).strip()
        number = int(text) if text.isascii() and text.isdigit() else None
        if isinstance(query, int):
            return [self.satellites[query]] if query in self.satellites else []
        folded, plain = text.casefold(), _plain(text)
        if not plain:
            return []

        def rank(sat: Satellite) -> int | None:
            e = sat.elements
            name = _plain(e.name)
            matches = (e.id == number, e.name.casefold() == folded, name == plain, name.startswith(plain), plain in name,
                       plain in _plain(e.intl_des))
            return next((i for i, match in enumerate(matches) if match), None)

        ranked = [(r, *_by_name(sat), sat) for sat in self.satellites.values() if (r := rank(sat)) is not None]
        return [item[-1] for item in sorted(ranked, key=lambda item: item[:-1])[:limit]]

    def source_of(self, sat_id: int) -> Source | None:
        return self.sources.get(self._owner.get(sat_id, ""))

    # Sources

    def _get(self, id: str, kind: str | None = None) -> Source:
        source = self.sources.get(id)
        if source is None or kind and source.kind != kind:
            raise ValueError("Unknown source")
        return source

    def _add(self, name: str, kind: str, **values) -> Source:
        source = Source(_slug(name, self.sources), name, kind, **values)
        self.sources[source.id] = source
        return source

    async def add_url(self, name: str, url: str, update_hours: int = 12, user: str = "", password: str = "",
                      public_only: bool = False) -> Source:
        """The download begins at once, in the background: update(id) waits for it."""
        address = fetch.parse_url(url)
        user, password = user or address.user or "", password or address.password or ""
        address = address.with_user(None)
        hours = _integer(update_hours, 0, 8760, "update_hours")
        hours = max(hours, min_hours(str(address))) if hours else 0
        source = self._add(name.strip() or address.host, "url", url=str(address), user=user, password=password, update_hours=hours,
                           public_only=public_only)
        self._sources_changed()
        self._begin(source.id, force=True)
        return source

    async def add_file(self, name: str, text: str, replace: str | None = None) -> tuple[Source, Parsed]:
        if replace is not None:
            self._get(replace, "file")
        data = text.removeprefix("\ufeff").encode()
        if len(data) > fetch.MAX_BYTES:
            raise ValueError("Larger than 30 MB")
        result = await asyncio.to_thread(parse, data.decode())
        if not result.elements:
            raise ValueError("No satellites found" + (f": {result.errors[0]}" if result.errors else ""))
        source = self._get(replace, "file") if replace is not None else self._add(name.strip() or "File", "file", update_hours=0)
        self._keep(source, result.elements, data)
        self._sources_changed()
        await self._build()
        return source, result

    def _keep(self, source: Source, elements: list[Elements], data: bytes) -> None:
        _write(self._file(source.id), data)
        self._elements[source.id] = elements
        self._describe(source, elements)

    def _describe(self, source: Source, elements: list[Elements]) -> None:
        newest = _newest(elements).values()
        source.fetched = source.tried = _now()
        source.error = None
        source.count = len(newest)
        source.newest_epoch = max((e.epoch_ms for e in newest), default=0)
        source.oldest_epoch = min((e.epoch_ms for e in newest), default=0)

    async def add_manual(self, elements: list[Elements]) -> None:
        """A satellite that was already written by hand is replaced."""
        have = {e.id: e for e in self._elements[self.MANUAL]} | _newest(elements)
        self.sources[self.MANUAL].enabled = True
        await self._set_manual(list(have.values()))

    async def remove_manual(self, sat_id: int) -> None:
        kept = [e for e in self._elements[self.MANUAL] if e.id != sat_id]
        if len(kept) == len(self._elements[self.MANUAL]):
            raise ValueError("That satellite was not added by hand")
        await self._set_manual(kept)

    async def _set_manual(self, elements: list[Elements]) -> None:
        _write_json(self.folder / "manual.json", [asdict(e) for e in elements])
        self._elements[self.MANUAL] = elements
        self._describe(self.sources[self.MANUAL], elements)
        self._sources_changed()
        await self._build()

    async def edit_source(self, id: str, **changes) -> Source:
        """name, url, user, password, enabled, update_hours. The address and its login only count for url sources.
        Credentials are forgotten when the address goes to another host, or from https to http, and they are not given again.
        Another address is one that the user chose: public_only is cleared."""
        old = self._get(id)
        unknown = changes.keys() - {"name", "url", "user", "password", "enabled", "update_hours"}
        if unknown:
            raise ValueError(f"Cannot change: {', '.join(sorted(unknown))}")
        new = copy_with(old)
        if "name" in changes:
            new.name = _text(changes["name"], "name").strip() or old.name
        if "enabled" in changes:
            new.enabled = _flag(changes["enabled"], "enabled")
        if old.kind == "url":
            if "url" in changes:
                address = fetch.parse_url(_text(changes["url"], "url"))
                if not fetch.keep_credentials(fetch.parse_url(old.url), address):
                    new.user = new.password = ""
                new.user, new.password = address.user or new.user, address.password or new.password
                new.url = str(address.with_user(None))
            new.user = _text(changes.get("user", new.user), "user")
            new.password = _text(changes.get("password", new.password), "password")
            hours = _integer(changes.get("update_hours", old.update_hours), 0, 8760, "update_hours")
            new.update_hours = max(hours, min_hours(new.url)) if hours else 0
        if new.url != old.url:
            new.public_only = False
            new.fetched = new.tried = 0
            new.error = None
        elif (new.user, new.password) != (old.user, old.password):
            new.tried = 0
            new.error = None
        if (new.url, new.user, new.password) != (old.url, old.user, old.password):
            self._validators.pop(id, None)
        self.sources[id] = new
        self._sources_changed()
        if new.enabled != old.enabled:
            await self._build()
        if new.kind == "url" and new.enabled and new != copy_with(old, name=new.name):
            self._begin(id, force=new.url != old.url)
        return new

    async def remove_source(self, id: str) -> None:
        if id == self.MANUAL:
            raise ValueError("The source of the satellites added by hand cannot be removed")
        self._get(id)
        del self.sources[id]
        self._elements.pop(id, None)
        self._validators.pop(id, None)
        self._file(id).unlink(missing_ok=True)
        self._sources_changed()
        await self._build()

    # Downloads

    async def update(self, id: str, force: bool = False) -> str | None:
        """None when it worked or nothing had to be done, or the reason. force ignores update_hours, but not the limit of Celestrak."""
        download = self._begin(id, force)
        # Who stops waiting does not stop the download of the others
        return await asyncio.shield(download) if isinstance(download, asyncio.Task) else download

    def _begin(self, id: str, force: bool) -> asyncio.Task | str | None:
        """The task that downloads the source, started if needed; or what update answers without downloading."""
        source = self.sources.get(id)
        if source is None:
            return "Unknown source"
        if source.kind != "url" or not source.enabled and not force:
            return None
        key = (id, source.url, source.user, source.password)
        if key in self._downloads:
            return self._downloads[key]
        now, minimum = _now(), min_hours(source.url)
        if force:
            if minimum > 1 and _within(source.fetched, minimum * HOUR_MS, now):
                return f"Updated recently: next download possible at {self._time_text(source.fetched + minimum * HOUR_MS)}"
        elif (not source.update_hours or _within(source.fetched, max(source.update_hours, minimum) * HOUR_MS, now)
              or source.error and _within(source.tried, RETRY_MS, now)):
            return None

        def done(task: asyncio.Task) -> None:
            self._downloads.pop(key, None)
            if not task.cancelled() and task.exception():
                log.error("Download of %s failed", id, exc_info=task.exception())
        task = self._downloads[key] = asyncio.get_running_loop().create_task(self._download(key))
        task.add_done_callback(done)
        return task

    def _time_text(self, ms: float) -> str:
        if self.settings.utc:
            return time.strftime("%H:%M UTC", time.gmtime(ms / 1000))
        return time.strftime("%H:%M", time.localtime(ms / 1000))

    async def _download(self, key: tuple) -> str | None:
        id, url, user, password = key

        def current() -> Source | None:
            """None if the source was removed or edited meanwhile: the answer is not of this one any more."""
            s = self.sources.get(id)
            return s if s and (s.url, s.user, s.password) == (url, user, password) else None

        async with self._hosts.setdefault(fetch.parse_url(url).host, asyncio.Lock()):
            if not current():
                return None
            self.updating.add(id)
            self.changed("sources")
            have = bool(self._elements.get(id))
            etag, modified = self._validators.get(id, ("", "")) if have else ("", "")
            response = result = reason = None
            unchanged = False
            try:
                response = await fetch.get(url, user, password, etag, modified, self.sources[id].public_only)
                if response.body is None:
                    unchanged = True
                else:
                    result = await asyncio.to_thread(lambda: parse(response.body.decode("utf-8-sig", "replace")))
                    if not result.elements:
                        reason = "No satellites in the downloaded file" + (f": {result.errors[0][:200]}" if result.errors else "")
            except fetch.FetchError as e:
                # Celestrak answers 403 instead of 304
                unchanged = have and e.code == 403 and "has not updated" in str(e)
                reason = None if unchanged else str(e)
            finally:
                self.updating.discard(id)
            source = current()
            if not source:
                return None
            if reason:
                source.tried, source.error = _now(), reason
            elif unchanged:
                source.fetched = source.tried = _now()
                source.error = None
            else:
                self._validators[id] = (response.etag, response.modified)
                self._keep(source, result.elements, response.body)
            self._sources_changed()
        if result and not reason:
            await self._build()
        return reason

    # Frequencies

    async def update_transmitters(self, force: bool = False) -> str | None:
        """The database of SatNOGS, at most weekly unless force."""
        async with self._transmitters_lock:
            if not force and _within(self.transmitters_fetched, TRANSMITTERS_MS, _now()):
                return None
            self._transmitters_tried = _now()
            try:
                body = (await fetch.get(SATNOGS_URL)).body
                database = await asyncio.to_thread(lambda: parse_satnogs(body.decode("utf-8-sig")))
                if not database:
                    raise ValueError("No transmitters in the answer")
            except (fetch.FetchError, ValueError) as e:
                self.transmitters_error = str(e)
                self.changed("transmitters")
                return self.transmitters_error
            _write(self.folder / "transmitters.json", body)
            self._database = database
            self.transmitters_fetched, self.transmitters_error = _now(), None
        self._merge_transmitters()
        self.changed("transmitters")
        return None

    def _merge_transmitters(self) -> None:
        """Those of the user first (they replace those of the database with the same uid), then the alive ones."""
        replaced = {t.uid for t in self._user}
        merged: dict[int, list[Transmitter]] = {}
        for t in [*self._user, *(t for t in self._database if t.uid not in replaced)]:
            merged.setdefault(t.sat, []).append(t)
        for items in merged.values():
            items.sort(key=lambda t: (not t.manual, not t.alive))
        self.transmitters = merged

    def save_transmitter(self, t: Transmitter) -> None:
        """Adds or replaces one of the user; an empty uid gets a new one."""
        _integer(t.sat, 1, 999_999_999, "sat")
        t = copy_with(t, uid=t.uid or f"user-{uuid.uuid4().hex[:12]}", manual=True)
        self._set_transmitters([*(u for u in self._user if u.uid != t.uid), t])

    def remove_transmitter(self, uid: str) -> None:
        kept = [t for t in self._user if t.uid != uid]
        if len(kept) == len(self._user):
            raise ValueError("Unknown transmitter of the user")
        self._set_transmitters(kept)

    def _set_transmitters(self, user: list[Transmitter]) -> None:
        _write_json(self.folder / "transmitters_user.json", [asdict(t) for t in user])
        self._user = user
        self._merge_transmitters()
        self.changed("transmitters")
