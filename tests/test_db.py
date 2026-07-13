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


def test_tracks_for_sequence_includes_unclassified_tracks(db):
    # Regression (issue #4): a track inserted outside sync (e.g.
    # playlist-only) that has enrichment but hasn't been through classify
    # must still be in the sequencing pool — bucket/slots come back NULL.
    db.upsert_track(**_track("classified"))
    db.upsert_track(**_track("unclassified"))
    for tid in ("classified", "unclassified"):
        db.store_enrichment(
            tid, "freqblog", {"bpm": 120.0, "camelot": "8A", "energy": 0.7},
            raw="{}", fetched_at="2026-07-13T00:00:00Z",
        )
    db.replace_track_class(
        [("classified", '["house"]', '["peak"]')], "2026-07-13T00:00:00Z"
    )

    rows = {r["spotify_id"]: r for r in db.tracks_for_sequence()}
    assert set(rows) == {"classified", "unclassified"}
    assert rows["classified"]["genre_bucket"] == '["house"]'
    assert rows["unclassified"]["genre_bucket"] is None
    assert rows["unclassified"]["dj_slots"] is None
    assert rows["unclassified"]["bpm"] == 120.0  # enrichment still joined
