import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from scav.api import create_app
from scav.storage import Storage, StorageError

from conftest import (COMMONS_API, MEMORY_ALPHA_API, OPENVERSE_API, WIKIPEDIA_API, load_fixture,
                      public_resolver, wikipedia_responder)

JPEG = b"\xff\xd8\xff\xe0 fake jpeg bytes"


@pytest.fixture
def mocked():
    """Fake Commons, Wikipedia and the image host; nothing reaches the network."""
    with respx.mock(assert_all_called=False) as router:
        router.get(COMMONS_API).respond(json=load_fixture("commons.json"))
        router.get(WIKIPEDIA_API).mock(side_effect=wikipedia_responder)
        router.get(OPENVERSE_API).respond(json=load_fixture("openverse.json"))
        router.get(url__startswith="https://upload.wikimedia.org/").respond(
            content=JPEG, headers={"content-type": "image/jpeg"}
        )
        yield router


@pytest.fixture
def api(tmp_path):
    with TestClient(create_app(storage_dir=tmp_path, resolve=public_resolver, scrape_interval=0)) as client:
        yield client


def test_health(api):
    assert api.get("/health").json() == {"status": "ok"}


def test_sources_lists_opt_in_sources(api):
    sources = {s["name"]: s["default"] for s in api.get("/sources").json()}
    assert sources == {"commons": True, "wikipedia": True, "memory-alpha": False, "openverse": True, "web": False,
                       "scrape": False}


def test_search_requires_q(api):
    assert api.get("/search").status_code == 422


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 51}, {"min_width": -1}, {"sources": "nope"}])
def test_search_rejects_bad_params(api, params):
    assert api.get("/search", params={"q": "Picard", **params}).status_code == 422


def test_search_default_sources(api, mocked):
    body = api.get("/search", params={"q": "Shatner"}).json()

    assert body["query"] == "Shatner"
    assert body["errors"] == {}
    assert [r["source"] for r in body["results"]] == ["commons"] * 3 + ["wikipedia"] * 2 + ["openverse"] * 3
    first = body["results"][0]
    assert first["license"] == "CC BY-SA 4.0"
    assert first["author"] == "FlugKerl2"
    assert "id" not in first and "stored_url" not in first  # only with download=true
    assert "mime" not in first


def test_second_identical_search_makes_no_http_request(api, mocked):
    api.get("/search", params={"q": "Shatner"})
    calls = mocked.calls.call_count

    body = api.get("/search", params={"q": "Shatner"}).json()

    assert mocked.calls.call_count == calls
    assert len(body["results"]) == 8


def test_failing_source_does_not_fail_request(api, mocked):
    mocked.get(MEMORY_ALPHA_API).mock(side_effect=httpx.ConnectError("blocked"))

    response = api.get("/search", params={"q": "Picard", "sources": "commons,memory-alpha"})

    assert response.status_code == 200
    body = response.json()
    assert body["errors"] == {"memory-alpha": "request failed: ConnectError"}
    assert len(body["results"]) == 3


def test_best_returns_one(api, mocked):
    body = api.get("/search", params={"q": "USS Enterprise NCC-1701 Bridge Set", "best": "true"}).json()
    assert [r["title"] for r in body["results"]] == ["USS Enterprise NCC-1701 Bridge Set.jpg"]


def test_download_stores_and_serves_image(api, mocked):
    body = api.get("/search", params={"q": "x", "sources": "commons", "best": "true", "download": "true"}).json()

    result = body["results"][0]
    assert len(result["id"]) == 64
    assert result["stored_url"] == f"/images/{result['id']}.jpg"
    served = api.get(result["stored_url"])
    assert served.status_code == 200
    assert served.content == JPEG
    assert served.headers["content-type"] == "image/jpeg"
    assert api.get(f"/images/{result['id']}").status_code == 200  # extension is optional


def test_identical_images_are_stored_once(api, mocked, tmp_path):
    body = api.get("/search", params={"q": "x", "sources": "commons", "download": "true"}).json()

    ids = {r["id"] for r in body["results"]}
    assert len(ids) == 1  # all three fake images have the same bytes
    assert len(list((tmp_path / "images").iterdir())) == 1


