"""Download images to disk, stored under the SHA-256 hash of their bytes (so duplicates are kept once)."""

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from .net import FetchError, Resolver, fetch_public, resolve_host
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
        *,
        resolve: Resolver = resolve_host,
        max_bytes: int = MAX_BYTES,
        timeout: float = 30.0,
    ):
        self.root = Path(root)
        self.client = client
        self.resolve = resolve
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.root.mkdir(parents=True, exist_ok=True)

    async def download(self, url: str) -> StoredImage:
        try:
            fetched = await fetch_public(
                self.client, url, resolve=self.resolve, accept=lambda mime: mime in MIME_TO_TYPE,
                kind="an image", max_bytes=self.max_bytes, timeout=self.timeout,
            )
        except FetchError as exc:
            raise StorageError(str(exc)) from exc

        ext = MIME_TO_TYPE[fetched.mime]
        image_id = hashlib.sha256(fetched.content).hexdigest()
        filename = f"{image_id}.{ext}"
        path = self.root / filename
        if not path.exists():
            tmp = path.with_suffix(".part")
            tmp.write_bytes(fetched.content)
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

