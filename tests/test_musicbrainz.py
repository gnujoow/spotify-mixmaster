import httpx
import pytest

from mixmaster import musicbrainz as mb_mod
from mixmaster.musicbrainz import MusicBrainzClient, MusicBrainzError


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(mb_mod, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(mb_mod.time, "sleep", lambda s: None)


def make_client(handler):
    c = MusicBrainzClient()
    c._http = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def test_country_from_top_hit():
    payload = {"artists": [{"name": "SUMIN", "score": 100, "country": "KR"}]}
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert client.artist_country("SUMIN") == "KR"


def test_low_score_hit_distrusted():
    # avoids mismatches from same-named artists — None if below the trust threshold
    payload = {"artists": [{"name": "Similar Name", "score": 70, "country": "US"}]}
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert client.artist_country("Some Artist") is None


def test_area_iso_code_fallback_and_uppercase():
    payload = {"artists": [{
        "name": "X", "score": 100,
        "area": {"name": "South Korea", "iso-3166-1-codes": ["kr"]},
    }]}
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert client.artist_country("X") == "KR"


def test_no_results_and_no_country():
    client = make_client(lambda req: httpx.Response(200, json={"artists": []}))
    assert client.artist_country("Nobody") is None
    payload = {"artists": [{"name": "X", "score": 100}]}  # no country data at all
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert client.artist_country("X") is None


def test_503_retried_then_raises():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503, text="rate limited")

    with pytest.raises(MusicBrainzError):
        make_client(handler).artist_country("X")
    assert calls["n"] == mb_mod.MAX_RETRIES


def test_sync_artist_countries_records_unknown_as_empty():
    from mixmaster.db import Database
    from mixmaster.sync import sync_artist_countries

    db = Database(":memory:")
    db.upsert_artist_stub("a1", "SUMIN")
    db.upsert_artist_stub("a2", "Nobody")

    class FakeMB:
        def artist_country(self, name):
            return "KR" if name == "SUMIN" else None

    r = sync_artist_countries(FakeMB(), db)
    assert r == {"missing": 2, "found": 1, "unknown": 1}
    rows = {r["spotify_id"]: r["country"] for r in db.conn.execute(
        "SELECT spotify_id, country FROM artists")}
    assert rows == {"a1": "KR", "a2": ""}
    # nothing left unresolved on a re-run ('' also counts as resolved)
    assert db.artists_missing_country() == []
    db.close()
