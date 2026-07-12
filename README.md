# mixmaster

Spotify 좋아요(Liked Songs) 곡을 DJ 관점 — 하모닉 믹싱(Camelot 휠), BPM
흐름, 에너지 곡선 — 으로 정렬해 플레이리스트를 자동 생성하는 도구.

```
 6. [ 5A 124.0 E0.92 2022] Work It Out     Trimtone     disco house  5A→5A same(1.00) Δbpm 0.0%
 7. [ 5A 126.0 E0.83 2023] Sambossa        Bellaire     disco house  5A→5A same(1.00) Δbpm 1.6%
★8. [ 6A 129.8 E0.95 2007] Girls Like Us   B15 Project  bassline     5A→6A up1(0.90) Δbpm 3.0%
```

## 무엇을 하나

1. **수집** — OAuth(PKCE)로 좋아요 곡을 SQLite에 동기화, 아티스트 태그는
   Last.fm에서 수집
2. **보강** — Spotify가 막은 BPM/키/에너지를 서드파티 API(FreqBlog,
   선택적으로 Musicae)로 채움 (pending/partial/failed 상태머신, 무료
   쿼터에 맞춘 드립 백필)
3. **분류** — YAML 규칙으로 장르 버킷(Beatport 체계, house/dnb/uk_garage
   등 40여 개) + DJ 슬롯(opener/warmup/peak/afterhours/closer) 부여
4. **시퀀싱** — 위치별 빔 서치로 트랙리스트 생성. 전이 비용(Camelot
   방향성, BPM ±6%·half/double, 에너지 연속성, 곡 단위 장르 겹침, 출시연도,
   blendability, 보컬 겹침 위험) + 위치 비용(에너지 곡선). 품질 바닥선에
   못 미치면 억지로 채우지 않고 미완성으로 종료
5. **발행** — 비공개 Spotify 플레이리스트 생성, 생성 조건을 설명란에 기록

모든 규칙(가중치, 제약, 에너지 곡선, 버킷 정의)은 `config/sequence.yaml`
`config/classify.yaml`에 있고 코드 수정 없이 편집·재실행할 수 있다.

## 왜 서드파티 API인가 — Spotify Web API 제약

- **2024-11-27부터 신규 앱은 Audio Features / Audio Analysis /
  Recommendations 차단 (403).** 대체 엔드포인트 없음 — BPM/키/에너지는
  API 밖에서 구해야 한다.
- **2026-02 변경 (3/9 시행, Development Mode 앱):** 배치 아티스트 조회
  제거(단건만), `POST /me/playlists`·`/playlists/{id}/items` 경로 변경,
  아티스트 `followers`/`popularity` 제거. `genres`는 문서상 유지지만
  실측으로는 항상 빈 배열 → 아티스트 태그는 Last.fm으로 대체됨.
- Development Mode 앱은 하루 약 600~700 요청에서 429 (실측). 코드가
  중단·재개를 처리하므로 큰 라이브러리는 며칠에 걸쳐 수집된다.

## 요구사항

