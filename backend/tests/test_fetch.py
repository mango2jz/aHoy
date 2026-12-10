"""The SSRF-safe fetcher (spec/sources.md -> Fetching a URL, Tests -> Fetcher). No real network:
every request goes to a recording mock transport, and every test asserts none of them went to
a non-global address."""

from __future__ import annotations

import asyncio
import gzip
import ipaddress
import logging
import zlib
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from ahoy.config import Settings
from ahoy.sources.fetch import (
    _CHUNK,
    MAX_BYTES,
    FetchError,
    MockFetcher,
    RealFetcher,
    _Decoder,
    fetch,
    make_fetcher,
)

PUBLIC = "93.184.215.14"
PUBLIC_2 = "93.184.215.15"
PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"
SECRET = "tok_5ecretQueryValue9f3a"
HTML = b"<!DOCTYPE html><html><body><h1>Title</h1><p>Hello.</p></body></html>"
PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n"


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, ahoy_env="test", **kw)


class Resolver:
    """host -> addresses; a list of answers is returned one per call (DNS rebinding)."""

    def __init__(self, answers: dict[str, list[str] | list[list[str]]]) -> None:
        self.answers = answers
        self.calls: list[str] = []

    async def __call__(self, host: str) -> list[str]:
        self.calls.append(host)
        answer = self.answers[host]
        if answer and isinstance(answer[0], list):
            n = sum(1 for h in self.calls if h == host) - 1
            return list(answer[min(n, len(answer) - 1)])  # type: ignore[arg-type]
        return list(answer)  # type: ignore[arg-type]


class Recorder(httpx.MockTransport):
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        super().__init__(record)

    def assert_all_public(self) -> None:
        for request in self.requests:
            ip = ipaddress.ip_address(request.url.host)  # always an IP literal, never a name
            assert ip.is_global and not ip.is_multicast


class Body(httpx.AsyncByteStream):
    """A body streamed in network-sized chunks (`content=` would be pre-read by httpx)."""

    def __init__(self, data: bytes, chunk: int = 16 * 1024) -> None:
        self.data, self.chunk = data, chunk

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i in range(0, len(self.data), self.chunk):
            yield self.data[i : i + self.chunk]


def html(body: bytes = HTML, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(status, stream=Body(body), headers=headers)


def ok(body: bytes = HTML, ctype: str = "text/html; charset=utf-8", **headers: str) -> Any:
    return lambda _req: html(body, **{"content-type": ctype, **headers})


async def run(
    url: str,
    resolver: Resolver,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    **kw: Any,
) -> tuple[Any, Recorder]:
    transport = Recorder(handler or ok())
    try:
        result: Any = await fetch(
            url, settings=settings(**kw), resolver=resolver, transport=transport
        )
    except FetchError as err:
        result = err
    transport.assert_all_public()
    return result, transport


async def refused(url: str, answers: list[str], reason: str = "url_not_public") -> None:
    result, transport = await run(url, Resolver({"example.org": answers}))
    assert isinstance(result, FetchError) and result.reason == reason
    assert transport.requests == []
    assert "example" not in str(result) and SECRET not in str(result)
    assert result.__suppress_context__


# --- Success path, pinning, headers -----------------------------------------------------


async def test_fetch_html_pins_ip_with_host_and_sni() -> None:
    resolver = Resolver({"example.org": [PUBLIC]})
    got, transport = await run(f"https://example.org/a/b?token={SECRET}#frag", resolver)
    assert got.kind == "html" and got.body == HTML and got.content_type == "text/html"
    assert got.final_url == f"https://example.org/a/b?token={SECRET}"
    assert len(got.sha256) == 64
    (req,) = transport.requests
    assert str(req.url) == f"https://{PUBLIC}/a/b?token={SECRET}"
    assert req.headers["host"] == "example.org"
    assert req.extensions["sni_hostname"] == "example.org"
    assert req.headers["accept-encoding"] == "identity"
    assert req.headers["accept"] == "text/html, application/pdf;q=0.9"
    assert req.headers["user-agent"].startswith("aHoy-fetch/")
    assert req.headers["user-agent"].endswith("(+http://127.0.0.1:5173/about/fetch)")
    assert "cookie" not in req.headers and "authorization" not in req.headers
    assert req.method == "GET"


async def test_ipv6_answer_is_bracketed() -> None:
    got, transport = await run("https://example.org/x", Resolver({"example.org": [PUBLIC_V6]}))
    assert got.kind == "html"
    assert str(transport.requests[0].url) == f"https://[{PUBLIC_V6}]/x"


async def test_ipv6_literal_host() -> None:
    got, transport = await run(f"http://[{PUBLIC_V6}]/x", Resolver({}))
    assert got.kind == "html"
    (req,) = transport.requests
    assert req.headers["host"] == f"[{PUBLIC_V6}]"
    assert str(req.url) == f"http://[{PUBLIC_V6}]/x"


async def test_public_ipv4_mapped_connects_to_unwrapped_ipv4() -> None:
    got, transport = await run(
        "https://example.org/", Resolver({"example.org": [f"::ffff:{PUBLIC}"]})
    )
    assert got.kind == "html"
    assert transport.requests[0].url.host == PUBLIC


# --- Refused address classes ------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",  # noqa: S104 - unspecified
        "240.0.0.1",  # reserved
    ],
)
async def test_refuses_ipv4_non_global(address: str) -> None:
    await refused("https://example.org/", [address])


