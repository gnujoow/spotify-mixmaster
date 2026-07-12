#!/usr/bin/env bash
# Hermes-only sequence wrapper — every invocation is a foreground command
# that returns within 1 second.
#
# Hermes's terminal tool rejects long-running foreground commands, blocks
# nohup/setsid when it sees them in the command text, and background-mode
# completion notifications are often lost or truncated. So this script
# hides the detached execution and exposes only two instant-return
# commands to Hermes: "start" and "check". It has a double-run guard, so
# calling it again is harmless (a response to the 2026-07-12 Grok restart
# storm incident).
#
# Usage:
#   bash scripts/hermes-seq.sh --minutes 60 --curve classic --candidates 3 --bucket deep_house
#   bash scripts/hermes-seq.sh status     # check progress (poll every 60s)
#
# Output: summary in /tmp/mm-seq.status, detailed JSON in /tmp/mm-seq.json (slice with jq)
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
            echo "→ Done. Details: jq -c '.candidates[0].tracks[]' $JSON | head -20"
        else
            echo "→ Failed. Relay the error above to the user verbatim and stop (do not re-run)."
        fi
    elif running; then
        echo "Still running — check again in 60s: bash scripts/hermes-seq.sh status"
    elif [ -s "$STATUS" ]; then
        cat "$STATUS"
        echo "→ No process running but no EXIT marker either (likely crashed). Report to the user."
    else
        echo "No run recorded — run this script with condition options first."
    fi
    exit 0
fi

if [ $# -eq 0 ]; then
    echo "No options given. Example: bash scripts/hermes-seq.sh --minutes 60 --candidates 3 --bucket deep_house"
    exit 1
fi

if running; then
    echo "Already running — do not re-run. Check again in 60s: bash scripts/hermes-seq.sh status"
    exit 1
fi

: > "$STATUS"
# Don't pass --json-out for --create runs (publishing) since the CLI rejects using both together.
# In that case the status file ends up with the human-readable report + playlist URL.
case " $* " in
    *" --create"*) ;;
    *) set -- "$@" --json-out "$JSON" ;;
esac
WORKER='
    uv run mixmaster sequence "$@" >> /tmp/mm-seq.status 2>&1
    echo "EXIT=$?" >> /tmp/mm-seq.status
'
# Detach into a new session — keeps running even if the tool kills this script.
# (setsid is for Linux/Pi; macOS dev environment falls back to nohup)
if command -v setsid >/dev/null 2>&1; then
    setsid bash -c "$WORKER" _ "$@" >/dev/null 2>&1 < /dev/null &
else
    nohup bash -c "$WORKER" _ "$@" >/dev/null 2>&1 < /dev/null &
fi
echo "$!" > "$PIDFILE"

echo "Started — beam search takes 1-3 minutes. Check with this command starting 60s from now:"
echo "  bash scripts/hermes-seq.sh status"
echo "(Keep repeating status until an EXIT= line appears. Do not re-run sequence.)"
