# Phase 4 — Sequencing Engine Design (draft v1)

Written: early morning of 2026-07-04 (automated design session). Status: **v1 implementation complete** —
the user answered the questions in §9 (confirmed the same day, answers recorded in §9), and per those
decisions `src/mixmaster/sequence.py` + `config/sequence.yaml` + the CLI `sequence` command were
implemented. All rule values are tunable via YAML.

---

## 1. Goals and non-goals

**Goal**: given the Liked Songs library, pick tracks matching a set of conditions (slot/bucket/length/energy
curve) and arrange them in an order a DJ would plausibly play. The core challenge is satisfying key
compatibility (Camelot), BPM transitions, energy curve, and artist/key diversity all at once.

**Non-goals**:
- Computing audio crossfade/transition points (the output is a track-pool playlist, not a rendered mix)
- Real-time interaction (a single run → a finished list)
- Free-text mood interpretation (to be added later via an LLM layer in Phase 6)

## 2. Input data snapshot (measured against the local DB, 2026-07-04)

| Item | Value | Notes |
|---|---|---|
| Liked tracks | 1,718 | |
| Have mixing axes (camelot+bpm+energy) | 687 (40%) | Musicae 687 + partial overlap with FreqBlog |
| Camelot distribution | all 24 keys present | max 3B(59) ~ min 5B(4) |
| BPM distribution | 60% concentrated in 110–135 | house-heavy library — favorable for building harmonic chains |
| Tracks with slot labels | peak 490 / warmup 96 / closer 55 / opener 44 / afterhours 13 | all have camelot |
| key/bpm confidence | preserved in FreqBlog `raw` | not a column — the sequencer parses it out of raw |
| Musicae DJ scores | includes blendability, vocal_risk | material for transition cost |
| duration_ms | present for every track, average 238 sec | enables set-length calculation in minutes |

**Implication**: sequencing already works with the current 687-track pool (prototype validation, §4.3).
The 60% lacking mixing axes will be filled in via the FreqBlog drip (resuming 8/1) and the August Apify
batch, so **excluding tracks without axes from the pool is the default** (see question Q9).

## 3. Problem definition

Mathematically this is "subset selection + ordering" — from a candidate pool P (tens to hundreds of
tracks), pick N tracks and order them. Cost operates at three layers:

1. **Transition cost** (adjacent track pairs): key compatibility, BPM gap, energy continuity,
   blendability, bucket transitions
2. **Positional cost** (track × position within the set): deviation from the target energy curve,
   slot fit per segment (opener tracks preferred in the opener segment)
3. **Global constraints**: minimum artist spacing, cap on consecutive same-key runs, cap on boost
   moves, set length

Viewed as a graph — tracks as nodes, transition cost as edge weights — this is a path search on a
directed graph with position-dependent cost attached. The optimal solution is NP-hard (a TSP variant),
but since the goal is "a good enough set," an approximation suffices.

## 4. Algorithm

### 4.1 Candidate comparison (informed by literature and product research)

| Approach | Pros | Cons | Verdict |
|---|---|---|---|
| Greedy (pick the next-best track) | Simple, fast | Dead ends and tail collapse are documented in the literature (Bittner HAM-1/2: "poor pairings at path ends"; Kell: greedy NN least resembles actual DJ ordering) | Baseline |
| **Beam search** (maintain width W) | Avoids dead ends, **naturally accommodates position-dependent cost (curve targets)**, subset selection is built in, pure Python runs in hundreds of ms, deterministic and explainable | No guarantee of global optimum (myopic) | **Adopted** |
| Simulated annealing | Pauws (ISMIR 2006) formalizes exactly this problem (subset + order + global constraints) — parameters are published (t₀=1, ×0.9 cooling, replace/insert/delete/swap) | Lower explainability, unclear whether it noticeably improves on beam-search results | Optional post-processing (v2) |
| TSP solver / Held-Karp+2-opt | Strong when only transition cost matters (HarmonySet uses Held-Karp for ≤20 tracks) | **Position-dependent cost breaks classic TSP** — curve targets don't fit into the cost model. OR-Tools is a heavy dependency for the Pi | Rejected |
| Rank matching (Cliff QTT, 2000) | Perfect curve-following, O(n log n) | Can't see key/BPM transitions — only useful for generating an initial solution | Rejected (idea borrowed only) |

