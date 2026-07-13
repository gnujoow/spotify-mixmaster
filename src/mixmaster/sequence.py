"""Phase 4: sequencing engine — beam search assembles a DJ set tracklist.

Rules live in config/sequence.yaml (meant to be edited by the user). Design
rationale is in docs/phase4-design.md. Each track is a node; we sum a
transition cost (key/BPM/energy/blend/bucket) and a position cost (deviation
from the target energy curve), and search per-position with beam search.
Pin --seed to make the jitter deterministic.
"""

from __future__ import annotations

import json
import math
import random
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .db import Database

_CAMELOT_RE = re.compile(r"^([1-9]|1[0-2])[AB]$")


class SequenceError(Exception):
    pass


def load_rules(path: Path) -> dict:
    rules = yaml.safe_load(path.read_text())
    required = ("set", "curves", "pool", "transitions", "constraints",
                "bucket_affinity", "weights", "search")
    if not isinstance(rules, dict) or any(k not in rules for k in required):
        raise SequenceError(f"Rules file is missing one of {'/'.join(required)}: {path}")
    return rules


# ---- Pool construction ----

@dataclass
class SeqTrack:
    id: str
    name: str
    artist: str
    buckets: list[str]  # a track can have several (first = primary); parent+child genres coexist
    slots: list[str]
    bpm: float
    camelot: str
    energy: float
    duration_ms: int
    key_confidence: float | None
    vocal_risk: float | None
    blendability: float | None
    genres: frozenset[str]  # per-track fine-grained genres (Musicae, falls back to a single FreqBlog genre)
    year: int | None = None  # release year — earlier of the two sources; compilation years aren't trusted

    @property
    def cam_num(self) -> int:
        return int(self.camelot[:-1])

    @property
    def cam_letter(self) -> str:
        return self.camelot[-1]


def _parse_year(date_str) -> int | None:
    if isinstance(date_str, str) and len(date_str) >= 4 and date_str[:4].isdigit():
        return int(date_str[:4])
    return None


def _release_year(freqblog_raw: dict | None, musicae_raw: dict | None) -> int | None:
    """Release year — the earlier of the two sources. Musicae's album year is
    distrusted when it's a compilation (a reissue year), since being neutral
    beats penalizing a track with the wrong year (research conclusion).
    FreqBlog's (iTunes-derived) year, when present, tends to be closer to the
    original release."""
    fb_year = _parse_year((freqblog_raw or {}).get("release_date"))
    album = (musicae_raw or {}).get("album") or {}
    mu_year = _parse_year(album.get("album_release_date"))
    if album.get("album_type") == "compilation":
        mu_year = None
    years = [y for y in (fb_year, mu_year) if y is not None]
    return min(years) if years else None


def _bpm_in_profile(bpm: float, ranges: list[list[float]]) -> bool:
    """Genre-profile BPM check — also accepts half/double-time matches (87≈174)."""
    return any(
        lo <= v < hi for lo, hi in ranges for v in (bpm, bpm * 2, bpm / 2)
    )


