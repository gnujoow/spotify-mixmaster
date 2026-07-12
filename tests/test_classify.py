import json

import pytest
import yaml

from mixmaster.classify import UNCLASSIFIED, bucket_for, classify_all, slots_for
from mixmaster.db import Database

RULES = {
    "genre_buckets": {
        "garage": ["uk garage", "bassline"],
        "house": ["house"],
        "k": ["k-pop", "korean", "k-indie"],
        "pop": ["pop", "dance", "electronic"],
    },
    "dj_slots": {
        "opener": {"energy": [0.0, 0.45], "bpm": [60, 118]},
        "peak": {"energy": [0.65, 1.01], "bpm": [118, 132]},
        "closer": {"energy": [0.0, 0.55], "valence": [0.5, 1.01]},
    },
}


# ---- Genre buckets ----

def test_bucket_first_match_wins_in_yaml_order():
    # "funky house" matches house; "k-pop" matches k (listed above pop)
    assert bucket_for(["funky house"], RULES) == "house"
    assert bucket_for(["k-pop"], RULES) == "k"


def test_bucket_word_boundary_match():
    assert bucket_for(["deep house classics"], RULES) == "house"  # contained as a word → matches


def test_bucket_no_partial_word_false_positive():
    # the 'electro' keyword must not match 'electronic', nor 'rap' match 'trap'
    rules = {
        "genre_buckets": {
            "techno_etc": ["techno", "electro"],
            "hiphop": ["rap"],
            "pop": ["electronic"],
        },
        "dj_slots": {},
    }
    assert bucket_for(["electronic"], rules) == "pop"
    assert bucket_for(["trap"], rules) == UNCLASSIFIED
    assert bucket_for(["electro swing"], rules) == "techno_etc"


def test_bucket_falls_back_to_etc():
    assert bucket_for(["free jazz"], RULES) == UNCLASSIFIED
    assert bucket_for([], RULES) == UNCLASSIFIED


def test_bucket_priority_specific_over_broad():
    # even with a "dance" tag alongside "uk garage", garage wins (priority order)
    assert bucket_for(["dance", "uk garage"], RULES) == "garage"


def test_buckets_for_returns_parent_and_child():
    # multiple buckets: a subgenre like 'jackin house' matches its parent (house) too
    from mixmaster.classify import buckets_for

    rules = {
        "genre_buckets": {
            "jackin_house": ["jackin house"],
            "house": ["house"],
            "pop": ["pop"],
        },
        "dj_slots": {},
    }
    assert buckets_for(["jackin house"], rules) == ["jackin_house", "house"]
    assert buckets_for(["synthpop"], rules) == []  # word boundary — pop does not match
    assert buckets_for([], rules) == []


# ---- DJ slots ----

def test_slots_range_match_and_multi_slot():
    track = {"energy": 0.4, "bpm": 100, "valence": 0.7}
    assert slots_for(track, RULES) == ["opener", "closer"]


def test_slots_missing_axis_excludes_slot():
    # valence missing → closer condition can't be evaluated → excluded
    track = {"energy": 0.4, "bpm": 100, "valence": None}
    assert slots_for(track, RULES) == ["opener"]


def test_slots_boundary_is_min_inclusive_max_exclusive():
    assert "peak" in slots_for({"energy": 0.65, "bpm": 118}, RULES)
    assert "peak" not in slots_for({"energy": 0.65, "bpm": 132}, RULES)


def test_slots_or_condition_sets():
    rules = {
        "genre_buckets": {},
        "dj_slots": {
            "peak": [
                {"peak_time": [0.7, 1.01]},                # Musicae score-based
                {"energy": [0.65, 1.01], "bpm": [118, 132]},  # numeric fallback
            ],
            "empty": [{}],  # an empty set must not match
        },
    }
    # track with only a score — matches via the first set
    assert slots_for({"peak_time": 0.8, "energy": None, "bpm": None}, rules) == ["peak"]
    # track without a score — matches via the fallback set
    assert slots_for({"peak_time": None, "energy": 0.7, "bpm": 125}, rules) == ["peak"]
    # neither set satisfied
    assert slots_for({"peak_time": 0.3, "energy": 0.3, "bpm": 100}, rules) == []


# ---- End to end ----

