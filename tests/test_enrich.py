import json
import sqlite3

import httpx
import pytest

from mixmaster.db import LATEST_SCHEMA_VERSION, Database, _SCHEMA_V1
from mixmaster.enrich import MAX_ATTEMPTS, QUEUED_RECHECK_DELAY, enrich_pending
from mixmaster.enrichment.base import (
    EnrichmentAdapter,
    EnrichmentOutcome,
    TrackToEnrich,
)
from mixmaster.enrichment.freqblog import FreqBlogAdapter


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture(autouse=True)
def fake_sleep(monkeypatch):
    """No test should actually wait out the queued re-check delay."""
    calls = []
    monkeypatch.setattr("mixmaster.enrich.time.sleep", calls.append)
    return calls


def add_track(db, spotify_id, name="Song", artist_id="a1", isrc="KRA000000001"):
    db.upsert_track(
        spotify_id=spotify_id, name=name, album="Al", album_id="al1",
        isrc=isrc, duration_ms=1000, added_at="2026-07-01T00:00:00Z",
    )
    db.upsert_artist_stub(artist_id, f"Artist {artist_id}")
    db.set_track_artists(spotify_id, [artist_id])
    db.commit()


class ScriptedAdapter(EnrichmentAdapter):
    name = "scripted"

    def __init__(self, outcomes):
        # a value may be a list of outcomes, consumed one per lookup
        # (the last one repeats)
        self.outcomes = outcomes
        self.calls = []

    def lookup(self, track: TrackToEnrich) -> EnrichmentOutcome:
        self.calls.append(track.spotify_id)
        o = self.outcomes[track.spotify_id]
        if isinstance(o, list):
            return o.pop(0) if len(o) > 1 else o[0]
        return o


OK = EnrichmentOutcome(
    status="ok", fields={"bpm": 128.0, "camelot": "8A", "energy": 0.8}, raw={"bpm": 128.0}
)


def test_ok_stores_enrichment_and_marks_enriched(db):
    add_track(db, "t1")
    result = enrich_pending(ScriptedAdapter({"t1": OK}), db)
    assert result["enriched"] == 1
    assert db.stats()["enriched"] == 1
    row = db.conn.execute("SELECT * FROM enrichment WHERE track_id='t1'").fetchone()
    assert row["bpm"] == 128.0
    assert row["camelot"] == "8A"
    assert row["source"] == "scripted"
    assert json.loads(row["raw"]) == {"bpm": 128.0}


def test_queued_stays_pending_until_max_attempts(db):
    add_track(db, "t1")
    adapter = ScriptedAdapter({"t1": EnrichmentOutcome(status="queued")})
    for i in range(MAX_ATTEMPTS - 1):
        enrich_pending(adapter, db)
        assert db.stats()["enrichment_pending"] == 1, f"attempt {i + 1}"
    enrich_pending(adapter, db)  # MAX_ATTEMPTS-th attempt → failed
    assert db.stats()["enrichment_pending"] == 0
    assert db.stats()["enrichment_failed"] == 1


QUEUED = EnrichmentOutcome(status="queued")


def test_queued_recheck_recovers_within_run(db, fake_sleep):
    # Issue #2: a 202 means the on-demand analysis is usually ready in
    # ~15-60s — one in-run re-check should pick it up instead of leaving
    # the track pending until the next run.
    add_track(db, "t1")
    adapter = ScriptedAdapter({"t1": [QUEUED, OK]})
    result = enrich_pending(adapter, db)
    assert fake_sleep == [QUEUED_RECHECK_DELAY]
    assert adapter.calls == ["t1", "t1"]
    assert result["enriched"] == 1
    assert result["queued"] == 0
    assert db.stats()["enriched"] == 1
    assert db.stats()["enrichment_pending"] == 0


