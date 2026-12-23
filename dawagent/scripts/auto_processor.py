#!/usr/bin/env python3
"""
auto_processor.py — DAWAGENT VØIDRIDE Dark Nightride Studio Mastering & Stem Processor.

Polls the sessions/ directory (every 4s) for pending handoff.json files and processes
them using a transparent 2-pass linear loudness mastering chain (-11.5 LUFS, -1.0 dBTP,
sub-90Hz mono crossover, gentle harmonic soft-clipping, zero double-compression), exports
24-bit/48kHz FLAC + 320kbps MP3, and writes notification.json + production_receipt.json.

Runs as a daemon inside the dawagent container.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# ── Paths ──
SESSIONS_DIR = Path(os.environ.get("DAWAGENT_SESSIONS", "/opt/dawagent/sessions"))
EXPORTS_DIR = Path(os.environ.get("DAWAGENT_EXPORTS", "/opt/dawagent/exports"))
LOG_FILE = Path(os.environ.get("AUTO_PROCESSOR_LOG", "/opt/dawagent/auto_processor.log"))
POLL_INTERVAL = int(os.environ.get("AUTO_PROCESSOR_POLL", "4"))
MANIFEST_NAME = "handoff.json"

# ── VØIDRIDE Dark Sub-Heavy Nightride Mastering Targets ──
DEFAULT_LUFS = -11.5
DEFAULT_TRUE_PEAK = -1.0
DEFAULT_LRA = 11.0

DEFAULT_VOLUMES = {
    "drums": 1.0,
    "bass": 0.94,
    "vocals": 1.02,
    "other": 0.80,
    "extra_instrument": 1.0,
    "custom_sample": 1.0,
}

# Verified studio LV2 plugin URIs installed inside dawagent-sp2 (Calf + x42 + LSP)
LV2_PLUGINS = {
    "calf_saturator": "http://calf.sourceforge.net/plugins/Saturator",
    "calf_exciter": "http://calf.sourceforge.net/plugins/Exciter",
    "calf_reverb": "http://calf.sourceforge.net/plugins/Reverb",
    "calf_vintage_delay": "http://calf.sourceforge.net/plugins/VintageDelay",
    "calf_multi_chorus": "http://calf.sourceforge.net/plugins/MultiChorus",
    "calf_bass_enhancer": "http://calf.sourceforge.net/plugins/BassEnhancer",
    "calf_stereo_tools": "http://calf.sourceforge.net/plugins/StereoTools",
}

_LV2_SUPPORTED_CACHE = None


def _lv2_filter(plugin_key, controls=None):
    """Build an ffmpeg `lv2=...` filter expression with properly escaped plugin URI."""
    uri = LV2_PLUGINS[plugin_key].replace(":", "\\\\:")
    if controls:
        ctrl_str = "|".join(f"{k}={v}" for k, v in controls.items())
        return f"lv2=p={uri}:c={ctrl_str}"
    return f"lv2=p={uri}"


def probe_lv2_support(force_refresh=False):
    """Detect whether the active ffmpeg binary can instantiate Calf LV2 plugins cleanly."""
    global _LV2_SUPPORTED_CACHE
    if _LV2_SUPPORTED_CACHE is not None and not force_refresh:
        return _LV2_SUPPORTED_CACHE
    try:
        r = subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=220:duration=0.2:sample_rate=48000",
                "-ac", "2", "-af", _lv2_filter("calf_saturator", {"drive": 1.2, "mix": 0.2}),
                "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=15,
        )
        _LV2_SUPPORTED_CACHE = (r.returncode == 0)
    except Exception:
        _LV2_SUPPORTED_CACHE = False
    return _LV2_SUPPORTED_CACHE


def parse_mix_tweaks_from_feedback(feedback):
    """Map plain-English remix/mastering feedback into bounded DSP/Calf LV2 tweak parameters."""
    fb = str(feedback or "").lower()
    if not fb.strip():
        return {}
    tweaks = {}
    if any(k in fb for k in ("way more bass", "massive bass", "heavy bass", "heavier 808", "more bass", "sub-bass", "sub bass", "boost bass", "deeper 808", "harder 808")):
        tweaks["sub_boost_db"] = 3.2 if any(k in fb for k in ("way more", "massive", "extreme")) else 2.2
        tweaks["punch_drive"] = 1.65
    elif any(k in fb for k in ("less bass", "reduce bass", "lighter bass", "tame sub")):
        tweaks["sub_boost_db"] = -1.8

    if any(k in fb for k in ("darker", "dark", "warmer", "warm", "witch", "ominous", "muffled", "less bright", "less harsh")):
        tweaks["dark_lpf_hz"] = 8600
        tweaks["air_boost_db"] = -0.8
    elif any(k in fb for k in ("brighter", "crisper", "more air", "sparkle", "sharper")):
        tweaks["air_boost_db"] = 2.1

    if any(k in fb for k in ("wider", "wide", "spatial", "huge stereo", "3d", "spacious")):
        tweaks["stereo_width"] = 1.26
    elif any(k in fb for k in ("tighter stereo", "narrower", "mono focus", "focused center")):
        tweaks["stereo_width"] = 0.96

    if any(k in fb for k in ("start/stop", "start and stop", "bounce", "pump", "duck", "dropout", "catchy", "groove", "punch", "snappy")):
        tweaks["sc_mix"] = 0.76
        tweaks["punch_drive"] = max(float(tweaks.get("punch_drive", 1.30)), 1.55)

    if any(k in fb for k in ("cleaner", "less mud", "less reverb", "minimal", "dry", "focused", "less trippy", "not too trippy")):
        tweaks["bed_gain"] = 0.78
    elif any(k in fb for k in ("more atmosphere", "lush", "more pads", "bigger pads", "heavier pads")):
        tweaks["bed_gain"] = 1.22

    if any(k in fb for k in ("louder instrument", "more cello", "more guitar", "more bell", "more organ", "more synth", "bring up instrument", "boost instrument")):
        tweaks["extra_inst_gain"] = 1.35
    elif any(k in fb for k in ("quieter instrument", "lower instrument", "tuck instrument")):
        tweaks["extra_inst_gain"] = 0.72

    if any(k in fb for k in ("louder sample", "more sample", "boost sample")):
        tweaks["custom_sample_gain"] = 1.35
    elif any(k in fb for k in ("quieter sample", "lower sample")):
        tweaks["custom_sample_gain"] = 0.72

    if not tweaks:
        # Gentle studio polish fallback when custom prose didn't match a keyword
        tweaks["sub_boost_db"] = 1.4
        tweaks["punch_drive"] = 1.45
    return tweaks


def build_stem_daw_chain(stem_name, bpm=134, use_lv2=False, mix_tweaks=None):
    """Build a composition-enhancing per-stem DAW DSP chain tailored to each stem role.
    Uses real Calf LV2 studio plugins inside dawagent-sp2 (analog tape saturation, harmonic exciter,
    BPM-locked VintageDelay tape dub, MultiChorus, BassEnhancer, Hall Reverb) with graceful native FFmpeg fallback.
    """
    sname = str(stem_name or "").lower()
    tw = mix_tweaks if isinstance(mix_tweaks, dict) else {}
    try:
        bpm_val = max(75.0, min(185.0, float(bpm or 134)))
    except Exception:
        bpm_val = 134.0

    if "extra_instrument" in sname:
        if use_lv2:
            return ",".join([
                "highpass=f=210",
                "lowpass=f=6800",
                "stereotools=mlev=0.82:slev=1.18",
                _lv2_filter("calf_saturator", {"drive": 1.45, "blend": 0.0, "mix": 0.22}),
                _lv2_filter("calf_exciter", {"amount": 0.36, "drive": 3.8, "freq": 3800, "ceil_active": 1, "ceil": 10500}),
                _lv2_filter("calf_vintage_delay", {"bpm": f"{bpm_val:.1f}", "subdiv": 4, "time_l": 3, "time_r": 5, "feedback": 0.24, "amount": 0.16, "dry": 1.0, "medium": 1}),
                _lv2_filter("calf_reverb", {"decay_time": 2.4, "room_size": 2, "amount": 0.22, "dry": 0.92, "bass_cut": 280, "treble_cut": 5200}),
            ])
        return "highpass=f=210,lowpass=f=6800,stereotools=mlev=0.82:slev=1.18,equalizer=f=2800:t=q:w=1.2:g=1.2,aecho=0.8:0.84:280|420:0.16|0.10"

    if "custom_sample" in sname:
        if use_lv2:
            return ",".join([
                "highpass=f=125",
                _lv2_filter("calf_saturator", {"drive": 1.45, "blend": 0.0, "mix": 0.22}),
                _lv2_filter("calf_vintage_delay", {"bpm": f"{bpm_val:.1f}", "subdiv": 4, "time_l": 3, "time_r": 6, "feedback": 0.32, "amount": 0.22, "dry": 0.95, "medium": 1}),
                _lv2_filter("calf_reverb", {"decay_time": 2.6, "room_size": 3, "amount": 0.24, "dry": 0.88, "bass_cut": 240, "treble_cut": 4800}),
            ])
        return "highpass=f=125,lowpass=f=6800,aecho=0.8:0.86:310|465:0.24|0.16"

    if any(k in sname for k in ("texture", "atmosphere", "b_section")):
        if use_lv2:
            return ",".join([
                _lv2_filter("calf_multi_chorus", {"voices": 4, "mod_depth": 4.5, "mod_rate": 0.14, "amount": 0.20, "dry": 0.88}),
                _lv2_filter("calf_reverb", {"decay_time": 2.8, "room_size": 3, "amount": 0.22, "dry": 0.90, "bass_cut": 260, "treble_cut": 4600}),
            ])
        return "stereotools=mlev=0.85:slev=1.18"

    if "spatial" in sname:
        if use_lv2:
            return ",".join([
                "highpass=f=420",
                _lv2_filter("calf_exciter", {"amount": 0.35, "drive": 3.5, "freq": 6000, "ceil_active": 1, "ceil": 13500}),
            ])
        return "highpass=f=420,stereotools=mlev=0.75:slev=1.28"

    if "ear_candy" in sname:
        if use_lv2:
            return _lv2_filter("calf_reverb", {"decay_time": 2.4, "room_size": 2, "amount": 0.18, "dry": 0.92, "bass_cut": 260, "treble_cut": 5200})
        return "highpass=f=110,lowpass=f=6800"

    if any(k in sname for k in ("main", "bass", "drum")):
        sub_boost = max(-3.0, min(4.5, float(tw.get("sub_boost_db", 0.0) or 0.0)))
        punch_drv = max(1.0, min(2.2, float(tw.get("punch_drive", 1.30) or 1.30)))
        if use_lv2:
            bass_amt = round(max(0.15, min(0.85, 0.32 + (sub_boost * 0.10))), 2)
            bass_drv = round(max(1.2, min(4.5, 2.0 + (sub_boost * 0.45))), 2)
            sat_mix = round(max(0.14, min(0.42, 0.20 + max(0.0, punch_drv - 1.30) * 0.22)), 2)
            return ",".join([
                _lv2_filter("calf_bass_enhancer", {"amount": bass_amt, "drive": bass_drv, "freq": 95, "floor_active": 1, "floor": 30}),
                _lv2_filter("calf_saturator", {"drive": round(punch_drv, 2), "blend": 0.0, "mix": sat_mix}),
            ])
        eq_g = round(0.6 + sub_boost * 0.65, 2)
        return f"equalizer=f=52:t=q:w=1.1:g={eq_g}"

    return ""


def get_audio_duration(filepath):
    """Probe exact duration in seconds via ffprobe."""
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(filepath)],
            capture_output=True, text=True, timeout=15,
        )
        return float(json.loads(res.stdout)["format"]["duration"])
    except Exception:
        return None


def compute_natural_fade_out_window(duration, bpm=134):
    """Compute a musical, bar-proportioned raised-cosine S-curve fade-out window (fade_start, fade_dur).
    - Full songs (>= 90s): ~8 musical bars (11.5s - 15.0s) so endings resolve naturally to -inf dB.
    - Medium previews (20s - 89s): ~18% of duration (3.2s - 4.8s).
    - Short test clips (< 20s): ~10% of duration (0.25s - 0.65s) so core LUFS stays accurate.
    """
    dur = float(duration or 0.0)
    if dur <= 0.5:
        return 0.0, 0.2
    try:
        bpm_val = float(bpm)
    except Exception:
        bpm_val = 134.0
    if not (75.0 <= bpm_val <= 185.0):
        bpm_val = 134.0
    bar_sec = 4.0 * (60.0 / bpm_val)
    if dur >= 90.0:
        fade_dur = min(15.0, max(11.5, bar_sec * 8.0))
    elif dur >= 20.0:
        fade_dur = min(4.8, max(3.2, dur * 0.18))
    else:
        fade_dur = min(0.65, max(0.25, dur * 0.10))
    fade_dur = round(min(fade_dur, dur * 0.45), 3)
    fade_start = round(max(0.0, dur - fade_dur), 3)
    return fade_start, fade_dur


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[auto_processor {ts}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def update_manifest_status(manifest_path, status, extra=None):
    """Update the handoff manifest status atomically."""
    with open(manifest_path) as f:
        manifest = json.load(f)
    manifest["status"] = status
    manifest[f"{status}_at"] = datetime.now().isoformat()
    if extra:
        manifest.update(extra)
    tmp_path = manifest_path.with_suffix(".tmp")
    with open(tmp_path, "w") as f:
        json.dump(manifest, f, indent=2)
    tmp_path.replace(manifest_path)
    return manifest


def find_stems(session_dir):
    """Find discrete audio stems in the session's interchange directory."""
    interchange = session_dir / "interchange"
    if not interchange.exists():
        return []

    stems = []
    for ext in ["*.wav", "*.flac", "*.mp3", "*.ogg", "*.aiff"]:
        for p in interchange.glob(ext):
            # Never accidentally include a full mix file if one was dropped in interchange/
            if p.name.lower().startswith(("mix_", "master_", "premaster")):
                continue
            stems.append(p)
    return sorted(stems)


