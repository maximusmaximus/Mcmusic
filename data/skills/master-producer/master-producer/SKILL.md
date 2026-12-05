---
name: master-producer
description: Studio-quality music production with multi-pass K3 inference pipeline. Generates stems via Venice AI models, uses K3 for creative direction, prompt upscaling, intelligent mixing, mastering decisions, and quality control. Creates layered, radio-ready productions from a single prompt.
tags: [music, production, mastering, mixing, studio, stems, multi-model, k3, inference, professional]
---

# Master Producer — AI Studio Production with K3 Inference Pipeline

Orchestrate multiple Venice AI audio models with a multi-pass K3 inference pipeline that makes
intelligent, adaptive decisions at every stage of production instead of using hardcoded defaults.

## ⚠️ CRITICAL: How To Use This Skill

**YOU MUST use the `terminal` tool** to run the script. Generation takes 3-15 minutes depending on quality tier.

### Single Track
```bash
python3 /opt/data/skills/master-producer/master-producer/scripts/master-producer.py \
  --prompt "SONG DESCRIPTION" \
  [--lyrics "LYRICS"] \
  [--quality standard] \
  [--duration 60] \
  [--target streaming] \
  [--chat-id TELEGRAM_CHAT_ID]
```

### Album / Batch (PREFERRED for multiple tracks — Cohesive VØIDRIDE Nocturnal EP)
```bash
python3 /opt/data/skills/master-producer/master-producer/scripts/produce-album.py \
  --brief "ALBUM BRIEF" \
  --tracks 5 \
  --duration 220 \
  --closer-duration 236 \
  --max-vocal-tracks 1 \
  --quality hyperspatial \
  [--vocals-pct 0]
```

## 🔮 Witch-House Bass DNA, Vocal Cap (`<= 1` Track/Album) & Cumulative HITL Research
- **Witch-House Bass Synthesis**: Anchored on predatory West Coast 808 portamento sub glides (`32–65 Hz`), coiling detuned Reese bass (`75–180 Hz`), detuned analog Hoover & supersaw witch-house leads, tape-warped dark minor synth strings, and dragged half-time ritual snares with cavernous gated plate reverb.
- **Strict Vocal Minimization (`--max-vocal-tracks 1` / `--allow-vocal-texture`)**: At least 4 of 5 tracks on every album are 100% pure synth & bass instrumentals (zero vocals/choir/chops in prompts + Demucs `vocals` stem attenuated to `0.06x` / `-24 dB`). At most 1 track per album (Track 3 centerpiece ONLY, if chosen) may weave a `2.6 kHz` low-passed wordless breath pad capped at `0.28x` (`-11 dB`), never a foreground vocal instrument.
- **Two-Stage Cumulative Catalog + HITL Research (`catalog_research.py`)**: Synthesizes all `418+` historical songs, SoundCloud-published releases, and human-in-the-loop approvals/redos (`taste_profile.json` `hitl_song_feedback`) during both Initial Proposal Research (`propose_albums.py`) and Main Production Research (`produce-album.py` & `master-producer.py`).
- **Adaptive Extra Instruments & World-Matched Custom Samples (`extra_instrument` & `custom_sample`)**:
  - `plan_album_showrunner()` and `creative_director()` selectively include a solo world-matched `extra_instrument` (`model_registry.json` role `music.extra_instrument`: `stable-audio-25` → `sonilo-v1-1-music` → `lyria-3-pro`, key/BPM phase-locked via `align_stem_to_main()`, section-gated via `breakdown_drop2` / `verse_outro` / `build_drop2` / `call_response`, Tier 2a `-6.5 dB`, `HPF 210 Hz`) and/or a bespoke `custom_sample` (`model_registry.json` role `music.custom_sample`: `elevenlabs-sound-effects-v2` → `sonilo-v1-1-sound-effects` → `mmaudio-v2-text-to-audio`, beat-locked via `build_custom_sample_track()` across `turnarounds` / `breakdown_accent` / `drop_punctuate` / `intro_outro`) ONLY when musically warranted by the album or song prompt.
  - Exported cleanly as discrete `07_extra_instrument.wav` and `08_custom_sample.wav` in `daw_stems/` so DAWAGENT enhances them with native Calf LV2 studio chains (`Calf Saturator`, `Calf Exciter`, BPM-locked `Calf VintageDelay`, `Calf Reverb`).

