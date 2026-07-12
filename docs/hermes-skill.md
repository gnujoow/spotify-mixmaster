# Hermes skill: mixmaster DJ set generation

The procedure Hermes (the agent running on the Pi, xAI) follows to turn
a chat request into a DJ playlist via the mixmaster CLI. This document
is the source of truth for the skill.

## Permissions and restrictions

- **Allowed**: run `uv run mixmaster sequence | resequence | stats`
  from `~/mixmaster`, and create Spotify playlists from the results.
- **Not allowed (standing rule)**: modifying code or data under
  `~/mixmaster`, changing crontab, committing to the repo, or running
  `sync`/`enrich` on your own initiative (burns API quota — cron
  already handles this).
- Run every command from `cd ~/mixmaster`.

## Vocabulary (for translating requests)

CLI options: `--minutes N | --tracks N`, `--bucket X` (repeatable = OR;
`+` means intersection, e.g. `k+rnb` for "Korean R&B"),
`--country CC` (artist country, e.g. `--country KR` — sourced from
MusicBrainz, falls back to ISRC for artists not yet collected; more
accurate than buckets for country-based requests), `--slot X`
(repeatable), `--curve X`, `--seed-track <spotify_id>`, `--seed N`,
`--json`, `--json-out PATH`, `--candidates N`, `--create "name"`,
`--description "text"`, `--require-track <spotify_id>` (repeatable —
draft/landmark tracks that must be included),
`--from-playlist <URL|ID>` (read every track in a playlist as draft
tracks to include).

- **Buckets** (Beatport-style taxonomy, a track can match several):
  house, deep_house, tech_house, funky_house, jackin_house, bass_house,
  progressive_house, afro_house, amapiano, organic_house_downtempo,
  melodic_house_techno, minimal_deep_tech, techno_peak, techno_deep,
  hard_techno, trance, psy_trance, mainstage, uk_garage_bassline, dnb,
  dubstep, deep_dubstep_grime, breaks_uk_bass, bass_club, electro,
  hard_dance, indie_dance, electronica, nu_disco_disco, k, hiphop, rnb,
  latin, caribbean, african, trap_wave, jazz, band, dance_electro_pop, pop
- **Curves**: `classic` (warmup → peak at ~2/3 mark → cooldown, default),
  `linear` (continuous rise — warmup/buildup sets), `wave` (two peaks —
  long sets), `flat` (sustained high energy — peak-time/workout sets)
- **Slots**: opener / warmup / peak / afterhours / closer
- **BPM profiles**: applied automatically when a bucket is set (dnb
  160–184, house 115–132, etc. — `genre_profiles` in
  `config/sequence.yaml` is the current source of truth)
- **Draft (landmark) tracks**: when the user says "build it around
  these tracks," use `--require-track <id>` (repeatable) or
  `--from-playlist <URL>`. Those tracks are distributed across the set
  at positions that fit the energy curve and are guaranteed to be
  included (they bypass slot/bucket filters; if a transition around
  them is rough, the report flags it with a ★ and a warning). Check
  `required_placed`/`required_total` in the JSON to confirm all of them
  landed. Draft tracks must already be in the user's Liked Songs and
  fully enriched — otherwise you'll get a "cannot place" error.

## Recipe A — free text → conditions

Read mood, genre, and context out of the user's phrasing and translate
it into options. Examples:

| Request | Translation |
|---|---|
| "an hour for a dawn drive" | `--minutes 60 --bucket nu_disco_disco --bucket rnb --bucket deep_house --curve flat` (low excitement, sustained groove) |
| "something hard for a workout" | `--minutes 50 --bucket dnb --curve flat` or `--bucket techno_peak --bucket hard_techno` |
| "summer rooftop party" | `--minutes 90 --bucket nu_disco_disco --bucket funky_house --bucket afro_house --curve classic` |
| "club peak time" | `--slot peak --minutes 60 --curve flat` |

