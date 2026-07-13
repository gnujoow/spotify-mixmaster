import pytest

from mixmaster.db import Database
from mixmaster.sync import (
    ingest_playlist_tracks,
    sync_artist_tags,
    sync_liked_tracks,
)


class FakeClient:
    """Fake Spotify client that only mocks iter_saved_track_pages."""

    def __init__(self, items, page_size=2):
        self.items = items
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


class FakeLastFm:
    """Fake Last.fm client that only mocks artist_top_tags."""

    def __init__(self, tags_by_name):
        self.tags_by_name = tags_by_name
        self.calls = []

    def artist_top_tags(self, name):
        self.calls.append(name)
        return self.tags_by_name.get(name)  # unknown artist returns None (not found)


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
    assert client.pages_served == 1  # stops immediately since the first page is entirely known tracks


def test_interrupted_first_sync_resumes_fully(db):
    items = [make_item(f"t{i}", added_at=f"2026-07-{i:02d}T00:00:00Z") for i in range(1, 7)]

    class Interrupted(Exception):
        pass

    class InterruptingClient(FakeClient):
        """Simulates the network dropping right after page 1 is committed."""

        def iter_saved_track_pages(self):
            for i, page in enumerate(super().iter_saved_track_pages()):
                if i == 1:
                    raise Interrupted()
                yield page

    with pytest.raises(Interrupted):
        sync_liked_tracks(InterruptingClient(items), db)
    assert db.stats()["liked_tracks"] == 2  # only page 1 got committed

    # rerun: even though the first page is entirely known tracks, it walks
    # all the way through without early-stopping
    client = FakeClient(items)
    result = sync_liked_tracks(client, db)
    assert result["added"] == 4
    assert client.pages_served == 3

    # incremental early-stop only turns on after a full walk completes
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
        """Scenario where total changes between pages (a like/unlike happens mid-sync)."""

        def iter_saved_track_pages(self):
            for i, page in enumerate(super().iter_saved_track_pages()):
                if i > 0:
                    page = {**page, "total": page["total"] - 1}
                yield page

    result = sync_liked_tracks(ShiftingClient(items[:3]), db, full=True)
    assert result["removed"] == 0  # skips unlike detection to avoid a false positive
    assert db.stats()["liked_tracks"] == 4


def test_all_skipped_page_does_not_early_stop(db):
    sync_liked_tracks(FakeClient([make_item("t1", added_at="2026-06-01T00:00:00Z")]), db)

    # Even if the first page is entirely local files, that's not evidence of
    # "known tracks," so a re-like further down the pages isn't missed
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
    # A track re-liked mid --full walk moves to the top and gets missed by
    # the walk (total stays the same, so it doesn't trip the totals guard).
    # It should get picked up by the first-page re-fetch before unlike
    # processing.
    sync_liked_tracks(FakeClient([make_item(t) for t in ("A", "B", "C", "D")]), db)

    class RelikedMidFull:
        def __init__(self):
            self.calls = 0

        def iter_saved_track_pages(self):
            self.calls += 1
            if self.calls == 1:
                # walk: C gets pushed across a page boundary and isn't seen
                yield {"items": [make_item("A"), make_item("B")], "total": 4,
                       "offset": 0, "next": "..."}
                yield {"items": [make_item("D")], "total": 4,
                       "offset": 2, "next": None}
            else:
                # re-fetch: re-liked C is at the top with a new added_at
                yield {"items": [make_item("C", added_at="2026-07-02T00:00:00Z"),
                                 make_item("A")],
                       "total": 4, "offset": 0, "next": "..."}

    result = sync_liked_tracks(RelikedMidFull(), db, full=True)
    assert result["removed"] == 0
    assert result["refreshed"] == 1  # reflects C's new added_at
    assert db.stats()["liked_tracks"] == 4


def test_local_tracks_are_skipped(db):
    client = FakeClient([make_item("t1"), make_item("lx", is_local=True)])
    result = sync_liked_tracks(client, db)
    assert result["added"] == 1
    assert result["skipped"] == 1