**IMPORTANT RULES:**
1. Use `terminal` tool, NOT `process` — this is a long-running multi-step pipeline
2. Warn the user this takes **3-10 minutes per track** and costs **~$3.16/track** (~$15.80 audio + ~$0.52 covers = **~$16.32/album** in Cohesive VØIDRIDE `hyperspatial` mode)
3. **ONLY send the final mastered file** to the user, NOT stems or intermediate files
4. **Do NOT paste JSON output** in chat — parse it and respond naturally

## K3 Inference Pipeline (5 Passes)

Every track runs through 5 inference passes. Each pass makes adaptive decisions instead of using
hardcoded defaults. All passes gracefully fall back if inference fails — nothing breaks.

### Pass 1: Creative Director (kimi-k3)
- Receives: album brief, DJ's sonic DNA, reference prompts from best published tracks, variation rules
- Produces: structured JSON plan with per-stem prompts, model selections, BPM, key, title
- **Key detail**: K3 is a thinking model that needs `max_tokens: 3000` (uses ~1200 for reasoning + ~600 for JSON)
- Validates: rejects plans with placeholder prompts (< 30 chars), forces retry
- Fallback: switches to `qwen-3-7-plus` on last retry, then injects sonic DNA prefix

### Pass 1c: Prompt Upscaling (qwen-3-7-plus)
- Receives: each stem prompt from K3's plan
- Produces: enriched version with vivid frequency descriptions, spatial positioning, dynamic characteristics, textural details
- Example: `"145 BPM phonk"` → `"Dark atmospheric phonk at 145 BPM, sub-bass 808 rumbling at 30-60Hz with gritty saturation, wide stereo field with panning hi-hats, punchy snare at center with sharp 2kHz attack, spectral reverb tails fading left to right"`
- Cost: ~$0.01 per stem
- Fallback: uses K3's original prompt unchanged

### Pass 2: Mix Engineer (qwen-3-7-plus)
- Receives: spectral analysis of all generated stems (BPM, key, centroid, RMS energy)
- Produces: per-stem volume, pan position, and EQ (lowpass/highpass) decisions
- Detects: key clashes between stems, frequency masking, spatial separation needs
- Example: `"texture key (Fm) clashes with main (Dm) — applying lowpass at 800Hz to hide dissonance, panning right for space"`
- Cost: ~$0.01 per track
- Fallback: uses STEM_CONFIG hardcoded volumes (main: 1.0, texture: 0.35, accent: 0.25)

### Pass 3: Mastering Engineer (planned, infrastructure ready)
- Receives: mix analysis (LUFS, spectral balance, dynamic range)
- Produces: LUFS target, EQ shape, limiter ratio based on genre conventions
- Example: phonk → -12 LUFS aggressive, ambient → -16 LUFS dynamic
- Fallback: uses target profile defaults (-14 LUFS for streaming)

### Pass 4: Quality Controller (qwen-3-7-plus)
- Receives: final QC report (LUFS, true peak, BPM, key) + DJ reference benchmarks
- Produces: verdict (pass/marginal/fail), score (1-10), specific issues, suggestions for next time
- Stored in: `qc_report.k3_verdict`, `qc_report.k3_score`, `qc_report.k3_suggestions`
- Cost: ~$0.01 per track
- Fallback: standard QC metrics only (no verdict)

### Total Inference Cost
~$0.08/track on top of ~$2.29 audio generation = **3.5% overhead for significantly better quality**

## Production Pipeline (Full)

```
PHASE 0: Creative Director (K3)
  └─ Pass 1c: Prompt Upscaling
PHASE 1: Stem Generation (Venice AI audio models)
  └─ PHASE 1b: B-Section Generation (Demucs separation + filtered breakdown)
  └─ PHASE 1c: Stem Analysis (BPM, key, spectral centroid, RMS)
  └─ PHASE 1d: Per-Stem Effects (Pedalboard processing)
PHASE 2: Mixing (Post-FX 4-Tier Dynamic Stem Spacing + Spectral/M-S Pocket Carving + 2.8:1 Transient Sidechain)
PHASE 3: Mastering (2-Pass Linear -11.5 LUFS / -1.0 dBTP / LRA 11.0 + Natural 8-Bar S-Curve Fade-Out `curve=hsin`)
  └─ PHASE 3b: Matchering (reference-based mastering, if reference available)
PHASE 4: QC Analysis + K3 Quality Controller
PHASE 5: Delivery (Telegram audio + batch tracking)
```