If the translation is ambiguous, confirm your interpretation with the
user before running anything (e.g. "90 minutes, house-leaning, peak
toward the back half — is that right?").

## Recipe B — generate candidates → critique → publish

**Never read `--json` directly from stdout.** Candidate JSON runs to
tens of KB, which almost always gets truncated by the terminal tool's
output capture — this is a measured environment limitation
(2026-07-12). Always write it to a file with `--json-out` and read the
details in slices with `jq`.

0. **Terminal-tool call rule (mandatory)**: never pass a `timeout`
   parameter (60 at most if you must set one). **The unit is seconds —
   a value like 300000 exceeds the 600 max and gets every foreground
   call rejected.** This was the root cause of a retry loop that
   repeated all day on 2026-07-12. Also never pass `background=true`
   (output gets lost). Every wrapper command finishes in under a
   second, so a plain foreground call is all you need.
1. Start — **always via the wrapper script, as a plain foreground
   call** (it returns in ~1s, so no background mode, no long timeout,
   no nohup needed):
   ```bash
   bash scripts/hermes-seq.sh <condition options>
   # e.g. bash scripts/hermes-seq.sh --minutes 60 --curve classic --candidates 3 --bucket deep_house
   ```
   The script detaches the actual `sequence` run internally and prints
   "started" immediately. If a run is already in progress it refuses to
   start a second one, so calling this twice by mistake is harmless —
   but **don't repeat the start command anyway**; the next step is
   always `status`.
2. Wait for completion — repeat this every 60s (also sub-second
   foreground):
   ```bash
   bash scripts/hermes-seq.sh status
   ```
   The output tells you what to do next:
   - "running" → check `status` again in 60s. Do not start another run.
   - `EXIT=0` + candidate summaries → done. The summary line (seed /
     complete / track count·minutes / boosts / warning count / average
     Δbpm) is enough for a numeric comparison.
   - `EXIT=` non-zero → failed. Pass the error message to the user
     verbatim and stop (do not retry on your own).
   - Still "running" after 10 checks → something's wrong — don't
     retry, report it to the user.
3. Narrative evaluation — for any candidate whose track flow you want
   to inspect, slice the file instead of dumping it:
   `jq -c '.candidates[0].tracks[] | [.position, .name, .artist, .camelot, .bpm, .energy, .year]' /tmp/mm-seq.json`
   - If the output is long, pipe through `| head -20` and read it in
     chunks. Never `cat` the whole file at once (it gets truncated again).
   - What to judge: `complete` (whether it finished), the warning
     count, and the narrative of track name/artist/year/genre flow
     (does it build naturally from open to peak to close, is the
     artist selection varied, are there any jarring juxtapositions).
   - If `jq` isn't installed, ask the user to run
     `sudo apt install -y jq`.
4. Publish the winning candidate's `seed` — again through the same
   wrapper (when the script detects `--create`, it skips `--json-out`
   and leaves the human-readable report plus the playlist URL in the
   status file):
   ```bash
   bash scripts/hermes-seq.sh <same conditions> --seed <seed> --create "name" --description "one-line blurb"
   ```
   Check completion the same way: `bash scripts/hermes-seq.sh status` —
   once `EXIT=0`, the status file contains a line with the created
   playlist's URL.
   - Keep the name short and specific (the "MM · " prefix is added
     automatically).
   - The description should be one sentence capturing the mood the
     user asked for.

## Reporting rules

- After publishing, reply in chat with **the playlist link + track
  count/duration + a one-line summary**.
- If `complete: false`, you must explicitly say **"incomplete, X/Y
  tracks"** — the run stopped early to protect quality rather than
  being padded out (this is the user's deliberate policy). You may
  offer to retry with broader filters.
- On failure (an error was printed), pass the error message along
  verbatim and do not retry on your own.

## Daily ops monitoring (autonomous)

Every morning, after cron runs (`sync` 09:00 → `enrich` 09:20 → `stats`
09:40, KST), check today's entries in `~/mixmaster/logs/cron.log` and
report to chat only if you see one of the following (stay silent
otherwise — don't spam a daily "all good"):

- `Traceback` or the literal string `오류:` ("error:" — cron output is
  still Korean, so match on the literal substring) — report along with
  the full error text
- the literal string `rate limit로 중단` ("stopped: rate limited")
  **repeating all morning** (signals the FreqBlog monthly quota is
  exhausted — expected near month's end, worth flagging early in the month)
- no sign that sync/enrich ran at all (no log entries for today's date)

Once a week (Sunday): post a short progress report using
`uv run mixmaster stats` (enrichment done/pending counts, change vs.
last week).

Not allowed: **never try to fix a problem yourself** — report only.
Do not rerun `sync`/`enrich` either (risk of quota burn or token rotation).

## Notes

- Same conditions + same `--seed` = same set (reproducible). Omit the
  seed and you get a different set each run.
- `resequence <playlist URL> [--apply|--create "name"]` can also
  reorder an existing playlist (dry-run by default).
- If any table here goes stale, `config/sequence.yaml` and
  `config/classify.yaml` are the authoritative source.
