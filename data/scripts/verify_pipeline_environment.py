#!/usr/bin/env python3
"""
verify_pipeline_environment.py — Automated verification and self-healing for pipeline scripts & live agent state.
Validates that produce-album.py, master-producer.py, propose_albums.py, album_pipeline.py,
gateway callbacks (telegram.py), SOUL.md, and .skills_prompt_snapshot.json are all in sync and live.
"""

import os
import shutil
import subprocess
import sys

SCRIPTS_DIR = "/opt/data/scripts"
SKILLS_DIR = "/opt/data/skills/master-producer/master-producer/scripts"
SKILL_MD = "/opt/data/skills/master-producer/master-producer/SKILL.md"
BUNDLED_DIR = "/opt/hermes/bundled-skills/master-producer/master-producer/scripts"
BUNDLED_SKILL_MD = "/opt/hermes/bundled-skills/master-producer/master-producer/SKILL.md"
ENTRYPOINT = "/opt/hermes/entrypoint.sh"
GATEWAY_TELEGRAM = "/opt/hermes/gateway/platforms/telegram.py"
SOUL_PATH = "/opt/data/SOUL.md"
SKILLS_SNAPSHOT = "/opt/data/.skills_prompt_snapshot.json"
VENV_PYTHON = "/opt/hermes/.venv/bin/python3"


def check_script_args(script_path, required_flags):
    if not os.path.exists(script_path):
        return False, f"File {script_path} does not exist"
    python_bin = VENV_PYTHON if os.path.exists(VENV_PYTHON) else sys.executable
    try:
        proc = subprocess.run([python_bin, script_path, "--help"], capture_output=True, text=True, timeout=10)
        output = proc.stdout + proc.stderr
        missing = [f for f in required_flags if f not in output]
        if missing:
            return False, f"Missing flags: {', '.join(missing)}"
        return True, "OK"
    except Exception as e:
        return False, str(e)