def build_pool(
    rows: list[dict],
    rules: dict,
    *,
    slots: list[str] | None = None,
    buckets: list[str] | None = None,
    countries: list[str] | None = None,
) -> list[SeqTrack]:
    """DB rows → filtered sequencing pool. If slots/buckets are None, the
    YAML defaults are used.

    A bucket spec can require an intersection with '+' (e.g. 'k+rnb' means
    both), and multiple specs are OR'd together. When a bucket is given, the
    matching genre_profiles BPM range is also applied — but a track matched
    via a bucket with no profile is never filtered out on that basis.
    countries filters on the first two letters of the ISRC (registration
    country, e.g. KR) — approximate, but useful for catching domestic tracks
    that don't show up in tags."""
    slots = slots if slots is not None else rules["pool"].get("slots") or []
    buckets = buckets if buckets is not None else rules["pool"].get("buckets") or []
    require_axes = rules["pool"].get("require_mixing_axes", True)
    profiles = rules.get("genre_profiles") or {}
    countries = {c.upper() for c in countries} if countries else None
    bucket_specs = [set(str(b).split("+")) for b in buckets]
    pool = []
    for r in rows:
        if r["bpm"] is None or r["energy"] is None or not r["camelot"] \
                or not _CAMELOT_RE.match(r["camelot"]):
            if require_axes:
                continue
        # NULL bucket/slots = no track_class row yet (a playlist-only track
        # that hasn't been through classify). Treated as unclassified: it
        # passes when no slot/bucket filter is active (resequence and the
        # draft-track pool run with filters off), but an explicit filter
        # still excludes it — unknown never matches a requested value.
        track_slots = json.loads(r["dj_slots"]) if r["dj_slots"] else []
        if slots and not set(slots) & set(track_slots):
            continue
        raw_bucket = r["genre_bucket"]
        # Multiple buckets are stored as a JSON array; pre-reclassification
        # rows are still a plain string
        if raw_bucket is None:
            track_buckets = []
        else:
            track_buckets = (json.loads(raw_bucket)
                             if raw_bucket.startswith("[") else [raw_bucket])
        if countries:
            # Prefer the artist's country (MusicBrainz) — the ISRC
            # registration country follows the distribution path (e.g.
            # Korean indie releases registered under QZ/US), so it's
            # inaccurate. Fall back to ISRC when the artist's country is
            # unknown/uncollected.
            ac = r.get("artist_country")
            if ac:
                if ac.upper() not in countries:
                    continue
            elif not (r.get("isrc") and r["isrc"][:2].upper() in countries):
                continue
        if bucket_specs:
            tb = set(track_buckets)
            matched = [s for s in bucket_specs if s <= tb]
            if not matched:
                continue
            # BPM profiles are applied against the requested bucket(s) the
            # track actually matched — a track that came in via a bucket
            # with no profile (e.g. rnb) must not get clipped by some other
            # bucket's range (e.g. hiphop's 70-110)
            matched_req = set().union(*matched)
            ranges = [profiles[b] for b in matched_req if b in profiles]
            if ranges and len(ranges) == len(matched_req) \
                    and not _bpm_in_profile(r["bpm"], ranges):
                continue
        fb_raw = json.loads(r["freqblog_raw"]) if r["freqblog_raw"] else None
        mu_raw = json.loads(r["musicae_raw"]) if r.get("musicae_raw") else None
        key_conf = fb_raw.get("key_confidence") if fb_raw else None
        scores = json.loads(r["musicae_scores"]) if r["musicae_scores"] else {}
        if r.get("musicae_genres"):
            genres = frozenset(g.lower() for g in json.loads(r["musicae_genres"]))
        elif r.get("freqblog_genre"):
            genres = frozenset({r["freqblog_genre"].lower()})
        else:
            genres = frozenset()
        pool.append(SeqTrack(
            id=r["spotify_id"], name=r["name"], artist=r["artist"] or "?",
            buckets=track_buckets, slots=track_slots,
            bpm=r["bpm"], camelot=r["camelot"], energy=r["energy"],
            duration_ms=r["duration_ms"] or 240_000,
            key_confidence=key_conf,
            vocal_risk=scores.get("vocal_risk"),
            blendability=scores.get("blendability"),
            genres=genres,
            year=_release_year(fb_raw, mu_raw),
        ))
    return pool


# ---- Camelot ----

def camelot_move(a: SeqTrack, b: SeqTrack) -> tuple[int, bool]:
    """(clockwise-normalized distance -5..6, whether the letter flips)."""
    d = (b.cam_num - a.cam_num) % 12
    if d > 6:
        d -= 12
    return d, a.cam_letter != b.cam_letter


def move_name(a_letter: str, d: int, flip: bool) -> str | None:
    """Move name — a key into the YAML `scores` table. An unnamed move
    returns None (scores 0).

    Diagonal moves are directional (B→A only at +1, A→B only at -1).
    So is parallel major/minor (A→B is +3, B→A is -3). A +7 boost
    normalizes to -5."""
    if not flip:
        return {0: "same", 1: "up1", -1: "down1", 2: "boost2",
                -2: "drop2", -5: "boost7", 4: "mediant"}.get(d)
    if d == 0:
        return "relative"
    if (a_letter, d) in {("B", 1), ("A", -1)}:
        return "diagonal"
    if (a_letter, d) in {("A", 3), ("B", -3)}:
        return "parallel"
    return None


def camelot_score(a: SeqTrack, b: SeqTrack, cam_cfg: dict) -> float:
    d, flip = camelot_move(a, b)
    name = move_name(a.cam_letter, d, flip)
    return cam_cfg["scores"].get(name, 0.0) if name else 0.0


def is_boost(a: SeqTrack, b: SeqTrack) -> bool:
    d, flip = camelot_move(a, b)
    return not flip and d in (2, -5)  # +2, +7


