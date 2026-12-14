"""One adapter for any MediaWiki API (Wikimedia Commons, Wikipedia, Fandom wikis).

Two modes:
- "files": search the File: namespace directly (Commons, Memory Alpha).
- "pages": search articles and return each article's lead image (Wikipedia),
  then make a second request for the images' license and author.
"""

import asyncio
import html
import re
import time
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from .base import ImageResult, SourceError

Mode = Literal["files", "pages"]

THUMB_WIDTH = 320
IMAGEINFO_PROPS = {
    "prop": "imageinfo",
    "iiprop": "url|size|mime|extmetadata",
    "iiurlwidth": THUMB_WIDTH,
    "iiextmetadatafilter": "LicenseShortName|Artist",
}
# API errors that mean "busy, try again", sent with HTTP 200 (like a 429 in disguise)
RETRYABLE_API_ERRORS = {"cirrussearch-too-busy-error", "maxlag", "ratelimited"}


class MediaWikiSource:
    def __init__(
        self,
        name: str,
        api_url: str,
        mode: Mode,
        client: httpx.AsyncClient,
        *,
        default: bool = True,
        description: str = "",
        license_override: str | None = None,
        min_interval: float = 0.2,  # ~5 requests per second
        timeout: float = 10.0,
    ):
        self.name = name
        self.api_url = api_url
        self.mode = mode
        self.client = client
        self.default = default
        self.description = description
        self.license_override = license_override
        self.min_interval = min_interval
        self.timeout = timeout
        self._lock = asyncio.Lock()
        self._last_request = 0.0

    async def search(self, query: str, limit: int) -> list[ImageResult]:
        if self.mode == "files":
            return await self._search_files(query, limit)
        return await self._search_pages(query, limit)

    async def _search_files(self, query: str, limit: int) -> list[ImageResult]:
        data = await self._get({
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": 6,
            "gsrlimit": limit,
            **IMAGEINFO_PROPS,
        })
        results = []
        for page in _pages_in_order(data):
            info = (page.get("imageinfo") or [None])[0]
            if not info:
                continue
            result = self._to_result(
                info,
                title=_strip_file_prefix(page["title"]),
                page_url=info.get("descriptionurl"),
            )
            if result:
                results.append(result)
        return results

    async def _search_pages(self, query: str, limit: int) -> list[ImageResult]:
        data = await self._get({
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": 0,
            "gsrlimit": limit,
            "prop": "pageimages|info",
            "piprop": "name",
            "inprop": "url",
        })
        articles = [p for p in _pages_in_order(data) if p.get("pageimage")]
        if not articles:
            return []

        file_titles = {_file_title(p["pageimage"]) for p in articles}
        info_data = await self._get({"titles": "|".join(sorted(file_titles)), **IMAGEINFO_PROPS})
        info_by_title = {
            p["title"]: p["imageinfo"][0]
            for p in info_data.get("query", {}).get("pages", [])
            if p.get("imageinfo")
        }

        results, seen_urls = [], set()
        for article in articles:
            info = info_by_title.get(_file_title(article["pageimage"]))
            if not info:
                continue
            result = self._to_result(info, title=article["title"], page_url=article.get("fullurl"))
            if result and result.url not in seen_urls:
                seen_urls.add(result.url)
                results.append(result)
        return results

    def _to_result(self, info: dict, *, title: str, page_url: str | None) -> ImageResult | None:
        mime = info.get("mime") or ""
        if not mime.startswith("image/") or not info.get("url"):
            return None  # Commons also hosts video, audio and PDFs
        meta = info.get("extmetadata") or {}
        return ImageResult(
            url=_clean_url(info["url"]),
            thumb_url=_clean_url(info["thumburl"]) if info.get("thumburl") else None,
            width=int(info.get("width") or 0),
            height=int(info.get("height") or 0),
            title=title,
            page_url=page_url,
            source=self.name,
            license=self.license_override or _meta_text(meta, "LicenseShortName"),
            author=_meta_text(meta, "Artist"),
            mime=mime,
        )

    async def _get(self, params: dict) -> dict:
        params = {"action": "query", "format": "json", "formatversion": 2, **params}
        for attempt in range(2):  # one retry on 429 / 5xx
            await self._wait_turn()
            try:
                response = await self.client.get(self.api_url, params=params, timeout=self.timeout)
            except httpx.TimeoutException as exc:
                raise SourceError("timeout") from exc
            except httpx.HTTPError as exc:
                raise SourceError(f"request failed: {exc.__class__.__name__}") from exc

            if response.status_code == 429 or response.status_code >= 500:
                if attempt == 0:
                    await asyncio.sleep(_retry_delay(response))
                    continue
            if response.status_code != 200:
                raise SourceError(f"HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise SourceError("response was not JSON") from exc
            if "error" in data:
                if attempt == 0 and data["error"].get("code") in RETRYABLE_API_ERRORS:
                    await asyncio.sleep(1.0)
                    continue
                raise SourceError(data["error"].get("info", "API error"))
            return data
        raise AssertionError("unreachable")

    async def _wait_turn(self) -> None:
        """Space requests to this source at least `min_interval` seconds apart."""
        async with self._lock:
            wait = self._last_request + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()


def _pages_in_order(data: dict) -> list[dict]:
    pages = data.get("query", {}).get("pages", [])
    return sorted(pages, key=lambda p: p.get("index", 0))  # "index" = search rank


def _file_title(name: str) -> str:
    return "File:" + name.replace("_", " ")


def _strip_file_prefix(title: str) -> str:
    return title.split(":", 1)[1] if title.startswith("File:") else title


def _clean_url(url: str) -> str:
    """Drop the utm_* tracking parameters Wikimedia adds to image URLs."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("utm_")]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _meta_text(meta: dict, key: str) -> str | None:
    """extmetadata values may contain HTML (links around author names): keep the text."""
    value = (meta.get(key) or {}).get("value")
    if not value:
        return None
    text = html.unescape(re.sub(r"<[^>]+>", "", str(value)))
    return " ".join(text.split()) or None


def _retry_delay(response: httpx.Response) -> float:
    try:
        return min(float(response.headers.get("Retry-After", 1)), 5.0)
    except ValueError:
        return 1.0
