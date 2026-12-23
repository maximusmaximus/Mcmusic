#!/usr/bin/env python3
"""
produce-album.py — Produce varied album tracks with batch delivery + batch tracking.

Telegram flow:
  1. One message: "Generating N tracks..."
  2. Updates that message with track progress
  3. All audio files sent at the end as a batch
  4. Final message: tracklist + total cost

Batch tracking:
  Saves production batch to profile catalog:
    profiles/<slug>/batches/<batch_id>.json

Usage:
    python3 produce-album.py --brief "McNightrideTM" --tracks 5
    python3 produce-album.py --brief "dark EP" --tracks 5 --duration 180 --vocals-pct 20
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PRODUCER = os.path.join(SCRIPT_DIR, "master-producer.py")
PROFILES_DIR = os.environ.get("HERMES_HOME", "/opt/data") + "/music/profiles"

for _sd in [os.path.abspath(os.path.join(SCRIPT_DIR, "..", "..", "..", "..", "scripts")), "/opt/data/scripts"]:
    if os.path.isdir(_sd) and _sd not in sys.path:
        sys.path.insert(0, _sd)
try:
    import catalog_research as _cr
except ImportError:
    _cr = None


def log(msg):
    print(f"[produce-album] {msg}", flush=True)


# ─── Telegram ───────────────────────────────────────────────────────────

_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


def _auto_detect_chat_id():
    global _CHAT_ID
    if _CHAT_ID:
        return
    sessions_path = os.path.join(
        os.environ.get("HERMES_HOME", "/opt/data"), "sessions", "sessions.json"
    )
    try:
        with open(sessions_path, "r") as f:
            sessions = json.load(f)
        latest = None
        for key, sess in sessions.items():
            if "telegram" in key:
                origin = sess.get("origin", {})
                chat_id = origin.get("chat_id")
                if chat_id:
                    updated = sess.get("updated_at", "")
                    if not latest or updated > latest[0]:
                        latest = (updated, chat_id)
        if latest:
            _CHAT_ID = str(latest[1])
    except Exception:
        pass


def tg_send(text):
    if not _BOT_TOKEN or not _CHAT_ID:
        return None
    try:
        payload = json.dumps({"chat_id": _CHAT_ID, "text": text, "parse_mode": "Markdown"}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{_BOT_TOKEN}/sendMessage",
            data=payload, headers={"Content-Type": "application/json"},
        )
        resp = urllib.request.urlopen(req, timeout=15)
        return json.loads(resp.read()).get("result", {}).get("message_id")
    except Exception:
        return None


def tg_edit(msg_id, text):
    if not _BOT_TOKEN or not _CHAT_ID or not msg_id:
        return
    try:
        payload = json.dumps({
            "chat_id": _CHAT_ID, "message_id": msg_id,
            "text": text, "parse_mode": "Markdown",
        }).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{_BOT_TOKEN}/editMessageText",
            data=payload, headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=15)
    except Exception:
        pass


def tg_send_audio(file_path, title="", performer=""):
    if not _BOT_TOKEN or not _CHAT_ID:
        return False
    if not os.path.isfile(file_path):
        return False
    try:
        boundary = "----HermesAlbum"
        body = bytearray()
        for name, val in [("chat_id", _CHAT_ID), ("title", title), ("performer", performer)]:
            body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n".encode())
        fname = os.path.basename(file_path)
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"{fname}\"\r\nContent-Type: audio/mpeg\r\n\r\n".encode())
        with open(file_path, "rb") as f:
            body.extend(f.read())
        body.extend(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{_BOT_TOKEN}/sendAudio",
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        resp = urllib.request.urlopen(req, timeout=120)
        return json.loads(resp.read()).get("ok", False)
    except Exception as e:
        log(f"  ⚠️ Audio send failed: {e}")
        return False


# ─── Variation templates ────────────────────────────────────────────────

VARIATION_TEMPLATES = [
    {"direction": "heavy california bass opener",
     "rules": ["Massive California 808 sub-bass with aggressive pitch glide curves and lowrider low-end saturation",
               "Punchy acoustic-sampled transient kick drum with sharp attack and sidechain ducking",
               "Crisp snap snares with wide stereo throws and rolling West Coast syncopated bounce",
               "Hyperspatial 3D soundstage with holographic delay throws and centered mono sub authority"]},
    {"direction": "melodic nightride west coast groove",
     "rules": ["Melancholic detuned analog brass and minor-pentatonic sine plucks leading the melody",
               "Sliding California 808 sub-bass groove with syncopated rhythmic bounce",
               "Atmospheric nocturnal cruising aura with stereo haas reverb throws and wide spectral pads",
               "Smooth buildup descending into a heavy, resonant West Coast sub drop"]},
    {"direction": "west coast bounce & hyperspatial synth lead",
     "rules": ["Syncopated West Coast bounce rhythm with rolling triplet hi-hats and snapping claps",
               "Lead detuned synth melody over deep reese and 808 bass foundations",
               "Punchy transient kick drum driving the dynamic groove",
               "Wide binaural hyperspatial imaging on ambient textures and delays"]},
    {"direction": "tempo shift california nightride banger",
     "rules": ["Different BPM (tempo shift ±10-15 BPM) exploring faster or slower nightride cruising energy",
               "Tension-building filtered buildup with rising nocturnal pads, sub swells, and spatial risers",
               "Devastating drop with elongated California 808 glide slides and hard transient slap",
               "Dynamic contrast between atmospheric verse and crushing drop"]},
    {"direction": "atmospheric hyperspatial nightride closer",
     "rules": ["Cinematic nocturnal atmosphere with haunting spectral witch house pads and 3D spatial field",
               "Deep melodic minor chord progressions on detuned analog synths",
               "Heavy sustained California sub-bass foundation with expressive pitch portamento",
               "Smooth evolving soundscape building to a final thundering sub-bass climax"]},
    {"direction": "experimental nightride bass wildcard",
     "rules": ["Unexpected sonic textures layered with dominant California sub-bass slides",
               "Detuned sine plucks and chopped vocal textures in wide stereo delay space",
               "Bass drops that hit with punchy acoustic transient definition",
               "Menacing, hypnotic nocturnal cruising aura with hyperspatial depth"]},
    {"direction": "sub-heavy california melodic groove",
     "rules": ["Deep sub-bass frequencies commanding the low end (40-55Hz fundamental)",
               "Melodic synth hooks playing dark, silky minor-pentatonic lines",
               "Crisp snap snares and tight syncopated West Coast percussion groove",
               "Uncompromised volume balance — hard-hitting yet silky, controlled, and expansive"]},
]


def load_active_profile():
    active_file = os.path.join(PROFILES_DIR, ".active")
    if not os.path.isfile(active_file):
        return None, None
    try:
        with open(active_file) as f:
            slug = f.read().strip()
        with open(os.path.join(PROFILES_DIR, slug, "profile.json")) as f:
            return json.load(f), slug
    except Exception:
        return None, None


def save_batch(slug, batch_data):
    """Save production batch to profile's batches directory."""
    batches_dir = os.path.join(PROFILES_DIR, slug, "batches")
    os.makedirs(batches_dir, exist_ok=True)
    batch_id = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    batch_path = os.path.join(batches_dir, f"{batch_id}.json")
    with open(batch_path, "w") as f:
        json.dump(batch_data, f, indent=2)
    log(f"  📁 Batch saved: batches/{batch_id}.json")
    return batch_path


