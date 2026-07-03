# Enrichment API 응답 비교 (실측)

2026-07-03, 좋아요 곡 DB에서 뽑은 실제 곡으로 각 API를 호출한 원본 응답.
샘플 곡: BVNQUET - Bringing Me Joy (Hutcher Remix), Blue Stahli - Takedown,
Aruhtra - Imagine. 전체 원본은 `data/enrichment_comparison.json`.

## 1. Musicae — Spotify 호환 API

`GET https://spotify-extended-audio-features-api.p.rapidapi.com/v1/audio-features/{spotify_id}`
(헤더: `X-RapidAPI-Key`, `X-RapidAPI-Host`)

Spotify가 차단한 `audio_features` 원본 스키마 그대로다. **Spotify 응답이
곧 이 형태였으므로, 별도의 "Spotify 응답"은 이것으로 갈음된다.**

```json
{
  "id": "05DtOBax1OjnbiAkftPSDq",
  "danceability": 0.792,
  "energy": 0.855,
  "key": 11,
  "mode": 0,
  "loudness": -7.455,
  "tempo": 130.074,
  "time_signature": 4,
  "valence": 0.915,
  "acousticness": 0.0212,
  "instrumentalness": 0.000133,
  "liveness": 0.0852,
  "speechiness": 0.208,
  "duration_ms": 166615,
  "type": "audio_features",
  "uri": "spotify:track:05DtOBax1OjnbiAkftPSDq",
  "track_href": "https://api.spotify.com/v1/tracks/05DtOBax1OjnbiAkftPSDq",
  "analysis_url": "https://api.spotify.com/v1/audio-analysis/05DtOBax1OjnbiAkftPSDq"
}
```

- 키는 `key`(0~11 피치 클래스) + `mode`(1=장조, 0=단조) → Camelot은 직접 변환 필요.
- 장르 없음.

### 필드 설명 (Spotify audio_features 정의 그대로)

| 필드 | 스케일 | 의미 |
|---|---|---|
| `tempo` | BPM | 템포 추정치 |
| `key` | 0~11 | 피치 클래스 (0=C, 1=C♯/D♭, 2=D … 11=B). 감지 실패 시 -1 |
| `mode` | 0/1 | 1=장조(Major), 0=단조(Minor) |
| `time_signature` | 3~7 | 박자 (x/4 의미, 4면 4/4) |
| `energy` | 0~1 | 강도·활동성의 지각적 측정. 음량, 다이내믹 레인지, 음색, 온셋 밀도의 조합 — 데스메탈이 높고 발라드가 낮은 축 |
| `danceability` | 0~1 | 춤 적합도 — 템포, 비트 강도, 리듬 규칙성 기반 |
| `valence` | 0~1 | 음악적 긍정성. 높으면 밝음/행복, 낮으면 어둡고 슬픔·분노 쪽. 무드 축의 X축으로 쓰기 좋음 (energy가 Y축) |
| `loudness` | dB (~-60~0) | 트랙 전체 평균 음량 |
| `acousticness` | 0~1 | 어쿠스틱(비전자) 사운드일 신뢰도 |
| `instrumentalness` | 0~1 | 보컬 없음 신뢰도 — 0.5 이상이면 기악곡 경향 |
| `liveness` | 0~1 | 라이브 녹음(관객 소리) 확률 — 0.8 이상이면 라이브 유력 |
| `speechiness` | 0~1 | 말소리 비율 — 0.66↑ 토크/스포큰워드, 0.33~0.66 랩 등 혼재, 0.33↓ 일반 음악 |
| `duration_ms` | ms | 곡 길이 |
| `analysis_url` 등 | URL | Spotify 원본 링크 — 신규 앱에선 403이라 장식일 뿐 |

## 2. Musicae — DJ Track Audio Analysis API

`GET https://dj-track-audio-analysis-api.p.rapidapi.com/v2/audio-analysis/{spotify_id}`
(같은 RapidAPI 키, 별도 구독)