def get_stem_volume(stem_path, manifest):
    """Get the volume for a stem from the manifest or defaults."""
    stem_name = stem_path.stem.lower()
    # Pre-arranged daw_stems (01_main, 02_texture, etc.) already have dynamic arrangement envelopes baked in
    if len(stem_name) > 3 and stem_name[:2].isdigit() and stem_name[2] == "_":
        return 1.0

    stem_volumes = manifest.get("stem_volumes", {})
    if stem_name in stem_volumes:
        return stem_volumes[stem_name]
    for role, vol in stem_volumes.items():
        if role.lower() in stem_name or stem_name in role.lower():
            return vol
    for key, vol in DEFAULT_VOLUMES.items():
        if key in stem_name:
            return vol
    return 1.0


def build_premix_from_stems(stems, manifest, premix_out, use_sidechain=True, use_lv2=None):
    """Sum discrete stems cleanly to a 32-bit float premaster WAV with per-stem studio DAW chains
    (Calf Saturator / Exciter / BPM-locked VintageDelay / MultiChorus / BassEnhancer / Reverb when LV2 is active)
    and transparent 808-pocket sidechain ducking without double-compression.
    """
    if use_lv2 is None:
        use_lv2 = probe_lv2_support()

    bpm_val = manifest.get("bpm", 134)
    tw = manifest.get("mix_tweaks") if isinstance(manifest.get("mix_tweaks"), dict) else {}
    bed_gain = max(0.55, min(1.45, float(tw.get("bed_gain", 1.0) or 1.0)))
    extra_inst_gain = max(0.45, min(1.65, float(tw.get("extra_inst_gain", 1.0) or 1.0)))
    custom_samp_gain = max(0.45, min(1.65, float(tw.get("custom_sample_gain", 1.0) or 1.0)))
    sc_mix = max(0.30, min(0.85, float(tw.get("sc_mix", 0.56) or 0.56)))

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for stem in stems:
        cmd.extend(["-i", str(stem)])

    n = len(stems)
    filters = []
    core_labels = []
    bed_labels = []

    for i, stem in enumerate(stems):
        vol = get_stem_volume(stem, manifest)
        sname = stem.stem.lower()
        if "extra_instrument" in sname:
            vol = round(vol * extra_inst_gain, 3)
        elif "custom_sample" in sname:
            vol = round(vol * custom_samp_gain, 3)
        elif any(k in sname for k in ("texture", "atmosphere", "spatial", "b_section", "ear_candy")):
            vol = round(vol * bed_gain, 3)
        stem_chain = build_stem_daw_chain(sname, bpm=bpm_val, use_lv2=use_lv2, mix_tweaks=tw)
        if stem_chain:
            filters.append(f"[{i}:a]volume={vol},{stem_chain}[s{i}]")
        else:
            filters.append(f"[{i}:a]volume={vol}[s{i}]")
        if any(k in sname for k in (
            "texture", "atmosphere", "spatial", "b_section", "ear_candy",
            "other", "instrument", "extra_instrument", "custom_sample",
        )):
            bed_labels.append(f"[s{i}]")
        else:
            core_labels.append(f"[s{i}]")

    if use_sidechain and core_labels and bed_labels:
        if len(core_labels) > 1:
            cw = " ".join("1.0" for _ in core_labels)
            filters.append(f"{''.join(core_labels)}amix=inputs={len(core_labels)}:duration=longest:normalize=0:weights={cw}[core_bus]")
        else:
            filters.append(f"{core_labels[0]}acopy[core_bus]")

        if len(bed_labels) > 1:
            bw = " ".join("1.0" for _ in bed_labels)
            filters.append(f"{''.join(bed_labels)}amix=inputs={len(bed_labels)}:duration=longest:normalize=0:weights={bw}[bed_bus]")
        else:
            filters.append(f"{bed_labels[0]}acopy[bed_bus]")

        filters.append("[core_bus]asplit=2[core_main][sc_raw]")
        filters.append("[sc_raw]lowpass=f=115,highpass=f=32[sc_key]")
        filters.append(f"[bed_bus][sc_key]sidechaincompress=threshold=0.055:ratio=2.8:attack=6:release=160:detection=peak:mix={sc_mix:.2f}[bed_ducked]")
        filters.append("[core_main][bed_ducked]amix=inputs=2:duration=longest:normalize=0:weights=1.0 1.0[out]")
    else:
        mix_inputs = "".join(f"[s{i}]" for i in range(n))
        weights_str = " ".join("1.0" for _ in range(n))
        filters.append(f"{mix_inputs}amix=inputs={n}:duration=longest:normalize=0:weights={weights_str}[out]")

    cmd.extend([
        "-filter_complex", ";".join(filters),
        "-map", "[out]",
        "-ar", "48000", "-ac", "2", "-c:a", "pcm_f32le",
        str(premix_out),
    ])
    return cmd


