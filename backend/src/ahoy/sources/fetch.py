"""The SSRF-safe URL fetcher (spec/sources.md -> Fetching a URL).

The only outbound path besides GitHub and Gemini. Per hop: the URL is parsed, its scheme,
port and userinfo checked, the host resolved **once**, every address checked, and the
request sent to the first checked IP with the original host in `Host` and as the TLS SNI
name (httpcore verifies the certificate against `sni_hostname`). Redirects are followed by
hand, at most 3, each hop checked again. A fresh client per hop: no cookie or pooled
connection crosses hops, and `trust_env=False` keeps proxies and `.netrc` out.

The URL is user data: it never reaches a log line or an error message. Errors are
`FetchError(reason)` raised `from None`; logs carry the source kind and host only.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import logging
import os
import socket
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib import metadata
from typing import Literal, Protocol

import httpx

from ahoy.config import Settings
from ahoy.logging import quiet_http_loggers

log = logging.getLogger("ahoy.sources.fetch")

Resolver = Callable[[str], Awaitable[list[str]]]
FetchReason = Literal["url_not_public", "fetch_failed", "too_large", "unsupported_type"]

quiet_http_loggers()  # the URL must never reach a log line

MAX_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 3
CONNECT_TIMEOUT_S = 10.0
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_REFUSED_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use NAT64
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("::/96"),  # IPv4-compatible (deprecated)
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated (SIIT)
)
_CHUNK = 64 * 1024


class FetchError(Exception):
    """A refused or failed fetch. The message is the reason only, never the URL."""

    def __init__(self, reason: FetchReason) -> None:
        super().__init__(reason)
        self.reason: FetchReason = reason


@dataclass(frozen=True)
class Fetched:
    final_url: str
    kind: Literal["pdf", "html"]
    content_type: str
    body: bytes
    sha256: str
    charset: str | None = None  # the declared charset of an HTML body (None: UTF-8)


class Fetcher(Protocol):
    async def __call__(self, url: str) -> Fetched: ...


def _version() -> str:
    try:
        return metadata.version("ahoy")
    except metadata.PackageNotFoundError:
        return "0"


async def default_resolver(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _is_public(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address to connect to, or None when it must be refused."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.scope_id is not None or any(ip in net for net in _REFUSED_NETS):
            return None
    if not ip.is_global or ip.is_multicast:
        return None
    return ip


@dataclass(frozen=True)
class _Target:
    url: httpx.URL  # the logical URL (host name), used for redirects and final_url
    scheme: str
    host: str  # ASCII (IDNA) host, no brackets
    port: int


def _parse(url: str | httpx.URL) -> _Target:
    # Raise after the except block, so no httpx exception (with the URL) stays in __context__.
    try:
        parsed = url if isinstance(url, httpx.URL) else httpx.URL(url)
        scheme = parsed.scheme
        host = parsed.raw_host.decode("ascii").lower()
        port = parsed.port
    except Exception:
        scheme = ""
    if not scheme:
        raise FetchError("url_not_public")
    if scheme not in ("http", "https") or not host or parsed.userinfo:
        raise FetchError("url_not_public")
    if port is None:
        port = 443 if scheme == "https" else 80
    if port not in (80, 443):
        raise FetchError("url_not_public")
    return _Target(parsed.copy_with(fragment=None), scheme, host, port)


def _rewrite_arxiv(target: _Target) -> _Target:
    path = target.url.path
    if target.host == "arxiv.org" and target.scheme == "https" and path.startswith("/abs/"):
        return _parse(target.url.copy_with(path="/pdf/" + path[len("/abs/") :]))
    return target


async def _check_host(host: str, resolver: Resolver) -> str:
    """Resolve once; every address must be public. Returns the IP to connect to."""
    try:
        literal: str | None = str(ipaddress.ip_address(host))
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [literal]
    else:
        addresses = []
        with contextlib.suppress(Exception):
            addresses = await resolver(host)
    if not addresses:
        raise FetchError("fetch_failed")
    checked = [_is_public(a) for a in addresses]
    public = [ip for ip in checked if ip is not None]
    if len(public) != len(checked):
        raise FetchError("url_not_public")
    first = public[0]
    return f"[{first}]" if first.version == 6 else str(first)


def _host_header(target: _Target) -> str:
    host = f"[{target.host}]" if ":" in target.host else target.host
    default = 443 if target.scheme == "https" else 80
    return host if target.port == default else f"{host}:{target.port}"


class _Decoder:
    """Bounded Content-Encoding decoder: never yields more than `limit` bytes at once."""

    def __init__(self, encoding: str) -> None:
        encoding = encoding.strip().lower()
        if encoding in ("", "identity"):
            self._z: zlib._Decompress | None = None
        elif encoding in ("gzip", "x-gzip"):
            self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == "deflate":
            self._z = zlib.decompressobj()
        else:
            raise FetchError("fetch_failed")

    def feed(self, data: bytes, limit: int) -> bytes:
        if self._z is None:
            return data
        out: bytes | None = None
        with contextlib.suppress(zlib.error):
            out = self._z.decompress(data, limit + 1)
        if out is None:
            raise FetchError("fetch_failed")
        if self._z.unconsumed_tail:  # more output pending than the cap allows
            return out + b"\0"  # at least limit + 2 bytes in total: over the cap
        return out

    def finish(self) -> None:
        """A compressed stream must end cleanly; a truncated one is a failed fetch."""
        if self._z is not None and not self._z.eof:
            raise FetchError("fetch_failed")


async def _read_capped(response: httpx.Response) -> bytes:
    declared = response.headers.get("content-length")
    if (
        declared
        and declared.isdigit()
        and int(declared) > MAX_BYTES
        and not (response.headers.get("content-encoding"))
    ):
        raise FetchError("too_large")
    decoder = _Decoder(response.headers.get("content-encoding", ""))
    body = bytearray()
    async for raw in response.aiter_raw(_CHUNK):
        body += decoder.feed(raw, MAX_BYTES - len(body))
        if len(body) > MAX_BYTES:
            raise FetchError("too_large")
    decoder.finish()
    return bytes(body)


def _media_type(response: httpx.Response) -> tuple[str, str | None]:
    value = response.headers.get("content-type", "")
    main, _, params = value.partition(";")
    charset = None
    for param in params.split(";"):
        name, _, val = param.partition("=")
        if name.strip().lower() == "charset":
            charset = val.strip().strip("\"'") or None
    return main.strip().lower(), charset


def _sniff(body: bytes, media: str, charset: str | None) -> Literal["pdf", "html"]:
    if body.startswith(b"%PDF-"):
        return "pdf"
    if media not in _HTML_TYPES:
        raise FetchError("unsupported_type")
    text: str | None = None
    with contextlib.suppress(LookupError, UnicodeDecodeError):
        text = body.decode(charset or "utf-8")
    if text is None or "\x00" in text:
        raise FetchError("unsupported_type")
    return "html"


def _headers(settings: Settings, target: _Target) -> dict[str, str]:
    return {
        "Host": _host_header(target),
        "User-Agent": f"aHoy-fetch/{_version()} (+{settings.app_origin}/about/fetch)",
        "Accept": "text/html, application/pdf;q=0.9",
        "Accept-Encoding": "identity",
    }


async def _fetch(
    url: str,
    settings: Settings,
    resolver: Resolver,
    transport: httpx.AsyncBaseTransport | None,
) -> Fetched:
    target = _rewrite_arxiv(_parse(url))
    for hop in range(MAX_REDIRECTS + 1):
        ip = await _check_host(target.host, resolver)
        pinned = httpx.URL(f"{target.scheme}://{ip}:{target.port}").copy_with(
            raw_path=target.url.raw_path
        )
        hop_transport = transport or httpx.AsyncHTTPTransport(trust_env=False, retries=0)
        async with httpx.AsyncClient(
            transport=hop_transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(CONNECT_TIMEOUT_S),
        ) as client:
            request = client.build_request(
                "GET",
                pinned,
                headers=_headers(settings, target),
                extensions={"sni_hostname": target.host},
            )
            response = await client.send(request, stream=True)
            try:
                if response.status_code in _REDIRECT_CODES:
                    location = response.headers.get("location")
                    if not location or hop == MAX_REDIRECTS:
                        raise FetchError("fetch_failed")
                    next_url: httpx.URL | None = None
                    with contextlib.suppress(Exception):
                        next_url = target.url.join(location)
                    if next_url is None:
                        raise FetchError("url_not_public")
                    target = _parse(next_url)
                    continue
                if response.status_code != 200:
                    raise FetchError("fetch_failed")
                body = await _read_capped(response)
                media, charset = _media_type(response)
            finally:
                await response.aclose()
        kind = _sniff(body, media, charset)
        log.info("fetched source kind=%s host=%s", kind, target.host)
        return Fetched(
            final_url=str(target.url),
            kind=kind,
            content_type=media,
            body=body,
            sha256=hashlib.sha256(body).hexdigest(),
            charset=charset if kind == "html" else None,
        )
    raise FetchError("fetch_failed")  # unreachable: the last hop returns or raises


async def fetch(
    url: str,
    *,
    settings: Settings,
    resolver: Resolver | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Fetched:
    """Fetch a Link source. Raises `FetchError`; never logs or reports the URL."""
    host = "?"
    try:
        async with asyncio.timeout(settings.fetch_timeout_s):
            with contextlib.suppress(FetchError):
                host = _parse(url).host
            return await _fetch(url, settings, resolver or default_resolver, transport)
    except FetchError as err:
        reason = err.reason
    except Exception:  # timeouts, httpx/httpcore/ssl errors: their text may hold the URL
        reason = "fetch_failed"
    log.info("fetch refused kind=link host=%s reason=%s", host, reason)
    raise FetchError(reason) from None


# --- Mock path (dev and test only) -------------------------------------------------------

MOCK_ENVS = ("dev", "test")
MOCK_HTML = (
    "<!DOCTYPE html><html><head><title>A fixture document</title></head><body>"
    "<h1>A fixture document</h1>"
    + "".join(
        f"<h2>Section {n}</h2><p>This is paragraph {n} of the fixture document that the mock "
        "fetcher serves in dev and test. It has enough text to pass the extraction minimum "
        "and a few headings so that sections can be split.</p>"
        for n in range(1, 6)
    )
    + "</body></html>"
).encode()


class MockFetcher:
    """Serves the fixture document for any http(s) URL. Refused outside dev and test."""

    def __init__(self, settings: Settings) -> None:
        env_var = os.environ.get("AHOY_ENV")
        if settings.ahoy_env not in MOCK_ENVS or (env_var is not None and env_var not in MOCK_ENVS):
            raise RuntimeError("mock fetch is only allowed when AHOY_ENV is dev or test")

    async def __call__(self, url: str) -> Fetched:
        target = _rewrite_arxiv(_parse(url))
        return Fetched(
            final_url=str(target.url),
            kind="html",
            content_type="text/html",
            body=MOCK_HTML,
            sha256=hashlib.sha256(MOCK_HTML).hexdigest(),
        )


class RealFetcher:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def __call__(self, url: str) -> Fetched:
        return await fetch(url, settings=self._settings)


def make_fetcher(settings: Settings, *, mock: bool) -> Fetcher:
    """The fetcher for this process: the mock (dev/test only) or the real one."""
    return MockFetcher(settings) if mock else RealFetcher(settings)
