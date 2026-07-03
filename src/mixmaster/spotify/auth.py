"""Spotify OAuth 2.0 Authorization Code + PKCE.

client secret이 필요 없으므로 맥(대화형 인증)과 Pi(토큰 파일 복사 후
헤드리스 갱신) 양쪽에서 동일하게 동작한다.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
# playlist-read-private: resequence가 본인 비공개 플레이리스트를 읽는 데 필요.
# 스코프 추가 후에는 재인증 필요 — 맥에서 `mixmaster auth` 후 tokens.json을
# Pi로 scp (이후 맥에서 갱신 금지, refresh token 회전 충돌).
SCOPES = "user-library-read playlist-read-private playlist-modify-private"
AUTH_TIMEOUT_SECONDS = 300


class AuthError(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class SpotifyAuth:
    def __init__(self, client_id: str, redirect_uri: str, token_path: Path):
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.token_path = token_path
        self._tokens: dict | None = None

    # ---- 대화형 인증 (브라우저 필요) ----

    def authorize(self) -> None:
        verifier = _b64url(secrets.token_bytes(64))
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        state = secrets.token_urlsafe(16)
        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "state": state,
            "scope": SCOPES,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        url = f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

        # 브라우저를 열기 전에 콜백 서버부터 바인딩한다 — 포트가 사용 중이면
        # 사용자가 로그인을 마친 뒤가 아니라 지금 바로 실패해야 한다.
        result: dict[str, str] = {}
        server = self._start_callback_server(result)
        try:
            print("브라우저에서 Spotify 로그인 페이지를 엽니다.")
            print(f"자동으로 열리지 않으면 직접 접속하세요:\n  {url}")
            webbrowser.open(url)
            code = self._wait_for_callback(server, result, state)
        finally:
            server.server_close()

        tokens = self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": self.client_id,
                "code_verifier": verifier,
            }
        )
        self._store(tokens)

    def _start_callback_server(self, result: dict[str, str]) -> HTTPServer:
        redirect = urllib.parse.urlparse(self.redirect_uri)

        class Handler(BaseHTTPRequestHandler):
            # 데이터를 보내지 않는 유휴 연결(브라우저 preconnect, 포트 스캐너)이
            # 단일 스레드 서버를 무한정 붙잡지 못하게 소켓 읽기에 시한을 건다.
            timeout = 5

            def do_GET(self) -> None:  # noqa: N802
                req = urllib.parse.urlparse(self.path)
                if req.path != redirect.path:
                    self.send_error(404)
                    return
                result.update(
                    {k: v[0] for k, v in urllib.parse.parse_qs(req.query).items()}
                )
                ok = "code" in result
                body = (
                    "<h2>인증 완료</h2><p>이 탭을 닫고 터미널로 돌아가세요.</p>"
                    if ok
                    else "<h2>인증 실패</h2><p>터미널을 확인하세요.</p>"
                )
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode("utf-8"))

            def log_message(self, *args) -> None:
                pass

        try:
            server = HTTPServer((redirect.hostname, redirect.port), Handler)
        except OSError as e:
            raise AuthError(
                f"콜백 서버를 열 수 없습니다 (포트 {redirect.port} 사용 중?): {e}"
            ) from e
        server.timeout = 5
        return server

    def _wait_for_callback(
        self, server: HTTPServer, result: dict[str, str], expected_state: str
    ) -> str:
        deadline = time.monotonic() + AUTH_TIMEOUT_SECONDS
        while "code" not in result and "error" not in result:
            if time.monotonic() > deadline:
                raise AuthError("인증 대기 시간(5분)이 초과되었습니다.")
            server.handle_request()

        if "error" in result:
            raise AuthError(f"Spotify 인증 거부: {result['error']}")
        if result.get("state") != expected_state:
            raise AuthError("state 불일치 — 콜백이 위조되었을 수 있습니다.")
        return result["code"]

    # ---- 토큰 관리 (헤드리스 동작 가능) ----

    def get_access_token(self) -> str:
        tokens = self._load()
        if tokens is None:
            raise AuthError("저장된 토큰이 없습니다. 먼저 `mixmaster auth`를 실행하세요.")
        if time.time() > tokens["expires_at"] - 60:
            tokens = self._refresh(tokens)
        return tokens["access_token"]

    def invalidate(self) -> None:
        """다음 get_access_token() 호출 시 강제 갱신 (예: API가 401을 반환한 경우)."""
        tokens = self._load()
        if tokens is not None:
            tokens["expires_at"] = 0

    def _refresh(self, tokens: dict) -> dict:
        resp = self._token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": self.client_id,
            }
        )
        # Spotify는 refresh token을 회전시킬 수 있다. 새 값이 없으면 기존 값 유지.
        if "refresh_token" not in resp:
            resp["refresh_token"] = tokens["refresh_token"]
        return self._store(resp)

    def _token_request(self, data: dict) -> dict:
        try:
            r = httpx.post(TOKEN_URL, data=data, timeout=30)
        except httpx.RequestError as e:
            raise AuthError(f"토큰 엔드포인트에 연결할 수 없습니다: {e}") from e
        if r.status_code != 200:
            raise AuthError(f"토큰 요청 실패 ({r.status_code}): {r.text}")
        return r.json()

    def _store(self, resp: dict) -> dict:
        tokens = {
            "access_token": resp["access_token"],
            "refresh_token": resp["refresh_token"],
            "expires_at": time.time() + resp["expires_in"],
            "scope": resp.get("scope", ""),
        }
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        # 처음부터 0600으로 만든 임시 파일에 쓰고 원자적으로 교체한다 —
        # 갱신 도중 죽어도 기존 토큰이 살아 있고, 권한이 열린 순간도 없다.
        tmp = self.token_path.with_name(self.token_path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(tokens, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.token_path)
        self._tokens = tokens
        return tokens

    def _load(self) -> dict | None:
        if self._tokens is None and self.token_path.exists():
            try:
                tokens = json.loads(self.token_path.read_text())
            except ValueError as e:
                raise AuthError(
                    f"토큰 파일이 손상되었습니다 ({self.token_path}). "
                    "`mixmaster auth`로 재인증하세요."
                ) from e
            required = ("access_token", "refresh_token", "expires_at")
            if not isinstance(tokens, dict) or any(k not in tokens for k in required):
                raise AuthError(
                    f"토큰 파일 형식이 올바르지 않습니다 ({self.token_path}). "
                    "`mixmaster auth`로 재인증하거나, 이 도구가 만든 tokens.json을 "
                    "그대로 복사하세요."
                )
            self._tokens = tokens
        return self._tokens
