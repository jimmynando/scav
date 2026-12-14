import httpx
import pytest
import respx

from scav.search import search
from scav.sources.base import ImageResult, SourceError
from scav.sources.brave import BraveSource
from scav.sources.http import Throttle
from scav.sources.openverse import OpenverseSource, format_license

from conftest import BRAVE_API, OPENVERSE_API, OPENVERSE_TOKEN, load_fixture

# Openverse (fixture recorded from the live API)


@respx.mock
async def test_openverse_results_are_parsed(client):
    route = respx.get(OPENVERSE_API).respond(json=load_fixture("openverse.json"))

    results = await OpenverseSource(client, min_interval=0).search("USS Enterprise", 3)

    assert len(results) == 3
    first = results[0]
    assert first.title == "USS Enterprise-A On The Star Trek Christmas Tree 2012"
    assert first.url == "https://live.staticflickr.com/8083/8395113234_389f53ec4d_b.jpg"
    assert first.thumb_url == "https://api.openverse.org/v1/images/9a5e9125-4c24-4211-87ce-9b3ce5bfa4bc/thumb/"
    assert first.page_url == "https://www.flickr.com/photos/83346641@N00/8395113234"
    assert (first.width, first.height) == (1024, 681)
    assert first.license == "CC BY 2.0"
    assert first.author == "JD Hancock"
    assert first.source == "openverse"
    assert first.mime is None  # Openverse doesn't always know the file type

    params = route.calls[0].request.url.params
    assert params["q"] == "USS Enterprise"
    assert params["page_size"] == "3"
    assert "authorization" not in route.calls[0].request.headers


@respx.mock
async def test_openverse_anonymous_page_size_is_capped_at_20(client):
    route = respx.get(OPENVERSE_API).respond(json=load_fixture("openverse.json"))

    await OpenverseSource(client, min_interval=0).search("x", 50)

    assert route.calls[0].request.url.params["page_size"] == "20"


@respx.mock
async def test_openverse_with_credentials_uses_a_token_and_reuses_it(client):
    token = respx.post(OPENVERSE_TOKEN).respond(json={"access_token": "tok123", "expires_in": 43200})
    search_route = respx.get(OPENVERSE_API).respond(json=load_fixture("openverse.json"))
    source = OpenverseSource(client, client_id="id", client_secret="secret", min_interval=0)

    await source.search("x", 50)
    await source.search("y", 50)

    assert token.call_count == 1
    assert b"grant_type=client_credentials" in token.calls[0].request.content
    request = search_route.calls[1].request
    assert request.headers["authorization"] == "Bearer tok123"
    assert request.url.params["page_size"] == "50"  # no anonymous cap


@respx.mock
async def test_openverse_error_detail_is_reported(client):
    respx.get(OPENVERSE_API).respond(401, json={"detail": "page_size may not exceed 20 for anonymous requests"})

    with pytest.raises(SourceError, match="HTTP 401: page_size may not exceed 20"):
        await OpenverseSource(client, min_interval=0).search("x", 3)


@pytest.mark.parametrize("code, version, expected", [
    ("by", "2.0", "CC BY 2.0"),
    ("by-nc-sa", "4.0", "CC BY-NC-SA 4.0"),
    ("cc0", "1.0", "CC0 1.0"),
    ("pdm", None, "Public Domain Mark 1.0"),
    ("sampling+", "1.0", "SAMPLING+"),
    (None, None, None),
])
def test_format_license(code, version, expected):
    assert format_license(code, version) == expected


# Brave (fixture written from the documented response format: no API key to record a real one)


@respx.mock
async def test_brave_results_are_parsed(client):
    route = respx.get(BRAVE_API).respond(json=load_fixture("brave_from_docs.json"))

    results = await BraveSource(client, "key123", throttle=Throttle(0)).search("USS Enterprise NCC-1701", 10)

    assert len(results) == 2  # the result without properties.url is skipped
    first, second = results
    assert first.url == "https://images.example-fan-wiki.org/enterprise-1701.jpg"
    assert first.page_url == "https://example-fan-wiki.org/wiki/USS_Enterprise_(NCC-1701)"
    assert first.thumb_url.startswith("https://imgs.search.brave.com/")
    assert (first.width, first.height) == (1920, 1080)
    assert first.license == "unknown"
    assert first.author is None
    assert first.source == "web"
    assert first.mime == "image/jpeg"
    assert (second.width, second.height) == (0, 0)  # size not given
    assert second.mime == "image/png"

    request = route.calls[0].request
    assert request.headers["x-subscription-token"] == "key123"
    assert request.url.params["q"] == "USS Enterprise NCC-1701"
    assert request.url.params["count"] == "10"
    assert request.url.params["safesearch"] == "strict"


async def test_brave_without_key_reports_not_configured(client):
    with pytest.raises(SourceError, match="set SCAV_BRAVE_API_KEY"):
        await BraveSource(client, None).search("x", 3)


@respx.mock
async def test_brave_error_code_is_reported(client):
    respx.get(BRAVE_API).respond(422, json={
        "type": "ErrorResponse",
        "error": {"id": "1", "status": 422, "code": "SUBSCRIPTION_TOKEN_INVALID", "detail": "Invalid token"},
    })

    with pytest.raises(SourceError, match="HTTP 422: SUBSCRIPTION_TOKEN_INVALID"):
        await BraveSource(client, "bad", throttle=Throttle(0)).search("x", 3)


@respx.mock
async def test_brave_retries_once_when_rate_limited(client):
    route = respx.get(BRAVE_API).mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "0"}, json={"error": {"code": "RATE_LIMITED"}}),
        httpx.Response(200, json=load_fixture("brave_from_docs.json")),
    ])

    results = await BraveSource(client, "key", throttle=Throttle(0)).search("x", 3)

    assert len(results) == 2
    assert route.call_count == 2


# Ranking across the new sources


class Fixed:
    def __init__(self, name, results):
        self.name, self.results, self.default, self.description = name, results, True, ""

    async def search(self, query, limit):
        return self.results


def image(title, source, license, width):
    return ImageResult(url=f"https://h/{source}/{title}", thumb_url=None, width=width, height=width,
                       title=title, page_url=None, source=source, license=license, author=None, mime=None)


async def test_best_prefers_licensed_openverse_over_bigger_unlicensed_web_image():
    web = Fixed("web", [image("Picard", "web", "unknown", 4000)])
    openverse = Fixed("openverse", [image("Picard", "openverse", "CC BY 2.0", 500)])

    results, _ = await search("Picard", [web, openverse], best=True)

    assert [r.source for r in results] == ["openverse"]


async def test_unknown_file_type_is_kept():
    # Openverse/Flickr URLs often have no MIME type; the download checks the real type later
    source = Fixed("openverse", [image("no-extension", "openverse", "CC BY 2.0", 800)])

    results, _ = await search("q", [source])

    assert len(results) == 1
