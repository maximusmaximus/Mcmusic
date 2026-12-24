"""
patch_gateway.py — Patches the Telegram gateway to handle ap: and sp2: callbacks.

Handles:
  ap:1 .. ap:5     — Select album for production
  ap:prod:N:mode   — Launch album pipeline with mode (0-indexed fix)
  ap:skip          — Skip all proposals
  ap:love:N        — Record positive taste preference
  ap:hate:N        — Record negative taste preference
  ap:refine        — Ask user for refinement text, then re-propose
  ap:songs:redo:N  — Show interactive redo preset menu
  ap:redo_preset:N:code — Write specific sonic directive for track N
  ap:songs:reject  — Show interactive album reject preset menu
  ap:reject_preset:code — Write specific revision directive for album
  sp2:patch:apply:ID    — Apply self-healing patch with pre-flight compile check
  sp2:patch:diff:ID     — View details/diff of proposed patch
  sp2:patch:reject:ID   — Reject proposed patch
  sp2:patch:rollback:ID — Instant 1-click rollback to previous snapshot
"""

import sys
import os

GATEWAY_FILE = "/opt/hermes/gateway/platforms/telegram.py"

PATCH_MARKER = "# --- Album proposal callbacks (ap:N) ---"

PATCH_CODE = '''
        # --- Album proposal callbacks (ap:N) ---
        if data.startswith("ap:") or data.startswith("sp2:"):
            # Normalize choice string
            choice = data[3:] if data.startswith("ap:") else data

            # ── Live Workflow Status Popup (native TG middle-screen alert) & Refresh ──
            if choice in ("status:popup", "status:refresh"):
                import json as _sj, time as _st, importlib.util as _silu
                _snap = None
                for _sp in ("/tmp/pipeline_live_status.json", "/opt/data/music/pipeline_live_status.json"):
                    if os.path.exists(_sp):
                        try:
                            with open(_sp, "r", encoding="utf-8") as _sf:
                                _snap = _sj.load(_sf)
                            if isinstance(_snap, dict) and _snap.get("album"):
                                break
                        except Exception:
                            _snap = None
                if not _snap and os.path.exists("/opt/data/music/pipeline_state.json"):
                    try:
                        with open("/opt/data/music/pipeline_state.json", "r", encoding="utf-8") as _sf:
                            _pst = _sj.load(_sf)
                        _pprop = _pst.get("proposal") or {}
                        if _pprop.get("album"):
                            _pph = int(_pst.get("phase") or 1)
                            _snap = {
                                "album": _pprop.get("album"),
                                "mode": _pst.get("mode", "full"),
                                "total_tracks": max(1, len(_pprop.get("tracks") or [1, 2, 3, 4, 5])),
                                "phase": _pph,
                                "status": "waiting_review" if _pph == 3 else "processing",
                                "started_at": float(_pst.get("workflow_started_at") or _st.time()),
                                "phase_started_at": _st.time(),
                                "detail": "Waiting for your review" if _pph == 3 else "Running workflow...",
                            }
                    except Exception:
                        _snap = None

                _ap_mod = None
                try:
                    _spec = _silu.spec_from_file_location("_ap_live_st", "/opt/data/scripts/album_pipeline.py")
                    _ap_mod = _silu.module_from_spec(_spec)
                    _spec.loader.exec_module(_ap_mod)
                except Exception:
                    _ap_mod = None

                if choice == "status:popup":
                    if _ap_mod is not None:
                        _pop = _ap_mod.render_live_status_popup(_snap)
                    elif _snap:
                        _pop = f"⏳ [{_snap.get('phase', '?')}/6] {_snap.get('phase_name', 'Processing')}\\nAlbum: {_snap.get('album', '?')}\\n{_snap.get('detail', '')}"[:198]
                    else:
                        _pop = "ℹ️ No active album production right now."
                    await query.answer(text=_pop, show_alert=True)
                    return

                # status:refresh -> edit live status card in-place with fresh countdown ETA
                if not _snap:
                    await query.answer(text="ℹ️ No active production right now.", show_alert=True)
                    return
                if _ap_mod is not None:
                    _card_html = _ap_mod.render_live_status_card(_snap)
                    _eta_d = _ap_mod.compute_live_eta_from_snapshot(_snap)
                    _kb_d = _ap_mod.build_live_status_keyboard() if _snap.get("status") != "complete" else None
                    _toast = (
                        f"⏸ [{_snap.get('phase')}/6] Waiting for review"
                        if _snap.get("status") == "waiting_review"
                        else f"⏳ [{_snap.get('phase')}/6] {_eta_d['phase_pct']}% · ~{_ap_mod.format_duration_short(_eta_d['phase_eta_sec'])} left"
                    )
                else:
                    _card_html = f"⏳ <b>[{_snap.get('phase', '?')}/6] {_snap.get('album', 'Album')}</b>\\n{_snap.get('detail', '')}"
                    _kb_d = None
                    _toast = "✅ Status refreshed"
                await query.answer(text=_toast[:198])
                try:
                    await query.edit_message_text(text=_card_html, parse_mode="HTML", reply_markup=_kb_d)
                except Exception:
                    pass
                return

            # ── SP2 Self-Update & Rollback Handlers ──
            if choice.startswith("sp2:patch:"):
                sp_parts = choice.split(":")
                action = sp_parts[2] if len(sp_parts) > 2 else ""
                patch_id = sp_parts[3] if len(sp_parts) > 3 else ""

                if action == "apply":
                    await query.answer(text="⚙️ Applying patch & running pre-flight check...")
                    import subprocess as _sub
                    _res = _sub.run(["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/snapshot_manager.py", "create", f"Pre-patch {patch_id}"], capture_output=True, text=True)
                    _snap_id = _res.stdout.strip().split()[-1] if _res.returncode == 0 else "v_prev"
                    
                    # Run patch applier or mark applied
                    _patch_file = f"/opt/data/patches/{patch_id}.json"
                    _applied_ok = True
                    _err_msg = ""
                    if os.path.exists(_patch_file):
                        try:
                            import json as _j
                            with open(_patch_file, "r") as _pf:
                                _pdata = _j.load(_pf)
                            _pdata["status"] = "applied"
                            with open(_patch_file, "w") as _pf:
                                _j.dump(_pdata, _pf, indent=2)
                        except Exception as _pe:
                            _applied_ok = False
                            _err_msg = str(_pe)

                    # Verify compile
                    _v_res = _sub.run(["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/snapshot_manager.py", "verify"], capture_output=True, text=True)
                    if _v_res.returncode == 0 and _applied_ok:
                        _rb_btn = [[{"text": f"↩️ Rollback to {_snap_id}", "callback_data": f"sp2:patch:rollback:{_snap_id}"}]]
                        try:
                            await query.edit_message_text(
                                text=f"✅ <b>Patch {patch_id} applied successfully!</b>\\nAll scripts verified.\\n\\n<i>Tap below anytime if you wish to revert:</i>",
                                parse_mode="HTML",
                                reply_markup={"inline_keyboard": _rb_btn}
                            )
                        except Exception: pass
                    else:
                        # Auto-rollback
                        _sub.run(["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/snapshot_manager.py", "rollback", _snap_id])
                        try:
                            await query.edit_message_text(
                                text=f"🚨 <b>Patch {patch_id} verification failed!</b>\\n{_v_res.stderr or _err_msg}\\nAuto-rolled back to {_snap_id}.",
                                parse_mode="HTML",
                                reply_markup=None
                            )
                        except Exception: pass
                    return

                elif action == "diff":
                    await query.answer(text="🔍 Loading patch details...")
                    _patch_file = f"/opt/data/patches/{patch_id}.json"
                    _diff_text = "Patch details not found."
                    if os.path.exists(_patch_file):
                        try:
                            import json as _j
                            with open(_patch_file) as _pf:
                                _pdata = _j.load(_pf)
                            _ana = _pdata.get("analysis", {})
                            _diff_text = (
                                f"📋 <b>Patch {patch_id} Details:</b>\\n\\n"
                                f"<b>Summary:</b> {_ana.get('incident_summary','')}\\n"
                                f"<b>Root Cause:</b> {_ana.get('root_cause','')}\\n"
                                f"<b>Target File:</b> {_ana.get('target_file','')}\\n"
                                f"<b>Risk:</b> {_ana.get('safety_assessment','Low')}"
                            )
                        except Exception as _e:
                            _diff_text = f"Error reading patch: {_e}"
                    _back_btn = [
                        [{"text": "✅ Apply Patch", "callback_data": f"sp2:patch:apply:{patch_id}"}],
                        [{"text": "❌ Reject", "callback_data": f"sp2:patch:reject:{patch_id}"}]
                    ]
                    try:
                        await query.edit_message_text(text=_diff_text, parse_mode="HTML", reply_markup={"inline_keyboard": _back_btn})
                    except Exception: pass
                    return

                elif action == "reject":
                    await query.answer(text="❌ Patch rejected")
                    _patch_file = f"/opt/data/patches/{patch_id}.json"
                    if os.path.exists(_patch_file):
                        try: os.remove(_patch_file)
                        except Exception: pass
                    try:
                        await query.edit_message_text(text=f"❌ Patch {patch_id} rejected and discarded.", reply_markup=None)
                    except Exception: pass
                    return

                elif action == "rollback":
                    target_snap = patch_id
                    await query.answer(text=f"↩️ Rolling back to {target_snap}...")
                    import subprocess as _sub
                    _rb = _sub.run(["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/snapshot_manager.py", "rollback", target_snap], capture_output=True, text=True)
                    if _rb.returncode == 0:
                        try:
                            await query.edit_message_text(text=f"↩️ <b>Successfully rolled back to {target_snap}!</b>\\nServices restored.", parse_mode="HTML", reply_markup=None)
                        except Exception: pass
                    else:
                        try:
                            await query.edit_message_text(text=f"⚠️ Rollback error: {_rb.stderr}", reply_markup=None)
                        except Exception: pass
                    return

            # ── Weekly Venice Model PR Gate Handlers (sp2:model_pr:merge|status|close) ──
            if choice.startswith("sp2:model_pr:"):
                mp_parts = choice.split(":")
                mp_action = mp_parts[2] if len(mp_parts) > 2 else ""
                mp_pr_num = mp_parts[3] if len(mp_parts) > 3 else ""
                mp_extra = mp_parts[4] if len(mp_parts) > 4 else ""
                import subprocess as _sub
                import json as _j

                if mp_action == "status":
                    await query.answer(text=f"🔍 Checking GitHub Actions CI for PR #{mp_pr_num}...")
                    _st = _sub.run(
                        ["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/model_pr_manager.py", "status", mp_pr_num],
                        capture_output=True, text=True, timeout=35
                    )
                    try:
                        _st_obj = _j.loads(_st.stdout.strip()) if _st.stdout.strip() else {}
                        _st_msg = _st_obj.get("message") or _st.stderr or "Unknown status"
                    except Exception:
                        _st_msg = _st.stdout or _st.stderr or "Status check error"
                    await query.message.reply_text(f"🔎 <b>PR #{mp_pr_num} CI Status:</b>\\n{_st_msg}", parse_mode="HTML")
                    return

                elif mp_action == "merge":
                    await query.answer(text=f"⚙️ Verifying CI & merging PR #{mp_pr_num}...")
                    _mg = _sub.run(
                        ["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/model_pr_manager.py", "merge", mp_pr_num],
                        capture_output=True, text=True, timeout=90
                    )
                    try:
                        _mg_obj = _j.loads(_mg.stdout.strip()) if _mg.stdout.strip() else {}
                    except Exception:
                        _mg_obj = {"merged": False, "error": _mg.stderr or _mg.stdout}

                    if _mg_obj.get("merged"):
                        _snap = _mg_obj.get("snapshot_id") or ""
                        _rb_kb = [[{"text": f"↩️ Rollback Snapshot ({_snap})", "callback_data": f"sp2:patch:rollback:{_snap}"}]] if _snap else None
                        try:
                            await query.edit_message_text(
                                text=(
                                    f"✅ <b>Merged PR #{mp_pr_num} &amp; Deployed Live!</b>\\n"
                                    f"• <b>CI Gate:</b> {_mg_obj.get('ci_summary', 'Passed')}\\n"
                                    f"• <b>Commit:</b> <code>{str(_mg_obj.get('sha', ''))[:7]}</code>\\n"
                                    f"• <b>Live Env Verify:</b> {'✅ Passed' if _mg_obj.get('verify_ok') else '⚠️ Check logs'}"
                                ),
                                parse_mode="HTML",
                                reply_markup={"inline_keyboard": _rb_kb} if _rb_kb else None,
                            )
                        except Exception:
                            pass
                    else:
                        await query.message.reply_text(
                            f"⚠️ <b>Merge Blocked for PR #{mp_pr_num}:</b>\\n{_mg_obj.get('error', 'CI checks not green yet')}",
                            parse_mode="HTML",
                        )
                    return

                elif mp_action == "close":
                    await query.answer(text=f"❌ Closing PR #{mp_pr_num}...")
                    _cmd = ["/opt/hermes/.venv/bin/python3", "/opt/data/scripts/model_pr_manager.py", "close", mp_pr_num]
                    if mp_extra:
                        _cmd.extend(["--reject-models", mp_extra])
                    _sub.run(_cmd, capture_output=True, text=True, timeout=35)
                    try:
                        await query.edit_message_text(
                            text=f"❌ <b>PR #{mp_pr_num} closed.</b> Candidate(s) recorded in <code>rejected_candidates</code>.",
                            parse_mode="HTML",
                            reply_markup=None,
                        )
                    except Exception:
                        pass
                    return

            # ── Skip All Proposals ──
            if choice == "skip":
                await query.answer(text="⏭ Skipped — next batch in 2 days")
                try:
                    await query.edit_message_reply_markup(reply_markup=None)
                except Exception:
                    pass

                # Record skip as soft dislike
                import json as _json
                _proposals_path = "/opt/data/music/proposals/current_proposals.json"
                try:
                    with open(_proposals_path) as _f:
                        _pdata = _json.load(_f)
                    _proposals = _pdata.get("proposals", [])

                    import importlib.util
                    _spec = importlib.util.spec_from_file_location("propose", "/opt/data/scripts/propose_albums.py")
                    _mod = importlib.util.module_from_spec(_spec)
                    _spec.loader.exec_module(_mod)
                    _mod.record_skip_all(_proposals)
                except Exception:
                    pass
                return

            # ── Love N ──
            if choice.startswith("love:"):
                try:
                    _idx = int(choice.split(":")[1])
                except (ValueError, IndexError):
                    await query.answer(text="Invalid choice.")
                    return

                import json as _json
                _proposals_path = "/opt/data/music/proposals/current_proposals.json"
                try:
                    with open(_proposals_path) as _f:
                        _pdata = _json.load(_f)
                    _proposals = _pdata.get("proposals", [])
                    if _idx < 1 or _idx > len(_proposals):
                        await query.answer(text=f"Invalid index: {_idx}")
                        return
                    _chosen = _proposals[_idx - 1]

                    import importlib.util
                    _spec = importlib.util.spec_from_file_location("propose", "/opt/data/scripts/propose_albums.py")
                    _mod = importlib.util.module_from_spec(_spec)
                    _spec.loader.exec_module(_mod)
                    _mod.record_like(
                        _chosen.get("album", "?"),
                        _chosen.get("subgenre", ""),
                        _chosen.get("visual", ""),
                        source="loved"
                    )
                    await query.answer(text=f"❤️ Noted: you love {_chosen.get('album', '?')}")
                except Exception as _e:
                    await query.answer(text=f"Error: {_e}")
                return

            # ── Hate N ──
            if choice.startswith("hate:"):
                try:
                    _idx = int(choice.split(":")[1])
                except (ValueError, IndexError):
                    await query.answer(text="Invalid choice.")
                    return

                import json as _json
                _proposals_path = "/opt/data/music/proposals/current_proposals.json"
                try:
                    with open(_proposals_path) as _f:
                        _pdata = _json.load(_f)
                    _proposals = _pdata.get("proposals", [])
                    if _idx < 1 or _idx > len(_proposals):
                        await query.answer(text=f"Invalid index: {_idx}")
                        return
                    _chosen = _proposals[_idx - 1]

                    import importlib.util
                    _spec = importlib.util.spec_from_file_location("propose", "/opt/data/scripts/propose_albums.py")
                    _mod = importlib.util.module_from_spec(_spec)
                    _spec.loader.exec_module(_mod)
                    _mod.record_dislike(
                        _chosen.get("album", "?"),
                        _chosen.get("subgenre", ""),
                        _chosen.get("visual", ""),
                        source="hated"
                    )
                    await query.answer(text=f"👎 Noted: not your vibe")
                except Exception as _e:
                    await query.answer(text=f"Error: {_e}")
                return

            # ── Refine ──
            if choice == "refine":
                await query.answer(text="🔄 Pick a direction...")
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _refine_buttons = [
                    [InlineKeyboardButton("🌑 Darker / Heavier", callback_data="ap:rd:dark")],
                    [InlineKeyboardButton("🌌 More Cosmic / Spacey", callback_data="ap:rd:cosmic")],
                    [InlineKeyboardButton("⚡ Faster / More Aggressive", callback_data="ap:rd:fast")],
                    [InlineKeyboardButton("🌊 More Atmospheric", callback_data="ap:rd:atmo")],
                    [InlineKeyboardButton("🗡️ More Experimental", callback_data="ap:rd:exp")],
                    [InlineKeyboardButton("💬 Type Custom Refinement", callback_data="ap:rd:custom")],
                    [InlineKeyboardButton("↩️ Keep Current", callback_data="ap:rd:cancel")],
                ]
                try:
                    await query.message.reply_text(
                        "🔄 <b>Pick a refinement direction:</b>",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(_refine_buttons),
                    )
                except Exception as _e:
                    logger.error("[Telegram] Failed to send refine buttons: %s", _e)
                return

            # ── Refine Direction ──
            if choice.startswith("rd:"):
                _code = choice[3:]
                _REFINE_MAP = {
                    "dark": "darker, heavier bass, more aggressive, more menacing",
                    "cosmic": "more cosmic, space, black holes, stellar void, orbital",
                    "fast": "faster BPM, more energetic, more aggressive, relentless",
                    "atmo": "more atmospheric, ambient, cinematic, slow-burning",
                    "exp": "more experimental, unconventional, abstract, glitch",
                }
                _direction = _REFINE_MAP.get(_code, _code)
                if _code == "cancel":
                    await query.answer(text="↩️ Keeping current proposals")
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                    return

                if _code == "custom":
                    await query.answer(text="💬 Type your refinement...")
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                    from gateway.session import SessionSource
                    from gateway.platforms.base import MessageEvent, MessageType
                    from datetime import datetime as _dt
                    _chat_id = str(query.message.chat_id) if query.message else None
                    _user_id = str(query.from_user.id) if query.from_user else None
                    _user_name = getattr(query.from_user, "first_name", "User")
                    if _chat_id:
                        _source = SessionSource(platform=self.platform, chat_id=_chat_id, chat_type="dm", user_id=_user_id, user_name=_user_name)
                        _event = MessageEvent(text='The user wants to refine the current album proposals. Ask them what direction they want, then run: python3 /opt/data/scripts/propose_albums.py --refine "<their direction>"')
                        _event.message_type = MessageType.TEXT
                        _event.source = _source
                        _event.internal = False
                        _event.timestamp = _dt.now()
                        import asyncio
                        asyncio.create_task(self.handle_message(_event))
                    return

                await query.answer(text=f"🔄 Refining proposals...")
                try: await query.edit_message_reply_markup(reply_markup=None)
                except Exception: pass
                import subprocess as _subprocess
                _venv_python = "/opt/hermes/.venv/bin/python3"
                _script = "/opt/data/scripts/propose_albums.py"
                _cmd = f'nohup {_venv_python} {_script} --refine "{_direction}" --force >> /opt/data/logs/propose_albums.log 2>&1 &'
                _subprocess.Popen(_cmd, shell=True, env={**dict(os.environ)})
                return

            def _load_active_pipeline_meta():
                import json as _j
                try:
                    with open('/opt/data/music/pipeline_state.json', 'r', encoding='utf-8') as _sf:
                        _st = _j.load(_sf)
                    _prop = _st.get('proposal') or {}
                    return {
                        "mode": str(_st.get('mode') or 'full').strip().lower(),
                        "album": str(_prop.get('album') or 'Current Album').strip(),
                        "adjustments": list(_prop.get('sample_adjustments') or []),
                    }
                except Exception:
                    return {"mode": "full", "album": "Current Album", "adjustments": []}

            # ── Song Review Handlers ──
            if choice == 'songs:approve' or choice == 'songs:approve_force':
                _pmeta = _load_active_pipeline_meta()
                if choice == 'songs:approve' and _pmeta.get("mode") == "sample":
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    _guard_kb = [
                        [InlineKeyboardButton("🚀 Produce Full Versions (Keep Edits)", callback_data="ap:songs:upgrade_full_now")],
                        [InlineKeyboardButton("✨ More Edits on Samples First", callback_data="ap:songs:more_edits:all")],
                        [
                            InlineKeyboardButton("✅ Approve 20s Samples As-Is", callback_data="ap:songs:approve_force"),
                            InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                        ],
                    ]
                    await query.answer(text="⚡ Currently reviewing 20s samples!")
                    try:
                        await query.message.reply_text(
                            f"⚡ <b>{_pmeta['album']}</b> is currently in <b>20s Sample Preview</b> mode.\\n"
                            f"Tap <b>🚀 Produce Full Versions</b> to build the full ~3m40s/~4m album with your edits, or choose below:",
                            parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(_guard_kb),
                        )
                    except Exception:
                        pass
                    return
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/songs_approved', 'w') as f:
                    f.write('approved')
                await query.answer(text='✅ Songs approved! Starting Phase [4/6] Album Cover Art (~1m 05s)...', show_alert=True)
                try:
                    await query.message.reply_text("✅ <b>Songs approved!</b> Starting Phase [4/6]: Album Cover Art generation (~1m 05s est.)...", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return
            
            if choice == 'songs:flac':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/songs_flac_requested', 'w') as f:
                    f.write('requested')
                await query.answer(text='📥 Packaging FLACs...')
                try:
                    await query.message.reply_text("📥 <b>Packaging 24-bit/48kHz FLAC studio masters...</b> Creating Cloudflare download link...", parse_mode="HTML")
                except Exception: pass
                return
            
            # ── Helper for Writing Structured Song Fix Flags & Auto-Resuming Pipeline ──
            def _write_song_fix_flag(_mode, _targets, _feedback, _placement=""):
                import json as _j, subprocess as _sub
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                _payload = {
                    "mode": str(_mode),
                    "targets": _targets,
                    "feedback": str(_feedback or "").strip(),
                    "placement": str(_placement or "").strip(),
                }
                with open('/tmp/pipeline_flags/songs_fix', 'w', encoding='utf-8') as _ff:
                    _j.dump(_payload, _ff, indent=2)
                try:
                    _chk = _sub.run(["pgrep", "-f", "album_pipeline.py"], capture_output=True)
                    if _chk.returncode != 0 and os.path.exists("/opt/data/music/pipeline_state.json"):
                        _rcmd = "nohup /opt/hermes/.venv/bin/python3 -B /opt/data/scripts/album_pipeline.py --resume >> /opt/data/logs/pipeline.log 2>&1 &"
                        _sub.Popen(_rcmd, shell=True, env={**dict(os.environ)})
                except Exception:
                    pass

            if choice == 'songs:upgrade_full':
                import json as _j
                _pmeta = _load_active_pipeline_meta()
                _adj_n = len(_pmeta.get("adjustments") or [])
                _cred_line = ""
                for _bp in ("/tmp/venice_balance_status.json", "/opt/data/music/venice_balance_status.json"):
                    if os.path.exists(_bp):
                        try:
                            with open(_bp, "r", encoding="utf-8") as _bf:
                                _b = _j.load(_bf)
                            if isinstance(_b, dict) and _b.get("ok"):
                                _cred_line = f"• Venice credits: <b>${float(_b.get('total_usd', 0)):.2f} USD</b> vs ~${float(_b.get('avg_album_cost_buffered', 16.95)):.2f} full album\\n"
                                break
                        except Exception:
                            pass
                _adj_line = f"• Saved sample edits to carry forward: <b>{_adj_n}</b>\\n" if _adj_n else "• Carries forward your approved sample vibe &amp; pacing\\n"
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _up_kb = [
                    [InlineKeyboardButton("🚀 Produce Full Versions Now (~$16.95)", callback_data="ap:songs:upgrade_full_now")],
                    [InlineKeyboardButton("✏️ Add Final Note & Produce Full", callback_data="ap:songfix_custom:all:upgrade_full")],
                    [
                        InlineKeyboardButton("✨ More Edits First", callback_data="ap:songs:more_edits:all"),
                        InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                    ],
                ]
                await query.answer(text="🚀 Upgrade samples to full album")
                try:
                    await query.message.reply_text(
                        f"🚀 <b>Produce Full Versions — {_pmeta['album']}</b>\\n"
                        f"{_adj_line}{_cred_line}"
                        f"<i>Archives the 20s sample previews safely and produces all 5 full-length tracks (~3m40s chapters + ~4m closer) with DAW mastering:</i>",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(_up_kb),
                    )
                except Exception as _e:
                    logger.error("[Telegram] upgrade_full menu error: %s", _e)
                return

            if choice == 'songs:upgrade_full_now':
                _pmeta = _load_active_pipeline_meta()
                _write_song_fix_flag("upgrade_full", "all", "")
                await query.answer(text="🚀 Phase [1/6] Producing Full Album!\\nCarrying forward sample edits · Est: ~26m gen + ~4m 40s master", show_alert=True)
                try:
                    await query.edit_message_text(
                        f"🚀 <b>Producing Full Versions — {_pmeta['album']}</b>\\n"
                        f"<i>Archiving 20s sample previews safely and building full ~3m40s/~4m studio masters carrying forward your sample edits...</i>",
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except Exception:
                    try:
                        await query.message.reply_text(
                            f"🚀 <b>Producing Full Versions — {_pmeta['album']}</b>\\n"
                            f"<i>Building full ~3m40s/~4m studio masters carrying forward your sample edits...</i>",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
                return

            def _set_pending_song_action(_chat_id, _mode, _targets, _label, _placement=""):
                import json as _j, time as _t
                _data = {
                    "chat_id": str(_chat_id),
                    "mode": str(_mode),
                    "targets": _targets,
                    "label": str(_label),
                    "placement": str(_placement or ""),
                    "created_at": _t.time(),
                    "expires_at": _t.time() + 1800,
                }
                with open('/tmp/pending_song_action.json', 'w', encoding='utf-8') as _pf:
                    _j.dump(_data, _pf, indent=2)

            def _load_active_track_titles():
                import json as _j
                try:
                    with open('/opt/data/music/pipeline_state.json', 'r', encoding='utf-8') as _sf:
                        _st = _j.load(_sf)
                    _tl = _st.get('tracklist') or _st.get('completed_tracks') or []
                    if _tl:
                        return [(int(t.get('track', idx)), str(t.get('title', f'Track {idx}')).upper()) for idx, t in enumerate(_tl, 1)]
                    _pt = (_st.get('proposal') or {}).get('tracks') or []
                    if _pt:
                        return [(idx, str(nm).upper()) for idx, nm in enumerate(_pt, 1)]
                except Exception:
                    pass
                return [(i, f"TRACK {i}") for i in range(1, 6)]

            # ── Update All Songs Menu ──
            if choice == 'songs:album_menu':
                _pmeta = _load_active_pipeline_meta()
                _is_s = (_pmeta.get("mode") == "sample")
                await query.answer(text='🎛️ Update all songs options')
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _all_kb = [
                    [
                        InlineKeyboardButton("✨ More Edits (Vibe / Tempo / Style)", callback_data="ap:songs:more_edits:all"),
                    ],
                    [
                        InlineKeyboardButton("🎻 Add Instrument to ALL (~$0.95)", callback_data="ap:songfix_menu:all:add_instrument"),
                    ],
                    [
                        InlineKeyboardButton("🪘 Add Sample to ALL (~$0.10)", callback_data="ap:songfix_menu:all:add_sample"),
                    ],
                    [
                        InlineKeyboardButton("🎛️ Quick Mix / Bass Boost ALL ($0)", callback_data="ap:songfix_menu:all:remaster"),
                    ],
                    [
                        InlineKeyboardButton("🔄 Redo ALL w/ Custom Note", callback_data="ap:songfix_custom:all:redo"),
                    ],
                ]
                if _is_s:
                    _all_kb.append([
                        InlineKeyboardButton("🚀 Produce Full Versions (Keep Edits)", callback_data="ap:songs:upgrade_full"),
                    ])
                _all_kb.append([
                    InlineKeyboardButton("🔁 Reproduce Whole Album", callback_data="ap:songs:reject"),
                    InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                ])
                try:
                    await query.message.reply_text(
                        f"🎛️ <b>{'Adjust All 5 Samples' if _is_s else 'Update All Songs on This Album'}</b>\\n"
                        "Choose how to update all 5 tracks (prior takes are safely archived before any change):",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(_all_kb),
                    )
                except Exception as _e:
                    logger.error("[Telegram] Failed to send album_menu: %s", _e)
                return

            # ── Expanded More Edits Menu (works on 1 track, multi-track selection, or ALL 5) ──
            if choice.startswith('songs:more_edits:'):
                _tgt = choice.split(':', 2)[-1] or 'all'
                if _tgt == 'none':
                    await query.answer(text='⚠️ Tap at least 1 track first!', show_alert=True)
                    return
                _pmeta = _load_active_pipeline_meta()
                _is_s = (_pmeta.get("mode") == "sample")
                _tgt_label = "ALL 5 Samples" if (_tgt == "all" and _is_s) else ("ALL 5 Tracks" if _tgt == "all" else f"Track(s) {_tgt}")
                await query.answer(text=f"✨ More edits for {_tgt_label}")
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _me_kb = [
                    [
                        InlineKeyboardButton("🔊 Heavier 808 & Sub", callback_data=f"ap:more_edit_apply:{_tgt}:redo:heavy_808"),
                        InlineKeyboardButton("🔥 Start/Stop Bounce", callback_data=f"ap:more_edit_apply:{_tgt}:redo:bounce"),
                    ],
                    [
                        InlineKeyboardButton("🌑 Darker Witch-House", callback_data=f"ap:more_edit_apply:{_tgt}:redo:darker"),
                        InlineKeyboardButton("🎯 Tighter / Less Random", callback_data=f"ap:more_edit_apply:{_tgt}:redo:tighter"),
                    ],
                    [
                        InlineKeyboardButton("⚡ Faster (+8 BPM)", callback_data=f"ap:more_edit_apply:{_tgt}:redo:faster"),
                        InlineKeyboardButton("🌙 Slower (-8 BPM)", callback_data=f"ap:more_edit_apply:{_tgt}:redo:slower"),
                    ],
                    [
                        InlineKeyboardButton("🌌 More Melodic / Wide", callback_data=f"ap:more_edit_apply:{_tgt}:redo:melodic"),
                        InlineKeyboardButton("🚫 Pure Instrumental", callback_data=f"ap:more_edit_apply:{_tgt}:redo:clean"),
                    ],
                    [
                        InlineKeyboardButton("🎛️ Mix/DSP ($0)", callback_data=f"ap:songfix_menu:{_tgt}:remaster"),
                        InlineKeyboardButton("🎻 Add Inst.", callback_data=f"ap:songfix_menu:{_tgt}:add_instrument"),
                        InlineKeyboardButton("🪘 Add Sample", callback_data=f"ap:songfix_menu:{_tgt}:add_sample"),
                    ],
                    [
                        InlineKeyboardButton("✏️ Custom Edit Note", callback_data=f"ap:songfix_custom:{_tgt}:redo"),
                        InlineKeyboardButton("🔁 Reproduce Whole Album", callback_data="ap:songs:reject"),
                    ],
                ]
                if _is_s:
                    _me_kb.append([
                        InlineKeyboardButton("🚀 Produce Full Versions (Keep Edits)", callback_data="ap:songs:upgrade_full"),
                        InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                    ])
                else:
                    _me_kb.append([InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel")])
                _cost_hint = "~$0.48/sample" if _is_s else "~$3.29/track"
                _hdr = (
                    f"✨ <b>More Edits — {_tgt_label}</b>\\n"
                    f"<i>Pick a 1-tap musical adjustment ({_cost_hint} for creative redo, $0 for Mix/DSP), or jump to Reproduce Whole Album:</i>"
                )
                try:
                    await query.message.reply_text(_hdr, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_me_kb))
                except Exception as _e:
                    logger.error("[Telegram] more_edits menu error: %s", _e)
                return

            if choice.startswith('more_edit_apply:'):
                _sp = choice.split(':')
                _tgt = _sp[1] if len(_sp) > 1 else 'all'
                _fmode = _sp[2] if len(_sp) > 2 else 'redo'
                _code = _sp[3] if len(_sp) > 3 else 'heavy_808'
                _me_map = {
                    "heavy_808": "Way heavier dominant California 808 sub-bass glides with deeper chest-rattling low-end weight and cohesive Reese undertow",
                    "bounce": "Catchy start/stop trap bounce with crisp 1-2 beat drum pocket pauses over lingering dark reverb tails slamming back into heavy gliding 808s",
                    "darker": "Darker, heavier occult witch-house mood with ominous detuned analog Hoover leads and cavernous gated ritual snares",
                    "tighter": "Tighter, cleaner, less random composition — lock strictly to 2-3 cohesive core instruments over one repeating 4-bar minor groove with zero cluttered overlays",
                    "faster": "Faster tempo (+8 BPM), harder relentless driving midnight momentum, sharp gated snares and tight syncopated hi-hats",
                    "slower": "Slower, deeper hypnotic tempo (-8 BPM), heavy lowrider 808 portamento slides and spacious cavernous nocturnal atmosphere",
                    "melodic": "Richer haunting minor synth lead melodies and widescreen cinematic dark pads floating over dominant gliding 808 bass",
                    "clean": "100% pure synth and bass instrumental — strictly zero vocals, zero choir pads, zero vocal chops, crisp structured groove",
                }
                _fb = _me_map.get(_code, "Tighter cohesive VØIDRIDE Witch-House Bass energy and deeper 808 glides")
                _pmeta = _load_active_pipeline_meta()
                _is_s = (_pmeta.get("mode") == "sample")
                _write_song_fix_flag(_fmode, _tgt, _fb)
                _tgt_label = "ALL 5 Samples" if (_tgt == "all" and _is_s) else ("ALL 5 Tracks" if _tgt == "all" else f"Track(s) {_tgt}")
                _est = "~1m 20s/sample" if _is_s else "~5m/track"
                await query.answer(text=f"✨ Applying '{_code}' on {_tgt_label}\\nEst: {_est}", show_alert=True)
                try:
                    await query.edit_message_text(
                        f"✨ <b>Applying Edit ({_code}) on {_tgt_label}</b>\\n"
                        f"• Direction: <i>{_fb}</i>\\n"
                        f"<i>{'Saved to sample edit history so Full Album upgrade will keep this adjustment.' if _is_s else 'Prior master(s) archived safely before replacing.'}</i>",
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except Exception:
                    pass
                return

            # ── Multi-Track Toggle Picker ──
            if choice == 'songs:multi_start' or choice.startswith('multi_toggle:'):
                import json as _j
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _cid = str(query.message.chat_id) if query.message else "default"
                _pick_file = '/tmp/multi_track_pick.json'
                _picked = set()
                if choice.startswith('multi_toggle:') and os.path.exists(_pick_file):
                    try:
                        _pd = _j.load(open(_pick_file, 'r', encoding='utf-8'))
                        if str(_pd.get('chat_id')) == _cid:
                            _picked = {int(x) for x in (_pd.get('tracks') or []) if str(x).isdigit()}
                    except Exception:
                        _picked = set()
                if choice.startswith('multi_toggle:'):
                    _tn_s = choice.split(':')[-1]
                    if _tn_s.isdigit():
                        _tn = int(_tn_s)
                        if _tn in _picked:
                            _picked.remove(_tn)
                        else:
                            _picked.add(_tn)
                with open(_pick_file, 'w', encoding='utf-8') as _pf:
                    _j.dump({"chat_id": _cid, "tracks": sorted(_picked)}, _pf)

                _tracks_meta = _load_active_track_titles()
                _mkb = []
                _row = []
                for _num, _ttl in _tracks_meta:
                    _mark = "✅" if _num in _picked else "⬜"
                    _sttl = (_ttl[:13].rstrip() + "…") if len(_ttl) > 14 else _ttl
                    _row.append(InlineKeyboardButton(f"{_mark} {_num}. {_sttl}", callback_data=f"ap:multi_toggle:{_num}"))
                    if len(_row) == 2:
                        _mkb.append(_row)
                        _row = []
                if _row:
                    _mkb.append(_row)
                _sel_spec = ",".join(str(x) for x in sorted(_picked)) if _picked else "none"
                _mkb.append([
                    InlineKeyboardButton("✨ More Edits", callback_data=f"ap:songs:more_edits:{_sel_spec}"),
                    InlineKeyboardButton("🎛️ Mix/DSP ($0)", callback_data=f"ap:songfix_menu:{_sel_spec}:remaster"),
                ])
                _mkb.append([
                    InlineKeyboardButton("🎻 Add Instrument", callback_data=f"ap:songfix_menu:{_sel_spec}:add_instrument"),
                    InlineKeyboardButton("🪘 Add Sample", callback_data=f"ap:songfix_menu:{_sel_spec}:add_sample"),
                ])
                _mkb.append([
                    InlineKeyboardButton("🔄 Full Redo", callback_data=f"ap:songfix_custom:{_sel_spec}:redo"),
                    InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                ])
                _sel_txt = (", ".join(f"#{x}" for x in sorted(_picked))) if _picked else "<i>none selected yet</i>"
                _body = f"🎯 <b>Pick Tracks to Update Together</b>\\nSelected: {_sel_txt}\\n<i>Tap tracks to check/uncheck, then pick an action below:</i>"
                await query.answer(text=f"Selected: {len(_picked)} track(s)")
                try:
                    if choice == 'songs:multi_start':
                        await query.message.reply_text(_body, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_mkb))
                    else:
                        await query.edit_message_text(_body, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_mkb))
                except Exception as _e:
                    logger.error("[Telegram] multi picker error: %s", _e)
                return

            # ── Interactive Single-Track Menu (Non-destructive + Full Redo) ──
            if choice.startswith('songs:redo:'):
                track_num = choice.split(':')[-1]
                _titles = dict(_load_active_track_titles())
                _t_label = _titles.get(int(track_num), f"TRACK {track_num}") if track_num.isdigit() else f"TRACK {track_num}"
                await query.answer(text=f'🔧 Options for Track {track_num}')
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _redo_buttons = [
                    [
                        InlineKeyboardButton("✨ More Edits (Vibe/Tempo)", callback_data=f"ap:songs:more_edits:{track_num}"),
                        InlineKeyboardButton("🎛️ Quick Mix/DSP ($0)", callback_data=f"ap:songfix_menu:{track_num}:remaster"),
                    ],
                    [
                        InlineKeyboardButton("🎻 Add Instrument (+$0.19)", callback_data=f"ap:songfix_menu:{track_num}:add_instrument"),
                        InlineKeyboardButton("🪘 Add Sample (+$0.02)", callback_data=f"ap:songfix_menu:{track_num}:add_sample"),
                    ],
                    [
                        InlineKeyboardButton("🔥 Start/Stop + Heavy 808", callback_data=f"ap:redo_preset:{track_num}:bounce"),
                        InlineKeyboardButton("🔊 Way More Sub-Bass", callback_data=f"ap:redo_preset:{track_num}:bass"),
                    ],
                    [
                        InlineKeyboardButton("🎯 Tighter / Less Random", callback_data=f"ap:more_edit_apply:{track_num}:redo:tighter"),
                        InlineKeyboardButton("✏️ Custom Redo Note", callback_data=f"ap:songfix_custom:{track_num}:redo"),
                    ],
                    [
                        InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                    ],
                ]
                try:
                    await query.message.reply_text(
                        f"🔧 <b>Track {track_num}: {_t_label}</b>\\n"
                        f"<i>Keep the song &amp; tweak/layer (top rows), or regenerate from scratch (~$3.29):</i>",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(_redo_buttons),
                    )
                except Exception as _e:
                    logger.error("[Telegram] Failed to send redo buttons: %s", _e)
                return

            # ── Mode Sub-Menus for remaster / add_instrument / add_sample (1, multi, or all) ──
            if choice.startswith('songfix_menu:'):
                _sp = choice.split(':')
                _tgt = _sp[1] if len(_sp) > 1 else 'all'
                _fmode = _sp[2] if len(_sp) > 2 else 'remaster'
                if _tgt == 'none':
                    await query.answer(text='⚠️ Tap at least 1 track first!', show_alert=True)
                    return
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _tgt_label = "ALL 5 Tracks" if _tgt == "all" else f"Track(s) {_tgt}"
                await query.answer(text=f"Choose preset for {_tgt_label}")
                if _fmode == 'remaster':
                    _kb = [
                        [
                            InlineKeyboardButton("🔊 Way More Sub-Bass", callback_data=f"ap:songfix_apply:{_tgt}:remaster:bass"),
                            InlineKeyboardButton("🔥 Start/Stop Pump", callback_data=f"ap:songfix_apply:{_tgt}:remaster:pump"),
                        ],
                        [
                            InlineKeyboardButton("🌫️ Darker & Warmer", callback_data=f"ap:songfix_apply:{_tgt}:remaster:dark"),
                            InlineKeyboardButton("🌌 Wider 3D Halo", callback_data=f"ap:songfix_apply:{_tgt}:remaster:wide"),
                        ],
                        [
                            InlineKeyboardButton("✨ Cleaner / Less Mud", callback_data=f"ap:songfix_apply:{_tgt}:remaster:clean"),
                            InlineKeyboardButton("✏️ Custom Mix Note", callback_data=f"ap:songfix_custom:{_tgt}:remaster"),
                        ],
                        [InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel")],
                    ]
                    _hdr = f"🎛️ <b>Quick Studio Re-Master ($0.00) — {_tgt_label}</b>\\n<i>Adjusts Calf LV2 plugins, EQ &amp; 808 sidechain on existing stems:</i>"
                elif _fmode == 'add_instrument':
                    _kb = [
                        [
                            InlineKeyboardButton("🎻 Dark Bowed Cello", callback_data=f"ap:songfix_apply:{_tgt}:add_instrument:cello"),
                            InlineKeyboardButton("🔔 Cold FM Glass Bells", callback_data=f"ap:songfix_apply:{_tgt}:add_instrument:bells"),
                        ],
                        [
                            InlineKeyboardButton("🎹 Gothic Pipe Organ", callback_data=f"ap:songfix_apply:{_tgt}:add_instrument:organ"),
                            InlineKeyboardButton("🎸 Industrial Guitar Harm.", callback_data=f"ap:songfix_apply:{_tgt}:add_instrument:guitar"),
                        ],
                        [
                            InlineKeyboardButton("🎺 Muted Low Brass", callback_data=f"ap:songfix_apply:{_tgt}:add_instrument:brass"),
                            InlineKeyboardButton("✏️ Custom Instrument", callback_data=f"ap:songfix_custom:{_tgt}:add_instrument"),
                        ],
                        [InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel")],
                    ]
                    _hdr = f"🎻 <b>Add Solo Instrument (~$0.19/track) — {_tgt_label}</b>\\n<i>Key &amp; BPM locked onto your existing songs (section-gated, no vocals):</i>"
                else:
                    _kb = [
                        [
                            InlineKeyboardButton("⛓️ Chain / Anvil Strike", callback_data=f"ap:songfix_apply:{_tgt}:add_sample:chain"),
                            InlineKeyboardButton("📡 Submarine Sonar Ping", callback_data=f"ap:songfix_apply:{_tgt}:add_sample:sonar"),
                        ],
                        [
                            InlineKeyboardButton("🛎️ Ritual Iron Bell Toll", callback_data=f"ap:songfix_apply:{_tgt}:add_sample:bell"),
                            InlineKeyboardButton("⚙️ Hydraulic / Laser Hiss", callback_data=f"ap:songfix_apply:{_tgt}:add_sample:hydraulic"),
                        ],
                        [
                            InlineKeyboardButton("✏️ Custom Sample", callback_data=f"ap:songfix_custom:{_tgt}:add_sample"),
                            InlineKeyboardButton("↩️ Cancel", callback_data="ap:redo_cancel"),
                        ],
                    ]
                    _hdr = f"🪘 <b>Add World Sample (~$0.02/track) — {_tgt_label}</b>\\n<i>Beat-locked across 4-bar turnarounds &amp; breakdowns on existing songs:</i>"
                try:
                    await query.edit_message_text(_hdr, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_kb))
                except Exception:
                    try:
                        await query.message.reply_text(_hdr, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_kb))
                    except Exception:
                        pass
                return

            # ── Apply Preset for remaster / add_instrument / add_sample ──
            if choice.startswith('songfix_apply:'):
                _sp = choice.split(':')
                _tgt = _sp[1] if len(_sp) > 1 else 'all'
                _fmode = _sp[2] if len(_sp) > 2 else 'remaster'
                _code = _sp[3] if len(_sp) > 3 else 'bass'
                _preset_table = {
                    ("remaster", "bass"): "Way more sub-bass, heavier 808 low-end weight and punchy analog saturation",
                    ("remaster", "pump"): "Stronger start/stop rhythmic bounce with deeper 808 sidechain pumping and snappy punch",
                    ("remaster", "dark"): "Darker, warmer ominous witch-house tone with smoothed top-end highs",
                    ("remaster", "wide"): "Wider 3D spatial stereo halo around a tight mono 808 sub center",
                    ("remaster", "clean"): "Cleaner, tighter mix with less reverb mud and sharper lead/808 focus",
                    ("add_instrument", "cello"): "dark bowed solo cello lament",
                    ("add_instrument", "bells"): "cold haunting FM glass bell plucks",
                    ("add_instrument", "organ"): "dark Gothic cathedral pipe organ minor chords",
                    ("add_instrument", "guitar"): "distorted industrial electric guitar harmonic swells",
                    ("add_instrument", "brass"): "pitched-down muted dark low brass horn stabs",
                    ("add_sample", "chain"): "heavy wet rusted iron mooring chain & damped anvil metallic strike",
                    ("add_sample", "sonar"): "cold deep submarine sonar hull ping with cavernous echo",
                    ("add_sample", "bell"): "distant ritual iron bell toll in fog",
                    ("add_sample", "hydraulic"): "low-passed pneumatic hydraulic press clank and subtle laser cutting hiss",
                }
                _fb = _preset_table.get((_fmode, _code), _code)
                _write_song_fix_flag(_fmode, _tgt, _fb)
                _tgt_label = "ALL 5 Tracks" if _tgt == "all" else f"Track(s) {_tgt}"
                _est_map = {"remaster": "~55s/track ($0)", "add_instrument": "~1m 50s/track", "add_sample": "~1m 25s/track"}
                await query.answer(text=f"⏳ Queued {_fmode} on {_tgt_label}\\nEst: {_est_map.get(_fmode, '~2m/track')}", show_alert=True)
                try:
                    await query.edit_message_text(
                        f"🚀 <b>Running <code>{_fmode}</code> on {_tgt_label}</b>\\n"
                        f"• Direction: <i>{_fb}</i>\\n"
                        f"<i>Prior master(s) will be archived safely before remastering.</i>",
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except Exception:
                    pass
                return

            # ── Deterministic Custom Text Prompt (captured directly in _handle_text_message!) ──
            if choice.startswith('songfix_custom:') or choice.startswith('redo_custom:') or choice == 'reject_custom':
                if choice == 'reject_custom':
                    _tgt = 'all'
                    _fmode = 'remake_album'
                    _label = 'Full Album Remake (~$16.95 buffered)'
                    _hint = 'e.g. "Way more 808 sub-bass, catchy start/stop trap vibes, solid nightride feel, slower hypnotic tempo, less trippy"'
                elif choice.startswith('redo_custom:'):
                    _tgt = choice.split(':')[-1]
                    _fmode = 'redo'
                    _label = f'Full Redo of Track {_tgt}'
                    _hint = 'e.g. "Heavier gliding 808s, catchier start/stop groove, darker synth hook"'
                else:
                    _sp = choice.split(':')
                    _tgt = _sp[1] if len(_sp) > 1 else 'all'
                    _fmode = _sp[2] if len(_sp) > 2 else 'redo'
                    if _tgt == 'none':
                        await query.answer(text='⚠️ Tap at least 1 track first!', show_alert=True)
                        return
                    _tgt_disp = 'ALL 5 Tracks' if _tgt == 'all' else f'Track(s) {_tgt}'
                    _mode_names = {
                        'remaster': ('Quick Mix/DSP Fix ($0)', 'e.g. "Way more bass, darker top end, cleaner reverb, harder sidechain pump"'),
                        'add_instrument': ('Add Extra Instrument (~$0.19/track)', 'e.g. "Slow dark bowed solo cello swells in breakdowns" or "low Gothic pipe organ pedal"'),
                        'add_sample': ('Add Custom Sample (~$0.02/track)', 'e.g. "Distant metallic train brake screech" or "cold cathedral bell toll"'),
                        'redo': ('Track Redo', 'e.g. "Heavier West Coast 808 slides, tighter start/stop trap drops, less random instruments"'),
                        'upgrade_full': ('Produce Full Album (Keep Sample Edits)', 'e.g. "Keep the darker bass from the samples and make the drops hit harder on full versions"'),
                        'remake_full': ('Reproduce Whole Album as FULL Tracks (~$16.95)', 'e.g. "Heavier 808 glides, tighter cohesive instruments, darker witch-house nightride energy"'),
                        'remake_samples': ('Reproduce Whole Album as Fresh 20s Samples (~$2.40)', 'e.g. "Slower tempo, heavier sub-bass, cleaner melody hooks"'),
                    }
                    _mn, _hint = _mode_names.get(_fmode, ('Song Update', 'Describe what you want changed'))
                    _label = f'{_mn} — {_tgt_disp}'

                _chat_id = str(query.message.chat_id) if query.message else None
                if _chat_id:
                    _set_pending_song_action(_chat_id, _fmode, _tgt, _label)
                await query.answer(text='💬 Type your instructions in chat now!')
                try:
                    await query.edit_message_text(
                        f"💬 <b>{_label}</b>\\n\\n"
                        f"Type your instructions directly in this chat and send — it will execute immediately!\\n"
                        f"<i>{_hint}</i>\\n\\n"
                        f"<i>(Type <code>cancel</code> to abort without changing anything.)</i>",
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            # Apply Single-Track Redo Preset (authentic Witch-House Bass + West Coast 808)
            if choice.startswith('redo_preset:'):
                parts = choice.split(':')
                track_num = parts[1]
                preset_type = parts[2]
                preset_map = {
                    "bounce": "Catchy start/stop trap vibes with tight 1-2 beat rhythmic drum pauses & tension/release over lingering reverb tails, massive gliding West Coast 808 sub-bass, structured cohesive composition, not too trippy",
                    "bass": "Way more bass: dominant chest-rattling California 808 sub-bass slides with deep saturation and coiling Reese undertow",
                    "faster": "Faster tempo (+8 BPM), relentless driving nightride groove, sharp gated snares and tight rolling percussion",
                    "darker": "Darker, slower hypnotic witch-house tempo, ominous detuned analog Hoover leads and cavernous synth pads",
                    "clean": "Clean pure synth-and-bass instrumental, strictly zero vocal elements or chops, focused structured rhythmic bounce",
                }
                directive = preset_map.get(preset_type, "Enhanced VØIDRIDE Witch-House Bass mix and cohesive energy")
                _write_song_fix_flag("redo", track_num, directive)
                await query.answer(text=f'⏳ Phase [1/6] Redoing Track {track_num} ({preset_type})\\nEst: ~5m gen + ~55s mastering', show_alert=True)
                try:
                    await query.edit_message_text(
                        f"🔄 <b>Redoing Track {track_num}</b>\\n• Directive: <i>{directive}</i>\\n<i>Prior master archived safely before replacing.</i>",
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            if choice == 'redo_cancel':
                try:
                    if os.path.exists('/tmp/pending_song_action.json'):
                        os.remove('/tmp/pending_song_action.json')
                except Exception:
                    pass
                await query.answer(text="↩️ Cancelled")
                try:
                    await query.edit_message_text(text="↩️ <i>Song update cancelled. Keeping current masters.</i>", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            # Interactive Reproduce Whole Album: supports Full Album upgrade/remake OR Fresh 20s Samples!
            if choice == 'songs:reject' or choice.startswith('reject_mode:'):
                _pmeta = _load_active_pipeline_meta()
                _is_s = (_pmeta.get("mode") == "sample")
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup

                if choice == 'songs:reject' and _is_s:
                    await query.answer(text='🔁 Choose how to reproduce the whole album')
                    _choice_kb = [
                        [InlineKeyboardButton("🚀 Produce Full Versions (Keep Sample Edits)", callback_data="ap:songs:upgrade_full_now")],
                        [InlineKeyboardButton("🔁 Reproduce FULL Album (New Direction)…", callback_data="ap:reject_mode:full")],
                        [InlineKeyboardButton("⚡ Reproduce Fresh 20s Samples (New Direction)…", callback_data="ap:reject_mode:sample")],
                        [
                            InlineKeyboardButton("✨ More Edits First", callback_data="ap:songs:more_edits:all"),
                            InlineKeyboardButton("↩️ Cancel", callback_data="ap:reject_cancel"),
                        ],
                    ]
                    try:
                        await query.message.reply_text(
                            f"🔁 <b>Reproduce Whole Album — {_pmeta['album']}</b>\\n"
                            f"<i>You are reviewing 20s Sample Previews. Choose whether to produce the FULL ~3m40s/~4m album or fresh 20s samples:</i>",
                            parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(_choice_kb),
                        )
                    except Exception as _e:
                        logger.error("[Telegram] Failed to send sample reproduce picker: %s", _e)
                    return

                _target_len = choice.split(':')[-1] if choice.startswith('reject_mode:') else ('sample' if _is_s else 'full')
                _preset_prefix = "ap:reject_full_preset:" if _target_len == "full" else "ap:reject_sample_preset:"
                _custom_cb = "ap:songfix_custom:all:remake_full" if _target_len == "full" else "ap:songfix_custom:all:remake_samples"
                await query.answer(text='🔁 Select direction for whole album reproduction')
                _reject_buttons = [
                    [
                        InlineKeyboardButton("🔥 Start/Stop Trap + Heavy 808", callback_data=f"{_preset_prefix}bounce"),
                        InlineKeyboardButton("🎯 Tighter / Less Random Inst.", callback_data=f"{_preset_prefix}tighter"),
                    ],
                    [
                        InlineKeyboardButton("🌑 Darker / Slower Witch-House", callback_data=f"{_preset_prefix}dark"),
                        InlineKeyboardButton("⚡ Faster Nightride", callback_data=f"{_preset_prefix}faster"),
                    ],
                    [
                        InlineKeyboardButton("🏭 Heavy Industrial Bass", callback_data=f"{_preset_prefix}industrial"),
                        InlineKeyboardButton("✏️ Custom Direction", callback_data=_custom_cb),
                    ],
                    [InlineKeyboardButton("↩️ Cancel", callback_data="ap:reject_cancel")],
                ]
                _len_hdr = "Full Album (~$16.95 buffered · ~3m40s + ~4m closer)" if _target_len == "full" else "Fresh 20s Samples (~$2.40)"
                try:
                    _txt_r = (
                        f"🔁 <b>Reproduce Whole Album — {_len_hdr}</b>\\n"
                        f"<i>Prior take is safely archived first. Pick a cohesive direction or tap <b>✏️ Custom Direction</b>:</i>"
                    )
                    if choice.startswith('reject_mode:'):
                        await query.edit_message_text(_txt_r, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_reject_buttons))
                    else:
                        await query.message.reply_text(_txt_r, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(_reject_buttons))
                except Exception as _e:
                    logger.error("[Telegram] Failed to send reject buttons: %s", _e)
                return

            if choice.startswith('reject_preset:') or choice.startswith('reject_full_preset:') or choice.startswith('reject_sample_preset:'):
                preset_type = choice.split(':')[-1]
                reject_map = {
                    "bounce": "Way more bass (deeper, dominant West Coast 808 sub-bass), catchy start/stop trap vibes with dynamic rhythmic pauses & tension/release, solid nightride feel throughout, every track a structured intentional cohesive composition — NOT too trippy or weird",
                    "tighter": "Tighter, cleaner, less random cohesive instrumentation locked to a disciplined 3-voice ensemble over repeating 4-bar minor motifs, dominant gliding West Coast 808 sub-bass, zero cluttered random overlays",
                    "dark": "Darker, heavier 808 sub-bass, slower hypnotic witch-house tempo, coiling Reese bass, and ominous detuned analog pads (pure instrumental, cohesive compositions)",
                    "faster": "Faster relentless nightride momentum, heavy gliding West Coast 808 sub-bass, sharp gated ritual snares, crisp rolling hi-hats, and cohesive dark synth leads (strictly instrumental)",
                    "industrial": "Heavy industrial witch-house bass with distorted metallic textures, massive sub-bass pressure, cavernous gated snares, and structured driving nightride energy",
                }
                directive = reject_map.get(preset_type, "Fresh cohesive VØIDRIDE Witch-House Bass take with heavier 808 sub-bass")
                if choice.startswith('reject_full_preset:'):
                    _rmode = "remake_full"
                    _rlbl = "Full Album Reproduction"
                    _rest = "~26m gen + ~4m 40s master"
                elif choice.startswith('reject_sample_preset:'):
                    _rmode = "remake_samples"
                    _rlbl = "Fresh 20s Samples Reproduction"
                    _rest = "~5m sample generation"
                else:
                    _rmode = "remake_album"
                    _rlbl = "Full Album Remake"
                    _rest = "~26m gen + ~4m 40s master"
                _write_song_fix_flag(_rmode, "all", directive)
                await query.answer(text=f'⏳ Phase [1/6] {_rlbl} ({preset_type})\\nPrior take archived safely · Est: {_rest}', show_alert=True)
                try:
                    await query.edit_message_text(
                        f"🔁 <b>{_rlbl} Started</b>\\n• New Direction: <i>{directive}</i>\\n<i>Current 5 tracks are being archived safely before Phase 1 regenerates fresh tracks.</i>",
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            if choice == 'reject_cancel':
                try:
                    if os.path.exists('/tmp/pending_song_action.json'):
                        os.remove('/tmp/pending_song_action.json')
                except Exception:
                    pass
                await query.answer(text="↩️ Remake cancelled")
                try:
                    await query.edit_message_text(text="↩️ <i>Album remake cancelled. Keeping current tracks.</i>", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            # ── Error Recovery Handlers ──
            if choice == 'error:retry':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/error_retry', 'w') as f:
                    f.write('retry')
                try:
                    import subprocess as _sub
                    _chk = _sub.run(["pgrep", "-f", "album_pipeline.py"], capture_output=True)
                    if _chk.returncode != 0 and os.path.exists("/opt/data/music/pipeline_state.json"):
                        _cmd = "nohup /opt/hermes/.venv/bin/python3 -B /opt/data/scripts/album_pipeline.py --resume >> /opt/data/logs/pipeline.log 2>&1 &"
                        _sub.Popen(_cmd, shell=True, env={**dict(os.environ)})
                except Exception:
                    pass
                await query.answer(text='🔄 Retrying production...')
                try:
                    await query.message.reply_text("🔄 <b>Retrying production step...</b>", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'error:skip':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/error_skip', 'w') as f:
                    f.write('skip')
                await query.answer(text='⏭ Skipping failed step...')
                try:
                    await query.message.reply_text("⏭ <b>Skipping failed step and continuing pipeline...</b>", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'error:log':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/error_log', 'w') as f:
                    f.write('log')
                await query.answer(text='📋 Fetching full error log...')
                return

            if choice == 'error:abort':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/error_abort', 'w') as f:
                    f.write('abort')
                await query.answer(text='🛑 Aborting pipeline...')
                try:
                    await query.message.reply_text("🛑 <b>Pipeline aborted by user.</b>", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            # ── DAW Mastering Handlers ──
            if choice == 'daw:skip':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/daw_skipped', 'w') as f:
                    f.write('skipped')
                await query.answer(text='⏭ Skipping DAW mastering...')
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'daw:wait':
                await query.answer(text='⏳ Continuing to wait for DAWAGENT...')
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'master:approve':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/master_approved', 'w') as f:
                    f.write('approved')
                await query.answer(text='✅ Masters approved!')
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'master:wait':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/master_wait', 'w') as f:
                    f.write('wait')
                await query.answer(text='⏳ Waiting for re-export...')
                return

            # ── Album Cover Review Handlers ──
            if choice == 'albumcover:approve':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/albumcover_approved', 'w') as f:
                    f.write('approved')
                await query.answer(text='✅ Album cover approved! Starting 3000×3000 upscale (~35s) → Phase [5/6] Track Covers (~4m 25s)...', show_alert=True)
                try:
                    await query.message.reply_text("✅ <b>Album cover approved!</b> Moving to track cover art generation...", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'albumcover:regen':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/albumcover_regen', 'w') as f:
                    f.write('regen')
                await query.answer(text='🔄 Regenerating album cover...')
                try:
                    await query.message.reply_text("🔄 <b>Regenerating album cover...</b> Venice AI is creating a new visual variation...", parse_mode="HTML")
                except Exception: pass
                return

            if choice == 'albumcover:edit':
                await query.answer(text='✏️ Select cover edit')
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _edit_buttons = [
                    [
                        InlineKeyboardButton("🌑 Deeper Shadows & Noir", callback_data="ap:albumcover:quickedit:darker"),
                        InlineKeyboardButton("🌫️ Dense Cyan Mist & Steam", callback_data="ap:albumcover:quickedit:mist")
                    ],
                    [
                        InlineKeyboardButton("🗡️ Add Sleek Katana", callback_data="ap:albumcover:quickedit:katana"),
                        InlineKeyboardButton("👤 Fedora Silhouette", callback_data="ap:albumcover:quickedit:fedora")
                    ],
                    [
                        InlineKeyboardButton("🌕 Cold Moon Glow", callback_data="ap:albumcover:quickedit:moon"),
                        InlineKeyboardButton("💬 Custom Edit Instructions", callback_data="ap:albumcover:customedit")
                    ],
                    [InlineKeyboardButton("↩️ Cancel Edit", callback_data="ap:albumcover:edit_cancel")]
                ]
                try:
                    await query.message.reply_text(
                        "✏️ <b>Choose a visual edit for the Album Cover:</b>",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(_edit_buttons),
                    )
                except Exception as _e:
                    logger.error("[Telegram] Failed to send album cover edit buttons: %s", _e)
                return

            if choice.startswith('albumcover:quickedit:'):
                preset = choice.split(':')[-1]
                preset_map = {
                    "darker": "Dramatically deepen shadows, pitch black void contrast, sinister nocturnal chiaroscuro, specular wet reflections",
                    "mist": "Dense volumetric cyan fog and rising vent steam curling across the floor, cold breath haze and diffused light beams",
                    "katana": "A matte-black katana with woven hilt resting in the scene, razor folded steel edge catching cold neon gleam",
                    "fedora": "A motionless silhouette of a shadowed man in a wide-brimmed fedora in the distant doorway, face completely dark",
                    "moon": "A cold luminous moon casting silver rim light and shafts through drifting mist and cracked skylight"
                }
                directive = preset_map.get(preset, "Enhance cinematic atmospheric contrast and textures")
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/albumcover_edit', 'w') as f:
                    f.write(directive)
                await query.answer(text=f'✏️ Editing cover ({preset})...')
                try:
                    await query.edit_message_text(text=f"✏️ <b>Applying Album Cover Edit</b>\\nDirective: <i>{directive}</i>", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try:
                        await query.edit_message_caption(caption=f"✏️ <b>Applying Album Cover Edit</b>\\nDirective: <i>{directive}</i>", parse_mode="HTML", reply_markup=None)
                    except Exception:
                        try: await query.edit_message_reply_markup(reply_markup=None)
                        except Exception: pass
                return

            if choice == 'albumcover:customedit':
                await query.answer(text="💬 Tell agent your custom cover edit...")
                try:
                    await query.edit_message_text(text="💬 <b>Custom Cover Edit</b>\\nType your instructions in the chat, and the agent will apply them to the cover.", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                from gateway.session import SessionSource
                from gateway.platforms.base import MessageEvent, MessageType
                from datetime import datetime as _dt
                _chat_id = str(query.message.chat_id) if query.message else None
                _user_id = str(query.from_user.id) if query.from_user else None
                _user_name = getattr(query.from_user, "first_name", "User")
                if _chat_id:
                    _source = SessionSource(platform=self.platform, chat_id=_chat_id, chat_type="dm", user_id=_user_id, user_name=_user_name)
                    _event = MessageEvent(text='The user wants to edit the album cover. Ask them what specific visual changes they want, then write their exact instructions to /tmp/pipeline_flags/albumcover_edit')
                    _event.message_type = MessageType.TEXT
                    _event.source = _source
                    _event.internal = False
                    _event.timestamp = _dt.now()
                    import asyncio
                    asyncio.create_task(self.handle_message(_event))
                return

            if choice == 'albumcover:edit_cancel':
                await query.answer(text="↩️ Edit cancelled")
                try:
                    await query.edit_message_text(text="↩️ <i>Cover edit cancelled.</i>", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            # ── Track Covers Review Handlers ──
            if choice == 'trackcovers:approve':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/trackcovers_approved', 'w') as f:
                    f.write('approved')
                await query.answer(text='✅ Track covers approved! Upscaling 5 covers (~2m 20s) → Phase [6/6] Packaging (~45s)...', show_alert=True)
                try:
                    await query.message.reply_text("✅ <b>Track covers approved!</b> Upscaling to 3000×3000 and packaging release archive...", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'trackcovers:regenall':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/trackcovers_regenall', 'w') as f:
                    f.write('regenall')
                await query.answer(text='🔄 Regenerating all track covers...')
                return

            # ── Individual Track Cover Redo Handler ──
            if choice.startswith('art:redo:'):
                track_num = choice.split(':')[-1]
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open(f'/tmp/pipeline_flags/art_redo_{track_num}', 'w') as f:
                    f.write('redo')
                await query.answer(text=f'🔄 Regenerating cover for track {track_num}...')
                return

            # ── Individual Track Cover Edit Handlers ──
            if choice.startswith('art:edit:'):
                track_num = choice.split(':')[-1]
                await query.answer(text=f'✏️ Select edit for Track {track_num}')
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _edit_buttons = [
                    [
                        InlineKeyboardButton("🌑 Deeper Shadows", callback_data=f"ap:art:quickedit:{track_num}:darker"),
                        InlineKeyboardButton("🌫️ Dense Mist", callback_data=f"ap:art:quickedit:{track_num}:mist")
                    ],
                    [
                        InlineKeyboardButton("🗡️ Add Katana", callback_data=f"ap:art:quickedit:{track_num}:katana"),
                        InlineKeyboardButton("👤 Fedora Silhouette", callback_data=f"ap:art:quickedit:{track_num}:fedora")
                    ],
                    [
                        InlineKeyboardButton("🌕 Moon Highlight", callback_data=f"ap:art:quickedit:{track_num}:moon"),
                        InlineKeyboardButton("💬 Custom Prompt", callback_data=f"ap:art:customedit:{track_num}")
                    ],
                    [InlineKeyboardButton("↩️ Cancel", callback_data="ap:art:edit_cancel")]
                ]
                try:
                    await query.message.reply_text(
                        f"✏️ <b>Choose a visual edit for Track {track_num} cover:</b>",
                        parse_mode="HTML",
                        reply_markup=InlineKeyboardMarkup(_edit_buttons),
                    )
                except Exception as _e:
                    logger.error("[Telegram] Failed to send track cover edit buttons: %s", _e)
                return

            if choice.startswith('art:quickedit:'):
                parts = choice.split(':')
                if len(parts) >= 4:
                    track_num = parts[2]
                    preset = parts[3]
                else:
                    track_num = parts[1]
                    preset = parts[2]
                preset_map = {
                    "darker": "Dramatically deepen shadows, pitch black void contrast, sinister nocturnal chiaroscuro, specular wet reflections",
                    "mist": "Dense volumetric cyan fog and rising vent steam curling across the floor, cold breath haze and diffused light beams",
                    "katana": "A matte-black katana with woven hilt resting in the scene, razor folded steel edge catching cold neon gleam",
                    "fedora": "A motionless silhouette of a shadowed man in a wide-brimmed fedora in the distant doorway, face completely dark",
                    "moon": "A cold luminous moon casting silver rim light and shafts through drifting mist and cracked skylight"
                }
                directive = preset_map.get(preset, "Enhance cinematic atmospheric contrast and textures")
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open(f'/tmp/pipeline_flags/art_edit_{track_num}', 'w') as f:
                    f.write(directive)
                await query.answer(text=f'✏️ Editing Track {track_num} ({preset})...')
                try:
                    await query.edit_message_text(text=f"✏️ <b>Applying Track {track_num} Edit</b>\\nDirective: <i>{directive}</i>", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try:
                        await query.edit_message_caption(caption=f"✏️ <b>Applying Track {track_num} Edit</b>\\nDirective: <i>{directive}</i>", parse_mode="HTML", reply_markup=None)
                    except Exception:
                        try: await query.edit_message_reply_markup(reply_markup=None)
                        except Exception: pass
                return

            if choice.startswith('art:customedit:'):
                track_num = choice.split(':')[-1]
                await query.answer(text=f"💬 Tell agent your custom edit for Track {track_num}...")
                try:
                    await query.edit_message_text(text=f"💬 <b>Custom Edit for Track {track_num}</b>\\nType your instructions in the chat, and the agent will apply them to the cover.", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                from gateway.session import SessionSource
                from gateway.platforms.base import MessageEvent, MessageType
                from datetime import datetime as _dt
                _chat_id = str(query.message.chat_id) if query.message else None
                _user_id = str(query.from_user.id) if query.from_user else None
                _user_name = getattr(query.from_user, "first_name", "User")
                if _chat_id:
                    _source = SessionSource(platform=self.platform, chat_id=_chat_id, chat_type="dm", user_id=_user_id, user_name=_user_name)
                    _event = MessageEvent(text=f'The user wants to edit Track {track_num} cover. Ask them what specific visual changes they want, then write their exact instructions to /tmp/pipeline_flags/art_edit_{track_num}')
                    _event.message_type = MessageType.TEXT
                    _event.source = _source
                    _event.internal = False
                    _event.timestamp = _dt.now()
                    import asyncio
                    asyncio.create_task(self.handle_message(_event))
                return

            if choice == 'art:edit_cancel':
                await query.answer(text="↩️ Edit cancelled")
                try:
                    await query.edit_message_text(text="↩️ <i>Track cover edit cancelled.</i>", parse_mode="HTML", reply_markup=None)
                except Exception:
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                return

            # ── Final Review & Publishing Gate Handlers ──
            if choice == 'final:publish':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/final_publish', 'w') as f:
                    f.write('publish')
                await query.answer(text='🚀 Phase [6/6] Uploading 24-bit FLACs & covers to SoundCloud (~1-2m)...', show_alert=True)
                try:
                    await query.message.reply_text("🚀 <b>Good to proceed confirmed!</b> Uploading studio masters and artwork to SoundCloud...", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'final:edit_songs':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/final_edit_songs', 'w') as f:
                    f.write('edit_songs')
                await query.answer(text='🎵 Returning to Song Review...')
                try:
                    await query.message.reply_text("🎵 <b>Returning to Phase 3: Song Review...</b>", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'final:edit_album':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/final_edit_album', 'w') as f:
                    f.write('edit_album')
                await query.answer(text='🎨 Returning to Album Cover...')
                try:
                    await query.message.reply_text("🎨 <b>Returning to Phase 4: Album Cover Art...</b>", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'final:edit_covers':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/final_edit_covers', 'w') as f:
                    f.write('edit_covers')
                await query.answer(text='🖼️ Returning to Track Covers...')
                try:
                    await query.message.reply_text("🖼️ <b>Returning to Phase 5: Track Cover Art...</b>", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            if choice == 'final:cancel':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/final_cancel', 'w') as f:
                    f.write('cancel')
                await query.answer(text='❌ Cancelled')
                try:
                    await query.message.reply_text("❌ <b>Release finalized locally.</b> SoundCloud publishing skipped.", parse_mode="HTML")
                except Exception: pass
                try: await query.edit_message_reply_markup(reply_markup=None)
                except: pass
                return

            # ── Venice Credit Warning Gate Handlers (credit:added & credit:pause) ──
            def _query_venice_budget_live(_mode="full"):
                import json as _j, urllib.request as _ur
                _key = os.environ.get("VENICE_API_KEY", "")
                if not _key and os.path.exists("/opt/data/.env"):
                    try:
                        for _ln in open("/opt/data/.env"):
                            if _ln.strip().startswith("VENICE_API_KEY="):
                                _key = _ln.strip().split("=", 1)[1].strip().strip('"').strip("'")
                                break
                    except Exception:
                        pass
                _avg_track = 0.48 if _mode == "sample" else 3.29
                _avg_tracks_total = round(_avg_track * 5, 2) if _mode == "sample" else 15.80
                _opt_layers_buf = 0.0 if _mode == "sample" else 0.63
                _avg_covers = 0.0 if _mode == "sample" else 0.52
                _avg_album = round(_avg_tracks_total + _opt_layers_buf + _avg_covers, 2)
                if not _key:
                    return {"ok": False, "total_usd": 0.0, "usd": 0.0, "diem": 0.0, "avg_track": _avg_track, "avg_tracks_total": _avg_tracks_total, "optional_layers_buffer": _opt_layers_buf, "avg_covers": _avg_covers, "avg_album": _avg_album, "completable": 5, "shortfall": 0.0, "sufficient": True}
                try:
                    _req = _ur.Request(
                        "https://api.venice.ai/api/v1/api_keys/rate_limits",
                        headers={"Authorization": f"Bearer {_key}", "User-Agent": "Mozilla/5.0"},
                    )
                    with _ur.urlopen(_req, timeout=10) as _resp:
                        _data = _j.loads(_resp.read().decode("utf-8")).get("data", {})
                    _bal = _data.get("balances", {})
                    _usd = float(_bal.get("USD", 0.0) or 0.0)
                    _diem = float(_bal.get("DIEM", 0.0) or 0.0)
                    _bundled = float(_bal.get("BUNDLED_CREDITS", 0.0) or 0.0)
                    _tot = round(_usd + _diem + _bundled, 2)
                    _comp = min(5, int(_tot // _avg_track)) if _avg_track > 0 else 5
                    _short = round(max(0.0, _avg_album - _tot), 2)
                    _suff = _tot >= _avg_album
                    return {
                        "ok": True,
                        "total_usd": _tot,
                        "usd": round(_usd, 2),
                        "diem": round(_diem, 2),
                        "avg_track": _avg_track,
                        "avg_tracks_total": _avg_tracks_total,
                        "optional_layers_buffer": _opt_layers_buf,
                        "avg_covers": _avg_covers,
                        "avg_album": _avg_album,
                        "completable": _comp,
                        "shortfall": _short,
                        "sufficient": _suff,
                    }
                except Exception as _e:
                    return {"ok": False, "total_usd": 0.0, "usd": 0.0, "diem": 0.0, "avg_track": _avg_track, "avg_tracks_total": _avg_tracks_total, "optional_layers_buffer": _opt_layers_buf, "avg_covers": _avg_covers, "avg_album": _avg_album, "completable": 5, "shortfall": 0.0, "sufficient": True, "error": str(_e)}

            if choice == 'credit:added':
                import json as _json
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                # Clear any pause flag
                for _pf in ('/tmp/pipeline_flags/credit_paused', '/tmp/credit_paused'):
                    if os.path.exists(_pf):
                        try: os.remove(_pf)
                        except Exception: pass

                # Check if there is a pending album selection saved
                _pending_file = '/tmp/pending_album_selection.json'
                _pending = None
                if os.path.exists(_pending_file):
                    try:
                        with open(_pending_file) as _f:
                            _pending = _json.load(_f)
                    except Exception:
                        _pending = None

                _check_mode = (_pending or {}).get("mode", "full")
                _b = _query_venice_budget_live(_check_mode)
                _tot = _b.get("total_usd", 0.0)
                _avg_alb = _b.get("avg_album", 16.95)
                _opt_buf = _b.get("optional_layers_buffer", 0.63)
                _comp = _b.get("completable", 0)
                _short = _b.get("shortfall", 0.0)

                # If an active pipeline is currently waiting on a balance gate, signal retry
                if os.path.exists('/tmp/album_pipeline.lock') and (_b.get("sufficient") or _comp >= 1):
                    with open('/tmp/pipeline_flags/error_retry', 'w') as _f:
                        _f.write('credit_added')
                    await query.answer(text=f'💳 Balance: ${_tot:.2f} USD — Resuming pipeline!')
                    try:
                        await query.message.reply_text(
                            f"✅ <b>Venice Credits Verified: ${_tot:.2f} USD!</b>\\n"
                            f"Resuming album production pipeline now...",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
                    try: await query.edit_message_reply_markup(reply_markup=None)
                    except Exception: pass
                    return

                # If sufficient (or can complete all 5 tracks incl. optional extra layers) and a pending album was selected, launch it now!
                if _b.get("sufficient") or _tot >= round(_b.get("avg_tracks_total", 15.80) + _opt_buf, 2):
                    await query.answer(text=f'✅ Verified: ${_tot:.2f} USD available!')
                    if _pending and _pending.get("idx"):
                        _p_idx = int(_pending["idx"])
                        _p_mode = _pending.get("mode", "full")
                        _p_album = _pending.get("album", "SELECTED ALBUM")
                        try: os.remove(_pending_file)
                        except Exception: pass
                        try:
                            await query.message.reply_text(
                                f"✅ <b>Venice Credits Verified: ${_tot:.2f} USD!</b>\\n"
                                f"Est. Full Album Cost: <b>~${_avg_alb:.2f} USD</b> (5/5 tracks + optional instruments/samples funded).\\n"
                                f"🚀 Launching <b>{_p_album}</b> ({_p_mode} mode) now...",
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass
                        try: await query.edit_message_reply_markup(reply_markup=None)
                        except Exception: pass
                        import subprocess as _subprocess
                        _zero_idx = _p_idx - 1
                        _cmd = (
                            f'nohup /opt/hermes/.venv/bin/python3 -B '
                            f'/opt/data/scripts/album_pipeline.py '
                            f'--proposal-index {_zero_idx} '
                            f'--mode {_p_mode} '
                            f'--force '
                            f'>> /opt/data/logs/pipeline.log 2>&1 &'
                        )
                        _subprocess.Popen(_cmd, shell=True, env={**dict(os.environ)})
                        return
                    else:
                        try:
                            await query.message.reply_text(
                                f"✅ <b>Venice Credits Verified: ${_tot:.2f} USD!</b>\\n"
                                f"• Est. Full Album Cost: <b>~${_avg_alb:.2f} USD</b> ($15.80 base tracks + ${_opt_buf:.2f} extra instruments/samples + $0.52 artwork)\\n"
                                f"• Capacity: <b>5/5 tracks funded</b>\\n\\n"
                                f"👆 Tap any album proposal button above to begin production!",
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass
                        return
                else:
                    # Still below buffered full album cost
                    await query.answer(text=f'⚠️ Balance: ${_tot:.2f} USD (still need +${_short:.2f} USD)')
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    _warn_btns = [
                        [
                            InlineKeyboardButton("💳 Credit Added", callback_data="ap:credit:added"),
                            InlineKeyboardButton("⏸ Pause", callback_data="ap:credit:pause"),
                        ]
                    ]
                    if _pending and _pending.get("idx") and _comp >= 1:
                        _warn_btns.append([
                            InlineKeyboardButton(
                                f"▶️ Produce Partial ({_comp}/5 Tracks Anyway)",
                                callback_data=f"ap:prod_force:{_pending['idx']}:{_pending.get('mode', 'full')}",
                            )
                        ])
                    try:
                        await query.message.reply_text(
                            f"⚠️ <b>Venice Credits Still Below Full Album Cost</b>\\n"
                            f"• Current Balance: <b>${_tot:.2f} USD</b> (${_b.get('usd', 0.0):.2f} USD / {_b.get('diem', 0.0):.2f} DIEM)\\n"
                            f"• Est. Full Album Cost: <b>~${_avg_alb:.2f} USD</b> ($15.80 base tracks + ${_opt_buf:.2f} extra instruments/samples + $0.52 covers)\\n"
                            f"• Capacity: Can complete <b>{_comp}/5 tracks</b> (shortfall: <b>${_short:.2f} USD</b>)\\n\\n"
                            f"Add at least <b>${_short:.2f} USD</b> and tap <b>💳 Credit Added</b>, or tap <b>⏸ Pause</b>.",
                            parse_mode="HTML",
                            reply_markup=InlineKeyboardMarkup(_warn_btns),
                        )
                    except Exception:
                        pass
                    return

            if choice == 'credit:pause':
                os.makedirs('/tmp/pipeline_flags', exist_ok=True)
                with open('/tmp/pipeline_flags/credit_paused', 'w') as _f:
                    _f.write('paused')
                with open('/tmp/credit_paused', 'w') as _f:
                    _f.write('paused')
                _b = _query_venice_budget_live("full")
                _tot = _b.get("total_usd", 0.0)
                _avg_alb = _b.get("avg_album", 16.95)
                _opt_buf = _b.get("optional_layers_buffer", 0.63)
                _comp = _b.get("completable", 0)
                _short = _b.get("shortfall", 0.0)
                await query.answer(text='⏸ Production paused until credits are added.')
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                _resume_kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("💳 Credit Added", callback_data="ap:credit:added")]
                ])
                try:
                    await query.message.reply_text(
                        f"⏸ <b>Paused — Waiting for Venice Credits</b>\\n"
                        f"• Available Balance: <b>${_tot:.2f} USD</b>\\n"
                        f"• Est. Full Album Cost: <b>~${_avg_alb:.2f} USD</b> ($15.80 base tracks + ${_opt_buf:.2f} extra instruments/samples + $0.52 covers)\\n"
                        f"• Current Capacity: <b>{_comp}/5 tracks</b> (shortfall: <b>${_short:.2f} USD</b>)\\n\\n"
                        f"Pipeline is safely paused. Once you add credits, tap <b>💳 Credit Added</b> below to verify and continue!",
                        parse_mode="HTML",
                        reply_markup=_resume_kb,
                    )
                except Exception:
                    pass
                return

            # ── Select N (prompt for Full vs Sample) ──
            if choice.isdigit():
                try:
                    idx = int(choice)
                except (ValueError, TypeError):
                    await query.answer(text="Invalid choice.")
                    return

                # Load proposals from disk
                import json as _json
                proposals_path = "/opt/data/music/proposals/current_proposals.json"
                try:
                    with open(proposals_path) as _f:
                        proposals_data = _json.load(_f)
                    proposals = proposals_data.get("proposals", [])
                    if idx < 1 or idx > len(proposals):
                        await query.answer(text=f"Invalid choice: {idx}")
                        return
                    chosen = proposals[idx - 1]
                except Exception as _e:
                    await query.answer(text=f"Error loading proposals: {_e}")
                    return

                album_name = chosen.get("album", "UNKNOWN")
                await query.answer(text=f"Selected: {album_name}")

                _b = _query_venice_budget_live("full")
                _low = bool(_b.get("ok") and not _b.get("sufficient"))

                mode_buttons = [
                    [{"text": "🚀 Full Album (4 Chapters ~3m40s + ~4m Closer)", "callback_data": f"ap:prod:{idx}:full"}],
                    [{"text": "⚡ Sample Previews (20s / track)", "callback_data": f"ap:prod:{idx}:sample"}],
                ]
                if _low:
                    mode_buttons.append([
                        {"text": "💳 Credit Added", "callback_data": "ap:credit:added"},
                        {"text": "⏸ Pause", "callback_data": "ap:credit:pause"},
                    ])
                mode_buttons.append([{"text": "↩️ Cancel", "callback_data": "ap:prod:cancel"}])

                def _clean_md_bit(_v):
                    _s = str(_v or "").strip()
                    for _ch in ("*", "_", "`", "[", "]"):
                        _s = _s.replace(_ch, "")
                    return " ".join(_s.split())

                _summary_parts = []
                _theme_plain = _clean_md_bit(chosen.get("theme_plain") or chosen.get("visual") or "")
                if _theme_plain:
                    _summary_parts.append(f"💬 {_theme_plain}")
                _chosen_tracks = chosen.get("tracks") or []
                _chosen_sounds = chosen.get("track_sounds") if isinstance(chosen.get("track_sounds"), list) else []
                if _chosen_tracks:
                    _tr_lines = []
                    for _ti, _tname in enumerate(_chosen_tracks[:5], 1):
                        _tclean = _clean_md_bit(_tname)
                        _sdesc = _clean_md_bit(_chosen_sounds[_ti - 1]) if (_ti - 1) < len(_chosen_sounds) else ""
                        if _sdesc:
                            _tr_lines.append(f"{_ti}. *{_tclean}* — {_sdesc}")
                        else:
                            _tr_lines.append(f"{_ti}. *{_tclean}*")
                    if _tr_lines:
                        _summary_parts.append("\\n".join(_tr_lines))
                _summary_note = ("\\n" + "\\n".join(_summary_parts)) if _summary_parts else ""

                _pal_note = ""
                _sig_inst = [_clean_md_bit(x) for x in (chosen.get("signature_instruments") or [])[:2] if _clean_md_bit(x)]
                _sig_samp = [_clean_md_bit(x) for x in (chosen.get("signature_samples") or [])[:2] if _clean_md_bit(x)]
                _pal_bits = []
                if _sig_inst:
                    _pal_bits.append(f"🎻 {', '.join(_sig_inst)}")
                if _sig_samp:
                    _pal_bits.append(f"🪘 {', '.join(_sig_samp)}")
                if _pal_bits:
                    _pal_note = f"\\n{' · '.join(_pal_bits)}"

                _credit_note = ""
                if _low:
                    # Save as pending selection so tapping "Credit Added" can launch it directly
                    try:
                        with open("/tmp/pending_album_selection.json", "w") as _pf:
                            _json.dump({"idx": idx, "mode": "full", "album": album_name}, _pf)
                    except Exception:
                        pass
                    _credit_note = (
                        f"\\n\\n⚠️ *Low Venice Credits Warning:*\\n"
                        f"• Available: *${_b['total_usd']:.2f} USD* vs Est. Full Album: *~${_b['avg_album']:.2f} USD* _(incl. +${_b.get('optional_layers_buffer', 0.63):.2f} instruments/samples)_\\n"
                        f"• Capacity: *{_b['completable']}/5 tracks* (shortfall: *${_b['shortfall']:.2f} USD*)\\n"
                        f"Tap *💳 Credit Added* after topping up, or *⏸ Pause*."
                    )
                elif _b.get("ok"):
                    _credit_note = f"\\n\\n💳 *Venice Credits:* ${_b['total_usd']:.2f} USD _(Est. Album: ~${_b['avg_album']:.2f} incl. +${_b.get('optional_layers_buffer', 0.63):.2f} instruments/samples — ✅ Ready)_"

                try:
                    await query.edit_message_text(
                        text=f"📀 *{album_name}*{_summary_note}{_pal_note}\\n\\nChoose production mode:\\n• *Full Cohesive Album:* 4 nocturnal chapters (~3m40s) + ~4m closer (~$16.95 buffered avg incl. optional instruments/samples)\\n• *Sample Previews:* Quick snippets (20s per track, ~$2.40 avg){_credit_note}",
                        parse_mode="Markdown",
                        reply_markup={"inline_keyboard": mode_buttons},
                    )
                except Exception as _e:
                    logger.error("[Telegram] Failed to show mode buttons: %s", _e)
                return

            # ── Execute Production with Selected Mode (0-INDEX FIX + Credit Gate) ──
            if choice.startswith("prod:") or choice.startswith("prod_force:"):
                _force_start = choice.startswith("prod_force:")
                parts = choice.split(":")
                if len(parts) >= 2 and parts[1] == "cancel":
                    await query.answer(text="↩️ Cancelled")
                    try:
                        await query.edit_message_reply_markup(reply_markup=None)
                    except Exception:
                        pass
                    return

                if len(parts) < 3:
                    await query.answer(text="Invalid mode selection.")
                    return

                try:
                    idx = int(parts[1])
                    prod_mode = parts[2]
                except (ValueError, IndexError):
                    await query.answer(text="Invalid selection.")
                    return

                import json as _json
                proposals_path = "/opt/data/music/proposals/current_proposals.json"
                try:
                    with open(proposals_path) as _f:
                        proposals_data = _json.load(_f)
                    proposals = proposals_data.get("proposals", [])
                    if idx < 1 or idx > len(proposals):
                        await query.answer(text=f"Invalid choice: {idx}")
                        return
                    chosen = proposals[idx - 1]
                except Exception as _e:
                    await query.answer(text=f"Error loading proposals: {_e}")
                    return

                album_name = chosen.get("album", "UNKNOWN")
                album_slug = album_name.lower().replace(" ", "-")
                desc_mode = "Full Cohesive Album (4 Chapters ~3m40s + ~4m Closer)" if prod_mode == "full" else "Sample Previews (20s / track)"

                # Pre-launch Venice credit gate (unless user explicitly forced partial production)
                if not _force_start:
                    _b = _query_venice_budget_live(prod_mode)
                    if _b.get("ok") and not _b.get("sufficient"):
                        try:
                            with open("/tmp/pending_album_selection.json", "w") as _pf:
                                _json.dump({"idx": idx, "mode": prod_mode, "album": album_name}, _pf)
                        except Exception:
                            pass
                        await query.answer(text=f"⚠️ Insufficient Venice credits (${_b['total_usd']:.2f} / ~${_b['avg_album']:.2f} USD)")
                        _gate_buttons = [
                            [
                                {"text": "💳 Credit Added", "callback_data": "ap:credit:added"},
                                {"text": "⏸ Pause", "callback_data": "ap:credit:pause"},
                            ],
                        ]
                        if _b.get("completable", 0) >= 1:
                            _gate_buttons.append([
                                {"text": f"▶️ Start Anyway ({_b['completable']}/5 Tracks)", "callback_data": f"ap:prod_force:{idx}:{prod_mode}"}
                            ])
                        _gate_buttons.append([{"text": "↩️ Cancel", "callback_data": "ap:prod:cancel"}])
                        try:
                            await query.edit_message_text(
                                text=(
                                    f"⚠️ *Insufficient Venice Credits for {album_name}*\\n"
                                    f"━━━━━━━━━━━━━━━━━━━━━━\\n"
                                    f"• *Available Credits:* ${_b['total_usd']:.2f} USD (${_b['usd']:.2f} USD / {_b['diem']:.2f} DIEM)\\n"
                                    f"• *Est. Full Album Cost:* ~${_b['avg_album']:.2f} USD (${_b['avg_tracks_total']:.2f} base tracks + ${_b.get('optional_layers_buffer', 0.63):.2f} extra instruments/samples + ${_b['avg_covers']:.2f} artwork)\\n"
                                    f"• *Track Capacity:* Can only complete *{_b['completable']}/5 tracks* (*${_b['shortfall']:.2f} USD needed*)\\n\\n"
                                    f"Top up credits at `venice.ai/settings/api` and tap *💳 Credit Added* to launch *{album_name}*, or tap *⏸ Pause*."
                                ),
                                parse_mode="Markdown",
                                reply_markup={"inline_keyboard": _gate_buttons},
                            )
                        except Exception as _ge:
                            logger.error("[Telegram] Failed to show credit gate: %s", _ge)
                        return

                try:
                    if os.path.exists("/tmp/pending_album_selection.json"):
                        os.remove("/tmp/pending_album_selection.json")
                except Exception:
                    pass
                await query.answer(text=f"🚀 Starting {desc_mode}...")

                # Record as a like in taste profile
                try:
                    import importlib.util
                    _spec = importlib.util.spec_from_file_location("propose", "/opt/data/scripts/propose_albums.py")
                    _mod = importlib.util.module_from_spec(_spec)
                    _spec.loader.exec_module(_mod)
                    _mod.record_like(
                        album_name,
                        chosen.get("subgenre", ""),
                        chosen.get("visual", ""),
                        source="selected"
                    )
                except Exception:
                    pass

                # Mark selected in current_proposals.json
                try:
                    from datetime import datetime as _dt
                    proposals_data["selected"] = album_name
                    proposals_data["selected_slug"] = album_slug
                    proposals_data["selected_at"] = _dt.now().isoformat()
                    with open(proposals_path, "w") as _wf:
                        _json.dump(proposals_data, _wf, indent=2)
                except Exception:
                    pass

                try:
                    await query.edit_message_text(
                        text=f"✅ *{album_name}* production starting...\\n🎯 Mode: *{desc_mode}*\\n⏱ Initializing pipeline...",
                        parse_mode="Markdown",
                        reply_markup=None,
                    )
                except Exception:
                    pass

                # Terminate any existing pipeline, clear old locks, flags, and stale state
                import subprocess as _subprocess
                try:
                    _subprocess.run(["pkill", "-9", "-f", "album_pipeline.py"], check=False)
                    for _f in ["/tmp/album_pipeline.lock", "/tmp/completed_tracks.json", "/opt/data/music/pipeline_state.json"]:
                        if os.path.exists(_f):
                            try: os.remove(_f)
                            except Exception: pass
                    import glob as _glob
                    for _fl in _glob.glob("/tmp/pipeline_flags/*"):
                        try: os.remove(_fl)
                        except Exception: pass
                except Exception:
                    pass

                # FIX: Pass 0-based index (idx - 1) so Proposal 1 is index 0 and Proposal 5 is index 4!
                zero_based_index = idx - 1
                _cmd = (
                    f'nohup /opt/hermes/.venv/bin/python3 -B '
                    f'/opt/data/scripts/album_pipeline.py '
                    f'--proposal-index {zero_based_index} '
                    f'--mode {prod_mode} '
                    f'--force '
                    f'>> /opt/data/logs/pipeline.log 2>&1 &'
                )
                _subprocess.Popen(_cmd, shell=True, env={**dict(os.environ)})
                return

'''

