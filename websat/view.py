"""What the page shows. One for the whole server: every open page and the assistant see and change the same one."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import math
import time
from dataclasses import dataclass, field
from itertools import count
from typing import Awaitable, Callable

OPTIONS = {"imagery": "offline", "lighting": True, "labels": "selected", "orbits": "selected", "tracks": 1, "footprints": "selected", "mode": "3D"}
CAMERAS = ("free", "follow", "station", "sky", "home")
PANELS = ("globe", "passes", "sky", "satellites", "sources", "settings")
CHOICES = {"imagery": ("offline", "bluemarble", "satellite", "streets", "dark"), "labels": ("none", "selected", "all"),
           "orbits": ("none", "selected", "all"), "footprints": ("none", "selected", "all"), "mode": ("3D", "2D", "COLUMBUS")}
MAX_TRACKS, MAX_RATE, MAX_NOTE = 20, 100_000.0, 500
TIME_RANGE = (-4e11, 4.1e12)                    # ms: from 1957 to 2100


@dataclass
class View:
    live: bool = True
    sim_ms: float = 0                           # simulated time at at_ms
    at_ms: float = 0
    rate: float = 1.0
    selected: int | None = None
    pass_: dict | None = None                   # {id, fromMs, tcaMs, toMs}
    camera: str = "free"
    options: dict = field(default_factory=lambda: dict(OPTIONS))
    panel: str = "globe"
    note: dict | None = None                    # {text, by}
    seq: int = 0

    def now(self) -> float:
        """Simulated time in this moment."""
        t = time.time() * 1000
        return t if self.live else self.sim_ms + (t - self.at_ms) * self.rate

    def json(self) -> dict:
        """As in docs/SPEC.md."""
        return {"live": self.live, "simMs": self.sim_ms, "atMs": self.at_ms, "rate": self.rate, "selected": self.selected, "pass": self.pass_,
                "camera": self.camera, "options": dict(self.options), "panel": self.panel, "note": self.note, "seq": self.seq}


def _number(name: str, v, low: float, high: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not low <= v <= high:
        raise ValueError(f"{name} must be a number between {low:g} and {high:g}")
    return float(v)


def _choice(name: str, v, allowed: tuple):
    if v not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}")
    return v


def _satellite(name: str, v) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not 0 < v <= 999_999_999:
        raise ValueError(f"{name} must be a NORAD number")
    return v


def _pass(v) -> dict | None:
    if v is None:
        return None
    if not isinstance(v, dict) or not {"id", "fromMs", "tcaMs", "toMs"} <= v.keys():
        raise ValueError("pass must have id, fromMs, tcaMs and toMs")
    p = {"id": _satellite("pass.id", v["id"]), **{k: _number(f"pass.{k}", v[k], *TIME_RANGE) for k in ("fromMs", "tcaMs", "toMs")}}
    if not p["fromMs"] <= p["tcaMs"] <= p["toMs"]:
        raise ValueError("pass: fromMs, tcaMs and toMs must be in order")
    return p


def _options(v) -> dict:
    if not isinstance(v, dict):
        raise ValueError("options must be an object")
    for k, x in v.items():
        if k in CHOICES:
            _choice(f"options.{k}", x, CHOICES[k])
        elif k == "tracks":
            if isinstance(x, bool) or not isinstance(x, int) or not 0 <= x <= MAX_TRACKS:
                raise ValueError(f"options.tracks must be a whole number between 0 and {MAX_TRACKS}")
        elif k == "lighting":
            if not isinstance(x, bool):
                raise ValueError("options.lighting must be true or false")
        else:
            raise ValueError(f"unknown option {k!r} (known: {', '.join(OPTIONS)})")
    return v


def _note(v, by: str) -> dict | None:
    text = v.get("text") if isinstance(v, dict) else v
    if text is None or text == "":
        return None
    if not isinstance(text, str) or len(text) > MAX_NOTE:
        raise ValueError(f"note must be a text of at most {MAX_NOTE} characters")
    return {"text": text, "by": by}


class Page:
    """One connected page. What waits to be sent is kept by kind, so a slow page gets only the latest and holds back nobody."""

    def __init__(self, send: Callable[[str], Awaitable]) -> None:
        self.send, self.used = send, time.monotonic()
        self.waiting: dict[str, str] = {}
        self.wake = asyncio.Event()
        self.task = asyncio.ensure_future(self._write())

    def push(self, key: str, message: dict) -> None:
        self.waiting[key] = json.dumps(message)
        self.wake.set()

    async def _write(self) -> None:
        try:
            while True:
                await self.wake.wait()
                self.wake.clear()
                while self.waiting:
                    await self.send(self.waiting.pop(next(iter(self.waiting))))
        except (ConnectionError, RuntimeError):
            pass                                # the reading side notices and leaves


class Pages:
    """The view and the pages that are open."""
    view: View

    def __init__(self, view: View | None = None) -> None:
        self.view = view or View()
        self._pages: set[Page] = set()
        self._shots: dict[int, tuple[Page, asyncio.Future]] = {}
        self._ids = count(1)

    @property
    def count(self) -> int:
        """Pages connected."""
        return len(self._pages)

    def join(self, send: Callable[[str], Awaitable]) -> Page:
        page = Page(send)
        self._pages.add(page)
        page.push("view", self.message())
        return page

    def leave(self, page: Page) -> None:
        self._pages.discard(page)
        page.task.cancel()
        for owner, future in self._shots.values():
            if owner is page and not future.done():
                future.set_exception(LookupError("the page was closed before it sent the picture"))

    def used(self, page: Page) -> None:
        page.used = time.monotonic()

    def message(self, by: str | None = None) -> dict:
        """The view as the pages get it."""
        return {"type": "view", "view": self.view.json(), "serverNow": time.time() * 1000, "by": by}

    def set(self, by: str, **changes) -> View:
        """Changes some fields (names of the JSON: live, simMs, rate, selected, pass, camera, options (partial), panel, note) and tells every page.
        simMs without live means live=False. Validates everything: ValueError with a text that
        can be read. `by`: "user" or the name of the assistant."""
        view, new = self.view, {}
        unknown = changes.keys() - {"live", "simMs", "rate", "selected", "pass", "camera", "options", "panel", "note"}
        if unknown:
            raise ValueError(f"unknown field {', '.join(sorted(unknown))}")
        live = changes.get("live")
        if "live" in changes and not isinstance(live, bool):
            raise ValueError("live must be true or false")
        sim = _number("simMs", changes["simMs"], *TIME_RANGE) if "simMs" in changes else None
        rate = _number("rate", changes["rate"], -MAX_RATE, MAX_RATE) if "rate" in changes else None
        if live is None and (sim is not None or (rate is not None and view.live and rate != 1)):
            live = False
        if live:
            new.update(live=True, rate=1.0)
        elif live is False or (rate is not None and not view.live):
            new.update(live=False, sim_ms=view.now() if sim is None else sim, at_ms=time.time() * 1000)
            if rate is not None:
                new["rate"] = rate
        if "selected" in changes:
            new["selected"] = None if changes["selected"] is None else _satellite("selected", changes["selected"])
        if "pass" in changes:
            new["pass_"] = _pass(changes["pass"])
        if "camera" in changes:
            new["camera"] = _choice("camera", changes["camera"], CAMERAS)
        if "panel" in changes:
            new["panel"] = _choice("panel", changes["panel"], PANELS)
        if "options" in changes:
            new["options"] = {**view.options, **_options(changes["options"])}
        if "note" in changes:
            new["note"] = _note(changes["note"], by)
        for k, v in new.items():
            setattr(view, k, v)
        view.seq += 1
        message = self.message(by)
        for page in self._pages:
            page.push("view", message)
        return view

    async def screenshot(self, timeout: float = 20.0) -> bytes:
        """PNG of the globe of the page that was used last. LookupError if no page is open; TimeoutError if it does
        not answer (tab in the background)."""
        if not self._pages:
            raise LookupError("no page of Lizard Sat is open")
        page = max(self._pages, key=lambda p: p.used)
        n, future = next(self._ids), asyncio.get_running_loop().create_future()
        self._shots[n] = (page, future)
        try:
            page.push(f"screenshot:{n}", {"type": "screenshot", "id": n})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:            # not the builtin one before Python 3.11
            raise TimeoutError("the page did not answer; its tab may be in the background") from None
        finally:
            del self._shots[n]

    def answer(self, page: Page, n, png=None, error=None) -> None:
        """What a page sends back for a screenshot; ignored if nobody waits for it from that page."""
        owner, future = self._shots.get(n, (None, None)) if isinstance(n, int) else (None, None)
        if owner is not page or future.done():
            return
        try:
            data = base64.b64decode(str(png or "").split(",")[-1], validate=True)
        except binascii.Error:
            data = b""
        if data.startswith(b"\x89PNG"):
            future.set_result(data)
        else:
            future.set_exception(LookupError(f"the page could not take the picture: {str(error or 'not a PNG')[:200]}"))

    def tell(self, kind: str) -> None:
        """{"type": kind} to every page."""
        for page in self._pages:
            page.push(kind, {"type": kind})
