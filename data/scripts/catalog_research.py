#!/usr/bin/env python3
"""
catalog_research.py — Cumulative Song Catalog & Human-in-the-Loop (HITL) Research Engine

Synthesizes the cumulative sum of all previous VØIDRIDE songs, SoundCloud releases,
taste preferences, and human-in-the-loop review/redo feedback to drive:
  1. Initial Proposal Research (`run_initial_proposal_research` in `propose_albums.py`)
  2. Main Production Research (`run_main_production_research` in `produce-album.py` & `master-producer.py`)
  3. HITL Feedback Persistence (`record_hitl_feedback` in `album_pipeline.py`)
  4. Strict Vocal Minimization & Witch-House Bass DNA Enforcement (`<= 1` vocal-texture track/album)
"""

import collections
import datetime
import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import model_registry as _mr
except ImportError:
    _mr = None


# ── Core VØIDRIDE Witch-House Bass & Vocal Policy Constants ──────────────────

DEFAULT_VOCAL_POLICY: Dict[str, Any] = {
    "minimize_vocals": True,
    "max_vocal_tracks_per_album": 1,
    "preferred_vocal_track_index": 2,  # 0-based -> Track 3 centerpiece if used at all
    "default_instrumental": True,
    "vocal_role": "minimal_recessed_texture_only",
    "max_vocal_stem_gain": 0.28,
    "pure_instrumental_vocal_suppression": 0.06,
}

WITCHHOUSE_BASS_DOCTRINE: str = (
    "VØIDRIDE WITCH-HOUSE BASS MUSIC DOCTRINE:\n"
    "• Genre Core: Dark Witch-House Bass Music fused with heavy West Coast / California 808 sub-bass glides "
    "(touchstones: Salem, Crim3s, Sidewalks and Skeletons, Lorn, Clams Casino, SpaceGhostPurrp, DJ Smokey, Soudiere, Eprom, G Jones).\n"
    "• Low-End Dominance: Centered chest-crushing 808 sub-bass (32–65 Hz fundamental) with predatory 75–130 ms pitch-portamento glides, "
    "layered with a coiling detuned Reese bass undertow (75–180 Hz) that breathes around kick transients.\n"
    "• Witch-House Synthesis (Non-Vocal): Detuned analog Hoover & supersaw leads, occult minor-key tape-warped synth strings, "
    "haunted cold FM bell / dark sine plucks, subtle analog tape hiss & bit-warmth saturation, and cavernous gated plate reverb throws.\n"
    "• Ritual Half-Time Groove: Dragged half-time witch-house metallic/industrial snare cracks with wide dark stereo tails, "
    "punchy transient kicks, and hypnotic nocturnal hi-hat syncopation — NEVER generic upbeat trap or commercial EDM.\n"
    "• Strict Vocal Minimization (<= 1 Track / Album): Vocals are NEVER a foreground lead instrument. At least 4 of 5 tracks on every "
    "album MUST be 100% pure synth & bass instrumentals (zero vocals, zero choir, zero vocal chops; Demucs vocal stem suppressed to 0.06x). "
    "At most 1 track per album (or 0 tracks) may weave a barely-audible, wordless, low-passed ghostly breath pad buried deep in reverb (<= 0.28x)."
)

WITCHHOUSE_BASS_KEYWORDS: Tuple[str, ...] = (
    "witch house",
    "witch-house",
    "witchhouse",
    "hoover",
    "reese",
    "occult",
    "ritual",
    "808",
    "sub-bass",
    "portamento",
)

# Ordered longest-first so phrase replacements fire before single-word fallbacks
_PURE_INSTRUMENTAL_REPLACEMENTS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"\bpitched-down\s+spectral\s+witch[- ]house\s+choir\s+pads?\b", re.IGNORECASE),
     "pitched-down detuned analog Hoover and tape-warped witch-house synth pads"),
    (re.compile(r"\bspectral\s+witch[- ]house\s+choir(?:\s+pads?|\s+swells?)?\b", re.IGNORECASE),
     "detuned analog witch-house Hoover and dark tape-saturated synth pads"),
    (re.compile(r"\bwitch[- ]house\s+choirs?\b", re.IGNORECASE),
     "detuned analog witch-house synth pads"),
    (re.compile(r"\bspectral\s+choir(?:\s+pads?|\s+swells?|\s+wash)?\b", re.IGNORECASE),
     "detuned dark analog synth pad swells"),
    (re.compile(r"\breverb[- ]washed\s+choir\s+swells?\b", re.IGNORECASE),
     "reverb-washed detuned analog synth swells"),
    (re.compile(r"\bdistant\s+choir(?:\s+pads?|\s+swells?)?\b", re.IGNORECASE),
     "distant tape-warped dark synth swells"),
    (re.compile(r"\bchopped\s+vocal\s+chops?\b", re.IGNORECASE),
     "syncopated cold FM bell plucks"),
    (re.compile(r"\bpitched[- ]down\s+vocal(?:\s+chops?|\s+phrases?|\s+samples?)?\b", re.IGNORECASE),
     "pitched-down tape-warped analog synth stabs"),
    (re.compile(r"\bmemphis\s+vocal\s+chops?\b", re.IGNORECASE),
     "dark metallic cowbell and detuned synth stabs"),
    (re.compile(r"\bvocal[- ]chops?\b", re.IGNORECASE),
     "detuned analog synth stabs"),
    (re.compile(r"\blead\s+vocals?\b", re.IGNORECASE),
     "detuned analog witch-house lead synth"),
    (re.compile(r"\b(?:female|male|ethereal|ghostly|haunting)\s+vocals?\b", re.IGNORECASE),
     "haunting detuned analog witch-house synth textures"),
    (re.compile(r"\bchoir(?:\s+pads?|\s+swells?|\s+textures?)?\b", re.IGNORECASE),
     "detuned dark analog synth pads"),
    (re.compile(r"\bchoral\b", re.IGNORECASE),
     "harmonic analog synth"),
    (re.compile(r"\b(?:singing|singer|sung|lyrics|spoken[- ]word|rap\s+verses?|chanting|chants|vox)\b", re.IGNORECASE),
     "dark analog synth phrasing"),
    (re.compile(r"(?<!no\s)(?<!zero\s)\bvocals?\b", re.IGNORECASE),
     "analog synth textures"),
)

_MINIMAL_TEXTURE_REPLACEMENTS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(?:lead\s+vocals?|vocal\s+hooks?|vocal\s+melod(?:y|ies)|singing|singer|lyrics|rap\s+verses?|spoken[- ]word)\b", re.IGNORECASE),
     "minimal wordless recessed ghostly breath pad buried deep in dark reverb"),
    (re.compile(r"\b(?:chopped\s+)?vocal[- ]chops?\b", re.IGNORECASE),
     "subtle wordless ghostly breath swell low in the mix"),
    (re.compile(r"\bchoir(?:\s+pads?|\s+swells?)?\b", re.IGNORECASE),
     "recessed wordless spectral breath pad buried under the synths"),
)


def resolve_data_root(custom_data_root: Optional[str] = None) -> Path:
    """Resolve active `/opt/data` or repo/host `data/` directory."""
    if custom_data_root:
        return Path(custom_data_root)
    env_root = os.environ.get("VOIDRIDE_DATA_ROOT")
    if env_root and os.path.exists(env_root):
        return Path(env_root)
    here = Path(__file__).resolve()
    # data/scripts/catalog_research.py -> data (works in /opt/data, D:\hermes-music\data, and CI checkouts)
    candidate = here.parent.parent
    if (candidate / "music").exists():
        return candidate
    if os.name != "nt" and os.path.exists("/opt/data/music"):
        return Path("/opt/data")
    for fallback in (Path(r"D:\sp2\data"), Path(r"D:\hermes-music\data")):
        if fallback.exists():
            return fallback
    return candidate


