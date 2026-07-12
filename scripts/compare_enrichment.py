"""Musicae vs FreqBlog coverage/accuracy comparison (for Phase 2 adapter selection).

Draws a seeded random sample from Liked Songs and looks up the same tracks
across three sources:
- Musicae DJ API        GET /v2/audio-analysis/{spotify_id}
- Musicae Spotify-compatible   GET /v1/audio-features/{spotify_id}
- FreqBlog              GET /lookup?track=..&artist=..

The two Musicae RapidAPI products are separate subscriptions, so whichever
one isn't subscribed gets auto-skipped after detecting consecutive 401/403s.

Usage: uv run python scripts/compare_enrichment.py [--limit 50] [--seed 42]
Detailed results are saved to data/enrichment_comparison.json.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import time

import httpx

from mixmaster.config import load_config

MUSICAE_DJ_HOST = "dj-track-audio-analysis-api.p.rapidapi.com"
MUSICAE_SP_HOST = "spotify-extended-audio-features-api.p.rapidapi.com"
FREQBLOG_URL = "https://api.freqblog.com/lookup"
REQUEST_DELAY = 0.3  # seconds — don't hammer the free tier

# Spotify schema (key 0-11 + mode) → Camelot conversion table
_CAMELOT_MAJOR = ["8B", "3B", "10B", "5B", "12B", "7B", "2B", "9B", "4B", "11B", "6B", "1B"]
_CAMELOT_MINOR = ["5A", "12A", "7A", "2A", "9A", "4A", "11A", "6A", "1A", "8A", "3A", "10A"]


def camelot_from_spotify(key: int | None, mode: int | None) -> str | None:
    if key is None or mode is None or not 0 <= key <= 11:
        return None
    return _CAMELOT_MAJOR[key] if mode == 1 else _CAMELOT_MINOR[key]


def sample_tracks(db_path, n: int, seed: int) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT t.spotify_id, t.name, t.isrc, t.duration_ms, a.name AS artist
           FROM tracks t
           JOIN track_artists ta ON ta.track_id = t.spotify_id AND ta.position = 0
           JOIN artists a ON a.spotify_id = ta.artist_id
           WHERE t.is_liked = 1"""
    ).fetchall()
    conn.close()
    random.seed(seed)
    return [dict(r) for r in random.sample(rows, min(n, len(rows)))]


class Source:
    """Per-source lookup + auto-disable on consecutive auth failures."""

    def __init__(self, name: str):
        self.name = name
        self.disabled: str | None = None
        self._auth_failures = 0

    def fetch(self, http: httpx.Client, track: dict) -> dict:
        if self.disabled:
            return {"status": "skipped"}
        started = time.monotonic()
        resp = None
        for attempt in range(2):  # retry once for cold-cache timeouts
            try:
                resp = self._request(http, track)
                break
            except httpx.RequestError as e:
                if attempt == 1:
                    return {"status": "error", "detail": str(e)}
                time.sleep(1)
        ms = int((time.monotonic() - started) * 1000)
        if resp.status_code in (401, 403):
            self._auth_failures += 1
            if self._auth_failures >= 2:
                self.disabled = f"HTTP {resp.status_code}: {resp.text[:120]}"
            return {"status": resp.status_code, "detail": resp.text[:200], "ms": ms}
        self._auth_failures = 0
        if resp.status_code != 200:
            return {"status": resp.status_code, "detail": resp.text[:200], "ms": ms}
        try:
            data = resp.json()
        except ValueError:
            return {"status": "bad_json", "detail": resp.text[:200], "ms": ms}
        parsed = self._parse(data)
        parsed.update({"status": 200, "ms": ms, "raw": data})
        return parsed

    def _request(self, http: httpx.Client, track: dict) -> httpx.Response:
        raise NotImplementedError

    def _parse(self, data: dict) -> dict:
        raise NotImplementedError


class MusicaeDJ(Source):
    def __init__(self, api_key: str):
        super().__init__("musicae_dj")
        self._headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": MUSICAE_DJ_HOST}

    def _request(self, http, track):
        return http.get(
            f"https://{MUSICAE_DJ_HOST}/v2/audio-analysis/{track['spotify_id']}",
            headers=self._headers,
        )

    def _parse(self, data):
        rhythm = data.get("rhythm") or {}
        harmony = data.get("harmony") or {}
        score = data.get("score") or {}
        mood = data.get("mood") or {}
        return {
            "bpm": rhythm.get("bpm"),
            "camelot": harmony.get("camelot"),
            "energy": score.get("energy"),
            "mood": mood.get("label"),
            "genre": None,
        }


class MusicaeSpotify(Source):
    def __init__(self, api_key: str):
        super().__init__("musicae_spotify")
        self._headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": MUSICAE_SP_HOST}

    def _request(self, http, track):
        return http.get(
            f"https://{MUSICAE_SP_HOST}/v1/audio-features/{track['spotify_id']}",
            headers=self._headers,
        )

    def _parse(self, data):
        return {
            "bpm": data.get("tempo"),
            "camelot": camelot_from_spotify(data.get("key"), data.get("mode")),
            "energy": data.get("energy"),
            "mood": None,
            "genre": None,
            "valence": data.get("valence"),
        }


