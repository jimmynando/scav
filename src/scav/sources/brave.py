"""Brave Search image search: images from across the web.

Needs an API key (SCAV_BRAVE_API_KEY) and a plan that includes image search. Results come with no license
or author, so they're labelled license "unknown": most web images are copyrighted.
"""

from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx

from .base import ImageResult, SourceError
from .http import Throttle, fetch, json_body

API = "https://api.search.brave.com/res/v1/images/search"
WEB_API = "https://api.search.brave.com/res/v1/web/search"
EXTENSION_TO_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                     ".gif": "image/gif", ".svg": "image/svg+xml", ".webp": "image/webp"}


class BraveSource:
    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str | None,
        *,
        name: str = "web",
        default: bool = False,
        description: str = "",
        throttle: Throttle | None = None,  # share one with other Brave sources: the limit is per key
        timeout: float = 10.0,
    ):
        self.name = name
        self.client = client
        self.api_key = api_key
        self.default = default
        self.description = description
        self.timeout = timeout
        self.throttle = throttle or Throttle(1.0)  # the free plan allows 1 request per second

    async def search(self, query: str, limit: int) -> list[ImageResult]:
        if not self.api_key:
            raise SourceError("not configured: set SCAV_BRAVE_API_KEY")
        response = await fetch(
            self.client, "GET", API,
            params={"q": query, "count": limit, "safesearch": "strict"},
            headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
            throttle=self.throttle, timeout=self.timeout,
        )
        data = _check(response)
        return [r for r in (self._to_result(item) for item in data.get("results", [])) if r]

    def _to_result(self, item: dict) -> ImageResult | None:
        properties = item.get("properties") or {}
        url = properties.get("url")
        if not url:
            return None
        suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
        return ImageResult(
            url=url,
            thumb_url=(item.get("thumbnail") or {}).get("src"),
            width=int(properties.get("width") or 0),
            height=int(properties.get("height") or 0),
            title=item.get("title") or "",
            page_url=item.get("url"),
            source=self.name,
            license="unknown",
            author=None,
            mime=EXTENSION_TO_MIME.get(suffix),
        )


async def web_search(
    client: httpx.AsyncClient, api_key: str, query: str, count: int, *, throttle: Throttle, timeout: float
) -> list[str]:
    """URLs of the top web pages for a query (Brave web search)."""
    response = await fetch(
        client, "GET", WEB_API,
        params={"q": query, "count": count, "safesearch": "strict"},
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        throttle=throttle, timeout=timeout,
    )
    data = _check(response)
    return [r["url"] for r in (data.get("web") or {}).get("results", []) if r.get("url")]


def _check(response: httpx.Response) -> dict:
    data = json_body(response)
    if response.status_code != 200:
        error = data.get("error") or {}
        detail = error.get("code") or error.get("detail") or "error"
        raise SourceError(f"HTTP {response.status_code}: {detail}")
    return data
