import pytest

from mixmaster.config import ConfigError, load_config


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("MIXMASTER_CONFIG", raising=False)
    monkeypatch.delenv("SPOTIFY_CLIENT_ID", raising=False)
    monkeypatch.delenv("MUSICAE_API_KEY", raising=False)
    monkeypatch.delenv("FREQBLOG_API_KEY", raising=False)


def test_explicit_missing_path_raises(tmp_path):
    with pytest.raises(ConfigError, match="does not exist"):
        load_config(tmp_path / "nope.toml")


def test_env_missing_path_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("MIXMASTER_CONFIG", str(tmp_path / "typo.toml"))
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "cid")
    with pytest.raises(ConfigError, match="does not exist"):
        load_config()


def test_malformed_toml_raises_config_error(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[spotify")  # unclosed table
    with pytest.raises(ConfigError, match="Could not read"):
        load_config(p)


def test_default_config_missing_is_optional(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no ./config.toml
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "cid")
    cfg = load_config()
    assert cfg.client_id == "cid"
    assert cfg.redirect_uri == "http://127.0.0.1:8888/callback"


def test_missing_client_id_raises(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError, match="client_id"):
        load_config()


def test_enrichment_keys_from_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "cid")
    monkeypatch.setenv("MUSICAE_API_KEY", "mk")
    monkeypatch.setenv("FREQBLOG_API_KEY", "fk")
    cfg = load_config()
    assert cfg.musicae_api_key == "mk"
    assert cfg.freqblog_api_key == "fk"


def test_enrichment_keys_default_to_none(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "cid")
    cfg = load_config()
    assert cfg.musicae_api_key is None
    assert cfg.freqblog_api_key is None


def test_enrichment_keys_from_config_file(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[spotify]\nclient_id = "abc"\n\n'
        '[enrichment]\nmusicae_api_key = "mk2"\nfreqblog_api_key = "fk2"\n'
    )
    cfg = load_config(p)
    assert cfg.musicae_api_key == "mk2"
    assert cfg.freqblog_api_key == "fk2"


def test_config_file_values(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        'data_dir = "d"\n\n[spotify]\nclient_id = "abc"\nredirect_port = 9000\n'
    )
    cfg = load_config(p)
    assert cfg.client_id == "abc"
    assert cfg.redirect_port == 9000
    assert cfg.redirect_uri.endswith(":9000/callback")
    assert cfg.db_path.parts[0] == "d"
