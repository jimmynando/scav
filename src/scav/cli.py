"""Command line: `scav serve` runs the API; `scav search "term"` searches without a server."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from .cache import Cache
from .search import DEFAULT_TYPES, search
from .sources.registry import build_sources, make_client


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="scav", description="Search images by term.")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1", help="default: 127.0.0.1 (this machine only)")
    serve.add_argument("--port", type=int, default=8000)

    find = commands.add_parser("search", help="search and print JSON")
    find.add_argument("query")
    find.add_argument("--sources", default=None, help="comma-separated; default: commons,wikipedia")
    find.add_argument("--limit", type=int, default=10)
    find.add_argument("--min-width", type=int, default=0)
    find.add_argument("--types", default=",".join(DEFAULT_TYPES))
    find.add_argument("--best", action="store_true")
    find.add_argument("--no-cache", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "serve":
        import uvicorn

        uvicorn.run("scav.api:create_app_from_env", factory=True, host=args.host, port=args.port)
    else:
        output = asyncio.run(_search(args))
        print(json.dumps(output, indent=2, ensure_ascii=False))
        if output["errors"] and not output["results"]:
            raise SystemExit(1)


async def _search(args: argparse.Namespace) -> dict:
    async with make_client() as client:
        available = build_sources(client)
        if args.sources:
            names = [n.strip() for n in args.sources.split(",") if n.strip()]
            unknown = [n for n in names if n not in available]
            if unknown:
                raise SystemExit(f"unknown source(s): {', '.join(unknown)}. Available: {', '.join(available)}")
            chosen = [available[n] for n in names]
        else:
            chosen = [s for s in available.values() if s.default]

        cache = None
        if not args.no_cache:
            cache = Cache(Path(os.environ.get("SCAV_STORAGE_DIR", "storage")) / "cache.sqlite")
        results, errors = await search(
            args.query, chosen, limit=args.limit, min_width=args.min_width,
            types=tuple(args.types.split(",")), best=args.best, cache=cache,
        )
    return {"query": args.query, "results": [r.to_dict() for r in results], "errors": errors}
