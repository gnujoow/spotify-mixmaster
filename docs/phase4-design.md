# Phase 4 — 시퀀싱 엔진 설계 (초안 v1)

작성: 2026-07-04 새벽 (자동 설계 세션). 상태: **v1 구현 완료** —
§9 질문에 사용자가 답했고(같은 날 확정, 답변은 §9에 기록) 그 결정대로
`src/mixmaster/sequence.py` + `config/sequence.yaml` + CLI `sequence`가
구현됨. 규칙 값은 전부 YAML에서 튜닝 가능.

---

## 1. 목표와 비목표

**목표**: 좋아요 라이브러리에서 조건(슬롯/버킷/길이/에너지 곡선)에 맞는
곡을 골라, DJ가 실제로 틀 법한 순서로 배열한 트랙리스트를 만든다.
키 호환(Camelot), BPM 전이, 에너지 곡선, 아티스트/키 다양성을 동시에
만족시키는 것이 핵심.

**비목표**:
- 오디오 크로스페이드/전환 지점 계산 (트랙 풀 재생 플레이리스트가 출력)
- 실시간 인터랙션 (한 번 실행 → 완성된 리스트)
- 무드 자유 텍스트 해석 (Phase 6에서 LLM 레이어로 추가)

## 2. 입력 데이터 현황 (2026-07-04 로컬 DB 실측)

| 항목 | 값 | 비고 |
|---|---|---|
| 좋아요 곡 | 1,718 | |
| 믹싱 축(camelot+bpm+energy) 보유 | 687 (40%) | Musicae 687 + FreqBlog 일부 중복 |
| Camelot 분포 | 24키 전부 존재 | 최다 3B(59) ~ 최소 5B(4) |
| BPM 분포 | 110–135에 60% 집중 | 하우스 중심 라이브러리 — 하모닉 체인 형성에 유리 |
| 슬롯 라벨 곡 | peak 490 / warmup 96 / closer 55 / opener 44 / afterhours 13 | 전부 camelot 보유 |
| key/bpm confidence | FreqBlog `raw`에 보존 | 컬럼 아님 — 시퀀서가 raw에서 파싱 |
| Musicae DJ 점수 | blendability, vocal_risk 포함 | 전이 비용 재료 |
| duration_ms | 전 곡 보유, 평균 238초 | 분 단위 셋 길이 계산 가능 |

**함의**: 지금도 687곡 풀로 시퀀싱이 성립한다 (프로토타입 검증 §4.3).
믹싱 축 없는 60%는 FreqBlog 드립(8/1 재개)과 8월 Apify 배치로 해소
예정이므로, **축 없는 곡은 풀에서 제외**가 기본값 (질문 Q9).

## 3. 문제 정의

수학적으로는 "부분집합 선택 + 순서화" — 후보 풀 P(수십~수백 곡)에서
N곡을 골라 순서를 정한다. 비용은 세 층위:

1. **전이 비용** (인접 곡 쌍): 키 호환, BPM 간격, 에너지 연속성,
   blendability, 버킷 전환
2. **위치 비용** (곡 × 셋 내 위치): 에너지 곡선 목표와의 편차,
   구간별 슬롯 적합도 (opener 구간엔 opener 곡)
3. **전역 제약**: 아티스트 최소 간격, 같은 키 연속 상한, 부스트 이동
   횟수 상한, 셋 길이

그래프로 보면 곡=노드, 전이 비용=엣지 가중치인 방향 그래프에서
위치 의존 비용이 붙은 경로 탐색. 최적해는 NP-hard(TSP 변형)지만
"충분히 좋은 셋"이 목표라 근사로 충분하다.

## 4. 알고리즘

### 4.1 후보 비교 (문헌·제품 조사 반영)

