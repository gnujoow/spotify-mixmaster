"""FreqBlog 어댑터 (주 소스).

GET /lookup?track=..&artist=.. — 이 경로만 카탈로그 미스 시 온디맨드 분석을
트리거한다 (202 → 보통 ~60초 내 준비, 무료 티어는 하루 ~50곡).
응답 스키마와 실측 특성은 docs/api-responses.md 참고.
"""

from __future__ import annotations

import json
import time

import httpx

from .base import EnrichmentAdapter, EnrichmentError, EnrichmentOutcome, TrackToEnrich

LOOKUP_URL = "https://api.freqblog.com/lookup"
MAX_RETRIES = 3


class FreqBlogAdapter(EnrichmentAdapter):
    name = "freqblog"

    def __init__(self, api_key: str):
        self._http = httpx.Client(
            timeout=30, headers={"X-Api-Key": api_key}
        )

    def close(self) -> None:
        self._http.close()

    def lookup(self, track: TrackToEnrich) -> EnrichmentOutcome:
        resp = self._get(track)
        if resp.status_code == 200:
            data = resp.json()
            # 카탈로그 히트지만 구형 데이터셋(AcousticBrainz 등) 출신이라
            # energy가 비고 서버측 재분석(backfill)이 대기 중인 응답 —
            # 저장은 하되 pending으로 남겨 나중에 재조회한다.
            partial = (
                data.get("backfill_status") == "queued"
                and data.get("energy") is None
            )
            return EnrichmentOutcome(
                status="ok",
                partial=partial,
                fields=self._map_fields(data, track),
                raw=data,
            )
        if resp.status_code == 202:
            return EnrichmentOutcome(status="queued", detail=resp.text[:200])
        if resp.status_code == 404:
            return EnrichmentOutcome(status="not_found", detail=resp.text[:200])
        if resp.status_code == 429:
            # 월 쿼터·일일 fair-use·동시성 캡 모두 429 — 이번 실행은 여기까지
            return EnrichmentOutcome(status="rate_limited", detail=resp.text[:200])
        raise EnrichmentError(
            f"freqblog /lookup 실패 ({resp.status_code}): {resp.text[:200]}"
        )

    def _get(self, track: TrackToEnrich) -> httpx.Response:
        last: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                resp = self._http.get(
                    LOOKUP_URL, params={"track": track.name, "artist": track.artist}
                )
            except httpx.RequestError as e:
                last = e
                if attempt < MAX_RETRIES - 1:
                    time.sleep(2**attempt)
                continue
            if resp.status_code >= 500 and attempt < MAX_RETRIES - 1:
                time.sleep(2**attempt)
                continue
            return resp
        raise EnrichmentError(f"freqblog 네트워크 오류: {last}")

    @staticmethod
    def _map_fields(data: dict, track: TrackToEnrich) -> dict:
        isrc_matched = None
        if data.get("isrc") and track.isrc:
            isrc_matched = int(data["isrc"].lower() == track.isrc.lower())
        mood_vector = data.get("mood_vector")
        return {
            "bpm": data.get("bpm"),
            "bpm_alt": data.get("bpm_alt"),
            "key_int": data.get("key_int"),
            "mode": data.get("mode"),
            "key_name": data.get("key"),
            "camelot": data.get("camelot"),
            "open_key": data.get("open_key"),
            "energy": data.get("energy"),
            "danceability": data.get("danceability"),
            "valence": data.get("valence"),
            "loudness_db": data.get("loudness_db"),
            "mood": data.get("mood"),
            "mood_vector": json.dumps(mood_vector) if mood_vector else None,
            "genre": data.get("genre"),
            "feature_source": data.get("feature_source"),
            "isrc_matched": isrc_matched,
        }
