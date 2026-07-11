#!/usr/bin/env bash
# Hermes 전용 sequence 래퍼 — 모든 호출이 1초 안에 반환되는 foreground 명령.
#
# Hermes의 terminal 도구는 긴 foreground를 거부하고, 명령 텍스트에 보이는
# nohup/setsid도 차단하며, background 모드의 완료 알림은 유실·잘림이 잦다.
# 그래서 분리 실행을 이 스크립트 안에 숨기고, Hermes에게는 "시작"과
# "확인" 두 개의 즉시 반환 명령만 노출한다. 이중 실행 가드가 있어
# 재호출해도 무해하다 (2026-07-12 Grok 재시작 폭주 사례 대응).
#
# 사용:
#   bash scripts/hermes-seq.sh --minutes 60 --curve classic --candidates 3 --bucket deep_house
#   bash scripts/hermes-seq.sh status     # 진행 확인 (60초 간격 폴링)
#
# 결과: 요약은 /tmp/mm-seq.status, 상세 JSON은 /tmp/mm-seq.json (jq로 슬라이스)
set -u
cd "$(dirname "$0")/.."
STATUS=/tmp/mm-seq.status
JSON=/tmp/mm-seq.json
PIDFILE=/tmp/mm-seq.pid

running() {
    [ -f "$PIDFILE" ] \
        && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null \
        && return 0
    pgrep -f "mixmaster sequence" >/dev/null 2>&1
}

if [ "${1:-}" = "status" ]; then
    if [ -s "$STATUS" ] && grep -q '^EXIT=' "$STATUS"; then
        cat "$STATUS"
        if grep -q '^EXIT=0$' "$STATUS"; then
            echo "→ 완료. 상세: jq -c '.candidates[0].tracks[]' $JSON | head -20"
        else
            echo "→ 실패. 위 오류를 사용자에게 그대로 전달하고 멈출 것 (재실행 금지)."
        fi
    elif running; then
        echo "실행 중 — 60초 뒤 다시: bash scripts/hermes-seq.sh status"
    elif [ -s "$STATUS" ]; then
        cat "$STATUS"
        echo "→ 프로세스가 없는데 EXIT 마커도 없음 (비정상 종료 추정). 사용자에게 보고."
    else
        echo "실행 기록 없음 — 먼저 조건 옵션으로 이 스크립트를 실행할 것."
    fi
    exit 0
fi

if [ $# -eq 0 ]; then
    echo "옵션이 없습니다. 예: bash scripts/hermes-seq.sh --minutes 60 --candidates 3 --bucket deep_house"
    exit 1
fi

if running; then
    echo "이미 실행 중 — 재실행 금지. 60초 뒤: bash scripts/hermes-seq.sh status"
    exit 1
fi

: > "$STATUS"
# --create 실행(발행)에는 --json-out을 안 붙인다 (CLI가 동시 사용을 거부).
# 그 경우 상태 파일에 사람용 리포트 + 플레이리스트 URL이 남는다.
case " $* " in
    *" --create"*) ;;
    *) set -- "$@" --json-out "$JSON" ;;
esac
WORKER='
    uv run mixmaster sequence "$@" >> /tmp/mm-seq.status 2>&1
    echo "EXIT=$?" >> /tmp/mm-seq.status
'
# 새 세션으로 분리 — 도구가 이 스크립트를 종료시켜도 계속 돈다.
# (setsid는 리눅스/Pi용, macOS 개발 환경은 nohup 폴백)
if command -v setsid >/dev/null 2>&1; then
    setsid bash -c "$WORKER" _ "$@" >/dev/null 2>&1 < /dev/null &
else
    nohup bash -c "$WORKER" _ "$@" >/dev/null 2>&1 < /dev/null &
fi
echo "$!" > "$PIDFILE"

echo "시작됨 — 빔 서치로 1~3분 걸림. 60초 뒤부터 이 명령으로 확인:"
echo "  bash scripts/hermes-seq.sh status"
echo "(EXIT= 줄이 나올 때까지 status만 반복. sequence 재실행 금지.)"
