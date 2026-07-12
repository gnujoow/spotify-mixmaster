"""Common interface for enrichment adapters.

To allow data sources (FreqBlog, later Musicae, etc.) to be swapped or
combined, each adapter is only responsible for taking a single track and
returning a single EnrichmentOutcome. Storage, state transitions, and
retry policy are handled by enrich.py.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

Status = Literal["ok", "queued", "not_found", "rate_limited"]


@dataclass(frozen=True)
class TrackToEnrich:
    spotify_id: str
    name: str
    artist: str
    isrc: str | None


@dataclass(frozen=True)
class EnrichmentOutcome:
    status: Status
    fields: dict | None = None  # db.enrichment column name → value
    raw: dict | None = None  # raw response (preserved as JSON in the raw column)
    detail: str = ""  # reason for rate_limited/not_found, etc.
    partial: bool = False  # ok but key fields are empty, so it needs to be re-fetched


class EnrichmentError(Exception):
    """An adapter error that retries won't fix (auth failure, repeated server errors, etc.)."""


class EnrichmentAdapter(ABC):
    name: str

    @abstractmethod
    def lookup(self, track: TrackToEnrich) -> EnrichmentOutcome: ...

    def close(self) -> None:
        pass
