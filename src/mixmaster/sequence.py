"""Phase 4: 시퀀싱 엔진 — 빔 서치로 DJ 셋 트랙리스트 생성.

규칙은 config/sequence.yaml (사용자 편집 대상). 설계 근거는
docs/phase4-design.md. 곡=노드, 전이 비용(키/BPM/에너지/blend/버킷) +
위치 비용(에너지 곡선 목표 편차)을 합산하며 위치별 빔 서치로 탐색한다.
결정론이 필요하면 --seed로 지터를 고정한다.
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
        raise SequenceError(f"규칙 파일에 {'/'.join(required)}가 필요합니다: {path}")
    return rules


# ---- 풀 구성 ----

@dataclass
class SeqTrack:
    id: str
    name: str
    artist: str
    buckets: list[str]  # 복수 허용 (첫 항목 = 대표), 상위+하위 장르 공존
    slots: list[str]
    bpm: float
    camelot: str
    energy: float
    duration_ms: int
    key_confidence: float | None
    vocal_risk: float | None
    blendability: float | None
    genres: frozenset[str]  # 곡 단위 세부 장르 (Musicae, 폴백 FreqBlog 단일)
    year: int | None = None  # 출시연도 — 두 소스 중 이른 값, 컴필은 불신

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
    """출시연도 — 두 소스 중 이른 값. Musicae의 앨범 연도는 컴필레이션이면
    재발매 연도라 불신한다 (틀린 연도로 벌주느니 중립이 낫다 — 리서치 결론).
    FreqBlog(iTunes 계열) 연도가 있으면 그쪽이 원발매에 가깝다."""
    fb_year = _parse_year((freqblog_raw or {}).get("release_date"))
    album = (musicae_raw or {}).get("album") or {}
    mu_year = _parse_year(album.get("album_release_date"))
    if album.get("album_type") == "compilation":
        mu_year = None
    years = [y for y in (fb_year, mu_year) if y is not None]
    return min(years) if years else None


def _bpm_in_profile(bpm: float, ranges: list[list[float]]) -> bool:
    """장르 프로파일 BPM 판정 — half/double(87≈174)도 인정."""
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
    """DB 행 → 필터링된 시퀀싱 풀. slots/buckets가 None이면 YAML 값 사용.

    버킷 스펙은 'k+rnb'처럼 +로 교집합(모두 보유)을 요구할 수 있고,
    스펙 여러 개는 OR. 버킷을 지정하면 genre_profiles의 해당 버킷 BPM
    범위도 적용 — 단, 프로파일 없는 버킷으로 매치된 곡은 안 자른다.
    countries는 ISRC 앞 2글자(등록 국가, 예: KR) 필터 — 대략적이지만
    태그에 안 잡히는 자국 곡을 걷어내는 데 유용하다."""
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
        track_slots = json.loads(r["dj_slots"])
        if slots and not set(slots) & set(track_slots):
            continue
        raw_bucket = r["genre_bucket"]
        # 복수 버킷은 JSON 배열, 재분류 전 옛 데이터는 평문 문자열
        track_buckets = (json.loads(raw_bucket)
                         if raw_bucket.startswith("[") else [raw_bucket])
        if countries:
            # 아티스트 국가(MusicBrainz) 우선 — ISRC 등록 국가는 배급
            # 경로를 따라가서(한국 인디가 QZ/US로 등록) 부정확하다.
            # 아티스트 국가를 모르면(미수집/불명) ISRC 폴백.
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
            # BPM 프로파일은 곡이 매치된 요청 버킷 기준 — 프로파일 없는
            # 버킷(rnb 등)으로 들어온 곡은 다른 버킷(hiphop 70~110)의
            # 범위에 잘리면 안 된다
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
    """(시계방향 정규화 거리 -5..6, 레터 전환 여부)."""
    d = (b.cam_num - a.cam_num) % 12
    if d > 6:
        d -= 12
    return d, a.cam_letter != b.cam_letter


def move_name(a_letter: str, d: int, flip: bool) -> str | None:
    """이동 이름 — YAML scores의 키. 이름 없는 이동은 None (점수 0).

    대각선은 방향성이 있다 (B→A는 +1, A→B는 -1만 호환).
    병행 장/단조도 방향성 (A→B +3, B→A -3). +7 부스트는 정규화하면 -5."""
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


# ---- 비용 ----

def bpm_delta_pct(a: SeqTrack, b: SeqTrack, allow_half_double: bool) -> float:
    """전이에 필요한 최소 템포 조정률(%). half/double 매칭 포함."""
    mults = (1.0, 0.5, 2.0) if allow_half_double else (1.0,)
    return min(abs(b.bpm * m - a.bpm) / a.bpm * 100 for m in mults)


def transition_cost(a: SeqTrack, b: SeqTrack, rules: dict) -> float | None:
    """인접 곡 전이 비용. None이면 금지된 전이."""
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
        return None  # 하드 컷 — 단 키를 신뢰 못 하면 금지 대신 중립 판정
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
    if a_set & b_set:  # 상위 버킷 공유(둘 다 house 등)면 무비용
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
    """출시연도 거리 0~1 — window 이내 무비용, cap에서 최대 (그 너머 동일).
    연도를 모르면 중립 0.5. 근거: rekordbox Era 매칭, MIR ±3년 관례,
    라우드니스 전쟁(시대별 마스터링 격차) — docs/phase4-design.md."""
    if a.year is None or b.year is None:
        return 0.5
    d = abs(a.year - b.year)
    window = era_cfg.get("window_years", 3)
    cap = era_cfg.get("cap_years", 15)
    if d <= window:
        return 0.0
    return min(1.0, (d - window) / max(cap - window, 1))


def genre_distance(a: SeqTrack, b: SeqTrack) -> float:
    """곡 단위 장르 거리 0~1 — overlap coefficient(|교집합|/작은쪽 크기)의
    보수. 태그가 많은 곡이 불리해지는 Jaccard 대신, '세부 장르 하나라도
    공유하면 결이 통한다'는 DJ 직관에 맞는 계수를 쓴다. 한쪽이라도
    장르가 없으면 중립 0.5."""
    if not a.genres or not b.genres:
        return 0.5
    shared = len(a.genres & b.genres)
    return 1.0 - shared / min(len(a.genres), len(b.genres))


def curve_target(points: list[list[float]], x: float) -> float:
    """[위치 비율, 목표 에너지] 좌표의 선형 보간."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y1
    return points[-1][1]


