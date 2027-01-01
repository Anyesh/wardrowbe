"""Fetch a web address that a user, or a page someone else wrote, gave to the server.

Such an address must not reach the server's own network. Only https is allowed, every address the
name resolves to has to be public, and the connection goes to the address that was checked, so a
name that resolves differently a moment later cannot slip past. Redirects are followed by hand and
checked in the same way. The size and the time of the whole exchange are limited.
"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass

import httpx

from app.utils.errors import Coded

MAX_REDIRECTS = 4
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# is_global is true for these, yet a gateway turns them into an IPv4 address that may be private.
_IPV6_WITH_IPV4_INSIDE = tuple(
    ipaddress.ip_network(network) for network in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")
)


class FetchError(Coded, Exception):
    """The address could not be fetched. The message never repeats the address."""

    code = "FETCH_FAILED"


class FetchRefusedError(FetchError):
    code = "FETCH_REFUSED"


class FetchTooLargeError(FetchError):
    code = "FETCH_TOO_LARGE"


@dataclass(frozen=True)
class Fetched:
    url: str
    content: bytes
    content_type: str
    encoding: str | None


def is_public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.partition("%")[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        elif address.teredo or any(address in network for network in _IPV6_WITH_IPV4_INSIDE):
            return False
    return address.is_global and not address.is_multicast


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def _public_address_of(url: httpx.URL) -> str:
    if url.scheme != "https" or not url.host or url.userinfo:
        raise FetchRefusedError("Only https addresses can be fetched")
    try:
        addresses = await _resolve(url.host, url.port or 443)
    except (OSError, UnicodeError):
        raise FetchError("The address could not be found") from None
    # One private address is enough to refuse: a name that has both is not a public site.
    if not addresses or not all(is_public_address(address) for address in addresses):
        raise FetchRefusedError("The address is not on the public internet")
    return addresses[0]


async def safe_fetch(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Fetched:
    """Get `url`, or raise FetchError. `transport` is for tests."""
    try:
        async with asyncio.timeout(timeout):
            return await _fetch(url, max_bytes, timeout, headers or {}, transport)
    except TimeoutError:
        raise FetchError("The address took too long to answer") from None
    except httpx.InvalidURL:
        raise FetchRefusedError("The address is not valid") from None
    except httpx.HTTPError:
        # The text of these errors can hold the address, which may be a secret.
        raise FetchError("The address could not be reached") from None


async def _fetch(
    url: str,
    max_bytes: int,
    timeout: float,
    headers: dict[str, str],
    transport: httpx.AsyncBaseTransport | None,
) -> Fetched:
    current = httpx.URL(url)
    # trust_env is off because a proxy would look the name up again and connect where it likes.
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            address = await _public_address_of(current)
            request = client.build_request(
                "GET",
                current.copy_with(host=address),
                headers={**headers, "Host": current.netloc.decode("ascii")},
                # The certificate is still checked against the name, not the address.
                extensions={"sni_hostname": current.raw_host.decode("ascii")},
            )
            response = await client.send(request, stream=True)
            try:
                if response.status_code in _REDIRECT_STATUSES and "location" in response.headers:
                    current = current.join(response.headers["location"])
                    continue
                if not response.is_success:
                    raise FetchError(f"The address answered with status {response.status_code}")
                return Fetched(
                    url=str(current),
                    content=await _read_within(response, max_bytes),
                    content_type=response.headers.get("content-type", "")
                    .partition(";")[0]
                    .strip()
                    .lower(),
                    encoding=response.charset_encoding,
                )
            finally:
                await response.aclose()
    raise FetchError("The address redirected too many times")


async def _read_within(response: httpx.Response, max_bytes: int) -> bytes:
    content = bytearray()
    # Counted after decompression, so a small compressed body cannot grow without limit.
    async for chunk in response.aiter_bytes(64 * 1024):
        content += chunk
        if len(content) > max_bytes:
            raise FetchTooLargeError("The answer is too large")
    return bytes(content)
