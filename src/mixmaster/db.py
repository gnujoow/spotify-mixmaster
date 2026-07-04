"""SQLite 저장소.

스키마 버전은 PRAGMA user_version으로 관리한다. enrichment(BPM/키/무드)
컬럼은 Phase 2에서 어댑터 확정 후 별도 테이블로 추가한다.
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
    genres TEXT  -- JSON 배열. NULL이면 아직 미조회.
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
    bpm_alt REAL,          -- half/double-time 보정 BPM (보정 불필요 시 NULL)
    key_int INTEGER,       -- 피치 클래스 0~11
    mode INTEGER,          -- 1=장조, 0=단조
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
    feature_source TEXT,   -- 품질 플래그 (essentia_preview / acousticbrainz / ...)
    isrc_matched INTEGER,  -- 응답 ISRC와 우리 ISRC 일치 여부 (NULL=비교 불가)
    raw TEXT NOT NULL,     -- 원본 응답 보존 (Phase 3 재해석용)
    fetched_at TEXT NOT NULL
);
ALTER TABLE tracks ADD COLUMN enrich_attempts INTEGER NOT NULL DEFAULT 0;
"""

# v3의 UPDATE: 2026-02 변경 후 Dev Mode 앱에는 Spotify가 장르를 항상 빈
# 배열로 반환해서(602/602 실측) 수집돼 있던 값이 전부 쓰레기 []였다.
# NULL로 되돌려 새 소스(Last.fm 태그)가 다시 채우게 한다.
_SCHEMA_V3 = """
CREATE TABLE track_class (
    track_id TEXT PRIMARY KEY REFERENCES tracks(spotify_id) ON DELETE CASCADE,
    genre_bucket TEXT NOT NULL,
    dj_slots TEXT NOT NULL,
    classified_at TEXT NOT NULL
);
UPDATE artists SET genres = NULL
"""

# Musicae DJ 분석 (Apify 액터 일괄 실행 결과를 import-musicae로 적재).
# FreqBlog(enrichment)와 별도 테이블 — 곡 단위 장르와 DJ 점수 9종이 핵심.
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

# 아티스트 국가 (MusicBrainz). NULL=미조회, ''=조회했으나 불명 —
# ''로 기록해야 sync가 매번 재시도하지 않는다.
_SCHEMA_V5 = """
ALTER TABLE artists ADD COLUMN country TEXT
"""

LATEST_SCHEMA_VERSION = 5
_MIGRATIONS = (_SCHEMA_V1, _SCHEMA_V2, _SCHEMA_V3, _SCHEMA_V4, _SCHEMA_V5)


