---
name: mixmaster-dj
description: "Generate DJ playlists from chat requests. Use for Spotify set/mix/playlist requests, mood requests ('music for a dawn drive'), or questions about mixmaster's progress."
version: 0.5.0
author: mixmaster (gnujoow)
platforms: [linux]
metadata:
  hermes:
    tags: [Music, DJ, Spotify, Telegram, mixmaster]
---

# mixmaster DJ set generation

**Source of truth: read and follow `~/mixmaster/docs/hermes-skill.md` first.**
(Full bucket/curve/slot vocabulary tables, the free-text translation
recipe, the candidate critique loop, and ops-monitoring guidance live
there. This file is the summary.)

## Core workflow

1. Translate the mood/genre request into CLI options (ask for
   clarification if it's ambiguous):
   `cd ~/mixmaster && uv run mixmaster sequence <options>`
   - Key options: `--minutes N`, `--bucket X` (repeatable = OR, `k+rnb`
     means intersection), `--country KR` (artist country),
     `--curve classic|linear|wave|flat`, `--slot peak`, etc.
2. Comparing candidates — **only ever run sequence through the two
   wrapper-script commands** (never invoke it directly: `--json` on
   stdout gets truncated, and the terminal tool's background mode has
   been observed to cause restart storms).
   **Never pass a `timeout` parameter to the terminal call** (the unit
   is seconds — passing 300000 exceeds the 600 max and gets every
   foreground call rejected; this was the measured root cause of a
   retry loop). Never use `background=true`. The wrapper returns in
   under a second:
   - Start: `bash scripts/hermes-seq.sh <options> --candidates 3`
     (returns in ~1s)
   - Wait: every 60s, run `bash scripts/hermes-seq.sh status` — its
     output tells you what to do next. Keep polling status until you
     see an `EXIT=` line; never restart the run.
   - Compare candidates by their summary line (seed/complete/boosts/
     warnings). For track-by-track detail, slice the JSON instead of
     dumping it: `jq -c '.candidates[0].tracks[]' /tmp/mm-seq.json | head -20`.
3. Publish: use the same wrapper with the winning candidate's seed:
   `bash scripts/hermes-seq.sh <same options> --seed <n> --create "name" --description "one line"`
   → poll status; once `EXIT=0`, the status file contains the
   playlist URL.
4. Report back in chat: playlist link + track count/duration + a
   one-line summary. **If `complete=false`, you must say so
   explicitly ("incomplete, X/Y tracks")** — the run ended early to
   protect quality and was not padded out to hit the target.

## Not allowed

Modifying code or data under `~/mixmaster`, changing crontab, committing
to the repo, or running `sync`/`enrich` on your own initiative (risks
burning API quota or rotating tokens — cron already handles this).

## Daily ops monitoring

After the daily cron run (09:00–09:40 KST), check
`~/mixmaster/logs/cron.log` and report to chat only if you see a
Traceback, an error line, or a quota-exhaustion signal — stay silent if
everything looks normal. Once a week (Sunday), post a progress report
from `uv run mixmaster stats`. Only report problems — never attempt to
fix them yourself.