# ---- Cost ----

def bpm_delta_pct(a: SeqTrack, b: SeqTrack, allow_half_double: bool) -> float:
    """Minimum tempo adjustment (%) needed for the transition, including
    half/double-time matches."""
    mults = (1.0, 0.5, 2.0) if allow_half_double else (1.0,)
    return min(abs(b.bpm * m - a.bpm) / a.bpm * 100 for m in mults)


def transition_cost(a: SeqTrack, b: SeqTrack, rules: dict) -> float | None:
    """Cost of transitioning between two adjacent tracks. None means the
    transition is forbidden."""
    cam_cfg = rules["transitions"]["camelot"]
    bpm_cfg = rules["transitions"]["bpm"]
    w = rules["weights"]

    pct = bpm_delta_pct(a, b, bpm_cfg["allow_half_double"])
    if pct > bpm_cfg["max_pct"]:
        return None
    seamless = bpm_cfg["seamless_pct"]
    bpm_c = max(0.0, (pct - seamless) / (bpm_cfg["max_pct"] - seamless))

    score = camelot_score(a, b, cam_cfg)
    conf = min(a.key_confidence if a.key_confidence is not None else 1.0,
               b.key_confidence if b.key_confidence is not None else 1.0)
    low_conf = conf < cam_cfg["confidence_floor"]
    if score < cam_cfg["min_score"] and not low_conf:
        return None  # hard cutoff — but if the key isn't trustworthy, treat it as neutral instead of forbidding it
    key_c = min(1.0 - score, 0.5) if low_conf else 1.0 - score

    energy_c = abs(b.energy - a.energy)
    genre_c = genre_distance(a, b)
    era_c = era_cost(a, b, rules["transitions"].get("era", {}))
    blend_c = (1.0 - b.blendability) if b.blendability is not None else 0.3
    thr = rules["constraints"]["vocal_risk_threshold"]
    vocal_c = 1.0 if (
        a.vocal_risk is not None and b.vocal_risk is not None
        and a.vocal_risk > thr and b.vocal_risk > thr
    ) else 0.0

    aff = rules["bucket_affinity"]
    a_set, b_set = set(a.buckets), set(b.buckets)
    if not a_set or not b_set:
        # Unclassified track (no track_class row) — unknown isn't a clash,
        # so use the mild adjacent penalty instead of the "other" one
        # (same neutral-when-unknown convention as era/genre distance)
        bucket_pen = aff["adjacent_penalty"]
    elif a_set & b_set:  # sharing a parent bucket (both house, etc.) is free
        bucket_pen = 0.0
    elif any(y in aff["groups"].get(x, ()) for x in a_set for y in b_set) \
            or any(x in aff["groups"].get(y, ()) for x in a_set for y in b_set):
        bucket_pen = aff["adjacent_penalty"]
    else:
        bucket_pen = aff["other_penalty"]

    return (w["key"] * key_c + w["bpm"] * bpm_c
            + w["energy_continuity"] * energy_c + w["genre"] * genre_c
            + w.get("era", 0.0) * era_c + w["blendability"] * blend_c
            + w["vocal_overlap"] * vocal_c + bucket_pen)


def era_cost(a: SeqTrack, b: SeqTrack, era_cfg: dict) -> float:
    """Release-year distance, 0-1 — free within the window, maxes out at
    cap (flat beyond it). Neutral 0.5 when the year is unknown. Rationale:
    rekordbox Era matching, the common MIR ±3-year convention, and the
    loudness-war mastering gap across eras — see docs/phase4-design.md."""
    if a.year is None or b.year is None:
        return 0.5
    d = abs(a.year - b.year)
    window = era_cfg.get("window_years", 3)
    cap = era_cfg.get("cap_years", 15)
    if d <= window:
        return 0.0
    return min(1.0, (d - window) / max(cap - window, 1))


def genre_distance(a: SeqTrack, b: SeqTrack) -> float:
    """Per-track genre distance, 0-1 — the complement of the overlap
    coefficient (|intersection| / smaller set's size). Unlike Jaccard, which
    penalizes tracks with many tags, this matches the DJ intuition that
    sharing even one fine-grained genre means the tracks fit together.
    Neutral 0.5 if either track has no genres."""
    if not a.genres or not b.genres:
        return 0.5
    shared = len(a.genres & b.genres)
    return 1.0 - shared / min(len(a.genres), len(b.genres))


