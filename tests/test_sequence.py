import random

import pytest
import yaml

from mixmaster.sequence import (
    SeqTrack,
    SequenceError,
    bpm_delta_pct,
    build_pool,
    camelot_move,
    camelot_score,
    curve_target,
    is_boost,
    load_rules,
    move_name,
    sequence_tracks,
    transition_cost,
)

RULES = {
    "set": {"minutes": 90, "curve": "classic"},
    "curves": {
        "classic": [[0.0, 0.45], [0.66, 0.95], [1.0, 0.55]],
        "flat": [[0.0, 0.75], [1.0, 0.75]],
    },
    "pool": {"slots": [], "buckets": [], "require_mixing_axes": True},
    "transitions": {
        "camelot": {
            "scores": {
                "same": 1.0, "up1": 0.9, "down1": 0.9, "relative": 0.85,
                "diagonal": 0.7, "boost2": 0.55, "drop2": 0.45,
                "boost7": 0.4, "parallel": 0.3, "mediant": 0.15,
            },
            "min_score": 0.4,
            "confidence_floor": 0.5,
        },
        "bpm": {"seamless_pct": 2, "max_pct": 6, "allow_half_double": True},
        "era": {"window_years": 3, "cap_years": 15},
    },
    "constraints": {
        "max_artist_run": 3, "artist_min_gap": 0,
        "max_boost_moves": 4, "max_same_key_run": 0,
        "vocal_risk_threshold": 0.6,
    },
    "bucket_affinity": {
        "groups": {"house": ["garage"], "garage": ["house"]},
        "adjacent_penalty": 0.1,
        "other_penalty": 0.35,
    },
    "weights": {
        "key": 0.4, "bpm": 0.25, "energy_continuity": 0.1, "genre": 0.35,
        "era": 0.2, "blendability": 0.1, "vocal_overlap": 0.1, "curve": 0.6,
    },
    "search": {"beam_width": 20, "expand_per_beam": 6, "jitter": 0.0},
}


def track(id="t", camelot="8A", bpm=120.0, energy=0.7, artist="a",
          bucket="house", **kw):
    defaults = dict(
        name=id, slots=["peak"], duration_ms=240_000,
        key_confidence=None, vocal_risk=None, blendability=None,
        genres=frozenset(),
    )
    defaults.update(kw)
    buckets = defaults.pop("buckets", [bucket])
    return SeqTrack(id=id, camelot=camelot, bpm=bpm, energy=energy,
                    artist=artist, buckets=buckets, **defaults)


# ---- Camelot moves ----

def test_camelot_move_wraps_around_wheel():
    assert camelot_move(track(camelot="12A"), track(camelot="1A")) == (1, False)
    assert camelot_move(track(camelot="1A"), track(camelot="12A")) == (-1, False)


def test_move_names_basic():
    assert move_name("A", 0, False) == "same"
    assert move_name("A", 1, False) == "up1"
    assert move_name("A", -1, False) == "down1"
    assert move_name("A", 0, True) == "relative"
    assert move_name("A", 2, False) == "boost2"
    assert move_name("A", -2, False) == "drop2"


def test_boost7_is_normalized_minus5():
    # 2A→9A = +7, normalizes to -5
    d, flip = camelot_move(track(camelot="2A"), track(camelot="9A"))
    assert (d, flip) == (-5, False)
    assert move_name("A", d, flip) == "boost7"
    assert is_boost(track(camelot="2A"), track(camelot="9A"))


def test_diagonal_is_directional():
    # diagonal only applies B→A at +1, and A→B at -1
    assert move_name("B", 1, True) == "diagonal"   # 5B→6A
    assert move_name("A", -1, True) == "diagonal"  # 9A→8B
    assert move_name("A", 1, True) is None         # 8A→9B is not compatible
    assert move_name("B", -1, True) is None


def test_parallel_is_directional():
    assert move_name("A", 3, True) == "parallel"   # 5A→8B (same root note)
    assert move_name("B", -3, True) == "parallel"  # 8B→5A
    assert move_name("A", -3, True) is None


def test_tritone_clash_scores_zero():
    a, b = track(camelot="8A"), track(camelot="2A")  # +6 tritone
    assert camelot_score(a, b, RULES["transitions"]["camelot"]) == 0.0


# ---- BPM ----