| 방식 | 장점 | 단점 | 판정 |
|---|---|---|---|
| 그리디 (다음 최적 곡) | 단순, 빠름 | 막다른 골목·꼬리 붕괴가 문헌으로 확인됨 (Bittner HAM-1/2 "poor pairings at path ends", Kell: 그리디 NN이 실제 DJ 순서와 가장 안 닮음) | 기준선 |
| **빔 서치** (폭 W 유지) | 막다른 골목 회피, **위치 의존 비용(곡선 목표)이 비용에 자연 수용**, 부분집합 선택 내장, 순수 파이썬 수백 ms, 결정론·설명 가능 | 전역 최적 보장 없음 (근시안) | **채택** |
| 시뮬레이티드 어닐링 | Pauws(ISMIR 2006)가 이 문제(부분집합+순서+전역 제약)를 정확히 정식화 — 파라미터 공개(t₀=1, ×0.9 냉각, replace/insert/delete/swap) | 설명 가능성 낮음, 빔 결과 대비 체감 개선 불확실 | 선택적 후처리 (v2) |
| TSP 솔버 / Held-Karp+2-opt | 전이 비용만이면 강력 (HarmonySet이 ≤20곡 Held-Karp 사용) | **위치 의존 비용이 고전 TSP를 깬다** — 곡선 목표가 비용에 못 들어감. OR-Tools는 Pi에 무거운 의존성 | 배제 |
| 랭크 매칭 (Cliff QTT, 2000) | 곡선 추종은 완벽, O(n log n) | 키/BPM 전이를 못 봄 — 초기해 생성용으로만 가치 | 배제 (아이디어만 차용) |

상용 제품(DJ.Studio Harmonize, HarmonySet, mixgraph)의 수렴점도 동일:
"휴리스틱 구성 + 국소 개선을 시간 예산 안에서" + 에너지는 목표 곡선
오버레이 + 하드 필터(±6% 등)는 점수화 전에 적용. 공개된 가중치 비율은
harmonic 35~70% / BPM 25~30% / genre ~15% — §6 기본값과 부합.

### 4.2 채택안: 위치별 빔 서치

```
풀 필터 (슬롯/버킷/축 보유) [+ 선택: 구간별 슬롯 쿼터 사전 배분]
→ 시작 후보 W개 (곡선 시작점 적합 순)
→ 위치 1..N-1: 각 빔에서 상위 K(≈8)곡 확장, 전이+위치 비용 합산,
  제약(아티스트 간격, 키 연속) 위반 가지치기 → 상위 W빔 유지
→ 최저 비용 빔 반환 [+ 선택(v2): SA/2-opt 후처리] → 전이 리포트
```

- 복잡도 O(N × W × |P|), 순수 파이썬으로 충분 (§4.3 실측).
- 결정론적 (동일 입력·설정 → 동일 셋). 다양성 옵션은 Q12.
- 슬롯 쿼터: 곡선 대신/함께 "25곡 = opener 2 + warmup 6 + peak 12 +
  closer 3 + ..." 식으로 구간별 후보를 미리 좁히는 방식 (Pauws의
  domain reduction) — Q2에서 곡선 방식과 함께 결정.
- 문헌 참고: Kell의 실측(연속 곡 간 BPM 변화 중앙값 0.12, 전이는
  '최대 유사'가 아니라 '일정한 중간 크기 스텝')은 전이 비용을 0으로
  만드는 게 목표가 아니라 **고른 페이스**가 목표임을 시사 —
  빔 서치가 뽑은 셋의 전이 분산을 리포트에 표기해 튜닝 참고.

### 4.3 프로토타입 실측 (scripts/proto_sequence.py, 로컬 DB 687곡)

- peak 20곡 / 곡선 `peak`: 전이 전부 0/±1/상대키 (최저 점수 0.85),
  BPM 최대 ±2.5%, 에너지 0.65→0.95(2/3 지점)→0.66. **관례에 부합.**
