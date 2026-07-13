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
        description="Sequences your Spotify Liked Songs into DJ playlists",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("auth", help="Spotify OAuth login (needs a browser)")
    p_sync = sub.add_parser("sync", help="Sync Liked Songs + artist genres into SQLite")
    p_sync.add_argument(
        "--full",
        action="store_true",
        help="Rescan the whole library (detects tracks you've un-liked)",
    )
    p_enrich = sub.add_parser(
        "enrich", help="Enrich pending tracks with BPM/key/mood (FreqBlog)"
    )
    p_enrich.add_argument(
        "--limit", type=int, default=None, help="Max number of tracks to process this run"
    )
    p_enrich.add_argument(
        "--from-playlist", metavar="REF", dest="from_playlist",
        help="Pull this playlist's tracks (URL/ID) into the library first, "
             "then enrich just those and re-run classify — for playlists "
             "with tracks outside your Liked Songs. Needs a token — Pi only",
    )
    p_enrich.add_argument(
        "--rules",
        type=Path,
        default=Path("config/classify.yaml"),
        help="Classification rules YAML for the post-enrich classify "
             "(only used with --from-playlist)",
    )
    p_classify = sub.add_parser(
        "classify", help="Classify genre buckets + DJ slots (YAML rules, idempotent)"
    )
    p_classify.add_argument(
        "--rules",
        type=Path,
        default=Path("config/classify.yaml"),
        help="Path to the classification rules YAML",
    )
    p_import = sub.add_parser(
        "import-musicae", help="Load an Apify Musicae actor JSON export into the DB"
    )
    p_import.add_argument("file", type=Path, help="Actor export JSON file")
    p_seq = sub.add_parser(
        "sequence", help="Generate a DJ set tracklist (YAML rules, dry-run)"
    )
    p_seq.add_argument(
        "--rules", type=Path, default=Path("config/sequence.yaml"),
        help="Path to the sequencing rules YAML",
    )
    p_seq.add_argument("--minutes", type=int, help="Set length in minutes (default from YAML)")
    p_seq.add_argument("--tracks", type=int, help="Fixed track count (overrides --minutes)")
    p_seq.add_argument(
        "--slot", action="append", dest="slots",
        help="DJ slot filter (repeatable, default from YAML)",
    )
    p_seq.add_argument(
        "--bucket", action="append", dest="buckets",
        help="Genre bucket filter (repeat = OR, '+' like 'k+rnb' = intersection)",
    )
    p_seq.add_argument(
        "--country", action="append", dest="countries", metavar="CC",
        help="Artist country filter, ISRC-registered (e.g. KR — repeatable)",
    )
    p_seq.add_argument("--curve", help="Energy curve name (a `curves` entry in the YAML)")
    p_seq.add_argument("--seed-track", help="Start from this track (Spotify id)")
    p_seq.add_argument(
        "--require-track", action="append", dest="require_tracks",
        metavar="ID",
        help="Must include this track (Spotify id) — a draft/landmark track. "
             "Repeatable. Placed at a position that fits the energy curve "
             "(bypasses slot/bucket filters)",
    )
    p_seq.add_argument(
        "--from-playlist", metavar="REF", dest="from_playlist",
        help="Read every track in this playlist (URL/ID) as a draft track to "
             "include (merged with --require-track). Needs a token — Pi only",
    )
    p_seq.add_argument(
        "--seed", type=int, help="Random seed — same conditions + seed reproduce the same set"
    )
    p_seq.add_argument(
        "--create", metavar="NAME",
        help="Publish the result as a private Spotify playlist with this name "
             "(run wherever the token lives — that's the Pi in production)",
    )
    p_seq.add_argument(
        "--description", metavar="TEXT",
        help="Prefix for the playlist description on --create (e.g. Hermes-authored "
             "text). A summary of the generation conditions is appended automatically",
    )
    p_seq.add_argument(
        "--json", action="store_true",
        help="Print structured JSON instead of a human-readable report (for agent integrations)",
    )
    p_seq.add_argument(
        "--json-out", metavar="PATH", type=Path, dest="json_out",
        help="Write the --json payload to this file instead of stdout, printing "
             "only a candidate summary — avoids agent terminal-tool output "
             "truncation. Read the details from the file with jq",
    )
    p_seq.add_argument(
        "--candidates", type=int, default=1, metavar="N",
        help="Generate N candidate sets (each with its own seed — reproduce "
             "your pick with --seed)",
    )
    p_res = sub.add_parser(
        "resequence", help="Reorder an existing playlist using the sequencing rules"
    )
    p_res.add_argument("playlist", help="Playlist ID, URL, or URI")
    p_res.add_argument(
        "--rules", type=Path, default=Path("config/sequence.yaml"),
        help="Path to the sequencing rules YAML",
    )
    p_res.add_argument("--curve", help="Energy curve name (a `curves` entry in the YAML)")
    p_res.add_argument(
        "--seed", type=int, help="Random seed — same conditions + seed reproduce the same order"
    )
    p_res.add_argument(
        "--apply", action="store_true",
        help="Overwrite the original playlist's order (dry-run if omitted)",
    )
    p_res.add_argument(
        "--create", metavar="NAME",
        help="Leave the original untouched and publish the reordered result as a new playlist",
    )
    sub.add_parser("stats", help="Print DB status")
    args = parser.parse_args()

    try:
        _run(args)
    except (
        ConfigError, AuthError, SpotifyAPIError, EnrichmentError, LastFmError,
        MusicBrainzError, sequence_mod.SequenceError,
    ) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nInterrupted — rerun to resume where you left off.", file=sys.stderr)
        sys.exit(130)