TEXT_PATCH_MARKER = "# --- Pending song/album action text capture ---"
TEXT_PATCH_END = "# --- End pending song/album action text capture ---"

TEXT_PATCH_CODE = '''        # --- Pending song/album action text capture ---
        _psa_path = "/tmp/pending_song_action.json"
        if os.path.exists(_psa_path):
            try:
                import json as _pj, time as _pt, html as _ph, subprocess as _psub
                with open(_psa_path, "r", encoding="utf-8") as _pf:
                    _psa = _pj.load(_pf)
                if _pt.time() > float(_psa.get("expires_at", 0) or 0):
                    os.remove(_psa_path)
                elif str(_psa.get("chat_id", "")) == str(msg.chat_id):
                    _raw_txt = (msg.text or "").strip()
                    if _raw_txt and not _raw_txt.startswith("/"):
                        os.remove(_psa_path)
                        if _raw_txt.lower() in ("cancel", "nevermind", "never mind", "abort", "stop", "back"):
                            await msg.reply_text("↩️ <i>Song update cancelled. Keeping current masters.</i>", parse_mode="HTML")
                            return
                        os.makedirs("/tmp/pipeline_flags", exist_ok=True)
                        _fix_payload = {
                            "mode": str(_psa.get("mode", "redo")),
                            "targets": _psa.get("targets", "all"),
                            "feedback": _raw_txt,
                            "placement": str(_psa.get("placement", "")),
                        }
                        with open("/tmp/pipeline_flags/songs_fix", "w", encoding="utf-8") as _ff:
                            _pj.dump(_fix_payload, _ff, indent=2)
                        try:
                            _chk = _psub.run(["pgrep", "-f", "album_pipeline.py"], capture_output=True)
                            if _chk.returncode != 0 and os.path.exists("/opt/data/music/pipeline_state.json"):
                                _rcmd = "nohup /opt/hermes/.venv/bin/python3 -B /opt/data/scripts/album_pipeline.py --resume >> /opt/data/logs/pipeline.log 2>&1 &"
                                _psub.Popen(_rcmd, shell=True, env={**dict(os.environ)})
                        except Exception:
                            pass
                        await msg.reply_text(
                            f"✅ <b>Got it! Starting {_ph.escape(str(_psa.get('label', _fix_payload['mode'])))}</b>\\n"
                            f"• Instructions: <i>{_ph.escape(_raw_txt[:400])}</i>\\n"
                            f"<i>Prior master(s) are safely archived before updating.</i>",
                            parse_mode="HTML",
                        )
                        return
            except Exception as _pe:
                logger.warning("[Telegram] pending_song_action capture warning: %s", _pe)
        # --- End pending song/album action text capture ---
'''


