"""Phase 3: genre bucket + DJ slot classification.

Rules live in config/classify.yaml and are meant to be edited by the
user directly. classify() recomputes the entire track_class table from
YAML + enrichment data, so it's idempotent — rerunning after editing
the rules reclassifies everything under the new rules.

- Genre bucket: **all** buckets whose YAML keywords match a track's tag
  pool (artist Last.fm tags + FreqBlog genre) on a word boundary (as of
  2026-07-04, multiple buckets are allowed — a 'jackin house' track
  matches both jackin_house and house). Stored as a JSON array like
  dj_slots, ordered by YAML priority (first item = primary bucket).
- DJ slot: [min, max) range conditions on numeric axes like energy/bpm.
  A track can land in multiple slots (that's expected); if a condition
  axis is missing, the track is excluded from that slot.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .db import Database

UNCLASSIFIED = "etc"


def load_rules(path: Path) -> dict:
    rules = yaml.safe_load(path.read_text())
    if not isinstance(rules, dict) or "genre_buckets" not in rules or "dj_slots" not in rules:
        raise ValueError(f"Rules file must contain genre_buckets/dj_slots: {path}")
    return rules


def _kw_matches(kw: str, tag: str) -> bool:
    """Word-boundary matching — prevents substring false positives like
    'electro' matching 'electronic' or 'rap' matching 'trap'. 'house'
    still matches 'deep house'."""
    return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", tag) is not None


def buckets_for(tags: list[str], rules: dict) -> list[str]:
    """All buckets matching the tag pool, in YAML order (first item =
    primary). Parent and child genres are both allowed: 'jackin house'
    matches both jackin_house and house (since the keyword 'house' also
    matches as a word)."""
    pool = [t.lower() for t in tags if t]
    matched = []
    for bucket, keywords in rules["genre_buckets"].items():
        for kw in keywords or []:
            # str(): a keyword like "140" may get parsed as a number in YAML
            if any(_kw_matches(str(kw).lower(), tag) for tag in pool):
                matched.append(bucket)
                break
    return matched


def bucket_for(tags: list[str], rules: dict) -> str:
    """Single primary (highest-priority) bucket — kept for backward compatibility."""
    matched = buckets_for(tags, rules)
    return matched[0] if matched else UNCLASSIFIED


def slots_for(track: dict, rules: dict) -> list[str]:
    """Slot matching. A slot's value is either a single condition set
    (dict) or a list of condition sets — with a list, fully satisfying
    just one set is enough to match (OR). Hybrid setup: pairing a
    Musicae-score condition set (peak_time, etc.) with a numeric-range
    fallback set means tracks with scores are judged by score and
    tracks without are judged by range.
    A set with a missing condition axis fails to match."""
    matched = []
    for slot, spec in rules["dj_slots"].items():
        condition_sets = spec if isinstance(spec, list) else [spec]
        for conditions in condition_sets:
            if not conditions:
                continue  # guard against an empty set matching every track
            ok = all(
                track.get(axis) is not None
                and bounds[0] <= track[axis] < bounds[1]
                for axis, bounds in conditions.items()
            )
            if ok:
                matched.append(slot)
                break
    return matched


def _features(t: dict) -> dict:
    """Merge numeric axes for slot matching — FreqBlog takes priority,
    Musicae only fills in what's missing. If Musicae DJ scores
    (warmup/peak_time/...) are present, they're added as axes so they
    can be used directly in YAML slot conditions."""
    feat = {
        axis: t[axis] if t[axis] is not None else t.get(f"m_{axis}")
        for axis in ("bpm", "energy", "valence", "danceability")
    }
    if t.get("musicae_scores"):
        for k, v in json.loads(t["musicae_scores"]).items():
            feat.setdefault(k, v)
    return feat


def classify_all(db: Database, rules_path: Path) -> dict[str, Any]:
    rules = load_rules(rules_path)
    tracks = db.tracks_for_classify()
    rows = []
    bucket_counts: dict[str, int] = {}
    slot_counts: dict[str, int] = {}
    for t in tracks:
        # Genre resolution is two-tiered: track-level (Musicae genres)
        # takes top priority when present; otherwise fall back to
        # artist tags + FreqBlog genre. Multiple buckets allowed.
        buckets: list[str] = []
        if t.get("musicae_genres"):
            buckets = buckets_for(json.loads(t["musicae_genres"]), rules)
        if not buckets:
            tag_pool = list(t["tags"]) + ([t["genre"]] if t["genre"] else [])
            buckets = buckets_for(tag_pool, rules)
        if not buckets:
            buckets = [UNCLASSIFIED]
        slots = slots_for(_features(t), rules)
        rows.append((t["spotify_id"], json.dumps(buckets), json.dumps(slots)))
        for b in buckets:
            bucket_counts[b] = bucket_counts.get(b, 0) + 1
        for s in slots:
            slot_counts[s] = slot_counts.get(s, 0) + 1
    db.replace_track_class(rows, datetime.now(timezone.utc).isoformat())
    return {"total": len(rows), "buckets": bucket_counts, "slots": slot_counts}
