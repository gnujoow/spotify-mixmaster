import httpx
import pytest

from mixmaster.spotify import client as client_mod
from mixmaster.spotify.client import SpotifyAPIError, SpotifyClient


class FakeAuth:
    def __init__(self):
        self.invalidated = 0

    def get_access_token(self):
        return "token"

    def invalidate(self):
        self.invalidated += 1


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(client_mod.time, "sleep", lambda s: None)


def make_client(handler):
    c = SpotifyClient(FakeAuth())
    c._http = httpx.Client(
        base_url=client_mod.API_BASE, transport=httpx.MockTransport(handler)
    )
    return c


def test_get_retries_transient_connect_error():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json={"ok": True})

    assert make_client(handler)._request("GET", "/me") == {"ok": True}
    assert calls["n"] == 2


def test_post_retries_connect_error():
    # A connection failure means the request never reached the server, so POST retries too
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(201, json={"id": "p1"})

    assert make_client(handler)._request("POST", "/me/playlists", json={}) == {"id": "p1"}


def test_post_does_not_retry_ambiguous_network_error():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(SpotifyAPIError):
        make_client(handler)._request("POST", "/me/playlists", json={})
    assert calls["n"] == 1


def test_get_retries_ambiguous_network_error():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={})

    assert make_client(handler)._request("GET", "/me") == {}


def test_post_does_not_retry_5xx():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(500, text="oops")

    with pytest.raises(SpotifyAPIError):
        make_client(handler)._request("POST", "/me/playlists", json={})
    assert calls["n"] == 1


def test_get_retries_5xx_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500)
        return httpx.Response(200, json={})

    assert make_client(handler)._request("GET", "/me") == {}
    assert calls["n"] == 3


def test_429_waits_and_retries(monkeypatch):
    waits = []
    monkeypatch.setattr(client_mod.time, "sleep", waits.append)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, json={})

    assert make_client(handler)._request("GET", "/me") == {}
    assert waits == [4]  # Retry-After + 1


def test_retry_after_http_date_far_future_fails_fast():
    # RFC 9110 HTTP-date format is also parsed, and when the wait exceeds
    # the cap we fail immediately instead of sleeping (sync is resumable,
    # so just re-run it later)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(
            429, headers={"Retry-After": "Fri, 01 Jan 2100 00:00:00 GMT"}
        )

    with pytest.raises(SpotifyAPIError) as excinfo:
        make_client(handler)._request("GET", "/me")
    assert excinfo.value.status_code == 429
    assert calls["n"] == 1


def test_huge_integer_retry_after_fails_fast():
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "100000"})

    with pytest.raises(SpotifyAPIError) as excinfo:
        make_client(handler)._request("GET", "/me")
    assert excinfo.value.status_code == 429


def test_exhausted_retries_report_last_status_and_cause():
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "0"})

    with pytest.raises(SpotifyAPIError) as excinfo:
        make_client(handler)._request("GET", "/me")
    assert excinfo.value.status_code == 429
    assert "rate limit" in str(excinfo.value)


def test_no_backoff_sleep_after_final_attempt(monkeypatch):
    waits = []
    monkeypatch.setattr(client_mod.time, "sleep", waits.append)

    def handler(request):
        return httpx.Response(500)

    with pytest.raises(SpotifyAPIError):
        make_client(handler)._request("GET", "/me")
    assert len(waits) == client_mod.MAX_RETRIES - 1  # no sleep after the final attempt


def test_401_invalidates_token_and_retries_once():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(401)
        return httpx.Response(200, json={})

    client = make_client(handler)
    assert client._request("GET", "/me") == {}
    assert client._auth.invalidated == 1


def test_api_error_carries_status_code():
    def handler(request):
        return httpx.Response(404, json={"error": "nope"})

    with pytest.raises(SpotifyAPIError) as excinfo:
        make_client(handler)._request("GET", "/artists/xyz")
    assert excinfo.value.status_code == 404


def test_pagination_iterates_until_next_is_none():
    pages = [
        {"items": [1, 2], "total": 3, "offset": 0, "next": "..."},
        {"items": [3], "total": 3, "offset": 50, "next": None},
    ]
    offsets = []

    def handler(request):
        offset = int(dict(request.url.params)["offset"])
        offsets.append(offset)
        return httpx.Response(200, json=pages[len(offsets) - 1])

    got = list(make_client(handler).iter_saved_track_pages())
    assert len(got) == 2
    assert offsets == [0, 50]


def test_replace_playlist_items_put_then_post_batches():
    # PUT accepts up to 100 tracks — the first 100 go via PUT (replace), the rest via POST
    import json as json_mod

    calls = []

    def handler(request):
        calls.append((request.method, json_mod.loads(request.content)["uris"]))
        return httpx.Response(200, json={})

    uris = [f"spotify:track:t{i}" for i in range(250)]
    make_client(handler).replace_playlist_items("pl1", uris)
    assert [(m, len(u)) for m, u in calls] == [
        ("PUT", 100), ("POST", 100), ("POST", 50)
    ]
    assert calls[0][1][0] == "spotify:track:t0"
    assert calls[2][1][-1] == "spotify:track:t249"


def test_iter_playlist_items_pages_until_next_is_null():
    def handler(request):
        offset = int(request.url.params["offset"])
        if offset == 0:
            return httpx.Response(
                200, json={"items": [{"track": {"id": "a"}}], "next": "..."}
            )
        return httpx.Response(
            200, json={"items": [{"track": {"id": "b"}}], "next": None}
        )

    pages = list(make_client(handler).iter_playlist_items("pl1"))
    assert len(pages) == 2
