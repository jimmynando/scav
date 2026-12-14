"""HTTP helpers shared by the source adapters: request spacing and one retry when busy."""

import asyncio
import time

import httpx

from .base import SourceError


class Throttle:
    """Spaces requests to one source at least `min_interval` seconds apart."""

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> None:
        async with self._lock:
            delay = self._last + self.min_interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._last = time.monotonic()


async def fetch(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    throttle: Throttle,
    timeout: float,
    **kwargs,
) -> httpx.Response:
    """Send a request; retry once on 429 or 5xx. Network failures become SourceError."""
    for attempt in range(2):
        await throttle.wait()
        try:
            response = await client.request(method, url, timeout=timeout, **kwargs)
        except httpx.TimeoutException as exc:
            raise SourceError("timeout") from exc
        except httpx.HTTPError as exc:
            raise SourceError(f"request failed: {exc.__class__.__name__}") from exc
        if attempt == 0 and (response.status_code == 429 or response.status_code >= 500):
            await asyncio.sleep(retry_delay(response))
            continue
        return response
    return response


def retry_delay(response: httpx.Response) -> float:
    try:
        return min(float(response.headers.get("Retry-After", 1)), 5.0)
    except ValueError:
        return 1.0


def json_body(response: httpx.Response) -> dict:
    try:
        return response.json()
    except ValueError as exc:
        raise SourceError("response was not JSON") from exc
