"""mixmaster CLI: auth / sync / enrich / classify / stats."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import classify as classify_mod
from . import enrich as enrich_mod
from . import sync as sync_mod
from .config import ConfigError, load_config
from .db import Database
from .enrichment.base import EnrichmentError
from .enrichment.freqblog import FreqBlogAdapter
from .lastfm import LastFmClient, LastFmError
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
    p_classify = sub.add_parser(
        "classify", help="장르 버킷 + DJ 슬롯 분류 (YAML 규칙 기반, 멱등)"
    )
    p_classify.add_argument(
        "--rules",
        type=Path,
        default=Path("config/classify.yaml"),
        help="분류 규칙 YAML 경로",
    )
    p_import = sub.add_parser(
        "import-musicae", help="Apify Musicae 액터 JSON 결과를 DB에 적재"
    )
    p_import.add_argument("file", type=Path, help="액터 내보내기 JSON 파일")
    sub.add_parser("stats", help="DB 현황 출력")
    args = parser.parse_args()

    try:
        _run(args)
    except (ConfigError, AuthError, SpotifyAPIError, EnrichmentError, LastFmError) as e:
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
            summary = (
                f"완료: 신규 {t['added']}곡, 갱신 {t['refreshed']}곡"
                + (f", 좋아요 해제 {t['removed']}곡" if args.full else "")
                + (f", 제외 {t['skipped']}곡 (로컬 파일 등)" if t["skipped"] else "")
            )
            if cfg.lastfm_api_key:
                print("아티스트 태그 수집 중 (Last.fm)...")
                lastfm = LastFmClient(cfg.lastfm_api_key)
                try:
                    g = sync_mod.sync_artist_tags(lastfm, db)
                finally:
                    lastfm.close()
                summary += (
                    f" / 아티스트 태그 {g['tagged']}명 수집"
                    + (f" (태그 없음 {g['empty']}명)" if g["empty"] else "")
                )
            else:
                print(
                    "  (Last.fm 키가 없어 아티스트 태그 수집을 건너뜁니다 — "
                    "config.toml [enrichment] lastfm_api_key 참고)"
                )
            print(summary)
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
        elif args.command == "import-musicae":
            from .enrichment.musicae import import_file

            r = import_file(db, args.file)
            print(
                f"임포트 완료: {r['imported']}곡"
                + (f", 카탈로그 미스 {r['miss']}곡 (재과금 방지용 기록)" if r["miss"] else "")
                + (f", 좋아요 목록 밖 {r['unmatched']}곡" if r["unmatched"] else "")
                + (f", 형식 불량 {r['bad']}건" if r["bad"] else "")
            )
            print("이제 `mixmaster classify`를 다시 돌리면 곡 단위 장르가 반영됩니다.")
        elif args.command == "classify":
            r = classify_mod.classify_all(db, args.rules)
            print(f"분류 완료: {r['total']}곡 (규칙: {args.rules})")
            print("  장르 버킷:")
            for bucket, n in sorted(r["buckets"].items(), key=lambda x: -x[1]):
                print(f"    {bucket:12} {n:>5}")
            print("  DJ 슬롯 (중복 허용):")
            for slot, n in sorted(r["slots"].items(), key=lambda x: -x[1]):
                print(f"    {slot:12} {n:>5}")
        elif args.command == "stats":
            s = db.stats()
            print(f"좋아요 곡:        {s['liked_tracks']:>6}")
            print(f"좋아요 해제:      {s['unliked_tracks']:>6}")
            print(f"아티스트:         {s['artists']:>6}")
            print(f"  태그 수집됨:    {s['artists_with_genres']:>6}")
            print(f"보강 완료:        {s['enriched']:>6}")
            print(f"보강 대기:        {s['enrichment_pending']:>6}")
            print(f"보강 실패:        {s['enrichment_failed']:>6}")
            print(f"분류됨:           {s['classified']:>6}")
            print(f"Musicae 분석:     {s['musicae']:>6}")
    finally:
        db.close()
