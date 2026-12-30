"""Downloads by HTTP: conditional, with a size limit and careful with the credentials."""
from __future__ import annotations

import asyncio
import base64
import ipaddress
from dataclasses import dataclass

import aiohttp
from aiohttp.abc import AbstractResolver
from yarl import URL

MAX_BYTES = 30 * 1024 * 1024
MAX_REDIRECTS = 5
USER_AGENT = "LizardSat-web/0.1"
CONNECT_TIMEOUT = 20
READ_TIMEOUT = 60
REFUSED = "Refused: the address leads to this computer or the local network"
# IPv6 ranges that carry an IPv4 address in their last 32 bits: compatible, translated and NAT64
_EMBEDDING = tuple(ipaddress.ip_network(n) for n in ("::/96", "::ffff:0:0:0/96", "64:ff9b::/96"))


class FetchError(Exception):
    """The text is for the user. code is the HTTP status, 0 if there was no answer."""

    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Response:
    body: bytes | None                          # None: not modified since the validators that were given
    etag: str = ""
    modified: str = ""


def parse_url(address: str) -> URL:
    """An http or https address with a host; https if no scheme is written. ValueError otherwise."""
    address = address.strip()
    try:
        url = URL(address if "://" in address else f"https://{address}")
        if url.scheme in ("http", "https") and url.host and url.port:
            return url
    except (ValueError, TypeError):
        pass
    raise ValueError("Invalid address: only http and https")


def is_public(address: str) -> bool:
    """Whether an IP address is one of the internet: not of this computer, of a local network, reserved or multicast."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and any(ip in network for network in _EMBEDDING):
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is None and ip.is_site_local:
            return False
        ip = inner or ip
    return ip.is_global and not ip.is_multicast


class _PublicResolver(AbstractResolver):
    """What it answers is what aiohttp connects to: there is no second look up between the check and the connection."""

    def __init__(self) -> None:
        self.inner = resolver_factory()

    async def resolve(self, host, port=0, family=0):
        found = await self.inner.resolve(host, port, family)
        if not all(is_public(a["host"]) for a in found):
            raise FetchError(REFUSED)
        return found

    async def close(self) -> None:
        await self.inner.close()


resolver_factory = aiohttp.DefaultResolver


def _check_literal(url: URL) -> None:
    """aiohttp does not ask the resolver about a host that is written as an IP address."""
    host = url.raw_host.rstrip(".")
    if (":" in host or host.replace(".", "").isdigit()) and not is_public(host):
        raise FetchError(REFUSED)


def keep_credentials(old: URL, new: URL) -> bool:
    """Only to the same host, and never from https to http."""
    return old.host == new.host and not (old.scheme == "https" and new.scheme != "https")


async def get(address: str, user: str = "", password: str = "", etag: str = "", modified: str = "", public_only: bool = False) -> Response:
    """With public_only, it only connects to addresses of the internet, also after redirects."""
    resolver = None
    try:
        url = parse_url(address)
        user, password = user or url.user or "", password or url.password or ""
        headers = {"User-Agent": USER_AGENT}
        if etag:
            headers["If-None-Match"] = etag
        if modified:
            headers["If-Modified-Since"] = modified
        authorize = bool(user or password)
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_TIMEOUT, sock_read=READ_TIMEOUT)
        resolver = _PublicResolver() if public_only else None
        connector = aiohttp.TCPConnector(resolver=resolver)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()) as session:
            for _ in range(MAX_REDIRECTS + 1):
                if public_only:
                    _check_literal(url)
                sent = dict(headers)
                if authorize:
                    sent["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
                async with session.get(url.with_user(None), headers=sent, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308):
                        location = r.headers.get("Location")
                        if not location:
                            raise FetchError(f"HTTP {r.status}: redirect without address", r.status)
                        try:
                            target = parse_url(str(url.join(URL(location))))
                        except ValueError:
                            raise FetchError(f"HTTP {r.status}: redirect to an invalid address (only http and https)", r.status) from None
                        authorize = authorize and keep_credentials(url, target)
                        url = target
                        continue
                    if r.status == 304 and (etag or modified):
                        return Response(None, etag, modified)
                    if r.status != 200:
                        line = await _first_line(r)
                        raise FetchError(f"HTTP {r.status}: {line}" if line else f"HTTP {r.status}", r.status)
                    body = bytearray()
                    async for chunk in r.content.iter_chunked(65536):
                        body += chunk
                        if len(body) > MAX_BYTES:
                            raise FetchError(f"Larger than {MAX_BYTES // (1024 * 1024)} MB")
                    return Response(bytes(body), r.headers.get("ETag", ""), r.headers.get("Last-Modified", ""))
        raise FetchError("Too many redirects")
    except asyncio.TimeoutError:
        raise FetchError("Timed out") from None
    except aiohttp.ClientSSLError as e:
        raise FetchError(f"TLS error: {e}") from None
    except aiohttp.ClientConnectorError as e:
        raise FetchError(f"Cannot connect to {e.host}: {e.os_error.strerror or e.os_error}") from None
    except (aiohttp.ClientError, OSError) as e:
        raise FetchError(str(e) or type(e).__name__) from None
    except ValueError as e:
        raise FetchError(str(e)) from None
    finally:
        if resolver:
            await resolver.close()


async def _first_line(r: aiohttp.ClientResponse) -> str:
    try:
        text = (await r.content.read(2000)).decode("utf-8", "replace")
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return ""
    line = next((s.strip() for s in text.splitlines() if s.strip()), "")
    return "" if line.startswith("<") else line[:200]
