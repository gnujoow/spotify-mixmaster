# Enrichment API response comparison (empirical)

2026-07-03. Raw responses from calling each API with real tracks pulled from
the Liked Songs DB. Sample tracks: BVNQUET - Bringing Me Joy (Hutcher Remix), Blue Stahli - Takedown,
Aruhtra - Imagine. Full raw data in `data/enrichment_comparison.json`.

## 1. Musicae — Spotify-compatible API

`GET https://spotify-extended-audio-features-api.p.rapidapi.com/v1/audio-features/{spotify_id}`
(headers: `X-RapidAPI-Key`, `X-RapidAPI-Host`)

This is exactly the original `audio_features` schema that Spotify blocked.
**Since Spotify's response was essentially this shape, this stands in for
what a "Spotify response" would have been.**

```json
{
  "id": "05DtOBax1OjnbiAkftPSDq",
  "danceability": 0.792,
  "energy": 0.855,
  "key": 11,
  "mode": 0,
  "loudness": -7.455,
  "tempo": 130.074,
  "time_signature": 4,
  "valence": 0.915,
  "acousticness": 0.0212,
  "instrumentalness": 0.000133,
  "liveness": 0.0852,
  "speechiness": 0.208,
  "duration_ms": 166615,
  "type": "audio_features",
  "uri": "spotify:track:05DtOBax1OjnbiAkftPSDq",
  "track_href": "https://api.spotify.com/v1/tracks/05DtOBax1OjnbiAkftPSDq",
  "analysis_url": "https://api.spotify.com/v1/audio-analysis/05DtOBax1OjnbiAkftPSDq"
}
```

- Key is given as `key`(0~11 pitch class) + `mode`(1=major, 0=minor) → needs manual conversion to Camelot.
- No genre field.

### Field descriptions (as defined by Spotify's own `audio_features` docs)

| Field | Scale | Meaning |
|---|---|---|
| `tempo` | BPM | Estimated tempo |
| `key` | 0~11 | Pitch class (0=C, 1=C♯/D♭, 2=D … 11=B). -1 if detection failed |
| `mode` | 0/1 | 1=Major, 0=Minor |
| `time_signature` | 3~7 | Time signature (means x/4, so 4 = 4/4) |
| `energy` | 0~1 | Perceptual measure of intensity/activity. A combination of loudness, dynamic range, timbre, and onset density — death metal scores high, ballads score low |
| `danceability` | 0~1 | Danceability — based on tempo, beat strength, rhythm regularity |
| `valence` | 0~1 | Musical positiveness. High = bright/happy, low = dark, sad, or angry. Works well as the X-axis of a mood plot (with energy as Y-axis) |
| `loudness` | dB (~-60~0) | Overall average loudness of the track |
| `acousticness` | 0~1 | Confidence the track is acoustic (non-electronic) |
| `instrumentalness` | 0~1 | Confidence the track has no vocals — above 0.5 suggests an instrumental |
| `liveness` | 0~1 | Probability of a live recording (audience noise) — above 0.8 strongly suggests live |
| `speechiness` | 0~1 | Proportion of spoken words — 0.66+ talk/spoken-word, 0.33~0.66 rap and similar mixed content, below 0.33 regular music |
| `duration_ms` | ms | Track length |
| `analysis_url` etc. | URL | Links back to Spotify's own resources — purely decorative for new apps since these return 403 |

## 2. Musicae — DJ Track Audio Analysis API

`GET https://dj-track-audio-analysis-api.p.rapidapi.com/v2/audio-analysis/{spotify_id}`
(same RapidAPI key, separate subscription)

```json
{
  "track": {
    "ids": { "spotify": "05DtOBax1OjnbiAkftPSDq", "isrc": "DGA0Q2315985" },
    "name": "Bringing Me Joy - Hutcher Remix",
    "popularity": 33,
    "duration_ms": 166615,
    "loudness_db": -7.455,
    "is_vocal_heavy": false,
    "is_acoustic": false,
    "is_instrumental": false,
    "is_live_recording": false,
    "is_club_loud": false
  },
  "rhythm": {
    "bpm": 130.074,
    "bucket": "allegro",
    "beats": 361,
    "beats_per_bar": 4,
    "bars": 90,
    "time_signature": "4/4",
    "half_time_bpm": 65.037,
    "double_time_bpm": 260.148,
    "phrases_s": { "bar_8": 14.8, "bar_16": 29.5, "bar_32": 59.0 },
    "phrases_count": { "bar_16": 5, "bar_32": 2 }
  },
  "harmony": {
    "key": 11,
    "mode": "minor",
    "camelot": "10A",
    "camelot_number": 10,
    "camelot_letter": "A",
    "open_key": "3m",
    "note": "Bm"
  },
  "score": {
    "danceability": 0.792,
    "energy": 0.855,
    "speechiness": 0.208,
    "acousticness": 0.021,
    "instrumentalness": 0.0,
    "liveness": 0.085,
    "valence": 0.915,
    "dance_floor": 0.82,
    "chill": 0.003,
    "aggressive": 0.837,
    "hype": 0.908,
    "groove": 0.792,
    "warmup": 0.248,
    "peak_time": 0.836,
    "blendability": 0.436,
    "vocal_risk": 0.525
  },
  "mood": {
    "label": "energetic",
    "vector": {
      "happy": 0.915, "sad": 0.085, "aggressive": 0.837,
      "relaxed": 0.083, "party": 0.677
    }
  },
  "genres": ["uk garage", "bassline"]
}
```

