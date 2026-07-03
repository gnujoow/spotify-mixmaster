"""Last.fm 아티스트 태그 클라이언트.

2026-02 이후 Spotify가 Dev Mode 앱에 아티스트 장르를 빈 배열로만 주기
때문에(실측 602/602), 장르 태그 축은 Last.fm artist.getTopTags로 채운다.
무료 키, 한도 넉넉(가이드라인 ~5req/s) — 아티스트 ~1,900명 전체를
한 번의 sync에서 수집 가능하다.
"""

from __future__ import annotations

import time

import httpx

API_URL = "https://ws.audioscrobbler.com/2.0/"
MAX_RETRIES = 3
MIN_TAG_WEIGHT = 10  # count는 0~100 상대 가중치 — 잡음 태그 컷
MAX_TAGS = 6
REQUEST_DELAY = 0.25  # 초 — 가이드라인(~5req/s) 준수


class LastFmError(Exception):
    pass


class LastFmClient:
    def __init__(self, api_key: str):
        self._api_key = api_key
        self._http = httpx.Client(timeout=15)
        self._next_ok = 0.0

    def close(self) -> None:
        self._http.close()

    def artist_top_tags(self, artist_name: str) -> list[str] | None:
        """아티스트의 상위 태그 (소문자). 아티스트를 못 찾으면 None."""
        params = {
            "method": "artist.gettoptags",
            "artist": artist_name,
            "autocorrect": "1",
            "api_key": self._api_key,
            "format": "json",
        }
        data = self._get(params)
        if "error" in data:
            if data["error"] == 6:  # artist not found
                return None
            raise LastFmError(f"Last.fm 오류 {data['error']}: {data.get('message')}")
        tags = (data.get("toptags") or {}).get("tag") or []
        if isinstance(tags, dict):  # 태그가 1개면 배열이 아니라 객체로 온다
            tags = [tags]
        picked = [
            t["name"].strip().lower()
            for t in tags
            if int(t.get("count", 0)) >= MIN_TAG_WEIGHT and t.get("name")
        ]
        return picked[:MAX_TAGS]

    def _get(self, params: dict) -> dict:
        last: Exception | None = None
        for attempt in range(MAX_RETRIES):
            # 가이드라인(~5req/s) 준수 — 호출 간 최소 간격 유지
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
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt < MAX_RETRIES - 1:
                    time.sleep(1 + 2**attempt)
                    continue
                raise LastFmError(f"Last.fm HTTP {resp.status_code}: {resp.text[:120]}")
            try:
                return resp.json()
            except ValueError as e:
                raise LastFmError(f"Last.fm 응답 파싱 실패: {resp.text[:120]}") from e
        raise LastFmError(f"Last.fm 네트워크 오류: {last}")
