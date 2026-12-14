"""Fan a query out to several sources in parallel, then filter, dedupe and rank the results."""

import asyncio
import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from .cache import Cache
from .sources.base import ImageResult, Source, SourceError

DEFAULT_TYPES = ("jpg", "png", "webp")

MIME_TO_TYPE = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "image/svg+xml": "svg",
    "image/tiff": "tif",
}
TYPE_ALIASES = {"jpeg": "jpg", "tiff": "tif"}


async def search(
    query: str,
    sources: list[Source],
    *,
    limit: int = 10,
    min_width: int = 0,
    types: tuple[str, ...] = DEFAULT_TYPES,
    best: bool = False,
    cache: Cache | None = None,
) -> tuple[list[ImageResult], dict[str, str]]:
    """Returns (results, errors). A failing source adds to `errors` instead of failing the search."""
    outcomes = await asyncio.gather(*(_from_source(s, query, limit, cache) for s in sources))

    results: list[ImageResult] = []
    errors: dict[str, str] = {}
    for source, outcome in zip(sources, outcomes):
        if isinstance(outcome, str):
            errors[source.name] = outcome
        else:
            results.extend(outcome)
    # Wikipedia lead images are often Commons files: dedupe keeps the first copy
    results = filter_results(results, min_width=min_width, types=types)

    if best and results:
        results = [max(results, key=lambda r: rank_key(r, query))]
    return results, errors


async def _from_source(source: Source, query: str, limit: int, cache: Cache | None) -> list[ImageResult] | str:
    """The source's results (cached when possible), or an error message."""
    if cache is not None:
        cached = cache.get(source.name, query, limit)
        if cached is not None:
            return [ImageResult.from_dict(d) for d in cached]
    try:
        results = await source.search(query, limit)
    except SourceError as exc:
        return str(exc)
    except Exception as exc:  # a bug in one source must not break the others
        return f"unexpected error: {exc.__class__.__name__}"
    if cache is not None:
        cache.set(source.name, query, limit, [r.to_dict() for r in results])
    return results


def filter_results(
    results: list[ImageResult], *, min_width: int = 0, types: tuple[str, ...] = DEFAULT_TYPES
) -> list[ImageResult]:
    """Drop duplicates (same URL), images narrower than min_width, and file types not in `types`."""
    allowed = {normalize_type(t) for t in types}
    kept, seen_urls = [], set()
    for result in results:
        kind = file_type(result)
        # An unknown type is kept: the download checks the real content type anyway
        if result.url in seen_urls or result.width < min_width or (kind is not None and kind not in allowed):
            continue
        seen_urls.add(result.url)
        kept.append(result)
    return kept


def rank_key(result: ImageResult, query: str) -> tuple[int, int, int]:
    """Higher is better: title match first, then a known free license, then size."""
    title, wanted = _words(_drop_extension(result.title)), _words(query)
    if title == wanted:
        match = 2
    elif wanted and set(wanted) <= set(title):
        match = 1
    else:
        match = 0
    free = int(bool(result.license) and not result.license.startswith("unknown"))
    return match, free, result.width * result.height


def file_type(result: ImageResult) -> str | None:
    """"jpg", "png", ... from the MIME type or the URL's extension; None if neither says."""
    if result.mime in MIME_TO_TYPE:
        return MIME_TO_TYPE[result.mime]
    suffix = PurePosixPath(urlsplit(result.url).path).suffix
    return normalize_type(suffix) if suffix else None


def normalize_type(name: str) -> str:
    name = name.strip().lower().lstrip(".")
    return TYPE_ALIASES.get(name, name)


def _drop_extension(title: str) -> str:
    return re.sub(r"\.(jpe?g|png|webp|gif|svg|tiff?)$", "", title, flags=re.IGNORECASE)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())
