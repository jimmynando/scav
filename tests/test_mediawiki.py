import httpx
import pytest
import respx

from scav.sources.base import SourceError
from scav.sources.mediawiki import MediaWikiSource

from conftest import COMMONS_API, MEMORY_ALPHA_API, WIKIPEDIA_API, load_fixture, wikipedia_responder


def commons(client, **kwargs):
    return MediaWikiSource("commons", COMMONS_API, "files", client, min_interval=0, **kwargs)


@respx.mock
async def test_commons_results_are_parsed(client):
    route = respx.get(COMMONS_API).respond(json=load_fixture("commons.json"))

    results = await commons(client).search("USS Enterprise NCC-1701", 3)

    assert [r.title for r in results] == [
        "NCC-1701 Prop.jpg",
        "USS Enterprise NCC-1701 Bridge Set.jpg",
        "USS Enterprise NCC-1701 Corridor Set.jpg",
    ]
    first = results[0]
    assert first.url == "https://upload.wikimedia.org/wikipedia/commons/6/64/NCC-1701_Prop.jpg"
    assert first.thumb_url.endswith("330px-NCC-1701_Prop.jpg")
    assert (first.width, first.height) == (1024, 605)
    assert first.page_url == "https://commons.wikimedia.org/wiki/File:NCC-1701_Prop.jpg"
    assert first.license == "CC BY-SA 4.0"
    assert first.author == "FlugKerl2"  # HTML link stripped
    assert first.source == "commons"
    assert first.mime == "image/jpeg"

    params = route.calls[0].request.url.params
    assert params["gsrsearch"] == "USS Enterprise NCC-1701"
    assert params["gsrnamespace"] == "6"
    assert params["gsrlimit"] == "3"


@respx.mock
async def test_wikipedia_returns_lead_images_with_license(client):
    route = respx.get(WIKIPEDIA_API).mock(side_effect=wikipedia_responder)
    source = MediaWikiSource("wikipedia", WIKIPEDIA_API, "pages", client, min_interval=0)

    results = await source.search("William Shatner", 3)

    # "Melanie Shatner" has no free lead image, so it's skipped
    assert [r.title for r in results] == ["William Shatner", "William Shatner filmography and discography"]
    first = results[0]
    assert first.url == (
        "https://upload.wikimedia.org/wikipedia/commons/8/86/William_Shatner_Photo_Op_GalaxyCon_Richmond_2026.jpg"
    )
    assert (first.width, first.height) == (896, 1195)
    assert first.page_url == "https://en.wikipedia.org/wiki/William_Shatner"
    assert first.license == "CC BY 4.0"
    assert first.author == "Super Festivals from Ft. Lauderdale, USA"
    assert results[1].license == "CC BY-SA 3.0"
    assert results[1].author == "Gage Skidmore"

    assert len(route.calls) == 2
    titles = route.calls[1].request.url.params["titles"]
    assert "File:William Shatner by Gage Skidmore 2.jpg" in titles


@respx.mock
async def test_wikipedia_with_no_lead_images_makes_one_request(client):
    data = load_fixture("wikipedia.json")
    for page in data["query"]["pages"]:
        page.pop("pageimage", None)
    route = respx.get(WIKIPEDIA_API).respond(json=data)
    source = MediaWikiSource("wikipedia", WIKIPEDIA_API, "pages", client, min_interval=0)

    assert await source.search("William Shatner", 3) == []
    assert len(route.calls) == 1


@respx.mock
async def test_non_images_are_skipped(client):
    data = load_fixture("commons.json")
    data["query"]["pages"][0]["imageinfo"][0]["mime"] = "video/webm"
    respx.get(COMMONS_API).respond(json=data)

    results = await commons(client).search("x", 3)

    assert len(results) == 2
    assert all(r.mime == "image/jpeg" for r in results)


@respx.mock
async def test_license_override(client):
    respx.get(MEMORY_ALPHA_API).respond(json=load_fixture("commons.json"))
    source = MediaWikiSource(
        "memory-alpha", MEMORY_ALPHA_API, "files", client,
        min_interval=0, license_override="unknown/fair use",
    )

    results = await source.search("x", 3)

    assert {r.license for r in results} == {"unknown/fair use"}
    assert {r.source for r in results} == {"memory-alpha"}


@respx.mock
async def test_retries_once_on_server_error(client):
    route = respx.get(COMMONS_API).mock(side_effect=[
        httpx.Response(503, headers={"Retry-After": "0"}),
        httpx.Response(200, json=load_fixture("commons.json")),
    ])

    results = await commons(client).search("x", 3)

    assert len(results) == 3
    assert len(route.calls) == 2


@respx.mock
async def test_gives_up_after_second_server_error(client):
    respx.get(COMMONS_API).respond(503, headers={"Retry-After": "0"})

    with pytest.raises(SourceError, match="HTTP 503"):
        await commons(client).search("x", 3)


@respx.mock
async def test_retries_once_when_search_is_busy(client):
    busy = {"error": {"code": "cirrussearch-too-busy-error", "info": "Search is currently too busy."}}
    route = respx.get(COMMONS_API).mock(side_effect=[
        httpx.Response(200, json=busy),
        httpx.Response(200, json=load_fixture("commons.json")),
    ])

    results = await commons(client).search("x", 3)

    assert len(results) == 3
    assert len(route.calls) == 2


@respx.mock
async def test_timeout_becomes_source_error(client):
    respx.get(COMMONS_API).mock(side_effect=httpx.ReadTimeout("slow"))

    with pytest.raises(SourceError, match="timeout"):
        await commons(client).search("x", 3)


@respx.mock
async def test_api_error_becomes_source_error(client):
    respx.get(COMMONS_API).respond(json={"error": {"code": "badvalue", "info": "Bad value for gsrlimit"}})

    with pytest.raises(SourceError, match="Bad value"):
        await commons(client).search("x", 3)