def test_queued_recheck_still_queued_costs_one_attempt(db):
    add_track(db, "t1")
    result = enrich_pending(ScriptedAdapter({"t1": QUEUED}), db)
    assert result["queued"] == 1
    assert db.stats()["enrichment_pending"] == 1
    attempts = db.conn.execute(
        "SELECT enrich_attempts FROM tracks WHERE spotify_id='t1'"
    ).fetchone()[0]
    assert attempts == 1  # the re-check must not double-count the attempt


def test_queued_recheck_partial_stays_pending_without_extra_bump(db):
    add_track(db, "t1")
    result = enrich_pending(ScriptedAdapter({"t1": [QUEUED, PARTIAL]}), db)
    assert result["partial"] == 1
    assert result["queued"] == 0
    row = db.conn.execute("SELECT bpm FROM enrichment WHERE track_id='t1'").fetchone()
    assert row["bpm"] == 100.0  # partial data stored
    assert db.stats()["enrichment_pending"] == 1  # awaiting backfill re-check
    attempts = db.conn.execute(
        "SELECT enrich_attempts FROM tracks WHERE spotify_id='t1'"
    ).fetchone()[0]
    assert attempts == 1


def test_queued_recheck_skipped_when_rate_limited(db, fake_sleep):
    add_track(db, "t1", isrc="KRA000000001")
    add_track(db, "t2", isrc="KRA000000002")
    # Force a deterministic processing order (added_at DESC)
    db.conn.execute("UPDATE tracks SET added_at='2026-07-02T00:00:00Z' WHERE spotify_id='t1'")
    db.commit()
    adapter = ScriptedAdapter({
        "t1": QUEUED,
        "t2": EnrichmentOutcome(status="rate_limited", detail="quota"),
    })
    result = enrich_pending(adapter, db)
    assert result["rate_limited"] is True
    assert fake_sleep == []  # don't burn quota re-checking after a 429
    assert adapter.calls == ["t1", "t2"]
    assert db.stats()["enrichment_pending"] == 2


def test_queued_recheck_stops_on_rate_limit(db):
    add_track(db, "t1", isrc="KRA000000001")
    add_track(db, "t2", isrc="KRA000000002")
    db.conn.execute("UPDATE tracks SET added_at='2026-07-02T00:00:00Z' WHERE spotify_id='t1'")
    db.commit()
    adapter = ScriptedAdapter({
        "t1": [QUEUED, EnrichmentOutcome(status="rate_limited", detail="quota")],
        "t2": QUEUED,
    })
    result = enrich_pending(adapter, db)
    assert result["rate_limited"] is True
    # t1 hit the rate limit on re-check → t2 is not re-checked this run
    assert adapter.calls == ["t1", "t2", "t1"]
    assert db.stats()["enrichment_pending"] == 2


def test_not_found_fails_immediately(db):
    add_track(db, "t1")
    result = enrich_pending(
        ScriptedAdapter({"t1": EnrichmentOutcome(status="not_found")}), db
    )
    assert result["failed"] == 1
    assert db.stats()["enrichment_failed"] == 1


def test_rate_limited_stops_run_and_keeps_progress(db):
    for tid in ("t1", "t2", "t3"):
        add_track(db, tid)
    # Sorted by attempt count ascending, so they're processed t1, t2, t3
    adapter = ScriptedAdapter(
        {
            "t1": OK,
            "t2": EnrichmentOutcome(status="rate_limited", detail="quota"),
            "t3": OK,
        }
    )
    result = enrich_pending(adapter, db)
    assert result["enriched"] == 1
    assert result["rate_limited"] is True
    assert adapter.calls == ["t1", "t2"]  # t3 isn't even called
    assert db.stats()["enriched"] == 1
    assert db.stats()["enrichment_pending"] == 2


def test_enriched_track_leaves_pending_queue(db):
    add_track(db, "t1")
    adapter = ScriptedAdapter({"t1": OK})
    enrich_pending(adapter, db)
    result2 = enrich_pending(adapter, db)
    assert result2["pending"] == 0
    assert adapter.calls == ["t1"]


