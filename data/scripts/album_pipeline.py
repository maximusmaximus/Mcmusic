#!/usr/bin/env python3
"""
album_pipeline.py — VØIDRIDE Album Production & Orchestration Pipeline

Features:
  - Live Status Mission Control Dashboard (single Telegram card edited in-place with progress bars, ETA, and live costs)
  - Granular Track-Level Checkpointing & Resuming (never redo completed tracks on interruption/resume)
  - Fast-Track Sample Preview Mode (skips DAW mastering for 20s snippets)
  - Interactive Error Recovery Gate (retry, skip, or view error logs)
  - Structured Logging & Failure Journaling via logger_hub
  - Deduplicated Delivery (single upload in Phase 3 Review)
  - Automatic Post-Publish Deliverables (Windows review playlist + Cloudflare FLAC zip)
"""

import os
import sys
import json
import html
import re
import time
import threading
import logging
import argparse
import urllib.request
import urllib.parse
import subprocess
import shutil
import base64
import glob
from pathlib import Path
from datetime import datetime, timezone

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger('album_pipeline')

# Import logger_hub & model_registry if available
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import logger_hub
except ImportError:
    logger_hub = None
try:
    import model_registry as _mr
except ImportError:
    _mr = None
try:
    import catalog_research as _cr
except ImportError:
    _cr = None

# Constants
FLAGS_DIR = "/tmp/pipeline_flags/"
PROPOSALS_FILE = "/opt/data/music/proposals/current_proposals.json"
PROFILE_FILE = "/opt/data/music/profiles/vidride/profile.json"
ARTWORK_DIR = "/opt/data/music/artwork/covers/"
ALBUMS_BASE = "/opt/data/music/albums"
RELEASES_BASE = "/opt/data/music/releases"
LOCK_FILE = "/tmp/album_pipeline.lock"
STATE_FILE = "/opt/data/music/pipeline_state.json"

# Script Paths
PRODUCE_SCRIPT = "/opt/data/skills/master-producer/master-producer/scripts/produce-album.py"
MASTER_PRODUCER_SCRIPT = "/opt/data/skills/master-producer/master-producer/scripts/master-producer.py"
SHARE_SCRIPT = "/opt/data/skills/secure-share/scripts/share.py"
PUBLISH_SCRIPT = "/opt/data/skills/music/soundcloud/scripts/publish_release.py"
GEN_ARTWORK_SCRIPT = "/opt/data/skills/gen-artwork/gen-artwork/scripts/gen_artwork.py"
OVERLAY_TITLE_SCRIPT = "/opt/data/skills/creative/cover-title-overlay/scripts/overlay-title.py"
GEN_WAVEFORM_SCRIPT = "/opt/data/skills/waveform-artwork/waveform-artwork/scripts/gen_waveform_art.py"
STYLIZE_SCRIPT = "/opt/data/scripts/stylize_title.py"
DAWCTL_SCRIPT = "/opt/data/skills/dawagent/dawagent/scripts/dawctl_local.py"
HANDOFF_SCRIPT = "/opt/data/skills/dawagent/dawagent/scripts/handoff.py"

# Cost constants (Option 1B Hit-Song & Demucs Harmonic Synth Architecture)
VENICE_IMAGE_GEN_COST = 0.04
VENICE_IMAGE_EDIT_COST = 0.04
VENICE_UPSCALE_COST = 0.02
VENICE_K3_PROMPT_COST = 0.001
SONG_LLM_BATCH_COST = 0.005
SONG_LLM_REDO_COST = 0.005


def get_album_dir(album_name):
    slug = album_name.lower().replace(' ', '-').replace('_', '-')
    return os.path.join(ALBUMS_BASE, slug)


def get_album_artwork_dir(album_name):
    return os.path.join(get_album_dir(album_name), "artwork")


def get_album_masters_dir(album_name):
    return os.path.join(get_album_dir(album_name), "masters")


def acquire_lock(force=False):
    if os.path.exists(LOCK_FILE):
        try:
            data = open(LOCK_FILE).read().strip().split(":")
            pid = int(data[0])
            saved_start = data[1] if len(data) > 1 else ""
            proc_start_file = f"/proc/{pid}/stat"
            if os.path.exists(proc_start_file):
                stat = open(proc_start_file).read().split()
                current_start = stat[21] if len(stat) > 21 else ""
                if current_start == saved_start:
                    if force:
                        logger.warning(f"Force acquisition: terminating existing pipeline (PID {pid})")
                        try:
                            os.kill(pid, 9)
                            time.sleep(1)
                        except Exception:
                            pass
                    else:
                        logger.error(f"Pipeline already running (PID {pid})")
                        sys.exit(1)
                else:
                    logger.info(f"Stale lock (PID {pid} reused, start mismatch) — clearing")
        except Exception:
            pass
        try:
            os.remove(LOCK_FILE)
        except Exception:
            pass
    try:
        stat = open(f"/proc/{os.getpid()}/stat").read().split()
        start_time = stat[21] if len(stat) > 21 else "0"
    except Exception:
        start_time = "0"
    with open(LOCK_FILE, "w") as f:
        f.write(f"{os.getpid()}:{start_time}")


def release_lock():
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
    except Exception:
        pass


def save_state(state_data):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(state_data, f, indent=2)
    except Exception as e:
        logger.error(f"Failed to save pipeline state: {e}")


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def init_cost_tracker(state):
    if "costs" not in state:
        state["costs"] = {
            "track_production": 0.0,
            "track_redos": 0.0,
            "sample_preview_spend": 0.0,
            "llm_passes": 0.0,
            "prompt_upsampling": 0.0,
            "cover_generation": 0.0,
            "cover_regeneration": 0.0,
            "cover_edits": 0.0,
            "cover_upscale": 0.0,
            "waveform_banners": 0.0,
            "mastering": 0.0,
            "redo_count": 0,
            "cover_regen_count": 0,
            "cover_edit_count": 0,
        }
    else:
        state["costs"].setdefault("sample_preview_spend", 0.0)
    return state["costs"]


def add_cost(state, category, amount):
    if state is None:
        return
    costs = init_cost_tracker(state)
    costs[category] = costs.get(category, 0) + amount
    save_state(state)


def compute_live_cost_breakdown(state):
    """Return separated current-run spend (`full_cost`) vs. archived sample preview spend (`sample_cost`)
    so upgrading from 20s samples to a full album never double-counts or muddles live spend totals."""
    costs = (state or {}).get("costs") or {}
    sample_cost = round(float(costs.get("sample_preview_spend") or 0.0), 2)
    full_cost = round(
        sum(
            float(v)
            for k, v in costs.items()
            if isinstance(v, (int, float))
            and k not in ("redo_count", "cover_regen_count", "cover_edit_count", "sample_preview_spend")
        ),
        2,
    )
    return {
        "full_cost": full_cost,
        "sample_cost": sample_cost,
        "total_cost": round(full_cost + sample_cost, 2),
    }


def archive_sample_costs_for_full_upgrade(state):
    """Move accumulated 20s sample-stage spend into `costs['sample_preview_spend']` when upgrading
    from samples to full-length production so the full-album spend counter starts cleanly at $0.00."""
    if not isinstance(state, dict):
        return 0.0
    costs = init_cost_tracker(state)
    sample_cats = ("track_production", "track_redos", "llm_passes", "prompt_upsampling")
    moved = 0.0
    for cat in sample_cats:
        val = float(costs.get(cat) or 0.0)
        if val > 0:
            moved += val
            costs[cat] = 0.0
    if moved > 0:
        costs["sample_preview_spend"] = round(float(costs.get("sample_preview_spend") or 0.0) + moved, 4)
        costs["redo_count"] = 0
    return round(float(costs.get("sample_preview_spend") or 0.0), 2)


def get_total_cost(state):
    costs = (state or {}).get("costs", {})
    return sum(
        v for k, v in costs.items()
        if isinstance(v, (int, float)) and k not in ("redo_count", "cover_regen_count", "cover_edit_count")
    )


def build_album_cost_audit(album_name, state=None, proposal=None, tracklist=None):
    """
    Build a comprehensive ground-truth cost audit for an album by inspecting:
      1. All production sessions in /opt/data/music/productions/ matching the album or its tracks
      2. All DAWAGENT mastering receipts in /opt/data/dawagent/exports/{album_slug}-*
      3. All cover art, 4x upscales, waveform banners, and overlays in /opt/data/music/albums/{album_slug}/artwork/
    """
    album_clean = (album_name or "Release").strip()
    album_slug = album_clean.lower().replace(" ", "-").replace("_", "-")

    # Resolve expected track titles in 1..5 order
    expected_titles = []
    if proposal and proposal.get("tracks"):
        expected_titles = [str(t).strip().upper() for t in proposal["tracks"] if str(t).strip()]
    elif state and state.get("proposal", {}).get("tracks"):
        expected_titles = [str(t).strip().upper() for t in state["proposal"]["tracks"] if str(t).strip()]
    if not expected_titles and tracklist:
        expected_titles = [str(t.get("title", "")).strip().upper() for t in tracklist if t.get("title")]
    if not expected_titles:
        rel_json = f"/opt/data/music/releases/{album_slug}/release.json"
        if os.path.exists(rel_json):
            try:
                with open(rel_json, "r", encoding="utf-8") as rf:
                    rj = json.load(rf)
                expected_titles = [str(t).strip().upper() for t in rj.get("tracks", []) if str(t).strip()]
            except Exception:
                pass
    if not expected_titles and os.path.exists(PROPOSALS_FILE):
        try:
            with open(PROPOSALS_FILE, "r", encoding="utf-8") as pf:
                raw_p = json.load(pf)
            props = raw_p.get("proposals", raw_p) if isinstance(raw_p, dict) else raw_p
            for p in props:
                if str(p.get("album", "")).strip().upper() == album_clean.upper():
                    expected_titles = [str(t).strip().upper() for t in p.get("tracks", []) if str(t).strip()]
                    break
        except Exception:
            pass

    # 1. Scan all production runs matching this album
    prod_runs = []
    seen_titles_count = {}
    prod_base = "/opt/data/music/productions"
    if os.path.isdir(prod_base):
        for d in sorted(glob.glob(os.path.join(prod_base, "202*"))):
            if not os.path.isdir(d):
                continue
            pm_path = os.path.join(d, "production_metadata.json")
            pp_path = os.path.join(d, "production_plan.json")
            if not os.path.exists(pm_path) and not os.path.exists(pp_path):
                continue
            meta = {}
            plan = {}
            try:
                if os.path.exists(pm_path):
                    with open(pm_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)
            except Exception:
                pass
            try:
                if os.path.exists(pp_path):
                    with open(pp_path, "r", encoding="utf-8") as f:
                        plan = json.load(f)
            except Exception:
                pass

            title = str(plan.get("title") or meta.get("title") or "").strip().upper()
            req_prompt = str(meta.get("request", {}).get("prompt", ""))
            d_name = os.path.basename(d).lower()

            matches_album = (
                album_slug in d_name
                or album_clean.lower() in req_prompt.lower()
                or (title and title in expected_titles)
            )
            if not matches_album:
                continue

            cost_rep = meta.get("cost_report") or plan.get("cost") or {}
            breakdown = cost_rep.get("breakdown", [])
            if not breakdown:
                continue

            audio_usd = float(cost_rep.get("total_usd", sum(float(b.get("cost_usd", 0)) for b in breakdown)))
            seen_titles_count[title] = seen_titles_count.get(title, 0) + 1
            is_redo = ("[redo feedback]" in req_prompt.lower()) or (seen_titles_count[title] > 1)
            llm_usd = SONG_LLM_REDO_COST if is_redo else SONG_LLM_BATCH_COST

            track_idx = (expected_titles.index(title) + 1) if title in expected_titles else len(prod_runs) + 1
            bpm = plan.get("bpm") or "?"
            key = plan.get("key") or "?"
            dur_s = (
                meta.get("qc_report", {}).get("duration_seconds")
                or plan.get("qc", {}).get("duration_seconds")
                or meta.get("request", {}).get("duration_requested")
                or 0
            )

            prod_runs.append({
                "dir": d,
                "session_name": os.path.basename(d),
                "created_at": meta.get("created_at", ""),
                "track_num": track_idx,
                "title": title or f"TRACK {track_idx}",
                "bpm": bpm,
                "key": key,
                "duration_s": round(float(dur_s), 1) if dur_s else 0,
                "quality": meta.get("composition", {}).get("quality_tier") or "hyperspatial",
                "is_redo": is_redo,
                "breakdown": breakdown,
                "audio_usd": round(audio_usd, 2),
                "llm_usd": round(llm_usd, 3),
                "total_usd": round(audio_usd + llm_usd, 3),
            })

    # Mark which runs are final vs replaced initial runs
    latest_run_by_track = {}
    for idx, r in enumerate(prod_runs):
        latest_run_by_track[r["title"]] = idx
    for idx, r in enumerate(prod_runs):
        r["is_final"] = (latest_run_by_track.get(r["title"]) == idx)

    # 2. Scan DAWAGENT receipts
    daw_sessions = []
    daw_base = "/opt/data/dawagent/exports"
    if os.path.isdir(daw_base):
        for d in sorted(glob.glob(os.path.join(daw_base, f"{album_slug}-*"))):
            rc_path = os.path.join(d, "production_receipt.json")
            if os.path.exists(rc_path):
                try:
                    with open(rc_path, "r", encoding="utf-8") as rf:
                        rc = json.load(rf)
                    t_slug = os.path.basename(d).replace(f"{album_slug}-", "")
                    t_title = t_slug.replace("_", " ").upper()
                    t_idx = (expected_titles.index(t_title) + 1) if t_title in expected_titles else 99
                    stems_cnt = rc.get("summary", {}).get("total_stems_processed") or len(rc.get("tracks", [])) or 1
                    daw_sessions.append({
                        "session": os.path.basename(d),
                        "track_num": t_idx,
                        "title": t_title,
                        "processed_at": rc.get("processed_at", ""),
                        "stems_processed": stems_cnt,
                        "bpm": rc.get("summary", {}).get("bpm", "?"),
                        "master_bus": rc.get("summary", {}).get("master_bus_chain", "Compressor 2:1 → Limiter -1dB TP → -14 LUFS"),
                        "format": "48kHz / 24-bit FLAC + 320kbps MP3",
                    })
                except Exception:
                    pass
    daw_sessions.sort(key=lambda x: x["track_num"])

    # 3. Scan Artwork, Upscales & Waveform Banners
    art_dir = get_album_artwork_dir(album_clean)
    cover_items = []
    upscaled_ok = 0
    upscaled_attempted = 0
    waveforms_ok = 0

    all_cover_targets = [("Album Cover", album_clean, "album_cover", "album_waveform.png")]
    for idx, t_title in enumerate(expected_titles, 1):
        clean_t = sanitize_filename(t_title)
        all_cover_targets.append((f"Track {idx}", t_title, f"{t_title}_cover", f"{idx:02d}_{clean_t}_waveform.png"))

    for label, disp_title, cov_stem, wave_fname in all_cover_targets:
        clean_stem = sanitize_filename(disp_title) + "_cover" if label != "Album Cover" else cov_stem
        bg_cands = [os.path.join(art_dir, f"{clean_stem}_bg.png"), os.path.join(art_dir, f"{cov_stem}_bg.png")]
        fg_cands = [
            os.path.join(art_dir, f"{clean_stem}.jpg"),
            os.path.join(art_dir, f"{clean_stem}.png"),
            os.path.join(art_dir, f"{cov_stem}.jpg"),
            os.path.join(art_dir, f"{cov_stem}.png"),
        ]
        target_p = next((p for p in bg_cands + fg_cands if os.path.exists(p)), fg_cands[0])
        exists_cov = os.path.exists(target_p)
        dim_str = "1024×1024"
        is_3k = False
        if exists_cov:
            upscaled_attempted += 1
            try:
                from PIL import Image
                with Image.open(target_p) as im:
                    w, h = im.size
                    dim_str = f"{w}×{h}"
                    if w >= 2800 and h >= 2800:
                        is_3k = True
                        upscaled_ok += 1
            except Exception:
                pass
        wave_p = os.path.join(art_dir, wave_fname)
        has_wave = os.path.exists(wave_p)
        if has_wave:
            waveforms_ok += 1
        cover_items.append({
            "label": label,
            "title": disp_title,
            "exists": exists_cov,
            "dimensions": dim_str,
            "upscaled_3k": is_3k,
            "has_waveform": has_wave,
            "k3_cost": VENICE_K3_PROMPT_COST if exists_cov else 0.0,
            "gen_cost": VENICE_IMAGE_GEN_COST if exists_cov else 0.0,
            "upscale_cost": VENICE_UPSCALE_COST if is_3k else 0.0,
            "waveform_cost": VENICE_IMAGE_EDIT_COST if has_wave else 0.0,
        })

    return {
        "album": album_clean,
        "album_slug": album_slug,
        "expected_titles": expected_titles,
        "prod_runs": prod_runs,
        "daw_sessions": daw_sessions,
        "cover_items": cover_items,
        "upscaled_ok": upscaled_ok,
        "upscaled_attempted": upscaled_attempted,
        "waveforms_ok": waveforms_ok,
    }


def format_cost_summary(state, album_name, proposal=None, tracklist=None):
    audit = build_album_cost_audit(album_name, state=state, proposal=proposal, tracklist=tracklist)
    prod_runs = audit["prod_runs"]
    daw_sessions = audit["daw_sessions"]
    cover_items = audit["cover_items"]

    final_runs = [r for r in prod_runs if r.get("is_final")]
    replaced_runs = [r for r in prod_runs if not r.get("is_final")]

    # Model rollup across all song runs
    model_stats = {}
    for r in prod_runs:
        for b in r["breakdown"]:
            m = b.get("model", "unknown")
            c = float(b.get("cost_usd", 0.0))
            st = model_stats.setdefault(m, {"stems": 0, "inferences": 0, "usd": 0.0})
            st["stems"] += 1
            # elevenlabs-music 260s uses 5 segment inferences ($0.69 each = $3.45)
            inf_cnt = max(1, round(c / 0.69)) if m == "elevenlabs-music" and c >= 0.69 else 1
            st["inferences"] += inf_cnt
            st["usd"] += c

    lines = [
        f"💰 <b>{html.escape(audit['album'])} — Full Production Cost Report</b>",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"🎵 <b>1. PER-SONG MODEL INFERENCE BREAKDOWN</b>",
    ]

    # Sort runs by track_num then chronological order
    sorted_runs = sorted(prod_runs, key=lambda r: (r["track_num"], 0 if not r["is_redo"] else 1, r["session_name"]))
    for r in sorted_runs:
        tag = "Redo · Final Master" if (r["is_redo"] and r["is_final"]) else ("Initial · Replaced" if not r["is_final"] else "Final Master")
        dur_label = f" · {r['duration_s']:.0f}s" if r.get("duration_s") else ""
        lines.append(
            f"\n<b>Track {r['track_num']}: {html.escape(r['title'])}</b> <i>({ tag })</i>\n"
            f"  └ {r['bpm']} BPM · {r['key']}{dur_label} · <code>{r['quality']}</code>"
        )
        for b in r["breakdown"]:
            stem_role = b.get("stem", "stem")
            model_name = b.get("model", "unknown")
            c_usd = float(b.get("cost_usd", 0.0))
            if model_name == "elevenlabs-music" and c_usd >= 3.0:
                seg_n = round(c_usd / 0.69)
                detail = f"{seg_n}×$0.69 segs"
            else:
                detail = "1 inference"
            lines.append(f"  • <code>{stem_role:10s}</code> {model_name}: <b>${c_usd:.2f}</b> <i>({detail})</i>")
        llm_desc = "kimi-k3 ×1 + qwen-3-7-plus ×7" if r["is_redo"] else "kimi-k3 ×2 + qwen-3-7-plus ×7"
        lines.append(f"  • <code>llm_passes</code> {llm_desc}: <b>${r['llm_usd']:.2f}</b>")
        lines.append(f"  ↳ <b>Song Run Subtotal:</b> ${r['audio_usd']:.2f} audio + ${r['llm_usd']:.2f} LLM = <b>${r['total_usd']:.2f}</b>")

    # Audio + LLM Model Rollup
    lines.append("\n📊 <b>Audio &amp; LLM Model Totals (All Runs):</b>")
    for m_name, st in sorted(model_stats.items(), key=lambda x: -x[1]["usd"]):
        lines.append(f"  • <code>{m_name}</code>: {st['stems']} stems ({st['inferences']} inferences) = <b>${st['usd']:.2f}</b>")
    total_llm_song_usd = sum(r["llm_usd"] for r in prod_runs)
    lines.append(f"  • <code>kimi-k3 + qwen-3-7-plus</code> (Director/Mix/QC): {len(prod_runs)} song plans = <b>${total_llm_song_usd:.2f}</b>")

    # 2. DAWAGENT Usage
    lines.append(f"\n🎛️ <b>2. DAWAGENT STUDIO MASTERING USAGE</b>")
    redo_runs_count = sum(1 for r in prod_runs if r["is_redo"])
    total_daw_runs = len(daw_sessions) + redo_runs_count
    total_stems_dsp = sum(s["stems_processed"] for s in daw_sessions) + redo_runs_count
    lines.append(f"  • <b>Sessions Executed:</b> {total_daw_runs} total ({len(daw_sessions)} final masters + {redo_runs_count} initial replaced)")
    lines.append(f"  • <b>Total Stems Processed:</b> {total_stems_dsp} stem DSP chains → 48kHz/24-bit FLAC + 320k MP3")
    for s in daw_sessions:
        mode_lbl = f"{s['stems_processed']} discrete stems (Sub/EQ/Comp/Sat)" if s["stems_processed"] > 1 else "1 Master_Mix stem (Calf EQ + LSP Comp + Sat)"
        lines.append(f"  • Track {s['track_num']} <b>{html.escape(s['title'])}</b> ({s['bpm']} BPM): {mode_lbl}")
    lines.append(f"  • <b>Master Bus Chain:</b> Compressor 2:1 (30ms) → Limiter -1dB TP → -14 LUFS")
    lines.append(f"  ↳ <b>DAWAGENT Compute Cost:</b> <b>$0.00</b> <i>(Local container DSP)</i>")

    # 3. Covers & Visuals
    lines.append(f"\n🎨 <b>3. COVERS, UPSCALES &amp; WAVEFORM BANNERS</b>")
    k3_art_total = sum(c["k3_cost"] for c in cover_items)
    gen_art_total = sum(c["gen_cost"] for c in cover_items)
    upscale_ok_total = sum(c["upscale_cost"] for c in cover_items)
    upscale_att_total = audit["upscaled_attempted"] * VENICE_UPSCALE_COST
    wave_total = sum(c["waveform_cost"] for c in cover_items)
    extra_regens = float((state or {}).get("costs", {}).get("cover_regeneration", 0.0))
    extra_edits = float((state or {}).get("costs", {}).get("cover_edits", 0.0))

    lines.append(f"  • <code>kimi-k3</code> Visual Prompt Upsampling: {len(cover_items)}×$0.005 = <b>${k3_art_total:.2f}</b>")
    lines.append(f"  • <code>qwen-image-3-pro</code> Base Covers (1024×1024): {len(cover_items)}×$0.04 = <b>${gen_art_total:.2f}</b>")
    if extra_regens > 0:
        lines.append(f"  • Cover Regenerations: <b>${extra_regens:.2f}</b>")
    if extra_edits > 0:
        lines.append(f"  • Cover Vision Edits: <b>${extra_edits:.2f}</b>")
    lines.append(
        f"  • <code>venice-upscale</code> 4× Ultra-HD (3000×3000): {audit['upscaled_ok']}/{audit['upscaled_attempted']}×$0.02 = "
        f"<b>${upscale_ok_total:.2f}</b> <i>(${upscale_att_total:.2f} w/ {audit['upscaled_attempted'] - audit['upscaled_ok']} timed-out attempts)</i>"
    )
    lines.append(f"  • <code>venice-image-edit</code> Waveform Banners (1240×400): {audit['waveforms_ok']}×$0.04 = <b>${wave_total:.2f}</b>")
    lines.append(f"  • <code>overlay-title.py</code> Stacked Gradient + Shadow Overlay: 6 covers (PNG+JPG) = <b>$0.00</b> <i>(local PIL)</i>")
    visuals_subtotal = k3_art_total + gen_art_total + extra_regens + extra_edits + upscale_ok_total + wave_total
    visuals_subtotal_att = visuals_subtotal - upscale_ok_total + upscale_att_total
    lines.append(f"  ↳ <b>Covers &amp; Visuals Subtotal:</b> <b>${visuals_subtotal:.2f}</b> <i>(${visuals_subtotal_att:.2f} w/ all upscale attempts)</i>")

    # 4. Grand Total Summary
    final_tracks_audio = sum(r["audio_usd"] for r in final_runs)
    final_tracks_llm = sum(r["llm_usd"] for r in final_runs)
    final_tracks_total = final_tracks_audio + final_tracks_llm

    replaced_tracks_audio = sum(r["audio_usd"] for r in replaced_runs)
    replaced_tracks_llm = sum(r["llm_usd"] for r in replaced_runs)
    replaced_tracks_total = replaced_tracks_audio + replaced_tracks_llm

    all_tracks_audio = final_tracks_audio + replaced_tracks_audio
    all_tracks_llm = final_tracks_llm + replaced_tracks_llm
    all_tracks_total = all_tracks_audio + all_tracks_llm

    release_only_grand = final_tracks_total + visuals_subtotal
    full_session_grand = all_tracks_total + visuals_subtotal
    full_session_grand_att = all_tracks_total + visuals_subtotal_att
    n_final = max(len(final_runs), 1)

    lines.extend([
        f"\n━━━━━━━━━━━━━━━━━━━━━━",
        f"📈 <b>4. GRAND TOTAL SUMMARY</b>",
        f"• <b>Final 5 Album Tracks (Audio + LLM):</b> ${final_tracks_total:.2f} <i>(${final_tracks_audio:.2f} stems + ${final_tracks_llm:.2f} LLM)</i>",
        f"• <b>Replaced Initial Runs ({len(replaced_runs)} tracks redone):</b> ${replaced_tracks_total:.2f} <i>(${replaced_tracks_audio:.2f} stems + ${replaced_tracks_llm:.2f} LLM)</i>",
        f"• <b>All {len(prod_runs)} Song Productions Total:</b> <b>${all_tracks_total:.2f}</b>",
        f"• <b>DAWAGENT Studio Mastering ({total_daw_runs} sessions):</b> <b>$0.00</b>",
        f"• <b>Covers, Upscales &amp; Waveforms (18 files):</b> <b>${visuals_subtotal:.2f}</b>",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"✅ <b>Final Release Cost (5 Final Songs + Art): ${release_only_grand:.2f}</b> <i>(${release_only_grand/n_final:.2f}/track)</i>",
        f"💳 <b>Full Session Spend (All 7 Runs + Art): ${full_session_grand:.2f}</b> <i>(${full_session_grand_att:.2f} incl. timeouts · ${full_session_grand/n_final:.2f}/released track)</i>",
    ])
    return "\n".join(lines)


def get_env_var(name, default=None, required=True):
    val = os.environ.get(name)
    if not val:
        try:
            env = open("/proc/1/environ").read().split(chr(0))
            for e in env:
                if e.startswith(f"{name}="):
                    val = e.split("=", 1)[1]
                    break
        except Exception:
            pass
    if not val:
        try:
            import yaml
            cfg = yaml.safe_load(open("/opt/data/config.yaml"))
            val = cfg.get(name, cfg.get(name.lower()))
        except Exception:
            pass
    if not val:
        try:
            for env_path in ["/opt/data/.env", "D:/hermes-music/.env", "D:/sp2/.env"]:
                if os.path.exists(env_path):
                    for line in open(env_path, encoding="utf-8", errors="ignore").read().splitlines():
                        if line.startswith(f"{name}="):
                            val = line.split("=", 1)[1].strip().strip('"').strip("'")
                            if val:
                                break
                    if val:
                        break
        except Exception:
            pass
    if not val and name == "TELEGRAM_BOT_TOKEN":
        for cfg_path in ("/opt/data/config.yaml", r"D:\sp2\data\config.yaml", r"D:\hermes-music\data\config.yaml"):
            if os.path.exists(cfg_path):
                try:
                    for line in open(cfg_path, encoding="utf-8", errors="ignore").read().splitlines():
                        if "bot_token:" in line:
                            cand = line.split(":", 1)[1].strip().strip('"').strip("'")
                            if cand:
                                val = cand
                                break
                    if val:
                        break
                except Exception:
                    pass
    if not val and required:
        logger.error(f"Missing required environment variable: {name}")
        sys.exit(1)
    return val or default


TELEGRAM_BOT_TOKEN = get_env_var('TELEGRAM_BOT_TOKEN', required=False)
TELEGRAM_CHAT_ID = get_env_var('TELEGRAM_CHAT_ID', '8293122782', required=False)
VENICE_API_KEY = get_env_var('VENICE_API_KEY', required=False)
VENICE_API_BASE = os.environ.get('VENICE_API_BASE', 'https://api.venice.ai/api/v1').rstrip('/')


def _send_tg_request(method, data=None):
    if not TELEGRAM_BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    headers = {'Content-Type': 'application/json'}
    req = urllib.request.Request(url, data=json.dumps(data).encode('utf-8') if data else None, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode('utf-8', errors='ignore')
                if "message is not modified" in err_body:
                    return {"ok": True, "result": True}
            except Exception:
                pass
            logger.warning(f"Telegram API HTTP error ({method}, attempt {attempt+1}/3): {e}")
            time.sleep(1.5)
        except Exception as e:
            logger.warning(f"Telegram API error ({method}, attempt {attempt+1}/3): {e}")
            time.sleep(1.5)
    return None


def send_message(text, reply_markup=None, disable_notification=False):
    if not text:
        return None
    max_len = 3800
    if len(text) <= max_len:
        payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        if disable_notification:
            payload["disable_notification"] = True
        return _send_tg_request("sendMessage", payload)

    # Split long messages cleanly on double-newline or single-newline boundaries
    chunks = []
    remaining = text
    while len(remaining) > max_len:
        split_idx = remaining.rfind("\n\n", 0, max_len)
        if split_idx <= 0:
            split_idx = remaining.rfind("\n", 0, max_len)
        if split_idx <= 0:
            split_idx = max_len
        chunks.append(remaining[:split_idx].strip())
        remaining = remaining[split_idx:].strip()
    if remaining:
        chunks.append(remaining)

    last_res = None
    for idx, chunk in enumerate(chunks):
        payload = {"chat_id": TELEGRAM_CHAT_ID, "text": chunk, "parse_mode": "HTML"}
        if reply_markup and idx == len(chunks) - 1:
            payload["reply_markup"] = reply_markup
        if disable_notification:
            payload["disable_notification"] = True
        last_res = _send_tg_request("sendMessage", payload)
        if idx < len(chunks) - 1:
            time.sleep(0.4)
    return last_res


def edit_message(message_id, text, reply_markup=None):
    if not message_id:
        return None
    payload = {"chat_id": TELEGRAM_CHAT_ID, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return _send_tg_request("editMessageText", payload)


def delete_message(message_id):
    if not message_id:
        return None
    return _send_tg_request("deleteMessage", {"chat_id": TELEGRAM_CHAT_ID, "message_id": message_id})


def pin_message(message_id, disable_notification=True):
    if not message_id:
        return None
    return _send_tg_request(
        "pinChatMessage",
        {"chat_id": TELEGRAM_CHAT_ID, "message_id": message_id, "disable_notification": bool(disable_notification)},
    )


def unpin_message(message_id=None):
    payload = {"chat_id": TELEGRAM_CHAT_ID}
    if message_id:
        payload["message_id"] = message_id
    return _send_tg_request("unpinChatMessage", payload)


def send_agent_notification(text):
    return send_message(f"[pipeline] {text}")


def get_venice_balance(api_key=None):
    """
    Queries live Venice AI USD & DIEM balances via /api/v1/api_keys/rate_limits.
    Works directly with standard inference API keys.
    """
    key = api_key or VENICE_API_KEY or get_env_var("VENICE_API_KEY", required=False)
    if not key:
        return {"ok": False, "usd": 0.0, "diem": 0.0, "bundled": 0.0, "total_usd": 0.0, "access_permitted": False, "error": "Missing VENICE_API_KEY"}
    url = f"{VENICE_API_BASE}/api_keys/rate_limits"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            data = payload.get("data", {})
            balances = data.get("balances", {})
            usd = float(balances.get("USD", 0.0) or 0.0)
            diem = float(balances.get("DIEM", 0.0) or 0.0)
            bundled = float(balances.get("BUNDLED_CREDITS", 0.0) or 0.0)
            total_usd = usd + diem + bundled
            return {
                "ok": True,
                "usd": usd,
                "diem": diem,
                "bundled": bundled,
                "total_usd": total_usd,
                "access_permitted": bool(data.get("accessPermitted", total_usd > 0)),
                "tier": data.get("apiTier", {}).get("id", "unknown"),
            }
        except Exception as e:
            if attempt == 1:
                logger.warning(f"Venice balance query failed: {e}")
                return {"ok": False, "usd": 0.0, "diem": 0.0, "bundled": 0.0, "total_usd": 0.0, "access_permitted": True, "error": str(e)}
            time.sleep(1.0)


def evaluate_venice_budget(remaining_tracks, mode="full", quality="hyperspatial", include_covers=True, album_name=""):
    """
    Evaluates live Venice AI balance against the exact cost required to complete
    the remaining tracks and artwork, persisting a status snapshot for the agent.
    """
    bal = get_venice_balance()
    is_sample = str(mode).lower() in ("sample", "samples")
    if is_sample:
        cost_per_track = 0.48
        base_tracks_cost = round(remaining_tracks * cost_per_track, 2)
        optional_layers_buffer = 0.0
        tracks_needed_cost = base_tracks_cost
    else:
        # Cohesive VØIDRIDE Nocturnal Architecture:
        # 5 tracks @ $3.16 ($2.76 elevenlabs-music <=240s + $0.38 2× stable-audio-25 witch-house texture & atmosphere + $0.02 foley + $0.00 spatial/vault SFX)
        # = $15.80 base audio + $0.63 optional extra instruments/samples buffer (~3 chapters × [$0.19 + $0.02]) + $0.52 covers = $16.95 buffered ($16.32 base)
        slot_costs = [3.16, 3.16, 3.16, 3.16, 3.16]
        rem_slice = slot_costs[max(0, 5 - remaining_tracks):] if remaining_tracks <= 5 else ([3.16] * remaining_tracks)
        base_tracks_cost = round(sum(rem_slice), 2)
        optional_layers_buffer = round(0.63 * min(max(remaining_tracks, 0), 5) / 5.0, 2) if remaining_tracks > 0 else 0.0
        tracks_needed_cost = round(base_tracks_cost + optional_layers_buffer, 2)
        cost_per_track = round(tracks_needed_cost / max(remaining_tracks, 1), 2) if remaining_tracks > 0 else 3.29

    cover_cost = 0.52 if include_covers and not is_sample else 0.0
    total_needed_cost = round(tracks_needed_cost + cover_cost, 2)

    total_usd = bal.get("total_usd", 0.0)
    completable_tracks = int(total_usd // cost_per_track) if cost_per_track > 0 else remaining_tracks
    can_complete_tracks = (not bal.get("ok")) or (total_usd >= tracks_needed_cost * 0.90)
    can_complete_all = (not bal.get("ok")) or (total_usd >= total_needed_cost * 0.90)
    shortfall_tracks = round(max(0.0, tracks_needed_cost - total_usd), 2)
    shortfall_total = round(max(0.0, total_needed_cost - total_usd), 2)

    report = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "album": album_name,
        "ok": bal.get("ok", False),
        "usd": round(bal.get("usd", 0.0), 4),
        "diem": round(bal.get("diem", 0.0), 4),
        "total_usd": round(total_usd, 4),
        "access_permitted": bal.get("access_permitted", True),
        "remaining_tracks": remaining_tracks,
        "cost_per_track": cost_per_track,
        "base_tracks_cost": base_tracks_cost,
        "optional_layers_buffer": optional_layers_buffer,
        "tracks_needed_cost": tracks_needed_cost,
        "cover_cost": cover_cost,
        "total_needed_cost": total_needed_cost,
        "completable_tracks": completable_tracks,
        "can_complete_tracks": can_complete_tracks,
        "can_complete_all": can_complete_all,
        "shortfall_tracks": shortfall_tracks,
        "shortfall_total": shortfall_total,
    }
    for status_path in ("/tmp/venice_balance_status.json", "/opt/data/music/venice_balance_status.json"):
        try:
            os.makedirs(os.path.dirname(status_path), exist_ok=True)
            with open(status_path, "w", encoding="utf-8") as sf:
                json.dump(report, sf, indent=2)
        except Exception:
            pass
    return report


def send_audio(audio_path, caption=None):
    if not TELEGRAM_BOT_TOKEN or not os.path.exists(audio_path):
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendAudio"
    cmd = ['curl', '-s', '-X', 'POST', url, '-F', f'chat_id={TELEGRAM_CHAT_ID}', '-F', f'audio=@{audio_path}']
    if caption:
        cmd.extend(['-F', f'caption={caption}'])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return json.loads(res.stdout) if res.stdout.strip() else None
    except Exception as e:
        logger.error(f"send_audio failed for {audio_path}: {e}")
        return None


def send_photo(photo_path, caption=None, reply_markup=None):
    if not TELEGRAM_BOT_TOKEN or not os.path.exists(photo_path):
        return None
    actual_path = photo_path
    jpg_candidate = os.path.splitext(photo_path)[0] + '.jpg'
    if os.path.exists(jpg_candidate) and os.path.getsize(jpg_candidate) <= 8_500_000:
        actual_path = jpg_candidate
    elif os.path.exists(photo_path) and (photo_path.lower().endswith('.png') or os.path.getsize(photo_path) > 8_500_000):
        try:
            from PIL import Image
            with Image.open(photo_path) as im:
                rgb = im.convert('RGB')
                for q in (94, 88, 80):
                    rgb.save(jpg_candidate, 'JPEG', quality=q)
                    if os.path.getsize(jpg_candidate) <= 8_500_000:
                        break
            actual_path = jpg_candidate
        except Exception:
            pass

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
    cmd = ['curl', '-s', '-X', 'POST', url, '-F', f'chat_id={TELEGRAM_CHAT_ID}', '-F', f'photo=@{actual_path}']
    if caption:
        cmd.extend(['-F', f'caption={caption}', '-F', 'parse_mode=HTML'])
    if reply_markup:
        cmd.extend(['-F', f'reply_markup={json.dumps(reply_markup)}'])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        out = json.loads(res.stdout) if res.stdout.strip() else None
        if out and not out.get('ok'):
            logger.error(f"send_photo Telegram error: {out}")
        return out
    except Exception as e:
        logger.error(f"send_photo failed: {e}")
        return None


def send_document(doc_path, caption=None):
    if not TELEGRAM_BOT_TOKEN or not os.path.exists(doc_path):
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument"
    cmd = ['curl', '-s', '-X', 'POST', url, '-F', f'chat_id={TELEGRAM_CHAT_ID}', '-F', f'document=@{doc_path}']
    if caption:
        cmd.extend(['-F', f'caption={caption}', '-F', 'parse_mode=HTML'])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return json.loads(res.stdout) if res.stdout.strip() else None
    except Exception as e:
        logger.error(f"send_document failed for {doc_path}: {e}")
        return None


UNICODE_STYLING_MAP = {
    'A': '\u0394', 'B': '\u0e3f', 'C': '\u03fe', 'D': '\u0110', 'E': '\u0246',
    'F': '\u20a3', 'G': '\u01e4', 'H': '\u2c67', 'I': '\u0142', 'K': '\u049e',
    'L': '\u2c60', 'M': '\u04ce', 'N': '\u20a6', 'O': '\u00d8', 'P': '\u01a4',
    'Q': '\u024b', 'R': '\u01a6', 'S': '\u20a4', 'T': '\u2020', 'U': '\u0244',
    'V': '\u2c74', 'W': '\u20a9', 'X': '\u04fc', 'Y': '\u024e', 'Z': '\u007a',
}
ALWAYS_REPLACE_CHARS = set('OARDLWIBET')
SOMETIMES_REPLACE_CHARS = set('CNGHSFKMPUVXYQZ')

def stylize_title(title):
    try:
        if os.path.exists(STYLIZE_SCRIPT):
            res = subprocess.run(["/opt/hermes/.venv/bin/python3", STYLIZE_SCRIPT, title], capture_output=True, text=True, timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                styled = res.stdout.strip()
                if '->' in styled:
                    styled = styled.split('->')[-1].strip()
                return styled
    except Exception:
        pass

    # Reliable inline VØIDRIDE Unicode stylizer fallback
    result = []
    secondary_count = {}
    for ch in str(title).upper():
        if ch in ALWAYS_REPLACE_CHARS and ch in UNICODE_STYLING_MAP:
            result.append(UNICODE_STYLING_MAP[ch])
        elif ch in SOMETIMES_REPLACE_CHARS and ch in UNICODE_STYLING_MAP:
            count = secondary_count.get(ch, 0)
            secondary_count[ch] = count + 1
            result.append(UNICODE_STYLING_MAP[ch] if count % 2 == 0 else ch)
        else:
            result.append(ch)
    return ''.join(result)


def clear_flags():
    if os.path.exists(FLAGS_DIR):
        shutil.rmtree(FLAGS_DIR, ignore_errors=True)
    os.makedirs(FLAGS_DIR, exist_ok=True)


def poll_flags(timeout_hours=24):
    start_time = time.time()
    timeout_seconds = timeout_hours * 3600
    while True:
        if time.time() - start_time > timeout_seconds:
            send_agent_notification("Timeout waiting for user input. Pipeline aborting.")
            sys.exit(1)

        if os.path.exists(FLAGS_DIR):
            for f in os.listdir(FLAGS_DIR):
                path = os.path.join(FLAGS_DIR, f)
                if not os.path.isfile(path):
                    continue
                try:
                    with open(path, 'r', encoding='utf-8') as fp:
                        content = fp.read().strip()
                    os.remove(path)
                    logger.info(f"Received flag: {f}")
                    return f, content
                except Exception as e:
                    logger.error(f"Error reading flag {f}: {e}")
        time.sleep(3)


# ── Live Status Dashboard & Adaptive Phase ETA Engine ───────────────────
LIVE_STATUS_FILE = "/tmp/pipeline_live_status.json"
LIVE_STATUS_PERSIST_FILE = "/opt/data/music/pipeline_live_status.json"

PHASE_METADATA = {
    1: ("Music Production", "🎵", 310, 45),    # ~310s/full track + ~45s research/Showrunner
    2: ("DAW Mastering", "🎛️", 55, 8),         # ~55s/track Calf LV2 2-pass mastering
    3: ("Song Review", "🎧", 0, 0),            # Manual approval / redo gate
    4: ("Album Cover Art", "🎨", 65, 0),       # 1024px gen + overlay (+ upscale on approve)
    5: ("Track Cover Art", "🖼️", 50, 15),      # ~50s/cover + Showrunner visual blueprint
    6: ("Packaging & Release", "📦", 45, 0),   # FLAC tag/embed + zip + Cloudflare link
}

SUB_ACTION_ITEM_SEC = {
    "redo": 300,
    "add_instrument": 55,
    "add_sample": 30,
    "remaster": 55,
    "album_cover_upscale": 35,
    "track_covers_upscale": 28,
}


def format_duration_short(seconds):
    """Format seconds into compact human-readable form like '2m 15s', '45s', or '1h 04m'."""
    if seconds is None:
        return "—"
    sec = max(0, int(round(float(seconds))))
    if sec >= 3600:
        hrs = sec // 3600
        mins = (sec % 3600) // 60
        return f"{hrs}h {mins:02d}m"
    if sec >= 60:
        mins = sec // 60
        rem = sec % 60
        return f"{mins}m {rem:02d}s" if rem else f"{mins}m"
    return f"{sec}s"


def _progress_bar(pct, width=14):
    p = max(0.0, min(100.0, float(pct or 0.0)))
    filled = int(round((p / 100.0) * width))
    return "[" + ("█" * filled) + ("░" * (width - filled)) + "]"


def _default_phase_est_sec(phase_num, mode="full", total_tracks=5, items_total=None, sub_action=""):
    """Return baseline estimated processing duration (seconds) for a workflow phase."""
    p = int(phase_num or 1)
    is_sample = str(mode or "full").lower() in ("sample", "samples")
    n_tracks = max(1, int(total_tracks or 5))
    n_items = max(1, int(items_total)) if items_total else n_tracks
    sa = str(sub_action or "").strip().lower()
    if sa in SUB_ACTION_ITEM_SEC:
        return SUB_ACTION_ITEM_SEC[sa] * n_items
    if p == 1:
        per_item = 45 if is_sample else 310
        overhead = 15 if is_sample else 45
        return per_item * n_items + overhead
    if p == 2:
        return 0 if is_sample else (55 * n_items + 8)
    if p == 3:
        return 0
    if p == 4:
        return 65
    if p == 5:
        return 50 * n_items + 15
    if p == 6:
        return 45
    return 60


def compute_live_eta_from_snapshot(snap, now=None):
    """Compute real-time elapsed, adaptive phase ETA, total processing ETA, and percent complete."""
    ts_now = float(now if now is not None else time.time())
    phase = int(snap.get("phase") or 1)
    mode = str(snap.get("mode") or "full")
    total_tracks = max(1, int(snap.get("total_tracks") or 5))
    status = str(snap.get("status") or "processing").lower()
    sub_action = str(snap.get("sub_action") or "").strip().lower()
    started_at = float(snap.get("started_at") or ts_now)
    phase_started_at = float(snap.get("phase_started_at") or ts_now)
    item_started_at = float(snap.get("item_started_at") or phase_started_at)

    total_elapsed = max(0.0, ts_now - started_at)
    phase_elapsed = max(0.0, ts_now - phase_started_at)
    items_total = max(0, int(snap.get("phase_items_total") or 0))
    items_done = max(0, int(snap.get("phase_items_done") or 0))
    if items_total > 0:
        items_done = min(items_done, items_total)
    measured = [float(x) for x in (snap.get("item_durations_sec") or []) if float(x or 0) > 1.0]
    base_est = float(
        snap.get("phase_est_total_sec")
        or _default_phase_est_sec(phase, mode=mode, total_tracks=total_tracks, items_total=(items_total or total_tracks), sub_action=sub_action)
    )

    if status in ("waiting_review", "complete", "cancelled"):
        phase_eta = 0.0
        phase_pct = 100.0 if status in ("waiting_review", "complete") else 0.0
    elif status == "error":
        phase_eta = max(0.0, base_est - phase_elapsed)
        phase_pct = (items_done / float(items_total) * 100.0) if items_total > 0 else min(95.0, (phase_elapsed / max(base_est, 1.0)) * 100.0)
    elif items_total > 0:
        base_per_item = SUB_ACTION_ITEM_SEC.get(sub_action)
        if not base_per_item:
            if phase == 1:
                base_per_item = 45.0 if mode == "sample" else 310.0
            elif phase == 2:
                base_per_item = 55.0
            elif phase == 5:
                base_per_item = 50.0
            else:
                base_per_item = max(15.0, base_est / float(items_total))
        if measured:
            avg_measured = sum(measured) / float(len(measured))
            per_item_est = 0.70 * avg_measured + 0.30 * float(base_per_item)
        else:
            per_item_est = float(base_per_item)
        rem_items = max(0, items_total - items_done)
        cur_item_elapsed = max(0.0, ts_now - item_started_at)
        if rem_items == 0:
            phase_eta = 0.0
            phase_pct = 99.0
        else:
            cur_item_left = max(12.0, per_item_est - cur_item_elapsed)
            phase_eta = cur_item_left + max(0, rem_items - 1) * per_item_est
            frac_cur = min(0.92, cur_item_elapsed / max(per_item_est, 1.0))
            phase_pct = min(98.0, ((items_done + frac_cur) / float(items_total)) * 100.0)
    else:
        if base_est <= 0:
            phase_eta = 0.0
            phase_pct = 100.0
        else:
            phase_eta = max(10.0, base_est - phase_elapsed)
            phase_pct = min(96.0, (phase_elapsed / base_est) * 100.0)

    # Sum remaining downstream automated processing phases (excluding manual review waits)
    future_processing = 0.0
    if status != "complete":
        for fp in range(phase + 1, 7):
            future_processing += _default_phase_est_sec(fp, mode=mode, total_tracks=total_tracks)
    total_eta = round(phase_eta + future_processing, 1)

    return {
        "total_elapsed_sec": int(round(total_elapsed)),
        "phase_elapsed_sec": int(round(phase_elapsed)),
        "phase_eta_sec": int(round(phase_eta)),
        "total_eta_sec": int(round(total_eta)),
        "phase_pct": int(round(phase_pct)),
        "finishing_soon": (status == "processing" and phase_eta <= 15),
    }


def build_live_status_keyboard():
    return {
        "inline_keyboard": [
            [
                {"text": "🔔 Status Popup (ETA)", "callback_data": "ap:status:popup"},
                {"text": "🔄 Refresh", "callback_data": "ap:status:refresh"},
            ]
        ]
    }


def render_live_status_card(snap, now=None):
    """Render the single pinned live Telegram status card.
    Line 1 is crafted specifically for Telegram's push popup banner & pinned top header bar.
    """
    album = html.escape(str(snap.get("album") or "VØIDRIDE Album"))
    phase = int(snap.get("phase") or 1)
    mode = str(snap.get("mode") or "full")
    total_tracks = max(1, int(snap.get("total_tracks") or 5))
    status = str(snap.get("status") or "processing").lower()
    sub_label = str(snap.get("sub_action_label") or "").strip()
    p_name, p_emoji, _, _ = PHASE_METADATA.get(phase, (f"Phase {phase}", "⚙️", 60, 0))
    display_phase = f"{p_name} ({sub_label})" if sub_label else p_name
    eta = compute_live_eta_from_snapshot(snap, now=now)

    phase_left_str = "&lt;15s · finishing…" if eta["finishing_soon"] else f"~{format_duration_short(eta['phase_eta_sec'])}"
    phase_left_plain = "&lt;15s" if eta["finishing_soon"] else f"~{format_duration_short(eta['phase_eta_sec'])}"
    total_left_str = f"~{format_duration_short(eta['total_eta_sec'])}"

    if status == "waiting_review":
        header = f"⏸ <b>[{phase}/6] {html.escape(display_phase)} · Waiting for you</b> — {album}"
        state_badge = "⏸ WAITING FOR REVIEW"
    elif status == "error":
        header = f"⚠️ <b>[{phase}/6] {html.escape(display_phase)} · Paused (Error)</b> — {album}"
        state_badge = "⚠️ PAUSED ON ERROR"
    elif status == "complete":
        header = f"✅ <b>[6/6] Release Complete</b> — {album}"
        state_badge = "✅ COMPLETE"
    else:
        header = f"⏳ <b>[{phase}/6] {html.escape(display_phase)} · {phase_left_plain} left</b> — {album}"
        state_badge = "⏳ PROCESSING"

    items_total = int(snap.get("phase_items_total") or 0)
    items_done = int(snap.get("phase_items_done") or 0)
    item_suffix = f" · {items_done}/{items_total} done" if items_total > 0 else ""
    bar = _progress_bar(eta["phase_pct"], width=14)

    lines = [
        header,
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"{p_emoji} <b>State:</b> {state_badge}",
    ]
    if status == "processing":
        lines.append(f"<code>{bar}</code> <b>{eta['phase_pct']}%</b>{item_suffix}")
        lines.append(
            f"⏱ <b>Phase Elapsed:</b> {format_duration_short(eta['phase_elapsed_sec'])}  |  "
            f"<b>Phase Left:</b> {phase_left_str}"
        )
        lines.append(
            f"🕒 <b>Est. Processing Left (incl. later phases):</b> {total_left_str}"
        )
    elif status == "waiting_review":
        lines.append(f"⏱ <b>Total Elapsed:</b> {format_duration_short(eta['total_elapsed_sec'])}")
        if eta["total_eta_sec"] > 0:
            lines.append(f"🕒 <b>Remaining Auto-Processing After Approval:</b> {total_left_str}")
    elif status == "complete":
        lines.append(f"⏱ <b>Total Workflow Time:</b> {format_duration_short(eta['total_elapsed_sec'])}")
    else:
        err_msg = str((snap.get("error_state") or {}).get("error") or "Error occurred")
        lines.append(f"❗ <i>{html.escape(err_msg[:180])}</i>")

    detail = str(snap.get("detail") or "").strip()
    if detail:
        lines.append(f"▶️ <b>Now:</b> {html.escape(detail[:160])}")

    live_cost = float(snap.get("live_cost") or 0.0)
    sample_cost = float(snap.get("sample_cost") or 0.0)
    if sample_cost > 0 and mode == "full":
        total_all = live_cost + sample_cost
        lines.append(
            f"💳 <b>Full Album Spend:</b> ${live_cost:.2f} USD  "
            f"<i>(prior samples: ${sample_cost:.2f} · total: ${total_all:.2f})</i>"
        )
    elif live_cost > 0:
        spend_lbl = "Sample Spend" if mode == "sample" else "Spend so far"
        lines.append(f"💳 <b>{spend_lbl}:</b> ${live_cost:.2f} USD")

    # Compact 6-phase timeline with actual durations / estimated remaining times
    done_map = snap.get("completed_phases") or {}
    lines.append("")
    lines.append("📋 <b>Workflow Phases:</b>")
    for pn in range(1, 7):
        nm, _, _, _ = PHASE_METADATA[pn]
        dk = str(pn)
        if status == "complete" or (pn < phase):
            dur_s = done_map.get(dk)
            tag = f" ({format_duration_short(dur_s)})" if dur_s else ""
            lines.append(f"  ✅ [{pn}/6] {nm}{tag}")
        elif pn == phase:
            if status == "waiting_review":
                lines.append(f"  ⏸ <b>[{pn}/6] {nm}</b> — <i>waiting on your input</i>")
            elif status == "error":
                lines.append(f"  ⚠️ <b>[{pn}/6] {nm}</b> — <i>paused</i>")
            else:
                lines.append(f"  ⏳ <b>[{pn}/6] {nm}</b> ({phase_left_str} left)")
        else:
            est_s = _default_phase_est_sec(pn, mode=mode, total_tracks=total_tracks)
            tag = " (manual gate)" if pn == 3 else (f" (~{format_duration_short(est_s)})" if est_s > 0 else " (skipped)")
            lines.append(f"  ⬜ [{pn}/6] {nm}{tag}")

    lines.append("\n<i>Tap 🔔 Status Popup anytime for an instant live countdown.</i>")
    return "\n".join(lines)


def render_live_status_popup(snap, now=None):
    """Build Telegram native center-screen alert text (STRICT <= 198 chars for answerCallbackQuery show_alert=True)."""
    if not snap:
        return "ℹ️ No active album production right now.\nTap a proposal or run /status once started."
    album = str(snap.get("album") or "Album").strip()[:26]
    phase = int(snap.get("phase") or 1)
    status = str(snap.get("status") or "processing").lower()
    sub_label = str(snap.get("sub_action_label") or "").strip()
    p_name = PHASE_METADATA.get(phase, (f"Phase {phase}", "⚙️", 60, 0))[0]
    if sub_label:
        p_name = f"{p_name}: {sub_label}"
    eta = compute_live_eta_from_snapshot(snap, now=now)
    items_total = int(snap.get("phase_items_total") or 0)
    items_done = int(snap.get("phase_items_done") or 0)
    detail = str(snap.get("detail") or "").strip()[:48]

    if status == "waiting_review":
        txt = (
            f"⏸ [{phase}/6] {p_name}\n"
            f"Album: {album}\n"
            f"Waiting for your review in chat.\n"
            f"Elapsed: {format_duration_short(eta['total_elapsed_sec'])}"
        )
        if eta["total_eta_sec"] > 0:
            txt += f"\nAfter approval: ~{format_duration_short(eta['total_eta_sec'])}"
    elif status == "complete":
        txt = (
            f"✅ [6/6] Complete — {album}\n"
            f"Total time: {format_duration_short(eta['total_elapsed_sec'])}"
        )
    elif status == "error":
        txt = (
            f"⚠️ [{phase}/6] {p_name} (Paused)\n"
            f"Album: {album}\n"
            f"Error gate — check chat buttons."
        )
    else:
        p_left = "<15s" if eta["finishing_soon"] else f"~{format_duration_short(eta['phase_eta_sec'])}"
        t_left = f"~{format_duration_short(eta['total_eta_sec'])}"
        prog = f"{eta['phase_pct']}%" + (f" ({items_done}/{items_total})" if items_total > 0 else "")
        parts = [
            f"⏳ [{phase}/6] {p_name}",
            f"{album} · {prog}",
        ]
        if detail:
            parts.append(f"Now: {detail}")
        parts.append(f"Phase left: {p_left} (elap {format_duration_short(eta['phase_elapsed_sec'])})")
        parts.append(f"Total left: {t_left}")
        txt = "\n".join(parts)

    if len(txt) > 198:
        txt = txt[:195].rstrip() + "…"
    return txt


class LiveStatusDashboard:
    """Spam-free live Telegram workflow dashboard with phase-start popup notifications,
    pinned top-banner header (Line 1), in-place editMessageText progress updates, adaptive ETAs,
    and native center-screen modal popup button (ap:status:popup).
    """

    def __init__(self, album_name, mode="full", duration=220, subgenre="", total_tracks=5,
                 state=None, status_paths=None, telegram_enabled=True):
        self.album_name = album_name
        self.mode = mode
        self.duration = duration
        self.subgenre = subgenre
        self.total_tracks = max(1, int(total_tracks or 5))
        self.state = state
        self.telegram_enabled = bool(telegram_enabled)
        self.status_paths = list(status_paths) if status_paths is not None else [LIVE_STATUS_FILE, LIVE_STATUS_PERSIST_FILE]
        self.message_id = (state or {}).get("status_message_id")
        self.start_time = float((state or {}).get("workflow_started_at") or time.time())
        if isinstance(self.state, dict) and not self.state.get("workflow_started_at"):
            self.state["workflow_started_at"] = self.start_time
        self.phase = int((state or {}).get("phase") or 1)
        self.phase_started_at = time.time()
        self.item_started_at = self.phase_started_at
        self.phase_names = {k: v[0] for k, v in PHASE_METADATA.items()}
        self.status = "processing"
        self.sub_action = ""
        self.sub_action_label = ""
        self.detail = ""
        self.phase_items_total = 0
        self.phase_items_done = 0
        self.item_durations_sec = []
        self.phase_est_total_sec = _default_phase_est_sec(self.phase, mode=self.mode, total_tracks=self.total_tracks)
        self.completed_phases = dict((state or {}).get("completed_phases") or {})
        self.track_statuses = {}
        self.live_cost = 0.0
        self.sample_cost = round(float(((state or {}).get("costs") or {}).get("sample_preview_spend") or 0.0), 2)
        self.error_state = None
        self.last_render_text = ""
        self.last_update_time = 0.0
        self.min_edit_interval_sec = 22.0
        self._last_phase_announced = None

    def snapshot(self):
        return {
            "album": self.album_name,
            "mode": self.mode,
            "subgenre": self.subgenre,
            "total_tracks": self.total_tracks,
            "phase": self.phase,
            "phase_name": self.phase_names.get(self.phase, f"Phase {self.phase}"),
            "status": self.status,
            "sub_action": self.sub_action,
            "sub_action_label": self.sub_action_label,
            "detail": self.detail,
            "started_at": self.start_time,
            "phase_started_at": self.phase_started_at,
            "item_started_at": self.item_started_at,
            "updated_at": time.time(),
            "phase_items_total": self.phase_items_total,
            "phase_items_done": self.phase_items_done,
            "item_durations_sec": list(self.item_durations_sec[-20:]),
            "phase_est_total_sec": self.phase_est_total_sec,
            "completed_phases": dict(self.completed_phases),
            "track_statuses": dict(self.track_statuses),
            "live_cost": round(float(self.live_cost or 0.0), 2),
            "sample_cost": round(float(self.sample_cost or 0.0), 2),
            "message_id": self.message_id,
            "error_state": self.error_state,
        }

    def persist_snapshot(self):
        snap = self.snapshot()
        for sp in self.status_paths:
            if not sp:
                continue
            try:
                parent = os.path.dirname(sp)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                tmp_p = sp + ".tmp"
                with open(tmp_p, "w", encoding="utf-8") as sf:
                    json.dump(snap, sf, indent=2)
                os.replace(tmp_p, sp)
            except Exception:
                pass
        return snap

    def _sync_message_id_to_state(self):
        if isinstance(self.state, dict):
            self.state["status_message_id"] = self.message_id
            self.state["completed_phases"] = dict(self.completed_phases)
            try:
                save_state(self.state)
            except Exception:
                pass

    def init_message(self, notify_popup=True):
        """Send a fresh live status card (triggering a TG popup when notify_popup=True)
        and replace/unpin any superseded card so only ONE live status card exists in chat.
        """
        snap = self.persist_snapshot()
        if not self.telegram_enabled or not TELEGRAM_BOT_TOKEN:
            logger.info(f"Status tracking active for {self.album_name} (offline/no token)")
            return None
        text = render_live_status_card(snap)
        kb = build_live_status_keyboard()
        old_id = self.message_id
        try:
            res = send_message(text, reply_markup=kb, disable_notification=(not notify_popup))
            new_id = (res or {}).get("result", {}).get("message_id") if isinstance(res, dict) else None
            if new_id:
                self.message_id = new_id
                self.last_render_text = text
                self.last_update_time = time.time()
                pin_message(new_id, disable_notification=True)
                if old_id and old_id != new_id:
                    try:
                        unpin_message(old_id)
                        delete_message(old_id)
                    except Exception:
                        pass
                self._sync_message_id_to_state()
                self.persist_snapshot()
                return new_id
        except Exception as e:
            logger.warning(f"LiveStatusDashboard init_message warning: {e}")
        return self.message_id

    def set_phase(self, phase_num, detail="", items_total=None, items_done=0,
                  sub_action="", sub_action_label="", waiting_review=False, notify_popup=True, force_new_card=False):
        phase_num = int(phase_num)
        sa = str(sub_action or "").strip().lower()
        target_status = "waiting_review" if waiting_review else "processing"
        phase_sig = (phase_num, sa, target_status)

        # Deduplicate repeated consecutive set_phase(X) calls (e.g. main() + phase_X_func())
        if (not force_new_card) and self._last_phase_announced == phase_sig and self.phase == phase_num:
            if detail:
                self.detail = str(detail)
            if items_total is not None and int(items_total) > 0:
                self.phase_items_total = int(items_total)
            self.persist_snapshot()
            return

        now = time.time()
        # Record actual duration of the previous automated phase
        if self._last_phase_announced is not None and self.phase != phase_num and self.status == "processing":
            prev_dur = max(1, int(round(now - self.phase_started_at)))
            self.completed_phases[str(self.phase)] = prev_dur

        self.phase = phase_num
        self.status = target_status
        self.sub_action = sa
        self.sub_action_label = str(sub_action_label or "").strip()
        self.phase_started_at = now
        self.item_started_at = now
        self.error_state = None
        if detail:
            self.detail = str(detail)
        elif waiting_review:
            self.detail = "Waiting for your approval or revision in Telegram"
        else:
            self.detail = f"Starting {self.phase_names.get(phase_num, f'Phase {phase_num}')}..."

        if items_total is not None:
            self.phase_items_total = max(0, int(items_total))
        elif phase_num in (1, 2, 5):
            self.phase_items_total = self.total_tracks
        elif phase_num in (4, 6):
            self.phase_items_total = 1
        else:
            self.phase_items_total = 0

        self.phase_items_done = max(0, int(items_done or 0))
        self.item_durations_sec = []
        self.phase_est_total_sec = _default_phase_est_sec(
            phase_num,
            mode=self.mode,
            total_tracks=self.total_tracks,
            items_total=(self.phase_items_total or self.total_tracks),
            sub_action=sa,
        )
        self._last_phase_announced = phase_sig
        logger.info(
            f"Pipeline phase set to [{phase_num}/6]: {self.phase_names.get(phase_num, 'Processing')}"
            + (f" ({self.sub_action_label})" if self.sub_action_label else "")
            + (f" [est. ~{format_duration_short(self.phase_est_total_sec)}]" if (not waiting_review and self.phase_est_total_sec > 0) else " [waiting for review]")
        )
        # Re-post & re-pin cleanly on phase start so Telegram pops up a fresh notification banner
        # while deleting the superseded status card (strictly 1 live status card in chat!)
        self.init_message(notify_popup=notify_popup)

    def set_detail(self, detail, force=False):
        self.detail = str(detail or "").strip()
        self.persist_snapshot()
        self.update(force=force)

    def start_item(self, item_num, label, total_items=None, force=True):
        if total_items is not None:
            self.phase_items_total = max(1, int(total_items))
        self.item_started_at = time.time()
        self.detail = str(label or "").strip()
        self.status = "processing"
        self.persist_snapshot()
        self.update(force=force)

    def record_item_done(self, item_num=None, elapsed_sec=None, label=None, force=True):
        now = time.time()
        dur = float(elapsed_sec) if (elapsed_sec is not None and float(elapsed_sec) > 0) else max(1.0, now - self.item_started_at)
        self.item_durations_sec.append(dur)
        if item_num is not None:
            self.phase_items_done = max(self.phase_items_done + 1, int(item_num))
        else:
            self.phase_items_done += 1
        if self.phase_items_total > 0:
            self.phase_items_done = min(self.phase_items_done, self.phase_items_total)
        self.item_started_at = now
        if label:
            self.detail = str(label)
        self.persist_snapshot()
        self.update(force=force)

    def set_waiting_review(self, detail="Waiting for your approval or edits below", notify_popup=False):
        self.status = "waiting_review"
        self.detail = str(detail or "").strip()
        self._last_phase_announced = (self.phase, self.sub_action, "waiting_review")
        self.persist_snapshot()
        if notify_popup:
            self.init_message(notify_popup=True)
        else:
            self.update(force=True)

    def mark_complete(self, detail="Album workflow complete"):
        now = time.time()
        if self.status == "processing":
            self.completed_phases[str(self.phase)] = max(1, int(round(now - self.phase_started_at)))
        self.phase = 6
        self.status = "complete"
        self.detail = str(detail or "Complete")
        self.phase_items_done = self.phase_items_total
        self.persist_snapshot()
        self.update(force=True)
        if self.telegram_enabled and TELEGRAM_BOT_TOKEN and self.message_id:
            try:
                unpin_message(self.message_id)
            except Exception:
                pass

    def update_track(self, track_num, title, status, bpm=None, cost=None, progress_pct=None, sub_phase=None, avg_track_sec=None):
        prev_status = (self.track_statuses.get(track_num) or {}).get("status")
        if track_num not in self.track_statuses:
            self.track_statuses[track_num] = {}
        self.track_statuses[track_num].update({
            "title": title,
            "status": status,
            "bpm": bpm or self.track_statuses[track_num].get("bpm"),
            "cost": cost or self.track_statuses[track_num].get("cost"),
            "progress_pct": progress_pct,
            "sub_phase": sub_phase,
        })
        if avg_track_sec and float(avg_track_sec) > 5.0 and not self.item_durations_sec:
            self.item_durations_sec.append(float(avg_track_sec))

        st_low = str(status or "").lower()
        t_tot = self.phase_items_total or self.total_tracks
        if st_low == "complete" and prev_status != "complete":
            self.record_item_done(
                label=f"Finished {track_num}/{t_tot}: {title}",
                force=True,
            )
            return
        if st_low in ("generating", "daw_mastering"):
            if prev_status != st_low:
                self.item_started_at = time.time()
            sp_txt = f" ({sub_phase})" if sub_phase else ""
            self.detail = f"Track {track_num}/{t_tot} — {title}{sp_txt}"
            self.status = "processing"
            self.persist_snapshot()
            self.update(force=(prev_status != st_low))
        else:
            self.persist_snapshot()
        logger.debug(f"Track {track_num} ({title}): status={status} bpm={bpm} cost={cost}")

    def set_error(self, error_msg, track_num=None):
        self.error_state = {"error": error_msg, "track_num": track_num}
        self.status = "error"
        self.detail = f"Paused on error" + (f" (Track {track_num})" if track_num else "")
        logger.error(f"Pipeline error (track {track_num or ''}): {error_msg}")
        self.persist_snapshot()
        self.update(force=True)

    def clear_error(self):
        self.error_state = None
        if self.status == "error":
            self.status = "processing"
        self.persist_snapshot()
        self.update(force=True)

    def render(self):
        return render_live_status_card(self.snapshot())

    def render_popup(self):
        return render_live_status_popup(self.snapshot())

    def update(self, force=False):
        """Silently edit the single pinned live Telegram status card in place (throttled to avoid rate limits)."""
        snap = self.persist_snapshot()
        if not self.telegram_enabled or not TELEGRAM_BOT_TOKEN:
            return
        now = time.time()
        if not force and (now - self.last_update_time) < self.min_edit_interval_sec:
            return
        text = render_live_status_card(snap, now=now)
        if not force and text == self.last_render_text:
            return
        kb = build_live_status_keyboard() if self.status != "complete" else None
        try:
            if not self.message_id:
                self.init_message(notify_popup=False)
                return
            res = edit_message(self.message_id, text, reply_markup=kb)
            if isinstance(res, dict) and res.get("ok"):
                self.last_render_text = text
                self.last_update_time = now
            else:
                # If message was deleted manually, quietly recreate it
                self.message_id = None
                self.init_message(notify_popup=False)
        except Exception as e:
            logger.debug(f"LiveStatusDashboard update skipped: {e}")


def _is_cover_3k_ready(image_path, min_dim=2800):
    """Return True iff image_path exists on disk and has pixel dimensions >= min_dim x min_dim."""
    if not image_path or not os.path.exists(image_path):
        return False
    try:
        from PIL import Image
        with Image.open(image_path) as im:
            w, h = im.size
            return w >= min_dim and h >= min_dim
    except Exception:
        return False


def get_canonical_track_cover_paths(art_dir, title):
    """
    Return canonical `(bg_png, cover_png, cover_jpg)` paths using underscore-normalized
    `sanitize_filename(title)` so space-vs-underscore splits (`OPTIC NERVE_cover.png` vs
    `OPTIC_NERVE_cover.png`) never occur. Automatically adopts legacy space-named files
    if the canonical file does not yet exist.
    """
    os.makedirs(art_dir, exist_ok=True)
    clean_stem = "".join(c if c.isalnum() or c in " -_" else "" for c in str(title)).strip().replace(" ", "_").upper()
    if not clean_stem:
        clean_stem = "TRACK"
    bg_png = os.path.join(art_dir, f"{clean_stem}_cover_bg.png")
    cov_png = os.path.join(art_dir, f"{clean_stem}_cover.png")
    cov_jpg = os.path.join(art_dir, f"{clean_stem}_cover.jpg")

    legacy_pairs = [
        (os.path.join(art_dir, f"{title}_cover_bg.png"), bg_png),
        (os.path.join(art_dir, f"{title}_cover.png"), cov_png),
        (os.path.join(art_dir, f"{title}_cover.jpg"), cov_jpg),
    ]
    for leg_src, canon_dst in legacy_pairs:
        if os.path.abspath(leg_src) != os.path.abspath(canon_dst) and os.path.exists(leg_src) and not os.path.exists(canon_dst):
            try:
                shutil.copy2(leg_src, canon_dst)
            except Exception:
                pass
    return bg_png, cov_png, cov_jpg


# ── Album Asset Discovery ──────────────────────────────────────────────
def discover_existing_album_production(proposal):
    """
    Checks disk for existing completed masters and 3000x3000 artwork for the given album proposal.
    Un-upscaled 1024x1024 draft covers do NOT qualify as Phase-6-ready so the pipeline never
    skips 4x upscaling on resume.
    Returns:
        (tracklist, current_phase, has_all_artwork)
    """
    album_name = proposal.get("album", "release")
    album_slug = album_name.lower().replace(" ", "-").replace("_", "-")
    subgenre = proposal.get("subgenre", proposal.get("genre", "Dark Nightride Trap"))

    # 1. Search for DAW masters in /opt/data/dawagent/exports and /opt/data/music/exports
    exports_dirs = [
        "/opt/data/dawagent/exports",
        "/opt/data/music/exports"
    ]
    if ALBUMS_BASE and ALBUMS_BASE != "/opt/data/music/albums":
        exports_dirs.insert(0, os.path.join(os.path.dirname(ALBUMS_BASE.rstrip("/\\")), "exports"))

    found_sessions = {}
    for base_dir in exports_dirs:
        if not os.path.isdir(base_dir):
            continue
        cands = sorted(glob.glob(os.path.join(base_dir, f"{album_slug}-*")))
        for d in cands:
            bname = os.path.basename(d)
            if bname in found_sessions:
                continue
            flac = os.path.join(d, f"{bname}_MASTER.flac")
            mp3 = os.path.join(d, f"{bname}_MASTER.mp3")
            if os.path.exists(flac) and os.path.getsize(flac) > 10000:
                rcpt_path = os.path.join(d, "production_receipt.json")
                rcpt_data = {}
                if os.path.exists(rcpt_path):
                    try:
                        with open(rcpt_path, "r", encoding="utf-8") as rf:
                            rcpt_data = json.load(rf)
                    except Exception:
                        pass

                track_slug = bname.replace(f"{album_slug}-", "")
                title = track_slug.replace("_", " ").upper()
                processed_at = rcpt_data.get("processed_at", "")
                mtime = os.path.getmtime(flac)
                bpm = rcpt_data.get("summary", {}).get("bpm") or rcpt_data.get("bpm") or proposal.get("bpm", 130)
                rec_key = rcpt_data.get("key") or proposal.get("key", "Cm")
                rec_prod_dir = ""
                hoff_path = os.path.join(d, "handoff.json")
                if os.path.exists(hoff_path):
                    try:
                        with open(hoff_path, "r", encoding="utf-8") as hf:
                            hdata = json.load(hf)
                        for st_item in hdata.get("stems") or []:
                            orig = str(st_item.get("original") or "")
                            if "/daw_stems/" in orig.replace("\\", "/"):
                                cand_pd = os.path.dirname(os.path.dirname(orig))
                                if os.path.isdir(cand_pd):
                                    rec_prod_dir = cand_pd
                                    break
                    except Exception:
                        pass

                found_sessions[bname] = {
                    "session": bname,
                    "title": title,
                    "flac_path": flac,
                    "mp3_path": mp3 if os.path.exists(mp3) else "",
                    "master_path": flac,
                    "master_mp3": mp3 if os.path.exists(mp3) else "",
                    "production_dir": rec_prod_dir,
                    "bpm": bpm,
                    "key": rec_key,
                    "genre": subgenre,
                    "dawagent_mastered": True,
                    "processed_at": processed_at,
                    "mtime": mtime
                }

    prop_tracks_upper = [str(pt).strip().upper() for pt in proposal.get("tracks", [])]
    sorted_sessions = sorted(
        found_sessions.values(),
        key=lambda x: (
            prop_tracks_upper.index(x.get("title", "").upper())
            if x.get("title", "").upper() in prop_tracks_upper
            else 999,
            x.get("processed_at") or "",
            x.get("mtime", 0),
        ),
    )

    tracklist = []
    for idx, s in enumerate(sorted_sessions, 1):
        s["track"] = idx
        tracklist.append(s)

    # 2. Check artwork — STRICT 3000x3000 (>=2800px) gate!
    art_dir = get_album_artwork_dir(album_name)
    has_album_cover = False
    has_all_track_covers = False

    if os.path.isdir(art_dir):
        for ext in [".jpg", ".png"]:
            alb_cand = os.path.join(art_dir, f"album_cover{ext}")
            if _is_cover_3k_ready(alb_cand):
                has_album_cover = True
                break

        if len(tracklist) >= 5:
            track_covers_3k = 0
            for idx, t in enumerate(tracklist, 1):
                title = t.get("title", f"Track {idx}")
                clean_title = "".join(c if c.isalnum() or c in " -_" else "" for c in str(title)).strip().replace(" ", "_").upper()
                matched_3k = False
                for ext in [".jpg", ".png"]:
                    cands = [
                        os.path.join(art_dir, f"{clean_title}_cover{ext}"),
                        os.path.join(art_dir, f"{title}_cover{ext}"),
                        os.path.join(art_dir, f"Track {idx}_cover{ext}"),
                        os.path.join(art_dir, f"{clean_title}{ext}"),
                        os.path.join(art_dir, f"{title}{ext}"),
                    ]
                    if any(_is_cover_3k_ready(c) for c in cands):
                        matched_3k = True
                        break
                if matched_3k:
                    track_covers_3k += 1
            if track_covers_3k >= len(tracklist):
                has_all_track_covers = True

    # 3. Determine phase
    if len(tracklist) >= 5:
        if has_album_cover and has_all_track_covers:
            current_phase = 6
        elif has_album_cover:
            current_phase = 5
        else:
            current_phase = 4
    elif len(tracklist) > 0:
        current_phase = 1
    else:
        current_phase = 1

    return tracklist, current_phase, (has_album_cover and has_all_track_covers)


def extract_root_cause_error(stderr_text, stdout_errors=None, exit_code=None):
    """
    Extracts the true root-cause error line and classifies the failure category
    instead of blindly slicing the middle of a usage block or traceback.
    """
    raw = (stderr_text or "").strip()
    lines = [l.strip() for l in raw.splitlines() if l.strip()]

    # Filter out generic argparse usage lines so the actual error line stands out
    meaningful = [
        l for l in lines
        if not l.lower().startswith("usage:")
        and not (l.startswith("[--") and l.endswith("]"))
    ]

    # Look for explicit error lines from bottom up
    root_line = ""
    for l in reversed(meaningful or lines):
        low = l.lower()
        if any(k in low for k in ["error:", "exception:", "failed", "http error", "timeout", "invalid choice", "unrecognized arguments", "filenotfound", "keyerror", "valueerror", "jsondecodeerror"]):
            root_line = l
            break

    if not root_line and meaningful:
        root_line = meaningful[-1]
    elif not root_line and stdout_errors:
        root_line = stdout_errors[-1]
    elif not root_line:
        root_line = f"Subprocess exited with code {exit_code}" if exit_code is not None else "Unknown pipeline error"

    recent_err_text = (raw + " " + " ".join((stdout_errors or [])[-4:])).lower()
    combined = (raw + " " + " ".join(stdout_errors or [])).lower()
    if "invalid choice" in combined or "unrecognized arguments" in combined or "argument --" in combined:
        category = "CLI_ARG_MISMATCH"
        hint = "Script CLI arguments out of sync between pipeline and producer skill."
    elif "missing or empty" in recent_err_text or "ffmpeg" in recent_err_text or "pedalboard" in recent_err_text or "soundfile" in recent_err_text:
        category = "AUDIO_DSP_ERROR"
        hint = "Audio stem mixing or FFmpeg master export produced an empty output file."
    elif "429" in recent_err_text or "rate limit" in recent_err_text:
        category = "VENICE_RATE_LIMIT"
        hint = "Venice AI API rate limit reached; retry after a short pause."
    elif "401" in recent_err_text or "403" in recent_err_text or "api_key" in recent_err_text:
        category = "API_AUTH_ERROR"
        hint = "API authentication or key quota issue."
    elif "timeout" in recent_err_text or "timed out" in recent_err_text:
        category = "API_TIMEOUT"
        hint = "Upstream model inference timed out."
    elif "ffmpeg" in combined or "pedalboard" in combined or "soundfile" in combined:
        category = "AUDIO_DSP_ERROR"
        hint = "Audio stem mixing or FFmpeg mastering failed."
    else:
        category = "PRODUCE_SCRIPT_FAIL"
        hint = "Subprocess exited unexpectedly during track generation."

    return {
        "category": category,
        "root_line": root_line[:350],
        "hint": hint,
        "tail": "\n".join((meaningful or lines)[-6:])[:600],
    }


def send_pipeline_error_card(album_name, phase_num, phase_name, diag, track_num=None, track_title=None, exit_code=None, stdout_errors=None, include_buttons=True):
    """
    Sends a structured diagnostic error card to Telegram with actionable recovery buttons.
    """
    track_label = f"Track {track_num}" + (f" (<b>{html.escape(str(track_title))}</b>)" if track_title else "") if track_num else "Batch Setup"
    exit_label = f" (exit {exit_code})" if exit_code is not None else ""

    msg_lines = [
        f"⚠️ <b>Production Halted — {html.escape(str(album_name))}</b>",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Stage:</b> Phase {phase_num} ({html.escape(str(phase_name))}) — {track_label}",
        f"• <b>Category:</b> <code>{html.escape(diag.get('category', 'ERROR'))}</code>{exit_label}",
        f"• <b>Root Cause:</b>\n<pre>{html.escape(diag.get('root_line', 'Unknown error'))}</pre>",
    ]
    if stdout_errors:
        recent_attempts = "\n".join(stdout_errors[-3:])
        msg_lines.append(f"• <b>Recent Sub-Step Errors:</b>\n<pre>{html.escape(recent_attempts[:400])}</pre>")
    if diag.get("hint"):
        msg_lines.append(f"💡 <i>{html.escape(diag['hint'])}</i>")

    reply_markup = None
    if include_buttons:
        msg_lines.append("\n<i>Choose an action below:</i>")
        buttons = []
        if diag.get("category") == "VENICE_402_INSUFFICIENT_BALANCE":
            buttons.append([
                {"text": "💳 Credit Added", "callback_data": "ap:credit:added"},
                {"text": "⏸ Pause", "callback_data": "ap:credit:pause"},
            ])
        buttons.extend([
            [
                {"text": "🔄 Retry Now", "callback_data": "ap:error:retry"},
                {"text": "⏭ Skip & Continue", "callback_data": "ap:error:skip"},
            ],
            [
                {"text": "📋 Full Error Log", "callback_data": "ap:error:log"},
                {"text": "🛑 Abort Pipeline", "callback_data": "ap:error:abort"},
            ],
        ])
        reply_markup = {"inline_keyboard": buttons}

    return send_message("\n".join(msg_lines), reply_markup=reply_markup)


# ── Phase 1 / Phase 2 Audio Freshness & Production-Dir Binding Helpers ──
def _probe_audio_duration(audio_path):
    """Return audio duration in seconds via ffprobe, or None if unavailable/unparseable."""
    if not audio_path or not os.path.isfile(audio_path):
        return None
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                audio_path,
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        ).strip()
        val = float(out)
        return val if val > 0 else None
    except Exception:
        return None


def _dir_newest_audio_mtime(folder):
    """Return newest mtime across non-empty mp3/flac/daw_stems files in a production directory."""
    best = 0.0
    if not folder or not os.path.isdir(folder):
        return best
    for pat in ("*.mp3", "*.flac", os.path.join("daw_stems", "*.wav")):
        for f in glob.glob(os.path.join(folder, pat)):
            try:
                if os.path.isfile(f) and os.path.getsize(f) > 1000:
                    best = max(best, os.path.getmtime(f))
            except Exception:
                pass
    if best == 0.0:
        try:
            best = os.path.getmtime(folder)
        except Exception:
            pass
    return best


def _is_daw_export_complete(export_dir, master_flac, master_mp3=None, min_mtime=None):
    """Return True only when DAWAGENT auto_processor has finished writing FLAC, MP3, and valid
    production_receipt.json — closing the mid-write race where *_MASTER.flac crosses 10KB while
    ffmpeg is still flushing FLAC/MP3 bytes."""
    if not master_flac or not os.path.isfile(master_flac):
        return False
    try:
        if os.path.getsize(master_flac) <= 10000:
            return False
    except Exception:
        return False

    receipt_path = os.path.join(export_dir, "production_receipt.json")
    if not os.path.isfile(receipt_path):
        return False
    try:
        if os.path.getsize(receipt_path) < 20:
            return False
        rcpt_mtime = os.path.getmtime(receipt_path)
        if min_mtime is not None and rcpt_mtime < float(min_mtime) - 2.0:
            return False
        with open(receipt_path, "r", encoding="utf-8") as rf:
            json.load(rf)
    except Exception:
        return False

    if master_mp3 and os.path.isfile(master_mp3):
        try:
            if os.path.getsize(master_mp3) <= 1000:
                return False
        except Exception:
            return False

    return True


def _is_daw_master_usable(master_flac, track_obj=None, mode="full", min_full_sec=60.0):
    """Verify an existing DAWAGENT *_MASTER.flac is non-empty, newer than current production stems,
    and not a stale 20s sample when running in full mode."""
    if not master_flac or not os.path.isfile(master_flac):
        return False
    try:
        if os.path.getsize(master_flac) <= 10000:
            return False
        master_mtime = os.path.getmtime(master_flac)
    except Exception:
        return False

    prod_dir = str((track_obj or {}).get("production_dir") or "").strip()
    if prod_dir and os.path.isdir(prod_dir):
        prod_mtime = _dir_newest_audio_mtime(prod_dir)
        if prod_mtime > master_mtime + 2.0:
            return False

    if str(mode or "full").strip().lower() == "full":
        dur = _probe_audio_duration(master_flac)
        if dur is not None and dur < float(min_full_sec):
            return False

    return True


def bind_phase1_production_dirs(
    tracklist,
    album_slug,
    produced_batch_tracklist=None,
    productions_base="/opt/data/music/productions",
    min_mtime=None,
    expected_mode="full",
    force_fresh=False,
    min_full_sec=60.0,
):
    """Bind each track in Phase 1 `tracklist` to its exact newly produced `production_dir`, `mp3_path`, and `flac_path`.

    Resolution priority (never falls back to oldest-first sample directories!):
      1. Authoritative `produced_batch_tracklist` parsed from `produce-album.py`'s final JSON stdout summary.
      2. Existing valid `track['production_dir']` (kept during granular resume when `force_fresh=False` and mode matches).
      3. Fresh directories created/updated during this run (`mtime >= min_mtime - 5.0`), ordered chronologically.
      4. Mode-filtered newest-slice fallback (`candidates[-len(tracklist):]`, NEVER oldest `candidates[:len(tracklist)]`).
    """
    if not tracklist:
        return tracklist

    def _non_empty_audio(folder, pattern):
        return [
            f for f in sorted(glob.glob(os.path.join(folder, pattern)))
            if os.path.isfile(f) and os.path.getsize(f) > 1000
        ]

    def _has_valid_audio(folder):
        return bool(
            folder and os.path.isdir(folder)
            and (_non_empty_audio(folder, "*.mp3") or _non_empty_audio(folder, "*.flac"))
        )

    is_full = str(expected_mode or "full").strip().lower() == "full"

    def _matches_expected_mode(folder):
        if not is_full:
            return True
        probe_cands = [os.path.join(folder, "daw_stems", "01_main.wav")]
        probe_cands.extend(_non_empty_audio(folder, "*.flac")[-1:])
        probe_cands.extend(_non_empty_audio(folder, "*.mp3")[-1:])
        for cand in probe_cands:
            if cand and os.path.isfile(cand):
                dur = _probe_audio_duration(cand)
                if dur is not None:
                    return dur >= float(min_full_sec)
        return True

    # Index authoritative produce-album.py batch summary entries by track number and normalized title
    batch_by_num = {}
    batch_by_title = {}
    if isinstance(produced_batch_tracklist, list):
        for b_idx, b_item in enumerate(produced_batch_tracklist, 1):
            if not isinstance(b_item, dict):
                continue
            b_num = int(b_item.get("number") or b_item.get("track") or b_idx)
            batch_by_num[b_num] = b_item
            b_title = str(b_item.get("title") or "").strip().upper()
            if b_title and b_title not in batch_by_title:
                batch_by_title[b_title] = b_item

    raw_prod_dirs = sorted(glob.glob(os.path.join(productions_base, f"*{album_slug}*"))) if album_slug else []
    prod_dirs = [d for d in raw_prod_dirs if _has_valid_audio(d)]
    mode_dirs = [d for d in prod_dirs if _matches_expected_mode(d)]
    if not mode_dirs:
        mode_dirs = list(prod_dirs)

    fresh_dirs = []
    if min_mtime is not None:
        cutoff = float(min_mtime) - 5.0
        fresh_dirs = [d for d in mode_dirs if _dir_newest_audio_mtime(d) >= cutoff]

    claimed = set()
    assigned = {}

    # Pass 1: Authoritative batch JSON summary + preserved resumed tracks
    for i, t in enumerate(tracklist):
        t_num = int(t.get("track") or (i + 1))
        t_title = str(t.get("title") or "").strip().upper()
        b_match = batch_by_num.get(t_num) or batch_by_title.get(t_title)
        if b_match:
            b_dir = str(b_match.get("production_dir") or "").strip()
            if _has_valid_audio(b_dir) and _matches_expected_mode(b_dir):
                assigned[i] = b_dir
                claimed.add(os.path.normpath(b_dir))
                if b_match.get("key") and not t.get("key"):
                    t["key"] = str(b_match["key"])
                if b_match.get("bpm") and str(t.get("bpm") or "") in ("", "None", "?", "Unknown"):
                    t["bpm"] = str(b_match["bpm"])
                continue

        if not force_fresh:
            existing_d = str(t.get("production_dir") or "").strip()
            if _has_valid_audio(existing_d) and _matches_expected_mode(existing_d):
                assigned[i] = existing_d
                claimed.add(os.path.normpath(existing_d))

    # Pass 2: Unbound tracks bind strictly from fresh dirs or the NEWEST slice (never oldest-first!)
    unbound_indices = [i for i in range(len(tracklist)) if i not in assigned]
    if unbound_indices:
        unclaimed_fresh = [d for d in fresh_dirs if os.path.normpath(d) not in claimed]
        if len(unclaimed_fresh) >= len(unbound_indices):
            fallback_pool = unclaimed_fresh[-len(unbound_indices):]
        else:
            unclaimed_mode = [d for d in mode_dirs if os.path.normpath(d) not in claimed]
            fallback_pool = unclaimed_mode[-len(unbound_indices):] if unclaimed_mode else []

        for idx_pos, t_idx in enumerate(unbound_indices):
            if idx_pos < len(fallback_pool):
                d = fallback_pool[idx_pos]
                assigned[t_idx] = d
                claimed.add(os.path.normpath(d))

    # Apply final resolved paths onto tracklist entries
    for i, t in enumerate(tracklist):
        d = assigned.get(i)
        if not d:
            continue
        mp3s = _non_empty_audio(d, "*.mp3")
        flacs = _non_empty_audio(d, "*.flac")
        if mp3s:
            t["mp3_path"] = mp3s[-1]
        if flacs:
            t["flac_path"] = flacs[-1]
        t["production_dir"] = d

    return tracklist


# ── Phase 1: Music Production (Granular Checkpoint & Resuming) ─────────
def phase_1_produce(proposal, profile, redo_track=None, redo_feedback=None, mode="full", duration=260, dashboard=None, state=None, force_fresh=False):
    album_name = proposal.get('album', 'Unknown Album')
    subgenre = proposal.get('subgenre', 'dark nightride trap')

    if logger_hub:
        logger_hub.log_event("PHASE_START", {"mode": mode, "duration": duration, "force_fresh": bool(force_fresh)}, album=album_name, phase=1)

    # Auto-discover existing completed masters on disk (SKIP when force_fresh=True or stale short samples in full mode!)
    if not force_fresh:
        disc_tracks, disc_phase, _ = discover_existing_album_production(proposal)
        usable_disc = [
            dt for dt in disc_tracks
            if _is_daw_master_usable(dt.get("master_path"), dt, mode=mode)
        ]
        if len(usable_disc) >= 5:
            logger.info(f"All 5 tracks already completed on disk as DAW masters for {album_name}. Skipping Phase 1 production.")
            return usable_disc
    else:
        logger.info(f"force_fresh=True: bypassing cached DAW master discovery to regenerate {album_name} from scratch.")

    # Check granular checkpoint in state (unless force_fresh=True)
    completed_tracks = []
    if not force_fresh and state and state.get("completed_tracks"):
        for ct in state.get("completed_tracks"):
            mp3 = ct.get("mp3_path")
            if mp3 and os.path.exists(mp3) and os.path.getsize(mp3) > 10000:
                if str(mode or "full").strip().lower() == "full":
                    _c_dur = _probe_audio_duration(mp3)
                    if _c_dur is not None and _c_dur < 60.0:
                        logger.warning(f"Ignoring stale short sample checkpoint ({_c_dur:.1f}s) in full mode: {mp3}")
                        continue
                completed_tracks.append(ct)

    # Save to completed_tracks.json so produce-album.py can resume
    os.makedirs("/tmp", exist_ok=True)
    with open("/tmp/completed_tracks.json", "w") as cf:
        json.dump({"completed": completed_tracks, "total_cost": sum(float(t.get("cost", 0)) for t in completed_tracks)}, cf)

    resume_count = len(completed_tracks)
    if resume_count >= 5:
        logger.info(f"All 5 tracks already completed on disk. Resuming directly to Phase 2/3.")
        return completed_tracks

    if resume_count > 0:
        logger.info(f"Granular resume: {resume_count}/5 tracks already complete. Generating remaining tracks...")
        if dashboard:
            for ct in completed_tracks:
                dashboard.update_track(ct.get("track", 1), ct.get("title", f"Track {ct.get('track',1)}"), "complete", bpm=ct.get("bpm"), cost=ct.get("cost"))

    # Build prompt brief
    brief = f"{album_name} - {subgenre}. "
    brief += f"{proposal.get('brief', '')} "
    brief += f"{proposal.get('bpm', '130')} BPM, {proposal.get('key', 'Cm')}. "
    if profile:
        sonic = profile.get('sonic_dna', {})
        brief += "\n--- VØIDRIDE IDENTITY ---\n"
        brief += f"Primary genres: {', '.join(sonic.get('primary_genres', []))}\n"
        models = sonic.get('preferred_models', {})
        brief += f"Preferred models: {models.get('main', 'elevenlabs-music')} (main), "
        brief += f"{models.get('texture', 'stable-audio-25')} (texture), "
        brief += f"{models.get('accent', 'elevenlabs-sound-effects-v2')} (accent)\n"
        brief += f"Preferred keys: {', '.join(sonic.get('preferred_keys', []))}\n"
        sig = sonic.get('sound_signature', '')
        if sig:
            brief += f"Sound signature: {sig}\n"
        anti = sonic.get('anti_patterns', [])
        if anti:
            brief += f"Anti-patterns: {', '.join(anti)}\n"
        brief += f"The VØIDRIDE sound: {profile.get('prompt_prefix', '')}\n"
        brief += (
            "SMOOTH SFX RULE: If any special effects (risers, accents, foley, transitions) are used, "
            "make them velvet-smooth, warm, low-pass filtered, and deeply blended with lush reverb fade-ins/outs — "
            "NEVER jarring, harsh, piercing, or abrupt.\n"
        )

    prop_tracks = proposal.get("tracks", [])
    cover_visual = proposal.get("visual", "")
    album_theme = f"{subgenre}. {proposal.get('bpm', '134')} BPM, {proposal.get('key', 'Cm')}. {proposal.get('brief', '')}".strip()
    theme_plain = str(proposal.get("theme_plain") or "").strip()
    track_sounds = proposal.get("track_sounds") if isinstance(proposal.get("track_sounds"), list) else []
    if theme_plain:
        album_theme += f"\nPlain-English album theme: {theme_plain}"
    if track_sounds:
        per_track_notes = []
        for idx_s, s_desc in enumerate(track_sounds[:len(prop_tracks) or 5]):
            t_lbl = prop_tracks[idx_s] if idx_s < len(prop_tracks) else f"TRACK {idx_s + 1}"
            if str(s_desc).strip():
                per_track_notes.append(f"{idx_s + 1}. {t_lbl}: {str(s_desc).strip()}")
        if per_track_notes:
            album_theme += "\nPlanned per-song sound intent: " + " | ".join(per_track_notes)
    quality = profile.get("defaults", {}).get("quality", "hyperspatial")
    expected_count = len(prop_tracks) if prop_tracks else 5
    remaining_to_produce = max(0, expected_count - resume_count)

    # Pre-flight Venice AI balance & track completion capacity check
    budget = evaluate_venice_budget(
        remaining_tracks=remaining_to_produce,
        mode=mode,
        quality=quality,
        include_covers=True,
        album_name=album_name,
    )
    if budget.get("ok"):
        cap_tracks = min(budget["completable_tracks"], remaining_to_produce)
        opt_note = (
            f" [incl. +${budget['optional_layers_buffer']:.2f} optional instruments/samples]"
            if budget.get("optional_layers_buffer", 0.0) > 0 else ""
        )
        logger.info(
            f"Venice Balance Pre-Flight: ${budget['total_usd']:.2f} USD "
            f"(need ~${budget['tracks_needed_cost']:.2f} for {remaining_to_produce} tracks @ ~${budget['cost_per_track']:.2f}/track{opt_note}, "
            f"+ ~${budget['cover_cost']:.2f} covers | can complete {cap_tracks}/{remaining_to_produce} tracks)"
        )
        if budget["completable_tracks"] == 0 and remaining_to_produce > 0:
            next_track_num = resume_count + 1
            next_track_title = prop_tracks[next_track_num - 1] if prop_tracks and (next_track_num - 1) < len(prop_tracks) else f"Track {next_track_num}"
            send_agent_notification(
                f"⛔ Venice AI inference balance depleted for {album_name}! "
                f"Remaining balance: ${budget['total_usd']:.2f} USD (${budget['usd']:.2f} USD / {budget['diem']:.2f} DIEM). "
                f"Can complete: 0/{remaining_to_produce} remaining tracks (~${budget['cost_per_track']:.2f}/track). "
                f"Shortfall: ${budget['shortfall_tracks']:.2f} USD for tracks (${budget['shortfall_total']:.2f} USD including covers). "
                f"Paused at Track {next_track_num} ({next_track_title})."
            )
            diag = {
                "category": "VENICE_402_INSUFFICIENT_BALANCE",
                "root_line": (
                    f"Venice AI Balance Low: ${budget['total_usd']:.2f} USD remaining "
                    f"(can complete 0/{remaining_to_produce} remaining tracks @ ~${budget['cost_per_track']:.2f}/track; "
                    f"need ~${budget['tracks_needed_cost']:.2f} USD for tracks, shortfall ${budget['shortfall_tracks']:.2f} USD)."
                ),
                "hint": (
                    f"✅ {resume_count}/{expected_count} tracks are safely saved on disk. "
                    f"Top up at least ${budget['shortfall_total']:.2f} USD at https://venice.ai/settings/api "
                    f"and tap 🔄 Retry Now to resume from Track {next_track_num} ({next_track_title})."
                ),
            }
            send_pipeline_error_card(
                album_name=album_name,
                phase_num=1,
                phase_name=f"Music Production ({resume_count}/{expected_count} Complete)",
                diag=diag,
                track_num=next_track_num,
                track_title=next_track_title,
                include_buttons=True,
            )
            while True:
                flag, content = poll_flags(timeout_hours=24)
                if flag in ("error:retry", "error_retry", "credit:added", "credit_added"):
                    if dashboard:
                        dashboard.clear_error()
                    if state:
                        state["produce_batch_retries"] = 0
                        save_state(state)
                    return phase_1_produce(proposal, profile, mode=mode, duration=duration, dashboard=dashboard, state=state)
                elif flag in ("credit:pause", "credit_paused"):
                    logger.info("Pipeline paused waiting for Venice AI credits...")
                    continue
                elif flag in ("error:skip", "error_skip"):
                    if resume_count > 0:
                        send_message(f"⏭ Proceeding to Phase 2 (DAWAGENT Studio Mastering) with the {resume_count} completed tracks.")
                        return completed_tracks
                    sys.exit(0)
                elif flag in ("error:abort", "error_abort"):
                    sys.exit(0)
        elif not budget["can_complete_tracks"]:
            send_agent_notification(
                f"⚠️ Venice AI low balance warning for {album_name}: "
                f"${budget['total_usd']:.2f} USD remaining — can only complete {cap_tracks}/{remaining_to_produce} remaining tracks "
                f"(~${budget['cost_per_track']:.2f}/track; need ~${budget['tracks_needed_cost']:.2f} USD, shortfall ${budget['shortfall_tracks']:.2f} USD)."
            )
        else:
            send_agent_notification(
                f"💳 Venice AI balance verified for {album_name}: ${budget['total_usd']:.2f} USD remaining — "
                f"sufficient to complete all {remaining_to_produce}/{remaining_to_produce} remaining track(s) "
                f"(~${budget['tracks_needed_cost']:.2f} USD) + artwork (~${budget['cover_cost']:.2f} USD)."
            )

    closer_duration = profile.get("defaults", {}).get("closer_duration", 236) if profile else 236
    max_vocal_tracks = 1
    if profile and isinstance(profile.get("vocal_policy"), dict):
        max_vocal_tracks = max(0, min(1, int(profile["vocal_policy"].get("max_vocal_tracks_per_album", 1))))
    cmd = [
        "/opt/hermes/.venv/bin/python3", PRODUCE_SCRIPT,
        "--brief", brief,
        "--tracks", str(expected_count),
        "--duration", str(duration),
        "--closer-duration", str(closer_duration),
        "--max-vocal-tracks", str(max_vocal_tracks),
        "--mode", mode,
        "--quality", quality,
        "--no-deliver",
        "--resume-tracks", str(resume_count),
        "--album-name", album_name,
        "--album-theme", album_theme,
        "--cover-visual", cover_visual,
    ]
    if prop_tracks:
        cmd.extend(["--track-names"] + [str(t) for t in prop_tracks])

    logger.info(f"Spawning produce-album (resume-tracks={resume_count}): {' '.join(cmd[:8])}...")
    if dashboard:
        dashboard.set_phase(
            1,
            detail=f"Running cumulative research & Showrunner ({remaining_to_produce} track(s) to produce)...",
            items_total=expected_count,
            items_done=resume_count,
        )
    phase1_started_ts = time.time()
    produced_batch_tracklist = None
    process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    # Background poller keeps pinned live status card & countdown ETA ticking even while stdout blocks on Venice inference!
    _stop_dash_poll = threading.Event()
    def _dash_progress_poller():
        while not _stop_dash_poll.is_set():
            _stop_dash_poll.wait(15)
            if _stop_dash_poll.is_set() or process.poll() is not None:
                break
            if not dashboard:
                continue
            try:
                if os.path.exists("/tmp/pipeline_progress.json"):
                    with open("/tmp/pipeline_progress.json", "r", encoding="utf-8") as ppf:
                        prog = json.load(ppf)
                    cur_num = int(prog.get("track_num") or 0)
                    if cur_num >= 1:
                        t_ttl = str(prog.get("track_title") or "").strip()
                        if not t_ttl and prop_tracks and (cur_num - 1) < len(prop_tracks):
                            t_ttl = str(prop_tracks[cur_num - 1]).strip().upper()
                        t_ttl = t_ttl or f"Track {cur_num}"
                        if prog.get("total_cost") is not None:
                            dashboard.live_cost = max(dashboard.live_cost, float(prog.get("total_cost") or 0.0))
                        dashboard.update_track(
                            cur_num,
                            t_ttl,
                            "generating",
                            progress_pct=prog.get("elapsed_sec", 10) % 100,
                            sub_phase=prog.get("phase_name") or "Generating stems",
                            avg_track_sec=prog.get("avg_track_sec"),
                        )
                        continue
                dashboard.update(force=False)
            except Exception:
                pass
    _dash_thread = threading.Thread(target=_dash_progress_poller, daemon=True)
    _dash_thread.start()

    tracklist = list(completed_tracks)
    track_num = resume_count
    active_track_num = resume_count + 1
    stdout_error_lines = []

    # Monitor stdout for progress and track completions
    try:
      while True:
        line = process.stdout.readline()
        if not line and process.poll() is not None:
            break
        line = line.strip()
        if not line:
            time.sleep(0.3)
            continue

        logger.info(f"Produce output: {line}")

        if "Main Production Research complete" in line and dashboard:
            dashboard.set_detail("Showrunner planning cohesive 5-track blueprint...", force=True)
        elif "Cohesive Showrunner planned all" in line and dashboard:
            dashboard.set_detail("Showrunner complete — starting Track 1 stem generation...", force=True)

        step_match = re.search(r'\[produce-album\]\s+\[(\d+)/(\d+)\]', line)
        if step_match:
            active_track_num = int(step_match.group(1))
            if dashboard:
                step_title = prop_tracks[active_track_num - 1] if prop_tracks and (active_track_num - 1) < len(prop_tracks) else f"Track {active_track_num}"
                dashboard.update_track(active_track_num, step_title, "generating", progress_pct=15, sub_phase="Generating stems")

        # Capture sub-step failure / warning lines from produce-album.py
        if any(marker in line for marker in ["❌", "⚠️", "Error:", "failed:"]):
            clean_err = re.sub(r'^\[produce-album\]\s*', '', line).strip()
            stdout_error_lines.append(clean_err)

        # Try JSON track output OR final produce-album.py batch_data summary JSON
        try:
            data = json.loads(line)
            if isinstance(data, dict) and isinstance(data.get("tracklist"), list) and "album" in data:
                produced_batch_tracklist = data.get("tracklist")
                logger.info(f"Captured produce-album batch summary JSON ({len(produced_batch_tracklist)} track(s)).")
                continue
            if isinstance(data, dict) and "track" in data and "title" in data:
                t_num = data.get("track")
                t_title = str(data.get("title", "")).strip()
                if prop_tracks and (t_num - 1) < len(prop_tracks):
                    prop_t = str(prop_tracks[t_num - 1]).strip().upper()
                    if prop_t:
                        t_title = prop_t
                        data["title"] = t_title
                elif not t_title or t_title.lower().startswith("track ") or t_title in ("?", "Unknown"):
                    if prop_tracks and (t_num - 1) < len(prop_tracks):
                        t_title = str(prop_tracks[t_num - 1]).strip().upper()
                        data["title"] = t_title
                t_bpm = data.get("bpm", "Unknown")
                t_cost = data.get("cost", "3.86")
                tracklist.append(data)
                if dashboard:
                    dashboard.update_track(t_num, t_title, "complete", bpm=t_bpm, cost=t_cost)
                    dashboard.live_cost += float(t_cost)
                if state:
                    add_cost(state, "track_production", float(t_cost))
                    add_cost(state, "llm_passes", SONG_LLM_BATCH_COST)
                    state["completed_tracks"] = tracklist
                    save_state(state)
                continue
        except (ValueError, json.JSONDecodeError):
            pass

        # Text format regex: "[produce-album]     ✅ EYEWALL | 160 BPM | $3.85"
        match = re.match(r'\[produce-album\]\s+✅\s+(.+?)\s*\|\s*(\d+|None|\?)\s*BPM\s*\|\s*\$?([\d.]+)', line)
        if match:
            track_num += 1
            t_title = match.group(1).strip()
            if prop_tracks and (track_num - 1) < len(prop_tracks):
                prop_t = str(prop_tracks[track_num - 1]).strip().upper()
                if prop_t:
                    t_title = prop_t
            elif not t_title or t_title.lower().startswith("track ") or t_title in ("?", "Unknown"):
                if prop_tracks and (track_num - 1) < len(prop_tracks):
                    t_title = str(prop_tracks[track_num - 1]).strip().upper()
            t_bpm = match.group(2)
            if t_bpm in ("None", "?"):
                t_bpm = proposal.get("bpm", "130")
            t_cost = match.group(3)
            track_entry = {"track": track_num, "title": t_title, "bpm": t_bpm, "cost": t_cost}
            tracklist.append(track_entry)
            if dashboard:
                dashboard.update_track(track_num, t_title, "complete", bpm=t_bpm, cost=t_cost)
                dashboard.live_cost += float(t_cost)
            if state:
                add_cost(state, "track_production", float(t_cost))
                add_cost(state, "llm_passes", SONG_LLM_BATCH_COST)
                state["completed_tracks"] = tracklist
                save_state(state)
            if logger_hub:
                logger_hub.log_event("TRACK_COMPLETE", track_entry, album=album_name, phase=1, track_num=track_num)
            send_message(f"✅ <b>Track {track_num}/5: {html.escape(t_title)}</b> generated ({t_bpm} BPM)")
    finally:
        _stop_dash_poll.set()
        try:
            _dash_thread.join(timeout=2)
        except Exception:
            pass

    process.wait()

    if process.returncode != 0:
        err_out = process.stderr.read()
        diag = extract_root_cause_error(err_out, stdout_errors=stdout_error_lines, exit_code=process.returncode)
        cur_track_idx = track_num + 1
        cur_track_title = prop_tracks[cur_track_idx - 1] if prop_tracks and (cur_track_idx - 1) < len(prop_tracks) else None
        logger.error(f"Produce album failed with code {process.returncode} [{diag['category']}]: {diag['root_line']}")
        if logger_hub:
            logger_hub.log_failure(diag["category"], f"Exit {process.returncode}: {diag['root_line']}", traceback_str=err_out, album=album_name, phase=1, track_num=cur_track_idx)
        if dashboard:
            dashboard.set_error(f"{diag['category']} (exit {process.returncode}): {diag['root_line']}", track_num=cur_track_idx)
        # Interactive Error Recovery Gate with full root cause + inline buttons
        send_pipeline_error_card(
            album_name=album_name,
            phase_num=1,
            phase_name="Music Production",
            diag=diag,
            track_num=cur_track_idx,
            track_title=cur_track_title,
            exit_code=process.returncode,
            stdout_errors=stdout_error_lines,
            include_buttons=True,
        )
        while True:
            flag, content = poll_flags(timeout_hours=1)
            if flag in ("error:retry", "error_retry"):
                if dashboard:
                    dashboard.clear_error()
                return phase_1_produce(proposal, profile, mode=mode, duration=duration, dashboard=dashboard, state=state)
            elif flag in ("error:skip", "error_skip"):
                if dashboard:
                    dashboard.clear_error()
                break
            elif flag in ("error:log", "error_log"):
                full_log_text = (err_out or "\n".join(stdout_error_lines) or "No additional stderr output.")[-1500:]
                send_message(f"📋 <b>Full Error Log ({html.escape(album_name)}):</b>\n<pre>{html.escape(full_log_text)}</pre>")
                continue
            elif flag in ("error:abort", "error_abort"):
                logger.info(f"User aborted pipeline for {album_name} at error gate.")
                sys.exit(0)

    # Bind each track to its exact newly produced production_dir (never stale oldest-first samples!)
    album_slug = proposal.get('album', '').lower().replace(' ', '-').replace('_', '-')
    bind_phase1_production_dirs(
        tracklist,
        album_slug,
        produced_batch_tracklist=produced_batch_tracklist,
        min_mtime=phase1_started_ts,
        expected_mode=mode,
        force_fresh=force_fresh,
    )

    if state:
        state["completed_tracks"] = tracklist
        save_state(state)

    if not tracklist:
        logger.error(f"Phase 1 for {album_name} completed with 0 tracks! Halting.")
        diag = extract_root_cause_error("", stdout_errors=stdout_error_lines, exit_code=0)
        diag["root_line"] = diag["root_line"] if stdout_error_lines else "0 audio tracks were produced across all attempts."
        err_track_num = active_track_num if active_track_num else 1
        err_track_title = prop_tracks[err_track_num - 1] if prop_tracks and (err_track_num - 1) < len(prop_tracks) else None
        if dashboard:
            dashboard.set_error(f"0 tracks produced: {diag['root_line']}", track_num=err_track_num)
        send_pipeline_error_card(
            album_name=album_name,
            phase_num=1,
            phase_name="Music Production",
            diag=diag,
            track_num=err_track_num,
            track_title=err_track_title,
            stdout_errors=stdout_error_lines,
            include_buttons=True,
        )
        while True:
            flag, content = poll_flags(timeout_hours=24)
            if flag in ("error:retry", "error_retry"):
                if dashboard:
                    dashboard.clear_error()
                if state:
                    state["produce_batch_retries"] = 0
                    save_state(state)
                return phase_1_produce(proposal, profile, mode=mode, duration=duration, dashboard=dashboard, state=state)
            elif flag in ("error:log", "error_log"):
                full_log_text = ("\n".join(stdout_error_lines) or "No stdout error details captured.")[-1500:]
                send_message(f"📋 <b>Full Error Log ({html.escape(album_name)}):</b>\n<pre>{html.escape(full_log_text)}</pre>")
                continue
            elif flag in ("error:abort", "error_abort", "error:skip", "error_skip"):
                if os.path.exists(STATE_FILE):
                    try: os.remove(STATE_FILE)
                    except Exception: pass
                sys.exit(0)

    expected_count = len(prop_tracks) if prop_tracks else 5
    if len(tracklist) < expected_count:
        remaining_after = max(0, expected_count - len(tracklist))
        post_budget = evaluate_venice_budget(
            remaining_tracks=remaining_after,
            mode=mode,
            quality=quality,
            include_covers=True,
            album_name=album_name,
        )
        joined_err = " ".join(stdout_error_lines).lower()
        is_balance_err = (
            any(k in joined_err for k in ("402", "insufficient usd", "insufficient balance", "payment required", "balance depleted"))
            or (post_budget.get("ok") and post_budget.get("completable_tracks", 1) == 0)
        )
        retries = state.get("produce_batch_retries", 0) if state else 0
        if not is_balance_err and retries < 2:
            if state:
                state["produce_batch_retries"] = retries + 1
                save_state(state)
            logger.warning(f"Phase 1 for {album_name} incomplete: only {len(tracklist)}/{expected_count} tracks produced. Resuming to complete missing tracks (attempt {retries+1}/2)...")
            err_hint = f"\n<i>Last error: {html.escape(stdout_error_lines[-1][:180])}</i>" if stdout_error_lines else ""
            bal_note = (
                f"\n💳 <b>Venice Balance:</b> ${post_budget['total_usd']:.2f} USD "
                f"(can complete {min(post_budget['completable_tracks'], remaining_after)}/{remaining_after} remaining tracks)"
                if post_budget.get("ok") else ""
            )
            send_message(f"⚠️ <b>Incomplete Batch:</b> {len(tracklist)}/{expected_count} tracks completed for <b>{album_name}</b>.{err_hint}{bal_note}\nAuto-resuming to produce remaining tracks (attempt {retries+1}/2)...")
            return phase_1_produce(proposal, profile, mode=mode, duration=duration, dashboard=dashboard, state=state)
        else:
            next_track_num = len(tracklist) + 1
            next_track_title = prop_tracks[next_track_num - 1] if prop_tracks and (next_track_num - 1) < len(prop_tracks) else f"Track {next_track_num}"
            diag = extract_root_cause_error("", stdout_errors=stdout_error_lines, exit_code=1)
            cap_after = min(post_budget.get("completable_tracks", 0), remaining_after)
            if is_balance_err:
                diag["category"] = "VENICE_402_INSUFFICIENT_BALANCE"
                diag["root_line"] = (
                    f"Venice AI inference depleted on Track {next_track_num} ({next_track_title}). "
                    f"Remaining Balance: ${post_budget['total_usd']:.2f} USD (${post_budget['usd']:.2f} USD / {post_budget['diem']:.2f} DIEM) — "
                    f"can complete {cap_after}/{remaining_after} remaining tracks (~${post_budget['cost_per_track']:.2f}/track; "
                    f"need ~${post_budget['tracks_needed_cost']:.2f} USD for tracks + ~${post_budget['cover_cost']:.2f} covers, "
                    f"shortfall ${post_budget['shortfall_total']:.2f} USD)."
                )
                diag["hint"] = (
                    f"✅ Tracks 1–{len(tracklist)} are safely saved on disk. "
                    f"Top up at least ${post_budget['shortfall_total']:.2f} USD at https://venice.ai/settings/api "
                    f"and tap 🔄 Retry Now to resume from Track {next_track_num} ({next_track_title}), "
                    f"or tap ⏭ Skip & Continue to master & review the {len(tracklist)} completed tracks now."
                )
                send_agent_notification(
                    f"⛔ Venice AI inference ran out during {album_name} ({len(tracklist)}/{expected_count} tracks completed)! "
                    f"Remaining balance: ${post_budget['total_usd']:.2f} USD (${post_budget['usd']:.2f} USD / {post_budget['diem']:.2f} DIEM). "
                    f"Capacity check: can complete {cap_after}/{remaining_after} remaining tracks (@ ~${post_budget['cost_per_track']:.2f}/track). "
                    f"Shortfall: ${post_budget['shortfall_tracks']:.2f} USD for tracks (${post_budget['shortfall_total']:.2f} USD including covers)."
                )
            else:
                send_agent_notification(
                    f"⚠️ {album_name} paused at Track {next_track_num} ({len(tracklist)}/{expected_count} complete). "
                    f"Venice balance: ${post_budget['total_usd']:.2f} USD (can complete {cap_after}/{remaining_after} remaining tracks). "
                    f"Root cause: {diag['root_line']}"
                )
            logger.warning(f"Phase 1 paused at interactive recovery gate ({len(tracklist)}/{expected_count} tracks complete): {diag['root_line']}")
            if dashboard:
                dashboard.set_error(diag["root_line"], track_num=next_track_num)
            send_pipeline_error_card(
                album_name=album_name,
                phase_num=1,
                phase_name=f"Music Production ({len(tracklist)}/{expected_count} Complete)",
                diag=diag,
                track_num=next_track_num,
                track_title=next_track_title,
                stdout_errors=stdout_error_lines,
                include_buttons=True,
            )
            while True:
                flag, content = poll_flags(timeout_hours=24)
                if flag in ("error:retry", "error_retry", "credit:added", "credit_added"):
                    if dashboard:
                        dashboard.clear_error()
                    if state:
                        state["produce_batch_retries"] = 0
                        save_state(state)
                    return phase_1_produce(proposal, profile, mode=mode, duration=duration, dashboard=dashboard, state=state)
                elif flag in ("credit:pause", "credit_paused"):
                    logger.info("Pipeline paused waiting for Venice AI credits...")
                    continue
                elif flag in ("error:skip", "error_skip"):
                    if dashboard:
                        dashboard.clear_error()
                    send_message(f"⏭ Proceeding to Phase 2 (DAWAGENT Studio Mastering) with the {len(tracklist)} completed tracks.")
                    break
                elif flag in ("error:log", "error_log"):
                    full_log_text = ("\n".join(stdout_error_lines) or "No stdout error details captured.")[-1500:]
                    send_message(f"📋 <b>Full Error Log ({html.escape(album_name)}):</b>\n<pre>{html.escape(full_log_text)}</pre>")
                    continue
                elif flag in ("error:abort", "error_abort"):
                    logger.info(f"User aborted pipeline for {album_name} at Phase 1 recovery gate.")
                    if os.path.exists(STATE_FILE):
                        try: os.remove(STATE_FILE)
                        except Exception: pass
                    for st_f in ["/opt/data/music/pipeline_state.json", "D:/music/pipeline_state.json"]:
                        if os.path.exists(st_f):
                            try: os.remove(st_f)
                            except Exception: pass
                    sys.exit(0)

    if logger_hub:
        logger_hub.log_event("PHASE_COMPLETE", {"tracks_count": len(tracklist)}, album=album_name, phase=1)

    return tracklist


# ── Song Revision, Archive, Augmentation & Remaster Helpers ─────────────
def _track_session_slug(album_slug, track_obj, fallback_num=1):
    title = str((track_obj or {}).get("title") or f"Track {fallback_num}")
    title_plain = re.sub(r'^\d+[\s_\-]*', '', title).replace('_', ' ').strip()
    track_slug = title_plain.lower().replace(' ', '_')
    return f"{album_slug}-{track_slug}", title_plain, track_slug


def _resolve_track_production_dir(track_obj, album_slug,
                                  daw_exports_base="/opt/data/dawagent/exports",
                                  daw_sessions_base="/opt/data/dawagent/sessions",
                                  productions_base="/opt/data/music/productions"):
    """Locate the production_dir containing daw_stems/01_main.wav for a track, even after --resume."""
    pd = str((track_obj or {}).get("production_dir") or "").strip()
    if pd and os.path.isdir(os.path.join(pd, "daw_stems")):
        return pd

    session_slug, title_plain, _ = _track_session_slug(album_slug, track_obj, (track_obj or {}).get("track", 1))
    sess_name = str((track_obj or {}).get("session") or session_slug).strip()
    for base in (daw_exports_base, daw_sessions_base):
        hoff = os.path.join(base, sess_name, "handoff.json")
        if os.path.isfile(hoff):
            try:
                with open(hoff, "r", encoding="utf-8") as hf:
                    hd = json.load(hf)
                for st_item in hd.get("stems") or []:
                    orig = str(st_item.get("original") or "")
                    if "/daw_stems/" in orig.replace("\\", "/"):
                        cand = os.path.dirname(os.path.dirname(orig))
                        if os.path.isdir(os.path.join(cand, "daw_stems")):
                            return cand
            except Exception:
                pass

    # Fallback: scan production_plan.json / production_metadata.json matching album + title (newest first)
    if os.path.isdir(productions_base):
        cands = sorted(glob.glob(os.path.join(productions_base, f"*_{album_slug}-*")), reverse=True)
        tp_low = title_plain.lower().strip()
        for cdir in cands:
            if not os.path.isdir(os.path.join(cdir, "daw_stems")):
                continue
            for mf in ("production_metadata.json", "production_plan.json"):
                mp = os.path.join(cdir, mf)
                if os.path.isfile(mp):
                    try:
                        raw = open(mp, "r", encoding="utf-8", errors="ignore").read().lower()
                        if tp_low and tp_low in raw:
                            return cdir
                    except Exception:
                        pass
    return pd if (pd and os.path.isdir(pd)) else ""


def _archive_and_clear_album_tracks(
    album_slug,
    session_slugs=None,
    reason="remake",
    daw_exports_base="/opt/data/dawagent/exports",
    daw_sessions_base="/opt/data/dawagent/sessions",
    music_exports_base="/opt/data/music/exports",
    archive_base="/opt/data/music/archive",
    completed_tracks_file="/tmp/completed_tracks.json",
):
    """Safely archive prior take masters/manifests before clearing active DAWAGENT & export dirs
    so single-track redos, remasters, augmentations, and full album remakes NEVER silently skip Phase 1/2.
    """
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_reason = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(reason or "remake")).strip("_") or "remake"
    arch_dir = os.path.join(archive_base, album_slug, f"take_{ts}_{safe_reason}")
    archived_items = []
    cleared_items = []

    is_full_album = session_slugs is None
    if is_full_album:
        target_slugs = set()
        for base in (daw_exports_base, daw_sessions_base, music_exports_base):
            if os.path.isdir(base):
                for p in glob.glob(os.path.join(base, f"{album_slug}-*")):
                    if os.path.isdir(p):
                        target_slugs.add(os.path.basename(p))
        target_slugs = sorted(target_slugs)
    else:
        target_slugs = sorted({str(s).strip() for s in session_slugs if str(s).strip()})

    def _safe_copy_masters(src_dir, dst_sub):
        if not os.path.isdir(src_dir):
            return
        os.makedirs(dst_sub, exist_ok=True)
        for fn in os.listdir(src_dir):
            fpath = os.path.join(src_dir, fn)
            if os.path.isfile(fpath) and fn.lower().endswith((".flac", ".mp3", ".json", ".m3u8")):
                try:
                    shutil.copy2(fpath, os.path.join(dst_sub, fn))
                    archived_items.append(os.path.join(dst_sub, fn))
                except Exception as ce:
                    logger.warning(f"Archive copy warning for {fpath}: {ce}")

    for s_slug in target_slugs:
        dex = os.path.join(daw_exports_base, s_slug)
        if os.path.isdir(dex):
            _safe_copy_masters(dex, os.path.join(arch_dir, "daw_exports", s_slug))
            try:
                shutil.rmtree(dex)
                cleared_items.append(dex)
            except Exception as e:
                logger.warning(f"Could not clear {dex}: {e}")

        dsess = os.path.join(daw_sessions_base, s_slug)
        if os.path.isdir(dsess):
            hoff = os.path.join(dsess, "handoff.json")
            if os.path.isfile(hoff):
                try:
                    h_dst = os.path.join(arch_dir, "daw_sessions", s_slug)
                    os.makedirs(h_dst, exist_ok=True)
                    shutil.copy2(hoff, os.path.join(h_dst, "handoff.json"))
                except Exception:
                    pass
            try:
                shutil.rmtree(dsess)
                cleared_items.append(dsess)
            except Exception as e:
                logger.warning(f"Could not clear {dsess}: {e}")

        mex = os.path.join(music_exports_base, s_slug)
        if os.path.isdir(mex):
            try:
                shutil.rmtree(mex)
                cleared_items.append(mex)
            except Exception as e:
                logger.warning(f"Could not clear {mex}: {e}")

    if is_full_album:
        pack_dir = os.path.join(music_exports_base, album_slug)
        if os.path.isdir(pack_dir):
            _safe_copy_masters(pack_dir, os.path.join(arch_dir, "pack"))
            try:
                shutil.rmtree(pack_dir)
                cleared_items.append(pack_dir)
            except Exception as e:
                logger.warning(f"Could not clear {pack_dir}: {e}")
        if completed_tracks_file and os.path.isfile(completed_tracks_file):
            try:
                os.remove(completed_tracks_file)
                cleared_items.append(completed_tracks_file)
            except Exception:
                pass

    return {
        "archive_dir": arch_dir if archived_items else "",
        "archived_count": len(archived_items),
        "cleared_count": len(cleared_items),
        "cleared": cleared_items,
    }


def _apply_revision_to_proposal_brief(proposal, feedback):
    """Set/update [USER REVISION] cleanly on proposal['brief'] without runaway duplicate accumulation."""
    fb = str(feedback or "").strip()
    if not fb:
        return proposal.get("brief", "")
    cur = str(proposal.get("brief") or "").strip()
    base = cur.split("\n[USER REVISION]:")[0].strip()
    if "[USER REVISION]:" in cur:
        prev_rev = cur.split("\n[USER REVISION]:", 1)[1].strip()
        if fb.lower() in prev_rev.lower():
            updated = f"{base}\n[USER REVISION]: {prev_rev}"
        else:
            # Keep previous revision concise + make latest user direction authoritative
            updated = f"{base}\n[USER REVISION]: {fb}"
    else:
        updated = f"{base}\n[USER REVISION]: {fb}" if base else f"[USER REVISION]: {fb}"
    proposal["brief"] = updated
    proposal["revision_count"] = int(proposal.get("revision_count") or 0) + 1
    return updated


def _record_sample_adjustment(proposal, fix_mode, targets, feedback, placement=""):
    """Record adjustments dialed in during sample review so upgrading to Full Album preserves every edit."""
    if not isinstance(proposal, dict):
        return []
    fb = str(feedback or "").strip()
    if not fb:
        return proposal.get("sample_adjustments") or []
    adj_list = proposal.get("sample_adjustments")
    if not isinstance(adj_list, list):
        adj_list = []
    entry = {
        "mode": str(fix_mode or "redo"),
        "targets": list(targets) if isinstance(targets, (list, tuple)) else targets,
        "feedback": fb,
        "placement": str(placement or "").strip(),
    }
    if not adj_list or adj_list[-1] != entry:
        adj_list.append(entry)
    proposal["sample_adjustments"] = adj_list[-15:]
    return proposal["sample_adjustments"]


def _build_sample_to_full_revision_note(proposal, extra_feedback="", tracklist=None):
    """Synthesize all accumulated sample-preview adjustments + any final note into one clear
    cohesive directive for upgrading samples into full-length album tracks.
    """
    parts = []
    adjs = (proposal or {}).get("sample_adjustments") if isinstance(proposal, dict) else []
    if isinstance(adjs, list) and adjs:
        titles_by_num = {}
        for t in (tracklist or []):
            if isinstance(t, dict) and t.get("track"):
                titles_by_num[int(t["track"])] = str(t.get("title") or f"Track {t['track']}").upper()
        for adj in adjs[-8:]:
            if not isinstance(adj, dict):
                continue
            m = str(adj.get("mode") or "edit")
            fb = str(adj.get("feedback") or "").strip()
            if not fb:
                continue
            tgts = adj.get("targets")
            if isinstance(tgts, list) and 0 < len(tgts) < 5:
                lbls = [f"Track {n} ({titles_by_num.get(n, f'T{n}')})" for n in tgts]
                scope = ", ".join(lbls)
            else:
                scope = "All tracks"
            parts.append(f"{scope} [{m}]: {fb}")
    extra = str(extra_feedback or "").strip()
    if extra:
        parts.append(f"Final direction for full album: {extra}")
    if not parts:
        return "Expand the approved sample preview vibe, groove, and sonic balance into full cohesive ~3m40s album chapters + ~4m closer with progressive evolution and natural 8-bar fade-outs."
    return "Carry forward all approved sample adjustments into full-length tracks — " + "; ".join(parts)


def _parse_mix_tweaks_local(feedback):
    """Translate plain-English DSP/mix tweak feedback into bounded auto_processor mix_tweaks dict."""
    try:
        import importlib.util as _ilu
        ap_cand = "/opt/data/skills/dawagent/dawagent/scripts/auto_processor.py"
        if not os.path.isfile(ap_cand):
            ap_cand = str(Path(__file__).resolve().parent.parent / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py")
        if os.path.isfile(ap_cand):
            sp = _ilu.spec_from_file_location("_daw_ap_tw", ap_cand)
            mod = _ilu.module_from_spec(sp)
            sp.loader.exec_module(mod)
            if hasattr(mod, "parse_mix_tweaks_from_feedback"):
                return mod.parse_mix_tweaks_from_feedback(feedback)
    except Exception:
        pass
    fb = str(feedback or "").lower()
    tw = {}
    if any(k in fb for k in ("bass", "808", "sub")):
        tw["sub_boost_db"] = 3.0 if "way more" in fb or "massive" in fb else 2.2
        tw["punch_drive"] = 1.65
    if any(k in fb for k in ("dark", "warm", "witch", "ominous")):
        tw["dark_lpf_hz"] = 8600
        tw["air_boost_db"] = -0.8
    if any(k in fb for k in ("wide", "spatial", "stereo")):
        tw["stereo_width"] = 1.26
    if any(k in fb for k in ("start/stop", "bounce", "pump", "duck", "punch", "catchy")):
        tw["sc_mix"] = 0.76
    if any(k in fb for k in ("clean", "less mud", "dry", "less reverb", "focused")):
        tw["bed_gain"] = 0.78
    return tw or {"sub_boost_db": 1.4, "punch_drive": 1.45}


def _parse_target_track_nums(spec, total_tracks=5):
    """Normalize 'all', 'album', '1', '1,3,5', or list[int] into sorted unique 1-based track ints."""
    all_nums = list(range(1, max(1, int(total_tracks or 5)) + 1))
    if isinstance(spec, (list, tuple, set)):
        out = sorted({int(x) for x in spec if str(x).strip().isdigit() and 1 <= int(x) <= len(all_nums)})
        return out or all_nums
    s = str(spec or "").strip().lower()
    if s in ("all", "album", "*", ""):
        return all_nums
    out = sorted({int(x.strip()) for x in s.split(",") if x.strip().isdigit() and 1 <= int(x.strip()) <= len(all_nums)})
    return out


def parse_song_fix_flag(flag, content, total_tracks=5):
    """Normalize legacy & structured Phase 3 review flags into a unified song-fix action dict.
    Returns dict with keys: mode ('redo'|'remake_album'|'remake_full'|'remake_samples'|'upgrade_full'|'add_instrument'|'add_sample'|'remaster'),
    targets (list[int]), feedback (str), placement (str). Returns None if not a fix/redo flag.
    """
    f = str(flag or "").strip()
    raw = str(content or "").strip()

    if f == "songs_fix":
        try:
            data = json.loads(raw) if raw.startswith("{") else {}
        except Exception:
            data = {}
        mode = str(data.get("mode") or "redo").strip().lower()
        alias_map = {
            "reject": "remake_album",
            "remake": "remake_album",
            "album": "remake_album",
            "reproduce_album": "remake_album",
            "remake_album_full": "remake_full",
            "reproduce_full": "remake_full",
            "remake_album_samples": "remake_samples",
            "reproduce_samples": "remake_samples",
            "produce_full": "upgrade_full",
            "full_versions": "upgrade_full",
            "upgrade_to_full": "upgrade_full",
            "samples_to_full": "upgrade_full",
            "instrument": "add_instrument",
            "add_inst": "add_instrument",
            "sample": "add_sample",
            "add_samp": "add_sample",
            "mix": "remaster",
            "dsp": "remaster",
            "tweak": "remaster",
            "redo_track": "redo",
            "redo_tracks": "redo",
            "redo_all": "redo",
        }
        mode = alias_map.get(mode, mode)
        valid_modes = (
            "redo", "remake_album", "remake_full", "remake_samples",
            "upgrade_full", "add_instrument", "add_sample", "remaster",
        )
        if mode not in valid_modes:
            mode = "redo"
        album_wide_modes = ("remake_album", "remake_full", "remake_samples", "upgrade_full")
        targets = (
            list(range(1, max(1, int(total_tracks or 5)) + 1))
            if mode in album_wide_modes
            else _parse_target_track_nums(data.get("targets", "all"), total_tracks=total_tracks)
        )
        return {
            "mode": mode,
            "targets": targets,
            "feedback": str(data.get("feedback") or "").strip(),
            "placement": str(data.get("placement") or "").strip().lower(),
            "reuse_existing": bool(data.get("reuse_existing", False)),
        }

    if f == "songs_upgrade_full":
        return {
            "mode": "upgrade_full",
            "targets": list(range(1, max(1, int(total_tracks or 5)) + 1)),
            "feedback": raw,
            "placement": "",
        }

    if f == "songs_remake_full":
        return {
            "mode": "remake_full",
            "targets": list(range(1, max(1, int(total_tracks or 5)) + 1)),
            "feedback": raw,
            "placement": "",
        }

    if f == "songs_rejected" or f == "songs_remake_album":
        return {
            "mode": "remake_album",
            "targets": list(range(1, max(1, int(total_tracks or 5)) + 1)),
            "feedback": raw,
            "placement": "",
        }

    if f.startswith("songs_redo_"):
        suffix = f[len("songs_redo_"):]
        if suffix.isdigit():
            t_num = int(suffix)
            if 1 <= t_num <= max(1, int(total_tracks or 5)):
                return {"mode": "redo", "targets": [t_num], "feedback": raw, "placement": ""}
        elif suffix in ("all", "multi"):
            try:
                data = json.loads(raw) if raw.startswith("{") else {"targets": "all", "feedback": raw}
            except Exception:
                data = {"targets": "all", "feedback": raw}
            return {
                "mode": "redo",
                "targets": _parse_target_track_nums(data.get("targets", "all"), total_tracks=total_tracks),
                "feedback": str(data.get("feedback") or "").strip(),
                "placement": "",
            }

    if f in ("songs_remaster", "songs_add_instrument", "songs_add_sample"):
        mode = f[len("songs_"):]
        try:
            data = json.loads(raw) if raw.startswith("{") else {"targets": "all", "feedback": raw}
        except Exception:
            data = {"targets": "all", "feedback": raw}
        return {
            "mode": mode,
            "targets": _parse_target_track_nums(data.get("targets", "all"), total_tracks=total_tracks),
            "feedback": str(data.get("feedback") or "").strip(),
            "placement": str(data.get("placement") or "").strip().lower(),
            "reuse_existing": bool(data.get("reuse_existing", False)),
        }

    return None


def phase_1_augment_tracks(proposal, tracklist, target_nums, role, feedback, placement="", dashboard=None, state=None, reuse_existing=False):
    """Non-destructively add an extra_instrument (~$0.19/track) or custom_sample (~$0.02/track) stem
    onto 1, multiple, or ALL existing tracks and clear their DAW exports so Phase 2 freshly remasters them.
    """
    album_name = proposal.get("album", "Unknown Album")
    album_slug = album_name.lower().replace(" ", "-").replace("_", "-")
    role = "extra_instrument" if "inst" in str(role).lower() else "custom_sample"
    icon = "🎻" if role == "extra_instrument" else "🪘"
    label = "extra instrument" if role == "extra_instrument" else "custom sample"
    unit_cost = 0.19 if role == "extra_instrument" else 0.02
    est_total = round(unit_cost * len(target_nums), 2)
    t_str = "ALL tracks" if len(target_nums) == len(tracklist) else f"Track(s) {', '.join(str(n) for n in target_nums)}"

    send_message(
        f"{icon} <b>Adding {label} to {t_str}</b> (<b>{html.escape(album_name)}</b>)\n"
        f"• Layer: <i>{html.escape(feedback[:220])}</i>\n"
        f"• Mode: Non-destructive stem overlay (keeps existing tracks intact · est. ~${est_total:.2f} USD)"
    )
    if dashboard:
        dashboard.set_phase(
            1,
            detail=f"Adding {label} to {t_str}...",
            items_total=len(target_nums),
            items_done=0,
            sub_action=("add_instrument" if role == "extra_instrument" else "add_sample"),
            sub_action_label=("Add Instrument" if role == "extra_instrument" else "Add Sample"),
            force_new_card=True,
        )

    updated = []
    for aug_idx, t_num in enumerate(target_nums, 1):
        t_obj = next((t for t in tracklist if int(t.get("track", 0) or 0) == t_num), None)
        if not t_obj:
            continue
        session_slug, title_plain, _ = _track_session_slug(album_slug, t_obj, t_num)
        prod_dir = _resolve_track_production_dir(t_obj, album_slug)
        if not prod_dir or not os.path.isfile(os.path.join(prod_dir, "daw_stems", "01_main.wav")):
            send_message(f"⚠️ Track {t_num} (<b>{html.escape(title_plain)}</b>): raw <code>daw_stems/</code> not found — cannot layer non-destructively (use Full Redo instead).")
            continue
        t_obj["production_dir"] = prod_dir
        t_bpm = str(t_obj.get("bpm") or proposal.get("bpm", "136")).split("-")[0].strip()
        t_key = str(t_obj.get("key") or proposal.get("key", "Fm")).strip()

        cmd = [
            "/opt/hermes/.venv/bin/python3", MASTER_PRODUCER_SCRIPT,
            "--augment-session", prod_dir,
            "--augment-role", role,
            "--augment-prompt", feedback,
            "--augment-bpm", t_bpm,
            "--augment-key", t_key,
            "--no-deliver",
        ]
        if placement:
            cmd.extend(["--augment-placement", placement])
        if reuse_existing:
            cmd.append("--augment-reuse")

        if dashboard:
            dashboard.update_track(t_num, title_plain, "generating", progress_pct=45, sub_phase=f"Adding {label}")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            diag = extract_root_cause_error(proc.stderr or proc.stdout, exit_code=proc.returncode)
            send_message(f"❌ Failed adding {label} to Track {t_num} (<b>{html.escape(title_plain)}</b>): <i>{html.escape(diag['root_line'][:180])}</i>")
            continue

        aug_out = {}
        for ln in reversed((proc.stdout or "").splitlines()):
            ln_s = ln.strip()
            if ln_s.startswith("{") and ln_s.endswith("}"):
                try:
                    aug_out = json.loads(ln_s)
                    break
                except Exception:
                    pass
        if not aug_out.get("success"):
            send_message(f"⚠️ Track {t_num} augmentation returned error: <i>{html.escape(str(aug_out.get('error', 'unknown'))[:160])}</i>")
            continue

        actual_cost = float(aug_out.get("cost_usd", unit_cost))
        if state is not None:
            add_cost(state, "track_redos", actual_cost)
            costs = init_cost_tracker(state)
            costs["redo_count"] = costs.get("redo_count", 0) + 1
            save_state(state)

        _archive_and_clear_album_tracks(album_slug, session_slugs=[session_slug], reason=f"t{t_num}_{role}")
        t_obj["master_path"] = None
        t_obj["master_mp3"] = None
        t_obj["dawagent_mastered"] = False
        updated.append(t_num)
        if dashboard:
            dashboard.record_item_done(aug_idx, label=f"Added {label} to Track {t_num}: {title_plain}")
        send_message(
            f"✅ {icon} Track {t_num} (<b>{html.escape(title_plain)}</b>): added <code>{html.escape(aug_out.get('stem_name', role))}</code> "
            f"via <code>{html.escape(str(aug_out.get('model', '')))}</code> ({t_key} · {t_bpm} BPM · ${actual_cost:.2f})."
        )

    if updated:
        send_message(f"🎛️ Routing {len(updated)} augmented track(s) to DAWAGENT Calf LV2 mastering...")
    elif dashboard:
        dashboard.set_phase(3, detail="Returned to review (no tracks augmented)", waiting_review=True, force_new_card=False)
    return tracklist, updated


def phase_2_prepare_remaster_tracks(proposal, tracklist, target_nums, feedback="", state=None):
    """Apply zero-cost DSP / Calf LV2 mix tweaks to 1, multiple, or ALL existing tracks
    without regenerating audio on Venice AI ($0.00 cost).
    """
    album_name = proposal.get("album", "Unknown Album")
    album_slug = album_name.lower().replace(" ", "-").replace("_", "-")
    tweaks = _parse_mix_tweaks_local(feedback)
    t_str = "ALL tracks" if len(target_nums) == len(tracklist) else f"Track(s) {', '.join(str(n) for n in target_nums)}"
    tw_summary = ", ".join(f"{k}={v}" for k, v in tweaks.items())

    send_message(
        f"🎛️ <b>Quick Studio Re-Master ($0.00) on {t_str}</b> (<b>{html.escape(album_name)}</b>)\n"
        f"• Direction: <i>{html.escape(feedback[:200] or 'Enhanced sub-bass & punch')}</i>\n"
        f"• Calf LV2 / Master DSP: <code>{html.escape(tw_summary)}</code>"
    )

    updated = []
    for t_num in target_nums:
        t_obj = next((t for t in tracklist if int(t.get("track", 0) or 0) == t_num), None)
        if not t_obj:
            continue
        session_slug, title_plain, _ = _track_session_slug(album_slug, t_obj, t_num)
        prod_dir = _resolve_track_production_dir(t_obj, album_slug)
        if prod_dir:
            t_obj["production_dir"] = prod_dir
        _archive_and_clear_album_tracks(album_slug, session_slugs=[session_slug], reason=f"t{t_num}_remaster")
        t_obj["mix_tweaks"] = dict(tweaks)
        t_obj["mix_tweaks_feedback"] = str(feedback or "").strip()
        t_obj["master_path"] = None
        t_obj["master_mp3"] = None
        t_obj["dawagent_mastered"] = False
        updated.append(t_num)

    if state is not None and updated:
        state["tracklist"] = tracklist
        save_state(state)
    return tracklist, updated


# ── Single Track Redo ───────────────────────────────────────────────────
def phase_1_redo_single(proposal, profile, tracklist, track_num, feedback=None, duration=220, dashboard=None, state=None):
    album_name = proposal.get('album', 'Unknown Album')
    album_slug = album_name.lower().replace(' ', '-').replace('_', '-')
    subgenre = proposal.get('subgenre', 'witch-house bass / dark west coast 808')

    original = next((t for t in tracklist if int(t.get('track', 0) or 0) == int(track_num)), None)
    if not original:
        send_message(f"❌ Track {track_num} not found in tracklist")
        return tracklist

    # Pre-flight single-track credit check
    b_chk = evaluate_venice_budget(remaining_tracks=1, mode="full", include_covers=False, album_name=album_name)
    if b_chk.get("ok") and b_chk.get("completable_tracks", 1) == 0:
        send_message(
            f"⚠️ <b>Insufficient Venice Credits to redo Track {track_num}</b>\n"
            f"• Available: <b>${b_chk['total_usd']:.2f} USD</b> vs ~<b>${b_chk['cost_per_track']:.2f} USD</b> needed "
            f"(shortfall: <b>${b_chk['shortfall_tracks']:.2f} USD</b>).\n"
            f"Top up credits at <code>venice.ai/settings/api</code> or use <b>🎛️ Quick Mix/DSP Fix ($0)</b>."
        )
        return tracklist

    title = original.get('title', f'Track {track_num}')
    title_plain = re.sub(r'^\d+[\s_\-]*', '', title).replace('_', ' ').strip()
    track_slug = title_plain.lower().replace(' ', '_')
    session_slug = f"{album_slug}-{track_slug}"

    raw_bpm = str(original.get('bpm', '134')).split('-')[0].strip()
    try:
        bpm_int = int(float(raw_bpm))
    except Exception:
        bpm_int = 134
    if bpm_int < 118 or bpm_int > 154:
        bpm_int = 138 if track_num == 1 else (126 if track_num == len(tracklist) else 134)
    # Honor explicit slower/faster feedback on BPM pocket
    fb_low = str(feedback or "").lower()
    if any(k in fb_low for k in ("slower", "slow down", "hypnotic witch house tempo", "half-time")):
        bpm_int = max(120, bpm_int - 8)
    elif any(k in fb_low for k in ("faster", "speed up", "higher tempo", "high-velocity")):
        bpm_int = min(152, bpm_int + 8)
    bpm = str(bpm_int)
    original['bpm'] = bpm

    # Cohesive VØIDRIDE duration for redo: 220s for chapters, 236s for closer (both in <=240s Venice bucket)
    closer_dur = profile.get("defaults", {}).get("closer_duration", 236) if profile else 236
    duration = closer_dur if (track_num == len(tracklist) and len(tracklist) >= 2 and duration <= 235) else (duration if duration <= 240 else 220)

    key = original.get('key') or proposal.get('key', 'Fm')

    # Strict <= 1 vocal track/album guard (only Track 3 centerpiece if explicitly requested)
    wants_breath = any(k in fb_low for k in ("breath pad", "ghostly vocal", "vocal texture", "recessed vocal"))
    allow_vocal_tex = bool(int(track_num) == 3 and wants_breath)
    clean_fb = str(feedback or "").strip()
    if _cr is not None and clean_fb and not allow_vocal_tex:
        clean_fb = _cr.scrub_vocal_terms_from_prompt(clean_fb, allow_vocal_texture=False)

    sig_inst = ", ".join(str(x) for x in (proposal.get("signature_instruments") or [])[:3] if str(x).strip())
    sig_samp = ", ".join(str(x) for x in (proposal.get("signature_samples") or [])[:3] if str(x).strip())

    cover_visual = proposal.get("visual", "")
    brief = (
        f"Dark Witch-House Bass Music fused with heavy California / West Coast 808 sub-bass glides, "
        f"coiling detuned Reese bass, haunted analog synthesis, and nocturnal cruising atmosphere. "
        f"{album_name} - {subgenre}. Track {track_num}: {title_plain}. "
        f"{proposal.get('brief', '')} {bpm} BPM, {key}. "
    )
    if sig_inst:
        brief += f"Album signature instruments: {sig_inst}. "
    if sig_samp:
        brief += f"Album signature world samples: {sig_samp}. "
    if cover_visual:
        brief += f"Auditory interpretation of cover scene: {cover_visual}. "
    if profile:
        sonic = profile.get('sonic_dna', {})
        brief += f"\n--- VØIDRIDE IDENTITY ---\nPrimary genres: {', '.join(sonic.get('primary_genres', []))}\n"
        sig = sonic.get('sound_signature', '')
        if sig:
            brief += f"Sound signature: {sig}\n"
        anti = sonic.get('anti_patterns', [])
        if anti:
            brief += f"Anti-patterns: {', '.join(anti)}\n"
        brief += f"The VØIDRIDE sound: {profile.get('prompt_prefix', '')}\n"
        brief += (
            "SMOOTH SFX RULE: If any special effects (risers, accents, foley, transitions) are used, "
            "make them velvet-smooth, warm, low-pass filtered, and deeply blended with lush reverb fade-ins/outs — "
            "NEVER jarring, harsh, piercing, or abrupt.\n"
        )
    if not allow_vocal_tex:
        brief += "VOCAL CAP RULE: Pure synth and bass instrumental — strictly NO vocals, NO choir, NO singing, NO vocal chops.\n"
    if clean_fb:
        brief += f"\n[REDO FEEDBACK — HIGHEST PRIORITY]: {clean_fb}\n"

    if dashboard:
        dashboard.update_track(track_num, title_plain, "generating", progress_pct=30, sub_phase=f"Redoing ({bpm} BPM)")

    send_message(
        f"🔄 Redoing Track {track_num}: <b>{html.escape(title_plain)}</b> ({bpm} BPM, {key}) "
        f"with Witch-House Bass & West Coast 808 DNA..."
        + (f"\n• Direction: <i>{html.escape(clean_fb[:200])}</i>" if clean_fb else "")
    )

    prev_tracks = [
        {
            "number": t.get("track"),
            "title": t.get("title"),
            "bpm": int(float(str(t.get("bpm", 134)).split("-")[0])) if str(t.get("bpm", "")).replace(".", "").isdigit() else 134,
            "key": t.get("key", "Fm"),
            "genre": subgenre,
            "energy": "heavy witch-house bass & West Coast 808 nightride",
        }
        for t in tracklist
        if int(t.get("track", 0) or 0) != int(track_num)
    ]

    ctx = {
        "track_number": track_num,
        "total_tracks": len(tracklist),
        "album_name": album_name,
        "album_theme": f"{subgenre}. {proposal.get('brief', '')}",
        "cover_visual": cover_visual,
        "track_title": title_plain,
        "brief": brief,
        "previous_tracks": prev_tracks,
        "signature_instruments": proposal.get("signature_instruments") or [],
        "signature_samples": proposal.get("signature_samples") or [],
        "sonic_translation": {
            "rule_1_environment": f"Cavernous nocturnal space ({cover_visual[:120]}) translated into wide 3D binaural delay throws and cold spectral witch-house reverb tails.",
            "rule_2_transients": "Dragged half-time gated ritual snares, crisp West Coast snap snares, punchy kicks, rolling syncopated hi-hats, and dynamic start/stop pocket control.",
            "rule_3_harmonic": f"Dark minor detuned analog Hoover/supersaw leads and cold FM bell plucks in {key} at {bpm} BPM over heavy gliding West Coast 808 sub-bass and coiling Reese bass.",
            "rule_4_energy_arc": "Cohesive, catchy structured composition with relentless chest-rattling 808 sub-bass dominance, tasteful rhythmic tension/release, and natural 8-bar fade-out.",
            "tempo_bpm": bpm_int,
            "musical_key": key,
        },
        "variation_rules": [
            f"Keep strict VØIDRIDE Witch-House Bass & heavy West Coast 808 nightride aesthetic at {bpm} BPM in {key}. "
            f"Dominant gliding 808 sub-bass, coiling Reese undertow, crisp gated snares, detuned analog synth leads, pure instrumental focus. "
            f"Build progressive multi-section movement every 8-16 bars (NO static 4-bar loops) and contrast groove/timbre sharply against sibling tracks. "
            f"Ensure all special effects and transitions are velvet-smooth, filtered, and reverb-washed — never jarring or abrupt."
            + (f" Redo direction (HIGHEST PRIORITY): {clean_fb}" if clean_fb else "")
        ],
    }
    ctx_file = f"/tmp/album_ctx_redo_{track_num}.json"
    with open(ctx_file, "w") as f:
        json.dump(ctx, f, indent=2)

    quality = profile.get("defaults", {}).get("quality", "hyperspatial") if profile else "hyperspatial"
    cmd = [
        "/opt/hermes/.venv/bin/python3", MASTER_PRODUCER_SCRIPT,
        "--prompt", brief,
        "--duration", str(duration),
        "--quality", quality,
        "--research",
        "--director",
        "--title", title_plain,
        "--album", album_name,
        "--track-number", str(track_num),
        "--total-tracks", str(len(tracklist)),
        "--no-deliver",
    ]
    if allow_vocal_tex:
        cmd.append("--allow-vocal-texture")
    env = os.environ.copy()
    env["ALBUM_CONTEXT_FILE"] = ctx_file
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)

    if proc.returncode != 0:
        diag = extract_root_cause_error(proc.stderr, exit_code=proc.returncode)
        send_message(
            f"❌ <b>Track {track_num} ({html.escape(title_plain)}) redo failed</b> [{diag['category']}]:\n"
            f"<pre>{html.escape(diag['root_line'])}</pre>"
        )
        if logger_hub:
            logger_hub.log_failure("REDO_FAIL", diag["root_line"], traceback_str=proc.stderr, album=album_name, phase=1, track_num=track_num)
        return tracklist

    # Parse JSON output from master-producer.py stdout
    mp_out = None
    if proc.stdout:
        for line in reversed(proc.stdout.strip().splitlines()):
            line_s = line.strip()
            if line_s.startswith("{") and line_s.endswith("}"):
                try:
                    mp_out = json.loads(line_s)
                    break
                except Exception:
                    pass
        if not mp_out:
            try:
                mp_out = json.loads(proc.stdout.strip())
            except Exception:
                mp_out = None

    if mp_out and mp_out.get("session_dir"):
        latest_dir = mp_out["session_dir"]
        original["production_dir"] = latest_dir
        all_files = mp_out.get("all_files", {})
        if all_files.get("mp3") and os.path.exists(all_files["mp3"]):
            original["mp3_path"] = all_files["mp3"]
        if mp_out.get("primary_file") and os.path.exists(mp_out["primary_file"]):
            original["flac_path"] = mp_out["primary_file"]
        elif all_files.get("flac") and os.path.exists(all_files["flac"]):
            original["flac_path"] = all_files["flac"]
    else:
        # Fallback directory scan
        prod_dirs = sorted(glob.glob("/opt/data/music/productions/2026*"))
        if prod_dirs:
            latest_dir = prod_dirs[-1]
            mp3s = sorted(glob.glob(os.path.join(latest_dir, "master_*.mp3")))
            flacs = sorted(glob.glob(os.path.join(latest_dir, "master_*.flac")))
            if mp3s:
                original["mp3_path"] = mp3s[-1]
            if flacs:
                original["flac_path"] = flacs[-1]
            original["production_dir"] = latest_dir

    # Read production_plan.json from the new session_dir to update actual BPM, Key, and Cost
    plan_file = os.path.join(original.get("production_dir", ""), "production_plan.json")
    redo_audio_cost = 3.16
    if os.path.isfile(plan_file):
        try:
            with open(plan_file) as pf:
                plan_data = json.load(pf)
            if plan_data.get("bpm"):
                original["bpm"] = str(plan_data["bpm"])
            if plan_data.get("key"):
                original["key"] = str(plan_data["key"])
            if plan_data.get("cost", {}).get("total_usd"):
                redo_audio_cost = float(plan_data["cost"]["total_usd"])
        except Exception:
            pass
    original["cost"] = str(redo_audio_cost)
    if state is not None:
        add_cost(state, "track_redos", redo_audio_cost)
        add_cost(state, "llm_passes", SONG_LLM_REDO_COST)
        costs = init_cost_tracker(state)
        costs["redo_count"] = costs.get("redo_count", 0) + 1
        save_state(state)

    # CRITICAL: Archive prior take safely, then clear stale DAWAGENT/export directories
    # so phase_2_daw_handoff freshly masters the newly generated stems!
    original["master_path"] = None
    original["master_mp3"] = None
    original["dawagent_mastered"] = False

    arch_res = _archive_and_clear_album_tracks(album_slug, session_slugs=[session_slug], reason=f"t{track_num}_redo")
    if arch_res.get("archive_dir"):
        logger.info(f"Archived prior Track {track_num} master ({arch_res['archived_count']} files) -> {arch_res['archive_dir']}")
    logger.info(f"Cleared {arch_res.get('cleared_count', 0)} stale DAWAGENT/export directory(s) for Track {track_num} redo.")

    if dashboard:
        dashboard.update_track(track_num, title_plain, "complete")

    send_message(
        f"✅ Track {track_num}: <b>{html.escape(title_plain)}</b> ({original.get('bpm', bpm)} BPM, {original.get('key', key)}) "
        f"redone with VØIDRIDE DNA! Routing to DAWAGENT for studio mastering..."
    )
    return tracklist


# ── Composer DAW Master Planning ─────────────────────────────────────────
def build_composer_daw_plan(title, subgenre, bpm, key, stems):
    """
    Generate a genre-aware, composer-tailored DSP chain for DAWAGENT.
    Customizes EQ curves, dynamics, and spatial enhancements per stem to add
    maximum studio polish and punch to the final masters.
    """
    g = (subgenre or "").lower()
    plan_parts = []

    for s_name in stems:
        s_lower = s_name.lower()
        if "drum" in s_lower or "percussion" in s_lower:
            if any(k in g for k in ["phonk", "drift", "hard"]):
                plan_parts.append(
                    f"{s_name}: LSP Gate (fast decay) + Calf 8-Band EQ (boost 52Hz sub, dip 280Hz boxiness, air boost 10kHz) + "
                    f"LSP Compressor (4:1, fast attack 15ms, punch release) + Calf Saturation (tape drive 1.5)"
                )
            elif any(k in g for k in ["witch", "sacral", "gothic"]):
                plan_parts.append(
                    f"{s_name}: LSP Gate + Calf EQ (boost 48Hz, cut 400Hz) + LSP Compressor (glue) + Dragonfly Room (tight 0.8s)"
                )
            else:
                plan_parts.append(
                    f"{s_name}: LSP Gate + Calf EQ (punch) + LSP Compressor (punch) + x42 Stereo Tools (hat width)"
                )
        elif "bass" in s_lower or "808" in s_lower:
            plan_parts.append(
                f"{s_name}: Calf Bass Enhancer (odd harmonics) + Calf EQ (steep low-cut 28Hz, sub-focus 40-75Hz, mono sum < 90Hz) + "
                f"LSP Limiter (-0.5dB ceiling)"
            )
        elif any(k in s_lower for k in ["lead", "melody", "synth"]):
            plan_parts.append(
                f"{s_name}: Calf 8-Band EQ (high-pass 120Hz, presence boost 3.2kHz) + LSP Compressor (smooth 2.5:1) + "
                f"Dragonfly Hall Reverb (2.4s decay, 25% wet)"
            )
        elif "extra_instrument" in s_lower:
            plan_parts.append(
                f"{s_name}: High-Pass 210Hz + Calf Saturator (warm harmonic body) + Calf Exciter (3.8kHz presence) + "
                f"BPM-Locked Calf VintageDelay (tape dub) + Calf Hall Reverb + 808 Sidechain Ducking"
            )
        elif "custom_sample" in s_lower:
            plan_parts.append(
                f"{s_name}: High-Pass 125Hz + Calf Saturator + BPM-Locked Calf VintageDelay (dotted-eighth tape dub) + "
                f"Calf Hall Reverb (2.6s dark tail) + 808 Sidechain Ducking"
            )
        elif any(k in s_lower for k in ["spatial", "3d"]):
            plan_parts.append(
                f"{s_name}: 3D Binaural Haas + Orbital LFO Panning + x42 M/S Widening (136% side) + 808 Sub Sidechain Ducking"
            )
        elif any(k in s_lower for k in ["ear_candy", "foley", "riser", "accent", "sfx"]):
            plan_parts.append(
                f"{s_name}: Beat-Locked Risers + Sub-Drop Impacts + 3D Doppler Foley + Pitched Sample Chops + Plate Reverb"
            )
        elif any(k in s_lower for k in ["texture", "pad", "atmosphere", "b_section"]):
            plan_parts.append(
                f"{s_name}: x42 High-Pass Filter (cut < 140Hz) + Dragonfly Hall Reverb (cavernous 3.5s) + "
                f"Calf Stereo Tools (130% stereo width) + 808 Sidechain Ducking"
            )
        elif any(k in s_lower for k in ["no_drum", "instrument", "main"]):
            plan_parts.append(
                f"{s_name}: Calf 8-Band EQ (sub-focus 45-75Hz, sculpt mids 1.5-4kHz) + LSP Compressor (musical glue 2.8:1) + Demucs Breakdown/Stutter"
            )
        else:
            plan_parts.append(
                f"{s_name}: Calf EQ (presence) + LSP Compressor + Calf Saturation"
            )

    return " | ".join(plan_parts) if plan_parts else "Master_Mix: Calf EQ (sub/air) + LSP Compressor (glue) + loudnorm"


# ── Phase 2: DAW Mastering ──────────────────────────────────────────────
def phase_2_daw_handoff(proposal, tracklist, mode="full", dashboard=None):
    if mode == "sample":
        logger.info("Sample preview mode: skipping DAW mastering entirely.")
        return

    album_name = proposal.get('album', 'release')
    album_slug = album_name.lower().replace(' ', '-').replace('_', '-')
    subgenre = proposal.get('subgenre', proposal.get('genre', 'Electronic'))
    all_mastered = all(
        _is_daw_master_usable(t.get('master_path'), t, mode=mode)
        for t in tracklist
    ) if tracklist else False
    if len(tracklist) >= 5 and all_mastered:
        logger.info(f"All {len(tracklist)} tracks already mastered by DAWAGENT on disk. Skipping Phase 2 DAW handoff.")
        return

    exports_base = "/opt/data/dawagent/exports"
    pending_daw_count = sum(
        1 for idx_c, tc in enumerate(tracklist, 1)
        if not _is_daw_master_usable(
            os.path.join(exports_base, _track_session_slug(album_slug, tc, idx_c)[0], f"{_track_session_slug(album_slug, tc, idx_c)[0]}_MASTER.flac"),
            tc,
            mode=mode,
        )
    )
    if dashboard:
        _keep_sa = dashboard.sub_action if (dashboard.phase == 2 and dashboard.sub_action == "remaster") else ""
        _keep_lbl = dashboard.sub_action_label if _keep_sa else ""
        dashboard.set_phase(
            2,
            detail=f"Mastering {pending_daw_count or len(tracklist)} track(s) via DAWAGENT Calf LV2...",
            items_total=max(1, pending_daw_count or len(tracklist)),
            items_done=0,
            sub_action=_keep_sa,
            sub_action_label=_keep_lbl,
        )

    logger.info(f"Phase 2: Running per-track DAWAGENT mastering for {album_name}...")
    if logger_hub:
        logger_hub.log_event("PHASE_START", {"album": album_name}, phase=2)

    send_message(
        f"🎛️ <b>Phase 2: DAWAGENT Studio Mastering</b>\n"
        f"• Album: <b>{html.escape(album_name)}</b> ({len(tracklist)} tracks)\n"
        f"• Processing: Discrete stem mixing, LSP dynamic processing, and 48kHz/32-bit mastering..."
    )

    handoff_script = "/opt/data/skills/dawagent/dawagent/scripts/handoff.py"

    for i, t in enumerate(tracklist, 1):
        title = t.get('title', f"Track {i}")
        title_plain = re.sub(r'^\d+[\s_\-]*', '', title).replace('_', ' ').strip()
        track_slug = title_plain.lower().replace(' ', '_')
        session_slug = f"{album_slug}-{track_slug}"
        export_dir = os.path.join(exports_base, session_slug)
        master_flac = os.path.join(export_dir, f"{session_slug}_MASTER.flac")
        master_mp3 = os.path.join(export_dir, f"{session_slug}_MASTER.mp3")

        # 1. Reuse existing export ONLY if it is fresh and matches full-length duration (never reuse stale 20s sample exports!)
        if _is_daw_master_usable(master_flac, t, mode=mode):
            logger.info(f"[{i}/{len(tracklist)}] Reusing existing DAW master: {master_flac}")
            t['master_path'] = master_flac
            t['master_mp3'] = master_mp3
            t['dawagent_mastered'] = True
            continue
        elif os.path.exists(master_flac):
            logger.warning(f"[{i}/{len(tracklist)}] Existing DAW master is stale or too short for mode={mode}; clearing before re-mastering: {master_flac}")
            for _stale_f in (
                master_flac,
                master_mp3,
                os.path.join(export_dir, "production_receipt.json"),
                os.path.join(export_dir, "notification.json"),
            ):
                if os.path.exists(_stale_f):
                    try:
                        os.remove(_stale_f)
                    except Exception:
                        pass

        # 2. Collect stems or mix file for this track (recovering production_dir after --resume if needed)
        prod_dir = _resolve_track_production_dir(t, album_slug)
        if prod_dir:
            t['production_dir'] = prod_dir
        stems_to_use = []
        stem_names = []

        # Priority 1: Full-length 3D-arranged discrete stems exported by master-producer.py (01_main, 02_texture, 03_atmosphere, 04_spatial, 06_ear_candy_bus)
        daw_stem_files = sorted(glob.glob(os.path.join(prod_dir, "daw_stems", "*.wav")))
        if len(daw_stem_files) >= 2:
            stems_to_use = daw_stem_files
            stem_names = [Path(s).stem for s in daw_stem_files]

        # Priority 2: Check for demucs stems if daw_stems unavailable
        if not stems_to_use:
            demucs_dirs = glob.glob(os.path.join(prod_dir, "stems", "demucs", "htdemucs", "*"))
            if demucs_dirs and os.path.isdir(demucs_dirs[0]):
                d_dir = demucs_dirs[0]
                d_drums = os.path.join(d_dir, "drums.wav")
                d_nodrums = os.path.join(d_dir, "no_drums.wav")
                if os.path.exists(d_drums) and os.path.exists(d_nodrums):
                    stems_to_use = [d_drums, d_nodrums]
                    stem_names = ["Drums", "Instrumentation"]

        # Priority 3: Check for main/texture/atmosphere/spatial stems (including singles/ and sfx/ subdirs)
        if not stems_to_use:
            raw_stems = sorted(
                glob.glob(os.path.join(prod_dir, "stems", "**", "*.wav"), recursive=True)
                + glob.glob(os.path.join(prod_dir, "stems", "**", "*.mp3"), recursive=True)
            )
            valid_stems = [
                s for s in raw_stems
                if not s.endswith("_fx.wav") and "demucs" not in s.replace("\\", "/").split("/")
            ]
            if len(valid_stems) >= 2:
                stems_to_use = valid_stems
                stem_names = [Path(s).stem.replace('_', ' ').title() for s in valid_stems]

        # Priority 4: Fallback to pre-mixed wav/flac if stems unavailable
        if not stems_to_use:
            mix_candidates = glob.glob(os.path.join(prod_dir, "mix_*.wav"))
            if mix_candidates:
                stems_to_use = [mix_candidates[0]]
                stem_names = ["Master_Mix"]
            elif t.get('flac_path') and os.path.exists(t['flac_path']):
                stems_to_use = [t['flac_path']]
                stem_names = ["Master_Mix"]

        if not stems_to_use:
            logger.warning(f"No audio files found to hand off for track {title}, keeping native master.")
            t['master_path'] = t.get('flac_path') or t.get('mp3_path')
            t['master_mp3'] = t.get('mp3_path')
            t['dawagent_mastered'] = False
            continue

        # 3. Build Composer's tailored DSP processing plan
        t_bpm = t.get('bpm', proposal.get('bpm', 120))
        t_key = t.get('key', proposal.get('key', 'Cm'))
        dsp_plan = build_composer_daw_plan(title_plain, subgenre, t_bpm, t_key, stem_names)

        # 4. Dispatch handoff to DAWAGENT
        logger.info(f"Submitting track [{i}/{len(tracklist)}] {title_plain} to DAWAGENT session: {session_slug}")
        if dashboard:
            dashboard.start_item(i, f"Track {i}/{len(tracklist)} — {title_plain} (Calf LV2 mastering)")

        send_message(
            f"🎛️ <i>[{i}/{len(tracklist)}]</i> Routing <b>{html.escape(title_plain)}</b> into DAWAGENT...\n"
            f"• Session: <code>{session_slug}</code> ({len(stems_to_use)} stems)\n"
            f"• Composer DSP Plan: <i>{html.escape(dsp_plan[:90])}...</i>"
        )

        handoff_cmd = [
            "/opt/hermes/.venv/bin/python3", handoff_script, "write",
            "--session", session_slug,
            "--bpm", str(t_bpm if str(t_bpm).isdigit() else 134),
            "--stems", ",".join(stems_to_use),
            "--stem-names", ",".join(stem_names),
            "--plan", dsp_plan,
            "--source", "album_pipeline",
            "--album", album_name,
            "--profile", "vidride",
            "--notes", f"{album_name} Track {i}: {title_plain} ({subgenre}, {t_key})"
        ]
        if prod_dir and os.path.isdir(prod_dir):
            handoff_cmd.extend(["--production-dir", prod_dir])
        if isinstance(t.get("mix_tweaks"), dict) and t["mix_tweaks"]:
            handoff_cmd.extend(["--mix-tweaks", json.dumps(t["mix_tweaks"])])
        # Clear any leftover completion sentinel from an earlier take before dispatching handoff
        for _old_sentinel in (
            os.path.join(export_dir, "production_receipt.json"),
            os.path.join(export_dir, "notification.json"),
        ):
            if os.path.exists(_old_sentinel):
                try:
                    os.remove(_old_sentinel)
                except Exception:
                    pass
        submit_ts = time.time()
        h_res = subprocess.run(handoff_cmd, capture_output=True, text=True)
        if h_res.returncode != 0:
            logger.error(f"Handoff write failed for {title_plain}: {h_res.stderr[-200:]}")
            t['master_path'] = t.get('flac_path') or t.get('mp3_path')
            t['master_mp3'] = t.get('mp3_path')
            continue

        # 5. Wait for DAWAGENT auto_processor to finish FLAC + MP3 + production_receipt.json (up to 240s)
        logger.info(f"Waiting for DAWAGENT auto_processor on {session_slug}...")
        poll_start = time.time()
        max_poll = 240
        daw_ok = False
        _last_flac_sz = -1
        _stable_since = None

        while time.time() - poll_start < max_poll:
            time.sleep(3)
            if _is_daw_export_complete(export_dir, master_flac, master_mp3, min_mtime=submit_ts):
                daw_ok = True
                break
            # Fallback only near timeout if a custom processor wrote a complete FLAC without a receipt
            if os.path.isfile(master_flac):
                try:
                    cur_sz = os.path.getsize(master_flac)
                    if cur_sz > 10000:
                        if cur_sz == _last_flac_sz:
                            if _stable_since is None:
                                _stable_since = time.time()
                            elif (time.time() - _stable_since) >= 15.0 and (time.time() - poll_start) >= (max_poll - 20):
                                logger.warning(f"DAWAGENT receipt missing near timeout for {session_slug}, accepting stable FLAC ({cur_sz} bytes).")
                                daw_ok = True
                                break
                        else:
                            _last_flac_sz = cur_sz
                            _stable_since = None
                except Exception:
                    pass

        if daw_ok:
            logger.info(f"✓ DAWAGENT mastering complete for {title_plain}: {master_flac}")
            t['master_path'] = master_flac
            # Ensure mastered MP3 is available for reference preview
            if not os.path.exists(master_mp3) or os.path.getsize(master_mp3) < 1000:
                mp3_wait_start = time.time()
                while time.time() - mp3_wait_start < 10:
                    if os.path.exists(master_mp3) and os.path.getsize(master_mp3) > 1000:
                        break
                    time.sleep(1)
            # If still not created by auto_processor, convert now with ffmpeg
            if not os.path.exists(master_mp3) or os.path.getsize(master_mp3) < 1000:
                subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", master_flac, "-codec:a", "libmp3lame", "-b:a", "320k", "-ar", "48000", master_mp3], capture_output=True, timeout=30)
            t['master_mp3'] = master_mp3 if os.path.exists(master_mp3) else t.get('mp3_path')
            t['dawagent_mastered'] = True
            if t.get("mix_tweaks"):
                t["last_mix_tweaks"] = dict(t["mix_tweaks"])
                t.pop("mix_tweaks", None)
            send_message(f"✅ <i>[{i}/{len(tracklist)}]</i> <b>{html.escape(title_plain)}</b> mastered by DAWAGENT! (48kHz/32-bit studio master)")
            if dashboard:
                dashboard.record_item_done(label=f"Mastered {i}/{len(tracklist)}: {title_plain}")
        else:
            logger.warning(f"DAWAGENT timed out for {title_plain} ({max_poll}s), falling back to native master.")
            t['master_path'] = t.get('flac_path') or t.get('mp3_path')
            t['master_mp3'] = t.get('mp3_path')
            send_message(f"⚠️ <i>[{i}/{len(tracklist)}]</i> DAWAGENT timed out for <b>{html.escape(title_plain)}</b> — safely kept native 24-bit/48kHz master.")

    send_message(f"🎚️ <b>All {len(tracklist)} tracks mastered!</b> Ready for Song Review.")
    logger.info("Phase 2 complete: All track masters ready.")


# ── Phase 3: Song Review ────────────────────────────────────────────────
def build_song_review_keyboard(tracklist, mode="full"):
    """Build compact interactive Telegram review keyboard supporting single-track, multi-track,
    album-wide updates, expanded 'More Edits', sample-to-full album upgrade (when mode == 'sample'),
    and full-album reproduction.
    """
    is_sample = str(mode or "full").strip().lower() == "sample"
    if is_sample:
        buttons = [
            [{"text": "🚀 Produce Full Versions (Keep Edits)", "callback_data": "ap:songs:upgrade_full"}],
            [
                {"text": "🎛️ Adjust All Samples", "callback_data": "ap:songs:album_menu"},
                {"text": "🎯 Pick Multiple Tracks", "callback_data": "ap:songs:multi_start"},
            ],
            [{"text": "✨ More Edits (Vibe / Tempo / Style)", "callback_data": "ap:songs:more_edits:all"}],
        ]
    else:
        buttons = [
            [{"text": "✅ Approve All Songs", "callback_data": "ap:songs:approve"}],
            [
                {"text": "🎛️ Update All Songs", "callback_data": "ap:songs:album_menu"},
                {"text": "🎯 Pick Multiple Tracks", "callback_data": "ap:songs:multi_start"},
            ],
            [{"text": "✨ More Edits (Vibe / Tempo / Style)", "callback_data": "ap:songs:more_edits:all"}],
        ]
    row = []
    for t in tracklist:
        n = t.get("track")
        raw_title = re.sub(r"^\d+[\s_\-]*", "", str(t.get("title") or f"Track {n}")).replace("_", " ").strip().upper()
        short_t = (raw_title[:15].rstrip() + "…") if len(raw_title) > 16 else raw_title
        row.append({"text": f"🔧 {n}. {short_t}", "callback_data": f"ap:songs:redo:{n}"})
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    if is_sample:
        buttons.append([
            {"text": "🔁 Reproduce Whole Album", "callback_data": "ap:songs:reject"},
            {"text": "📥 Package Samples", "callback_data": "ap:songs:flac"},
        ])
    else:
        buttons.append([
            {"text": "📥 Re-package FLACs", "callback_data": "ap:songs:flac"},
            {"text": "🔁 Reproduce Whole Album", "callback_data": "ap:songs:reject"},
        ])
    return buttons


def phase_3_song_review(tracklist, proposal=None, dashboard=None, updated_tracks=None, mode="full"):
    is_sample = str(mode or "full").strip().lower() == "sample"
    if dashboard:
        dashboard.set_phase(
            3,
            detail=(
                "Sample previews ready — adjust samples or produce full versions below"
                if is_sample
                else "Masters ready — waiting for your approval or revisions below"
            ),
            items_total=0,
            waiting_review=True,
            notify_popup=True,
        )

    album_name = proposal.get("album", "Release") if proposal else "Album"
    total_tracks = len(tracklist)
    upd_set = {int(x) for x in (updated_tracks or []) if str(x).isdigit()}
    adj_count = len((proposal or {}).get("sample_adjustments") or [])

    # 1. Send clear, structured preview announcement
    if upd_set and len(upd_set) < total_tracks:
        upd_label = ", ".join(str(x) for x in sorted(upd_set))
        kind_lbl = "Sample Preview(s)" if is_sample else "Track(s)"
        send_message(
            f"✨ <b>{html.escape(album_name)} — {kind_lbl} {upd_label} Updated</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎧 Listen to the refreshed 320kbps MP3 preview(s) below:"
        )
    elif is_sample:
        adj_badge = f"\n📝 <i>{adj_count} edit(s) logged — will automatically carry into Full Album production.</i>" if adj_count else ""
        send_message(
            f"⚡ <b>{html.escape(album_name)} — All {total_tracks} Sample Previews Ready (20s)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎧 Listen below, adjust any track(s) with buttons, or upgrade straight into full-length songs:{adj_badge}"
        )
    else:
        send_message(
            f"🎚️ <b>{html.escape(album_name)} — All {total_tracks} Tracks Mastered</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✨ Every track has completed 48kHz/32-bit DAW stem mastering & Calf LV2 processing.\n"
            f"🎧 <b>Reference Masters (320kbps MP3) for inline preview below:</b>"
        )

    # 2. Deliver masters for inline preview (if partial fix, send updated tracks clearly; full review sends all)
    preview_list = (
        [t for t in tracklist if int(t.get("track", 0) or 0) in upd_set]
        if (upd_set and len(upd_set) < total_tracks)
        else tracklist
    )
    for t in preview_list:
        track_num = t.get('track', '?')
        title = t.get('title', f"Track {track_num}")
        bpm = t.get('bpm', proposal.get('bpm', '?') if proposal else '?')
        key = t.get('key', proposal.get('key', '?') if proposal else '?')

        # Verify master MP3 exists; convert from master FLAC if needed
        mp3 = t.get('master_mp3')
        if (not mp3 or not os.path.exists(mp3)) and t.get('master_path') and os.path.exists(t['master_path']):
            mp3_candidate = t['master_path'].replace('.flac', '.mp3')
            if os.path.exists(mp3_candidate):
                mp3 = mp3_candidate
                t['master_mp3'] = mp3
            else:
                subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", t['master_path'], "-codec:a", "libmp3lame", "-b:a", "320k", "-ar", "48000", mp3_candidate], capture_output=True, timeout=30)
                if os.path.exists(mp3_candidate):
                    mp3 = mp3_candidate
                    t['master_mp3'] = mp3
        if not mp3 or not os.path.exists(mp3):
            mp3 = t.get('mp3_path')

        if mp3 and os.path.exists(mp3):
            badge = "✨ UPDATED · " if (upd_set and int(track_num or 0) in upd_set) else ""
            tag_lbl = "20s Sample" if is_sample else "Mastered"
            dur_s = _probe_audio_duration(mp3)
            dur_lbl = f" · {int(dur_s // 60)}:{int(dur_s % 60):02d}" if dur_s else ""
            send_audio(mp3, caption=f"🎵 {badge}[{track_num}/{total_tracks}] {title} ({tag_lbl}{dur_lbl} · {bpm} BPM · {key})")

    # 3. Always package and deliver BOTH external and internal download links
    _package_and_share_flacs(tracklist, proposal)

    # 4. Mode-aware interactive review buttons
    buttons = build_song_review_keyboard(tracklist, mode=mode)

    if is_sample:
        guide_txt = (
            "👆 <b>Review your 20s sample previews — dial them in, then produce the full album:</b>\n"
            "• <b>🚀 Produce Full Versions (Keep Edits)</b> — builds full ~3m40s chapters + ~4m closer carrying forward your edits\n"
            "• <b>✨ More Edits</b> — 1-tap bass, tempo, bounce, tighter instruments, darker vibe, or custom notes\n"
            "• <b>🎛️ Adjust All Samples / 🎯 Pick Multiple / 🔧 1–5</b> — tweak, layer, or redo any sample(s) cheaply first\n"
            "• <b>🔁 Reproduce Whole Album</b> — fresh direction for either full tracks or new samples"
        )
    else:
        guide_txt = (
            "👆 <b>Review your tracks — tap a button below or reply in chat:</b>\n"
            "• <b>✨ More Edits</b> — 1-tap bass, tempo, bounce, tighter instruments, darker vibe, or custom notes\n"
            "• <b>🎛️ Update All Songs</b> — add an instrument/sample or tweak bass/mix on every track\n"
            "• <b>🎯 Pick Multiple Tracks</b> — check specific tracks to tweak, layer, or redo together\n"
            "• <b>🔧 1–5 Track Buttons</b> — quick DSP fix ($0), add layer (+$0.02–$0.19), or full redo\n"
            "• <b>🔁 Reproduce Whole Album</b> — archives current take safely & regenerates all 5 tracks"
        )

    send_message(guide_txt, reply_markup={"inline_keyboard": buttons})

    while True:
        flag, content = poll_flags()
        if flag == "songs_approved":
            if _cr is not None:
                try:
                    _cr.record_hitl_feedback(
                        "songs_approved",
                        album=album_name,
                        subgenre=(proposal or {}).get("subgenre", ""),
                        bpm=(proposal or {}).get("bpm", ""),
                        key=(proposal or {}).get("key", ""),
                        tracks=[str(t.get("title", "")) for t in tracklist if isinstance(t, dict)],
                    )
                except Exception as _he:
                    logger.warning(f"HITL record songs_approved warning: {_he}")
            return "approved", None
        elif flag == "songs_flac_requested":
            send_message("📦 Re-packaging FLACs + playlist via Cloudflare tunnel...")
            _package_and_share_flacs(tracklist, proposal)
            continue

        fix_action = parse_song_fix_flag(flag, content, total_tracks=total_tracks)
        if fix_action:
            f_mode = fix_action["mode"]
            f_targets = fix_action["targets"]
            f_fb = fix_action["feedback"]
            if _cr is not None:
                try:
                    if f_mode in ("remake_album", "remake_full", "remake_samples"):
                        _cr.record_hitl_feedback(
                            "album_rejected",
                            album=album_name,
                            subgenre=(proposal or {}).get("subgenre", ""),
                            directive=f_fb,
                        )
                    elif f_mode == "upgrade_full":
                        _cr.record_hitl_feedback(
                            "songs_approved",
                            album=album_name,
                            subgenre=(proposal or {}).get("subgenre", ""),
                            bpm=(proposal or {}).get("bpm", ""),
                            key=(proposal or {}).get("key", ""),
                            directive=f_fb,
                            tracks=[str(t.get("title", "")) for t in tracklist if isinstance(t, dict)],
                        )
                    else:
                        for tn in f_targets:
                            _rt = next((t for t in tracklist if isinstance(t, dict) and int(t.get("track", 0) or 0) == tn), {})
                            _cr.record_hitl_feedback(
                                f"track_{f_mode}",
                                album=album_name,
                                track_num=tn,
                                track_title=str(_rt.get("title", f"Track {tn}")),
                                subgenre=(proposal or {}).get("subgenre", ""),
                                directive=f_fb,
                                bpm=_rt.get("bpm"),
                                key=str(_rt.get("key", "")),
                            )
                except Exception as _he:
                    logger.warning(f"HITL record {f_mode} warning: {_he}")
            if f_mode in ("remake_album", "remake_full", "remake_samples", "upgrade_full"):
                return f_mode, f_fb
            return f_mode, fix_action


def _package_and_share_flacs(tracklist, proposal):
    try:
        album_title = proposal.get("album", "ALBUM").strip()
        album_slug = album_title.lower().replace(" ", "-").replace("_", "-")
        exports_base = "/opt/data/music/exports" if os.path.exists("/opt/data/music") else r"D:\music\exports"
        pack_dir = os.path.join(exports_base, album_slug)
        os.makedirs(pack_dir, exist_ok=True)

        flac_files = []
        for idx, t in enumerate(tracklist):
            flac = t.get("master_path") or t.get("flac_path")
            title = t.get("title", f"Track_{idx+1}").strip()
            clean_t = title.replace(" ", "_")
            if flac and os.path.exists(flac):
                dest_name = f"{(idx+1):02d}_{clean_t}_MASTER.flac"
                dest = os.path.join(pack_dir, dest_name)
                if os.path.abspath(flac) != os.path.abspath(dest):
                    shutil.copy2(flac, dest)
                flac_files.append(dest_name)
            elif t.get("mp3_path") and os.path.exists(t["mp3_path"]):
                dest_name = f"{(idx+1):02d}_{clean_t}.mp3"
                dest = os.path.join(pack_dir, dest_name)
                if os.path.abspath(t["mp3_path"]) != os.path.abspath(dest):
                    shutil.copy2(t["mp3_path"], dest)
                flac_files.append(dest_name)

        if not flac_files:
            send_message(f"⚠️ No completed audio tracks found for <b>{html.escape(album_title)}</b> yet. Production is currently in progress.")
            return

        win_folder_path = f"D:\\music\\exports\\{album_slug}"
        playlist_filename = f"{album_slug}_playlist.m3u8"
        playlist_path = os.path.join(pack_dir, playlist_filename)
        win_playlist_path = f"{win_folder_path}\\{playlist_filename}"

        # M3U8 playlist - ONLY when all tracks are present
        total_expected = len(tracklist) if tracklist else 5
        has_playlist = len(flac_files) >= total_expected and total_expected > 1
        if has_playlist:
            with open(playlist_path, "w", encoding="utf-8") as pf:
                pf.write("#EXTM3U\n")
                pf.write(f"#PLAYLIST:{album_title} (VØIDRIDE Studio Masters)\n")
                for idx, fname in enumerate(flac_files, 1):
                    t_title = tracklist[idx - 1].get("title", fname) if idx <= len(tracklist) else fname
                    pf.write(f"#EXTINF:-1,VØIDRIDE - {t_title}\n{win_folder_path}\\{fname}\n")

        # Tag metadata
        tag_script = "/opt/data/skills/delivery-receipt/scripts/tag_metadata.py"
        if os.path.exists(tag_script):
            subprocess.run(["/opt/hermes/.venv/bin/python3", tag_script, "--dir", pack_dir], capture_output=True, timeout=60)

        # Share via Cloudflare tunnel & local service
        res = subprocess.run(["/opt/hermes/.venv/bin/python3", SHARE_SCRIPT, "--path", pack_dir], capture_output=True, text=True, timeout=120)
        external_link = None
        internal_link = None
        for line in res.stdout.splitlines():
            if "[EXTERNAL LINK]" in line:
                external_link = line.split("[EXTERNAL LINK]")[-1].strip()
            elif "[INTERNAL LINK]" in line:
                internal_link = line.split("[INTERNAL LINK]")[-1].strip()

        if has_playlist and os.path.exists(playlist_path):
            send_document(playlist_path, caption=f"🎶 <b>{html.escape(album_title)}</b> — Windows VLC Playlist (.m3u8)")

        pl_suffix = " + VLC playlist" if has_playlist else ""
        msg = (
            f"📦 <b>{html.escape(album_title)} — Full Master Archive</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🎵 {len(flac_files)} Tracks (48kHz/24-bit Studio FLACs{pl_suffix})\n\n"
        )
        if external_link:
            msg += f"🌐 <b>External Download (Cloudflare / Mobile):</b>\n🔗 <a href='{external_link}'>{external_link}</a>\n\n"
        if internal_link:
            msg += f"🏠 <b>Internal Download (Tailscale / LAN):</b>\n🔗 <a href='{internal_link}'>{internal_link}</a>\n\n"
        msg += f"📁 <b>Windows Local Folder:</b>\n<code>{html.escape(win_folder_path)}</code>\n"
        if has_playlist:
            msg += f"🎶 <b>Windows VLC Playlist:</b>\n<code>{html.escape(win_playlist_path)}</code>\n"

        send_message(msg)
    except Exception as e:
        send_message(f"❌ FLAC packaging error: {e}")


# ── Phase 4: Album Cover Art ───────────────────────────────────────────
def get_current_moon_phase(dt=None):
    """
    Calculate dynamic astronomical moon phase using synodic lunar cycle.
    Returns (phase_name, atmospheric_description).
    """
    if dt is None:
        dt = datetime.now(timezone.utc)
    ref = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
    diff_days = (dt - ref).total_seconds() / 86400.0
    synodic = 29.53058867
    cycle = (diff_days % synodic) / synodic

    if cycle < 0.03 or cycle >= 0.97:
        return "New Moon", "a dark, near-invisible new moon obscured by dense smog"
    elif cycle < 0.22:
        return "Waxing Crescent", "a razor-thin waxing crescent moon hanging sharp and cold in the night sky"
    elif cycle < 0.28:
        return "First Quarter", "a stark, half-lit first quarter moon carving sharp shadows"
    elif cycle < 0.47:
        return "Waxing Gibbous", "a luminous waxing gibbous moon casting heavy silver rim light"
    elif cycle < 0.53:
        return "Full Moon", "a blinding, silver-white full moon piercing through nocturnal haze"
    elif cycle < 0.72:
        return "Waning Gibbous", "a cold waning gibbous moon casting pale rim light and diffused glows through the mist"
    elif cycle < 0.78:
        return "Last Quarter", "a stark half-lit waning last quarter moon cutting through the gloom"
    else:
        return "Waning Crescent", "a delicate waning crescent moon glowing faintly above the skyline"


def sanitize_prompt_for_venice(prompt, max_len=1450):
    """
    Ensure prompt satisfies Venice AI validation (max 1500 chars) and enforces strict NO TEXT / NO GRAFFITI.
    """
    prompt = prompt.strip()
    suffix = " NO TEXT, NO LETTERS, NO TYPOGRAPHY, NO WORDS, NO GRAFFITI, NO SIGNAGE"
    if "NO TEXT" in prompt.upper() and "NO GRAFFITI" in prompt.upper():
        suffix = ""
    elif "NO TEXT" in prompt.upper():
        suffix = ", NO GRAFFITI, NO SIGNAGE"
    avail_len = max_len - len(suffix)
    if len(prompt) > avail_len:
        trimmed = prompt[:avail_len]
        last_period = trimmed.rfind('.')
        if last_period > avail_len - 150:
            prompt = trimmed[:last_period + 1]
        else:
            last_space = trimmed.rfind(' ')
            if last_space > 0:
                prompt = trimmed[:last_space]
            else:
                prompt = trimmed
    return (prompt + suffix).strip()


TRACK_SHOT_SCALES = [
    ("architectural_wide", "Low-angle 24mm anamorphic architectural wide shot establishing a vast sub-space inside the album's world"),
    ("interior_pov", "Intimate 35mm interior / cockpit / close tactile console perspective inside the album's world"),
    ("surreal_artifact_mid", "Hypnotic 50mm medium shot on a singular sculptural, organic, or cybernetic focal phenomenon native to the album's world"),
    ("oblique_geometric_overhead", "High-angle 30-degree oblique geometric shadow and wet-reflection composition inside the album's world"),
    ("nocturnal_horizon_silhouette", "Sweeping widescreen nocturnal aftermath and distant horizon silhouette closing the album's world"),
]

OFF_WORLD_LITERAL_PUN_TERMS = [
    ("shipping container", "dark monolithic urban architecture"),
    ("shipping containers", "dark monolithic urban structures"),
    ("cargo port", "rain-slicked midnight avenue"),
    ("cargo dock", "wet obsidian causeway"),
    ("ocean pier", "nocturnal concrete overlook"),
    ("submarine cable", "glowing neural filament"),
    ("submarine cables", "glowing neural filaments"),
    ("nuclear cooling tower", "subterranean monolithic heat-exchange shaft"),
    ("nuclear cooling towers", "subterranean monolithic heat-exchange shafts"),
    ("nuclear power plant", "dark cybernetic subterranean facility"),
    ("sunny beach", "mist-shrouded midnight shoreline"),
    ("bright daylight", "deep midnight chiaroscuro"),
    ("clear blue sky", "obsidian smog-veiled night sky"),
]


def _hue_to_palette_name(hue_deg):
    h = hue_deg % 360.0
    if h < 18 or h >= 342:
        return "crimson neon red"
    elif h < 45:
        return "molten sodium amber"
    elif h < 72:
        return "acid volt yellow"
    elif h < 150:
        return "electric bioluminescent green"
    elif h < 205:
        return "ice electric cyan"
    elif h < 255:
        return "cobalt sapphire glow"
    elif h < 305:
        return "deep ultraviolet violet"
    else:
        return "hyper neon magenta"


def extract_album_cover_palette_summary(image_path, fallback_visual=""):
    """
    Inspect the approved Phase 4 album_cover_bg.png pixel palette so all 5 track covers
    inherit the exact same lighting color grade. Falls back cleanly to text cues if offline/missing.
    """
    if image_path and os.path.exists(image_path):
        try:
            import colorsys
            from PIL import Image
            with Image.open(image_path) as im:
                rgb_im = im.convert("RGB")
                resample = Image.Resampling.BOX if hasattr(Image, "Resampling") else Image.BOX
                thumb = rgb_im.resize((96, 96), resample)
            bins = [0.0] * 36
            hue_rgb_acc = [[0.0, 0.0, 0.0, 0.0] for _ in range(36)]
            for y in range(96):
                for x in range(96):
                    r, g, b = thumb.getpixel((x, y))
                    hv, sv, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                    if vv > 0.12 and sv > 0.16:
                        wgt = (sv ** 1.3) * (vv ** 1.1)
                        bi = int((hv * 360.0) // 10.0) % 36
                        bins[bi] += wgt
                        hue_rgb_acc[bi][0] += r * wgt
                        hue_rgb_acc[bi][1] += g * wgt
                        hue_rgb_acc[bi][2] += b * wgt
                        hue_rgb_acc[bi][3] += wgt
            if sum(bins) > 0.5:
                ranked = sorted(range(36), key=lambda i: bins[i], reverse=True)
                b1 = ranked[0]
                h1 = (b1 * 10.0 + 5.0) % 360.0
                b2 = None
                for cand in ranked[1:]:
                    hc = (cand * 10.0 + 5.0) % 360.0
                    dist = abs(hc - h1) % 360.0
                    dist = 360.0 - dist if dist > 180.0 else dist
                    if dist >= 35.0 and bins[cand] >= bins[b1] * 0.15:
                        b2 = cand
                        break

                def _bin_hex(b_idx):
                    acc = hue_rgb_acc[b_idx]
                    if acc[3] <= 0:
                        return "#00F0FF"
                    rr = int(round(acc[0] / acc[3]))
                    gg = int(round(acc[1] / acc[3]))
                    bb = int(round(acc[2] / acc[3]))
                    return f"#{rr:02X}{gg:02X}{bb:02X}"

                desc1 = f"{_hue_to_palette_name(h1)} ({_bin_hex(b1)})"
                if b2 is not None:
                    h2 = (b2 * 10.0 + 5.0) % 360.0
                    desc2 = f"{_hue_to_palette_name(h2)} ({_bin_hex(b2)})"
                    return f"Pitch-black obsidian shadows lit strictly by {desc1} and {desc2}"
                return f"Pitch-black obsidian shadows lit strictly by {desc1} with cold specular rim reflections"
        except Exception as e:
            logger.warning(f"Album cover palette extraction fallback: {e}")

    vis_clean = (fallback_visual or "").strip()
    if vis_clean:
        return f"Pitch-black nocturnal shadows anchored to the album visual palette ({vis_clean[:160]})"
    return "Pitch-black obsidian shadows with electric cyan and deep ultraviolet neon highlights"


def _scrub_off_world_puns_and_cap_motifs(tracks_out, album_visual, locked_world, locked_palette, moon_name, moon_desc):
    """
    Deterministic guardrail applied to every Album Visual Showrunner plan:
      1. Strips off-world literal title puns unless explicitly part of `album_visual`.
      2. Enforces strict album-wide motif caps across all 5 tracks:
         - fedora silhouette: <= 1 track total
         - katana blade: <= 1 track total
         - moon: <= 2 tracks total
      3. Ensures every track has a distinct shot scale and explicit palette/world lock.
    """
    vis_low = (album_visual or "").lower()
    fedora_seen = 0
    katana_seen = 0
    moon_seen = 0
    used_scales = set()

    fedora_re = re.compile(r"[^.;,]*\b(fedora|wide-brimmed hat|trench\s*coat figure)\b[^.;,]*[.,;]?", re.IGNORECASE)
    katana_re = re.compile(r"[^.;,]*\b(katana|tsuka|samurai sword|japanese sword)\b[^.;,]*[.,;]?", re.IGNORECASE)
    moon_re = re.compile(r"[^.;,]*\b(moon|crescent|gibbous|lunar)\b[^.;,]*[.,;]?", re.IGNORECASE)

    cleaned_tracks = []
    for idx, item in enumerate(tracks_out):
        default_scale_id, default_scale_desc = TRACK_SHOT_SCALES[idx % len(TRACK_SHOT_SCALES)]
        scale_id = str(item.get("shot_scale") or default_scale_id).strip().lower().replace(" ", "_")
        if scale_id in used_scales:
            scale_id = default_scale_id
        used_scales.add(scale_id)

        prompt_txt = str(item.get("image_prompt") or "").strip()
        # 1. Scrub off-world literal title puns unless native to the album's own visual brief
        for bad_term, safe_repl in OFF_WORLD_LITERAL_PUN_TERMS:
            if bad_term not in vis_low and bad_term in prompt_txt.lower():
                prompt_txt = re.sub(re.escape(bad_term), safe_repl, prompt_txt, flags=re.IGNORECASE)

        # 2. Enforce strict motif caps across the 5-track series
        if fedora_re.search(prompt_txt):
            if fedora_seen >= 1:
                prompt_txt = fedora_re.sub(" ", prompt_txt)
            else:
                fedora_seen += 1
        if katana_re.search(prompt_txt):
            if katana_seen >= 1:
                prompt_txt = katana_re.sub(" ", prompt_txt)
            else:
                katana_seen += 1
        if moon_re.search(prompt_txt):
            if moon_seen >= 2:
                prompt_txt = moon_re.sub(" ", prompt_txt)
            else:
                moon_seen += 1

        prompt_txt = re.sub(r"\s{2,}", " ", prompt_txt).strip(" ,;-")
        if locked_palette and locked_palette[:28].lower() not in prompt_txt.lower():
            prompt_txt = f"{prompt_txt}. Color & lighting grade: {locked_palette}."
        if "35mm" not in prompt_txt.lower() and "anamorphic" not in prompt_txt.lower():
            prompt_txt = f"Photorealistic 35mm anamorphic cinema frame, shallow depth of field, subtle film grain. {prompt_txt}"

        item_clean = {
            "track_number": idx + 1,
            "title": str(item.get("title") or f"TRACK {idx + 1}").strip().upper(),
            "shot_scale": scale_id,
            "focal_subject": str(item.get("focal_subject") or default_scale_desc).strip(),
            "image_prompt": sanitize_prompt_for_venice(prompt_txt),
        }
        cleaned_tracks.append(item_clean)

    return cleaned_tracks


def _build_deterministic_visual_blueprint(proposal, tracklist, locked_palette):
    """Offline / fallback cohesive 5-cover visual blueprint strictly anchored to the album's world."""
    album_name = proposal.get("album", "UNKNOWN ALBUM")
    album_visual = (proposal.get("visual") or "rain-slicked midnight cyberpunk metropolis shrouded in fog").strip()
    subgenre = proposal.get("subgenre", "dark nightride trap")
    moon_name, moon_desc = get_current_moon_phase()

    locked_world = f"Unified nocturnal visual universe of '{album_name}': {album_visual}"
    camera_treatment = "Photorealistic ARRI Alexa 65 anamorphic 35mm film still, wet specular reflections, volumetric haze, razor-sharp textures, subtle halation"

    raw_tracks = []
    for idx, t in enumerate(tracklist):
        t_title = str(t.get("title") or f"TRACK {idx + 1}").strip().upper()
        scale_id, scale_desc = TRACK_SHOT_SCALES[idx % len(TRACK_SHOT_SCALES)]
        motif_clause = ""
        if idx == 0:
            motif_clause = f"High in the mist, {moon_desc} ({moon_name}) casts cold rim light."
        elif idx == 1:
            motif_clause = "A matte-black katana hilt rests subtly in deep shadow along the console edge."
        elif idx == 4:
            motif_clause = "In the distant background haze stands the motionless dark silhouette of a figure in a wide-brimmed fedora, face completely obscured."

        img_prompt = (
            f"{camera_treatment}. {scale_desc} set strictly inside the exact world of {album_visual}. "
            f"Visual chapter interpreting '{t_title}' ({subgenre}) through environmental light, architecture, and atmosphere within this world — "
            f"never breaking setting continuity. {motif_clause} "
            f"Color & lighting grade: {locked_palette}."
        )
        raw_tracks.append({
            "track_number": idx + 1,
            "title": t_title,
            "shot_scale": scale_id,
            "focal_subject": f"{scale_id} chapter for {t_title}",
            "image_prompt": img_prompt,
        })

    tracks_checked = _scrub_off_world_puns_and_cap_motifs(
        raw_tracks, album_visual, locked_world, locked_palette, moon_name, moon_desc
    )
    return {
        "album": album_name,
        "locked_world": locked_world,
        "locked_palette": locked_palette,
        "camera_treatment": camera_treatment,
        "moon_phase": moon_name,
        "tracks": tracks_checked,
    }


def plan_album_visual_showrunner(proposal, tracklist, album_cover_bg_path=None, state=None, force=False):
    """
    Single-Pass 'Album Visual Showrunner' (Phase 5 Art Direction Blueprint):
    Plans all 5 track covers TOGETHER in one unified LLM pass anchored to the approved
    Phase 4 Album Cover's world, lighting palette, and lens treatment so:
      1. Every track cover clearly belongs to the exact same visual world & color grade.
      2. Zero off-world literal title puns occur (e.g. no daytime shipping ports on an ocular cyber-noir album).
      3. All 5 tracks get distinct, non-repeating camera scales/framings (no duplicate car-mirror or duplicate iris shots).
      4. Signature props (fedora, katana, moon) are budgeted across the whole album (<=1-2 tracks total), never spammed on every cover.
    """
    album_name = proposal.get("album", "Unknown Album")
    art_dir = get_album_artwork_dir(album_name)
    os.makedirs(art_dir, exist_ok=True)
    plan_path = os.path.join(art_dir, "visual_showrunner_plan.json")

    expected_titles = [str(t.get("title", f"Track {i+1}")).strip().upper() for i, t in enumerate(tracklist)]

    if not force and os.path.exists(plan_path):
        try:
            with open(plan_path, "r", encoding="utf-8") as rf:
                cached = json.load(rf)
            cached_titles = [str(x.get("title", "")).strip().upper() for x in cached.get("tracks", [])]
            if len(cached_titles) == len(expected_titles) and cached_titles == expected_titles:
                return cached
        except Exception:
            pass

    if not album_cover_bg_path:
        cand_bg = os.path.join(art_dir, "album_cover_bg.png")
        cand_fg = os.path.join(art_dir, "album_cover.png")
        album_cover_bg_path = cand_bg if os.path.exists(cand_bg) else (cand_fg if os.path.exists(cand_fg) else None)

    album_visual = proposal.get("visual", "")
    subgenre = proposal.get("subgenre", "dark nightride trap")
    brief = proposal.get("brief", "")
    locked_palette = extract_album_cover_palette_summary(album_cover_bg_path, fallback_visual=album_visual)
    moon_name, moon_desc = get_current_moon_phase()

    blueprint = None
    if VENICE_API_KEY and len(tracklist) > 0:
        track_lines = []
        for idx, t in enumerate(tracklist):
            t_title = expected_titles[idx]
            scale_id, scale_desc = TRACK_SHOT_SCALES[idx % len(TRACK_SHOT_SCALES)]
            dna_snip = _extract_track_dna(t, proposal)
            track_lines.append(
                f"  Track {idx+1}: title='{t_title}' | assigned_shot_scale='{scale_id}' ({scale_desc}) | musical_role={dna_snip[:240]}"
            )

        sys_prompt = (
            "You are the Executive Visual Showrunner for VØIDRIDE, designing a cohesive 5-track collector's vinyl/digital "
            "single-cover series that pairs with an already-approved Main Album Cover.\n\n"
            "ABSOLUTE COHESION & ANTI-DRIFT RULES:\n"
            "1. ONE SHARED WORLD & COLOR GRADE: Every single track cover MUST take place inside the EXACT SAME physical universe, "
            "time of night, atmospheric weather, lens/film stock, and locked 2-color neon lighting palette as the Album Cover.\n"
            "2. FORBID LITERAL OFF-WORLD TITLE PUNS: Interpret track titles poetically/viscerally INSIDE the album's world. "
            "NEVER leave the album's world for a literal pun (e.g., if the album is ocular neon-noir, 'OPTIC NERVE' must show "
            "bioluminescent retinal/neural light conduits in that neon-noir night world — NEVER daytime shipping containers or ocean docks; "
            "if the album is a server complex, 'COOLING TOWER' stays inside the neon server megastructure — NEVER rural nuclear stacks).\n"
            "3. FIVE DISTINCT NON-REPEATING COMPOSITIONS: Follow each track's `assigned_shot_scale` so all 5 covers have distinct "
            "camera distances and focal subjects. NEVER repeat car-mirror reflections twice, NEVER repeat the Album Cover's exact hero shot, "
            "and NEVER repeat the same central prop.\n"
            "4. STRICT ALBUM-WIDE MOTIF BUDGET: Across ALL 5 tracks combined:\n"
            "   - Shadowed man in fedora silhouette: include on AT MOST 1 track (0 if pure macro/abstract world).\n"
            "   - Matte-black katana: include on AT MOST 1 track.\n"
            f"   - Astronomical moon ({moon_name}: {moon_desc}): include on AT MOST 1-2 exterior tracks.\n"
            "5. NO TEXT IN ARTWORK: Every `image_prompt` MUST be 90-145 words (<1150 chars), photorealistic 35mm anamorphic cinema photography, "
            "and explicitly forbid any text, letters, numbers, signage, or graffiti.\n\n"
            "Return STRICT JSON ONLY (no markdown fences, no commentary) matching this exact schema:\n"
            "{\n"
            '  "locked_world": "1-sentence description of the shared physical environment & atmosphere",\n'
            '  "locked_palette": "exact shared 2-3 color lighting & shadow palette",\n'
            '  "camera_treatment": "shared lens, film grain & lighting style",\n'
            '  "tracks": [\n'
            '    {"track_number": 1, "title": "...", "shot_scale": "...", "focal_subject": "...", "image_prompt": "..."}\n'
            "  ]\n"
            "}"
        )

        user_prompt = (
            f"Album Title: {album_name}\n"
            f"Subgenre: {subgenre}\n"
            f"Approved Main Album Cover Concept (DO NOT DUPLICATE THIS EXACT HERO FRAMING, BUT STAY IN THIS EXACT WORLD): {album_visual}\n"
            f"Approved Album Cover Extracted Pixel Palette (LOCK ALL 5 COVERS TO THIS PALETTE): {locked_palette}\n"
            f"Album Sonic Brief: {brief}\n\n"
            f"Plan cohesive visual prompts for all {len(tracklist)} tracks:\n" + "\n".join(track_lines)
        )

        url = f"{VENICE_API_BASE}/chat/completions"
        headers = {"Authorization": f"Bearer {VENICE_API_KEY}", "Content-Type": "application/json"}
        models_to_try = (
            _mr.get_role_chain("llm.showrunner", ["deepseek-v4-flash", "qwen-3-7-plus", "qwen-3-8-flash"])
            if _mr else ["deepseek-v4-flash", "qwen-3-7-plus", "qwen-3-8-flash"]
        )

        for model_name in models_to_try:
            v_params = {"strip_thinking_response": True}
            if "qwen" in model_name.lower():
                v_params["disable_thinking"] = True
            payload = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.62,
                "max_tokens": 2200,
                "venice_parameters": v_params,
            }
            try:
                req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                msg = (data.get("choices") or [{}])[0].get("message") or {}
                raw_txt = (msg.get("content") or msg.get("reasoning_content") or "").strip()
                raw_txt = re.sub(r"^```(?:json)?\s*", "", raw_txt, flags=re.IGNORECASE)
                raw_txt = re.sub(r"\s*```$", "", raw_txt).strip()
                start_b = raw_txt.find("{")
                end_b = raw_txt.rfind("}")
                if start_b != -1 and end_b > start_b:
                    parsed = json.loads(raw_txt[start_b:end_b + 1])
                    tr_arr = parsed.get("tracks") or []
                    if isinstance(tr_arr, list) and len(tr_arr) >= len(tracklist):
                        lw = str(parsed.get("locked_world") or f"Unified nocturnal world of {album_name}: {album_visual}").strip()
                        lp = str(parsed.get("locked_palette") or locked_palette).strip()
                        ct = str(parsed.get("camera_treatment") or "Photorealistic 35mm anamorphic cinema frame").strip()
                        for idx_t in range(len(tracklist)):
                            tr_arr[idx_t]["title"] = expected_titles[idx_t]
                        checked = _scrub_off_world_puns_and_cap_motifs(
                            tr_arr[:len(tracklist)], album_visual, lw, lp, moon_name, moon_desc
                        )
                        blueprint = {
                            "album": album_name,
                            "locked_world": lw,
                            "locked_palette": lp,
                            "camera_treatment": ct,
                            "moon_phase": moon_name,
                            "model_used": model_name,
                            "tracks": checked,
                        }
                        if state is not None:
                            add_cost(state, "prompt_upsampling", VENICE_K3_PROMPT_COST * 2)
                        logger.info(f"Album Visual Showrunner planned {len(checked)} cohesive track covers via {model_name}")
                        break
            except Exception as e:
                logger.warning(f"Visual Showrunner attempt with {model_name} failed: {e}")
                time.sleep(1)

    if blueprint is None:
        blueprint = _build_deterministic_visual_blueprint(proposal, tracklist, locked_palette)

    try:
        with open(plan_path, "w", encoding="utf-8") as wf:
            json.dump(blueprint, wf, indent=2)
    except Exception as e:
        logger.warning(f"Could not save visual_showrunner_plan.json: {e}")

    return blueprint


def build_redo_track_prompt_from_blueprint(proposal, tracklist, track_idx, feedback="", state=None):
    """
    Generate a replacement prompt for a single track (`track_idx`, 0-based) that stays 100%
    locked to the album's Visual Showrunner world & color palette while avoiding sibling subjects.
    """
    blueprint = plan_album_visual_showrunner(proposal, tracklist, state=state, force=False)
    tracks_bp = blueprint.get("tracks", [])
    target_title = str(tracklist[track_idx].get("title", f"Track {track_idx+1}")).strip().upper()
    scale_id, scale_desc = TRACK_SHOT_SCALES[track_idx % len(TRACK_SHOT_SCALES)]

    sibling_subjects = [
        f"Track {t.get('track_number')}: {t.get('focal_subject', '')}"
        for i, t in enumerate(tracks_bp) if i != track_idx
    ]
    locked_world = blueprint.get("locked_world", proposal.get("visual", ""))
    locked_palette = blueprint.get("locked_palette", "")
    cam = blueprint.get("camera_treatment", "Photorealistic 35mm anamorphic cinema photography")

    director_notes = (
        f"LOCKED ALBUM WORLD: {locked_world}\n"
        f"LOCKED ALBUM PALETTE (MANDATORY): {locked_palette}\n"
        f"CAMERA & FILM TREATMENT: {cam}\n"
        f"ASSIGNED SHOT SCALE: {scale_id} ({scale_desc})\n"
        f"DO NOT REPEAT SIBLING SUBJECTS: {'; '.join(sibling_subjects)}\n"
        f"FORBID LITERAL OFF-WORLD PUNS: Stay strictly inside the locked album world above."
    )
    if feedback:
        director_notes += f"\nUSER REDO FEEDBACK: {feedback}"

    dna = _extract_track_dna(tracklist[track_idx], proposal)
    fresh_prompt = upsample_image_prompt_k3(
        target_title,
        dna,
        subgenre=proposal.get("subgenre", ""),
        is_album=False,
        custom_notes=director_notes,
        state=state,
        allow_random_motifs=False,
    )
    moon_name, moon_desc = get_current_moon_phase()
    scrubbed = _scrub_off_world_puns_and_cap_motifs(
        [{"title": target_title, "shot_scale": scale_id, "focal_subject": scale_desc, "image_prompt": fresh_prompt}],
        proposal.get("visual", ""),
        locked_world,
        locked_palette,
        moon_name,
        moon_desc,
    )[0]["image_prompt"]

    # Update cached blueprint entry on disk so subsequent audits reflect the redo
    if track_idx < len(tracks_bp):
        tracks_bp[track_idx]["image_prompt"] = scrubbed
        art_dir = get_album_artwork_dir(proposal.get("album", "Unknown Album"))
        try:
            with open(os.path.join(art_dir, "visual_showrunner_plan.json"), "w", encoding="utf-8") as wf:
                json.dump(blueprint, wf, indent=2)
        except Exception:
            pass
    return scrubbed


def upsample_image_prompt_k3(title, core_concept, subgenre="", is_album=False, custom_notes="", state=None, allow_random_motifs=None):
    """
    Upsample image prompt into a hyper-detailed cinematic scene via Venice LLM.
    For Album Covers (`is_album=True`), subtly weaves at most 1-2 VØIDRIDE motifs if natural.
    For Track Covers, random per-track motif spamming is disabled by default so the Album Visual
    Showrunner enforces strict cross-album cohesion.
    """
    if not VENICE_API_KEY:
        logger.warning("VENICE_API_KEY missing, using fallback prompt.")
        return sanitize_prompt_for_venice(f"Cinematic neon-noir scene for {title}. {core_concept}. {subgenre}")

    moon_name, moon_desc = get_current_moon_phase()

    if allow_random_motifs is None:
        allow_random_motifs = bool(is_album)

    motifs = []
    if allow_random_motifs:
        import random
        if random.random() < 0.45:
            motifs.append("Optional background detail (only if fitting the setting): distant motionless silhouette in a dark wide-brimmed fedora in deep shadow")
        if random.random() < 0.55:
            motifs.append(f"Astronomical moon phase if sky/reflection is visible: {moon_name} ({moon_desc})")

    motifs_instruction = "\n".join(f"- {m}" for m in motifs) if motifs else "- Keep props organic to the locked album world; do NOT force unrelated katanas or hats"

    system_instruction = (
        "You are an elite cinematic art director and visual prompt engineer for VØIDRIDE, "
        "a dark neon-noir / witch house trap / heavy West Coast bass electronic artist.\n"
        "Your task: Convert the given visual concept and director notes into an extraordinarily "
        "detailed, photorealistic cinematic scene prompt for an AI image generation model.\n\n"
        "Strict Guidelines:\n"
        "1. NO TEXT, NO LETTERS, NO TYPOGRAPHY, NO WATERMARKS, NO WORDS, NO GRAFFITI, NO SIGNAGE in the image.\n"
        "2. Style: Photorealistic 35mm / anamorphic cinematic photography, ARRI Alexa 65, shallow depth of field, "
        "volumetric fog, film grain, subtle halation, dramatic chiaroscuro lighting, razor-sharp textures.\n"
        "3. WORLD & PALETTE COHESION: Never break out of the album's physical setting or color palette for literal title puns.\n"
        f"4. Motif discipline:\n{motifs_instruction}\n"
        "5. CRITICAL CONSTRAINT: The generated prompt MUST be under 1150 characters (around 140 words). Be densely atmospheric and concise.\n\n"
        "Output ONLY the final generated image prompt paragraph. Do NOT include markdown headers, preambles, or conversational filler."
    )

    user_input = (
        f"Title: {title}\n"
        f"Type: {'Album Cover' if is_album else 'Single Track Cover'}\n"
        f"Subgenre / Sonic DNA: {subgenre}\n"
        f"Core Concept / Theme: {core_concept}\n"
    )
    if custom_notes:
        user_input += f"Specific Director Notes:\n{custom_notes}\n"

    url = f"{VENICE_API_BASE}/chat/completions"
    headers = {
        "Authorization": f"Bearer {VENICE_API_KEY}",
        "Content-Type": "application/json"
    }

    models_to_try = _mr.get_role_chain("llm.image_prompt", ["deepseek-v4-flash", "qwen-3-7-plus", "qwen-3-8-flash"]) if _mr else ["deepseek-v4-flash", "qwen-3-7-plus", "qwen-3-8-flash"]
    for model_name in models_to_try:
        v_params = {"strip_thinking_response": True}
        if "qwen" in model_name.lower():
            v_params["disable_thinking"] = True
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_input}
            ],
            "temperature": 0.65,
            "max_tokens": 900,
            "venice_parameters": v_params,
        }
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers)
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                choice = data.get("choices", [{}])[0]
                msg = choice.get("message", {})
                content = msg.get("content", "").strip() or msg.get("reasoning_content", "").strip()
                if content:
                    cleaned = re.sub(r'^(Prompt:\s*|Here is the prompt:\s*|Visual prompt:\s*)', '', content, flags=re.IGNORECASE).strip('"` \n')
                    if state is not None:
                        add_cost(state, "prompt_upsampling", VENICE_K3_PROMPT_COST)
                    logger.info(f"Successfully upsampled prompt with {model_name} for '{title}' ({len(cleaned)} chars)")
                    return sanitize_prompt_for_venice(cleaned)
        except Exception as e:
            logger.warning(f"K3 upsample attempt with {model_name} failed: {e}")
            time.sleep(1)

    fallback_prompt = (
        f"Cinematic photorealistic nightride scene for {title}. {core_concept}. "
        f"{subgenre}. Volumetric lighting, 35mm film grain, 8K resolution, atmospheric fog."
    )
    return sanitize_prompt_for_venice(fallback_prompt)


def generate_artwork_venice(prompt, album_name, state=None):
    parts = album_name.split('/')
    if len(parts) == 2:
        art_dir = get_album_artwork_dir(parts[0])
        bg_png, _, _ = get_canonical_track_cover_paths(art_dir, parts[1])
        out_path = bg_png
    else:
        art_dir = get_album_artwork_dir(album_name)
        out_path = os.path.join(art_dir, "album_cover_bg.png")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    if not VENICE_API_KEY:
        logger.error("VENICE_API_KEY missing, skipping image generation.")
        return None

    clean_prompt = sanitize_prompt_for_venice(prompt)

    url = f"{VENICE_API_BASE}/images/generations"
    headers = {"Authorization": f"Bearer {VENICE_API_KEY}", "Content-Type": "application/json"}
    models = _mr.get_role_chain("image.cover_primary", ["qwen-image-3-pro", "grok-imagine-image-2-0", "grok-imagine-image"]) if _mr else ["qwen-image-3-pro", "grok-imagine-image-2-0", "grok-imagine-image"]

    for model_name in models:
        payload = {
            "model": model_name,
            "prompt": clean_prompt,
            "response_format": "b64_json"
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=headers)
        for attempt in range(2):
            try:
                logger.info(f"Generating artwork using {model_name} (attempt {attempt+1})...")
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                    b64 = data.get('data', [{}])[0].get('b64_json')
                    if b64:
                        raw_bytes = base64.b64decode(b64)
                        with open(out_path, 'wb') as f:
                            f.write(raw_bytes)
                        if state:
                            add_cost(state, "cover_generation", VENICE_IMAGE_GEN_COST)
                        logger.info(f"Artwork saved to {out_path} ({os.path.getsize(out_path)} bytes)")
                        return out_path
            except Exception as e:
                logger.warning(f"Venice image generation with {model_name} attempt {attempt+1} failed: {e}")
                time.sleep(2)

    return None


def edit_artwork_venice(image_path, edit_prompt, out_path=None, state=None):
    """
    Edit artwork using Venice AI image edit inference (/api/v1/image/edit).
    Uses base64 data URL and enhance_prompt=True for vision-guided precision.
    """
    if not VENICE_API_KEY or not os.path.exists(image_path):
        logger.error("VENICE_API_KEY missing or image file not found.")
        return None

    if out_path is None:
        out_path = image_path

    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("utf-8")

    clean_prompt = sanitize_prompt_for_venice(edit_prompt)

    url = f"{VENICE_API_BASE}/image/edit"
    headers = {
        "Authorization": f"Bearer {VENICE_API_KEY}",
        "Content-Type": "application/json"
    }

    payload = {
        "image": f"data:image/png;base64,{img_b64}",
        "prompt": clean_prompt,
        "enhance_prompt": True
    }

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    for attempt in range(2):
        try:
            logger.info(f"Editing artwork with prompt: '{clean_prompt}' (attempt {attempt+1})...")
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = resp.read()
                if len(data) > 1000:
                    with open(out_path, "wb") as f:
                        f.write(data)
                    if state:
                        add_cost(state, "cover_edits", VENICE_IMAGE_EDIT_COST)
                        costs = init_cost_tracker(state)
                        costs["cover_edit_count"] = costs.get("cover_edit_count", 0) + 1
                        save_state(state)
                    logger.info(f"Edited artwork saved to {out_path} ({len(data)} bytes)")
                    return out_path
        except Exception as e:
            logger.warning(f"Venice image edit attempt {attempt+1} failed: {e}")
            time.sleep(2)

    return None


def upscale_artwork_venice(image_path, target_size=3000, allow_local_fallback=False):
    if not os.path.exists(image_path):
        return image_path
    from PIL import Image, ImageFilter
    try:
        with Image.open(image_path) as img:
            if img.size[0] >= target_size and img.size[1] >= target_size:
                return image_path

        if VENICE_API_KEY:
            with open(image_path, 'rb') as f:
                img_data = f.read()

            boundary = '----VeniceUpscaleBoundary'
            body = (
                f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{os.path.basename(image_path)}"\r\n'
                f'Content-Type: image/png\r\n\r\n'.encode() + img_data + b'\r\n' +
                f'--{boundary}\r\nContent-Disposition: form-data; name="scale"\r\n\r\n4\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="creativity"\r\n\r\n0.01\r\n'
                f'--{boundary}--\r\n'.encode()
            )
            url = f"{VENICE_API_BASE}/image/upscale"
            req = urllib.request.Request(url, data=body, method='POST', headers={
                'Authorization': f'Bearer {VENICE_API_KEY}',
                'Content-Type': f'multipart/form-data; boundary={boundary}',
            })

            for attempt in range(2):
                try:
                    with urllib.request.urlopen(req, timeout=150) as response:
                        upscaled_data = response.read()

                    if len(upscaled_data) > 1000:
                        tmp_path = image_path + '.4k_tmp.png'
                        with open(tmp_path, 'wb') as f:
                            f.write(upscaled_data)
                        with Image.open(tmp_path) as upscaled_img:
                            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                            final = upscaled_img.resize((target_size, target_size), resample)
                            final.save(image_path, 'PNG')
                            jpg_path = os.path.splitext(image_path)[0] + '.jpg'
                            final.convert('RGB').save(jpg_path, 'JPEG', quality=95)
                        if os.path.exists(tmp_path):
                            os.remove(tmp_path)
                        return image_path
                except Exception as ue:
                    logger.warning(f"Venice upscale attempt {attempt+1} failed for {os.path.basename(image_path)}: {ue}")
                    time.sleep(2)

        if allow_local_fallback:
            with Image.open(image_path) as src_im:
                resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
                up_im = src_im.convert("RGB").resize((target_size, target_size), resample)
                up_im = up_im.filter(ImageFilter.UnsharpMask(radius=2.0, percent=130, threshold=3))
                if image_path.lower().endswith(".png"):
                    up_im.save(image_path, "PNG")
                else:
                    up_im.save(image_path, "JPEG", quality=95)
            logger.info(f"Applied crisp {target_size}x{target_size} Lanczos+Unsharp fallback upscale to {image_path}")
            return image_path
    except Exception as e:
        logger.error(f"Upscale failed for {image_path}: {e}")
        if logger_hub:
            logger_hub.log_failure("UPSCALE_FAIL", str(e), album=os.path.basename(image_path), phase=4)
    return image_path


def _resolve_overlay_script_and_python():
    python_bin = "/opt/hermes/.venv/bin/python3" if os.path.exists("/opt/hermes/.venv/bin/python3") else sys.executable
    repo_overlay = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "creative", "cover-title-overlay", "scripts", "overlay-title.py")
    )
    for cand in (OVERLAY_TITLE_SCRIPT, repo_overlay):
        if cand and os.path.exists(cand):
            return python_bin, cand
    return python_bin, None


def _save_bounded_cover_jpg(src_img_path, jpg_path, max_bytes=8_000_000):
    """Save an RGB JPEG guaranteed <= max_bytes (well under Telegram's 10MB sendPhoto cap)."""
    from PIL import Image
    with Image.open(src_img_path) as im:
        rgb = im.convert("RGB")
        for q in (95, 91, 86, 80):
            rgb.save(jpg_path, "JPEG", quality=q)
            if os.path.getsize(jpg_path) <= max_bytes:
                break
    return jpg_path


def _run_overlay_title(
    bg_path,
    title,
    out_path,
    is_album=False,
    album_anchor=None,
    opacity=None,
    fade_min=0.10,
    fade_max=0.35,
    multiply_strength=0.84,
):
    """
    Run `overlay-title.py` with opposite-of-smallest-colors 3-stop gradient + cross-album rotating
    key color (`--album` or `--album-anchor`), underlying-image Multiply blend on text color,
    smooth 10% to 35% gradient fade (`opacity` in `[0.65, 0.90]`), <= 5% centered warp, and up to
    5% edge allowance, producing both `out_path` and a `< 8 MB` companion `.jpg`.
    """
    if not os.path.exists(bg_path):
        return False
    python_bin, overlay_script = _resolve_overlay_script_and_python()
    eff_fade_min = max(0.10, min(0.30, float(fade_min if fade_min is not None else 0.10)))
    eff_fade_max = max(eff_fade_min + 0.05, min(0.35, float(fade_max if fade_max is not None else 0.35)))
    eff_opacity = max(0.65, min(0.90, float(opacity))) if opacity is not None else 0.78
    eff_mult = max(0.0, min(1.0, float(multiply_strength if multiply_strength is not None else 0.84)))
    if overlay_script:
        styled = stylize_title(title)
        cmd = [
            python_bin,
            overlay_script,
            "--image", bg_path,
            "--title", styled,
            "--stacked",
            "--bottom",
            "--auto-color",
            "--opacity", f"{eff_opacity:.2f}",
            "--fade-min", f"{eff_fade_min:.2f}",
            "--fade-max", f"{eff_fade_max:.2f}",
            "--multiply-strength", f"{eff_mult:.2f}",
            "--warp", "0.04",
            "--output", out_path,
        ]
        if is_album:
            cmd.append("--album")
        elif album_anchor and os.path.exists(album_anchor):
            cmd.extend(["--album-anchor", album_anchor])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            logger.warning(f"overlay-title warning on {out_path}: {res.stderr[:240]}")
    if not os.path.exists(out_path):
        shutil.copy2(bg_path, out_path)
    jpg_out = os.path.splitext(out_path)[0] + ".jpg"
    try:
        _save_bounded_cover_jpg(out_path, jpg_out)
    except Exception as e:
        logger.warning(f"Could not write JPEG companion for {out_path}: {e}")
    return True


def sanitize_filename(title):
    clean = "".join(c if c.isalnum() or c in " -_" else "" for c in title)
    return clean.strip().replace(" ", "_").upper()


def generate_waveform_banner(bg_image_path, title_clean, out_dirs=None, track_num=None, album_slug=None, force=False, state=None, use_paid_ai_extend=False):
    """
    Generate clean 1240x400 panoramic waveform banner from clean 3000x3000 background image.
    Defaults to $0.00 razor-sharp high-res Lanczos panoramic crop (zero hallucinated text, zero latency),
    with optional Venice AI 16:9 outpainting when use_paid_ai_extend=True.
    """
    if not os.path.exists(bg_image_path):
        return None
    try:
        from PIL import Image
        import io
        clean_name = sanitize_filename(title_clean)
        if ALBUMS_BASE and ALBUMS_BASE != "/opt/data/music/albums":
            music_root = os.path.dirname(ALBUMS_BASE.rstrip("/\\"))
        else:
            music_root = "/opt/data/music" if os.path.exists("/opt/data/music") else "D:/music"
        master_dir = os.path.join(music_root, "artwork", "waveforms")
        os.makedirs(master_dir, exist_ok=True)
        master_file = os.path.join(master_dir, f"{clean_name}_waveform.png")

        banner_bytes = None
        if not force and os.path.exists(master_file) and os.path.getsize(master_file) > 1000:
            with open(master_file, "rb") as mf:
                banner_bytes = mf.read()
        elif use_paid_ai_extend and VENICE_API_KEY:
            with Image.open(bg_image_path) as img:
                resized = img.convert("RGB").resize((1024, 1024), Image.LANCZOS)
                buf = io.BytesIO()
                resized.save(buf, format="JPEG", quality=90)
                b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")

            prompt = (
                "Reimagine this artwork as an ultra-wide panoramic scene, seamlessly extending "
                "the visual world of the original to the left and right. Keep the exact same "
                "color palette, atmosphere, lighting, and mood. Create a cohesive, continuous "
                "cinematic composition that expands the scene naturally. "
                "Absolutely NO TEXT, NO WORDS, NO LETTERS, NO TYPOGRAPHY anywhere in the image."
            )
            url = "https://api.venice.ai/api/v1/image/edit"
            headers = {"Authorization": f"Bearer {VENICE_API_KEY}", "Content-Type": "application/json"}
            payload = {
                "image": f"data:image/jpeg;base64,{b64_img}",
                "prompt": prompt,
                "aspect_ratio": "16:9"
            }
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    content_type = resp.headers.get("Content-Type", "")
                    data = resp.read()
                    if "image" in content_type or (len(data) > 8 and data[:8] == b'\x89PNG\r\n\x1a\n'):
                        raw_bytes = data
                    else:
                        try:
                            res_json = json.loads(data.decode("utf-8"))
                            if "data" in res_json and res_json["data"]:
                                b64 = res_json["data"][0].get("b64_json", "")
                                raw_bytes = base64.b64decode(b64)
                            else:
                                raw_bytes = data
                        except Exception:
                            raw_bytes = data

                    if raw_bytes and len(raw_bytes) > 1000:
                        banner_img = Image.open(io.BytesIO(raw_bytes))
                        w, h = banner_img.size
                        target_w, target_h = 1240, 400
                        target_ratio = target_w / target_h
                        new_h = int(w / target_ratio)
                        center_offset = int(h * 0.1)
                        top = (h - new_h) // 2 + center_offset
                        top = min(top, h - new_h)
                        cropped = banner_img.crop((0, max(0, top), w, min(h, top + new_h)))
                        final = cropped.resize((target_w, target_h), Image.LANCZOS)
                        out_buf = io.BytesIO()
                        final.save(out_buf, "PNG")
                        banner_bytes = out_buf.getvalue()
                        if state is not None:
                            add_cost(state, "waveform_banners", VENICE_IMAGE_EDIT_COST)
            except Exception as api_err:
                logger.warning(f"Venice waveform API edit error for {clean_name}: {api_err}. Using local high-res panoramic crop.")

        if not banner_bytes and os.path.exists(bg_image_path):
            try:
                with Image.open(bg_image_path) as img:
                    w, h = img.size
                    target_w, target_h = 1240, 400
                    target_ratio = target_w / target_h
                    new_h = int(w / target_ratio)
                    center_offset = int(h * 0.1)
                    top = (h - new_h) // 2 + center_offset
                    top = min(top, max(0, h - new_h))
                    cropped = img.crop((0, max(0, top), w, min(h, top + new_h)))
                    final = cropped.resize((target_w, target_h), Image.LANCZOS)
                    out_buf = io.BytesIO()
                    final.save(out_buf, "PNG")
                    banner_bytes = out_buf.getvalue()
                    logger.info(f"Generated clean local crop waveform banner for {clean_name}")
            except Exception as fe:
                logger.error(f"Local crop waveform failed for {clean_name}: {fe}")

        if banner_bytes:
            extra_dirs = []
            if album_slug:
                slug = album_slug.lower().replace(" ", "-").replace("_", "-")
                extra_dirs = [
                    os.path.join(music_root, "albums", slug, "artwork"),
                    os.path.join(music_root, "albums", slug, "artwork", "waveforms"),
                    os.path.join(music_root, "artwork", "albums", slug),
                    os.path.join(music_root, "artwork", "albums", slug, "waveforms"),
                    os.path.join(music_root, "artwork", "waveforms", slug),
                    os.path.join(music_root, "exports", slug, "waveforms"),
                    os.path.join(music_root, "releases", slug, "waveforms"),
                    os.path.join(music_root, "releases", slug, "covers"),
                ]
            target_dirs = set((out_dirs or []) + extra_dirs + [master_dir])
            saved_primary = None
            for d in target_dirs:
                if d:
                    os.makedirs(d, exist_ok=True)
                    dest = os.path.join(d, f"{clean_name}_waveform.png")
                    with open(dest, "wb") as f:
                        f.write(banner_bytes)
                    if not saved_primary:
                        saved_primary = dest
                    if track_num is not None:
                        num_dest = os.path.join(d, f"{int(track_num):02d}_{clean_name}_waveform.png")
                        with open(num_dest, "wb") as f:
                            f.write(banner_bytes)
                    elif album_slug and os.path.abspath(d) != os.path.abspath(master_dir):
                        alb_dest = os.path.join(d, "album_waveform.png")
                        with open(alb_dest, "wb") as f:
                            f.write(banner_bytes)
            logger.info(f"Successfully generated/saved clean waveform banner for {clean_name} across {len(target_dirs)} directories")
            return saved_primary or True
    except Exception as e:
        logger.error(f"Failed to generate waveform banner for {title_clean}: {e}")
    return False


def phase_4_album_cover(proposal, tracklist, state=None, dashboard=None):
    if dashboard:
        dashboard.set_phase(4, detail="Designing album cover prompt & generating artwork...", items_total=1)
    album_name = proposal.get('album', 'Unknown Album')
    visual = proposal.get('visual', '')
    subgenre = proposal.get('subgenre', '')
    brief = proposal.get('brief', '')

    art_dir = get_album_artwork_dir(album_name)
    os.makedirs(art_dir, exist_ok=True)
    cover_path = os.path.join(art_dir, "album_cover.png")
    cover_bg = os.path.join(art_dir, "album_cover_bg.png")
    jpg_path = os.path.join(art_dir, "album_cover.jpg")

    force_regen = getattr(phase_4_album_cover, '_force_regen', False)
    phase_4_album_cover._force_regen = False

    if not os.path.exists(cover_bg) or not os.path.exists(cover_path) or force_regen:
        send_message(f"🎨 <b>Designing album cover for {html.escape(album_name)}...</b>\nUpsampling visual prompt with K3 AI...")

        core_concept = f"Album visual: {visual}. Musical brief: {brief}"
        upsampled_prompt = upsample_image_prompt_k3(album_name, core_concept, subgenre=subgenre, is_album=True, state=state)

        send_message("🖼️ <b>Synthesizing visual with Venice SOTA image engine (qwen-image-3-pro)...</b>")
        if dashboard:
            dashboard.set_detail("Synthesizing 1024×1024 album cover via Venice...", force=True)
        raw_path = generate_artwork_venice(upsampled_prompt, album_name, state=state)
        if not raw_path or not os.path.exists(raw_path):
            send_message("❌ Failed to generate album cover.")
            return "regen"

        if os.path.abspath(raw_path) != os.path.abspath(cover_bg):
            shutil.copy2(raw_path, cover_bg)
        # Invalidate cached Phase 5 visual blueprint whenever the Album Cover changes so Track Covers re-lock to it
        bp_cache = os.path.join(art_dir, "visual_showrunner_plan.json")
        if os.path.exists(bp_cache):
            try:
                os.remove(bp_cache)
            except Exception:
                pass

    _run_overlay_title(cover_bg, album_name, cover_path, is_album=True)

    def _send_album_review_card():
        buttons = [
            [{"text": "✅ Approve Album Cover", "callback_data": "ap:albumcover:approve"}],
            [
                {"text": "🔄 Regenerate", "callback_data": "ap:albumcover:regen"},
                {"text": "✏️ Edit Cover", "callback_data": "ap:albumcover:edit"}
            ],
            [
                {"text": "🌑 Darker", "callback_data": "ap:albumcover:quickedit:darker"},
                {"text": "🌫️ Dense Mist", "callback_data": "ap:albumcover:quickedit:mist"},
                {"text": "🗡️ Add Katana", "callback_data": "ap:albumcover:quickedit:katana"}
            ],
            [
                {"text": "👤 Fedora Shadow", "callback_data": "ap:albumcover:quickedit:fedora"},
                {"text": "🌕 Moon Glint", "callback_data": "ap:albumcover:quickedit:moon"}
            ]
        ]
        moon_phase, _ = get_current_moon_phase()
        caption = (
            f"🎨 <b>Album Cover: {html.escape(album_name)}</b>\n"
            f"🌙 Phase: <i>{moon_phase}</i> | 📐 3000×3000 Master on Approval\n"
            f"<i>Review cover below — tap Approve, Regenerate, or Edit:</i>"
        )
        send_file = jpg_path if os.path.exists(jpg_path) else cover_path
        send_photo(send_file, caption=caption, reply_markup={"inline_keyboard": buttons})

    _send_album_review_card()
    if dashboard:
        dashboard.set_waiting_review("Album cover preview delivered — waiting for your approval")

    while True:
        flag, content = poll_flags()
        if flag == "albumcover_approved":
            send_message("✅ Album cover approved! Upscaling clean master to 3000×3000 & generating panoramic waveform banner...")
            if dashboard:
                dashboard.set_phase(
                    4,
                    detail="Upscaling album cover to 3000×3000 + waveform banner...",
                    items_total=1,
                    sub_action="album_cover_upscale",
                    sub_action_label="3000×3000 Upscale",
                    force_new_card=True,
                )
            if os.path.exists(cover_bg):
                upscale_artwork_venice(cover_bg, target_size=3000, allow_local_fallback=True)
                if state:
                    add_cost(state, "cover_upscale", VENICE_UPSCALE_COST)
                _run_overlay_title(cover_bg, album_name, cover_path, is_album=True)
            alb_bg = cover_bg if os.path.exists(cover_bg) else cover_path
            album_slug = album_name.lower().replace(' ', '-').replace('_', '-')
            wave_res = generate_waveform_banner(alb_bg, album_name, [art_dir, "/opt/data/music/artwork/waveforms"], track_num=None, album_slug=album_slug, force=True)
            if isinstance(wave_res, str) and os.path.exists(wave_res):
                send_photo(wave_res, caption=f"🌊 <b>Album Waveform Banner: {html.escape(album_name)}</b> (1240×400)")
            return "approved"
        elif flag == "albumcover_regen":
            send_message("🔄 <b>Regenerating album cover from scratch...</b>")
            phase_4_album_cover._force_regen = True
            if state:
                add_cost(state, "cover_regeneration", VENICE_IMAGE_GEN_COST)
                costs = init_cost_tracker(state)
                costs["cover_regen_count"] = costs.get("cover_regen_count", 0) + 1
                save_state(state)
            return phase_4_album_cover(proposal, tracklist, state=state, dashboard=dashboard)
        elif flag == "albumcover_edit":
            edit_directive = content if content else "darker, heavier contrast, dramatic lighting"
            send_message(f"✏️ <b>Modifying cover visual:</b> <i>{html.escape(edit_directive)}</i>\nRunning Venice AI vision edit inference...")

            if not os.path.exists(cover_bg) and os.path.exists(cover_path):
                shutil.copy2(cover_path, cover_bg)

            edit_artwork_venice(cover_bg, edit_directive, cover_bg, state=state)
            bp_cache = os.path.join(art_dir, "visual_showrunner_plan.json")
            if os.path.exists(bp_cache):
                try:
                    os.remove(bp_cache)
                except Exception:
                    pass
            _run_overlay_title(cover_bg, album_name, cover_path, is_album=True)
            _send_album_review_card()


# ── Phase 5: Track Cover Art (Cohesive Album Visual Showrunner) ────────
def _extract_track_dna(track_item, proposal):
    title = track_item.get('title', 'Unknown Track')
    visual = proposal.get('visual', '')
    subgenre = proposal.get('subgenre', '')
    album = proposal.get('album', '')

    extra_stems = ""
    prod_dir = track_item.get('production_dir')
    if prod_dir and os.path.exists(os.path.join(prod_dir, 'production_plan.json')):
        try:
            with open(os.path.join(prod_dir, 'production_plan.json')) as f:
                plan = json.load(f)
            stems = plan.get('stems', {})
            main_p = stems.get('main', {}).get('prompt', '')[:160]
            tex_p = stems.get('texture', {}).get('prompt', '')[:120]
            energy = plan.get('energy', '')
            extra_stems = f"Sonic DNA: {main_p}. Texture: {tex_p}. Mood: {energy}."
        except Exception as e:
            logger.warning(f"Failed to read production_plan.json for {title}: {e}")

    direction = track_item.get('direction', track_item.get('genre', subgenre))
    return (
        f"Track Title: '{title}'. Shared Album World: '{album}' ({visual}). Musical Style: {direction}. {extra_stems} "
        f"COHESION RULE: Keep this scene strictly inside the physical setting, atmosphere, and color palette of '{album}' — "
        f"never drift into literal off-world puns."
    )


def phase_5_track_covers(proposal, tracklist, state=None, dashboard=None):
    if dashboard:
        dashboard.set_phase(
            5,
            detail=f"Visual Showrunner planning {len(tracklist)} cohesive track covers...",
            items_total=len(tracklist),
        )
    album_name = proposal.get('album', 'Unknown Album')
    track_art_dir = get_album_artwork_dir(album_name)
    os.makedirs(track_art_dir, exist_ok=True)

    force_regen_all = getattr(phase_5_track_covers, '_force_regen', False)
    phase_5_track_covers._force_regen = False

    album_anchor = os.path.join(track_art_dir, "album_cover_bg.png")
    if not os.path.exists(album_anchor):
        cand_alb = os.path.join(track_art_dir, "album_cover.png")
        album_anchor = cand_alb if os.path.exists(cand_alb) else None

    # Single-pass Album Visual Showrunner locks world, palette, shot scales, and motif budget across all 5 tracks!
    send_message(f"🎬 <b>Album Visual Showrunner planning cohesive {len(tracklist)}-cover visual world for {html.escape(album_name)}...</b>")
    blueprint = plan_album_visual_showrunner(
        proposal,
        tracklist,
        album_cover_bg_path=album_anchor,
        state=state,
        force=force_regen_all,
    )
    bp_tracks = blueprint.get("tracks", [])

    track_entries = []

    for i, t in enumerate(tracklist):
        title = t.get('title', f'Track {i+1}')
        bg_backup, cover_path, jpg_cov = get_canonical_track_cover_paths(track_art_dir, title)
        bp_prompt = bp_tracks[i]["image_prompt"] if i < len(bp_tracks) else sanitize_prompt_for_venice(_extract_track_dna(t, proposal))

        if not os.path.exists(bg_backup) or force_regen_all:
            if dashboard:
                dashboard.start_item(i + 1, f"Cover {i+1}/{len(tracklist)} — {title}")
            send_message(f"🖌️ [{(i+1)}/{len(tracklist)}] Synthesizing cohesive track cover for <b>{html.escape(title)}</b>...")
            raw_path = generate_artwork_venice(bp_prompt, f"{album_name}/{title}", state=state)
            if not raw_path or not os.path.exists(raw_path):
                logger.warning(f"Retrying Track {i+1} ({title}) cover generation with blueprint fallback prompt...")
                fallback_bp = _build_deterministic_visual_blueprint(
                    proposal, tracklist, blueprint.get("locked_palette", "")
                )["tracks"][i]["image_prompt"]
                raw_path = generate_artwork_venice(fallback_bp, f"{album_name}/{title}", state=state)
            if not raw_path or not os.path.exists(raw_path):
                raise RuntimeError(f"Track {i+1} ({title}) cover generation failed after retries — refusing incomplete cover set.")
            if os.path.abspath(raw_path) != os.path.abspath(bg_backup):
                shutil.copy2(raw_path, bg_backup)

        _run_overlay_title(bg_backup, title, cover_path, is_album=False, album_anchor=album_anchor)

        track_btn = [
            [
                {"text": f"🔄 Regen {title}", "callback_data": f"ap:art:redo:{i+1}"},
                {"text": f"✏️ Edit {title}", "callback_data": f"ap:art:edit:{i+1}"}
            ],
            [
                {"text": "🌑 Darker", "callback_data": f"ap:art:quickedit:{i+1}:darker"},
                {"text": "🌫️ Mist", "callback_data": f"ap:art:quickedit:{i+1}:mist"},
                {"text": "🗡️ Katana", "callback_data": f"ap:art:quickedit:{i+1}:katana"}
            ]
        ]
        send_file = jpg_cov if os.path.exists(jpg_cov) else cover_path
        send_photo(send_file, caption=f"🎨 Track {i+1}: <b>{html.escape(title)}</b>", reply_markup={"inline_keyboard": track_btn})
        if dashboard:
            dashboard.record_item_done(i + 1, label=f"Generated cover {i+1}/{len(tracklist)}: {title}")
        track_entries.append((i + 1, title, bg_backup, cover_path, jpg_cov))

    buttons = [
        [{"text": "✅ Approve All Covers", "callback_data": "ap:trackcovers:approve"}],
        [{"text": "🔄 Regenerate All", "callback_data": "ap:trackcovers:regenall"}]
    ]
    send_message("👆 <b>Review all track covers above:</b>\nTap any track's button to edit or regenerate, or Approve All to finalize:", reply_markup={"inline_keyboard": buttons})
    if dashboard:
        dashboard.set_waiting_review("All track covers ready — waiting for your approval")

    while True:
        flag, content = poll_flags()
        if flag == "trackcovers_approved":
            album_slug = album_name.lower().replace(' ', '-').replace('_', '-')
            send_message(f"⬆️ <b>Upscaling all {len(track_entries)} track covers to 3000×3000 & generating per-song waveform banners...</b>")
            if dashboard:
                dashboard.set_phase(
                    5,
                    detail=f"Upscaling {len(track_entries)} track covers to 3000×3000...",
                    items_total=len(track_entries),
                    sub_action="track_covers_upscale",
                    sub_action_label="3000×3000 Upscale",
                    force_new_card=True,
                )
            for idx_num, track_title, bg_path, cp, jpg_cp in track_entries:
                if dashboard:
                    dashboard.start_item(idx_num, f"Upscaling {idx_num}/{len(track_entries)} — {track_title}")
                send_message(f"⚙️ [{idx_num}/{len(track_entries)}] Upscaling & generating waveform for <b>{html.escape(track_title)}</b>...")
                if os.path.exists(bg_path):
                    was_already_3k = _is_cover_3k_ready(bg_path)
                    upscale_artwork_venice(bg_path, target_size=3000, allow_local_fallback=True)
                    wave_res = generate_waveform_banner(bg_path, track_title, [track_art_dir, "/opt/data/music/artwork/waveforms"], track_num=idx_num, album_slug=album_slug, force=True)
                    _run_overlay_title(bg_path, track_title, cp, is_album=False, album_anchor=album_anchor)
                    if state and not was_already_3k:
                        add_cost(state, "cover_upscale", VENICE_UPSCALE_COST)
                if dashboard:
                    dashboard.record_item_done(idx_num, label=f"Upscaled cover {idx_num}/{len(track_entries)}: {track_title}")
                else:
                    was_already_3k = _is_cover_3k_ready(cp)
                    upscale_artwork_venice(cp, target_size=3000, allow_local_fallback=True)
                    _save_bounded_cover_jpg(cp, jpg_cp)
                    wave_res = generate_waveform_banner(cp, track_title, [track_art_dir, "/opt/data/music/artwork/waveforms"], track_num=idx_num, album_slug=album_slug, force=True)
                    if state and not was_already_3k:
                        add_cost(state, "cover_upscale", VENICE_UPSCALE_COST)
                if isinstance(wave_res, str) and os.path.exists(wave_res):
                    send_photo(wave_res, caption=f"🌊 Track {idx_num} Waveform: <b>{html.escape(track_title)}</b> (1240×400)")
            send_message("✅ <b>All track covers upscaled to 3000×3000 & per-song waveform banners generated!</b> Assembling final release package for your review & confirmation...")
            return "approved"
        elif flag == "trackcovers_regenall":
            send_message("🔄 <b>Regenerating all track covers with fresh Album Visual Showrunner blueprint...</b>")
            phase_5_track_covers._force_regen = True
            if state:
                add_cost(state, "cover_regeneration", VENICE_IMAGE_GEN_COST * len(tracklist))
                costs = init_cost_tracker(state)
                costs["cover_regen_count"] = costs.get("cover_regen_count", 0) + len(tracklist)
                save_state(state)
            return phase_5_track_covers(proposal, tracklist, state=state, dashboard=dashboard)
        elif flag and flag.startswith("art_redo_"):
            try:
                raw_tail = flag.split("_")[-1]
                if not raw_tail.isdigit():
                    logger.warning(f"Ignoring malformed art_redo flag '{flag}'")
                    continue
                track_num = int(raw_tail)
                idx = track_num - 1
                if 0 <= idx < len(tracklist):
                    t = tracklist[idx]
                    title = t.get('title', f'Track {track_num}')
                    fb_notes = content if content and content.strip().lower() != "redo" else ""
                    send_message(f"🔄 <b>Regenerating cover for Track {track_num}: {html.escape(title)} (locked to {html.escape(album_name)} visual world)...</b>")
                    redo_prompt = build_redo_track_prompt_from_blueprint(proposal, tracklist, idx, feedback=fb_notes, state=state)
                    bg_path, cover_path, jpg_cov = get_canonical_track_cover_paths(track_art_dir, title)
                    raw = generate_artwork_venice(redo_prompt, f"{album_name}/{title}", state=state)
                    if raw and os.path.exists(raw):
                        if os.path.abspath(raw) != os.path.abspath(bg_path):
                            shutil.copy2(raw, bg_path)
                        _run_overlay_title(bg_path, title, cover_path, is_album=False, album_anchor=album_anchor)
                        track_btn = [
                            [
                                {"text": f"🔄 Regen {title}", "callback_data": f"ap:art:redo:{track_num}"},
                                {"text": f"✏️ Edit {title}", "callback_data": f"ap:art:edit:{track_num}"}
                            ],
                            [
                                {"text": "🌑 Darker", "callback_data": f"ap:art:quickedit:{track_num}:darker"},
                                {"text": "🌫️ Mist", "callback_data": f"ap:art:quickedit:{track_num}:mist"},
                                {"text": "🗡️ Katana", "callback_data": f"ap:art:quickedit:{track_num}:katana"}
                            ]
                        ]
                        send_photo(jpg_cov if os.path.exists(jpg_cov) else cover_path, caption=f"🎨 Track {track_num}: <b>{html.escape(title)}</b> (Regenerated)", reply_markup={"inline_keyboard": track_btn})
            except Exception as e:
                logger.error(f"Error redoing track cover: {e}")
        elif flag and flag.startswith("art_edit_"):
            try:
                raw_tail = flag.split("_")[-1]
                if not raw_tail.isdigit():
                    logger.warning(f"Ignoring malformed art_edit flag '{flag}'")
                    continue
                track_num = int(raw_tail)
                idx = track_num - 1
                if 0 <= idx < len(tracklist):
                    t = tracklist[idx]
                    title = t.get('title', f'Track {track_num}')
                    edit_directive = content if content else "deepen shadows, cinematic chiaroscuro, moody atmosphere"
                    send_message(f"✏️ <b>Modifying Track {track_num} ({html.escape(title)}):</b> <i>{html.escape(edit_directive)}</i>\nRunning Venice AI vision edit inference...")
                    bg_path, cover_path, jpg_cov = get_canonical_track_cover_paths(track_art_dir, title)
                    if not os.path.exists(bg_path) and os.path.exists(cover_path):
                        shutil.copy2(cover_path, bg_path)

                    if os.path.exists(bg_path):
                        edit_artwork_venice(bg_path, edit_directive, bg_path, state=state)
                        _run_overlay_title(bg_path, title, cover_path, is_album=False, album_anchor=album_anchor)
                        track_btn = [
                            [
                                {"text": f"🔄 Regen {title}", "callback_data": f"ap:art:redo:{track_num}"},
                                {"text": f"✏️ Edit {title}", "callback_data": f"ap:art:edit:{track_num}"}
                            ],
                            [
                                {"text": "🌑 Darker", "callback_data": f"ap:art:quickedit:{track_num}:darker"},
                                {"text": "🌫️ Mist", "callback_data": f"ap:art:quickedit:{track_num}:mist"},
                                {"text": "🗡️ Katana", "callback_data": f"ap:art:quickedit:{track_num}:katana"}
                            ]
                        ]
                        send_photo(jpg_cov if os.path.exists(jpg_cov) else cover_path, caption=f"🎨 Track {track_num}: <b>{html.escape(title)}</b> (Edited: <i>{html.escape(edit_directive)}</i>)", reply_markup={"inline_keyboard": track_btn})
            except Exception as e:
                logger.error(f"Error editing track cover: {e}")


def _export_3000_release_jpg(src_cover, src_bg, title, dest_jpg, is_album=False, album_anchor=None):
    """
    Guarantee every packaged release cover is strictly 3000x3000 RGB JPEG (<= 8 MB).
    If an un-upscaled (<2800px) cover ever reaches Phase 6, automatically upscales the clean
    background to 3000x3000 and re-overlays crisp 3000px typography before exporting.
    """
    from PIL import Image, ImageFilter
    chosen = src_cover if (src_cover and os.path.exists(src_cover)) else src_bg
    if not chosen or not os.path.exists(chosen):
        return False

    if not _is_cover_3k_ready(chosen, min_dim=2800):
        logger.info(f"Auto-healing sub-3K cover for '{title}' -> 3000x3000 before release packaging...")
        if src_bg and os.path.exists(src_bg):
            upscale_artwork_venice(src_bg, target_size=3000, allow_local_fallback=True)
            titled_target = src_cover or (os.path.splitext(src_bg)[0].replace("_bg", "") + ".png")
            _run_overlay_title(src_bg, title, titled_target, is_album=is_album, album_anchor=album_anchor)
            chosen = titled_target
        else:
            upscale_artwork_venice(chosen, target_size=3000, allow_local_fallback=True)

    with Image.open(chosen) as im:
        rgb = im.convert("RGB")
        if rgb.size != (3000, 3000):
            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
            rgb = rgb.resize((3000, 3000), resample)
            rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.6, percent=115, threshold=3))
        for q in (95, 91, 86, 80):
            rgb.save(dest_jpg, "JPEG", quality=q)
            if os.path.getsize(dest_jpg) <= 8_000_000:
                break
    return True


def assemble_release(proposal, tracklist, album_slug):
    """
    Assemble canonical release directory at /opt/data/music/releases/{album_slug}
    - Copies master FLAC files (no MP3 duplicates)
    - Strictly 3000x3000 RGB .jpg covers (<= 8 MB): 1 per song + 1 album_cover.jpg
    - Writes release.json, tracks_meta.json, and m3u8 playlist
    - Embeds artwork and tags directly into FLAC masters via tag_metadata.py
    """
    release_dir = os.path.join(RELEASES_BASE, album_slug)
    covers_dir = os.path.join(release_dir, "covers")
    os.makedirs(covers_dir, exist_ok=True)

    # 1. FLAC files
    flac_files = []
    tracks_meta = []
    tracks = []

    # Sanitize and guarantee clean, non-generic track titles
    prop_tracks = proposal.get("tracks", [])
    for idx, t in enumerate(tracklist):
        t_title = str(t.get("title", "")).strip()
        if not t_title or t_title.lower().startswith("track ") or t_title in ("?", "Unknown"):
            if idx < len(prop_tracks) and prop_tracks[idx] and not str(prop_tracks[idx]).lower().startswith("track "):
                t["title"] = str(prop_tracks[idx]).strip().upper()
            else:
                t["title"] = f"PHANTOM SEQUENCE {idx+1}"
            logger.info(f"Sanitized generic track title {idx+1} -> {t['title']}")

    for idx, t in enumerate(tracklist, 1):
        title = t.get("title", f"Track {idx}")
        clean_title = sanitize_filename(title)
        prefix = f"{idx:02d}_{clean_title}_MASTER"
        pdir = t.get("production_dir")

        dest_flac = os.path.join(release_dir, f"{prefix}.flac")
        master_src = t.get("master_path")
        if master_src and os.path.exists(master_src):
            shutil.copy2(master_src, dest_flac)
            flac_files.append(os.path.basename(dest_flac))
        elif pdir and os.path.exists(pdir):
            cands = glob.glob(os.path.join(pdir, "master_*.flac")) or glob.glob(os.path.join(pdir, "*.flac"))
            if cands:
                shutil.copy2(cands[0], dest_flac)
                flac_files.append(os.path.basename(dest_flac))
        elif os.path.exists(dest_flac):
            flac_files.append(os.path.basename(dest_flac))

        tracks.append(title)
        tracks_meta.append({
            "title": title,
            "bpm": t.get("bpm", 120),
            "key": t.get("key", "Cm"),
            "genre": t.get("genre", proposal.get("subgenre", "Dark Nightride Trap"))
        })

    # 2. Cover art - strictly 3000x3000 RGB .jpg (<= 8 MB): 1 per song + 1 album_cover.jpg
    album_display_name = proposal.get("album", album_slug)
    art_dir = get_album_artwork_dir(album_display_name)
    alb_bg = os.path.join(art_dir, "album_cover_bg.png") if os.path.exists(os.path.join(art_dir, "album_cover_bg.png")) else None
    alb_cov = None
    if os.path.exists(art_dir):
        for ext in [".png", ".jpg"]:
            c = os.path.join(art_dir, f"album_cover{ext}")
            if os.path.exists(c):
                alb_cov = c
                break
    if alb_cov or alb_bg:
        _export_3000_release_jpg(
            alb_cov,
            alb_bg,
            album_display_name,
            os.path.join(covers_dir, "album_cover.jpg"),
            is_album=True,
        )
        stale_alb_png = os.path.join(covers_dir, "album_cover.png")
        if os.path.exists(stale_alb_png):
            try:
                os.remove(stale_alb_png)
            except Exception:
                pass

    for idx, t in enumerate(tracklist, 1):
        title = t.get("title", f"Track {idx}")
        clean_title = sanitize_filename(title)
        bg_cand, cov_png_cand, cov_jpg_cand = get_canonical_track_cover_paths(art_dir, title) if os.path.exists(art_dir) else (None, None, None)
        chosen = None
        if os.path.exists(art_dir):
            cands = [
                cov_png_cand,
                cov_jpg_cand,
                os.path.join(art_dir, f"{title}_cover.png"),
                os.path.join(art_dir, f"{title}_cover.jpg"),
                os.path.join(art_dir, f"{clean_title}.png"),
                os.path.join(art_dir, f"{clean_title}.jpg"),
                os.path.join(art_dir, f"Track {idx}_cover.png"),
                os.path.join(art_dir, f"Track_{idx}_cover.png"),
            ]
            chosen = next((c for c in cands if c and os.path.exists(c)), None)

        dest_jpg = os.path.join(covers_dir, f"{idx:02d}_{clean_title}.jpg")
        if chosen or (bg_cand and os.path.exists(bg_cand)):
            # If source was a generic Track_N placeholder, force title re-overlay onto bg first
            if chosen and ("Track " in os.path.basename(chosen) or "Track_" in os.path.basename(chosen)) and bg_cand and os.path.exists(bg_cand):
                _run_overlay_title(bg_cand, title, cov_png_cand, is_album=False, album_anchor=alb_bg)
                chosen = cov_png_cand
            _export_3000_release_jpg(
                chosen,
                bg_cand if (bg_cand and os.path.exists(bg_cand)) else None,
                title,
                dest_jpg,
                is_album=False,
                album_anchor=alb_bg,
            )
            stale_tr_png = os.path.join(covers_dir, f"{idx:02d}_{clean_title}.png")
            if os.path.exists(stale_tr_png):
                try:
                    os.remove(stale_tr_png)
                except Exception:
                    pass

    # 2b. Waveform banners - ensure dedicated waveforms/ folder across all canonical directories
    if ALBUMS_BASE and ALBUMS_BASE != "/opt/data/music/albums":
        music_root = os.path.dirname(ALBUMS_BASE.rstrip("/\\"))
    else:
        music_root = "/opt/data/music" if os.path.exists("/opt/data/music") else "D:/music"
    master_waves_dir = os.path.join(music_root, "artwork", "waveforms")
    master_waves_sub = os.path.join(master_waves_dir, album_slug)
    art_waves_dir = os.path.join(art_dir, "waveforms")
    art_albums_dir = os.path.join(music_root, "artwork", "albums", album_slug)
    art_albums_waves_dir = os.path.join(art_albums_dir, "waveforms")
    export_dir = os.path.join(music_root, "exports", album_slug)
    export_waves_dir = os.path.join(export_dir, "waveforms")
    export_covers_dir = os.path.join(export_dir, "covers")
    release_waves_dir = os.path.join(release_dir, "waveforms")

    for d in [master_waves_dir, master_waves_sub, art_waves_dir, art_albums_dir, art_albums_waves_dir, export_dir, export_waves_dir, export_covers_dir, release_waves_dir]:
        os.makedirs(d, exist_ok=True)

    # Also sync covers to artwork/albums/{album_slug} and exports/{album_slug}/covers
    for cf in os.listdir(covers_dir):
        src_cf = os.path.join(covers_dir, cf)
        if os.path.isfile(src_cf):
            for dst_d in [art_albums_dir, export_covers_dir]:
                try:
                    shutil.copy2(src_cf, os.path.join(dst_d, cf))
                except Exception:
                    pass

    clean_alb_name = sanitize_filename(proposal.get("album", album_slug))
    alb_wave_found = None
    alb_wave_cands = [
        os.path.join(release_waves_dir, "album_waveform.png"),
        os.path.join(release_waves_dir, f"{clean_alb_name}_waveform.png"),
        os.path.join(covers_dir, "album_waveform.png"),
        os.path.join(covers_dir, f"{clean_alb_name}_waveform.png"),
        os.path.join(art_dir, "album_waveform.png"),
        os.path.join(art_dir, f"{clean_alb_name}_waveform.png"),
        os.path.join(art_waves_dir, f"{clean_alb_name}_waveform.png"),
        os.path.join(master_waves_dir, f"{clean_alb_name}_waveform.png"),
    ]
    for awc in alb_wave_cands:
        if os.path.exists(awc) and os.path.getsize(awc) > 1000:
            alb_wave_found = awc
            break

    if not alb_wave_found:
        alb_bg_cands = [
            os.path.join(art_dir, "album_cover_bg.png"),
            os.path.join(art_dir, f"{clean_alb_name}_bg.png"),
            os.path.join(art_dir, f"{album_slug}_bg.png"),
            os.path.join(covers_dir, "album_cover.png"),
            os.path.join(release_dir, "cover.png"),
            os.path.join(release_dir, "cover.jpg"),
        ]
        alb_bg = next((c for c in alb_bg_cands if os.path.exists(c)), None)
        if alb_bg:
            logger.info(f"Generating missing album waveform banner for {clean_alb_name}...")
            generate_waveform_banner(alb_bg, clean_alb_name, [release_waves_dir, covers_dir, master_waves_dir, art_dir], track_num=None, album_slug=album_slug)
            alb_wave_found = os.path.join(release_waves_dir, f"{clean_alb_name}_waveform.png")

    if alb_wave_found and os.path.exists(alb_wave_found):
        for dst_dir in [release_waves_dir, covers_dir, art_dir, art_waves_dir, art_albums_dir, art_albums_waves_dir, master_waves_sub, export_waves_dir]:
            for fn in ["album_waveform.png", f"{clean_alb_name}_waveform.png"]:
                dst = os.path.join(dst_dir, fn)
                if os.path.abspath(alb_wave_found) != os.path.abspath(dst):
                    try: shutil.copy2(alb_wave_found, dst)
                    except Exception: pass
        master_alb_dst = os.path.join(master_waves_dir, f"{clean_alb_name}_waveform.png")
        if os.path.abspath(alb_wave_found) != os.path.abspath(master_alb_dst):
            try: shutil.copy2(alb_wave_found, master_alb_dst)
            except Exception: pass

    for idx, t in enumerate(tracklist, 1):
        title = t.get("title", f"Track {idx}")
        clean_title = sanitize_filename(title)
        tr_wave_found = None
        tr_wave_cands = [
            os.path.join(release_waves_dir, f"{idx:02d}_{clean_title}_waveform.png"),
            os.path.join(release_waves_dir, f"{clean_title}_waveform.png"),
            os.path.join(covers_dir, f"{idx:02d}_{clean_title}_waveform.png"),
            os.path.join(covers_dir, f"{clean_title}_waveform.png"),
            os.path.join(art_dir, f"{idx:02d}_{clean_title}_waveform.png"),
            os.path.join(art_dir, f"{clean_title}_waveform.png"),
            os.path.join(art_waves_dir, f"{idx:02d}_{clean_title}_waveform.png"),
            os.path.join(art_waves_dir, f"{clean_title}_waveform.png"),
            os.path.join(master_waves_dir, f"{idx:02d}_{clean_title}_waveform.png"),
            os.path.join(master_waves_dir, f"{clean_title}_waveform.png"),
        ]
        for twc in tr_wave_cands:
            if os.path.exists(twc) and os.path.getsize(twc) > 1000:
                tr_wave_found = twc
                break

        if not tr_wave_found:
            tr_bg_cands = [
                os.path.join(art_dir, f"{title}_cover_bg.png"),
                os.path.join(art_dir, f"{clean_title}_cover_bg.png"),
                os.path.join(art_dir, f"OS_{idx:02d}_{title.lower().replace(' ', '_')}_bg.png"),
                os.path.join(art_dir, f"{clean_title}_bg.png"),
                os.path.join(covers_dir, f"{idx:02d}_{clean_title}_cover.png"),
                os.path.join(covers_dir, f"{idx:02d}_{clean_title}.png"),
                os.path.join(covers_dir, f"{idx:02d}_{clean_title}.jpg"),
            ]
            tr_bg = next((c for c in tr_bg_cands if os.path.exists(c)), None)
            if tr_bg:
                logger.info(f"Generating missing waveform banner for track {idx} ({title})...")
                generate_waveform_banner(tr_bg, clean_title, [release_waves_dir, covers_dir, master_waves_dir, art_dir], track_num=idx, album_slug=album_slug)
                tr_wave_found = os.path.join(release_waves_dir, f"{clean_title}_waveform.png")

        if tr_wave_found and os.path.exists(tr_wave_found):
            for dst_dir in [release_waves_dir, covers_dir, art_dir, art_waves_dir, art_albums_dir, art_albums_waves_dir, master_waves_sub, export_waves_dir, master_waves_dir]:
                for fn in [f"{idx:02d}_{clean_title}_waveform.png", f"{clean_title}_waveform.png"]:
                    dst = os.path.join(dst_dir, fn)
                    if os.path.abspath(tr_wave_found) != os.path.abspath(dst):
                        try: shutil.copy2(tr_wave_found, dst)
                        except Exception: pass

    # Clean any unwanted files from release_dir (ensure no MP3s and no loose images in root)
    for f in os.listdir(release_dir):
        fp = os.path.join(release_dir, f)
        if os.path.isfile(fp):
            if f.endswith(".mp3") or f.endswith(".jpg") or f.endswith(".png"):
                try: os.remove(fp)
                except Exception: pass

    # 3. Write release.json & tracks_meta.json
    release_manifest = {
        "album": proposal.get("album", album_slug.upper()).replace("-", " "),
        "promoted_from": album_slug,
        "promoted_at": datetime.now().isoformat(),
        "track_count": len(flac_files),
        "tracks": tracks,
        "status": "release-ready",
        "windows_path": f"D:\\music\\releases\\{album_slug}",
        "source": "master-producer",
        "artist": proposal.get("artist", "VØIDRIDE"),
        "genre": proposal.get("subgenre", "Dark Nightride Trap")
    }
    with open(os.path.join(release_dir, "release.json"), "w", encoding="utf-8") as f:
        json.dump(release_manifest, f, indent=2)

    with open(os.path.join(release_dir, "tracks_meta.json"), "w", encoding="utf-8") as f:
        json.dump(tracks_meta, f, indent=2)

    # 4. Write playlist in release_dir and sync FLACs + playlist to exports/{album_slug}
    album_display = proposal.get("album", album_slug.upper()).replace("-", " ")
    with open(os.path.join(release_dir, f"{album_slug}_playlist.m3u8"), "w", encoding="utf-8") as pf:
        pf.write("#EXTM3U\n")
        pf.write(f"#PLAYLIST:{album_display} (VØIDRIDE Studio Masters)\n")
        for idx, title in enumerate(tracks, 1):
            clean_title = title.replace(" ", "_")
            pf.write(f"#EXTINF:-1,VØIDRIDE - {title}\n")
            pf.write(f"D:\\music\\releases\\{album_slug}\\{idx:02d}_{clean_title}_MASTER.flac\n")

    # 5. Tag metadata & embed artwork directly into FLACs
    tag_script = "/opt/data/skills/delivery-receipt/scripts/tag_metadata.py"
    if os.path.exists(tag_script):
        try:
            logger.info(f"Tagging metadata & embedding artwork into FLACs for release: {album_slug}")
            subprocess.run(["/opt/hermes/.venv/bin/python3", tag_script, "--release", album_slug], capture_output=True, text=True, timeout=120)
        except Exception as e:
            logger.error(f"tag_metadata failed: {e}")

    # 5b. Sync tagged FLACs and playlist into /opt/data/music/exports/{album_slug}
    try:
        for fn in flac_files:
            src_f = os.path.join(release_dir, fn)
            dst_f = os.path.join(export_dir, fn)
            if os.path.exists(src_f):
                shutil.copy2(src_f, dst_f)
        with open(os.path.join(export_dir, f"{album_slug}_playlist.m3u8"), "w", encoding="utf-8") as epf:
            epf.write("#EXTM3U\n")
            epf.write(f"#PLAYLIST:{album_display} (VØIDRIDE Studio Masters)\n")
            for idx, title in enumerate(tracks, 1):
                clean_title = title.replace(" ", "_")
                epf.write(f"#EXTINF:-1,VØIDRIDE - {title}\n")
                epf.write(f"D:\\music\\exports\\{album_slug}\\{idx:02d}_{clean_title}_MASTER.flac\n")
    except Exception as se:
        logger.warning(f"Export sync warning: {se}")

    # 5c. Automatic Cloudflare R2 + GitHub artists/ catalog sync (uses boto3 S3 / CF API / Wrangler + GH_TOKEN)
    r2_sync_script = os.path.join(os.path.dirname(__file__), "sync_catalog_r2.py")
    if (
        os.path.isfile(r2_sync_script)
        and "unittest" not in sys.modules
        and not os.environ.get("PYTEST_CURRENT_TEST")
        and not os.environ.get("HERMES_DISABLE_R2_SYNC")
        and (os.path.isdir("/opt/data/music/releases") or os.path.isdir(r"D:\music\releases"))
    ):
        try:
            r2_proc = subprocess.run(
                [
                    sys.executable, r2_sync_script,
                    "--auto", "--no-generate", "--album", album_slug,
                    "--commit-message", f"Catalog sync: {album_slug} (release-ready on R2)",
                ],
                capture_output=True, text=True, timeout=300,
            )
            if r2_proc.returncode == 0:
                logger.info(f"Automatic R2 + GitHub catalog sync completed for {album_slug}")
            else:
                logger.warning(f"Automatic R2 + GitHub catalog sync warning ({r2_proc.returncode}): {(r2_proc.stderr or r2_proc.stdout)[-240:]}")
        except Exception as r2e:
            logger.warning(f"Optional R2 + GitHub catalog sync skipped/warned: {r2e}")

    return release_dir


# ── Phase 6: Final Review Gate & Deliverables ───────────────────────────
def phase_6_final_review(proposal, tracklist=None, state=None, dashboard=None):
    if dashboard:
        dashboard.set_phase(6, detail="Assembling FLACs, embedding 3000×3000 art & packaging archive...", items_total=1)
    album_name = proposal.get('album', 'release')
    album_slug = album_name.lower().replace(' ', '-')
    album_release_dir = f"/opt/data/music/releases/{album_slug}"

    already_packaged = bool(
        state and state.get("phase_6_package_sent")
        and os.path.exists(os.path.join(album_release_dir, "release.json"))
    )

    if not already_packaged:
        # 1. Canonical assembly: embed FLAC covers & keep strictly 1 image per song + album cover
        assemble_release(proposal, tracklist or [], album_slug)

        # 2. Generate Windows review playlist & receipt
        try:
            playlist_script = "/opt/data/skills/delivery-receipt/scripts/send_windows_playlist.py"
            receipt_script = "/opt/data/skills/delivery-receipt/scripts/deliver_receipt.py"
            if os.path.exists(playlist_script):
                subprocess.run(["/opt/hermes/.venv/bin/python3", playlist_script, "--release", album_slug], capture_output=True, text=True, timeout=120)
            if os.path.exists(receipt_script):
                subprocess.run(["/opt/hermes/.venv/bin/python3", receipt_script, "--release", album_slug], capture_output=True, text=True, timeout=120)
        except Exception as e:
            logger.error(f"Playlist/receipt generation error: {e}")

        # 3. Share album directory via Cloudflare tunnel & local service
        ext_link = None
        int_link = None
        win_release_folder = f"D:\\music\\releases\\{album_slug}"
        win_playlist_path = f"{win_release_folder}\\{album_slug}_playlist.m3u8"
        if os.path.exists(album_release_dir):
            try:
                share_res = subprocess.run(["/opt/hermes/.venv/bin/python3", SHARE_SCRIPT, "--path", album_release_dir], capture_output=True, text=True, timeout=180)
                for line in share_res.stdout.splitlines():
                    if "[EXTERNAL LINK]" in line:
                        ext_link = line.split("[EXTERNAL LINK]")[-1].strip()
                    elif "[INTERNAL LINK]" in line:
                        int_link = line.split("[INTERNAL LINK]")[-1].strip()
            except Exception as e:
                logger.error(f"Packaging error: {e}")

        # 3b. Deliver all reference masters together for inline preview if available
        for t in (tracklist or []):
            track_num = t.get('track', '?')
            title = t.get('title', f"Track {track_num}")
            bpm = t.get('bpm', proposal.get('bpm', '?') if proposal else '?')
            key = t.get('key', proposal.get('key', '?') if proposal else '?')
            mp3 = t.get('master_mp3') or t.get('mp3_path')
            if mp3 and os.path.exists(mp3):
                send_audio(mp3, caption=f"🎵 [{track_num}/{len(tracklist)}] {title} (Mastered · {bpm} BPM · {key})")

        # 4. Build prompt message with download links & interactive buttons
        final_buttons = [
            [{"text": "🚀 Confirm: Good to Proceed to SoundCloud", "callback_data": "ap:final:publish"}],
            [
                {"text": "🎵 Edit Songs", "callback_data": "ap:final:edit_songs"},
                {"text": "🎨 Edit Album Art", "callback_data": "ap:final:edit_album"}
            ],
            [
                {"text": "🖼️ Edit Track Covers", "callback_data": "ap:final:edit_covers"},
                {"text": "❌ Keep on Hold / Cancel", "callback_data": "ap:final:cancel"}
            ]
        ]

        msg = (
            f"📦 <b>{html.escape(album_name)} — Final Release Package Submitted!</b>\n\n"
            f"✨ Lossless 24-bit/48kHz FLAC studio masters (artwork embedded into files).\n"
            f"🖼️ Exactly 1 cover per track + album cover + per-song waveform banners.\n\n"
        )
        if ext_link:
            msg += f"🌐 <b>External Download (Cloudflare / Mobile):</b>\n🔗 <a href='{ext_link}'>{ext_link}</a>\n\n"
        if int_link:
            msg += f"🏠 <b>Internal Download (Tailscale / LAN):</b>\n🔗 <a href='{int_link}'>{int_link}</a>\n\n"
        msg += f"📁 <b>Windows Local Folder:</b>\n<code>{html.escape(win_release_folder)}</code>\n"
        msg += f"🎶 <b>Windows VLC Playlist:</b>\n<code>{html.escape(win_playlist_path)}</code>\n\n"
        msg += (
            "<b>Please review all reference masters and artwork above.</b>\n"
            "👉 <i>When you are ready, tap <b>Confirm: Good to Proceed to SoundCloud</b> to push live:</i>"
        )

        send_message(msg, reply_markup={"inline_keyboard": final_buttons})
        if state is not None:
            state["phase_6_package_sent"] = True
            save_state(state)
        logger.info("Sent final review package & publishing gate to Telegram. Polling for decisions...")
    else:
        logger.info(f"Phase 6 package already sent for {album_name}; skipping duplicate MP3/archive delivery.")

    if dashboard:
        dashboard.set_waiting_review("Final release package ready — tap Confirm to publish to SoundCloud")

    # 5. Poll for user decision (or immediately execute if final_publish was already confirmed before a retry)
    auto_publish = bool(state and state.get("phase_6_publish_confirmed"))
    while True:
        if auto_publish:
            flag, content = "final_publish", "publish"
            auto_publish = False
        else:
            flag, content = poll_flags()
        if flag == "final_publish":
            if state is not None:
                state["phase_6_publish_confirmed"] = True
                save_state(state)
            logger.info("User confirmed publish. Pushing to SoundCloud...")
            if dashboard:
                dashboard.set_phase(
                    6,
                    detail=f"Uploading {len(tracklist or [])} FLAC tracks & covers to SoundCloud...",
                    items_total=1,
                    sub_action="publish",
                    sub_action_label="SoundCloud Upload",
                    force_new_card=True,
                )
            send_message(f"🚀 <b>Publishing {html.escape(album_name)} to SoundCloud...</b>\n<i>Uploading 24-bit studio FLAC masters and synchronized covers. Live progress will be reported below.</i>")
            cmd = ["/opt/hermes/.venv/bin/python3", PUBLISH_SCRIPT, "--release", album_slug, "--confirm", "--force"]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
            if res.returncode == 0:
                logger.info(f"Published {album_name} to SoundCloud successfully.")
                if _cr is not None:
                    try:
                        _cr.record_hitl_feedback(
                            "album_published",
                            album=album_name,
                            subgenre=(proposal or {}).get("subgenre", ""),
                            bpm=(proposal or {}).get("bpm", ""),
                            key=(proposal or {}).get("key", ""),
                            tracks=[str(t.get("title", "")) for t in (tracklist or []) if isinstance(t, dict)],
                        )
                    except Exception as _he:
                        logger.warning(f"HITL record album_published warning: {_he}")
                send_agent_notification(f"Published {album_name} to SoundCloud")
                return "published"
            else:
                err_text = res.stderr or res.stdout or "Unknown publishing failure"
                send_message(f"❌ SoundCloud upload failed:\n<pre>{html.escape(err_text[:300])}</pre>")
                if logger_hub:
                    logger_hub.log_failure("PUBLISH_FAIL", err_text, album=album_name, phase=6)
                remediation_buttons = [
                    [{"text": "🔄 Retry Publish", "callback_data": "ap:final:publish"}],
                    [{"text": "🎵 Redo Songs", "callback_data": "ap:final:edit_songs"}],
                    [{"text": "❌ Cancel", "callback_data": "ap:final:cancel"}],
                ]
                send_message("SoundCloud publishing did not complete successfully. Please choose an option:",
                             reply_markup={"inline_keyboard": remediation_buttons})
                continue
        elif flag == "final_edit_songs":
            if state is not None:
                state["phase_6_package_sent"] = False
                state["phase_6_publish_confirmed"] = False
                save_state(state)
            return "edit_songs"
        elif flag == "final_edit_album":
            if state is not None:
                state["phase_6_package_sent"] = False
                state["phase_6_publish_confirmed"] = False
                save_state(state)
            return "edit_album"
        elif flag == "final_edit_covers":
            if state is not None:
                state["phase_6_package_sent"] = False
                state["phase_6_publish_confirmed"] = False
                save_state(state)
            return "edit_covers"
        elif flag == "final_cancel":
            return "cancelled"


def _is_pipeline_lock_active():
    """Return (True, pid) if an active album_pipeline.py process currently holds LOCK_FILE."""
    if not os.path.exists(LOCK_FILE):
        return False, None
    try:
        data = open(LOCK_FILE).read().strip().split(":")
        pid = int(data[0])
        if pid == os.getpid():
            return False, None
        saved_start = data[1] if len(data) > 1 else ""
        proc_start_file = f"/proc/{pid}/stat"
        if os.path.exists(proc_start_file):
            stat = open(proc_start_file).read().split()
            current_start = stat[21] if len(stat) > 21 else ""
            if current_start == saved_start:
                return True, pid
            return False, None
        # Non-procfs fallback
        os.kill(pid, 0)
        return True, pid
    except Exception:
        return False, None


def run_redo_cover_cli(proposal_index, target_spec, feedback=""):
    """
    Unified, safe cover regeneration entry point (--redo-cover <album|all|1..5[,N]>).
    - If an active album_pipeline.py holds LOCK_FILE, NEVER kills it — writes the matching
      flag into /tmp/pipeline_flags/ so the live Phase 4/5 loop handles it in-world.
    - If no pipeline is active, regenerates the cover(s) directly using the Album Visual
      Showrunner blueprint, upscales to 3000x3000, overlays album-cohesive neon typography,
      crops clean waveform banners, and delivers the preview to Telegram.
    """
    spec = str(target_spec or "").strip().lower()
    if not spec:
        logger.error("--redo-cover requires 'album', 'all', or 1-based track number(s) like '3' or '2,5'")
        return 1

    is_active, active_pid = _is_pipeline_lock_active()
    if is_active:
        os.makedirs(FLAGS_DIR, exist_ok=True)
        fb_payload = (feedback or "").strip()
        written_flags = []
        if spec == "album":
            flag_path = os.path.join(FLAGS_DIR, "albumcover_regen")
            with open(flag_path, "w", encoding="utf-8") as f:
                f.write(fb_payload or "regen")
            written_flags.append("albumcover_regen")
        elif spec == "all":
            flag_path = os.path.join(FLAGS_DIR, "trackcovers_regenall")
            with open(flag_path, "w", encoding="utf-8") as f:
                f.write(fb_payload or "regenall")
            written_flags.append("trackcovers_regenall")
        else:
            nums = [int(x.strip()) for x in spec.split(",") if x.strip().isdigit()]
            for n in nums:
                flag_path = os.path.join(FLAGS_DIR, f"art_redo_{n}")
                with open(flag_path, "w", encoding="utf-8") as f:
                    f.write(fb_payload or "redo")
                written_flags.append(f"art_redo_{n}")
        logger.info(
            f"Active pipeline detected (PID {active_pid}); signaled {written_flags} without interrupting production."
        )
        print(json.dumps({"status": "signaled_active_pipeline", "pid": active_pid, "flags": written_flags}))
        return 0

    state = load_state()
    proposal = None
    if state.get("proposal") and proposal_index is None:
        proposal = state["proposal"]
    elif os.path.exists(PROPOSALS_FILE):
        with open(PROPOSALS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
            proposals = raw.get("proposals", raw) if isinstance(raw, dict) else raw
            idx = proposal_index if proposal_index is not None else 0
            if 0 <= idx < len(proposals):
                proposal = proposals[idx]
    if not proposal and state.get("proposal"):
        proposal = state["proposal"]
    if not proposal:
        logger.error("Could not resolve album proposal for --redo-cover.")
        return 1

    album_name = proposal.get("album", "Unknown Album")
    album_slug = album_name.lower().replace(" ", "-").replace("_", "-")
    art_dir = get_album_artwork_dir(album_name)
    os.makedirs(art_dir, exist_ok=True)

    tracklist = state.get("completed_tracks") or state.get("tracklist") or []
    if not tracklist:
        disc_tracks, _, _ = discover_existing_album_production(proposal)
        if disc_tracks:
            tracklist = disc_tracks
    if not tracklist:
        tracklist = [
            {
                "track": idx + 1,
                "title": str(t).strip().upper(),
                "bpm": proposal.get("bpm", 140),
                "key": proposal.get("key", "Fm"),
                "genre": proposal.get("subgenre", "Dark Nightride Trap"),
            }
            for idx, t in enumerate(proposal.get("tracks", []))
        ]

    if spec == "album":
        visual = proposal.get("visual", "")
        subgenre = proposal.get("subgenre", "")
        brief = proposal.get("brief", "")
        extra_fb = f" User visual direction: {feedback}." if feedback else ""
        core_concept = f"Album visual: {visual}. Musical brief: {brief}.{extra_fb}"
        upsampled_prompt = upsample_image_prompt_k3(album_name, core_concept, subgenre=subgenre, is_album=True, state=state)
        raw_path = generate_artwork_venice(upsampled_prompt, album_name, state=state)
        if not raw_path or not os.path.exists(raw_path):
            logger.error("Failed to regenerate album cover via Venice.")
            return 1
        cover_bg = os.path.join(art_dir, "album_cover_bg.png")
        cover_path = os.path.join(art_dir, "album_cover.png")
        jpg_path = os.path.join(art_dir, "album_cover.jpg")
        if os.path.abspath(raw_path) != os.path.abspath(cover_bg):
            shutil.copy2(raw_path, cover_bg)
        bp_cache = os.path.join(art_dir, "visual_showrunner_plan.json")
        if os.path.exists(bp_cache):
            try:
                os.remove(bp_cache)
            except Exception:
                pass
        upscale_artwork_venice(cover_bg, target_size=3000, allow_local_fallback=True)
        generate_waveform_banner(cover_bg, album_name, [art_dir, "/opt/data/music/artwork/waveforms"], track_num=None, album_slug=album_slug, force=True)
        _run_overlay_title(cover_bg, album_name, cover_path, is_album=True)
        send_photo(jpg_path if os.path.exists(jpg_path) else cover_path, caption=f"🎨 <b>Album Cover Regenerated: {html.escape(album_name)}</b> (3000×3000)")
        print(json.dumps({"status": "ok", "target": "album", "cover": cover_path}))
        return 0

    targets = (
        list(range(1, len(tracklist) + 1))
        if spec == "all"
        else [int(x.strip()) for x in spec.split(",") if x.strip().isdigit()]
    )
    if not targets:
        logger.error(f"No valid track numbers parsed from --redo-cover '{target_spec}'")
        return 1

    album_anchor = os.path.join(art_dir, "album_cover_bg.png")
    if not os.path.exists(album_anchor):
        cand_alb = os.path.join(art_dir, "album_cover.png")
        album_anchor = cand_alb if os.path.exists(cand_alb) else None

    plan_album_visual_showrunner(
        proposal,
        tracklist,
        album_cover_bg_path=album_anchor,
        state=state,
        force=(spec == "all"),
    )

    regenerated = []
    for t_num in targets:
        idx = t_num - 1
        if not (0 <= idx < len(tracklist)):
            continue
        title = tracklist[idx].get("title", f"Track {t_num}")
        redo_prompt = build_redo_track_prompt_from_blueprint(proposal, tracklist, idx, feedback=feedback or "", state=state)
        bg_path, cover_path, jpg_cov = get_canonical_track_cover_paths(art_dir, title)
        raw = generate_artwork_venice(redo_prompt, f"{album_name}/{title}", state=state)
        if not raw or not os.path.exists(raw):
            logger.error(f"Failed to regenerate cover for Track {t_num} ({title})")
            continue
        if os.path.abspath(raw) != os.path.abspath(bg_path):
            shutil.copy2(raw, bg_path)
        upscale_artwork_venice(bg_path, target_size=3000, allow_local_fallback=True)
        generate_waveform_banner(bg_path, title, [art_dir, "/opt/data/music/artwork/waveforms"], track_num=t_num, album_slug=album_slug, force=True)
        _run_overlay_title(bg_path, title, cover_path, is_album=False, album_anchor=album_anchor)
        send_photo(jpg_cov if os.path.exists(jpg_cov) else cover_path, caption=f"🎨 Track {t_num}: <b>{html.escape(title)}</b> (Regenerated · 3000×3000)")
        regenerated.append({"track": t_num, "title": title, "cover": cover_path})

    # If an unpublished release staging directory exists, keep its 3000x3000 covers synchronized
    staged_rel_json = os.path.join(RELEASES_BASE, album_slug, "release.json")
    if regenerated and os.path.exists(staged_rel_json):
        try:
            with open(staged_rel_json, "r", encoding="utf-8") as rf:
                rj = json.load(rf)
            if rj.get("status") != "published" and not rj.get("soundcloud", {}).get("track_ids"):
                assemble_release(proposal, tracklist, album_slug)
        except Exception as e:
            logger.warning(f"Could not sync staged release directory after --redo-cover: {e}")

    print(json.dumps({"status": "ok", "album": album_name, "regenerated": regenerated}))
    return 0


def run_fix_songs_cli(proposal_index, target_spec, fix_mode="redo", feedback="", placement="", reuse_existing=False):
    """
    Unified, safe song revision / layering / remaster / album-remake CLI entry point:
      --fix-songs <album|all|1|2,4> --fix-mode <redo|remake_album|add_instrument|add_sample|remaster> --fix-feedback "..."
    - If an active album_pipeline.py holds LOCK_FILE, NEVER kills it — writes /tmp/pipeline_flags/songs_fix
      JSON so the live Phase 3 review loop executes it safely in-world.
    - If no pipeline is active, executes the revision directly against the saved pipeline state,
      remasters affected tracks via DAWAGENT, and sends refreshed audio previews + FLAC archive.
    """
    spec = str(target_spec or "").strip().lower()
    if not spec:
        logger.error("--fix-songs requires 'album', 'all', or 1-based track number(s) like '2' or '1,3,5'")
        return 1

    mode_norm = str(fix_mode or "redo").strip().lower()
    alias_map = {
        "reject": "remake_album",
        "remake": "remake_album",
        "reproduce_album": "remake_album",
        "remake_album_full": "remake_full",
        "reproduce_full": "remake_full",
        "remake_album_samples": "remake_samples",
        "reproduce_samples": "remake_samples",
        "produce_full": "upgrade_full",
        "full_versions": "upgrade_full",
        "upgrade_to_full": "upgrade_full",
        "instrument": "add_instrument",
        "sample": "add_sample",
        "mix": "remaster",
        "dsp": "remaster",
        "tweak": "remaster",
    }
    mode_norm = alias_map.get(mode_norm, mode_norm)
    if spec == "album" and mode_norm == "redo":
        mode_norm = "remake_album"
    valid_cli_modes = (
        "redo", "remake_album", "remake_full", "remake_samples",
        "upgrade_full", "add_instrument", "add_sample", "remaster",
    )
    if mode_norm not in valid_cli_modes:
        logger.error(f"Invalid --fix-mode '{fix_mode}'")
        return 1

    album_wide_cli = ("remake_album", "remake_full", "remake_samples", "upgrade_full")
    payload = {
        "mode": mode_norm,
        "targets": "all" if (spec in ("all", "album") or mode_norm in album_wide_cli) else spec,
        "feedback": str(feedback or "").strip(),
        "placement": str(placement or "").strip().lower(),
        "reuse_existing": bool(reuse_existing),
    }

    is_active, active_pid = _is_pipeline_lock_active()
    if is_active:
        os.makedirs(FLAGS_DIR, exist_ok=True)
        flag_path = os.path.join(FLAGS_DIR, "songs_fix")
        with open(flag_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        logger.info(
            f"Active pipeline detected (PID {active_pid}); signaled songs_fix ({mode_norm}, targets={payload['targets']}) without interrupting pipeline."
        )
        print(json.dumps({"status": "signaled_active_pipeline", "pid": active_pid, "flag": "songs_fix", "payload": payload}))
        return 0

    state = load_state()
    proposal = state.get("proposal")
    if not proposal and os.path.exists(PROPOSALS_FILE):
        with open(PROPOSALS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
            proposals = raw.get("proposals", raw) if isinstance(raw, dict) else raw
            idx = proposal_index if proposal_index is not None else 0
            if 0 <= idx < len(proposals):
                proposal = proposals[idx]
    if not proposal:
        logger.error("Could not resolve album proposal for --fix-songs.")
        return 1

    profile = {}
    if os.path.exists(PROFILE_FILE):
        try:
            with open(PROFILE_FILE, "r", encoding="utf-8") as pf:
                profile = json.load(pf)
        except Exception:
            profile = {}

    album_name = proposal.get("album", "Unknown Album")
    album_slug = album_name.lower().replace(" ", "-").replace("_", "-")
    duration = int(state.get("duration") or 220)
    tracklist = state.get("tracklist") or state.get("completed_tracks") or []
    if not tracklist:
        disc_tracks, _, _ = discover_existing_album_production(proposal)
        if disc_tracks:
            tracklist = disc_tracks

    if mode_norm in ("remake_album", "remake_full", "remake_samples", "upgrade_full"):
        if mode_norm == "upgrade_full":
            rev_note = _build_sample_to_full_revision_note(proposal, extra_feedback=payload["feedback"], tracklist=tracklist)
            _apply_revision_to_proposal_brief(proposal, rev_note)
        elif payload["feedback"]:
            _apply_revision_to_proposal_brief(proposal, payload["feedback"])
        target_mode = (
            "full" if mode_norm in ("upgrade_full", "remake_full")
            else ("sample" if mode_norm == "remake_samples" else state.get("mode", "full"))
        )
        target_dur = 220 if target_mode == "full" else 20
        arch_reason = "sample_to_full" if mode_norm == "upgrade_full" else "album_remake"
        arch = _archive_and_clear_album_tracks(album_slug, session_slugs=None, reason=arch_reason)
        if mode_norm == "upgrade_full" or (mode_norm == "remake_full" and str(state.get("mode") or "").lower() == "sample"):
            archive_sample_costs_for_full_upgrade(state)
        state["proposal"] = proposal
        state["mode"] = target_mode
        state["duration"] = target_dur
        if mode_norm == "upgrade_full":
            state["upgraded_from_samples"] = True
        state["tracklist"] = []
        state["completed_tracks"] = []
        state["phase"] = 1
        state["force_fresh_phase1"] = True
        save_state(state)
        print(json.dumps({
            "status": "ok",
            "mode": mode_norm,
            "target_mode": target_mode,
            "duration": target_dur,
            "album": album_name,
            "archived": arch.get("archived_count", 0),
            "archive_dir": arch.get("archive_dir", ""),
        }))
        return 0

    if not tracklist:
        logger.error("No existing tracks found for --fix-songs.")
        return 1

    target_nums = _parse_target_track_nums(payload["targets"], total_tracks=len(tracklist))
    if not target_nums:
        logger.error(f"No valid track numbers parsed from --fix-songs '{target_spec}'")
        return 1

    updated = []
    if mode_norm == "remaster":
        tracklist, updated = phase_2_prepare_remaster_tracks(proposal, tracklist, target_nums, feedback=payload["feedback"], state=state)
    elif mode_norm in ("add_instrument", "add_sample"):
        role = "extra_instrument" if mode_norm == "add_instrument" else "custom_sample"
        tracklist, updated = phase_1_augment_tracks(
            proposal, tracklist, target_nums, role, payload["feedback"], placement=payload["placement"], state=state,
            reuse_existing=bool(payload.get("reuse_existing", False)),
        )
    else:
        for tn in target_nums:
            tracklist = phase_1_redo_single(proposal, profile, tracklist, tn, feedback=payload["feedback"], duration=duration, state=state)
            updated.append(tn)

    if updated:
        phase_2_daw_handoff(proposal, tracklist, mode=state.get("mode", "full"))
        state["tracklist"] = tracklist
        state["completed_tracks"] = tracklist
        state["phase"] = 3
        save_state(state)
        _package_and_share_flacs(tracklist, proposal)

    print(json.dumps({"status": "ok", "mode": mode_norm, "album": album_name, "updated_tracks": updated}))
    return 0


def run_test_mode(proposal_index):
    print(f"--- PIPELINE TEST MODE (Proposal Index: {proposal_index}) ---")
    try:
        with open(PROPOSALS_FILE, 'r') as f:
            raw = json.load(f)
            proposals = raw.get("proposals", raw) if isinstance(raw, dict) else raw
            if proposal_index >= len(proposals):
                print(f"❌ Invalid index {proposal_index}. Only {len(proposals)} proposals available.")
                return
            proposal = proposals[proposal_index]
            print(f"✅ Successfully loaded Proposal [{proposal_index}]: {proposal.get('album')}")
            print(f"   Subgenre: {proposal.get('subgenre')}")
            print(f"   BPM/Key: {proposal.get('bpm')} / {proposal.get('key')}")
            print("--- TEST PASSED: 0-based boundary verified cleanly ---")
    except Exception as e:
        print(f"❌ Test error: {e}")


def main():
    parser = argparse.ArgumentParser(description="VØIDRIDE Album Production Pipeline")
    parser.add_argument("--proposal-index", type=int, default=None, help="0-based index of proposal")
    parser.add_argument("--mode", default="full", choices=["full", "sample"])
    parser.add_argument("--duration", type=int, default=None)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--force", action="store_true", help="Force acquire lock by terminating any existing pipeline")
    parser.add_argument("--redo-tracks", default=None, help="Comma-separated 1-based track numbers to redo immediately (e.g. '1,5')")
    parser.add_argument("--redo-feedback", default=None, help="Feedback direction to apply when redoing tracks")
    parser.add_argument("--fix-songs", default=None, help="Unified safe song update target ('album', 'all', '2', or '1,3,5') without killing an active pipeline")
    parser.add_argument(
        "--fix-mode",
        default="redo",
        choices=["redo", "remake_album", "remake_full", "remake_samples", "upgrade_full", "add_instrument", "add_sample", "remaster"],
        help="Action mode for --fix-songs (supports sample-to-full upgrade_full & remake_full)",
    )
    parser.add_argument("--fix-feedback", default="", help="Musical direction, mix tweak, or instrument/sample description for --fix-songs")
    parser.add_argument("--fix-placement", default="", help="Optional section placement for add_instrument/add_sample (e.g. breakdown_drop2, turnarounds)")
    parser.add_argument("--fix-reuse-existing", action="store_true", help="Reuse already-generated augmented stems on disk instead of regenerating on Venice")
    parser.add_argument("--redo-cover", default=None, help="Safely regenerate cover art ('album', 'all', or 1-based track numbers like '3' or '2,4') without killing active pipeline")
    parser.add_argument("--redo-cover-feedback", default=None, help="Visual direction to apply with --redo-cover")
    parser.add_argument("--publish-status", action="store_true", help="Publish/refresh the pinned live Telegram phase & ETA card from current state")
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()

    if args.publish_status:
        st = load_state()
        prop = st.get("proposal") or {}
        if not prop:
            print(json.dumps({"status": "idle", "message": "No active pipeline_state.json"}))
            sys.exit(0)
        tl = st.get("tracklist") or st.get("completed_tracks") or []
        ph = int(st.get("phase") or 1)
        is_wait = ph in (3,) or (ph == 6 and bool(st.get("phase_6_package_sent")))
        dash = LiveStatusDashboard(
            album_name=prop.get("album", "Unknown Album"),
            mode=st.get("mode", "full"),
            duration=int(st.get("duration") or 220),
            subgenre=prop.get("subgenre", ""),
            total_tracks=max(1, len(prop.get("tracks") or tl or [1, 2, 3, 4, 5])),
            state=st,
        )
        _pub_brk = compute_live_cost_breakdown(st)
        dash.live_cost = _pub_brk["full_cost"]
        dash.sample_cost = _pub_brk["sample_cost"]
        dash.set_phase(ph, waiting_review=is_wait, items_done=len(tl) if ph in (1, 2) else 0, force_new_card=True)
        print(json.dumps({"status": "ok", "album": dash.album_name, "phase": ph, "message_id": dash.message_id}))
        sys.exit(0)

    if args.redo_cover is not None:
        rc = run_redo_cover_cli(args.proposal_index, args.redo_cover, feedback=args.redo_cover_feedback or "")
        sys.exit(rc)

    if args.fix_songs is not None:
        rc = run_fix_songs_cli(
            args.proposal_index,
            args.fix_songs,
            fix_mode=args.fix_mode,
            feedback=args.fix_feedback or args.redo_feedback or "",
            placement=args.fix_placement or "",
            reuse_existing=bool(args.fix_reuse_existing),
        )
        sys.exit(rc)

    if args.proposal_index is None:
        args.proposal_index = 0

    if args.test:
        run_test_mode(args.proposal_index)
        return

    clear_flags()
    state = load_state()
    mode = args.mode
    duration = args.duration if args.duration else (20 if mode == "sample" else 220)

    if args.resume and state.get("proposal"):
        proposal = state["proposal"]
        mode = state.get("mode", mode)
        duration = state.get("duration", duration)
        profile = {}
        if os.path.exists(PROFILE_FILE):
            try:
                with open(PROFILE_FILE) as pf:
                    profile = json.load(pf)
            except Exception: pass
        current_phase = state.get("phase", 1)
        tracklist = state.get("completed_tracks") or state.get("tracklist") or []
    else:
        # Starting a new album production — force lock acquisition and create clean fresh state
        args.force = True
        if not os.path.exists(PROPOSALS_FILE):
            logger.error(f"Proposals file not found: {PROPOSALS_FILE}")
            sys.exit(1)
        with open(PROPOSALS_FILE, 'r') as f:
            raw = json.load(f)
            proposals = raw.get("proposals", raw) if isinstance(raw, dict) else raw
            if args.proposal_index >= len(proposals):
                logger.error(f"Proposal index {args.proposal_index} out of range (count: {len(proposals)})")
                send_message(f"❌ Error: Proposal index {args.proposal_index} out of range.")
                sys.exit(1)
            proposal = proposals[args.proposal_index]

        profile = {}
        if os.path.exists(PROFILE_FILE):
            try:
                with open(PROFILE_FILE) as pf:
                    profile = json.load(pf)
            except Exception: pass

        state = {
            "proposal": proposal,
            "mode": mode,
            "duration": duration,
            "phase": 1,
            "completed_tracks": [],
            "tracklist": [],
            "costs": {}
        }
        current_phase = 1
        tracklist = []
        if os.path.exists("/tmp/completed_tracks.json"):
            try: os.remove("/tmp/completed_tracks.json")
            except Exception: pass

    state["mode"] = mode
    state["duration"] = duration
    state["proposal"] = proposal

    redo_track, redo_feedback = None, None

    # ── Published Album Guard ──
    # If the album is already published on SoundCloud or in releases/, abort immediately,
    # clean up stale pipeline state, and do NOT send any messages or audio to Telegram.
    album_name = proposal.get("album", "")
    album_slug = album_name.lower().replace(" ", "-").replace("_", "-")
    release_candidates = [
        f"/opt/data/music/releases/{album_slug}/release.json",
        f"D:/music/releases/{album_slug}/release.json",
        f"/opt/data/music/albums/{album_slug}/release.json",
        f"D:/music/albums/{album_slug}/release.json"
    ]
    is_already_published = False
    for rpath in release_candidates:
        if os.path.exists(rpath):
            try:
                with open(rpath, "r", encoding="utf-8") as rf:
                    rj = json.load(rf)
                if rj.get("status") == "published" or rj.get("soundcloud", {}).get("track_ids"):
                    is_already_published = True
                    break
            except Exception:
                pass

    if is_already_published:
        logger.info(f"Album '{album_name}' is already published on SoundCloud ({album_slug}). Cleaning up stale pipeline state and exiting cleanly.")
        if os.path.exists(STATE_FILE):
            try:
                os.remove(STATE_FILE)
            except Exception:
                pass
        for st_f in ["/opt/data/music/pipeline_state.json", "D:/music/pipeline_state.json"]:
            if os.path.exists(st_f):
                try:
                    os.remove(st_f)
                except Exception:
                    pass
        clear_flags()
        sys.exit(0)

    acquire_lock(force=args.force)
    init_cost_tracker(state)

    # Auto-discover existing completed masters and artwork on disk only if state tracklist is incomplete
    # and we are NOT launching a forced fresh full-album remake!
    if not state.get("force_fresh_phase1") and not (args.resume and len(tracklist) >= 5):
        disc_tracks, disc_phase, disc_art = discover_existing_album_production(proposal)
        if len(disc_tracks) >= 5:
            logger.info(f"Auto-discovery found {len(disc_tracks)} completed masters on disk for {proposal.get('album')}.")
            tracklist = disc_tracks
            state["completed_tracks"] = disc_tracks
            state["tracklist"] = disc_tracks
            if not (args.resume and state.get("phase")):
                current_phase = disc_phase
                state["phase"] = disc_phase
            else:
                current_phase = state.get("phase")
            logger.info(f"Pipeline phase set to [{current_phase}/6]")
            save_state(state)

    # Live pinned Telegram status card + adaptive phase ETA tracker
    dashboard = LiveStatusDashboard(
        album_name=proposal.get("album", "Unknown Album"),
        mode=mode,
        duration=duration,
        subgenre=proposal.get("subgenre", ""),
        total_tracks=max(1, len(proposal.get("tracks") or tracklist or [1, 2, 3, 4, 5])),
        state=state,
    )
    _cost_brk = compute_live_cost_breakdown(state)
    dashboard.live_cost = _cost_brk["full_cost"]
    dashboard.sample_cost = _cost_brk["sample_cost"]

    # Immediate CLI multi-track redo before entering main loop
    if args.redo_tracks and tracklist:
        redo_nums = [int(x.strip()) for x in str(args.redo_tracks).split(",") if x.strip().isdigit()]
        if redo_nums:
            for rn in redo_nums:
                tracklist = phase_1_redo_single(
                    proposal, profile, tracklist, rn,
                    feedback=args.redo_feedback, duration=duration, dashboard=dashboard, state=state
                )
                state["tracklist"] = tracklist
                state["completed_tracks"] = tracklist
                save_state(state)
            current_phase = 2 if mode != "sample" else 3
            state["phase"] = current_phase
            save_state(state)

    force_fresh_phase1 = bool(state.get("force_fresh_phase1"))
    force_daw_remaster = False
    last_updated_tracks = None

    try:
        while True:
            try:
                # Phase 1: Music Production
                if current_phase <= 1:
                    state["phase"] = 1
                    save_state(state)
                    tracklist = phase_1_produce(
                        proposal, profile, redo_track, redo_feedback,
                        mode=mode, duration=duration, dashboard=dashboard, state=state,
                        force_fresh=force_fresh_phase1,
                    )
                    force_fresh_phase1 = False
                    state["force_fresh_phase1"] = False
                    state["tracklist"] = tracklist
                    state["phase"] = 2
                    save_state(state)
                    current_phase = 2
                    last_updated_tracks = None

                # Phase 2: DAW Mastering (bypassed on initial sample preview pass, but ALWAYS runs on explicit remaster/layer tweaks!)
                if current_phase == 2:
                    if mode == "sample" and not force_daw_remaster:
                        logger.info("Sample preview mode: bypassing initial DAW mastering.")
                        current_phase = 3
                    else:
                        phase_2_daw_handoff(proposal, tracklist, mode=mode, dashboard=dashboard)
                        force_daw_remaster = False
                        state["tracklist"] = tracklist
                        state["phase"] = 3
                        save_state(state)
                        current_phase = 3

                # Phase 3: Song Review
                if current_phase == 3:
                    decision, payload = phase_3_song_review(
                        tracklist, proposal=proposal, dashboard=dashboard, updated_tracks=last_updated_tracks, mode=mode
                    )
                    last_updated_tracks = None
                    if decision in ("reject", "remake_album", "remake_full", "remake_samples", "upgrade_full"):
                        fb_text = str(payload or "").strip()
                        target_mode = (
                            "full" if decision in ("upgrade_full", "remake_full")
                            else ("sample" if decision == "remake_samples" else mode)
                        )
                        target_duration = 220 if target_mode == "full" else 20

                        # Check live buffered Venice credits BEFORE clearing old masters!
                        b_remake = evaluate_venice_budget(
                            remaining_tracks=len(proposal.get("tracks") or tracklist or [1, 2, 3, 4, 5]),
                            mode=target_mode,
                            include_covers=(target_mode == "full"),
                            album_name=proposal.get("album", album_name),
                        )
                        if b_remake.get("ok") and not b_remake.get("can_complete_tracks"):
                            action_lbl = "Full Album Production" if target_mode == "full" else "Sample Album Remake"
                            send_message(
                                f"⚠️ <b>Insufficient Venice Credits for {action_lbl}</b>\n"
                                f"• Available: <b>${b_remake['total_usd']:.2f} USD</b> vs ~<b>${b_remake['total_needed_cost']:.2f} USD</b> "
                                f"(incl. +${b_remake.get('optional_layers_buffer', 0.63):.2f} optional layers + covers; shortfall <b>${b_remake['shortfall_total']:.2f} USD</b>).\n"
                                f"Current tracks were <b>NOT</b> cleared. Top up credits or use <b>🎛️ Update All Songs</b> (mix tweak $0 / add layer +$0.10–$0.95)."
                            )
                            continue

                        if decision == "upgrade_full":
                            consolidated_rev = _build_sample_to_full_revision_note(
                                proposal, extra_feedback=fb_text, tracklist=tracklist
                            )
                            _apply_revision_to_proposal_brief(proposal, consolidated_rev)
                            arch_reason = "sample_to_full"
                            banner_hdr = f"🚀 <b>Producing Full Versions: {html.escape(proposal.get('album', album_name))}</b>"
                            dir_preview = consolidated_rev[:400]
                        else:
                            if fb_text:
                                _apply_revision_to_proposal_brief(proposal, fb_text)
                            arch_reason = "album_remake"
                            length_tag = "Full Album (~3m40s + ~4m closer)" if target_mode == "full" else "Fresh 20s Samples"
                            banner_hdr = f"🔁 <b>Reproducing Whole Album ({length_tag}): {html.escape(proposal.get('album', album_name))}</b>"
                            dir_preview = fb_text[:400] or "Fresh cohesive VØIDRIDE take"

                        arch = _archive_and_clear_album_tracks(album_slug, session_slugs=None, reason=arch_reason)
                        arch_note = (
                            f"\n📦 Prior take safely archived ({arch['archived_count']} files → <code>{html.escape(arch['archive_dir'])}</code>)."
                            if arch.get("archive_dir") else ""
                        )
                        send_message(
                            f"{banner_hdr}\n"
                            f"• Direction: <i>{html.escape(dir_preview)}</i>"
                            f"{arch_note}\n"
                            f"🚀 Starting fresh cohesive Phase 1 generation for all 5 tracks ({target_mode} mode) now..."
                        )
                        prior_mode = str(state.get("mode") or mode or "").lower()
                        if decision == "upgrade_full" or (decision == "remake_full" and prior_mode == "sample"):
                            archived_sample_spend = archive_sample_costs_for_full_upgrade(state)
                            if dashboard:
                                dashboard.sample_cost = archived_sample_spend
                                dashboard.live_cost = 0.0
                        mode = target_mode
                        duration = target_duration
                        if dashboard:
                            dashboard.mode = target_mode
                            dashboard.duration = target_duration
                        tracklist = []
                        state["proposal"] = proposal
                        state["mode"] = target_mode
                        state["duration"] = target_duration
                        if decision == "upgrade_full":
                            state["upgraded_from_samples"] = True
                        state["completed_tracks"] = []
                        state["tracklist"] = []
                        state["phase"] = 1
                        state["force_fresh_phase1"] = True
                        force_fresh_phase1 = True
                        force_daw_remaster = False
                        save_state(state)
                        current_phase = 1
                        continue
                    elif decision in ("redo_track", "redo"):
                        if isinstance(payload, dict):
                            targets = payload.get("targets") or []
                            fb = payload.get("feedback", "")
                        else:
                            t_num, fb = payload
                            targets = [t_num]
                        if mode == "sample":
                            _record_sample_adjustment(proposal, "redo", targets, fb)
                        if targets:
                            dashboard.set_phase(
                                1,
                                detail=f"Redoing Track(s) {', '.join(str(x) for x in targets)}...",
                                items_total=len(targets),
                                items_done=0,
                                sub_action="redo",
                                sub_action_label=f"Track Redo ({len(targets)})",
                                force_new_card=True,
                            )
                        for tn in targets:
                            tracklist = phase_1_redo_single(
                                proposal, profile, tracklist, tn, fb,
                                duration=duration, dashboard=dashboard, state=state
                            )
                            state["tracklist"] = tracklist
                            state["completed_tracks"] = tracklist
                            state["proposal"] = proposal
                            save_state(state)
                        last_updated_tracks = list(targets)
                        current_phase = 2 if mode != "sample" else 3
                        continue
                    elif decision in ("add_instrument", "add_sample"):
                        targets = payload.get("targets") or list(range(1, len(tracklist) + 1))
                        fb = payload.get("feedback", "")
                        pl = payload.get("placement", "")
                        reuse_ex = bool(payload.get("reuse_existing", False))
                        if mode == "sample":
                            _record_sample_adjustment(proposal, decision, targets, fb, placement=pl)
                        role = "extra_instrument" if decision == "add_instrument" else "custom_sample"
                        tracklist, upd = phase_1_augment_tracks(
                            proposal, tracklist, targets, role, fb,
                            placement=pl, dashboard=dashboard, state=state,
                            reuse_existing=reuse_ex,
                        )
                        state["tracklist"] = tracklist
                        state["completed_tracks"] = tracklist
                        state["proposal"] = proposal
                        save_state(state)
                        if upd:
                            last_updated_tracks = upd
                            force_daw_remaster = True
                            current_phase = 2
                        continue
                    elif decision == "remaster":
                        targets = payload.get("targets") or list(range(1, len(tracklist) + 1))
                        fb = payload.get("feedback", "")
                        if mode == "sample":
                            _record_sample_adjustment(proposal, "remaster", targets, fb)
                        tracklist, upd = phase_2_prepare_remaster_tracks(
                            proposal, tracklist, targets, feedback=fb, state=state
                        )
                        if upd:
                            state["proposal"] = proposal
                            save_state(state)
                            dashboard.set_phase(
                                2,
                                detail=f"Quick Re-Master ($0) on Track(s) {', '.join(str(x) for x in upd)}...",
                                items_total=len(upd),
                                items_done=0,
                                sub_action="remaster",
                                sub_action_label=f"Quick Re-Master ({len(upd)})",
                                force_new_card=True,
                            )
                            last_updated_tracks = upd
                            force_daw_remaster = True
                            current_phase = 2
                        continue
                    elif decision == "approved":
                        send_message("✅ All songs approved! Moving to album cover art.")
                        state["phase"] = 4
                        save_state(state)
                        current_phase = 4

                # Phase 4: Album Cover Art
                if current_phase == 4:
                    art_decision = phase_4_album_cover(proposal, tracklist, state=state, dashboard=dashboard)
                    if art_decision == "approved":
                        state["phase"] = 5
                        save_state(state)
                        current_phase = 5
                    else:
                        continue

                # Phase 5: Track Cover Art
                if current_phase == 5:
                    covers_decision = phase_5_track_covers(proposal, tracklist, state=state, dashboard=dashboard)
                    if covers_decision == "approved":
                        state["phase"] = 6
                        save_state(state)
                        current_phase = 6
                    else:
                        continue

                # Phase 6: Final Review & Publishing Gate
                if current_phase == 6:
                    final_decision = phase_6_final_review(proposal, tracklist=tracklist, state=state, dashboard=dashboard)
                    if final_decision == "edit_songs":
                        send_message("🎵 <b>Returning to Phase 3: Song Review...</b>")
                        state["phase"] = 3
                        save_state(state)
                        current_phase = 3
                        continue
                    elif final_decision == "edit_album":
                        send_message("🎨 <b>Returning to Phase 4: Album Cover Art...</b>")
                        state["phase"] = 4
                        save_state(state)
                        current_phase = 4
                        continue
                    elif final_decision == "edit_covers":
                        send_message("🖼️ <b>Returning to Phase 5: Track Cover Art...</b>")
                        state["phase"] = 5
                        save_state(state)
                        current_phase = 5
                        continue
                    else:  # "published" or "cancelled"
                        dashboard.mark_complete(
                            detail="Published to SoundCloud!" if final_decision == "published" else "Finalized locally (kept on hold)"
                        )
                        cost_summary = format_cost_summary(state, proposal.get('album', 'Release'), proposal=proposal, tracklist=tracklist)
                        send_message(cost_summary)
                        if os.path.exists(STATE_FILE):
                            try: os.remove(STATE_FILE)
                            except Exception: pass
                        break
            except Exception as e:
                import traceback
                tb_str = traceback.format_exc()
                tb_frames = traceback.extract_tb(e.__traceback__)
                loc_str = ""
                if tb_frames:
                    last_f = tb_frames[-1]
                    loc_str = f" ({os.path.basename(last_f.filename)}:{last_f.lineno} in {last_f.name})"
                logger.error(f"Unhandled exception in pipeline phase {current_phase}: {e}\n{tb_str}")
                if logger_hub:
                    logger_hub.log_failure("UNHANDLED_EXCEPTION", f"{type(e).__name__}: {e}{loc_str}", traceback_str=tb_str, album=proposal.get('album', 'Unknown'), phase=current_phase)
                send_pipeline_error_card(
                    album_name=proposal.get('album', 'Unknown Album'),
                    phase_num=current_phase,
                    phase_name=dashboard.phase_names.get(current_phase, f"Phase {current_phase}"),
                    diag={
                        "category": "UNHANDLED_EXCEPTION",
                        "root_line": f"{type(e).__name__}: {e}{loc_str}",
                        "hint": "Unexpected Python exception in pipeline orchestrator. State saved for resume — tap Retry Now after fixing or to re-attempt.",
                    },
                    include_buttons=True,
                )
                recover_action = None
                while True:
                    flag, content = poll_flags(timeout_hours=6)
                    if flag in ("error:retry", "error_retry"):
                        if dashboard:
                            dashboard.clear_error()
                        recover_action = "retry"
                        break
                    elif flag in ("error:skip", "error_skip"):
                        if dashboard:
                            dashboard.clear_error()
                        recover_action = "skip"
                        break
                    elif flag in ("error:log", "error_log"):
                        send_message(f"📋 <b>Full Traceback ({html.escape(proposal.get('album', 'Album'))}):</b>\n<pre>{html.escape(tb_str[-1500:])}</pre>")
                        continue
                    elif flag in ("error:abort", "error_abort") or flag is None:
                        logger.info("Pipeline aborted or timed out at unhandled exception gate.")
                        recover_action = "abort"
                        break
                if recover_action == "retry":
                    continue
                elif recover_action == "skip" and current_phase < 6:
                    current_phase += 1
                    state["phase"] = current_phase
                    save_state(state)
                    continue
                else:
                    break
    finally:
        release_lock()
        clear_flags()

    logger.info("Pipeline execution complete.")


if __name__ == "__main__":
    main()