def test_bpm_half_double_matching():
    a, b = track(bpm=87.0), track(bpm=174.0)
    assert bpm_delta_pct(a, b, allow_half_double=True) == 0.0
    assert bpm_delta_pct(a, b, allow_half_double=False) == pytest.approx(100.0)


def test_transition_forbidden_beyond_max_pct():
    a, b = track(camelot="8A", bpm=120), track(camelot="8A", bpm=128)  # +6.7%
    assert transition_cost(a, b, RULES) is None


def test_transition_seamless_bpm_costs_nothing():
    a = track(camelot="8A", bpm=120, energy=0.7)
    b = track(id="b", camelot="8A", bpm=121, energy=0.7)  # same key, +0.8%
    c = transition_cost(a, b, RULES)
    # only the neutral blendability (0.3) + neutral genre (0.5) + neutral era (0.5) contribute
    assert c == pytest.approx(0.1 * 0.3 + 0.35 * 0.5 + 0.2 * 0.5)


# ---- min_score hard cut and the confidence relaxation ----

def test_min_score_hard_cut():
    a, b = track(camelot="8A"), track(camelot="12A")  # +4 mediant = 0.15 < 0.4
    assert transition_cost(a, b, RULES) is None


def test_low_confidence_relaxes_hard_cut():
    a = track(camelot="8A", key_confidence=0.3)
    b = track(id="b", camelot="12A")
    c = transition_cost(a, b, RULES)
    assert c is not None
    # key cost is capped at a neutral ceiling of 0.5
    assert c <= 0.4 * 0.5 + 0.25 * 1 + 0.1 * 1 + 0.35 * 0.5 + 0.2 * 0.5 \
        + 0.1 * 0.3 + 0.1


# ---- vocal / bucket ----

def test_vocal_overlap_penalty_needs_both_risky():
    a = track(vocal_risk=0.8)
    b = track(id="b", vocal_risk=0.8)
    safe = track(id="c", vocal_risk=0.2)
    assert transition_cost(a, b, RULES) > transition_cost(a, safe, RULES)


def test_bucket_affinity_tiers():
    house = track(bucket="house")
    garage = track(id="g", bucket="garage")
    jazz = track(id="j", bucket="jazz")
    same = transition_cost(house, track(id="h2"), RULES)
    adjacent = transition_cost(house, garage, RULES)
    other = transition_cost(house, jazz, RULES)
    assert same < adjacent < other
    assert adjacent - same == pytest.approx(0.1)
    assert other - same == pytest.approx(0.35)


def test_shared_parent_bucket_costs_nothing():
    # multi-bucket case: jackin_house and deep_house sharing the parent bucket house is free
    a = track(buckets=["jackin_house", "house"])
    b = track(id="b", buckets=["deep_house", "house"])
    c = track(id="c", buckets=["jazz"])
    assert transition_cost(a, b, RULES) < transition_cost(a, c, RULES)
    assert transition_cost(a, b, RULES) == transition_cost(
        track(bucket="house"), track(id="h2", bucket="house"), RULES
    )


# ---- per-track genre ----

def test_genre_distance_overlap_coefficient():
    from mixmaster.sequence import genre_distance

    a = track(genres=frozenset({"jazz house"}))
    b = track(id="b", genres=frozenset(
        {"funky house", "disco house", "nu disco", "jazz house"}))
    assert genre_distance(a, b) == 0.0  # the smaller set is fully covered — they fit
    c = track(id="c", genres=frozenset({"chicago house", "acid house"}))
    assert genre_distance(a, c) == 1.0  # no overlap
    half = track(id="d", genres=frozenset({"jazz house", "acid house"}))
    assert genre_distance(c, half) == pytest.approx(0.5)


def test_genre_distance_neutral_when_missing():
    from mixmaster.sequence import genre_distance

    assert genre_distance(track(), track(id="b")) == 0.5
    assert genre_distance(track(genres=frozenset({"house"})), track(id="b")) == 0.5


def test_build_pool_parses_genres_with_freqblog_fallback():
    rows = [
        _row("m", musicae_genres='["Funky House", "Disco House"]'),
        _row("f", freqblog_genre="R&B/Soul"),
        _row("none"),
    ]
    pool = build_pool(rows, RULES)
    by_id = {t.id: t for t in pool}
    assert by_id["m"].genres == frozenset({"funky house", "disco house"})
    assert by_id["f"].genres == frozenset({"r&b/soul"})
    assert by_id["none"].genres == frozenset()


