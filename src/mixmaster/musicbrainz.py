"""MusicBrainz 아티스트 국가 클라이언트.

ISRC 등록 국가는 배급 경로를 따라가서(한국 인디가 QZ/US로 등록되는 등)
"아티스트의 국가"와 어긋난다 — 사용자 방침: 국가 축은 아티스트 기준.
MusicBrainz는 무료·키 불요, 단 1req/s 제한과 User-Agent 명시가 필수.
아티스트 ~1,900명 최초 백필에 ~35분, 이후엔 신규분만 증분.
"""

from __future__ import annotations

import time

import httpx

API_URL = "https://musicbrainz.org/ws/2/artist/"
USER_AGENT = "mixmaster/0.1 (https://github.com/gnujoow/spotify-awesome-mix)"
MAX_RETRIES = 3
REQUEST_DELAY = 1.1  # 초 — 1req/s 제한 준수
MIN_SCORE = 90       # 검색 최상위 히트 신뢰 컷 (이름 동명이인 오매칭 방지)


class MusicBrainzError(Exception):
    pass


class MusicBrainzClient:
    def __init__(self):
        self._http = httpx.Client(
            timeout=15, headers={"User-Agent": USER_AGENT}
        )
        self._next_ok = 0.0

    def close(self) -> None:
        self._http.close()

    def artist_country(self, artist_name: str) -> str | None:
        """아티스트 국가 (ISO 3166-1 alpha-2, 예: 'KR').

        None = 못 찾음/신뢰 미달/국가 정보 없음 — 호출측은 ''로 기록해
        재시도 루프를 막는다."""
        data = self._get({
            "query": f'artist:"{artist_name}"',
            "fmt": "json",
            "limit": "1",
        })
        artists = data.get("artists") or []
        if not artists:
            return None
        top = artists[0]
        if int(top.get("score", 0)) < MIN_SCORE:
            return None
        country = top.get("country")
        if not country:
            # country 필드가 없으면 area의 ISO 코드로 폴백
            codes = (top.get("area") or {}).get("iso-3166-1-codes") or []
            country = codes[0] if codes else None
        return country.upper() if country else None

    def _get(self, params: dict) -> dict:
        last: Exception | None = None
        for attempt in range(MAX_RETRIES):
            wait = self._next_ok - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_ok = time.monotonic() + REQUEST_DELAY
            try:
                resp = self._http.get(API_URL, params=params)
            except httpx.RequestError as e:
                last = e
                if attempt < MAX_RETRIES - 1:
                    time.sleep(2**attempt)
                continue
            if resp.status_code == 503 or resp.status_code == 429 \
                    or resp.status_code >= 500:
                # MB는 과속 시 503을 준다 — 물러났다 재시도
                if attempt < MAX_RETRIES - 1:
                    time.sleep(2 + 2**attempt)
                    continue
                raise MusicBrainzError(
                    f"MusicBrainz HTTP {resp.status_code}: {resp.text[:120]}"
                )
            try:
                return resp.json()
            except ValueError as e:
                raise MusicBrainzError(
                    f"MusicBrainz 응답 파싱 실패: {resp.text[:120]}"
                ) from e
        raise MusicBrainzError(f"MusicBrainz 네트워크 오류: {last}")
