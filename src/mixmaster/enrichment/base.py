"""Enrichment 어댑터 공통 인터페이스.

데이터 소스(FreqBlog, 향후 Musicae 등)를 교체/병행할 수 있도록,
어댑터는 곡 하나를 받아 EnrichmentOutcome 하나를 돌려주는 것만 책임진다.
저장·상태 전이·재시도 정책은 enrich.py가 담당한다.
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
    fields: dict | None = None  # db.enrichment 컬럼명 → 값
    raw: dict | None = None  # 원본 응답 (raw 컬럼에 JSON으로 보존)
    detail: str = ""  # rate_limited/not_found 사유 등
    partial: bool = False  # ok지만 핵심 필드가 비어 재조회가 필요한 응답


class EnrichmentError(Exception):
    """재시도로 해결 안 되는 어댑터 오류 (인증 실패, 반복되는 서버 오류 등)."""


class EnrichmentAdapter(ABC):
    name: str

    @abstractmethod
    def lookup(self, track: TrackToEnrich) -> EnrichmentOutcome: ...

    def close(self) -> None:
        pass