# ---- release year (era) ----

def test_era_cost_window_ramp_and_cap():
    from mixmaster.sequence import era_cost

    cfg = {"window_years": 3, "cap_years": 15}
    assert era_cost(track(year=2020), track(id="b", year=2022), cfg) == 0.0
    assert era_cost(track(year=2020), track(id="b", year=2023), cfg) == 0.0
    # linear outside the window: a 9-year gap → (9-3)/(15-3) = 0.5
    assert era_cost(track(year=2014), track(id="b", year=2023), cfg) \
        == pytest.approx(0.5)
    # capped at 1.0 beyond the cap (30 years is the same as 15)
    assert era_cost(track(year=1990), track(id="b", year=2023), cfg) == 1.0
    # neutral when the year is unknown
    assert era_cost(track(), track(id="b", year=2023), cfg) == 0.5


def test_release_year_prefers_earliest_and_distrusts_compilation():
    from mixmaster.sequence import _release_year

    # earlier of the two sources (Blitzkrieg Bop case: original vs. reissue)
    fb = {"release_date": "1976-04-23"}
    mu = {"album": {"album_release_date": "2017-01-01", "album_type": "album"}}
    assert _release_year(fb, mu) == 1976
    # compilation years aren't trusted — None (neutral) without FreqBlog
    comp = {"album": {"album_release_date": "2025-12-08",
                      "album_type": "compilation"}}
    assert _release_year(None, comp) is None
    assert _release_year(fb, comp) == 1976
    assert _release_year(None, mu) == 2017
    assert _release_year(None, None) is None


def test_build_pool_extracts_year():
    rows = [
        _row("t1", freqblog_raw='{"release_date": "2018-08-10"}'),
        _row("t2", musicae_raw='{"album": {"album_release_date": "2021-03-01", '
                               '"album_type": "single"}}'),
    ]
    pool = build_pool(rows, RULES)
    assert [t.year for t in pool] == [2018, 2021]


# ---- curves ----

def test_curve_interpolation_and_clamp():
    pts = [[0.0, 0.4], [0.5, 1.0], [1.0, 0.6]]
    assert curve_target(pts, 0.0) == 0.4
    assert curve_target(pts, 0.25) == pytest.approx(0.7)
    assert curve_target(pts, 1.0) == 0.6
    assert curve_target(pts, 1.5) == 0.6  # clamped past the range


# ---- beam search constraints ----

def _pool_of(n, **kw):
    return [track(id=f"t{i}", **kw) for i in range(n)]


def test_artist_run_cap():
    # 8 tracks by one artist + 8 by others — can't run more than 3 in a row
    pool = [track(id=f"a{i}", artist="dup") for i in range(8)] + [
        track(id=f"b{i}", artist=f"other{i}") for i in range(8)
    ]
    seq = sequence_tracks(pool, 12, RULES, RULES["curves"]["flat"],
                          rng=random.Random(1))
    run = 1
    for prev, cur in zip(seq, seq[1:]):
        run = run + 1 if cur.artist == prev.artist else 1
        assert run <= 3


def test_artist_min_gap_when_enabled():
    rules = {**RULES, "constraints": {**RULES["constraints"],
                                      "max_artist_run": 1, "artist_min_gap": 3}}
    pool = [track(id=f"a{i}", artist="dup") for i in range(5)] + [
        track(id=f"b{i}", artist=f"other{i}") for i in range(10)
    ]
    seq = sequence_tracks(pool, 10, rules, RULES["curves"]["flat"],
                          rng=random.Random(1))
    positions = [i for i, t in enumerate(seq) if t.artist == "dup"]
    assert all(b - a >= 3 for a, b in zip(positions, positions[1:]))


def test_boost_moves_capped():
    # zero out drop2 so the pool only chains via +2 boosts; with the cap
    # at 1, the second boost gets blocked and the search must stop short
    cam = {**RULES["transitions"]["camelot"],
           "scores": {**RULES["transitions"]["camelot"]["scores"], "drop2": 0.0}}
    rules = {**RULES,
             "constraints": {**RULES["constraints"], "max_boost_moves": 1},
             "transitions": {**RULES["transitions"], "camelot": cam}}
    pool = [track(id=f"t{i}", camelot=f"{(8 + 2 * i - 1) % 12 + 1}A",
                  artist=f"a{i}") for i in range(6)]
    seq = sequence_tracks(pool, 6, rules, RULES["curves"]["flat"],
                          rng=random.Random(1))
    boosts = sum(1 for a, b in zip(seq, seq[1:]) if is_boost(a, b))
    assert boosts <= 1
    assert len(seq) < 6  # can't fill all 6 because of the cap — returns a partial set


