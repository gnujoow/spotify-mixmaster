# mixmaster

플레이리스트를 만드는 건 노력이 많이 들어요. DJ 관점에서는 리스트된
음악에서 큐레이션하는 게 일이죠. 좋아하는 노래에서 장르·무드에 맞게
자동으로 생성해보세요.

하모닉 믹싱(Camelot 휠), BPM 흐름, 에너지 곡선을 기준으로 빔 서치가
트랙리스트를 짭니다.

CLI로도 사용할 수 있고, [hermes-agent](https://github.com/NousResearch/hermes-agent)를
이용해서 사용할 수도 있어요.

```
 6. [ 5A 124.0 E0.92 2022] Work It Out     Trimtone     disco house  5A→5A same(1.00) Δbpm 0.0%
 7. [ 5A 126.0 E0.83 2023] Sambossa        Bellaire     disco house  5A→5A same(1.00) Δbpm 1.6%
★8. [ 6A 129.8 E0.95 2007] Girls Like Us   B15 Project  bassline     5A→6A up1(0.90) Δbpm 3.0%
```

## 특징

- **하모닉 믹싱** — Camelot 휠 방향성 점수 (same/up1/relative/boost...)
- **BPM 흐름** — ±6% 전이, half/double(87≈174) 매칭
- **에너지 곡선** — classic(피크 후반) / linear / wave / flat, YAML로 커스텀
- **장르 버킷 + DJ 슬롯** — Beatport 체계 40여 버킷, opener~closer 슬롯 분류
- **초안 워크플로우** — 좋아하는 곡 몇 개를 플레이리스트에 넣어두면
  랜드마크로 분산 배치하고 사이를 채워 완성
- **품질 바닥선** — 기준 미달 전이로 억지로 채우지 않고 미완성으로 종료
- **재현 가능** — 모든 실행에 seed 기록, 같은 seed = 같은 셋
- 모든 규칙(가중치·제약·곡선·버킷)은 `config/*.yaml` — 코드 수정 없이 튜닝

## 사용하는 API

| API | 용도 | 무료 티어 |
|---|---|---|
| [Spotify Web API](https://developer.spotify.com/documentation/web-api) | 좋아요 곡 수집, 플레이리스트 생성 (OAuth PKCE) | Dev Mode 하루 ~600 요청 (실측) |
| [FreqBlog](https://freqblog.com) | BPM · Camelot 키 · 에너지 · 무드 (주 보강 소스) | 1,000요청/월, 온디맨드 분석 ~50곡/일 |
| [Last.fm](https://www.last.fm/api) | 아티스트 태그 → 장르 분류 | 넉넉함 |
| [MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API) | 아티스트 국가 (`--country` 필터) | 1 req/s, 키 불필요 |
| [Musicae (Apify 액터)](https://apify.com/musicae/dj-track-audio-analyzer) — 선택 | 곡 단위 정밀 장르, DJ 점수 9종 | Apify 크레딧으로 월 ~1,000곡 |

> **왜 서드파티 API인가?** Spotify가 2024-11-27부터 신규 앱의 Audio
> Features / Audio Analysis / Recommendations를 차단했다 (대체 없음).
> 2026-02 변경으로 아티스트 배치 조회·`genres` 필드도 사실상 사라져서,
> BPM/키/에너지는 FreqBlog, 장르는 Last.fm 태그로 대체한다.
> 상세는 [docs/api-responses.md](docs/api-responses.md) 참고.

## Pre-requisite

- [uv](https://docs.astral.sh/uv/) + Python 3.12+
- Spotify 계정과 [개발자 대시보드](https://developer.spotify.com/dashboard)에서
  만든 앱의 Client ID (설정 방법은 아래)
- [FreqBlog](https://freqblog.com) API 키 — BPM/키/에너지 보강
- [Last.fm](https://www.last.fm/api/account/create) API 키 — 아티스트 태그
- (선택) [Apify](https://apify.com/musicae/dj-track-audio-analyzer) 계정 —
  Musicae 곡 단위 장르·DJ 점수 배치 분석

## 설치

```sh
git clone https://github.com/gnujoow/mixmaster.git
cd mixmaster
uv sync
```

## 설정

**1. Spotify 앱 등록** — <https://developer.spotify.com/dashboard> →
Create app:

- **Redirect URI**: `http://127.0.0.1:8888/callback`
  (`localhost`는 신규 앱에서 거부됨 — 반드시 `127.0.0.1`)
- API 선택 항목이 있으면 **Web API** 체크
- 생성 후 **Client ID** 복사 (PKCE라 secret 불필요)

**2. 설정 파일**

```sh
cp config.example.toml config.toml
```

`config.toml`에 Spotify Client ID와 API 키 입력:

```toml
[spotify]
client_id = "..."

[enrichment]
freqblog_api_key = "..."   # BPM/키/에너지 보강
lastfm_api_key = "..."     # 아티스트 태그 (https://www.last.fm/api/account/create)
# musicae_api_key = "..."  # 선택
```

## 실행

```sh
uv run mixmaster auth              # ① Spotify 로그인 (브라우저, 1회)
uv run mixmaster sync              # ② 좋아요 곡 + 아티스트 태그 수집
uv run mixmaster enrich --limit 30 # ③ BPM/키/에너지 보강 (매일 드립)
uv run mixmaster classify          # ④ 장르 버킷 + DJ 슬롯 분류
uv run mixmaster stats             # 진행 현황 확인
```

- 모든 명령은 중간에 끊겨도 재실행하면 이어서 진행 (멱등, 429 시 우아한 중단)
- `enrich --limit 30`은 FreqBlog 무료 티어(1,000/월)에 맞춘 페이스 —
  **limit 없이 돌리면 한 달 쿼터를 하루에 태울 수 있다**
- `sync`는 증분. 좋아요 해제까지 반영하려면 `sync --full`

## 셋 만들기

```sh
# 딥하우스 60분, 워밍업→피크→하강 곡선, 후보 3개 비교
uv run mixmaster sequence --minutes 60 --curve classic --candidates 3 \
  --bucket deep_house --bucket organic_house_downtempo

# 마음에 든 후보의 seed로 비공개 플레이리스트 생성
uv run mixmaster sequence --minutes 60 --curve classic \
  --bucket deep_house --seed 549427 --create "Deep House 60"

# 초안: 플레이리스트에 넣어둔 곡들을 반드시 포함해서 완성
uv run mixmaster sequence --minutes 60 --from-playlist <URL>

# 기존 플레이리스트 재배열 (기본 dry-run)
uv run mixmaster resequence <URL> [--apply | --create "이름"]
```

| 옵션 | 설명 |
|---|---|
| `--minutes N` / `--tracks N` | 셋 길이 (분 또는 곡 수) |
| `--bucket X` | 장르 버킷 필터 (반복=OR, `k+rnb`처럼 `+`는 교집합) |
| `--slot X` | DJ 슬롯 필터 (opener/warmup/peak/afterhours/closer) |
| `--curve X` | 에너지 곡선 (classic/linear/wave/flat) |
| `--country CC` | 아티스트 국가 (예: `KR`) |
| `--candidates N` | 후보 N개 생성·비교 |
| `--seed N` | 재현 (같은 조건+seed = 같은 셋) |
| `--seed-track ID` | 이 곡으로 시작 |
| `--require-track ID` / `--from-playlist REF` | 초안 곡 반드시 포함 (★ 표시) |
| `--create "이름"` | 비공개 플레이리스트로 발행 |
| `--json` / `--json-out PATH` | 구조화 출력 (에이전트 연동용) |

## hermes-agent 연동

[hermes-agent](https://github.com/NousResearch/hermes-agent)를 쓰고
있다면 스킬로 등록해 자연어로 셋 생성을 트리거할 수 있다:

- 스킬 패키지: [`hermes/mixmaster-dj/SKILL.md`](hermes/mixmaster-dj/SKILL.md)
- 상세 레시피(자연어→옵션 번역, 후보 크리틱 루프, 운영 알림):
  [`docs/hermes-skill.md`](docs/hermes-skill.md)
- 실행 래퍼: [`scripts/hermes-seq.sh`](scripts/hermes-seq.sh) —
  에이전트 터미널 도구의 타임아웃/출력 잘림을 피하는 시작·폴링 2명령 체계

## 헤드리스 운영

PKCE라 client secret이 없다. 브라우저 있는 기기에서 `mixmaster auth` 후
`data/tokens.json`을 서버로 복사하면 토큰 갱신이 헤드리스로 동작한다.

- ⚠️ **같은 토큰을 두 기기에서 동시에 갱신 금지** — refresh token 회전으로
  한쪽이 무효화된다. 운영은 한쪽에서만.
- cron 예시: 매일 `sync` → `enrich --limit 30` → `stats`
  (FreqBlog 일일 한도 리셋인 00:00 UTC 직후 추천)
- DB는 WAL 모드 — 파일을 다른 기기로 복사하기 전에
  `sqlite3 data/mixmaster.db "PRAGMA wal_checkpoint(TRUNCATE)"`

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

## 테스트

```sh
uv run pytest   # 145개
```

## 라이선스

[MIT](LICENSE)
