"""Last.fm artist tag client.

Since 2026-02, Spotify only returns an empty array for artist genres on
Dev Mode apps (confirmed 602/602 in practice), so the genre-tag axis is
filled in via Last.fm's artist.getTopTags instead. Free key, generous
rate limit (guideline ~5req/s) — all ~1,900 artists can be collected in
a single sync run.
"""

from __future__ import annotations

import time

import httpx

API_URL = "https://ws.audioscrobbler.com/2.0/"
MAX_RETRIES = 3
MIN_TAG_WEIGHT = 10  # count is a 0-100 relative weight — cuts out noisy tags
MAX_TAGS = 6
REQUEST_DELAY = 0.25  # seconds — stays within the guideline (~5req/s)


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
        """Top tags for an artist (lowercased). None if the artist isn't found."""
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
            raise LastFmError(f"Last.fm error {data['error']}: {data.get('message')}")
        tags = (data.get("toptags") or {}).get("tag") or []
        if isinstance(tags, dict):  # a single tag comes back as an object, not an array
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
            # stay within the guideline (~5req/s) — keep a minimum gap between calls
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
                raise LastFmError(f"Failed to parse Last.fm response: {resp.text[:120]}") from e
        raise LastFmError(f"Last.fm network error: {last}")
