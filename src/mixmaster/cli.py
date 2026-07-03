"""mixmaster CLI: auth / sync / stats."""

from __future__ import annotations

import argparse
import sys

from . import enrich as enrich_mod
from . import sync as sync_mod
from .config import ConfigError, load_config
from .db import Database
from .enrichment.base import EnrichmentError
from .enrichment.freqblog import FreqBlogAdapter
from .spotify.auth import AuthError, SpotifyAuth
from .spotify.client import SpotifyAPIError, SpotifyClient


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="mixmaster",
        description="Spotify 좋아요 곡을 DJ 관점으로 정렬해 플레이리스트를 만드는 도구",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("auth", help="Spotify OAuth 인증 (브라우저 필요)")
    p_sync = sub.add_parser("sync", help="좋아요 곡 + 아티스트 장르를 SQLite로 동기화")
    p_sync.add_argument(
        "--full",
        action="store_true",
        help="전체 라이브러리 재스캔 (좋아요 해제된 곡 감지)",
    )
    p_enrich = sub.add_parser(
        "enrich", help="pending 곡에 BPM/키/무드 보강 (FreqBlog)"
    )
    p_enrich.add_argument(
        "--limit", type=int, default=None, help="이번 실행에서 처리할 최대 곡 수"
    )
    sub.add_parser("stats", help="DB 현황 출력")
    args = parser.parse_args()

    try:
        _run(args)
    except (ConfigError, AuthError, SpotifyAPIError, EnrichmentError) as e:
        print(f"오류: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n중단됨 — 재실행하면 이어서 진행됩니다.", file=sys.stderr)
        sys.exit(130)


def _run(args: argparse.Namespace) -> None:
    cfg = load_config()
    auth = SpotifyAuth(cfg.client_id, cfg.redirect_uri, cfg.token_path)

    if args.command == "auth":
        auth.authorize()
        with SpotifyClient(auth) as client:
            me = client.me()
        print(f"인증 완료: {me.get('display_name') or me['id']}")
        return

    db = Database(cfg.db_path)
    try:
        if args.command == "sync":
            with SpotifyClient(auth) as client:
                print("좋아요 곡 동기화 중...")
                t = sync_mod.sync_liked_tracks(client, db, full=args.full)
                print("아티스트 장르 수집 중...")
                g = sync_mod.sync_artist_genres(client, db)
            print(
                f"완료: 신규 {t['added']}곡, 갱신 {t['refreshed']}곡"
                + (f", 좋아요 해제 {t['removed']}곡" if args.full else "")
                + (f", 제외 {t['skipped']}곡 (로컬 파일 등)" if t["skipped"] else "")
                + f" / 아티스트 장르 {g['fetched']}명 수집"
                + (f" (조회 불가 {g['failed']}명)" if g["failed"] else "")
                + (
                    " — rate limit로 중단, 다음 sync에서 이어서 수집"
                    if g["rate_limited"]
                    else ""
                )
            )
        elif args.command == "enrich":
            if not cfg.freqblog_api_key:
                raise ConfigError(
                    "FreqBlog API 키가 없습니다. config.toml [enrichment] "
                    "freqblog_api_key 또는 FREQBLOG_API_KEY를 설정하세요."
                )
            adapter = FreqBlogAdapter(cfg.freqblog_api_key)
            try:
                print("보강 중 (FreqBlog)...")
                r = enrich_mod.enrich_pending(adapter, db, limit=args.limit)
            finally:
                adapter.close()
            print(
                f"완료: 보강 {r['enriched']}곡, 분석 대기 {r['queued']}곡"
                + (f", 부분 보강(재조회 예정) {r['partial']}곡" if r["partial"] else "")
                + (f", 실패 {r['failed']}곡" if r["failed"] else "")
                + (" — rate limit로 중단, 다음 실행에서 이어짐" if r["rate_limited"] else "")
            )
        elif args.command == "stats":
            s = db.stats()
            print(f"좋아요 곡:        {s['liked_tracks']:>6}")
            print(f"좋아요 해제:      {s['unliked_tracks']:>6}")
            print(f"아티스트:         {s['artists']:>6}")
            print(f"  장르 수집됨:    {s['artists_with_genres']:>6}")
            print(f"보강 완료:        {s['enriched']:>6}")
            print(f"보강 대기:        {s['enrichment_pending']:>6}")
            print(f"보강 실패:        {s['enrichment_failed']:>6}")
    finally:
        db.close()
