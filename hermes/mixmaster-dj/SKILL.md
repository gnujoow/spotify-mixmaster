---
name: mixmaster-dj
description: "텔레그램 요청으로 DJ 플레이리스트 생성. Spotify 셋/믹스/플레이리스트 요청, 무드 요청('새벽 드라이브용 음악'), mixmaster 진행 상황 질문에 사용."
version: 0.4.0
author: mixmaster (gnujoow)
platforms: [linux]
metadata:
  hermes:
    tags: [Music, DJ, Spotify, Telegram, mixmaster]
---

# mixmaster DJ 셋 생성

**소스오브트루스: `~/mixmaster/docs/hermes-skill.md`를 먼저 읽고 따를 것.**
(버킷/곡선/슬롯 어휘 표, 자유 텍스트 번역 레시피, 후보 크리틱 루프,
운영 알림 지침의 전체 버전이 거기에 있다. 이 파일은 요약본.)

## 핵심 워크플로우

1. 무드/장르 요청을 CLI 옵션으로 번역 (애매하면 해석을 되물을 것):
   `cd ~/mixmaster && uv run mixmaster sequence <옵션>`
   - 주요 옵션: `--minutes N`, `--bucket X`(반복=OR, `k+rnb`는 교집합),
     `--country KR`(아티스트 국가), `--curve classic|linear|wave|flat`,
     `--slot peak` 등
2. 후보 비교: `--candidates 3 --json-out /tmp/mm-seq.json` →
   stdout 요약 줄(seed/완성/부스트/경고)로 수치 비교, 트랙 흐름은
   `jq -c '.candidates[0].tracks[]' /tmp/mm-seq.json | head -20` 슬라이스로.
   **`--json`을 stdout으로 직접 받지 말 것** — 수십 KB라 터미널 도구
   출력 한도에 잘린다(truncated). 빔 서치라 1~3분+ 걸리므로
   **`terminal(background=true, notify_on_complete=true)`로 시작하되
   (foreground와 nohup은 도구가 거부함), 완료 알림에 의존하지 말고
   상태 파일 폴링으로 결과를 받을 것** — 정확한 명령 템플릿과
   `cat /tmp/mm-seq.status` 폴링 절차는 소스오브트루스 문서 레시피 B를
   그대로 따를 것. 이중 실행 금지.
3. 발행: 최고 후보의 seed로 (`--json-out` 없이)
   `uv run mixmaster sequence <같은 옵션> --seed <n> --create "이름" --description "한 줄"`
4. 텔레그램 보고: 플레이리스트 링크 + 곡수/분 + 한 줄 요약.
   **complete=false면 반드시 "미완성 X/Y곡"이라고 밝힐 것** —
   품질 기준을 지키느라 조기 종료된 것이므로 억지로 채우지 않는다.

## 금지사항

~/mixmaster 코드·데이터 수정, crontab 변경, repo 커밋,
`sync`/`enrich` 임의 실행 (API 쿼터·토큰 회전 위험 — cron이 알아서 한다).

## 운영 감시 (매일)

cron(09:00~09:40 KST) 후 `~/mixmaster/logs/cron.log`에서 Traceback /
`오류:` / 쿼터 소진 신호만 텔레그램 보고 — 정상이면 침묵.
주 1회(일요일) `uv run mixmaster stats`로 진행 리포트.
문제는 보고만 하고 직접 수리하지 않는다.