def test_limit_caps_batch(db):
    for tid in ("t1", "t2", "t3"):
        add_track(db, tid)
    adapter = ScriptedAdapter({t: OK for t in ("t1", "t2", "t3")})
    result = enrich_pending(adapter, db, limit=2)
    assert result["enriched"] == 2
    assert db.stats()["enrichment_pending"] == 1


PARTIAL = EnrichmentOutcome(
    status="ok",
    partial=True,
    fields={"bpm": 100.0, "energy": None},
    raw={"backfill_status": "queued"},
)


def test_partial_hit_stores_data_but_stays_pending(db):
    add_track(db, "t1")
    result = enrich_pending(ScriptedAdapter({"t1": PARTIAL}), db)
    assert result["partial"] == 1
    row = db.conn.execute("SELECT bpm FROM enrichment WHERE track_id='t1'").fetchone()
    assert row["bpm"] == 100.0  # partial data is stored
    assert db.stats()["enrichment_pending"] == 1  # and stays pending for a re-check


def test_partial_then_full_response_upgrades(db):
    add_track(db, "t1")
    enrich_pending(ScriptedAdapter({"t1": PARTIAL}), db)
    full = EnrichmentOutcome(
        status="ok", fields={"bpm": 100.0, "energy": 0.9}, raw={"energy": 0.9}
    )
    enrich_pending(ScriptedAdapter({"t1": full}), db)
    row = db.conn.execute("SELECT energy FROM enrichment WHERE track_id='t1'").fetchone()
    assert row["energy"] == 0.9
    assert db.stats()["enriched"] == 1


def test_partial_finalizes_as_enriched_at_max_attempts(db):
    add_track(db, "t1")
    adapter = ScriptedAdapter({"t1": PARTIAL})
    for _ in range(MAX_ATTEMPTS):
        enrich_pending(adapter, db)
    # Even partial data isn't discarded — it's finalized as enriched (not failed)
    assert db.stats()["enriched"] == 1
    assert db.stats()["enrichment_failed"] == 0


def test_pending_queue_serves_retry_candidates_first(db):
    add_track(db, "fresh")
    add_track(db, "retrying")
    db.conn.execute(
        "UPDATE tracks SET enrich_attempts = 2 WHERE spotify_id = 'retrying'"
    )
    db.commit()
    ids = [r["spotify_id"] for r in db.tracks_pending_enrichment()]
    assert ids[0] == "retrying"  # tracks queued yesterday (just need collecting) go first


def test_artistless_track_is_failed_not_stranded(db):
    db.upsert_track(
        spotify_id="t1", name="S", album=None, album_id=None,
        isrc=None, duration_ms=1000, added_at="2026-07-01T00:00:00Z",
    )
    db.commit()  # no track_artists row — a track with no way to build a lookup query
    result = enrich_pending(ScriptedAdapter({}), db)  # must be handled without calling the adapter
    assert result["failed"] == 1
    assert db.stats()["enrichment_pending"] == 0


def test_progress_committed_when_adapter_raises(tmp_path):
    from mixmaster.enrichment.base import EnrichmentError

    path = tmp_path / "e.db"
    db = Database(path)
    for tid in ("t1", "t2", "t3"):
        add_track(db, tid)

    calls = {"n": 0}

    class Flaky(EnrichmentAdapter):
        name = "flaky"

        def lookup(self, track):
            calls["n"] += 1
            if calls["n"] == 3:
                raise EnrichmentError("outage")
            return OK

    with pytest.raises(EnrichmentError):
        enrich_pending(Flaky(), db)
    db.close()

    reopened = Database(path)  # an uncommitted transaction is rolled back on close,
    assert reopened.stats()["enriched"] == 2  # so progress so far must have survived
    reopened.close()


def test_second_connection_does_not_remigrate(tmp_path):
    path = tmp_path / "m.db"
    db1 = Database(path)
    db2 = Database(path)  # a re-migration attempt would blow up on CREATE TABLE
    assert db2.conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
    db1.close()
    db2.close()


