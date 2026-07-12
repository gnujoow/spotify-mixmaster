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
`--seed N`, `--json`, `--json-out PATH`, `--candidates N`,
`--create "이름"`, `--description "문구"`,
`--require-track <spotify_id>`(반복 = 초안/랜드마크 곡, 반드시 포함),
`--from-playlist <URL|ID>`(플레이리스트 곡 전부를 초안으로 읽어 포함).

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
- **초안(랜드마크)**: 사용자가 "이 곡들 넣어서 만들어줘" 하면
  `--require-track <id>`(여러 개) 또는 `--from-playlist <URL>`. 그 곡들은
  에너지 곡선에 맞는 위치로 분산 배치되고 반드시 포함된다(슬롯/버킷
  필터 면제, 거친 전이는 리포트에 ★로 표시·경고). JSON의 `required_placed
  /required_total`로 전부 들어갔는지 확인 가능. 초안 곡은 좋아요 목록에
  있고 보강 완료된 것이어야 함(아니면 배치 불가 오류).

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

**절대 `--json`을 stdout으로 직접 받지 말 것.** 후보 JSON은 수십 KB라
터미널 도구의 출력 캡처 한도에 걸려 거의 항상 잘린다(truncated) —
실측으로 확인된 환경 한계다 (2026-07-12). 반드시 `--json-out`으로 파일에
저장하고, 상세는 jq로 조금씩 읽는다.

0. **terminal 도구 호출 규칙 (필수)**: `timeout` 파라미터를 절대 넣지
   말 것 (넣어야 하면 60). **단위가 초라서 300000 같은 값은 최대치
   600을 넘어 모든 foreground 호출이 거부된다** — 이것이 2026-07-12
   하루 종일 반복된 루프의 근본 원인이었다. background=true도 쓰지 말
   것 (출력이 유실됨). 래퍼의 모든 명령은 1초 안에 끝나므로 기본
   foreground면 충분하다.
1. 시작 — **반드시 래퍼 스크립트로, 평범한 foreground 실행** (1초 안에
   반환되므로 background 모드·긴 타임아웃·nohup 전부 불필요):
   ```bash
   bash scripts/hermes-seq.sh <조건 옵션들>
   # 예: bash scripts/hermes-seq.sh --minutes 60 --curve classic --candidates 3 --bucket deep_house
   ```
   스크립트가 sequence를 내부에서 분리 실행하고 즉시 "시작됨"을 출력한다.
   이미 실행 중이면 시작을 거부하니 재호출해도 사고는 안 나지만,
   **시작 명령을 반복하지 말 것** — 다음 단계는 항상 status다.
2. 완료 대기 — 60초마다 아래만 반복 (역시 1초 미만 foreground):
   ```bash
   bash scripts/hermes-seq.sh status
   ```
   출력이 스스로 다음 행동을 알려준다:
   - "실행 중" → 60초 뒤 다시 status. sequence를 다시 시작하지 말 것.
   - `EXIT=0` + 후보 요약 → 완료. 요약 줄(seed / 완성 여부 / 곡수·분 /
     부스트 / 경고 수 / Δbpm 평균)로 수치 비교는 충분.
   - `EXIT=` 0 아님 → 실패. 오류 메시지를 사용자에게 그대로 전달하고
     멈춘다 (재실행 금지).
   - status 10회가 지나도 "실행 중"이면 이상 상황 — 재실행하지 말고
     사용자에게 보고.
3. 서사 평가 — 트랙 흐름이 궁금한 후보만 파일에서 슬라이스로 읽기:
   `jq -c '.candidates[0].tracks[] | [.position, .name, .artist, .camelot, .bpm, .energy, .year]' /tmp/mm-seq.json`
   - 출력이 길면 `| head -20` 으로 나눠 읽는다. 한 번에 전체 파일을
     `cat` 하지 말 것 (다시 잘린다).
   - 평가 기준: `complete`(미완성 여부), warn 개수, 트랙명·아티스트·
     연도·장르 흐름의 서사 (시작-절정-마무리가 자연스러운가, 아티스트가
     다양한가, 촌스러운 병치가 없는가).
   - jq가 없으면 사용자에게 `sudo apt install -y jq` 설치를 요청.
4. 최고 후보의 `seed`로 발행 — 역시 같은 래퍼로 (스크립트가 `--create`를
   감지하면 `--json-out`을 붙이지 않고, 상태 파일에 사람용 리포트와
   플레이리스트 URL을 남긴다):
   ```bash
   bash scripts/hermes-seq.sh <같은 조건> --seed <seed> --create "이름" --description "한 줄 소개"
   ```
   완료 확인은 동일: `bash scripts/hermes-seq.sh status` — EXIT=0이면
   상태 파일에 "플레이리스트 생성됨: <URL>"이 있다.
   - 이름은 짧고 구체적으로 (프리픽스 "MM · "는 자동으로 붙음).
   - description은 사용자 요청 무드를 한 문장으로.

## 보고 규칙

- 생성 후 텔레그램에 **플레이리스트 링크 + 몇 곡/몇 분 + 한 줄 요약**.
- `complete: false`면 반드시 **"미완성 X/Y곡"**이라고 밝혀라 — 품질
  기준을 지키느라 조기 종료한 것이므로 억지로 채우지 않는다 (사용자
  방침). 필터를 넓힌 재시도를 제안할 수 있다.
- 실패(오류 출력)하면 오류 메시지를 그대로 전달하고 임의로 재시도하지
  않는다.

## 운영 알림 (매일 자율 점검)

매일 아침 cron(09:00 sync → 09:20 enrich → 09:40 stats, KST)이 돈 뒤
`~/mixmaster/logs/cron.log`의 오늘 분량을 확인하고, 다음이 보이면
텔레그램으로 알린다 (없으면 침묵 — 매일 "정상" 스팸 금지):

- `Traceback` / `오류:` — 오류 메시지 원문과 함께 보고
- `rate limit로 중단` 이 **오전 내내 반복** (FreqBlog 월 쿼터 소진 신호
  — 매월 말 정상, 월 초에 보이면 이상)
- sync/enrich가 아예 안 돈 흔적 (오늘 날짜 로그 없음)

주 1회 (일요일): `uv run mixmaster stats` 결과로 짧은 진행 리포트
(보강 완료/대기 수, 지난주 대비 증감).

금지: 문제를 발견해도 **직접 고치려 하지 말 것** — 보고만 한다.
sync/enrich 재실행도 하지 않는다 (쿼터·토큰 회전 위험).

## 참고

- 같은 조건 + 같은 `--seed` = 같은 셋 (재현). seed를 빼면 실행마다 다름.
- `resequence <플레이리스트 URL> [--apply|--create "이름"]`으로 기존
  플레이리스트 재배열도 가능 (dry-run이 기본).
- 이 문서의 표가 낡았으면 `config/sequence.yaml`·`config/classify.yaml`이
  우선이다.