def test_classify_all_writes_track_class(tmp_path):
    db = Database(":memory:")
    db.upsert_track(
        spotify_id="t1", name="S", album=None, album_id=None,
        isrc=None, duration_ms=1, added_at="2026-07-01T00:00:00Z",
    )
    db.upsert_artist_stub("a1", "A1")
    db.set_track_artists("t1", ["a1"])
    db.set_artist_genres("a1", None, ["deep house"])
    db.store_enrichment(
        "t1", "freqblog",
        {"bpm": 124.0, "energy": 0.7, "valence": 0.6, "danceability": 0.8,
         "genre": "dance"},
        raw="{}", fetched_at="2026-07-03T00:00:00Z",
    )

    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(yaml.safe_dump(RULES, allow_unicode=True))

    result = classify_all(db, rules_path)
    assert result["total"] == 1
    # multiple buckets: tag 'deep house' matches house, FreqBlog genre
    # 'dance' matches pop — both match at once, in YAML priority order
    assert result["buckets"] == {"house": 1, "pop": 1}
    assert result["slots"] == {"peak": 1}

    row = db.conn.execute("SELECT * FROM track_class WHERE track_id='t1'").fetchone()
    assert json.loads(row["genre_bucket"]) == ["house", "pop"]
    assert "peak" in json.loads(row["dj_slots"])

    # idempotent: rerunning still leaves exactly 1 row
    classify_all(db, rules_path)
    assert db.conn.execute("SELECT COUNT(*) FROM track_class").fetchone()[0] == 1
    db.close()


def test_classify_covers_tag_only_tracks(tmp_path):
    # even without enrichment, artist tags alone are enough to assign a genre bucket
    db = Database(":memory:")
    db.upsert_track(
        spotify_id="t1", name="S", album=None, album_id=None,
        isrc=None, duration_ms=1, added_at="2026-07-01T00:00:00Z",
    )
    db.upsert_artist_stub("a1", "A1")
    db.set_track_artists("t1", ["a1"])
    db.set_artist_genres("a1", None, ["uk garage"])
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(yaml.safe_dump(RULES, allow_unicode=True))

    result = classify_all(db, rules_path)
    assert result["buckets"] == {"garage": 1}
    assert result["slots"] == {}  # no numeric data, so no slots
    db.close()


def test_musicae_track_genres_beat_artist_tags(tmp_path):
    # artist tags say house, but this track's (a remix) Musicae genre is
    # garage — track-level wins
    db = Database(":memory:")
    db.upsert_track(
        spotify_id="t1", name="S", album=None, album_id=None,
        isrc=None, duration_ms=1, added_at="2026-07-01T00:00:00Z",
    )
    db.upsert_artist_stub("a1", "A1")
    db.set_track_artists("t1", ["a1"])
    db.set_artist_genres("a1", None, ["deep house"])
    db.upsert_musicae(
        "t1",
        {"genres": json.dumps(["uk garage"]),
         "scores": json.dumps({"peak_time": 0.9}), "energy": 0.7, "bpm": 133.0},
        raw="{}", imported_at="2026-07-04T00:00:00Z",
    )
    rules = {
        "genre_buckets": RULES["genre_buckets"],
        "dj_slots": {"peak": {"peak_time": [0.7, 1.01]}},  # use the DJ score as an axis
    }
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(yaml.safe_dump(rules, allow_unicode=True))

    result = classify_all(db, rules_path)
    assert result["buckets"] == {"garage": 1}
    assert result["slots"] == {"peak": 1}  # slot determined via the musicae score axis
    db.close()


def test_freqblog_numbers_win_over_musicae(tmp_path):
    # when the same axis exists in both, FreqBlog (the trusted source) wins
    db = Database(":memory:")
    db.upsert_track(
        spotify_id="t1", name="S", album=None, album_id=None,
        isrc=None, duration_ms=1, added_at="2026-07-01T00:00:00Z",
    )
    db.store_enrichment(
        "t1", "freqblog", {"bpm": 100.0, "energy": 0.3},
        raw="{}", fetched_at="2026-07-03T00:00:00Z",
    )
    db.upsert_musicae(
        "t1", {"bpm": 200.0, "energy": 0.9, "valence": 0.8},
        raw="{}", imported_at="2026-07-04T00:00:00Z",
    )
    rules = {
        "genre_buckets": {"x": []},
        "dj_slots": {
            "slow": {"bpm": [90, 110]},          # freqblog bpm 100 should match
            "bright": {"valence": [0.7, 1.01]},  # axis missing from freqblog is filled in by musicae
        },
    }
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(yaml.safe_dump(rules, allow_unicode=True))

    result = classify_all(db, rules_path)
    assert result["slots"] == {"slow": 1, "bright": 1}
    db.close()


def test_classify_requires_valid_rules(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("just_a_list: [1,2]")
    db = Database(":memory:")
    with pytest.raises(ValueError):
        classify_all(db, bad)
    db.close()
