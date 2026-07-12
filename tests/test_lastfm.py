import httpx
import pytest

from mixmaster import lastfm as lastfm_mod
from mixmaster.lastfm import LastFmClient, LastFmError


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(lastfm_mod, "REQUEST_DELAY", 0.0)
    monkeypatch.setattr(lastfm_mod.time, "sleep", lambda s: None)


def make_client(handler):
    c = LastFmClient("test-key")
    c._http = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def test_tags_filtered_by_weight_and_lowercased():
    payload = {
        "toptags": {
            "tag": [
                {"name": "Deep House", "count": 100},
                {"name": "electronic", "count": 45},
                {"name": "seen live", "count": 3},  # below weight threshold — cut
            ]
        }
    }
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert client.artist_top_tags("Some Artist") == ["deep house", "electronic"]


def test_single_tag_dict_quirk():
    # when there's only one tag, Last.fm returns an object instead of an array
    payload = {"toptags": {"tag": {"name": "House", "count": 100}}}
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert client.artist_top_tags("X") == ["house"]


def test_artist_not_found_returns_none():
    client = make_client(
        lambda req: httpx.Response(200, json={"error": 6, "message": "not found"})
    )
    assert client.artist_top_tags("Nobody") is None


def test_other_api_error_raises():
    client = make_client(
        lambda req: httpx.Response(200, json={"error": 10, "message": "bad key"})
    )
    with pytest.raises(LastFmError):
        client.artist_top_tags("X")


def test_5xx_retries_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500)
        return httpx.Response(200, json={"toptags": {"tag": []}})

    assert make_client(handler).artist_top_tags("X") == []
    assert calls["n"] == 3


def test_max_tags_cap():
    payload = {
        "toptags": {"tag": [{"name": f"tag{i}", "count": 50} for i in range(10)]}
    }
    client = make_client(lambda req: httpx.Response(200, json=payload))
    assert len(client.artist_top_tags("X")) == lastfm_mod.MAX_TAGS
