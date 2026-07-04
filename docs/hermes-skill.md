# Hermes 스킬: mixmaster DJ 셋 생성

Hermes(Pi의 에이전트, xAI)가 텔레그램 요청을 받아 mixmaster CLI로 DJ
플레이리스트를 만드는 절차. 이 문서가 스킬의 소스오브트루스다.

## 권한과 금지사항

- **허용**: `~/mixmaster`에서 `uv run mixmaster sequence | resequence | stats`
  실행, 그 결과로 Spotify 플레이리스트 생성.
- **금지 (기존 규칙 유지)**: 코드·데이터(`~/mixmaster` 전체) 수정,
  crontab 변경, repo 커밋, `sync`/`enrich` 임의 실행 (API 쿼터를 태움 —
  cron이 알아서 한다).
- 모든 명령은 `cd ~/mixmaster` 후 실행.

## 어휘 (조건 번역용)

CLI 옵션: `--minutes N | --tracks N`, `--bucket X`(반복 = OR,
`k+rnb`처럼 `+`는 교집합 — "한국 R&B" = `--bucket k+rnb`),
`--country CC`(아티스트 국가 기준, 예: `--country KR` — MusicBrainz
수집값, 미수집 아티스트는 ISRC 폴백; 국가 요청엔 버킷보다 이쪽이 정확),
`--slot X`(반복 가능), `--curve X`, `--seed-track <spotify_id>`,
`--seed N`, `--json`, `--candidates N`, `--create "이름"`,
`--description "문구"`.

- **버킷** (Beatport 체계, 복수 매치): house, deep_house, tech_house,
  funky_house, jackin_house, bass_house, progressive_house, afro_house,
  amapiano, organic_house_downtempo, melodic_house_techno,
  minimal_deep_tech, techno_peak, techno_deep, hard_techno, trance,
  psy_trance, mainstage, uk_garage_bassline, dnb, dubstep,
  deep_dubstep_grime, breaks_uk_bass, bass_club, electro, hard_dance,
  indie_dance, electronica, nu_disco_disco, k, hiphop, rnb, latin,
  caribbean, african, trap_wave, jazz, band, dance_electro_pop, pop
- **곡선**: `classic`(워밍업→2/3 지점 피크→하강, 기본),
  `linear`(계속 상승 — 워밍업/빌드업), `wave`(두 봉우리 — 긴 셋),
  `flat`(고에너지 유지 — 피크타임/운동)
- **슬롯**: opener / warmup / peak / afterhours / closer
- **BPM 프로파일**: 버킷 지정 시 자동 적용 (dnb 160~184, house 115~132
  등 — `config/sequence.yaml`의 `genre_profiles`가 최신값)

## 레시피 A — 자유 텍스트 → 조건

사용자 문구에서 무드·장르·상황을 읽어 옵션으로 번역한다. 예:

| 요청 | 번역 |
|---|---|
| "새벽 드라이브용 한 시간" | `--minutes 60 --bucket nu_disco_disco --bucket rnb --bucket deep_house --curve flat` (낮은 흥분, 그루브 유지) |
| "운동할 때 들을 빡센 거" | `--minutes 50 --bucket dnb --curve flat` 또는 `--bucket techno_peak --bucket hard_techno` |
| "여름 루프탑 파티" | `--minutes 90 --bucket nu_disco_disco --bucket funky_house --bucket afro_house --curve classic` |
| "클럽 피크타임" | `--slot peak --minutes 60 --curve flat` |

번역이 애매하면 실행 전에 사용자에게 해석을 되물어라
("하우스 위주로 90분, 피크는 후반 — 맞아?").

## 레시피 B — 후보 생성 → 크리틱 → 발행

1. `uv run mixmaster sequence <조건> --candidates 3 --json`
2. JSON의 후보별로 평가: `complete`(미완성 여부), `transitions[].warn`
   개수, 트랙명·아티스트·연도·장르 흐름의 서사 (시작-절정-마무리가
   자연스러운가, 아티스트가 다양한가, 촌스러운 병치가 없는가).
3. 최고 후보의 `seed`로 재실행:
   `uv run mixmaster sequence <같은 조건> --seed <seed> --create "이름"
   --description "한 줄 소개"`
   - 이름은 짧고 구체적으로 (프리픽스 "MM · "는 자동으로 붙음).
   - description은 사용자 요청 무드를 한 문장으로.

## 보고 규칙

- 생성 후 텔레그램에 **플레이리스트 링크 + 몇 곡/몇 분 + 한 줄 요약**.
- `complete: false`면 반드시 **"미완성 X/Y곡"**이라고 밝혀라 — 품질
  기준을 지키느라 조기 종료한 것이므로 억지로 채우지 않는다 (사용자
  방침). 필터를 넓힌 재시도를 제안할 수 있다.
- 실패(오류 출력)하면 오류 메시지를 그대로 전달하고 임의로 재시도하지
  않는다.

## 참고

- 같은 조건 + 같은 `--seed` = 같은 셋 (재현). seed를 빼면 실행마다 다름.
- `resequence <플레이리스트 URL> [--apply|--create "이름"]`으로 기존
  플레이리스트 재배열도 가능 (dry-run이 기본).
- 이 문서의 표가 낡았으면 `config/sequence.yaml`·`config/classify.yaml`이
  우선이다.