def measure_loudness(filepath, pre_chain="", lufs=DEFAULT_LUFS, tp=DEFAULT_TRUE_PEAK, lra=DEFAULT_LRA):
    """Run Pass 1 EBU R128 loudness measurement and return stats dict."""
    ln_probe = f"loudnorm=I={lufs}:TP={tp}:LRA={lra}:print_format=json"
    af = f"{pre_chain},{ln_probe}" if pre_chain else ln_probe
    cmd = ["ffmpeg", "-hide_banner", "-i", str(filepath), "-af", af, "-f", "null", "-"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        j_start = res.stderr.rfind("{")
        j_end = res.stderr.rfind("}") + 1
        if j_start >= 0 and j_end > j_start:
            return json.loads(res.stderr[j_start:j_end])
    except Exception:
        pass
    return {}


def master_two_pass(input_wav, manifest, flac_output):
    """Apply transparent 2-pass linear loudness mastering with sub-90Hz mono lock & harmonic soft-clip."""
    mastering = manifest.get("mastering_profile", {})
    lufs = float(mastering.get("lufs", DEFAULT_LUFS))
    tp = float(mastering.get("true_peak", DEFAULT_TRUE_PEAK))
    lra = float(mastering.get("lra", DEFAULT_LRA))

    plan_text = json.dumps(manifest.get("processing_plan", {})).lower()
    tw = manifest.get("mix_tweaks") if isinstance(manifest.get("mix_tweaks"), dict) else {}
    sub_gain = 1.5 if ("sub" in plan_text or "808" in plan_text or lufs >= -12.0) else 1.2
    air_gain = 1.1 if ("air" in plan_text or "spatial" in plan_text or "shimmer" in plan_text) else 0.9
    side_w = 1.12 if ("stereo" in plan_text or "wide" in plan_text or "haas" in plan_text) else 1.08
    if "sub_boost_db" in tw:
        sub_gain = round(max(-2.0, min(5.5, sub_gain + float(tw["sub_boost_db"]))), 2)
    if "air_boost_db" in tw:
        air_gain = round(max(-2.5, min(3.8, air_gain + float(tw["air_boost_db"]))), 2)
    if "stereo_width" in tw:
        side_w = round(max(0.85, min(1.38, float(tw["stereo_width"]))), 2)

    # Tone & spatial sculpt BEFORE loudness normalization (NO heavy compressor — preserves 808 sub, crest factor & inter-stem level space!)
    pre_stages = [
        "highpass=f=24:p=2",
        f"equalizer=f=50:t=q:w=1.0:g={sub_gain}",
        "equalizer=f=265:t=q:w=1.6:g=-1.5",
        "equalizer=f=3000:t=q:w=1.3:g=0.8",
        f"equalizer=f=10500:t=h:w=0.7:g={air_gain}",
        f"stereotools=mlev=1.0:slev={side_w}",
    ]
    if tw.get("dark_lpf_hz"):
        lpf_hz = max(4800, min(16000, int(float(tw["dark_lpf_hz"]))))
        pre_stages.append(f"lowpass=f={lpf_hz}:p=1")
    pre_chain = ",".join(pre_stages)

    # Compute natural raised-cosine S-curve fade-out window (applied AFTER alimiter so ending decays cleanly to -inf dB!)
    dur_sec = get_audio_duration(input_wav) or 220.0
    fade_start, fade_dur = compute_natural_fade_out_window(dur_sec, bpm=manifest.get("bpm", 134))
    log(f"  🌅 Natural S-curve fade-out scheduled: start={fade_start:.2f}s, duration={fade_dur:.2f}s (total={dur_sec:.2f}s)")

    # Pass 1 measurement
    stats = measure_loudness(input_wav, pre_chain=pre_chain, lufs=lufs, tp=tp, lra=lra)
    in_i = stats.get("input_i")
    in_tp = stats.get("input_tp")
    in_lra = stats.get("input_lra")
    in_thresh = stats.get("input_thresh")
    t_off = stats.get("target_offset")

    if all(v is not None and str(v) not in ("-inf", "inf", "nan") for v in (in_i, in_tp, in_lra, in_thresh, t_off)):
        ln_filter = (
            f"loudnorm=I={lufs}:TP={tp}:LRA={lra}"
            f":measured_I={in_i}:measured_TP={in_tp}:measured_LRA={in_lra}"
            f":measured_thresh={in_thresh}:offset={t_off}:linear=true"
        )
        log(f"  📐 Pass 1: {in_i} LUFS (TP {in_tp} dBTP, LRA {in_lra} LU) → Pass 2 linear target {lufs} LUFS")
    else:
        ln_filter = f"loudnorm=I={lufs}:TP={tp}:LRA={lra}"

    fade_tail = f"afade=t=in:ss=0:d=0.25:curve=qsin,afade=t=out:st={fade_start}:d={fade_dur}:curve=hsin"

    # Sub-90Hz mono crossover + Pass 2 linear loudnorm + gentle harmonic soft-clip + brickwall true-peak ceiling + natural S-curve fade-out
    fc = (
        f"[0:a]{pre_chain},acrossover=split=90[low][high];"
        f"[low]pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1[lowm];"
        f"[lowm][high]amix=inputs=2:duration=longest:normalize=0:weights=1 1,"
        f"{ln_filter},"
        f"asoftclip=type=sin:param=0.80,"
        f"alimiter=limit={tp}dB:level=false,"
        f"{fade_tail}[out]"
    )

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(input_wav),
        "-filter_complex", fc,
        "-map", "[out]",
        "-ar", "48000", "-ac", "2", "-sample_fmt", "s32",
        str(flac_output),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if res.returncode != 0:
        # Clean fallback without acrossover if needed
        fb_af = f"{pre_chain},{ln_filter},asoftclip=type=sin:param=0.80,alimiter=limit={tp}dB:level=false,{fade_tail}"
        cmd_fb = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(input_wav),
            "-af", fb_af,
            "-ar", "48000", "-ac", "2", "-sample_fmt", "s32",
            str(flac_output),
        ]
        res = subprocess.run(cmd_fb, capture_output=True, text=True, timeout=300)
    return res