@pytest.mark.parametrize(
    "address",
    ["fd00::1", "::1", "fe80::1", "fe80::1%1", "::", "::7f00:1", "::a00:1", "::ffff:0:7f00:1"],
)
async def test_refuses_ipv6_non_global(address: str) -> None:
    await refused("https://example.org/", [address])


@pytest.mark.parametrize(
    "address", ["::ffff:127.0.0.1", "::ffff:169.254.169.254", "::ffff:10.0.0.1"]
)
async def test_refuses_ipv4_mapped_private(address: str) -> None:
    await refused("https://example.org/", [address])


@pytest.mark.parametrize("address", ["64:ff9b::5db8:d70e", "64:ff9b:1::5db8:d70e"])
async def test_refuses_nat64(address: str) -> None:
    await refused("https://example.org/", [address])


def test_nat64_sample_is_otherwise_global() -> None:
    # Guards the NAT64 test: without the explicit refusal this address passes is_global.
    # (2002::/16 is already non-global in Python 3.13's table; it is refused explicitly too.)
    assert ipaddress.ip_address("64:ff9b::5db8:d70e").is_global


async def test_refuses_6to4() -> None:
    await refused("https://example.org/", ["2002:5db8:d70e::1"])


@pytest.mark.parametrize("address", ["224.0.0.1", "239.255.255.250", "ff02::1", "ff0e::1"])
async def test_refuses_multicast(address: str) -> None:
    await refused("https://example.org/", [address])


async def test_refuses_mixed_public_and_private_resolution() -> None:
    await refused("https://example.org/", [PUBLIC, "127.0.0.1"])
    await refused("https://example.org/", ["10.0.0.1", PUBLIC])


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/",
        "http://2130706433/",
    ],
)
async def test_refuses_private_literal_hosts(url: str) -> None:
    # 2130706433 is 127.0.0.1 in decimal: the resolver is what turns it into an address.
    result, transport = await run(url, Resolver({"2130706433": ["127.0.0.1"]}))
    assert isinstance(result, FetchError) and result.reason == "url_not_public"
    assert transport.requests == []


async def test_refuses_empty_resolution() -> None:
    await refused("https://example.org/", [], reason="fetch_failed")


# --- Scheme, port, userinfo -------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@example.org/",
        "https://user@example.org/",
        "http://example.org:8080/",
        "https://example.org:8443/",
        "ftp://example.org/file.pdf",
        "file:///etc/passwd",
        "gopher://example.org/",
        "not a url",
        "",
    ],
)
async def test_refuses_bad_scheme_port_or_userinfo(url: str) -> None:
    resolver = Resolver({"example.org": [PUBLIC]})
    result, transport = await run(url, resolver)
    assert isinstance(result, FetchError) and result.reason == "url_not_public"
    assert transport.requests == [] and resolver.calls == []


async def test_explicit_default_ports_are_allowed() -> None:
    got, transport = await run("https://example.org:443/", Resolver({"example.org": [PUBLIC]}))
    assert got.kind == "html"
    got, transport = await run("http://example.org:80/", Resolver({"example.org": [PUBLIC]}))
    assert got.kind == "html" and transport.requests[0].url.scheme == "http"


# --- Redirects --------------------------------------------------------------------------


def redirects(chain: dict[str, str]) -> Callable[[httpx.Request], httpx.Response]:
    """Redirect by request Host header; the last host serves HTML."""

    def handler(request: httpx.Request) -> httpx.Response:
        target = chain.get(request.headers["host"])
        if target is None:
            return html(HTML, **{"content-type": "text/html"})
        return httpx.Response(302, headers={"location": target})

    return handler


