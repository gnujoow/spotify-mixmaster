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


# ---- 장르 버킷 ----

def test_bucket_first_match_wins_in_yaml_order():
    # "funky house"는 house에, k-pop은 (pop보다 위인) k에
    assert bucket_for(["funky house"], RULES) == "house"
    assert bucket_for(["k-pop"], RULES) == "k"


def test_bucket_word_boundary_match():
    assert bucket_for(["deep house classics"], RULES) == "house"  # 단어로 포함 → 매치


def test_bucket_no_partial_word_false_positive():
    # 'electro' 키워드가 'electronic'에, 'rap'이 'trap'에 걸리면 안 됨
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
    # uk garage 태그가 dance와 함께 있어도 garage가 이긴다 (순서 우선)
    assert bucket_for(["dance", "uk garage"], RULES) == "garage"


# ---- DJ 슬롯 ----

def test_slots_range_match_and_multi_slot():
    track = {"energy": 0.4, "bpm": 100, "valence": 0.7}
    assert slots_for(track, RULES) == ["opener", "closer"]


def test_slots_missing_axis_excludes_slot():
    # valence 결측 → closer 조건 판정 불가 → 제외
    track = {"energy": 0.4, "bpm": 100, "valence": None}
    assert slots_for(track, RULES) == ["opener"]


def test_slots_boundary_is_min_inclusive_max_exclusive():
    assert "peak" in slots_for({"energy": 0.65, "bpm": 118}, RULES)
    assert "peak" not in slots_for({"energy": 0.65, "bpm": 132}, RULES)


# ---- 엔드투엔드 ----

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
    assert result["buckets"] == {"house": 1}  # 아티스트 태그가 genre보다 구체적
    assert result["slots"] == {"peak": 1}

    row = db.conn.execute("SELECT * FROM track_class WHERE track_id='t1'").fetchone()
    assert row["genre_bucket"] == "house"
    assert "peak" in json.loads(row["dj_slots"])

    # 멱등: 재실행해도 1행 유지
    classify_all(db, rules_path)
    assert db.conn.execute("SELECT COUNT(*) FROM track_class").fetchone()[0] == 1
    db.close()


def test_classify_requires_valid_rules(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("just_a_list: [1,2]")
    db = Database(":memory:")
    with pytest.raises(ValueError):
        classify_all(db, bad)
    db.close()