def load_vocal_policy(profile: Optional[Dict[str, Any]] = None, data_root: Optional[str] = None) -> Dict[str, Any]:
    """Load `vocal_policy` from VØIDRIDE `profile.json` with safe defaults."""
    policy = dict(DEFAULT_VOCAL_POLICY)
    prof = profile
    if prof is None:
        root = resolve_data_root(data_root)
        prof_path = root / "music" / "profiles" / "vidride" / "profile.json"
        if prof_path.exists():
            try:
                prof = json.loads(prof_path.read_text(encoding="utf-8"))
            except Exception:
                prof = None
    if isinstance(prof, dict) and isinstance(prof.get("vocal_policy"), dict):
        policy.update(prof["vocal_policy"])
    policy["max_vocal_tracks_per_album"] = max(0, min(1, int(policy.get("max_vocal_tracks_per_album", 1))))
    return policy


def scrub_vocal_terms_from_prompt(prompt: str, allow_vocal_texture: bool = False) -> str:
    """
    Enforce VØIDRIDE vocal policy directly on generation prompts:
      - `allow_vocal_texture=False` (default, >= 4/5 tracks per album): strips all vocal/choir/chop/singing
        terms and appends an explicit pure-instrumental guardrail.
      - `allow_vocal_texture=True` (<= 1 track per album): strips lead/foreground singing/chop terms and frames
        any vocal presence strictly as a recessed, wordless atmospheric breath pad buried beneath the synths.
    """
    if not prompt:
        return ""
    cleaned = str(prompt)
    # Remove any prior appended suffix first so repeated calls remain idempotent
    cleaned = re.sub(
        r"\s*Pure synth and bass instrumental\s*[—-]\s*strictly NO vocals, NO choir, NO singing, NO vocal chops\.?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\s*Minimal recessed vocal-pad rule:\s*wordless ghostly breath texture buried deep in reverb only[^.]*\.",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    if not allow_vocal_texture:
        for pat, repl in _PURE_INSTRUMENTAL_REPLACEMENTS:
            cleaned = pat.sub(repl, cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        if not cleaned.endswith((".", "!", "?")):
            cleaned += "."
        cleaned += " Pure synth and bass instrumental — strictly NO vocals, NO choir, NO singing, NO vocal chops."
        return cleaned

    for pat, repl in _MINIMAL_TEXTURE_REPLACEMENTS:
        cleaned = pat.sub(repl, cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if not cleaned.endswith((".", "!", "?")):
        cleaned += "."
    cleaned += (
        " Minimal recessed vocal-pad rule: wordless ghostly breath texture buried deep in reverb only "
        "(never a lead vocal instrument, no lyrics, no foreground singing)."
    )
    return cleaned


def contains_unscrubbed_vocal_terms(prompt: str) -> bool:
    """Check if positive/unnegated vocal/choir/chop terms remain in a pure-instrumental prompt."""
    if not prompt:
        return False
    # Strip explicit negative clauses ("NO vocals, NO choir, NO singing, NO vocal chops", "without vocals", "zero vocals")
    stripped = re.sub(
        r"\b(?:vocal\s+(?:minimization|policy|cap|guard|rule)|"
        r"(?:strictly\s+)?(?:no|zero|without|never(?:\s+any)?)\s+"
        r"(?:(?:foreground|lead|prominent)\s+)?(?:vocals?|choirs?|choral|singing|vocal[- ]chops?|lyrics|chants?))\b",
        "",
        prompt,
        flags=re.IGNORECASE,
    )
    return bool(
        re.search(
            r"\b(?:vocals?|vocal[- ]chops?|choirs?|choral|singing|singer|lyrics|chanting|chants|vox)\b",
            stripped,
            flags=re.IGNORECASE,
        )
    )


def enforce_album_vocal_cap(
    tracks: List[Dict[str, Any]],
    max_vocal_tracks: int = 1,
    preferred_index: int = 2,
) -> List[Dict[str, Any]]:
    """
    Guarantee across an entire album tracklist that AT MOST `max_vocal_tracks` (<= 1) track
    has `allow_vocal_texture=True`, and all remaining tracks (>= 4 of 5) are 100% pure
    synth & bass instrumentals with all vocal/choir terms scrubbed from every prompt field.
    """
    cap = max(0, min(1, int(max_vocal_tracks)))
    total = len(tracks)
    if total == 0:
        return tracks

    # Determine which single track (if any) may carry minimal recessed breath texture
    candidates: List[int] = []
    for idx, tr in enumerate(tracks):
        if not isinstance(tr, dict):
            continue
        if tr.get("allow_vocal_texture") is True or tr.get("use_vocals") is True:
            candidates.append(idx)

    chosen_vocal_idx: Optional[int] = None
    if cap >= 1 and candidates:
        if preferred_index in candidates:
            chosen_vocal_idx = preferred_index
        else:
            chosen_vocal_idx = candidates[0]

    prompt_keys = ("main_prompt", "texture_prompt", "atmosphere_prompt", "brief", "sound_focus", "hook_motif")
    out: List[Dict[str, Any]] = []
    for idx, tr in enumerate(tracks):
        if not isinstance(tr, dict):
            out.append(tr)
            continue
        updated = dict(tr)
        allow_tex = (chosen_vocal_idx is not None and idx == chosen_vocal_idx)
        updated["allow_vocal_texture"] = bool(allow_tex)
        # Never use foreground singing lyrics model unless explicitly forced externally, and even then cap <= 1
        if not allow_tex:
            updated["use_vocals"] = False
            updated["lyrics"] = ""
        for pk in prompt_keys:
            if pk in updated and isinstance(updated[pk], str) and updated[pk].strip():
                # Texture/atmosphere on pure-instrumental tracks get pure synth scrubbing;
                # on the single optional vocal-texture track, keep subtle recessed breath rule.
                updated[pk] = scrub_vocal_terms_from_prompt(updated[pk], allow_vocal_texture=allow_tex)
        # Also scrub nested `stems` dict if present (e.g. master-producer production plan)
        if isinstance(updated.get("stems"), dict):
            new_stems = {}
            for s_name, s_cfg in updated["stems"].items():
                if isinstance(s_cfg, dict) and isinstance(s_cfg.get("prompt"), str):
                    sc = dict(s_cfg)
                    stem_allow = allow_tex and s_name in ("main", "texture", "atmosphere")
                    if s_name in ("main", "texture", "atmosphere", "b_section", "extra_instrument", "custom_sample"):
                        sc["prompt"] = scrub_vocal_terms_from_prompt(sc["prompt"], allow_vocal_texture=stem_allow)
                    new_stems[s_name] = sc
                else:
                    new_stems[s_name] = s_cfg
            updated["stems"] = new_stems
        out.append(updated)
    return out


# ── Cohesive World-Matched Extra Instruments & Custom Samples Palette ────────

_WORLD_INSTRUMENT_PALETTES: Tuple[Tuple[Tuple[str, ...], Dict[str, Any]], ...] = (
    (
        ("pier", "harbor", "marina", "ocean", "pacific", "sea", "tide", "coast", "salt", "abyss", "trench", "ship", "hull", "dock", "fog"),
        {
            "world_archetype": "maritime_abyssal_nocturne",
            "extra_instruments": ["slow sustained dark bowed solo cello root lament", "pitched-down muted low brass foghorn pedal swell", "sparse sustained underwater FM glass bell harmonic"],
            "custom_samples": ["wet rusted iron mooring chain strike", "distant sonar hull ping reverberation", "muffled timber pier creak & surf mist"],
            "default_placement": "breakdown_drop2",
            "daw_focus": "Calf Saturator warmth + BPM-locked Calf VintageDelay tape dub + dark Calf Hall Reverb",
        },
    ),
    (
        ("glass", "quarry", "crystal", "ice", "frost", "mirror", "prism", "lens", "optic", "glacier", "quartz", "vitreous"),
        {
            "world_archetype": "crystalline_obsidian_chamber",
            "extra_instruments": ["slow sustained bowed steel cello harmonic drone", "sparse resonant glass harmonic long-tone swell", "sustained cold celesta root-fifth halo"],
            "custom_samples": ["resonant struck crystal chime one-shot", "fracturing obsidian glass harmonic shimmer", "metallic quarry stone echo strike"],
            "default_placement": "breakdown_drop2",
            "daw_focus": "Calf Exciter crystalline air + stereo Calf MultiChorus + BPM-locked VintageDelay",
        },
    ),
    (
        ("basalt", "industrial", "reactor", "dam", "turbine", "refinery", "smelter", "vault", "bunker", "steel", "iron", "forge", "foundry", "concrete", "sluice"),
        {
            "world_archetype": "brutalist_industrial_ritual",
            "extra_instruments": ["sustained dark Gothic pipe organ root-fifth pedal drone", "slow bowed metallic cello harmonic swell", "sustained low muted brass horn pedal"],
            "custom_samples": ["heavy damped anvil & iron pipe hit", "low-passed hydraulic valve hiss & steel clank", "cavernous turbine sub-impact thump"],
            "default_placement": "breakdown_drop2",
            "daw_focus": "Calf Saturator console drive + Calf Exciter mid-bite + gated Calf Reverb hall",
        },
    ),
    (
        ("fiber", "voltage", "static", "signal", "circuit", "grid", "plasma", "neon", "cyber", "server", "laser", "ridge", "highway", "radar", "tower"),
        {
            "world_archetype": "cyber_nocturne_voltage",
            "extra_instruments": ["sustained dark resonant analog synth root pedal swell", "slow tape-warped analog polysynth long-tone drone", "sparse single-note cold metallic bell resonance"],
            "custom_samples": ["high-voltage transformer hum & crisp relay click", "analog tape-stop cassette mech snap", "filtered radio static sweep accent"],
            "default_placement": "breakdown_drop2",
            "daw_focus": "Calf Exciter transient sheen + BPM-locked VintageDelay ping-pong + Calf StereoTools width",
        },
    ),
    (
        ("desert", "canyon", "mirage", "dune", "alkali", "ash", "volcanic", "crypt", "catacomb", "occult", "eclipse", "shadow", "moon", "witch"),
        {
            "world_archetype": "occult_desert_catacomb",
            "extra_instruments": ["slow sustained dark bowed solo viola root drone", "sparse low Gothic church organ pedal tone", "sustained bowed bronze resonant harmonic"],
            "custom_samples": ["distant ritual iron bell toll", "dry wind-swept metallic wind-chime resonance", "muffled ceremonial frame-drum strike"],
            "default_placement": "verse_outro",
            "daw_focus": "Calf Saturator dark tape warmth + Calf MultiChorus + cavernous Calf Hall Reverb",
        },
    ),
)

_DEFAULT_WORLD_PALETTE: Dict[str, Any] = {
    "world_archetype": "midnight_witchhouse_bass",
    "extra_instruments": ["slow sustained dark bowed solo cello root swell", "sustained detuned low analog brass pedal", "sparse single-note cold haunted FM bell resonance"],
    "custom_samples": ["damped metallic ritual percussion strike", "analog tape-reel stop & dark mechanical click", "cavernous sub-resonance iron chime"],
    "default_placement": "breakdown_drop2",
    "daw_focus": "Calf Saturator warmth + Calf Exciter presence + BPM-locked Calf VintageDelay + Calf Hall Reverb",
}

_BUSY_UNCONDITIONED_PATTERNS: Tuple[Tuple[str, str], ...] = (
    (r"\bcounter[-\s]*arpeggios?\b", "sustained harmonic root-fifth pedal swell"),
    (r"\barpeggiat(?:ed|ing)\b", "sustained long-tone"),
    (r"\barpeggios?\b", "sustained root-fifth swell"),
    (r"\bbell\s+sequences?\b", "sparse single-note bell resonance"),
    (r"\bmelodic\s+sequences?\b", "sustained harmonic long-tone"),
    (r"\bsequences?\b", "sustained long-tone"),
    (r"\brapid\s+(?:solo|melody|riff|notes?)\b", "slow sustained single-note swell"),
    (r"\bchord\s+progressions?\b", "static root-fifth pedal drone"),
    (r"\bacid\s+303\s+[^,.;]*", "sustained dark resonant analog synth root pedal swell"),
)


def sanitize_non_random_layer_prompt(
    prompt: str,
    role: str = "extra_instrument",
    key: str = "",
    bpm: Optional[int] = None,
) -> str:
    """Constrain unconditioned `stable-audio-25` stems (`extra_instrument` / `texture`) to
    sustained root-and-fifth harmonic pedal tones / slow long-tone swells so they lock cleanly
    into `01_main.wav`'s composed chords instead of injecting random clashing melodies or arps.
    """
    txt = str(prompt or "").strip()
    if not txt:
        return ""
    for pat, repl in _BUSY_UNCONDITIONED_PATTERNS:
        txt = re.sub(pat, repl, txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" ,;")

    r_low = str(role or "extra_instrument").strip().lower()
    if r_low == "texture":
        if "no chord changes" not in txt.lower():
            txt = (
                f"{txt.rstrip('. ')}. Static root-key and fifth sustained dark pad drone only, "
                f"no chord changes, no independent melody, no rapid notes, no drums."
            )
    elif r_low == "extra_instrument":
        if "root-fifth" not in txt.lower() and "long-tone" not in txt.lower():
            txt = (
                f"{txt.rstrip('. ')}. Slow sustained root-fifth long-tone harmonic swells only, "
                f"static harmony, no rapid notes, no competing chord changes, no drums, no bass, no vocals."
            )
    if key and key.lower() not in txt.lower():
        txt = f"{txt.rstrip('. ')} ({key})."
    if bpm and f"{bpm}" not in txt:
        txt = f"{txt.rstrip('. ')} at {bpm} BPM."
    return txt[:445]


def enforce_album_instrument_cohesion(
    tracks: List[Dict[str, Any]],
    max_extra_instrument_tracks: int = 3,
    max_custom_sample_tracks: int = 3,
) -> List[Dict[str, Any]]:
    """Prevent random, overcrowded instrumentation across an album:
    1. Caps external unconditioned `extra_instrument` stems (`stable-audio-25`) to `<= max_extra_instrument_tracks`
       (never all 5/5 tracks; prioritizing Centerpiece, Closer, and Track 2 contrast slot) so multiple tracks rely
       purely on `elevenlabs-music`'s internally-composed unified ensemble.
    2. Caps `custom_sample` stems so world samples remain intentional & sparse.
    3. Sanitizes all kept `extra_instrument` & `texture` prompts into sustained root-fifth harmonic
       pedals (zero competing arpeggios or random chord progressions) and locks `extra_instrument`
       placement out of Drop 1 (`breakdown_drop2` / `verse_outro`).
    """
    if not tracks:
        return []
    cap_inst = max(0, int(max_extra_instrument_tracks))
    cap_samp = max(0, int(max_custom_sample_tracks))

    n = len(tracks)
    # Priority order favors Centerpiece (idx 2), Closer (idx n-1), and Track 2 (idx 1) for extra harmonic bloom
    priority_order = []
    for cand in (2, n - 1, 1, 3, 0):
        if 0 <= cand < n and cand not in priority_order:
            priority_order.append(cand)
    for i in range(n):
        if i not in priority_order:
            priority_order.append(i)

    inst_candidates = [
        i for i in priority_order
        if isinstance(tracks[i], dict)
        and isinstance(tracks[i].get("stems"), dict)
        and "extra_instrument" in tracks[i]["stems"]
    ]
    keep_inst_idx = set(inst_candidates[:cap_inst])

    samp_candidates = [
        i for i in priority_order
        if isinstance(tracks[i], dict)
        and isinstance(tracks[i].get("stems"), dict)
        and "custom_sample" in tracks[i]["stems"]
    ]
    keep_samp_idx = set(samp_candidates[:cap_samp])

    out: List[Dict[str, Any]] = []
    for idx, tr in enumerate(tracks):
        if not isinstance(tr, dict):
            out.append(tr)
            continue
        updated = dict(tr)
        stems = dict(updated.get("stems") or {}) if isinstance(updated.get("stems"), dict) else None
        key_val = str(updated.get("key") or "")
        bpm_val = updated.get("bpm")
        if stems is not None:
            if "texture" in stems and isinstance(stems["texture"], dict) and stems["texture"].get("prompt"):
                tx = dict(stems["texture"])
                tx["prompt"] = sanitize_non_random_layer_prompt(tx["prompt"], role="texture", key=key_val, bpm=bpm_val)
                stems["texture"] = tx

            if "extra_instrument" in stems:
                if idx not in keep_inst_idx:
                    stems.pop("extra_instrument", None)
                elif isinstance(stems["extra_instrument"], dict):
                    ei = dict(stems["extra_instrument"])
                    ei["prompt"] = sanitize_non_random_layer_prompt(
                        ei.get("prompt", ""), role="extra_instrument", key=key_val, bpm=bpm_val
                    )
                    if str(ei.get("placement") or "").lower() == "call_response":
                        ei["placement"] = "breakdown_drop2"
                    stems["extra_instrument"] = ei

            if "custom_sample" in stems and idx not in keep_samp_idx:
                stems.pop("custom_sample", None)

            updated["stems"] = stems
        out.append(updated)
    return out


def recommend_world_instrumentation_and_samples(
    album_theme: str,
    cover_visual: str = "",
    subgenre: str = "",
) -> Dict[str, Any]:
    """Select a cohesive, world-matched extra-instrument and custom-sample palette for an album/track prompt."""
    blob = f"{album_theme or ''} {cover_visual or ''} {subgenre or ''}".lower()
    best_score = 0
    best_palette = _DEFAULT_WORLD_PALETTE
    for keywords, palette in _WORLD_INSTRUMENT_PALETTES:
        score = sum(1 for kw in keywords if kw in blob)
        if score > best_score:
            best_score = score
            best_palette = palette
    return json.loads(json.dumps(best_palette))


def has_witchhouse_bass_dna(subgenre: str, brief: str = "") -> bool:
    """Verify a proposal or production brief carries authentic Witch-House + Bass DNA."""
    combined = f"{subgenre or ''} {brief or ''}".lower()
    has_wh = any(k in combined for k in ("witch house", "witch-house", "witchhouse", "hoover", "occult", "salem", "crim3s"))
    has_bass = any(k in combined for k in ("bass", "808", "sub", "reese"))
    return bool(has_wh and has_bass)


def enrich_with_witchhouse_bass_dna(subgenre: str, brief: str) -> Tuple[str, str]:
    """Ensure subgenre &sonic brief stay anchored in VØIDRIDE Witch-House Bass Music."""
    sub = (subgenre or "").strip()
    br = (brief or "").strip()
    sub_low = sub.lower()
    if "witch" not in sub_low:
        if sub:
            sub = f"witch-house bass / {sub}"
        else:
            sub = "witch-house bass / dark west coast 808"
    elif "bass" not in sub_low and "808" not in sub_low:
        sub = f"{sub} / heavy 808 bass"

    br_low = br.lower()
    injections = []
    if not any(k in br_low for k in ("witch", "hoover", "supersaw", "occult", "tape-warped")):
        injections.append(
            "Detuned analog witch-house Hoover & tape-warped minor synth leads cut through cavernous gated plate reverb"
        )
    if not any(k in br_low for k in ("808", "reese", "sub-bass", "portamento")):
        injections.append(
            "anchored by predatory West Coast 808 pitch-portamento sub glides and coiling Reese bass undertows"
        )
    if injections:
        suffix = ", ".join(injections) + "."
        br = f"{br.rstrip('. ')}. {suffix}".strip()
    # Scrub choir/vocal-chop drift from album-level brief (4+/5 tracks pure instrumental)
    br = scrub_vocal_terms_from_prompt(br, allow_vocal_texture=False)
    return sub, br


# ── Human-in-the-Loop (HITL) Feedback Ledger ─────────────────────────────────

def _taste_profile_path(data_root: Optional[str] = None) -> Path:
    root = resolve_data_root(data_root)
    return root / "music" / "proposals" / "taste_profile.json"


def _load_taste_profile(data_root: Optional[str] = None) -> Dict[str, Any]:
    tp_path = _taste_profile_path(data_root)
    default_tp: Dict[str, Any] = {
        "likes": [],
        "dislikes": [],
        "notes": [],
        "preferred_subgenres": [],
        "rejected_subgenres": [],
        "hitl_song_feedback": [],
        "published_albums": [],
        "redo_lessons": [],
    }
    if tp_path.exists():
        try:
            loaded = json.loads(tp_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                default_tp.update(loaded)
        except Exception:
            pass
    for list_key in (
        "likes",
        "dislikes",
        "notes",
        "preferred_subgenres",
        "rejected_subgenres",
        "hitl_song_feedback",
        "published_albums",
        "redo_lessons",
    ):
        if not isinstance(default_tp.get(list_key), list):
            default_tp[list_key] = []
    return default_tp


def record_hitl_feedback(
    event_type: str,
    album: str = "",
    track_title: str = "",
    track_num: Optional[int] = None,
    subgenre: str = "",
    directive: str = "",
    bpm: Optional[Any] = None,
    key: str = "",
    tracks: Optional[List[str]] = None,
    soundcloud_url: str = "",
    data_root: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Persist human-in-the-loop song & album decisions into `taste_profile.json` so both
    Initial Proposal Research and Main Production Research continuously iterate on human taste.

    Supported `event_type` values:
      - `songs_approved`: User approved all 5 mastered tracks in Phase 3.
      - `track_redo`: User requested a track remake with specific sonic directive in Phase 3.
      - `album_rejected`: User rejected the album's sonic direction in Phase 3 with new directive.
      - `album_published`: User approved & published finalized release to SoundCloud in Phase 6.
    """
    tp = _load_taste_profile(data_root)
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

    entry: Dict[str, Any] = {
        "event_type": str(event_type),
        "album": str(album or "").strip(),
        "noted_at": today,
    }
    if track_title:
        entry["track_title"] = str(track_title).strip()
    if track_num is not None:
        entry["track_num"] = int(track_num)
    if subgenre:
        entry["subgenre"] = str(subgenre).strip()
    if directive:
        entry["directive"] = str(directive).strip()
    if bpm is not None and str(bpm).strip():
        entry["bpm"] = bpm
    if key:
        entry["key"] = str(key).strip()
    if tracks:
        entry["tracks"] = [str(t) for t in tracks[:8]]
    if soundcloud_url:
        entry["soundcloud_url"] = str(soundcloud_url).strip()

    tp["hitl_song_feedback"].append(entry)
    tp["hitl_song_feedback"] = tp["hitl_song_feedback"][-120:]

    if event_type == "album_published" and album:
        existing_albs = {str(x.get("album", "")).upper() for x in tp["published_albums"] if isinstance(x, dict)}
        if album.upper() not in existing_albs:
            tp["published_albums"].append(
                {
                    "album": album,
                    "subgenre": subgenre,
                    "bpm": bpm,
                    "key": key,
                    "tracks": list(tracks or []),
                    "soundcloud_url": soundcloud_url,
                    "published_at": today,
                }
            )
            tp["published_albums"] = tp["published_albums"][-80:]
        if subgenre and subgenre not in tp["preferred_subgenres"]:
            tp["preferred_subgenres"].append(subgenre)
            tp["preferred_subgenres"] = tp["preferred_subgenres"][-30:]

    elif event_type in ("track_redo", "album_rejected") and directive:
        lesson = f"Avoid needing '{directive}' — apply proactively during stem planning"
        if lesson not in tp["redo_lessons"]:
            tp["redo_lessons"].append(lesson)
            tp["redo_lessons"] = tp["redo_lessons"][-40:]

    elif event_type == "songs_approved" and subgenre:
        if subgenre not in tp["preferred_subgenres"]:
            tp["preferred_subgenres"].append(subgenre)
            tp["preferred_subgenres"] = tp["preferred_subgenres"][-30:]

    tp_path = _taste_profile_path(data_root)
    tp_path.parent.mkdir(parents=True, exist_ok=True)
    tp_path.write_text(json.dumps(tp, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return entry


# ── Cumulative Catalog + Release + HITL Aggregation ("Sum of Previous Songs") ─

def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")


def _scan_releases(root: Path, extra_release_dirs: Optional[List[Path]] = None) -> List[Dict[str, Any]]:
    """Scan all `releases/*/release.json` directories and normalize historical schema variants."""
    rel_dirs = [root / "music" / "releases"]
    if extra_release_dirs:
        rel_dirs.extend(extra_release_dirs)
    elif os.name == "nt":
        for host_cand in (Path(r"D:\sp2\data\music\releases"), Path(r"D:\music\releases")):
            if host_cand.exists() and host_cand not in rel_dirs:
                rel_dirs.append(host_cand)

    seen_slugs = set()
    releases: List[Dict[str, Any]] = []
    for base in rel_dirs:
        if not base.exists():
            continue
        for rfile in sorted(base.glob("*/release.json")):
            slug = rfile.parent.name.lower()
            if slug in seen_slugs:
                continue
            try:
                raw = json.loads(rfile.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(raw, dict):
                continue
            seen_slugs.add(slug)
            album_name = str(raw.get("album") or raw.get("title") or rfile.parent.name).strip()
            sc = raw.get("soundcloud") if isinstance(raw.get("soundcloud"), dict) else {}
            sc_track_ids = sc.get("track_ids") if isinstance(sc.get("track_ids"), list) else []
            is_published = bool(
                str(raw.get("status", "")).lower() == "published"
                or sc.get("playlist_id")
                or sc.get("permalink")
                or len(sc_track_ids) > 0
            )

            track_titles: List[str] = []
            raw_tracks = raw.get("tracks") or raw.get("tracklist") or []
            if isinstance(raw_tracks, list):
                for item in raw_tracks:
                    if isinstance(item, dict):
                        t_name = item.get("title") or item.get("name") or item.get("track_title")
                        if t_name:
                            track_titles.append(str(t_name).strip())
                    elif isinstance(item, str) and item.strip():
                        # Strip file extension or numeric prefix if needed
                        clean_t = re.sub(r"^\d+[\s_-]+", "", Path(item).stem).replace("_", " ").strip()
                        if clean_t:
                            track_titles.append(clean_t)
            if not track_titles and isinstance(sc.get("tracks"), list):
                for sc_tr in sc["tracks"]:
                    if isinstance(sc_tr, dict) and sc_tr.get("title"):
                        track_titles.append(str(sc_tr["title"]).strip())

            releases.append(
                {
                    "slug": slug,
                    "album": album_name,
                    "genre": str(raw.get("genre") or "").strip(),
                    "published": is_published,
                    "published_at": str(sc.get("published_at") or raw.get("promoted_at") or raw.get("release_date") or ""),
                    "permalink": str(sc.get("permalink") or ""),
                    "track_titles": track_titles,
                    "track_count": len(track_titles) or len(sc_track_ids),
                }
            )
    return releases


def _scan_pipeline_events(root: Path) -> Dict[str, Any]:
    """Extract historical human redo/reject/approve telemetry from `pipeline_events.jsonl`."""
    ev_path = root / "logs" / "pipeline_events.jsonl"
    summary: Dict[str, Any] = {
        "redo_events": [],
        "completed_albums": [],
        "recent_track_bpms": [],
    }
    if not ev_path.exists():
        return summary
    try:
        lines = ev_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-600:]
    except Exception:
        return summary

    completed_seen = set()
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        etype = str(obj.get("event_type") or "").upper()
        alb = str(obj.get("album") or "").strip()
        details = obj.get("details") if isinstance(obj.get("details"), dict) else {}
        if "REDO" in etype or "REJECT" in etype:
            directive = str(details.get("directive") or details.get("feedback") or details.get("reason") or "").strip()
            summary["redo_events"].append(
                {"album": alb, "track_num": obj.get("track_num"), "directive": directive, "event_type": etype}
            )
        elif etype in ("RELEASE_PUBLISHED", "PIPELINE_COMPLETE") and alb and alb not in completed_seen:
            completed_seen.add(alb)
            summary["completed_albums"].append(alb)
        elif etype == "TRACK_COMPLETE":
            try:
                b_val = int(float(str(details.get("bpm", "")).strip()))
                if 80 <= b_val <= 185:
                    summary["recent_track_bpms"].append(b_val)
            except Exception:
                pass
    return summary


def build_cumulative_catalog_digest(
    data_root: Optional[str] = None,
    extra_release_dirs: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    """
    Synthesize a comprehensive, zero-cost (`$0.00`) digest of the ENTIRE cumulative sum
    of previous VØIDRIDE songs, SoundCloud-published releases, and human-in-the-loop signals.
    """
    root = resolve_data_root(data_root)
    prof_path = root / "music" / "profiles" / "vidride" / "profile.json"
    prof: Dict[str, Any] = {}
    if prof_path.exists():
        try:
            prof = json.loads(prof_path.read_text(encoding="utf-8"))
        except Exception:
            prof = {}

    catalog_entries = prof.get("catalog") if isinstance(prof.get("catalog"), list) else []
    releases = _scan_releases(root, extra_release_dirs=extra_release_dirs)
    tp = _load_taste_profile(data_root)
    ev_summary = _scan_pipeline_events(root)

    published_releases = [r for r in releases if r.get("published")]
    published_slugs = {r["slug"] for r in published_releases}
    published_track_titles_norm = {
        re.sub(r"[^a-z0-9]+", "", t.lower())
        for r in published_releases
        for t in r.get("track_titles", [])
        if t
    }
    for pub_alb in tp.get("published_albums", []):
        if isinstance(pub_alb, dict):
            if pub_alb.get("album"):
                published_slugs.add(_slugify(pub_alb["album"]))
            for t in pub_alb.get("tracks", []) or []:
                published_track_titles_norm.add(re.sub(r"[^a-z0-9]+", "", str(t).lower()))

    approved_bpms: List[int] = []
    all_bpms: List[int] = []
    approved_keys: collections.Counter = collections.Counter()
    all_keys: collections.Counter = collections.Counter()
    approved_genres: collections.Counter = collections.Counter()
    tier_a_songs: List[Dict[str, Any]] = []
    witchhouse_winners: List[Dict[str, Any]] = []

    for entry in catalog_entries:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip()
        title_norm = re.sub(r"[^a-z0-9]+", "", title.lower())
        file_str = str(entry.get("file") or "").lower()
        sc_url = str(entry.get("soundcloud_url") or "").strip()
        plan = entry.get("plan") if isinstance(entry.get("plan"), dict) else {}

        genre = str(plan.get("genre") or "").strip()
        key = str(plan.get("key") or "").strip()
        bpm_raw = plan.get("bpm")
        bpm_int: Optional[int] = None
        try:
            if bpm_raw is not None:
                bpm_int = int(round(float(bpm_raw)))
        except Exception:
            bpm_int = None

        if bpm_int and 80 <= bpm_int <= 185:
            all_bpms.append(bpm_int)
        if key and key.endswith("m"):
            all_keys[key] += 1

        # Cross-link whether this song belongs to a published release, seed reference, or approved HITL album
        matched_pub_slug = any(slug and len(slug) >= 4 and slug in file_str for slug in published_slugs)
        is_tier_a = bool(
            sc_url
            or entry.get("published") is True
            or (title_norm and title_norm in published_track_titles_norm)
            or matched_pub_slug
        )

        main_prompt = ""
        if isinstance(plan.get("stems"), dict) and isinstance(plan["stems"].get("main"), dict):
            main_prompt = str(plan["stems"]["main"].get("prompt") or "")

        song_summary = {
            "title": title,
            "genre": genre,
            "bpm": bpm_int,
            "key": key,
            "energy": scrub_vocal_terms_from_prompt(str(plan.get("energy") or "")[:220], allow_vocal_texture=False),
            "is_reference": sc_url == "reference-track",
            "has_witchhouse": any(
                k in f"{genre} {main_prompt}".lower() for k in ("witch house", "witch-house", "salem", "hoover", "reese")
            ),
        }

        if is_tier_a:
            tier_a_songs.append(song_summary)
            if bpm_int and 80 <= bpm_int <= 185:
                approved_bpms.append(bpm_int)
            if key and key.endswith("m"):
                approved_keys[key] += 1
            if genre:
                approved_genres[genre.lower()] += 1
            if song_summary["has_witchhouse"]:
                witchhouse_winners.append(song_summary)

    # Also incorporate published release genres into approved_genres
    for rel in published_releases:
        g = rel.get("genre", "").strip().lower()
        if g:
            approved_genres[g] += 2

    # Compute BPM pocket from approved/published songs (falling back to all_bpms or [128, 146])
    bpm_pool = sorted(approved_bpms if len(approved_bpms) >= 5 else (all_bpms or [132, 136, 140, 144, 148]))
    n_b = len(bpm_pool)
    p25_bpm = bpm_pool[max(0, int(n_b * 0.20))]
    median_bpm = bpm_pool[n_b // 2]
    p75_bpm = bpm_pool[min(n_b - 1, int(n_b * 0.80))]

    top_keys = [k for k, _ in (approved_keys or all_keys).most_common(5)] or ["Cm", "Dm", "Fm", "Ebm"]
    top_genres = [g for g, _ in approved_genres.most_common(8)]

    # Aggregate HITL signals (weighted: loved > selected, hated > skipped, plus explicit track redo lessons)
    loved_items = [x for x in tp.get("likes", []) if isinstance(x, dict) and "love" in str(x.get("source", "")).lower()]
    selected_items = [x for x in tp.get("likes", []) if isinstance(x, dict) and "love" not in str(x.get("source", "")).lower()]
    hated_items = [x for x in tp.get("dislikes", []) if isinstance(x, dict) and "hate" in str(x.get("source", "")).lower()]
    skipped_items = [x for x in tp.get("dislikes", []) if isinstance(x, dict) and "hate" not in str(x.get("source", "")).lower()]

    redo_directives: List[str] = []
    for fb in tp.get("hitl_song_feedback", []):
        if isinstance(fb, dict) and fb.get("event_type") in ("track_redo", "album_rejected") and fb.get("directive"):
            d = str(fb["directive"]).strip()
            if d and d not in redo_directives:
                redo_directives.append(d)
    for ev in ev_summary.get("redo_events", []):
        d = str(ev.get("directive") or "").strip()
        if d and d not in redo_directives:
            redo_directives.append(d)
    for lesson in tp.get("redo_lessons", []):
        if isinstance(lesson, str) and lesson.strip() and lesson.strip() not in redo_directives:
            redo_directives.append(lesson.strip())

    approved_song_events = [
        fb for fb in tp.get("hitl_song_feedback", [])
        if isinstance(fb, dict) and fb.get("event_type") in ("songs_approved", "album_published")
    ]

    # Detect drift in recent 15 catalog tracks (e.g., how many lacked witch-house keywords or had vocal/choir leakage)
    recent_slice = catalog_entries[-15:] if catalog_entries else []
    recent_witchhouse_hits = 0
    recent_vocal_leak_hits = 0
    for r_ent in recent_slice:
        if not isinstance(r_ent, dict):
            continue
        r_plan = r_ent.get("plan") if isinstance(r_ent.get("plan"), dict) else {}
        r_genre = str(r_plan.get("genre") or "")
        r_main = ""
        if isinstance(r_plan.get("stems"), dict) and isinstance(r_plan["stems"].get("main"), dict):
            r_main = str(r_plan["stems"]["main"].get("prompt") or "")
        blob = f"{r_genre} {r_main}".lower()
        if any(k in blob for k in ("witch house", "witch-house", "hoover", "salem")):
            recent_witchhouse_hits += 1
        if contains_unscrubbed_vocal_terms(r_main):
            recent_vocal_leak_hits += 1

    drift_diagnostics: List[str] = []
    if recent_slice:
        wh_ratio = recent_witchhouse_hits / max(1, len(recent_slice))
        if wh_ratio < 0.65:
            drift_diagnostics.append(
                f"Recent catalog witch-house presence dropped to {recent_witchhouse_hits}/{len(recent_slice)} tracks "
                f"— restore dark Witch-House Bass synthesis (detuned Hoover/supersaw leads, dragged gated ritual snares, "
                f"occult minor tape synths) fused with gliding West Coast 808 sub-bass."
            )
        if recent_vocal_leak_hits > 3:
            drift_diagnostics.append(
                f"Vocal/choir terms leaked into {recent_vocal_leak_hits}/{len(recent_slice)} recent tracks "
                f"— strictly cap vocals to <= 1 recessed breath-pad track per album and keep >= 4/5 tracks 100% pure synth & bass instrumental."
            )
    if not drift_diagnostics:
        drift_diagnostics.append(
            "Maintain core Witch-House Bass + West Coast 808 glide fusion and <= 1 recessed vocal-texture track per album."
        )

    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "totals": {
            "catalog_songs": len(catalog_entries),
            "total_releases": len(releases),
            "published_releases": len(published_releases),
            "tier_a_approved_songs": len(tier_a_songs),
            "witchhouse_winner_songs": len(witchhouse_winners),
            "hitl_likes": len(loved_items) + len(selected_items),
            "hitl_dislikes": len(hated_items) + len(skipped_items),
            "hitl_song_approvals": len(approved_song_events),
            "hitl_redo_lessons": len(redo_directives),
        },
        "winning_pocket": {
            "bpm_p20": p25_bpm,
            "bpm_median": median_bpm,
            "bpm_p80": p75_bpm,
            "top_minor_keys": top_keys,
            "top_approved_genres": top_genres,
        },
        "published_albums": [
            {"album": r["album"], "genre": r["genre"], "track_count": r["track_count"]}
            for r in published_releases[-14:]
        ],
        "witchhouse_exemplars": [
            {
                "title": w["title"],
                "genre": w["genre"],
                "bpm": w["bpm"],
                "key": w["key"],
            }
            for w in (witchhouse_winners[:6] + witchhouse_winners[-6:])[:10]
        ],
        "hitl_signals": {
            "loved_themes": [
                {"album": x.get("album", ""), "subgenre": x.get("subgenre", ""), "theme": str(x.get("theme", ""))[:130]}
                for x in loved_items[-8:]
            ],
            "selected_themes": [
                {"album": x.get("album", ""), "subgenre": x.get("subgenre", ""), "theme": str(x.get("theme", ""))[:130]}
                for x in selected_items[-8:]
            ],
            "hated_themes": [
                {"album": x.get("album", ""), "subgenre": x.get("subgenre", ""), "theme": str(x.get("theme", ""))[:110]}
                for x in hated_items[-8:]
            ],
            "skipped_subgenres": list(
                dict.fromkeys(str(x.get("subgenre", "")) for x in skipped_items[-12:] if x.get("subgenre"))
            )[:8],
            "rejected_subgenres": tp.get("rejected_subgenres", [])[-10:],
            "redo_directives": redo_directives[-10:],
            "user_notes": [str(n.get("note", n)) if isinstance(n, dict) else str(n) for n in tp.get("notes", [])[-8:]],
        },
        "drift_diagnostics": drift_diagnostics,
        "vocal_policy": load_vocal_policy(prof, data_root=data_root),
    }


def _call_venice_research_llm(system_prompt: str, user_prompt: str, max_tokens: int = 1800) -> Optional[str]:
    """Governed frontier Venice LLM call (`llm.research`) for pre-composition research."""
    api_key = os.environ.get("VENICE_API_KEY", "").strip()
    if not api_key:
        return None

    chain = ["claude-sonnet-5-5", "grok-4-7", "deepseek-v4-pro", "z-ai-glm-5-3", "qwen-3-8-max"]
    if _mr is not None:
        try:
            reg_chain = _mr.get_role_chain("llm.research", chain)
            if reg_chain:
                chain = reg_chain
        except Exception:
            pass

    for model_id in chain[:3]:
        v_params: Dict[str, Any] = {"include_venice_system_prompt": False, "strip_thinking_response": True}
        if _mr is not None:
            try:
                v_params = _mr.build_venice_parameters(model_id, role="llm.research", disable_thinking=False)
                v_params["include_venice_system_prompt"] = False
                v_params["strip_thinking_response"] = True
            except Exception:
                pass

        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.45,
            "max_tokens": max_tokens,
            "venice_parameters": v_params,
        }
        api_base = os.environ.get("VENICE_API_BASE", "https://api.venice.ai/api/v1").rstrip("/")
        req = urllib.request.Request(
            f"{api_base}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Hermes-Music-CatalogResearch/2.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=65) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            msg_obj = (body.get("choices") or [{}])[0].get("message", {}) or {}
            content = str(msg_obj.get("content") or msg_obj.get("reasoning_content") or "").strip()
            content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
            if len(content) >= 60:
                return content
        except Exception:
            continue
    return None


# ── Pass 1: Initial Proposal Research (`propose_albums.py`) ──────────────────

def run_initial_proposal_research(
    seed_themes: Optional[List[str]] = None,
    refine_direction: Optional[str] = None,
    data_root: Optional[str] = None,
    use_llm: bool = True,
) -> Dict[str, Any]:
    """
    Run Initial Research before generating 5 album proposals, synthesizing the cumulative
    sum of all previous songs, published albums, and human-in-the-loop feedback.
    """
    digest = build_cumulative_catalog_digest(data_root=data_root)
    totals = digest["totals"]
    pocket = digest["winning_pocket"]
    hitl = digest["hitl_signals"]
    vocal_pol = digest["vocal_policy"]

    pub_names = [p["album"] for p in digest["published_albums"][-8:] if p.get("album")]
    exemplar_str = ", ".join(
        f"{e['title']} ({e['genre']}, {e['bpm']} BPM {e['key']})"
        for e in digest["witchhouse_exemplars"][:6]
        if e.get("title")
    ) or "GHOST CIRCUIT (155 BPM Dm), NEON WRAITH (152 BPM Am), 3AM OVERRIDE (155 BPM Fm), TITAN-TRENCH"

    loved_str = "; ".join(
        f"{x['album']} [{x['subgenre']}]" for x in (hitl["loved_themes"] + hitl["selected_themes"])[-6:] if x.get("album")
    ) or "TITAN-TRENCH [industrial witch house], KATANA-PROTOCOL, ACID REFLEX"

    avoid_str = "; ".join(
        [f"{x['album']} [{x['subgenre']}]" for x in hitl["hated_themes"][-4:] if x.get("album")]
        + [f"skipped:{s}" for s in hitl["skipped_subgenres"][:4]]
        + list(hitl["redo_directives"][-4:])
    ) or "generic upbeat trap; choir-heavy vocal leads across multiple tracks; off-vibe clean melodic EDM"

    deterministic_synthesis = (
        f"CUMULATIVE CATALOG & HITL INITIAL RESEARCH ({totals['catalog_songs']} prior songs, "
        f"{totals['published_releases']} SoundCloud-published releases, {totals['tier_a_approved_songs']} Tier-A approved tracks):\n"
        f"1. PROVEN WITCH-HOUSE BASS POCKET: Top human-approved VØIDRIDE tracks cluster around "
        f"{pocket['bpm_p20']}–{pocket['bpm_p80']} BPM (median {pocket['bpm_median']} BPM) in minor keys "
        f"{', '.join(pocket['top_minor_keys'][:4])}. Anchor exemplars: {exemplar_str}.\n"
        f"2. PUBLISHED & LOVED HUMAN SIGNALS: Build on the sonic gravity of {', '.join(pub_names[-6:]) or loved_str} "
        f"(loved/selected: {loved_str}).\n"
        f"3. DRIFT CORRECTION — RESTORE WITCH-HOUSE BASS VIBE: {' '.join(digest['drift_diagnostics'])} "
        f"Every proposed album MUST fuse authentic Witch-House synthesis (detuned Hoover/supersaw leads, occult tape-warped "
        f"minor synth strings, dragged half-time gated ritual snares) with heavy West Coast / California 808 portamento sub-bass and Reese undertows.\n"
        f"4. HUMAN-IN-THE-LOOP AVOIDANCE & VOCAL CAP: Strictly avoid [{avoid_str}]. "
        f"Enforce `max_vocal_tracks_per_album = {vocal_pol['max_vocal_tracks_per_album']}`: proposals and briefs MUST be "
        f"synth-and-bass-driven instrumentals (NEVER choir-led or vocal-chop-driven; at most 1 track per album may carry "
        f"minimal recessed wordless breath texture, while 4–5 tracks are 100% pure instrumental)."
    )

    llm_notes = ""
    if use_llm:
        sys_p = (
            "You are the Principal A&R & Sound-Architecture Researcher for VØIDRIDE (dark Witch-House Bass Music fused with "
            "heavy West Coast / California 808 glides). Conduct deep pre-composition research synthesizing the artist's cumulative "
            "song catalog, human-in-the-loop approvals/redos, and exact listener intent. "
            "Enforce three non-negotiable laws: (1) anchor every concept in authentic Witch-House synthesis + dominant gliding "
            "808/Reese low-end matching what the listener actually expects to hear; (2) prevent repetitive formulaic loops by demanding "
            "distinct rhythmic pockets, lead synth timbres, and dynamic progressive song forms across chapters; and (3) minimize "
            "vocals strictly (0 foreground vocals; <= 1 track per album may carry a distant wordless breath pad only; >= 4/5 tracks "
            "100% pure synth & bass instrumental). Target ~260-340 words of high-density actionable creative architecture."
        )
        usr_p = (
            f"{deterministic_synthesis}\n"
            f"Seed themes: {seed_themes or 'open nocturnal exploration'}\n"
            f"Refinement direction / listener intent: {refine_direction or 'none'}\n\n"
            "Provide concise, deeply researched directives covering: (1) Exact listener-intent translation into sonic world "
            "expectations, (2) Cohesive album sonic glue (shared 808/Reese/FX palette) paired with anti-repetition rules so all "
            "5 tracks feel distinct in pocket and timbre, (3) Recommended world-matched extra solo instruments/samples, and "
            "(4) Mistakes that caused prior tracks to feel generic or repetitive and how to eliminate them."
        )
        llm_notes = _call_venice_research_llm(sys_p, usr_p, max_tokens=1400) or ""
        if llm_notes:
            llm_notes = scrub_vocal_terms_from_prompt(llm_notes, allow_vocal_texture=False)

    prompt_context = deterministic_synthesis
    if llm_notes:
        prompt_context += f"\n5. A&R ITERATION STRATEGY:\n{llm_notes}"

    result = {
        "stage": "initial_proposal_research",
        "generated_at": digest["generated_at"],
        "digest": digest,
        "deterministic_synthesis": deterministic_synthesis,
        "llm_notes": llm_notes,
        "prompt_context": prompt_context,
    }

    try:
        root = resolve_data_root(data_root)
        out_path = root / "music" / "proposals" / "latest_catalog_research.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:
        pass

    return result


# ── Pass 2: Main Production Research (`produce-album.py` & `master-producer.py`) ─

def run_main_production_research(
    album_name: str,
    album_theme: str,
    cover_visual: str = "",
    track_names: Optional[List[str]] = None,
    root_key: str = "Cm",
    target_bpm: int = 138,
    max_vocal_tracks: int = 1,
    data_root: Optional[str] = None,
    save_path: Optional[str] = None,
    use_llm: bool = True,
) -> Dict[str, Any]:
    """
    Run Main Production Research when album/track production starts, turning the cumulative
    sum of previous winning songs + HITL redo lessons + Witch-House Bass sound design into
    concrete stem-level directives for the Showrunner and Creative Director.
    """
    digest = build_cumulative_catalog_digest(data_root=data_root)
    totals = digest["totals"]
    pocket = digest["winning_pocket"]
    hitl = digest["hitl_signals"]
    cap = max(0, min(1, int(max_vocal_tracks)))

    # Select closest winning witch-house exemplars by BPM/key proximity
    exemplars = digest.get("witchhouse_exemplars", [])
    scored_ex = sorted(
        exemplars,
        key=lambda e: (
            0 if e.get("key") == root_key else 1,
            abs(int(e.get("bpm") or target_bpm) - int(target_bpm)),
        ),
    )
    closest_refs = ", ".join(
        f"{e['title']} ({e.get('bpm') or target_bpm} BPM {e.get('key') or root_key})"
        for e in scored_ex[:4]
        if e.get("title")
    ) or f"GHOST CIRCUIT (155 BPM Dm), NEON WRAITH (152 BPM Am), 3AM OVERRIDE (155 BPM Fm)"

    redo_guardrails = "; ".join(hitl.get("redo_directives", [])[-5:]) or (
        "Keep 808 sub-bass dominant from Drop 1; eliminate AI choir/vocal-chop hallucinations; maintain crisp 4-tier stem separation"
    )

    vocal_plan_line = (
        "ALL 5 tracks locked to 100% pure synth & bass instrumentals (0 vocal tracks; Demucs vocal stem suppressed to 0.06x)."
        if cap == 0
        else (
            "Tracks 1, 2, 4, 5 MUST be 100% pure synth & bass instrumentals (zero vocals/choir/chops; Demucs vocal stem suppressed to 0.06x). "
            "At most 1 track (Track 3 centerpiece ONLY, if chosen) may weave a barely-audible, wordless, low-passed ghostly breath pad "
            "(<= 0.28x wet reverb texture, NEVER a foreground vocal instrument)."
        )
    )

    inst_palette = recommend_world_instrumentation_and_samples(album_theme, cover_visual=cover_visual)
    inst_list_str = ", ".join(inst_palette["extra_instruments"])
    samp_list_str = ", ".join(inst_palette["custom_samples"])

    blueprint = (
        f"MAIN PRODUCTION RESEARCH BLUEPRINT — {album_name} ({target_bpm} BPM, {root_key}):\n"
        f"• Cumulative Catalog Grounding: Informed by {totals['catalog_songs']} prior VØIDRIDE tracks & "
        f"{totals['published_releases']} published releases (closest winning references: {closest_refs}; "
        f"catalog sweet-spot {pocket['bpm_p20']}–{pocket['bpm_p80']} BPM).\n"
        f"• Witch-House Bass Sound Design: Fuse predatory West Coast 808 sub-bass slides (32–65 Hz fundamental, 80–120 ms pitch portamento) "
        f"and coiling detuned Reese bass (75–175 Hz) with authentic Witch-House synthesis — detuned analog Hoover & supersaw leads, "
        f"tape-warped dark minor synth strings, cold haunted FM plucks, dragged half-time ritual snares with cavernous gated plate reverb, "
        f"and velvet-smooth filtered dark transitions.\n"
        f"• Compositional Instrument Cohesion — ZERO Random Instruments (World: {inst_palette['world_archetype']}): "
        f"Lock the entire album to ONE disciplined 3-voice core ensemble composed TOGETHER inside `01_main.wav` (`elevenlabs-music`) "
        f"over an explicit recurring 4-bar minor harmonic cadence (1: 808/Reese + drums, 2: ONE primary synth lead timbre per chapter, "
        f"3: ONE cohesive world instrument baked directly into `main_prompt` — NEVER throw 5+ unrelated instruments into one track). "
        f"Keep `02_texture` (`stable-audio-25`) strictly as a static root-and-fifth sustained dark pad drone (NO competing chord changes). "
        f"Limit external unconditioned `extra_instrument` (`stable-audio-25`) to AT MOST 2/5 tracks as slow sustained root-fifth long-tone swells "
        f"[{inst_list_str}] in contrasting Breakdown/Outro pockets (`{inst_palette['default_placement']}`, Drop 1 muted 0.00 — NEVER busy arpeggios or rapid sequences!). "
        f"Limit world-matched `custom_sample` (`elevenlabs-sound-effects-v2`) to AT MOST 2/5 tracks [{samp_list_str}] on clean structural turnarounds only.\n"
        f"• Studio DAW Enhancement ({inst_palette['daw_focus']}): Discrete stems (`07_extra_instrument`, `08_custom_sample`) are processed inside DAWAGENT with native Calf/x42/LSP LV2 chains.\n"
        f"• HITL Quality Guardrails (from human review & redo history): {redo_guardrails}.\n"
        f"• Strict Vocal Minimization (`max_vocal_tracks={cap}`): {vocal_plan_line}\n"
        f"• Dynamic Stem Space & Natural Ending: Engineer clear spectral/level contrast across all 4 stem tiers and end every track "
        f"with a natural 8-bar nocturnal fade-out where drums recede before sub-bass and dark synth tails decay smoothly."
    )

    llm_production_notes = ""
    if use_llm:
        sys_p = (
            "You are the Lead Witch-House Bass Sound Architect & Pre-Composition Researcher for VØIDRIDE. "
            "Before any stem is written, perform thorough pre-composition research uniting: (a) what the listener intends and expects "
            "to hear from the album concept, cover visual, track titles, and any `[USER REVISION]`, (b) VØIDRIDE's cumulative catalog "
            "sound & HITL redo lessons, and (c) multi-stem engineering (`elevenlabs-music` main + `stable-audio-25` dark beds / solo "
            "extra instruments + `elevenlabs-sound-effects-v2` bespoke world samples). Strictly forbid choir/vocal-chop leads (4+/5 "
            "tracks 100% pure synth & bass instrumental; <= 1 track recessed wordless breath pad only). Design both cohesive shared "
            "album sonic glue AND clear anti-repetition differentiation across chapters and internal bar sections (NO 4-bar static loops, "
            "NO identical drum grooves or filler clichés). Target ~340-440 words."
        )
        usr_p = (
            f"{blueprint}\n"
            f"Album Theme & Listener Intent: {album_theme}\n"
            f"Cover Visual World: {cover_visual[:400]}\n"
            f"Tracks: {track_names or []}\n\n"
            "Synthesize an executable Pre-Composition Blueprint covering ALL FOUR areas:\n"
            "1. LISTENER INTENT & COHESIVE SONIC GLUE: Translate the album premise, visual world, title semantics, and any [USER REVISION] "
            "into exact shared 808 slide physics, Reese growl tone, witch-house lead/pad family, and nocturnal atmosphere.\n"
            "2. ANTI-REPETITION CHAPTER CONTRAST (TRACKS 1-5): Assign each track a distinct rhythmic pocket, bass articulation, lead timbre, "
            "and dynamic energy focus while remaining unmistakably inside the same album world.\n"
            "3. INTRA-TRACK PROGRESSIVE STRUCTURE: Specify how each track evolves every 8-16 bars (intro tension -> Drop 1 groove -> "
            "bar-8/16 drum/bass switchup -> contrasting breakdown with counter-melody -> Drop 2 evolved hook/harmonization -> 8-bar fade).\n"
            "4. EXTRA INSTRUMENT & SAMPLE WEAVING: Specify which chapters best use solo extra instruments and world samples in breakdowns/Drop 2/turnarounds."
        )
        llm_production_notes = _call_venice_research_llm(sys_p, usr_p, max_tokens=1800) or ""
        if llm_production_notes:
            llm_production_notes = scrub_vocal_terms_from_prompt(llm_production_notes, allow_vocal_texture=False)

    full_context = blueprint
    if llm_production_notes:
        full_context += f"\n• Sound-Design Research Synthesis:\n{llm_production_notes}"

    result = {
        "stage": "main_production_research",
        "album": album_name,
        "root_key": root_key,
        "target_bpm": target_bpm,
        "max_vocal_tracks": cap,
        "generated_at": digest["generated_at"],
        "totals": totals,
        "closest_witchhouse_exemplars": scored_ex[:4],
        "hitl_redo_guardrails": hitl.get("redo_directives", [])[-6:],
        "instrumentation_palette": inst_palette,
        "blueprint": blueprint,
        "llm_production_notes": llm_production_notes,
        "prompt_context": full_context,
    }

    if save_path:
        try:
            sp = Path(save_path)
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except Exception:
            pass

    return result
