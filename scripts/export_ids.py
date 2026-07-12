"""Extract Spotify track IDs as input for the Apify Musicae actor.

Excludes tracks already in the musicae table, so running this monthly
yields only the tracks to newly analyze that month (a $5/month credit
paces out to ~1,000 tracks).

Usage: uv run python scripts/export_ids.py --limit 1000 > musicae_batch.txt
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
