"""The result shape every source returns, and the interface a source implements."""

from dataclasses import asdict, dataclass
from typing import Protocol


@dataclass
class ImageResult:
    url: str
    thumb_url: str | None
    width: int
    height: int
    title: str
    page_url: str | None
    source: str
    license: str | None
    author: str | None
    mime: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ImageResult":
        return cls(**data)


class Source(Protocol):
    name: str
    default: bool  # included when the caller doesn't pass `sources`
    description: str

    async def search(self, query: str, limit: int) -> list[ImageResult]: ...


class SourceError(Exception):
    """A source failed (timeout, bad status, unexpected response)."""
