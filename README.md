# mixmaster

Spotify 좋아요(Liked Songs) 곡을 DJ 관점 — 장르/무드, 키 호환성(Camelot 휠),
BPM 흐름 — 으로 정렬해 플레이리스트를 자동 생성하는 도구.

Spotify가 2024-11-27부터 신규 앱의 Audio Features / Audio Analysis /
Recommendations 엔드포인트를 차단했기 때문에, BPM·키·무드는 서드파티 API로
보강(enrichment)한다. Spotify Web API는 좋아요 곡 수집, 아티스트 장르,
플레이리스트 생성에만 사용한다.

추가로 2026-02 Web API 변경(3/9 시행)으로 Development Mode 앱은:

- 배치 조회 제거 — 아티스트는 `GET /artists/{id}`로 단건씩 조회 (수천 곡
  라이브러리면 장르 첫 수집이 다소 오래 걸림, 이후엔 증분)
- `POST /users/{id}/playlists` → `POST /me/playlists`,
  `/playlists/{id}/tracks` → `/playlists/{id}/items`
- 아티스트 객체에서 `followers`/`popularity` 제거, `genres`는 유지되지만
  비공식적으로 deprecated 언급이 있음 → Phase 3 장르 분류가 이 필드에
  의존하므로, 필요 시 MusicBrainz/Last.fm 태그로 대체할 수 있게 설계 예정

## 요구사항

- Python 3.12+ 및 [uv](https://docs.astral.sh/uv/)

## 설정

### 1. Spotify 앱 등록

1. <https://developer.spotify.com/dashboard> → **Create app**
2. App name / description은 자유 (예: `mixmaster`)
3. **Redirect URI**: `http://127.0.0.1:8888/callback`
   — `localhost`는 신규 앱에서 허용되지 않으므로 반드시 `127.0.0.1`로 입력
4. API 선택 항목이 있으면 **Web API** 체크
5. 생성 후 **Client ID**를 복사 (PKCE 플로우라 Client secret은 필요 없음)

### 2. 설정 파일

```sh
cp config.example.toml config.toml
# config.toml의 [spotify] client_id에 복사한 Client ID 입력
```

### 3. 인증 및 동기화

```sh
uv run mixmaster auth      # 브라우저가 열림 → Spotify 로그인/권한 동의
uv run mixmaster sync      # 좋아요 곡 + 아티스트 태그(Last.fm) → data/mixmaster.db
uv run mixmaster enrich    # BPM/Camelot/energy/mood 보강 (FreqBlog, 드립)
uv run mixmaster classify  # 장르 버킷 + DJ 슬롯 분류 (config/classify.yaml 규칙)
uv run mixmaster stats     # DB 현황
```

`sync`는 기본이 증분 동기화(마지막 동기화 이후 새로 좋아요한 곡만 수집)이고,
좋아요 해제된 곡까지 반영하려면 `uv run mixmaster sync --full`.
중간에 끊겨도 재실행하면 이어서 진행된다(페이지 단위 커밋, 멱등 upsert).

## 구조

```
src/mixmaster/
├── cli.py            # auth / sync / stats
├── config.py         # config.toml + 환경변수
├── db.py             # SQLite 스키마 (user_version 마이그레이션)
├── sync.py           # Phase 1: 수집 로직
└── spotify/
    ├── auth.py       # OAuth Authorization Code + PKCE, 토큰 캐시/갱신
    └── client.py     # /me/tracks, /artists, 플레이리스트 생성·곡 추가
```

로드맵: ② 서드파티 API로 BPM/키/무드 보강(어댑터 패턴) → ③ 장르/무드 분류 →
④ 시퀀싱 엔진(Camelot 인접 이동, BPM 전이, 에너지 곡선 — 규칙은 YAML 설정)
→ ⑤ 플레이리스트 업로드 → ⑥ Raspberry Pi 자동화.

## Raspberry Pi 배포 메모

PKCE라 client secret이 없으므로, 맥에서 `mixmaster auth`로 인증한 뒤
`data/tokens.json`을 Pi로 복사하면 이후 토큰 갱신은 헤드리스로 동작한다.
(단, 같은 토큰 파일을 두 기기에서 동시에 갱신하면 refresh token 회전 때문에
한쪽이 무효화될 수 있으니 운영은 한쪽에서만.)

## 테스트

```sh
uv run pytest
```
