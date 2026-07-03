"""설정 로딩: config.toml + 환경변수 오버라이드."""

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
    # Phase 2 enrichment API 키 (없어도 Phase 1은 동작)
    musicae_api_key: str | None = None
    freqblog_api_key: str | None = None
    # 아티스트 태그 소스 (Spotify 장르가 Dev Mode에서 빈 값이라 대체)
    lastfm_api_key: str | None = None

    @property
    def redirect_uri(self) -> str:
        # Spotify는 2025-04부터 신규 앱의 redirect URI에 localhost 대신
        # 루프백 IP(127.0.0.1)를 요구한다.
        return f"http://127.0.0.1:{self.redirect_port}/callback"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mixmaster.db"

    @property
    def token_path(self) -> Path:
        return self.data_dir / "tokens.json"


def load_config(path: Path | None = None) -> Config:
    # 인자나 MIXMASTER_CONFIG로 명시된 경로가 없으면 조용히 기본값으로 넘어가지
    # 않는다 (엉뚱한 위치에 새 DB/토큰을 만들게 됨). 기본 ./config.toml만 선택적.
    explicit = path is not None or "MIXMASTER_CONFIG" in os.environ
    if path is None:
        path = Path(os.environ.get("MIXMASTER_CONFIG") or "config.toml")
    data: dict = {}
    if path.exists():
        try:
            data = tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError(f"설정 파일을 읽을 수 없습니다 ({path}): {e}") from e
    elif explicit:
        raise ConfigError(f"지정한 설정 파일이 없습니다: {path}")
    spotify = data.get("spotify", {})
    client_id = os.environ.get("SPOTIFY_CLIENT_ID") or spotify.get("client_id")
    if not client_id:
        raise ConfigError(
            "Spotify client_id가 없습니다. config.toml의 [spotify] client_id 또는 "
            "SPOTIFY_CLIENT_ID 환경변수를 설정하세요. (config.example.toml 참고)"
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
