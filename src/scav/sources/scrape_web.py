"""Search the web for pages about a term, then scrape those pages for images.

Finding the pages uses Brave web search (needs SCAV_BRAVE_API_KEY); scraping uses PageScraper.
"""

import asyncio

import httpx

from ..scrape import PageScraper
from .base import ImageResult, SourceError
from .brave import web_search
from .http import Throttle

DEFAULT_PAGES = 5


class WebScrapeSource:
    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str | None,
        scraper: PageScraper,
        *,
        name: str = "scrape",
        default: bool = False,
        description: str = "",
        pages: int = DEFAULT_PAGES,
        throttle: Throttle | None = None,
        timeout: float = 10.0,
    ):
        self.name = name
        self.client = client
        self.api_key = api_key
        self.scraper = scraper
        self.default = default
        self.description = description
        self.pages = pages
        self.throttle = throttle or Throttle(1.0)
        self.timeout = timeout

    async def search(self, query: str, limit: int) -> list[ImageResult]:
        if not self.api_key:
            raise SourceError("not configured: set SCAV_BRAVE_API_KEY")
        urls = await web_search(
            self.client, self.api_key, query, self.pages, throttle=self.throttle, timeout=self.timeout
        )
        if not urls:
            return []

        outcomes = await asyncio.gather(*(self.scraper.scrape(u) for u in urls), return_exceptions=True)
        per_page = [o for o in outcomes if isinstance(o, list)]
        if not per_page:
            raise SourceError(f"all {len(urls)} pages failed; first: {outcomes[0]}")
        return _interleave(per_page, limit)


def _interleave(per_page: list[list[ImageResult]], limit: int) -> list[ImageResult]:
    """Take images round-robin from the pages (best page first), so results come from several pages."""
    results, seen = [], set()
    for round_ in range(max(len(p) for p in per_page)):
        for page in per_page:
            if round_ < len(page) and page[round_].url not in seen:
                seen.add(page[round_].url)
                results.append(page[round_])
                if len(results) == limit:
                    return results
    return results
