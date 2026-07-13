"""Phase 1: Liked Songs collection + artist genre collection.

Commits per page, so it's safe to interrupt and rerun (idempotent upsert).
Early stop in incremental mode (when an entire page is already stored with
the same added_at) is only allowed after the initial full sync has
completed — this guards against a scenario where an interrupted first sync,
on rerun, sees only the first page, decides "these are all known songs,"
and permanently skips the rest. Re-liked songs get their added_at updated
so they reappear on the latest page and aren't missed. Unlike detection is
only performed with --full.
"""

from __future__ import annotations

from datetime import datetime, timezone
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
        """Upsert a page, returning (# already-known items, # newly-applied items)."""
        known = unknown = 0
        for item in page["items"]:
            track = item.get("track") or {}
            if track.get("is_local") or not track.get("id"):
                counts["skipped"] += 1  # local files etc. — items outside the Spotify catalog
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
        print(f"  Track sync: {done}/{total}")
        # Only early-stop when every item actually compared turns out to be
        # "already known." A page where everything was skipped (local files
        # only) is not evidence of DB state.
        if allow_early_stop and known > 0 and unknown == 0:
            stopped_early = True
            break

    # If the library changes mid offset-pagination (total shifts), a track
    # could get pushed across a page boundary and never be seen. Treating
    # that as "unliked" would remove a perfectly fine track, so we skip it.
    library_shifted = len(totals) > 1
    removed = 0
    if full:
        if library_shifted:
            print(
                "  Warning: the library changed during sync, so unlike "
                "detection is being skipped. Please rerun --full."
            )
        else:
            # Moves that don't change total (a re-like mid-walk, an
            # unlike+new-like) don't trip the guard above. New items always
            # appear at the top of the list (most recent first), so we
            # re-read the first page once more to pick them up before
            # processing unlikes.
            for page in client.iter_saved_track_pages():
                ingest(page)
                break
            removed = db.mark_unliked_except(seen_ids)
    if not stopped_early and not library_shifted:
        db.set_meta(INITIAL_SYNC_DONE, "1")

    return {"total": total, "removed": removed, **counts}


def ingest_playlist_tracks(
    client: SpotifyClient, db: Database, playlist_id: str
) -> dict[str, Any]:
    """Pull a playlist's tracks into the local library so the enrichment/
    classification flows can pick them up (enrich --from-playlist).

    Tracks already in the DB are left untouched — overwriting a liked
    track's added_at with the playlist's would break incremental sync's
    early-stop comparison, and its enrichment status must survive. New
    tracks are inserted as is_liked=1 / pending (the same shape a manual
    insert would have; a later --full sync may flip is_liked=0 if they're
    not actually liked, which only removes them from the default
    sequence pool). New artists are stubs — the next sync run backfills
    their Last.fm tags and MusicBrainz country.

    Returns ids (every catalog track in the playlist, in order) plus
    added/existing/skipped counts."""
    ids: list[str] = []
    seen: set[str] = set()
    counts = {"added": 0, "existing": 0, "skipped": 0}
    fallback_added_at = datetime.now(timezone.utc).isoformat()
    for page in client.iter_playlist_items(playlist_id):
        for item in page.get("items", []):
            track = item.get("track") or {}
            if track.get("is_local") or not track.get("id"):
                counts["skipped"] += 1  # local files etc. — items outside the Spotify catalog
                continue
            track_id = track["id"]
            if track_id in seen:
                continue
            seen.add(track_id)
            ids.append(track_id)
            if db.track_exists(track_id):
                counts["existing"] += 1
                continue
            album = track.get("album") or {}
            db.upsert_track(
                spotify_id=track_id,
                name=track["name"],
                album=album.get("name"),
                album_id=album.get("id"),
                isrc=(track.get("external_ids") or {}).get("isrc"),
                duration_ms=track.get("duration_ms"),
                added_at=item.get("added_at") or fallback_added_at,
            )
            artists = [a for a in track.get("artists") or [] if a.get("id")]
            for artist in artists:
                db.upsert_artist_stub(artist["id"], artist["name"])
            db.set_track_artists(track_id, [a["id"] for a in artists])
            counts["added"] += 1
        db.commit()
    return {"ids": ids, **counts}


def sync_artist_tags(lastfm: LastFmClient, db: Database) -> dict[str, Any]:
    """Collect artist tags (Last.fm artist.getTopTags).

    Since 2026-02, Spotify always returns an empty genre array for Dev Mode
    apps (confirmed 602/602), so this axis has been replaced by Last.fm.
    Commits every 50 artists; rerunning after an interruption resumes from
    where it left off.
    """
    missing = db.artists_missing_tags()
    tagged = empty = 0
    try:
        for i, (artist_id, name) in enumerate(missing, 1):
            tags = lastfm.artist_top_tags(name)
            # Record an empty array even if not found (None) or no tags exist,
            # to avoid retrying
            db.set_artist_genres(artist_id, None, tags or [])
            if tags:
                tagged += 1
            else:
                empty += 1
            if i % 50 == 0:
                db.commit()
                print(f"  Tag collection: {i}/{len(missing)}")
    finally:
        db.commit()  # preserve progress even if interrupted by an error
    if missing:
        print(f"  Tag collection: {tagged + empty}/{len(missing)}")
    return {"missing": len(missing), "tagged": tagged, "empty": empty}


def sync_artist_countries(mb: MusicBrainzClient, db: Database) -> dict[str, Any]:
    """Collect artist countries (MusicBrainz).

    An ISRC's registration country tracks the distribution path, so the
    country axis should be based on the artist instead (user policy,
    2026-07-04). Rate-limited to 1 req/s, so the initial backfill takes
    ~35 min — commits every 50 artists; rerunning after an interruption
    resumes from where it left off."""
    missing = db.artists_missing_country()
    found = unknown = 0
    try:
        for i, (artist_id, name) in enumerate(missing, 1):
            country = mb.artist_country(name)
            # Record '' even if not found, to avoid retrying (same pattern as
            # tag collection)
            db.set_artist_country(artist_id, country or "")
            if country:
                found += 1
            else:
                unknown += 1
            # Commit on every record — it's cheap anyway since we're
            # throttled to 1 req/s, and a 50-record batch would hold the
            # write lock for ~55s, starving other processes
            db.commit()
            if i % 50 == 0:
                print(f"  Country collection: {i}/{len(missing)}")
    finally:
        db.commit()  # preserve progress even if interrupted by an error
    if missing:
        print(f"  Country collection: {found + unknown}/{len(missing)}")
    return {"missing": len(missing), "found": found, "unknown": unknown}
