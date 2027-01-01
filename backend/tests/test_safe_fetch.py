import socket

import httpx
import pytest

from app.utils import safe_fetch as module
from app.utils.safe_fetch import (
    FetchError,
    FetchRefusedError,
    FetchTooLargeError,
    is_public_address,
    safe_fetch,
)

PUBLIC = "93.184.216.34"


@pytest.fixture
def names(monkeypatch):
    """Which addresses each host name resolves to."""
    table = {"shop.example": [PUBLIC]}

    async def resolve(host, port):
        if host not in table:
            raise socket.gaierror("unknown")
        return table[host]

    monkeypatch.setattr(module, "_resolve", resolve)
    return table


def serve(handler):
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    return httpx.MockTransport(record), requests


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fe80::1%eth0",
        "fc00::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "64:ff9b::a00:1",
        "2002:a00:1::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "not an address",
    ],
)
def test_addresses_that_are_not_on_the_public_internet(address):
    assert not is_public_address(address)


@pytest.mark.parametrize("address", [PUBLIC, "2606:2800:220:1:248:1893:25c8:1946"])
def test_public_addresses(address):
    assert is_public_address(address)


async def test_it_connects_to_the_checked_address_but_asks_for_the_name(names):
    transport, requests = serve(
        lambda _: httpx.Response(200, content=b"hi", headers={"content-type": "Text/HTML; a=b"})
    )
    fetched = await safe_fetch("https://shop.example/a?b=c", max_bytes=10, transport=transport)

    assert (fetched.content, fetched.content_type) == (b"hi", "text/html")
    assert fetched.url == "https://shop.example/a?b=c"
    (request,) = requests
    assert request.url.host == PUBLIC
    assert request.headers["host"] == "shop.example"
    assert request.extensions["sni_hostname"] == "shop.example"


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example/",
        "ftp://shop.example/",
        "file:///etc/passwd",
        "https://user:secret@shop.example/",
        "https://private.example/",
        "https://mixed.example/",
        "https:///nothing",
        "//shop.example/",
    ],
)
async def test_unsafe_addresses_are_refused_before_a_connection(names, url):
    names["private.example"] = ["10.0.0.5"]
    names["mixed.example"] = [PUBLIC, "127.0.0.1"]
    transport, requests = serve(lambda _: httpx.Response(200))
    with pytest.raises(FetchRefusedError):
        await safe_fetch(url, max_bytes=10, transport=transport)
    assert requests == []


@pytest.mark.parametrize("url", ["https://127.0.0.1/", "https://[::1]/", "https://2130706433/"])
async def test_an_address_written_as_a_number_is_checked_too(url):
    transport, requests = serve(lambda _: httpx.Response(200))
    with pytest.raises(FetchError):
        await safe_fetch(url, max_bytes=10, transport=transport)
    assert requests == []


@pytest.mark.parametrize("target", ["https://private.example/", "http://shop.example/"])
async def test_a_redirect_is_checked_like_the_first_address(names, target):
    names["private.example"] = ["192.168.0.1"]
    transport, requests = serve(lambda _: httpx.Response(302, headers={"location": target}))
    with pytest.raises(FetchRefusedError):
        await safe_fetch("https://shop.example/", max_bytes=10, transport=transport)
    assert len(requests) == 1


async def test_a_relative_redirect_is_followed(names):
    transport, _ = serve(
        lambda request: (
            httpx.Response(200, content=b"ok")
            if request.url.path == "/b"
            else httpx.Response(301, headers={"location": "/b"})
        )
    )
    fetched = await safe_fetch("https://shop.example/a", max_bytes=10, transport=transport)
    assert fetched.url == "https://shop.example/b"


async def test_endless_redirects_stop(names):
    transport, requests = serve(lambda _: httpx.Response(302, headers={"location": "/"}))
    with pytest.raises(FetchError):
        await safe_fetch("https://shop.example/", max_bytes=10, transport=transport)
    assert len(requests) == module.MAX_REDIRECTS + 1


async def test_a_large_answer_is_cut_off(names):
    transport, _ = serve(lambda _: httpx.Response(200, content=b"x" * 11))
    with pytest.raises(FetchTooLargeError):
        await safe_fetch("https://shop.example/", max_bytes=10, transport=transport)


async def test_the_whole_exchange_has_a_time_limit(names, monkeypatch):
    async def never(host, port):
        await module.asyncio.sleep(60)

    monkeypatch.setattr(module, "_resolve", never)
    with pytest.raises(FetchError):
        await safe_fetch("https://shop.example/", max_bytes=10, timeout=0.05)


async def test_errors_do_not_repeat_the_address(names):
    def fail(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    transport, _ = serve(fail)
    for url in ("https://shop.example/token123", "https://unknown.example/token123"):
        with pytest.raises(FetchError) as caught:
            await safe_fetch(url, max_bytes=10, transport=transport)
        assert "example" not in str(caught.value) and "token123" not in str(caught.value)
        assert caught.value.__suppress_context__


async def test_an_error_status_is_an_error(names):
    transport, _ = serve(lambda _: httpx.Response(403))
    with pytest.raises(FetchError, match="403"):
        await safe_fetch("https://shop.example/", max_bytes=10, transport=transport)
