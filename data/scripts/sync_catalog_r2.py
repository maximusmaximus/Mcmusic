#!/usr/bin/env python3
"""
Multi-Artist Music Catalog Indexer & Cloudflare R2 Publisher for Hermes-Music.

Scans local music storage (D:\\music on Windows or /opt/data/music in sp2),
deduplicates canonical masters (FLAC/MP3), album & track artwork, standalone singles,
and playlist banners under each artist, incrementally uploads media assets to
Cloudflare R2 via Wrangler, and generates a clean, browsable GitHub folder hierarchy:

  artists/
    README.md
    catalog.json
    <artist-slug>/
      README.md
      catalog.json
      albums/
        <album-slug>/
          README.md
          album.json
      singles/
        README.md
        singles.json
      artwork/
        README.md
        artwork.json
"""

import argparse
import base64
import concurrent.futures
import glob
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "data" / "config" / "r2_catalog.json"
DEFAULT_GITHUB_REPO = os.environ.get("MCMUSIC_REPO", "maximusmaximus/Mcmusic")
GITHUB_API = "https://api.github.com"


def _load_dotenv() -> None:
    """Load runtime credentials (GH_TOKEN, R2_*, CLOUDFLARE_*) from gitignored .env files."""
    for env_path in (
        "/opt/data/.env",
        "/opt/hermes/.env",
        r"D:\sp2\data\.env",
        r"D:\sp2\.env",
        r"D:\hermes-music\.env",
    ):
        if os.path.isfile(env_path):
            try:
                with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
                    for raw_line in f:
                        line = raw_line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k = k.strip()
                            v = v.strip().strip('"').strip("'")
                            if k and v and k not in os.environ:
                                os.environ[k] = v
            except Exception:
                pass


_load_dotenv()

SKIP_ALBUM_SLUGS = {
    "voidride-v2-covers",
    "refinery-moon-preview-3of5",
    "test-track-cold-incision",
    "voidride-test-enriched",
}

SLUG_ALIASES = {
    "katanaprotocol": "katana-protocol",
    "pacific-cyclone-drift": "pacific-cyclone-drift",
    "ashfall-corridor": "ashfall-corridor",
    "pawnshop-eclipse": "pawnshop-eclipse",
    "orbital-scrapline": "orbital-scrapline",
    "chroma-morgue": "chroma-morgue",
    "sigil-engine-v2": "sigil-engine",
    "synapse-necropolis-v2": "synapse-necropolis",
}

