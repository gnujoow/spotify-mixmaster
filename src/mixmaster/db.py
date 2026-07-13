"""SQLite storage.

Schema version is managed via PRAGMA user_version. The enrichment
(BPM/key/mood) columns were added as a separate table once the adapter
was finalized in Phase 2.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

_SCHEMA_V1 = """
CREATE TABLE tracks (
    spotify_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    album TEXT,
    album_id TEXT,
    isrc TEXT,
    duration_ms INTEGER,
    added_at TEXT NOT NULL,
    is_liked INTEGER NOT NULL DEFAULT 1,
    enrichment_status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE artists (
    spotify_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    genres TEXT  -- JSON array. NULL means not fetched yet.
);
CREATE TABLE track_artists (
    track_id TEXT NOT NULL REFERENCES tracks(spotify_id) ON DELETE CASCADE,
    artist_id TEXT NOT NULL REFERENCES artists(spotify_id),
    position INTEGER NOT NULL,
    PRIMARY KEY (track_id, artist_id)
);
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX idx_tracks_added_at ON tracks(added_at);
CREATE INDEX idx_tracks_enrichment ON tracks(enrichment_status);
"""

_SCHEMA_V2 = """
CREATE TABLE enrichment (
    track_id TEXT PRIMARY KEY REFERENCES tracks(spotify_id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    bpm REAL,
    bpm_alt REAL,          -- half/double-time corrected BPM (NULL if no correction needed)
    key_int INTEGER,       -- pitch class 0-11
    mode INTEGER,          -- 1=major, 0=minor
    key_name TEXT,
    camelot TEXT,
    open_key TEXT,
    energy REAL,
    danceability REAL,
    valence REAL,
    loudness_db REAL,
    mood TEXT,
    mood_vector TEXT,      -- JSON
    genre TEXT,
    feature_source TEXT,   -- quality flag (essentia_preview / acousticbrainz / ...)
    isrc_matched INTEGER,  -- whether the response ISRC matches ours (NULL=not comparable)
    raw TEXT NOT NULL,     -- preserves the raw response (for reinterpretation in Phase 3)
    fetched_at TEXT NOT NULL
);
ALTER TABLE tracks ADD COLUMN enrich_attempts INTEGER NOT NULL DEFAULT 0;
"""

# The UPDATE in v3: after the 2026-02 change, Spotify always returns an
# empty array for genres on Dev Mode apps (confirmed 602/602), so every
# value we'd already collected was garbage []. Reset to NULL so the new
# source (Last.fm tags) can repopulate it.
_SCHEMA_V3 = """
CREATE TABLE track_class (
    track_id TEXT PRIMARY KEY REFERENCES tracks(spotify_id) ON DELETE CASCADE,
    genre_bucket TEXT NOT NULL,
    dj_slots TEXT NOT NULL,
    classified_at TEXT NOT NULL
);
UPDATE artists SET genres = NULL
"""

# Musicae DJ analysis (loaded via import-musicae from a batch Apify actor
# run). A separate table from FreqBlog (enrichment) — the key value is
# per-track genre and the 9 DJ scores.
_SCHEMA_V4 = """
CREATE TABLE musicae (
    track_id TEXT PRIMARY KEY REFERENCES tracks(spotify_id) ON DELETE CASCADE,
    bpm REAL,
    camelot TEXT,
    open_key TEXT,
    key_int INTEGER,
    mode TEXT,
    energy REAL,
    danceability REAL,
    valence REAL,
    genres TEXT,
    scores TEXT,
    mood TEXT,
    mood_vector TEXT,
    raw TEXT NOT NULL,
    imported_at TEXT NOT NULL
)
"""

# Artist country (MusicBrainz). NULL=not looked up, ''=looked up but
# unknown — recording '' keeps sync from retrying every time.
_SCHEMA_V5 = """
ALTER TABLE artists ADD COLUMN country TEXT
"""

LATEST_SCHEMA_VERSION = 5
_MIGRATIONS = (_SCHEMA_V1, _SCHEMA_V2, _SCHEMA_V3, _SCHEMA_V4, _SCHEMA_V5)


class Database:
    def __init__(self, path: Path | str):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        # timeout 30s: when another process (e.g. a duplicate sync run) is
        # holding the write lock, the default 5s is too short and fails
        # immediately with "database is locked" (observed on Pi, 2026-07-04)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        # WAL: reads aren't blocked during writes (sequence can run during
        # a backfill), and fewer fsyncs are friendlier to Pi storage.
        # The mode persists in the DB file; synchronous is set per
        # connection. Note: before copying the DB with scp, always run
        # `PRAGMA wal_checkpoint(TRUNCATE)` first and copy only the .db
        # file (to avoid leftover -wal/-shm files).
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    def _migrate(self) -> None:
        # executescript auto-commits after every statement, so an
        # interruption can leave the DB half-migrated (tables created but
        # user_version unchanged). Wrap the schema change and version
        # bump in an explicit transaction to make them atomic, and use
        # BEGIN IMMEDIATE + a version recheck to stay safe under
        # concurrent execution.
        for target, script in enumerate(_MIGRATIONS, start=1):
            if self.conn.execute("PRAGMA user_version").fetchone()[0] >= target:
                continue
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                if self.conn.execute("PRAGMA user_version").fetchone()[0] < target:
                    for stmt in script.split(";"):
                        if stmt.strip():
                            self.conn.execute(stmt)
                    self.conn.execute(f"PRAGMA user_version = {target}")
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise

    # ---- tracks ----

    def track_exists(self, spotify_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM tracks WHERE spotify_id = ?", (spotify_id,)
        ).fetchone()
        return row is not None

    def has_track_version(self, spotify_id: str, added_at: str) -> bool:
        """True if a track with the same added_at is already stored.
        Re-liking a track changes added_at, so this returns False and
        incremental sync won't miss it."""
        row = self.conn.execute(
            "SELECT 1 FROM tracks WHERE spotify_id = ? AND added_at = ? AND is_liked = 1",
            (spotify_id, added_at),
        ).fetchone()
        return row is not None

    def upsert_track(
        self,
        *,
        spotify_id: str,
        name: str,
        album: str | None,
        album_id: str | None,
        isrc: str | None,
        duration_ms: int | None,
        added_at: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO tracks
                   (spotify_id, name, album, album_id, isrc, duration_ms, added_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(spotify_id) DO UPDATE SET
                   name = excluded.name,
                   album = excluded.album,
                   album_id = excluded.album_id,
                   isrc = excluded.isrc,
                   duration_ms = excluded.duration_ms,
                   added_at = excluded.added_at,
                   is_liked = 1""",
            (spotify_id, name, album, album_id, isrc, duration_ms, added_at),
        )

    def mark_unliked_except(self, seen_ids: set[str]) -> int:
        """Mark tracks no longer seen in a full sync as is_liked=0."""
        self.conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS seen_ids (id TEXT PRIMARY KEY)"
        )
        self.conn.execute("DELETE FROM seen_ids")
        self.conn.executemany(
            "INSERT INTO seen_ids (id) VALUES (?)", [(i,) for i in seen_ids]
        )
        cur = self.conn.execute(
            """UPDATE tracks SET is_liked = 0
               WHERE is_liked = 1 AND spotify_id NOT IN (SELECT id FROM seen_ids)"""
        )
        self.conn.execute("DROP TABLE seen_ids")
        self.conn.commit()
        return cur.rowcount

    # ---- artists ----

    def upsert_artist_stub(self, spotify_id: str, name: str) -> None:
        self.conn.execute(
            """INSERT INTO artists (spotify_id, name) VALUES (?, ?)
               ON CONFLICT(spotify_id) DO UPDATE SET name = excluded.name""",
            (spotify_id, name),
        )

    def set_track_artists(self, track_id: str, artist_ids: list[str]) -> None:
        self.conn.execute(
            "DELETE FROM track_artists WHERE track_id = ?", (track_id,)
        )
        self.conn.executemany(
            "INSERT INTO track_artists (track_id, artist_id, position) VALUES (?, ?, ?)",
            [(track_id, a, i) for i, a in enumerate(artist_ids)],
        )

    def artist_ids_missing_genres(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT spotify_id FROM artists WHERE genres IS NULL"
        ).fetchall()
        return [r["spotify_id"] for r in rows]

    def artists_missing_tags(self) -> list[tuple[str, str]]:
        """(id, name) pairs for artists still missing tags — Last.fm looks them up by name."""
        rows = self.conn.execute(
            "SELECT spotify_id, name FROM artists WHERE genres IS NULL"
        ).fetchall()
        return [(r["spotify_id"], r["name"]) for r in rows]

    def artists_missing_country(self) -> list[tuple[str, str]]:
        """(id, name) pairs for artists still missing country — MusicBrainz looks them up by name."""
        rows = self.conn.execute(
            "SELECT spotify_id, name FROM artists WHERE country IS NULL"
        ).fetchall()
        return [(r["spotify_id"], r["name"]) for r in rows]

    def set_artist_country(self, spotify_id: str, country: str) -> None:
        """Record country — store '' for unknown to avoid endless retries."""
        self.conn.execute(
            "UPDATE artists SET country = ? WHERE spotify_id = ?",
            (country, spotify_id),
        )

    def set_artist_genres(
        self, spotify_id: str, name: str | None, genres: list[str]
    ) -> None:
        """Store genres. If name is None, keep the existing name (artists
        for which the API returns null are still recorded with an empty
        array to avoid endless retries)."""
        self.conn.execute(
            "UPDATE artists SET name = COALESCE(?, name), genres = ? WHERE spotify_id = ?",
            (name, json.dumps(genres, ensure_ascii=False), spotify_id),
        )

    # ---- enrichment ----

    def tracks_pending_enrichment(
        self,
        limit: int | None = None,
        track_ids: list[str] | None = None,
    ) -> list[dict]:
        """Tracks pending enrichment + primary artist (NULL if none —
        handled by the caller). track_ids restricts the queue to those
        tracks (used by enrich --from-playlist to target a playlist
        instead of the whole backlog).

        Returns retry tracks first (highest attempts first): a track
        queued with a 202 yesterday is likely ready today, and collecting
        it doesn't consume the on-demand daily quota, so it needs to be
        picked up before new tracks (which trigger fresh analysis) for
        the drip-feed to actually accumulate results — ordering by
        attempts ascending would mean every day triggers only new
        analyses until hitting 429, never collecting ready results for
        weeks."""
        where = "t.is_liked = 1 AND t.enrichment_status = 'pending'"
        params: list = []
        if track_ids is not None:
            if not track_ids:
                return []
            where += f" AND t.spotify_id IN ({', '.join('?' for _ in track_ids)})"
            params = list(track_ids)
        sql = f"""SELECT t.spotify_id, t.name, t.isrc, t.enrich_attempts,
                        a.name AS artist
                 FROM tracks t
                 LEFT JOIN track_artists ta
                        ON ta.track_id = t.spotify_id AND ta.position = 0
                 LEFT JOIN artists a ON a.spotify_id = ta.artist_id
                 WHERE {where}
                 ORDER BY t.enrich_attempts DESC, t.added_at DESC"""
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def store_enrichment(
        self,
        track_id: str,
        source: str,
        fields: dict,
        raw: str,
        fetched_at: str,
        *,
        finalize: bool = True,
    ) -> None:
        """Store enrichment data. If finalize=False, only the data is
        saved and the status stays pending (so it can be refreshed by a
        later re-fetch once the server-side backfill completes)."""
        cols = (
            "bpm", "bpm_alt", "key_int", "mode", "key_name", "camelot", "open_key",
            "energy", "danceability", "valence", "loudness_db",
            "mood", "mood_vector", "genre", "feature_source", "isrc_matched",
        )
        values = [track_id, source] + [fields.get(c) for c in cols] + [raw, fetched_at]
        placeholders = ", ".join("?" for _ in values)
        self.conn.execute(
            f"""INSERT OR REPLACE INTO enrichment
                    (track_id, source, {', '.join(cols)}, raw, fetched_at)
                VALUES ({placeholders})""",
            values,
        )
        if finalize:
            self.conn.execute(
                "UPDATE tracks SET enrichment_status = 'enriched', enrich_attempts = 0 "
                "WHERE spotify_id = ?",
                (track_id,),
            )

    def bump_enrich_attempt(
        self, track_id: str, max_attempts: int, terminal_status: str = "failed"
    ) -> None:
        """Increment the attempt count, switching to terminal_status once
        the limit is reached.

        For partial enrichment (data exists but is awaiting backfill),
        call with terminal_status='enriched' to finalize the partial
        data as-is."""
        self.conn.execute(
            "UPDATE tracks SET enrich_attempts = enrich_attempts + 1 WHERE spotify_id = ?",
            (track_id,),
        )
        self.conn.execute(
            """UPDATE tracks SET enrichment_status = ?
               WHERE spotify_id = ? AND enrich_attempts >= ?""",
            (terminal_status, track_id, max_attempts),
        )

    def mark_enrichment_failed(self, track_id: str) -> None:
        self.conn.execute(
            "UPDATE tracks SET enrichment_status = 'failed' WHERE spotify_id = ?",
            (track_id,),
        )

    # ---- Musicae (Apify batch analysis) ----

    def upsert_musicae(self, track_id: str, fields: dict, raw: str, imported_at: str) -> None:
        cols = (
            "bpm", "camelot", "open_key", "key_int", "mode",
            "energy", "danceability", "valence",
            "genres", "scores", "mood", "mood_vector",
        )
        values = [track_id] + [fields.get(c) for c in cols] + [raw, imported_at]
        placeholders = ", ".join("?" for _ in values)
        self.conn.execute(
            f"""INSERT OR REPLACE INTO musicae
                    (track_id, {', '.join(cols)}, raw, imported_at)
                VALUES ({placeholders})""",
            values,
        )

    def liked_track_ids(self) -> set[str]:
        rows = self.conn.execute(
            "SELECT spotify_id FROM tracks WHERE is_liked = 1"
        ).fetchall()
        return {r["spotify_id"] for r in rows}

    # ---- Classification (Phase 3) ----

    def tracks_for_classify(self) -> list[dict]:
        """Classification input: all liked tracks + whatever data exists
        (axes with no data are NULL).

        Tracks without enrichment are included too, since artist tags
        alone are enough to determine a genre bucket. When both FreqBlog
        (e) and Musicae (m) are present, numeric values prefer FreqBlog
        (the trusted axis), with Musicae only filling in gaps."""
        rows = self.conn.execute(
            """SELECT t.spotify_id, e.bpm, e.energy, e.valence, e.danceability, e.genre,
                      m.bpm AS m_bpm, m.energy AS m_energy, m.valence AS m_valence,
                      m.danceability AS m_danceability,
                      m.genres AS musicae_genres, m.scores AS musicae_scores
               FROM tracks t
               LEFT JOIN enrichment e ON e.track_id = t.spotify_id
               LEFT JOIN musicae m ON m.track_id = t.spotify_id
               WHERE t.is_liked = 1"""
        ).fetchall()
        tag_rows = self.conn.execute(
            """SELECT ta.track_id, a.genres FROM track_artists ta
               JOIN artists a ON a.spotify_id = ta.artist_id
               WHERE a.genres IS NOT NULL"""
        ).fetchall()
        tags_by_track: dict[str, list[str]] = {}
        for r in tag_rows:
            tags_by_track.setdefault(r["track_id"], []).extend(json.loads(r["genres"]))
        return [
            {**dict(r), "tags": tags_by_track.get(r["spotify_id"], [])} for r in rows
        ]

    def replace_track_class(
        self, rows: list[tuple[str, str, str]], classified_at: str
    ) -> None:
        """Replace the entire classification result — since classify
        always recomputes from the YAML rules, this does a full swap
        rather than an accumulation (idempotent)."""
        self.conn.execute("DELETE FROM track_class")
        self.conn.executemany(
            """INSERT INTO track_class (track_id, genre_bucket, dj_slots, classified_at)
               VALUES (?, ?, ?, ?)""",
            [(tid, bucket, slots, classified_at) for tid, bucket, slots in rows],
        )
        self.conn.commit()

    # ---- Sequencing (Phase 4) ----

    def tracks_for_sequence(self) -> list[dict]:
        """Sequencing input: liked tracks + bucket/slots + mixing axes +
        primary artist.

        Numeric axes follow the same rule as classify: FreqBlog first,
        with Musicae filling in gaps. key_confidence only exists in the
        FreqBlog raw payload, so raw is passed through as-is (parsed by
        the caller — cheaper than a migration to add a column)."""
        rows = self.conn.execute(
            """SELECT t.spotify_id, t.name, t.duration_ms, t.isrc,
                      a.name AS artist, a.country AS artist_country,
                      tc.genre_bucket, tc.dj_slots,
                      COALESCE(e.bpm, m.bpm) AS bpm,
                      COALESCE(e.camelot, m.camelot) AS camelot,
                      COALESCE(e.energy, m.energy) AS energy,
                      e.raw AS freqblog_raw, e.genre AS freqblog_genre,
                      m.scores AS musicae_scores, m.genres AS musicae_genres,
                      m.raw AS musicae_raw
               FROM tracks t
               JOIN track_class tc ON tc.track_id = t.spotify_id
               LEFT JOIN enrichment e ON e.track_id = t.spotify_id
               LEFT JOIN musicae m ON m.track_id = t.spotify_id
               LEFT JOIN track_artists ta
                      ON ta.track_id = t.spotify_id AND ta.position = 0
               LEFT JOIN artists a ON a.spotify_id = ta.artist_id
               WHERE t.is_liked = 1"""
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- meta ----

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            """INSERT INTO meta (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, value),
        )
        self.conn.commit()

    # ---- Stats ----

    def stats(self) -> dict:
        def one(sql: str) -> int:
            return self.conn.execute(sql).fetchone()[0]

        return {
            "liked_tracks": one("SELECT COUNT(*) FROM tracks WHERE is_liked = 1"),
            "unliked_tracks": one("SELECT COUNT(*) FROM tracks WHERE is_liked = 0"),
            "artists": one("SELECT COUNT(*) FROM artists"),
            "artists_with_genres": one(
                "SELECT COUNT(*) FROM artists WHERE genres IS NOT NULL"
            ),
            "enrichment_pending": one(
                "SELECT COUNT(*) FROM tracks WHERE is_liked = 1 AND enrichment_status = 'pending'"
            ),
            "enriched": one(
                "SELECT COUNT(*) FROM tracks WHERE is_liked = 1 AND enrichment_status = 'enriched'"
            ),
            "enrichment_failed": one(
                "SELECT COUNT(*) FROM tracks WHERE is_liked = 1 AND enrichment_status = 'failed'"
            ),
            "classified": one("SELECT COUNT(*) FROM track_class"),
            "musicae": one("SELECT COUNT(*) FROM musicae"),
        }
