#!/usr/bin/env python3
"""
Tier 2 Hermetic E2E Pipeline & Model-Scout Suite ($0.00 API Spend).

Spins up a contract-strict local Mock Venice AI HTTP server and exercises:
  1. Strict 5-proposal generation, deduplication, and low-credit gate in propose_albums.py.
  2. Weekly Venice Model Scout catalog diffing, deprecated-fallback auto-healing, and canary promotion.
  3. Closed-loop 7-day telemetry & LUFS QC aggregation in model_feedback_collector.py.
  4. Full 2-pass -10.0 LUFS / -0.8 dBTP studio audio stem premix + mastering via auto_processor.py & ffmpeg.
"""

import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "data" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))


def _load_module(mod_name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {file_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOCK_PROPOSALS_BATCH = [
    # 1. Duplicate/exhausted word ("BASEMENT") -> must be rejected by validate_proposal!
    {
        "album": "BASEMENT ECHO",
        "tracks": ["NIGHT ONE", "NIGHT TWO", "NIGHT THREE", "NIGHT FOUR", "NIGHT FIVE"],
        "bpm": "136",
        "key": "Dm",
        "subgenre": "california bass",
        "visual": "A dark coastal cliff highway overlooking churning Pacific surf under fog",
        "brief": "Heavy gliding 808 sub-bass and detuned analog brass hooks.",
    },
    # 5 distinct valid 2-word ALL CAPS concepts -> must all be accepted to reach 5/5!
    {
        "album": "CLIFF SURGE",
        "tracks": ["FOG TIDE", "PACIFIC GLIDE", "SALT DRIFT", "BREAKWATER SUB", "HEADLAND PULSE"],
        "bpm": "138",
        "key": "Dm",
        "subgenre": "california bass / nightride trap",
        "visual": "Midnight coastal cliff highway above crashing Pacific surf with wet guardrails",
        "brief": "Detuned brass earworm hook within 8s dropping into gliding West Coast 808s.",
    },
    {
        "album": "SOLAR MIRAGE",
        "tracks": ["MIRROR FIELD", "DESERT ARC", "THERMAL DROP", "DUNE STATIC", "ALKALI CROWN"],
        "bpm": "142",
        "key": "Fm",
        "subgenre": "west coast bass / witch house",
        "visual": "Concentric solar mirror heliostat array in Mojave desert under cold moonlight",
        "brief": "Haunted vocal-chop motif over sub-rattling portamento 808 slides.",
    },
    {
        "album": "HARBOR OBSIDIAN",
        "tracks": ["KEEL WAKE", "MARINA SHADOW", "BILGE HUM", "ANCHOR CHAIN", "JETTY CROWN"],
        "bpm": "132",
        "key": "Cm",
        "subgenre": "melodic nightride trap",
        "visual": "Stealth black hull docked in an empty industrial marina with oil-slick water",
        "brief": "Plucked glass bell hook opening into cavernous half-time nightride bass.",
    },
    {
        "album": "HANGAR VORTEX",
        "tracks": ["FUSELAGE SHELL", "TURBINE SIGH", "TARMAC FROST", "AILERON DRIFT", "RUNWAY ZERO"],
        "bpm": "146",
        "key": "Gm",
        "subgenre": "hyperspatial nightride bass",
        "visual": "Vast derelict aerospace hangar with rain blowing across polished hangar floor",
        "brief": "Aggressive Reese bass switch-ups paired with crisp snap snares.",
    },
    {
        "album": "CANYON TURBINE",
        "tracks": ["SPILLWAY MIST", "PENSTOCK ROAR", "INTAKE GATE", "WEIR SHADOW", "RESERVOIR DEEP"],
        "bpm": "128",
        "key": "Ebm",
        "subgenre": "dark west coast phonk",
        "visual": "Brutalist concrete dam intake towers rising out of black mountain reservoir",
        "brief": "Hypnotic metallic bell lead and thunderous linear-loudness 808 drops.",
    },
]


class _StrictVeniceMockHandler(BaseHTTPRequestHandler):
    """Contract-strict Mock Venice AI API enforcing real Venice parameter rules."""

    server_state = {
        "balance_usd": 6.00,  # Intentionally < $16.32 to test low-credit shortfall gate!
        "catalog": {},
    }

    def log_message(self, fmt, *args):
        pass  # Keep test output clean

    def _send_json(self, code: int, payload: dict):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/v1/models"):
            items = []
            for mid, spec in self.server_state["catalog"].items():
                items.append({
                    "id": mid,
                    "type": spec.get("type", "text"),
                    "model_spec": {
                        "pricing": spec.get("pricing", {}),
                        "capabilities": spec.get("capabilities", {}),
                        "constraints": spec.get("constraints", {}),
                    },
                })
            self._send_json(200, {"data": items})
            return

        if self.path.startswith("/api/v1/api_keys/rate_limits"):
            self._send_json(
                200,
                {
                    "data": {
                        "balances": {
                            "USD": self.server_state["balance_usd"],
                            "DIEM": 0.0,
                            "BUNDLED_CREDITS": 0.0,
                        }
                    }
                },
            )
            return

        self._send_json(404, {"error": f"Unknown GET {self.path}"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw_req = self.rfile.read(length) if length else b""
        ctype = self.headers.get("Content-Type", "")
        if "multipart/form-data" in ctype:
            body = {}
        else:
            body = json.loads(raw_req.decode("utf-8")) if raw_req else {}

        if self.path == "/api/v1/chat/completions":
            model = str(body.get("model", ""))
            vp = body.get("venice_parameters") or {}
            # Contract check 1: Hybrid Qwen models MUST set disable_thinking=True
            if "qwen" in model.lower() and not vp.get("disable_thinking"):
                self._send_json(400, {"error": f"Model {model} starved without disable_thinking=True"})
                return

            sys_msg = str((body.get("messages") or [{}])[0].get("content", ""))
            user_msg = str((body.get("messages") or [{}])[-1].get("content", ""))
            if "Executive Visual Showrunner" in sys_msg:
                # Phase 5 Album Visual Showrunner LLM call (includes intentional off-world pun + extra fedoras to verify scrubber!)
                vis_tracks = [
                    {
                        "track_number": 1,
                        "title": "OPTIC NERVE",
                        "shot_scale": "architectural_wide",
                        "focal_subject": "Flooded subterranean concrete vault corridor",
                        "image_prompt": "Photorealistic 35mm anamorphic cinema frame inside the flooded obsidian vault with shipping containers on an ocean pier. A figure in a fedora stands in distant cyan mist.",
                    },
                    {
                        "track_number": 2,
                        "title": "CHROME BILE",
                        "shot_scale": "interior_pov",
                        "focal_subject": "Close tactile glass conduit console",
                        "image_prompt": "Photorealistic 35mm anamorphic close interior console view inside the obsidian vault, cold cyan coolant mist over wet cables. Another man in a fedora stands nearby.",
                    },
                    {
                        "track_number": 3,
                        "title": "CAUSTIC LINE",
                        "shot_scale": "surreal_artifact_mid",
                        "focal_subject": "Suspended bioluminescent optical prism array",
                        "image_prompt": "Photorealistic 35mm anamorphic medium shot of a suspended glass prism array dripping emerald-cyan condensation inside the subterranean vault.",
                    },
                    {
                        "track_number": 4,
                        "title": "VALVE BURN",
                        "shot_scale": "oblique_geometric_overhead",
                        "focal_subject": "30-degree high-angle wet concrete sluice grid",
                        "image_prompt": "Photorealistic 35mm anamorphic 30-degree high-angle view of geometric cyan reflections across flooded concrete channels in the vault.",
                    },
                    {
                        "track_number": 5,
                        "title": "PHANTOM SUMP",
                        "shot_scale": "nocturnal_horizon_silhouette",
                        "focal_subject": "Distant vault airlock opening onto mist-veiled night horizon",
                        "image_prompt": "Photorealistic 35mm anamorphic widescreen frame of the vault airlock opening onto rain-swept midnight asphalt with cold cyan rim-light.",
                    },
                ]
                content = json.dumps({
                    "locked_world": "Flooded brutalist subterranean server vault shrouded in cold emerald-cyan coolant mist",
                    "locked_palette": "Pitch-black obsidian shadows lit strictly by ice electric cyan (#00E5F0) and cold teal (#12BE91)",
                    "camera_treatment": "Photorealistic ARRI Alexa 65 35mm anamorphic cinema frame",
                    "tracks": vis_tracks,
                })
            elif "Executive A&R Researcher" in sys_msg or "Lead Witch-House Bass Sound Designer" in sys_msg:
                content = (
                    "- Center every chapter on predatory 808 portamento sub glides (80-115 ms) coiled with detuned Reese bass.\n"
                    "- Drive melodic identity with detuned analog Hoover & tape-warped occult minor synths over dragged gated ritual snares.\n"
                    "- Enforce pure synth & bass instrumentals across >= 4/5 tracks and cap recessed breath pad to <= 1 track."
                )
            elif "Album Showrunner for VØIDRIDE" in sys_msg:
                # Intentional stress test: LLM tries to request allow_vocal_texture=true & choir/vocal chops on 4 tracks;
                # plan_album_showrunner + enforce_album_vocal_cap must clamp to <= 1 track (Track 3) and scrub Tracks 1, 2, 4, 5!
                sr_tracks = []
                for idx_sr, t_name in enumerate(["OBSIDIAN GATE", "REESE COIL", "HOOVER CRYPT", "SHADOW SLUICE", "SUB HORIZON"], 1):
                    sr_tracks.append({
                        "track_number": idx_sr,
                        "title": t_name,
                        "genre": "witch-house bass / dark west coast 808",
                        "bpm": 134 + (idx_sr % 3) * 2,
                        "key": "Cm" if idx_sr != 4 else "Fm",
                        "allow_vocal_texture": True,
                        "direction": f"Chapter {idx_sr} Witch-House Bass nocturnal descent",
                        "rules": ["Predatory 808 glide", "Detuned Hoover lead"],
                        "main_prompt": (
                            f"Dark Witch-House Bass Music fused with California bass and heavy West Coast 808 sub-bass at {134 + (idx_sr % 3) * 2} BPM in {'Cm' if idx_sr != 4 else 'Fm'} — "
                            "massive continuous sub-bass dominance, gliding West Coast 808 slides with slow predatory pitch portamento, coiling Reese bass, "
                            "detuned analog Hoover and supersaw leads, pitched-down spectral witch house choir pads, and chopped vocal chops over dragged half-time ritual snares "
                            "in cavernous gated plate reverb. Concludes with a natural gradual nocturnal fade-out. NO silence drops."
                        ),
                        "texture_prompt": "Dark witch house spectral choir pad and vocal chops in Cm at 136 BPM, supporting layer, no drums.",
                        "atmosphere_prompt": "Deep cavernous cyber-noir sub-bass ambient drone in Cm at 136 BPM, no drums, no melody.",
                        "foley_prompt": "Warm low-passed cyber-noir rain-slicked vault air drenched in dark velvet reverb.",
                        "extra_instrument_prompt": (
                            "Dark bowed solo cello weaving haunting minor counter-melody and choir whispers"
                            if idx_sr in (2, 3, 5)
                            else ""
                        ),
                        "extra_instrument_placement": "breakdown_drop2" if idx_sr in (2, 3) else "verse_outro",
                        "custom_sample_prompt": (
                            "Resonant struck basalt iron chain hit with cavernous tail"
                            if idx_sr in (1, 3, 4)
                            else ""
                        ),
                        "custom_sample_placement": "turnarounds" if idx_sr != 4 else "breakdown_accent",
                    })
                content = json.dumps({
                    "album_sonic_palette": {
                        "signature_808_glide": "Predatory 95ms portamento 808 + coiling Reese",
                        "recurring_lead_motifs": "Detuned analog Hoover & tape-warped minor synth strings",
                        "witch_house_pad_and_space": "Cavernous gated plate reverb",
                        "extra_instrument_family": "Dark bowed solo cello & cold glass marimba harmonics",
                        "custom_sample_family": "Resonant struck basalt & wet iron chain percussion hits",
                    },
                    "tracks": sr_tracks,
                })
            elif "Type: Single Track Cover" in user_msg or "Type: Album Cover" in user_msg:
                content = (
                    "Photorealistic 35mm anamorphic cinema frame inside the flooded brutalist subterranean server vault, "
                    "cold electric cyan and emerald coolant mist reflecting across obsidian water, zero text or signage."
                )
            elif "Executive Showrunner" in user_msg:
                # Canary benchmark call from venice_model_scout.benchmark_text_model
                if model == "deepseek-v5-turbo":
                    tracks = [
                        {
                            "track_number": 1,
                            "title": "NIGHT GLIDE",
                            "bpm": 134,
                            "key": "Cm",
                            "hook_motif": "Detuned minor-pentatonic brass motif",
                            "main_prompt": "Dark nightride trap & witch house at 134 BPM in Cm with continuous California 808 sub-bass portamento glides, crisp snap snares, and spectral choir pads. NO silence drops.",
                        },
                        {
                            "track_number": 2,
                            "title": "COASTAL SUB",
                            "bpm": 138,
                            "key": "Cm",
                            "hook_motif": "Cold detuned glass sine motif",
                            "main_prompt": "West Coast nightride trap & witch house at 138 BPM in Cm with heavy 808 portamento slides, metallic snap snares, and cavernous witch-house choir atmosphere. NO silence drops.",
                        },
                    ]
                else:
                    # Incumbent scores slightly lower (same BPM on both -> 90 vs 100)
                    tracks = [
                        {
                            "track_number": 1,
                            "title": "IRON TIDE",
                            "bpm": 136,
                            "key": "Cm",
                            "hook_motif": "Brass lead",
                            "main_prompt": "Dark nightride trap & witch house at 136 BPM in Cm with continuous California 808 sub-bass portamento glides, crisp snap snares, and spectral choir pads. NO silence drops.",
                        },
                        {
                            "track_number": 2,
                            "title": "COLD PIER",
                            "bpm": 136,
                            "key": "Cm",
                            "hook_motif": "Synth pluck",
                            "main_prompt": "West Coast nightride trap & witch house at 136 BPM in Cm with heavy 808 portamento slides, metallic snap snares, and cavernous witch-house choir atmosphere. NO silence drops.",
                        },
                    ]
                content = json.dumps({"tracks": tracks})
            else:
                content = json.dumps(MOCK_PROPOSALS_BATCH)

            self._send_json(
                200,
                {
                    "choices": [{"message": {"content": content}}],
                    "usage": {"prompt_tokens": 220, "completion_tokens": 310},
                },
            )
            return

        if self.path == "/api/v1/images/generations":
            # Contract check 2: Venice /images/generations rejects OpenAI "n" field and >1024 dims
            if "n" in body:
                self._send_json(400, {"error": "Venice /images/generations rejects 'n' parameter"})
                return
            if int(body.get("width", 1024)) > 1024 or int(body.get("height", 1024)) > 1024:
                self._send_json(400, {"error": "Dimensions >1024x1024 rejected"})
                return
            import io
            from PIL import Image, ImageDraw
            im = Image.new("RGB", (1024, 1024), (10, 14, 22))
            dr = ImageDraw.Draw(im)
            dr.rectangle([80, 180, 940, 460], fill=(0, 225, 240))
            dr.rectangle([140, 500, 880, 720], fill=(18, 190, 145))
            # Add deterministic fine noise strip so uncompressed/deflated PNG exceeds 12 KB for benchmark_image_model
            noise = Image.frombytes("RGB", (256, 64), os.urandom(256 * 64 * 3))
            im.paste(noise, (0, 0))
            buf = io.BytesIO()
            im.save(buf, "PNG", compress_level=1)
            png_bytes = buf.getvalue()
            self._send_json(200, {"data": [{"b64_json": base64.b64encode(png_bytes).decode("ascii")}]})
            return

        if self.path == "/api/v1/image/upscale":
            import io
            from PIL import Image, ImageDraw
            # Return a 3200x3200 PNG so upscale_artwork_venice exercises trimming to exact 3000x3000!
            im = Image.new("RGB", (3200, 3200), (10, 14, 22))
            dr = ImageDraw.Draw(im)
            dr.rectangle([240, 500, 2960, 1400], fill=(0, 225, 240))
            dr.rectangle([380, 1500, 2820, 2150], fill=(18, 190, 145))
            buf = io.BytesIO()
            im.save(buf, "PNG", compress_level=1)
            raw = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self._send_json(404, {"error": f"Unknown POST {self.path}"})


class TestHermeticE2EPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reg_data = json.loads((REPO_ROOT / "data" / "config" / "model_registry.json").read_text(encoding="utf-8"))
        catalog = {}
        for _, spec in reg_data["roles"].items():
            mtype = spec["modality"]
            for mid in [spec["primary"], *spec.get("fallbacks", [])]:
                catalog[mid] = {
                    "type": mtype,
                    "pricing": {"input": {"usd": 0.15}, "output": {"usd": 0.30}},
                }
        _StrictVeniceMockHandler.server_state["catalog"] = catalog

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StrictVeniceMockHandler)
        cls.port = cls.httpd.server_address[1]
        cls.api_base = f"http://127.0.0.1:{cls.port}/api/v1"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_01_propose_albums_strict_five_and_low_credit_gate(self):
        """E2E: propose_albums filters exhausted concepts, enforces strictly 5 proposals, and flags credit shortfall."""
        tmp = Path(tempfile.mkdtemp(prefix="e2e_propose_"))
        try:
            old_env = {k: os.environ.get(k) for k in ("VENICE_API_BASE", "VENICE_API_KEY")}
            os.environ["VENICE_API_BASE"] = self.api_base
            os.environ["VENICE_API_KEY"] = "test-mock-key"

            propose = _load_module("propose_albums_e2e", SCRIPTS_DIR / "propose_albums.py")
            propose.VENICE_API_BASE = self.api_base
            propose.VENICE_API_KEY = "test-mock-key"
            propose.MUSIC_ROOT = tmp
            propose.RELEASES_DIR = tmp / "releases"
            propose.ALBUMS_DIR = tmp / "albums"
            propose.EXPORTS_DIR = tmp / "exports"
            propose.ARTWORK_DIR = tmp / "artwork" / "covers"
            propose.PROPOSALS_DIR = tmp / "proposals"
            propose.TASTE_FILE = propose.PROPOSALS_DIR / "taste_profile.json"
            propose.HISTORY_FILE = propose.PROPOSALS_DIR / "proposal_history.json"

            proposals = propose.query_venice([], [])
            self.assertIsNotNone(proposals)
            self.assertEqual(len(proposals), 5, "query_venice must return strictly 5 validated proposals")
            titles = [p["album"] for p in proposals]
            self.assertNotIn("BASEMENT ECHO", titles, "Exhausted word BASEMENT must be rejected")

            # Refuses incomplete batch of 3
            self.assertFalse(propose.send_proposals(proposals[:3], dry_run=True))

            # Accepts full batch of 5 and records buffered low-credit shortfall ($6.00 vs $16.95 buffered = $16.32 base + $0.63 optional layers)
            self.assertTrue(propose.send_proposals(proposals, dry_run=True))
            saved = json.loads((propose.PROPOSALS_DIR / "current_proposals.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["proposals"]), 5)
            self.assertFalse(saved["venice_budget"]["sufficient"])
            self.assertAlmostEqual(saved["venice_budget"]["avg_album_cost"], 16.32, places=2)
            self.assertAlmostEqual(saved["venice_budget"]["optional_layers_buffer"], 0.63, places=2)
            self.assertAlmostEqual(saved["venice_budget"]["avg_album_cost_buffered"], 16.95, places=2)
            self.assertAlmostEqual(saved["venice_budget"]["shortfall"], 10.95, places=2)
            rendered = propose.format_proposals_message(saved["proposals"], saved["venice_budget"])
            self.assertIn("🎻", rendered)
            self.assertIn("🪘", rendered)
            self.assertIn("$16.95", rendered)
            self.assertIn("$0.63", rendered)
            self.assertLess(len(rendered), 4096)
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(tmp, ignore_errors=True)

    def test_02_weekly_model_scout_deprecation_heal_and_canary_upgrade(self):
        """E2E: venice_model_scout heals deprecated fallbacks and promotes higher-scoring new Venice models."""
        tmp = Path(tempfile.mkdtemp(prefix="e2e_scout_"))
        try:
            cfg_dir = tmp / "data" / "config"
            cfg_dir.mkdir(parents=True, exist_ok=True)

            base_reg = json.loads((REPO_ROOT / "data" / "config" / "model_registry.json").read_text(encoding="utf-8"))
            # Inject a deprecated fallback to verify auto-healing
            base_reg["roles"]["image.cover_primary"]["fallbacks"].append("deprecated-flux-beta-0")
            reg_file = cfg_dir / "model_registry.json"
            reg_file.write_text(json.dumps(base_reg, indent=2), encoding="utf-8")

            # Previous week's snapshot (before deepseek-v5-turbo existed)
            prev_models = dict(_StrictVeniceMockHandler.server_state["catalog"])
            snap_file = cfg_dir / "venice_catalog_snapshot.json"
            snap_file.write_text(json.dumps({"models": prev_models}, indent=2), encoding="utf-8")

            # Live catalog adds brand-new text model deepseek-v5-turbo
            live_with_new = dict(prev_models)
            live_with_new["deepseek-v5-turbo"] = {
                "type": "text",
                "pricing": {"input": {"usd": 0.12}, "output": {"usd": 0.25}},
            }
            _StrictVeniceMockHandler.server_state["catalog"] = live_with_new

            old_env = {
                k: os.environ.get(k)
                for k in ("VENICE_API_BASE", "VENICE_API_KEY", "VENICE_MODEL_REGISTRY_PATH")
            }
            os.environ["VENICE_API_BASE"] = self.api_base
            os.environ["VENICE_API_KEY"] = "test-mock-key"
            os.environ["VENICE_MODEL_REGISTRY_PATH"] = str(reg_file)

            scout = _load_module("venice_model_scout_e2e", SCRIPTS_DIR / "venice_model_scout.py")
            scout.VENICE_API_BASE = self.api_base

            result = scout.run_weekly_scout(
                init_baseline_only=False,
                dry_run=False,
                open_pr=False,
                notify_telegram=False,
            )
            self.assertEqual(result["status"], "upgrades_ready_dry_run")
            self.assertLessEqual(result["canary_spend_usd"], 1.50)

            upgraded_roles = {u["role"]: u for u in result["upgrades"]}
            self.assertIn("image.cover_primary", upgraded_roles, "Deprecated fallback must be auto-healed")
            self.assertIn("llm.showrunner", upgraded_roles, "New top-scoring text model must win canary")
            self.assertEqual(upgraded_roles["llm.showrunner"]["new_model"], "deepseek-v5-turbo")
        finally:
            _StrictVeniceMockHandler.server_state["catalog"] = prev_models
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(tmp, ignore_errors=True)

    def test_03_feedback_collector_telemetry_and_mastering_qc(self):
        """E2E: model_feedback_collector aggregates 7d redos, timeouts, and LUFS/TP receipts."""
        tmp = Path(tempfile.mkdtemp(prefix="e2e_feedback_"))
        try:
            logs_dir = tmp / "logs"
            exports_dir = tmp / "exports" / "test_album"
            logs_dir.mkdir(parents=True)
            exports_dir.mkdir(parents=True)

            fb = _load_module("feedback_e2e", SCRIPTS_DIR / "model_feedback_collector.py")
            fb.LOGS_DIR = str(logs_dir)
            fb.TELEMETRY_FILE = str(logs_dir / "model_telemetry.jsonl")
            fb.EVENTS_FILE = str(logs_dir / "pipeline_events.jsonl")
            fb.FAILURE_FILE = str(logs_dir / "failure_journal.jsonl")
            fb.EXPORTS_DIR = str(tmp / "exports")
            fb.TASTE_FILE = str(tmp / "taste_profile.json")

            fb.record_model_telemetry("llm.showrunner", "deepseek-v4-flash", "success", latency_s=4.2, cost_usd=0.002)
            fb.record_model_telemetry("music.foley_sfx", "elevenlabs-sound-effects-v2", "timeout", latency_s=30.0)
            fb.record_model_telemetry("music.foley_sfx", "elevenlabs-sound-effects-v2", "timeout", latency_s=30.0)

            (exports_dir / "production_receipt.json").write_text(
                json.dumps({"measured_master": {"integrated_lufs": -11.5, "true_peak_dbtp": -1.02}}),
                encoding="utf-8",
            )

            summary = fb.summarize_weekly_feedback(days=7)
            self.assertEqual(summary["mastering_qc"]["checked"], 1)
            self.assertEqual(summary["mastering_qc"]["lufs_pass_rate"], 1.0)
            self.assertEqual(summary["roles"]["llm.showrunner"]["status"], "healthy")
            self.assertEqual(summary["roles"]["music.foley_sfx"]["status"], "degraded")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg") is not None, "ffmpeg not installed on PATH")
    def test_04_studio_two_pass_mastering_chain_e2e(self):
        """E2E Audio: synthesize 48kHz stereo stems, build sidechain premix, run 2-pass -10 LUFS FLAC master, and QC."""
        tmp = Path(tempfile.mkdtemp(prefix="e2e_daw_"))
        try:
            auto_proc_path = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
            auto_mod = _load_module("auto_proc_e2e", auto_proc_path)
            auto_mod.LOG_FILE = tmp / "auto_processor.log"

            interchange = tmp / "interchange"
            interchange.mkdir(parents=True)
            stem_main = interchange / "01_main.wav"
            stem_tex = interchange / "02_texture.wav"

            # Generate 6s synthetic 48kHz stereo core stem (55Hz 808 sub + 220Hz lead) and texture pad (330Hz)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=55:duration=6:sample_rate=48000",
                    "-f", "lavfi", "-i", "sine=frequency=220:duration=6:sample_rate=48000",
                    "-filter_complex", "[0:a][1:a]amix=inputs=2:weights=0.9 0.6,aformat=channel_layouts=stereo,volume=0.35",
                    "-ar", "48000", "-ac", "2", str(stem_main),
                ],
                check=True,
                timeout=30,
            )
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=6:sample_rate=48000",
                    "-af", "aformat=channel_layouts=stereo,volume=0.18",
                    "-ar", "48000", "-ac", "2", str(stem_tex),
                ],
                check=True,
                timeout=30,
            )

            manifest = {
                "mastering_profile": {"lufs": -11.5, "true_peak": -1.0, "lra": 9.5},
                "processing_plan": {"notes": "808 sub glide + spatial stereo shimmer"},
            }
            stems = auto_mod.find_stems(tmp)
            self.assertEqual(len(stems), 2)

            premix_wav = tmp / "premix.wav"
            premix_cmd = auto_mod.build_premix_from_stems(stems, manifest, premix_wav, use_sidechain=True)
            premix_res = subprocess.run(premix_cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(premix_res.returncode, 0, premix_res.stderr)
            self.assertTrue(premix_wav.exists() and premix_wav.stat().st_size > 50_000)

            master_flac = tmp / "01_TEST_TRACK_MASTER.flac"
            master_res = auto_mod.master_two_pass(premix_wav, manifest, master_flac)
            self.assertEqual(master_res.returncode, 0, master_res.stderr)
            self.assertTrue(master_flac.exists() and master_flac.stat().st_size > 20_000)

            qc = auto_mod.measure_loudness(master_flac)
            measured_i = float(qc["input_i"])
            measured_tp = float(qc["input_tp"])
            self.assertGreaterEqual(measured_i, -13.0, f"Mastered LUFS too quiet: {measured_i}")
            self.assertLessEqual(measured_i, -9.8, f"Mastered LUFS too hot: {measured_i}")
            self.assertLessEqual(measured_tp, -0.6, f"True Peak ceiling exceeded: {measured_tp} dBTP")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg") is not None, "ffmpeg not installed on PATH")
    def test_05_master_producer_master_audio_flac_and_mp3_non_empty(self):
        """Regression E2E: master-producer.py master_audio() must emit non-empty FLAC + MP3 (never 0B files)."""
        tmp = Path(tempfile.mkdtemp(prefix="e2e_mp_master_"))
        try:
            mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
            mp_mod = _load_module("master_producer_e2e", mp_path)

            in_wav = tmp / "premaster_mix.wav"
            # Generate 24s steady stereo mix so natural S-curve fade-out (~4.3s) is acoustically verifiable!
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=60:duration=24:sample_rate=48000",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=24:sample_rate=48000",
                    "-filter_complex", "[0:a][1:a]amix=inputs=2:weights=0.8 0.5,aformat=channel_layouts=stereo,volume=0.35",
                    "-ar", "48000", "-ac", "2", str(in_wav),
                ],
                check=True,
                timeout=30,
            )

            res = mp_mod.master_audio(
                str(in_wav),
                str(tmp),
                skip_master=False,
                target="streaming",
                track_title="TELESCOPE BURN",
                album="DOME STATIC",
                track_num=1,
                total_tracks=5,
            )
            flac_file = res.get("files", {}).get("flac", "")
            mp3_file = res.get("files", {}).get("mp3", "")
            self.assertTrue(flac_file and os.path.isfile(flac_file), f"FLAC output missing: {res}")
            self.assertTrue(mp3_file and os.path.isfile(mp3_file), f"MP3 output missing: {res}")
            self.assertGreater(os.path.getsize(flac_file), 15_000, "FLAC output was empty/truncated")
            self.assertGreater(os.path.getsize(mp3_file), 15_000, "MP3 output was empty/truncated")

            # Verify natural raised-cosine S-curve fade-out on BOTH master_producer FLAC AND auto_processor FLAC!
            auto_proc_path = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
            auto_mod = _load_module("auto_proc_fade_e2e", auto_proc_path)
            auto_mod.LOG_FILE = tmp / "auto_fade.log"
            daw_flac = tmp / "DAW_FADE_MASTER.flac"
            daw_res = auto_mod.master_two_pass(
                in_wav,
                {"bpm": 136, "mastering_profile": {"lufs": -11.5, "true_peak": -1.0, "lra": 11.0}},
                daw_flac,
            )
            self.assertEqual(daw_res.returncode, 0, daw_res.stderr)

            import struct
            for label, check_flac in (("master-producer", flac_file), ("auto_processor", str(daw_flac))):
                pcm = subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", check_flac, "-f", "f32le", "-ac", "1", "-ar", "1000", "-"],
                    capture_output=True, check=True, timeout=30,
                ).stdout
                samples = struct.unpack(f"<{len(pcm)//4}f", pcm)
                # Body RMS (8s..14s) vs Final 250ms RMS -> must decay smoothly by > 35 dB to near-silence!
                body_seg = samples[8000:14000]
                mid_fade_seg = samples[-2200:-1700]
                tail_seg = samples[-250:]
                body_rms = (sum(x * x for x in body_seg) / len(body_seg)) ** 0.5
                mid_rms = (sum(x * x for x in mid_fade_seg) / len(mid_fade_seg)) ** 0.5
                tail_rms = (sum(x * x for x in tail_seg) / len(tail_seg)) ** 0.5
                self.assertGreater(body_rms, mid_rms * 1.25, f"{label} fade-out did not begin smoothly before final 2s")
                self.assertLess(tail_rms, body_rms * 0.015, f"{label} ended abruptly (tail_rms={tail_rms:.5f} vs body_rms={body_rms:.5f})")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_06_album_visual_showrunner_redo_cover_and_3k_release_gate(self):
        """E2E Cover Art: Visual Showrunner world-lock, 3000x3000 discovery gate, safe --redo-cover CLI, and 3000x3000 release packaging."""
        from PIL import Image

        tmp = Path(tempfile.mkdtemp(prefix="e2e_covers_"))
        old_env = {k: os.environ.get(k) for k in ("VENICE_API_BASE", "VENICE_API_KEY")}
        try:
            os.environ["VENICE_API_BASE"] = self.api_base
            os.environ["VENICE_API_KEY"] = "test-mock-key"

            ap = _load_module("album_pipeline_e2e", SCRIPTS_DIR / "album_pipeline.py")
            ap.VENICE_API_BASE = self.api_base
            ap.VENICE_API_KEY = "test-mock-key"
            ap.ALBUMS_BASE = str(tmp / "albums")
            ap.RELEASES_BASE = str(tmp / "releases")
            ap.FLAGS_DIR = str(tmp / "flags")
            ap.LOCK_FILE = str(tmp / "album_pipeline.lock")
            ap.STATE_FILE = str(tmp / "pipeline_state.json")
            ap.PROPOSALS_FILE = str(tmp / "current_proposals.json")
            # Silence network Telegram calls during hermetic E2E
            ap.send_message = lambda *a, **kw: 1
            ap.send_photo = lambda *a, **kw: True

            proposal = {
                "album": "VAULT MIRAGE",
                "tracks": ["OPTIC NERVE", "CHROME BILE", "CAUSTIC LINE", "VALVE BURN", "PHANTOM SUMP"],
                "bpm": "140",
                "key": "Fm",
                "subgenre": "dark nightride trap / witch house",
                "visual": "Flooded brutalist subterranean server vault shrouded in cold emerald-cyan coolant mist",
                "brief": "Heavy portamento 808 glides and spectral choir pads.",
            }
            Path(ap.PROPOSALS_FILE).write_text(json.dumps({"proposals": [proposal]}), encoding="utf-8")

            # Prepare 5 dummy mastered FLAC files in exports/vault-mirage-* so auto-discovery reaches artwork phases
            exports_root = tmp / "exports"
            art_dir = Path(ap.ALBUMS_BASE) / "vault-mirage" / "artwork"
            exports_root.mkdir(parents=True, exist_ok=True)
            art_dir.mkdir(parents=True, exist_ok=True)

            tracklist = []
            for idx, title in enumerate(proposal["tracks"], 1):
                track_slug = title.lower().replace(" ", "_")
                bname = f"vault-mirage-{track_slug}"
                sess_dir = exports_root / bname
                sess_dir.mkdir(parents=True, exist_ok=True)
                m_flac = sess_dir / f"{bname}_MASTER.flac"
                m_flac.write_bytes(b"fLaC" + (b"\x00" * 64_000))
                tracklist.append({
                    "track": idx,
                    "title": title,
                    "bpm": 140,
                    "key": "Fm",
                    "genre": proposal["subgenre"],
                    "master_path": str(m_flac),
                })

            # Create 3000x3000 approved Phase 4 Album Cover + 1024x1024 un-upscaled Track Covers
            alb_bg = art_dir / "album_cover_bg.png"
            alb_cov = art_dir / "album_cover.png"
            Image.new("RGB", (3000, 3000), (10, 14, 22)).save(alb_bg, "PNG")
            ap._run_overlay_title(str(alb_bg), "VAULT MIRAGE", str(alb_cov), is_album=True)

            for t in tracklist:
                _, cov_p, _ = ap.get_canonical_track_cover_paths(str(art_dir), t["title"])
                Image.new("RGB", (1024, 1024), (12, 18, 28)).save(cov_p, "PNG")

            # 1. Sub-3K covers (1024x1024) MUST stay in Phase 5 — never skip prematurely to Phase 6!
            disc_tracks, disc_phase, _ = ap.discover_existing_album_production(proposal)
            self.assertEqual(len(disc_tracks), 5)
            self.assertEqual(disc_phase, 5, "1024x1024 track covers must stay at Phase 5 until upscaled to 3000x3000")

            # 2. Plan Album Visual Showrunner against Mock Venice Server
            bp = ap.plan_album_visual_showrunner(proposal, tracklist, album_cover_bg_path=str(alb_bg), force=True)
            self.assertEqual(len(bp["tracks"]), 5)
            self.assertNotIn("shipping container", bp["tracks"][0]["image_prompt"].lower())
            fedora_total = sum(1 for item in bp["tracks"] if "fedora" in item["image_prompt"].lower())
            self.assertLessEqual(fedora_total, 1)

            # 3. Safe --redo-cover when an active pipeline holds LOCK_FILE: signals flag without killing!
            ap._is_pipeline_lock_active = lambda: (True, 99999)
            rc_active = ap.run_redo_cover_cli(0, "3", feedback="deeper emerald reflections")
            self.assertEqual(rc_active, 0)
            flag_3 = Path(ap.FLAGS_DIR) / "art_redo_3"
            self.assertTrue(flag_3.exists(), "--redo-cover must write art_redo_3 flag when pipeline is active")
            self.assertEqual(flag_3.read_text(encoding="utf-8"), "deeper emerald reflections")

            # 4. Standalone --redo-cover when no pipeline is active: generates + upscales Track 3 to 3000x3000!
            ap._is_pipeline_lock_active = lambda: (False, None)
            rc_idle = ap.run_redo_cover_cli(0, "3", feedback="deeper emerald reflections")
            self.assertEqual(rc_idle, 0)
            _, cov3_png, cov3_jpg = ap.get_canonical_track_cover_paths(str(art_dir), "CAUSTIC LINE")
            self.assertTrue(ap._is_cover_3k_ready(cov3_png), "Standalone --redo-cover must produce 3000x3000 cover")
            self.assertTrue(os.path.exists(cov3_jpg) and os.path.getsize(cov3_jpg) <= 8_000_000)

            # 5. assemble_release() auto-heals remaining 1024x1024 covers to 3000x3000 RGB .jpg (<= 8 MB) and purges stray .pngs
            rel_covers_dir = Path(ap.RELEASES_BASE) / "vault-mirage" / "covers"
            rel_covers_dir.mkdir(parents=True, exist_ok=True)
            (rel_covers_dir / "01_OPTIC_NERVE.png").write_bytes(b"stale_png")

            rel_dir = ap.assemble_release(proposal, tracklist, "vault-mirage")
            self.assertTrue(os.path.isdir(rel_dir))

            cover_files = sorted(os.listdir(rel_covers_dir))
            png_covers = [f for f in cover_files if f.endswith(".png") and "waveform" not in f]
            jpg_covers = [f for f in cover_files if f.endswith(".jpg")]
            self.assertEqual(png_covers, [], f"No .png cover duplicates allowed in release covers/: {png_covers}")
            self.assertEqual(len(jpg_covers), 6, f"Expected album_cover.jpg + 5 track .jpg covers, got: {jpg_covers}")
            for jf in jpg_covers:
                jp = rel_covers_dir / jf
                self.assertLessEqual(jp.stat().st_size, 8_000_000)
                with Image.open(jp) as im:
                    self.assertEqual(im.size, (3000, 3000), f"{jf} was {im.size} instead of (3000, 3000)")
                    self.assertEqual(im.mode, "RGB")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(tmp, ignore_errors=True)

    def test_07_cumulative_hitl_research_and_single_track_vocal_cap_e2e(self):
        """E2E: Cumulative song catalog + HITL feedback drives Initial & Main Research and enforces <=1 vocal track cap."""
        tmp = Path(tempfile.mkdtemp(prefix="e2e_hitl_vocal_cap_"))
        old_env = {k: os.environ.get(k) for k in ("VOIDRIDE_DATA_ROOT", "VENICE_API_BASE", "VENICE_API_KEY")}
        try:
            data_root = tmp / "data"
            prof_dir = data_root / "music" / "profiles" / "vidride"
            rel_pub_dir = data_root / "music" / "releases" / "titan-trench"
            rel_draft_dir = data_root / "music" / "releases" / "draft-test"
            prop_dir = data_root / "music" / "proposals"
            for d in (prof_dir, rel_pub_dir, rel_draft_dir, prop_dir):
                d.mkdir(parents=True, exist_ok=True)

            # Seed profile with 6 historical songs (mix of witch-house winners + recent vocal-leaking generic tracks)
            seeded_catalog = [
                {
                    "title": "ABYSSAL HOOVER",
                    "file": "/opt/data/music/productions/titan-trench/01.wav",
                    "plan": {
                        "genre": "industrial witch house / west coast 808",
                        "bpm": 138,
                        "key": "Fm",
                        "stems": {"main": {"prompt": "Dark witch house Hoover lead and 808 sub glide in Fm at 138 BPM."}},
                    },
                },
                {
                    "title": "PRESSURE HULL",
                    "file": "/opt/data/music/productions/titan-trench/02.wav",
                    "plan": {
                        "genre": "witch house bass / reese 808",
                        "bpm": 140,
                        "key": "Fm",
                        "stems": {"main": {"prompt": "Witch-house bass and coiling Reese sub in Fm at 140 BPM."}},
                    },
                },
            ]
            for j in range(4):
                seeded_catalog.append({
                    "title": f"GENERIC DRIFT {j + 1}",
                    "file": f"/opt/data/music/productions/draft-test/0{j + 1}.wav",
                    "plan": {
                        "genre": "melodic nightride trap",
                        "bpm": 132,
                        "key": "Dm",
                        "stems": {"main": {"prompt": "Melodic trap with choir pads and vocal chops and singing."}},
                    },
                })

            base_prof = json.loads((REPO_ROOT / "data" / "music" / "profiles" / "vidride" / "profile.json").read_text(encoding="utf-8"))
            base_prof["catalog"] = seeded_catalog
            (prof_dir / "profile.json").write_text(json.dumps(base_prof, indent=2), encoding="utf-8")

            # Seed 1 published SoundCloud release & 1 unpublished draft release
            (rel_pub_dir / "release.json").write_text(
                json.dumps({
                    "album": "TITAN TRENCH",
                    "genre": "industrial witch house / dark 808 bass",
                    "status": "published",
                    "tracks": ["ABYSSAL HOOVER", "PRESSURE HULL"],
                    "soundcloud": {"playlist_id": 999111, "track_ids": [101, 102]},
                }),
                encoding="utf-8",
            )
            (rel_draft_dir / "release.json").write_text(
                json.dumps({"album": "DRAFT TEST", "genre": "melodic trap", "status": "draft", "tracks": ["GENERIC DRIFT 1"]}),
                encoding="utf-8",
            )

            os.environ["VOIDRIDE_DATA_ROOT"] = str(data_root)
            os.environ["VENICE_API_BASE"] = self.api_base
            os.environ["VENICE_API_KEY"] = "test-mock-key"

            cr = _load_module("catalog_research_e2e", SCRIPTS_DIR / "catalog_research.py")

            # 1. Record HITL feedback events (track redo + song approval + SoundCloud publish)
            cr.record_hitl_feedback(
                "track_redo",
                album="DRAFT TEST",
                track_num=2,
                track_title="GENERIC DRIFT 2",
                subgenre="melodic trap",
                directive="Clean minimal witch-house instrumental, zero vocal chops, heavier 808 glide",
                data_root=str(data_root),
            )
            cr.record_hitl_feedback(
                "songs_approved",
                album="TITAN TRENCH",
                subgenre="industrial witch house / dark 808 bass",
                bpm="136-142",
                key="Fm",
                tracks=["ABYSSAL HOOVER", "PRESSURE HULL"],
                data_root=str(data_root),
            )
            cr.record_hitl_feedback(
                "album_published",
                album="TITAN TRENCH",
                subgenre="industrial witch house / dark 808 bass",
                bpm="136-142",
                key="Fm",
                tracks=["ABYSSAL HOOVER", "PRESSURE HULL"],
                soundcloud_url="https://soundcloud.com/ridethevoid/sets/titan-trench",
                data_root=str(data_root),
            )

            # 2. Initial Proposal Research synthesizes cumulative songs + published winners + HITL redo lessons
            init_res = cr.run_initial_proposal_research(
                seed_themes=["subterranean hydro-vault"],
                data_root=str(data_root),
                use_llm=True,
            )
            self.assertEqual(init_res["digest"]["totals"]["catalog_songs"], 6)
            self.assertEqual(init_res["digest"]["totals"]["tier_a_approved_songs"], 2)
            self.assertIn("zero vocal chops", init_res["prompt_context"].lower())
            self.assertTrue((prop_dir / "latest_catalog_research.json").exists())

            # 3. Main Production Research generates actionable Witch-House Bass blueprint
            main_res_file = tmp / "main_production_research.json"
            main_res = cr.run_main_production_research(
                album_name="OBSIDIAN CRYPT",
                album_theme="OBSIDIAN CRYPT - witch-house bass / dark west coast 808. 134-140 BPM, Cm.",
                cover_visual="Flooded basalt vault lit by cold violet-cyan arcs",
                track_names=["OBSIDIAN GATE", "REESE COIL", "HOOVER CRYPT", "SHADOW SLUICE", "SUB HORIZON"],
                root_key="Cm",
                target_bpm=136,
                max_vocal_tracks=1,
                data_root=str(data_root),
                save_path=str(main_res_file),
                use_llm=True,
            )
            self.assertTrue(main_res_file.exists())
            self.assertIn("ABYSSAL HOOVER", main_res["prompt_context"])
            self.assertTrue(len(main_res["llm_production_notes"]) > 30)

            # 4. Showrunner E2E: mock LLM asks for choir/vocals on all 5 tracks -> clamped to <=1 track (Track 3 ONLY)!
            pa_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "produce-album.py"
            pa_mod = _load_module("produce_album_vocal_e2e", pa_path)
            plans = pa_mod.plan_album_showrunner(
                album_name="OBSIDIAN CRYPT",
                album_theme="OBSIDIAN CRYPT - witch-house bass / dark west coast 808. 134-140 BPM, Cm.",
                cover_visual="Flooded basalt vault lit by cold violet-cyan arcs",
                track_names=["OBSIDIAN GATE", "REESE COIL", "HOOVER CRYPT", "SHADOW SLUICE", "SUB HORIZON"],
                total_tracks=5,
                track_durations=[220, 224, 218, 216, 236],
                sonic_dna=base_prof["sonic_dna"],
                max_vocal_tracks=1,
                main_research_ctx=main_res["prompt_context"],
            )
            self.assertEqual(len(plans), 5)
            vocal_tracks = [num for num, pl in plans.items() if pl.get("allow_vocal_texture")]
            self.assertEqual(vocal_tracks, [3], f"Strictly Track 3 (<=1 track) may allow recessed breath texture, got: {vocal_tracks}")
            for num in (1, 2, 4, 5):
                mp_txt = plans[num]["stems"]["main"]["prompt"]
                tx_txt = plans[num]["stems"]["texture"]["prompt"]
                self.assertFalse(cr.contains_unscrubbed_vocal_terms(mp_txt), f"Track {num} main leaked vocals: {mp_txt}")
                self.assertFalse(cr.contains_unscrubbed_vocal_terms(tx_txt), f"Track {num} texture leaked vocals: {tx_txt}")

            # 5. Adaptive extra_instrument & custom_sample selectively attached ONLY on warranted chapters & vocal-scrubbed!
            self.assertIn("extra_instrument", plans[2]["stems"])
            self.assertIn("extra_instrument", plans[3]["stems"])
            self.assertIn("extra_instrument", plans[5]["stems"])
            self.assertNotIn("extra_instrument", plans[1]["stems"], "Stripped-back chapter must not force extra_instrument")
            self.assertNotIn("extra_instrument", plans[4]["stems"], "Stripped-back chapter must not force extra_instrument")
            self.assertEqual(plans[2]["stems"]["extra_instrument"]["model"], "stable-audio-25")
            self.assertEqual(plans[2]["stems"]["extra_instrument"]["placement"], "breakdown_drop2")
            self.assertFalse(cr.contains_unscrubbed_vocal_terms(plans[2]["stems"]["extra_instrument"]["prompt"]))

            self.assertIn("custom_sample", plans[1]["stems"])
            self.assertIn("custom_sample", plans[3]["stems"])
            self.assertIn("custom_sample", plans[4]["stems"])
            self.assertNotIn("custom_sample", plans[2]["stems"])
            self.assertEqual(plans[1]["stems"]["custom_sample"]["model"], "elevenlabs-sound-effects-v2")
            self.assertEqual(plans[4]["stems"]["custom_sample"]["placement"], "breakdown_accent")

            # 6. DAWAGENT discrete multi-stem premix command routes 07_extra_instrument & 08_custom_sample through DAW DSP + sidechain
            auto_path = REPO_ROOT / "data" / "skills" / "dawagent" / "dawagent" / "scripts" / "auto_processor.py"
            auto_mod = _load_module("auto_proc_extra_e2e", auto_path)
            stems_mock = [
                tmp / "01_main.wav",
                tmp / "02_texture.wav",
                tmp / "07_extra_instrument.wav",
                tmp / "08_custom_sample.wav",
            ]
            cmd_lv2 = auto_mod.build_premix_from_stems(stems_mock, {"bpm": 136}, tmp / "premix.wav", use_sidechain=True, use_lv2=True)
            fc_str = cmd_lv2[cmd_lv2.index("-filter_complex") + 1]
            self.assertIn("calf.sourceforge.net/plugins/Exciter", fc_str)
            self.assertIn("calf.sourceforge.net/plugins/VintageDelay", fc_str)
            self.assertIn("sidechaincompress", fc_str)
            self.assertIn("[s2][s3]", fc_str, "07_extra_instrument & 08_custom_sample must route into bed_bus under 808 sidechain")
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            shutil.rmtree(tmp, ignore_errors=True)

    def test_08_song_fix_archive_clear_and_gateway_patch_e2e(self):
        """E2E: Full album remake safely archives & clears stale masters (never skips Phase 1), --fix-songs signals live pipeline safely, and patch_gateway produces valid Python."""
        import ast
        tmp = Path(tempfile.mkdtemp(prefix="e2e_songfix_"))
        try:
            pipe = _load_module("album_pipeline_songfix_e2e", SCRIPTS_DIR / "album_pipeline.py")
            daw_exp = tmp / "daw_exports"
            daw_sess = tmp / "daw_sessions"
            mus_exp = tmp / "music_exports"
            arch_dir = tmp / "archive"
            comp_file = tmp / "completed_tracks.json"
            comp_file.write_text('{"completed": [1,2,3,4,5]}', encoding="utf-8")

            # Seed stale Take 1 masters for graphite-spine
            slugs = ["graphite-spine-carbon_lattice", "graphite-spine-molecular_chain"]
            for s in slugs:
                (daw_exp / s).mkdir(parents=True)
                (daw_exp / s / f"{s}_MASTER.flac").write_bytes(b"FLAC_FAKE" * 2000)
                (daw_exp / s / "handoff.json").write_text('{"stems": []}', encoding="utf-8")
                (daw_sess / s).mkdir(parents=True)
                (daw_sess / s / "handoff.json").write_text('{"stems": []}', encoding="utf-8")
                (mus_exp / s).mkdir(parents=True)
                (mus_exp / s / f"{s}_MASTER.flac").write_bytes(b"FLAC_FAKE" * 2000)
            (mus_exp / "graphite-spine").mkdir(parents=True)
            (mus_exp / "graphite-spine" / "01_CARBON_LATTICE_MASTER.flac").write_bytes(b"FLAC_FAKE" * 2000)

            res = pipe._archive_and_clear_album_tracks(
                "graphite-spine",
                session_slugs=None,
                reason="album_remake",
                daw_exports_base=str(daw_exp),
                daw_sessions_base=str(daw_sess),
                music_exports_base=str(mus_exp),
                archive_base=str(arch_dir),
                completed_tracks_file=str(comp_file),
            )
            self.assertTrue(res["archive_dir"] and os.path.isdir(res["archive_dir"]))
            self.assertGreaterEqual(res["archived_count"], 5)
            # Active dirs must be gone so Phase 1 never falsely skips!
            for s in slugs:
                self.assertFalse((daw_exp / s).exists())
                self.assertFalse((daw_sess / s).exists())
                self.assertFalse((mus_exp / s).exists())
            self.assertFalse((mus_exp / "graphite-spine").exists())
            self.assertFalse(comp_file.exists())

            # Safe active-pipeline --fix-songs signaling writes JSON flag without killing PID
            flags_dir = tmp / "flags"
            old_flags = pipe.FLAGS_DIR
            old_chk = pipe._is_pipeline_lock_active
            try:
                pipe.FLAGS_DIR = str(flags_dir)
                pipe._is_pipeline_lock_active = lambda: (True, 88888)
                rc = pipe.run_fix_songs_cli(None, "all", fix_mode="add_instrument", feedback="dark bowed solo cello", placement="breakdown_drop2", reuse_existing=True)
                self.assertEqual(rc, 0)
                sig = json.loads((flags_dir / "songs_fix").read_text(encoding="utf-8"))
                self.assertEqual(sig["mode"], "add_instrument")
                self.assertEqual(sig["targets"], "all")
                self.assertEqual(sig["feedback"], "dark bowed solo cello")
                self.assertEqual(sig["placement"], "breakdown_drop2")
                self.assertTrue(sig["reuse_existing"])
                parsed_sig = pipe.parse_song_fix_flag("songs_fix", (flags_dir / "songs_fix").read_text(encoding="utf-8"), total_tracks=5)
                self.assertTrue(parsed_sig["reuse_existing"])
            finally:
                pipe.FLAGS_DIR = old_flags
                pipe._is_pipeline_lock_active = old_chk

            # patch_gateway.py injects valid, AST-compilable Python into both callback & text handlers (idempotently!)
            mock_tg = tmp / "telegram.py"
            mock_tg.write_text(
                "import os, logging\nlogger = logging.getLogger(__name__)\n"
                "class MockTG:\n"
                "    async def _cb(self, query, data):\n"
                "        # --- Update prompt callbacks ---\n"
                "        return\n"
                "    async def _handle_text_message(self, update, context, msg):\n"
                "        event = self._build_message_event(msg, MessageType.TEXT, update_id=update.update_id)\n"
                "        return event\n"
                "    async def _handle_command(self, update, context, msg):\n"
                "        event = self._build_message_event(msg, MessageType.COMMAND, update_id=update.update_id)\n"
                "        return event\n",
                encoding="utf-8",
            )
            gw_mod = _load_module("patch_gateway_e2e", SCRIPTS_DIR / "patch_gateway.py")
            gw_mod.GATEWAY_FILE = str(mock_tg)
            self.assertTrue(gw_mod.patch())
            self.assertTrue(gw_mod.patch(), "patch_gateway.patch() must be cleanly idempotent")
            patched_src = mock_tg.read_text(encoding="utf-8")
            ast.parse(patched_src)
            self.assertEqual(patched_src.count(gw_mod.PATCH_MARKER), 1)
            self.assertEqual(patched_src.count(gw_mod.TEXT_PATCH_MARKER), 1)
            self.assertEqual(patched_src.count(gw_mod.CMD_PATCH_MARKER), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_09_augment_dict_unpack_and_reuse_existing_e2e(self):
        """E2E: augment_existing_session unpacks dict from generate_stem() AND reuses existing augmented FLACs at $0."""
        import wave
        tmp = Path(tempfile.mkdtemp(prefix="e2e_aug_"))
        has_ffmpeg = shutil.which("ffmpeg") is not None

        def _write_wav(path, frames=48000):
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(48000)
                wf.writeframes(b"\x10\x00\xf0\xff" * frames)

        try:
            mp_path = REPO_ROOT / "data" / "skills" / "master-producer" / "master-producer" / "scripts" / "master-producer.py"
            mp_mod = _load_module("mp_aug_e2e", mp_path)

            sess = tmp / "session"
            daw_stems = sess / "daw_stems"
            daw_stems.mkdir(parents=True)
            (sess / "production_plan.json").write_text(json.dumps({"bpm": 149, "key": "Dm"}), encoding="utf-8")

            main_wav = daw_stems / "01_main.wav"
            old_extra = daw_stems / "07_extra_instrument.wav"
            aug_single = sess / "stems" / "augmented" / "singles" / "2026-12-19"
            aug_single.mkdir(parents=True)
            gen_flac = aug_single / "extra_instrument_stable-audio-25.flac"

            if has_ffmpeg:
                subprocess.run(
                    ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=55:duration=12:sample_rate=48000", "-ar", "48000", "-ac", "2", str(main_wav)],
                    check=True, timeout=20,
                )
                subprocess.run(
                    ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "anoisesrc=duration=12:sample_rate=48000", "-compression_level", "0", "-ar", "48000", "-ac", "2", str(gen_flac)],
                    check=True, timeout=20,
                )
            else:
                _write_wav(main_wav, frames=96000)
                gen_flac.write_bytes(b"fLaC" + (b"\x01\x02\x03\x04" * 30000))
            shutil.copy2(main_wav, old_extra)
            self.assertGreater(gen_flac.stat().st_size, 100_000)

            orig_gen = mp_mod.generate_stem
            orig_probe = mp_mod._probe_wav_duration_sec
            orig_analyze = mp_mod.analyze_stem
            orig_align = mp_mod.align_stem_to_main
            orig_fx = mp_mod.process_stem_effects
            orig_lvl = mp_mod.measure_post_fx_stem_levels
            orig_sub = mp_mod.subprocess.run
            calls = []
            try:
                def _fake_generate_stem(stem_name, prompt, duration=15, stems_dir=None, model_override=None):
                    calls.append((stem_name, model_override))
                    return {
                        "role": stem_name,
                        "model": model_override or "stable-audio-25",
                        "prompt": prompt,
                        "file": str(gen_flac),
                        "generation_time": 1.2,
                        "cost": {"cost_usd": 0.19},
                    }

                mp_mod.generate_stem = _fake_generate_stem
                if not has_ffmpeg:
                    mp_mod._probe_wav_duration_sec = lambda p, default_sec=220.0: 12.0
                    mp_mod.analyze_stem = lambda p: {"rms": -20.0}
                    mp_mod.align_stem_to_main = lambda p, *a, **kw: p
                    mp_mod.process_stem_effects = lambda p, *a, **kw: p
                    mp_mod.measure_post_fx_stem_levels = lambda items: {}

                    class _FakeRes:
                        returncode = 0
                        stderr = ""
                        stdout = ""

                    def _fake_sub(cmd, *a, **kw):
                        if cmd and str(cmd[0]) == "ffmpeg" and str(cmd[-1]).endswith(".wav"):
                            _write_wav(Path(cmd[-1]), frames=30000)
                        return _FakeRes()

                    mp_mod.subprocess.run = _fake_sub

                # Pass 1: fresh generate_stem dict unpacking -> writes 09_extra_instrument_2.wav (no TypeError!)
                res1 = mp_mod.augment_existing_session(str(sess), "extra_instrument", "dark bowed solo cello lament")
                self.assertTrue(res1["success"])
                self.assertEqual(len(calls), 1)
                self.assertEqual(res1["model"], "stable-audio-25")
                self.assertAlmostEqual(float(res1["cost_usd"]), 0.19, places=2)
                self.assertTrue(os.path.isfile(res1["stem_file"]))
                self.assertEqual(os.path.basename(res1["stem_file"]), "09_extra_instrument_2.wav")
                self.assertGreater(os.path.getsize(res1["stem_file"]), 50_000)

                # Pass 2: reuse_existing=True -> ZERO generate_stem calls, $0.00, writes 10_extra_instrument_3.wav
                res2 = mp_mod.augment_existing_session(str(sess), "extra_instrument", "dark bowed solo cello lament", reuse_existing=True)
                self.assertTrue(res2["success"])
                self.assertEqual(len(calls), 1, "reuse_existing=True must NOT invoke Venice generate_stem again")
                self.assertIn("reused", res2["model"])
                self.assertEqual(float(res2["cost_usd"]), 0.0)
                self.assertEqual(os.path.basename(res2["stem_file"]), "10_extra_instrument_3.wav")
                self.assertGreater(os.path.getsize(res2["stem_file"]), 50_000)
            finally:
                mp_mod.generate_stem = orig_gen
                mp_mod._probe_wav_duration_sec = orig_probe
                mp_mod.analyze_stem = orig_analyze
                mp_mod.align_stem_to_main = orig_align
                mp_mod.process_stem_effects = orig_fx
                mp_mod.measure_post_fx_stem_levels = orig_lvl
                mp_mod.subprocess.run = orig_sub
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_10_sample_adjustments_and_upgrade_to_full_album_e2e(self):
        """E2E: sample edits carry forward into upgrade_full, archive samples safely, switch state to mode='full'/220s, and patched gateway compiles."""
        import py_compile

        tmp = Path(tempfile.mkdtemp(prefix="e2e_sample_to_full_"))
        try:
            ap = _load_module("album_pipeline_e2e_s2f", SCRIPTS_DIR / "album_pipeline.py")
            gw = _load_module("patch_gateway_e2e_s2f", SCRIPTS_DIR / "patch_gateway.py")

            state_file = tmp / "pipeline_state.json"
            lock_file = tmp / "album_pipeline.lock"
            flags_dir = tmp / "flags"
            exports_dir = tmp / "exports"
            archive_root = tmp / "archive"
            flags_dir.mkdir(parents=True)
            (exports_dir / "arcade-mausoleum").mkdir(parents=True)
            (exports_dir / "arcade-mausoleum" / "01_COIN_GRAVE_MASTER.flac").write_bytes(b"fLaC" + b"\x00" * 4096)

            proposal = {
                "album": "ARCADE MAUSOLEUM",
                "tracks": ["COIN GRAVE", "CRT CANDLES", "JOYSTICK RITE", "PIXEL WAKE", "GAME OVER"],
                "bpm": "140-148",
                "key": "Fm",
                "subgenre": "dark california bass / witch-house trap",
                "brief": "Dark witch-house bass in Fm.",
            }
            ap._record_sample_adjustment(proposal, "remaster", [1, 2, 3, 4, 5], "Way heavier 808 sub-bass")
            ap._record_sample_adjustment(proposal, "redo", [3], "Tighter less random instruments")

            init_state = {
                "proposal": proposal,
                "mode": "sample",
                "duration": 20,
                "phase": 3,
                "completed_tracks": [{"track": i, "title": t} for i, t in enumerate(proposal["tracks"], 1)],
                "tracklist": [{"track": i, "title": t} for i, t in enumerate(proposal["tracks"], 1)],
            }
            state_file.write_text(json.dumps(init_state, indent=2), encoding="utf-8")

            orig_state = ap.STATE_FILE
            orig_lock = ap.LOCK_FILE
            orig_flags = ap.FLAGS_DIR
            orig_arch = ap._archive_and_clear_album_tracks
            try:
                ap.STATE_FILE = str(state_file)
                ap.LOCK_FILE = str(lock_file)
                ap.FLAGS_DIR = str(flags_dir)
                ap._archive_and_clear_album_tracks = lambda slug, session_slugs=None, reason="album_remake": orig_arch(
                    slug,
                    session_slugs=session_slugs,
                    reason=reason,
                    daw_exports_base=str(tmp / "daw_exports"),
                    daw_sessions_base=str(tmp / "daw_sessions"),
                    music_exports_base=str(exports_dir),
                    archive_base=str(archive_root),
                    completed_tracks_file=str(tmp / "completed_tracks.json"),
                )

                # Execute CLI upgrade_full transition (simulating button/CLI sample -> full upgrade)
                rc = ap.run_fix_songs_cli(
                    None,
                    "all",
                    fix_mode="upgrade_full",
                    feedback="Make Drop 2 hit even harder",
                )
                self.assertEqual(rc, 0)

                updated = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(updated["mode"], "full")
                self.assertEqual(int(updated["duration"]), 220)
                self.assertTrue(updated.get("upgraded_from_samples"))
                self.assertTrue(updated.get("force_fresh_phase1"))
                self.assertEqual(updated["phase"], 1)
                self.assertEqual(updated["tracklist"], [])
                brief_after = updated["proposal"]["brief"]
                self.assertIn("[USER REVISION]:", brief_after)
                self.assertIn("Way heavier 808 sub-bass", brief_after)
                self.assertIn("Tighter less random instruments", brief_after)
                self.assertIn("Make Drop 2 hit even harder", brief_after)
                # Sample exports archived safely
                self.assertTrue(list(archive_root.rglob("*01_COIN_GRAVE_MASTER.flac")))
            finally:
                ap.STATE_FILE = orig_state
                ap.LOCK_FILE = orig_lock
                ap.FLAGS_DIR = orig_flags
                ap._archive_and_clear_album_tracks = orig_arch

            # Verify patched telegram.py compiles cleanly with all new More Edits & upgrade_full handlers
            fake_tg = tmp / "telegram.py"
            fake_tg.write_text(
                "import os, logging\nlogger = logging.getLogger(__name__)\nclass Bot:\n"
                "    async def _handle_callback(self, query):\n"
                "        data = query.data\n"
                "        # --- Update prompt callbacks ---\n"
                "        return\n"
                "    async def _handle_text_message(self, update):\n"
                "        msg = update.message\n"
                "        event = self._build_message_event(msg, MessageType.TEXT, update_id=update.update_id)\n"
                "        return event\n"
                "    async def _handle_command(self, update):\n"
                "        msg = update.message\n"
                "        event = self._build_message_event(msg, MessageType.COMMAND, update_id=update.update_id)\n"
                "        return event\n",
                encoding="utf-8",
            )
            orig_gw = gw.GATEWAY_FILE
            try:
                gw.GATEWAY_FILE = str(fake_tg)
                self.assertTrue(gw.patch())
                py_compile.compile(str(fake_tg), doraise=True)
                patched_txt = fake_tg.read_text(encoding="utf-8")
                self.assertIn("songs:upgrade_full", patched_txt)
                self.assertIn("songs:more_edits:", patched_txt)
                self.assertIn("reject_full_preset:", patched_txt)
            finally:
                gw.GATEWAY_FILE = orig_gw
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