async def test_redirect_to_private_address_refused() -> None:
    resolver = Resolver({"a.example": [PUBLIC], "internal.example": ["10.1.2.3"]})
    result, transport = await run(
        "https://a.example/", resolver, redirects({"a.example": "http://internal.example/admin"})
    )
    assert isinstance(result, FetchError) and result.reason == "url_not_public"
    assert len(transport.requests) == 1


async def test_redirect_to_private_literal_refused() -> None:
    resolver = Resolver({"a.example": [PUBLIC]})
    result, transport = await run(
        "https://a.example/", resolver, redirects({"a.example": "http://169.254.169.254/"})
    )
    assert isinstance(result, FetchError) and result.reason == "url_not_public"
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "location", ["ftp://b.example/", "http://b.example:8080/", "https://u:p@b.example/"]
)
async def test_redirect_rechecks_scheme_port_userinfo(location: str) -> None:
    resolver = Resolver({"a.example": [PUBLIC], "b.example": [PUBLIC_2]})
    result, transport = await run(
        "https://a.example/", resolver, redirects({"a.example": location})
    )
    assert isinstance(result, FetchError) and result.reason == "url_not_public"
    assert len(transport.requests) == 1


async def test_relative_redirect_resolved_against_host_url() -> None:
    resolver = Resolver({"a.example": [PUBLIC]})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/dir/start":
            return httpx.Response(301, headers={"location": "../next/doc?x=1"})
        return html(HTML, **{"content-type": "text/html"})

    got, transport = await run("https://a.example/dir/start", resolver, handler)
    assert got.final_url == "https://a.example/next/doc?x=1"
    assert [r.headers["host"] for r in transport.requests] == ["a.example", "a.example"]
    assert str(transport.requests[1].url) == f"https://{PUBLIC}/next/doc?x=1"
    assert resolver.calls == ["a.example", "a.example"]  # once per hop


async def test_three_redirects_followed_fourth_refused() -> None:
    hosts = {f"h{i}.example": [PUBLIC] for i in range(5)}
    chain3 = {f"h{i}.example": f"https://h{i + 1}.example/" for i in range(3)}
    got, transport = await run("https://h0.example/", Resolver(dict(hosts)), redirects(chain3))
    assert got.final_url == "https://h3.example/" and len(transport.requests) == 4

    chain4 = {f"h{i}.example": f"https://h{i + 1}.example/" for i in range(4)}
    result, transport = await run("https://h0.example/", Resolver(dict(hosts)), redirects(chain4))
    assert isinstance(result, FetchError) and result.reason == "fetch_failed"
    assert len(transport.requests) == 4


async def test_redirect_loop_refused() -> None:
    resolver = Resolver({"a.example": [PUBLIC]})
    result, _ = await run("https://a.example/", resolver, redirects({"a.example": "/"}))
    assert isinstance(result, FetchError) and result.reason == "fetch_failed"


# --- DNS rebinding, proxies -------------------------------------------------------------


async def test_dns_rebinding_connects_to_first_checked_ip() -> None:
    # First lookup public, any later one private: only one lookup per hop is made, and the
    # connection goes to the checked IP, never re-resolved by the HTTP client.
    resolver = Resolver({"rebind.example": [[PUBLIC], ["127.0.0.1"]]})
    got, transport = await run("https://rebind.example/doc", resolver)
    assert got.kind == "html"
    assert resolver.calls == ["rebind.example"]
    (req,) = transport.requests
    assert req.url.host == PUBLIC and req.headers["host"] == "rebind.example"


async def test_dns_rebinding_across_redirect_hop_rechecked() -> None:
    resolver = Resolver({"rebind.example": [[PUBLIC], ["127.0.0.1"]]})
    result, transport = await run(
        "https://rebind.example/a", resolver, redirects({"rebind.example": "/b"})
    )
    assert isinstance(result, FetchError) and result.reason == "url_not_public"
    assert resolver.calls == ["rebind.example", "rebind.example"]
    assert len(transport.requests) == 1


async def test_proxy_environment_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # The default path: the fetcher builds its own transport (patched here to record, with
    # no network) and the client must not mount an env proxy nor read .netrc.
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    monkeypatch.setenv("NETRC", "/nonexistent")
    transport_kwargs: list[dict[str, Any]] = []
    clients: list[httpx.AsyncClient] = []
    recorder = Recorder(ok())
    real_client = httpx.AsyncClient

    def make_transport(**kw: Any) -> Recorder:
        transport_kwargs.append(kw)
        return recorder

    def make_client(**kw: Any) -> httpx.AsyncClient:
        client = real_client(**kw)
        clients.append(client)
        return client

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", make_transport)
    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    got = await fetch(
        "https://example.org/", settings=settings(), resolver=Resolver({"example.org": [PUBLIC]})
    )
    assert got.kind == "html"
    assert transport_kwargs == [{"trust_env": False, "retries": 0}]
    (client,) = clients
    assert client.trust_env is False and client.follow_redirects is False
    assert client.timeout.connect == 10.0
    assert not client._mounts  # no proxy transport mounted from the environment
    (req,) = recorder.requests
    assert req.url.host == PUBLIC and "proxy-authorization" not in req.headers
    assert "authorization" not in req.headers
    recorder.assert_all_public()


