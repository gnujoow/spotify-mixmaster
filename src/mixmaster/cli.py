"""mixmaster CLI: auth / sync / enrich / classify / stats."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import classify as classify_mod
from . import enrich as enrich_mod
from . import sequence as sequence_mod
from . import sync as sync_mod
from .config import ConfigError, load_config
from .db import Database
from .enrichment.base import EnrichmentError
from .enrichment.freqblog import FreqBlogAdapter
from .lastfm import LastFmClient, LastFmError
from .musicbrainz import MusicBrainzClient, MusicBrainzError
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
    p_seq = sub.add_parser(
        "sequence", help="DJ 셋 트랙리스트 생성 (YAML 규칙 기반, dry-run)"
    )
    p_seq.add_argument(
        "--rules", type=Path, default=Path("config/sequence.yaml"),
        help="시퀀싱 규칙 YAML 경로",
    )
    p_seq.add_argument("--minutes", type=int, help="셋 길이 (분, 기본은 YAML)")
    p_seq.add_argument("--tracks", type=int, help="곡 수 지정 (--minutes보다 우선)")
    p_seq.add_argument(
        "--slot", action="append", dest="slots",
        help="DJ 슬롯 필터 (반복 지정 가능, 기본은 YAML)",
    )
    p_seq.add_argument(
        "--bucket", action="append", dest="buckets",
        help="장르 버킷 필터 (반복 = OR, 'k+rnb'처럼 +는 교집합)",
    )
    p_seq.add_argument(
        "--country", action="append", dest="countries", metavar="CC",
        help="ISRC 등록 국가 필터 (예: KR — 반복 지정 가능)",
    )
    p_seq.add_argument("--curve", help="에너지 곡선 이름 (YAML curves 항목)")
    p_seq.add_argument("--seed-track", help="이 곡(spotify id)으로 시작")
    p_seq.add_argument(
        "--require-track", action="append", dest="require_tracks",
        metavar="ID",
        help="이 곡(spotify id)을 반드시 포함 — 초안/랜드마크. 반복 지정 가능. "
             "에너지 곡선에 맞는 위치로 분산 배치됨 (슬롯/버킷 필터 면제)",
    )
    p_seq.add_argument(
        "--from-playlist", metavar="REF", dest="from_playlist",
        help="플레이리스트(URL/ID)의 곡들을 초안으로 읽어 반드시 포함 "
             "(--require-track과 합쳐짐). 토큰 필요 — Pi에서만",
    )
    p_seq.add_argument(
        "--seed", type=int, help="난수 시드 — 지정하면 같은 조건에서 같은 셋"
    )
    p_seq.add_argument(
        "--create", metavar="NAME",
        help="결과를 이 이름의 비공개 Spotify 플레이리스트로 생성 "
             "(토큰이 있는 곳 — 운영은 Pi — 에서 실행할 것)",
    )
    p_seq.add_argument(
        "--description", metavar="TEXT",
        help="--create 시 설명란 앞부분 (Hermes가 지은 문구 등). "
             "생성 조건 요약이 뒤에 자동으로 붙음",
    )
    p_seq.add_argument(
        "--json", action="store_true",
        help="사람용 리포트 대신 구조화 JSON 출력 (Hermes 연동용)",
    )
    p_seq.add_argument(
        "--json-out", metavar="PATH", type=Path, dest="json_out",
        help="--json 페이로드를 stdout 대신 이 파일에 저장하고 후보 요약만 "
             "출력 — 에이전트 터미널 도구의 출력 잘림(truncation) 회피용. "
             "상세는 jq로 파일에서 조금씩 읽을 것",
    )
    p_seq.add_argument(
        "--candidates", type=int, default=1, metavar="N",
        help="후보 셋 N개 생성 (각자 seed 포함 — 고른 뒤 --seed로 재현)",
    )
    p_res = sub.add_parser(
        "resequence", help="기존 플레이리스트를 시퀀싱 규칙으로 재배열"
    )
    p_res.add_argument("playlist", help="플레이리스트 ID, URL 또는 URI")
    p_res.add_argument(
        "--rules", type=Path, default=Path("config/sequence.yaml"),
        help="시퀀싱 규칙 YAML 경로",
    )
    p_res.add_argument("--curve", help="에너지 곡선 이름 (YAML curves 항목)")
    p_res.add_argument(
        "--seed", type=int, help="난수 시드 — 지정하면 같은 조건에서 같은 순서"
    )
    p_res.add_argument(
        "--apply", action="store_true",
        help="원본 플레이리스트 순서를 덮어씀 (미지정 시 dry-run)",
    )
    p_res.add_argument(
        "--create", metavar="NAME",
        help="원본은 두고 이 이름의 새 플레이리스트로 생성",
    )
    sub.add_parser("stats", help="DB 현황 출력")
    args = parser.parse_args()

    try:
        _run(args)
    except (
        ConfigError, AuthError, SpotifyAPIError, EnrichmentError, LastFmError,
        MusicBrainzError, sequence_mod.SequenceError,
    ) as e:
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
            if db.artists_missing_country():
                print("아티스트 국가 수집 중 (MusicBrainz, 1req/s)...")
                mb = MusicBrainzClient()
                try:
                    c = sync_mod.sync_artist_countries(mb, db)
                finally:
                    mb.close()
                summary += (
                    f" / 아티스트 국가 {c['found']}명"
                    + (f" (불명 {c['unknown']}명)" if c["unknown"] else "")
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
        elif args.command == "sequence":
            if args.candidates > 1 and args.create:
                raise sequence_mod.SequenceError(
                    "--candidates와 --create는 함께 못 씁니다 — 후보를 고른 뒤 "
                    "그 seed로 --create를 재실행하세요."
                )
            if args.create and (args.json or args.json_out):
                raise sequence_mod.SequenceError(
                    "--create는 --json/--json-out과 함께 못 씁니다 (JSON 출력 "
                    "후 생성이 조용히 생략됨) — 후보를 고른 뒤 그 seed로 "
                    "--create를 재실행하세요."
                )
            require_ids = set(args.require_tracks or [])
            if args.from_playlist:
                pl_id = sequence_mod.parse_playlist_ref(args.from_playlist)
                with SpotifyClient(auth) as client:
                    for page in client.iter_playlist_items(pl_id):
                        for item in page.get("items", []):
                            tr = item.get("track") or {}
                            if tr.get("id") and not tr.get("is_local"):
                                require_ids.add(tr["id"])
                if not require_ids:
                    raise sequence_mod.SequenceError(
                        "초안 플레이리스트에서 곡을 못 읽었습니다 — ID 확인, "
                        "또는 재인증 필요 (playlist-read-private 스코프)."
                    )
                print(f"초안 {len(require_ids)}곡을 읽었습니다 (반드시 포함).")
            results = []
            for i in range(max(args.candidates, 1)):
                seed_i = args.seed + i if args.seed is not None else None
                results.append(sequence_mod.make_set(
                    db, args.rules,
                    minutes=args.minutes, tracks=args.tracks,
                    slots=args.slots, buckets=args.buckets,
                    countries=args.countries, curve=args.curve,
                    seed_track_id=args.seed_track, seed=seed_i,
                    require_ids=require_ids,
                ))
            if args.json or args.json_out:
                rules = sequence_mod.load_rules(args.rules)
                payload = {
                    "pool_size": results[0]["pool_size"],
                    "candidates": [
                        sequence_mod.set_payload(r, rules) for r in results
                    ],
                }
                text = json.dumps(payload, ensure_ascii=False)
                if args.json_out:
                    args.json_out.write_text(text, encoding="utf-8")
                    print(
                        f"JSON 저장됨: {args.json_out} "
                        f"({len(text.encode('utf-8'))}바이트, "
                        f"풀 {payload['pool_size']}곡)"
                    )
                    for i, c in enumerate(payload["candidates"]):
                        warns = sum(1 for x in c["transitions"] if x["warn"])
                        print(
                            f"  후보{i}: seed={c['seed']} "
                            + ("완성" if c["complete"]
                               else f"미완성 {len(c['tracks'])}/{c['requested']}곡")
                            + f" {len(c['tracks'])}곡 {c['minutes']}분"
                            f" 부스트 {c['boosts']} 경고 {warns}"
                            f" Δbpm평균 {c['avg_bpm_pct']}%"
                        )
                else:
                    print(text)
                return
            for r in results:
                print(
                    f"풀 {r['pool_size']}곡 → {len(r['tracks'])}곡 셋 "
                    f"(곡선: {r['curve']}, seed {r['seed']}, 규칙: {args.rules})\n"
                )
                print(r["report"])
                if len(r["tracks"]) < r["requested"]:
                    print(
                        f"\n주의: 제약 안에서 {r['requested']}곡을 못 채우고 "
                        f"{len(r['tracks'])}곡에서 멈췄습니다 (미완성) — 필터를 "
                        "넓히거나 규칙을 완화해 보세요."
                    )
                if len(results) > 1:
                    print("\n" + "=" * 72 + "\n")
            r = results[0]
            if args.create:
                desc = sequence_mod.describe_set(
                    r, slots=args.slots, buckets=args.buckets, seed=r["seed"]
                )
                if args.description:
                    desc = f"{args.description} · {desc}"[:300]
                name = r["playlist_prefix"] + args.create
                with SpotifyClient(auth) as client:
                    playlist = sequence_mod.publish_set(
                        client, r["tracks"], name, desc
                    )
                url = playlist.get("external_urls", {}).get("spotify", "")
                print(f"\n플레이리스트 생성됨: {name} {url}")
        elif args.command == "resequence":
            playlist_id = sequence_mod.parse_playlist_ref(args.playlist)
            with SpotifyClient(auth) as client:
                ids = []
                for page in client.iter_playlist_items(playlist_id):
                    for item in page.get("items", []):
                        tr = item.get("track") or {}
                        if tr.get("id") and not tr.get("is_local"):
                            ids.append(tr["id"])
                if not ids:
                    raise sequence_mod.SequenceError(
                        "플레이리스트에서 곡을 못 읽었습니다 — ID 확인, "
                        "또는 재인증 필요 (playlist-read-private 스코프)."
                    )
                r = sequence_mod.make_reorder(
                    db.tracks_for_sequence(), ids, args.rules,
                    curve=args.curve, seed=args.seed,
                )
                print(
                    f"플레이리스트 {len(ids)}곡 → 재배열 {len(r['tracks'])}곡 "
                    f"(곡선: {r['curve']})\n"
                )
                print(r["report"])
                if r["leftover"]:
                    print(
                        f"\n제약 안에서 못 이어붙인 {len(r['leftover'])}곡은 "
                        "뒤에 그대로 붙입니다:"
                    )
                    for t in r["leftover"]:
                        print(f"  - {t.name} — {t.artist}")
                if r["unknown"]:
                    print(
                        f"\n믹싱 데이터가 없는 {len(r['unknown'])}곡은 맨 뒤에 "
                        "원래 순서대로 붙습니다 (보강 완료 후 다시 실행하면 편입)."
                    )
                uris = [f"spotify:track:{i}" for i in r["ordered_ids"]]
                if args.apply:
                    client.replace_playlist_items(playlist_id, uris)
                    print(f"\n적용 완료: 원본 순서를 덮어썼습니다 ({len(uris)}곡).")
                elif args.create:
                    name = r["playlist_prefix"] + args.create
                    playlist = client.create_playlist(
                        name, description="mixmaster resequence"
                    )
                    client.add_playlist_items(playlist["id"], uris)
                    url = playlist.get("external_urls", {}).get("spotify", "")
                    print(f"\n플레이리스트 생성됨: {name} {url}")
                else:
                    print("\n(dry-run — 적용하려면 --apply, 새로 만들려면 --create)")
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
