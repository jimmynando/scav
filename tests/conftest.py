import json
from pathlib import Path

import httpx
import pytest

FIXTURES = Path(__file__).parent / "fixtures"

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
MEMORY_ALPHA_API = "https://memory-alpha.fandom.com/api.php"
OPENVERSE_API = "https://api.openverse.org/v1/images/"
OPENVERSE_TOKEN = "https://api.openverse.org/v1/auth_tokens/token/"
BRAVE_API = "https://api.search.brave.com/res/v1/images/search"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def wikipedia_responder(request: httpx.Request) -> httpx.Response:
    """Wikipedia gets two calls: the article search, then the image details."""
    if "generator" in request.url.params:
        return httpx.Response(200, json=load_fixture("wikipedia.json"))
    return httpx.Response(200, json=load_fixture("wikipedia_imageinfo.json"))


async def public_resolver(host: str) -> list[str]:
    """Fake DNS: every host name is a public address, so tests never do real lookups."""
    return ["93.184.216.34"]


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c