def build_ffmpeg_mp3_cmd(flac_path, mp3_path):
    """Convert FLAC to 320kbps MP3."""
    return [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(flac_path),
        "-codec:a", "libmp3lame", "-b:a", "320k",
        "-ar", "48000",
        str(mp3_path),
    ]


def write_notification(export_dir, session_name, manifest, flac_path, mp3_path, post_stats=None):
    """Write notification.json and production_receipt.json."""
    master_prof = manifest.get("mastering_profile", {
        "lufs": DEFAULT_LUFS,
        "true_peak": DEFAULT_TRUE_PEAK,
        "lra": DEFAULT_LRA,
    })
    notification = {
        "session": session_name,
        "source": manifest.get("source", "dawagent"),
        "album": manifest.get("album", ""),
        "bpm": manifest.get("bpm", 134),
        "key": manifest.get("key", ""),
        "genre": manifest.get("genre", ""),
        "status": "exported",
        "processed_at": datetime.now().isoformat(),
        "exports": [
            {"type": "flac", "path": str(flac_path), "filename": flac_path.name},
        ],
        "stems_processed": manifest.get("stem_count", 0),
        "daw_processing_mode": manifest.get("daw_processing_mode", "unknown"),
        "daw_lv2_active": bool(manifest.get("daw_lv2_active", False)),
        "mastering_profile": master_prof,
        "measured_master": post_stats or {},
    }
    if mp3_path and mp3_path.exists():
        notification["exports"].append(
            {"type": "mp3", "path": str(mp3_path), "filename": mp3_path.name}
        )

    notif_path = export_dir / "notification.json"
    with open(notif_path, "w") as f:
        json.dump(notification, f, indent=2)

    receipt_path = export_dir / "production_receipt.json"
    with open(receipt_path, "w") as f:
        json.dump(notification, f, indent=2)

    log(f"  ✓ Wrote notification.json & production_receipt.json")
    return notif_path


