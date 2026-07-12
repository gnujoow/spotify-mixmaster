"""Import results from the Musicae DJ Track Audio Analyzer (Apify actor).

Paste a batch of Spotify IDs into the actor, run it, export the results
as JSON, and load that file into the DB's musicae table. This is file
based rather than an online API — a premium layer used as a monthly
batch within the free credit (~$5/month ~= 1,000 tracks). The response
schema matches docs/api-responses.md section 2 (track/rhythm/harmony/
score/mood/genres).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..db import Database


def import_file(db: Database, path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text())
    if isinstance(data, dict):  # handle the {"items": [...]} wrapped shape
        data = data.get("items") or data.get("results") or []
    if not isinstance(data, list):
        raise ValueError(f"A JSON array is required: {path}")

    liked = db.liked_track_ids()
    imported = miss = unmatched = bad = 0
    now = datetime.now(timezone.utc).isoformat()
    for item in data:
        if not isinstance(item, dict):
            bad += 1
            continue
        track_id = _spotify_id(item)
        if not track_id:
            bad += 1
            continue
        if track_id not in liked:
            unmatched += 1  # not in the liked list (unliked, or a bad ID)
            continue
        if item.get("success") is False:
            # Musicae catalog miss — record an empty row so next month's
            # batch doesn't spend credit on the same track again (a
            # retry is a manual decision).
            db.upsert_musicae(
                track_id, {}, raw=json.dumps(item, ensure_ascii=False), imported_at=now
            )
            miss += 1
            continue
        harmony = item.get("harmony") or {}
        rhythm = item.get("rhythm") or {}
        score = item.get("score") or {}
        mood = item.get("mood") or {}
        vector = mood.get("vector")
        db.upsert_musicae(
            track_id,
            {
                "bpm": rhythm.get("bpm"),
                "camelot": harmony.get("camelot"),
                "open_key": harmony.get("open_key"),
                "key_int": harmony.get("key"),
                "mode": harmony.get("mode"),
                "energy": score.get("energy"),
                "danceability": score.get("danceability"),
                "valence": score.get("valence"),
                "genres": json.dumps(item.get("genres") or [], ensure_ascii=False),
                "scores": json.dumps(score, ensure_ascii=False),
                "mood": mood.get("label"),
                "mood_vector": json.dumps(vector, ensure_ascii=False) if vector else None,
            },
            raw=json.dumps(item, ensure_ascii=False),
            imported_at=now,
        )
        imported += 1
    db.commit()
    return {"imported": imported, "miss": miss, "unmatched": unmatched, "bad": bad}


def _spotify_id(item: dict) -> str | None:
    """Supports both shapes: the API response (track.ids.spotify) and
    the Apify actor export (track.track_id / target / url)."""
    track = item.get("track") or {}
    ids = track.get("ids") or {}
    tid = (
        ids.get("spotify")
        or track.get("track_id")
        or item.get("target")
        or item.get("spotify_id")
        or item.get("id")
    )
    if not tid and item.get("url"):
        m = re.search(r"open\.spotify\.com/track/([A-Za-z0-9]{22})", item["url"])
        tid = m.group(1) if m else None
    return tid
