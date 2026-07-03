"""Phase 3: 장르 버킷 + DJ 슬롯 분류.

규칙은 config/classify.yaml에 있고 사용자가 직접 수정한다. classify는
YAML + enrichment 데이터에서 track_class 테이블을 통째로 재계산하는
멱등 연산이라, 규칙을 고친 뒤 다시 돌리면 전체가 새 규칙으로 재분류된다.

- 장르 버킷: 곡의 태그 풀(아티스트 Last.fm 태그 + FreqBlog genre)에
  YAML의 키워드가 단어 경계로 매치되는 **모든** 버킷 (2026-07-04부터
  복수 허용 — 'jackin house' 곡은 jackin_house와 house 둘 다). 저장은
  dj_slots처럼 JSON 배열, 순서는 YAML 우선순위(첫 항목 = 대표 버킷).
- DJ 슬롯: energy/bpm 등 수치 축의 [min, max) 범위 조건. 한 곡이 여러
  슬롯에 걸릴 수 있고(정상), 조건 축이 결측이면 그 슬롯엔 안 들어간다.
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
        raise ValueError(f"규칙 파일에 genre_buckets/dj_slots가 필요합니다: {path}")
    return rules


def _kw_matches(kw: str, tag: str) -> bool:
    """단어 경계 매칭 — 'electro'가 'electronic'에, 'rap'이 'trap'에
    걸리는 부분 문자열 오탐을 막는다. 'house'는 'deep house'에 매치됨."""
    return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", tag) is not None


def buckets_for(tags: list[str], rules: dict) -> list[str]:
    """태그 풀에 매치되는 모든 버킷 — YAML 순서 유지 (첫 항목 = 대표).
    상위/하위 장르 동시 허용: 'jackin house'는 jackin_house와 (키워드
    'house'가 단어로 걸리는) house에 둘 다 들어간다."""
    pool = [t.lower() for t in tags if t]
    matched = []
    for bucket, keywords in rules["genre_buckets"].items():
        for kw in keywords or []:
            # str(): YAML에서 "140" 같은 키워드가 숫자로 파싱될 수 있다
            if any(_kw_matches(str(kw).lower(), tag) for tag in pool):
                matched.append(bucket)
                break
    return matched


def bucket_for(tags: list[str], rules: dict) -> str:
    """대표(최우선) 버킷 하나 — 하위 호환용."""
    matched = buckets_for(tags, rules)
    return matched[0] if matched else UNCLASSIFIED


def slots_for(track: dict, rules: dict) -> list[str]:
    """슬롯 판정. 슬롯 값은 조건 세트 하나(dict) 또는 목록(list of dict) —
    목록이면 세트 중 하나만 전부 만족해도 매치(OR). 하이브리드 구성:
    Musicae 점수 축(peak_time 등) 세트 + 수치 범위 폴백 세트를 나란히 두면
    점수 있는 곡은 점수로, 없는 곡은 범위로 판정된다.
    조건 축이 결측인 세트는 불만족."""
    matched = []
    for slot, spec in rules["dj_slots"].items():
        condition_sets = spec if isinstance(spec, list) else [spec]
        for conditions in condition_sets:
            if not conditions:
                continue  # 빈 세트가 모든 곡에 매치되는 것 방지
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
    """슬롯 판정용 수치 축 병합 — FreqBlog 우선, 결측만 Musicae로 보충.
    Musicae DJ 점수(warmup/peak_time/...)가 있으면 축으로 추가돼
    YAML 슬롯 조건에서 바로 쓸 수 있다."""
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
        # 장르는 2단계: 곡 단위(Musicae genres)가 있으면 최우선,
        # 못 정하면 아티스트 태그 + FreqBlog genre로 폴백. 복수 버킷.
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
