"""Phase 2: enrich pending tracks via an adapter and store the results in SQLite.

State transitions:
- ok         → store enrichment, status='enriched', reset attempts
- queued     → attempts+1 (waiting on on-demand analysis — re-checked on the
               next run), marked 'failed' once MAX_ATTEMPTS is exceeded
- not_found  → immediately 'failed' (the same query will never resolve)
- rate_limited → end this run (progress so far is committed, resumes on the
               next run)

Free drip mode: running this daily fills in the long tail at the pace of the
on-demand analysis quota (~50 tracks/day).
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
    adapter: EnrichmentAdapter,
    db: Database,
    *,
    limit: int | None = None,
    track_ids: list[str] | None = None,
) -> dict[str, Any]:
    """track_ids restricts the run to those tracks (still only the ones
    actually pending) — used by enrich --from-playlist."""
    pending = db.tracks_pending_enrichment(limit, track_ids=track_ids)
    counts = {"enriched": 0, "partial": 0, "queued": 0, "failed": 0}
    rate_limited = False
    try:
        for i, row in enumerate(pending, 1):
            if not row["artist"]:
                # Without artist info we can't build a lookup query — mark it
                # failed so it doesn't linger in pending forever.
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
                    # Data is stored; a later re-check (once backfill
                    # completes) will fill it in. If it's still incomplete by
                    # the attempt limit, we finalize the partial data as-is.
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
                    f"  rate limit — stopping enrichment at {i - 1}/{len(pending)}. "
                    f"Will resume on the next run. ({outcome.detail[:100]})"
                )
                break
            if i % COMMIT_EVERY == 0:
                db.commit()
                print(f"  enrichment progress: {i}/{len(pending)}")
    finally:
        # Every request consumes part of the monthly quota, so always commit
        # whatever results we already have, even on an exception or Ctrl-C.
        db.commit()
    return {"pending": len(pending), "rate_limited": rate_limited, **counts}
