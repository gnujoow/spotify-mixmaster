"""Spotify OAuth 2.0 Authorization Code + PKCE.

No client secret is required, so this works identically on the Mac
(interactive auth) and on the Pi (headless refresh after copying the
token file over).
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
# playlist-read-private: needed for resequence to read the user's own
# private playlists. Adding a scope requires re-authenticating — run
# `mixmaster auth` on the Mac, then scp tokens.json to the Pi (after that,
# do not refresh from the Mac — refresh token rotation would conflict).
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

    # ---- Interactive authentication (requires a browser) ----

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

        # Bind the callback server before opening the browser — if the port
        # is already in use, we should fail right now, not after the user
        # finishes logging in.
        result: dict[str, str] = {}
        server = self._start_callback_server(result)
        try:
            print("Opening the Spotify login page in your browser.")
            print(f"If it doesn't open automatically, visit this URL:\n  {url}")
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
            # Cap the socket read so idle connections that never send data
            # (browser preconnects, port scanners) can't hold the
            # single-threaded server hostage indefinitely.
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
                    "<h2>Authentication complete</h2>"
                    "<p>You can close this tab and return to the terminal.</p>"
                    if ok
                    else "<h2>Authentication failed</h2><p>Check the terminal.</p>"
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
                f"Could not open the callback server (is port {redirect.port} "
                f"already in use?): {e}"
            ) from e
        server.timeout = 5
        return server

    def _wait_for_callback(
        self, server: HTTPServer, result: dict[str, str], expected_state: str
    ) -> str:
        deadline = time.monotonic() + AUTH_TIMEOUT_SECONDS
        while "code" not in result and "error" not in result:
            if time.monotonic() > deadline:
                raise AuthError("Timed out waiting for authentication (5 min).")
            server.handle_request()

        if "error" in result:
            raise AuthError(f"Spotify authentication denied: {result['error']}")
        if result.get("state") != expected_state:
            raise AuthError("State mismatch — the callback may have been forged.")
        return result["code"]

    # ---- Token management (works headlessly) ----

    def get_access_token(self) -> str:
        tokens = self._load()
        if tokens is None:
            raise AuthError("No stored tokens found. Run `mixmaster auth` first.")
        if time.time() > tokens["expires_at"] - 60:
            tokens = self._refresh(tokens)
        return tokens["access_token"]

    def invalidate(self) -> None:
        """Force a refresh on the next get_access_token() call (e.g. after
        the API returns 401)."""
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
        # Spotify may rotate the refresh token. If no new one is given, keep the old one.
        if "refresh_token" not in resp:
            resp["refresh_token"] = tokens["refresh_token"]
        return self._store(resp)

    def _token_request(self, data: dict) -> dict:
        try:
            r = httpx.post(TOKEN_URL, data=data, timeout=30)
        except httpx.RequestError as e:
            raise AuthError(f"Could not connect to the token endpoint: {e}") from e
        if r.status_code != 200:
            raise AuthError(f"Token request failed ({r.status_code}): {r.text}")
        return r.json()

    def _store(self, resp: dict) -> dict:
        tokens = {
            "access_token": resp["access_token"],
            "refresh_token": resp["refresh_token"],
            "expires_at": time.time() + resp["expires_in"],
            "scope": resp.get("scope", ""),
        }
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file created with 0600 from the start, then replace
        # atomically — if the process dies mid-refresh the old tokens survive,
        # and permissions are never briefly wide open.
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
                    f"Token file is corrupted ({self.token_path}). "
                    "Re-authenticate with `mixmaster auth`."
                ) from e
            required = ("access_token", "refresh_token", "expires_at")
            if not isinstance(tokens, dict) or any(k not in tokens for k in required):
                raise AuthError(
                    f"Token file has an invalid format ({self.token_path}). "
                    "Re-authenticate with `mixmaster auth`, or copy over a "
                    "tokens.json generated by this tool as-is."
                )
            self._tokens = tokens
        return self._tokens
