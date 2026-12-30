"""``POST /mcp`` of the server, and the state of it in ``/api/mcp``.  Who may enter was already checked by ``App.guard``."""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

from aiohttp import web

from .protocol import Protocol, ToolError

QUICK = 0.5                     # an answer that takes longer goes out as an event stream, so that nobody times out meanwhile
BEAT = 5.0
MAX_CALLS = 8                   # at the same time


def command(request: web.Request) -> list[str]:
    """How to start the stdio side with this very installation and for this very server."""
    exe = Path(sys.executable).parent / "websat"
    cmd = [str(exe) if exe.exists() else shutil.which("websat") or "websat", "mcp"]
    host, port = (request.transport.get_extra_info("sockname") or ("127.0.0.1", 8070))[:2]
    host = f"[{host}]" if ":" in host else host
    return cmd if (host, port) == ("127.0.0.1", 8070) else [*cmd, "--url", f"http://{host}:{port}"]


class Endpoint:
    def __init__(self, app) -> None:
        self.app, self.running = app, 0

    async def info(self, request: web.Request):
        if request.method == "POST":
            self.app.store.change(mcp=bool((await request.json())["enabled"]))
        return web.json_response({"enabled": self.app.store.settings.mcp, "command": command(request), 
                                  "url": f"{request.scheme}://{request.host}/mcp",
                                  "needs_token": bool(self.app.token), "calls": list(getattr(self.app.box, "log", ()))})

    async def post(self, request: web.Request):
        if not self.app.store.settings.mcp:
            raise web.HTTPForbidden(text="the use by assistants is switched off in the settings of Lizard Sat")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="application/json expected")
        try:
            msg = await request.json()
        except ValueError:
            return web.json_response({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status=400)
        try:
            from .schemas import INSTRUCTIONS, TOOLS
            box = self.app.box or self.app.toolbox()
        except ImportError as e:
            raise web.HTTPServiceUnavailable(text=f"the tools for assistants cannot be loaded: {e}") from None
        base, latest = f"{request.scheme}://{request.host}", []

        async def call(name, args, progress):
            if self.running >= MAX_CALLS:
                raise ToolError(f"{MAX_CALLS} calls are already waiting; let them finish first")
            self.running += 1
            try:
                return await box.call(name, args, progress, base)
            finally:
                self.running -= 1
        proto = Protocol(TOOLS, INSTRUCTIONS, call)
        task = asyncio.ensure_future(proto.handle(msg, request.headers, lambda t, total, m: latest.append((t, total, m))))
        try:
            return await self._answer(request, task, msg, latest)
        finally:
            task.cancel()                          # the client left: stop waiting for it

    async def _answer(self, request, task, msg, latest):
        await asyncio.wait({task}, timeout=QUICK)
        if not task.done() and "text/event-stream" in request.headers.get("Accept", ""):
            return await self._stream(request, task, msg, latest)
        while not task.done():
            await asyncio.wait({task}, timeout=QUICK)
            if request.transport is None or request.transport.is_closing():
                raise asyncio.CancelledError
        status, answer = task.result()
        return web.Response(status=status) if answer is None else web.json_response(answer, status=status)

    async def _stream(self, request, task, msg, latest):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        await resp.prepare(request)
        meta = (msg.get("params") or {}).get("_meta") or {}
        ticket = meta.get("progressToken")
        loop = asyncio.get_running_loop()
        beat, sent = loop.time() - BEAT, -1.0

        async def send(obj) -> None:
            await resp.write(b"event: message\ndata: " + json.dumps(obj).encode() + b"\n\n")
        try:
            while not task.done():
                if loop.time() - beat >= BEAT:
                    beat = loop.time()
                    if ticket is not None and latest and latest[-1][0] > sent:
                        sent, total, note = latest[-1]
                        await send({"jsonrpc": "2.0", "method": "notifications/progress",
                                    "params": {"progressToken": ticket, "progress": sent, "total": total, "message": note}})
                    else:
                        await resp.write(b": waiting\n\n")
                    latest.clear()
                await asyncio.wait({task}, timeout=QUICK)
                if request.transport is None or request.transport.is_closing():
                    return resp
            await send(task.result()[1])
            await resp.write_eof()
        except ConnectionResetError:
            pass
        return resp


async def _no_stream(_request):
    raise web.HTTPMethodNotAllowed(_request.method, ["POST"])


def mount(web_app: web.Application, app) -> None:
    ep = Endpoint(app)
    r = web_app.router
    r.add_post("/mcp", ep.post)
    r.add_get("/mcp", _no_stream)
    r.add_delete("/mcp", _no_stream)
    r.add_get("/api/mcp", ep.info)
    r.add_post("/api/mcp", ep.info)