def test_seed_reproducible():
    pool = [track(id=f"t{i}", camelot=f"{i % 12 + 1}A", bpm=120 + (i % 5),
                  energy=0.5 + (i % 5) * 0.1, artist=f"a{i}")
            for i in range(30)]
    rules = {**RULES, "search": {**RULES["search"], "jitter": 0.02}}
    s1 = sequence_tracks(pool, 10, rules, RULES["curves"]["classic"],
                         rng=random.Random(42))
    s2 = sequence_tracks(pool, 10, rules, RULES["curves"]["classic"],
                         rng=random.Random(42))
    assert [t.id for t in s1] == [t.id for t in s2]


def test_seed_track_starts_sequence():
    pool = [track(id=f"t{i}", camelot=f"{i % 12 + 1}A", artist=f"a{i}")
            for i in range(20)]
    seq = sequence_tracks(pool, 5, RULES, RULES["curves"]["flat"],
                          seed_track_id="t7", rng=random.Random(1))
    assert seq[0].id == "t7"


def test_seed_track_missing_raises():
    pool = _pool_of(5)
    with pytest.raises(SequenceError):
        sequence_tracks(pool, 3, RULES, RULES["curves"]["flat"],
                        seed_track_id="nope", rng=random.Random(1))


# ---- draft (require_ids) landmarks ----

def test_require_ids_all_included():
    pool = [track(id=f"t{i}", camelot=f"{i % 12 + 1}A", bpm=120 + (i % 5),
                  energy=0.4 + (i % 6) * 0.1, artist=f"a{i}")
            for i in range(30)]
    require = {"t3", "t11", "t20", "t27"}
    seq = sequence_tracks(pool, 12, RULES, RULES["curves"]["classic"],
                          require_ids=require, rng=random.Random(1))
    placed = {t.id for t in seq}
    assert require <= placed  # all 4 draft tracks are included


def test_require_ids_forced_into_tail_when_pool_tight():
    # if the track count equals the required count, the whole set must be draft tracks
    pool = [track(id=f"t{i}", camelot="8A", artist=f"a{i}") for i in range(10)]
    require = {"t2", "t5", "t8"}
    seq = sequence_tracks(pool, 3, RULES, RULES["curves"]["flat"],
                          require_ids=require, rng=random.Random(1))
    assert {t.id for t in seq} == require


def test_require_ids_bypass_floor():
    # draft tracks are forced in even with an extremely low quality floor
    rules = {**RULES, "constraints": {**RULES["constraints"],
                                      "max_transition_cost": 0.01}}
    pool = [track(id=f"t{i}", camelot=f"{i % 12 + 1}A", bpm=120 + i * 2,
                  artist=f"a{i}") for i in range(15)]
    require = {"t0", "t9", "t14"}
    seq = sequence_tracks(pool, 8, rules, RULES["curves"]["flat"],
                          require_ids=require, rng=random.Random(1))
    assert require <= {t.id for t in seq}


# ---- pool construction ----

def _row(id="t1", **kw):
    row = dict(
        spotify_id=id, name=id, duration_ms=240_000, artist="a",
        genre_bucket="house", dj_slots='["peak"]',
        bpm=120.0, camelot="8A", energy=0.7,
        isrc=None, artist_country=None,
        freqblog_raw=None, freqblog_genre=None,
        musicae_scores=None, musicae_genres=None, musicae_raw=None,
    )
    row.update(kw)
    return row


def test_build_pool_excludes_missing_axes_and_bad_camelot():
    rows = [
        _row("ok"),
        _row("nobpm", bpm=None),
        _row("nocam", camelot=None),
        _row("badcam", camelot="13A"),
    ]
    pool = build_pool(rows, RULES)
    assert [t.id for t in pool] == ["ok"]


