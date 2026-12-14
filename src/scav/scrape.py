"""Scrape web pages for images.

PageScraper fetches one page (respecting robots.txt and at most one request per second per site) and
pulls out every image: the page's preview image (og:image, twitter:image), <img> tags including lazy-loaded
ones, and the largest candidate of each srcset / <picture>. Scraped images carry no license info.
"""

import asyncio
import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .net import FetchError, Resolver, fetch_public, resolve_host
from .sources.base import ImageResult
from .sources.http import Throttle

ROBOTS_AGENT = "scav"  # the name robots.txt rules are matched against
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
HTML_TYPES = {"text/html", "application/xhtml+xml"}
EXTENSION_TO_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                     ".gif": "image/gif", ".svg": "image/svg+xml", ".webp": "image/webp"}
PREVIEW_META = {"og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"}
LAZY_SRC_ATTRS = ("src", "data-src", "data-lazy-src", "data-original", "data-url")
SRCSET_ATTRS = ("srcset", "data-srcset")


class ScrapeError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status  # HTTP status the API should answer with


class PageScraper:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        resolve: Resolver = resolve_host,
        obey_robots: bool = True,
        per_site_interval: float = 1.0,
        timeout: float = 15.0,
    ):
        self.client = client
        self.resolve = resolve
        self.obey_robots = obey_robots
        self.per_site_interval = per_site_interval
        self.timeout = timeout
        self._throttles: dict[str, Throttle] = {}
        self._robots: dict[str, RobotFileParser | None] = {}  # None = everything allowed
        self._robots_lock = asyncio.Lock()

    async def scrape(self, url: str) -> list[ImageResult]:
        if self.obey_robots and not await self._robots_allow(url):
            raise ScrapeError("blocked by the site's robots.txt", status=403)
        await self._throttle(url).wait()
        try:
            page = await fetch_public(
                self.client, url, resolve=self.resolve, accept=lambda mime: mime in HTML_TYPES,
                kind="a web page", max_bytes=MAX_PAGE_BYTES, timeout=self.timeout,
            )
        except FetchError as exc:
            raise ScrapeError(str(exc), status=422 if exc.unsafe else 502) from exc
        return extract_images(page.content.decode("utf-8", errors="replace"), page.url)

    def _throttle(self, url: str) -> Throttle:
        site = urlsplit(url).netloc.lower()
        if site not in self._throttles:
            self._throttles[site] = Throttle(self.per_site_interval)
        return self._throttles[site]

    async def _robots_allow(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        async with self._robots_lock:  # fetch each site's robots.txt once
            if origin not in self._robots:
                self._robots[origin] = await self._load_robots(origin)
        rules = self._robots[origin]
        return rules is None or rules.can_fetch(ROBOTS_AGENT, url)

    async def _load_robots(self, origin: str) -> RobotFileParser | None:
        await self._throttle(origin).wait()
        try:
            fetched = await fetch_public(
                self.client, f"{origin}/robots.txt", resolve=self.resolve, accept=lambda mime: True,
                kind="robots.txt", max_bytes=MAX_ROBOTS_BYTES, timeout=self.timeout,
            )
        except FetchError as exc:
            if exc.status is not None and 400 <= exc.status < 500:
                return None  # no robots.txt: everything is allowed
            if exc.unsafe:
                return None  # the page fetch will refuse the URL with a clearer error
            rules = RobotFileParser()
            rules.disallow_all = True  # site unreachable or erroring: don't assume permission
            return rules
        rules = RobotFileParser()
        rules.parse(fetched.content.decode("utf-8", errors="replace").splitlines())
        return rules


def extract_images(html: str, page_url: str) -> list[ImageResult]:
    """Every image a page shows or advertises, preview image first, without duplicates."""
    parser = _ImageParser()
    parser.feed(html)
    parser.close()
    base = urljoin(page_url, parser.base_href) if parser.base_href else page_url
    page_title = " ".join(parser.title.split())

    results, seen = [], set()
    for found in parser.preview + parser.images:
        url = urljoin(base, found["url"].strip())
        if urlsplit(url).scheme not in ("http", "https") or url in seen:
            continue  # data:, blob:, javascript: etc.
        width, height = _int(found.get("width")), _int(found.get("height"))
        if 0 < width <= 2 or 0 < height <= 2:
            continue  # tracking pixels
        seen.add(url)
        results.append(ImageResult(
            url=url,
            thumb_url=None,
            width=width,
            height=height,
            title=" ".join((found.get("alt") or page_title).split()),
            page_url=page_url,
            source="scrape",
            license="unknown",
            author=None,
            mime=EXTENSION_TO_MIME.get(PurePosixPath(urlsplit(url).path).suffix.lower()),
        ))
    return results


class _ImageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.preview: list[dict] = []
        self.images: list[dict] = []
        self.base_href: str | None = None
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): v or "" for k, v in attrs}
        if tag == "base" and a.get("href") and self.base_href is None:
            self.base_href = a["href"]
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in PREVIEW_META and a.get("content"):
                self.preview.append({"url": a["content"]})
            elif key in ("og:image:width", "og:image:height") and self.preview:
                # size tags follow the og:image they describe
                self.preview[-1][key.rsplit(":", 1)[1]] = a.get("content", "")
        elif tag == "link" and "image_src" in a.get("rel", "").lower().split() and a.get("href"):
            self.preview.append({"url": a["href"]})
        elif tag in ("img", "source"):
            src = _largest_in_srcset(next((a[k] for k in SRCSET_ATTRS if a.get(k)), ""))
            src = src or next((a[k] for k in LAZY_SRC_ATTRS if a.get(k) and not a[k].startswith("data:")), "")
            if src:
                self.images.append({"url": src, "alt": a.get("alt") or a.get("title"),
                                    "width": a.get("width"), "height": a.get("height")})

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _largest_in_srcset(srcset: str) -> str:
    """The URL with the biggest width ("800w") or density ("2x") in a srcset."""
    best_url, best_size = "", -1.0
    for candidate in re.split(r",\s+", srcset.strip()):
        parts = candidate.split()
        if not parts or parts[0].startswith("data:"):
            continue
        size = 1.0
        if len(parts) > 1:
            match = re.fullmatch(r"(\d+(?:\.\d+)?)[wx]", parts[1])
            size = float(match.group(1)) if match else 1.0
        if size > best_size:
            best_url, best_size = parts[0], size
    return best_url


def _int(value) -> int:
    try:
        return int(str(value).strip().removesuffix("px"))
    except (TypeError, ValueError):
        return 0
