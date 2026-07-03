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
from .spotify.client import SpotifyAPIError, SpotifyClient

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


def sync_artist_genres(client: SpotifyClient, db: Database) -> dict[str, Any]:
    """아티스트 장르 수집. 2026-02 변경으로 배치 조회가 제거되어 단건씩 돈다.

    50건마다 커밋하므로 중단 후 재실행하면 미조회분만 이어서 조회한다.
    """
    missing = db.artist_ids_missing_genres()
    fetched = failed = 0
    rate_limited = False
    for i, artist_id in enumerate(missing, 1):
        try:
            artist = client.get_artist(artist_id)
        except SpotifyAPIError as e:
            if e.status_code in (400, 404):
                # 삭제되었거나 조회 불가한 아티스트 — 빈 배열로 기록해
                # 다음 동기화에서 무한 재시도하지 않게 한다.
                db.set_artist_genres(artist_id, None, [])
                failed += 1
                continue
            if e.status_code == 429:
                # Development Mode 일일 쿼터 소진(단건 조회 강제라 아티스트가
                # 많으면 첫 수집은 며칠에 나눠 돈다). 트랙 동기화는 이미 끝난
                # 상태이므로 실패가 아니라 '여기까지'로 마무리한다.
                rate_limited = True
                print(
                    f"  rate limit — 장르 수집을 {fetched + failed}/{len(missing)}"
                    f"에서 중단합니다. 다음 sync에서 이어서 수집합니다. ({e})"
                )
                break
            db.commit()
            raise
        db.set_artist_genres(artist["id"], artist["name"], artist.get("genres") or [])
        fetched += 1
        if i % 50 == 0:
            db.commit()
            print(f"  장르 수집: {i}/{len(missing)}")
    db.commit()
    if missing and not rate_limited:
        print(f"  장르 수집: {len(missing)}/{len(missing)}")
    return {
        "missing": len(missing),
        "fetched": fetched,
        "failed": failed,
        "rate_limited": rate_limited,
    }