AUDIO_EXTS = {".flac", ".mp3"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def norm_slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return SLUG_ALIASES.get(s, s)


def norm_token(text: str) -> str:
    s = re.sub(r"^\d+[\s_\-]+", "", str(text or "").strip())
    s = re.sub(
        r"(_master|_cover|_bg|_raw|_3k|_clean3k|_titled_sm|_titled|_thumb|_preview\d*|_sc|_v\d+|_old|_waveform|_enhanced|_album)$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    # Run twice for stacked suffixes like _cover_titled or _playlist_titled_sm
    s = re.sub(
        r"(_master|_cover|_bg|_raw|_3k|_clean3k|_titled_sm|_titled|_thumb|_preview\d*|_sc|_v\d+|_old|_waveform|_enhanced|_playlist|_album)$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def clean_title_from_filename(filename: str) -> Tuple[Optional[int], str]:
    stem = Path(filename).stem
    stem = re.sub(r"_MASTER$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"_cover$", "", stem, flags=re.IGNORECASE)
    m = re.match(r"^0*(\d+)[\s_\-]+(.+)$", stem)
    track_num = None
    if m:
        try:
            track_num = int(m.group(1))
        except Exception:
            track_num = None
        stem = m.group(2)
    # Strip leading album slug prefix if present like "neon-voltage-arc_flash"
    title = re.sub(r"[_\-]+", " ", stem).strip()
    return track_num, title.upper()


def human_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def strip_sc_utm(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    if "?utm_" in u:
        return u.split("?utm_", 1)[0]
    return u


def resolve_music_root(custom: Optional[str] = None) -> Path:
    if custom:
        return Path(custom)
    for cand in (Path("D:/music"), Path("/opt/data/music"), REPO_ROOT / "data" / "music"):
        if cand.is_dir():
            return cand
    return Path("D:/music")


def load_r2_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    candidates = []
    if config_path:
        candidates.append(Path(config_path))
    candidates.extend([
        Path(__file__).resolve().parent.parent / "config" / "r2_catalog.json",
        Path("/opt/data/config/r2_catalog.json"),
        DEFAULT_CONFIG_PATH,
    ])
    for p in candidates:
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    return {
        "bucket": "hermes-music-catalog",
        "public_base_url": "",
        "default_artist_slug": "voidride",
        "artists": {
            "voidride": {
                "name": "VØIDRIDE",
                "profile_id": "vidride",
                "soundcloud_url": "https://soundcloud.com/ridethevoid",
                "genres": "Dark Witch-House Bass / Heavy West Coast 808",
                "bio": "VØIDRIDE music catalog hosted on Cloudflare R2.",
            }
        },
    }


def make_public_url(base_url: str, key: str) -> str:
    base = str(base_url or "").rstrip("/")
    quoted = urllib.parse.quote(str(key).lstrip("/"), safe="/-_.~")
    return f"{base}/{quoted}" if base else quoted


def _is_ignored_subpath(rel_path: str) -> bool:
    low = rel_path.replace("\\", "/").lower()
    parts = [p for p in low.split("/") if p]
    for part in parts[:-1]:
        if (
            part.endswith("_package")
            or part in ("productions", "stems", "daw_stems", "archive", "old", "tmp", "backup", "backups", "new_cherenkov")
            or "-master-2026" in part
        ):
            return True
    fn = parts[-1] if parts else ""
    if (
        fn.startswith(".")
        or "_old" in fn
        or "_raw" in fn
        or "_bg" in fn
        or "_test" in fn
        or "_thumb" in fn
        or "_titled" in fn
        or "_clean3k" in fn
        or "_preview" in fn
        or re.search(r"_sc\.(png|jpg|jpeg|webp)$", fn)
    ):
        return True
    return False


def _image_priority(path_str: str) -> Tuple[int, int, int]:
    """Higher tuple = more preferred canonical cover image."""
    p = Path(path_str)
    name = p.name.lower()
    ext = p.suffix.lower()
    is_jpg = 1 if ext in (".jpg", ".jpeg") else 0
    no_v1 = 0 if re.search(r"_v1\b", name) else 1
    no_numbered_dup = 1 if re.match(r"^\d+_", name) else 0
    return (no_v1, is_jpg, no_numbered_dup)


def _select_album_cover(image_files: List[Tuple[str, Path]], album_slug: str) -> Optional[Path]:
    """Pick the single best canonical album cover from candidate images."""
    alb_tok = norm_token(album_slug)
    candidates: List[Tuple[Tuple[int, int, int, int], Path]] = []
    for src_rank, fp in image_files:
        name = fp.name.lower()
        stem = fp.stem.lower()
        if "waveform" in name or "_bg" in name or "_old" in name or "_raw" in name:
            continue
        is_album_named = (
            stem in ("album_cover", "album", "cover", f"{album_slug}_cover", f"{album_slug.replace('-', '_')}_cover")
            or norm_token(stem) == alb_tok
            or (alb_tok and alb_tok in norm_token(stem) and not re.match(r"^\d+_", name))
        )
        if not is_album_named:
            continue
        src_score = {"releases": 3, "albums": 2, "artwork": 1}.get(src_rank, 0)
        is_jpg = 1 if fp.suffix.lower() in (".jpg", ".jpeg") else 0
        exact_album = 1 if stem in ("album_cover", "album", "cover") else 0
        # Prefer larger file when same format, capped for tie breaking
        try:
            sz = fp.stat().st_size
        except Exception:
            sz = 0
        candidates.append(((src_score, exact_album, is_jpg, min(sz, 10_000_000)), fp))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _pick_track_cover(
    track_num: int,
    track_title: str,
    image_files: List[Tuple[str, Path]],
    album_cover: Optional[Path],
) -> Optional[Path]:
    t_tok = norm_token(track_title)
    candidates: List[Tuple[Tuple[int, int, int, int], Path]] = []
    for src_rank, fp in image_files:
        if album_cover and fp.resolve() == album_cover.resolve():
            continue
        name = fp.name.lower()
        stem = fp.stem.lower()
        if "waveform" in name or "_bg" in name or "_old" in name or "_raw" in name:
            continue
        if stem in ("album_cover", "album", "cover"):
            continue
        f_num, f_title = clean_title_from_filename(fp.name)
        f_tok = norm_token(f_title)
        match_score = 0
        if t_tok and f_tok and (t_tok == f_tok or t_tok in f_tok or f_tok in t_tok):
            match_score = 3
        elif f_num is not None and f_num == track_num:
            match_score = 2
        if match_score == 0:
            continue
        src_score = {"releases": 3, "albums": 2, "artwork": 1}.get(src_rank, 0)
        is_jpg = 1 if fp.suffix.lower() in (".jpg", ".jpeg") else 0
        no_v1 = 0 if "_v1" in name else 1
        candidates.append(((match_score, src_score, no_v1, is_jpg), fp))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def _resolve_artist_slug(rj: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    raw = str(rj.get("artist") or rj.get("profile") or rj.get("label") or "").strip().lower()
    if not raw or "void" in raw or "vøid" in raw or "vidride" in raw:
        return cfg.get("default_artist_slug", "voidride")
    for slug, info in (cfg.get("artists") or {}).items():
        if raw in (slug.lower(), str(info.get("name", "")).lower(), str(info.get("profile_id", "")).lower()):
            return slug
    return cfg.get("default_artist_slug", "voidride")


def discover_catalog(music_root: Path, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Build a complete, deduplicated multi-artist catalog inventory from disk."""
    releases_dir = music_root / "releases"
    albums_dir = music_root / "albums"
    exports_dir = music_root / "exports"
    artwork_dir = music_root / "artwork"
    singles_dir = music_root / "singles"

    album_sources: Dict[str, Dict[str, Any]] = {}

    def _ensure_album(slug: str) -> Dict[str, Any]:
        return album_sources.setdefault(
            slug,
            {
                "slug": slug,
                "release_dir": None,
                "album_dir": None,
                "artwork_dir": None,
                "export_dirs": [],
                "release_json": {},
                "release_json_path": None,
            },
        )

    # 1. Discover album folders across releases/, albums/, artwork/albums/
    if releases_dir.is_dir():
        for entry in sorted(releases_dir.iterdir()):
            if not entry.is_dir():
                continue
            slug = norm_slug(entry.name)
            if not slug or slug in SKIP_ALBUM_SLUGS:
                continue
            rec = _ensure_album(slug)
            # Prefer canonical folder matching slug or having release.json
            if rec["release_dir"] is None or (entry / "release.json").is_file():
                rec["release_dir"] = entry
            rj_p = entry / "release.json"
            if rj_p.is_file():
                try:
                    rec["release_json"] = json.loads(rj_p.read_text(encoding="utf-8"))
                    rec["release_json_path"] = rj_p
                except Exception:
                    pass

    if albums_dir.is_dir():
        for entry in sorted(albums_dir.iterdir()):
            if not entry.is_dir():
                continue
            slug = norm_slug(entry.name)
            if not slug or slug in SKIP_ALBUM_SLUGS:
                continue
            rec = _ensure_album(slug)
            if rec["album_dir"] is None:
                rec["album_dir"] = entry

    art_albums = artwork_dir / "albums"
    if art_albums.is_dir():
        for entry in sorted(art_albums.iterdir()):
            if not entry.is_dir():
                continue
            if entry.name.lower() == "neon-aub-singles":
                continue
            slug = norm_slug(entry.name)
            if not slug or slug in SKIP_ALBUM_SLUGS:
                continue
            rec = _ensure_album(slug)
            if rec["artwork_dir"] is None:
                rec["artwork_dir"] = entry

    # Also discover multi-track albums present in exports/ even before releases/ packaging (e.g. dome-static, neon-voltage)
    export_multi_prefixes: Dict[str, List[Path]] = {}
    if exports_dir.is_dir():
        for entry in sorted(exports_dir.iterdir()):
            if not entry.is_dir():
                continue
            ename = entry.name
            low = ename.lower()
            if "-master-2026" in low or low.startswith(("test-track-", "voidride-test-")):
                continue
            # Match known album slug prefix first
            matched_slug = None
            for known in sorted(album_sources.keys(), key=len, reverse=True):
                k_alt = known.replace("-", "_")
                if low == known or low == k_alt or low.startswith(known + "-") or low.startswith(k_alt + "-"):
                    matched_slug = known
                    break
            if matched_slug:
                album_sources[matched_slug]["export_dirs"].append(entry)
                continue
            # Detect multi-track prefix like dome-static-lens_ghost / neon-voltage-arc_flash
            parts = ename.split("-")
            if len(parts) >= 3:
                cand_prefix = norm_slug("-".join(parts[:2]))
                export_multi_prefixes.setdefault(cand_prefix, []).append(entry)

    for pref, dirs in export_multi_prefixes.items():
        if len(dirs) >= 3 and pref not in SKIP_ALBUM_SLUGS:
            rec = _ensure_album(pref)
            rec["export_dirs"].extend(dirs)
            # Also include exact prefix export dir if present (e.g. exports/dome-static, exports/neon-voltage)
            exact_d = exports_dir / pref
            if exact_d.is_dir() and exact_d not in rec["export_dirs"]:
                rec["export_dirs"].insert(0, exact_d)

    # Track which export directories are consumed by albums so the rest become standalone singles
    consumed_export_dirs = set()
    for rec in album_sources.values():
        for ed in rec["export_dirs"]:
            consumed_export_dirs.add(ed.resolve())

    # 2. Build canonical per-album entries grouped by artist
    base_url = cfg.get("public_base_url", "").rstrip("/")
    artists_out: Dict[str, Dict[str, Any]] = {}
    for a_slug, a_meta in (cfg.get("artists") or {}).items():
        artists_out[a_slug] = {
            "slug": a_slug,
            "name": a_meta.get("name", a_slug.upper()),
            "profile_id": a_meta.get("profile_id", a_slug),
            "soundcloud_url": a_meta.get("soundcloud_url", ""),
            "genres": a_meta.get("genres", ""),
            "bio": a_meta.get("bio", ""),
            "albums": [],
            "singles": [],
            "artwork": [],
        }

    upload_items: Dict[str, Dict[str, Any]] = {}

    def _register_upload(r2_key: str, local_path: Path, kind: str) -> Dict[str, Any]:
        st = local_path.stat()
        url = make_public_url(base_url, r2_key)
        upload_items[r2_key] = {
            "key": r2_key,
            "local_path": str(local_path),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "kind": kind,
            "url": url,
        }
        return {
            "filename": Path(r2_key).name,
            "r2_key": r2_key,
            "url": url,
            "size": st.st_size,
            "size_human": human_size(st.st_size),
        }

    for slug in sorted(album_sources.keys()):
        rec = album_sources[slug]
        rj = rec["release_json"] or {}
        artist_slug = _resolve_artist_slug(rj, cfg)
        artist_entry = artists_out.setdefault(
            artist_slug,
            {"slug": artist_slug, "name": artist_slug.upper(), "soundcloud_url": "", "genres": "", "bio": "", "albums": [], "singles": [], "artwork": []},
        )

        # Collect candidate audio files by priority: releases > albums > exports
        # Keyed by normalized track token so numbered release masters win over duplicates
        track_audio: Dict[str, Dict[str, Any]] = {}

        def _ingest_audio_file(fp: Path, source_prio: int):
            ext = fp.suffix.lower()
            if ext not in AUDIO_EXTS:
                return
            if fp.stat().st_size < 50_000:
                return
            t_num, t_title = clean_title_from_filename(fp.name)
            # Strip album slug prefix from title when read from exports/<album>-<track>/<album>-<track>_MASTER.flac
            slug_spaced = slug.replace("-", " ").upper()
            if t_title.startswith(slug_spaced + " "):
                t_title = t_title[len(slug_spaced):].strip()
            t_tok = norm_token(t_title)
            if not t_tok:
                return
            has_num = 1 if t_num is not None else 0
            score = (source_prio, has_num, fp.stat().st_size)
            slot = track_audio.setdefault(
                t_tok,
                {"token": t_tok, "track_num": t_num, "title": t_title, "flac": None, "flac_score": (-1, -1, -1), "mp3": None, "mp3_score": (-1, -1, -1)},
            )
            if t_num is not None and (slot["track_num"] is None or source_prio >= 3):
                slot["track_num"] = t_num
                slot["title"] = t_title
            if ext == ".flac" and score > slot["flac_score"]:
                slot["flac"] = fp
                slot["flac_score"] = score
            elif ext == ".mp3" and score > slot["mp3_score"]:
                slot["mp3"] = fp
                slot["mp3_score"] = score

        # Releases audio
        if rec["release_dir"]:
            for r, _, fs in os.walk(rec["release_dir"]):
                for f in sorted(fs):
                    fp = Path(r) / f
                    rel = os.path.relpath(str(fp), str(rec["release_dir"]))
                    if _is_ignored_subpath(rel):
                        continue
                    _ingest_audio_file(fp, source_prio=3)

        # Albums audio (also fills in MP3s if releases only had FLACs!)
        if rec["album_dir"]:
            for r, _, fs in os.walk(rec["album_dir"]):
                for f in sorted(fs):
                    fp = Path(r) / f
                    rel = os.path.relpath(str(fp), str(rec["album_dir"]))
                    if _is_ignored_subpath(rel):
                        continue
                    _ingest_audio_file(fp, source_prio=2)

        # Exports audio (fallback if releases/albums have no audio, or to pick up latest masters for in-progress albums)
        if not any(v["flac"] for v in track_audio.values()):
            for ed in rec["export_dirs"]:
                for r, _, fs in os.walk(ed):
                    for f in sorted(fs):
                        fp = Path(r) / f
                        rel = os.path.relpath(str(fp), str(ed))
                        if _is_ignored_subpath(rel):
                            continue
                        _ingest_audio_file(fp, source_prio=1)

        # Collect candidate images
        image_files: List[Tuple[str, Path]] = []
        for label, dpath in (("releases", rec["release_dir"]), ("albums", rec["album_dir"]), ("artwork", rec["artwork_dir"])):
            if not dpath or not dpath.is_dir():
                continue
            for r, _, fs in os.walk(dpath):
                for f in sorted(fs):
                    fp = Path(r) / f
                    if fp.suffix.lower() not in IMAGE_EXTS:
                        continue
                    rel = os.path.relpath(str(fp), str(dpath))
                    if _is_ignored_subpath(rel):
                        continue
                    if fp.stat().st_size < 10_000:
                        continue
                    image_files.append((label, fp))

        album_cover_fp = _select_album_cover(image_files, slug)

        # Skip completely empty folders with zero audio AND zero covers
        if not track_audio and not image_files:
            continue

        # Order tracks using release.json track list if available, else track_num, else title
        rj_tracks = rj.get("tracks") or []
        sc_obj = rj.get("soundcloud") or {}
        sc_tracks_map: Dict[str, str] = {}
        for st_item in (sc_obj.get("tracks") or []):
            if isinstance(st_item, dict) and st_item.get("title") and st_item.get("url"):
                sc_tracks_map[norm_token(st_item["title"])] = strip_sc_utm(st_item["url"])

        rj_order: Dict[str, Tuple[int, str]] = {}
        for idx, tname in enumerate(rj_tracks, 1):
            if isinstance(tname, str) and tname.strip():
                rj_order[norm_token(tname)] = (idx, tname.strip().upper())

        ordered_slots = list(track_audio.values())
        for sl in ordered_slots:
            if sl["token"] in rj_order:
                sl["track_num"], sl["title"] = rj_order[sl["token"]]
        ordered_slots.sort(key=lambda x: (x["track_num"] if x["track_num"] is not None else 999, x["title"]))

        # Assign sequential track numbers where missing
        tracks_out: List[Dict[str, Any]] = []
        used_covers = set()
        if album_cover_fp:
            used_covers.add(album_cover_fp.resolve())

        for seq_idx, sl in enumerate(ordered_slots, 1):
            t_num = sl["track_num"] if sl["track_num"] is not None else seq_idx
            t_title = sl["title"]
            safe_t = re.sub(r"[^A-Za-z0-9]+", "_", t_title).strip("_") or f"TRACK_{t_num}"
            t_entry: Dict[str, Any] = {
                "track_number": t_num,
                "title": t_title,
                "soundcloud_url": sc_tracks_map.get(sl["token"], ""),
                "flac": None,
                "mp3": None,
                "artwork": None,
            }
            if sl["flac"]:
                r2_key = f"artists/{artist_slug}/albums/{slug}/audio/{t_num:02d}_{safe_t}_MASTER.flac"
                t_entry["flac"] = _register_upload(r2_key, sl["flac"], "audio")
            if sl["mp3"]:
                r2_key = f"artists/{artist_slug}/albums/{slug}/audio/{t_num:02d}_{safe_t}_MASTER.mp3"
                t_entry["mp3"] = _register_upload(r2_key, sl["mp3"], "audio")
            t_cov = _pick_track_cover(t_num, t_title, image_files, album_cover_fp)
            if t_cov:
                used_covers.add(t_cov.resolve())
                ext = t_cov.suffix.lower()
                r2_key = f"artists/{artist_slug}/albums/{slug}/artwork/{t_num:02d}_{safe_t}{ext}"
                t_entry["artwork"] = _register_upload(r2_key, t_cov, "artwork")
            tracks_out.append(t_entry)

        # Register album cover
        album_cover_meta = None
        if album_cover_fp:
            ext = album_cover_fp.suffix.lower()
            r2_key = f"artists/{artist_slug}/albums/{slug}/artwork/album_cover{ext}"
            album_cover_meta = _register_upload(r2_key, album_cover_fp, "artwork")

        # Register extra artwork (for artwork-only albums or remaining clean covers without waveforms)
        extra_artwork: List[Dict[str, Any]] = []
        seen_art_tokens = set()
        for t in tracks_out:
            if t.get("artwork"):
                seen_art_tokens.add(norm_token(t["title"]))
        if album_cover_fp:
            seen_art_tokens.add(norm_token(slug))
            seen_art_tokens.add("albumcover")
            seen_art_tokens.add("album")
            seen_art_tokens.add("cover")

        # Sort candidate images deterministically across OSes (releases + jpg win first, then lowercase path)
        sorted_imgs = sorted(
            image_files,
            key=lambda x: ({"releases": 3, "albums": 2, "artwork": 1}.get(x[0], 0), _image_priority(str(x[1])), str(x[1]).lower()),
            reverse=True,
        )
        alb_tok = norm_token(slug)
        first_word_tok = norm_token(slug.split("-")[0]) if "-" in slug else alb_tok
        for _, fp in sorted_imgs:
            if fp.resolve() in used_covers:
                continue
            low = fp.name.lower()
            if "waveform" in low:
                continue
            tok = norm_token(fp.stem)
            # Strip leading album prefix like "desertvoidashprocession" or "katana1razorline"
            if alb_tok and tok.startswith(alb_tok) and len(tok) > len(alb_tok):
                tok = tok[len(alb_tok):]
            elif first_word_tok and re.match(rf"^{re.escape(first_word_tok)}\d+", tok):
                tok = re.sub(rf"^{re.escape(first_word_tok)}\d+", "", tok)
            if not tok or tok in seen_art_tokens or any(tok == st or (len(tok) >= 6 and tok in st) for st in seen_art_tokens):
                continue
            seen_art_tokens.add(tok)
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", fp.name)
            r2_key = f"artists/{artist_slug}/albums/{slug}/artwork/{safe_name}"
            extra_artwork.append(_register_upload(r2_key, fp, "artwork"))

        # Upload release.json if present
        rj_meta = None
        if rec["release_json_path"] and rec["release_json_path"].is_file():
            r2_key = f"artists/{artist_slug}/albums/{slug}/release.json"
            rj_meta = _register_upload(r2_key, rec["release_json_path"], "metadata")

        display_title = str(rj.get("album") or slug.replace("-", " ").upper()).strip()
        sc_playlist = strip_sc_utm(sc_obj.get("permalink") or sc_obj.get("playlist_url") or "")
        status = str(rj.get("status") or ("audio-ready" if tracks_out else "artwork-only")).strip()
        published_at = str(sc_obj.get("published_at") or rj.get("promoted_at") or "").strip()[:10]

        album_entry = {
            "slug": slug,
            "title": display_title,
            "artist": artist_entry["name"],
            "artist_slug": artist_slug,
            "genre": str(rj.get("genre") or "").strip(),
            "status": status,
            "date": published_at,
            "soundcloud_playlist_url": sc_playlist,
            "track_count": len(tracks_out),
            "album_cover": album_cover_meta,
            "tracks": tracks_out,
            "extra_artwork": extra_artwork,
            "release_json": rj_meta,
        }
        artist_entry["albums"].append(album_entry)

    # 3. Discover standalone singles (in exports/ not owned by any album + D:\music\singles)
    def_artist_slug = cfg.get("default_artist_slug", "voidride")
    def_artist = artists_out[def_artist_slug]

    # Map standalone single cover images in D:\music\artwork\singles
    single_covers_by_tok: Dict[str, Path] = {}
    art_singles_dir = artwork_dir / "singles"
    if art_singles_dir.is_dir():
        for fp in sorted(art_singles_dir.iterdir(), key=lambda p: p.name.lower()):
            if not fp.is_file() or fp.suffix.lower() not in IMAGE_EXTS:
                continue
            low = fp.name.lower()
            if "_v1" in low or "_old" in low or "_raw" in low or "_bg" in low:
                continue
            tok = norm_token(fp.stem)
            if tok and (tok not in single_covers_by_tok or fp.suffix.lower() in (".jpg", ".jpeg")):
                single_covers_by_tok[tok] = fp

    standalone_singles: Dict[str, Dict[str, Any]] = {}
    if exports_dir.is_dir():
        for entry in sorted(exports_dir.iterdir()):
            if not entry.is_dir():
                continue
            if entry.resolve() in consumed_export_dirs:
                continue
            low = entry.name.lower()
            if (
                low.startswith(("01_", "02_", "03_", "04_", "05_", "test-track-", "voidride-test-"))
                or "-master-2026" in low
                or low in ("ashfall_corridor", "katanaprotocol", "pawnshop_eclipse", "orbital_scrapline", "chroma_morgue")
            ):
                continue
            s_slug = norm_slug(entry.name)
            if not s_slug or s_slug in album_sources or s_slug in SKIP_ALBUM_SLUGS:
                continue
            flacs = sorted([f for f in entry.iterdir() if f.is_file() and f.suffix.lower() == ".flac" and f.stat().st_size > 50_000])
            mp3s = sorted([f for f in entry.iterdir() if f.is_file() and f.suffix.lower() == ".mp3" and f.stat().st_size > 50_000])
            if not flacs and not mp3s:
                continue
            slot = standalone_singles.setdefault(s_slug, {"slug": s_slug, "title": s_slug.replace("-", " ").upper(), "flac": None, "mp3": None})
            if flacs and (slot["flac"] is None or flacs[0].stat().st_size > slot["flac"].stat().st_size):
                slot["flac"] = flacs[0]
            if mp3s and (slot["mp3"] is None or mp3s[0].stat().st_size > slot["mp3"].stat().st_size):
                slot["mp3"] = mp3s[0]

    # Also check D:\music\singles
    if singles_dir.is_dir():
        for r, _, fs in os.walk(singles_dir):
            for f in sorted(fs):
                fp = Path(r) / f
                if fp.suffix.lower() not in AUDIO_EXTS or fp.stat().st_size < 50_000:
                    continue
                s_slug = norm_slug(fp.stem)
                slot = standalone_singles.setdefault(s_slug, {"slug": s_slug, "title": fp.stem.replace("_", " ").upper(), "flac": None, "mp3": None})
                if fp.suffix.lower() == ".flac" and slot["flac"] is None:
                    slot["flac"] = fp
                elif fp.suffix.lower() == ".mp3" and slot["mp3"] is None:
                    slot["mp3"] = fp

    matched_single_covs = set()
    for s_slug in sorted(standalone_singles.keys()):
        sl = standalone_singles[s_slug]
        safe_s = re.sub(r"[^A-Za-z0-9_-]+", "_", s_slug).strip("_")
        s_entry: Dict[str, Any] = {
            "slug": s_slug,
            "title": sl["title"],
            "flac": None,
            "mp3": None,
            "artwork": None,
        }
        if sl["flac"]:
            s_entry["flac"] = _register_upload(f"artists/{def_artist_slug}/singles/audio/{safe_s}.flac", sl["flac"], "audio")
        if sl["mp3"]:
            s_entry["mp3"] = _register_upload(f"artists/{def_artist_slug}/singles/audio/{safe_s}.mp3", sl["mp3"], "audio")
        tok = norm_token(s_slug)
        if tok in single_covers_by_tok:
            cov_fp = single_covers_by_tok[tok]
            matched_single_covs.add(tok)
            s_entry["artwork"] = _register_upload(
                f"artists/{def_artist_slug}/singles/artwork/{safe_s}{cov_fp.suffix.lower()}",
                cov_fp,
                "artwork",
            )
        def_artist["singles"].append(s_entry)

    # 4. Standalone artist artwork: playlist banners + remaining standalone single covers
    banners_dir = artwork_dir / "playlists-and-banners"
    if banners_dir.is_dir():
        for r, dirs, fs in os.walk(banners_dir):
            dirs.sort(key=lambda d: d.lower())
            for f in sorted(fs, key=lambda x: x.lower()):
                fp = Path(r) / f
                if fp.suffix.lower() not in IMAGE_EXTS or fp.stat().st_size < 10_000:
                    continue
                low = f.lower()
                if "_old" in low or "_raw" in low or "_v1" in low:
                    continue
                rel = os.path.relpath(str(fp), str(banners_dir)).replace("\\", "/")
                safe_rel = "/".join(re.sub(r"[^A-Za-z0-9._-]+", "_", part) for part in rel.split("/"))
                meta = _register_upload(f"artists/{def_artist_slug}/artwork/banners/{safe_rel}", fp, "artwork")
                def_artist["artwork"].append({"category": "playlist-banner", "title": fp.stem.replace("_", " ").upper(), **meta})

    for tok, cov_fp in sorted(single_covers_by_tok.items()):
        if tok in matched_single_covs:
            continue
        safe_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", cov_fp.name)
        meta = _register_upload(f"artists/{def_artist_slug}/artwork/singles/{safe_fn}", cov_fp, "artwork")
        def_artist["artwork"].append({"category": "single-cover", "title": cov_fp.stem.replace("_", " ").upper(), **meta})

    def_artist["artwork"].sort(key=lambda x: (x.get("category", ""), x.get("r2_key", "").lower()))

    # Compute summary stats
    total_bytes = sum(it["size"] for it in upload_items.values())
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bucket": cfg.get("bucket", "hermes-music-catalog"),
        "public_base_url": base_url,
        "total_files": len(upload_items),
        "total_bytes": total_bytes,
        "total_size_human": human_size(total_bytes),
        "artists": artists_out,
        "upload_items": upload_items,
    }


def find_wrangler_command() -> Optional[List[str]]:
    """Locate fastest sanctioned Wrangler invocation (direct cached wrangler.js > global wrangler)."""
    env_bin = os.environ.get("WRANGLER_BIN", "").strip()
    if env_bin and os.path.isfile(env_bin):
        return ["node", env_bin] if env_bin.endswith(".js") else [env_bin]

    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        hits = glob.glob(os.path.join(local_app, "npm-cache", "_npx", "*", "node_modules", "wrangler", "bin", "wrangler.js"))
        if hits:
            node_exe = shutil.which("node") or "node"
            return [node_exe, sorted(hits)[-1]]

    wr = shutil.which("wrangler")
    if wr:
        return [wr]
    return None


def _get_r2_account_id() -> str:
    return (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or os.environ.get("R2_ACCOUNT_ID") or "").strip()


def detect_r2_backend(preferred: Optional[str] = None) -> str:
    """Select best available R2 upload backend: 's3' (boto3) > 'cf-api' > 'wrangler' > 'none'."""
    if preferred and preferred in ("s3", "cf-api", "wrangler"):
        return preferred
    acct = _get_r2_account_id()
    has_s3_keys = bool(acct and os.environ.get("R2_ACCESS_KEY_ID") and os.environ.get("R2_SECRET_ACCESS_KEY"))
    if has_s3_keys:
        try:
            import boto3  # noqa: F401
            return "s3"
        except Exception:
            pass
    if acct and os.environ.get("CLOUDFLARE_API_TOKEN"):
        return "cf-api"
    if find_wrangler_command() is not None:
        return "wrangler"
    return "none"


def get_github_token() -> str:
    for var in ("GH_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    if shutil.which("gh"):
        try:
            proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except Exception:
            pass
    return ""


def _content_type_for(path_str: str) -> str:
    ext = Path(path_str).suffix.lower()
    if ext == ".flac":
        return "audio/flac"
    if ext == ".mp3":
        return "audio/mpeg"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext == ".json":
        return "application/json"
    ct, _ = mimetypes.guess_type(path_str)
    return ct or "application/octet-stream"


def upload_to_r2(
    catalog: Dict[str, Any],
    music_root: Path,
    workers: int = 6,
    album_filter: Optional[str] = None,
    force: bool = False,
    backend_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Incrementally upload new/changed catalog objects to Cloudflare R2 (boto3 S3 / Cloudflare API / Wrangler)."""
    bucket = catalog["bucket"]
    manifest_path = music_root / ".r2_catalog_manifest.json"
    manifest: Dict[str, Any] = {}
    if manifest_path.is_file() and not force:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    items = list(catalog["upload_items"].values())
    if album_filter:
        af = norm_slug(album_filter)
        items = [it for it in items if f"/albums/{af}/" in it["key"]]

    pending = []
    skipped = 0
    for it in items:
        prev = manifest.get(it["key"])
        if prev and prev.get("size") == it["size"] and prev.get("mtime") == it["mtime"] and prev.get("bucket") == bucket:
            skipped += 1
            continue
        pending.append(it)

    backend = detect_r2_backend(backend_override)
    if not pending:
        print(f"[r2-sync] All {skipped} object(s) already up to date in bucket '{bucket}' (backend={backend}).")
        return {"uploaded": 0, "skipped": skipped, "failed": 0, "backend": backend, "errors": []}

    if backend == "none":
        msg = (
            "No Cloudflare R2 upload credentials configured in this environment. "
            "Set CLOUDFLARE_ACCOUNT_ID + R2_ACCESS_KEY_ID + R2_SECRET_ACCESS_KEY (or CLOUDFLARE_API_TOKEN) in /opt/data/.env."
        )
        print(f"[r2-sync] WARNING: {msg}", file=sys.stderr)
        return {"uploaded": 0, "skipped": skipped, "failed": 0, "backend": "none", "skipped_reason": msg, "errors": []}

    wr_cmd = find_wrangler_command() if backend == "wrangler" else None
    s3_client = None
    if backend == "s3":
        import boto3
        from botocore.config import Config as BotoConfig
        acct = _get_r2_account_id()
        s3_client = boto3.client(
            "s3",
            endpoint_url=f"https://{acct}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(),
            region_name="auto",
            config=BotoConfig(signature_version="s3v4", max_pool_connections=max(8, int(workers) + 2)),
        )

    print(
        f"[r2-sync] Uploading {len(pending)} new/changed file(s) "
        f"({human_size(sum(x['size'] for x in pending))}, skipping {skipped} unchanged) "
        f"to R2 bucket '{bucket}' via {backend} ({workers} workers)..."
    )

    env = os.environ.copy()
    env["WRANGLER_HIDE_BANNER"] = "true"
    lock = threading.Lock()
    uploaded = 0
    failed = 0
    errors: List[str] = []
    t_start = time.time()
    bytes_done = 0
    total_bytes = sum(x["size"] for x in pending)

    def _save_manifest():
        tmp_p = manifest_path.with_suffix(".json.tmp")
        tmp_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.replace(str(tmp_p), str(manifest_path))

    def _upload_one(item: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], str]:
        key = item["key"]
        fp = item["local_path"]
        ct = _content_type_for(fp)
        cc = "public, max-age=3600" if key.endswith(".json") else "public, max-age=31536000, immutable"
        last_err = ""
        for attempt in range(1, 4):
            try:
                if backend == "s3" and s3_client is not None:
                    s3_client.upload_file(
                        fp,
                        bucket,
                        key,
                        ExtraArgs={"ContentType": ct, "CacheControl": cc},
                    )
                    return True, item, ""
                elif backend == "cf-api":
                    acct = _get_r2_account_id()
                    cf_tok = os.environ["CLOUDFLARE_API_TOKEN"].strip()
                    quoted_k = urllib.parse.quote(key, safe="/-_.~")
                    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/r2/buckets/{bucket}/objects/{quoted_k}"
                    raw_bytes = Path(fp).read_bytes()
                    req = urllib.request.Request(
                        url,
                        data=raw_bytes,
                        method="PUT",
                        headers={
                            "Authorization": f"Bearer {cf_tok}",
                            "Content-Type": ct,
                            "Cache-Control": cc,
                        },
                    )
                    with urllib.request.urlopen(req, timeout=300) as resp:
                        if 200 <= resp.status < 300:
                            return True, item, ""
                        last_err = f"HTTP {resp.status}"
                else:
                    cmd = (wr_cmd or ["wrangler"]) + [
                        "r2", "object", "put", f"{bucket}/{key}",
                        "--file", fp,
                        "--content-type", ct,
                        "--cache-control", cc,
                        "--remote",
                    ]
                    proc = subprocess.run(
                        cmd,
                        cwd=str(REPO_ROOT if REPO_ROOT.is_dir() else Path.cwd()),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=300,
                    )
                    if proc.returncode == 0:
                        return True, item, ""
                    last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[-240:]
            except Exception as e:
                last_err = str(e)
            time.sleep(attempt * 1.5)
        return False, item, last_err

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = [ex.submit(_upload_one, it) for it in pending]
        for fut in concurrent.futures.as_completed(futs):
            ok, item, err = fut.result()
            with lock:
                if ok:
                    uploaded += 1
                    bytes_done += item["size"]
                    manifest[item["key"]] = {
                        "bucket": bucket,
                        "size": item["size"],
                        "mtime": item["mtime"],
                        "url": item["url"],
                        "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                    if uploaded % 15 == 0 or uploaded == len(pending):
                        _save_manifest()
                        elapsed = max(0.1, time.time() - t_start)
                        mb_s = (bytes_done / 1048576.0) / elapsed
                        print(
                            f"  [{uploaded + failed}/{len(pending)}] "
                            f"{human_size(bytes_done)}/{human_size(total_bytes)} ({mb_s:.1f} MB/s) "
                            f"— {item['key']}"
                        )
                else:
                    failed += 1
                    msg = f"{item['key']}: {err}"
                    errors.append(msg)
                    print(f"  [ERROR] {msg}")

    with lock:
        _save_manifest()

    print(f"[r2-sync] Done ({backend}): uploaded={uploaded}, skipped={skipped}, failed={failed} in {time.time() - t_start:.1f}s")
    return {"uploaded": uploaded, "skipped": skipped, "failed": failed, "backend": backend, "errors": errors}


def _write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    path.write_bytes(normalized.encode("utf-8"))


def generate_repo_catalog(catalog: Dict[str, Any], repo_root: Path = REPO_ROOT) -> Dict[str, Any]:
    """Generate artists/<artist>/albums/<album>/README.md + JSON indices inside the repo."""
    artists_dir = repo_root / "artists"
    artists_dir.mkdir(parents=True, exist_ok=True)
    bucket = catalog["bucket"]
    base_url = catalog["public_base_url"]
    gen_at = catalog["generated_at"]

    master_index = {
        "generated_at": gen_at,
        "r2_bucket": bucket,
        "r2_public_base_url": base_url,
        "artists": [],
    }

    master_lines = [
        "# Artists & Music Catalog",
        "",
        "All albums, lossless FLAC masters, MP3 previews, standalone singles, and 3000×3000 artwork are organized by artist below.",
        f"Large binary media files are hosted permanently on Cloudflare R2 (`{bucket}` → `{base_url}`), while this repository maintains the structured directory, metadata, and direct links.",
        "",
        f"_Last synced: `{gen_at}` · Total hosted media: **{catalog['total_files']} files ({catalog['total_size_human']})**_",
        "",
        "## Artists",
        "",
        "| Artist | Folder | Albums | Album Tracks | Singles | Standalone Artwork | SoundCloud |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]

    pages_written = 0

    for a_slug, artist in sorted(catalog["artists"].items()):
        a_dir = artists_dir / a_slug
        albums_dir = a_dir / "albums"
        singles_dir = a_dir / "singles"
        art_dir = a_dir / "artwork"
        albums_dir.mkdir(parents=True, exist_ok=True)
        singles_dir.mkdir(parents=True, exist_ok=True)
        art_dir.mkdir(parents=True, exist_ok=True)

        albums = artist["albums"]
        singles = artist["singles"]
        artwork_items = artist["artwork"]
        total_album_tracks = sum(len(a["tracks"]) for a in albums)

        sc_link = f"[SoundCloud]({artist['soundcloud_url']})" if artist.get("soundcloud_url") else "—"
        master_lines.append(
            f"| **{artist['name']}** | [`artists/{a_slug}/`]({a_slug}/README.md) | {len(albums)} | {total_album_tracks} | {len(singles)} | {len(artwork_items)} | {sc_link} |"
        )
        master_index["artists"].append(
            {
                "slug": a_slug,
                "name": artist["name"],
                "readme": f"artists/{a_slug}/README.md",
                "catalog_json": f"artists/{a_slug}/catalog.json",
                "album_count": len(albums),
                "album_track_count": total_album_tracks,
                "single_count": len(singles),
                "artwork_count": len(artwork_items),
                "soundcloud_url": artist.get("soundcloud_url", ""),
            }
        )

        # Artist README.md
        a_lines = [
            f"# {artist['name']}",
            "",
            artist.get("bio") or f"Complete catalog for **{artist['name']}**.",
            "",
            f"- **Genres**: {artist.get('genres') or 'Dark Electronic / Bass'}",
        ]
        if artist.get("soundcloud_url"):
            a_lines.append(f"- **SoundCloud**: {artist['soundcloud_url']}")
        a_lines.extend(
            [
                f"- **Media Host**: Cloudflare R2 (`{bucket}`)",
                f"- **Totals**: **{len(albums)} albums** · **{total_album_tracks} album tracks** · **{len(singles)} standalone singles** · **{len(artwork_items)} standalone artwork assets**",
                "",
                "## Quick Navigation",
                "",
                f"- [Albums (`albums/`)](#albums)",
                f"- [Standalone Singles (`singles/`)](singles/README.md) ({len(singles)} tracks)",
                f"- [Banners & Standalone Artwork (`artwork/`)](artwork/README.md) ({len(artwork_items)} assets)",
                f"- [Machine-Readable Catalog (`catalog.json`)](catalog.json)",
                "",
                "## Albums",
                "",
                "| Cover | Album | Tracks | Status | SoundCloud | Links |",
                "| :---: | --- | ---: | --- | --- | --- |",
            ]
        )

        # Remove stale album dirs not in current catalog if empty, never touch user custom files
        for alb in albums:
            alb_slug = alb["slug"]
            alb_dir = albums_dir / alb_slug
            alb_dir.mkdir(parents=True, exist_ok=True)

            cov = alb.get("album_cover")
            thumb_md = f'<a href="albums/{alb_slug}/README.md"><img src="{cov["url"]}" width="64" alt="{alb["title"]}" /></a>' if cov else "—"
            sc_pl = f"[Playlist]({alb['soundcloud_playlist_url']})" if alb.get("soundcloud_playlist_url") else "—"
            cover_lnk = f"[Cover]({cov['url']})" if cov else "—"
            a_lines.append(
                f"| {thumb_md} | [**{alb['title']}**](albums/{alb_slug}/README.md) | {alb['track_count']} | `{alb['status']}` | {sc_pl} | [Album Page](albums/{alb_slug}/README.md) · {cover_lnk} · [JSON](albums/{alb_slug}/album.json) |"
            )

            # Per-album README.md
            p_lines = [
                f"# {alb['title']}",
                "",
                f"**Artist**: [{artist['name']}](../../README.md) · **Status**: `{alb['status']}`"
                + (f" · **Genre**: {alb['genre']}" if alb.get("genre") else "")
                + (f" · **Date**: `{alb['date']}`" if alb.get("date") else ""),
                "",
            ]
            if alb.get("soundcloud_playlist_url"):
                p_lines.append(f"- **SoundCloud Playlist**: {alb['soundcloud_playlist_url']}")
            if cov:
                p_lines.append(f"- **Album Cover (Full-Res R2)**: [{cov['filename']}]({cov['url']}) ({cov['size_human']})")
            if alb.get("release_json"):
                p_lines.append(f"- **Release Metadata (R2)**: [release.json]({alb['release_json']['url']})")
            p_lines.append(f"- **Album Manifest**: [album.json](album.json)")
            p_lines.append("")

            if cov:
                p_lines.extend(
                    [
                        f'<p><a href="{cov["url"]}"><img src="{cov["url"]}" width="360" alt="{alb["title"]} Album Cover" /></a></p>',
                        "",
                    ]
                )

            if alb["tracks"]:
                p_lines.extend(
                    [
                        "## Tracks",
                        "",
                        "| # | Title | FLAC Master (R2) | MP3 (R2) | Track Artwork (R2) | SoundCloud |",
                        "| ---: | --- | --- | --- | --- | --- |",
                    ]
                )
                for tr in alb["tracks"]:
                    flac_md = f"[FLAC ({tr['flac']['size_human']})]({tr['flac']['url']})" if tr.get("flac") else "—"
                    mp3_md = f"[MP3 ({tr['mp3']['size_human']})]({tr['mp3']['url']})" if tr.get("mp3") else "—"
                    art_md = f"[Cover ({tr['artwork']['size_human']})]({tr['artwork']['url']})" if tr.get("artwork") else "—"
                    sc_md = f"[Listen]({tr['soundcloud_url']})" if tr.get("soundcloud_url") else "—"
                    p_lines.append(f"| {tr['track_number']:02d} | **{tr['title']}** | {flac_md} | {mp3_md} | {art_md} | {sc_md} |")
                p_lines.append("")

            # Artwork gallery for track covers + extra album artwork
            gallery_items = []
            for tr in alb["tracks"]:
                if tr.get("artwork"):
                    gallery_items.append((f"{tr['track_number']:02d}. {tr['title']}", tr["artwork"]))
            for ex_art in alb.get("extra_artwork", []):
                gallery_items.append((Path(ex_art["filename"]).stem.replace("_", " "), ex_art))

            if gallery_items:
                p_lines.extend(["## Artwork Gallery", ""])
                # Render compact 3-column HTML table so GitHub renders thumbnails cleanly
                p_lines.append("<table><tr>")
                for idx_g, (lbl, art_obj) in enumerate(gallery_items):
                    if idx_g > 0 and idx_g % 3 == 0:
                        p_lines.append("</tr><tr>")
                    p_lines.append(
                        f'<td align="center"><a href="{art_obj["url"]}"><img src="{art_obj["url"]}" width="200" alt="{lbl}" /><br/><sub><b>{lbl}</b> ({art_obj["size_human"]})</sub></a></td>'
                    )
                p_lines.append("</tr></table>")
                p_lines.append("")

            _write_lf(alb_dir / "README.md", "\n".join(p_lines))
            _write_lf(alb_dir / "album.json", json.dumps(alb, indent=2, ensure_ascii=False))
            pages_written += 1

        _write_lf(a_dir / "README.md", "\n".join(a_lines))

        # Artist singles/README.md + singles.json
        s_lines = [
            f"# {artist['name']} — Standalone Singles",
            "",
            f"Back to [{artist['name']}](../README.md).",
            "",
            "| Title | FLAC Master (R2) | MP3 (R2) | Artwork (R2) |",
            "| --- | --- | --- | --- |",
        ]
        for sg in singles:
            flac_md = f"[FLAC ({sg['flac']['size_human']})]({sg['flac']['url']})" if sg.get("flac") else "—"
            mp3_md = f"[MP3 ({sg['mp3']['size_human']})]({sg['mp3']['url']})" if sg.get("mp3") else "—"
            art_md = f"[Cover ({sg['artwork']['size_human']})]({sg['artwork']['url']})" if sg.get("artwork") else "—"
            s_lines.append(f"| **{sg['title']}** | {flac_md} | {mp3_md} | {art_md} |")
        _write_lf(singles_dir / "README.md", "\n".join(s_lines))
        _write_lf(singles_dir / "singles.json", json.dumps({"artist": artist["name"], "generated_at": gen_at, "singles": singles}, indent=2, ensure_ascii=False))

        # Artist artwork/README.md + artwork.json
        art_lines = [
            f"# {artist['name']} — Playlist Banners & Standalone Artwork",
            "",
            f"Back to [{artist['name']}](../README.md).",
            "",
            "| Preview | Title | Category | Full-Res Link (R2) |",
            "| :---: | --- | --- | --- |",
        ]
        for ai in artwork_items:
            prev = f'<a href="{ai["url"]}"><img src="{ai["url"]}" width="96" alt="{ai["title"]}" /></a>'
            art_lines.append(f"| {prev} | **{ai['title']}** | `{ai['category']}` | [{ai['filename']} ({ai['size_human']})]({ai['url']}) |")
        _write_lf(art_dir / "README.md", "\n".join(art_lines))
        _write_lf(art_dir / "artwork.json", json.dumps({"artist": artist["name"], "generated_at": gen_at, "artwork": artwork_items}, indent=2, ensure_ascii=False))

        # Artist catalog.json
        artist_catalog_json = {
            "generated_at": gen_at,
            "r2_bucket": bucket,
            "r2_public_base_url": base_url,
            "artist": {
                "slug": a_slug,
                "name": artist["name"],
                "soundcloud_url": artist.get("soundcloud_url", ""),
                "genres": artist.get("genres", ""),
            },
            "albums": albums,
            "singles": singles,
            "artwork": artwork_items,
        }
        _write_lf(a_dir / "catalog.json", json.dumps(artist_catalog_json, indent=2, ensure_ascii=False))

    _write_lf(artists_dir / "README.md", "\n".join(master_lines))
    _write_lf(artists_dir / "catalog.json", json.dumps(master_index, indent=2, ensure_ascii=False))
    return {"artists": len(catalog["artists"]), "album_pages": pages_written}


_SECRET_PATTERNS = (
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bVENICE_API_KEY\s*=\s*\S+"),
    re.compile(r"\bR2_SECRET_ACCESS_KEY\s*=\s*\S+"),
    re.compile(r"\bCLOUDFLARE_API_TOKEN\s*=\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def _assert_no_secrets(files_map: Dict[str, bytes]) -> None:
    for rel_path, raw in files_map.items():
        text = raw.decode("utf-8", errors="ignore")
        for pat in _SECRET_PATTERNS:
            if pat.search(text):
                raise RuntimeError(f"Secret-shield abort: suspicious secret pattern found in {rel_path}")


def _git_blob_sha(raw: bytes) -> str:
    hdr = f"blob {len(raw)}\0".encode("ascii")
    return hashlib.sha1(hdr + raw).hexdigest()


def _github_api(method: str, endpoint: str, token: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    url = f"{GITHUB_API}{endpoint}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Hermes-Music-CatalogSync/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else {}


def _is_timestamp_only_file(rel_path: str) -> bool:
    """Files that contain a generated_at / Last synced timestamp even when catalog content is unchanged."""
    name = Path(rel_path).name
    if rel_path in ("artists/README.md", "artists/catalog.json"):
        return True
    if name in ("catalog.json", "singles.json", "artwork.json"):
        return True
    return False


def push_catalog_to_github(
    catalog: Dict[str, Any],
    repo_slug: str = DEFAULT_GITHUB_REPO,
    branch: str = "main",
    commit_message: Optional[str] = None,
    dry_run: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
    """
    Atomically push changed `artists/` Markdown & JSON pages directly to GitHub via Git Data API.
    Works from inside `sp2` (no local `.git` clone required) using GH_TOKEN / GITHUB_TOKEN.
    Skips committing when zero semantic catalog changes exist relative to `origin/<branch>`.
    """
    token = get_github_token()
    if not token:
        msg = "No GH_TOKEN / GITHUB_TOKEN available — skipping GitHub catalog push."
        print(f"[gh-sync] WARNING: {msg}", file=sys.stderr)
        return {"status": "skipped_no_token", "files_updated": 0, "message": msg}

    tmp_root = Path(tempfile.mkdtemp(prefix="r2_gh_push_"))
    try:
        generate_repo_catalog(catalog, repo_root=tmp_root)
        generated_files: Dict[str, bytes] = {}
        art_root = tmp_root / "artists"
        for fp in sorted(art_root.rglob("*")):
            if fp.is_file():
                rel = fp.relative_to(tmp_root).as_posix()
                generated_files[rel] = fp.read_bytes()

        _assert_no_secrets(generated_files)

        ref_data = _github_api("GET", f"/repos/{repo_slug}/git/ref/heads/{branch}", token)
        head_sha = ref_data["object"]["sha"]
        commit_data = _github_api("GET", f"/repos/{repo_slug}/git/commits/{head_sha}", token)
        base_tree_sha = commit_data["tree"]["sha"]
        tree_data = _github_api("GET", f"/repos/{repo_slug}/git/trees/{base_tree_sha}?recursive=1", token)

        remote_shas: Dict[str, str] = {}
        for entry in tree_data.get("tree", []):
            p = entry.get("path", "")
            if entry.get("type") == "blob" and p.startswith("artists/"):
                remote_shas[p] = entry.get("sha", "")

        changed_paths: List[str] = []
        semantic_changes: List[str] = []
        for rel, raw in sorted(generated_files.items()):
            local_sha = _git_blob_sha(raw)
            if remote_shas.get(rel) != local_sha:
                changed_paths.append(rel)
                if not _is_timestamp_only_file(rel):
                    semantic_changes.append(rel)

        # Also detect newly added or removed artist/album paths even if only index files
        new_paths = [p for p in generated_files if p not in remote_shas]
        if new_paths:
            semantic_changes.extend(p for p in new_paths if p not in semantic_changes)

        if not force and not semantic_changes:
            print(f"[gh-sync] GitHub '{repo_slug}@{branch}' artists/ catalog is already up to date ({len(generated_files)} files checked).")
            return {"status": "up_to_date", "files_checked": len(generated_files), "files_updated": 0, "head_sha": head_sha}

        if dry_run:
            print(f"[gh-sync] Dry-run: would push {len(changed_paths)} file(s) ({len(semantic_changes)} semantic) to {repo_slug}@{branch}.")
            return {
                "status": "dry_run",
                "files_checked": len(generated_files),
                "files_updated": len(changed_paths),
                "semantic_changes": semantic_changes[:20],
            }

        tree_entries = []
        for rel in changed_paths:
            raw = generated_files[rel]
            blob_resp = _github_api(
                "POST",
                f"/repos/{repo_slug}/git/blobs",
                token,
                {"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"},
            )
            tree_entries.append({
                "path": rel,
                "mode": "100644",
                "type": "blob",
                "sha": blob_resp["sha"],
            })

        new_tree = _github_api(
            "POST",
            f"/repos/{repo_slug}/git/trees",
            token,
            {"base_tree": base_tree_sha, "tree": tree_entries},
        )
        msg = commit_message or f"Auto-sync music catalog (artists/ + R2 links): {len(changed_paths)} file(s) updated"
        new_commit = _github_api(
            "POST",
            f"/repos/{repo_slug}/git/commits",
            token,
            {"message": msg, "tree": new_tree["sha"], "parents": [head_sha]},
        )
        _github_api(
            "PATCH",
            f"/repos/{repo_slug}/git/refs/heads/{branch}",
            token,
            {"sha": new_commit["sha"], "force": False},
        )
        new_sha = new_commit["sha"]
        print(f"[gh-sync] Pushed atomic commit {new_sha[:7]} to {repo_slug}@{branch} ({len(changed_paths)} files updated).")
        return {
            "status": "pushed",
            "repo": repo_slug,
            "branch": branch,
            "commit_sha": new_sha,
            "files_updated": len(changed_paths),
            "url": f"https://github.com/{repo_slug}/commit/{new_sha}",
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Multi-artist catalog indexer & Cloudflare R2 media publisher")
    parser.add_argument("--music-root", default=None, help="Path to music root (default: D:\\music or /opt/data/music)")
    parser.add_argument("--config", default=None, help="Path to r2_catalog.json")
    parser.add_argument("--base-url", default=None, help="Override R2 public base URL")
    parser.add_argument("--bucket", default=None, help="Override R2 bucket name")
    parser.add_argument("--album", default=None, help="Optional single album slug to upload incrementally")
    parser.add_argument("--upload", action="store_true", help="Upload new/changed assets to Cloudflare R2")
    parser.add_argument("--backend", default=None, choices=["s3", "cf-api", "wrangler"], help="Force R2 upload backend")
    parser.add_argument("--push-github", action="store_true", help="Atomically push updated artists/ catalog to GitHub via Git Data API")
    parser.add_argument("--repo", default=DEFAULT_GITHUB_REPO, help="Target GitHub repo slug (default: maximusmaximus/Mcmusic)")
    parser.add_argument("--branch", default="main", help="Target GitHub branch (default: main)")
    parser.add_argument("--commit-message", default=None, help="Custom commit message for --push-github")
    parser.add_argument("--auto", action="store_true", help="End-to-end post-release mode: upload to R2 + update local artists/ (if git checkout) + push to GitHub")
    parser.add_argument("--check-auth", action="store_true", help="Check available R2 & GitHub auth backends without modifying anything")
    parser.add_argument("--force", action="store_true", help="Force re-upload / force GitHub commit")
    parser.add_argument("--workers", type=int, default=6, help="Parallel R2 upload workers (default: 6)")
    parser.add_argument("--dry-run", action="store_true", help="Discover and print inventory without writing or uploading")
    parser.add_argument("--no-generate", action="store_true", help="Skip regenerating local artists/ Markdown & JSON files")
    args = parser.parse_args()

    if args.check_auth:
        info = {
            "r2_backend": detect_r2_backend(args.backend),
            "r2_account_id_set": bool(_get_r2_account_id()),
            "r2_s3_keys_set": bool(os.environ.get("R2_ACCESS_KEY_ID") and os.environ.get("R2_SECRET_ACCESS_KEY")),
            "cf_api_token_set": bool(os.environ.get("CLOUDFLARE_API_TOKEN")),
            "wrangler_available": find_wrangler_command() is not None,
            "github_token_available": bool(get_github_token()),
            "music_root": str(resolve_music_root(args.music_root)),
        }
        print(json.dumps(info, indent=2))
        return

    music_root = resolve_music_root(args.music_root)
    cfg = load_r2_config(args.config)
    if args.base_url:
        cfg["public_base_url"] = args.base_url.rstrip("/")
    if args.bucket:
        cfg["bucket"] = args.bucket

    catalog = discover_catalog(music_root, cfg)
    for a_slug, artist in catalog["artists"].items():
        tot_tr = sum(len(a["tracks"]) for a in artist["albums"])
        print(
            f"[catalog] Artist '{artist['name']}' ({a_slug}): "
            f"{len(artist['albums'])} albums, {tot_tr} album tracks, "
            f"{len(artist['singles'])} singles, {len(artist['artwork'])} standalone artwork"
        )
    print(f"[catalog] Total deduplicated R2 payload: {catalog['total_files']} files ({catalog['total_size_human']})")

    if args.dry_run:
        for a_slug, artist in catalog["artists"].items():
            for alb in artist["albums"]:
                fl = sum(1 for t in alb["tracks"] if t["flac"])
                mp = sum(1 for t in alb["tracks"] if t["mp3"])
                tc = sum(1 for t in alb["tracks"] if t["artwork"])
                ac = "Y" if alb["album_cover"] else "N"
                print(f"  [{a_slug}] {alb['slug']:26s} | tracks={len(alb['tracks']):2d} (flac={fl:2d} mp3={mp:2d} tcov={tc:2d}) | alb_cov={ac} | extra_art={len(alb['extra_artwork']):2d} | {alb['status']}")
        if args.push_github:
            push_catalog_to_github(catalog, repo_slug=args.repo, branch=args.branch, commit_message=args.commit_message, dry_run=True, force=args.force)
        return

    do_upload = bool(args.upload or args.auto)
    do_push = bool(args.push_github or args.auto)
    do_local_gen = (not args.no_generate) and (not args.auto or (REPO_ROOT / ".git").exists())

    # Fail-closed guard: NEVER wipe repo artists/ or push empty catalog if music_root is missing/unmounted
    if (not music_root.is_dir()) or catalog["total_files"] == 0:
        msg = f"[catalog] Guard abort: music_root '{music_root}' missing or contains 0 catalog files — refusing to overwrite artists/ or push."
        print(msg, file=sys.stderr)
        if args.auto:
            return
        sys.exit(1)

    r2_res = None
    if do_upload:
        r2_res = upload_to_r2(
            catalog,
            music_root,
            workers=args.workers,
            album_filter=args.album,
            force=args.force,
            backend_override=args.backend,
        )
        if r2_res["failed"] > 0:
            print(f"[r2-sync] WARNING: {r2_res['failed']} upload(s) failed.", file=sys.stderr)
            if not args.auto:
                sys.exit(1)

    if do_local_gen:
        gen_res = generate_repo_catalog(catalog, REPO_ROOT)
        print(f"[catalog] Generated repo catalog under {REPO_ROOT / 'artists'}: {gen_res}")

    if do_push:
        # In --auto mode, only push to GitHub if R2 didn't fail uploads
        if r2_res and r2_res.get("failed", 0) > 0:
            print("[gh-sync] Skipping GitHub push because R2 upload reported failures.", file=sys.stderr)
        else:
            gh_res = push_catalog_to_github(
                catalog,
                repo_slug=args.repo,
                branch=args.branch,
                commit_message=args.commit_message or (f"Catalog sync: {args.album} (R2 + GitHub)" if args.album else None),
                dry_run=False,
                force=args.force,
            )
            print(json.dumps({"r2": r2_res, "github": gh_res}))


if __name__ == "__main__":
    main()