- **Camelot and Open Key come pre-computed** (no conversion needed).
- **`genres` is track-level** — a more precise axis than Spotify's artist-level tags.
  (another sample: Aruhtra - Imagine → `["funky house"]`)
- The 9 DJ performance scores (`warmup`, `peak_time`, `dance_floor`, `hype`,
  `blendability`, `vocal_risk`, ...) are directly usable in our sequencing
  engine's energy-curve logic.
- `phrases_count` (16/32-bar phrase counts) is also useful for mix-point calculation.

### Field descriptions

**`track` block** — track identity and character flags:

| Field | Meaning |
|---|---|
| `ids.spotify` / `ids.isrc` | Spotify ID and ISRC — allows bidirectional matching against our DB |
| `popularity` | Spotify popularity 0~100 (a value Spotify itself no longer gives Development Mode apps) |
| `loudness_db` | Average loudness (dB) |
| `is_vocal_heavy` | Whether the track is vocal-heavy |
| `is_acoustic` / `is_instrumental` / `is_live_recording` | Acoustic / instrumental / live-recording flags |
| `is_club_loud` | Whether the track is mastered to club-level loudness — if false, gain compensation may be needed |

**`rhythm` block** — tempo and structure:

| Field | Meaning |
|---|---|
| `bpm` | Precise BPM (float) |
| `bucket` | Named tempo range (largo → andante → moderato → allegro …) — useful for BPM-range filtering |
| `beats` / `bars` | Total beat count / bar count for the track |
| `half_time_bpm` / `double_time_bpm` | Half-time/double-time equivalent BPM — directly usable for cross-genre transitions (e.g. 140 dubstep ↔ 70 hip-hop) |
| `phrases_s` | Actual length in seconds of 1/2/4/8/16/32/64-bar phrases |
| `phrases_count` | Number of 16-bar/32-bar phrases in the track — useful for designing intro/outro mix sections |

**`harmony` block** — key:

| Field | Meaning |
|---|---|
| `key` / `mode` | Pitch class 0~11 / "major"·"minor" (a string, unlike the Spotify schema) |
| `camelot` | Camelot code (e.g. "10A") — also broken out as `camelot_number`/`camelot_letter` |
| `open_key` | Traktor-style Open Key notation (e.g. "3m") |
| `note` | Human-readable key name (e.g. "Bm") |

**`score` block** — the same 7 Spotify-style fields (energy, danceability, valence, etc. — defined identically to table 1 above) plus 9 DJ-specific scores. Per the official docs: *"computed from tempo, key, energy, danceability, loudness, speechiness, valence, and beat structure; use as a guide for comparing tracks rather than as absolute values"*:

| Field | Meaning (0~1) |
|---|---|
| `dance_floor` | Dance-floor suitability — a composite indicator |
| `peak_time` | Suitability for a peak-time set |
| `warmup` | Suitability for an opening/warm-up slot |
| `chill` | Suitability for a chill-out/cooldown slot |
| `hype` | Hype — how much the track builds tension |
| `groove` | Groove — how much the rhythm makes people move |
| `aggressive` | Aggressiveness |
| `blendability` | Ease of blending — whether the track supports long, smooth transitions |
| `vocal_risk` | Risk of vocal clashes during mixing — high values call for caution around vocal overlap |

**`mood` / `genres`**:

| Field | Meaning |
|---|---|
| `mood.label` | A single dominant mood (e.g. energetic, tense) |
| `mood.vector` | Probabilities across 5 axes: happy/sad/aggressive/relaxed/party — a good raw input for our mood classification |
| `genres` | **Track-level** genre array (e.g. ["uk garage", "bassline"]) |

## 3. FreqBlog

`GET https://api.freqblog.com/lookup?track={track name}&artist={artist}`
(header: `X-Api-Key`)

### 3a. Catalog hit (Blue Stahli - Takedown)