CMD_PATCH_MARKER = "# --- Live pipeline /status and /eta command shortcut ---"
CMD_PATCH_END = "# --- End live pipeline /status and /eta command shortcut ---"

CMD_PATCH_CODE = '''        # --- Live pipeline /status and /eta command shortcut ---
        _cmd_raw = (msg.text or "").strip().split()[0].lower().split("@")[0] if (msg.text or "").strip() else ""
        if _cmd_raw in ("/status", "/eta", "/phase"):
            try:
                import json as _cj, time as _ct, importlib.util as _cilu
                _csnap = None
                for _csp in ("/tmp/pipeline_live_status.json", "/opt/data/music/pipeline_live_status.json"):
                    if os.path.exists(_csp):
                        try:
                            with open(_csp, "r", encoding="utf-8") as _cf:
                                _csnap = _cj.load(_cf)
                            if isinstance(_csnap, dict) and _csnap.get("album"):
                                break
                        except Exception:
                            _csnap = None
                if not _csnap and os.path.exists("/opt/data/music/pipeline_state.json"):
                    with open("/opt/data/music/pipeline_state.json", "r", encoding="utf-8") as _cf:
                        _cpst = _cj.load(_cf)
                    _cprop = _cpst.get("proposal") or {}
                    if _cprop.get("album"):
                        _cph = int(_cpst.get("phase") or 1)
                        _csnap = {
                            "album": _cprop.get("album"),
                            "mode": _cpst.get("mode", "full"),
                            "total_tracks": max(1, len(_cprop.get("tracks") or [1, 2, 3, 4, 5])),
                            "phase": _cph,
                            "status": "waiting_review" if _cph == 3 else "processing",
                            "started_at": float(_cpst.get("workflow_started_at") or _ct.time()),
                            "phase_started_at": _ct.time(),
                            "detail": "Waiting for your review" if _cph == 3 else "Running workflow...",
                        }
                if not _csnap:
                    await msg.reply_text("ℹ️ <b>Pipeline Idle</b> — no active album production right now.", parse_mode="HTML")
                    return
                _cspec = _cilu.spec_from_file_location("_ap_cmd_st", "/opt/data/scripts/album_pipeline.py")
                _cap = _cilu.module_from_spec(_cspec)
                _cspec.loader.exec_module(_cap)
                _ctxt = _cap.render_live_status_card(_csnap)
                _ckb = _cap.build_live_status_keyboard() if _csnap.get("status") != "complete" else None
                await msg.reply_text(_ctxt, parse_mode="HTML", reply_markup=_ckb)
                return
            except Exception as _ce:
                logger.warning("[Telegram] /status shortcut error: %s", _ce)
        # --- End live pipeline /status and /eta command shortcut ---
'''


