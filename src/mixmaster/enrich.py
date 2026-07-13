"""Phase 2: enrich pending tracks via an adapter and store the results in SQLite.

State transitions:
- ok         → store enrichment, status='enriched', reset attempts
- queued     → attempts+1, then re-checked once more at the end of this
               run (on-demand analysis is usually ready in ~15-60s); if
               still queued, it stays pending for the next run and is
               marked 'failed' once MAX_ATTEMPTS is exceeded
- not_found  → immediately 'failed' (the same query will never resolve)
- rate_limited → end this run (progress so far is committed, resumes on the
               next run)

Free drip mode: running this daily fills in the long tail at the pace of the
on-demand analysis quota (~50 tracks/day).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import json

from .db import Database
from .enrichment.base import EnrichmentAdapter, TrackToEnrich

MAX_ATTEMPTS = 10
COMMIT_EVERY = 20
# FreqBlog's on-demand analysis after a 202 is usually ready in ~15-60s
# (docs/api-responses.md) — one in-run re-check turns "wait until
# tomorrow's cron" into "done this run" for freshly queued tracks.
QUEUED_RECHECK_DELAY = 30.0


def _store_ok(
    db: Database,
    adapter: EnrichmentAdapter,
    track: TrackToEnrich,
    outcome: Any,
    *,
    bump_partial: bool = True,
) -> str:
    """Store an 'ok' outcome; returns 'enriched' or 'partial'."""
    db.store_enrichment(
        track.spotify_id,
        adapter.name,
        outcome.fields or {},
        raw=json.dumps(outcome.raw, ensure_ascii=False),
        fetched_at=datetime.now(timezone.utc).isoformat(),
        finalize=not outcome.partial,
    )
    if outcome.partial:
        # Data is stored; a later re-check (once backfill completes) will
        # fill it in. If it's still incomplete by the attempt limit, we
        # finalize the partial data as-is.
        if bump_partial:
            db.bump_enrich_attempt(
                track.spotify_id, MAX_ATTEMPTS, terminal_status="enriched"
            )
        return "partial"
    return "enriched"


def enrich_pending(
    adapter: EnrichmentAdapter,
    db: Database,
    *,
    limit: int | None = None,
    recheck_delay: float = QUEUED_RECHECK_DELAY,
) -> dict[str, Any]:
    pending = db.tracks_pending_enrichment(limit)
    counts = {"enriched": 0, "partial": 0, "queued": 0, "failed": 0}
    rate_limited = False
    queued_tracks: list[TrackToEnrich] = []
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
                counts[_store_ok(db, adapter, track, outcome)] += 1
            elif outcome.status == "queued":
                db.bump_enrich_attempt(track.spotify_id, MAX_ATTEMPTS)
                counts["queued"] += 1
                queued_tracks.append(track)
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
        # A 202 means the on-demand analysis was just triggered and is
        # usually ready within ~15-60s — re-check once before giving up on
        # this run, so freshly queued tracks don't sit pending until the
        # next run (issue #2). Each re-check spends a request that the
        # next-run retry would have spent anyway (net quota neutral).
        if queued_tracks and not rate_limited and recheck_delay > 0:
            db.commit()
            print(
                f"  {len(queued_tracks)} tracks queued for on-demand analysis "
                f"— re-checking in {recheck_delay:.0f}s..."
            )
            time.sleep(recheck_delay)
            for track in queued_tracks:
                outcome = adapter.lookup(track)
                if outcome.status == "ok":
                    # The attempt was already counted when it came back
                    # queued — don't bump again for the same run.
                    kind = _store_ok(
                        db, adapter, track, outcome, bump_partial=False
                    )
                    counts[kind] += 1
                    counts["queued"] -= 1
                elif outcome.status == "rate_limited":
                    rate_limited = True
                    print(
                        "  rate limit during re-check — remaining queued tracks "
                        "will be collected on the next run."
                    )
                    break
                # still queued / not_found: leave it pending — the next run
                # retries it first (attempts DESC ordering) without spending
                # another attempt now.
    finally:
        # Every request consumes part of the monthly quota, so always commit
        # whatever results we already have, even on an exception or Ctrl-C.
        db.commit()
    return {"pending": len(pending), "rate_limited": rate_limited, **counts}