```json
{
  "track_name": "Takedown",
  "artist_name": "Blue Stahli",
  "album_name": null,
  "mbid": "ae2dcfbc-9f6f-4ee3-be3c-acea116185d0",
  "isrc": null,
  "duration_ms": null,
  "bpm": 143.97,
  "bpm_alt": null,
  "bpm_confidence": null,
  "key": "G#-Major",
  "key_int": 8,
  "mode": 1,
  "camelot": "4B",
  "open_key": "9d",
  "energy": null,
  "loudness_db": null,
  "danceability": 0.7267,
  "valence": null,
  "speechiness": null,
  "instrumentalness": 0.0058,
  "liveness": null,
  "acousticness": 0.0,
  "time_signature": null,
  "mood": "tense",
  "mood_vector": {
    "happy": 0.4178, "sad": 0.0167, "aggressive": 0.9914,
    "relaxed": 0.0068, "party": 0.8962
  },
  "onset_rate": 2.8796,
  "dynamic_complexity": 2.1646,
  "tuning_frequency": 434.19,
  "average_loudness": 0.9681,
  "genre": "electronic",
  "extended": { "gender": "male", "timbre": "dark", "tonal_atonal": "atonal" },
  "feature_source": "acousticbrainz",
  "backfill_status": "queued"
}
```

### 3b. Catalog miss → 202 (on-demand analysis queued)

```json
{
  "status": "queued",
  "outcome": "accepted",
  "message": "Track 'Bringing Me Joy - Hutcher Remix' by 'BVNQUET' not found in catalog. An on-demand ingest has been queued — typically ready within a few minutes..."
}
```

- A track not in the catalog gets a **202, and must be re-queried a few minutes
  later** (the free tier caps on-demand analysis at ~50 tracks/day).
- Even a catalog hit can have **`energy`, `valence`, etc. come back null** if
  it's sourced from `feature_source: "acousticbrainz"` (a legacy dataset) — its
  own backfill gets queued in that case.
- `genre` is a single coarse-grained string (roughly `"electronic"`-level granularity).

### Field descriptions (from the official field reference, with empirical annotations)

| Field | Meaning | Documented coverage |
|---|---|---|
| `bpm` + `bpm_confidence` | BPM and its per-track confidence | 100% |
| `bpm_alt` | Half/double-time-corrected BPM — only populated when the beat grid is judged to be wrong (e.g. Blinding Lights → bpm 85, bpm_alt 170) | when applicable |
| `key` / `key_int` / `mode` / `key_confidence` | Human-readable key ("G#-Major") + Spotify-style numeric form (0~11, 0/1) + confidence | 100% |
| `camelot` / `open_key` | Camelot ("4B") / Open Key ("9d") | 100% |
| `energy` | 0~1 normalized RMS energy | 100% **(but empirically: null for AcousticBrainz-sourced tracks — at odds with the documented coverage)** |
| `loudness_db` | LUFS-style dB | 100% |
| `danceability` / `valence` / `acousticness` / `instrumentalness` / `liveness` / `speechiness` | Same axes as Spotify's, but librosa-heuristic approximations — even the official docs say *"approximate; calibrate per use-case"* | 100% |
| `mood` | One of 7 MIREX-style labels: happy, calm, sad, tense, energetic, melancholic, neutral | 100% |
| `mood_vector` | Probabilities across 5 axes (happy/sad/aggressive/relaxed/party) | AcousticBrainz-sourced only |
| `representative_segment_start` | Start time (seconds) of the highest-energy 30-second segment — a hot-cue candidate. For most of the catalog (analyzed from a 30-second preview) this is 0.0 | 100% |
| `onset_rate` | Onsets per second — higher means more percussive | AB-sourced only |
| `dynamic_complexity` | Loudness variation (dB) — dynamic range | AB-sourced only |
| `tuning_frequency` | Estimated Hz relative to A4 (modern recordings sit near 440) | AB-sourced only |
| `average_loudness` | Perceptual average loudness, 0~1 | AB-sourced only |
| `mbid` / `isrc` | MusicBrainz ID / ISRC | ~13% / ~79% |
| `genre` | A single genre tag — prioritized from iTunes, then AcousticBrainz, then Last.fm | ~94% |
| `feature_source` | Data provenance — **the key to interpreting value quality**: `essentia_preview` (self-analyzed from a 30-second preview), `acousticbrainz` (matched against a 2022 dump — many gaps), `fma`, `msd`, `user_upload` | 100% |
| `backfill_status` | Status of the queue for re-analysis with better data (`queued`, etc.) | — |
| `album_name` / `release_date` / `duration_ms` / `explicit` | Catalog metadata | ~92–99% |

## How well is energy populated

| Source | Field | Scale | Empirical result |
|---|---|---|---|
| Musicae Spotify-compatible | `energy` | 0~1 (same definition as Spotify) | Value present for 3/3 tracks (0.855 / 0.896 / 0.959) |
| Musicae DJ | `score.energy` | 0~1, **identical value** to above (same engine) + derived scores like warmup/peak_time | Value present for 2/2 tracks |
| FreqBlog | `energy` | 0~1, but **null for AcousticBrainz-sourced hits** | Null for 1/1 hit |