- warmup 15곡 / `linear`: 4A→3A→2A→1A→12A→11A 반시계 워킹, BPM 114→120.
- 490곡 풀·40곡·빔 60: **1.9초** (맥 기준; Pi 5에서도 수 초 예상).
- 발견 1: 같은 키 연속 상한 없으면 한 키에 9곡 눌러앉음 → 연속 3곡
  초과 시 페널티 추가로 해결 (3–4곡 플래토가 관례와도 일치).
- 발견 2: 슬롯 수치 폴백으로 들어온 이질 장르(peak 셋의 Nirvana)가
  하모닉하게 이어지면 뽑힘 → **버킷 전환 페널티** 필요 (Q8).

## 5. 비용 함수 상세

### 5.1 Camelot 이동 점수 (0–1, 높을수록 좋음)

리서치 근거: Mixed In Key 하모닉 믹싱 가이드/북, DJ TechTools.
순위는 업계 합의, 수치는 튜닝 시작점 (Q3).

| 이동 | 이름 | 점수 | 용도 |
|---|---|---|---|
| +0 | 같은 키 | 1.00 | 어디서나 (연속 상한 있음) |
| +1 | 도미넌트 | 0.90 | 에너지 업 기본 이동 |
| −1 | 서브도미넌트 | 0.90 | 에너지 다운 |
| A↔B 같은 번호 | 상대 장/단조 | 0.85 | 무드 전환 |
| B→A +1, A→B −1 | 대각선 (방향성!) | 0.70 | 무드+고도 동시 전환 |
| +2 | 에너지 부스트 (2반음) | 0.55 | 절제된 극적 상승 (횟수 제한) |
| −2 | 에너지 드롭 | 0.45 | 마무리 구간 |
| +7 | 부스트 (1반음) | 0.40 | 짧은 전환 한정 |
| ±3 + 레터 전환 | 병행 장/단조 | 0.30 | 드문 선언적 이동 |
| +4 | 미디언트 | 0.15 | 실험적 |
| 그 외 (+6 등) | 클래시 | 0.00 | 금지 |

에너지 곡선과 결합: 상승 구간은 시계방향(+) 이동 우대, 하강 구간은
반시계(−) 우대 — `direction_bias` 가중치로 옵션화.

**키를 하드 제약으로 안 두는 근거**: Kell & Tzanetakis(ISMIR 2013)의
BBC Essential Mix 114개 실측에서 키는 실제 DJ의 곡 선택·순서에서
통계적으로 유의미하지 않았다 (팀버·템포·라우드니스가 지배적).
Bittner(Spotify 2017)의 큐레이터 평가에서도 키 클래시 불만 0%.
하모닉 믹싱은 "지키면 좋은 소프트 우대"가 실무와 부합 — 그래서
기본값도 min_score 하드 컷 + 소프트 점수의 이중 구조 (Q3).

### 5.2 BPM 전이

- ±2% 무손실(비용 0) / ±4%까지 선형 증가 / **±6% 하드 경계**
  (CDJ ±6 관례 = 1반음 경계와 일치, 기존 결정과 동일)
- half/double 허용: **log2 템포 공간에서 옥타브 접기** (Bittner 방식 —
  87↔174가 같은 점에 매핑) 또는 단순히 `min(|Δ%|, 반/배속 후 |Δ%|)`.
  구현은 후자로 충분.
- 셋 수준 아크: 위치 비용의 BPM 목표(선택 축, Q5)로 "트랙당 +1 BPM
  점진 상승" 또는 "3–4곡 플래토 후 스텝" 패턴 유도 가능

### 5.3 Key confidence 게이트 (우리 데이터만의 강점)

상용 DJ 소프트웨어는 키를 그대로 믿는다 (실측 정확도 69–77%).
FreqBlog `key_confidence`가 있으므로: **낮은 신뢰(< 0.5)면 키 페널티를
중립 쪽으로 축소** — 금지하지 않고 BPM/에너지 중심 판정으로 폴백.
Musicae 곡(신뢰값 없음)은 1.0으로 취급.

### 5.4 위치 비용 — 에너지 곡선 프리셋