def position_cost(t: SeqTrack, pos: int, n: int, points: list, w: dict) -> float:
    x = pos / max(n - 1, 1)
    return w["curve"] * abs(t.energy - curve_target(points, x))


# ---- 빔 서치 ----

@dataclass
class _Beam:
    seq: list[int]
    cost: float
    artist_last: dict[str, int]   # 아티스트 → 마지막 등장 위치
    artist_run: int               # 마지막 아티스트 연속 길이
    boosts: int
    req_left: frozenset[int] = frozenset()  # 아직 안 놓은 초안(필수) 곡 인덱스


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
    """풀에서 n곡을 골라 배열. 확장 불가능해지면 그때까지의 최선을 반환.

    require_ids(초안 곡)가 주어지면 그 곡들은 반드시 셋에 포함된다 —
    에너지 곡선에 맞는 위치로 mixmaster가 분산 배치하고(랜드마크), 필수
    곡은 품질 바닥선·아티스트·부스트 제약을 면제받아(사용자가 명시
    선택) 항상 놓일 수 있다. 남은 자리 수가 미배치 필수 곡 수까지
    줄어들면 그 자리는 필수 곡만으로 채워 포함을 보장한다."""
    rng = rng or random.Random()
    w = rules["weights"]
    cons = rules["constraints"]
    search = rules["search"]
    width, expand = search["beam_width"], search["expand_per_beam"]
    jitter = search.get("jitter", 0.0)
    draft = rules.get("seed_draft") or {}
    req_bonus = draft.get("bonus", 0.5)          # 필수 곡 선호 가중(비용 감산)
    req_bad_penalty = draft.get("bad_transition_penalty", 5.0)  # 금지 전이라도 배치

    required_idx = frozenset(
        i for i, t in enumerate(pool) if require_ids and t.id in require_ids
    )

    def jit() -> float:
        return rng.uniform(0, jitter) if jitter else 0.0

    if seed_track_id is not None:
        starts = [i for i, t in enumerate(pool) if t.id == seed_track_id]
        if not starts:
            raise SequenceError(
                "시드 곡이 풀에 없습니다 — 믹싱 데이터가 없거나 슬롯/버킷 "
                "필터에 걸렸습니다."
            )
    else:
        # 시작 후보는 상위 3W에서 W개 무작위 샘플 — 지터만으로는 빔이
        # 같은 최적해로 수렴해 실행 간 다양성이 안 생긴다 (Q12 결정)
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
            # 남은 자리 == 미배치 필수 곡 수면 이 자리는 필수 곡만 (포함 보장)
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
                # 필수 곡은 소프트 제약(아티스트/부스트/바닥선)을 면제 —
                # 사용자가 고른 곡이므로 거친 전이는 리포트로 경고만 한다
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
                    tc = req_bad_penalty  # 금지 전이라도 필수 곡은 배치
                # 품질 바닥선: 이 비용을 넘는 전이로 억지로 채우느니
                # 미완성으로 끝낸다 (사용자 결정 — dnb 풀 소진 사례).
                # 필수 곡은 면제.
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
            break  # 더 못 뻗음 — 지금까지의 최선으로
        candidates.sort(key=lambda b: b.cost)
        beams = candidates[:width]

    # 필수 곡을 다 넣은 빔 우선 → 길이 → 비용
    best = min(beams, key=lambda b: (len(b.req_left), -len(b.seq), b.cost))
    return [pool[i] for i in best.seq]


