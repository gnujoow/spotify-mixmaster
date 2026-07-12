import json

import pytest

from mixmaster.db import Database
from mixmaster.enrichment.musicae import import_file

SAMPLE_ITEM = {
    "track": {
        "ids": {"spotify": "t1", "isrc": "DGA0Q2315985"},
        "name": "Bringing Me Joy - Hutcher Remix",
    },
    "rhythm": {"bpm": 130.074, "time_signature": "4/4"},
    "harmony": {"key": 11, "mode": "minor", "camelot": "10A", "open_key": "3m"},
    "score": {
        "energy": 0.855, "danceability": 0.792, "valence": 0.915,
        "warmup": 0.248, "peak_time": 0.836, "blendability": 0.436,
    },
    "mood": {"label": "energetic", "vector": {"happy": 0.915, "party": 0.677}},
    "genres": ["uk garage", "bassline"],
}


@pytest.fixture
def db():
    d = Database(":memory:")
    d.upsert_track(
        spotify_id="t1", name="S", album=None, album_id=None,
        isrc=None, duration_ms=1, added_at="2026-07-01T00:00:00Z",
    )
    d.commit()
    yield d
    d.close()


# Apify actor export shape — track is flattened with a track_ prefix and the ID is in target
ACTOR_ITEM = {
    "target": "t1",
    "url": "https://open.spotify.com/track/t1",
    "success": True,
    "track": {"track_id": "t1", "track_isrc": "DGA0Q2315985", "track_name": "S"},
    "rhythm": {"bpm": 130.074},
    "harmony": {"key": 11, "mode": "minor", "camelot": "10A", "open_key": "3m"},
    "score": {"energy": 0.855, "danceability": 0.792, "peak_time": 0.836},
    "mood": {"label": "energetic", "vector": {"happy": 0.915}},
    "genres": ["uk garage", "bassline"],
}

ACTOR_MISS = {
    "target": "t1",
    "success": False,
    "error": "",
    "harmony": None,
    "score": None,
    "genres": [],
}


def test_import_maps_fields(db, tmp_path):
    f = tmp_path / "export.json"
    f.write_text(json.dumps([SAMPLE_ITEM]))
    result = import_file(db, f)
    assert result == {"imported": 1, "miss": 0, "unmatched": 0, "bad": 0}

    row = db.conn.execute("SELECT * FROM musicae WHERE track_id='t1'").fetchone()
    assert row["bpm"] == 130.074
    assert row["camelot"] == "10A"
    assert json.loads(row["genres"]) == ["uk garage", "bassline"]
    assert json.loads(row["scores"])["peak_time"] == 0.836
    assert row["mood"] == "energetic"
    assert db.stats()["musicae"] == 1


def test_import_skips_unknown_tracks_and_bad_items(db, tmp_path):
    stranger = {**SAMPLE_ITEM, "track": {"ids": {"spotify": "not-liked"}}}
    f = tmp_path / "export.json"
    f.write_text(json.dumps([SAMPLE_ITEM, stranger, "garbage", {}]))
    result = import_file(db, f)
    assert result == {"imported": 1, "miss": 0, "unmatched": 1, "bad": 2}


def test_import_actor_export_shape(db, tmp_path):
    f = tmp_path / "export.json"
    f.write_text(json.dumps([ACTOR_ITEM]))
    result = import_file(db, f)
    assert result["imported"] == 1
    row = db.conn.execute("SELECT * FROM musicae WHERE track_id='t1'").fetchone()
    assert row["camelot"] == "10A"
    assert json.loads(row["genres"]) == ["uk garage", "bassline"]
    assert json.loads(row["scores"])["peak_time"] == 0.836


def test_import_records_catalog_miss_to_avoid_recharge(db, tmp_path):
    f = tmp_path / "export.json"
    f.write_text(json.dumps([ACTOR_MISS]))
    result = import_file(db, f)
    assert result["miss"] == 1
    # an empty row is recorded so export_ids excludes it from the next batch
    row = db.conn.execute("SELECT * FROM musicae WHERE track_id='t1'").fetchone()
    assert row["genres"] is None
    ids = db.conn.execute(
        """SELECT spotify_id FROM tracks WHERE is_liked = 1
           AND spotify_id NOT IN (SELECT track_id FROM musicae)"""
    ).fetchall()
    assert ids == []


def test_import_accepts_items_wrapper(db, tmp_path):
    f = tmp_path / "export.json"
    f.write_text(json.dumps({"items": [SAMPLE_ITEM]}))
    assert import_file(db, f)["imported"] == 1


def test_import_is_idempotent(db, tmp_path):
    f = tmp_path / "export.json"
    f.write_text(json.dumps([SAMPLE_ITEM]))
    import_file(db, f)
    import_file(db, f)  # INSERT OR REPLACE — safe to run more than once
    assert db.stats()["musicae"] == 1