# --- Size, time, type -------------------------------------------------------------------


async def test_gzip_bomb_cut_at_20mb_decoded() -> None:
    bomb = gzip.compress(b"\0" * (MAX_BYTES + 5 * 1024 * 1024))
    assert len(bomb) < 100_000
    result, _ = await run(
        "https://example.org/",
        Resolver({"example.org": [PUBLIC]}),
        ok(bomb, "text/html", **{"content-encoding": "gzip"}),
    )
    assert isinstance(result, FetchError) and result.reason == "too_large"


def test_decoder_output_bounded_per_chunk() -> None:
    # Without zlib's max_length a 64 KiB chunk of a bomb inflates to ~64 MB in one call.
    bomb = gzip.compress(b"\0" * (MAX_BYTES + 5 * 1024 * 1024))
    out = _Decoder("gzip").feed(bomb[:_CHUNK], 10)
    assert len(out) <= 10 + 2


@pytest.mark.parametrize(
    ("encoding", "compressed"),
    [("gzip", gzip.compress(HTML)), ("deflate", zlib.compress(HTML))],
)
async def test_truncated_stream_fetch_failed(encoding: str, compressed: bytes) -> None:
    result, _ = await run(
        "https://example.org/",
        Resolver({"example.org": [PUBLIC]}),
        ok(compressed[:-6], "text/html", **{"content-encoding": encoding}),
    )
    assert isinstance(result, FetchError) and result.reason == "fetch_failed"


async def test_gzip_under_cap_is_decoded() -> None:
    got, _ = await run(
        "https://example.org/",
        Resolver({"example.org": [PUBLIC]}),
        ok(gzip.compress(HTML), "text/html", **{"content-encoding": "gzip"}),
    )
    assert got.body == HTML


async def test_plain_body_over_cap_refused() -> None:
    result, _ = await run(
        "https://example.org/", Resolver({"example.org": [PUBLIC]}), ok(b"a" * (MAX_BYTES + 1))
    )
    assert isinstance(result, FetchError) and result.reason == "too_large"


async def test_body_exactly_at_cap_accepted() -> None:
    got, _ = await run(
        "https://example.org/",
        Resolver({"example.org": [PUBLIC]}),
        ok(PDF + b"a" * (MAX_BYTES - len(PDF))),
    )
    assert got.kind == "pdf" and len(got.body) == MAX_BYTES


class Drip(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"<html>"
        while True:
            await asyncio.sleep(0.02)
            yield b"."


async def test_slow_drip_hits_whole_fetch_timeout() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=Drip())

    loop = asyncio.get_running_loop()
    start = loop.time()
    # The outer wait_for only stops a broken fetcher from hanging the suite.
    result, _ = await asyncio.wait_for(
        run(
            "https://example.org/",
            Resolver({"example.org": [PUBLIC]}),
            handler,
            fetch_timeout_s=0.3,
        ),
        5,
    )
    assert isinstance(result, FetchError) and result.reason == "fetch_failed"
    assert loop.time() - start < 2


def test_fetch_timeout_default_is_30s() -> None:
    assert settings().fetch_timeout_s == 30


async def test_pdf_served_as_text_html_is_pdf() -> None:
    got, _ = await run(
        "https://example.org/p", Resolver({"example.org": [PUBLIC]}), ok(PDF, "text/html")
    )
    assert got.kind == "pdf"


async def test_xhtml_is_html() -> None:
    got, _ = await run(
        "https://example.org/",
        Resolver({"example.org": [PUBLIC]}),
        ok(HTML, "application/xhtml+xml"),
    )
    assert got.kind == "html"


@pytest.mark.parametrize(
    ("body", "ctype"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"\0" * 20, "image/png"),
        (HTML, "application/octet-stream"),
        (HTML, "text/plain"),
        (HTML, ""),
        (b"\xff\xfe\xfa\x00binary", "text/html"),  # declared HTML, does not decode as text
        (b"<html>\x00\x00</html>", "text/html"),
    ],
)
async def test_wrong_type_unsupported(body: bytes, ctype: str) -> None:
    result, _ = await run(
        "https://example.org/", Resolver({"example.org": [PUBLIC]}), ok(body, ctype)
    )
    assert isinstance(result, FetchError) and result.reason == "unsupported_type"


