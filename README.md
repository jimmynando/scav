# scav

A small HTTP API that finds images. Two ways in:

- **Search by term:** send `"USS Enterprise NCC-1701"`, get back image URLs with their size and, where the source
  knows it, license and author.
- **Scrape a page:** send a web page's URL, get back every image on it.

Search sources:

| Source | Default | What it returns | License info |
|---|---|---|---|
| `commons` | on | Files on Wikimedia Commons | ✅ free licenses |
| `wikipedia` | on | The lead image of matching English Wikipedia articles (free images only) | ✅ |
| `openverse` | on | Openly licensed images from Flickr, museums and more, via [Openverse](https://openverse.org) | ✅ some are non-commercial (`CC BY-NC…`) |
| `memory-alpha` | off | Files on Memory Alpha, the Star Trek wiki | ❌ labelled `unknown/fair use` |
| `web` | off | Images from across the web, via the [Brave Search API](https://brave.com/search/api/). Needs a key | ❌ labelled `unknown` |
| `scrape` | off | Finds the top web pages about the term (Brave web search, same key), then scrapes every image on them | ❌ labelled `unknown` |

Commons, Wikipedia and Memory Alpha are MediaWiki sites, so one adapter covers all three.

## Install and run

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
export SCAV_CONTACT="you@example.com"   # Wikimedia asks API clients for a contact; see below
uv run scav serve                        # http://127.0.0.1:8000, interactive docs at /docs
```

From the command line, without the server:

```bash
uv run scav search "Jean-Luc Picard" --best
uv run scav scrape "https://en.wikipedia.org/wiki/USS_Enterprise_(NCC-1701)" --min-width 200
```

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | `{"status":"ok"}` |
| `GET` | `/sources` | The available sources and whether each is on by default |
| `GET` | `/search` | Search images by term |
| `GET` | `/scrape` | Every image on one web page |
| `GET` | `/images/{id}` | Serve an image stored with `download=true` |

`GET /search` parameters:

| Param | Default | Meaning |
|---|---|---|
| `q` | required | Search term |
| `sources` | `commons,wikipedia,openverse` | Comma-separated; add `memory-alpha` or `web` to opt in |
| `limit` | `10` (max 50) | Results per source |
| `min_width` | `0` | Drop narrower images |
| `types` | `jpg,png,webp` | Allowed formats |
| `best` | `false` | Return only the single best match |
| `download` | `false` | Store the images locally and add `id` and `stored_url` |

`best=true` ranks by: exact title match, then partial match; then a known license (so a licensed image beats a
bigger `unknown` one from `web` or `memory-alpha`); then image size.

A source that fails doesn't fail the request: its error is listed under `errors` and the other sources still
return. Failed downloads are summarized under `errors.download`.

```bash
curl -s 'localhost:8000/search?q=USS%20Enterprise%20NCC-1701&limit=3' | jq '.results[] | {source,title,license}'
curl -s 'localhost:8000/search?q=William%20Shatner&best=true&download=true' | jq
curl -s 'localhost:8000/search?q=USS%20Enterprise&sources=scrape,web' | jq   # needs SCAV_BRAVE_API_KEY
```

`GET /scrape` parameters: `url` (required), `limit` (default 50, max 500), `min_width`, `types` and `download`,
which work as in `/search`. It finds the page's preview image (`og:image`, `twitter:image`) first, then every
`<img>`, including lazy-loaded ones (`data-src`) and the largest size in each `srcset` / `<picture>`. Tracking
pixels and inline `data:` images are skipped. Sizes are the ones the page declares, `0` when it doesn't, so
`min_width` only keeps images whose page says they are wide enough.

Errors: `403` if the site's `robots.txt` forbids it, `422` for a URL on this machine or a private network,
`502` if the page can't be fetched or isn't HTML.

```bash
curl -s 'localhost:8000/scrape?url=https://www.nasa.gov/&min_width=600&download=true' | jq
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SCAV_CONTACT` | (none) | Contact added to the User-Agent, as Wikimedia asks of API clients |
| `SCAV_API_KEY` | (none) | If set, every endpoint except `/health` needs a matching `X-API-Key` header |
| `SCAV_BRAVE_API_KEY` | (none) | Brave Search API key; the `web` source needs it ([get one](https://brave.com/search/api/), plan must include image search) |
| `SCAV_OPENVERSE_CLIENT_ID`, `SCAV_OPENVERSE_CLIENT_SECRET` | (none) | Optional Openverse credentials for higher limits. Without them: 20 results per request, ~100 requests/min, ~1000/day |
| `SCAV_STORAGE_DIR` | `storage` | Where the cache (`cache.sqlite`) and downloaded images (`images/`) go |

The server listens on `127.0.0.1` (this machine only) unless you pass `--host`.

## How it behaves

- **Cache:** results per source are cached for 7 days in SQLite. A repeated query makes no HTTP request.
- **Politeness:** at most ~5 requests per second to each MediaWiki site and 1 per second to Openverse and
  Brave; 10 s timeouts; one retry when a source says it's busy (429, 5xx, or MediaWiki's "too busy").
- **Scraping:** follows each site's `robots.txt` (the file where sites say what bots may fetch); a site
  whose `robots.txt` errors is treated as blocked. At most one request per second per site. scav identifies
  itself as `scav`, so sites with bot protection (Cloudflare and similar) may refuse it. Pages over 5 MB are
  refused.
- **Downloads:** from any host whose addresses are all public internet addresses, so a search result can't
  make scav fetch from this machine or your local network. Redirects are followed (at most 3), and each one
  gets the same check. At most 20 MB per image, and the response must really be an image. Files are named by
  the SHA-256 of their bytes, so the same image is stored once.

## Licensing

scav reports each image's license and author; it doesn't grant any rights. Commons and Wikipedia images are
free-licensed but most licenses (CC BY, CC BY-SA) require attribution. Some Openverse images are
non-commercial only (`NC` in the license). Memory Alpha, `web` and scraped images are usually copyrighted; using
them is your responsibility.

## Development

```bash
uv run pytest      # offline: uses API responses in tests/fixtures/
```

The fixtures were recorded from the live APIs, except `brave_from_docs.json`, which is written from Brave's
documented response format.

To add a source, write an adapter in `src/scav/sources/` that implements `Source` (see `base.py`) and add it to
`registry.py`.
