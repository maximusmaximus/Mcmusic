#!/usr/bin/env python3
"""
model_registry.py — Single-Source-of-Truth Venice AI Model Registry Loader & Validator

Provides zero-dependency lookup of active Venice AI models, ordered fallbacks,
Venice-specific request parameters (e.g. disable_thinking on hybrid Qwen models),
and cohesive VØIDRIDE album budget constants across all pipeline scripts.
"""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REQUIRED_ROLES = {
    "music.main_instrumental",
    "music.dark_texture",
    "music.extra_instrument",
    "music.custom_sample",
    "music.main_vocal",
    "music.foley_sfx",
    "llm.research",
    "llm.proposals",
    "llm.showrunner",
    "llm.creative_director",
    "llm.image_prompt",
    "llm.self_heal_architect",
    "llm.self_heal_coder",
    "image.cover_primary",
    "image.edit",
}

VALID_MODALITIES = {"music", "text", "image", "inpaint", "asr", "upscale"}

HYBRID_THINKING_PREFIXES = ("qwen-3-7", "qwen-3-6", "qwen-3-8", "qwen3-235b-a22b-thinking", "kimi-k3")

DEFAULT_REGISTRY: Dict[str, Any] = {
    "schema_version": "1.0",
    "budget_policy": {
        "weekly_canary_cap_usd": 1.50,
        "voidride_durations": {"tracks": [220, 224, 218, 216], "closer": 236},
        "estimated_costs_usd": {
            "single_track": 3.16,
            "closer_track": 3.16,
            "tracks_total": 15.80,
            "covers_total": 0.52,
            "album_total": 16.32,
            "optional_extra_instrument": 0.19,
            "optional_custom_sample": 0.02,
            "optional_layers_album_buffer": 0.63,
            "album_total_buffered": 16.95,
            "avg_track": 3.16,
        },
    },
    "roles": {
        "music.main_instrumental": {
            "primary": "elevenlabs-music",
            "fallbacks": ["elevenlabs-music-v2", "elevenlabs-music-v2-5"],
            "modality": "music",
            "params": {"max_prompt_chars": 2000, "supports_duration": True, "supports_instrumental": True},
        },
        "music.dark_texture": {
            "primary": "stable-audio-25",
            "fallbacks": ["mmaudio-v2-text-to-audio"],
            "modality": "music",
            "params": {"max_prompt_chars": 500, "supports_duration": True, "supports_instrumental": False},
        },
        "music.extra_instrument": {
            "primary": "stable-audio-25",
            "fallbacks": ["sonilo-v1-1-music", "lyria-3-pro"],
            "modality": "music",
            "params": {"max_prompt_chars": 500, "supports_duration": True, "supports_instrumental": False, "max_duration": 180},
        },
        "music.custom_sample": {
            "primary": "elevenlabs-sound-effects-v2",
            "fallbacks": ["sonilo-v1-1-sound-effects", "mmaudio-v2-text-to-audio"],
            "modality": "music",
            "params": {"max_prompt_chars": 450, "supports_duration": True, "max_duration": 22},
        },
        "music.main_vocal": {
            "primary": "ace-step-15",
            "fallbacks": ["minimax-music-v26", "minimax-music-v2"],
            "modality": "music",
            "params": {"max_prompt_chars": 2000, "supports_duration": True, "supports_lyrics": True},
        },
        "music.foley_sfx": {
            "primary": "elevenlabs-sound-effects-v2",
            "fallbacks": ["mmaudio-v2-text-to-audio"],
            "modality": "music",
            "params": {"max_prompt_chars": 500, "supports_duration": False},
        },
        "llm.research": {
            "primary": "claude-sonnet-5-5",
            "fallbacks": ["grok-4-7", "z-ai-glm-5-4", "z-ai-glm-5-3", "qwen-3-8-max"],
            "modality": "text",
            "params": {"temperature": 0.45, "max_tokens": 2200, "venice_parameters": {"strip_thinking_response": True}},
        },
        "llm.proposals": {
            "primary": "claude-sonnet-5-5",
            "fallbacks": ["grok-4-7", "z-ai-glm-5-4", "z-ai-glm-5-3", "qwen-3-8-max", "qwen-3-7-plus"],
            "modality": "text",
            "params": {
                "temperature": 0.85,
                "max_tokens": 5200,
                "venice_parameters": {
                    "include_venice_system_prompt": False,
                    "strip_thinking_response": True,
                    "disable_thinking": True,
                },
            },
        },
        "llm.showrunner": {
            "primary": "claude-sonnet-5-5",
            "fallbacks": ["grok-4-7", "z-ai-glm-5-4", "z-ai-glm-5-3", "qwen-3-7-plus"],
            "modality": "text",
            "params": {"temperature": 0.55, "max_tokens": 7200, "venice_parameters": {"strip_thinking_response": True}},
        },
        "llm.creative_director": {
            "primary": "claude-sonnet-5-5",
            "fallbacks": ["z-ai-glm-5-4", "grok-4-7", "z-ai-glm-5-3", "qwen-3-8-max", "deepseek-v4-flash"],
            "modality": "text",
            "params": {"temperature": 0.55, "max_tokens": 4200, "venice_parameters": {"strip_thinking_response": True}},
        },
        "llm.image_prompt": {
            "primary": "deepseek-v4-flash",
            "fallbacks": ["qwen-3-7-plus", "qwen-3-8-flash"],
            "modality": "text",
            "params": {"temperature": 0.7, "max_tokens": 900, "venice_parameters": {"strip_thinking_response": True}},
        },
        "llm.self_heal_architect": {
            "primary": "claude-opus-5",
            "fallbacks": ["claude-opus-5-6", "claude-sonnet-5-6", "claude-sonnet-5-5", "grok-4-7", "z-ai-glm-5-4"],
            "modality": "text",
            "params": {"temperature": 0.2, "max_tokens": 1500, "venice_parameters": {"strip_thinking_response": True}},
        },
        "llm.self_heal_coder": {
            "primary": "qwen3-coder-480b-a35b-instruct-turbo",
            "fallbacks": ["claude-sonnet-5-6", "claude-sonnet-5-5", "z-ai-glm-5-4", "qwen-4-max"],
            "modality": "text",
            "params": {"temperature": 0.15, "max_tokens": 2200, "venice_parameters": {"strip_thinking_response": True}},
        },
        "image.cover_primary": {
            "primary": "qwen-image-3-pro",
            "fallbacks": ["grok-imagine-image-2-0", "grok-imagine-image", "flux-2-max"],
            "modality": "image",
            "params": {"resolution": "1024x1024", "upscale_scale": 4, "upscale_creativity": 0.01},
        },
        "image.edit": {
            "primary": "qwen-image-3-edit",
            "fallbacks": ["qwen-image-3-pro-edit", "seedream-v5-5-edit"],
            "modality": "inpaint",
            "params": {"enhance_prompt": True},
        },
    },
    "music_model_specs": {},
    "rejected_candidates": {},
}