@pytest.mark.parametrize("status", [404, 500, 204, 304])
async def test_non_200_is_fetch_failed(status: int) -> None:
    result, _ = await run(
        "https://example.org/",
        Resolver({"example.org": [PUBLIC]}),
        lambda _r: httpx.Response(status),
    )
    assert isinstance(result, FetchError) and result.reason == "fetch_failed"


async def test_transport_error_is_fetch_failed_without_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}", request=request)

    result, _ = await run(
        f"https://example.org/?t={SECRET}", Resolver({"example.org": [PUBLIC]}), handler
    )
    assert isinstance(result, FetchError) and result.reason == "fetch_failed"
    assert str(result) == "fetch_failed" and SECRET not in repr(result)
    assert result.__cause__ is None and result.__suppress_context__


# --- arXiv ------------------------------------------------------------------------------


async def test_arxiv_abs_rewritten_to_pdf() -> None:
    got, transport = await run(
        "https://arxiv.org/abs/2401.01234v2",
        Resolver({"arxiv.org": [PUBLIC]}),
        ok(PDF, "application/pdf"),
    )
    assert got.kind == "pdf" and got.final_url == "https://arxiv.org/pdf/2401.01234v2"
    assert transport.requests[0].url.path == "/pdf/2401.01234v2"


async def test_other_arxiv_paths_untouched() -> None:
    _, transport = await run(
        "https://arxiv.org/list/cs.AI/recent", Resolver({"arxiv.org": [PUBLIC]})
    )
    assert transport.requests[0].url.path == "/list/cs.AI/recent"


# --- The URL never leaks ----------------------------------------------------------------


async def test_url_absent_from_logs_and_errors(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    resolver = Resolver({"example.org": [PUBLIC], "internal.example": ["10.0.0.1"]})
    url = f"https://example.org/private/path?token={SECRET}"
    messages: list[str] = []

    got, _ = await run(url, resolver)  # success
    assert got.kind == "html"
    for handler in (
        redirects({"example.org": f"http://internal.example/x?token={SECRET}"}),
        lambda _r: httpx.Response(500),
        ok(b"\x89PNG", "image/png"),
        ok(b"a" * (MAX_BYTES + 1)),
    ):
        result, _ = await run(url, resolver, handler)
        assert isinstance(result, FetchError)
        messages += [str(result), repr(result), str(result.args)]

    for bad in (f"ftp://example.org/?token={SECRET}", f"https://u:{SECRET}@example.org/"):
        result, _ = await run(bad, resolver)
        assert isinstance(result, FetchError)
        messages.append(str(result))

    text = caplog.text + "\n".join(r.getMessage() for r in caplog.records) + "\n".join(messages)
    assert caplog.records, "the fetcher logs kind and host"
    assert SECRET not in text and "/private/path" not in text and "internal.example/x" not in text
    assert any("host=example.org" in r.getMessage() for r in caplog.records)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


# --- Mock path --------------------------------------------------------------------------


async def test_mock_fetcher_serves_fixture_in_test() -> None:
    fetcher = make_fetcher(settings(), mock=True)
    assert isinstance(fetcher, MockFetcher)
    got = await fetcher("https://arxiv.org/abs/1234.5678")
    assert got.kind == "html" and got.final_url == "https://arxiv.org/pdf/1234.5678"
    assert b"fixture document" in got.body


@pytest.mark.parametrize(
    "url", ["ftp://example.org/", f"http://exa mple.org:99999999/?t={SECRET}", "http://[::1/"]
)
async def test_mock_fetcher_still_refuses_bad_urls(url: str) -> None:
    with pytest.raises(FetchError) as info:
        await MockFetcher(settings())(url)
    assert info.value.reason == "url_not_public"
    # No httpx exception (whose text may hold the URL) is chained to what callers see.
    assert info.value.__context__ is None and info.value.__cause__ is None


def test_mock_fetcher_refused_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    prod = Settings(_env_file=None, ahoy_env="prod", app_origin="https://ahoy.example")
    with pytest.raises(RuntimeError):
        make_fetcher(prod, mock=True)
    monkeypatch.setenv("AHOY_ENV", "prod")
    with pytest.raises(RuntimeError):
        MockFetcher(settings())


def test_make_fetcher_real() -> None:
    assert isinstance(make_fetcher(settings(), mock=False), RealFetcher)