def test_tag_sync_fills_missing_and_handles_unknown_artist(db):
    items = [
        make_item("t1", artists=[{"id": "a1", "name": "Artist One"}]),
        make_item("t2", artists=[{"id": "a2", "name": "Unknown Guy"}]),
    ]
    sync_liked_tracks(FakeClient(items), db)

    lastfm = FakeLastFm({"Artist One": ["deep house", "k-indie"]})
    result = sync_artist_tags(lastfm, db)  # Unknown Guy returns None -> recorded as an empty array
    assert result["tagged"] == 1
    assert result["empty"] == 1
    assert db.artists_missing_tags() == []

    # rerunning doesn't look anything up
    result2 = sync_artist_tags(lastfm, db)
    assert result2["missing"] == 0
    assert lastfm.calls == ["Artist One", "Unknown Guy"]


def test_tag_sync_commits_progress_when_client_raises(db):
    items = [
        make_item("t1", artists=[{"id": "a1", "name": "First"}]),
        make_item("t2", artists=[{"id": "a2", "name": "Boom"}]),
    ]
    sync_liked_tracks(FakeClient(items), db)

    class ExplodingLastFm(FakeLastFm):
        def artist_top_tags(self, name):
            if name == "Boom":
                raise RuntimeError("network down")
            return super().artist_top_tags(name)

    with pytest.raises(RuntimeError):
        sync_artist_tags(ExplodingLastFm({"First": ["disco"]}), db)
    # the artist processed before the exception should have been committed
    assert [a for a, _ in db.artists_missing_tags()] == ["a2"]


# ---- enrich --from-playlist ingestion (issue #1) ----

class FakePlaylistClient:
    """Fake Spotify client that only mocks iter_playlist_items."""

    def __init__(self, items, page_size=2):
        self.items = items
        self.page_size = page_size

    def iter_playlist_items(self, playlist_id):
        total = len(self.items)
        for offset in range(0, max(total, 1), self.page_size):
            chunk = self.items[offset : offset + self.page_size]
            yield {
                "items": chunk,
                "total": total,
                "offset": offset,
                "next": "..." if offset + self.page_size < total else None,
            }


def test_ingest_playlist_inserts_new_tracks_as_pending(db):
    client = FakePlaylistClient([make_item("p1"), make_item("p2"), make_item("p3")])
    r = ingest_playlist_tracks(client, db, "pl1")
    assert r["ids"] == ["p1", "p2", "p3"]
    assert r["added"] == 3
    assert db.stats()["liked_tracks"] == 3
    assert db.stats()["enrichment_pending"] == 3
    assert db.stats()["artists"] == 1  # artist stubs stored for the tag backfill


def test_ingest_playlist_leaves_existing_tracks_untouched(db):
    # A liked track that's already enriched must keep its added_at (the
    # incremental-sync early-stop comparison) and its enrichment status.
    liked = FakeClient([make_item("t1", added_at="2026-06-01T00:00:00Z")])
    sync_liked_tracks(liked, db)
    db.conn.execute(
        "UPDATE tracks SET enrichment_status = 'enriched' WHERE spotify_id = 't1'"
    )
    db.commit()

    client = FakePlaylistClient(
        [make_item("t1", added_at="2026-07-13T00:00:00Z"), make_item("p2")]
    )
    r = ingest_playlist_tracks(client, db, "pl1")
    assert r["ids"] == ["t1", "p2"]
    assert r["existing"] == 1 and r["added"] == 1
    row = db.conn.execute(
        "SELECT added_at, enrichment_status FROM tracks WHERE spotify_id = 't1'"
    ).fetchone()
    assert row["added_at"] == "2026-06-01T00:00:00Z"
    assert row["enrichment_status"] == "enriched"


def test_ingest_playlist_skips_local_and_dedupes(db):
    client = FakePlaylistClient([
        make_item("p1"),
        make_item("lf1", is_local=True),
        make_item("p1"),  # same track appearing twice in the playlist
    ])
    r = ingest_playlist_tracks(client, db, "pl1")
    assert r["ids"] == ["p1"]
    assert r["added"] == 1 and r["skipped"] == 1
    assert db.stats()["liked_tracks"] == 1


def test_ingest_playlist_survives_missing_added_at(db):
    item = make_item("p1")
    del item["added_at"]  # very old playlists can omit it
    r = ingest_playlist_tracks(FakePlaylistClient([item]), db, "pl1")
    assert r["added"] == 1
    row = db.conn.execute(
        "SELECT added_at FROM tracks WHERE spotify_id = 'p1'"
    ).fetchone()
    assert row["added_at"]  # NOT NULL column got a fallback timestamp