Commercial products (DJ.Studio Harmonize, HarmonySet, mixgraph) converge on the same point:
"heuristic construction + local improvement within a time budget," with energy handled as a target
curve overlay and hard filters (±6%, etc.) applied before scoring. Published weight ratios are
harmonic 35–70% / BPM 25–30% / genre ~15% — consistent with the §6 defaults.

### 4.2 Adopted design: positional beam search

```
Pool filter (slot/bucket/axis presence) [+ optional: pre-allocate per-segment slot quotas]
→ W starting candidates (ranked by fit to the curve's starting point)
→ positions 1..N-1: from each beam expand the top K(≈8) tracks, sum transition + positional cost,
  prune violations of constraints (artist spacing, same-key runs) → keep the top W beams
→ return the lowest-cost beam [+ optional (v2): SA/2-opt post-processing] → transition report
```

- Complexity O(N × W × |P|), pure Python is sufficient (validated in §4.3).
- Deterministic (same input + settings → same set). Diversity option is Q12.
- Slot quota: instead of / alongside the curve, an option to pre-narrow per-segment candidates like
  "25 tracks = opener 2 + warmup 6 + peak 12 + closer 3 + ..." (Pauws' domain reduction) — decided
  together with the curve approach in Q2.
- Literature reference: Kell's empirical finding (median BPM change between consecutive tracks is
  0.12; transitions aren't "maximum similarity" but "a consistent, moderate step") suggests the goal
  isn't to drive transition cost to zero but to achieve **an even pace** — the transition-cost
  variance of beam-search sets is shown in the report as a tuning reference.

### 4.3 Prototype measurements (scripts/proto_sequence.py, local DB, 687 tracks)

- 20 peak tracks / `peak` curve: transitions all 0/±1/relative key (lowest score 0.85),
  BPM within ±2.5% max, energy 0.65→0.95(at the 2/3 point)→0.66. **Matches convention.**
- 15 warmup tracks / `linear`: 4A→3A→2A→1A→12A→11A counterclockwise walk, BPM 114→120.
- Pool of 490 tracks, 40-track set, beam 60: **1.9 seconds** (on the Mac; expected a few seconds on
  the Pi 5 too).
- Finding 1: without a cap on consecutive same-key runs, the engine parks on one key for 9 tracks
  straight → resolved by adding a penalty for runs over 3 (a 3–4 track plateau also matches
  convention).
- Finding 2: heterogeneous genres pulled in via the numeric-axis fallback (e.g. Nirvana in a peak
  set) get picked if they mix harmonically → **a bucket-transition penalty** is needed (Q8).

## 5. Cost function details

### 5.1 Camelot move score (0–1, higher is better)

Research basis: the Mixed In Key harmonic mixing guide/book, DJ TechTools. The ranking reflects
industry consensus; the numeric values are a tuning starting point (Q3).

| Move | Name | Score | Use |
|---|---|---|---|
| +0 | Same key | 1.00 | Anywhere (subject to the consecutive-run cap) |
| +1 | Dominant | 0.90 | Default move for raising energy |
| −1 | Subdominant | 0.90 | Lowering energy |
| A↔B same number | Relative major/minor | 0.85 | Mood shift |
| B→A +1, A→B −1 | Diagonal (directional!) | 0.70 | Simultaneous mood + pitch shift |
| +2 | Energy boost (2 semitones) | 0.55 | Restrained dramatic lift (limited uses) |
| −2 | Energy drop | 0.45 | Wind-down segments |
| +7 | Boost (1 semitone) | 0.40 | Short transitions only |
| ±3 + letter change | Parallel major/minor | 0.30 | Rare, declarative move |
| +4 | Mediant | 0.15 | Experimental |
| Others (e.g. +6) | Clash | 0.00 | Forbidden |

Combined with the energy curve: rising segments favor clockwise (+) moves, falling segments favor
counterclockwise (−) — configurable via the `direction_bias` weight.

**Rationale for not treating key as a hard constraint**: in Kell & Tzanetakis's (ISMIR 2013) analysis
of 114 BBC Essential Mix sets, key was not statistically significant in real DJs' track selection or
ordering (timbre, tempo, and loudness dominated). In Bittner's (Spotify 2017) curator evaluation, key
clashes drew 0% complaints. Harmonic mixing works best in practice as a "soft preference, good to
follow" — hence the default is a dual structure of a min_score hard cutoff plus soft scoring (Q3).

### 5.2 BPM transitions

- ±2% lossless (cost 0) / linear increase up to ±4% / **±6% hard boundary**
  (matches the CDJ ±6 convention = the 1-semitone boundary, consistent with the earlier decision)
- Half/double allowed via **octave folding in log2-tempo space** (Bittner's approach — 87↔174 map to
  the same point) or simply `min(|Δ%|, |Δ%| after half/double)`. The latter is sufficient for the
  implementation.
- Set-level arc: the BPM target in positional cost (optional axis, Q5) can induce patterns like
  "+1 BPM gradual rise per track" or "3–4 track plateau then step"

### 5.3 Key-confidence gate (a strength unique to our data)

Commercial DJ software takes detected key at face value (measured accuracy 69–77%). Since we have
FreqBlog's `key_confidence`: **when confidence is low (< 0.5), shrink the key penalty toward
neutral** — rather than forbidding the move, fall back to a BPM/energy-driven judgment. Musicae
tracks (no confidence value) are treated as 1.0.

### 5.4 Positional cost — energy curve presets

- `classic`: warm-up → peak (at the 2/3 point) → wind-down close (default candidate)
- `linear`: monotonic rise (warm-up sets)
- `wave`: two peaks with a breather in the valley
- `flat`: sustained peak time (energy held at 7–8, short dips)
- Custom: a list of `[position ratio, target energy]` coordinates in YAML → linear interpolation

Slot arc (optional): divide the set into segments and give each segment a bonus for slot-label fit
(favor opener tracks in the opener segment). Overlaps conceptually with the curve, so decided in Q2.

### 5.5 Global constraints

| Constraint | Default candidate | Rationale |
|---|---|---|
| Minimum artist spacing | 5 tracks | Convention (avoid back-to-back plays), no codified standard |
| Cap on consecutive same-key runs | 3 tracks (penalty 0.5 beyond that) | MIK's "same key gets boring" + plateau convention |
| +2/+7 boost count | Max 2 per set | MIK's "use sparingly" |
| Bucket-transition penalty | 0.3/occurrence (0 within a compatible group) | Prototype finding 2 |
| vocal_risk penalty | +0.2 if both adjacent tracks > 0.6 | Vocal-overlap risk (Musicae tracks only) |

### 5.6 Release-year (era) proximity — added 2026-07-04 (user request + research)

Distance between adjacent tracks' release years as a soft cost: no cost within ±3 years (MIR
convention) → maxes out at 15 years, turned off via `weights.era: 0`. The year is the earlier of
FreqBlog's `release_date` and Musicae's `album_release_date`; **compilation-album years are
distrusted as reissues (treated as neutral)**. Rationale for not using a hard cutoff: disco edits can
have an old original release year while the actual production sound is modern — metadata pollution
exists. The physical basis for era gaps is the loudness war (modern masters run ~5dB hotter, with the
1990–2005 range showing the most drift) — the same logic as rekordbox's Related Tracks Era criterion.

