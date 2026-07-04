"""Phase 1: 좋아요 곡 + 아티스트 장르 수집.

페이지 단위로 커밋하므로 중단 후 재실행해도 안전하다(멱등 upsert).
증분 모드의 조기 중단(페이지 전체가 이미 같은 added_at으로 저장된 경우)은
최초 전체 수집이 완료된 뒤에만 허용한다 — 첫 동기화가 중간에 끊긴 채
재실행되면 첫 페이지만 보고 "다 아는 곡"이라며 나머지를 영영 건너뛰는
사고를 막기 위해서다. 재좋아요한 곡은 added_at이 갱신돼 최신 페이지에
다시 나타나므로 놓치지 않는다. 좋아요 해제 감지는 --full에서만 수행한다.
"""

from __future__ import annotations

from typing import Any

from .db import Database
from .lastfm import LastFmClient
from .musicbrainz import MusicBrainzClient
from .spotify.client import SpotifyClient

INITIAL_SYNC_DONE = "initial_sync_done"


def sync_liked_tracks(
    client: SpotifyClient, db: Database, *, full: bool = False
) -> dict[str, Any]:
    allow_early_stop = not full and db.get_meta(INITIAL_SYNC_DONE) == "1"
    counts = {"added": 0, "refreshed": 0, "skipped": 0}
    seen_ids: set[str] = set()
    totals: set[int] = set()
    total = 0
    stopped_early = False

    def ingest(page: dict) -> tuple[int, int]:
        """페이지를 upsert하고 (이미 알던 항목 수, 새로 반영한 항목 수)를 돌려준다."""
        known = unknown = 0
        for item in page["items"]:
            track = item.get("track") or {}
            if track.get("is_local") or not track.get("id"):
                counts["skipped"] += 1  # 로컬 파일 등 Spotify 카탈로그 밖의 항목
                continue
            track_id = track["id"]
            seen_ids.add(track_id)
            if db.has_track_version(track_id, item["added_at"]):
                known += 1
                continue
            unknown += 1
            exists = db.track_exists(track_id)
            album = track.get("album") or {}
            db.upsert_track(
                spotify_id=track_id,
                name=track["name"],
                album=album.get("name"),
                album_id=album.get("id"),
                isrc=(track.get("external_ids") or {}).get("isrc"),
                duration_ms=track.get("duration_ms"),
                added_at=item["added_at"],
            )
            artists = [a for a in track.get("artists") or [] if a.get("id")]
            for artist in artists:
                db.upsert_artist_stub(artist["id"], artist["name"])
            db.set_track_artists(track_id, [a["id"] for a in artists])
            if exists:
                counts["refreshed"] += 1
            else:
                counts["added"] += 1
        db.commit()
        return known, unknown

    for page in client.iter_saved_track_pages():
        total = page["total"]
        totals.add(total)
        known, unknown = ingest(page)
        done = min(page["offset"] + len(page["items"]), total)
        print(f"  트랙 동기화: {done}/{total}")
        # 실제로 대조된 항목이 전부 '아는 곡'일 때만 조기 중단한다.
        # 전부 스킵된 페이지(로컬 파일뿐)는 DB 상태의 증거가 아니다.
        if allow_early_stop and known > 0 and unknown == 0:
            stopped_early = True
            break

    # offset 페이지네이션 도중 라이브러리가 바뀌면(total 변화) 곡이 페이지
    # 경계에서 밀려 한 번도 안 보였을 수 있다. 그 상태로 좋아요 해제 처리를
    # 하면 멀쩡한 곡이 해제되므로 건너뛴다.
    library_shifted = len(totals) > 1
    removed = 0
    if full:
        if library_shifted:
            print(
                "  경고: 동기화 중 라이브러리가 변경되어 좋아요 해제 감지를 "
                "건너뜁니다. --full을 다시 실행하세요."
            )
        else:
            # total이 변하지 않는 이동(걷는 도중의 재좋아요, 해제+새 좋아요)은
            # 위 guard에 안 걸린다. 새 항목은 항상 목록 맨 위(최신순)에 생기므로
            # 첫 페이지를 한 번 더 읽어 반영한 뒤에 해제 처리를 한다.
            for page in client.iter_saved_track_pages():
                ingest(page)
                break
            removed = db.mark_unliked_except(seen_ids)
    if not stopped_early and not library_shifted:
        db.set_meta(INITIAL_SYNC_DONE, "1")

    return {"total": total, "removed": removed, **counts}


def sync_artist_tags(lastfm: LastFmClient, db: Database) -> dict[str, Any]:
    """아티스트 태그 수집 (Last.fm artist.getTopTags).

    Spotify는 2026-02 이후 Dev Mode 앱에 장르를 항상 빈 배열로 반환해서
    (실측 602/602) 이 축은 Last.fm으로 대체됐다. 50명마다 커밋하고,
    중단 후 재실행하면 미조회분만 이어서 수집한다.
    """
    missing = db.artists_missing_tags()
    tagged = empty = 0
    try:
        for i, (artist_id, name) in enumerate(missing, 1):
            tags = lastfm.artist_top_tags(name)
            # 못 찾았거나(None) 태그가 없어도 빈 배열로 기록해 재시도 방지
            db.set_artist_genres(artist_id, None, tags or [])
            if tags:
                tagged += 1
            else:
                empty += 1
            if i % 50 == 0:
                db.commit()
                print(f"  태그 수집: {i}/{len(missing)}")
    finally:
        db.commit()  # 오류로 끊겨도 진행분 보존
    if missing:
        print(f"  태그 수집: {tagged + empty}/{len(missing)}")
    return {"missing": len(missing), "tagged": tagged, "empty": empty}


def sync_artist_countries(mb: MusicBrainzClient, db: Database) -> dict[str, Any]:
    """아티스트 국가 수집 (MusicBrainz).

    ISRC 등록 국가는 배급 경로를 따라가므로 국가 축은 아티스트 기준이
    맞다 (사용자 방침, 2026-07-04). 1req/s 제한이라 최초 백필 ~35분 —
    50명마다 커밋하고 중단 후 재실행하면 미조회분만 이어서 수집한다."""
    missing = db.artists_missing_country()
    found = unknown = 0
    try:
        for i, (artist_id, name) in enumerate(missing, 1):
            country = mb.artist_country(name)
            # 못 찾아도 ''로 기록해 재시도 방지 (태그 수집과 동일 패턴)
            db.set_artist_country(artist_id, country or "")
            if country:
                found += 1
            else:
                unknown += 1
            # 매 건 커밋 — 어차피 1req/s로 느려서 비용이 없고, 50건
            # 배치는 쓰기 잠금을 ~55초 쥐어 다른 프로세스를 죽인다
            db.commit()
            if i % 50 == 0:
                print(f"  국가 수집: {i}/{len(missing)}")
    finally:
        db.commit()  # 오류로 끊겨도 진행분 보존
    if missing:
        print(f"  국가 수집: {found + unknown}/{len(missing)}")
    return {"missing": len(missing), "found": found, "unknown": unknown}
