"""`websat` command."""
from __future__ import annotations

import argparse
import logging
import os
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__

HERE = ("127.0.0.1", "localhost", "::1")
FAR = 1 << 30                                   # Windows locks bytes even for reading: lock one far from the address


def config_folder() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "websat"


def lock(folder: Path, address: str):
    """Only one server uses a folder. Returns (open lock file, None), or (None, address of the server that has it)."""
    folder.mkdir(parents=True, exist_ok=True)
    f = os.fdopen(os.open(folder / "lock", os.O_RDWR | os.O_CREAT, 0o600), "r+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(FAR)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        other = f.readline().strip()
        f.close()
        return None, other
    f.seek(0)
    f.truncate()
    f.write(address + "\n")
    f.flush()
    return f, None


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="websat", description="Satellite tracker in the browser, with a 3D globe and pass predictions.")
    p.add_argument("command", nargs="?", choices=["serve", "mcp"], default="serve",
                   help="mcp: MCP server over stdin/stdout for AI assistants, which uses the Lizard Sat that is running")
    p.add_argument("--url", default=os.environ.get("WEBSAT_URL", "http://127.0.0.1:8070"), help="for mcp: where Lizard Sat is running")
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to use it from other computers (needs a token)")
    p.add_argument("--port", type=int, default=8070)
    p.add_argument("--token", default=os.environ.get("WEBSAT_TOKEN", ""), help="access token; generated if --host is not this computer")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.add_argument("--folder", type=Path, help="where the settings and elements are kept (default: ~/.config/websat)")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)
    if a.command == "mcp":
        from .mcp.stdio import main as mcp_main
        sys.exit(mcp_main(a.url, a.token))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if a.host not in HERE and not a.token:
        a.token = secrets.token_urlsafe(12)
    here = "localhost" if a.host in (*HERE, "0.0.0.0", "::") else a.host
    tail = f"/?token={a.token}" if a.token else "/"
    address = f"http://{here}:{a.port}{tail}"
    held, other = lock(a.folder or config_folder(), address)
    if held is None:
        sys.exit(f"Lizard Sat is already running{f': {other}' if other else ''}")
    with held:
        with socket.socket(socket.AF_INET6 if ":" in a.host else socket.AF_INET) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((a.host, a.port))
            except OSError as e:
                sys.exit(f"Port {a.port} cannot be used ({e.strerror}). Choose another one with --port.")

        from aiohttp import web

        from .server import App
        app = App(a.folder or config_folder(), a.token).build()
        print(f"Lizard Sat {__version__}: {address}", flush=True)
        if a.host in ("0.0.0.0", "::"):
            print(f"from other computers: http://{socket.gethostname()}:{a.port}{tail}", flush=True)
        if not a.no_browser:
            threading.Timer(1.0, webbrowser.open, (address,)).start()
        web.run_app(app, host=a.host, port=a.port, print=None)


if __name__ == "__main__":
    main()