## 6. YAML schema draft — `config/sequence.yaml`

```yaml
# Sequencing rules — edit, then re-run `mixmaster sequence`. Every value is tunable.

set:
  tracks: 25            # or minutes: 90 (sums duration_ms) — pick one
  curve: classic         # classic | linear | wave | flat | custom control points
  # curve_points: [[0.0, 0.4], [0.66, 0.95], [1.0, 0.55]]  # for a custom curve

pool:
  slots: [peak]         # filter on track_class.dj_slots (any = all)
  buckets: [house, garage, disco_funk]   # allowed buckets (empty = all)
  require_mixing_axes: true              # exclude tracks missing camelot+bpm+energy

transitions:
  camelot:              # move -> score (0 = forbidden)
    same: 1.0
    up1: 0.9
    down1: 0.9
    relative: 0.85
    diagonal: 0.7       # only B→A at +1, A→B at -1
    boost2: 0.55
    drop2: 0.45
    boost7: 0.4
    parallel: 0.3
    mediant: 0.15
    min_score: 0.4      # below this is a hard cut (0 = soft-only)
    confidence_floor: 0.5   # halve the key penalty if key_confidence is below this
  bpm:
    seamless_pct: 2
    max_pct: 6          # hard boundary
    allow_half_double: true
  energy_step_max: 0.25 # soft cap on an energy jump/drop between adjacent tracks

constraints:
  artist_min_gap: 5
  max_same_key_run: 3
  max_boost_moves: 2    # combined +2/+7 total
  bucket_change_penalty: 0.3

weights:                # how the cost components blend (doesn't need to sum to 1)
  key: 0.40
  bpm: 0.25
  energy_continuity: 0.10
  blendability: 0.10
  curve: 0.60
  slot_fit: 0.20
  vocal_overlap: 0.10

search:
  beam_width: 40
  expand_per_beam: 8
  # seed: 42            # pin this to reproduce the diversity shuffle (Q12)
```