→ For designing an energy curve (warm-up → peak → cool-down), Musicae's data
is currently the more reliable choice. FreqBlog can be populated once its own
analysis is complete, so the 50-track main comparison will measure the actual
fill rate.

## How well is genre populated

| Source | Shape | Example | Assessment |
|---|---|---|---|
| Spotify (artist-level) | Tag array, keyed by artist rather than track | "korean r&b", "k-indie" | Fragmented + collection is bottlenecked by the daily quota (600/1874) |
| Musicae DJ | **Track-level** array | `["uk garage", "bassline"]`, `["funky house"]` | Most useful axis for DJ classification |
| FreqBlog | Single coarse string | `"electronic"` | Too coarse — only usable as a top-level bucket |

## Response speed (3-track smoke test)

- Musicae Spotify-compatible: median ~0.6s
- Musicae DJ: ~1.3s (1 case hit a cold cache and needed a retry after a 30s timeout)
- FreqBlog: ~2.4s (plus a multi-minute wait after a 202 miss)

---

# 50-track main comparison results (2026-07-03)

50 tracks, randomly sampled with a fixed seed. Full detail in `data/enrichment_comparison.json`.

## Coverage

| Source | Response | Notes |
|---|---|---|
| Musicae (both endpoints) | **429 on 8-9 tracks** | RapidAPI's BASIC plan caps the **daily quota** at roughly 10 requests. The free tier can't support backfilling all 1,718 tracks |
| FreqBlog | **50/50 (100%)** | 19 hits on the first pass + 31 catalog misses queued for on-demand analysis (202), all recovered by re-querying 3 minutes later. Includes K/J long-tail artists like SUMIN and Kyary Pamyu Pamyu |

## FreqBlog field fill rate (50 tracks)

bpm 50/50 · camelot 50/50 · mood 49/50 · genre 49/50 · **energy 41/50**
— the 9 tracks with null energy are all `feature_source: acousticbrainz`
(sourced from the 2022 dump, backfill queued). Tracks with their own analysis
(`essentia_preview`) are fully populated at 40/40.

## Accuracy (cross-validated against the 8 tracks Musicae also returned)

- **BPM: 7/8 match** (±3%, half/double allowed). The one mismatch is Aruhtra -
  Imagine (musicae 118.4 vs freqblog 151.4 — presumably a limitation of
  30-second-preview analysis).
- **Camelot exact match is only 2/8**, but the 6 mismatches aren't random noise once you break them down:

| Track | Musicae | FreqBlog | Relationship |
|---|---|---|---|
| BVNQUET - Bringing Me Joy | 10A (Bm) | 7A (Dm, conf .87) | Minor-third confusion — **incompatible** |
| Aruhtra - Imagine | 2B (F#) | 2A (D#m, conf .81) | Relative key — mix-compatible |
| Samm Henshaw - Only One to Blame | 3A (B♭m) | 3B (D♭, AB-sourced) | Relative key — mix-compatible |
| Bobby Patterson - How Do You Spell Love | 3A (B♭m) | 6A (Gm, conf .93) | Minor-third confusion — **incompatible** |
| Pat Lok - My Own Throne | 4A (Fm) | 5A (Cm, conf .83) | Perfect fifth (±1) — mix-compatible |
| Michele Chiavarini - Let Me See You | 3B (D♭) | 4A (Fm, conf .85) | Diagonal move — largely compatible |

→ 4 of the 6 mismatches are adjacent or relative keys on the Camelot wheel,
so they're harmless in practice. The real problem is the 2 minor-third
confusion cases. Which side is actually correct needs an ear check
(Musicae uses Spotify's old analyzer values, FreqBlog uses Essentia HPCP plus
a confidence score).

## Musicae DJ `genres` fill rate (8 tracks)

Populated for 6/8, precise at the track level (`["northern soul", "soul"]`,
`["disco house", "funky house"]`, ...), empty array for the other 2.

## Cost considerations (for backfilling all 1,718 tracks)

- **Musicae**: BASIC plan's daily quota of roughly 10 requests makes the free
  tier effectively unusable — a paid RapidAPI plan would be required.
- **FreqBlog**: Free tier gives 1,000 requests/month + `/bulk` (50 tracks per
  call via ISRC) + ~50 tracks/day of on-demand analysis. In the sample, ~62%
  of the library is a catalog miss, so the on-demand queue is the bottleneck
  → on the free tier that's roughly 3 weeks of daily runs; a paid plan
  (£0.17/1k, minimum plan) would be much faster. Our tracks have 100% ISRC
  coverage, which pairs well with the `/bulk` path.
