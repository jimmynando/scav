# scav

A small HTTP API that searches images by term. Send `"USS Enterprise NCC-1701"`, get back image URLs with
their size, license and author.

It searches through the official MediaWiki APIs (no HTML scraping):

| Source | Default | What it returns |
|---|---|---|
| `commons` | on | Files on Wikimedia Commons (free licenses) |
| `wikipedia` | on | The lead image of matching English Wikipedia articles (free images only) |
| `memory-alpha` | off | Files on Memory Alpha, the Star Trek wiki. Mostly copyrighted screencaps, labelled `unknown/fair use` |

## Install and run

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
export SCAV_CONTACT="you@example.com"   # Wikimedia asks API clients for a contact; see below
uv run scav serve                        # http://127.0.0.1:8000, interactive docs at /docs
```

Search from the command line without the server:

```bash
uv run scav search "Jean-Luc Picard" --best
```

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | `{"status":"ok"}` |
| `GET` | `/sources` | The available sources and whether each is on by default |
| `GET` | `/search` | Search images by term |
| `GET` | `/images/{id}` | Serve an image stored with `download=true` |

`GET /search` parameters:

| Param | Default | Meaning |
|---|---|---|
| `q` | required | Search term |
| `sources` | `commons,wikipedia` | Comma-separated; add `memory-alpha` to opt in |
| `limit` | `10` (max 50) | Results per source |
| `min_width` | `0` | Drop narrower images |
| `types` | `jpg,png,webp` | Allowed formats |
| `best` | `false` | Return only the single best match |
| `download` | `false` | Store the images locally and add `id` and `stored_url` |

`best=true` ranks by: exact title match, then partial match; then a known free license; then image size.

A source that fails doesn't fail the request: its error is listed under `errors` and the other sources still
return. Failed downloads are summarized under `errors.download`.

```bash
curl -s 'localhost:8000/search?q=USS%20Enterprise%20NCC-1701&limit=3' | jq '.results[] | {source,title,license}'
curl -s 'localhost:8000/search?q=William%20Shatner&best=true&download=true' | jq
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SCAV_CONTACT` | (none) | Contact added to the User-Agent, as Wikimedia asks of API clients |
| `SCAV_API_KEY` | (none) | If set, every endpoint except `/health` needs a matching `X-API-Key` header |
| `SCAV_STORAGE_DIR` | `storage` | Where the cache (`cache.sqlite`) and downloaded images (`images/`) go |

The server listens on `127.0.0.1` (this machine only) unless you pass `--host`.

## How it behaves

- **Cache:** results per source are cached for 7 days in SQLite. A repeated query makes no HTTP request.
- **Politeness:** at most ~5 requests per second per source, 10 s timeouts, one retry on 429 or 5xx.
- **Downloads:** only from `upload.wikimedia.org` and `static.wikia.nocookie.net`, no redirects, at most
  20 MB per image. Files are named by the SHA-256 of their bytes, so the same image is stored once.

## Licensing

scav reports each image's license and author; it doesn't grant any rights. Commons and Wikipedia images are
free-licensed but most licenses (CC BY, CC BY-SA) require attribution. Memory Alpha images are usually
copyrighted; use them only if your use is covered (for example fair use), and check yourself.

## Development

```bash
uv run pytest      # offline: uses recorded API responses in tests/fixtures/
```

To add a source, write an adapter in `src/scav/sources/` that implements `Source` (see `base.py`) and add it to
`registry.py`.