# ---- 리포트 / 구조화 출력 ----

def transitions_data(seq: list[SeqTrack], rules: dict) -> list[dict]:
    """인접 전이 정보 — 사람용 리포트와 --json(Hermes 크리틱용) 공용."""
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
    """--json 출력용 페이로드 — Hermes가 셋을 평가·선택하는 데 필요한 전부."""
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
            warn = {"boost": " ⚠부스트", "bpm": " ⚠BPM"}.get(x["warn"], "")
            move = (f"{x['camelot']} {x['move']}({x['key_score']:.2f}) "
                    f"Δbpm {x['bpm_pct']:.1f}%{warn}")
        genres = ",".join(sorted(t.genres)[:2]) or t.buckets[0]
        mark = "★" if t.id in require_ids else " "  # ★ = 초안(필수) 곡
        lines.append(
            f"{mark}{pos:>2}. [{t.camelot:>3} {t.bpm:5.1f} E{t.energy:.2f} "
            f"{t.year or '----'}] "
            f"{t.name[:34]:36} {t.artist[:14]:14} {genres[:24]:26} {move}"
        )
    total_ms = sum(t.duration_ms for t in seq)
    boosts = sum(1 for x in trans if x["boost"])
    avg_pct = sum(x["bpm_pct"] for x in trans) / len(trans) if trans else 0.0
    tail = (f" · 초안 {sum(1 for t in seq if t.id in require_ids)}곡 ★"
            if require_ids else "")
    lines.append(
        f"\n{len(seq)}곡 · {total_ms // 60000}분 · 부스트 {boosts}회 · "
        f"평균 Δbpm {avg_pct:.1f}%{tail}"
    )
    return "\n".join(lines)


# ---- 기존 플레이리스트 재배열 ----

_PLAYLIST_REF_RE = re.compile(r"playlist[/:]([A-Za-z0-9]+)")


