"""FreqBlog adapter (primary source).

GET /lookup?track=..&artist=.. — only this endpoint triggers an on-demand
analysis on a catalog miss (202 -> usually ready within ~60s, ~50
tracks/day on the free tier). See docs/api-responses.md for the response
schema and observed behavior.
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
            # A catalog hit, but it came from an older dataset (e.g.
            # AcousticBrainz) so energy is empty and a server-side
            # re-analysis (backfill) is pending — save it, but leave it
            # as pending so we re-fetch it later.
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
            # Monthly quota, daily fair-use, and concurrency caps all
            # return 429 — this run stops here.
            return EnrichmentOutcome(status="rate_limited", detail=resp.text[:200])
        raise EnrichmentError(
            f"freqblog /lookup failed ({resp.status_code}): {resp.text[:200]}"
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
        raise EnrichmentError(f"freqblog network error: {last}")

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
