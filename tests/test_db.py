import json

import pytest

from mixmaster.db import LATEST_SCHEMA_VERSION, Database


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


def _track(spotify_id="t1", added_at="2026-07-01T00:00:00Z", **over):
    base = dict(
        spotify_id=spotify_id,
        name="Song",
        album="Album",
        album_id="al1",
        isrc="KRA012345678",
        duration_ms=200_000,
        added_at=added_at,
    )
    base.update(over)
    return base


def test_upsert_track_is_idempotent(db):
    db.upsert_track(**_track())
    db.upsert_track(**_track())
    assert db.stats()["liked_tracks"] == 1


def test_has_track_version_detects_added_at_change(db):
    db.upsert_track(**_track(added_at="2026-07-01T00:00:00Z"))
    assert db.has_track_version("t1", "2026-07-01T00:00:00Z")
    assert not db.has_track_version("t1", "2026-07-02T00:00:00Z")


def test_upsert_reliked_track_restores_is_liked(db):
    db.upsert_track(**_track())
    db.mark_unliked_except(set())
    assert db.stats()["liked_tracks"] == 0
    db.upsert_track(**_track(added_at="2026-07-02T00:00:00Z"))
    assert db.stats()["liked_tracks"] == 1


def test_mark_unliked_except(db):
    db.upsert_track(**_track(spotify_id="t1"))
    db.upsert_track(**_track(spotify_id="t2"))
    removed = db.mark_unliked_except({"t1"})
    assert removed == 1
    assert db.stats()["liked_tracks"] == 1
    assert db.stats()["unliked_tracks"] == 1


def test_artist_genre_lifecycle(db):
    db.upsert_artist_stub("a1", "Artist One")
    db.upsert_artist_stub("a2", "Artist Two")
    assert set(db.artist_ids_missing_genres()) == {"a1", "a2"}

    db.set_artist_genres("a1", "Artist One", ["k-indie", "korean r&b"])
    db.set_artist_genres("a2", None, [])  # when the API returns null
    assert db.artist_ids_missing_genres() == []

    row = db.conn.execute(
        "SELECT name, genres FROM artists WHERE spotify_id = 'a1'"
    ).fetchone()
    assert json.loads(row["genres"]) == ["k-indie", "korean r&b"]
    row2 = db.conn.execute(
        "SELECT name FROM artists WHERE spotify_id = 'a2'"
    ).fetchone()
    assert row2["name"] == "Artist Two"  # name=None keeps the existing name


def test_set_track_artists_replaces(db):
    db.upsert_track(**_track())
    db.upsert_artist_stub("a1", "A1")
    db.upsert_artist_stub("a2", "A2")
    db.set_track_artists("t1", ["a1", "a2"])
    db.set_track_artists("t1", ["a2"])
    rows = db.conn.execute(
        "SELECT artist_id, position FROM track_artists WHERE track_id = 't1'"
    ).fetchall()
    assert [(r["artist_id"], r["position"]) for r in rows] == [("a2", 0)]


def test_migration_reaches_latest_version(db):
    version = db.conn.execute("PRAGMA user_version").fetchone()[0]
    assert version == LATEST_SCHEMA_VERSION


def test_store_enrichment_commits_internally(tmp_path):
    # Regression (issue #3): an external script calling store_enrichment
    # without an explicit db.conn.commit() must not lose the data — each
    # row cost a quota'd API request.
    path = tmp_path / "commit.db"
    db = Database(path)
    db.upsert_track(**_track())
    db.store_enrichment(
        "t1", "freqblog", {"bpm": 128.0, "camelot": "8A", "energy": 0.8},
        raw="{}", fetched_at="2026-07-13T00:00:00Z",
    )
    db.close()  # no explicit commit — close rolls back any open transaction

    reopened = Database(path)
    row = reopened.conn.execute(
        "SELECT bpm FROM enrichment WHERE track_id = 't1'"
    ).fetchone()
    assert row is not None and row["bpm"] == 128.0
    status = reopened.conn.execute(
        "SELECT enrichment_status FROM tracks WHERE spotify_id = 't1'"
    ).fetchone()
    assert status["enrichment_status"] == "enriched"
    reopened.close()


def test_store_enrichment_partial_commits_internally(tmp_path):
    path = tmp_path / "commit-partial.db"
    db = Database(path)
    db.upsert_track(**_track())
    db.store_enrichment(
        "t1", "freqblog", {"bpm": 100.0}, raw="{}",
        fetched_at="2026-07-13T00:00:00Z", finalize=False,
    )
    db.close()

    reopened = Database(path)
    row = reopened.conn.execute(
        "SELECT bpm FROM enrichment WHERE track_id = 't1'"
    ).fetchone()
    assert row is not None and row["bpm"] == 100.0
    status = reopened.conn.execute(
        "SELECT enrichment_status FROM tracks WHERE spotify_id = 't1'"
    ).fetchone()
    assert status["enrichment_status"] == "pending"  # finalize=False stays pending
    reopened.close()