```json
{
  "track": {
    "ids": { "spotify": "05DtOBax1OjnbiAkftPSDq", "isrc": "DGA0Q2315985" },
    "name": "Bringing Me Joy - Hutcher Remix",
    "popularity": 33,
    "duration_ms": 166615,
    "loudness_db": -7.455,
    "is_vocal_heavy": false,
    "is_acoustic": false,
    "is_instrumental": false,
    "is_live_recording": false,
    "is_club_loud": false
  },
  "rhythm": {
    "bpm": 130.074,
    "bucket": "allegro",
    "beats": 361,
    "beats_per_bar": 4,
    "bars": 90,
    "time_signature": "4/4",
    "half_time_bpm": 65.037,
    "double_time_bpm": 260.148,
    "phrases_s": { "bar_8": 14.8, "bar_16": 29.5, "bar_32": 59.0 },
    "phrases_count": { "bar_16": 5, "bar_32": 2 }
  },
  "harmony": {
    "key": 11,
    "mode": "minor",
    "camelot": "10A",
    "camelot_number": 10,
    "camelot_letter": "A",
    "open_key": "3m",
    "note": "Bm"
  },
  "score": {
    "danceability": 0.792,
    "energy": 0.855,
    "speechiness": 0.208,
    "acousticness": 0.021,
    "instrumentalness": 0.0,
    "liveness": 0.085,
    "valence": 0.915,
    "dance_floor": 0.82,
    "chill": 0.003,
    "aggressive": 0.837,
    "hype": 0.908,
    "groove": 0.792,
    "warmup": 0.248,
    "peak_time": 0.836,
    "blendability": 0.436,
    "vocal_risk": 0.525
  },
  "mood": {
    "label": "energetic",
    "vector": {
      "happy": 0.915, "sad": 0.085, "aggressive": 0.837,
      "relaxed": 0.083, "party": 0.677
    }
  },
  "genres": ["uk garage", "bassline"]
}
```

- **Camelot·Open Key가 바로 나온다** (변환 불필요).
- **`genres`가 곡 단위** — Spotify의 아티스트 단위 태그보다 정확한 축.
  (다른 샘플: Aruhtra - Imagine → `["funky house"]`)
- DJ 성능 점수 9종(`warmup`, `peak_time`, `dance_floor`, `hype`,
  `blendability`, `vocal_risk`...)은 우리 시퀀싱 엔진(에너지 곡선)에 바로
  쓸 수 있는 형태.
- `phrases_count`(16/32바 프레이즈)까지 있어 믹스 포인트 계산에도 유용.

### 필드 설명

**`track` 블록** — 곡 식별과 성격 플래그:

| 필드 | 의미 |
|---|---|
| `ids.spotify` / `ids.isrc` | Spotify ID와 ISRC — 우리 DB와 양방향 매칭 가능 |
| `popularity` | Spotify 인기도 0~100 (Spotify 본체에선 Development Mode 앱에 더 이상 안 주는 값) |
| `loudness_db` | 평균 음량 (dB) |
| `is_vocal_heavy` | 보컬 비중이 높은 곡인지 |
| `is_acoustic` / `is_instrumental` / `is_live_recording` | 어쿠스틱 / 기악곡 / 라이브 녹음 플래그 |
| `is_club_loud` | 클럽 기준 음압으로 마스터링됐는지 — 낮으면 게인 보정 필요할 수 있음 |

**`rhythm` 블록** — 템포와 구조:

| 필드 | 의미 |
|---|---|
| `bpm` | 정밀 BPM (float) |
| `bucket` | 템포 구간 이름 (largo → andante → moderato → allegro …) — BPM 범위 필터링용 |
| `beats` / `bars` | 트랙 전체 비트 수 / 마디 수 |
| `half_time_bpm` / `double_time_bpm` | 하프/더블타임 환산 BPM — 장르 넘나드는 전환(예: 140 dubstep ↔ 70 hip-hop)에 바로 사용 |
| `phrases_s` | 1/2/4/8/16/32/64마디 프레이즈의 실제 길이(초) |
| `phrases_count` | 트랙에 들어가는 16마디/32마디 프레이즈 개수 — 인트로/아웃트로 믹스 구간 설계용 |

**`harmony` 블록** — 키:

| 필드 | 의미 |
|---|---|
| `key` / `mode` | 피치 클래스 0~11 / "major"·"minor" (문자열인 점이 Spotify 스키마와 다름) |
| `camelot` | Camelot 코드 (예: "10A") — `camelot_number`/`camelot_letter`로 분해값도 제공 |
| `open_key` | Traktor식 Open Key 표기 (예: "3m") |
| `note` | 사람이 읽는 키 이름 (예: "Bm") |

**`score` 블록** — Spotify식 7종(energy, danceability, valence…은 위 1번 표와 동일 정의) + DJ 점수 9종. 공식 문서 설명: *"tempo, key, energy, danceability, loudness, speechiness, valence, 비트 구조로부터 계산되며, 절대값보다 곡 간 비교용 가이드로 쓸 것"*:

| 필드 | 의미 (0~1) |
|---|---|
| `dance_floor` | 댄스플로어 적합도 — 종합 지표 |
| `peak_time` | 피크타임 셋 적합도 |
| `warmup` | 오프닝/웜업 슬롯 적합도 |
| `chill` | 칠아웃/쿨다운 적합도 |
| `hype` | 고조감 — 텐션을 끌어올리는 정도 |
| `groove` | 그루브 — 리듬의 몸을 움직이게 하는 정도 |
| `aggressive` | 공격성 |
| `blendability` | 블렌딩 용이성 — 길고 부드러운 전환이 쉬운 곡인지 |
| `vocal_risk` | 믹스 중 보컬 충돌 위험 — 높으면 보컬 겹침 주의 |

**`mood` / `genres`**:

| 필드 | 의미 |
|---|---|
| `mood.label` | 대표 무드 한 개 (예: energetic, tense) |
| `mood.vector` | happy/sad/aggressive/relaxed/party 5축 확률 — 우리 무드 분류의 원료로 적합 |
| `genres` | **곡 단위** 장르 배열 (예: ["uk garage", "bassline"]) |

## 3. FreqBlog

`GET https://api.freqblog.com/lookup?track={곡명}&artist={아티스트}`
(헤더: `X-Api-Key`)

### 3a. 카탈로그 히트 (Blue Stahli - Takedown)

```json
{
  "track_name": "Takedown",
  "artist_name": "Blue Stahli",
  "album_name": null,
  "mbid": "ae2dcfbc-9f6f-4ee3-be3c-acea116185d0",
  "isrc": null,
  "duration_ms": null,
  "bpm": 143.97,
  "bpm_alt": null,
  "bpm_confidence": null,
  "key": "G#-Major",
  "key_int": 8,
  "mode": 1,
  "camelot": "4B",
  "open_key": "9d",
  "energy": null,
  "loudness_db": null,
  "danceability": 0.7267,
  "valence": null,
  "speechiness": null,
  "instrumentalness": 0.0058,
  "liveness": null,
  "acousticness": 0.0,
  "time_signature": null,
  "mood": "tense",
  "mood_vector": {
    "happy": 0.4178, "sad": 0.0167, "aggressive": 0.9914,
    "relaxed": 0.0068, "party": 0.8962
  },
  "onset_rate": 2.8796,
  "dynamic_complexity": 2.1646,
  "tuning_frequency": 434.19,
  "average_loudness": 0.9681,
  "genre": "electronic",
  "extended": { "gender": "male", "timbre": "dark", "tonal_atonal": "atonal" },
  "feature_source": "acousticbrainz",
  "backfill_status": "queued"
}
```

### 3b. 카탈로그 미스 → 202 (온디맨드 분석 큐잉)

```json
{
  "status": "queued",
  "outcome": "accepted",
  "message": "Track 'Bringing Me Joy - Hutcher Remix' by 'BVNQUET' not found in catalog. An on-demand ingest has been queued — typically ready within a few minutes..."
}
```

- 카탈로그에 없는 곡은 **202를 주고 몇 분 뒤 재조회**해야 한다
  (무료 티어는 온디맨드 분석 하루 ~50곡 제한).
- 히트여도 `feature_source: "acousticbrainz"`(레거시 데이터셋) 출신이면
  **`energy`, `valence` 등이 null**일 수 있다 — 자체 backfill이 큐잉됨.
- `genre`는 단일 대분류 문자열 (`"electronic"` 수준의 굵기).

### 필드 설명 (공식 필드 레퍼런스 기준 + 실측 주석)