- `classic`: 워밍업 → 피크(2/3 지점) → 하강 마무리 (기본값 후보)
- `linear`: 단조 상승 (워밍업 셋)
- `wave`: 두 봉우리, 계곡에서 숨 고르기
- `flat`: 피크타임 유지 (7–8 에너지 지속, 짧은 계곡)
- 커스텀: YAML에 `[위치 비율, 목표 에너지]` 좌표 목록 → 선형 보간

슬롯 아크(선택): 셋을 구간으로 나눠 각 구간에 슬롯 라벨 적합 보너스
(opener 구간엔 opener 곡 우대). 곡선과 중복되는 면이 있어 Q2에서 결정.

### 5.5 전역 제약

| 제약 | 기본값 후보 | 근거 |
|---|---|---|
| 아티스트 최소 간격 | 5곡 | 관례 (백투백 회피, 명문화된 표준 없음) |
| 같은 키 연속 상한 | 3곡 (초과 시 페널티 0.5) | MIK "같은 키만은 지루" + 플래토 관례 |
| +2/+7 부스트 횟수 | 셋당 2회 | MIK "아껴 써라" |
| 버킷 전환 페널티 | 0.3/회 (호환 그룹 내 0) | 프로토타입 발견 2 |
| vocal_risk 페널티 | 인접 두 곡 모두 > 0.6이면 +0.2 | 보컬 겹침 위험 (Musicae 곡만) |

### 5.6 출시연도(era) 근접 — 2026-07-04 추가 (사용자 요청 + 리서치)

인접 곡의 출시연도 거리를 소프트 비용으로: ±3년 무비용(MIR 관례) →
15년에서 최대, `weights.era: 0`으로 끔. 연도는 FreqBlog `release_date`와
Musicae `album_release_date` 중 이른 값, **컴필레이션 앨범 연도는
재발매라 불신(중립 처리)**. 하드 컷을 안 쓰는 근거: 디스코 에딧은
원곡이 옛날이어도 실효 프로덕션이 현대, 메타데이터 오염 존재. 시대
격차의 물리적 실체는 라우드니스 전쟁(현대 마스터 ~5dB 큼, 1990~2005
구간이 최대 드리프트) — rekordbox Related Tracks의 Era 기준과 동일 발상.

## 6. YAML 스키마 초안 — `config/sequence.yaml`

```yaml
# 시퀀싱 규칙 — 수정 후 `mixmaster sequence` 재실행. 값은 전부 튜닝 가능.

set:
  tracks: 25            # 또는 minutes: 90 (duration_ms 합산, 둘 중 하나)
  curve: classic        # classic | linear | wave | flat | 커스텀 좌표
  # curve_points: [[0.0, 0.4], [0.66, 0.95], [1.0, 0.55]]  # 커스텀 시

pool:
  slots: [peak]         # track_class.dj_slots 필터 (any = 전체)
  buckets: [house, garage, disco_funk]   # 허용 버킷 (비우면 전체)
  require_mixing_axes: true              # camelot+bpm+energy 없는 곡 제외

transitions:
  camelot:              # 이동 → 점수 (0 = 금지)
    same: 1.0
    up1: 0.9
    down1: 0.9
    relative: 0.85
    diagonal: 0.7       # B→A +1, A→B −1 방향만
    boost2: 0.55
    drop2: 0.45
    boost7: 0.4
    parallel: 0.3
    mediant: 0.15
    min_score: 0.4      # 이 밑은 하드 컷 (0이면 소프트만)
    confidence_floor: 0.5   # key_confidence < 이 값이면 키 페널티 절반
  bpm:
    seamless_pct: 2
    max_pct: 6          # 하드 경계
    allow_half_double: true
  energy_step_max: 0.25 # 인접 곡 에너지 급락/급등 소프트 상한

constraints:
  artist_min_gap: 5
  max_same_key_run: 3
  max_boost_moves: 2    # +2/+7 합산
  bucket_change_penalty: 0.3

weights:                # 비용 성분 blend (합 1일 필요 없음)
  key: 0.40
  bpm: 0.25
  energy_continuity: 0.10
  blendability: 0.10
  curve: 0.60
  slot_fit: 0.20
  vocal_overlap: 0.10

search:
  beam_width: 40
  expand_per_beam: 8
  # seed: 42            # 지정 시 다양성 셔플 재현 (Q12)
```

