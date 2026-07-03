"""Apify Musicae 액터 입력용 Spotify 트랙 ID 추출.

이미 musicae 테이블에 있는 곡은 제외하므로, 매달 실행하면 그달에
새로 분석할 곡만 나온다 (월 $5 크레딧 ≈ 1,000곡 페이스).

사용: uv run python scripts/export_ids.py --limit 1000 > musicae_batch.txt
"""

from __future__ import annotations

import argparse
import sqlite3


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--db", default="data/mixmaster.db")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db)
    rows = conn.execute(
        """SELECT spotify_id FROM tracks
           WHERE is_liked = 1
             AND spotify_id NOT IN (SELECT track_id FROM musicae)
           ORDER BY added_at DESC
           LIMIT ?""",
        (args.limit,),
    ).fetchall()
    for (spotify_id,) in rows:
        print(spotify_id)


if __name__ == "__main__":
    main()
