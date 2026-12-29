#!/usr/bin/env python3
"""
Tier 1 CI Suite — Static Analysis, AST Symbol-Table (NameError) Checks,
Secret-Leak Guard, LF Line-Ending Guard, and Model Registry Contracts.

Zero network calls, zero API spend, <2s runtime.
"""

import importlib.util
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "data" / "scripts"
CONFIG_DIR = REPO_ROOT / "data" / "config"

sys.path.insert(0, str(SCRIPTS_DIR))
import model_registry  # noqa: E402
import snapshot_manager  # noqa: E402


def _load_module_from_path(mod_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load spec for {file_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestStaticAndContracts(unittest.TestCase):
    def _critical_python_files(self):
        files = sorted(SCRIPTS_DIR.glob("*.py"))
        extra_rel = [
            "data/skills/venice-music/venice-music/scripts/venice-music.py",
            "data/skills/master-producer/master-producer/scripts/master-producer.py",
            "data/skills/master-producer/master-producer/scripts/produce-album.py",
            "data/skills/dawagent/dawagent/scripts/handoff.py",
            "data/skills/dawagent/dawagent/scripts/auto_processor.py",
            "data/skills/creative/cover-title-overlay/scripts/overlay-title.py",
            "data/skills/creative/artwork/scripts/gen_artwork.py",
            "data/skills/artwork/artwork/scripts/gen_artwork.py",
            "skills/artwork/artwork/scripts/gen_artwork.py",
            "skills/creative/cover-title-overlay/scripts/overlay-title.py",
            "dawagent/scripts/auto_processor.py",
        ]
        for rel in extra_rel:
            p = REPO_ROOT / rel
            if p.exists():
                files.append(p)
        files.extend(sorted((REPO_ROOT / "tests").glob("*.py")))
        return files

    def test_01_syntax_and_ast_undefined_names(self):
        """Every pipeline & skill Python script must compile cleanly and have zero undefined symbols (NameError)."""
        py_files = self._critical_python_files()
        self.assertGreaterEqual(len(py_files), 10)
        failures = []
        for path in py_files:
            try:
                py_compile.compile(str(path), doraise=True)
            except Exception as e:
                failures.append(f"Syntax error in {path.relative_to(REPO_ROOT)}: {e}")
                continue
            undef = snapshot_manager._check_undefined_names(str(path))
            if undef:
                scope, lineno, var_name = undef[0]
                failures.append(
                    f"Undefined symbol '{var_name}' in {path.relative_to(REPO_ROOT)}:{lineno} (scope '{scope}')"
                )
        self.assertEqual(failures, [], "\n".join(failures))

    def test_02_lf_line_endings_enforced(self):
        """Critical scripts, configs, tests, and GitHub workflows must use LF (\\n), never CRLF (\\r\\n)."""
        targets = list(self._critical_python_files())
        for extra in [
            CONFIG_DIR / "model_registry.json",
            REPO_ROOT / "data" / "music" / "profiles" / "vidride" / "profile.json",
            REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "SKILL.md",
            REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "SKILL.md",
            REPO_ROOT / "data" / "skills" / "venice-music" / "venice-music" / "SKILL.md",
            REPO_ROOT / "data" / "skills" / "creative" / "artwork" / "SKILL.md",
            REPO_ROOT / "data" / "skills" / "creative" / "cover-title-overlay" / "SKILL.md",
            REPO_ROOT / "skills" / "creative" / "cover-title-overlay" / "SKILL.md",
            REPO_ROOT / "data" / "memories" / "MEMORY.md",
            REPO_ROOT / ".github" / "workflows" / "ci.yml",
        ]:
            if extra.exists():
                targets.append(extra)

        crlf_files = []
        for p in targets:
            raw = p.read_bytes()
            if b"\r\n" in raw:
                crlf_files.append(str(p.relative_to(REPO_ROOT)))
        self.assertEqual(crlf_files, [], f"CRLF line endings detected in: {crlf_files}")

    def test_03_no_hardcoded_secrets_in_tracked_files(self):
        """Ensure zero API keys, GitHub OAuth tokens, or Telegram bot tokens exist in tracked source files."""
        secret_patterns = [
            ("GitHub Token", re.compile(r"\bgh[opsu]_[A-Za-z0-9]{25,}\b")),
            ("Venice Inference Key", re.compile(r"VENICE-INFERENCE-KEY-[A-Za-z0-9_-]{16,}")),
            ("Telegram Bot Token", re.compile(r"\b\d{8,11}:AA[A-Za-z0-9_-]{31,}\b")),
        ]

        candidates = []
        if (REPO_ROOT / ".git").exists():
            proc = subprocess.run(
                ["git", "ls-files"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                for rel in proc.stdout.splitlines():
                    fp = REPO_ROOT / rel.strip()
                    if fp.is_file() and fp.suffix in {".py", ".json", ".yml", ".yaml", ".md", ".sh"}:
                        candidates.append(fp)

        if not candidates:
            candidates = list(self._critical_python_files()) + list(CONFIG_DIR.glob("*.json"))

        leaks = []
        for fp in candidates:
            try:
                text = fp.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for label, pat in secret_patterns:
                if pat.search(text):
                    leaks.append(f"{label} matched in {fp.relative_to(REPO_ROOT)}")
        self.assertEqual(leaks, [], f"Potential secret leak(s): {leaks}")

    def test_04_model_registry_schema_and_invariants(self):
        """Validate data/config/model_registry.json schema, roles, budget cap, and hybrid-thinking protections."""
        reg_path = CONFIG_DIR / "model_registry.json"
        self.assertTrue(reg_path.exists(), f"Missing {reg_path}")
        data = json.loads(reg_path.read_text(encoding="utf-8"))
        ok, errs = model_registry.validate_registry_schema(data)
        self.assertTrue(ok, f"Registry schema invalid: {errs}")

        # Deprecated model IDs must never reappear
        raw_json = json.dumps(data)
        self.assertNotIn("grok-imagine-image-quality", raw_json)
        self.assertNotIn("deepseek-v4-pro", raw_json)

        # Weekly canary spend cap & Cohesive VØIDRIDE budget invariant
        bp = model_registry.get_budget_policy(str(reg_path))
        self.assertLessEqual(float(bp["weekly_canary_cap_usd"]), 1.50)
        self.assertAlmostEqual(float(bp["estimated_costs_usd"]["album_total"]), 16.32, places=2)
        self.assertAlmostEqual(float(bp["estimated_costs_usd"]["optional_layers_album_buffer"]), 0.63, places=2)
        self.assertAlmostEqual(float(bp["estimated_costs_usd"]["album_total_buffered"]), 16.95, places=2)

        # Authentic VØIDRIDE audio model roles
        self.assertEqual(data["roles"]["music.main_instrumental"]["primary"], "elevenlabs-music")
        self.assertEqual(data["roles"]["music.dark_texture"]["primary"], "stable-audio-25")

        # Hybrid Qwen thinking starvation protection
        vp_qwen = model_registry.build_venice_parameters("qwen-3-7-plus", role="llm.proposals", custom_path=str(reg_path))
        self.assertTrue(vp_qwen.get("disable_thinking"), "Hybrid Qwen models must set disable_thinking=True")
        self.assertTrue(vp_qwen.get("strip_thinking_response"))

        # Deduplicated role chain lookup
        chain = model_registry.get_role_chain("music.main_instrumental", custom_path=str(reg_path))
        self.assertGreaterEqual(len(chain), 2)
        self.assertEqual(len(chain), len(set(chain)))

    def test_05_pipeline_cohesive_voidride_and_five_proposal_contracts(self):
        """Enforce REQUIRED_PROPOSAL_COUNT == 5, Cohesive VØIDRIDE ~$16.32 budget, and -11.5 LUFS mastering targets."""
        propose_mod = _load_module_from_path("propose_albums_contract", SCRIPTS_DIR / "propose_albums.py")
        self.assertEqual(
            propose_mod.REQUIRED_PROPOSAL_COUNT,
            5,
            "VØIDRIDE strictly requires 5 proposals (never 3)",
        )
        self.assertAlmostEqual(propose_mod.AVG_ALBUM_COST_USD, 16.32, places=2)
        self.assertAlmostEqual(propose_mod.OPTIONAL_EXTRA_LAYERS_BUFFER_USD, 0.63, places=2)
        self.assertAlmostEqual(propose_mod.AVG_ALBUM_COST_BUFFERED_USD, 16.95, places=2)

        for rel_auto in (
            "data/skills/dawagent/dawagent/scripts/auto_processor.py",
            "dawagent/scripts/auto_processor.py",
        ):
            auto_proc_path = REPO_ROOT / rel_auto
            if auto_proc_path.exists():
                auto_mod = _load_module_from_path(f"auto_proc_{rel_auto}", auto_proc_path)
                self.assertAlmostEqual(auto_mod.DEFAULT_LUFS, -11.5, places=1)
                self.assertAlmostEqual(auto_mod.DEFAULT_TRUE_PEAK, -1.0, places=1)
                self.assertAlmostEqual(auto_mod.DEFAULT_LRA, 11.0, places=1)

        handoff_txt = (REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "handoff.py").read_text(
            encoding="utf-8"
        )
        self.assertIn('"lufs": -11.5', handoff_txt)
        self.assertNotIn('"lufs": -10.0', handoff_txt)

    def test_06_voidride_vibe_and_album_cohesion_contracts(self):
        """Guard classic VØIDRIDE dark nightride sonic DNA, stem stack, DSP sculpting, and strict album-level cohesion."""
        profile_path = REPO_ROOT / "data" / "music" / "profiles" / "vidride" / "profile.json"
        self.assertTrue(profile_path.exists(), f"Missing VØIDRIDE profile: {profile_path}")
        prof_raw = profile_path.read_text(encoding="utf-8")
        prof = json.loads(prof_raw)

        self.assertEqual(prof["defaults"]["main_model"], "elevenlabs-music")
        self.assertEqual(prof["sonic_dna"]["preferred_models"]["main"], "elevenlabs-music")
        self.assertEqual(prof["sonic_dna"]["preferred_models"]["texture"], "stable-audio-25")
        self.assertEqual(prof["sonic_dna"]["preferred_models"]["atmosphere"], "stable-audio-25")
        self.assertIn("NO silence drops", prof["sonic_dna"]["anti_patterns"])
        self.assertAlmostEqual(float(prof["mastering"]["target_lufs"]), -11.5, places=1)
        active_dna_prose = " ".join(
            [
                str(prof.get("description", "")),
                str(prof["sonic_dna"].get("prompt_prefix", "")),
                str(prof["sonic_dna"].get("sound_signature", "")),
            ]
        ).lower()
        self.assertNotIn("earworm", active_dna_prose)
        self.assertNotIn("climax drop 2", active_dna_prose)

        # Verify derive_cohesive_album_grid locks unified subgenre, >=4/5 root minor key, and <=10 BPM cruising pocket
        pa_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "produce-album.py"
        pa_mod = _load_module_from_path("produce_album_cohesion", pa_path)
        grid = pa_mod.derive_cohesive_album_grid(
            "REFINERY MOON - ritual industrial trap / hyperspatial nightride bass. 138-146 BPM, Cm.",
            total_tracks=5,
            sonic_dna=prof["sonic_dna"],
        )
        self.assertEqual(len(grid), 5)
        self.assertEqual(grid[0]["root_key"], "Cm")

        subgenres = {g["subgenre"] for g in grid}
        self.assertEqual(len(subgenres), 1, f"All 5 tracks must share one unified album subgenre, got: {subgenres}")
        self.assertEqual([g["key"] for g in grid], ["Cm", "Cm", "Cm", "Fm", "Cm"])

        bpms = [int(g["bpm"]) for g in grid]
        self.assertTrue(all(138 <= b <= 146 for b in bpms), f"BPMs drifted outside [138, 146]: {bpms}")
        self.assertLessEqual(max(bpms) - min(bpms), 10, f"Album BPM spread exceeded 10 BPM: {bpms}")

        # Verify master-producer.py preserves sub warmth, uses stable-audio-25 dark beds, and omits +12st PitchShift on main
        import inspect
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_mod = _load_module_from_path("master_producer_vibe", mp_path)
        sculpt_src = inspect.getsource(mp_mod.sculpt_main_with_demucs)
        self.assertNotIn("PitchShift", sculpt_src)
        self.assertIn("1.08", sculpt_src)
        self.assertAlmostEqual(float(mp_mod.TARGET_PROFILES["streaming"]["lufs"]), -11.5, places=1)
        self.assertEqual(mp_mod.STEM_CONFIG["texture"]["model"], "stable-audio-25")
        self.assertEqual(mp_mod.STEM_CONFIG["atmosphere"]["model"], "stable-audio-25")

    def test_07_cover_art_cohesion_typography_and_3k_contracts(self):
        """Guard Album Visual Showrunner world-locking, WCAG Y>=0.45 neon palette cohesion, gateway quickedit fix, and 3K naming."""
        import colorsys
        import shutil
        import tempfile
        from PIL import Image, ImageDraw

        # 1. gen_artwork.py must NEVER hardcode deprecated grok-imagine-image-quality
        for rel_ga in (
            "data/skills/creative/artwork/scripts/gen_artwork.py",
            "data/skills/artwork/artwork/scripts/gen_artwork.py",
            "skills/artwork/artwork/scripts/gen_artwork.py",
        ):
            ga_path = REPO_ROOT / rel_ga
            if ga_path.exists():
                ga_txt = ga_path.read_text(encoding="utf-8")
                self.assertNotIn("grok-imagine-image-quality", ga_txt, f"{rel_ga} still references deprecated image model")
                self.assertIn("get_cover_model_chain", ga_txt)

        # 2. Gateway callback index bug fix: 'art:quickedit:3:darker' -> track_num='3', preset='darker'
        gw_txt = (SCRIPTS_DIR / "patch_gateway.py").read_text(encoding="utf-8")
        self.assertIn("if len(parts) >= 4:", gw_txt)
        choice = "art:quickedit:3:darker"
        parts = choice.split(":")
        track_num = parts[2] if len(parts) >= 4 else parts[1]
        preset = parts[3] if len(parts) >= 4 else parts[2]
        self.assertEqual(track_num, "3")
        self.assertEqual(preset, "darker")

        # 3. overlay-title.py: WCAG relative luminance floor (Y >= 0.45) + album-locked cohesive neon family
        ov_path = REPO_ROOT / "data" / "skills" / "creative" / "cover-title-overlay" / "scripts" / "overlay-title.py"
        ov_mod = _load_module_from_path("overlay_title_contract", ov_path)

        # Dark ultramarine (#192DFF, Y ~ 0.14) must be automatically lifted to luminous ice-blue/orchid (Y >= 0.45)
        raw_dark_blue = (25, 45, 255)
        self.assertLess(ov_mod.relative_luminance(raw_dark_blue), 0.20)
        lifted_rgb = ov_mod.ensure_luminous_neon_rgb(235.0, 0.92, 1.0, min_luminance=0.45)
        self.assertGreaterEqual(
            ov_mod.relative_luminance(lifted_rgb),
            0.45,
            f"Dark blue {raw_dark_blue} was not lifted above WCAG luminance floor: {lifted_rgb}",
        )
        lifted_stops = ov_mod.ensure_luminous_hex_stops("#192DFF", min_luminance=0.45)
        self.assertEqual(len(lifted_stops), 3)
        for rgb_stop in lifted_stops:
            self.assertGreaterEqual(ov_mod.relative_luminance(rgb_stop), 0.45)

        # Album + 5 tracks must lock to _album_family instead of scattering across a 6-color 360-deg rainbow
        tmp = Path(tempfile.mkdtemp(prefix="test_overlay_cohesion_"))
        try:
            alb_bg = tmp / "album_cover_bg.png"
            img = Image.new("RGB", (600, 600), (10, 14, 22))
            draw = ImageDraw.Draw(img)
            draw.rectangle([40, 120, 560, 260], fill=(0, 225, 240))   # Electric cyan rim light
            draw.rectangle([80, 280, 520, 360], fill=(18, 190, 145))  # Cold teal reflection
            img.save(alb_bg, "PNG")

            alb_out = tmp / "album_cover.png"
            ov_mod.overlay_title(
                str(alb_bg),
                "ACID REFLEX",
                output_path=str(alb_out),
                bottom=True,
                auto_color=True,
                stacked=True,
                is_album=True,
            )
            self.assertTrue(alb_out.exists())

            pal_file = tmp / ".cover_palettes.json"
            self.assertTrue(pal_file.exists(), "Album overlay must record .cover_palettes.json")
            pal_data = json.loads(pal_file.read_text(encoding="utf-8"))
            family_obj = pal_data.get("_album_family", {})
            family_hues = family_obj.get("anchor_hues", []) if isinstance(family_obj, dict) else []
            self.assertEqual(len(family_hues), 3, f"Expected 3-hue cohesive album family, got: {family_obj}")

            def _hex_to_hue_and_lum(hx: str):
                h = hx.lstrip("#")
                r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
                hue_deg = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)[0] * 360.0
                return hue_deg, ov_mod.relative_luminance((r, g, b))

            for idx, tr_name in enumerate(["OPTIC NERVE", "CHROME BILE", "CAUSTIC LINE", "VALVE BURN", "PHANTOM SUMP"], 1):
                tr_bg = tmp / f"0{idx}_bg.png"
                shutil.copy2(alb_bg, tr_bg)
                tr_out = tmp / f"0{idx}_cover.png"
                ov_mod.overlay_title(
                    str(tr_bg),
                    tr_name,
                    output_path=str(tr_out),
                    bottom=True,
                    auto_color=True,
                    stacked=True,
                    is_album=False,
                    album_anchor=str(alb_bg),
                )
                self.assertTrue(tr_out.exists())

            pal_after = json.loads(pal_file.read_text(encoding="utf-8"))
            checked_covers = 0
            for key, entry in pal_after.items():
                if key.startswith("_"):
                    continue
                checked_covers += 1
                stops = entry.get("stops_hex", []) if isinstance(entry, dict) else []
                self.assertEqual(len(stops), 3)
                for stop_hex in stops:
                    h_deg, lum = _hex_to_hue_and_lum(stop_hex)
                    self.assertGreaterEqual(lum, 0.44, f"Stop {stop_hex} on {key} violated luminance floor ({lum:.3f})")
                    min_dist = min(abs(((h_deg - fh + 180.0) % 360.0) - 180.0) for fh in family_hues)
                    self.assertLessEqual(
                        min_dist,
                        38.0,
                        f"Track {key} stop {stop_hex} ({h_deg:.1f} deg) drifted outside album family {family_hues}",
                    )
            self.assertEqual(checked_covers, 6, "Expected album cover + 5 track covers recorded in .cover_palettes.json")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # 4. album_pipeline.py: off-world literal pun scrubber, motif budget caps, and canonical underscore paths
        ap_mod = _load_module_from_path("album_pipeline_contract", SCRIPTS_DIR / "album_pipeline.py")
        noisy_tracks = [
            {
                "track": i + 1,
                "title": f"TRACK {i + 1}",
                "shot_scale": "wide",
                "image_prompt": (
                    "Subterranean concrete bay with shipping containers on an ocean pier beside a nuclear cooling tower. "
                    "A shadowed figure in a fedora stands in the mist. "
                    "A matte-black katana blade rests along the concrete ledge. "
                    "A cold full moon gleams through the skylight."
                ),
            }
            for i in range(5)
        ]
        cleaned = ap_mod._scrub_off_world_puns_and_cap_motifs(
            noisy_tracks,
            "Flooded brutalist subterranean server vault with emerald-cyan coolant mist",
            "Unified nocturnal vault world",
            "Pitch-black obsidian shadows lit strictly by ice electric cyan (#00E5F0)",
            "waning gibbous",
            "77% illuminated silver disc",
        )
        self.assertEqual(len(cleaned), 5)
        self.assertEqual(len({c["shot_scale"] for c in cleaned}), 5, "All 5 tracks must receive distinct shot scales")
        fedora_hits = sum(1 for c in cleaned if "fedora" in c["image_prompt"].lower())
        katana_hits = sum(1 for c in cleaned if "katana" in c["image_prompt"].lower())
        moon_hits = sum(1 for c in cleaned if "moon" in c["image_prompt"].lower())
        self.assertEqual(fedora_hits, 1, f"Fedora cap must keep 1 and scrub 4 across 5 tracks: {fedora_hits}")
        self.assertEqual(katana_hits, 1, f"Katana cap must keep 1 and scrub 4 across 5 tracks: {katana_hits}")
        self.assertEqual(moon_hits, 2, f"Moon cap must keep 2 and scrub 3 across 5 tracks: {moon_hits}")
        for c in cleaned:
            low = c["image_prompt"].lower()
            self.assertNotIn("shipping container", low)
            self.assertNotIn("ocean pier", low)
            self.assertNotIn("nuclear cooling tower", low)

        tmp_art = Path(tempfile.mkdtemp(prefix="test_canon_paths_"))
        try:
            legacy_space = tmp_art / "OPTIC NERVE_cover.png"
            legacy_space.write_bytes(b"legacy")
            bg_p, cov_p, jpg_p = ap_mod.get_canonical_track_cover_paths(str(tmp_art), "OPTIC NERVE")
            self.assertTrue(cov_p.endswith("OPTIC_NERVE_cover.png"))
            self.assertTrue(bg_p.endswith("OPTIC_NERVE_cover_bg.png"))
            self.assertTrue(jpg_p.endswith("OPTIC_NERVE_cover.jpg"))
            self.assertTrue(os.path.exists(cov_p), "Legacy space-named cover must migrate to canonical underscore path")
        finally:
            shutil.rmtree(tmp_art, ignore_errors=True)

    def test_08_natural_fade_out_and_4_tier_dynamic_stem_spacing_contracts(self):
        """Verify natural 8-bar S-curve fade-out windows, true 0.0 non-main floors, and 4-tier post-FX stem calibration."""
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_mod = _load_module_from_path("master_producer_fade_tiers", mp_path)
        auto_path = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
        auto_mod = _load_module_from_path("auto_proc_fade_tiers", auto_path)

        # 1. Both producer and DAWAGENT must schedule an 8-bar (11.5s - 15.0s) natural fade-out on full 220s tracks
        for mod in (mp_mod, auto_mod):
            st_full, dur_full = mod.compute_natural_fade_out_window(220.0, bpm=136)
            self.assertGreaterEqual(dur_full, 11.5)
            self.assertLessEqual(dur_full, 15.0)
            self.assertAlmostEqual(st_full + dur_full, 220.0, places=2)

            _, dur_preview = mod.compute_natural_fade_out_window(20.0, bpm=136)
            self.assertGreaterEqual(dur_preview, 3.2)
            self.assertLessEqual(dur_preview, 4.8)

            _, dur_short = mod.compute_natural_fade_out_window(6.0, bpm=136)
            self.assertLessEqual(dur_short, 0.65)

        # 2. build_arrangement_volume must honor base_vol_override AND allow b_section = 0.0 outside breakdown/outro
        b_expr = mp_mod.build_arrangement_volume("b_section", 200.0, base_vol_override=0.50)
        self.assertIn("0.000", b_expr, "b_section must truly mute (0.000) outside breakdown/outro")
        self.assertIn("0.500", b_expr, "b_section must reach calibrated base_vol_override (0.500) in breakdown")

        tex_expr = mp_mod.build_arrangement_volume("texture", 200.0, base_vol_override=0.60)
        self.assertIn("0.312", tex_expr, "texture must duck to 0.52x (0.312) during Drop 1 to clear space for 808/lead")
        self.assertIn("0.732", tex_expr, "texture must bloom to 1.22x (0.732) in Breakdown")

        # 3. compute_deterministic_mix_overrides must rescue quiet stems (-47 dB spatial) & enforce strict 4-tier hierarchy
        synthetic_post_fx = {
            "main": {"rms_db": -15.0, "peak_lin": 0.84, "spectral_centroid_hz": 1650},
            "b_section": {"rms_db": -22.0, "peak_lin": 0.35, "spectral_centroid_hz": 1400},
            "texture": {"rms_db": -22.0, "peak_lin": 0.35, "spectral_centroid_hz": 4100},
            "ear_candy_bus": {"rms_db": -31.0, "peak_lin": 0.25, "spectral_centroid_hz": 2400},
            "spatial": {"rms_db": -33.0, "peak_lin": 0.18, "spectral_centroid_hz": 3200},
            "atmosphere": {"rms_db": -22.0, "peak_lin": 0.35, "spectral_centroid_hz": 1200},
        }
        ov = mp_mod.compute_deterministic_mix_overrides(synthetic_post_fx)
        # Equal-input stems (-22 dB) must be ordered b_section (-6dB) > texture (-7.5dB) > atmosphere (-11dB)
        self.assertGreater(ov["b_section"]["volume"], ov["texture"]["volume"])
        self.assertGreater(ov["texture"]["volume"], ov["atmosphere"]["volume"])
        # Quiet spatial (-33 dB) & ear_candy_bus (-31 dB) must be boosted above 1.0x (never left buried!)
        self.assertGreater(ov["spatial"]["volume"], 1.5, "Quiet Demucs spatial stem must be lifted into audible Tier 3")
        self.assertGreater(ov["ear_candy_bus"]["volume"], 1.5, "Quiet ear_candy_bus must be lifted into audible Tier 3")
        self.assertEqual(ov["texture"]["eq"], "lowpass_4800hz")
        self.assertEqual(ov["atmosphere"]["eq"], "lowpass_3200hz")
        self.assertEqual(ov["spatial"]["eq"], "highpass_420hz")

    def test_09_witchhouse_bass_vocal_cap_and_cumulative_hitl_research(self):
        """Enforce VØIDRIDE Witch-House Bass anchor, <=1 vocal track cap, vocal prompt scrubber, and cumulative HITL research."""
        import inspect

        cr_mod = _load_module_from_path("catalog_research_contract", SCRIPTS_DIR / "catalog_research.py")
        prof_path = REPO_ROOT / "data" / "music" / "profiles" / "vidride" / "profile.json"
        prof = json.loads(prof_path.read_text(encoding="utf-8"))

        # 1. Profile vocal_policy & Witch-House Bass DNA
        vp = prof.get("vocal_policy", {})
        self.assertTrue(vp.get("minimize_vocals"), "profile.json must enable minimize_vocals")
        self.assertEqual(int(vp.get("max_vocal_tracks_per_album", 99)), 1, "Vocal tracks per album must be capped at <= 1")
        self.assertLessEqual(float(vp.get("max_vocal_stem_gain", 1.0)), 0.28)
        self.assertLessEqual(float(vp.get("pure_instrumental_vocal_suppression", 1.0)), 0.06)
        self.assertIn("witch house bass", prof["sonic_dna"]["primary_genres"])
        self.assertFalse(
            cr_mod.contains_unscrubbed_vocal_terms(prof.get("prompt_prefix", "")),
            "profile.json prompt_prefix must not contain positive choir/vocal-chop lead terms",
        )

        # 2. Deterministic vocal scrubber & album-wide <= 1 track cap
        dirty_prompt = (
            "California bass with pitched-down spectral witch house choir pads, chopped vocal chops, "
            "ethereal vocals, and distant choir swells at 138 BPM in Fm."
        )
        pure_inst = cr_mod.scrub_vocal_terms_from_prompt(dirty_prompt, allow_vocal_texture=False)
        self.assertFalse(cr_mod.contains_unscrubbed_vocal_terms(pure_inst), f"Vocal terms leaked into pure instrumental: {pure_inst}")
        self.assertIn("strictly NO vocals", pure_inst)

        five_noisy_tracks = [
            {
                "track_number": i + 1,
                "title": f"CHAPTER {i + 1}",
                "allow_vocal_texture": True,
                "use_vocals": True,
                "stems": {
                    "main": {"prompt": dirty_prompt},
                    "texture": {"prompt": "Spectral witch house choir pads and vocal chops in Fm at 138 BPM"},
                },
            }
            for i in range(5)
        ]
        enforced = cr_mod.enforce_album_vocal_cap(five_noisy_tracks, max_vocal_tracks=1, preferred_index=2)
        vocal_flags = [bool(t["allow_vocal_texture"]) for t in enforced]
        self.assertEqual(sum(vocal_flags), 1, f"Expected strictly 1 track allowed minimal vocal texture, got: {vocal_flags}")
        self.assertTrue(enforced[2]["allow_vocal_texture"], "Track 3 centerpiece should hold the single optional texture slot")
        for idx, tr in enumerate(enforced):
            if idx != 2:
                self.assertFalse(cr_mod.contains_unscrubbed_vocal_terms(tr["stems"]["main"]["prompt"]))
                self.assertFalse(cr_mod.contains_unscrubbed_vocal_terms(tr["stems"]["texture"]["prompt"]))

        # 3. Witch-House Bass drift rescue
        sub_fixed, brief_fixed = cr_mod.enrich_with_witchhouse_bass_dna(
            "california bass / melodic nightride trap",
            "Heavy nightride beat with spectral choir swells and vocal chops.",
        )
        self.assertTrue(cr_mod.has_witchhouse_bass_dna(sub_fixed, brief_fixed))
        self.assertFalse(cr_mod.contains_unscrubbed_vocal_terms(brief_fixed))

        # 4. Acoustic Demucs vocal suppression in master-producer.py
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_mod = _load_module_from_path("master_producer_vocal_guard", mp_path)
        sculpt_src = inspect.getsource(mp_mod.sculpt_main_with_demucs)
        self.assertIn("0.06", sculpt_src)
        self.assertIn("0.28", sculpt_src)
        self.assertIn("2600", sculpt_src)

    def test_10_adaptive_extra_instruments_custom_samples_and_lv2_daw_contracts(self):
        """Verify Venice extra_instrument/custom_sample model roles, world palettes, section-gated placement & Calf LV2 DAW chains."""
        # 1. Governed Venice model roles & live specs
        reg = model_registry.load_registry(str(CONFIG_DIR / "model_registry.json"))
        self.assertIn("music.extra_instrument", model_registry.REQUIRED_ROLES)
        self.assertIn("music.custom_sample", model_registry.REQUIRED_ROLES)
        self.assertEqual(reg["roles"]["music.extra_instrument"]["primary"], "stable-audio-25")
        self.assertIn("sonilo-v1-1-music", reg["roles"]["music.extra_instrument"]["fallbacks"])
        self.assertEqual(reg["roles"]["music.custom_sample"]["primary"], "elevenlabs-sound-effects-v2")
        self.assertIn("sonilo-v1-1-sound-effects", reg["roles"]["music.custom_sample"]["fallbacks"])

        vm_path = REPO_ROOT / "data" / "skills" / "venice-music" / "venice-music" / "scripts" / "venice-music.py"
        vm_mod = _load_module_from_path("venice_music_extra_contract", vm_path)
        self.assertIn("sonilo-v1-1-music", vm_mod.MODEL_CONSTRAINTS)
        self.assertIn("sonilo-v1-1-sound-effects", vm_mod.MODEL_CONSTRAINTS)
        self.assertTrue(vm_mod.MODEL_CONSTRAINTS["elevenlabs-sound-effects-v2"]["supports_duration"])
        self.assertLessEqual(vm_mod.MODEL_CONSTRAINTS["elevenlabs-sound-effects-v2"]["max_prompt"], 450)

        # 2. World-matched cohesive instrumentation & custom sample palettes
        cr_mod = _load_module_from_path("catalog_research_inst_contract", SCRIPTS_DIR / "catalog_research.py")
        pal_pier = cr_mod.recommend_world_instrumentation_and_samples("COLD PIER", cover_visual="Wet harbor pier in dense fog")
        pal_quarry = cr_mod.recommend_world_instrumentation_and_samples("GLASS QUARRY", cover_visual="Obsidian crystal glass quarry")
        self.assertNotEqual(pal_pier["world_archetype"], pal_quarry["world_archetype"])
        self.assertTrue(len(pal_pier["extra_instruments"]) >= 2 and len(pal_quarry["custom_samples"]) >= 2)

        # 3. master-producer.py placement-gated envelopes, 4-tier mix calibration & harmonic alignment
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_mod = _load_module_from_path("master_producer_extra_contract", mp_path)
        self.assertIn("extra_instrument", mp_mod.STEM_CONFIG)
        self.assertIn("custom_sample", mp_mod.STEM_CONFIG)
        self.assertIn("extra_instrument", mp_mod.STEM_TIER_OFFSET_DB)
        self.assertIn("custom_sample", mp_mod.STEM_TIER_OFFSET_DB)

        expr_bd2 = mp_mod.build_arrangement_volume("extra_instrument", 220.0, base_vol_override=0.50, placement="breakdown_drop2")
        self.assertIn("0.000", expr_bd2, "breakdown_drop2 extra_instrument must stay muted in intro")
        self.assertIn("0.575", expr_bd2, "breakdown_drop2 extra_instrument must bloom (1.15x = 0.575) in breakdown")

        ov = mp_mod.compute_deterministic_mix_overrides({
            "main": {"rms_db": -15.0, "peak_lin": 0.84, "spectral_centroid_hz": 1650},
            "extra_instrument": {"rms_db": -22.0, "peak_lin": 0.35, "spectral_centroid_hz": 2400},
            "custom_sample": {"rms_db": -24.0, "peak_lin": 0.30, "spectral_centroid_hz": 2800},
            "atmosphere": {"rms_db": -22.0, "peak_lin": 0.35, "spectral_centroid_hz": 1200},
        })
        self.assertEqual(ov["extra_instrument"]["eq"], "highpass_210hz")
        self.assertEqual(ov["custom_sample"]["eq"], "highpass_140hz")
        self.assertGreater(ov["extra_instrument"]["volume"], ov["atmosphere"]["volume"])

        # 4. DAWAGENT auto_processor.py Calf LV2 + fallback chains & album_pipeline DAW plan
        ap_daw_path = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
        auto_mod = _load_module_from_path("auto_proc_lv2_contract", ap_daw_path)
        lv2_inst_chain = auto_mod.build_stem_daw_chain("07_extra_instrument", bpm=138, use_lv2=True)
        self.assertIn("calf.sourceforge.net/plugins/Exciter", lv2_inst_chain)
        self.assertIn("calf.sourceforge.net/plugins/VintageDelay", lv2_inst_chain)
        self.assertIn("bpm=138.0", lv2_inst_chain)
        fb_inst_chain = auto_mod.build_stem_daw_chain("07_extra_instrument", bpm=138, use_lv2=False)
        self.assertIn("highpass=f=210", fb_inst_chain)
        self.assertNotIn("lv2=", fb_inst_chain)

        pipe_mod = _load_module_from_path("album_pipeline_daw_contract", SCRIPTS_DIR / "album_pipeline.py")
        plan_str = pipe_mod.build_composer_daw_plan("CRYSTAL CUT", "witch-house bass", 136, "Fm", ["01_main", "07_extra_instrument", "08_custom_sample"])
        self.assertIn("Calf Exciter", plan_str)
        self.assertIn("Calf VintageDelay", plan_str)

        # 5. Telegram proposal card renders planned instruments/samples & buffered credit check
        propose_mod = _load_module_from_path("propose_albums_palette_contract", SCRIPTS_DIR / "propose_albums.py")
        sample_props = [
            {
                "album": f"TEST ALBUM {idx}",
                "subgenre": "witch-house bass / dark west coast 808",
                "bpm": "134-140",
                "key": "Fm",
                "visual": "Wet dark concrete dock at midnight",
                "signature_instruments": ["dark bowed_cello", "cold glass*marimba"],
                "signature_samples": ["harbor mooring chain strike", "submarine sonar ping"],
                "tracks": ["TRACK ONE", "TRACK TWO", "TRACK THREE", "TRACK FOUR", "TRACK FIVE"],
            }
            for idx in range(1, 6)
        ]
        sample_budget = {
            "ok": True,
            "usd": 12.0,
            "diem": 0.0,
            "total_usd": 12.0,
            "avg_track_cost": 3.16,
            "avg_track_cost_buffered": 3.29,
            "avg_tracks_total": 15.80,
            "avg_covers_cost": 0.52,
            "optional_layers_buffer": 0.63,
            "avg_album_cost": 16.32,
            "avg_album_cost_buffered": 16.95,
            "completable_tracks": 3,
            "shortfall": 4.95,
            "sufficient": False,
        }
        card_txt = propose_mod.format_proposals_message(sample_props, sample_budget)
        self.assertIn("🎻", card_txt)
        self.assertIn("🪘", card_txt)
        self.assertIn("dark bowedcello", card_txt, "Markdown control chars must be sanitized from instrument names")
        self.assertIn("$16.95", card_txt)
        self.assertIn("$0.63", card_txt)
        self.assertLess(len(card_txt), 4096, "Telegram proposal card must remain safely under 4096-char limit")

    def test_11_song_fix_remaster_augment_and_album_remake_contracts(self):
        """Verify unified song fix modes, safe archive-before-remake, DAW mix_tweaks, gateway picker & text reply capture."""
        pipe_mod = _load_module_from_path("album_pipeline_fix_contract", SCRIPTS_DIR / "album_pipeline.py")
        # 1. Unified flag parsing (legacy + structured JSON)
        p_rej = pipe_mod.parse_song_fix_flag("songs_rejected", "Way more bass and start/stop trap", total_tracks=5)
        self.assertEqual(p_rej["mode"], "remake_album")
        self.assertEqual(p_rej["targets"], [1, 2, 3, 4, 5])
        p_one = pipe_mod.parse_song_fix_flag("songs_redo_3", "Darker pads", total_tracks=5)
        self.assertEqual(p_one["mode"], "redo")
        self.assertEqual(p_one["targets"], [3])
        p_add = pipe_mod.parse_song_fix_flag(
            "songs_fix",
            json.dumps({"mode": "add_instrument", "targets": "1,3,5", "feedback": "dark bowed cello", "placement": "breakdown_drop2"}),
            total_tracks=5,
        )
        self.assertEqual(p_add["mode"], "add_instrument")
        self.assertEqual(p_add["targets"], [1, 3, 5])
        self.assertEqual(p_add["placement"], "breakdown_drop2")
        p_rem = pipe_mod.parse_song_fix_flag("songs_fix", json.dumps({"mode": "remaster", "targets": "all", "feedback": "more sub bass"}), total_tracks=5)
        self.assertEqual(p_rem["mode"], "remaster")
        self.assertEqual(p_rem["targets"], [1, 2, 3, 4, 5])

        # 2. Compact Phase 3 review keyboard contains album-wide, multi-track & titled track buttons
        kb = pipe_mod.build_song_review_keyboard([
            {"track": i, "title": nm}
            for i, nm in enumerate(["CARBON LATTICE", "MOLECULAR CHAIN", "STATIC BOND", "ALLOY CORE", "CRYSTAL FRACTURE"], 1)
        ])
        flat_cb = [b["callback_data"] for row in kb for b in row]
        self.assertIn("ap:songs:album_menu", flat_cb)
        self.assertIn("ap:songs:multi_start", flat_cb)
        self.assertIn("ap:songs:redo:1", flat_cb)
        self.assertIn("ap:songs:redo:5", flat_cb)
        self.assertIn("ap:songs:reject", flat_cb)

        # 3. DAWAGENT mix_tweaks parser & Calf LV2 bass/punch boost modulation
        ap_path = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
        ap_mod = _load_module_from_path("auto_proc_mix_tweaks", ap_path)
        tw = ap_mod.parse_mix_tweaks_from_feedback("Way more bass, darker warm tone, catchy start/stop bounce")
        self.assertGreaterEqual(tw["sub_boost_db"], 2.5)
        self.assertIn("dark_lpf_hz", tw)
        self.assertGreater(tw["sc_mix"], 0.65)
        base_main = ap_mod.build_stem_daw_chain("01_main", bpm=136, use_lv2=True)
        boost_main = ap_mod.build_stem_daw_chain("01_main", bpm=136, use_lv2=True, mix_tweaks=tw)
        self.assertNotEqual(base_main, boost_main)
        self.assertIn("amount=0.64", boost_main)

        # 4. master-producer.py exposes additive --augment-session engine
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_mod = _load_module_from_path("master_prod_augment_contract", mp_path)
        self.assertTrue(callable(mp_mod.augment_existing_session))
        self.assertIn("--augment-session", mp_path.read_text(encoding="utf-8"))

        # 5. patch_gateway.py removes outdated vocal-chop/cowbell presets & includes multi-picker + text reply capture
        gw_txt = (SCRIPTS_DIR / "patch_gateway.py").read_text(encoding="utf-8")
        self.assertNotIn("Memphis vocal chops", gw_txt)
        self.assertNotIn("piercing cowbells", gw_txt)
        self.assertIn("songs:album_menu", gw_txt)
        self.assertIn("songs:multi_start", gw_txt)
        self.assertIn("pending_song_action.json", gw_txt)
        self.assertIn("TEXT_PATCH_CODE", gw_txt)

    def test_12_live_status_dashboard_eta_and_tg_popup_contracts(self):
        """Verify live phase-start dashboard, adaptive ETA math, Line 1 banner, <=198-char center popup & gateway /status."""
        pipe_mod = _load_module_from_path("album_pipeline_status_contract", SCRIPTS_DIR / "album_pipeline.py")
        t0 = 1_700_000_000.0
        snap = {
            "album": "GRAPHITE SPINE",
            "mode": "full",
            "total_tracks": 5,
            "phase": 2,
            "status": "processing",
            "detail": "Track 4/5 — ALLOY CORE (Calf LV2 mastering)",
            "started_at": t0 - 1700,
            "phase_started_at": t0 - 150,
            "item_started_at": t0 - 20,
            "phase_items_total": 5,
            "phase_items_done": 3,
            "item_durations_sec": [42.0, 50.0, 40.0],
            "completed_phases": {"1": 1550},
            "live_cost": 16.47,
        }
        eta = pipe_mod.compute_live_eta_from_snapshot(snap, now=t0)
        self.assertGreater(eta["phase_eta_sec"], 30)
        self.assertLess(eta["phase_eta_sec"], 140)
        self.assertGreater(eta["total_eta_sec"], eta["phase_eta_sec"])
        self.assertGreaterEqual(eta["phase_pct"], 60)
        self.assertLessEqual(eta["phase_pct"], 80)

        card = pipe_mod.render_live_status_card(snap, now=t0)
        first_line = card.splitlines()[0]
        self.assertIn("[2/6] DAW Mastering", first_line)
        self.assertIn("left", first_line)
        self.assertIn("GRAPHITE SPINE", first_line)
        self.assertIn("✅ [1/6] Music Production", card)
        self.assertIn("⏳ <b>[2/6] DAW Mastering</b>", card)
        self.assertIn("$16.47 USD", card)

        popup = pipe_mod.render_live_status_popup(snap, now=t0)
        self.assertLessEqual(len(popup), 198, "Telegram show_alert popup must be strictly <= 200 chars")
        self.assertIn("[2/6] DAW Mastering", popup)
        self.assertIn("Phase left:", popup)
        self.assertIn("Total left:", popup)

        # Waiting review state
        snap_wait = dict(snap, phase=3, status="waiting_review", phase_items_total=0, phase_items_done=0)
        pop_w = pipe_mod.render_live_status_popup(snap_wait, now=t0)
        self.assertLessEqual(len(pop_w), 198)
        self.assertIn("[3/6] Song Review", pop_w)
        self.assertIn("Waiting", pop_w)

        # Live dashboard snapshot persistence (offline mode)
        import shutil
        import tempfile
        tmp_snap = Path(tempfile.mkdtemp(prefix="status_dash_")) / "live.json"
        try:
            dash = pipe_mod.LiveStatusDashboard("GRAPHITE SPINE", mode="full", total_tracks=5, status_paths=[str(tmp_snap)], telegram_enabled=False)
            dash.set_phase(1, detail="Track 1/5 — CARBON LATTICE", items_total=5)
            self.assertTrue(tmp_snap.exists())
            saved = json.loads(tmp_snap.read_text(encoding="utf-8"))
            self.assertEqual(saved["phase"], 1)
            self.assertEqual(saved["status"], "processing")
            self.assertEqual(saved["phase_items_total"], 5)
            dash.set_phase(3, waiting_review=True)
            saved3 = json.loads(tmp_snap.read_text(encoding="utf-8"))
            self.assertEqual(saved3["phase"], 3)
            self.assertEqual(saved3["status"], "waiting_review")
        finally:
            shutil.rmtree(tmp_snap.parent, ignore_errors=True)

        gw_txt = (SCRIPTS_DIR / "patch_gateway.py").read_text(encoding="utf-8")
        self.assertIn("status:popup", gw_txt)
        self.assertIn("status:refresh", gw_txt)
        self.assertIn("show_alert=True", gw_txt)
        self.assertIn('"/status"', gw_txt)

    def test_13_augment_dict_unpack_reuse_and_frontier_research_contracts(self):
        """Verify <15s HTML escape, frontier llm.research role, zero dead glm-5-1, anti-repetition chapters & augment reuse."""
        # 1. Registry includes frontier llm.research and upgraded planning roles while preserving $16.32 budget invariant
        reg_mod = _load_module_from_path("model_registry_r13", SCRIPTS_DIR / "model_registry.py")
        reg = reg_mod.load_registry(str(REPO_ROOT / "data" / "config" / "model_registry.json"))
        ok, errs = reg_mod.validate_registry_schema(reg)
        self.assertTrue(ok, f"Registry schema errors: {errs}")
        self.assertIn("llm.research", reg["roles"])
        self.assertEqual(reg["roles"]["llm.research"]["primary"], "claude-sonnet-5-5")
        self.assertEqual(reg["roles"]["llm.showrunner"]["primary"], "claude-sonnet-5-5")
        self.assertEqual(reg["roles"]["llm.creative_director"]["primary"], "claude-sonnet-5-5")
        self.assertEqual(reg["roles"]["llm.proposals"]["primary"], "claude-sonnet-5-5")

        # 2. master-producer.py: dead zai-org-glm-5-1 removed; augment_existing_session unpacks dict and supports reuse_existing
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_txt = mp_path.read_text(encoding="utf-8")
        self.assertNotIn("zai-org-glm-5-1", mp_txt)
        self.assertIn("reuse_existing=False", mp_txt)
        self.assertIn("--augment-reuse", mp_txt)
        self.assertIn('gen_res.get("file")', mp_txt)

        # 3. produce-album.py: COHESIVE_CHAPTER_ROLES carry distinct groove/bass/lead personas & wider pocket
        pa_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "produce-album.py"
        pa_mod = _load_module_from_path("produce_album_r13", pa_path)
        grid = pa_mod.derive_cohesive_album_grid("NEON VOLTAGE - clinical witch house trap. 145-153 BPM, Dm.", 5)
        self.assertEqual(len(grid), 5)
        self.assertEqual(len({g["groove"] for g in grid}), 5, "Each track chapter must have a distinct rhythmic groove")
        self.assertEqual(len({g["lead_timbre"] for g in grid}), 5, "Each track chapter must have a distinct lead synth timbre")
        bpms = [g["bpm"] for g in grid]
        self.assertGreaterEqual(max(bpms) - min(bpms), 6)
        self.assertLessEqual(max(bpms) - min(bpms), 10)
        self.assertIn("ANTI-REPETITION & PROGRESSIVE EVOLUTION", pa_path.read_text(encoding="utf-8"))

        # 4. album_pipeline.py: finishing_soon HTML escapes '<15s' cleanly (prevents Telegram HTTP 400 Bad Request)
        pipe_mod = _load_module_from_path("album_pipeline_r13", SCRIPTS_DIR / "album_pipeline.py")
        t0 = 1_700_000_000.0
        snap_fin = {
            "album": "NEON VOLTAGE",
            "mode": "full",
            "total_tracks": 5,
            "phase": 1,
            "status": "processing",
            "detail": "Done",
            "started_at": t0 - 1500,
            "phase_started_at": t0 - 1500,
            "item_started_at": t0 - 5,
            "phase_items_total": 5,
            "phase_items_done": 5,
            "item_durations_sec": [250.0] * 5,
            "completed_phases": {},
        }
        card = pipe_mod.render_live_status_card(snap_fin, now=t0)
        self.assertIn("&lt;15s", card)
        self.assertNotIn("<15s", card)

    def test_14_multi_artist_r2_catalog_contracts(self):
        """Verify multi-artist R2 catalog config, synthetic multi-artist generation, and generated artists/ tree."""
        import shutil
        import tempfile

        r2_cfg_path = REPO_ROOT / "data" / "config" / "r2_catalog.json"
        self.assertTrue(r2_cfg_path.is_file(), "Missing data/config/r2_catalog.json")
        cfg = json.loads(r2_cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(cfg.get("bucket"), "hermes-music-catalog")
        self.assertTrue(str(cfg.get("public_base_url", "")).startswith("https://"))
        self.assertIn("voidride", cfg.get("artists", {}))

        sc_mod = _load_module_from_path("sync_catalog_r2_contract", SCRIPTS_DIR / "sync_catalog_r2.py")

        # Synthetic multi-artist discovery & repo markdown/JSON generation test (2 distinct artists!)
        tmp = Path(tempfile.mkdtemp(prefix="r2_cat_test_"))
        try:
            mus = tmp / "music"
            # Artist 1: VØIDRIDE release
            rel1 = mus / "releases" / "test-void-ep"
            (rel1 / "covers").mkdir(parents=True)
            (rel1 / "01_NIGHT_DRIVE_MASTER.flac").write_bytes(b"fLaC" + b"\x00" * 60000)
            (rel1 / "covers" / "album_cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 15000)
            (rel1 / "covers" / "01_NIGHT_DRIVE.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 15000)
            (rel1 / "release.json").write_text(json.dumps({
                "album": "TEST VOID EP",
                "artist": "VØIDRIDE",
                "status": "published",
                "tracks": ["NIGHT DRIVE"],
                "soundcloud": {"permalink": "https://soundcloud.com/ridethevoid/sets/test-void-ep"},
            }), encoding="utf-8")

            # Artist 2: Second artist ("neon-ghost") to verify multi-artist folder separation
            rel2 = mus / "releases" / "chrome-pulse"
            (rel2 / "covers").mkdir(parents=True)
            (rel2 / "01_LASER_DRIFT_MASTER.flac").write_bytes(b"fLaC" + b"\x00" * 60000)
            (rel2 / "covers" / "album_cover.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 15000)
            (rel2 / "release.json").write_text(json.dumps({
                "album": "CHROME PULSE",
                "artist": "NEON GHOST",
                "status": "release-ready",
                "tracks": ["LASER DRIFT"],
            }), encoding="utf-8")

            syn_cfg = {
                "bucket": "hermes-music-catalog",
                "public_base_url": "https://pub-test.r2.dev",
                "default_artist_slug": "voidride",
                "artists": {
                    "voidride": {"name": "VØIDRIDE", "profile_id": "vidride"},
                    "neon-ghost": {"name": "NEON GHOST", "profile_id": "neon-ghost"},
                },
            }
            cat = sc_mod.discover_catalog(mus, syn_cfg)
            self.assertEqual(len(cat["artists"]["voidride"]["albums"]), 1)
            self.assertEqual(len(cat["artists"]["neon-ghost"]["albums"]), 1)

            out_repo = tmp / "repo"
            gen = sc_mod.generate_repo_catalog(cat, repo_root=out_repo)
            self.assertEqual(gen["artists"], 2)
            self.assertEqual(gen["album_pages"], 2)
            self.assertTrue((out_repo / "artists" / "README.md").is_file())
            self.assertTrue((out_repo / "artists" / "voidride" / "albums" / "test-void-ep" / "README.md").is_file())
            self.assertTrue((out_repo / "artists" / "neon-ghost" / "albums" / "chrome-pulse" / "README.md").is_file())
            ep_md = (out_repo / "artists" / "voidride" / "albums" / "test-void-ep" / "README.md").read_text(encoding="utf-8")
            self.assertIn("https://pub-test.r2.dev/artists/voidride/albums/test-void-ep/audio/01_NIGHT_DRIVE_MASTER.flac", ep_md)
            self.assertIn("https://pub-test.r2.dev/artists/voidride/albums/test-void-ep/artwork/album_cover.jpg", ep_md)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # Verify actual committed repo artists/voidride catalog exists and references configured R2 base URL
        self.assertTrue((REPO_ROOT / "artists" / "README.md").is_file())
        self.assertTrue((REPO_ROOT / "artists" / "voidride" / "README.md").is_file())
        self.assertTrue((REPO_ROOT / "artists" / "voidride" / "catalog.json").is_file())
        vr_cat = json.loads((REPO_ROOT / "artists" / "voidride" / "catalog.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(vr_cat.get("albums", [])), 30)
        self.assertEqual(vr_cat.get("r2_bucket"), cfg["bucket"])

        # Verify sp2 automatic R2 backend detection, fail-closed secret guard & atomic GitHub push
        old_env = {k: os.environ.get(k) for k in ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "CLOUDFLARE_API_TOKEN")}
        orig_find_wr = sc_mod.find_wrangler_command
        try:
            for k in old_env:
                os.environ.pop(k, None)
            sc_mod.find_wrangler_command = lambda: None
            self.assertEqual(sc_mod.detect_r2_backend(), "none")
            os.environ["CLOUDFLARE_ACCOUNT_ID"] = "acct123"
            os.environ["CLOUDFLARE_API_TOKEN"] = "tok_test"
            self.assertEqual(sc_mod.detect_r2_backend(), "cf-api")
            # Fail-closed secret guard must abort before pushing any secret pattern
            synthetic_bad = b"token=" + b"gh" + b"p_" + (b"a" * 24)
            with self.assertRaises(RuntimeError):
                sc_mod._assert_no_secrets({"artists/bad.md": synthetic_bad})
        finally:
            sc_mod.find_wrangler_command = orig_find_wr
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # Verify album_pipeline.py & publish_release.py invoke sync_catalog_r2.py --auto without requiring wrangler
        ap_txt = (SCRIPTS_DIR / "album_pipeline.py").read_text(encoding="utf-8")
        pr_txt = (REPO_ROOT / "data" / "skills" / "music" / "soundcloud" / "scripts" / "publish_release.py").read_text(encoding="utf-8")
        self.assertIn("sync_catalog_r2.py", ap_txt)
        self.assertIn('"--auto"', ap_txt)
        self.assertIn("sync_catalog_r2.py", pr_txt)
        self.assertIn('"--auto"', pr_txt)

    def test_15_cover_title_rotation_warp_transparency_and_coherent_instruments(self):
        """Verify rotating per-album key color, 3-gradient <=10% transparency, <=5% centered warp + edge reach, and non-random instrument cohesion."""
        import shutil
        import tempfile
        from PIL import Image, ImageDraw

        # 1. overlay-title.py: consecutive albums rotate key color, 3 gradients, <=10% transparency, <=5% warp & centered
        ov_path = REPO_ROOT / "data" / "skills" / "creative" / "cover-title-overlay" / "scripts" / "overlay-title.py"
        ov_mirror = REPO_ROOT / "skills" / "creative" / "cover-title-overlay" / "scripts" / "overlay-title.py"
        self.assertEqual(
            ov_path.read_bytes(),
            ov_mirror.read_bytes(),
            "Both repo copies of overlay-title.py must remain byte-identical",
        )
        ov_mod = _load_module_from_path("overlay_title_r15", ov_path)
        self.assertAlmostEqual(ov_mod.MIN_FADE_TRANSPARENCY, 0.10, places=3)
        self.assertAlmostEqual(ov_mod.MAX_FADE_TRANSPARENCY, 0.35, places=3)
        self.assertAlmostEqual(ov_mod.MAX_TEXT_TRANSPARENCY, 0.35, places=3)
        self.assertAlmostEqual(ov_mod.MAX_WARP_RATIO, 0.05, places=3)
        self.assertAlmostEqual(ov_mod.MAX_EDGE_ALLOW_RATIO, 0.05, places=3)
        self.assertGreaterEqual(ov_mod.DEFAULT_BASE_OPACITY, 0.65)
        self.assertLessEqual(ov_mod.DEFAULT_BASE_OPACITY, 0.90)

        tmp = Path(tempfile.mkdtemp(prefix="test_overlay_r15_"))
        try:
            hist_file = tmp / "album_key_history.json"
            key_hues = []
            for idx, alb_title in enumerate(["VOID ENGINE", "SIGNAL DUST", "GLASS CORRIDOR"], 1):
                adir = tmp / f"album_{idx}"
                adir.mkdir()
                bg = adir / "album_cover_bg.png"
                im = Image.new("RGB", (720, 720), (8, 12, 20))
                dr = ImageDraw.Draw(im)
                dr.rectangle([40, 120, 680, 320], fill=(0, 225, 240))
                im.save(bg, "PNG")

                out = adir / "album_cover.png"
                # Intentionally test out-of-range opacity (0.50 -> must clamp into 10%-35% fade) and warp (0.18 -> must clamp to <=0.05)
                ov_mod.overlay_title(
                    str(bg),
                    alb_title,
                    output_path=str(out),
                    bottom=True,
                    auto_color=True,
                    opacity=0.50 if idx == 2 else None,
                    warp_ratio=0.18 if idx == 3 else ov_mod.DEFAULT_WARP_RATIO,
                    stacked=True,
                    is_album=True,
                    history_path=str(hist_file),
                )
                self.assertTrue(out.exists())
                pal = json.loads((adir / ".cover_palettes.json").read_text(encoding="utf-8"))
                entry = pal["album"]
                self.assertEqual(len(entry["stops_hex"]), 3, "Title must render a 3-stop gradient")
                self.assertGreaterEqual(len(set(entry["stops_hex"])), 3, "All 3 gradient stops must be visually distinct")
                self.assertTrue(entry.get("multiply_blend"), "Colored text fill must apply Multiply blend with underlying image")
                self.assertGreaterEqual(
                    entry["mean_transparency"],
                    0.10,
                    f"Gradient fade must be at least 10% transparent on {alb_title}: {entry['mean_transparency']}",
                )
                self.assertLessEqual(
                    entry["mean_transparency"],
                    0.35,
                    f"Gradient fade exceeded 35% cap on {alb_title}: {entry['mean_transparency']}",
                )
                self.assertLessEqual(entry["warp_ratio"], 0.05, f"Warp exceeded 5% cap on {alb_title}")
                self.assertLessEqual(
                    abs(entry["center_offset_px"]),
                    3.0,
                    f"Warped text drifted off-center on {alb_title}: {entry['center_offset_px']}px",
                )
                self.assertGreaterEqual(entry["width_coverage"], 0.88)
                self.assertGreaterEqual(entry["edge_left_ratio"], -0.05)
                self.assertGreaterEqual(entry["edge_right_ratio"], -0.05)
                key_hues.append(float(pal["_album_family"]["key_hue"]))

            self.assertGreaterEqual(
                ov_mod._hue_dist(key_hues[0], key_hues[1]),
                55.0,
                f"Consecutive albums 1->2 repeated key color: {key_hues}",
            )
            self.assertGreaterEqual(
                ov_mod._hue_dist(key_hues[1], key_hues[2]),
                55.0,
                f"Consecutive albums 2->3 repeated key color: {key_hues}",
            )
            self.assertGreaterEqual(
                ov_mod._hue_dist(key_hues[0], key_hues[2]),
                38.0,
                f"Albums 1 & 3 bounced back to same key color: {key_hues}",
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        # album_pipeline.py must pass 10%-35% gradient fade and multiply-strength flags cleanly
        ap_txt = (SCRIPTS_DIR / "album_pipeline.py").read_text(encoding="utf-8")
        self.assertNotIn("0.62 if is_album else 0.68", ap_txt)
        self.assertIn("--fade-min", ap_txt)
        self.assertIn("--fade-max", ap_txt)
        self.assertIn("--multiply-strength", ap_txt)

        # 2. Anti-randomness instrument cohesion in catalog_research.py
        cr_mod = _load_module_from_path("catalog_research_r15", SCRIPTS_DIR / "catalog_research.py")
        pal_volt = cr_mod.recommend_world_instrumentation_and_samples("NEON VOLTAGE", cover_visual="cyber neon circuit grid")
        self.assertNotEqual(pal_volt["default_placement"], "call_response")
        for inst_desc in pal_volt["extra_instruments"]:
            low_i = inst_desc.lower()
            self.assertNotIn("arpeggio", low_i)
            self.assertNotIn("sequence", low_i)

        noisy_inst = cr_mod.sanitize_non_random_layer_prompt(
            "Acid 303 dark resonant counter-arpeggio and rapid solo bell sequence in Dm",
            role="extra_instrument",
            key="Dm",
            bpm=148,
        )
        self.assertNotIn("arpeggio", noisy_inst.lower())
        self.assertNotIn("sequence", noisy_inst.lower())
        self.assertIn("Dm", noisy_inst)

        five_crowded = [
            {
                "track_number": i + 1,
                "title": f"CH {i + 1}",
                "key": "Dm",
                "bpm": 146,
                "stems": {
                    "main": {"prompt": "Witch-house bass main"},
                    "texture": {"prompt": "Minor chord progression pad in Dm"},
                    "extra_instrument": {"prompt": "Acid 303 counter-arpeggio solo", "placement": "call_response"},
                    "custom_sample": {"prompt": "Transformer relay snap", "placement": "turnarounds"},
                },
            }
            for i in range(5)
        ]
        cohesive = cr_mod.enforce_album_instrument_cohesion(five_crowded, max_extra_instrument_tracks=2, max_custom_sample_tracks=2)
        kept_inst = [t for t in cohesive if "extra_instrument" in t["stems"]]
        kept_samp = [t for t in cohesive if "custom_sample" in t["stems"]]
        self.assertLessEqual(len(kept_inst), 2, "Overcrowded 5/5 extra instruments must be capped")
        self.assertLessEqual(len(kept_samp), 2, "Overcrowded 5/5 custom samples must be capped")
        for t in kept_inst:
            self.assertNotEqual(t["stems"]["extra_instrument"]["placement"], "call_response")
            self.assertNotIn("arpeggio", t["stems"]["extra_instrument"]["prompt"].lower())
        for t in cohesive:
            self.assertIn("no chord changes", t["stems"]["texture"]["prompt"].lower())

        # 3. master-producer.py: Drop 1 uncluttered (0.00), pure-Python harmonic chroma shift & clash ducker
        mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
        mp_mod = _load_module_from_path("master_producer_r15", mp_path)
        for pl_name, pl_cfg in mp_mod.EXTRA_INSTRUMENT_PLACEMENTS.items():
            self.assertEqual(pl_cfg["drop"], 0.0, f"Placement '{pl_name}' must mute Drop 1 (0.0) so main stays clean")

        # Synthetic Dm triad chroma (D=2, F=5, A=9) vs stem shifted down by 3 semitones (B=11, D=2, F#=6)
        dm_chroma = [0.0] * 12
        dm_chroma[2], dm_chroma[5], dm_chroma[9] = 1.0, 0.85, 0.90
        shifted_stem = [0.0] * 12
        shifted_stem[11], shifted_stem[2], shifted_stem[6] = 1.0, 0.85, 0.90
        opt_st, opt_sc, zero_sc = mp_mod.compute_optimal_chroma_shift(dm_chroma, shifted_stem, main_key="Dm")
        self.assertEqual(opt_st, 3.0, f"Expected +3st harmonic lock recovery, got {opt_st}st")
        self.assertGreater(opt_sc, zero_sc + 0.30)

        # Harmonic clash frame ducker: 6 consonant frames followed by 6 tritone/semitone-clashing frames
        clash_chroma = [0.0] * 12
        clash_chroma[1], clash_chroma[3], clash_chroma[8] = 1.0, 0.9, 0.85
        main_frames = [dm_chroma] * 12
        stem_frames = [dm_chroma] * 6 + [clash_chroma] * 6
        gains, mean_sim = mp_mod.compute_harmonic_cohesion_gains(main_frames, stem_frames, stem_role="extra_instrument")
        self.assertEqual(len(gains), 12)
        self.assertGreaterEqual(gains[1], 0.95, "Consonant frames must pass cleanly")
        self.assertLessEqual(gains[10], 0.45, f"Clashing frames must be smoothly ducked, got {gains[10]}")
        self.assertGreater(mean_sim, 0.40)

        # Both copies of auto_processor.py stay byte-identical and carve side pocket for extra_instrument
        ap1 = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
        ap2 = REPO_ROOT / "dawagent" / "scripts" / "auto_processor.py"
        self.assertEqual(ap1.read_bytes(), ap2.read_bytes(), "Both repo copies of auto_processor.py must match")
        self.assertIn("stereotools=mlev=0.82:slev=1.18", ap1.read_text(encoding="utf-8"))

    def test_16_proposal_plain_english_theme_and_song_sound_descriptions(self):
        """Verify every album proposal carries a plain-English theme sentence + 5 per-song sound descriptions under Telegram's 4096-char limit."""
        propose_mod = _load_module_from_path("propose_albums_r16", SCRIPTS_DIR / "propose_albums.py")

        # 1. Explicit + fallback normalization of theme_plain and 5 track_sounds
        raw_explicit = {
            "album": "IRON TIDE",
            "subgenre": "witch-house bass / dark west coast 808",
            "bpm": "134-140",
            "key": "Fm",
            "visual": "Wet dark coastal pier at midnight with fog lights",
            "theme_plain": "Midnight drive along a foggy harbor pier with heavy sliding bass and moody synths. Extra second sentence should trim.",
            "track_sounds": [
                "IRON TIDE: Slow eerie intro dropping into booming sliding bass and echoing drums.",
                "Faster late-night cruise with punchy kicks and sharp dark synth melodies.",
                "Deep hypnotic groove with haunting bowed cello swells and booming low end.",
                "Spacious midnight beat with cold echoing bell notes over rolling bass.",
                "Widescreen finale where layered synths build up and fade smoothly into silence.",
            ],
            "tracks": ["IRON TIDE", "HARBOR GLIDE", "PIER SHADOW", "SALT ECHO", "OUTER WAKE"],
            "signature_instruments": ["slow bowed cello", "muted low brass"],
            "signature_samples": ["iron chain strike", "sonar ping"],
        }
        propose_mod.ensure_plain_proposal_descriptions(raw_explicit)
        self.assertNotIn("Extra second sentence", raw_explicit["theme_plain"], "theme_plain must be strictly 1 crisp sentence")
        self.assertEqual(len(raw_explicit["track_sounds"]), 5)
        self.assertFalse(raw_explicit["track_sounds"][0].startswith("IRON TIDE:"), "Leading track title prefix must be stripped")

        # Missing fields fallback cleanly
        raw_missing = {
            "album": "GLASS RIDGE",
            "subgenre": "witch-house bass / dark west coast 808",
            "bpm": "132-138",
            "key": "Cm",
            "visual": "Obsidian canyon overlook bathed in cold silver moonlight",
            "tracks": ["RIDGE LINE", "COLD DROP", "HOLLOW PASS", "MIRROR DRIFT", "VALLEY FADE"],
        }
        propose_mod.ensure_plain_proposal_descriptions(raw_missing)
        self.assertGreater(len(raw_missing["theme_plain"]), 20)
        self.assertEqual(len(raw_missing["track_sounds"]), 5)
        self.assertEqual(len(set(raw_missing["track_sounds"])), 5, "All 5 fallback song sound arcs must be distinct")

        # 2. Full 5-album Telegram card (worst-case verbose + low-credits warning) stays strictly < 4096 chars
        verbose_props = []
        for idx in range(1, 6):
            verbose_props.append({
                "album": f"MIDNIGHT SECTOR {idx}",
                "subgenre": "witch-house bass / dark west coast 808",
                "bpm": "134-142",
                "key": "Fm",
                "visual": "Vast rain-slicked brutalist coastal breakwater glowing under misty sodium lamps",
                "theme_plain": f"Moody late-night journey across storm-soaked coastal architecture {idx} with deep gliding bass and ghostly analog synths.",
                "track_sounds": [
                    f"Slow brooding opening on album {idx} that slams into heavy gliding bass and wide echoing drums.",
                    f"Faster midnight highway bounce on album {idx} with snappy kicks and sharp detuned synth hooks.",
                    f"Deep cavernous centerpiece on album {idx} with dark cello swells and heavy rumbling low end.",
                    f"Spacious late-night groove on album {idx} with eerie echoing bells floating over thick rolling bass.",
                    f"Widescreen finale on album {idx} where layered synths rise and smoothly fade into quiet mist.",
                ],
                "tracks": [f"OPENING {idx}", f"CRUISE {idx}", f"CAVERN {idx}", f"CORRIDOR {idx}", f"FINALE {idx}"],
                "signature_instruments": ["slow sustained dark bowed cello", "sparse resonant glass harmonic swell"],
                "signature_samples": ["wet rusted iron mooring chain strike", "distant submarine sonar hull ping"],
            })
        low_budget = {
            "ok": True,
            "usd": 6.0,
            "diem": 0.0,
            "total_usd": 6.0,
            "avg_tracks_total": 15.80,
            "avg_covers_cost": 0.52,
            "optional_layers_buffer": 0.63,
            "avg_album_cost": 16.32,
            "avg_album_cost_buffered": 16.95,
            "completable_tracks": 1,
            "shortfall": 10.95,
            "sufficient": False,
        }
        card = propose_mod.format_proposals_message(verbose_props, low_budget)
        self.assertLess(len(card), 4096, f"Verbose 5-album card exceeded Telegram 4096 limit ({len(card)} chars)")
        self.assertEqual(card.count("💬 "), 5, "Every album proposal must show 1 plain-English theme sentence (💬)")
        for idx in range(1, 6):
            self.assertIn(f"1. *OPENING {idx}* —", card)
            self.assertIn(f"5. *FINALE {idx}* —", card)

        # 3. album_pipeline.py passes theme_plain & track_sounds forward into production brief, and patch_gateway.py renders them on selection
        ap_txt = (SCRIPTS_DIR / "album_pipeline.py").read_text(encoding="utf-8")
        self.assertIn('proposal.get("theme_plain")', ap_txt)
        self.assertIn('proposal.get("track_sounds")', ap_txt)
        gw_txt = (SCRIPTS_DIR / "patch_gateway.py").read_text(encoding="utf-8")
        self.assertIn('chosen.get("theme_plain")', gw_txt)
        self.assertIn('chosen.get("track_sounds")', gw_txt)

    def test_17_sample_review_more_edits_and_full_album_upgrade_contracts(self):
        """Verify sample-aware Phase 3 buttons, More Edits menu, sample edit carryover, upgrade_full/remake_full, and gateway helper ordering."""
        pipe_mod = _load_module_from_path("album_pipeline_r17", SCRIPTS_DIR / "album_pipeline.py")
        tracks = [
            {"track": i, "title": nm}
            for i, nm in enumerate(["COIN GRAVE", "CRT CANDLES", "JOYSTICK RITE", "PIXEL WAKE", "GAME OVER"], 1)
        ]

        # 1. Sample mode keyboard leads with Produce Full Versions + More Edits + Reproduce Whole Album
        kb_sample = pipe_mod.build_song_review_keyboard(tracks, mode="sample")
        flat_sample = [b["callback_data"] for row in kb_sample for b in row]
        self.assertEqual(kb_sample[0][0]["callback_data"], "ap:songs:upgrade_full")
        self.assertIn("ap:songs:more_edits:all", flat_sample)
        self.assertIn("ap:songs:album_menu", flat_sample)
        self.assertIn("ap:songs:multi_start", flat_sample)
        self.assertIn("ap:songs:reject", flat_sample)
        self.assertNotIn("ap:songs:approve", flat_sample, "Sample mode must lead with upgrade_full, not raw approve")

        # Full mode keyboard still leads with Approve All Songs AND includes More Edits + Reproduce Whole Album
        kb_full = pipe_mod.build_song_review_keyboard(tracks, mode="full")
        flat_full = [b["callback_data"] for row in kb_full for b in row]
        self.assertEqual(kb_full[0][0]["callback_data"], "ap:songs:approve")
        self.assertIn("ap:songs:more_edits:all", flat_full)
        self.assertIn("ap:songs:reject", flat_full)

        # 2. parse_song_fix_flag recognizes upgrade_full, remake_full, remake_samples & aliases
        p_up = pipe_mod.parse_song_fix_flag("songs_fix", json.dumps({"mode": "upgrade_full", "targets": "all", "feedback": "harder 808 glides"}), total_tracks=5)
        self.assertEqual(p_up["mode"], "upgrade_full")
        self.assertEqual(p_up["targets"], [1, 2, 3, 4, 5])
        p_rf = pipe_mod.parse_song_fix_flag("songs_fix", json.dumps({"mode": "remake_full", "targets": "all", "feedback": "darker witch-house"}), total_tracks=5)
        self.assertEqual(p_rf["mode"], "remake_full")
        self.assertEqual(p_rf["targets"], [1, 2, 3, 4, 5])
        p_rs = pipe_mod.parse_song_fix_flag("songs_fix", json.dumps({"mode": "reproduce_samples", "targets": "all", "feedback": "slower groove"}), total_tracks=5)
        self.assertEqual(p_rs["mode"], "remake_samples")

        # 3. Sample adjustment tracking & consolidated full-album revision builder
        prop = {"album": "ARCADE MAUSOLEUM", "brief": "Dark witch-house bass in Fm."}
        pipe_mod._record_sample_adjustment(prop, "remaster", [1, 3], "Way more sub-bass")
        pipe_mod._record_sample_adjustment(prop, "redo", [2], "Tighter less random instruments")
        self.assertEqual(len(prop["sample_adjustments"]), 2)
        rev = pipe_mod._build_sample_to_full_revision_note(prop, extra_feedback="Keep the heavy drop bounce", tracklist=tracks)
        self.assertIn("COIN GRAVE", rev)
        self.assertIn("CRT CANDLES", rev)
        self.assertIn("Way more sub-bass", rev)
        self.assertIn("Keep the heavy drop bounce", rev)

        # 4. patch_gateway.py defines _write_song_fix_flag BEFORE songs:upgrade_full_now & wires all new callbacks
        gw_txt = (SCRIPTS_DIR / "patch_gateway.py").read_text(encoding="utf-8")
        for marker in (
            "songs:upgrade_full",
            "songs:upgrade_full_now",
            "songs:more_edits:",
            "more_edit_apply:",
            "reject_mode:",
            "reject_full_preset:",
            "reject_sample_preset:",
            "songs:approve_force",
        ):
            self.assertIn(marker, gw_txt, f"patch_gateway.py missing handler marker '{marker}'")
        idx_def_wsf = gw_txt.find("def _write_song_fix_flag(")
        idx_call_up = gw_txt.find('_write_song_fix_flag("upgrade_full"')
        self.assertGreater(idx_def_wsf, 0)
        self.assertGreater(idx_call_up, idx_def_wsf, "_write_song_fix_flag must be defined before songs:upgrade_full_now calls it")

    def test_18_phase1_binds_newest_full_production_dirs_not_stale_samples(self):
        """Regression test: Phase 1 binds authoritative/newest full production dirs (never oldest 20s samples) & Phase 2 rejects stale/short masters."""
        pipe_mod = _load_module_from_path("album_pipeline_r18", SCRIPTS_DIR / "album_pipeline.py")
        titles = ["COIN GRAVE", "CRT CANDLES", "JOYSTICK RITE", "PIXEL WAKE", "GAME OVER"]
        old_stamps = ["20261224_192844", "20261224_193029", "20261224_193219", "20261224_193406", "20261224_193552"]
        new_stamps = ["20261224_220038", "20261224_220538", "20261224_220946", "20261224_221707", "20261224_222211"]

        with tempfile.TemporaryDirectory() as td:
            prod_root = Path(td) / "productions"
            prod_root.mkdir()
            old_dirs, new_dirs = [], []
            now_ts = time.time()

            for idx, ts in enumerate(old_stamps):
                d = prod_root / f"{ts}_arcade-mausoleum-dark"
                (d / "daw_stems").mkdir(parents=True)
                mp3 = d / f"master_{ts}.mp3"
                flac = d / f"master_{ts}.flac"
                wav = d / "daw_stems" / "01_main.wav"
                for p in (mp3, flac, wav):
                    p.write_bytes(b"OLD_SAMPLE_" * 200)
                    os.utime(str(p), (now_ts - 7200 + idx, now_ts - 7200 + idx))
                old_dirs.append(str(d))

            for idx, ts in enumerate(new_stamps):
                d = prod_root / f"{ts}_arcade-mausoleum-dark"
                (d / "daw_stems").mkdir(parents=True)
                mp3 = d / f"master_{ts}.mp3"
                flac = d / f"master_{ts}.flac"
                wav = d / "daw_stems" / "01_main.wav"
                for p in (mp3, flac, wav):
                    p.write_bytes(b"NEW_FULL_TRACK_" * 200)
                    os.utime(str(p), (now_ts - 10 + idx, now_ts - 10 + idx))
                new_dirs.append(str(d))

            # Case A: Authoritative batch_data JSON from produce-album.py binds exact 22:00 full dirs + keys
            batch_json_tl = [
                {"number": i + 1, "title": titles[i], "bpm": 140 + i, "key": "Fm" if i != 3 else "Cm", "production_dir": new_dirs[i]}
                for i in range(5)
            ]
            tl_a = [{"track": i + 1, "title": titles[i], "bpm": str(140 + i), "cost": "3.20"} for i in range(5)]
            pipe_mod.bind_phase1_production_dirs(
                tl_a,
                "arcade-mausoleum",
                produced_batch_tracklist=batch_json_tl,
                productions_base=str(prod_root),
                min_mtime=now_ts - 60,
                expected_mode="full",
                force_fresh=True,
            )
            self.assertEqual([t["production_dir"] for t in tl_a], new_dirs)
            self.assertEqual(tl_a[3]["key"], "Cm")

            # Case B: Fallback without batch JSON still selects fresh dirs (min_mtime) — never old samples
            tl_b = [{"track": i + 1, "title": titles[i], "bpm": str(140 + i), "cost": "3.20"} for i in range(5)]
            pipe_mod.bind_phase1_production_dirs(
                tl_b,
                "arcade-mausoleum",
                produced_batch_tracklist=None,
                productions_base=str(prod_root),
                min_mtime=now_ts - 60,
                expected_mode="full",
                force_fresh=True,
            )
            self.assertEqual([t["production_dir"] for t in tl_b], new_dirs)

            # Case C: Pure disk fallback (min_mtime=None, batch=None) takes NEWEST slice [-5:], never oldest [:5]
            tl_c = [{"track": i + 1, "title": titles[i], "bpm": str(140 + i), "cost": "3.20"} for i in range(5)]
            pipe_mod.bind_phase1_production_dirs(
                tl_c,
                "arcade-mausoleum",
                produced_batch_tracklist=None,
                productions_base=str(prod_root),
                min_mtime=None,
                expected_mode="full",
                force_fresh=True,
            )
            self.assertEqual([t["production_dir"] for t in tl_c], new_dirs)

            # Case D: _is_daw_master_usable rejects stale master (older than prod_dir) AND short (<60s) master in full mode
            stale_master = Path(td) / "coin_grave_MASTER.flac"
            stale_master.write_bytes(b"FLAC_DATA_" * 2000)
            os.utime(str(stale_master), (now_ts - 3600, now_ts - 3600))
            self.assertFalse(
                pipe_mod._is_daw_master_usable(str(stale_master), {"production_dir": new_dirs[0]}, mode="full"),
                "Master older than current production_dir must be rejected",
            )

            fresh_short_master = Path(td) / "short_MASTER.flac"
            fresh_short_master.write_bytes(b"FLAC_DATA_" * 2000)
            os.utime(str(fresh_short_master), (now_ts + 30, now_ts + 30))
            orig_probe = pipe_mod._probe_audio_duration
            try:
                pipe_mod._probe_audio_duration = lambda p: 20.04
                self.assertFalse(
                    pipe_mod._is_daw_master_usable(str(fresh_short_master), {"production_dir": new_dirs[0]}, mode="full"),
                    "20s sample master must be rejected in full mode",
                )
                self.assertTrue(
                    pipe_mod._is_daw_master_usable(str(fresh_short_master), {"production_dir": new_dirs[0]}, mode="sample"),
                    "20s sample master is acceptable in sample mode",
                )
                pipe_mod._probe_audio_duration = lambda p: 220.05
                self.assertTrue(
                    pipe_mod._is_daw_master_usable(str(fresh_short_master), {"production_dir": new_dirs[0]}, mode="full"),
                    "Fresh 220s full master must be accepted in full mode",
                )
            finally:
                pipe_mod._probe_audio_duration = orig_probe

    def test_19_daw_receipt_completion_wait_and_sample_cost_separation(self):
        """Verify Phase 2 waits for valid fresh production_receipt.json (closing mid-write race) and live status card cleanly separates sample vs. full spend."""
        pipe_mod = _load_module_from_path("album_pipeline_r19", SCRIPTS_DIR / "album_pipeline.py")

        # 1. DAWAGENT export completion sentinel checks
        with tempfile.TemporaryDirectory() as td:
            exp_dir = Path(td) / "arcade-mausoleum-game_over"
            exp_dir.mkdir()
            flac = exp_dir / "arcade-mausoleum-game_over_MASTER.flac"
            mp3 = exp_dir / "arcade-mausoleum-game_over_MASTER.mp3"
            rcpt = exp_dir / "production_receipt.json"
            submit_ts = time.time()

            # FLAC exists (>10KB) while ffmpeg is still flushing — NO receipt yet => MUST return False!
            flac.write_bytes(b"FLAC_STREAM_" * 2000)
            self.assertFalse(
                pipe_mod._is_daw_export_complete(str(exp_dir), str(flac), str(mp3), min_mtime=submit_ts),
                "Must NOT declare export complete before production_receipt.json exists",
            )

            # Stale receipt from an older take (mtime < submit_ts - 2) => MUST return False!
            rcpt.write_text(json.dumps({"status": "processed"}), encoding="utf-8")
            os.utime(str(rcpt), (submit_ts - 600, submit_ts - 600))
            self.assertFalse(
                pipe_mod._is_daw_export_complete(str(exp_dir), str(flac), str(mp3), min_mtime=submit_ts),
                "Must reject stale production_receipt.json older than handoff submit timestamp",
            )

            # Partially written / corrupt receipt JSON => MUST return False!
            rcpt.write_text('{"status": "proc', encoding="utf-8")
            os.utime(str(rcpt), (submit_ts + 5, submit_ts + 5))
            self.assertFalse(
                pipe_mod._is_daw_export_complete(str(exp_dir), str(flac), str(mp3), min_mtime=submit_ts),
                "Must reject partially flushed invalid JSON receipt",
            )

            # Fresh valid JSON receipt + full non-empty MP3 => MUST return True!
            mp3.write_bytes(b"MP3_STREAM_" * 500)
            rcpt.write_text(json.dumps({"status": "processed", "session": "arcade-mausoleum-game_over"}), encoding="utf-8")
            os.utime(str(rcpt), (submit_ts + 10, submit_ts + 10))
            self.assertTrue(
                pipe_mod._is_daw_export_complete(str(exp_dir), str(flac), str(mp3), min_mtime=submit_ts),
                "Valid fresh FLAC + MP3 + production_receipt.json must pass completion check",
            )

        # 2. Sample vs. Full-Album cost separation & Telegram status card rendering
        st = {
            "mode": "sample",
            "costs": {
                "track_production": 6.40,
                "track_redos": 8.30,
                "llm_passes": 0.0,
                "redo_count": 5,
            },
        }
        archived = pipe_mod.archive_sample_costs_for_full_upgrade(st)
        self.assertAlmostEqual(archived, 14.70, places=2)
        self.assertEqual(st["costs"]["track_production"], 0.0)
        self.assertEqual(st["costs"]["track_redos"], 0.0)
        self.assertEqual(st["costs"]["redo_count"], 0)
        self.assertAlmostEqual(st["costs"]["sample_preview_spend"], 14.70, places=2)

        # Now accumulate full-album production spend ($16.22 + $0.08 LLM = $16.30)
        st["costs"]["track_production"] = 16.22
        st["costs"]["llm_passes"] = 0.08
        brk = pipe_mod.compute_live_cost_breakdown(st)
        self.assertAlmostEqual(brk["full_cost"], 16.30, places=2)
        self.assertAlmostEqual(brk["sample_cost"], 14.70, places=2)
        self.assertAlmostEqual(brk["total_cost"], 31.00, places=2)
        self.assertAlmostEqual(pipe_mod.get_total_cost(st), 31.00, places=2)

        card = pipe_mod.render_live_status_card({
            "album": "ARCADE MAUSOLEUM",
            "mode": "full",
            "phase": 3,
            "status": "waiting_review",
            "total_tracks": 5,
            "started_at": time.time() - 600,
            "phase_started_at": time.time() - 10,
            "live_cost": brk["full_cost"],
            "sample_cost": brk["sample_cost"],
            "completed_phases": {"1": 1800, "2": 320},
        })
        self.assertIn("Full Album Spend:</b> $16.30 USD", card)
        self.assertIn("prior samples: $14.70", card)
        self.assertIn("total: $31.00", card)

    def test_20_cover_title_multiply_fade_and_opposite_smallest_colors(self):
        """Verify text Multiply blend reacts to underlying image pixels, gradient fades 10%-35%, and gradient range uses opposite (+180°) of smallest represented colors."""
        from PIL import Image, ImageDraw
        ov_path_1 = REPO_ROOT / "data" / "skills" / "creative" / "cover-title-overlay" / "scripts" / "overlay-title.py"
        ov_path_2 = REPO_ROOT / "skills" / "creative" / "cover-title-overlay" / "scripts" / "overlay-title.py"
        self.assertEqual(ov_path_1.read_bytes(), ov_path_2.read_bytes(), "Both repo copies of overlay-title.py must stay byte-identical")
        ov_mod = _load_module_from_path("overlay_title_r20", ov_path_1)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            # 1. Construct cover with dominant warm amber (~35°), medium cyan (~190°),
            #    and tiny minority green (~125°) + tiny teal (~165°) accents.
            bg = tdir / "album_cover_bg.png"
            im = Image.new("RGB", (640, 640), (220, 145, 30))  # Dominant warm amber (~37°)
            dr = ImageDraw.Draw(im)
            # Dark bottom-right half vs bright warm bottom-left half so Multiply modulation is measurable
            dr.rectangle([320, 320, 640, 640], fill=(14, 18, 28))
            dr.rectangle([0, 0, 640, 200], fill=(10, 180, 220))  # Secondary cyan (~190°)
            # Smallest represented accent patches: emerald green (~125°) & mint-teal (~165°)
            dr.rectangle([20, 220, 72, 272], fill=(20, 210, 45))   # ~127° -> opposite ~307° (magenta)
            dr.rectangle([90, 220, 152, 276], fill=(15, 220, 170)) # ~165° -> opposite ~345° (crimson-rose)
            im.save(bg, "PNG")

            opp_info = ov_mod.extract_smallest_color_opposite_hues(str(bg))
            small_hues = opp_info["smallest_source_hues"]
            opp_hues = opp_info["opposite_hues"]
            self.assertGreaterEqual(len(small_hues), 2)
            # Smallest represented color must be one of the tiny green/teal patches (~120°-170°), NOT dominant amber (~35°)
            self.assertTrue(
                any(110.0 <= h <= 175.0 for h in small_hues[:2]),
                f"Expected smallest represented hues in 110°-175° minority patches, got {small_hues}",
            )
            # Opposite of that smallest hue must be exact +180° (within 1°)
            self.assertLessEqual(ov_mod._hue_dist(opp_hues[0], (small_hues[0] + 180.0) % 360.0), 1.0)

            # 2. Render with Multiply ON vs OFF and verify pixel-level underlying-image modulation + 10%-35% fade
            hist = tdir / "hist.json"
            out_mult = tdir / "album_cover.png"
            out_flat = tdir / "album_cover_nomult.png"
            ov_mod.overlay_title(
                str(bg),
                "BLACK TIDE CASINO",
                output_path=str(out_mult),
                bottom=True,
                auto_color=True,
                stacked=True,
                is_album=True,
                history_path=str(hist),
                multiply_blend=True,
            )
            ov_mod.overlay_title(
                str(bg),
                "BLACK TIDE CASINO",
                output_path=str(out_flat),
                bottom=True,
                auto_color=True,
                stacked=True,
                is_album=True,
                history_path=str(hist),
                multiply_blend=False,
            )

            pal = json.loads((tdir / ".cover_palettes.json").read_text(encoding="utf-8"))
            entry = pal["album"]
            self.assertTrue(entry["multiply_blend"])
            self.assertGreaterEqual(entry["fade_min_transparency"], 0.095, f"Fade min below 10%: {entry}")
            self.assertLessEqual(entry["fade_min_transparency"], 0.14, f"Fade min drifted too high: {entry}")
            self.assertGreaterEqual(entry["fade_max_transparency"], 0.30, f"Fade max did not reach ~35%: {entry}")
            self.assertLessEqual(entry["fade_max_transparency"], 0.36, f"Fade max exceeded 35%: {entry}")
            self.assertTrue(
                any(ov_mod._hue_dist(entry["primary_hue"], oh) <= 22.0 for oh in opp_hues[:3]),
                f"Primary gradient hue {entry['primary_hue']} not anchored to opposite of smallest hues {opp_hues[:3]}",
            )

            # Verify Multiply output differs measurably from non-Multiply over the dark bottom-right text half
            im_m = Image.open(out_mult).convert("RGB").crop((340, 420, 610, 610))
            im_f = Image.open(out_flat).convert("RGB").crop((340, 420, 610, 610))
            mean_m = sum(sum(im_m.getpixel((x, y))) for y in range(0, im_m.height, 4) for x in range(0, im_m.width, 4))
            mean_f = sum(sum(im_f.getpixel((x, y))) for y in range(0, im_f.height, 4) for x in range(0, im_f.width, 4))
            self.assertLess(
                mean_m,
                mean_f * 0.92,
                f"Multiply blend over dark half should visibly darken/fit text into dark background (mult={mean_m} vs flat={mean_f})",
            )

    def test_21_venice_catalog_audit_and_auto_heal_contracts(self):
        """Verify Venice catalog audit distinguishes primary vs. fallback deprecations, auto-heal prunes/promotes/backfills cleanly, and CI isolates catalog-only commits."""
        reg = model_registry.load_registry(str(CONFIG_DIR / "model_registry.json"))

        # 1. Build synthetic live catalog with all current registered models online
        live_all = {}
        for spec in reg["roles"].values():
            live_all[spec["primary"]] = {"id": spec["primary"], "offline": False}
            for fb in spec.get("fallbacks", []):
                live_all[fb] = {"id": fb, "offline": False}
        for pool in model_registry.CURATED_MODALITY_BACKFILLS.values():
            for mid in pool:
                live_all[mid] = {"id": mid, "offline": False}

        clean_audit = model_registry.audit_registry_against_catalog(reg, live_all)
        self.assertTrue(clean_audit["healthy_for_production"])
        self.assertTrue(clean_audit["strictly_clean"])

        # 2. Simulate upstream deprecation of 1 backup fallback ('z-ai-glm-5-4'):
        #    production stays healthy (primary + other fallbacks live), strictly_clean becomes False
        cat_drop_fb = dict(live_all)
        cat_drop_fb.pop("z-ai-glm-5-4", None)
        fb_audit = model_registry.audit_registry_against_catalog(reg, cat_drop_fb)
        self.assertTrue(fb_audit["healthy_for_production"], "Single deprecated backup fallback must NOT fail healthy_for_production")
        self.assertFalse(fb_audit["strictly_clean"])
        self.assertTrue(any("z-ai-glm-5-4" in x for x in fb_audit["missing_fallbacks"]))

        healed_fb, ch_fb = model_registry.heal_registry_against_catalog(reg, cat_drop_fb)
        self.assertGreater(len(ch_fb), 0)
        after_fb = model_registry.audit_registry_against_catalog(healed_fb, cat_drop_fb)
        self.assertTrue(after_fb["strictly_clean"], f"Auto-healed registry still had issues: {after_fb}")
        ok_schema, errs_schema = model_registry.validate_registry_schema(healed_fb)
        self.assertTrue(ok_schema, f"Auto-healed registry failed schema validation: {errs_schema}")

        # 3. Simulate primary model going offline ('claude-sonnet-5-5' offline=True):
        #    audit MUST flag healthy_for_production=False, and auto-heal MUST promote first live fallback
        cat_dead_prim = json.loads(json.dumps(live_all))
        cat_dead_prim["claude-sonnet-5-5"]["offline"] = True
        prim_audit = model_registry.audit_registry_against_catalog(reg, cat_dead_prim)
        self.assertFalse(prim_audit["healthy_for_production"])
        self.assertTrue(any("claude-sonnet-5-5" in x for x in prim_audit["missing_primaries"]))

        healed_prim, ch_prim = model_registry.heal_registry_against_catalog(reg, cat_dead_prim)
        self.assertGreater(len(ch_prim), 0)
        self.assertNotEqual(healed_prim["roles"]["llm.research"]["primary"], "claude-sonnet-5-5")
        self.assertTrue(model_registry.audit_registry_against_catalog(healed_prim, cat_dead_prim)["strictly_clean"])

        # 4. CI workflow & daily self-heal workflow contracts
        ci_txt = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("STRICT_LIVE_VENICE_FALLBACKS", ci_txt)
        self.assertIn("artists/", ci_txt)
        heal_wf = REPO_ROOT / ".github" / "workflows" / "venice-model-health.yml"
        self.assertTrue(heal_wf.is_file(), "Missing daily self-healing workflow .github/workflows/venice-model-health.yml")
        heal_txt = heal_wf.read_text(encoding="utf-8")
        self.assertIn("--sync-deprecated --write-local", heal_txt)
        self.assertIn("STRICT_LIVE_VENICE_FALLBACKS", heal_txt)
        self.assertIn("gh pr merge", heal_txt)
        self.assertIn("model_registry|venice_catalog_snapshot", heal_txt)

        # 5. recursive_sp2_update.py models are governed by model_registry.json (auto-healed daily)
        self.assertIn("llm.self_heal_architect", reg["roles"])
        self.assertIn("llm.self_heal_coder", reg["roles"])
        rsu_mod = _load_module_from_path("recursive_sp2_update_r21", SCRIPTS_DIR / "recursive_sp2_update.py")
        arch_chain = rsu_mod.get_architect_chain(str(CONFIG_DIR / "model_registry.json"))
        coder_chain = rsu_mod.get_coder_chain(str(CONFIG_DIR / "model_registry.json"))
        self.assertEqual(arch_chain[0], reg["roles"]["llm.self_heal_architect"]["primary"])
        self.assertEqual(coder_chain[0], reg["roles"]["llm.self_heal_coder"]["primary"])
        self.assertGreaterEqual(len(arch_chain), 3)
        self.assertGreaterEqual(len(coder_chain), 3)


if __name__ == "__main__":
    unittest.main()
