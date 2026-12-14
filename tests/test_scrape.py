import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from scav.api import create_app
from scav.scrape import PageScraper, ScrapeError, extract_images
from scav.search import filter_results
from scav.sources.base import SourceError
from scav.sources.http import Throttle
from scav.sources.scrape_web import WebScrapeSource

from conftest import FIXTURES, public_resolver

PAGE_URL = "https://fans.example.org/wiki/Enterprise"
ROBOTS_URL = "https://fans.example.org/robots.txt"
BRAVE_WEB = "https://api.search.brave.com/res/v1/web/search"
PAGE = (FIXTURES / "page.html").read_text()
HTML = {"content-type": "text/html; charset=utf-8"}
JPEG = b"\xff\xd8\xff\xe0 fake jpeg bytes"


def scraper(client, **kwargs):
    return PageScraper(client, resolve=public_resolver, per_site_interval=0, **kwargs)


# Parsing


def test_extract_images_finds_every_kind_of_image():
    results = extract_images(PAGE, PAGE_URL)

    assert [(r.url, r.title) for r in results] == [
        ("https://cdn.example.org/og/enterprise.jpg", "USS Enterprise (NCC-1701) | Example Fan Site"),
        ("https://fans.example.org/wiki/images/bridge.png", "The bridge"),  # relative to <base href>
        ("https://fans.example.org/lazy/engineering.jpg", "Engineering"),  # lazy-loaded data-src
        ("https://cdn.example.org/large.jpg", "Saucer section"),  # largest in srcset
        ("https://fans.example.org/pics/nacelle@2x.webp", "USS Enterprise (NCC-1701) | Example Fan Site"),
        ("https://fans.example.org/pics/nacelle.jpg", "Nacelle"),
        ("https://fans.example.org/diagram.svg", "Deck plan"),
        ("https://fans.example.org/no-alt.jpg", "USS Enterprise (NCC-1701) | Example Fan Site"),
    ]
    # skipped: the twitter:image duplicate, the 1x1 tracking pixel, data: URIs, the repeated bridge.png

    og, bridge = results[0], results[1]
    assert (og.width, og.height) == (1200, 630)
    assert (bridge.width, bridge.height) == (800, 450)
    assert bridge.mime == "image/png"
    assert {r.source for r in results} == {"scrape"}
    assert {r.license for r in results} == {"unknown"}
    assert {r.page_url for r in results} == {PAGE_URL}


def test_default_type_filter_drops_svg_from_scraped_images():
    results = filter_results(extract_images(PAGE, PAGE_URL))
    assert "https://fans.example.org/diagram.svg" not in [r.url for r in results]
    assert len(results) == 7


def test_page_with_no_images():
    assert extract_images("<html><title>Empty</title><p>nothing</p></html>", PAGE_URL) == []


# Fetching, robots.txt and safety


@respx.mock
async def test_scrape_fetches_page_when_robots_allows(client):
    respx.get(ROBOTS_URL).respond(text="User-agent: *\nDisallow: /private/\n")
    respx.get(PAGE_URL).respond(text=PAGE, headers=HTML)

    results = await scraper(client).scrape(PAGE_URL)

    assert len(results) == 8


@respx.mock
async def test_scrape_respects_robots_disallow(client):
    respx.get(ROBOTS_URL).respond(text="User-agent: scav\nDisallow: /wiki/\n")
    page = respx.get(PAGE_URL).respond(text=PAGE, headers=HTML)

    with pytest.raises(ScrapeError, match="robots.txt") as caught:
        await scraper(client).scrape(PAGE_URL)
    assert caught.value.status == 403
    assert page.call_count == 0  # the page itself was never requested


@respx.mock
async def test_missing_robots_txt_allows_everything(client):
    respx.get(ROBOTS_URL).respond(404)
    respx.get(PAGE_URL).respond(text=PAGE, headers=HTML)

    assert len(await scraper(client).scrape(PAGE_URL)) == 8


@respx.mock
async def test_erroring_robots_txt_blocks(client):
    respx.get(ROBOTS_URL).respond(503, headers={"Retry-After": "0"})
    page = respx.get(PAGE_URL).respond(text=PAGE, headers=HTML)

    with pytest.raises(ScrapeError, match="robots.txt"):
        await scraper(client).scrape(PAGE_URL)
    assert page.call_count == 0


@respx.mock
async def test_robots_can_be_ignored_when_configured(client):
    robots = respx.get(ROBOTS_URL).respond(text="User-agent: *\nDisallow: /\n")
    respx.get(PAGE_URL).respond(text=PAGE, headers=HTML)

    assert len(await scraper(client, obey_robots=False).scrape(PAGE_URL)) == 8
    assert robots.call_count == 0


@respx.mock
async def test_robots_txt_is_fetched_once_per_site(client):
    robots = respx.get(ROBOTS_URL).respond(404)
    respx.get(url__startswith="https://fans.example.org/wiki/").respond(text=PAGE, headers=HTML)
    s = scraper(client)

    await s.scrape(PAGE_URL)
    await s.scrape("https://fans.example.org/wiki/Defiant")

    assert robots.call_count == 1


