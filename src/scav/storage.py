"""Download images to disk, stored under the SHA-256 hash of their bytes (so duplicates are kept once)."""

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .search import MIME_TO_TYPE

MAX_BYTES = 20 * 1024 * 1024  # 20 MB
ID_PATTERN = re.compile(r"^([0-9a-f]{64})(?:\.[a-z]{2,4})?$")


class StorageError(Exception):
    pass


@dataclass
class StoredImage:
    id: str
    filename: str


class Storage:
    def __init__(
        self,
        root: Path,
        client: httpx.AsyncClient,
        allowed_hosts: set[str],
        *,
        max_bytes: int = MAX_BYTES,
        timeout: float = 30.0,
    ):
        self.root = Path(root)
        self.client = client
        self.allowed_hosts = allowed_hosts
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.root.mkdir(parents=True, exist_ok=True)

    async def download(self, url: str) -> StoredImage:
        parts = urlsplit(url)
        # Only known image hosts, so scav can't be used to fetch arbitrary URLs
        if parts.scheme != "https" or parts.hostname not in self.allowed_hosts:
            raise StorageError(f"host not allowed: {parts.hostname}")

        try:
            # No redirects: a redirect could point at a host outside the allowed list
            async with self.client.stream("GET", url, follow_redirects=False, timeout=self.timeout) as response:
                if response.status_code != 200:
                    raise StorageError(f"HTTP {response.status_code}")
                mime = response.headers.get("content-type", "").split(";")[0].strip()
                ext = MIME_TO_TYPE.get(mime)
                if ext is None:
                    raise StorageError(f"not an image: {mime or 'no content type'}")
                if int(response.headers.get("content-length") or 0) > self.max_bytes:
                    raise StorageError("image larger than 20 MB")

                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > self.max_bytes:
                        raise StorageError("image larger than 20 MB")
        except httpx.TimeoutException as exc:
            raise StorageError("timeout") from exc
        except httpx.HTTPError as exc:
            raise StorageError(f"download failed: {exc.__class__.__name__}") from exc

        image_id = hashlib.sha256(data).hexdigest()
        filename = f"{image_id}.{ext}"
        path = self.root / filename
        if not path.exists():
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            os.replace(tmp, path)  # atomic: readers never see a half-written file
        return StoredImage(id=image_id, filename=filename)

    def find(self, name: str) -> Path | None:
        """Look up a stored image by id, with or without its extension."""
        match = ID_PATTERN.match(name)
        if not match:
            return None
        for ext in MIME_TO_TYPE.values():
            path = self.root / f"{match.group(1)}.{ext}"
            if path.exists():
                return path
        return None