def resolve_registry_path(custom_path: Optional[str] = None) -> Path:
    if custom_path:
        return Path(custom_path)
    env_override = os.environ.get("VENICE_MODEL_REGISTRY_PATH")
    if env_override and os.path.exists(env_override):
        return Path(env_override)

    here = Path(__file__).resolve()
    # Relative to data/scripts/model_registry.py -> data/config/model_registry.json
    rel_candidate = here.parent.parent / "config" / "model_registry.json"
    if rel_candidate.exists():
        return rel_candidate

    for candidate in [
        Path("/opt/data/config/model_registry.json"),
        Path(r"D:\hermes-music\data\config\model_registry.json"),
        Path(r"D:\sp2\data\config\model_registry.json"),
    ]:
        if candidate.exists():
            return candidate
    return rel_candidate


def load_registry(custom_path: Optional[str] = None) -> Dict[str, Any]:
    path = resolve_registry_path(custom_path)
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            ok, _ = validate_registry_schema(data)
            if ok:
                return data
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_REGISTRY))


def validate_registry_schema(data: Dict[str, Any]) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    if not isinstance(data, dict):
        return False, ["Registry root must be a JSON object"]
    if str(data.get("schema_version", "")) != "1.0":
        errors.append(f"Unsupported schema_version: {data.get('schema_version')!r}")

    roles = data.get("roles")
    if not isinstance(roles, dict):
        errors.append("'roles' must be a dict")
        return False, errors

    missing = sorted(REQUIRED_ROLES - set(roles.keys()))
    if missing:
        errors.append(f"Missing required roles: {', '.join(missing)}")

    for role_name, spec in roles.items():
        if not isinstance(spec, dict):
            errors.append(f"Role '{role_name}' must be an object")
            continue
        primary = str(spec.get("primary", "")).strip()
        if not primary:
            errors.append(f"Role '{role_name}' has empty primary model")
        fallbacks = spec.get("fallbacks", [])
        if not isinstance(fallbacks, list) or any(not str(m).strip() for m in fallbacks):
            errors.append(f"Role '{role_name}' fallbacks must be a list of non-empty strings")
        modality = spec.get("modality", "")
        if modality not in VALID_MODALITIES:
            errors.append(f"Role '{role_name}' has invalid modality '{modality}'")

    bp = data.get("budget_policy", {})
    if not isinstance(bp, dict) or float(bp.get("weekly_canary_cap_usd", 0)) <= 0:
        errors.append("budget_policy.weekly_canary_cap_usd must be > 0")

    return len(errors) == 0, errors