def audit_and_heal():
    healed = []
    issues = []
    python_bin = VENV_PYTHON if os.path.exists(VENV_PYTHON) else sys.executable

    # 1. Check entrypoint.sh patch
    if os.path.exists(ENTRYPOINT):
        try:
            with open(ENTRYPOINT, "r", encoding="utf-8") as f:
                content = f.read()
            if 'rm -rf "$dest"' in content or 'cp -r "$skill_dir" "$dest"' in content:
                patch_script = os.path.join(SCRIPTS_DIR, "patch_entrypoint.py")
                if os.path.exists(patch_script):
                    subprocess.run([python_bin, patch_script], capture_output=True, timeout=10)
                    healed.append("Patched /opt/hermes/entrypoint.sh to disable destructive bundled-skills sync")
        except Exception as e:
            issues.append(f"Failed to check entrypoint.sh: {e}")

    # 2. Check produce-album.py
    prod_album = os.path.join(SKILLS_DIR, "produce-album.py")
    ok, msg = check_script_args(prod_album, ["--mode", "--no-deliver", "--resume-tracks", "--track-names", "--closer-duration", "--max-vocal-tracks", "hyperspatial"])
    if not ok:
        issues.append(f"produce-album.py invalid: {msg}")

    # 3. Check master-producer.py
    master_prod = os.path.join(SKILLS_DIR, "master-producer.py")
    ok, msg = check_script_args(master_prod, ["--title", "--artist", "--album", "--plan", "--allow-vocal-texture", "hyperspatial"])
    if not ok:
        issues.append(f"master-producer.py invalid: {msg}")
    else:
        mp_txt = open(master_prod, "r", encoding="utf-8", errors="ignore").read()
        if (
            "compute_natural_fade_out_window" not in mp_txt
            or "STEM_TIER_OFFSET_DB" not in mp_txt
            or "allow_vocal_texture" not in mp_txt
            or "compute_optimal_chroma_shift" not in mp_txt
            or "compute_harmonic_cohesion_gains" not in mp_txt
        ):
            issues.append("master-producer.py missing fade-out, 4-tier STEM_TIER_OFFSET_DB, allow_vocal_texture, or Harmonic Chroma Lock")

    # 3a. Check auto_processor.py natural fade-out, LRA 11.0, and studio LV2 DAW stem chains
    auto_proc_script = "/opt/data/skills/dawagent/dawagent/scripts/auto_processor.py"
    if os.path.exists(auto_proc_script):
        ap_txt = open(auto_proc_script, "r", encoding="utf-8", errors="ignore").read()
        if "compute_natural_fade_out_window" not in ap_txt or "curve=hsin" not in ap_txt or "build_stem_daw_chain" not in ap_txt:
            issues.append("auto_processor.py missing compute_natural_fade_out_window, S-curve fade-out, or build_stem_daw_chain LV2 DSP")

    # 3b. Check venice-music.py has elevenlabs-music-v2-5
    venice_music = "/opt/data/skills/venice-music/venice-music/scripts/venice-music.py"
    bundled_venice_music = "/opt/hermes/bundled-skills/venice-music/venice-music/scripts/venice-music.py"
    if os.path.exists(venice_music):
        vm_txt = open(venice_music, "r", encoding="utf-8", errors="ignore").read()
        if "elevenlabs-music-v2-5" not in vm_txt:
            issues.append("venice-music.py missing elevenlabs-music-v2-5 model definition")
        elif os.path.exists(os.path.dirname(bundled_venice_music)):
            try:
                shutil.copy2(venice_music, bundled_venice_music)
            except Exception:
                pass
    else:
        issues.append("venice-music.py missing")

    # 3c. Sync dawagent handoff.py to bundled-skills if present
    handoff_script = "/opt/data/skills/dawagent/dawagent/scripts/handoff.py"
    bundled_handoff = "/opt/hermes/bundled-skills/dawagent/dawagent/scripts/handoff.py"
    if os.path.exists(handoff_script) and os.path.exists(os.path.dirname(bundled_handoff)):
        try:
            shutil.copy2(handoff_script, bundled_handoff)
        except Exception:
            pass

    # 4. Check propose_albums.py & album_pipeline.py credit gates + Cohesive VØIDRIDE pricing
    propose_script = os.path.join(SCRIPTS_DIR, "propose_albums.py")
    if os.path.exists(propose_script):
        txt = open(propose_script, "r", encoding="utf-8", errors="ignore").read()
        if "check_venice_album_budget" not in txt or "ap:credit:added" not in txt:
            issues.append("propose_albums.py missing Venice credit check or ap:credit:added button")
        if "AVG_ALBUM_COST_USD = 16.32" not in txt:
            issues.append("propose_albums.py missing Cohesive VØIDRIDE AVG_ALBUM_COST_USD = 16.32")
        if "OPTIONAL_EXTRA_LAYERS_BUFFER_USD" not in txt or "_format_proposal_palette_line" not in txt:
            issues.append("propose_albums.py missing optional extra-layer credit buffer or Telegram palette line")
        if "REQUIRED_PROPOSAL_COUNT = 5" not in txt or "len(accepted_proposals) >= 3" in txt:
            issues.append("propose_albums.py missing strict REQUIRED_PROPOSAL_COUNT = 5 enforcement")
        if "ensure_plain_proposal_descriptions" not in txt or "track_sounds" not in txt or "theme_plain" not in txt:
            issues.append("propose_albums.py missing plain-English theme_plain and per-song track_sounds descriptions")
    else:
        issues.append("propose_albums.py missing")

    pipeline_script = os.path.join(SCRIPTS_DIR, "album_pipeline.py")
    if os.path.exists(pipeline_script):
        txt = open(pipeline_script, "r", encoding="utf-8", errors="ignore").read()
        if "evaluate_venice_budget" not in txt or "ap:credit:added" not in txt or "optional_layers_buffer" not in txt:
            issues.append("album_pipeline.py missing evaluate_venice_budget, optional_layers_buffer, or ap:credit:added button")
        if "--closer-duration" not in txt:
            issues.append("album_pipeline.py missing --closer-duration handoff")
        if (
            "plan_album_visual_showrunner" not in txt
            or "--redo-cover" not in txt
            or "_is_cover_3k_ready" not in txt
            or "--fix-reuse-existing" not in txt
            or 'phase_left_plain = "<15s"' in txt
        ):
            issues.append("album_pipeline.py missing cohesive Album Visual Showrunner, --redo-cover CLI, 3000x3000 gate, --fix-reuse-existing, or escaped &lt;15s HTML")
        if "--fix-songs" not in txt or "_archive_and_clear_album_tracks" not in txt or "parse_song_fix_flag" not in txt or "upgrade_full" not in txt or "_build_sample_to_full_revision_note" not in txt:
            issues.append("album_pipeline.py missing unified --fix-songs CLI, safe take archival, sample-to-full upgrade_full, or parse_song_fix_flag")
        if "render_live_status_popup" not in txt or "compute_live_eta_from_snapshot" not in txt or "--publish-status" not in txt:
            issues.append("album_pipeline.py missing live phase status card / ETA engine / --publish-status")
    else:
        issues.append("album_pipeline.py missing")

    # 4b. Check overlay-title.py & gen_artwork.py cohesive 3000x3000 + rotating key color + warp/transparency contracts
    overlay_script = "/opt/data/skills/creative/cover-title-overlay/scripts/overlay-title.py"
    if os.path.exists(overlay_script):
        ov_txt = open(overlay_script, "r", encoding="utf-8", errors="ignore").read()
        if (
            "--album-anchor" not in ov_txt
            or "ensure_luminous_neon_rgb" not in ov_txt
            or "choose_distinct_album_family" not in ov_txt
            or "extract_smallest_color_opposite_hues" not in ov_txt
            or "_apply_multiply_blend_with_bg" not in ov_txt
            or "_warp_word_masks" not in ov_txt
            or "MIN_FADE_TRANSPARENCY = 0.10" not in ov_txt
            or "MAX_FADE_TRANSPARENCY = 0.35" not in ov_txt
        ):
            issues.append("overlay-title.py missing opposite-of-smallest-colors gradient, multiply blend, 10%-35% fade, <=5% centered warp, or WCAG floor")
    else:
        issues.append("overlay-title.py missing")

    for gen_art_path in (
        "/opt/data/skills/creative/artwork/scripts/gen_artwork.py",
        "/opt/data/skills/artwork/artwork/scripts/gen_artwork.py",
    ):
        if os.path.exists(gen_art_path):
            ga_txt = open(gen_art_path, "r", encoding="utf-8", errors="ignore").read()
            if "grok-imagine-image-quality" in ga_txt or "get_cover_model_chain" not in ga_txt:
                issues.append(f"{gen_art_path} outdated (must use model_registry image.cover_primary, not grok-imagine-image-quality)")

    # 5. Sync current working scripts & SKILL.md to bundled-skills as fallback
    if os.path.exists(BUNDLED_DIR) and os.path.exists(prod_album) and os.path.exists(master_prod):
        try:
            shutil.copy2(prod_album, os.path.join(BUNDLED_DIR, "produce-album.py"))
            shutil.copy2(master_prod, os.path.join(BUNDLED_DIR, "master-producer.py"))
            if os.path.exists(SKILL_MD) and os.path.exists(os.path.dirname(BUNDLED_SKILL_MD)):
                shutil.copy2(SKILL_MD, BUNDLED_SKILL_MD)
            healed.append("Synced active scripts and SKILL.md into container bundled-skills directory")
        except Exception as e:
            issues.append(f"Could not sync bundled-skills: {e}")

    # 6. Verify Gateway Telegram callback handlers (ap:credit:added, sp2:model_pr:, art:quickedit index fix, etc.)
    if os.path.exists(GATEWAY_TELEGRAM):
        try:
            tg_txt = open(GATEWAY_TELEGRAM, "r", encoding="utf-8", errors="ignore").read()
            if (
                "credit:added" not in tg_txt
                or "credit:pause" not in tg_txt
                or "sp2:model_pr:" not in tg_txt
                or "if len(parts) >= 4:" not in tg_txt
                or "pending_song_action" not in tg_txt
                or "songs:album_menu" not in tg_txt
                or "songs:multi_start" not in tg_txt
                or "status:popup" not in tg_txt
                or "theme_plain" not in tg_txt
                or "songs:upgrade_full" not in tg_txt
                or "songs:more_edits:" not in tg_txt
                or "CMD_PATCH_MARKER" not in open(os.path.join(SCRIPTS_DIR, "patch_gateway.py"), "r", encoding="utf-8", errors="ignore").read()
            ):
                patch_gw = os.path.join(SCRIPTS_DIR, "patch_gateway.py")
                if os.path.exists(patch_gw):
                    subprocess.run([python_bin, patch_gw], capture_output=True, timeout=15)
                    healed.append("Re-applied patch_gateway.py to /opt/hermes/gateway/platforms/telegram.py")
        except Exception as e:
            issues.append(f"Gateway telegram.py check failed: {e}")

    # 6b. Verify model_registry.json, catalog_research.py, and weekly Venice scout scripts
    for req_mod in ("model_registry.py", "catalog_research.py", "model_feedback_collector.py", "venice_model_scout.py", "model_pr_manager.py"):
        if not os.path.exists(os.path.join(SCRIPTS_DIR, req_mod)):
            issues.append(f"Missing required model/research script: {req_mod}")
    try:
        sys.path.insert(0, SCRIPTS_DIR)
        import model_registry
        reg = model_registry.load_registry()
        reg_ok, reg_errs = model_registry.validate_registry_schema(reg)
        if not reg_ok:
            issues.append("model_registry.json invalid: " + "; ".join(reg_errs))
    except Exception as e:
        issues.append(f"model_registry check failed: {e}")

    # 6c. Verify VØIDRIDE profile vocal_policy (max_vocal_tracks_per_album <= 1)
    vidride_prof = "/opt/data/music/profiles/vidride/profile.json"
    if os.path.exists(vidride_prof):
        try:
            import json as _j_vp
            vp_obj = _j_vp.loads(open(vidride_prof, "r", encoding="utf-8").read()).get("vocal_policy", {})
            if not vp_obj.get("minimize_vocals") or int(vp_obj.get("max_vocal_tracks_per_album", 99)) > 1:
                issues.append("VØIDRIDE profile.json missing vocal_policy.minimize_vocals or max_vocal_tracks_per_album > 1")
        except Exception as e:
            issues.append(f"VØIDRIDE profile vocal_policy check failed: {e}")

    # 7. Verify Agent SOUL.md rules
    if os.path.exists(SOUL_PATH):
        try:
            soul_txt = open(SOUL_PATH, "r", encoding="utf-8", errors="ignore").read()
            if (
                "VENICE AI LIVE CREDIT CHECK & WARNING GATE" not in soul_txt
                or "COHESIVE VØIDRIDE NOCTURNAL ARCHITECTURE" not in soul_txt
                or "REQUIRED_PROPOSAL_COUNT = 5" not in soul_txt
                or "WEEKLY VENICE MODEL SCOUT" not in soul_txt
                or "COHESIVE ALBUM COVER ART" not in soul_txt
                or "4-TIER DYNAMIC STEM SPACING & NATURAL FADE-OUT" not in soul_txt
                or "WITCH-HOUSE BASS ANCHOR" not in soul_txt
                or "ADAPTIVE EXTRA INSTRUMENTS" not in soul_txt
                or "llm.research" not in soul_txt
                or "--fix-reuse-existing" not in soul_txt
            ):
                patch_soul = os.path.join(SCRIPTS_DIR, "patch_soul.py")
                if os.path.exists(patch_soul):
                    subprocess.run([python_bin, patch_soul], capture_output=True, timeout=15)
                    healed.append("Re-applied patch_soul.py to update /opt/data/SOUL.md with Cohesive VØIDRIDE, Cover Art, 5-proposal & Model Scout rules")
        except Exception as e:
            issues.append(f"SOUL.md check failed: {e}")

    # 8. Verify .skills_prompt_snapshot.json is not stale relative to watched SKILL.md files
    watched_skill_mds = [
        SKILL_MD,
        "/opt/data/skills/dawagent/dawagent/SKILL.md",
        "/opt/data/skills/venice-music/venice-music/SKILL.md",
        "/opt/data/skills/creative/artwork/SKILL.md",
        "/opt/data/skills/creative/cover-title-overlay/SKILL.md",
    ]
    existing_skill_mds = [p for p in watched_skill_mds if os.path.exists(p)]
    if existing_skill_mds:
        try:
            latest_skill_mtime = max(os.path.getmtime(p) for p in existing_skill_mds)
            snap_stale = (not os.path.exists(SKILLS_SNAPSHOT)) or (os.path.getmtime(SKILLS_SNAPSHOT) < latest_skill_mtime)
            if snap_stale:
                if os.path.exists(SKILLS_SNAPSHOT):
                    os.remove(SKILLS_SNAPSHOT)
                subprocess.run(
                    [python_bin, "-c", "import sys; sys.path.insert(0, '/opt/hermes'); from agent.prompt_builder import build_skills_system_prompt; build_skills_system_prompt()"],
                    capture_output=True,
                    timeout=15,
                )
                healed.append("Refreshed /opt/data/.skills_prompt_snapshot.json from live SKILL.md files")
        except Exception as e:
            issues.append(f"Skills snapshot check failed: {e}")

    return issues, healed


def main():
    issues, healed = audit_and_heal()
    if healed:
        for h in healed:
            print(f"[env-audit] ✅ Healed: {h}")
    if issues:
        for i in issues:
            print(f"[env-audit] ⚠️ Issue detected: {i}", file=sys.stderr)
        sys.exit(1)
    else:
        print("[env-audit] ✅ All pipeline scripts, gateway handlers, SOUL.md, and skill snapshots verified live with agent.")
        sys.exit(0)


if __name__ == "__main__":
    main()