## 7. CLI 초안

```bash
mixmaster sequence                         # sequence.yaml 기본값으로
mixmaster sequence --slot peak --bucket house --tracks 25
mixmaster sequence --minutes 90 --curve wave
mixmaster sequence --seed-track <spotify_id>   # 이 곡으로 시작 (Q11)
mixmaster sequence --dry-run               # 리스트+전이 리포트만 (기본)
mixmaster sequence --create "Friday Peak"  # Phase 5: 플레이리스트 생성

# 기존 플레이리스트 재배열 (2026-07-04 추가) — 부분집합 선택 없이 순서만
mixmaster resequence <ID|URL>              # dry-run
mixmaster resequence <ID|URL> --apply      # 원본 순서 덮어쓰기
mixmaster resequence <ID|URL> --create "이름"   # 원본 보존, 새로 생성
# 곡 보존 불변 조건: 배열된 곡 + 제약 미달 곡 + 데이터 없는 곡(원순서) 순
# 주의: playlist-read-private 스코프 추가로 최초 1회 재인증 필요
```

출력은 프로토타입과 같은 **전이 리포트** (키 이동·점수·BPM Δ·에너지)
— 사용자가 규칙 튜닝의 근거로 쓰는 핵심 UI. min_score 미만 전이,
부스트 사용 위치는 ⚠로 강조.

## 8. 모듈 구조 / 구현 상태

구현은 코드베이스 관례(플랫 모듈)에 맞춰 패키지가 아닌 단일 모듈:

```
src/mixmaster/sequence.py   # 풀 구성 / 비용 함수 / 빔 서치 / 리포트 / 진입점
config/sequence.yaml        # 규칙 (사용자 편집 대상, §9 결정이 기본값)
tests/test_sequence.py      # 35개 — Camelot 방향성·half/double·제약·재현성
```

v1 완료 (2026-07-04): CLI `mixmaster sequence` dry-run + 전이 리포트.
분 단위 길이는 2패스 보정(엔진이 긴 extended mix를 선호해 사전 추정이
빗나가는 편향 잡음). 검증용 프로토타입은 정식 엔진으로 대체 후 삭제.

v2 후보: 2-opt/SA 후처리(Pauws 파라미터), 슬롯 아크, 같은 곡 리믹스/
원곡 인접 방지, `--create`(Phase 5 연결), 기존 플레이리스트 시드.

## 9. 사용자 결정 — 확정 기록 (2026-07-04)

| # | 질문 | 결정 |
|---|---|---|
| Q1 | 셋 길이 기본 | **90분** (duration 합산, `--tracks`로 곡 수 지정 가능) |
| Q2 | 에너지 곡선 | **곡선만으로 충분** — 슬롯 아크 미구현 |
| Q3 | Camelot 점수표 | 제안 기본값 채택 (§5.1 표 + min_score 0.4) |
| Q4 | 부스트 상한 | **셋당 최대 4회** |
| Q5 | BPM 아크 | 없음 — **전이 ±6% 제약만** |
| Q6 | 같은 키 연속 | **제한 없음** (`max_same_key_run: 0`, 옵션은 유지) |
| Q7 | 아티스트 | 간격 규칙 대신 **연속 3곡까지 허용** (`max_artist_run: 3`, `artist_min_gap: 0`) |
| Q8 | 버킷 정책 | 제안 호환 그룹 채택 (sequence.yaml `bucket_affinity`) |
| Q9 | 축 없는 곡 | **우선 제외** (8월 백필 후 자연 편입) |
| Q10 | vocal_risk | **사용** (양쪽 > 0.6이면 페널티) |
| Q11 | 시드 곡 | `--seed-track` 지원. "기존 플레이리스트에서 시작"은 추후 후보 |
| Q12 | 재현성 | **실행마다 다르게** (시작 후보 샘플링 + 지터), `--seed`로 고정 |