@respx.mock
async def test_non_html_response_is_an_error(client):
    respx.get(ROBOTS_URL).respond(404)
    respx.get(PAGE_URL).respond(json={"not": "html"})

    with pytest.raises(ScrapeError, match="not a web page: application/json") as caught:
        await scraper(client).scrape(PAGE_URL)
    assert caught.value.status == 502


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/docs", "http://192.168.0.1/", "file:///etc/passwd"])
async def test_private_or_non_web_urls_are_refused(client, url):
    with pytest.raises(ScrapeError) as caught:
        await scraper(client).scrape(url)
    assert caught.value.status == 422


# Search, then scrape


def brave_pages(*urls):
    return {"type": "search", "web": {"type": "search", "results": [{"title": u, "url": u} for u in urls]}}


def page_with(*images):
    return "<html><title>t</title>" + "".join(f'<img src="{i}">' for i in images) + "</html>"


def web_scraper(client, key="key"):
    return WebScrapeSource(client, key, scraper(client), throttle=Throttle(0))


@respx.mock
async def test_web_scrape_interleaves_images_from_the_top_pages(client):
    search = respx.get(BRAVE_WEB).respond(json=brave_pages("https://a.example/p", "https://b.example/p"))
    respx.get(url__regex=r"https://[ab]\.example/robots\.txt").respond(404)
    respx.get("https://a.example/p").respond(text=page_with("/1.jpg", "/2.jpg", "/3.jpg"), headers=HTML)
    respx.get("https://b.example/p").respond(text=page_with("/1.jpg"), headers=HTML)

    results = await web_scraper(client).search("Enterprise", 3)

    assert [r.url for r in results] == ["https://a.example/1.jpg", "https://b.example/1.jpg", "https://a.example/2.jpg"]
    assert search.calls[0].request.headers["x-subscription-token"] == "key"
    assert search.calls[0].request.url.params["q"] == "Enterprise"


@respx.mock
async def test_web_scrape_skips_failing_pages(client):
    respx.get(BRAVE_WEB).respond(json=brave_pages("https://a.example/p", "https://b.example/p"))
    respx.get(url__regex=r"https://[ab]\.example/robots\.txt").respond(404)
    respx.get("https://a.example/p").respond(403)
    respx.get("https://b.example/p").respond(text=page_with("/ok.jpg"), headers=HTML)

    results = await web_scraper(client).search("x", 10)

    assert [r.url for r in results] == ["https://b.example/ok.jpg"]


@respx.mock
async def test_web_scrape_reports_when_every_page_fails(client):
    respx.get(BRAVE_WEB).respond(json=brave_pages("https://a.example/p"))
    respx.get("https://a.example/robots.txt").respond(404)
    respx.get("https://a.example/p").respond(403)

    with pytest.raises(SourceError, match="all 1 pages failed; first: HTTP 403"):
        await web_scraper(client).search("x", 10)


async def test_web_scrape_without_key_reports_not_configured(client):
    with pytest.raises(SourceError, match="set SCAV_BRAVE_API_KEY"):
        await web_scraper(client, key=None).search("x", 10)


# The /scrape endpoint


@pytest.fixture
def api(tmp_path):
    with TestClient(create_app(storage_dir=tmp_path, resolve=public_resolver, scrape_interval=0)) as client:
        yield client


def test_scrape_endpoint_returns_images(api):
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).respond(404)
        router.get(PAGE_URL).respond(text=PAGE, headers=HTML)

        body = api.get("/scrape", params={"url": PAGE_URL}).json()

    assert body["url"] == PAGE_URL
    assert body["errors"] == {}
    assert len(body["results"]) == 7  # svg dropped by the default types
    assert body["results"][0]["url"] == "https://cdn.example.org/og/enterprise.jpg"
    assert "stored_url" not in body["results"][0]


def test_scrape_endpoint_downloads(api):
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).respond(404)
        router.get(PAGE_URL).respond(text=page_with("/a.jpg"), headers=HTML)
        router.get("https://fans.example.org/a.jpg").respond(content=JPEG, headers={"content-type": "image/jpeg"})

        body = api.get("/scrape", params={"url": PAGE_URL, "download": "true"}).json()

    stored_url = body["results"][0]["stored_url"]
    assert api.get(stored_url).content == JPEG


def test_scrape_endpoint_limit_and_min_width(api):
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).respond(404)
        router.get(PAGE_URL).respond(text=PAGE, headers=HTML)

        body = api.get("/scrape", params={"url": PAGE_URL, "min_width": 1000}).json()
        limited = api.get("/scrape", params={"url": PAGE_URL, "limit": 2}).json()

    assert [r["url"] for r in body["results"]] == ["https://cdn.example.org/og/enterprise.jpg"]
    assert len(limited["results"]) == 2


def test_scrape_endpoint_robots_block(api):
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).respond(text="User-agent: *\nDisallow: /\n")
        response = api.get("/scrape", params={"url": PAGE_URL})
    assert response.status_code == 403
    assert response.json()["detail"] == "blocked by the site's robots.txt"


def test_scrape_endpoint_refuses_local_urls(api):
    response = api.get("/scrape", params={"url": "http://127.0.0.1:8000/health"})
    assert response.status_code == 422
    assert "host not public" in response.json()["detail"]


def test_scrape_endpoint_requires_url(api):
    assert api.get("/scrape").status_code == 422


def test_scrape_endpoint_reports_upstream_failure(api):
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).respond(404)
        router.get(PAGE_URL).mock(side_effect=httpx.ConnectError("down"))
        response = api.get("/scrape", params={"url": PAGE_URL})
    assert response.status_code == 502
    assert response.json()["detail"] == "request failed: ConnectError"
