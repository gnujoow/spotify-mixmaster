"""Spotify Web API client.

Constraints for new apps (Development Mode):
- 2024-11-27: Audio Features / Audio Analysis / Recommendations blocked (403).
- 2026-02 change (effective 3/9): batch lookups removed (GET /artists?ids=...
  no longer works → single GET /artists/{id} only), POST /users/{id}/playlists
  → POST /me/playlists, /playlists/{id}/tracks → /playlists/{id}/items.
This module only uses the current endpoints: fetching liked tracks, fetching
a single artist, and creating playlists / adding tracks.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from .auth import SpotifyAuth

API_BASE = "https://api.spotify.com/v1"
MAX_RETRIES = 5
PAGE_LIMIT = 50  # max page size for GET /me/tracks
PLAYLIST_ADD_BATCH = 100  # max tracks per POST /playlists/{id}/items

# If the server asks us to wait longer than this, fail immediately instead
# of sleeping — sync is resumable, so it's better for the user to just
# re-run it later.
RETRY_AFTER_CAP = 300

# Only retry 5xx/timeouts for these methods. POST may have already been
# processed by the server, so resending it could create a duplicate
# playlist or add a track twice.
_IDEMPOTENT_METHODS = {"GET", "PUT", "DELETE"}


class SpotifyAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _retry_after_seconds(resp: httpx.Response) -> int:
    """Parse the Retry-After header — supports both integer seconds and
    HTTP-date (RFC 9110) format."""
    raw = resp.headers.get("Retry-After", "1")
    try:
        return int(raw) + 1
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        return max(1, int((dt - datetime.now(timezone.utc)).total_seconds()) + 1)
    except (ValueError, TypeError):
        return 1


class SpotifyClient:
    def __init__(self, auth: SpotifyAuth):
        self._auth = auth
        self._http = httpx.Client(base_url=API_BASE, timeout=30)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "SpotifyClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _request(self, method: str, path: str, **kwargs) -> dict:
        idempotent = method in _IDEMPOTENT_METHODS
        retried_auth = False
        failure = "unknown cause"
        last_status: int | None = None
        for attempt in range(MAX_RETRIES):
            last_attempt = attempt == MAX_RETRIES - 1
            token = self._auth.get_access_token()
            try:
                resp = self._http.request(
                    method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                # The connection itself failed — the request never reached
                # the server, so it's safe to retry regardless of method.
                failure = f"connection failed: {e}"
                if not last_attempt:
                    time.sleep(2**attempt)
                continue
            except httpx.RequestError as e:
                if not idempotent:
                    raise SpotifyAPIError(
                        f"{method} {path} network error — can't tell whether the "
                        f"request was processed, not retrying: {e}"
                    ) from e
                failure = f"network error: {e}"
                if not last_attempt:
                    time.sleep(2**attempt)
                continue
            if resp.status_code == 401 and not retried_auth:
                retried_auth = True
                failure = "still unauthorized (401) after token refresh"
                last_status = 401
                self._auth.invalidate()
                continue
            if resp.status_code == 429:
                # 429 means the request wasn't processed, so it's safe to
                # retry regardless of method
                failure = "rate limit (429)"
                last_status = 429
                wait = _retry_after_seconds(resp)
                if wait > RETRY_AFTER_CAP:
                    raise SpotifyAPIError(
                        f"{method} {path}: rate limited — the server is asking us "
                        f"to wait {wait}s. Try again later (progress is saved).",
                        status_code=429,
                    )
                if not last_attempt:
                    print(f"  rate limited — waiting {wait}s")
                    time.sleep(wait)
                continue
            if resp.status_code >= 500 and idempotent:
                failure = f"server error {resp.status_code}"
                last_status = resp.status_code
                if not last_attempt:
                    time.sleep(2**attempt)
                continue
            if resp.is_success:
                return resp.json() if resp.content else {}
            raise SpotifyAPIError(
                f"{method} {path} failed ({resp.status_code}): {resp.text}",
                status_code=resp.status_code,
            )
        raise SpotifyAPIError(
            f"{method} {path}: failed after {MAX_RETRIES} retries ({failure})",
            status_code=last_status,
        )

    def me(self) -> dict:
        return self._request("GET", "/me")

    def iter_saved_track_pages(self) -> Iterator[dict]:
        """Iterate GET /me/tracks pages, newest first."""
        offset = 0
        while True:
            page = self._request(
                "GET", "/me/tracks", params={"limit": PAGE_LIMIT, "offset": offset}
            )
            yield page
            if page.get("next") is None:
                break
            offset += PAGE_LIMIT

    def get_artist(self, artist_id: str) -> dict:
        return self._request("GET", f"/artists/{artist_id}")

    def create_playlist(
        self, name: str, description: str = "", public: bool = False
    ) -> dict:
        return self._request(
            "POST",
            "/me/playlists",
            json={"name": name, "description": description, "public": public},
        )

    def add_playlist_items(self, playlist_id: str, uris: list[str]) -> None:
        for i in range(0, len(uris), PLAYLIST_ADD_BATCH):
            self._request(
                "POST",
                f"/playlists/{playlist_id}/items",
                json={"uris": uris[i : i + PLAYLIST_ADD_BATCH]},
            )

    def change_playlist_details(self, playlist_id: str, **fields) -> None:
        """Change playlist details (name/description/public). Used to force
        a playlist private, since public=False is sometimes ignored on
        creation."""
        self._request("PUT", f"/playlists/{playlist_id}", json=fields)

    def iter_playlist_items(self, playlist_id: str) -> Iterator[dict]:
        """Iterate playlist item pages (limit+offset, same pattern as /me/tracks)."""
        offset = 0
        while True:
            page = self._request(
                "GET",
                f"/playlists/{playlist_id}/items",
                params={"limit": PAGE_LIMIT, "offset": offset},
            )
            yield page
            if page.get("next") is None or not page.get("items"):
                break
            offset += PAGE_LIMIT

    def replace_playlist_items(self, playlist_id: str, uris: list[str]) -> None:
        """Replace the playlist's contents wholesale, in this order. PUT only
        accepts up to 100 tracks, so the first batch is a PUT (which also
        clears the existing contents), and the rest are appended via POST."""
        self._request(
            "PUT",
            f"/playlists/{playlist_id}/items",
            json={"uris": uris[:PLAYLIST_ADD_BATCH]},
        )
        if len(uris) > PLAYLIST_ADD_BATCH:
            self.add_playlist_items(playlist_id, uris[PLAYLIST_ADD_BATCH:])