def process_job(session_dir, manifest_path):
    """Process a single handoff job: premaster/mix → 2-pass studio master → export."""
    session_name = session_dir.name

    with open(manifest_path) as f:
        manifest = json.load(f)

    log(f"Processing: {session_name}")
    log(f"  Source: {manifest.get('source', '?')} | BPM: {manifest.get('bpm', '?')} | "
        f"Key: {manifest.get('key', '?')} | Stems: {manifest.get('stem_count', '?')}")

    update_manifest_status(manifest_path, "processing")

    stems = find_stems(session_dir)
    premaster_rel = manifest.get("premaster_filename")
    premaster_local = (session_dir / premaster_rel) if premaster_rel else None

    if not stems and not (premaster_local and premaster_local.exists()):
        log(f"  ✗ No stems or premaster found in {session_dir}")
        update_manifest_status(manifest_path, "failed", {"error": "No stems found in interchange directory"})
        return False

    export_dir = EXPORTS_DIR / session_name
    export_dir.mkdir(parents=True, exist_ok=True)

    flac_output = export_dir / f"{session_name}_MASTER.flac"
    mp3_output = export_dir / f"{session_name}_MASTER.mp3"

    if flac_output.exists() and flac_output.stat().st_size > 10000:
        log(f"  ⏭ Already exported: {flac_output.name}")
        update_manifest_status(manifest_path, "processed")
        return True

    temp_premix = None
    lv2_active = probe_lv2_support()
    daw_mode = "single_stem"
    try:
        # Prefer discrete arranged stems (`daw_stems/*.wav`, including `07_extra_instrument` & `08_custom_sample`)
        # so real per-stem studio DAW/LV2 chains (Calf Saturator/Exciter/VintageDelay/Reverb/BassEnhancer) enhance the mix!
        if len(stems) >= 2:
            log(f"  🎚️ Mixing {len(stems)} discrete stems through studio DAW chains (LV2={lv2_active}): {[s.name for s in stems]}")
            temp_premix = session_dir / "_daw_premix_tmp.wav"
            mix_cmd = build_premix_from_stems(stems, manifest, temp_premix, use_sidechain=True, use_lv2=lv2_active)
            m_res = subprocess.run(mix_cmd, capture_output=True, text=True, timeout=300)
            if m_res.returncode != 0 and lv2_active:
                log(f"  ⚠ LV2 stem chain fallback to native FFmpeg DSP: {m_res.stderr[-180:]}")
                lv2_active = False
                mix_cmd = build_premix_from_stems(stems, manifest, temp_premix, use_sidechain=True, use_lv2=False)
                m_res = subprocess.run(mix_cmd, capture_output=True, text=True, timeout=300)
            if m_res.returncode != 0:
                mix_cmd = build_premix_from_stems(stems, manifest, temp_premix, use_sidechain=False, use_lv2=False)
                m_res = subprocess.run(mix_cmd, capture_output=True, text=True, timeout=300)
            if m_res.returncode == 0 and temp_premix.exists():
                master_input = temp_premix
                daw_mode = "discrete_lv2_daw" if lv2_active else "discrete_ffmpeg_daw"
            elif premaster_local and premaster_local.exists():
                log(f"  ⚠ Discrete premix fallback to unmastered premaster: {premaster_local.name}")
                master_input = premaster_local
                daw_mode = "premaster_fallback"
            else:
                log(f"  ✗ Premix failed: {m_res.stderr[-250:]}")
                update_manifest_status(manifest_path, "failed", {"error": f"Premix failed: {m_res.stderr[-200:]}"})
                return False
        elif premaster_local and premaster_local.exists():
            log(f"  🎚️ Using unmastered 3D sidechain premaster: {premaster_local.name}")
            master_input = premaster_local
            daw_mode = "premaster"
        else:
            log(f"  🎚️ Mastering single stem: {stems[0].name}")
            master_input = stems[0]
            daw_mode = "single_stem"

        manifest["daw_processing_mode"] = daw_mode
        manifest["daw_lv2_active"] = bool(lv2_active)
        manifest["stems_processed_names"] = [s.name for s in stems]

        log(f"  🚀 Running 2-pass linear VØIDRIDE dark nightride mastering...")
        result = master_two_pass(master_input, manifest, flac_output)
        if result.returncode != 0:
            log(f"  ✗ Mastering failed: {result.stderr[-300:]}")
            update_manifest_status(manifest_path, "failed", {"error": f"ffmpeg failed: {result.stderr[-200:]}"})
            return False

        if not flac_output.exists() or flac_output.stat().st_size < 1000:
            log(f"  ✗ Output file missing or empty")
            update_manifest_status(manifest_path, "failed", {"error": "Output file missing or too small"})
            return False

        post_raw = measure_loudness(flac_output)
        post_stats = {}
        if post_raw.get("input_i") is not None:
            post_stats = {
                "integrated_lufs": post_raw.get("input_i"),
                "true_peak_db": post_raw.get("input_tp"),
                "lra": post_raw.get("input_lra"),
            }
            log(f"  📊 Post-Master Verified: {post_stats['integrated_lufs']} LUFS | TP {post_stats['true_peak_db']} dBTP | LRA {post_stats['lra']} LU")

        flac_size_mb = flac_output.stat().st_size / (1024 * 1024)
        log(f"  ✓ FLAC exported: {flac_output.name} ({flac_size_mb:.1f} MB)")

        mp3_cmd = build_ffmpeg_mp3_cmd(flac_output, mp3_output)
        mp3_result = subprocess.run(mp3_cmd, capture_output=True, text=True, timeout=120)
        if mp3_result.returncode == 0 and mp3_output.exists():
            mp3_size_mb = mp3_output.stat().st_size / (1024 * 1024)
            log(f"  ✓ MP3 exported: {mp3_output.name} ({mp3_size_mb:.1f} MB)")
        else:
            log(f"  ⚠ MP3 conversion failed (non-fatal)")
            mp3_output = None

        shutil.copy2(str(manifest_path), str(export_dir / "handoff.json"))
        write_notification(export_dir, session_name, manifest, flac_output, mp3_output, post_stats=post_stats)

        update_manifest_status(manifest_path, "processed", {
            "export_dir": str(export_dir),
            "flac": str(flac_output),
            "mp3": str(mp3_output) if mp3_output else None,
            "measured_master": post_stats,
        })

        log(f"  ✓ Job complete: {session_name}")
        return True

    except subprocess.TimeoutExpired:
        log(f"  ✗ Processing timed out")
        update_manifest_status(manifest_path, "failed", {"error": "Processing timed out"})
        return False
    except Exception as e:
        log(f"  ✗ Unexpected error: {e}")
        update_manifest_status(manifest_path, "failed", {"error": str(e)})
        return False
    finally:
        if temp_premix and temp_premix.exists():
            try:
                temp_premix.unlink()
            except Exception:
                pass


