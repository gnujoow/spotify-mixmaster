"""Phase 2: pending 곡을 어댑터로 보강해 SQLite에 저장.

상태 전이:
- ok         → enrichment 저장, status='enriched', attempts 리셋
- queued     → attempts+1 (온디맨드 분석 대기 — 다음 실행에서 재조회),
               MAX_ATTEMPTS 초과 시 'failed'
- not_found  → 즉시 'failed' (같은 질의로는 영영 안 풀림)
- rate_limited → 이번 실행 종료 (진행분은 커밋됨, 다음 실행에서 이어짐)

무료 드립 모드: 매일 실행하면 온디맨드 분석 한도(~50곡/일)만큼씩
롱테일이 채워진다.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import json

from .db import Database
from .enrichment.base import EnrichmentAdapter, TrackToEnrich

MAX_ATTEMPTS = 10
COMMIT_EVERY = 20


def enrich_pending(
    adapter: EnrichmentAdapter, db: Database, *, limit: int | None = None
) -> dict[str, Any]:
    pending = db.tracks_pending_enrichment(limit)
    counts = {"enriched": 0, "partial": 0, "queued": 0, "failed": 0}
    rate_limited = False
    try:
        for i, row in enumerate(pending, 1):
            if not row["artist"]:
                # 아티스트 정보가 없으면 조회 질의를 만들 수 없다 —
                # pending에 영영 남지 않게 실패로 확정한다.
                db.mark_enrichment_failed(row["spotify_id"])
                counts["failed"] += 1
                continue
            track = TrackToEnrich(
                spotify_id=row["spotify_id"],
                name=row["name"],
                artist=row["artist"],
                isrc=row["isrc"],
            )
            outcome = adapter.lookup(track)
            if outcome.status == "ok":
                db.store_enrichment(
                    track.spotify_id,
                    adapter.name,
                    outcome.fields or {},
                    raw=json.dumps(outcome.raw, ensure_ascii=False),
                    fetched_at=datetime.now(timezone.utc).isoformat(),
                    finalize=not outcome.partial,
                )
                if outcome.partial:
                    # 데이터는 저장됐고, backfill 완료 후 재조회로 채운다.
                    # 한도까지 안 채워지면 부분 데이터를 그대로 확정.
                    db.bump_enrich_attempt(
                        track.spotify_id, MAX_ATTEMPTS, terminal_status="enriched"
                    )
                    counts["partial"] += 1
                else:
                    counts["enriched"] += 1
            elif outcome.status == "queued":
                db.bump_enrich_attempt(track.spotify_id, MAX_ATTEMPTS)
                counts["queued"] += 1
            elif outcome.status == "not_found":
                db.mark_enrichment_failed(track.spotify_id)
                counts["failed"] += 1
            elif outcome.status == "rate_limited":
                rate_limited = True
                print(
                    f"  rate limit — 보강을 {i - 1}/{len(pending)}에서 중단합니다. "
                    f"다음 실행에서 이어집니다. ({outcome.detail[:100]})"
                )
                break
            if i % COMMIT_EVERY == 0:
                db.commit()
                print(f"  보강 진행: {i}/{len(pending)}")
    finally:
        # 요청 하나하나가 월 쿼터를 소비하므로, 예외나 Ctrl-C로 끊겨도
        # 이미 받은 결과는 반드시 커밋한다.
        db.commit()
    return {"pending": len(pending), "rate_limited": rate_limited, **counts}