## 7. CLI draft

```bash
mixmaster sequence                         # uses sequence.yaml's defaults
mixmaster sequence --slot peak --bucket house --tracks 25
mixmaster sequence --minutes 90 --curve wave
mixmaster sequence --seed-track <spotify_id>   # start from this track (Q11)
mixmaster sequence --dry-run               # tracklist + transition report only (default)
mixmaster sequence --create "Friday Peak"  # Phase 5: publish as a playlist

# reorder an existing playlist (added 2026-07-04) — order only, no subset selection
mixmaster resequence <ID|URL>              # dry-run
mixmaster resequence <ID|URL> --apply      # overwrite the original order
mixmaster resequence <ID|URL> --create "name"   # keep the original, publish a new one
# track-preservation invariant: sequenced tracks + constraint-failed tracks + tracks with no data (original order)
# note: needs the playlist-read-private scope — a one-time re-auth is required
```

The output is the same **transition report** as the prototype (key move, score, BPM Δ, energy) —
this is the core UI the user relies on when tuning the rules. Transitions below min_score, and
positions where a boost was used, are flagged with a ⚠.

## 8. Module structure / implementation status

Following the codebase's convention (flat modules), this is implemented as a single module rather
than a package:

```
src/mixmaster/sequence.py   # pool construction / cost functions / beam search / report / entry point
config/sequence.yaml        # rules (meant to be edited by the user; §9's decisions are the defaults)
tests/test_sequence.py      # 35 tests — Camelot directionality, half/double, constraints, reproducibility
```

v1 complete (2026-07-04): the CLI `mixmaster sequence` dry-run + transition report. Set length in
minutes uses a two-pass correction (the engine's bias toward preferring longer extended mixes made
the naive estimate drift off). The prototype used for validation has been superseded by the real
engine and deleted.

v2 candidates: 2-opt/SA post-processing (Pauws parameters), slot arc, avoiding adjacency between the
same track's remix/original, `--create` (hooked up in Phase 5), seeding from an existing playlist.

## 9. User decisions — confirmed record (2026-07-04)