class FreqBlog(Source):
    def __init__(self, api_key: str):
        super().__init__("freqblog")
        self._headers = {"X-Api-Key": api_key}

    def _request(self, http, track):
        return http.get(
            FREQBLOG_URL,
            params={"track": track["name"], "artist": track["artist"]},
            headers=self._headers,
        )

    def _parse(self, data):
        # Field names may fall outside the documented cases, so try common names in order
        def pick(*names):
            for n in names:
                if data.get(n) is not None:
                    return data[n]
            return None

        return {
            "bpm": pick("bpm", "tempo"),
            "camelot": pick("camelot", "camelot_key"),
            "energy": pick("energy"),
            "mood": pick("mood"),
            "genre": pick("genre", "genres"),
            "isrc": pick("isrc"),
        }


def bpm_match(a, b) -> bool | None:
    if not a or not b:
        return None
    a, b = float(a), float(b)
    for factor in (1.0, 2.0, 0.5):  # allow half/double-time matches
        if abs(a * factor - b) / max(a * factor, b) <= 0.03:
            return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    cfg = load_config()
    if not (cfg.musicae_api_key and cfg.freqblog_api_key):
        raise SystemExit("config.toml [enrichment] must have both API keys set.")

    tracks = sample_tracks(cfg.db_path, args.limit, args.seed)
    sources = [
        MusicaeDJ(cfg.musicae_api_key),
        MusicaeSpotify(cfg.musicae_api_key),
        FreqBlog(cfg.freqblog_api_key),
    ]

    rows = []
    with httpx.Client(timeout=30) as http:
        for i, track in enumerate(tracks, 1):
            row = {"track": track}
            for src in sources:
                row[src.name] = src.fetch(http, track)
                time.sleep(REQUEST_DELAY)
            rows.append(row)
            marks = " ".join(
                f"{src.name.split('_')[-1]}:{'O' if row[src.name].get('status') == 200 else 'X'}"
                for src in sources
            )
            print(f"[{i}/{len(tracks)}] {track['artist']} - {track['name']}  {marks}")

    # ---- Re-poll FreqBlog 202s (on-demand analysis queued): wait a few minutes, up to 2 retries ----
    freq = next(s for s in sources if s.name == "freqblog")
    for repoll in range(1, 3):
        pending = [r for r in rows if r["freqblog"].get("status") == 202]
        if not pending or freq.disabled:
            break
        wait = 180
        print(f"\n{len(pending)} tracks pending FreqBlog analysis — re-polling in {wait}s ({repoll}/2)")
        time.sleep(wait)
        with httpx.Client(timeout=30) as http:
            for r in pending:
                result = freq.fetch(http, r["track"])
                if result.get("status") == 200:
                    result["after_ingest"] = True
                    r["freqblog"] = result
                time.sleep(REQUEST_DELAY)

    # ---- Summary ----
    out = {"sample": len(rows), "sources": {}, "agreement": {}, "rows": rows}
    print("\n=== Coverage ===")
    for src in sources:
        hits = [r for r in rows if r[src.name].get("status") == 200 and r[src.name].get("bpm")]
        misses = [r for r in rows if r[src.name].get("status") not in (200, "skipped")]
        latencies = sorted(r[src.name]["ms"] for r in rows if "ms" in r[src.name])
        median = latencies[len(latencies) // 2] if latencies else None
        out["sources"][src.name] = {
            "hits": len(hits),
            "coverage": round(len(hits) / len(rows) * 100, 1),
            "median_ms": median,
            "disabled": src.disabled,
        }
        # Field fill rate — how often each axis actually has a value among 200 responses
        fills = {}
        ok_rows = [r[src.name] for r in rows if r[src.name].get("status") == 200]
        for field in ("bpm", "camelot", "energy", "mood", "genre"):
            filled = sum(1 for r in ok_rows if r.get(field) not in (None, "", []))
            fills[field] = f"{filled}/{len(ok_rows)}"
        out["sources"][src.name]["fills"] = fills
        ingested = sum(1 for r in rows if r[src.name].get("after_ingest"))
        note = f" (disabled: {src.disabled})" if src.disabled else ""
        if ingested:
            note += f" [{ingested} tracks filled by re-poll]"
        print(
            f"{src.name:18} {len(hits)}/{len(rows)} ({len(hits)/len(rows)*100:.0f}%)"
            f"  median response {median}ms{note}"
        )
        print(f"    fill rate: {fills}")
        for r in misses[:10]:
            t = r["track"]
            print(f"    miss[{r[src.name].get('status')}] {t['artist']} - {t['name']}")

    print("\n=== Cross-source agreement (tracks where both responded) ===")
    pairs = [
        ("musicae_dj", "freqblog"),
        ("musicae_spotify", "freqblog"),
        ("musicae_dj", "musicae_spotify"),
    ]
    for a, b in pairs:
        both = [
            r for r in rows
            if r[a].get("status") == 200 and r[b].get("status") == 200
            and r[a].get("bpm") and r[b].get("bpm")
        ]
        if not both:
            continue
        bpm_ok = sum(1 for r in both if bpm_match(r[a]["bpm"], r[b]["bpm"]))
        cam = [r for r in both if r[a].get("camelot") and r[b].get("camelot")]
        cam_ok = sum(1 for r in cam if r[a]["camelot"] == r[b]["camelot"])
        out["agreement"][f"{a}~{b}"] = {
            "n": len(both), "bpm": bpm_ok, "camelot_n": len(cam), "camelot": cam_ok,
        }
        cam_txt = f", Camelot match {cam_ok}/{len(cam)}" if cam else ""
        print(f"{a} ~ {b}: BPM match {bpm_ok}/{len(both)}{cam_txt}")

    result_path = cfg.data_dir / "enrichment_comparison.json"
    result_path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    print(f"\nDetailed results saved: {result_path}")


if __name__ == "__main__":
    main()
