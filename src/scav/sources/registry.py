"""The configured sources. To add one: write an adapter in sources/ and add a line here."""

import os

import httpx

from ..scrape import PageScraper
from .base import Source
from .brave import BraveSource
from .http import Throttle
from .mediawiki import MediaWikiSource
from .openverse import OpenverseSource
from .scrape_web import WebScrapeSource

VERSION = "0.1"


def user_agent() -> str:
    """Wikimedia asks API clients to identify themselves with a contact."""
    contact = os.environ.get("SCAV_CONTACT", "").strip()
    return f"scav/{VERSION} (+{contact})" if contact else f"scav/{VERSION}"


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": user_agent()})


def build_sources(client: httpx.AsyncClient, scraper: PageScraper | None = None) -> dict[str, Source]:
    brave_key = os.environ.get("SCAV_BRAVE_API_KEY") or None
    brave_throttle = Throttle(1.0)  # Brave's rate limit is per key, shared by both Brave sources
    sources = [
        MediaWikiSource(
            "commons", "https://commons.wikimedia.org/w/api.php", "files", client,
            description="Wikimedia Commons: free-licensed files",
        ),
        MediaWikiSource(
            "wikipedia", "https://en.wikipedia.org/w/api.php", "pages", client,
            description="English Wikipedia: lead image of matching articles (free images only)",
        ),
        MediaWikiSource(
            "memory-alpha", "https://memory-alpha.fandom.com/api.php", "files", client,
            default=False,
            description="Memory Alpha (Star Trek wiki): mostly copyrighted screencaps, opt-in",
            license_override="unknown/fair use",
        ),
        OpenverseSource(
            client,
            client_id=os.environ.get("SCAV_OPENVERSE_CLIENT_ID") or None,
            client_secret=os.environ.get("SCAV_OPENVERSE_CLIENT_SECRET") or None,
            description="Openverse: openly licensed images from Flickr, museums and more (some non-commercial)",
        ),
        BraveSource(
            client, brave_key, throttle=brave_throttle,
            description="Brave Search: images from across the web, license unknown; opt-in, needs SCAV_BRAVE_API_KEY",
        ),
        WebScrapeSource(
            client, brave_key, scraper or PageScraper(client), throttle=brave_throttle,
            description="Finds web pages about the term (Brave) and scrapes every image on them, license unknown; "
                        "opt-in, needs SCAV_BRAVE_API_KEY",
        ),
    ]
    return {s.name: s for s in sources}