def test_build_pool_filters_and_parses_confidence():
    rows = [
        _row("a", dj_slots='["peak","warmup"]',
             freqblog_raw='{"key_confidence": 0.83}',
             musicae_scores='{"vocal_risk": 0.7, "blendability": 0.5}'),
        _row("b", dj_slots='["closer"]'),
        _row("c", genre_bucket="jazz"),
    ]
    pool = build_pool(rows, RULES, slots=["peak"], buckets=["house"])
    assert [t.id for t in pool] == ["a"]
    assert pool[0].key_confidence == 0.83
    assert pool[0].vocal_risk == 0.7


def test_build_pool_multi_bucket_json_and_plain_compat():
    rows = [
        _row("multi", genre_bucket='["jackin_house", "house"]'),
        _row("plain", genre_bucket="house"),   # old format from before reclassification
        _row("other", genre_bucket='["jazz"]'),
    ]
    pool = build_pool(rows, RULES, buckets=["house"])
    assert [t.id for t in pool] == ["multi", "plain"]
    assert pool[0].buckets == ["jackin_house", "house"]


def test_genre_profile_bpm_filter_with_half_double():
    rules = {**RULES, "genre_profiles": {"dnb": [160, 184]}}
    rows = [
        _row("fit", genre_bucket='["dnb"]', bpm=174.0),
        _row("halftime", genre_bucket='["dnb"]', bpm=87.0),   # 87*2=174 is accepted
        _row("stray", genre_bucket='["dnb"]', bpm=100.0),     # filtered out
        _row("nofilter", genre_bucket='["house"]', bpm=100.0),
    ]
    pool = build_pool(rows, rules, buckets=["dnb"])
    assert [t.id for t in pool] == ["fit", "halftime"]
    # requesting a bucket with no profile means no BPM filter applies
    assert [t.id for t in build_pool(rows, rules, buckets=["house"])] == ["nofilter"]


def test_bucket_intersection_and_country_filter():
    rows = [
        _row("kr_rnb", genre_bucket='["k", "rnb"]', isrc="KRA402100001"),
        _row("us_rnb", genre_bucket='["rnb"]', isrc="USUM72100001"),
        _row("kr_pop", genre_bucket='["k", "pop"]', isrc="KRA402100002"),
        _row("no_isrc", genre_bucket='["rnb"]', isrc=None),
        # a Korean artist distributed abroad, so the ISRC is QZ — artist country wins
        _row("kr_via_qz", genre_bucket='["rnb"]', isrc="QZK972100001",
             artist_country="KR"),
        # the reverse: ISRC is KR but the artist is American — artist country wins
        _row("us_via_kr", genre_bucket='["rnb"]', isrc="KRA402100003",
             artist_country="US"),
    ]
    # 'k+rnb' = must have both buckets (intersection)
    assert [t.id for t in build_pool(rows, RULES, buckets=["k+rnb"])] == ["kr_rnb"]
    # an intersection spec plus a plain spec are OR'd together
    assert [t.id for t in build_pool(rows, RULES, buckets=["k+rnb", "pop"])] \
        == ["kr_rnb", "kr_pop"]
    # country filter: artist country takes priority, falls back to ISRC when uncollected (NULL/'')
    assert [t.id for t in build_pool(rows, RULES, countries=["kr"])] \
        == ["kr_rnb", "kr_pop", "kr_via_qz"]
    assert [t.id for t in build_pool(
        rows, RULES, buckets=["rnb"], countries=["KR"])] \
        == ["kr_rnb", "kr_via_qz"]


def test_profile_not_applied_via_unprofiled_bucket():
    # rnb+hiphop case: even though hiphop has a profile (70-110), a
    # mid-tempo track matched via rnb must not get filtered out by it
    rules = {**RULES, "genre_profiles": {"hiphop": [70, 110]}}
    rows = [
        _row("slow_hh", genre_bucket='["hiphop"]', bpm=95.0),
        _row("fast_hh", genre_bucket='["hiphop"]', bpm=120.0),   # filtered by the profile
        _row("mid_rnb", genre_bucket='["rnb"]', bpm=118.0),      # must survive
        _row("both", genre_bucket='["rnb", "hiphop"]', bpm=118.0),  # survives via rnb
    ]
    pool = build_pool(rows, rules, buckets=["rnb", "hiphop"])
    assert [t.id for t in pool] == ["slow_hh", "mid_rnb", "both"]