## 10. 리서치 출처

**하모닉 믹싱 관례**
- Mixed In Key — [Harmonic Mixing Guide](https://mixedinkey.com/harmonic-mixing-guide/),
  책의 [Advanced Techniques](https://mixedinkey.com/book/use-advanced-harmonic-mixing-techniques/) ·
  [Energy Level](https://mixedinkey.com/book/control-the-energy-level-of-your-dj-sets/) 챕터
  — 이동 서열, +2/+7 부스트, 대각선 방향성, 에너지 1–10 의미, 워밍업 5:1
- DJ TechTools — [Advanced Key Mixing](https://djtechtools.com/2013/12/20/advanced-key-mixing-techniques-for-djs/) ·
  [Key Detection Comparison 2015](https://djtechtools.com/amp/2015/11/16/key-detection-software-comparison-2015-edition/)
  (검출 정확도 MIK 76.5% / Traktor 73.8% / rekordbox 69.2%)
- DJ.Studio — [Camelot Wheel](https://dj.studio/blog/camelot-wheel) ·
  [Anatomy of a Great DJ Mix](https://dj.studio/blog/anatomy-great-dj-mix-structure-energy-flow-transition-logic) (피크 2/3 지점)
- [Mixgraph BPM 가이드](https://www.mixgraph.io/learn/bpm-guide)
  (±2 BPM 무손실 / ±4–5 체감 / 플래토 구조), CDJ 피치 ±6/±10/±16 관례

**알고리즘 문헌**
- Bittner et al. (Spotify), *Automatic Playlist Sequencing and Transitions*,
  [ISMIR 2017](https://archives.ismir.net/ismir2017/paper/000086.pdf) —
  최단 해밀턴 경로 정식화, log2 템포 옥타브 접기, 그리디 HAM-1/2의 한계
- Kell & Tzanetakis, *Empirical Analysis of Track Selection and Ordering
  in EDM*, [ISMIR 2013](https://ismir2013.ismir.net/wp-content/uploads/2013/09/210_Paper.pdf) —
  실제 DJ 셋에서 키 비유의미, BPM 변화 중앙값 0.12, 그리디 NN 반증
- Pauws, Verhaegh & Vossen, *Fast Generation of Optimal Music Playlists
  using Local Search*, [ISMIR 2006](https://ismir2006.ismir.net/PAPERS/ISMIR0631_Paper.pdf) —
  부분집합+순서+전역 제약의 SA 정식화 (v2 후처리 시 채택할 파라미터)
- Cliff, *Hang the DJ*, [HPL-2000-104](https://shiftleft.com/mirrors/www.hpl.hp.com/techreports/2000/HPL-2000-104.pdf) —
  QTT 곡선 랭크 매칭

**제품·오픈소스**
- [DJ.Studio Harmonize](https://help.dj.studio/en/articles/7878402-harmonize-previously-automix) —
  시간 예산 anytime 탐색, Key/BPM 슬라이더
- [HarmonySet](https://www.harmonyset.com/guides/dj-set-energy-flow) —
  harmonic 70/BPM 30, ≤20곡 Held-Karp + 2-opt
- [mixgraph.io](https://www.mixgraph.io/learn/energy-flow-guide) —
  harmonic 35/BPM 25/genre 15, ±3 BPM, 에너지 프리셋 5종
- Mixxx — AutoDJ는 FIFO(시퀀싱 없음). 단 `KeyUtils::getCompatibleKeys`
  = 같은 키 + 상대 장단조 + 완전 4/5도 = Camelot ±1과 일치 (호환 집합 검증)