- Python 3.12+ 및 [uv](https://docs.astral.sh/uv/)
- API 키 (모두 무료 티어로 동작):
  - **Spotify** Client ID — 필수 ([dashboard](https://developer.spotify.com/dashboard))
  - **FreqBlog** — BPM/키/에너지 보강 (무료: 1,000요청/월, 온디맨드 분석
    ~50곡/일 — 1,700곡 라이브러리 기준 완주 약 2개월, 유료 플랜으로 단축 가능)
  - **Last.fm** — 아티스트 태그 ([발급](https://www.last.fm/api/account/create), 한도 넉넉)
  - **Musicae** (선택) — 곡 단위 정밀 장르 + DJ 점수 9종.
    [Apify 액터](https://apify.com/musicae/dj-track-audio-analyzer)로 월
    ~1,000곡 배치 분석 → `scripts/export_ids.py`로 입력 추출 →
    `mixmaster import-musicae`로 적재

## 설정

### 1. Spotify 앱 등록

1. <https://developer.spotify.com/dashboard> → **Create app**
2. **Redirect URI**: `http://127.0.0.1:8888/callback`
   — `localhost`는 신규 앱에서 허용되지 않으므로 반드시 `127.0.0.1`
3. API 선택 항목이 있으면 **Web API** 체크
4. **Client ID** 복사 (PKCE 플로우라 Client secret 불필요)

### 2. 설정 파일

```sh
cp config.example.toml config.toml
# [spotify] client_id와 [enrichment] API 키들을 입력
```

### 3. 파이프라인 실행

```sh
uv run mixmaster auth      # 브라우저 → Spotify 로그인/권한 동의 (1회)
uv run mixmaster sync      # 좋아요 곡 + 아티스트 태그 → data/mixmaster.db
uv run mixmaster enrich --limit 30   # BPM/키/에너지 드립 보강 (매일 반복)
uv run mixmaster classify  # 장르 버킷 + DJ 슬롯 분류
uv run mixmaster stats     # 진행 현황
```

`sync`는 증분(새 좋아요만), `--full`이면 좋아요 해제까지 반영. 모든
명령은 중간에 끊겨도 재실행하면 이어서 진행된다 (멱등 upsert, 쿼터
429는 우아하게 중단·재개). `enrich --limit 30`은 FreqBlog 무료 티어
(1,000/월)에 맞춘 지속 가능 페이스다 — limit 없이 돌리면 한 달 쿼터를
하루에 태울 수 있다.

## 셋 만들기

```sh
# 딥하우스 계열 60분, 클래식 곡선(워밍업→피크→하강), 후보 3개 비교
uv run mixmaster sequence --minutes 60 --curve classic --candidates 3 \
  --bucket deep_house --bucket organic_house_downtempo

# 마음에 든 후보의 seed로 재현해서 비공개 플레이리스트 생성
uv run mixmaster sequence --minutes 60 --curve classic \
  --bucket deep_house --bucket organic_house_downtempo \
  --seed 549427 --create "Deep House 60"

# 초안 워크플로우: 좋아하는 곡 몇 개를 넣어두면 그 곡들을 랜드마크로
# 에너지 곡선에 맞게 분산 배치하고 사이를 채워 완성
uv run mixmaster sequence --minutes 60 --from-playlist <플레이리스트 URL>
uv run mixmaster sequence --minutes 60 --require-track <spotify_id> ...

# 기존 플레이리스트를 시퀀싱 규칙으로 재배열 (기본 dry-run)
uv run mixmaster resequence <플레이리스트 URL> [--apply | --create "이름"]
```

주요 옵션: `--tracks N`(곡 수 지정), `--slot peak`(DJ 슬롯 필터),
`--bucket k+rnb`(`+`는 교집합), `--country KR`(아티스트 국가 —
MusicBrainz), `--curve classic|linear|wave|flat`, `--seed N`(재현),
`--seed-track <id>`(첫 곡 지정), `--json`/`--json-out PATH`(구조화 출력,
에이전트 연동용).

같은 조건 + 같은 `--seed`는 항상 같은 셋. seed를 빼면 실행마다 다른
셋이 나온다 (모든 실행에 seed가 기록되므로 마음에 들면 재현 가능).

## 구조

```
src/mixmaster/
├── cli.py            # auth/sync/enrich/classify/import-musicae/sequence/resequence/stats
├── sync.py           # 수집: 좋아요 곡 + Last.fm 아티스트 태그
├── enrich.py         # 보강 상태머신 (드립 백필, 쿼터 대응)
├── enrichment/       # 어댑터: freqblog.py + musicae.py
├── classify.py       # YAML 규칙 → 장르 버킷/DJ 슬롯
├── sequence.py       # 빔 서치 시퀀싱 + 리포트 + 발행 + 재배열
├── musicbrainz.py    # 아티스트 국가
├── lastfm.py         # artist.getTopTags
├── db.py             # SQLite (user_version 마이그레이션, WAL)
└── spotify/          # OAuth PKCE + API 클라이언트 (재시도/쿼터 처리)
config/sequence.yaml  # 시퀀싱 규칙 — 사용자 편집 대상
config/classify.yaml  # 분류 규칙 — 사용자 편집 대상
docs/phase4-design.md # 시퀀싱 설계·리서치 근거·결정 기록
```

## 헤드리스 운영 (예: Raspberry Pi)

PKCE라 client secret이 없으므로, 브라우저 있는 기기에서 `mixmaster auth`
후 `data/tokens.json`을 서버로 복사하면 이후 토큰 갱신은 헤드리스로
동작한다. **같은 토큰 파일을 두 기기에서 동시에 갱신하면 refresh token
회전 때문에 한쪽이 무효화될 수 있으니 운영은 한쪽에서만.** cron으로
`sync`/`enrich --limit 30`/`stats`를 매일 돌리는 구성을 상정하고 만들었다
(FreqBlog 한도 리셋인 00:00 UTC 직후 추천). DB는 WAL 모드이므로 파일을
다른 기기로 복사하기 전에 `PRAGMA wal_checkpoint(TRUNCATE)`를 실행할 것.

에이전트(텔레그램 봇 등)에서 자연어로 셋 생성을 트리거하는 연동 예시는
`docs/hermes-skill.md`와 `scripts/hermes-seq.sh` 참고.

## 테스트

```sh
uv run pytest   # 145개
```

## 라이선스

[MIT](LICENSE)