def test_quality_floor_stops_instead_of_padding():
    # 5 dnb tracks + 5 mismatched-genre tracks (incompatible bucket/genre) —
    # with a quality floor set, the search ends unfinished rather than
    # padding the set out with the mismatched tracks
    dnb = [track(id=f"d{i}", camelot=f"{i + 1}A", bpm=174, artist=f"a{i}",
                 buckets=["dnb"], genres=frozenset({"drum and bass"}))
           for i in range(5)]
    stray = [track(id=f"s{i}", camelot=f"{i + 1}A", bpm=174, artist=f"b{i}",
                   buckets=["jazz"], genres=frozenset({"swing"}))
             for i in range(5)]
    rules = {**RULES,
             "constraints": {**RULES["constraints"], "max_transition_cost": 0.5}}
    seq = sequence_tracks(dnb + stray, 10, rules, RULES["curves"]["flat"],
                          seed_track_id="d0", rng=random.Random(1))
    assert {t.id for t in seq} <= {t.id for t in dnb}
    assert len(seq) < 10


def test_load_rules_validates_sections(tmp_path):
    p = tmp_path / "seq.yaml"
    p.write_text(yaml.dump({"set": {}}))
    with pytest.raises(SequenceError):
        load_rules(p)


# ---- reordering an existing playlist ----

def test_parse_playlist_ref_forms():
    from mixmaster.sequence import parse_playlist_ref

    pid = "37i9dQZF1DXcBWIGoYBM5M"
    assert parse_playlist_ref(pid) == pid
    assert parse_playlist_ref(f"spotify:playlist:{pid}") == pid
    assert parse_playlist_ref(
        f"https://open.spotify.com/playlist/{pid}?si=abc123"
    ) == pid


def test_make_reorder_preserves_all_tracks(tmp_path):
    from mixmaster.sequence import make_reorder

    rules_file = tmp_path / "seq.yaml"
    rules_file.write_text(yaml.dump(RULES))
    rows = [
        _row(f"t{i}", camelot=f"{i % 12 + 1}A", bpm=120 + (i % 4), artist=f"a{i}")
        for i in range(8)
    ] + [_row("noaxes", bpm=None)]
    # a playlist mixing duplicates + a track not in the DB + a track with no mixing axes
    playlist = ["t3", "t1", "t1", "t5", "ghost", "noaxes", "t0", "t2", "t7"]
    r = make_reorder(rows, playlist, rules_file, seed=1)
    # no track is lost — exactly the deduped set, once each
    assert sorted(r["ordered_ids"]) == sorted(set(playlist))
    # tracks that can't be sequenced go at the end
    assert r["ordered_ids"][-2:] == ["ghost", "noaxes"] or \
        set(r["ordered_ids"][-2:]) == {"ghost", "noaxes"}
    assert set(r["unknown"]) == {"ghost", "noaxes"}
    # sequenced tracks are reordered (all 6 in the pool)
    assert len(r["tracks"]) + len(r["leftover"]) == 6


def test_make_reorder_too_small_pool_raises(tmp_path):
    from mixmaster.sequence import make_reorder

    rules_file = tmp_path / "seq.yaml"
    rules_file.write_text(yaml.dump(RULES))
    with pytest.raises(SequenceError):
        make_reorder([_row("t1")], ["t1", "ghost"], rules_file)


# ---- publishing (Phase 5) ----

class _FakeClient:
    def __init__(self):
        self.created = None
        self.added = []
        self.details = []

    def create_playlist(self, name, description="", public=False):
        self.created = (name, description, public)
        return {"id": "pl1", "external_urls": {"spotify": "https://x/pl1"}}

    def change_playlist_details(self, playlist_id, **fields):
        self.details.append((playlist_id, fields))

    def add_playlist_items(self, playlist_id, uris):
        self.added.append((playlist_id, uris))


def test_publish_set_creates_private_playlist_in_order():
    from mixmaster.sequence import publish_set

    tracks = [track(id="aaa"), track(id="bbb"), track(id="ccc")]
    client = _FakeClient()
    playlist = publish_set(client, tracks, "Friday Peak", "test description")
    assert client.created == ("Friday Peak", "test description", False)
    # covers the case where public=False is ignored at creation — force private again
    assert client.details == [("pl1", {"public": False})]
    assert client.added == [
        ("pl1", ["spotify:track:aaa", "spotify:track:bbb", "spotify:track:ccc"])
    ]
    assert playlist["id"] == "pl1"


