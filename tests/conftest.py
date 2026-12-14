import json
from pathlib import Path

import httpx
import pytest

FIXTURES = Path(__file__).parent / "fixtures"

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
MEMORY_ALPHA_API = "https://memory-alpha.fandom.com/api.php"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def wikipedia_responder(request: httpx.Request) -> httpx.Response:
    """Wikipedia gets two calls: the article search, then the image details."""
    if "generator" in request.url.params:
        return httpx.Response(200, json=load_fixture("wikipedia.json"))
    return httpx.Response(200, json=load_fixture("wikipedia_imageinfo.json"))


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as c:
        yield c