def scan_and_process():
    """Scan for pending jobs and process them."""
    if not SESSIONS_DIR.exists():
        return 0

    processed = 0
    for session_dir in sorted(SESSIONS_DIR.iterdir()):
        if not session_dir.is_dir():
            continue

        manifest_path = session_dir / MANIFEST_NAME
        if not manifest_path.exists():
            continue

        try:
            with open(manifest_path) as f:
                manifest = json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            log(f"⚠ Bad manifest in {session_dir.name}: {e}")
            continue

        status = manifest.get("status", "")
        if status != "pending":
            continue

        if process_job(session_dir, manifest_path):
            processed += 1

    return processed


def main():
    log("=" * 50)
    log("DAWAGENT Studio Auto-Processor starting (2-pass -11.5 LUFS VØIDRIDE)")
    log(f"Sessions: {SESSIONS_DIR}")
    log(f"Exports:  {EXPORTS_DIR}")
    log(f"Poll:     {POLL_INTERVAL}s")
    log("=" * 50)

    initial = scan_and_process()
    if initial:
        log(f"Processed {initial} pending jobs on startup")

    while True:
        time.sleep(POLL_INTERVAL)
        try:
            count = scan_and_process()
            if count:
                log(f"Processed {count} job(s) this cycle")
        except Exception as e:
            log(f"✗ Scan error: {e}")


if __name__ == "__main__":
    main()
