"""Spotify Web API 클라이언트.

신규 앱 제약 (Development Mode):
- 2024-11-27: Audio Features / Audio Analysis / Recommendations 차단 (403).
- 2026-02 변경(3/9 시행): 배치 조회 제거 (GET /artists?ids=... 불가 →
  단건 GET /artists/{id}), POST /users/{id}/playlists → POST /me/playlists,
  /playlists/{id}/tracks → /playlists/{id}/items.
여기서는 현행 경로만 사용한다: 좋아요 곡 수집, 아티스트 단건 조회,
플레이리스트 생성/곡 추가.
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
PAGE_LIMIT = 50  # GET /me/tracks 최대 페이지 크기
PLAYLIST_ADD_BATCH = 100  # POST /playlists/{id}/items 최대 곡 수

# 서버가 요구하는 대기가 이보다 길면 잠들어 있지 말고 바로 실패시킨다 —
# sync는 재개 가능하므로 사용자가 나중에 다시 실행하는 편이 낫다.
RETRY_AFTER_CAP = 300

# 5xx·타임아웃 재시도는 이 메서드들로 제한한다. POST는 서버가 이미 처리했을
# 수 있어 재전송하면 플레이리스트 중복 생성/중복 곡 추가가 생길 수 있다.
_IDEMPOTENT_METHODS = {"GET", "PUT", "DELETE"}


class SpotifyAPIError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _retry_after_seconds(resp: httpx.Response) -> int:
    """Retry-After 헤더 해석 — 정수 초와 HTTP-date(RFC 9110) 형식 모두 지원."""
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
        failure = "원인 불명"
        last_status: int | None = None
        for attempt in range(MAX_RETRIES):
            last_attempt = attempt == MAX_RETRIES - 1
            token = self._auth.get_access_token()
            try:
                resp = self._http.request(
                    method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                # 연결 자체가 실패 — 요청이 서버에 도달하지 않았으므로
                # 메서드와 무관하게 재시도해도 안전하다.
                failure = f"연결 실패: {e}"
                if not last_attempt:
                    time.sleep(2**attempt)
                continue
            except httpx.RequestError as e:
                if not idempotent:
                    raise SpotifyAPIError(
                        f"{method} {path} 네트워크 오류 — 요청이 처리됐는지 알 수 "
                        f"없어 재시도하지 않습니다: {e}"
                    ) from e
                failure = f"네트워크 오류: {e}"
                if not last_attempt:
                    time.sleep(2**attempt)
                continue
            if resp.status_code == 401 and not retried_auth:
                retried_auth = True
                failure = "토큰 갱신 후에도 인증 실패(401)"
                last_status = 401
                self._auth.invalidate()
                continue
            if resp.status_code == 429:
                # 429는 요청이 처리되지 않은 것이므로 메서드와 무관하게 재시도 안전
                failure = "rate limit(429)"
                last_status = 429
                wait = _retry_after_seconds(resp)
                if wait > RETRY_AFTER_CAP:
                    raise SpotifyAPIError(
                        f"{method} {path}: rate limit — 서버가 {wait}초 대기를 "
                        "요구합니다. 나중에 다시 실행하세요 (진행상황은 저장됨).",
                        status_code=429,
                    )
                if not last_attempt:
                    print(f"  rate limit — {wait}초 대기")
                    time.sleep(wait)
                continue
            if resp.status_code >= 500 and idempotent:
                failure = f"서버 오류 {resp.status_code}"
                last_status = resp.status_code
                if not last_attempt:
                    time.sleep(2**attempt)
                continue
            if resp.is_success:
                return resp.json() if resp.content else {}
            raise SpotifyAPIError(
                f"{method} {path} 실패 ({resp.status_code}): {resp.text}",
                status_code=resp.status_code,
            )
        raise SpotifyAPIError(
            f"{method} {path}: {MAX_RETRIES}회 재시도 후에도 실패 ({failure})",
            status_code=last_status,
        )

    def me(self) -> dict:
        return self._request("GET", "/me")

    def iter_saved_track_pages(self) -> Iterator[dict]:
        """GET /me/tracks 페이지를 최신순으로 순회한다."""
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
        """플레이리스트 상세 변경 (name/description/public). 생성 시
        public=False가 무시되는 사례가 있어 비공개 강제에 사용."""
        self._request("PUT", f"/playlists/{playlist_id}", json=fields)

    def iter_playlist_items(self, playlist_id: str) -> Iterator[dict]:
        """플레이리스트 아이템 페이지 순회 (limit+offset, /me/tracks와 동일 패턴)."""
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
        """플레이리스트 내용을 이 순서로 통째로 교체. PUT은 100곡까지만
        받으므로 첫 배치는 PUT(기존 내용 삭제 겸), 나머지는 POST로 이어붙인다."""
        self._request(
            "PUT",
            f"/playlists/{playlist_id}/items",
            json={"uris": uris[:PLAYLIST_ADD_BATCH]},
        )
        if len(uris) > PLAYLIST_ADD_BATCH:
            self.add_playlist_items(playlist_id, uris[PLAYLIST_ADD_BATCH:])
