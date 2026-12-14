import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from scav.api import create_app
from scav.storage import Storage, StorageError

from conftest import COMMONS_API, MEMORY_ALPHA_API, WIKIPEDIA_API, load_fixture, wikipedia_responder

JPEG = b"\xff\xd8\xff\xe0 fake jpeg bytes"


@pytest.fixture
def mocked():
    """Fake Commons, Wikipedia and the image host; nothing reaches the network."""
    with respx.mock(assert_all_called=False) as router:
        router.get(COMMONS_API).respond(json=load_fixture("commons.json"))
        router.get(WIKIPEDIA_API).mock(side_effect=wikipedia_responder)
        router.get(url__startswith="https://upload.wikimedia.org/").respond(
            content=JPEG, headers={"content-type": "image/jpeg"}
        )
        yield router


@pytest.fixture
def api(tmp_path):
    with TestClient(create_app(storage_dir=tmp_path)) as client:
        yield client


def test_health(api):
    assert api.get("/health").json() == {"status": "ok"}


def test_sources_lists_memory_alpha_as_opt_in(api):
    sources = {s["name"]: s["default"] for s in api.get("/sources").json()}
    assert sources == {"commons": True, "wikipedia": True, "memory-alpha": False}


def test_search_requires_q(api):
    assert api.get("/search").status_code == 422


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 51}, {"min_width": -1}, {"sources": "nope"}])
def test_search_rejects_bad_params(api, params):
    assert api.get("/search", params={"q": "Picard", **params}).status_code == 422


def test_search_default_sources(api, mocked):
    body = api.get("/search", params={"q": "Shatner"}).json()

    assert body["query"] == "Shatner"
    assert body["errors"] == {}
    assert [r["source"] for r in body["results"]] == ["commons"] * 3 + ["wikipedia"] * 2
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
    assert len(body["results"]) == 5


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


async def test_download_refuses_other_hosts(tmp_path, client):
    storage = Storage(tmp_path, client, {"upload.wikimedia.org"})
    for url in ["https://example.com/a.jpg", "http://upload.wikimedia.org/a.jpg", "file:///etc/passwd"]:
        with pytest.raises(StorageError, match="host not allowed"):
            await storage.download(url)


@respx.mock
async def test_download_does_not_follow_redirects(tmp_path, client):
    respx.get("https://upload.wikimedia.org/a.jpg").respond(302, headers={"location": "http://127.0.0.1/x"})
    storage = Storage(tmp_path, client, {"upload.wikimedia.org"})

    with pytest.raises(StorageError, match="HTTP 302"):
        await storage.download("https://upload.wikimedia.org/a.jpg")


@respx.mock
async def test_download_enforces_size_cap(tmp_path, client):
    respx.get("https://upload.wikimedia.org/a.jpg").respond(
        content=b"x" * 100, headers={"content-type": "image/jpeg"}
    )
    storage = Storage(tmp_path, client, {"upload.wikimedia.org"}, max_bytes=50)

    with pytest.raises(StorageError, match="larger than"):
        await storage.download("https://upload.wikimedia.org/a.jpg")
    assert list(tmp_path.iterdir()) == []


@respx.mock
async def test_download_rejects_non_images(tmp_path, client):
    respx.get("https://upload.wikimedia.org/a.jpg").respond(text="<html>", headers={"content-type": "text/html"})
    storage = Storage(tmp_path, client, {"upload.wikimedia.org"})

    with pytest.raises(StorageError, match="not an image"):
        await storage.download("https://upload.wikimedia.org/a.jpg")
