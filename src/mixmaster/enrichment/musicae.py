"""Musicae DJ Track Audio Analyzer (Apify 액터) 결과 임포트.

액터에 Spotify ID를 붙여넣어 일괄 실행한 뒤 JSON으로 내보낸 파일을
DB의 musicae 테이블에 적재한다. 온라인 API가 아니라 파일 기반 —
무료 크레딧(월 $5 ≈ 1,000곡) 안에서 월 1회 배치로 쓰는 프리미엄 레이어.
응답 스키마는 docs/api-responses.md 2절과 동일 (track/rhythm/harmony/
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
    if isinstance(data, dict):  # {"items": [...]} 래핑 형태 대비
        data = data.get("items") or data.get("results") or []
    if not isinstance(data, list):
        raise ValueError(f"JSON 배열이 필요합니다: {path}")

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
            unmatched += 1  # 좋아요 목록에 없는 곡 (해제됐거나 잘못된 ID)
            continue
        if item.get("success") is False:
            # Musicae 카탈로그 미스 — 빈 행으로 기록해 다음 달 배치가
            # 같은 곡에 크레딧을 다시 쓰지 않게 한다 (재시도는 수동 결정).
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
    """API 응답(track.ids.spotify)과 Apify 액터 내보내기(track.track_id /
    target / url) 두 형태를 모두 지원한다."""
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
