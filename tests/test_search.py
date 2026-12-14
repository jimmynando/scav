from scav.cache import Cache
from scav.search import file_type, rank_key, search
from scav.sources.base import ImageResult, SourceError


def image(title, *, source="commons", width=800, height=600, license="CC BY-SA 4.0",
          mime="image/jpeg", url=None):
    return ImageResult(
        url=url or f"https://upload.wikimedia.org/{source}/{title.replace(' ', '_')}",
        thumb_url=None, width=width, height=height, title=title, page_url=None,
        source=source, license=license, author="someone", mime=mime,
    )


class FakeSource:
    def __init__(self, name, results=(), error=None, default=True):
        self.name, self.results, self.error, self.default = name, list(results), error, default
        self.description = ""
        self.calls = 0

    async def search(self, query, limit):
        self.calls += 1
        if self.error:
            raise self.error
        return self.results[:limit]


async def test_merges_sources_in_order():
    a = FakeSource("a", [image("one", source="a")])
    b = FakeSource("b", [image("two", source="b"), image("three", source="b")])

    results, errors = await search("q", [a, b])

    assert [r.title for r in results] == ["one", "two", "three"]
    assert errors == {}


async def test_failing_source_is_reported_and_others_still_return():
    good = FakeSource("commons", [image("ok")])
    down = FakeSource("memory-alpha", error=SourceError("timeout"))
    buggy = FakeSource("broken", error=KeyError("oops"))

    results, errors = await search("q", [good, down, buggy])

    assert [r.title for r in results] == ["ok"]
    assert errors == {"memory-alpha": "timeout", "broken": "unexpected error: KeyError"}


async def test_min_width_filter():
    source = FakeSource("a", [image("small", width=200), image("big", width=1200)])

    results, _ = await search("q", [source], min_width=500)

    assert [r.title for r in results] == ["big"]


async def test_types_filter_excludes_svg_and_gif_by_default():
    source = FakeSource("a", [
        image("photo", mime="image/jpeg"),
        image("logo", mime="image/svg+xml"),
        image("anim", mime="image/gif"),
        image("shot", mime="image/png"),
    ])

    results, _ = await search("q", [source])
    assert [r.title for r in results] == ["photo", "shot"]

    results, _ = await search("q", [source], types=("svg", "jpeg"))
    assert [r.title for r in results] == ["photo", "logo"]


async def test_same_image_from_two_sources_appears_once():
    shared = "https://upload.wikimedia.org/x/Picard.jpg"
    a = FakeSource("commons", [image("Picard.jpg", url=shared)])
    b = FakeSource("wikipedia", [image("Jean-Luc Picard", source="wikipedia", url=shared)])

    results, _ = await search("q", [a, b])

    assert [r.source for r in results] == ["commons"]


async def test_best_prefers_exact_title_then_free_license_then_size():
    source = FakeSource("a", [
        image("Picard and Riker on the bridge", width=4000, height=3000),  # partial match, biggest
        image("Jean-Luc Picard.jpg", width=600, height=800),               # exact match
        image("Some other thing", width=9000, height=9000),                # no match
    ])

    results, _ = await search("Jean-Luc Picard", [source], best=True)
    assert [r.title for r in results] == ["Jean-Luc Picard.jpg"]


async def test_best_prefers_free_license_over_fair_use():
    ma = FakeSource("memory-alpha", [image("Picard", source="memory-alpha", width=3000, license="unknown/fair use")])
    commons = FakeSource("commons", [image("Picard", width=500)])

    results, _ = await search("Picard", [ma, commons], best=True)
    assert [r.source for r in results] == ["commons"]


async def test_best_with_no_results_returns_empty():
    results, _ = await search("q", [FakeSource("a")], best=True)
    assert results == []


def test_rank_key_orders_match_levels():
    exact = rank_key(image("USS Enterprise (NCC-1701).png"), "USS Enterprise NCC-1701")
    partial = rank_key(image("USS Enterprise NCC-1701 Bridge Set"), "USS Enterprise NCC-1701")
    none = rank_key(image("Starship"), "USS Enterprise NCC-1701")
    assert exact > partial > none


def test_file_type_falls_back_to_url_extension():
    assert file_type(image("x", mime=None, url="https://h/a/Photo.JPEG")) == "jpg"
    assert file_type(image("x", mime="image/webp")) == "webp"


async def test_second_search_is_served_from_cache(tmp_path):
    cache = Cache(tmp_path / "cache.sqlite")
    source = FakeSource("a", [image("one")])

    first, _ = await search("Picard", [source], cache=cache)
    second, _ = await search("  picard ", [source], cache=cache)  # same query, different spacing/case

    assert source.calls == 1
    assert second == first


async def test_cache_expires(tmp_path):
    cache = Cache(tmp_path / "cache.sqlite", ttl=-1)  # everything is already expired
    source = FakeSource("a", [image("one")])

    await search("Picard", [source], cache=cache)
    await search("Picard", [source], cache=cache)

    assert source.calls == 2


async def test_errors_are_not_cached(tmp_path):
    cache = Cache(tmp_path / "cache.sqlite")
    source = FakeSource("a", error=SourceError("timeout"))

    await search("Picard", [source], cache=cache)
    source.error = None
    source.results = [image("one")]
    results, errors = await search("Picard", [source], cache=cache)

    assert [r.title for r in results] == ["one"]
    assert errors == {}
