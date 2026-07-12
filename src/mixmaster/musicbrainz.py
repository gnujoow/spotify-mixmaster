"""MusicBrainz artist country client.

The ISRC registration country follows the distribution path (e.g. Korean
indie releases registered under QZ/US), so it doesn't match the "artist's
country" — policy: the country axis is based on the artist, not the ISRC.
MusicBrainz is free and requires no key, but enforces a 1req/s limit and
requires a User-Agent header. Initial backfill for ~1,900 artists takes
~35 minutes; afterward only new artists are processed incrementally.
"""

from __future__ import annotations

import time

import httpx

API_URL = "https://musicbrainz.org/ws/2/artist/"
USER_AGENT = "mixmaster/0.1 (https://github.com/gnujoow/spotify-mixmaster)"
MAX_RETRIES = 3
REQUEST_DELAY = 1.1  # seconds — stays within the 1req/s limit
MIN_SCORE = 90       # trust threshold for the top search hit (avoids mismatches from same-named artists)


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
        """Artist's country (ISO 3166-1 alpha-2, e.g. 'KR').

        None = not found / below trust threshold / no country data —
        the caller should record it as '' to avoid a retry loop."""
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
            # fall back to the area's ISO code if the country field is missing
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
                # MB returns 503 when we're going too fast — back off and retry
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
                    f"Failed to parse MusicBrainz response: {resp.text[:120]}"
                ) from e
        raise MusicBrainzError(f"MusicBrainz network error: {last}")