## 🎚️ 4-Tier Dynamic Stem Space & Natural Song Fade-Out
- **Distinct Stem Level Hierarchy**: `measure_post_fx_stem_levels()` + `compute_deterministic_mix_overrides()` calibrate every supporting stem after Pedalboard FX into 4 distinct, non-overlapping level & frequency tiers relative to `main` (`0 dB`):
  - **Tier 1 (`main`, `0 dB`)**: Centered 808 sub-bass (`<90 Hz` mono), transient drums (`28 ms` slow-attack conditioning), and lead hook (`125 Hz+` carved above sub).
  - **Tier 2 (`b_section` `-6.0 dB` in breakdown, `texture` `-7.5 dB`)**: Warm witch-house harmonic counter-layer (`185–5400 Hz`, `-2.2 dB @ 2.2 kHz` center pocket, `mlev=0.76:slev=1.24`).
  - **Tier 3 (`ear_candy_bus` `-8.0 dB` active, `spatial` `-9.5 dB`)**: Outer 3D shimmer reflections (`420–13500 Hz`, `mlev=0.58:slev=1.46`) and turnaround risers/Doppler foley/chops.
  - **Tier 4 (`atmosphere` `-11.0 dB`)**: Deep subterranean cavern wash (`105–3200 Hz`, `mlev=0.72:slev=1.30`).
- **Natural Multi-Stage Fade-Out**: Every song resolves naturally with staggered sub-stem release in `sculpt_main_with_demucs()` (drums filter/taper first → 808 glide → echoing synth/pad tail) followed by an authoritative post-limiter **8-bar raised-cosine S-curve fade-out (`11.5–15.0s`, `curve=hsin`)** in both `auto_processor.py` and `master-producer.py`.

## Quality Tiers

| Tier | Stems | Est. Time | Est. Cost | Best For |
|------|-------|-----------|-----------|----------|
| `quick` | 2 (main + dark witch-house texture) | 2-4 min | ~$2.95 | Demos, previews |
| `standard` | 4 (main + texture + vault accent/riser) | 3-5 min | ~$2.95 | Solid dark nightride tracks |
| `premium` | 6 (main + texture/atmosphere + vault SFX + foley) | 4-6 min | ~$3.16 | Rich layered nocturnal productions |
| `hyperspatial` | 7 (main `elevenlabs-music` + `stable-audio-25` witch-house texture/atmosphere + Demucs 3D spatial + SFX vault riser/accent + foley) | 4-7 min | ~$3.16/track (~$16.32/album) | Default Cohesive VØIDRIDE Nocturnal Productions |

## 💳 Live Venice AI Balance & Track Completion Capacity Check
- Both `album_pipeline.py` and `produce-album.py` automatically query `GET https://api.venice.ai/api/v1/api_keys/rate_limits` (with `Authorization: Bearer $VENICE_API_KEY`) before starting production, before each track, and whenever an HTTP `402` or incomplete batch occurs.
- Live balance and track capacity are persisted to `/opt/data/music/venice_balance_status.json` (and `/tmp/venice_balance_status.json`), containing:
  - `total_usd` (`usd` + `diem`), `cost_per_track` (`~$3.16` in Cohesive VØIDRIDE `hyperspatial` mode: `216–224s` chapters + `236s` closer in the `<=240s` Venice bucket), `remaining_tracks`, `completable_tracks`, `tracks_needed_cost` (`~$15.80`), `cover_cost` (`~$0.52`), and `shortfall_total` (full album avg `~$16.32 USD`).