def test_v1_db_migrates_to_latest(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA_V1)
    conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO tracks (spotify_id, name, added_at) VALUES ('t1', 'S', '2026-01-01')"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
    row = db.conn.execute("SELECT enrich_attempts FROM tracks").fetchone()
    assert row["enrich_attempts"] == 0  # new column attached with its default value
    db.conn.execute("SELECT * FROM enrichment").fetchall()  # table exists
    db.conn.execute("SELECT * FROM track_class").fetchall()  # v3 table exists
    db.close()


def test_v2_db_migration_wipes_dead_spotify_genres(tmp_path):
    # The Pi's live DB is at v2 — reset the genres Spotify only ever gave us
    # as an empty array back to NULL so Last.fm tags can fill them in again
    from mixmaster.db import _SCHEMA_V2

    path = tmp_path / "v2.db"
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA_V1)
    for stmt in _SCHEMA_V2.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    conn.execute("PRAGMA user_version = 2")
    conn.execute(
        "INSERT INTO artists (spotify_id, name, genres) VALUES ('a1', 'A', '[]')"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION
    row = db.conn.execute("SELECT genres FROM artists WHERE spotify_id='a1'").fetchone()
    assert row["genres"] is None  # the garbage [] got reset
    assert db.artists_missing_tags() == [("a1", "A")]
    db.close()


# ---- FreqBlog adapter ----

FREQBLOG_HIT = {
    "track_name": "Takedown",
    "artist_name": "Blue Stahli",
    "isrc": "USI4R1058120",
    "bpm": 143.97,
    "bpm_alt": None,
    "key": "G#-Major",
    "key_int": 8,
    "mode": 1,
    "camelot": "4B",
    "open_key": "9d",
    "energy": None,
    "danceability": 0.7267,
    "mood": "tense",
    "mood_vector": {"happy": 0.4178, "aggressive": 0.9914},
    "genre": "electronic",
    "feature_source": "acousticbrainz",
    "backfill_status": "queued",
}


def make_adapter(handler):
    adapter = FreqBlogAdapter("test-key")
    adapter._http = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"X-Api-Key": "test-key"}
    )
    return adapter


TRACK = TrackToEnrich("t1", "Takedown", "Blue Stahli", "usi4r1058120")


def test_freqblog_maps_fields_and_isrc_case_insensitive():
    adapter = make_adapter(lambda req: httpx.Response(200, json=FREQBLOG_HIT))
    outcome = adapter.lookup(TRACK)
    assert outcome.status == "ok"
    f = outcome.fields
    assert f["bpm"] == 143.97
    assert f["camelot"] == "4B"
    assert f["energy"] is None  # sourced from acousticbrainz — null is allowed
    assert f["feature_source"] == "acousticbrainz"
    assert f["isrc_matched"] == 1  # case-insensitive match
    assert json.loads(f["mood_vector"])["aggressive"] == 0.9914
    assert outcome.partial is True  # backfill pending + energy null → re-check candidate


def test_freqblog_full_hit_is_not_partial():
    hit = {**FREQBLOG_HIT, "energy": 0.85, "backfill_status": None}
    adapter = make_adapter(lambda req: httpx.Response(200, json=hit))
    assert adapter.lookup(TRACK).partial is False


def test_freqblog_isrc_matched_null_when_missing():
    hit = {**FREQBLOG_HIT, "isrc": None}
    adapter = make_adapter(lambda req: httpx.Response(200, json=hit))
    assert adapter.lookup(TRACK).fields["isrc_matched"] is None


def test_freqblog_status_mapping():
    for code, expected in ((202, "queued"), (404, "not_found"), (429, "rate_limited")):
        adapter = make_adapter(lambda req, c=code: httpx.Response(c, json={}))
        assert adapter.lookup(TRACK).status == expected
