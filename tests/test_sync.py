import pytest

from mixmaster.db import Database
from mixmaster.spotify.client import SpotifyAPIError
from mixmaster.sync import sync_artist_genres, sync_liked_tracks


class FakeClient:
    """iter_saved_track_pages / get_artist만 흉내내는 가짜 클라이언트."""

    def __init__(self, items, artists=None, page_size=2):
        self.items = items
        self.artists = artists or {}
        self.page_size = page_size
        self.pages_served = 0

    def iter_saved_track_pages(self):
        total = len(self.items)
        for offset in range(0, max(total, 1), self.page_size):
            chunk = self.items[offset : offset + self.page_size]
            self.pages_served += 1
            yield {
                "items": chunk,
                "total": total,
                "offset": offset,
                "next": "..." if offset + self.page_size < total else None,
            }

    def get_artist(self, artist_id):
        artist = self.artists.get(artist_id)
        if artist is None:
            raise SpotifyAPIError("not found", status_code=404)
        return artist


def make_item(track_id, added_at="2026-07-01T00:00:00Z", artists=None, is_local=False):
    return {
        "added_at": added_at,
        "track": {
            "id": None if is_local else track_id,
            "name": f"Song {track_id}",
            "is_local": is_local,
            "duration_ms": 180_000,
            "album": {"name": "Album", "id": "al1"},
            "external_ids": {"isrc": "KRA000000001"},
            "artists": artists or [{"id": "a1", "name": "Artist One"}],
        },
    }


@pytest.fixture
def db():
    d = Database(":memory:")
    yield d
    d.close()


def test_first_sync_inserts_everything(db):
    client = FakeClient([make_item("t1"), make_item("t2"), make_item("t3")])
    result = sync_liked_tracks(client, db)
    assert result["added"] == 3
    assert db.stats()["liked_tracks"] == 3
    assert db.stats()["artists"] == 1


def test_incremental_sync_stops_at_known_page(db):
    items = [make_item(f"t{i}", added_at=f"2026-07-0{i}T00:00:00Z") for i in range(1, 7)]
    sync_liked_tracks(FakeClient(items), db)

    client = FakeClient(items)
    result = sync_liked_tracks(client, db)
    assert result["added"] == 0
    assert client.pages_served == 1  # 첫 페이지가 전부 기존 곡이라 즉시 중단


def test_interrupted_first_sync_resumes_fully(db):
    items = [make_item(f"t{i}", added_at=f"2026-07-{i:02d}T00:00:00Z") for i in range(1, 7)]

    class Interrupted(Exception):
        pass

    class InterruptingClient(FakeClient):
        """페이지 1 커밋 직후 네트워크가 끊긴 상황."""

        def iter_saved_track_pages(self):
            for i, page in enumerate(super().iter_saved_track_pages()):
                if i == 1:
                    raise Interrupted()
                yield page

    with pytest.raises(Interrupted):
        sync_liked_tracks(InterruptingClient(items), db)
    assert db.stats()["liked_tracks"] == 2  # 페이지 1만 커밋됨

    # 재실행: 첫 페이지가 전부 아는 곡이어도 조기 중단하지 않고 끝까지 걷는다
    client = FakeClient(items)
    result = sync_liked_tracks(client, db)
    assert result["added"] == 4
    assert client.pages_served == 3

    # 완주한 뒤에야 증분 조기 중단이 켜진다
    client2 = FakeClient(items)
    sync_liked_tracks(client2, db)
    assert client2.pages_served == 1


def test_incremental_sync_picks_up_new_likes(db):
    old = [make_item("t1", added_at="2026-06-01T00:00:00Z")]
    sync_liked_tracks(FakeClient(old), db)

    new_first = [make_item("t2", added_at="2026-07-01T00:00:00Z")] + old
    result = sync_liked_tracks(FakeClient(new_first), db)
    assert result["added"] == 1


def test_reliked_track_is_refreshed_not_added(db):
    sync_liked_tracks(FakeClient([make_item("t1", added_at="2026-06-01T00:00:00Z")]), db)
    result = sync_liked_tracks(
        FakeClient([make_item("t1", added_at="2026-07-01T00:00:00Z")]), db
    )
    assert result["added"] == 0
    assert result["refreshed"] == 1


def test_full_sync_marks_unliked(db):
    sync_liked_tracks(FakeClient([make_item("t1"), make_item("t2")]), db)
    result = sync_liked_tracks(FakeClient([make_item("t1")]), db, full=True)
    assert result["removed"] == 1
    assert db.stats()["liked_tracks"] == 1


