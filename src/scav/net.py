"""Safe fetching of URLs that came from outside (search results, scraped pages, callers).

Every hop (including redirects) must point at a public internet address, so nothing can make scav fetch
from this machine or the local network, and responses are size-capped.
"""

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

MAX_REDIRECTS = 3

Resolver = Callable[[str], Awaitable[list[str]]]


class FetchError(Exception):
    def __init__(self, message: str, *, status: int | None = None, unsafe: bool = False):
        super().__init__(message)
        self.status = status  # the HTTP status, when the server answered with an error
        self.unsafe = unsafe  # the URL itself was refused (not http(s), or not a public host)


@dataclass
class Fetched:
    content: bytes
    mime: str
    url: str  # final URL, after redirects


async def resolve_host(host: str) -> list[str]:
    """All IP addresses a host name resolves to."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    return list({info[4][0] for info in infos})


async def check_public(url: str, resolve: Resolver) -> None:
    """Raise FetchError unless the URL is http(s) and its host has only public addresses."""
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        raise FetchError(f"not a web URL: {url[:80]}", unsafe=True)
    try:
        addresses = [host] if _is_ip(host) else await resolve(host)
    except OSError as exc:
        raise FetchError(f"cannot resolve host: {host}", unsafe=True) from exc
    # "%eth0" scope suffixes appear on link-local IPv6 addresses
    if not addresses or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        raise FetchError(f"host not public: {host}", unsafe=True)


async def fetch_public(
    client: httpx.AsyncClient,
    url: str,
    *,
    resolve: Resolver,
    accept: Callable[[str], bool],
    kind: str,
    max_bytes: int,
    timeout: float,
) -> Fetched:
    """GET a URL safely. `accept(mime)` decides if the content type is wanted; `kind` names it in errors."""
    try:
        # Redirects are followed by hand so every hop gets the public-host check
        for _ in range(MAX_REDIRECTS + 1):
            await check_public(url, resolve)
            async with client.stream("GET", url, follow_redirects=False, timeout=timeout) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    continue
                if response.status_code != 200:
                    raise FetchError(f"HTTP {response.status_code}", status=response.status_code)
                mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if not accept(mime):
                    raise FetchError(f"not {kind}: {mime or 'no content type'}")
                too_big = f"larger than {max_bytes // (1024 * 1024)} MB"
                if int(response.headers.get("content-length") or 0) > max_bytes:
                    raise FetchError(too_big)
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise FetchError(too_big)
                return Fetched(bytes(data), mime, str(response.url))
        raise FetchError("too many redirects")
    except httpx.TimeoutException as exc:
        raise FetchError("timeout") from exc
    except httpx.HTTPError as exc:
        raise FetchError(f"request failed: {exc.__class__.__name__}") from exc


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False
