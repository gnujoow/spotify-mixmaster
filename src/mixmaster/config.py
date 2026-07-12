"""Config loading: config.toml + environment variable overrides."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    client_id: str
    redirect_port: int
    data_dir: Path
    # Phase 2 enrichment API keys (Phase 1 works fine without them)
    musicae_api_key: str | None = None
    freqblog_api_key: str | None = None
    # Artist tag source (substitutes for Spotify genres, which are empty in Dev Mode)
    lastfm_api_key: str | None = None

    @property
    def redirect_uri(self) -> str:
        # As of 2025-04, Spotify requires new apps to use the loopback IP
        # (127.0.0.1) instead of localhost for the redirect URI.
        return f"http://127.0.0.1:{self.redirect_port}/callback"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mixmaster.db"

    @property
    def token_path(self) -> Path:
        return self.data_dir / "tokens.json"


def load_config(path: Path | None = None) -> Config:
    # If no path is given via argument or MIXMASTER_CONFIG, we don't silently
    # fall back to a default (that would create a new DB/tokens in the wrong
    # place). Only the default ./config.toml is optional.
    explicit = path is not None or "MIXMASTER_CONFIG" in os.environ
    if path is None:
        path = Path(os.environ.get("MIXMASTER_CONFIG") or "config.toml")
    data: dict = {}
    if path.exists():
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError(f"Could not read config file ({path}): {e}") from e
    elif explicit:
        raise ConfigError(f"Specified config file does not exist: {path}")
    spotify = data.get("spotify", {})
    client_id = os.environ.get("SPOTIFY_CLIENT_ID") or spotify.get("client_id")
    if not client_id:
        raise ConfigError(
            "Spotify client_id is missing. Set [spotify] client_id in config.toml "
            "or the SPOTIFY_CLIENT_ID environment variable. "
            "(see config.example.toml)"
        )
    enrichment = data.get("enrichment", {})
    return Config(
        client_id=client_id,
        redirect_port=int(spotify.get("redirect_port", 8888)),
        data_dir=Path(data.get("data_dir", "data")).expanduser(),
        musicae_api_key=os.environ.get("MUSICAE_API_KEY")
        or enrichment.get("musicae_api_key"),
        freqblog_api_key=os.environ.get("FREQBLOG_API_KEY")
        or enrichment.get("freqblog_api_key"),
        lastfm_api_key=os.environ.get("LASTFM_API_KEY")
        or enrichment.get("lastfm_api_key"),
    )