def test_failed_downloads_are_reported(api, mocked):
    mocked.get(url__startswith="https://upload.wikimedia.org/").respond(404)

    body = api.get("/search", params={"q": "x", "sources": "commons", "download": "true"}).json()

    assert body["errors"]["download"].startswith("3 of 3 failed; first: NCC-1701 Prop.jpg: HTTP 404")
    assert all("stored_url" not in r for r in body["results"])


@pytest.mark.parametrize("name", ["nope", "../cache.sqlite", "a" * 64, "%2e%2e%2fcache.sqlite"])
def test_unknown_or_unsafe_image_names_are_404(api, name):
    assert api.get(f"/images/{name}").status_code == 404


def test_api_key_required_when_set(tmp_path, mocked):
    with TestClient(create_app(api_key="s3cret", storage_dir=tmp_path)) as api:
        assert api.get("/search", params={"q": "x"}).status_code == 401
        assert api.get("/search", params={"q": "x"}, headers={"X-API-Key": "wrong"}).status_code == 401
        assert api.get("/search", params={"q": "x"}, headers={"X-API-Key": "s3cret"}).status_code == 200
        assert api.get("/sources").status_code == 401
        assert api.get("/health").status_code == 200  # health checks stay open


# Storage safety checks, tested directly

URL = "https://images.example.org/a.jpg"


def fake_dns(table):
    async def resolve(host):
        if host not in table:
            raise OSError("no such host")
        return table[host]
    return resolve


@pytest.mark.parametrize("url, addresses", [
    ("http://127.0.0.1/a.jpg", None),
    ("https://[::1]/a.jpg", None),
    ("https://10.0.0.5/a.jpg", None),
    ("https://192.168.1.1/a.jpg", None),
    ("https://localhost/a.jpg", ["127.0.0.1"]),
    ("https://router.example/a.jpg", ["192.168.0.1"]),
    ("https://sneaky.example/a.jpg", ["93.184.216.34", "10.1.2.3"]),  # any private address fails
])
async def test_download_refuses_private_hosts(tmp_path, client, url, addresses):
    host = httpx.URL(url).host
    storage = Storage(tmp_path, client, resolve=fake_dns({host: addresses} if addresses else {}))
    with pytest.raises(StorageError, match="host not public"):
        await storage.download(url)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.org/a.jpg"])
async def test_download_refuses_non_web_urls(tmp_path, client, url):
    with pytest.raises(StorageError, match="not a web URL"):
        await Storage(tmp_path, client, resolve=public_resolver).download(url)


async def test_download_reports_unresolvable_host(tmp_path, client):
    with pytest.raises(StorageError, match="cannot resolve"):
        await Storage(tmp_path, client, resolve=fake_dns({})).download(URL)


@respx.mock
async def test_download_follows_redirect_to_public_host(tmp_path, client):
    respx.get(URL).respond(302, headers={"location": "https://cdn.example.org/real.jpg"})
    respx.get("https://cdn.example.org/real.jpg").respond(content=JPEG, headers={"content-type": "image/jpeg"})

    stored = await Storage(tmp_path, client, resolve=public_resolver).download(URL)

    assert (tmp_path / stored.filename).read_bytes() == JPEG


@respx.mock
async def test_download_refuses_redirect_to_private_host(tmp_path, client):
    route = respx.get(URL).respond(302, headers={"location": "http://127.0.0.1:8000/images/x"})

    with pytest.raises(StorageError, match="host not public: 127.0.0.1"):
        await Storage(tmp_path, client, resolve=public_resolver).download(URL)
    assert route.call_count == 1


@respx.mock
async def test_download_gives_up_after_too_many_redirects(tmp_path, client):
    respx.get(URL).respond(302, headers={"location": URL})

    with pytest.raises(StorageError, match="too many redirects"):
        await Storage(tmp_path, client, resolve=public_resolver).download(URL)


@respx.mock
async def test_download_enforces_size_cap(tmp_path, client):
    respx.get(URL).respond(content=b"x" * 100, headers={"content-type": "image/jpeg"})
    storage = Storage(tmp_path, client, resolve=public_resolver, max_bytes=50)

    with pytest.raises(StorageError, match="larger than"):
        await storage.download(URL)
    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_download_rejects_non_images(tmp_path, client):
    respx.get(URL).respond(text="<html>", headers={"content-type": "text/html"})

    with pytest.raises(StorageError, match="not an image"):
        await Storage(tmp_path, client, resolve=public_resolver).download(URL)