def get_primary_model(role: str, default: str = "", custom_path: Optional[str] = None) -> str:
    reg = load_registry(custom_path)
    role_spec = reg.get("roles", {}).get(role, {})
    return str(role_spec.get("primary") or default).strip()


def get_role_chain(role: str, default_chain: Optional[List[str]] = None, custom_path: Optional[str] = None) -> List[str]:
    """Return deduplicated [primary, *fallbacks] list for a given role."""
    reg = load_registry(custom_path)
    role_spec = reg.get("roles", {}).get(role, {})
    raw = []
    if role_spec.get("primary"):
        raw.append(str(role_spec["primary"]).strip())
    for fb in role_spec.get("fallbacks", []):
        if fb and str(fb).strip() not in raw:
            raw.append(str(fb).strip())
    if not raw and default_chain:
        return list(default_chain)
    return raw


def build_venice_parameters(model_id: str, role: Optional[str] = None, extra: Optional[Dict[str, Any]] = None, custom_path: Optional[str] = None) -> Dict[str, Any]:
    """Return safe venice_parameters for a text model, automatically disabling thinking token starvation on hybrid models."""
    reg = load_registry(custom_path)
    params: Dict[str, Any] = {"strip_thinking_response": True}
    if role:
        role_vp = reg.get("roles", {}).get(role, {}).get("params", {}).get("venice_parameters", {})
        if isinstance(role_vp, dict):
            params.update(role_vp)
    if any(model_id.startswith(pfx) for pfx in HYBRID_THINKING_PREFIXES) or "qwen" in model_id.lower():
        if "kimi-k3" not in model_id.lower():
            params["disable_thinking"] = True
    if extra:
        params.update(extra)
    return params