def patch():
    """Apply the ap:/sp2: callback handler, pending song action text capture & /status shortcut patches to telegram.py."""
    if not os.path.exists(GATEWAY_FILE):
        print(f"[patch] {GATEWAY_FILE} not found, skipping")
        return False

    with open(GATEWAY_FILE, "r") as f:
        content = f.read()

    # Remove old callback patch if present, then re-apply
    if PATCH_MARKER in content:
        start = content.find(PATCH_MARKER) - len("        ")
        end_marker = "        # --- Update prompt callbacks ---"
        end = content.find(end_marker, start)
        if end > start:
            content = content[:start] + content[end:]
        print("[patch] Removed old ap: handler, re-applying...")

    # Find the callback injection point
    target = "        # --- Update prompt callbacks ---"
    if target not in content:
        print(f"[patch] Could not find injection point: {target!r}")
        return False

    # Inject callback patch right before the update prompt callbacks
    new_content = content.replace(target, PATCH_CODE + "\n" + target, 1)

    # Remove old text capture patch if present, then re-apply inside _handle_text_message
    if TEXT_PATCH_MARKER in new_content and TEXT_PATCH_END in new_content:
        t_start = new_content.find(TEXT_PATCH_MARKER) - len("        ")
        t_end = new_content.find(TEXT_PATCH_END, t_start) + len(TEXT_PATCH_END)
        if t_end < len(new_content) and new_content[t_end] == "\n":
            t_end += 1
        new_content = new_content[:t_start] + new_content[t_end:]

    text_target = "        event = self._build_message_event(msg, MessageType.TEXT, update_id=update.update_id)"
    if text_target in new_content:
        new_content = new_content.replace(text_target, TEXT_PATCH_CODE + text_target, 1)
        print("[patch] Applied deterministic pending_song_action text reply capture in _handle_text_message.")
    else:
        print("[patch] Warning: _handle_text_message injection anchor not found; callback patch still applied.")

    # Remove old /status command patch if present, then re-apply inside _handle_command
    if CMD_PATCH_MARKER in new_content and CMD_PATCH_END in new_content:
        c_start = new_content.find(CMD_PATCH_MARKER) - len("        ")
        c_end = new_content.find(CMD_PATCH_END, c_start) + len(CMD_PATCH_END)
        if c_end < len(new_content) and new_content[c_end] == "\n":
            c_end += 1
        new_content = new_content[:c_start] + new_content[c_end:]

    cmd_target = "        event = self._build_message_event(msg, MessageType.COMMAND, update_id=update.update_id)"
    if cmd_target in new_content:
        new_content = new_content.replace(cmd_target, CMD_PATCH_CODE + cmd_target, 1)
        print("[patch] Applied live /status, /eta, /phase shortcut in _handle_command.")

    with open(GATEWAY_FILE, "w") as f:
        f.write(new_content)

    print(f"[patch] Successfully patched {GATEWAY_FILE} with ap:/sp2: handlers, live status popup/refresh, /status command & text reply capture.")
    return True


if __name__ == "__main__":
    patch()
