"""Openverse (openverse.org): openly licensed images gathered from Flickr, museums, Wikimedia and more.

Works without an account (anonymous: 20 results per request, ~100 requests/min, ~1000/day). With
OAuth client credentials (SCAV_OPENVERSE_CLIENT_ID / SCAV_OPENVERSE_CLIENT_SECRET) the limits are higher.
"""

import time

import httpx

from .base import ImageResult, SourceError
from .http import Throttle, fetch, json_body

API = "https://api.openverse.org/v1"
ANONYMOUS_MAX_PAGE_SIZE = 20
FILETYPE_TO_MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                    "gif": "image/gif", "svg": "image/svg+xml", "webp": "image/webp"}


class OpenverseSource:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        name: str = "openverse",
        client_id: str | None = None,
        client_secret: str | None = None,
        default: bool = True,
        description: str = "",
        min_interval: float = 1.0,
        timeout: float = 10.0,
    ):
        self.name = name
        self.client = client
        self.client_id = client_id
        self.client_secret = client_secret
        self.default = default
        self.description = description
        self.timeout = timeout
        self.throttle = Throttle(min_interval)
        self._token: str | None = None
        self._token_expires = 0.0

    async def search(self, query: str, limit: int) -> list[ImageResult]:
        headers = {}
        token = await self._access_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            limit = min(limit, ANONYMOUS_MAX_PAGE_SIZE)

        response = await fetch(
            self.client, "GET", f"{API}/images/",
            params={"q": query, "page_size": limit}, headers=headers,
            throttle=self.throttle, timeout=self.timeout,
        )
        data = json_body(response)
        if response.status_code != 200:
            raise SourceError(f"HTTP {response.status_code}: {data.get('detail', 'error')}")
        return [r for r in (self._to_result(item) for item in data.get("results", [])) if r]

    def _to_result(self, item: dict) -> ImageResult | None:
        if not item.get("url"):
            return None
        return ImageResult(
            url=item["url"],
            thumb_url=item.get("thumbnail"),
            width=int(item.get("width") or 0),
            height=int(item.get("height") or 0),
            title=item.get("title") or "",
            page_url=item.get("foreign_landing_url"),
            source=self.name,
            license=format_license(item.get("license"), item.get("license_version")),
            author=item.get("creator"),
            mime=FILETYPE_TO_MIME.get((item.get("filetype") or "").lower()),
        )

    async def _access_token(self) -> str | None:
        """Exchange client credentials for a bearer token, reused until shortly before it expires."""
        if not (self.client_id and self.client_secret):
            return None
        if self._token and time.monotonic() < self._token_expires:
            return self._token
        response = await fetch(
            self.client, "POST", f"{API}/auth_tokens/token/",
            data={"grant_type": "client_credentials",
                  "client_id": self.client_id, "client_secret": self.client_secret},
            throttle=self.throttle, timeout=self.timeout,
        )
        if response.status_code != 200:
            raise SourceError(f"could not get an Openverse token: HTTP {response.status_code}")
        data = json_body(response)
        self._token = data["access_token"]
        self._token_expires = time.monotonic() + float(data.get("expires_in", 3600)) - 60
        return self._token


def format_license(code: str | None, version: str | None) -> str | None:
    """Openverse codes ("by-sa", "4.0") to the usual short names ("CC BY-SA 4.0")."""
    if not code:
        return None
    code = code.lower()
    if code == "cc0":
        return f"CC0 {version or '1.0'}"
    if code == "pdm":
        return "Public Domain Mark 1.0"
    if code.startswith("by"):
        return f"CC {code.upper()} {version}" if version else f"CC {code.upper()}"
    return code.upper()