- **Agent Directive**: Whenever inference runs out or a production pauses, ALWAYS inspect `/opt/data/music/venice_balance_status.json` (or query `/api/v1/api_keys/rate_limits`) and tell the user:
  1. The exact **remaining Venice balance** (`$X.XX USD` / `DIEM`).
  2. **How many tracks** the remaining balance can complete (`X/Y remaining tracks` at `~$3.16/track`).
  3. The exact **shortfall** needed to finish all remaining tracks + covers (`$Z.ZZ USD`).

## Stem Model Selection

| Stem | Default Model / Source | Role |
|------|------------------------|------|
| **Main** | `elevenlabs-music` (authentic VØIDRIDE flagship) / `ace-step-15` (vocals) | Core continuous West Coast 808 + dark nightride cruise |
| **Texture** | `stable-audio-25` (`$0.19`, phase/key-locked to main) | Dark witch-house spectral choir pad & analog harmonic haze |
| **Atmosphere** | `stable-audio-25` (`$0.19`, phase/key-locked to main) | Deep cavernous cyber-noir sub drone & rain reflection wash |
| **Spatial** | `demucs-harmonic-synth` (derived from `main` Demucs `other`, `$0.00`) | 100% chord-locked 3D Haas & binaural reflection field |
| **Riser** | `voidride-sfx-vault` (click-free filtered analog riser, `$0.00`) | Velvet-smooth non-jarring transition sweep |
| **Accent** | `voidride-sfx-vault` (warm dark sub-impact bloom, `$0.00`) | Smooth low-passed section downbeat swell |
| **Foley** | `elevenlabs-sound-effects-v2` (`$0.02`) | Bespoke warm low-passed cyber-noir environmental texture |

## DJ Profiles & Sonic DNA

The pipeline loads the active DJ profile from `/opt/data/music/profiles/<slug>/profile.json`.
Profile includes:
- **Sonic DNA**: preferred models, BPM range, keys, genres learned from production history
- **Prompt prefix**: the sonic signature that made the DJ's best tracks sound good
- **Reference prompts**: exact prompts from published tracks for K3 to match quality
- **Catalog**: all past productions with QC metrics for reference benchmarks

## Album Production (produce-album.py)

For batch production of multiple tracks:
- **One updating Telegram message** with phase, elapsed time, ETA, and cost
- **HERMES_SILENT=1** propagated to all subprocesses — zero spam
- **Strict album cohesion grid** (`derive_cohesive_album_grid`: unified subgenre, `>=4/5` home minor key, `<=10 BPM` cruising pocket, shared sonic palette)
- **Post-hoc naming** via Venice text API for any tracks K3 didn't title
- **Batch tracking** saved to `profiles/<slug>/batches/<timestamp>.json`

### Album Arguments
```
--brief TEXT             Album description
--tracks N               Number of tracks (default: 5)
--duration SECS          Nocturnal chapter duration for Tracks 1-4 (default: 220)
--closer-duration SECS   Extended closer duration for final track (default: 236)
--quality TIER           quick/standard/premium/hyperspatial
--vocals-pct N           Percentage of tracks with vocals (default: 0)
--preview                Force MP3-only delivery (no FLAC)
```

## Target Profiles

| Profile | Loudness | Format | Use Case |
|---------|----------|--------|----------|
| `streaming` | -11.5 LUFS (-1.0 dBTP, LRA 9.5, 2-pass linear loudnorm) | MP3 320k / FLAC 48k-24bit | VØIDRIDE Dark Sub-Heavy Nightride Streaming & SoundCloud |
| `l-acoustics` | -18 LUFS | AIFF 96k/24-bit + L-ISA stems | L-Acoustics PA rigs |
| `club` | -8 LUFS | WAV 48k/24-bit | Club systems, DJ sets |
| `headphones` | -16 LUFS | FLAC 48k/24-bit | Critical listening |

## Prompt Tips

For best results, describe:
- **Genre & mood**: "dark synthwave, mysterious and brooding"
- **Core instruments**: "analog synths, heavy bass, drum machine"
- **Atmosphere**: "foggy night, neon-lit city streets"
- **Energy arc**: "starts soft, builds to intense climax"
- **Specific effects**: "wide stereo reverb, spatial panning, heavy sidechain"

K3 + prompt upscaling will enhance these into vivid, model-optimized prompts automatically.
