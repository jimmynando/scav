"""The HTTP API: FastAPI app, request validation and response models."""

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import search as search_module
from .cache import Cache
from .sources.base import ImageResult
from .sources.registry import VERSION, build_sources, make_client
from .net import Resolver, resolve_host
from .scrape import PageScraper, ScrapeError
from .storage import Storage, StorageError

DOWNLOAD_CONCURRENCY = 4


class ImageOut(BaseModel):
    url: str
    thumb_url: str | None
    width: int
    height: int
    title: str
    page_url: str | None
    source: str
    license: str | None
    author: str | None
    id: str | None = None  # only with download=true
    stored_url: str | None = None  # only with download=true


class SearchOut(BaseModel):
    query: str
    results: list[ImageOut]
    errors: dict[str, str]


class ScrapeOut(BaseModel):
    url: str
    results: list[ImageOut]
    errors: dict[str, str]


class SourceOut(BaseModel):
    name: str
    default: bool
    description: str


def create_app(
    *,
    api_key: str | None = None,
    storage_dir: Path = Path("storage"),
    client: httpx.AsyncClient | None = None,
    resolve: Resolver = resolve_host,
    scrape_interval: float = 1.0,  # seconds between requests to the same site
) -> FastAPI:
    client = client or make_client()
    scraper = PageScraper(client, resolve=resolve, per_site_interval=scrape_interval)
    sources = build_sources(client, scraper)
    cache = Cache(storage_dir / "cache.sqlite")
    storage = Storage(storage_dir / "images", client, resolve=resolve)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await client.aclose()

    app = FastAPI(title="scav", version=VERSION, description="Search images by term.", lifespan=lifespan)

    def check_api_key(x_api_key: str | None = Header(default=None)) -> None:
        if api_key and not (x_api_key and secrets.compare_digest(x_api_key, api_key)):
            raise HTTPException(status_code=401, detail="missing or wrong X-API-Key header")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    protected = APIRouter(dependencies=[Depends(check_api_key)])

    @protected.get("/sources", response_model=list[SourceOut])
    def list_sources():
        return [SourceOut(name=s.name, default=s.default, description=s.description) for s in sources.values()]

    @protected.get("/search", response_model=SearchOut, response_model_exclude_unset=True)
    async def search(
        q: str = Query(min_length=1, description="Search term"),
        sources_param: str | None = Query(
            None, alias="sources", description="Comma-separated; default: commons,wikipedia,openverse"
        ),
        limit: int = Query(10, ge=1, le=50, description="Results per source"),
        min_width: int = Query(0, ge=0, description="Drop images narrower than this"),
        types: str = Query(",".join(search_module.DEFAULT_TYPES), description="Allowed formats"),
        best: bool = Query(False, description="Return only the single best match"),
        download: bool = Query(False, description="Store images locally and add stored_url"),
    ):
        chosen = _pick_sources(sources, sources_param)
        results, errors = await search_module.search(
            q,
            chosen,
            limit=limit,
            min_width=min_width,
            types=tuple(t for t in types.split(",") if t.strip()),
            best=best,
            cache=cache,
        )
        images = [_to_out(r) for r in results]
        if download and results:
            await _download_all(storage, results, images, errors)
        return SearchOut(query=q, results=images, errors=errors)

    @protected.get("/scrape", response_model=ScrapeOut, response_model_exclude_unset=True)
    async def scrape(
        url: str = Query(min_length=1, description="Web page to pull images from"),
        limit: int = Query(50, ge=1, le=500, description="At most this many images"),
        min_width: int = Query(0, ge=0, description="Drop images declared narrower than this"),
        types: str = Query(",".join(search_module.DEFAULT_TYPES), description="Allowed formats"),
        download: bool = Query(False, description="Store images locally and add stored_url"),
    ):
        try:
            found = await scraper.scrape(url)
        except ScrapeError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        results = search_module.filter_results(
            found, min_width=min_width, types=tuple(t for t in types.split(",") if t.strip())
        )[:limit]
        images = [_to_out(r) for r in results]
        errors: dict[str, str] = {}
        if download and results:
            await _download_all(storage, results, images, errors)
        return ScrapeOut(url=url, results=images, errors=errors)

    @protected.get("/images/{name}")
    def get_image(name: str):
        path = storage.find(name)
        if path is None:
            raise HTTPException(status_code=404, detail="image not found")
        return FileResponse(path)

    app.include_router(protected)
    return app


def create_app_from_env() -> FastAPI:
    return create_app(
        api_key=os.environ.get("SCAV_API_KEY") or None,
        storage_dir=Path(os.environ.get("SCAV_STORAGE_DIR", "storage")),
    )


def _pick_sources(available: dict, requested: str | None) -> list:
    if requested is None:
        return [s for s in available.values() if s.default]
    names = [n.strip() for n in requested.split(",") if n.strip()]
    unknown = [n for n in names if n not in available]
    if unknown or not names:
        raise HTTPException(
            status_code=422,
            detail=f"unknown source(s): {', '.join(unknown) or '(none given)'}. "
                   f"Available: {', '.join(available)}",
        )
    return [available[n] for n in dict.fromkeys(names)]  # keep order, drop repeats


def _to_out(result: ImageResult) -> ImageOut:
    fields = result.to_dict()
    fields.pop("mime")
    return ImageOut(**fields)


async def _download_all(storage: Storage, results: list[ImageResult], images: list[ImageOut],
                        errors: dict[str, str]) -> None:
    """Download every result; failures are summarized under errors["download"]."""
    limit = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)

    async def one(result: ImageResult, image: ImageOut) -> str | None:
        async with limit:
            try:
                stored = await storage.download(result.url)
            except StorageError as exc:
                return f"{result.title}: {exc}"
        image.id = stored.id
        image.stored_url = f"/images/{stored.filename}"
        return None

    failures = [f for f in await asyncio.gather(*(one(r, i) for r, i in zip(results, images))) if f]
    if failures:
        errors["download"] = f"{len(failures)} of {len(results)} failed; first: {failures[0]}"