def parse_playlist_ref(ref: str) -> str:
    """URL(open.spotify.com/playlist/..), URI(spotify:playlist:..), 순수 ID
    모두 허용."""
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
    """플레이리스트 곡들(부분집합 선택 없음)을 시퀀싱 규칙으로 재배열.

    ordered_ids는 입력 곡 전체를 보존한다 — 배열된 곡 + (제약 때문에 못
    이어붙인 곡) + (믹싱 데이터가 없어 배열 불가한 곡) 순. --apply가
    파괴적이므로 곡을 잃지 않는 것이 불변 조건."""
    rules = load_rules(rules_path)
    curve_name = curve or rules["set"]["curve"]
    if curve_name not in rules["curves"]:
        raise SequenceError(
            f"곡선 '{curve_name}'이 curves에 없습니다 "
            f"(가능: {', '.join(rules['curves'])})"
        )
    points = rules["curves"][curve_name]

    playlist_ids = list(dict.fromkeys(playlist_ids))  # 중복 제거 (순서 유지)
    by_id = {r["spotify_id"]: r for r in rows}
    known_rows = [by_id[i] for i in playlist_ids if i in by_id]
    # 플레이리스트 멤버십이 곧 선택이므로 슬롯/버킷 필터는 무시
    pool = build_pool(known_rows, rules, slots=[], buckets=[])
    if len(pool) < 2:
        raise SequenceError(
            f"믹싱 데이터가 있는 곡이 {len(pool)}곡뿐입니다 — 재배열 불가."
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


# ---- 발행 (Phase 5) ----

def describe_set(result: dict, *, slots, buckets, seed) -> str:
    """플레이리스트 설명란 — 생성 조건 자동 기록 (Spotify 최대 300자)."""
    seq = result["tracks"]
    total_min = sum(t.duration_ms for t in seq) // 60_000
    requested = result.get("requested")
    incomplete = requested is not None and len(seq) < requested
    require_ids = result.get("require_ids") or set()
    parts = [
        f"mixmaster 생성 · 곡선 {result['curve']} · {len(seq)}곡 {total_min}분",
        f"⚠미완성 {len(seq)}/{requested}곡 — 품질 기준 미달로 조기 종료"
        if incomplete else None,
        f"초안 {len(require_ids)}곡 포함" if require_ids else None,
        f"슬롯 {','.join(slots)}" if slots else None,
        f"버킷 {','.join(buckets)}" if buckets else None,
        f"seed {seed}" if seed is not None else None,
    ]
    return " · ".join(p for p in parts if p)[:300]


def publish_set(client, tracks: list[SeqTrack], name: str, description: str) -> dict:
    """시퀀싱 결과를 플레이리스트로 생성. 반환: 생성된 플레이리스트.

    비공개가 원칙 — 생성 시 public=False로 보내도 공개로 만들어지는
    Spotify 동작이 보고돼서(사용자 실측), 생성 직후 상세 변경으로
    비공개를 한 번 더 강제한다."""
    playlist = client.create_playlist(name, description=description)
    client.change_playlist_details(playlist["id"], public=False)
    client.add_playlist_items(
        playlist["id"], [f"spotify:track:{t.id}" for t in tracks]
    )
    return playlist


# ---- 진입점 ----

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
    """CLI 진입점: 풀 구성 → 곡 수 결정 → 탐색 → 리포트.

    require_ids(초안 곡)는 반드시 셋에 포함되며 슬롯/버킷/국가 필터를
    면제받는다 — 필터에 걸려 빠졌으면 풀에 다시 넣는다."""
    rules = load_rules(rules_path)
    curve_name = curve or rules["set"]["curve"]
    if curve_name not in rules["curves"]:
        raise SequenceError(
            f"곡선 '{curve_name}'이 curves에 없습니다 "
            f"(가능: {', '.join(rules['curves'])})"
        )
    points = rules["curves"][curve_name]

    pool = build_pool(db.tracks_for_sequence(), rules,
                      slots=slots, buckets=buckets, countries=countries)

    require_ids = set(require_ids or [])
    if require_ids:
        # 초안 곡은 사용자가 명시 선택 — 슬롯/버킷/국가 필터로 빠졌으면
        # 무필터 풀에서 되살려 넣는다. 믹싱 데이터가 없으면 배치 불가.
        pool_ids = {t.id for t in pool}
        missing = require_ids - pool_ids
        if missing:
            full = {t.id: t for t in build_pool(
                db.tracks_for_sequence(), rules, slots=[], buckets=[])}
            not_mixable = sorted(i for i in missing if i not in full)
            if not_mixable:
                raise SequenceError(
                    f"초안 곡 {len(not_mixable)}곡을 배치할 수 없습니다 "
                    "(좋아요 목록에 없거나 BPM/키 보강 미완료): "
                    + ", ".join(not_mixable)
                )
            pool.extend(full[i] for i in missing)
    if len(pool) < 2:
        raise SequenceError(f"풀이 너무 작습니다 ({len(pool)}곡) — 필터를 넓히세요.")

    # 시드를 항상 구체값으로 확정해 결과에 기록 — 마음에 든 셋을
    # --seed로 재현하고, Hermes가 고른 후보를 --create로 재실행할 수 있게
    if seed is None:
        seed = random.Random().randrange(1_000_000)
    rng = random.Random(seed)

    if tracks is not None:
        n = max(min(tracks, len(pool)), len(require_ids))
        seq = sequence_tracks(pool, n, rules, points,
                              seed_track_id=seed_track_id,
                              require_ids=require_ids, rng=rng)
    else:
        # 분 단위: 풀 평균으로 곡 수를 추정해 한 번 뽑고, 실제 뽑힌 곡들의
        # 평균으로 재추정해 한 번 더 (엔진이 긴 extended mix를 선호해
        # 사전 추정이 짧게 나오는 편향 보정)
        target_ms = (minutes if minutes is not None
                     else rules["set"]["minutes"]) * 60_000
        avg_ms = sum(t.duration_ms for t in pool) / len(pool)
        seq = []
        for _ in range(2):
            n = min(max(2, round(target_ms / avg_ms)), len(pool))
            n = max(n, len(require_ids))  # 초안 곡은 전부 들어가야 함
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
        # Spotify API가 폴더를 미지원해 이름 프리픽스로 생성물을 모은다
        "playlist_prefix": rules["set"].get("playlist_prefix", ""),
    }
