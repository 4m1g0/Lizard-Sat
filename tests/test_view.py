"""The shared view and the pages."""
import asyncio
import base64
import json
import time

import pytest

from websat.view import Pages

PNG = b"\x89PNG\r\n\x1a\n picture"


def run(coro):
    return asyncio.run(coro)


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


class FakePage:
    def __init__(self, pages: Pages) -> None:
        self.got: list[dict] = []
        self.page = pages.join(self.send)

    async def send(self, text: str) -> None:
        self.got.append(json.loads(text))


def test_time():
    async def main():
        pages = Pages()
        view = pages.view
        assert view.live and abs(view.now() - time.time() * 1000) < 100
        pages.set("user", simMs=1_000_000)
        assert not view.live and view.sim_ms == 1_000_000 and abs(view.now() - 1_000_000) < 100
        pages.set("user", rate=60)
        await asyncio.sleep(0.05)
        assert 1_002_900 < view.now() < 1_012_000
        pages.set("user", live=False, rate=0)
        stopped = view.now()
        await asyncio.sleep(0.02)
        assert view.now() == stopped
        pages.set("user", live=True)
        assert view.live and view.rate == 1
        pages.set("user", rate=10)
        assert not view.live and view.rate == 10 and abs(view.sim_ms - time.time() * 1000) < 100
    run(main())


def test_set_validates_everything_before_changing():
    pages = Pages()
    before = pages.view.json()
    for bad in ({"camera": "moon"}, {"panel": "x"}, {"selected": True}, {"selected": -1}, {"rate": float("nan")}, {"rate": "2"}, {"live": 1},
                {"simMs": 1e20}, {"options": {"tracks": 99}}, {"options": {"imagery": "bing"}}, {"options": {"x": 1}}, {"options": []},
                {"pass": {"id": 1}}, {"pass": {"id": 1, "fromMs": 5, "tcaMs": 1, "toMs": 9}}, {"note": "x" * 600}, {"seq": 3},
                {"camera": "follow", "selected": "25544"}):
        with pytest.raises(ValueError):
            pages.set("user", **bad)
    assert pages.view.json() == before


def test_set_and_json():
    pages = Pages()
    pages.set("Claude", selected=25544, note={"text": "look", "by": "somebody else"}, options={"tracks": 3}, camera="follow", panel="sky")
    pages.set("user", **{"pass": {"id": 25544, "fromMs": 1, "tcaMs": 2, "toMs": 3, "extra": 1}})
    j = pages.view.json()
    assert j["note"] == {"text": "look", "by": "Claude"} and j["selected"] == 25544 and j["seq"] == 2
    assert j["options"]["tracks"] == 3 and j["options"]["mode"] == "3D"
    assert j["pass"] == {"id": 25544, "fromMs": 1, "tcaMs": 2, "toMs": 3}
    assert set(j) == {"live", "simMs", "atMs", "rate", "selected", "pass", "camera", "options", "panel", "note", "seq"}
    pages.set("user", note=None, selected=None, **{"pass": None})
    assert pages.view.note is None and pages.view.selected is None and pages.view.pass_ is None


def test_every_page_is_told_and_a_slow_one_blocks_nobody():
    async def main():
        pages = Pages()

        async def stuck(_text):
            await asyncio.Event().wait()
        slow = pages.join(stuck)
        a = FakePage(pages)
        for i in range(100):
            pages.set("user", selected=i + 1)
            pages.tell("catalog")
        await settle()
        pages.set("user", selected=100)
        pages.tell("catalog")
        assert pages.count == 2 and len(slow.waiting) == 2                   # stuck in the first send: only the latest of each kind waits
        await settle()
        views = [m for m in a.got if m["type"] == "view"]
        assert views[-1]["view"]["selected"] == 100 and views[-1]["by"] == "user" and views[-1]["serverNow"] > 0
        assert {"type": "catalog"} in a.got
        pages.leave(slow)
        pages.leave(a.page)
        assert pages.count == 0
    run(main())


def test_screenshot():
    async def main():
        pages = Pages()
        with pytest.raises(LookupError):
            await pages.screenshot()
        a, b = FakePage(pages), FakePage(pages)
        pages.used(a.page)

        async def ask(timeout=5.0):
            task = asyncio.ensure_future(pages.screenshot(timeout))
            await settle()
            return task, next((m["id"] for m in reversed(a.got) if m["type"] == "screenshot"), None)
        task, n = await ask()
        assert n and not any(m["type"] == "screenshot" for m in b.got)
        pages.answer(b.page, n, png=base64.b64encode(PNG).decode())           # not the page that was asked
        assert not task.done()
        pages.answer(a.page, n, png="data:image/png;base64," + base64.b64encode(PNG).decode())
        assert await task == PNG
        task, n = await ask()
        pages.answer(a.page, n, error="no canvas")
        with pytest.raises(LookupError, match="no canvas"):
            await task
        task, _ = await ask(0.05)
        with pytest.raises(TimeoutError):
            await task
        task, _ = await ask()
        pages.leave(a.page)
        with pytest.raises(LookupError, match="closed"):
            await task
        assert not pages._shots
        pages.leave(b.page)
    run(main())