| 필드 | 의미 | 공식 커버리지 표기 |
|---|---|---|
| `bpm` + `bpm_confidence` | BPM과 곡별 신뢰도 | 100% |
| `bpm_alt` | 하프/더블타임 보정 BPM — 비트 그리드를 잘못 잡았다고 판단될 때만 채워짐 (예: Blinding Lights → bpm 85, bpm_alt 170) | 해당 시 |
| `key` / `key_int` / `mode` / `key_confidence` | 사람이 읽는 키("G#-Major") + Spotify형 숫자(0~11, 0/1) + 신뢰도 | 100% |
| `camelot` / `open_key` | Camelot("4B") / Open Key("9d") | 100% |
| `energy` | 0~1 정규화 RMS 에너지 | 100% **(단, 실측: AcousticBrainz 출신 곡에서 null — 표기와 괴리 있음)** |
| `loudness_db` | LUFS식 dB | 100% |
| `danceability` / `valence` / `acousticness` / `instrumentalness` / `liveness` / `speechiness` | Spotify와 같은 축이지만 librosa 휴리스틱 근사치 — 공식 문서도 *"approximate; calibrate per use-case"* | 100% |
| `mood` | MIREX식 라벨 7종: happy, calm, sad, tense, energetic, melancholic, neutral | 100% |
| `mood_vector` | 5축 확률 (happy/sad/aggressive/relaxed/party) | AcousticBrainz 출신만 |
| `representative_segment_start` | 최고 에너지 30초 구간 시작점(초) — 핫큐 후보. 카탈로그 대부분(30초 프리뷰 분석)에선 0.0 | 100% |
| `onset_rate` | 초당 온셋 수 — 높을수록 퍼커시브 | AB 출신만 |
| `dynamic_complexity` | 음량 변화폭(dB) — 다이내믹 레인지 | AB 출신만 |
| `tuning_frequency` | A4 기준 추정 Hz (현대 녹음은 440 근처) | AB 출신만 |
| `average_loudness` | 지각적 평균 음량 0~1 | AB 출신만 |
| `mbid` / `isrc` | MusicBrainz ID / ISRC | ~13% / ~79% |
| `genre` | 단일 장르 태그 — iTunes 우선, 그다음 AcousticBrainz, Last.fm | ~94% |
| `feature_source` | 데이터 출처 — **값 품질 해석의 열쇠**: `essentia_preview`(30초 프리뷰를 자체 분석), `acousticbrainz`(2022년 덤프 매칭 — 구멍 많음), `fma`, `msd`, `user_upload` | 100% |
| `backfill_status` | 더 나은 데이터로 재분석하는 대기열 상태 (`queued` 등) | — |
| `album_name` / `release_date` / `duration_ms` / `explicit` | 카탈로그 메타데이터 | ~92–99% |

## 에너지는 어느 정도로 나오나

| 소스 | 필드 | 스케일 | 실측 |
|---|---|---|---|
| Musicae Spotify 호환 | `energy` | 0~1 (Spotify와 동일 정의) | 3/3 곡 모두 값 있음 (0.855 / 0.896 / 0.959) |
| Musicae DJ | `score.energy` | 0~1, 위와 **완전 동일 값** (같은 엔진) + warmup/peak_time 등 파생 점수 | 2/2 곡 값 있음 |
| FreqBlog | `energy` | 0~1이지만 **AcousticBrainz 출신 히트에서 null** | 1/1 히트에서 null |

→ 에너지 곡선(웜업→피크→쿨다운) 설계에는 현재 Musicae 쪽 데이터가 안정적.
FreqBlog는 자체 분석이 완료된 곡이면 채워질 수 있어 50곡 본 비교에서 채움
비율을 측정할 예정.

## 장르는 어느 정도로 나오나

| 소스 | 형태 | 예시 | 평가 |
|---|---|---|---|
| Spotify (아티스트 단위) | 태그 배열, 곡이 아닌 아티스트 기준 | "korean r&b", "k-indie" | 파편화 + 수집이 일일 쿼터에 막힘 (600/1874) |
| Musicae DJ | **곡 단위** 배열 | `["uk garage", "bassline"]`, `["funky house"]` | DJ 분류 축으로 가장 유용 |
| FreqBlog | 단일 대분류 문자열 | `"electronic"` | 너무 굵어서 버킷 상위 레벨로만 사용 가능 |

