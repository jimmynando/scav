"""The configured sources. To add one: write an adapter in sources/ and add a line here."""

import os

import httpx

from .base import Source
from .mediawiki import MediaWikiSource

VERSION = "0.1"

# Hosts scav may download images from (see storage.py).
IMAGE_HOSTS = {"upload.wikimedia.org", "static.wikia.nocookie.net"}


def user_agent() -> str:
    """Wikimedia asks API clients to identify themselves with a contact."""
    contact = os.environ.get("SCAV_CONTACT", "").strip()
    return f"scav/{VERSION} (+{contact})" if contact else f"scav/{VERSION}"


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"User-Agent": user_agent()})


def build_sources(client: httpx.AsyncClient) -> dict[str, Source]:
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
    ]
    return {s.name: s for s in sources}