def interpret_track_from_cover_and_theme(album_name, album_theme, cover_visual, track_title, track_num, total_tracks, sonic_dna=None):
    """
    Derive a bespoke musical interpretation of a song from:
      1. The Album Cover Art (lighting, materials, motifs, setting)
      2. The Album Theme & Sonic DNA (subgenre, tempo, key, mood)
      3. The Track Title (the song's distinct narrative hook)
    Uses Venice AI (kimi-k3 with fallback to llama-3.3-70b) and rich deterministic fallbacks.
    """
    api_key = os.environ.get("VENICE_API_KEY", "")

    # Domain fallbacks tailored for BASEMENT BAY
    base_fallbacks = {
        "TILE FEVER": {
            "direction": "Subterranean wet tile reverb and feverish syncopated 808 slides with sterile high-frequency medical clicks",
            "rules": [
                "Massive 808 sub-bass with aggressive pitch glide curves sliding between Eb1 and Bb0",
                "Sterile transient snap snares with cold ceramic plate reverb reflections matching hospital basement tiles",
                "Detuned minor sine plucks creating a dizzying, feverish medical melody in Eb minor",
                "Foley layer of flickering fluorescent tube voltage hum and hydraulic ambulance idling",
                "Dynamic contrast between claustrophobic verse and wide stereo sub drops"
            ],
            "bpm": 132,
            "key": "Ebm",
            "stems": {
                "main": "Clinical witch house trap, 132 BPM, Eb minor. Hypnotic sterile dread. Glazed tile reverberation, aggressive West Coast 808 sub-bass slides, punchy acoustic transient kicks, crisp snap snares with cold gated reflections. Detuned sine plucks, high-voltage fluorescent buzz, reese undertones, menacing nocturnal cruising groove.",
                "texture": "Cold ceramic tile acoustic space, subtle fluorescent light hum, distant echoing hospital basement drone, 132 BPM, key of Eb minor, dark ambient pad.",
                "accent": "Sterile medical snap click into heavy subterranean sub drop impact with metallic tile ring, crisp transient."
            }
        },
        "CYAN DRIP": {
            "direction": "Gated cyan neon synth bleeds and hypnotic dripping foley percussion echoing across cold concrete",
            "rules": [
                "Deep sliding West Coast 808 sub-bass with rounded saturation and long decay",
                "Hypnotic foley percussion incorporating rhythmic water drips echoing in an underground bay",
                "Cyan-lit analog synthesizer stabs with stereo chorus and haas delay bleed",
                "Subtle pitch-dropped vocal breath textures echoing across the wet floor",
                "Silky nocturnal groove balancing cold precision with heavy low-end authority"
            ],
            "bpm": 130,
            "key": "Ebm",
            "stems": {
                "main": "Neon-noir medical phonk, 130 BPM, Eb minor. Cyan tube light aesthetic. Subterranean water drips echoing off wet concrete, deep sliding West Coast 808 bass, punchy tight kicks, syncopated trap hi-hats. Gated cyan synth stabs, detuned sine plucks, sterile hypnotic atmosphere.",
                "texture": "Rhythmic water drips echoing on wet concrete in an underground garage, faint cyan neon electrical buzz, dark spacious pad in Eb minor, 130 BPM.",
                "accent": "Single resonant cyan water drop falling on concrete with long sterile reverb tail and sub sweep."
            }
        },
        "VENT STEAM": {
            "direction": "Pressurized industrial exhaust, filtered white noise steam sweeps, and thundering sub-bass impacts",
            "rules": [
                "Devastating 808 sub drops hitting at 45Hz with long portamento glide releases",
                "Percussive white-noise bursts and pressurized steam hiss used as syncopated risers",
                "Haunting spectral witch house pads evoking cold mist rolling across concrete",
                "Heavy acoustic transient kicks sidechained aggressively to the sub-bass",
                "Menacing, relentless industrial cruising energy with sudden pressure drop mutes"
            ],
            "bpm": 134,
            "key": "Ebm",
            "stems": {
                "main": "Dark nightride trap and industrial witch house, 134 BPM, Eb minor. Heavy steam pouring from underground vents. Devastating West Coast 808 sub-bass slides, punchy transient kicks, crisp snap snares. White noise steam hiss risers, spectral cold pads, reese bass growl, atmospheric pressure releases.",
                "texture": "Continuous atmospheric steam hiss escaping industrial pipe vents, deep low-frequency ventilation rumble, Eb minor nocturnal drone, 134 BPM.",
                "accent": "High-pressure steam release burst with metallic pipe valve clank and sudden stereo sub drop impact."
            }
        },
        "CODE BLUE": {
            "direction": "Urgent cardiac telemetry arpeggios, defibrillator sub-drop surge, and cold clinical emergency pulse",
            "rules": [
                "Rapid cardiac monitor telemetry beeps integrated directly into syncopated percussion",
                "High-energy half-time trap bounce driven by punchy transient kicks and crisp snap snares",
                "Aggressive sliding 808 sub-bass with sudden defibrillator style transient charge-up sweeps",
                "Urgent detuned arpeggiated synths cutting through dense witch house reverb haze",
                "Tension-building filtered builds exploding into crushing, high-octane sub drops"
            ],
            "bpm": 136,
            "key": "Ebm",
            "stems": {
                "main": "High-intensity clinical medical phonk and nightride trap, 136 BPM, Eb minor. Heart-monitor telemetry blips as syncopated percussion, defibrillator sub-bass charge sweeps, aggressive sliding 808s, punchy transient acoustic kicks, urgent detuned arpeggios, sterile emergency dread.",
                "texture": "Rhythmic hospital telemetry heart monitor blips, soft sterile ventilation hum, tense low Eb minor drone, 136 BPM.",
                "accent": "Defibrillator charge-up riser into flatline tone and massive crushing 808 bass impact."
            }
        },
        "QUIET SIREN": {
            "direction": "Distant pitched-down emergency wails filtered through concrete, doppler synths, and haunting spectral outro",
            "rules": [
                "Distant, pitched-down emergency siren harmonics filtered through subterranean concrete walls",
                "Hypnotic half-speed nightride cruiser groove with deep 808 sub portamento",
                "Ethereal witch house choral pads and detuned analog strings dissolving into mist",
                "Razor-sharp katana transient texture echoing in the breakdown",
                "Expansive, lingering outro fading into cold nocturnal silence and pale moonlight"
            ],
            "bpm": 128,
            "key": "Ebm",
            "stems": {
                "main": "Cinematic nightride witch house trap, 128 BPM, Eb minor. Distant pitched-down emergency siren echoes filtered through hospital basement concrete, slow devastating 808 sub-bass slides, punchy kicks, ethereal spectral choir pads, razor transient accents, melancholic nocturnal closure.",
                "texture": "Distant muffled emergency siren echoing from above ground through thick concrete, soft rain and mist on metal, Eb minor pad, 128 BPM.",
                "accent": "Razor-sharp metallic katana draw resonance transitioning into a deep sub-bass fade and filtered siren doppler."
            }
        }
    }

    norm_title = track_title.strip().upper()
    fallback = base_fallbacks.get(norm_title)
    cohesive_grid = derive_cohesive_album_grid(album_theme, max(total_tracks, track_num), sonic_dna=sonic_dna)
    slot_spec = cohesive_grid[(track_num - 1) % len(cohesive_grid)]
    fb_bpm = slot_spec["bpm"]
    fb_key = slot_spec["key"]
    fb_subgenre = slot_spec["subgenre"]
    if not fallback:
        fallback = {
            "direction": (
                f"{slot_spec['chapter']} — {fb_subgenre} translating '{track_title}' "
                f"into relentless Witch-House Bass synthesis, California 808 sub-bass glides, predatory Reese undertows, "
                f"and detuned analog Hoover/supersaw & tape-warped minor synth motifs ({fb_bpm} BPM, {fb_key})"
            ),
            "rules": [
                f"Rule 1: Continuous California 808 sub-bass dominance ({fb_bpm} BPM, {fb_key}) with slow predatory pitch portamento glides and coiling Reese bass undertow",
                "Rule 2: Punchy acoustic-sampled transient kicks, dragged half-time ritual snares thrown wide into cavernous gated plate reverb, and rolling syncopated hi-hats",
                "Rule 3: Detuned analog Hoover & supersaw witch-house leads, tape-warped dark minor synth strings, and haunted cold FM bell / sine plucks",
                "Rule 4: Pure synth and bass instrumental focus — strictly NO foreground vocals, NO choir leads, and NO vocal chops",
                f"Rule 5: Smooth psychological buildup dropping early into full-force Witch-House Bass weight embodying '{track_title}' — zero silence drops, natural gradual fade-out"
            ],
            "bpm": fb_bpm,
            "key": fb_key,
            "stems": {
                "main": (
                    f"{fb_subgenre}, {fb_bpm} BPM, {fb_key}. "
                    f"Dark Witch-House Bass Music fused with California bass and heavy West Coast 808 sub-bass — massive continuous sub-bass dominance, "
                    f"gliding West Coast 808 slides with slow predatory pitch portamento, always centered and thundering. "
                    f"Punchy acoustic-sampled transient kicks, dragged half-time ritual snares thrown wide into cavernous gated plate reverb, rolling syncopated hi-hats. "
                    f"Detuned analog Hoover and supersaw witch-house synth leads, tape-warped dark minor synth strings, and haunted sine plucks trace occult motifs over predatory Reese bass growls "
                    f"with clear dynamic breathing space between the sub-bass, drums, foreground lead, and wide ambient synth layers. "
                    f"Hyperspatial 3D binaural delay throws surround the listener while the 808 stays dominant, concluding with a natural gradual nocturnal fade-out "
                    f"where percussion recedes and gliding sub-bass and dark synth reverb tails decay smoothly into silence. "
                    f"Pure synth and bass instrumental — strictly NO vocals, NO choir, NO singing, NO vocal chops. "
                    f"NO four-on-the-floor, NO EDM festival drops, NO cheerful G-funk, NO static loops, NO silence drops."
                ),
                "texture": (
                    f"Dark witch-house analog synth texture, {fb_bpm} BPM, {fb_key}: detuned Hoover and tape-warped minor synth pads, "
                    f"cold metallic reverb haze, subtle harmonic swells, strictly no vocals or choir, no drums."
                )[:445],
                "accent": (
                    f"Warm rounded sub-bass swell impact in {fb_key} ({fb_bpm} BPM): soft low-passed resonance "
                    f"with lush dark cavernous plate reverb tail, smooth attack, no harsh transients."
                )[:445],
                "riser": (
                    f"Silky dark cyber-noir filter sweep in {fb_key} ({fb_bpm} BPM): gradual spectral pitch-bend swell "
                    f"and warm reversed reverb wash with smooth high-end roll-off, no harsh noise or sudden cutoff."
                )[:445],
                "foley": (
                    f"Subtle low-passed nocturnal ambient texture for '{track_title}': soft distant rain-slicked highway "
                    f"wash, warm analog hum, and deep velvet stereo reverb reflections, smooth and understated."
                )[:445],
                "atmosphere": (
                    f"Deep sub-bass drone and cavernous witch house ambient wash in {fb_key} at {fb_bpm} BPM: "
                    f"distant nocturnal rain haze, stereo depth, warm analog darkness. No drums, no melody."
                )[:445],
                "spatial": (
                    f"Hyperspatial 3D audio layer, {fb_bpm} BPM, {fb_key}: wide binaural stereo panning sweeps, "
                    f"holographic ping-pong delay throws, ghostly spectral reflections orbiting the listener, no drums."
                )[:445]
            }
        }

    if not api_key:
        return fallback

    dna_str = json.dumps(sonic_dna, indent=2) if sonic_dna else "California West Coast nightride bass, witch house, dark nightride trap (122-144 BPM, Dm/Fm/Cm)"

    system_prompt = (
        "You are the Creative Director and Master Sound Designer for VØIDRIDE.\n"
        "Your task: Translate the visual album cover art and album theme into an auditory, "
        "compositional interpretation for the specific song title below while STRICTLY preserving the core VØIDRIDE sonic aesthetic.\n\n"
        f"ALBUM: {album_name}\n"
        f"ALBUM THEME & SONIC DNA: {album_theme}\n"
        f"VØIDRIDE SONIC DNA PROFILE: {dna_str}\n"
        f"COVER ART VISUAL SCENE: {cover_visual}\n"
        f"TRACK {track_num} OF {total_tracks} TITLE: {track_title}\n\n"
        "MANDATORY VØIDRIDE WITCH-HOUSE BASS & VOCAL MINIMIZATION GUARDRAILS (NEVER VIOLATE):\n"
        "1. EVERY track (including Track 1 Opener and Track 5 Closer) MUST be an authentic Witch-House Bass / heavy West Coast 808 track.\n"
        "2. BPM MUST be strictly between 122 and 148 BPM (NEVER drop below 120 BPM).\n"
        "3. KEY MUST be a dark minor key from: Dm, Fm, Cm, Ebm.\n"
        "4. CORE WITCH-HOUSE BASS INSTRUMENTS (REQUIRED): Dominant continuous California 808 sub-bass with predatory pitch portamento slides, coiling detuned Reese bass undertows, punchy acoustic-sampled transient kicks, dragged half-time ritual snares thrown wide into cavernous gated plate reverb, rolling syncopated hi-hats, detuned analog Hoover & supersaw witch-house leads, tape-warped dark minor synth strings, and haunted cold FM bell / sine plucks.\n"
        "5. STRICT VOCAL MINIMIZATION: Pure synth and bass instrumental architecture — NEVER write foreground vocals, NEVER write choir pads, NEVER write vocal chops or singing.\n"
        "6. FORBIDDEN TROPES (STRICT BAN):\n"
        "   - NEVER use organic/woodland foley (NO 'snapping twigs', NO 'creaking wooden beams', NO acoustic folk/rock percussion).\n"
        "   - NEVER interpret words like 'HELIUM', 'BLEED', 'COLD', or 'SILENCE' as weak, thin, deflating, or drumless audio (NO 'helium-thin whistles', NO 'deflating bass', NO 'airy drumless verses', NO 'slow-burn ambient closer').\n"
        "   - Track 1 and Track 5 MUST hit with the same heavy sub-bass authority and witch-house bass groove as Tracks 2, 3, and 4.\n"
        "7. SMOOTH SPECIAL EFFECTS & LAYERED DYNAMIC SPACE (CRITICAL FOR VØIDRIDE):\n"
        "   - Leave clear dynamic breathing room between frequency & level tiers so centered 808 sub, crisp percussion, foreground witch-house lead motif, and wide harmonic synth pads each sound distinct yet cohesive.\n"
        "   - Any special effects (`accent_prompt`, `riser_prompt`, `foley_prompt`, or transition FX in `main_prompt`) MUST be velvet-smooth, warm, low-pass filtered on the high end, and drenched in lush dark reverb with gradual fade-ins and long decaying tails — NEVER jarring, harsh, or abrupt.\n"
        "8. NATURAL FADE-OUT ENDING (MANDATORY ON ALL TRACKS): Every `main_prompt` MUST end with a natural gradual nocturnal fade-out over the final bars — percussion easing back while the 808 sub sustains a final slow portamento decay and witch-house synth/reverb tails dissolve smoothly into silence (never cut off abruptly).\n"
        "9. MAIN PROMPT FORMULA: `main_prompt` MUST begin with the genre, BPM, key, and the anchor phrase: 'Dark Witch-House Bass Music fused with California bass and heavy West Coast 808 sub-bass — massive continuous sub-bass dominance, gliding West Coast 808 slides with slow predatory pitch portamento...'\n\n"
        "Return ONLY a valid JSON object (no markdown fences, no commentary):\n"
        "{\n"
        '  "direction": "One-sentence summary of how this track translates the visual cover into VØIDRIDE Witch-House Bass",\n'
        '  "rules": [\n'
        '    "Rule 1: Continuous California 808 sub-bass and predatory pitch glide behavior with Reese undertow",\n'
        '    "Rule 2: Punchy transient kicks, dragged half-time ritual snares with cavernous gated reverb, and rolling syncopated hi-hats",\n'
        '    "Rule 3: Detuned analog Hoover & supersaw witch-house leads, tape-warped minor synth strings, and cold FM/sine plucks",\n'
        '    "Rule 4: Pure synth and bass instrumental architecture — strictly NO vocals, NO choir leads, NO vocal chops",\n'
        '    "Rule 5: Relentless nocturnal groove with seamless, non-jarring special effects and natural gradual fade-out"\n'
        '  ],\n'
        f'  "bpm": {fb_bpm},\n'
        f'  "key": "{fb_key}",\n'
        '  "main_prompt": "Comprehensive main prompt for elevenlabs-music (90-150 words) starting with genre, BPM, key, and Witch-House Bass + heavy West Coast 808 sub-bass",\n'
        '  "texture_prompt": "Prompt for stable-audio-25 (UNDER 450 CHARS) describing dark witch-house detuned analog Hoover & tape-warped synth pad bed with key and BPM (no vocals, no choir, no drums)",\n'
        '  "accent_prompt": "Prompt for elevenlabs-sound-effects-v2 (UNDER 450 CHARS) describing warm, rounded sub-bass swell impact with soft low-passed resonance and lush dark reverb tail (no harsh clicks)",\n'
        '  "riser_prompt": "Prompt for elevenlabs-sound-effects-v2 (UNDER 450 CHARS) describing silky pre-drop filter sweep with warm reverse reverb swell and gradual crescendo (no harsh noise or sudden cutoff)",\n'
        '  "foley_prompt": "Prompt for elevenlabs-sound-effects-v2 (UNDER 450 CHARS) describing a subtle, warm low-passed cyber-noir ambient wash inspired by the cover art scene (smooth and deeply recessed, no sharp clicks)",\n'
        '  "atmosphere_prompt": "Prompt for stable-audio-25 (UNDER 450 CHARS) describing deep cavernous sub-bass ambient drone and nocturnal rain haze in the track key and BPM (no drums)",\n'
        '  "spatial_prompt": "Prompt for stable-audio-25 (UNDER 450 CHARS) describing hyperspatial 3D audio layer, wide binaural stereo panning, and holographic delays with key and BPM"\n'
        "}"
    )

    _sr_chain = ["deepseek-v4-flash", "qwen-3-7-plus", "qwen-3-8-flash"]
    for _sd in [os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "scripts")), "/opt/data/scripts"]:
        if os.path.isdir(_sd) and _sd not in sys.path:
            sys.path.insert(0, _sd)
    try:
        import model_registry as _mr
        _sr_chain = _mr.get_role_chain("llm.showrunner", _sr_chain)
    except Exception:
        pass

    for model_name in _sr_chain:
        try:
            v_params = {"strip_thinking_response": True}
            if "qwen" in model_name:
                v_params["disable_thinking"] = True
            req_body = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"Generate cohesive dark VØIDRIDE nocturnal interpretation for Track {track_num}: '{track_title}' ({fb_subgenre}, {fb_bpm} BPM, {fb_key}) based on the cover art and album world."}
                ],
                "temperature": 0.55,
                "max_tokens": 2800,
                "venice_parameters": v_params,
            }
            payload = json.dumps(req_body).encode('utf-8')

            req = urllib.request.Request(
                "https://api.venice.ai/api/v1/chat/completions",
                data=payload,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                msg_obj = data.get("choices", [{}])[0].get("message", {}) or {}
                raw = (msg_obj.get("content") or msg_obj.get("reasoning_content") or "").strip()
                if "<think>" in raw:
                    raw = raw.split("</think>")[-1].strip()
                if "```" in raw:
                    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', raw, re.DOTALL)
                    if m:
                        raw = m.group(1)
                    else:
                        raw = re.sub(r'```(?:json)?\s*', '', raw)
                        raw = re.sub(r'\s*```', '', raw)

                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    # Brace-depth fallback extraction
                    parsed = None
                    depth = 0
                    start_pos = None
                    for pos, ch in enumerate(raw):
                        if ch == '{':
                            if depth == 0:
                                start_pos = pos
                            depth += 1
                        elif ch == '}':
                            depth -= 1
                            if depth == 0 and start_pos is not None:
                                try:
                                    cand = json.loads(raw[start_pos:pos + 1])
                                    if "direction" in cand or "main_prompt" in cand:
                                        parsed = cand
                                except json.JSONDecodeError:
                                    pass
                                start_pos = None
                    if not parsed:
                        raise ValueError("No valid JSON object in response")

                if parsed.get("direction") and parsed.get("rules") and len(parsed["rules"]) >= 3:
                    # Clamp BPM & key strictly into the album's cohesive VØIDRIDE cruising pocket
                    try:
                        raw_bpm = int(parsed.get("bpm", fb_bpm))
                    except Exception:
                        raw_bpm = fb_bpm
                    raw_bpm = max(slot_spec["bpm_min"], min(slot_spec["bpm_max"], raw_bpm))
                    parsed["bpm"] = raw_bpm
                    parsed["key"] = fb_key

                    stems = parsed.get("stems", {})
                    if not stems:
                        stems = {
                            "main": parsed.get("main_prompt", fallback["stems"]["main"]),
                            "texture": parsed.get("texture_prompt", fallback["stems"]["texture"]),
                            "accent": parsed.get("accent_prompt", fallback["stems"]["accent"]),
                            "riser": parsed.get("riser_prompt", fallback["stems"]["riser"]),
                            "foley": parsed.get("foley_prompt", fallback["stems"]["foley"]),
                            "atmosphere": parsed.get("atmosphere_prompt", fallback["stems"]["atmosphere"]),
                            "spatial": parsed.get("spatial_prompt", fallback["stems"]["spatial"])
                        }
                    else:
                        for k in ("main", "texture", "accent", "riser", "foley", "atmosphere", "spatial"):
                            if not stems.get(k):
                                stems[k] = parsed.get(f"{k}_prompt") or fallback["stems"][k]
                    stems["main"] = re.sub(r"\[\s*\d+:\d+[^\]]*\]\s*", "", stems.get("main", "")).strip()
                    # Ensure main prompt contains the mandatory California West Coast nightride bass anchor
                    if "california bass" not in stems.get("main", "").lower():
                        stems["main"] = (
                            f"{fb_subgenre}, {raw_bpm} BPM, {fb_key}. "
                            f"California bass and heavy West Coast bass mixed with melodic nightride vibes — "
                            f"massive continuous sub-bass dominance, gliding West Coast 808 slides with slow predatory pitch portamento. "
                            f"{stems.get('main', '')}"
                        )
                    if "fade" not in stems.get("main", "").lower() and "outro" not in stems.get("main", "").lower():
                        stems["main"] = stems["main"].rstrip(". ") + ". Concludes with a natural gradual nocturnal fade-out where percussion recedes and gliding sub-bass and spectral reverb tails decay smoothly into silence."
                    if _cr is not None:
                        stems["main"] = _cr.scrub_vocal_terms_from_prompt(stems.get("main", ""), allow_vocal_texture=False)
                        stems["texture"] = _cr.scrub_vocal_terms_from_prompt(stems.get("texture", ""), allow_vocal_texture=False)
                        stems["atmosphere"] = _cr.scrub_vocal_terms_from_prompt(stems.get("atmosphere", ""), allow_vocal_texture=False)
                    for k in ("texture", "accent", "riser", "foley", "atmosphere", "spatial"):
                        if len(stems.get(k, "")) > 450:
                            stems[k] = stems[k][:445]
                    parsed["stems"] = stems
                    return parsed
        except Exception as e:
            log(f"  ⚠️ Cover-to-song inference with {model_name} failed: {e}")
            continue

    return fallback


ADJACENT_MINOR_KEY = {
    "Cm": "Fm",
    "Fm": "Cm",
    "Dm": "Am",
    "Am": "Dm",
    "Gm": "Cm",
    "Ebm": "Bbm",
    "Bbm": "Fm",
    "F#m": "C#m",
    "C#m": "F#m",
    "Em": "Am",
    "Bm": "Em",
}

COHESIVE_CHAPTER_ROLES = [
    {
        "slot": 1,
        "chapter": "Nocturnal Ignition & Portal Entry",
        "groove": "sparse half-time snare crack with delayed triplet hat flurries and bar-8 sub turnarounds",
        "bass_style": "long slow 808 pitch-portamento glides locking a spacious sub foundation",
        "lead_timbre": "detuned analog Hoover sweep & tape-warped minor motif",
        "brief": "Immediate atmospheric pull into the album's physical world: eerie filtered opening escalating into a commanding Drop 1 with gliding California 808 sub-bass, dragged half-time ritual snares, a mid-track harmonic breakdown, and an evolved Drop 2 counter-lead (100% pure synth & bass instrumental)",
    },
    {
        "slot": 2,
        "chapter": "High-Beam Highway Propulsion",
        "groove": "driving syncopated double-time West Coast hi-hat pocket with crisp ghost rimshots and tom fills",
        "bass_style": "punchy short-decay 808 stabs alternating with snarling octave-sliding Reese bass",
        "lead_timbre": "cold jagged witch-house supersaw & muted low analog brass stab motif",
        "brief": "Relentless midnight freeway momentum with distinct rhythmic drive: punchy 808 kicks, bar-16 percussion switchups, stripped Reese-only bridge tension, and energized final drop (100% pure synth & bass instrumental)",
    },
    {
        "slot": 3,
        "chapter": "Subterranean Witch-House Immersion",
        "groove": "hypnotic swung boom-clap industrial pocket with deep gated cavern reverb tails",
        "bass_style": "sustained tectonic sub-bass pressure swelling underneath granular Reese distortion",
        "lead_timbre": "haunted bowed solo counter-melody & detuned tape-saturated minor strings (optional recessed wordless breath pad ONLY)",
        "brief": "Cavernous occult witch-house centerpiece: architectural negative space giving way to massive sub drops, expressive solo breakdown counter-melody, and evolved late-arriving harmonic layers (only track permitted minimal recessed breath texture)",
    },
    {
        "slot": 4,
        "chapter": "Shadow Corridor & Harmonic Shift",
        "groove": "broken syncopated noir step pocket with crisp rim clicks and spacious bar-end rests",
        "bass_style": "call-and-response pitch-bent California 808 slides around clean negative space",
        "lead_timbre": "cold glassy FM bell arpeggio & minor-pentatonic sine plucks in velvet noir air",
        "brief": "Late-night psychological tension in the Camelot-adjacent fifth minor key: distinct sparse groove contrast from Track 3, intricate breakdown call-and-response plucks, and swelling Drop 2 sub surge (100% pure synth & bass instrumental)",
    },
    {
        "slot": 5,
        "chapter": "Horizon Dissolve & Widescreen Nocturnal Finale",
        "groove": "expansive half-time widescreen anthem cadence tapering naturally over the final 8 bars",
        "bass_style": "full-spectrum sub-808 & wide chorus Reese resolution returning to root key",
        "lead_timbre": "widescreen sweeping analog supersaw & resonant tape strings resolving the album motif",
        "brief": "Widescreen nocturnal closer returning to the home minor key: builds through layered rhythmic variations, delivers a climactic harmonized final drop, and concludes with a graceful 8-bar percussion-first nocturnal fade-out (100% pure synth & bass instrumental)",
    },
]


def derive_cohesive_album_grid(album_theme, total_tracks=5, sonic_dna=None):
    """Derives a strictly cohesive harmonic, tempo, and subgenre blueprint for an entire VØIDRIDE EP.
    Guarantees:
      1. Unified album subgenre across all tracks.
      2. Harmonic unity: Tracks 1, 2, 3, 5 locked to the album's root minor key; Track 4 in its Camelot-adjacent fifth minor key (>=80% home key).
      3. Tight nocturnal cruising pocket: <= 10 BPM spread clamped inside the album's proposed BPM window.
    """
    theme_text = str(album_theme or "").strip()
    header_part = theme_text.split("\n---")[0].strip()

    first_clause = header_part.split(".")[0].strip() if header_part else ""
    if " - " in first_clause:
        first_clause = first_clause.split(" - ", 1)[1].strip()
    first_clause = re.sub(r"\b\d{2,3}(?:\s*[-–—]\s*\d{2,3})?\s*BPM\b", "", first_clause, flags=re.IGNORECASE).strip(" ,;-")
    default_subgenre = "dark nightride trap / witch house / hyperspatial California bass"
    album_subgenre = first_clause if len(first_clause) >= 6 else default_subgenre

    # Parse root minor key (default Cm or first preferred key from profile)
    pref_keys = (sonic_dna or {}).get("preferred_keys") or ["Cm", "Dm", "Fm", "Ebm"]
    root_key = pref_keys[0] if pref_keys else "Cm"
    key_match = re.search(r"\b(F#m|C#m|Ebm|Bbm|Cm|Dm|Fm|Am|Gm|Em|Bm)\b", header_part, flags=re.IGNORECASE)
    if key_match:
        raw_k = key_match.group(1)
        root_key = raw_k[0].upper() + raw_k[1:-1].lower() + "m"
        if "#" in raw_k:
            root_key = raw_k[0].upper() + "#m"
    adj_key = ADJACENT_MINOR_KEY.get(root_key, root_key)

    # Parse BPM pocket and enforce <= 10 BPM total album spread
    range_match = re.search(r"(\d{2,3})\s*[-–—]\s*(\d{2,3})\s*BPM", header_part, flags=re.IGNORECASE)
    single_match = re.search(r"(\d{2,3})\s*BPM", header_part, flags=re.IGNORECASE)
    if range_match:
        b1, b2 = sorted([int(range_match.group(1)), int(range_match.group(2))])
        lo = max(122, min(160, b1))
        hi = max(lo, min(162, b2))
        if hi - lo > 10:
            mid = (lo + hi) // 2
            lo = mid - 5
            hi = lo + 10
        elif hi == lo:
            lo = max(122, lo - 4)
            hi = min(162, lo + 8)
    elif single_match:
        center = max(124, min(158, int(single_match.group(1))))
        lo = max(122, center - 4)
        hi = min(162, center + 4)
    else:
        lo, hi = 132, 140

    center_bpm = (lo + hi) // 2
    bpm_offsets = [-3, 4, 0, -4, 3]
    count = max(1, int(total_tracks))
    grid = []
    for idx in range(count):
        role = COHESIVE_CHAPTER_ROLES[idx % len(COHESIVE_CHAPTER_ROLES)]
        slot_bpm = max(lo, min(hi, center_bpm + bpm_offsets[idx % len(bpm_offsets)]))
        slot_key = adj_key if (count >= 4 and idx == 3) else root_key
        grid.append({
            "slot": idx + 1,
            "subgenre": album_subgenre,
            "bpm": slot_bpm,
            "bpm_min": lo,
            "bpm_max": hi,
            "key": slot_key,
            "root_key": root_key,
            "chapter": role["chapter"],
            "groove": role.get("groove", ""),
            "bass_style": role.get("bass_style", ""),
            "lead_timbre": role.get("lead_timbre", ""),
            "brief": role["brief"],
        })
    return grid


def plan_album_showrunner(
    album_name,
    album_theme,
    cover_visual,
    track_names,
    total_tracks,
    track_durations,
    sonic_dna=None,
    max_vocal_tracks=1,
    main_research_ctx="",
):
    """Single-Pass Cohesive VØIDRIDE Album Showrunner: plans all N tracks in ONE unified LLM call,
    locking the entire EP into one nocturnal Witch-House Bass world, one shared sonic palette,
    unified subgenre, harmonic home key (>=4/5 tracks in root key), tight <=10 BPM cruising pocket,
    and strict vocal minimization (`<= 1` recessed breath-pad track per album; `>= 4/5` pure instrumentals).
    Returns dict {track_num (1..N): plan_dict} or {} on failure.
    """
    api_key = os.environ.get("VENICE_API_KEY", "")
    if not api_key:
        return {}

    cap_vocals = max(0, min(1, int(max_vocal_tracks)))
    cohesive_grid = derive_cohesive_album_grid(album_theme, total_tracks, sonic_dna=sonic_dna)
    album_subgenre = cohesive_grid[0]["subgenre"]
    root_key = cohesive_grid[0]["root_key"]
    pocket_lo = cohesive_grid[0]["bpm_min"]
    pocket_hi = cohesive_grid[0]["bpm_max"]

    slots_desc = []
    for idx in range(total_tracks):
        t_num = idx + 1
        t_title = track_names[idx].strip().upper() if idx < len(track_names) and track_names[idx] else f"TRACK {t_num}"
        slot = cohesive_grid[idx]
        dur_s = track_durations[idx] if idx < len(track_durations) else 220
        m_end = f"{dur_s // 60}:{dur_s % 60:02d}"
        vocal_slot_rule = (
            "OPTIONAL minimal recessed wordless breath pad ONLY (never foreground vocals/singing)"
            if (cap_vocals >= 1 and idx == 2)
            else "100% PURE SYNTH & BASS INSTRUMENTAL (strictly NO vocals, NO choir, NO vocal chops)"
        )
        slots_desc.append(
            f"- Track {t_num}: title=\"{t_title}\", duration={dur_s}s ({m_end}), locked_subgenre=\"{slot['subgenre']}\", "
            f"locked_bpm={slot['bpm']}, locked_key=\"{slot['key']}\", vocal_rule=\"{vocal_slot_rule}\", "
            f"chapter_role=\"{slot['chapter']}\", distinct_groove=\"{slot.get('groove', '')}\", "
            f"bass_articulation=\"{slot.get('bass_style', '')}\", primary_lead_timbre=\"{slot.get('lead_timbre', '')}\" ({slot['brief']})"
        )

    dna_summary = json.dumps(sonic_dna, indent=2) if sonic_dna else "VØIDRIDE: Dark Witch-House Bass & West Coast 808 sub-bass glides"
    research_block = f"\nMAIN PRODUCTION RESEARCH (CUMULATIVE CATALOG + HITL):\n{main_research_ctx}\n" if main_research_ctx else ""
    sys_prompt = (
        "You are the Creative Director and Album Showrunner for VØIDRIDE "
        "(sonic touchstones: Salem, Crim3s, Sidewalks and Skeletons, Clams Casino, SpaceGhostPurrp, DJ Smokey, Soudiere, Lorn, Eprom, G Jones).\n"
        "Your mission: Design a deeply hypnotic, menacing, SONICALLY COHESIVE Witch-House Bass EP in ONE JSON response "
        "where every track sounds like an unmistakable chapter of the SAME midnight world.\n\n"
        f"ALBUM TITLE: {album_name}\n"
        f"UNIFIED ALBUM SUBGENRE: {album_subgenre}\n"
        f"HARMONIC HOME KEY: {root_key} | CRUISING TEMPO POCKET: {pocket_lo}-{pocket_hi} BPM\n"
        f"ALBUM THEME & BRIEF: {album_theme}\n"
        f"COVER ART VISUAL WORLD: {cover_visual}\n"
        f"VØIDRIDE SONIC DNA: {dna_summary}\n"
        f"{research_block}\n"
        "CHAPTER BLUEPRINT (KEEP ALL TRACKS COHESIVE WITHIN THIS SINGLE WORLD — DO NOT INVENT RANDOM GENRES OR KEYS):\n"
        + "\n".join(slots_desc)
        + "\n\nMANDATORY VØIDRIDE WITCH-HOUSE BASS, VOCAL CAP & COHESION LAWS:\n"
        "1. SHARED WITCH-HOUSE BASS PALETTE FIRST: Define `album_sonic_palette` first (predatory California 808 portamento glide & Reese character, "
        "detuned analog Hoover/supersaw & tape-warped dark minor synth family, and cavernous gated plate reverb space inspired by the cover art). "
        "Every track MUST weave this shared palette so the album plays as one seamless nocturnal journey.\n"
        f"2. STRICT VOCAL MINIMIZATION (`max_vocal_tracks = {cap_vocals}`): Vocals are NEVER a lead instrument. "
        "Tracks 1, 2, 4, and 5 MUST have `\"allow_vocal_texture\": false` and ZERO vocal/choir/singing/vocal-chop words in ANY prompt. "
        + (
            "At most ONE track (Track 3 ONLY, if it deepens the subterranean mood, or 0 tracks) may set `\"allow_vocal_texture\": true` "
            "for a barely-audible, wordless ghostly breath pad buried deep beneath the synths.\n"
            if cap_vocals >= 1
            else "ALL 5 tracks MUST set `\"allow_vocal_texture\": false` as 100% pure synth & bass instrumentals.\n"
        )
        + "3. CONTINUOUS DARK PROSE FOR `elevenlabs-music` (110–185 words per `main_prompt`):\n"
        "   - Write rich, brooding, continuous musical prose starting with the locked subgenre, exact BPM, locked minor key, and the VØIDRIDE Witch-House Bass anchor: "
        "'Dark Witch-House Bass Music fused with California bass and heavy West Coast 808 sub-bass — massive continuous sub-bass dominance, "
        "gliding West Coast 808 slides with slow predatory pitch portamento, coiling Reese bass, detuned analog Hoover and tape-warped minor synths...'\n"
        "   - ANTI-REPETITION & PROGRESSIVE EVOLUTION (CRITICAL — NO 4-BAR LOOPS OR CLONED TRACKS): Give each track a genuinely distinct "
        "`distinct_groove`, `bass_articulation`, and `primary_lead_timbre` tailored directly to its chapter title, listener intent, and the Pre-Composition Research above "
        "— NEVER copy-paste identical sentence templates across all 5 tracks. Within EACH track's `main_prompt`, explicitly script multi-section evolution over 220s "
        "(atmospheric pull -> Drop 1 sub motif -> bar-8/16 hi-hat/percussion fill switchup -> stripped mid-track breakdown with solo counter-melody -> "
        "evolved harmonized Drop 2 climax -> natural 8-bar fade) so the listener hears dynamic narrative progression rather than one static loop.\n"
        "   - STRICTLY FORBIDDEN: NEVER use bracketed timestamps like `[0:00-0:14]`, NEVER use commercial pop/EDM buzzwords "
        "('earworm', 'singable hook', 'club weapon', 'festival drop', 'octave-lifted', 'moment of silence'), "
        "NEVER ask for mid-track silence drops or bass dropouts, and NEVER use organic/woodland foley.\n"
        "   - DISTINCT DYNAMIC SPACE & NATURAL OUTRO FADE-OUT (MANDATORY ON ALL 5 TRACKS): Articulate clear dynamic separation between the centered 808 sub, crisp dragged half-time ritual snares/kicks, foreground witch-house analog lead motif, and wide background synth/atmosphere beds, AND conclude every track with a natural gradual nocturnal fade-out where percussion recedes and gliding sub-bass and dark synth reverb tails decay smoothly into silence (NEVER end abruptly).\n"
        "4. MULTI-STEM DARK DEPTH (STATIC HARMONIC LOCK — ZERO CLASHING CHORDS): For every track, write:\n"
        "   - `texture_prompt` (<420 chars, for `stable-audio-25`): static root-key and fifth sustained dark witch-house detuned analog synth pad drone in the exact locked key and BPM (NO chord changes, NO independent melody, NO arpeggios, no vocals, no drums).\n"
        "   - `atmosphere_prompt` (<420 chars, for `stable-audio-25`): deep cavernous cyber-noir sub drone & nocturnal mist/rain reflection bed in the exact locked key and BPM (no drums, no melody, no vocals).\n"
        "   - `foley_prompt` (<380 chars, for `elevenlabs-sound-effects-v2`): subtle, warm, low-pass filtered cyber-noir environmental air from the cover visual, drenched in dark velvet reverb (smooth, non-jarring, no sharp clicks).\n"
        "5. COMPOSITIONAL INSTRUMENT DISCIPLINE — ZERO RANDOM INSTRUMENTS (CRITICAL):\n"
        "   - In `album_sonic_palette`, define `locked_core_ensemble` (max 3 cohesive core voices composed TOGETHER inside `main_prompt`: 1. 808/Reese + drums, 2. primary witch-house analog synth family, 3. ONE signature world instrument) and `shared_chord_motif` (an explicit recurring 4-bar minor harmonic cadence such as `i -> bVI -> bVII` or `i -> iv -> bVI` uniting the whole album).\n"
        "   - COMPOSE HERO INSTRUMENTS INSIDE `main_prompt` (`elevenlabs-music`): Every melodic instrument MUST play together inside `main_prompt` with structured call-and-response and disciplined 2–3 voice instrumentation — NEVER pile 6 unrelated instruments into one track or stack unconditioned competing melodies.\n"
        "   - SPARSE HARMONIC OVERLAYS ONLY (`<= 2` of 5 tracks max!): Because `stable-audio-25` does not listen to `main.wav`, include `extra_instrument_prompt` on AT MOST 2 tracks (typically Track 3 centerpiece and/or Track 5 closer; leave `\"\"` on the other 3+ tracks!) and restrict it strictly to a **slow sustained single-note / root-fifth harmonic swell or drone** in the exact locked key & BPM (NEVER arpeggios, NEVER rapid sequences, NEVER independent chord progressions, no drums/bass/vocals), placed in `breakdown_drop2` or `verse_outro` where Drop 1 is muted.\n"
        "   - Similarly, include `custom_sample_prompt` (<360 chars, for `elevenlabs-sound-effects-v2`) on AT MOST 2 tracks (`turnarounds` | `breakdown_accent` | `intro_outro`) for sparse structural punctuation (leave `\"\"` on the remaining tracks).\n"
        + (
            "6. HIGHEST-PRIORITY USER REVISION DIRECTIVE (MANDATORY ON ALL 5 TRACKS): The user explicitly rejected the prior take and provided `[USER REVISION]` instructions in the album theme above. "
            "Bake EVERY point of that `[USER REVISION]` directly into every track's `main_prompt` and `direction`! "
            "If the user asks for start/stop catchy trap bounce or rhythmic tension/release, weave crisp, musical 1-beat / 2-beat drum-and-bass pocket pauses where dark reverb & analog pad tails breathe before slamming back into massive gliding 808 sub-bass (always grounded, structured, catchy, cohesive — never dead digital silence and never meandering/abstract).\n\n"
            if "[user revision]" in str(album_theme or "").lower()
            else "\n"
        )
        + "Return ONLY valid JSON matching this exact structure (no markdown fences):\n"
        "{\n"
        '  "album_sonic_palette": {\n'
        '    "signature_808_glide": "Shared West Coast 808 sub-bass & coiling Reese character across all chapters",\n'
        '    "locked_core_ensemble": "Max 3 cohesive core voices composed together inside main_prompt (808/Reese + primary synth + 1 world instrument)",\n'
        '    "shared_chord_motif": "Recurring 4-bar dark minor harmonic progression uniting all 5 tracks (e.g. i -> bVI -> bVII)",\n'
        '    "recurring_lead_motifs": "Shared detuned analog Hoover/supersaw & tape-warped minor synth family binding the EP",\n'
        '    "witch_house_pad_and_space": "Shared static root-fifth dark analog synth drone & cavernous gated plate reverb space",\n'
        '    "extra_instrument_family": "1-2 cohesive sustained root-fifth solo voices (NO busy arps/sequences, NO vocals)",\n'
        '    "custom_sample_family": "1-2 sparse world-matched structural turnaround sample motifs"\n'
        "  },\n"
        '  "tracks": [\n'
        "    {\n"
        '      "track_number": 1,\n'
        '      "title": "EXACT TRACK TITLE",\n'
        f'      "genre": "{album_subgenre}",\n'
        f'      "bpm": {cohesive_grid[0]["bpm"]},\n'
        f'      "key": "{root_key}",\n'
        '      "allow_vocal_texture": false,\n'
        '      "direction": "One-sentence nocturnal Witch-House Bass chapter direction within the shared album world",\n'
        '      "rules": ["Rule 1", "Rule 2", "Rule 3"],\n'
        '      "main_prompt": "110-185 word continuous dark VØIDRIDE Witch-House Bass prose prompt for elevenlabs-music (pure synth & bass instrumental, NO timestamps)...",\n'
        '      "texture_prompt": "Dark witch-house detuned analog synth pad prompt for stable-audio-25 (<420 chars, exact key & BPM, no vocals, no drums)...",\n'
        '      "atmosphere_prompt": "Cavernous cyber-noir ambient drone prompt for stable-audio-25 (<420 chars, exact key & BPM, no vocals, no drums)...",\n'
        '      "foley_prompt": "Warm low-passed cyber-noir scene texture (<380 chars, smooth & reverb-washed)...",\n'
        '      "extra_instrument_prompt": "Optional solo world-matched instrument in exact locked key & BPM (<420 chars, no drums/bass/vocals) — or empty string if not needed on this chapter",\n'
        '      "extra_instrument_placement": "breakdown_drop2",\n'
        '      "custom_sample_prompt": "Optional world-matched bespoke percussive/mechanical/ritual sample (<360 chars, no speech/vocals) — or empty string if not needed",\n'
        '      "custom_sample_placement": "turnarounds"\n'
        "    }\n"
        "  ]\n"
        "}"
    )

    _sr_chain = ["deepseek-v4-flash", "qwen-3-7-plus", "qwen-3-8-flash"]
    _main_music_model = "elevenlabs-music"
    _dark_tex_model = "stable-audio-25"
    _extra_inst_model = "stable-audio-25"
    _custom_sample_model = "elevenlabs-sound-effects-v2"
    _sfx_model = "elevenlabs-sound-effects-v2"
    for _sd in [os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "scripts")), "/opt/data/scripts"]:
        if os.path.isdir(_sd) and _sd not in sys.path:
            sys.path.insert(0, _sd)
    try:
        import model_registry as _mr
        _sr_chain = _mr.get_role_chain("llm.showrunner", _sr_chain)
        _main_music_model = _mr.get_primary_model("music.main_instrumental", "elevenlabs-music")
        _dark_tex_model = _mr.get_primary_model("music.dark_texture", "stable-audio-25")
        _extra_inst_model = _mr.get_primary_model("music.extra_instrument", "stable-audio-25")
        _custom_sample_model = _mr.get_primary_model("music.custom_sample", "elevenlabs-sound-effects-v2")
        _sfx_model = _mr.get_primary_model("music.foley_sfx", "elevenlabs-sound-effects-v2")
    except Exception:
        pass

    for model_name in _sr_chain:
        try:
            v_params = {"strip_thinking_response": True}
            try:
                v_params = _mr.build_venice_parameters(model_name, role="llm.showrunner")
                v_params["strip_thinking_response"] = True
            except Exception:
                if "qwen" in model_name:
                    v_params["disable_thinking"] = True
            req_body = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": f"Design all {total_tracks} cohesive yet non-repetitive nocturnal VØIDRIDE chapters for '{album_name}' ({album_subgenre}, {pocket_lo}-{pocket_hi} BPM, {root_key}), honoring the Pre-Composition Research and exact listener intent now."},
                ],
                "temperature": 0.52,
                "max_tokens": 7200,
                "venice_parameters": v_params,
            }
            api_base = os.environ.get("VENICE_API_BASE", "https://api.venice.ai/api/v1").rstrip("/")
            req = urllib.request.Request(
                f"{api_base}/chat/completions",
                data=json.dumps(req_body).encode("utf-8"),
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            msg_obj = data.get("choices", [{}])[0].get("message", {}) or {}
            raw = (msg_obj.get("content") or msg_obj.get("reasoning_content") or "").strip()
            if "<think>" in raw:
                raw = raw.split("</think>")[-1].strip()
            if "```" in raw:
                m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL)
                raw = m.group(1) if m else re.sub(r"```(?:json)?|```", "", raw).strip()

            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
                depth = 0
                start_pos = None
                for pos, ch in enumerate(raw):
                    if ch == "{":
                        if depth == 0:
                            start_pos = pos
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0 and start_pos is not None:
                            try:
                                cand_p = json.loads(raw[start_pos:pos + 1])
                                if isinstance(cand_p, dict) and "tracks" in cand_p:
                                    parsed = cand_p
                            except Exception:
                                pass
                            start_pos = None
                if parsed is None:
                    raise ValueError(f"Showrunner ({model_name}) returned unparseable JSON")
            tracks_arr = parsed.get("tracks", [])
            if not isinstance(tracks_arr, list) or len(tracks_arr) < total_tracks:
                raise ValueError(f"Expected {total_tracks} tracks, got {len(tracks_arr) if isinstance(tracks_arr, list) else 0}")

            palette = parsed.get("album_sonic_palette") or {}
            palette_lead = str(palette.get("recurring_lead_motifs") or "").strip()
            palette_space = str(palette.get("witch_house_pad_and_space") or "").strip()

            plans_by_num = {}
            for idx, item in enumerate(tracks_arr[:total_tracks]):
                t_num = idx + 1
                slot = cohesive_grid[idx]
                t_title = (
                    track_names[idx].strip().upper()
                    if idx < len(track_names) and track_names[idx]
                    else str(item.get("title", f"TRACK {t_num}")).strip().upper()
                )
                try:
                    bpm_val = int(item.get("bpm") or slot["bpm"])
                except Exception:
                    bpm_val = slot["bpm"]
                bpm_val = max(slot["bpm_min"], min(slot["bpm_max"], bpm_val))
                key_val = slot["key"]

                mp = str(item.get("main_prompt") or "").strip()
                # Scrub any leaked bracketed pop timestamps or commercial buzzwords
                mp = re.sub(r"\[\s*\d+:\d+[^\]]*\]\s*", "", mp)
                for bad_phrase, repl_phrase in (
                    ("earworm", "hypnotic nocturnal"),
                    ("moment of silence", "velvet filter swell"),
                    ("octave-lifted", "deepened nocturnal"),
                    ("club weapon", "midnight highway roller"),
                ):
                    mp = re.sub(re.escape(bad_phrase), repl_phrase, mp, flags=re.IGNORECASE)
                mp = re.sub(r"\s{2,}", " ", mp).strip()
                if len(mp) < 100:
                    raise ValueError(f"Track {t_num} main_prompt too short ({len(mp)} chars)")
                if "california bass" not in mp.lower() and "west coast" not in mp.lower():
                    mp = (
                        f"{slot['subgenre']}, {bpm_val} BPM, {key_val}. "
                        f"California bass and heavy West Coast bass mixed with melodic nightride vibes — "
                        f"massive continuous sub-bass dominance, gliding West Coast 808 slides with slow predatory pitch portamento. "
                        + mp
                    )
                if "no silence drops" not in mp.lower():
                    mp = mp.rstrip(".") + ". NO four-on-the-floor, NO EDM festival drops, NO silence drops."
                if "fade" not in mp.lower() and "outro" not in mp.lower():
                    mp = mp.rstrip(". ") + ". Concludes with a natural gradual nocturnal fade-out where percussion recedes and gliding sub-bass and spectral reverb tails decay smoothly into silence."

                tp = str(
                    item.get("texture_prompt")
                    or (
                        f"Dark witch-house detuned analog Hoover and tape-warped minor synth pad haze in {key_val} at {bpm_val} BPM "
                        f"({palette_space or 'cold cyber-noir reverb space'}) for {t_title}. Supporting layer only, no vocals, no drums."
                    )
                )[:440]
                ap = str(
                    item.get("atmosphere_prompt")
                    or (
                        f"Deep cavernous sub-bass ambient drone and nocturnal rain-slicked reflection haze in {key_val} at {bpm_val} BPM "
                        f"for {t_title}. Warm analog darkness, stereo depth, no drums, no melody, no vocals."
                    )
                )[:440]
                fp = str(
                    item.get("foley_prompt")
                    or f"Subtle warm low-passed cyber-noir nocturnal highway wash and velvet reverb reflections for {t_title}, smooth and understated."
                )[:420]

                extra_inst_p = str(item.get("extra_instrument_prompt") or "").strip()[:440]
                extra_inst_place = str(item.get("extra_instrument_placement") or "breakdown_drop2").strip().lower()
                if extra_inst_place not in ("breakdown_drop2", "verse_outro", "build_drop2", "call_response"):
                    extra_inst_place = "breakdown_drop2"

                custom_samp_p = str(item.get("custom_sample_prompt") or "").strip()[:400]
                custom_samp_place = str(item.get("custom_sample_placement") or "turnarounds").strip().lower()
                if custom_samp_place not in ("turnarounds", "breakdown_accent", "drop_punctuate", "intro_outro"):
                    custom_samp_place = "turnarounds"

                stems_dict = {
                    "main": {
                        "model": _main_music_model,
                        "prompt": mp[:1950],
                        "instrumental": True,
                    },
                    "texture": {
                        "model": _dark_tex_model,
                        "prompt": tp,
                    },
                    "atmosphere": {
                        "model": _dark_tex_model,
                        "prompt": ap,
                    },
                    "spatial": {
                        "model": "demucs-harmonic-synth",
                        "prompt": f"Hyperspatial 3D binaural side-shimmer reflections in {key_val} at {bpm_val} BPM for {t_title}.",
                    },
                    "accent": {
                        "model": "voidride-sfx-vault",
                        "prompt": f"Warm rounded subterranean sub-bass impact swell in {key_val} for {t_title}.",
                    },
                    "riser": {
                        "model": "voidride-sfx-vault",
                        "prompt": f"Silky dark analog synth filter sweep in {key_val} for {t_title}.",
                    },
                    "foley": {
                        "model": _sfx_model,
                        "prompt": fp,
                    },
                }

                # Adaptive fit-as-needed Extra Instrument stem (solo harmonic layer locked to album key & BPM)
                if len(extra_inst_p) >= 18:
                    if key_val.lower() not in extra_inst_p.lower():
                        extra_inst_p = f"{extra_inst_p.rstrip('. ')}, {key_val}, {bpm_val} BPM."
                    if "no drums" not in extra_inst_p.lower():
                        extra_inst_p = f"{extra_inst_p.rstrip('. ')}. Solo instrument layer only, no drums, no sub-bass, no vocals."
                    stems_dict["extra_instrument"] = {
                        "model": _extra_inst_model,
                        "prompt": extra_inst_p[:445],
                        "placement": extra_inst_place,
                    }

                # Adaptive fit-as-needed World-Matched Custom Sample stem (bespoke one-shot / percussive / ritual sample)
                if len(custom_samp_p) >= 15:
                    if "no speech" not in custom_samp_p.lower() and "no vocals" not in custom_samp_p.lower():
                        custom_samp_p = f"{custom_samp_p.rstrip('. ')}. Crisp cinematic one-shot sample, no speech, no vocals."
                    stems_dict["custom_sample"] = {
                        "model": _custom_sample_model,
                        "prompt": custom_samp_p[:420],
                        "placement": custom_samp_place,
                    }

                plans_by_num[t_num] = {
                    "title": t_title,
                    "genre": slot["subgenre"],
                    "bpm": bpm_val,
                    "key": key_val,
                    "allow_vocal_texture": bool(item.get("allow_vocal_texture") is True and cap_vocals >= 1 and idx == 2),
                    "energy": f"{slot['chapter']}" + (f" — {palette_lead[:80]}" if palette_lead else ""),
                    "direction": str(item.get("direction") or f"{slot['chapter']}: {slot['brief']}"),
                    "rules": list(item.get("rules") or [slot["brief"]]),
                    "album_sonic_palette": palette,
                    "stems": stems_dict,
                }

            # Enforce strict album-wide <= 1 vocal-texture cap AND anti-randomness instrument cohesion (<=2 extra_instrument & <=2 custom_sample, sustained root-fifth overlays only)
            if _cr is not None:
                ordered_plans = [plans_by_num[k] for k in sorted(plans_by_num.keys())]
                enforced_plans = _cr.enforce_album_vocal_cap(ordered_plans, max_vocal_tracks=cap_vocals, preferred_index=2)
                enforced_plans = _cr.enforce_album_instrument_cohesion(
                    enforced_plans,
                    max_extra_instrument_tracks=3,
                    max_custom_sample_tracks=3,
                )
                for idx_p, k_num in enumerate(sorted(plans_by_num.keys())):
                    ep = enforced_plans[idx_p]
                    if "main" in ep.get("stems", {}):
                        ep["stems"]["main"]["prompt"] = ep["stems"]["main"]["prompt"][:1950]
                    for bed_k in ("texture", "atmosphere", "extra_instrument", "custom_sample"):
                        if bed_k in ep.get("stems", {}):
                            lim = 420 if bed_k == "custom_sample" else 445
                            ep["stems"][bed_k]["prompt"] = ep["stems"][bed_k]["prompt"][:lim]
                    plans_by_num[k_num] = ep

            vocal_tex_count = sum(1 for v in plans_by_num.values() if v.get("allow_vocal_texture"))
            extra_inst_count = sum(1 for v in plans_by_num.values() if "extra_instrument" in v.get("stems", {}))
            custom_samp_count = sum(1 for v in plans_by_num.values() if "custom_sample" in v.get("stems", {}))
            log(
                f"  🎬 Cohesive Showrunner planned all {len(plans_by_num)} VØIDRIDE Witch-House Bass chapters in 1 pass "
                f"({model_name} | {album_subgenre} | {pocket_lo}-{pocket_hi} BPM | home key {root_key} | "
                f"vocal-texture: {vocal_tex_count}/{len(plans_by_num)} [cap <= {cap_vocals}] | "
                f"extra_instruments: {extra_inst_count}/{len(plans_by_num)} | custom_samples: {custom_samp_count}/{len(plans_by_num)})"
            )
            return plans_by_num
        except Exception as e:
            log(f"  ⚠️ Showrunner pass on {model_name} failed ({e}) — trying next model...")
            continue

    return {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--brief", required=True, help="Album concept")
    parser.add_argument("--tracks", type=int, default=5)
    parser.add_argument("--duration", type=int, default=220)
    parser.add_argument("--closer-duration", type=int, default=236, help="Extended widescreen nocturnal closer duration (<=240s bucket)")
    parser.add_argument("--mode", default=None, choices=["full", "sample", "samples", "full tracks"])
    parser.add_argument("--no-deliver", action="store_true", help="Skip Telegram delivery and status messages")
    parser.add_argument("--resume-tracks", type=int, default=0, help="Number of tracks already completed")
    parser.add_argument("--quality", default="quick", choices=["quick", "standard", "premium", "hyperspatial"])
    parser.add_argument("--target", default="streaming")
    parser.add_argument("--vocals-pct", type=int, default=0, help="Pct of tracks with vocals (0-100, capped by --max-vocal-tracks)")
    parser.add_argument("--max-vocal-tracks", type=int, default=None, help="Hard cap on tracks permitted minimal vocal texture per album (default: 1 from profile)")
    parser.add_argument("--track-names", nargs="*", default=None, help="Pre-defined track names")
    parser.add_argument("--album-name", default=None, help="Album name")
    parser.add_argument("--album-theme", default=None, help="Album theme / musical brief")
    parser.add_argument("--cover-visual", default=None, help="Album cover visual description")
    args = parser.parse_args()

    _auto_detect_chat_id()
    profile, slug = load_active_profile()
    profile_name = profile.get("name", "VØIDRIDE") if profile else "VØIDRIDE"
    track_names = [t.strip() for t in args.track_names] if args.track_names else []

    if args.mode in ["sample", "samples"]:
        is_sample = True
    elif args.mode in ["full", "full tracks"]:
        is_sample = False
    else:
        is_sample = args.duration <= 30
    mode = "samples" if is_sample else "full tracks"

    # Strict VØIDRIDE vocal minimization policy: cap vocal-texture tracks at <= 1 per album
    prof_vocal_cap = 1
    if profile and isinstance(profile.get("vocal_policy"), dict):
        prof_vocal_cap = int(profile["vocal_policy"].get("max_vocal_tracks_per_album", 1))
    max_vocal_tracks = prof_vocal_cap if args.max_vocal_tracks is None else int(args.max_vocal_tracks)
    max_vocal_tracks = max(0, min(1, max_vocal_tracks))

    vocal_count = min(max_vocal_tracks, max(0, round(args.tracks * args.vocals_pct / 100)))
    vocal_positions = set()
    if vocal_count > 0:
        # Center on Track 3 (index 2) when 5 tracks
        vocal_positions.add(min(2, max(0, args.tracks // 2)))

    # VØIDRIDE Cohesive Nocturnal Duration Architecture:
    # Tracks 1..(N-1) cruise at hypnotic ~3m38s-3m44s (216-224s -> $2.76 Venice <=240s bucket),
    # while Track N (Closer) unfolds as an extended 236s (3m56s -> same $2.76 <=240s bucket) finale!
    single_pockets = [220, 224, 218, 216]
    track_durations = []
    for idx in range(args.tracks):
        if is_sample:
            track_durations.append(args.duration)
        elif idx == args.tracks - 1 and args.tracks >= 2:
            track_durations.append(max(args.closer_duration, args.duration))
        elif 195 <= args.duration <= 235:
            track_durations.append(single_pockets[idx % len(single_pockets)])
        else:
            track_durations.append(args.duration)

    dur_summary = (
        f"{args.tracks} × {args.duration}s samples"
        if is_sample
        else f"Cohesive VØIDRIDE EP ({args.tracks - 1} chapters @ ~{args.duration}s + Closer @ {track_durations[-1]}s)"
    )
    log(f"📀 {args.brief} — {dur_summary}")

    progress_id = None
    if not args.no_deliver:
        progress_id = tg_send(f"⏳ *{args.brief}*\nGenerating {dur_summary}...")

    completed = []
    track_files = []
    total_cost = 0.0
    failed = 0
    track_times = []  # for ETA calculation
    avg_track_time = 0

    # Load any prior completed tracks if resuming
    if args.resume_tracks > 0 and os.path.exists("/tmp/completed_tracks.json"):
        try:
            with open("/tmp/completed_tracks.json") as cf:
                cdata = json.load(cf)
                completed = cdata.get("completed", [])
                total_cost = float(cdata.get("total_cost", 0.0))
                for ct in completed:
                    mp3 = ct.get("mp3_path") or ct.get("files", {}).get("mp3")
                    flac = ct.get("flac_path") or ct.get("files", {}).get("flac")
                    if mp3 and os.path.exists(mp3):
                        track_files.append((ct.get("title", f"Track {ct.get('track', len(track_files)+1)}"), mp3, flac or ""))
        except Exception:
            pass

    album_name = args.album_name or (args.brief.split(" - ")[0] if " - " in args.brief else args.brief[:30])
    album_theme = args.album_theme or args.brief
    if args.album_theme and "bpm" not in args.album_theme.lower() and "bpm" in args.brief.lower():
        brief_head = args.brief.split("\n---")[0].strip()
        album_theme = f"{args.album_theme.rstrip('. ')}. {brief_head}"
    cover_visual = args.cover_visual or ""

    def _track_est_cost(dur_sec, track_num=None, plans=None):
        if is_sample:
            return 0.48
        # elevenlabs-music ($2.08 <=180s, $2.76 <=240s) + 2x stable-audio-25 ($0.38 texture+atmosphere) + $0.02 foley + $0.00 spatial/vault SFX
        base_cost = 2.48 if dur_sec <= 180 else (3.16 if dur_sec <= 240 else 3.85)
        if plans and track_num is not None and track_num in plans:
            stems_d = plans[track_num].get("stems") or {}
            extra_cost = (0.19 if "extra_instrument" in stems_d else 0.0) + (0.02 if "custom_sample" in stems_d else 0.0)
            return round(base_cost + extra_cost, 2)
        # Conservative average optional extra-layer buffer (~$0.63 / 5 tracks = +$0.13/track) when Showrunner plan unavailable
        return round(base_cost + 0.13, 2)

    def _query_venice_budget(start_idx, plans=None):
        api_key = os.environ.get("VENICE_API_KEY", "")
        rem_durs = track_durations[start_idx:]
        rem_costs = [_track_est_cost(d, track_num=start_idx + offset + 1, plans=plans) for offset, d in enumerate(rem_durs)]
        next_cost = rem_costs[0] if rem_costs else 3.29
        rem_total_cost = round(sum(rem_costs), 2)
        avg_cost = round(rem_total_cost / max(len(rem_costs), 1), 2)
        if not api_key:
            return {"ok": False, "total_usd": 0.0, "cost_per_track": next_cost, "completable_tracks": len(rem_durs)}
        try:
            req = urllib.request.Request(
                "https://api.venice.ai/api/v1/api_keys/rate_limits",
                headers={"Authorization": f"Bearer {api_key}", "User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                bdata = json.loads(resp.read().decode("utf-8")).get("data", {}).get("balances", {})
            usd = float(bdata.get("USD", 0.0) or 0.0)
            diem = float(bdata.get("DIEM", 0.0) or 0.0)
            bundled = float(bdata.get("BUNDLED_CREDITS", 0.0) or 0.0)
            tot = usd + diem + bundled
            running = 0.0
            comp = 0
            for c in rem_costs:
                if running + c <= tot + 0.05:
                    running += c
                    comp += 1
                else:
                    break
            return {
                "ok": True,
                "usd": usd,
                "diem": diem,
                "total_usd": tot,
                "cost_per_track": next_cost,
                "avg_cost_per_track": avg_cost,
                "completable_tracks": comp,
                "needed_for_remaining": rem_total_cost,
                "shortfall": round(max(0.0, rem_total_cost - tot), 2),
            }
        except Exception:
            return {"ok": False, "total_usd": 0.0, "cost_per_track": next_cost, "completable_tracks": len(rem_durs)}

    # Phase 0a: Main Production Research (Cumulative Song Catalog + HITL Lessons + Witch-House Bass Blueprint)
    main_research_ctx = ""
    if _cr is not None:
        try:
            grid_preview = derive_cohesive_album_grid(album_theme, args.tracks, sonic_dna=profile.get("sonic_dna") if profile else None)
            main_res = _cr.run_main_production_research(
                album_name=album_name,
                album_theme=album_theme,
                cover_visual=cover_visual,
                track_names=track_names,
                root_key=grid_preview[0]["root_key"],
                target_bpm=grid_preview[0]["bpm"],
                max_vocal_tracks=max_vocal_tracks,
                save_path="/tmp/main_production_research.json",
                use_llm=(not is_sample and bool(os.environ.get("VENICE_API_KEY"))),
            )
            main_research_ctx = main_res.get("prompt_context", "")
            r_tot = main_res.get("totals", {})
            log(
                f"  🔬 Main Production Research complete: synthesized {r_tot.get('catalog_songs', 0)} prior songs, "
                f"{r_tot.get('published_releases', 0)} published releases & HITL guardrails (vocal cap <= {max_vocal_tracks})"
            )
        except Exception as mr_err:
            log(f"  ⚠️ Main production research warning: {mr_err}")

    # Single-Pass Album Showrunner: plan all tracks up front in 1 cohesive LLM call
    showrunner_plans = {}
    if not is_sample and (cover_visual or track_names or args.album_theme):
        showrunner_plans = plan_album_showrunner(
            album_name=album_name,
            album_theme=album_theme,
            cover_visual=cover_visual,
            track_names=track_names,
            total_tracks=args.tracks,
            track_durations=track_durations,
            sonic_dna=profile.get("sonic_dna") if profile else None,
            max_vocal_tracks=max_vocal_tracks,
            main_research_ctx=main_research_ctx,
        )

    for i in range(args.resume_tracks, args.tracks):
        track_num = i + 1
        has_vocals = i in vocal_positions
        this_duration = track_durations[i]

        # Determine track title if pre-defined
        predefined_title = None
        if i < len(track_names) and track_names[i] and not track_names[i].lower().startswith("track "):
            predefined_title = track_names[i].strip().upper()
        current_title = predefined_title or f"Track {track_num}"

        # Live Venice balance check before starting track (factors in Showrunner-planned extra_instrument/custom_sample stems)
        rem_tracks = args.tracks - i
        v_budget = _query_venice_budget(i, plans=showrunner_plans)
        if v_budget.get("ok"):
            cap_t = min(v_budget["completable_tracks"], rem_tracks)
            log(
                f"  💳 Venice Balance: ${v_budget['total_usd']:.2f} USD | "
                f"Track {track_num}/{args.tracks} ({this_duration}s) est. ~${v_budget['cost_per_track']:.2f} | "
                f"Capacity: {cap_t}/{rem_tracks} remaining track(s)"
            )
            if v_budget["total_usd"] < v_budget["cost_per_track"] * 0.85:
                log(
                    f"    ⛔ Venice AI balance (${v_budget['total_usd']:.2f} USD) insufficient to complete "
                    f"Track {track_num} '{current_title}' (~${v_budget['cost_per_track']:.2f} needed; "
                    f"can complete 0/{rem_tracks} remaining tracks; shortfall ${v_budget['shortfall']:.2f} USD) — halting cleanly before stem generation."
                )
                balance_depleted = True
                break

        locked_plan_file = None
        sr_plan = showrunner_plans.get(track_num)
        allow_vocal_texture = bool(
            max_vocal_tracks >= 1 and ((sr_plan and sr_plan.get("allow_vocal_texture") is True) or has_vocals)
        )
        if sr_plan:
            if allow_vocal_texture and not sr_plan.get("allow_vocal_texture"):
                sr_plan["allow_vocal_texture"] = True
            variation = {
                "direction": sr_plan.get("direction", f"Cohesive VØIDRIDE chapter plan for {current_title}"),
                "rules": list(sr_plan.get("rules", [])),
                "bpm": sr_plan.get("bpm"),
                "key": sr_plan.get("key"),
                "stems": {k: v.get("prompt", "") for k, v in sr_plan.get("stems", {}).items() if isinstance(v, dict)},
            }
            locked_plan_file = f"/tmp/showrunner_plan_{track_num}.json"
            with open(locked_plan_file, "w") as pf:
                json.dump(sr_plan, pf, indent=2)
        elif cover_visual or predefined_title or args.album_theme:
            log(f"  🎨 Interpreting Track {track_num} '{current_title}' from cover scene & album theme...")
            interp = interpret_track_from_cover_and_theme(
                album_name=album_name,
                album_theme=album_theme,
                cover_visual=cover_visual,
                track_title=current_title,
                track_num=track_num,
                total_tracks=args.tracks,
                sonic_dna=profile.get("sonic_dna") if profile else None
            )
            variation = {
                "direction": interp.get("direction", f"Interpretation of {current_title}"),
                "rules": list(interp.get("rules", VARIATION_TEMPLATES[i % len(VARIATION_TEMPLATES)]["rules"])),
                "bpm": interp.get("bpm"),
                "key": interp.get("key"),
                "stems": interp.get("stems", {})
            }
        else:
            variation = dict(VARIATION_TEMPLATES[i % len(VARIATION_TEMPLATES)])
            variation["rules"] = list(variation.get("rules", []))

        if allow_vocal_texture:
            variation["direction"] += " (minimal recessed breath-pad texture)"
            variation["rules"].append(
                "Minimal wordless recessed ghostly breath pad buried deep in dark reverb (~5% of mix; never a foreground vocal instrument)"
            )
        else:
            variation["rules"].append(
                "100% pure synth & bass instrumental — strictly NO vocals, NO choir leads, NO vocal chops"
            )

        # Enrich the brief with variation rules for this track
        enriched_brief = (
            f"{args.brief}. "
            f"Track {track_num}: {current_title}. "
            f"This track direction: {variation['direction']}. "
            f"Requirements: {'; '.join(variation['rules'])}"
        )

        # Album context
        ctx = {
            "track_number": track_num,
            "total_tracks": args.tracks,
            "album_name": album_name,
            "album_theme": album_theme,
            "cover_visual": cover_visual,
            "track_title": current_title,
            "track_interpretation": variation["direction"],
            "brief": args.brief,
            "previous_tracks": completed,
            "variation_rules": variation["rules"],
            "stem_prompts": variation.get("stems", {}),
            "allow_vocal_texture": allow_vocal_texture,
            "max_vocal_tracks": max_vocal_tracks,
            "main_production_research": main_research_ctx,
        }
        ctx_file = f"/tmp/album_ctx_{track_num}.json"
        with open(ctx_file, "w") as f:
            json.dump(ctx, f)

        tg_edit(progress_id,
                f"⏳ *{args.brief}*\n"
                f"Track {track_num}/{args.tracks} — {variation['direction']}...")

        log(f"  [{track_num}/{args.tracks}] {variation['direction']}")

        # Progress file for this track
        progress_file = f"/tmp/track_progress_{track_num}.json"

        # Background progress updater
        stop_progress = threading.Event()
        track_start = time.time()

        # Publish immediate track-start snapshot for LiveStatusDashboard
        try:
            with open("/tmp/pipeline_progress.json", "w") as ppf:
                json.dump({
                    "track_num": track_num,
                    "track_title": current_title,
                    "tracks_total": args.tracks,
                    "tracks_done": len(completed),
                    "elapsed_sec": 0,
                    "avg_track_sec": round(avg_track_time, 1) if avg_track_time > 0 else 0.0,
                    "phase_name": "Generating stems",
                    "total_cost": round(total_cost, 2),
                }, ppf)
        except Exception:
            pass

        def _update_progress():
            while not stop_progress.is_set():
                stop_progress.wait(10)
                if stop_progress.is_set():
                    break
                elapsed = time.time() - track_start
                phase_info = ""
                cur_phase_name = "Generating stems"
                try:
                    if os.path.exists(progress_file):
                        with open(progress_file) as pf:
                            prog = json.load(pf)
                        cur_phase_name = prog.get("phase_name", "Generating stems")
                        phase_info = f"  Phase: {cur_phase_name}"
                except Exception:
                    pass
                try:
                    # Update pipeline_progress.json for album_pipeline LiveStatusDashboard even before track_progress exists
                    with open("/tmp/pipeline_progress.json", "w") as ppf:
                        json.dump({
                            "track_num": track_num,
                            "track_title": current_title,
                            "tracks_total": args.tracks,
                            "tracks_done": len(completed),
                            "elapsed_sec": int(elapsed),
                            "avg_track_sec": round(avg_track_time, 1) if avg_track_time > 0 else 0.0,
                            "phase_name": cur_phase_name,
                            "total_cost": round(total_cost, 2),
                        }, ppf)
                except Exception:
                    pass

                # ETA based on average of completed tracks
                eta = ""
                if avg_track_time > 0:
                    remaining = avg_track_time - elapsed
                    if remaining > 0:
                        eta = f" | ~{int(remaining)}s left"

                completed_list = ""
                for j, ct in enumerate(completed, 1):
                    completed_list += f"\n  {j}. ✅ {ct.get('title', '?')}"

                if not args.no_deliver and progress_id:
                    tg_edit(progress_id,
                        f"⏳ *{args.brief}*\n\n"
                        f"Track {track_num}/{args.tracks} — {variation['direction']}\n"
                        f"{phase_info} | ⏱ {int(elapsed)}s{eta}\n"
                        f"💰 ${total_cost:.2f} so far"
                        f"{completed_list}")

        progress_thread = threading.Thread(target=_update_progress, daemon=True)
        progress_thread.start()

        # Use Showrunner locked plan when available (zero per-track LLM calls!), else --director
        cmd = [sys.executable, PRODUCER,
               "--prompt", enriched_brief,
               "--duration", str(this_duration),
               "--quality", args.quality,
               "--target", args.target,
               "--track-number", str(track_num),
               "--total-tracks", str(args.tracks),
               "--no-deliver"]
        if locked_plan_file and os.path.isfile(locked_plan_file):
            cmd.extend(["--plan", locked_plan_file])
        else:
            cmd.append("--director")

        if predefined_title:
            cmd.extend(["--title", predefined_title])

        if is_sample:
            cmd.append("--preview")

        if allow_vocal_texture:
            cmd.append("--allow-vocal-texture")

        env = os.environ.copy()
        env["ALBUM_CONTEXT_FILE"] = ctx_file
        env["TRACK_PROGRESS_FILE"] = progress_file

        max_retries = 3
        track_success = False

        for attempt in range(1, max_retries + 1):
            if attempt > 1:
                log(f"  🔄 Retrying Track {track_num} (attempt {attempt}/{max_retries}) after backoff...")
                time.sleep(5 * attempt)

            timeout = 1800 if not is_sample else 600
            result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)

            if result.returncode == 0:
                try:
                    rj = json.loads(result.stdout.strip().split("\n")[-1])
                    cost = rj.get("cost_report", {}).get("total_usd", 0)
                    mp3 = rj.get("files", {}).get("mp3", "")
                    flac = rj.get("files", {}).get("flac", "")
                    primary_out = rj.get("file", "")
                    meta_path = rj.get("metadata", "")
                    plan_path = meta_path.replace("production_metadata.json", "production_plan.json") if meta_path else ""
                    prod_dir = os.path.dirname(meta_path) if meta_path else ""

                    # Self-heal MP3/FLAC locally from premaster_mix.wav or primary_out rather than re-billing Venice!
                    fallback_src = ""
                    for cand_src in [primary_out, os.path.join(prod_dir, "premaster_mix.wav") if prod_dir else ""]:
                        if cand_src and os.path.isfile(cand_src) and os.path.getsize(cand_src) > 10000:
                            fallback_src = cand_src
                            break
                    if fallback_src and prod_dir:
                        if not (flac and os.path.isfile(flac) and os.path.getsize(flac) > 1000):
                            healed_flac = os.path.join(prod_dir, "master_recovered.flac")
                            fb_dur = float(this_duration or 220.0)
                            try:
                                pr_d = subprocess.run(
                                    ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", fallback_src],
                                    capture_output=True, text=True, timeout=10,
                                )
                                fb_dur = float(json.loads(pr_d.stdout)["format"]["duration"])
                            except Exception:
                                pass
                            fb_fade_d = round(min(15.0, max(11.5, fb_dur * 0.065)) if fb_dur >= 90 else max(0.4, fb_dur * 0.15), 3)
                            fb_fade_st = round(max(0.0, fb_dur - fb_fade_d), 3)
                            subprocess.run(
                                [
                                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", fallback_src,
                                    "-af", f"afade=t=in:ss=0:d=0.25:curve=qsin,afade=t=out:st={fb_fade_st}:d={fb_fade_d}:curve=hsin",
                                    "-ar", "48000", "-ac", "2", "-sample_fmt", "s32", healed_flac,
                                ],
                                timeout=120,
                            )
                            if os.path.isfile(healed_flac) and os.path.getsize(healed_flac) > 1000:
                                flac = healed_flac
                        if not (mp3 and os.path.isfile(mp3) and os.path.getsize(mp3) > 1000):
                            healed_mp3 = os.path.join(prod_dir, "master_recovered.mp3")
                            subprocess.run(
                                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", flac or fallback_src, "-b:a", "320k", healed_mp3],
                                timeout=120,
                            )
                            if os.path.isfile(healed_mp3) and os.path.getsize(healed_mp3) > 1000:
                                mp3 = healed_mp3

                    # Verify that audio file actually exists and is non-empty
                    if not (mp3 and os.path.isfile(mp3) and os.path.getsize(mp3) > 1000):
                        log(f"    ⚠️ Attempt {attempt}: Audio file missing or empty, retrying...")
                        continue

                    total_cost += cost
                    default_title = predefined_title or f"Track {track_num}"
                    info = {"title": default_title, "bpm": None, "key": None,
                            "genre": None, "has_vocals": has_vocals, "cost_usd": cost,
                            "direction": variation["direction"], "production_dir": prod_dir}

                    if plan_path and os.path.isfile(plan_path):
                        with open(plan_path) as f:
                            plan = json.load(f)
                        if predefined_title:
                            info["title"] = predefined_title
                        else:
                            plan_title = plan.get("title")
                            if plan_title and not plan_title.lower().startswith("track "):
                                info["title"] = plan_title
                        info.update({"bpm": plan.get("bpm"), "key": plan.get("key"),
                                     "genre": plan.get("genre")})
                    elif predefined_title:
                        info["title"] = predefined_title

                    if not info.get("bpm") and variation.get("bpm"):
                        info["bpm"] = str(variation.get("bpm"))
                    if not info.get("key") and variation.get("key"):
                        info["key"] = str(variation.get("key"))

                    completed.append(info)
                    track_files.append((info["title"], mp3, flac))
                    log(f"    ✅ {info['title']} | {info.get('bpm','')} BPM | ${cost:.2f}")
                    track_success = True
                    break
                except Exception as e:
                    log(f"    ⚠️ Parse error on attempt {attempt}: {e}")
                    if attempt == max_retries:
                        default_fallback = predefined_title or f"Track {track_num}"
                        completed.append({"title": default_fallback, "direction": variation["direction"]})
                        track_success = True
            else:
                stderr_tail = (result.stderr or "").strip().split("\n")[-2:]
                err_msg = " | ".join(l.strip() for l in stderr_tail if l.strip())
                log(f"    ❌ Attempt {attempt} failed: {err_msg}")
                if any(k in err_msg.lower() for k in ("402", "insufficient usd", "insufficient balance", "payment required")):
                    v_post = _query_venice_budget(i, plans=showrunner_plans)
                    bal_str = (
                        f"Remaining balance: ${v_post['total_usd']:.2f} USD | "
                        f"Can complete: {min(v_post['completable_tracks'], args.tracks - i)}/{args.tracks - i} remaining tracks | "
                        f"Shortfall: ${v_post.get('shortfall', 0.0):.2f} USD"
                        if v_post.get("ok") else "Insufficient USD/DIEM balance"
                    )
                    log(f"    ⛔ Venice AI balance depleted (HTTP 402) — {bal_str} — halting retries until credits are added.")
                    balance_depleted = True
                    break

        # Stop progress thread
        stop_progress.set()
        progress_thread.join(timeout=2)
        track_elapsed = time.time() - track_start
        track_times.append(track_elapsed)
        avg_track_time = sum(track_times) / len(track_times)

        if not track_success:
            failed += 1
            log(f"    ❌ Track {track_num} failed after {attempt} attempt(s).")

        for tmp_f in (ctx_file, progress_file, locked_plan_file):
            if tmp_f:
                try:
                    os.remove(tmp_f)
                except Exception:
                    pass
        if locals().get("balance_depleted"):
            break
        if track_num < args.tracks:
            time.sleep(5)

    # ─── POST-HOC NAMING ────────────────────────────────────────────────
    # Generate names for any tracks where K3 failed to provide one
    unnamed = [t for t in completed if t.get("title", "").lower().startswith("track ") or t.get("title") in ("?", "Unknown", "")]
    if unnamed:
        log(f"  Naming {len(unnamed)} unnamed tracks...")
        # Check predefined track names first
        still_unnamed = []
        for t in unnamed:
            t_num = t.get("number", 0)
            t_idx = (t_num - 1) if t_num > 0 else completed.index(t)
            if t_idx < len(track_names) and track_names[t_idx] and not track_names[t_idx].lower().startswith("track "):
                t["title"] = track_names[t_idx].strip().upper()
                log(f"    Named from proposal track list: {t['title']}")
            else:
                still_unnamed.append(t)
        unnamed = still_unnamed

    if unnamed:
        api_key = os.environ.get("VENICE_API_KEY", "")
        directions = [t.get("direction", "dark phonk") for t in unnamed]
        album_short = args.brief.split(" - ")[0] if " - " in args.brief else args.brief[:30]

        FALLBACK_NAMES = {
            "heavy instrumental opener": "IGNITION POINT",
            "smooth groove": "VELVET UNDERTOW",
            "different lead instrument": "CHROME SPECTRE",
            "tempo shift banger": "REDLINE SHIFT",
            "atmospheric closer": "DAWN EVAPORATE",
            "subtle vocal texture": "PHANTOM WHISPER",
            "experimental wildcard": "VOID FRACTURE",
            "groove-driven": "NEON DRIFT",
        }
        CURATED_FALLBACKS = [
            "MIDNIGHT RECKONING", "PHANTOM VOLTAGE", "SHADOW RUNNER",
            "OBSIDIAN DRIFT", "STATIC VEIL", "NEON CATALYST",
            "BLACK CHROME", "VOID SEQUENCE", "ECLIPSE DRIFT"
        ]

        names = []
        if api_key:
            try:
                prompt = (
                    f"Generate {len(unnamed)} dark, evocative 1-3 word track names for a "
                    f"nightride phonk album called '{album_short}'. "
                    f"Track directions: {', '.join(f'{i+1}) {d}' for i, d in enumerate(directions))}. "
                    f"Return ONLY a JSON array of strings. Example: [\"MIDNIGHT PULSE\", \"GHOST WIRE\"]"
                )
                for model_cand in ["llama-3.3-70b", "deepseek-v4-flash"]:
                    try:
                        payload = json.dumps({
                            "model": model_cand,
                            "messages": [{"role": "user", "content": prompt}],
                            "temperature": 0.8, "max_tokens": 200,
                        }).encode()
                        req = urllib.request.Request(
                            "https://api.venice.ai/api/v1/chat/completions",
                            data=payload,
                            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        )
                        resp = urllib.request.urlopen(req, timeout=15)
                        raw = json.loads(resp.read().decode())["choices"][0]["message"].get("content") or ""
                        import re as _re
                        match = _re.search(r'\[.*\]', raw, _re.DOTALL)
                        if match:
                            parsed_names = json.loads(match.group())
                            if isinstance(parsed_names, list) and len(parsed_names) >= len(unnamed):
                                valid = [str(n).strip().upper() for n in parsed_names if str(n).strip() and not str(n).lower().startswith("track ")]
                                if len(valid) >= len(unnamed):
                                    names = valid
                                    break
                    except Exception as me:
                        log(f"    Model {model_cand} naming attempt failed: {me}")
            except Exception as e:
                log(f"    Venice naming failed ({e}), using fallback names")

        for idx_u, t in enumerate(unnamed):
            if idx_u < len(names) and names[idx_u] and not names[idx_u].lower().startswith("track "):
                t["title"] = names[idx_u]
                log(f"    Named via AI: {t['title']}")
            else:
                fallback = FALLBACK_NAMES.get(t.get("direction", ""))
                existing_titles = [c.get("title") for c in completed if c.get("title")]
                if not fallback or fallback in existing_titles:
                    for cand in CURATED_FALLBACKS:
                        if cand not in existing_titles:
                            fallback = cand
                            break
                t["title"] = (fallback or f"PHANTOM SEQUENCE {idx_u+1}").upper()
                log(f"    Fallback Name: {t['title']}")

        # Update track_files with new names
        new_files = []
        for title, mp3, flac in track_files:
            match_track = next((t for t in completed if mp3 and t.get("production_dir", "") in mp3), None)
            if match_track and match_track["title"] != title:
                new_files.append((match_track["title"], mp3, flac))
            else:
                new_files.append((title, mp3, flac))
        track_files = new_files

    # ─── BATCH TRACKING ─────────────────────────────────────────────────
    batch_data = {
        "album": args.brief,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat() + "Z",
        "profile": profile_name,
        "tracks_requested": args.tracks,
        "tracks_completed": args.tracks - failed,
        "duration_per_track": args.duration,
        "mode": mode,
        "quality": args.quality,
        "target": args.target,
        "vocals_pct": args.vocals_pct,
        "total_cost_usd": round(total_cost, 2),
        "tracklist": [
            {"number": j + 1, "title": t.get("title", "?"), "bpm": t.get("bpm"),
             "key": t.get("key"), "genre": t.get("genre"),
             "direction": t.get("direction", ""),
             "has_vocals": t.get("has_vocals", False),
             "cost_usd": t.get("cost_usd", 0),
             "production_dir": t.get("production_dir", "")}
            for j, t in enumerate(completed)
        ],
    }

    if slug:
        save_batch(slug, batch_data)

    # ─── BATCH DELIVERY ─────────────────────────────────────────────────
    log(f"\n📀 COMPLETE — {len(track_files)}/{args.tracks} tracks, ${total_cost:.2f}")

    tracklist = ""
    for j, t in enumerate(completed, 1):
        tracklist += f"{j}. {t.get('title', '?')}"
        if t.get("bpm"):
            tracklist += f" ({t['bpm']} BPM, {t.get('key', '?')})"
        tracklist += "\n"

    if not args.no_deliver and progress_id:
        tg_edit(progress_id,
                f"📀 *{args.brief}*\n\n"
                f"{tracklist}\n"
                f"💰 ${total_cost:.2f} | Delivering {len(track_files)} {mode}...")

        sent = 0
        for j, (title, mp3, flac) in enumerate(track_files, 1):
            ok = tg_send_audio(mp3, title=f"{j}. {title}", performer=profile_name)
            if ok:
                sent += 1
                log(f"  📤 {j}/{len(track_files)}: {title}")
            time.sleep(1)

        tg_edit(progress_id,
                f"📀 *{args.brief}*\n\n"
                f"{tracklist}\n"
                f"💰 ${total_cost:.2f} | ✅ {sent} {mode} delivered")

        log(f"✅ {sent}/{len(track_files)} delivered to Telegram")

    # Output batch JSON for upstream consumers
    print(json.dumps(batch_data))


if __name__ == "__main__":
    main()