def test_full_sync_skips_unlike_when_library_shifts(db):
    items = [make_item(f"t{i}") for i in range(1, 5)]
    sync_liked_tracks(FakeClient(items), db)

    class ShiftingClient(FakeClient):
        """페이지 사이에 total이 변한 (동기화 도중 좋아요/해제) 시나리오."""

        def iter_saved_track_pages(self):
            for i, page in enumerate(super().iter_saved_track_pages()):
                if i > 0:
                    page = {**page, "total": page["total"] - 1}
                yield page

    result = sync_liked_tracks(ShiftingClient(items[:3]), db, full=True)
    assert result["removed"] == 0  # 오탐 방지를 위해 해제 감지를 건너뜀
    assert db.stats()["liked_tracks"] == 4


def test_all_skipped_page_does_not_early_stop(db):
    sync_liked_tracks(FakeClient([make_item("t1", added_at="2026-06-01T00:00:00Z")]), db)

    # 첫 페이지가 전부 로컬 파일이어도 '아는 곡'의 증거가 아니므로
    # 그 아래 페이지의 재좋아요를 놓치지 않는다
    items = [
        make_item("l1", is_local=True),
        make_item("l2", is_local=True),
        make_item("t1", added_at="2026-07-01T00:00:00Z"),
    ]
    client = FakeClient(items)
    result = sync_liked_tracks(client, db)
    assert result["refreshed"] == 1
    assert client.pages_served == 2


def test_full_sync_refetches_first_page_before_unlike(db):
    # --full 걷기 도중 재좋아요된 곡이 맨 위로 이동해 걷기에서 빠진 상황
    # (total은 그대로라 totals guard에 안 걸림). 해제 처리 전 첫 페이지
    # 재조회에서 잡혀야 한다.
    sync_liked_tracks(FakeClient([make_item(t) for t in ("A", "B", "C", "D")]), db)

    class RelikedMidFull:
        def __init__(self):
            self.calls = 0

        def iter_saved_track_pages(self):
            self.calls += 1
            if self.calls == 1:
                # 걷기: C가 페이지 경계에서 밀려 안 보인다
                yield {"items": [make_item("A"), make_item("B")], "total": 4,
                       "offset": 0, "next": "..."}
                yield {"items": [make_item("D")], "total": 4,
                       "offset": 2, "next": None}
            else:
                # 재조회: 재좋아요된 C가 새 added_at으로 맨 위에 있다
                yield {"items": [make_item("C", added_at="2026-07-02T00:00:00Z"),
                                 make_item("A")],
                       "total": 4, "offset": 0, "next": "..."}

    result = sync_liked_tracks(RelikedMidFull(), db, full=True)
    assert result["removed"] == 0
    assert result["refreshed"] == 1  # C의 새 added_at 반영
    assert db.stats()["liked_tracks"] == 4


def test_local_tracks_are_skipped(db):
    client = FakeClient([make_item("t1"), make_item("lx", is_local=True)])
    result = sync_liked_tracks(client, db)
    assert result["added"] == 1
    assert result["skipped"] == 1


def test_genre_sync_fills_missing_and_handles_missing_artist(db):
    items = [
        make_item("t1", artists=[{"id": "a1", "name": "A1"}]),
        make_item("t2", artists=[{"id": "a2", "name": "A2"}]),
    ]
    sync_liked_tracks(FakeClient(items), db)

    client = FakeClient(
        [], artists={"a1": {"id": "a1", "name": "A1", "genres": ["k-indie"]}}
    )
    result = sync_artist_genres(client, db)  # a2는 404 → 빈 배열로 기록
    assert result["fetched"] == 1
    assert result["failed"] == 1
    assert db.artist_ids_missing_genres() == []

    # 재실행 시 아무것도 조회하지 않는다
    result2 = sync_artist_genres(client, db)
    assert result2["missing"] == 0


def test_genre_sync_stops_gracefully_on_rate_limit(db):
    items = [
        make_item("t1", artists=[{"id": "a1", "name": "A1"}]),
        make_item("t2", artists=[{"id": "a2", "name": "A2"}]),
        make_item("t3", artists=[{"id": "a3", "name": "A3"}]),
    ]
    sync_liked_tracks(FakeClient(items), db)

    class QuotaClient(FakeClient):
        """a2에서 일일 쿼터가 소진되는 시나리오."""

        def get_artist(self, artist_id):
            if artist_id == "a2":
                raise SpotifyAPIError("rate limit", status_code=429)
            return {"id": artist_id, "name": artist_id, "genres": ["g"]}

    result = sync_artist_genres(QuotaClient([]), db)  # 예외가 밖으로 안 나온다
    assert result["rate_limited"] is True
    remaining = db.artist_ids_missing_genres()
    assert "a2" in remaining  # 수집 못 한 아티스트는 다음 sync 대상으로 남는다
    assert result["fetched"] == 3 - len(remaining)