| # | Question | Decision |
|---|---|---|
| Q1 | Default set length | **90 minutes** (duration summed; track count can also be given via `--tracks`) |
| Q2 | Energy curve | **The curve alone is sufficient** — slot arc not implemented |
| Q3 | Camelot score table | Proposed defaults adopted (§5.1 table + min_score 0.4) |
| Q4 | Boost cap | **Max 4 per set** |
| Q5 | BPM arc | None — **only the transition ±6% constraint** |
| Q6 | Consecutive same key | **No limit** (`max_same_key_run: 0`, option kept available) |
| Q7 | Artist | Instead of a spacing rule, **allow up to 3 consecutive tracks** (`max_artist_run: 3`, `artist_min_gap: 0`) |
| Q8 | Bucket policy | Proposed compatibility groups adopted (`bucket_affinity` in sequence.yaml) |
| Q9 | Tracks without axes | **Excluded for now** (will naturally join in after the August backfill) |
| Q10 | vocal_risk | **Used** (penalty if both sides > 0.6) |
| Q11 | Seed track | `--seed-track` supported. "Start from an existing playlist" is a future candidate |
| Q12 | Reproducibility | **Different every run** (sampling + jitter on starting candidates), fixable via `--seed` |

## 10. Research sources

**Harmonic mixing conventions**
- Mixed In Key — [Harmonic Mixing Guide](https://mixedinkey.com/harmonic-mixing-guide/),
  the book's [Advanced Techniques](https://mixedinkey.com/book/use-advanced-harmonic-mixing-techniques/) ·
  [Energy Level](https://mixedinkey.com/book/control-the-energy-level-of-your-dj-sets/) chapters
  — move sequence, +2/+7 boosts, diagonal directionality, energy 1–10 meaning, 5:1 warm-up ratio
- DJ TechTools — [Advanced Key Mixing](https://djtechtools.com/2013/12/20/advanced-key-mixing-techniques-for-djs/) ·
  [Key Detection Comparison 2015](https://djtechtools.com/amp/2015/11/16/key-detection-software-comparison-2015-edition/)
  (detection accuracy: MIK 76.5% / Traktor 73.8% / rekordbox 69.2%)
- DJ.Studio — [Camelot Wheel](https://dj.studio/blog/camelot-wheel) ·
  [Anatomy of a Great DJ Mix](https://dj.studio/blog/anatomy-great-dj-mix-structure-energy-flow-transition-logic) (peak at the 2/3 point)
- [Mixgraph BPM guide](https://www.mixgraph.io/learn/bpm-guide)
  (±2 BPM lossless / ±4–5 perceptible / plateau structure), CDJ pitch ±6/±10/±16 conventions

**Algorithmic literature**
- Bittner et al. (Spotify), *Automatic Playlist Sequencing and Transitions*,
  [ISMIR 2017](https://archives.ismir.net/ismir2017/paper/000086.pdf) —
  shortest-Hamiltonian-path formulation, log2-tempo octave folding, limitations of greedy HAM-1/2
- Kell & Tzanetakis, *Empirical Analysis of Track Selection and Ordering
  in EDM*, [ISMIR 2013](https://ismir2013.ismir.net/wp-content/uploads/2013/09/210_Paper.pdf) —
  key insignificance in real DJ sets, median BPM change of 0.12, disproves greedy NN
- Pauws, Verhaegh & Vossen, *Fast Generation of Optimal Music Playlists
  using Local Search*, [ISMIR 2006](https://ismir2006.ismir.net/PAPERS/ISMIR0631_Paper.pdf) —
  SA formulation of subset + order + global constraints (parameters to adopt for v2 post-processing)
- Cliff, *Hang the DJ*, [HPL-2000-104](https://shiftleft.com/mirrors/www.hpl.hp.com/techreports/2000/HPL-2000-104.pdf) —
  QTT curve rank matching

**Products & open source**
- [DJ.Studio Harmonize](https://help.dj.studio/en/articles/7878402-harmonize-previously-automix) —
  anytime search within a time budget, Key/BPM sliders
- [HarmonySet](https://www.harmonyset.com/guides/dj-set-energy-flow) —
  harmonic 70/BPM 30, Held-Karp + 2-opt for ≤20 tracks
- [mixgraph.io](https://www.mixgraph.io/learn/energy-flow-guide) —
  harmonic 35/BPM 25/genre 15, ±3 BPM, 5 energy presets
- Mixxx — AutoDJ is FIFO (no sequencing). However `KeyUtils::getCompatibleKeys`
  = same key + relative major/minor + perfect 4th/5th = matches Camelot ±1 (validates the compatibility set)