class Database:
    def __init__(self, path: Path | str):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        # timeout 30s: sync 이중 실행 등으로 다른 프로세스가 쓰기 잠금을
        # 쥐고 있을 때 기본 5초는 너무 짧아 바로 "database is locked"로
        # 죽는다 (2026-07-04 Pi 실측)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        # WAL: 쓰기 중에도 읽기가 안 막히고(백필 중 sequence 가능) fsync가
        # 줄어 Pi 스토리지에 유리. 모드는 DB 파일에 영속, synchronous는
        # 연결마다 설정. 주의: DB를 scp로 옮길 땐 먼저
        # `PRAGMA wal_checkpoint(TRUNCATE)` 후 복사 (-wal/-shm 잔여 방지).
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    def _migrate(self) -> None:
        # executescript는 문장마다 자동 커밋되어 중단 시 DB가 어중간한
        # 상태(테이블은 있는데 user_version은 그대로)로 남는다. 명시적
        # 트랜잭션으로 스키마 변경과 버전 갱신을 원자적으로 묶고,
        # BEGIN IMMEDIATE + 버전 재확인으로 동시 실행도 안전하게 한다.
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
        """같은 added_at으로 이미 저장돼 있으면 True. 재좋아요는 added_at이
        바뀌므로 False가 되어 증분 동기화가 놓치지 않는다."""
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
        """전체 동기화에서 더 이상 보이지 않는 곡을 is_liked=0으로 표시."""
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
        """태그 미수집 아티스트의 (id, 이름) — Last.fm은 이름으로 조회한다."""
        rows = self.conn.execute(
            "SELECT spotify_id, name FROM artists WHERE genres IS NULL"
        ).fetchall()
        return [(r["spotify_id"], r["name"]) for r in rows]

    def artists_missing_country(self) -> list[tuple[str, str]]:
        """국가 미조회 아티스트의 (id, 이름) — MusicBrainz는 이름으로 조회."""
        rows = self.conn.execute(
            "SELECT spotify_id, name FROM artists WHERE country IS NULL"
        ).fetchall()
        return [(r["spotify_id"], r["name"]) for r in rows]

    def set_artist_country(self, spotify_id: str, country: str) -> None:
        """국가 기록 — 불명이면 ''로 저장해 무한 재시도를 막는다."""
        self.conn.execute(
            "UPDATE artists SET country = ? WHERE spotify_id = ?",
            (country, spotify_id),
        )

    def set_artist_genres(
        self, spotify_id: str, name: str | None, genres: list[str]
    ) -> None:
        """genres를 저장한다. name이 None이면 기존 이름 유지 (API가 null을
        반환한 아티스트도 빈 배열로 기록해 무한 재시도를 막는다)."""
        self.conn.execute(
            "UPDATE artists SET name = COALESCE(?, name), genres = ? WHERE spotify_id = ?",
            (name, json.dumps(genres, ensure_ascii=False), spotify_id),
        )

    # ---- enrichment ----

    def tracks_pending_enrichment(self, limit: int | None = None) -> list[dict]:
        """보강 대기 중인 곡 + 대표 아티스트 (없으면 NULL — 호출측에서 처리).

        재시도 곡(attempts 높은 순)을 먼저 돌려준다: 어제 202로 큐잉된 곡은
        오늘 준비돼 있을 확률이 높고 수집은 온디맨드 일일 한도를 소비하지
        않으므로, 새 곡(신규 분석 트리거)보다 먼저 걷어야 드립이 실제로
        쌓인다 — attempts 오름차순이면 매일 새 분석만 트리거하다 429로 끊겨
        준비된 결과를 몇 주간 하나도 못 걷는다."""
        sql = """SELECT t.spotify_id, t.name, t.isrc, t.enrich_attempts,
                        a.name AS artist
                 FROM tracks t
                 LEFT JOIN track_artists ta
                        ON ta.track_id = t.spotify_id AND ta.position = 0
                 LEFT JOIN artists a ON a.spotify_id = ta.artist_id
                 WHERE t.is_liked = 1 AND t.enrichment_status = 'pending'
                 ORDER BY t.enrich_attempts DESC, t.added_at DESC"""
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        return [dict(r) for r in self.conn.execute(sql).fetchall()]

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
        """보강 데이터 저장. finalize=False면 데이터만 저장하고 pending을
        유지한다 (서버측 backfill 완료 후 재조회로 갱신하기 위해)."""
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
        """시도 횟수 증가, 한도 도달 시 terminal_status로 전환.

        partial 보강(데이터는 있으나 backfill 대기)은 terminal_status='enriched'
        로 불러 부분 데이터를 그대로 확정한다."""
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

    # ---- Musicae (Apify 일괄 분석) ----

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

    # ---- 분류 (Phase 3) ----

    def tracks_for_classify(self) -> list[dict]:
        """분류 입력: 좋아요 전 곡 + 가진 데이터 전부 (없는 축은 NULL).

        아티스트 태그만 있어도 장르 버킷은 가능하므로 enrichment가 없는
        곡도 포함한다. FreqBlog(e)와 Musicae(m)가 둘 다 있으면 수치는
        FreqBlog 우선(신뢰 축 결정), 결측만 Musicae로 보충한다."""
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
        """분류 결과 전체 교체 — classify는 YAML 규칙에서 항상 재계산되므로
        누적이 아니라 통째로 갈아끼운다 (멱등)."""
        self.conn.execute("DELETE FROM track_class")
        self.conn.executemany(
            """INSERT INTO track_class (track_id, genre_bucket, dj_slots, classified_at)
               VALUES (?, ?, ?, ?)""",
            [(tid, bucket, slots, classified_at) for tid, bucket, slots in rows],
        )
        self.conn.commit()

    # ---- 시퀀싱 (Phase 4) ----

    def tracks_for_sequence(self) -> list[dict]:
        """시퀀싱 입력: 좋아요 곡 + 버킷/슬롯 + 믹싱 축 + 대표 아티스트.

        수치 축은 classify와 동일하게 FreqBlog 우선, 결측만 Musicae 보충.
        key_confidence는 FreqBlog raw에만 있어 raw를 그대로 넘긴다
        (호출측에서 파싱 — 컬럼 추가 마이그레이션보다 싸다)."""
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

    # ---- 현황 ----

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