def test_describe_set_records_conditions_within_limit():
    from mixmaster.sequence import describe_set

    result = {"tracks": [track(id=f"t{i}") for i in range(20)], "curve": "classic"}
    desc = describe_set(result, slots=["peak"], buckets=["house", "garage"], seed=42)
    assert "classic" in desc and "20 tracks 80min" in desc
    assert "peak" in desc and "house,garage" in desc and "seed 42" in desc
    assert len(desc) <= 300
    # a run with no conditions omits the condition fields
    plain = describe_set(result, slots=None, buckets=None, seed=None)
    assert "slots" not in plain and "seed" not in plain


# ---- structured output (Hermes integration) ----

def test_transitions_data_and_set_payload():
    from mixmaster.sequence import set_payload, transitions_data

    seq = [
        track(id="a", camelot="8A", bpm=120, year=2020,
              genres=frozenset({"deep house"})),
        track(id="b", camelot="9A", bpm=121, year=2021, artist="b"),
        track(id="c", camelot="11A", bpm=122, year=2022, artist="c"),  # +2 boost
    ]
    trans = transitions_data(seq, RULES)
    assert trans[0]["move"] == "up1" and trans[0]["warn"] is None
    assert trans[1]["move"] == "boost2" and trans[1]["warn"] == "boost"
    payload = set_payload(
        {"tracks": seq, "requested": 5, "curve": "flat", "seed": 42}, RULES
    )
    assert payload["complete"] is False  # 3 < 5 — flagged incomplete (for Hermes's report)
    assert payload["seed"] == 42
    assert payload["boosts"] == 1
    assert payload["tracks"][0] == {
        "position": 1, "id": "a", "name": "a", "artist": "a",
        "camelot": "8A", "bpm": 120, "energy": 0.7, "year": 2020,
        "genres": ["deep house"], "buckets": ["house"], "required": False,
    }
    import json as json_mod
    json_mod.dumps(payload)  # must be serializable


def test_repo_default_rules_load_and_are_consistent():
    rules = load_rules(__import__("pathlib").Path("config/sequence.yaml"))
    assert rules["set"]["curve"] in rules["curves"]
    scores = rules["transitions"]["camelot"]["scores"]
    assert scores["same"] == 1.0
    assert rules["constraints"]["max_artist_run"] == 3
    # the folder-substitute prefix — an empty value would scatter generated playlists
    assert rules["set"]["playlist_prefix"]


# ---- unclassified tracks (issue #4: no track_class row) ----

def test_build_pool_includes_unclassified_when_no_filters():
    # A playlist-only track that never went through classify has NULL
    # bucket/slots — with filters off (resequence, draft pool) it must
    # still enter the pool as long as its mixing axes are present.
    rows = [
        _row("classified"),
        _row("unclassified", genre_bucket=None, dj_slots=None),
    ]
    pool = build_pool(rows, RULES)  # RULES pool defaults: slots=[], buckets=[]
    assert [t.id for t in pool] == ["classified", "unclassified"]
    assert pool[1].buckets == []
    assert pool[1].slots == []


def test_build_pool_unclassified_excluded_by_explicit_filters():
    rows = [_row("unclassified", genre_bucket=None, dj_slots=None)]
    assert build_pool(rows, RULES, slots=["peak"]) == []
    assert build_pool(rows, RULES, buckets=["house"]) == []


def test_transition_cost_unknown_bucket_gets_adjacent_penalty():
    a = track("a", buckets=[])
    b = track("b", camelot="8A", buckets=["house"])
    base = transition_cost(track("a2", buckets=["house"]),
                           track("b2", camelot="8A", buckets=["house"]), RULES)
    unknown = transition_cost(a, b, RULES)
    aff = RULES["bucket_affinity"]
    assert unknown == pytest.approx(base + aff["adjacent_penalty"])


def test_sequence_and_report_handle_unclassified_tracks():
    from mixmaster.sequence import render_report

    pool = [
        track(f"t{i}", camelot="8A", bpm=120 + i, energy=0.7,
              artist=f"ar{i}", buckets=[], genres=frozenset())
        for i in range(4)
    ]
    seq = sequence_tracks(pool, 4, RULES, RULES["curves"]["flat"],
                          rng=random.Random(1))
    assert len(seq) == 4
    report = render_report(seq, RULES)  # buckets=[] must not crash the report
    assert "?" in report