def _run(args: argparse.Namespace) -> None:
    cfg = load_config()
    auth = SpotifyAuth(cfg.client_id, cfg.redirect_uri, cfg.token_path)

    if args.command == "auth":
        auth.authorize()
        with SpotifyClient(auth) as client:
            me = client.me()
        print(f"Authenticated as: {me.get('display_name') or me['id']}")
        return

    db = Database(cfg.db_path)
    try:
        if args.command == "sync":
            with SpotifyClient(auth) as client:
                print("Syncing Liked Songs...")
                t = sync_mod.sync_liked_tracks(client, db, full=args.full)
            summary = (
                f"Done: {t['added']} new, {t['refreshed']} refreshed"
                + (f", {t['removed']} un-liked" if args.full else "")
                + (f", {t['skipped']} skipped (local files, etc.)" if t["skipped"] else "")
            )
            if cfg.lastfm_api_key:
                print("Collecting artist tags (Last.fm)...")
                lastfm = LastFmClient(cfg.lastfm_api_key)
                try:
                    g = sync_mod.sync_artist_tags(lastfm, db)
                finally:
                    lastfm.close()
                summary += (
                    f" / tagged {g['tagged']} artists"
                    + (f" ({g['empty']} had no tags)" if g["empty"] else "")
                )
            else:
                print(
                    "  (Skipping artist tag collection — no Last.fm key. See "
                    "config.toml [enrichment] lastfm_api_key)"
                )
            if db.artists_missing_country():
                print("Collecting artist countries (MusicBrainz, 1req/s)...")
                mb = MusicBrainzClient()
                try:
                    c = sync_mod.sync_artist_countries(mb, db)
                finally:
                    mb.close()
                summary += (
                    f" / {c['found']} artist countries found"
                    + (f" ({c['unknown']} unknown)" if c["unknown"] else "")
                )
            print(summary)
        elif args.command == "enrich":
            if not cfg.freqblog_api_key:
                raise ConfigError(
                    "No FreqBlog API key set. Set config.toml [enrichment] "
                    "freqblog_api_key or the FREQBLOG_API_KEY env var."
                )
            track_ids = None
            if args.from_playlist:
                pl_id = sequence_mod.parse_playlist_ref(args.from_playlist)
                with SpotifyClient(auth) as client:
                    pl = sync_mod.ingest_playlist_tracks(client, db, pl_id)
                if not pl["ids"]:
                    raise EnrichmentError(
                        "Couldn't read any tracks from the playlist — check the "
                        "ID, or you may need to re-authenticate "
                        "(playlist-read-private scope)."
                    )
                print(
                    f"Playlist: {len(pl['ids'])} tracks "
                    f"({pl['added']} new, {pl['existing']} already in the library"
                    + (f", {pl['skipped']} skipped (local files, etc.)" if pl["skipped"] else "")
                    + ")"
                )
                track_ids = pl["ids"]
            adapter = FreqBlogAdapter(cfg.freqblog_api_key)
            try:
                print("Enriching (FreqBlog)...")
                r = enrich_mod.enrich_pending(
                    adapter, db, limit=args.limit, track_ids=track_ids
                )
            finally:
                adapter.close()
            print(
                f"Done: enriched {r['enriched']}, queued for analysis {r['queued']}"
                + (f", partial (will retry) {r['partial']}" if r["partial"] else "")
                + (f", failed {r['failed']}" if r["failed"] else "")
                + (" — stopped: rate limited, will resume next run" if r["rate_limited"] else "")
            )
            if args.from_playlist:
                # New tracks need a track_class row to join the sequencing
                # pool — re-run classify so `resequence` works right away.
                if args.rules.exists():
                    c = classify_mod.classify_all(db, args.rules)
                    print(f"Classification refreshed: {c['total']} tracks (rules: {args.rules})")
                else:
                    print(
                        f"  ({args.rules} not found — run `mixmaster classify` "
                        "so the new tracks join the sequencing pool)"
                    )
        elif args.command == "import-musicae":
            from .enrichment.musicae import import_file

            r = import_file(db, args.file)
            print(
                f"Import done: {r['imported']} tracks"
                + (f", {r['miss']} catalog misses (recorded to avoid re-billing)" if r["miss"] else "")
                + (f", {r['unmatched']} not in Liked Songs" if r["unmatched"] else "")
                + (f", {r['bad']} malformed entries" if r["bad"] else "")
            )
            print("Run `mixmaster classify` again to pick up the per-track genres.")
        elif args.command == "classify":
            r = classify_mod.classify_all(db, args.rules)
            print(f"Classification done: {r['total']} tracks (rules: {args.rules})")
            print("  Genre buckets:")
            for bucket, n in sorted(r["buckets"].items(), key=lambda x: -x[1]):
                print(f"    {bucket:12} {n:>5}")
            print("  DJ slots (a track can belong to more than one):")
            for slot, n in sorted(r["slots"].items(), key=lambda x: -x[1]):
                print(f"    {slot:12} {n:>5}")
        elif args.command == "sequence":
            if args.candidates > 1 and args.create:
                raise sequence_mod.SequenceError(
                    "--candidates and --create can't be used together — pick a "
                    "candidate first, then rerun --create with its seed."
                )
            if args.create and (args.json or args.json_out):
                raise sequence_mod.SequenceError(
                    "--create can't be used with --json/--json-out (the playlist "
                    "would silently not get created) — pick a candidate first, "
                    "then rerun --create with its seed."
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
                        "Couldn't read any tracks from the draft playlist — check "
                        "the ID, or you may need to re-authenticate "
                        "(playlist-read-private scope)."
                    )
                print(f"Read {len(require_ids)} draft tracks (will be included).")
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
                        f"JSON saved: {args.json_out} "
                        f"({len(text.encode('utf-8'))} bytes, "
                        f"pool {payload['pool_size']} tracks)"
                    )
                    for i, c in enumerate(payload["candidates"]):
                        warns = sum(1 for x in c["transitions"] if x["warn"])
                        print(
                            f"  candidate{i}: seed={c['seed']} "
                            + ("complete" if c["complete"]
                               else f"incomplete {len(c['tracks'])}/{c['requested']} tracks")
                            + f" {len(c['tracks'])} tracks {c['minutes']}min"
                            f" boosts {c['boosts']} warnings {warns}"
                            f" avg Δbpm {c['avg_bpm_pct']}%"
                        )
                else:
                    print(text)
                return
            for r in results:
                print(
                    f"Pool {r['pool_size']} tracks → set of {len(r['tracks'])} "
                    f"(curve: {r['curve']}, seed {r['seed']}, rules: {args.rules})\n"
                )
                print(r["report"])
                if len(r["tracks"]) < r["requested"]:
                    print(
                        f"\nNote: couldn't fill {r['requested']} tracks within the "
                        f"constraints — stopped at {len(r['tracks'])} (incomplete). "
                        "Try widening the filters or relaxing the rules."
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
                print(f"\nPlaylist created: {name} {url}")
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
                        "Couldn't read any tracks from the playlist — check the "
                        "ID, or you may need to re-authenticate "
                        "(playlist-read-private scope)."
                    )
                r = sequence_mod.make_reorder(
                    db.tracks_for_sequence(), ids, args.rules,
                    curve=args.curve, seed=args.seed,
                )
                print(
                    f"Playlist of {len(ids)} tracks → reordered {len(r['tracks'])} "
                    f"(curve: {r['curve']})\n"
                )
                print(r["report"])
                if r["leftover"]:
                    print(
                        f"\n{len(r['leftover'])} tracks couldn't be placed within "
                        "the constraints and are appended as-is:"
                    )
                    for t in r["leftover"]:
                        print(f"  - {t.name} — {t.artist}")
                if r["unknown"]:
                    print(
                        f"\n{len(r['unknown'])} tracks have no mixing data and are "
                        "appended at the end in their original order (rerun after "
                        "enrichment to include them)."
                    )
                uris = [f"spotify:track:{i}" for i in r["ordered_ids"]]
                if args.apply:
                    client.replace_playlist_items(playlist_id, uris)
                    print(f"\nApplied: overwrote the original order ({len(uris)} tracks).")
                elif args.create:
                    name = r["playlist_prefix"] + args.create
                    playlist = client.create_playlist(
                        name, description="mixmaster resequence"
                    )
                    client.add_playlist_items(playlist["id"], uris)
                    url = playlist.get("external_urls", {}).get("spotify", "")
                    print(f"\nPlaylist created: {name} {url}")
                else:
                    print("\n(dry-run — use --apply to apply it, or --create to publish a new one)")
        elif args.command == "stats":
            s = db.stats()
            print(f"Liked tracks:      {s['liked_tracks']:>6}")
            print(f"Un-liked:          {s['unliked_tracks']:>6}")
            print(f"Artists:           {s['artists']:>6}")
            print(f"  tagged:          {s['artists_with_genres']:>6}")
            print(f"Enriched:          {s['enriched']:>6}")
            print(f"Enrichment pending:{s['enrichment_pending']:>6}")
            print(f"Enrichment failed: {s['enrichment_failed']:>6}")
            print(f"Classified:        {s['classified']:>6}")
            print(f"Musicae analyzed:  {s['musicae']:>6}")
    finally:
        db.close()
