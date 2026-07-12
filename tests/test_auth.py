import json
import stat

import pytest

from mixmaster.spotify.auth import AuthError, SpotifyAuth


def make_auth(tmp_path):
    return SpotifyAuth("cid", "http://127.0.0.1:8888/callback", tmp_path / "tokens.json")


def test_store_writes_private_file_atomically(tmp_path):
    auth = make_auth(tmp_path)
    auth._store({"access_token": "a", "refresh_token": "r", "expires_in": 3600})

    token_file = tmp_path / "tokens.json"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert json.loads(token_file.read_text())["refresh_token"] == "r"
    assert not list(tmp_path.glob("*.tmp"))  # no leftover temp file


def test_missing_token_file_raises(tmp_path):
    with pytest.raises(AuthError, match="mixmaster auth"):
        make_auth(tmp_path).get_access_token()


def test_corrupt_token_file_raises_friendly_error(tmp_path):
    (tmp_path / "tokens.json").write_text("")  # truncated by a crash
    with pytest.raises(AuthError, match="corrupted"):
        make_auth(tmp_path).get_access_token()


def test_wrong_shape_token_file_raises_friendly_error(tmp_path):
    # Raw Spotify response (expires_in) copied by hand — missing expires_at
    (tmp_path / "tokens.json").write_text(
        json.dumps({"access_token": "a", "refresh_token": "r", "expires_in": 3600})
    )
    with pytest.raises(AuthError, match="format"):
        make_auth(tmp_path).get_access_token()

    (tmp_path / "tokens.json").write_text("null")
    auth = make_auth(tmp_path)
    with pytest.raises(AuthError, match="format"):
        auth.get_access_token()