def curve_target(points: list[list[float]], x: float) -> float:
    """Linear interpolation over [position ratio, target energy] control points."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y1
    return points[-1][1]


def position_cost(t: SeqTrack, pos: int, n: int, points: list, w: dict) -> float:
    x = pos / max(n - 1, 1)
    return w["curve"] * abs(t.energy - curve_target(points, x))


# ---- Beam search ----

@dataclass
class _Beam:
    seq: list[int]
    cost: float
    artist_last: dict[str, int]   # artist → position of last appearance
    artist_run: int               # length of the current same-artist run
    boosts: int
    req_left: frozenset[int] = frozenset()  # indices of draft (required) tracks not yet placed


def sequence_tracks(
    pool: list[SeqTrack],
    n: int,
    rules: dict,
    curve_points: list[list[float]],
    *,
    seed_track_id: str | None = None,
    require_ids: set[str] | None = None,
    rng: random.Random | None = None,
) -> list[SeqTrack]:
    """Pick and order n tracks from the pool. If the beam can no longer be
    extended, returns the best sequence found so far.

    When require_ids (draft tracks) is given, those tracks are guaranteed to
    end up in the set — mixmaster distributes them as landmarks at positions
    that fit the energy curve, and exempts them from the quality floor,
    artist, and boost constraints (since the user explicitly chose them, they
    should always be placeable). Once the number of remaining slots drops to
    the number of unplaced required tracks, those slots are filled with
    required tracks only, to guarantee they all make it in."""
    rng = rng or random.Random()
    w = rules["weights"]
    cons = rules["constraints"]
    search = rules["search"]
    width, expand = search["beam_width"], search["expand_per_beam"]
    jitter = search.get("jitter", 0.0)
    draft = rules.get("seed_draft") or {}
    req_bonus = draft.get("bonus", 0.5)          # preference weight for required tracks (cost discount)
    req_bad_penalty = draft.get("bad_transition_penalty", 5.0)  # required tracks get placed even via a forbidden transition

    required_idx = frozenset(
        i for i, t in enumerate(pool) if require_ids and t.id in require_ids
    )

    def jit() -> float:
        return rng.uniform(0, jitter) if jitter else 0.0

    if seed_track_id is not None:
        starts = [i for i, t in enumerate(pool) if t.id == seed_track_id]
        if not starts:
            raise SequenceError(
                "The seed track isn't in the pool — it may lack mixing data "
                "or be excluded by the slot/bucket filters."
            )
    else:
        # Starting candidates are a random sample of W from the top 3W —
        # jitter alone isn't enough, since the beam converges to the same
        # optimum every time and runs stop varying (decision Q12)
        ranked = sorted(
            range(len(pool)),
            key=lambda i: position_cost(pool[i], 0, n, curve_points, w),
        )
        top = ranked[:width * 3]
        starts = rng.sample(top, min(width, len(top))) if jitter else top[:width]
    beams = [
        _Beam([i], position_cost(pool[i], 0, n, curve_points, w),
              {pool[i].artist: 0}, 1, 0, required_idx - {i})
        for i in starts
    ]

    for pos in range(1, n):
        candidates: list[_Beam] = []
        for b in beams:
            last = pool[b.seq[-1]]
            used = set(b.seq)
            # remaining slots == unplaced required tracks → this slot must
            # go to a required track (guarantees they all get included)
            force_req = bool(b.req_left) and (n - pos) <= len(b.req_left)
            key_run = 1
            for idx in reversed(b.seq[:-1]):
                if pool[idx].camelot == last.camelot:
                    key_run += 1
                else:
                    break
            scored = []
            for j, t in enumerate(pool):
                if j in used:
                    continue
                is_req = j in required_idx
                if force_req and not is_req:
                    continue
                # Required tracks are exempt from the soft constraints
                # (artist/boost/floor) — the user chose them explicitly, so
                # a rough transition just gets a warning in the report
                # instead of being blocked
                if not is_req:
                    if t.artist == last.artist:
                        if b.artist_run >= cons["max_artist_run"]:
                            continue
                    elif cons["artist_min_gap"]:
                        seen = b.artist_last.get(t.artist)
                        if seen is not None and pos - seen < cons["artist_min_gap"]:
                            continue
                boost = is_boost(last, t)
                if boost and not is_req and b.boosts >= cons["max_boost_moves"]:
                    continue
                tc = transition_cost(last, t, rules)
                if tc is None:
                    if not is_req:
                        continue
                    tc = req_bad_penalty  # required tracks get placed even via a forbidden transition
                # Quality floor: better to end the set unfinished than force
                # in a transition worse than this (user decision — the dnb
                # pool-exhaustion case). Required tracks are exempt.
                floor = cons.get("max_transition_cost")
                if floor and tc > floor and not is_req:
                    continue
                c = tc + position_cost(t, pos, n, curve_points, w) + jit()
                if cons["max_same_key_run"] and t.camelot == last.camelot \
                        and key_run >= cons["max_same_key_run"]:
                    c += 0.5
                if is_req:
                    c -= req_bonus
                scored.append((c, j, boost))
            scored.sort(key=lambda x: x[0])
            for c, j, boost in scored[:expand]:
                t = pool[j]
                artist_last = dict(b.artist_last)
                artist_last[t.artist] = pos
                run = b.artist_run + 1 if t.artist == last.artist else 1
                candidates.append(_Beam(
                    b.seq + [j], b.cost + c, artist_last, run,
                    b.boosts + (1 if boost else 0),
                    b.req_left - {j},
                ))
        if not candidates:
            break  # can't extend any further — return the best found so far
        candidates.sort(key=lambda b: b.cost)
        beams = candidates[:width]

    # prefer beams that placed every required track → then length → then cost
    best = min(beams, key=lambda b: (len(b.req_left), -len(b.seq), b.cost))
    return [pool[i] for i in best.seq]


# ---- Report / structured output ----

def transitions_data(seq: list[SeqTrack], rules: dict) -> list[dict]:
    """Per-transition data, shared by the human-readable report and the
    --json output (for Hermes's critique loop)."""
    bpm_cfg = rules["transitions"]["bpm"]
    cam_cfg = rules["transitions"]["camelot"]
    out = []
    for prev, t in zip(seq, seq[1:]):
        d, flip = camelot_move(prev, t)
        pct = bpm_delta_pct(prev, t, bpm_cfg["allow_half_double"])
        boost = is_boost(prev, t)
        out.append({
            "move": move_name(prev.cam_letter, d, flip) or "clash",
            "camelot": f"{prev.camelot}→{t.camelot}",
            "key_score": camelot_score(prev, t, cam_cfg),
            "bpm_pct": round(pct, 2),
            "boost": boost,
            "warn": "boost" if boost else ("bpm" if pct > 4 else None),
        })
    return out


def set_payload(result: dict, rules: dict) -> dict:
    """Payload for --json output — everything Hermes needs to evaluate and pick a set."""
    seq = result["tracks"]
    require_ids = result.get("require_ids") or set()
    trans = transitions_data(seq, rules)
    placed_required = sum(1 for t in seq if t.id in require_ids)
    return {
        "seed": result.get("seed"),
        "complete": (len(seq) >= result["requested"]
                     and placed_required == len(require_ids)),
        "requested": result["requested"],
        "curve": result["curve"],
        "minutes": sum(t.duration_ms for t in seq) // 60_000,
        "boosts": sum(1 for x in trans if x["boost"]),
        "required_placed": placed_required,
        "required_total": len(require_ids),
        "avg_bpm_pct": round(
            sum(x["bpm_pct"] for x in trans) / len(trans), 2
        ) if trans else 0.0,
        "tracks": [
            {
                "position": i + 1, "id": t.id, "name": t.name,
                "artist": t.artist, "camelot": t.camelot, "bpm": t.bpm,
                "energy": t.energy, "year": t.year,
                "genres": sorted(t.genres), "buckets": t.buckets,
                "required": t.id in require_ids,
            }
            for i, t in enumerate(seq)
        ],
        "transitions": trans,
    }


def render_report(
    seq: list[SeqTrack], rules: dict, *, require_ids: set[str] | None = None
) -> str:
    require_ids = require_ids or set()
    trans = transitions_data(seq, rules)
    lines = []
    for pos, t in enumerate(seq, start=1):
        move = ""
        if pos > 1:
            x = trans[pos - 2]
            warn = {"boost": " ⚠boost", "bpm": " ⚠BPM"}.get(x["warn"], "")
            move = (f"{x['camelot']} {x['move']}({x['key_score']:.2f}) "
                    f"Δbpm {x['bpm_pct']:.1f}%{warn}")
        genres = (",".join(sorted(t.genres)[:2])
                  or (t.buckets[0] if t.buckets else "?"))
        mark = "★" if t.id in require_ids else " "  # ★ = draft (required) track
        lines.append(
            f"{mark}{pos:>2}. [{t.camelot:>3} {t.bpm:5.1f} E{t.energy:.2f} "
            f"{t.year or '----'}] "
            f"{t.name[:34]:36} {t.artist[:14]:14} {genres[:24]:26} {move}"
        )
    total_ms = sum(t.duration_ms for t in seq)
    boosts = sum(1 for x in trans if x["boost"])
    avg_pct = sum(x["bpm_pct"] for x in trans) / len(trans) if trans else 0.0
    tail = (f" · {sum(1 for t in seq if t.id in require_ids)} draft tracks ★"
            if require_ids else "")
    lines.append(
        f"\n{len(seq)} tracks · {total_ms // 60000}min · {boosts} boosts · "
        f"avg Δbpm {avg_pct:.1f}%{tail}"
    )
    return "\n".join(lines)


# ---- Reordering an existing playlist ----

_PLAYLIST_REF_RE = re.compile(r"playlist[/:]([A-Za-z0-9]+)")


def parse_playlist_ref(ref: str) -> str:
    """Accepts a URL (open.spotify.com/playlist/..), a URI
    (spotify:playlist:..), or a bare ID."""
    m = _PLAYLIST_REF_RE.search(ref)
    return m.group(1) if m else ref


def make_reorder(
    rows: list[dict],
    playlist_ids: list[str],
    rules_path: Path,
    *,
    curve: str | None = None,
    seed: int | None = None,
) -> dict:
    """Reorder a playlist's tracks (no subset selection) using the sequencing
    rules.

    ordered_ids preserves every input track — sequenced tracks, then tracks
    that couldn't be placed due to constraints, then tracks with no mixing
    data, in that order. Since --apply is destructive, never losing a track
    is the invariant."""
    rules = load_rules(rules_path)
    curve_name = curve or rules["set"]["curve"]
    if curve_name not in rules["curves"]:
        raise SequenceError(
            f"Curve '{curve_name}' isn't in curves "
            f"(available: {', '.join(rules['curves'])})"
        )
    points = rules["curves"][curve_name]

    playlist_ids = list(dict.fromkeys(playlist_ids))  # dedupe, preserving order
    by_id = {r["spotify_id"]: r for r in rows}
    known_rows = [by_id[i] for i in playlist_ids if i in by_id]
    # Playlist membership already is the selection, so slot/bucket filters don't apply
    pool = build_pool(known_rows, rules, slots=[], buckets=[])
    if len(pool) < 2:
        raise SequenceError(
            f"Only {len(pool)} tracks have mixing data — can't reorder."
        )
    seq = sequence_tracks(pool, len(pool), rules, points,
                          rng=random.Random(seed))
    placed = {t.id for t in seq}
    leftover = [t for t in pool if t.id not in placed]
    poolable = placed | {t.id for t in leftover}
    unknown = [i for i in playlist_ids if i not in poolable]
    return {
        "tracks": seq,
        "leftover": leftover,
        "unknown": unknown,
        "ordered_ids": [t.id for t in seq] + [t.id for t in leftover] + unknown,
        "report": render_report(seq, rules),
        "curve": curve_name,
        "playlist_prefix": rules["set"].get("playlist_prefix", ""),
    }


# ---- Publishing (Phase 5) ----

def describe_set(result: dict, *, slots, buckets, seed) -> str:
    """Playlist description — auto-records the generation conditions (Spotify caps this at 300 chars)."""
    seq = result["tracks"]
    total_min = sum(t.duration_ms for t in seq) // 60_000
    requested = result.get("requested")
    incomplete = requested is not None and len(seq) < requested
    require_ids = result.get("require_ids") or set()
    parts = [
        f"mixmaster · curve {result['curve']} · {len(seq)} tracks {total_min}min",
        f"⚠incomplete {len(seq)}/{requested} tracks — stopped early, below the quality floor"
        if incomplete else None,
        f"{len(require_ids)} draft tracks included" if require_ids else None,
        f"slots {','.join(slots)}" if slots else None,
        f"buckets {','.join(buckets)}" if buckets else None,
        f"seed {seed}" if seed is not None else None,
    ]
    return " · ".join(p for p in parts if p)[:300]


def publish_set(client, tracks: list[SeqTrack], name: str, description: str) -> dict:
    """Publish the sequencing result as a playlist. Returns the created playlist.

    Private by default — since sending public=False at creation time has
    been observed (user testing) to still create a public playlist on
    Spotify's side, we force it private again with a details update right
    after creation."""
    playlist = client.create_playlist(name, description=description)
    client.change_playlist_details(playlist["id"], public=False)
    client.add_playlist_items(
        playlist["id"], [f"spotify:track:{t.id}" for t in tracks]
    )
    return playlist


# ---- Entry point ----

def make_set(
    db: Database,
    rules_path: Path,
    *,
    minutes: int | None = None,
    tracks: int | None = None,
    slots: list[str] | None = None,
    buckets: list[str] | None = None,
    countries: list[str] | None = None,
    curve: str | None = None,
    seed_track_id: str | None = None,
    seed: int | None = None,
    require_ids: set[str] | None = None,
) -> dict:
    """CLI entry point: build the pool → decide the track count → search → report.

    require_ids (draft tracks) are guaranteed to be in the set and are
    exempt from the slot/bucket/country filters — if a filter dropped one,
    it gets added back into the pool."""
    rules = load_rules(rules_path)
    curve_name = curve or rules["set"]["curve"]
    if curve_name not in rules["curves"]:
        raise SequenceError(
            f"Curve '{curve_name}' isn't in curves "
            f"(available: {', '.join(rules['curves'])})"
        )
    points = rules["curves"][curve_name]

    pool = build_pool(db.tracks_for_sequence(), rules,
                      slots=slots, buckets=buckets, countries=countries)

    require_ids = set(require_ids or [])
    if require_ids:
        # Draft tracks are explicitly chosen by the user — if a slot/bucket/
        # country filter dropped one, add it back from the unfiltered pool.
        # If it has no mixing data at all, it can't be placed.
        pool_ids = {t.id for t in pool}
        missing = require_ids - pool_ids
        if missing:
            full = {t.id: t for t in build_pool(
                db.tracks_for_sequence(), rules, slots=[], buckets=[])}
            not_mixable = sorted(i for i in missing if i not in full)
            if not_mixable:
                raise SequenceError(
                    f"Can't place {len(not_mixable)} draft track(s) "
                    "(not in your Liked Songs, or not yet enriched with BPM/key): "
                    + ", ".join(not_mixable)
                )
            pool.extend(full[i] for i in missing)
    if len(pool) < 2:
        raise SequenceError(f"Pool is too small ({len(pool)} tracks) — widen the filters.")

    # Always resolve the seed to a concrete value and record it in the
    # result — lets the user reproduce a set they liked with --seed, and
    # lets Hermes re-run a chosen candidate with --create
    if seed is None:
        seed = random.Random().randrange(1_000_000)
    rng = random.Random(seed)

    if tracks is not None:
        n = max(min(tracks, len(pool)), len(require_ids))
        seq = sequence_tracks(pool, n, rules, points,
                              seed_track_id=seed_track_id,
                              require_ids=require_ids, rng=rng)
    else:
        # Minutes mode: estimate the track count from the pool's average
        # duration, run once, then re-estimate from the actually-picked
        # tracks' average and run again (corrects for the engine favoring
        # long extended mixes, which biases the initial estimate short)
        target_ms = (minutes if minutes is not None
                     else rules["set"]["minutes"]) * 60_000
        avg_ms = sum(t.duration_ms for t in pool) / len(pool)
        seq = []
        for _ in range(2):
            n = min(max(2, round(target_ms / avg_ms)), len(pool))
            n = max(n, len(require_ids))  # every draft track must fit
            seq = sequence_tracks(pool, n, rules, points,
                                  seed_track_id=seed_track_id,
                                  require_ids=require_ids,
                                  rng=random.Random(seed))
            actual_avg = sum(t.duration_ms for t in seq) / len(seq)
            if abs(actual_avg - avg_ms) < avg_ms * 0.05:
                break
            avg_ms = actual_avg
    return {
        "tracks": seq,
        "report": render_report(seq, rules, require_ids=require_ids),
        "pool_size": len(pool),
        "requested": n,
        "curve": curve_name,
        "seed": seed,
        "require_ids": require_ids,
        # the Spotify API doesn't support folders, so a name prefix groups generated playlists instead
        "playlist_prefix": rules["set"].get("playlist_prefix", ""),
    }