## 응답 속도 (스모크 3곡 기준)

- Musicae Spotify 호환: 중앙값 ~0.6초
- Musicae DJ: ~1.3초 (1건은 콜드 캐시로 30초 타임아웃 → 재시도 필요)
- FreqBlog: ~2.4초 (+ 미스 시 202 후 몇 분 대기)

---

# 50곡 본 비교 결과 (2026-07-03)

시드 고정 랜덤 50곡. 상세: `data/enrichment_comparison.json`.

## 커버리지

| 소스 | 응답 | 비고 |
|---|---|---|
| Musicae (양쪽 모두) | **8~9곡에서 429** | RapidAPI BASIC 플랜의 **일일 쿼터**가 ~10여 건 수준. 1,718곡 백필에는 무료 티어 사용 불가 |
| FreqBlog | **50/50 (100%)** | 첫 패스 19히트 + 카탈로그 미스 31곡을 온디맨드 분석(202) → 3분 뒤 재조회로 전부 회수. SUMIN, Kyary Pamyu Pamyu 같은 K/J 롱테일 포함 |

## FreqBlog 필드 채움율 (50곡)

bpm 50/50 · camelot 50/50 · mood 49/50 · genre 49/50 · **energy 41/50**
— energy null 9곡은 전부 `feature_source: acousticbrainz` (2022 덤프 출신,
backfill 큐잉됨). 자체 분석(`essentia_preview`) 곡은 40/40 전부 채워짐.

## 정확도 (Musicae가 응답한 8곡 교차검증)

- **BPM: 7/8 일치** (±3%, half/double 인정). 유일한 불일치는 Aruhtra -
  Imagine (musicae 118.4 vs freqblog 151.4 — 30초 프리뷰 분석의 한계로 추정).
- **Camelot 정확 일치는 2/8**이지만 불일치 6건을 뜯어보면 무작위 오류가 아님:

| 곡 | Musicae | FreqBlog | 관계 |
|---|---|---|---|
| BVNQUET - Bringing Me Joy | 10A (Bm) | 7A (Dm, conf .87) | 단3도 혼동 — **비호환** |
| Aruhtra - Imagine | 2B (F#) | 2A (D#m, conf .81) | 나란한조 — 믹스 호환 |
| Samm Henshaw - Only One to Blame | 3A (B♭m) | 3B (D♭, AB출신) | 나란한조 — 믹스 호환 |
| Bobby Patterson - How Do You Spell Love | 3A (B♭m) | 6A (Gm, conf .93) | 단3도 혼동 — **비호환** |
| Pat Lok - My Own Throne | 4A (Fm) | 5A (Cm, conf .83) | 완전5도(±1) — 믹스 호환 |
| Michele Chiavarini - Let Me See You | 3B (D♭) | 4A (Fm, conf .85) | 대각 이동 — 대체로 호환 |

→ 6건 중 4건은 Camelot 휠에서 인접/나란한조라 실전 믹스에선 무해.
진짜 문제는 단3도 혼동 2건. 어느 쪽이 맞는지는 귀로 판정 필요
(Musicae는 Spotify 구 분석기 값, FreqBlog는 Essentia HPCP + confidence 제공).

## Musicae DJ `genres` 실측 (8곡)

6/8 채워짐, 곡 단위로 정밀 (`["northern soul", "soul"]`, `["disco house",
"funky house"]`...), 2곡은 빈 배열.

## 비용 관점 (1,718곡 백필 기준)

- **Musicae**: BASIC 일일 쿼터 ~10여 건 → 무료로는 사실상 불가, RapidAPI 유료 필요.
- **FreqBlog**: 무료 1,000요청/월 + `/bulk`(ISRC 50곡/호출) + 온디맨드 분석
  ~50곡/일. 샘플 기준 라이브러리의 ~62%가 카탈로그 미스라 온디맨드 큐가
  병목 → 무료로는 매일 돌려서 ~3주, 유료(£0.17/1k, 최소 플랜)면 훨씬 빠름.
  우리 곡 전체 ISRC 보유율 100%라 `/bulk` 경로와 궁합이 좋음.