def get_music_model_specs(custom_path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    reg = load_registry(custom_path)
    specs = reg.get("music_model_specs", {})
    return dict(specs) if isinstance(specs, dict) else {}


def get_budget_policy(custom_path: Optional[str] = None) -> Dict[str, Any]:
    reg = load_registry(custom_path)
    return dict(reg.get("budget_policy", DEFAULT_REGISTRY["budget_policy"]))


# Curated live backfill pools per modality if Venice retires multiple fallbacks simultaneously
CURATED_MODALITY_BACKFILLS: Dict[str, List[str]] = {
    "text": [
        "claude-sonnet-5-6",
        "claude-sonnet-5-5",
        "grok-4-7",
        "z-ai-glm-5-4",
        "z-ai-glm-5-3",
        "qwen-4-max",
        "qwen-3-8-max",
        "qwen-3-7-plus",
        "deepseek-v4-flash",
    ],
    "image": [
        "qwen-image-3-pro",
        "grok-imagine-image-2-0",
        "grok-imagine-image",
        "flux-2-max",
        "flux-3-1-image",
    ],
    "inpaint": [
        "qwen-image-3-edit",
        "qwen-image-3-pro-edit",
        "seedream-v5-5-edit",
        "nano-banana-2-edit",
        "flux-2-max-edit",
    ],
    "music": [
        "elevenlabs-music",
        "elevenlabs-music-v2",
        "elevenlabs-music-v2-5",
        "stable-audio-25",
        "sonilo-v1-1-music",
        "elevenlabs-sound-effects-v2",
        "mmaudio-v2-text-to-audio",
    ],
}


def _is_model_live(model_id: str, live_catalog: Dict[str, Dict[str, Any]]) -> bool:
    if not model_id or model_id not in live_catalog:
        return False
    info = live_catalog.get(model_id) or {}
    return not bool(info.get("offline", False))


def audit_registry_against_catalog(
    registry: Dict[str, Any],
    live_catalog: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Audit every role in `registry` against a live Venice catalog dict (`{model_id: {...}}`).
    Separates critical failures (`missing_primaries`, `roles_without_live_fallback`) from
    non-blocking upstream fallback deprecations (`missing_fallbacks`) so CI never breaks
    unrelated commits when Venice retires 1 of several backup fallback models.
    """
    missing_primaries: List[str] = []
    missing_fallbacks: List[str] = []
    roles_without_live_fallback: List[str] = []

    for role_name, spec in (registry.get("roles") or {}).items():
        primary = str(spec.get("primary") or "").strip()
        if not _is_model_live(primary, live_catalog):
            missing_primaries.append(f"{role_name}: '{primary}'")

        fallbacks = [str(fb).strip() for fb in (spec.get("fallbacks") or []) if str(fb).strip()]
        live_fbs = []
        for fb in fallbacks:
            if _is_model_live(fb, live_catalog):
                live_fbs.append(fb)
            else:
                missing_fallbacks.append(f"{role_name}: '{fb}'")

        if fallbacks and not live_fbs:
            roles_without_live_fallback.append(role_name)

    return {
        "missing_primaries": missing_primaries,
        "missing_fallbacks": missing_fallbacks,
        "roles_without_live_fallback": roles_without_live_fallback,
        "healthy_for_production": (not missing_primaries and not roles_without_live_fallback),
        "strictly_clean": (not missing_primaries and not missing_fallbacks and not roles_without_live_fallback),
    }


def heal_registry_against_catalog(
    registry: Dict[str, Any],
    live_catalog: Dict[str, Dict[str, Any]],
    min_fallbacks: int = 2,
) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    """
    Return `(healed_registry, changes)` with all missing/offline models pruned or replaced:
      - If a role's primary is missing/offline, promotes its first live fallback (or curated live backfill).
      - Prunes any missing/offline fallbacks and deduplicates against primary.
      - Backfills up to `min_fallbacks` from verified live same-modality `CURATED_MODALITY_BACKFILLS`
        whenever pruning leaves a role thin on fallbacks.
    """
    healed = json.loads(json.dumps(registry))
    changes: List[Dict[str, str]] = []

    for role_name, spec in (healed.get("roles") or {}).items():
        modality = str(spec.get("modality") or "text")
        cur_primary = str(spec.get("primary") or "").strip()
        orig_fallbacks = [str(fb).strip() for fb in (spec.get("fallbacks") or []) if str(fb).strip()]
        live_fbs = [fb for fb in orig_fallbacks if _is_model_live(fb, live_catalog) and fb != cur_primary]
        removed_fbs = [fb for fb in orig_fallbacks if not _is_model_live(fb, live_catalog)]

        # 1. Heal missing/offline primary first
        if not _is_model_live(cur_primary, live_catalog):
            replacement = ""
            if live_fbs:
                replacement = live_fbs.pop(0)
            else:
                for cand in CURATED_MODALITY_BACKFILLS.get(modality, []):
                    if _is_model_live(cand, live_catalog):
                        replacement = cand
                        break
            if replacement:
                spec["primary"] = replacement
                changes.append({
                    "role": role_name,
                    "old_model": cur_primary,
                    "new_model": replacement,
                    "reason": f"Primary '{cur_primary}' missing/offline on Venice; promoted live model '{replacement}'",
                })
                cur_primary = replacement

        # 2. Record pruned fallbacks
        for dead_fb in removed_fbs:
            changes.append({
                "role": role_name,
                "old_model": dead_fb,
                "new_model": live_fbs[0] if live_fbs else cur_primary,
                "reason": f"Removed deprecated/offline fallback '{dead_fb}' no longer live in Venice catalog",
            })

        # 3. Backfill if a role had fallbacks removed and dropped below `min_fallbacks` (text/image/inpaint)
        target_min = min_fallbacks if modality in ("text", "image", "inpaint") else 1
        if removed_fbs and len(live_fbs) < target_min:
            for cand in CURATED_MODALITY_BACKFILLS.get(modality, []):
                if cand != cur_primary and cand not in live_fbs and _is_model_live(cand, live_catalog):
                    live_fbs.append(cand)
                    changes.append({
                        "role": role_name,
                        "old_model": "(backfill)",
                        "new_model": cand,
                        "reason": f"Backfilled verified live {modality} fallback '{cand}' after upstream deprecation",
                    })
                    if len(live_fbs) >= target_min:
                        break

        # Deduplicate while preserving order
        dedup_fbs: List[str] = []
        for fb in live_fbs:
            if fb != cur_primary and fb not in dedup_fbs:
                dedup_fbs.append(fb)
        spec["fallbacks"] = dedup_fbs

    return healed, changes


if __name__ == "__main__":
    reg = load_registry()
    ok, errs = validate_registry_schema(reg)
    if not ok:
        raise SystemExit("Registry validation failed: " + "; ".join(errs))
    print(f"[model_registry] Validated {len(reg['roles'])} roles from {resolve_registry_path()}")
    for r_name, r_spec in reg["roles"].items():
        print(f"  {r_name:26s} -> {r_spec['primary']} (fallbacks: {', '.join(r_spec.get('fallbacks', []))})")
