#!/usr/bin/env python3
"""
Overlay a Unicode-styled song or album title onto a cover art image with:
  1. Stacked 1-word-per-line layout where EACH word is independently scaled up to fill
     ~94% of canvas width (allowing up to 5% into/on the edges while staying dead-centered).
  2. Opposite-of-Smallest-Colors 3-Stop Gradient Range (`extract_smallest_color_opposite_hues`)
     + Cross-Album Rotating Key Color (`.album_key_color_history.json`) + Album-Cohesive
     3-Stop Family (`--album` / `--album-anchor` / `.cover_palettes.json`) so every cover's
     gradient range is always anchored on the complementary (`+180°` opposite) hues of the
     smallest colors represented in the background image while consecutive albums rotate `>= 55°`.
  3. Scene-integrated Multiply blend on the colored text fill based on the underlying image
     pixels directly below each letter, combined with a smooth `10%` to `35%` gradient fade
     (`opacity` sweeping smoothly from `0.90` down to `0.65`) so the typography sits fitted
     inside the scene, plus controlled centered geometric warp (`<= 5%`) and WCAG `Y >= 0.45`.

Usage:
    python3 overlay-title.py --image <bg_image> --title "<TITLE>" [--color <hex>] [--auto-color]
                             [--album-anchor <album_bg_image>] [--opacity 0.78] [--fade-min 0.10]
                             [--fade-max 0.35] [--multiply-strength 0.84] [--warp 0.04]
                             [--edge-ratio 0.94] [--history-file <json>] [--output <path>]
                             [--no-glow] [--no-shadow] [--no-multiply] [--top] [--bottom]
                             [--stacked] [--single-line] [--album] [--spacing <px>]
"""

import argparse
import colorsys
import hashlib
import json
import math
import os
import shutil
import sys
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont

# Validated font paths with complete native Unicode glyph coverage (31/31 chars)
FONT_CANDIDATES = [
    "/opt/data/.fonts/SegoeUI-Black.ttf",
    "/opt/data/.fonts/SegoeUI-Bold.ttf",
    "/opt/data/.fonts/Calibri-Bold.ttf",
    "/opt/data/.fonts/Arial-Bold.ttf",
    "C:/Windows/Fonts/seguibl.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/calibrib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "D:/hermes-music/data/.fonts/SegoeUI-Black.ttf",
    "D:/hermes-music/data/.fonts/SegoeUI-Bold.ttf",
    "D:/hermes-music/data/.fonts/Calibri-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]

CMY_NEON_PALETTE = {
    "electric_cyan": "#00F0FF",
    "neon_cyan": "#00FFFF",
    "deep_cyan": "#00E5FF",
    "cyan_mint": "#00FFA3",
    "ice_blue": "#5CE6FF",
    "hyper_magenta": "#FF2E9F",
    "laser_magenta": "#FF4DFF",
    "neon_fuchsia": "#FF3DF0",
    "electric_violet": "#DF73FF",
    "hot_pink": "#FF4FA3",
    "crimson_magenta": "#FF477E",
    "acid_yellow": "#FAFF00",
    "electric_volt": "#FFE600",
    "neon_yellow": "#FFFF00",
    "cyber_gold": "#FFD700",
    "solar_amber": "#FFB700",
    "neon_lime": "#39FF14",
    "radioactive_green": "#00FF66",
    "blaze_orange": "#FF7A1A",
}

MIN_NEON_RELATIVE_LUMINANCE = 0.45
ARTWORK_COVERS_DIR = "/opt/data/music/artwork/covers"
DEFAULT_TARGET_WIDTH_RATIO = 0.94  # Each word fills ~94% of screen width (enters outer 5% edge zone while centered)
MAX_EDGE_ALLOW_RATIO = 0.05        # Allow warped text up to 5% on/into edges while overall text stays centered
DEFAULT_FADE_MIN = 0.10            # Gradient fade starts at >= 10% transparent (90% opaque at strongest face)
DEFAULT_FADE_MAX = 0.35            # Gradient fade reaches 35% transparent (65% opaque melting into background)
MIN_FADE_TRANSPARENCY = 0.10       # Enforced floor: text fade is always at least 10% transparent
MAX_FADE_TRANSPARENCY = 0.35       # Enforced ceiling: text fade sweeps up to 35% transparent (never invisible)
DEFAULT_BASE_OPACITY = 0.78        # Midpoint of 10%-35% transparency fade (22% avg transparency)
MAX_TEXT_TRANSPARENCY = MAX_FADE_TRANSPARENCY
MIN_TEXT_OPACITY = 1.0 - MAX_FADE_TRANSPARENCY  # 0.65 floor (35% transparent)
MAX_TEXT_OPACITY = 1.0 - MIN_FADE_TRANSPARENCY  # 0.90 ceiling (10% transparent)
DEFAULT_MULTIPLY_STRENGTH = 0.84   # Strong pixel-by-pixel Multiply blend with underlying image texture/lighting
DEFAULT_WARP_RATIO = 0.04          # Controlled centered geometric warp (default 4%, hard ceiling <= 5%)
MAX_WARP_RATIO = 0.05              # Strictly <= 5% warp distortion
MIN_CROSS_ALBUM_KEY_HUE_DELTA = 55.0   # Consecutive albums MUST rotate key color by >= 55°
MIN_RECENT_ALBUM_KEY_HUE_DELTA = 38.0  # Avoid repeating any of the last 4 albums' key hues within 38°

# 10 high-contrast luminous neon key-color hubs spanning 360° (all WCAG Y >= 0.45 safe)
ALBUM_KEY_HUE_WHEEL = [
    186.0,  # Electric Cyan
    322.0,  # Hyper Magenta
    56.0,   # Acid Volt Yellow
    134.0,  # Radioactive Lime
    28.0,   # Solar Blaze Orange
    286.0,  # Electric Violet
    162.0,  # Cyber Mint
    348.0,  # Neon Crimson-Rose
    204.0,  # Ice Glacier Blue
    44.0,   # Cyber Gold
]

UNICODE_MAP = {
    'A': '\u0394', 'B': '\u0e3f', 'C': '\u03fe', 'D': '\u0110', 'E': '\u0246',
    'F': '\u20a3', 'G': '\u01e4', 'H': '\u2c67', 'I': '\u0142', 'K': '\u049e',
    'L': '\u2c60', 'M': '\u04cd', 'N': '\u20a6', 'O': '\u00d8', 'P': '\u01a4',
    'Q': '\u024b', 'R': '\u01a6', 'S': '\u20a4', 'T': '\u2020', 'U': '\u0244',
    'V': '\u2c74', 'W': '\u20a9', 'X': '\u04fc', 'Y': '\u024e', 'Z': '\u007a',
}
ALWAYS_REPLACE = set('OARDLWIBET')
SOMETIMES_REPLACE = set('CNGHSFKMPUVXYQZ')


def _stylize_if_ascii(title):
    """Automatically apply VØIDRIDE Unicode glyph stylization if input is plain ASCII."""
    if any(ord(c) > 127 for c in title):
        return title
    res = []
    sec_count = {}
    for ch in title.upper():
        if ch in ALWAYS_REPLACE and ch in UNICODE_MAP:
            res.append(UNICODE_MAP[ch])
        elif ch in SOMETIMES_REPLACE and ch in UNICODE_MAP:
            cnt = sec_count.get(ch, 0)
            sec_count[ch] = cnt + 1
            res.append(UNICODE_MAP[ch] if cnt % 2 == 0 else ch)
        else:
            res.append(ch)
    return "".join(res)


def get_best_font_path():
    """Find the best existing font path with complete Unicode coverage."""
    for f in FONT_CANDIDATES:
        if os.path.exists(f):
            return f
    return None


def _hue_dist(h1, h2):
    """Shortest angular distance between two hues in degrees (0..180)."""
    d = abs(h1 - h2) % 360.0
    return 360.0 - d if d > 180.0 else d


def _hsv_to_rgb_tuple(h_deg, s, v):
    rf, gf, bf = colorsys.hsv_to_rgb((h_deg % 360.0) / 360.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (int(round(rf * 255)), int(round(gf * 255)), int(round(bf * 255)))


def _rgb_to_hex(rgb):
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _srgb_channel_to_linear(channel_255):
    v = max(0.0, min(1.0, channel_255 / 255.0))
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb):
    """WCAG 2.1 linear relative luminance in [0.0, 1.0]."""
    return (
        0.2126 * _srgb_channel_to_linear(rgb[0])
        + 0.7152 * _srgb_channel_to_linear(rgb[1])
        + 0.0722 * _srgb_channel_to_linear(rgb[2])
    )


def ensure_luminous_neon_rgb(h_deg, s=0.92, v=1.0, min_luminance=MIN_NEON_RELATIVE_LUMINANCE):
    """
    Convert HSV hue into an unmistakable, high-contrast neon RGB color guaranteed to satisfy
    `relative_luminance(rgb) >= min_luminance`.

    Pure indigo/deep-blue hues (~220°-265°) have WCAG luminance as low as 0.08-0.14 even at
    V=1.0, making text nearly invisible against dark VØIDRIDE cover backgrounds. This helper
    gently steers deep indigo out of the perceptual dead-zone (toward electric ice-blue or
    luminous neon violet) and blends white-hot core energy (lowering S while keeping V=1.0)
    until the luminance floor is met.
    """
    hue = h_deg % 360.0
    val = max(0.96, min(1.0, v))
    sat = max(0.0, min(1.0, s))

    base_rgb = _hsv_to_rgb_tuple(hue, sat, val)
    if relative_luminance(base_rgb) >= min_luminance:
        return base_rgb

    # Nudge pure ultramarine/indigo dead-zone (222°..266°) gently toward ice-cyan or electric orchid
    adjusted_hue = hue
    if 222.0 <= hue <= 246.0:
        adjusted_hue = 206.0 + (hue - 222.0) * 0.45
    elif 246.0 < hue <= 268.0:
        adjusted_hue = 276.0 + (hue - 246.0) * 0.45

    cand_rgb = _hsv_to_rgb_tuple(adjusted_hue, sat, val)
    if relative_luminance(cand_rgb) >= min_luminance:
        return cand_rgb

    # Binary search on saturation in [0.15, sat] to mix white-hot neon luminance while keeping hue identity
    lo, hi = 0.12, sat
    best_rgb = _hsv_to_rgb_tuple(adjusted_hue, lo, 1.0)
    for _ in range(18):
        mid = (lo + hi) / 2.0
        rgb_mid = _hsv_to_rgb_tuple(adjusted_hue, mid, 1.0)
        if relative_luminance(rgb_mid) >= min_luminance:
            best_rgb = rgb_mid
            lo = mid  # Prefer maximum saturation that still meets the luminance floor
        else:
            hi = mid
    return best_rgb


def ensure_luminous_hex_stops(color_hex, min_luminance=MIN_NEON_RELATIVE_LUMINANCE):
    """Build a 3-stop luminous neon gradient from an explicit hex/named color while enforcing luminance floor."""
    if color_hex in CMY_NEON_PALETTE:
        color_hex = CMY_NEON_PALETTE[color_hex]
    c_hex = color_hex.lstrip("#")
    c_raw = tuple(int(c_hex[i:i + 2], 16) for i in (0, 2, 4))
    h1, s1, _ = colorsys.rgb_to_hsv(c_raw[0] / 255.0, c_raw[1] / 255.0, c_raw[2] / 255.0)
    base_deg = h1 * 360.0
    s_use = max(0.75, s1)
    return [
        ensure_luminous_neon_rgb(base_deg, s_use, 1.0, min_luminance=min_luminance),
        ensure_luminous_neon_rgb((base_deg + 26.0) % 360.0, max(0.72, s_use - 0.04), 1.0, min_luminance=min_luminance),
        ensure_luminous_neon_rgb((base_deg + 52.0) % 360.0, max(0.68, s_use - 0.08), 1.0, min_luminance=min_luminance),
    ]


def _compute_chromatic_hue_profile(image_path, top=False, bottom=True):
    """Return smoothed 36-bin (10°/bin) chromatic weight histogram for an image."""
    num_bins = 36
    bin_weights = [0.0] * num_bins
    img = Image.open(image_path).convert("RGB")
    resample = Image.Resampling.BOX if hasattr(Image, "Resampling") else Image.BOX
    thumb = img.resize((128, 128), resample)
    w, h = thumb.size

    if top:
        zone_min_y, zone_max_y = 0, int(h * 0.45)
    elif bottom:
        zone_min_y, zone_max_y = int(h * 0.50), h
    else:
        zone_min_y, zone_max_y = int(h * 0.25), int(h * 0.75)

    for y in range(h):
        zone_mult = 1.6 if (zone_min_y <= y <= zone_max_y) else 1.0
        for x in range(w):
            r, g, b = thumb.getpixel((x, y))
            h_val, s_val, v_val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            if v_val > 0.10 and s_val > 0.14:
                weight = (s_val ** 1.3) * (v_val ** 1.1) * zone_mult
                bin_idx = int((h_val * 360.0) // 10.0) % num_bins
                bin_weights[bin_idx] += weight

    smoothed = [0.0] * num_bins
    kernel = [(0, 0.40), (-1, 0.22), (1, 0.22), (-2, 0.08), (2, 0.08)]
    for i in range(num_bins):
        acc = 0.0
        for offset, kw in kernel:
            acc += bin_weights[(i + offset) % num_bins] * kw
        smoothed[i] = acc
    return smoothed


def extract_smallest_color_opposite_hues(image_path):
    """
    Analyze the chromatic hue distribution of `image_path` to identify the SMALLEST colors
    genuinely represented in the image (least-represented non-zero chromatic hue buckets),
    then invert each by +180° (exact hue-wheel opposite) to drive the title gradient range.

    Returns dict:
        {
            "smallest_source_hues": [float, ...],  # ascending by representation (smallest first)
            "opposite_hues": [float, ...],         # exact +180° opposite of each smallest color
            "dominant_hue": float,
            "is_monochrome": bool,
        }
    """
    num_bins = 36
    img = Image.open(image_path).convert("RGB")
    resample = Image.Resampling.BOX if hasattr(Image, "Resampling") else Image.BOX
    thumb = img.resize((128, 128), resample)
    w, h = thumb.size

    def _collect(s_thresh, v_thresh):
        counts = [0] * num_bins
        weights = [0.0] * num_bins
        for y in range(h):
            for x in range(w):
                r, g, b = thumb.getpixel((x, y))
                hv, sv, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                if vv > v_thresh and sv > s_thresh:
                    idx = int((hv * 360.0) // 10.0) % num_bins
                    counts[idx] += 1
                    weights[idx] += (sv ** 1.25) * (vv ** 1.05)
        return counts, weights

    bin_counts, bin_weights = _collect(0.14, 0.10)
    total_chroma = sum(bin_counts)
    if total_chroma < 24:
        bin_counts, bin_weights = _collect(0.06, 0.08)
        total_chroma = sum(bin_counts)

    if total_chroma < 8:
        # Pure monochrome image -> subtle opposite cool-warm spectral fallback
        return {
            "smallest_source_hues": [30.0, 110.0, 190.0],
            "opposite_hues": [210.0, 290.0, 10.0],
            "dominant_hue": 0.0,
            "is_monochrome": True,
        }

    nonzero_bins = [i for i in range(num_bins) if bin_counts[i] > 0]
    dom_idx = max(nonzero_bins, key=lambda i: (bin_weights[i], bin_counts[i]))
    dominant_hue = round((dom_idx * 10.0 + 5.0) % 360.0, 1)

    # Filter out 1-pixel JPEG noise ONLY when >= 3 genuinely represented bins meet the 0.12% floor
    min_rep_px = max(2, int(total_chroma * 0.0012))
    rep_bins = [i for i in nonzero_bins if bin_counts[i] >= min_rep_px]
    if len(rep_bins) < 3:
        rep_bins = list(nonzero_bins)

    # Exclude overwhelmingly dominant majority color (> 50% of chromatic pixels) when smaller colors exist
    minority_bins = [i for i in rep_bins if (bin_counts[i] / float(total_chroma)) <= 0.50]
    if len(minority_bins) >= 2:
        working_bins = minority_bins
    else:
        working_bins = rep_bins

    # Strictly sort ASCENDING by pixel count then chromatic weight -> smallest represented colors FIRST!
    working_bins.sort(key=lambda i: (bin_counts[i], bin_weights[i]))

    # Keep up to the smallest 8 distinct represented bins (or all if fewer)
    smallest_source_hues = []
    for idx in working_bins:
        cand_h = round((idx * 10.0 + 5.0) % 360.0, 1)
        if all(_hue_dist(cand_h, existing) >= 10.0 for existing in smallest_source_hues):
            smallest_source_hues.append(cand_h)
        if len(smallest_source_hues) >= 8:
            break

    opposite_hues = [round((sh + 180.0) % 360.0, 1) for sh in smallest_source_hues]
    return {
        "smallest_source_hues": smallest_source_hues,
        "opposite_hues": opposite_hues,
        "dominant_hue": dominant_hue,
        "is_monochrome": False,
    }


def _arc_midpoint_hue(h1, h3):
    """Return the hue exactly halfway along the shorter angular arc from h1 to h3."""
    diff = ((h3 - h1 + 540.0) % 360.0) - 180.0
    return round((h1 + diff * 0.5) % 360.0, 1)


def _build_opposite_3_stop_range(h_key, opposite_pool):
    """
    Build a smooth, luminous 3-stop gradient `[h1, h2, h3]` anchored on `h_key` and spanning
    the opposite-of-smallest-colors pool (`opposite_pool`), keeping every stop WCAG Y >= 0.45
    and avoiding muddy 180° grey midpoints.
    """
    h1 = _rgb_to_hue_deg(ensure_luminous_neon_rgb(h_key, 0.94, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))

    # Pick end stop `h3` from other opposite-of-smallest-colors in the image (32°..135° cohesive sweep)
    h3 = None
    for cand in (opposite_pool or []):
        eff_c = _rgb_to_hue_deg(ensure_luminous_neon_rgb(cand, 0.90, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))
        dist = _hue_dist(h1, eff_c)
        if 32.0 <= dist <= 135.0:
            h3 = eff_c
            break

    if h3 is None:
        # Image only had 1 narrow chromatic cluster -> sweep smoothly around h1 (still anchored on its opposite!)
        fallback_3 = _build_luminous_3_stop_hues(h1)
        return fallback_3

    # Pick middle stop `h2`: prefer another opposite-of-smallest-color lying on the shorter arc between h1 and h3
    diff_13 = ((h3 - h1 + 540.0) % 360.0) - 180.0
    h2 = None
    best_mid_err = 999.0
    for cand in (opposite_pool or []):
        eff_c = _rgb_to_hue_deg(ensure_luminous_neon_rgb(cand, 0.90, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))
        if _hue_dist(eff_c, h1) < 16.0 or _hue_dist(eff_c, h3) < 16.0:
            continue
        diff_1c = ((eff_c - h1 + 540.0) % 360.0) - 180.0
        if diff_13 * diff_1c > 0 and abs(diff_1c) < abs(diff_13):
            frac = abs(diff_1c) / max(1.0, abs(diff_13))
            err = abs(frac - 0.5)
            if err < best_mid_err:
                best_mid_err = err
                h2 = eff_c

    if h2 is None:
        mid_raw = _arc_midpoint_hue(h1, h3)
        h2 = _rgb_to_hue_deg(ensure_luminous_neon_rgb(mid_raw, 0.90, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))

    return [h1, h2, h3]


def extract_album_neon_family(anchor_image_path):
    """
    Derive a cohesive 3-hue Album Signature Gradient Family `[h1, h2, h3]` directly from the
    OPPOSITE (+180°) of the smallest colors represented in `anchor_image_path`.
    """
    opp_info = extract_smallest_color_opposite_hues(anchor_image_path)
    opp_hues = opp_info["opposite_hues"]
    if not opp_hues:
        return [188.0, 286.0, 156.0]
    return _build_opposite_3_stop_range(opp_hues[0], opp_hues[1:])


def _discover_album_anchor_path(image_path, output_path=None, explicit_anchor=None):
    if explicit_anchor and os.path.exists(explicit_anchor):
        return explicit_anchor
    for base_p in [output_path, image_path]:
        if not base_p:
            continue
        d = os.path.dirname(os.path.abspath(base_p))
        for cand_name in ("album_cover_bg.png", "album_cover_bg.jpg", "album_cover.png", "album_cover.jpg"):
            cand = os.path.join(d, cand_name)
            if os.path.exists(cand):
                return cand
    return None


def _rgb_to_hue_deg(rgb):
    h_val, _, _ = colorsys.rgb_to_hsv(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    return round((h_val * 360.0) % 360.0, 1)


def _resolve_album_key_history_path(target_dir, explicit_history_path=None):
    """Resolve persistent cross-album key-color history JSON without letting temp/unit tests pollute prod."""
    if explicit_history_path:
        return explicit_history_path
    env_hist = os.environ.get("COVER_KEY_COLOR_HISTORY_PATH", "").strip()
    if env_hist:
        return env_hist
    abs_target = os.path.abspath(target_dir).replace("\\", "/")
    if abs_target.startswith("/opt/data/music") and os.path.isdir("/opt/data/music"):
        art_dir = "/opt/data/music/artwork"
        try:
            os.makedirs(art_dir, exist_ok=True)
        except Exception:
            pass
        return os.path.join(art_dir, ".album_key_color_history.json")
    low_target = abs_target.lower()
    if (low_target.startswith("d:/music") or low_target.startswith("d:/sp2/data/music")) and os.path.isdir("D:/music"):
        art_dir = "D:/music/artwork"
        try:
            os.makedirs(art_dir, exist_ok=True)
        except Exception:
            pass
        return os.path.join(art_dir, ".album_key_color_history.json")
    parent_dir = os.path.dirname(os.path.abspath(target_dir))
    return os.path.join(parent_dir or os.path.abspath(target_dir), ".album_key_color_history.json")


def _load_album_key_history(history_path):
    if not history_path or not os.path.exists(history_path):
        return []
    try:
        with open(history_path, "r", encoding="utf-8") as rf:
            data = json.load(rf)
        if isinstance(data, dict) and isinstance(data.get("albums"), list):
            return list(data["albums"])
        if isinstance(data, list):
            return list(data)
    except Exception:
        pass
    return []


def _save_album_key_history(history_path, entries):
    if not history_path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(history_path)), exist_ok=True)
        payload = {"albums": list(entries[-40:])}
        with open(history_path, "w", encoding="utf-8") as wf:
            json.dump(payload, wf, indent=2)
    except Exception:
        pass


def _build_luminous_3_stop_hues(h_key):
    """Build 3 distinct luminous neon gradient hues anchored at `h_key`, avoiding the dark indigo dead-zone."""
    key_rgb = ensure_luminous_neon_rgb(h_key, 0.94, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE)
    h1 = _rgb_to_hue_deg(key_rgb)

    # Pick sweep direction (+1 or -1) that keeps stops 2 & 3 clear of the indigo dead-zone (222°..268°)
    plus_hits_dead = any(222.0 <= ((h1 + step) % 360.0) <= 268.0 for step in (38.0, 76.0))
    minus_hits_dead = any(222.0 <= ((h1 - step) % 360.0) <= 268.0 for step in (38.0, 76.0))
    if plus_hits_dead and not minus_hits_dead:
        dir_sign = -1.0
    elif minus_hits_dead and not plus_hits_dead:
        dir_sign = 1.0
    else:
        dir_sign = 1.0 if int(round(h1)) % 2 == 0 else -1.0

    raw_h2 = (h1 + dir_sign * 36.0) % 360.0
    raw_h3 = (h1 + dir_sign * 72.0) % 360.0
    h2 = _rgb_to_hue_deg(ensure_luminous_neon_rgb(raw_h2, 0.90, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))
    h3 = _rgb_to_hue_deg(ensure_luminous_neon_rgb(raw_h3, 0.86, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))
    return [h1, h2, h3]


def choose_distinct_album_family(anchor_image_path, album_id="", history_path=None, target_dir=None):
    """
    Choose a fresh 3-hue gradient family anchored ALWAYS on the OPPOSITE (+180°) of the smallest
    colors represented in `anchor_image_path`, while also rotating the album's key color across
    consecutive albums (`>= 55°` from the previous album and `>= 38°` from the last 4 albums
    whenever available).
    """
    resolved_hist = _resolve_album_key_history_path(
        target_dir or os.path.dirname(os.path.abspath(anchor_image_path)),
        explicit_history_path=history_path,
    )
    entries = _load_album_key_history(resolved_hist)
    norm_id = str(album_id or "").strip().lower()
    other_entries = [e for e in entries if str(e.get("album_id") or "").strip().lower() != norm_id] if norm_id else list(entries)

    prev_hue = None
    if other_entries and other_entries[-1].get("key_hue") is not None:
        try:
            prev_hue = float(other_entries[-1]["key_hue"])
        except Exception:
            prev_hue = None

    recent_hues = []
    for ent in other_entries[-4:]:
        if ent.get("key_hue") is not None:
            try:
                recent_hues.append(float(ent["key_hue"]))
            except Exception:
                pass

    opp_info = extract_smallest_color_opposite_hues(anchor_image_path)
    opp_hues = list(opp_info["opposite_hues"])
    h_dom = opp_info["dominant_hue"]

    seed_bytes = hashlib.sha256((norm_id or os.path.basename(anchor_image_path)).encode("utf-8")).digest()
    wheel_rot = seed_bytes[0] % len(ALBUM_KEY_HUE_WHEEL)
    rotated_wheel = ALBUM_KEY_HUE_WHEEL[wheel_rot:] + ALBUM_KEY_HUE_WHEEL[:wheel_rot]

    # Priority 1: Opposites of the smallest colors represented in the image (ordered smallest-first!)
    opp_eff = []
    for rc in opp_hues:
        eff_h = _rgb_to_hue_deg(ensure_luminous_neon_rgb(rc, 0.94, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))
        if all(_hue_dist(eff_h, existing) >= 8.0 for existing in opp_eff):
            opp_eff.append(eff_h)

    # Tier 1 & 2 strictly from image's smallest-color opposites first!
    opp_tier1 = [
        c for c in opp_eff
        if (prev_hue is None or _hue_dist(c, prev_hue) >= MIN_CROSS_ALBUM_KEY_HUE_DELTA)
        and all(_hue_dist(c, rh) >= MIN_RECENT_ALBUM_KEY_HUE_DELTA for rh in recent_hues)
    ]
    opp_tier2 = [
        c for c in opp_eff
        if (prev_hue is None or _hue_dist(c, prev_hue) >= MIN_CROSS_ALBUM_KEY_HUE_DELTA)
    ]

    if opp_tier1:
        chosen_key = opp_tier1[0]  # Smallest represented color's opposite that clears cross-album + recent-4 rotation!
        family_hues = _build_opposite_3_stop_range(chosen_key, opp_eff)
    else:
        # Check fresh rotation hubs clearing both prev_hue (>=55°) and recent 4 albums (>=38°),
        # choosing the candidate closest to the image's smallest-color opposite
        wheel_eff = []
        for rc in rotated_wheel:
            eff_h = _rgb_to_hue_deg(ensure_luminous_neon_rgb(rc, 0.94, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE))
            if all(_hue_dist(eff_h, existing) >= 8.0 for existing in wheel_eff):
                wheel_eff.append(eff_h)
        w_tier1 = [
            c for c in wheel_eff
            if (prev_hue is None or _hue_dist(c, prev_hue) >= MIN_CROSS_ALBUM_KEY_HUE_DELTA)
            and all(_hue_dist(c, rh) >= MIN_RECENT_ALBUM_KEY_HUE_DELTA for rh in recent_hues)
        ]
        w_tier2 = [
            c for c in wheel_eff
            if (prev_hue is None or _hue_dist(c, prev_hue) >= MIN_CROSS_ALBUM_KEY_HUE_DELTA)
        ]
        pool = w_tier1 or opp_tier2 or w_tier2 or opp_eff or wheel_eff
        anchor_opp = opp_eff[0] if opp_eff else (h_dom + 180.0) % 360.0
        chosen_key = min(pool, key=lambda c: _hue_dist(c, anchor_opp))
        family_hues = _build_opposite_3_stop_range(chosen_key, opp_eff)

    updated_entries = list(other_entries)
    updated_entries.append({
        "album_id": norm_id or os.path.basename(os.path.abspath(target_dir or os.path.dirname(anchor_image_path))).lower(),
        "key_hue": family_hues[0],
        "family_hues": family_hues,
        "smallest_source_hues": opp_info["smallest_source_hues"][:5],
        "opposite_source_hues": opp_info["opposite_hues"][:5],
        "key_hex": _rgb_to_hex(ensure_luminous_neon_rgb(family_hues[0], 0.94, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE)),
    })
    _save_album_key_history(resolved_hist, updated_entries)
    return family_hues


def detect_least_used_gradient_colors(
    image_path,
    title="",
    output_path=None,
    top=False,
    bottom=True,
    album_anchor=None,
    is_album=False,
    history_path=None,
):
    """
    Selects a luminous, high-contrast 3-stop neon gradient (`WCAG Y >= 0.45` on every stop).

    - On every new album (`--album`), rotates the album's key color against `.album_key_color_history.json`
      (`>= 55°` from the previous album, avoiding repeating the last 4 albums) and locks all 3 gradient stops
      into `_album_family["anchor_hues"]` in `.cover_palettes.json`.
    - On track covers (`--album-anchor` or `.cover_palettes.json`), stays cohesive to that album's 3-stop
      signature neon family with subtle harmonic sweep variation (`<= 16°` drift).
    """
    try:
        target_dir = os.path.dirname(os.path.abspath(output_path or image_path))
        registry_path = os.path.join(target_dir, ".cover_palettes.json")
        cover_key = os.path.splitext(os.path.basename(output_path or image_path))[0].lower()
        if cover_key.endswith("_cover"):
            cover_key = cover_key[:-6]

        is_album_cover = bool(is_album or cover_key in ("album", "album_cover"))

        registry = {}
        if os.path.exists(registry_path):
            try:
                with open(registry_path, "r", encoding="utf-8") as rf:
                    registry = json.load(rf)
            except Exception:
                registry = {}

        anchor_path = _discover_album_anchor_path(image_path, output_path=output_path, explicit_anchor=album_anchor)
        family_hues = None

        if isinstance(registry.get("_album_family"), dict):
            stored = registry["_album_family"].get("anchor_hues")
            if isinstance(stored, list) and len(stored) >= 3 and not is_album_cover:
                family_hues = [float(x) for x in stored[:3]]

        if family_hues is None and (is_album_cover or anchor_path):
            src_for_family = anchor_path if (anchor_path and not is_album_cover) else image_path
            album_id = f"{os.path.basename(target_dir).lower()}::{str(title or '').strip().upper()}"
            family_hues = choose_distinct_album_family(
                src_for_family,
                album_id=album_id,
                history_path=history_path,
                target_dir=target_dir,
            )
            registry["_album_family"] = {
                "anchor_hues": family_hues,
                "key_hue": family_hues[0],
                "album_id": album_id,
                "source": os.path.basename(src_for_family),
            }

        img_opp_info = extract_smallest_color_opposite_hues(image_path)

        if family_hues is not None:
            h1, h2, h3 = family_hues[0], family_hues[1], family_hues[2]
            if is_album_cover:
                # Album cover sweeps vividly across all 3 opposite-of-smallest-color stops
                raw_hues = [h1, h2, h3]
            else:
                # Track cover: steer gently toward this track image's own smallest-color opposites
                # while staying cohesive within the album's 3-stop opposite family
                track_opps = img_opp_info.get("opposite_hues") or []
                aligned = []
                for base_h in (h1, h2, h3):
                    near = [oh for oh in track_opps if _hue_dist(oh, base_h) <= 28.0]
                    if near:
                        # Pull 55% toward this track's own opposite-of-smallest color
                        d_arc = ((near[0] - base_h + 540.0) % 360.0) - 180.0
                        aligned.append((base_h + d_arc * 0.55) % 360.0)
                    else:
                        aligned.append(base_h)
                seed = hashlib.sha256(f"{cover_key}:{title}".encode("utf-8")).digest()
                variant_idx = seed[0] % 5
                micro_shift = ((seed[1] % 11) - 5) * 1.0  # -5° .. +5° harmonic shimmer
                patterns = [
                    [aligned[0], aligned[1], aligned[2]],
                    [aligned[2], aligned[1], aligned[0]],
                    [aligned[1], aligned[0], aligned[2]],
                    [aligned[0], aligned[2], aligned[1]],
                    [aligned[1], aligned[2], aligned[0]],
                ]
                chosen = patterns[variant_idx]
                raw_hues = [(h + micro_shift) % 360.0 for h in chosen]
        else:
            # Standalone single cover: directly opposite of this image's smallest represented colors
            single_id = f"single::{os.path.basename(target_dir).lower()}::{cover_key}::{str(title or '').strip().upper()}"
            raw_hues = choose_distinct_album_family(
                image_path,
                album_id=single_id,
                history_path=history_path,
                target_dir=target_dir,
            )

        stop_1 = ensure_luminous_neon_rgb(raw_hues[0], 0.94, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE)
        stop_2 = ensure_luminous_neon_rgb(raw_hues[1], 0.90, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE)
        stop_3 = ensure_luminous_neon_rgb(raw_hues[2], 0.88, 1.00, min_luminance=MIN_NEON_RELATIVE_LUMINANCE)

        try:
            registry[cover_key] = {
                "title": title,
                "primary_hue": _rgb_to_hue_deg(stop_1),
                "hues": [_rgb_to_hue_deg(stop_1), _rgb_to_hue_deg(stop_2), _rgb_to_hue_deg(stop_3)],
                "stops_hex": [_rgb_to_hex(stop_1), _rgb_to_hex(stop_2), _rgb_to_hex(stop_3)],
                "smallest_image_hues": img_opp_info.get("smallest_source_hues", [])[:5],
                "opposite_source_hues": img_opp_info.get("opposite_hues", [])[:5],
                "luminance": [
                    round(relative_luminance(stop_1), 3),
                    round(relative_luminance(stop_2), 3),
                    round(relative_luminance(stop_3), 3),
                ],
            }
            with open(registry_path, "w", encoding="utf-8") as wf:
                json.dump(registry, wf, indent=2)
        except Exception:
            pass

        print(
            f"[gradient] Opposite-of-smallest-colors 3-stop stops for '{cover_key}' "
            f"(smallest img hues={img_opp_info.get('smallest_source_hues', [])[:3]}): "
            f"{_rgb_to_hue_deg(stop_1):.0f}° ({_rgb_to_hex(stop_1)}, Y={relative_luminance(stop_1):.2f}) -> "
            f"{_rgb_to_hue_deg(stop_2):.0f}° ({_rgb_to_hex(stop_2)}, Y={relative_luminance(stop_2):.2f}) -> "
            f"{_rgb_to_hue_deg(stop_3):.0f}° ({_rgb_to_hex(stop_3)}, Y={relative_luminance(stop_3):.2f})"
        )
        return [stop_1, stop_2, stop_3]
    except Exception as e:
        print(f"[gradient] Fallback gradient due to error ({e})", file=sys.stderr)
        return [(0, 240, 255), (223, 115, 255), (0, 255, 163)]


def detect_opposite_key_color(image_path, top=False, bottom=False):
    """Backwards-compatible helper returning the primary high-contrast neon hex color."""
    stops = detect_least_used_gradient_colors(image_path, top=top, bottom=bottom)
    return _rgb_to_hex(stops[0])


detect_harmonious_cmy_color = detect_opposite_key_color


def find_font_size(draw, text_str, target_width, font_path, max_size=1800):
    """Binary search for largest font size where text_str fits within target_width."""
    lo, hi = 16, max_size
    while lo < hi:
        mid = (lo + hi + 1) // 2
        font = ImageFont.truetype(font_path, mid) if font_path else ImageFont.load_default()
        bbox = draw.textbbox((0, 0), text_str, font=font)
        text_w = bbox[2] - bbox[0]
        if text_w <= target_width:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _render_word_mask_fitted(word, font_path, target_w, max_line_h, stroke_w):
    """
    Renders a single word (one line) scaled up so it fills `target_w` horizontally,
    while clamping vertical height to `max_line_h` so short 3-4 letter words fill the
    entire screen width without becoming taller than the cover height budget.
    Returns (fill_mask_L, stroke_mask_L, rendered_h).
    """
    dummy_img = Image.new("L", (16, 16), 0)
    dummy_draw = ImageDraw.Draw(dummy_img)

    font_size = find_font_size(dummy_draw, word, target_w, font_path, max_size=1800)
    font = ImageFont.truetype(font_path, font_size) if font_path else ImageFont.load_default()
    bbox = dummy_draw.textbbox((0, 0), word, font=font)
    nat_w = max(1, bbox[2] - bbox[0])
    nat_h = max(1, bbox[3] - bbox[1])

    pad = stroke_w * 3 + 12
    canvas_w = nat_w + pad * 2
    canvas_h = nat_h + pad * 2

    fill_img = Image.new("L", (canvas_w, canvas_h), 0)
    stroke_img = Image.new("L", (canvas_w, canvas_h), 0)

    draw_fill = ImageDraw.Draw(fill_img)
    draw_stroke = ImageDraw.Draw(stroke_img)

    draw_x = pad - bbox[0]
    draw_y = pad - bbox[1]

    draw_fill.text((draw_x, draw_y), word, font=font, fill=255)
    draw_stroke.text((draw_x, draw_y), word, font=font, fill=255, stroke_width=stroke_w, stroke_fill=255)

    fill_bbox = fill_img.getbbox() or (pad, pad, canvas_w - pad, canvas_h - pad)
    crop_left = max(0, fill_bbox[0] - stroke_w)
    crop_top = max(0, fill_bbox[1] - stroke_w)
    crop_right = min(canvas_w, fill_bbox[2] + stroke_w)
    crop_bottom = min(canvas_h, fill_bbox[3] + stroke_w)

    fill_cropped = fill_img.crop((crop_left, crop_top, crop_right, crop_bottom))
    stroke_cropped = stroke_img.crop((crop_left, crop_top, crop_right, crop_bottom))

    desired_w = target_w + stroke_w * 2
    scale_x = desired_w / max(1, fill_cropped.width)
    desired_h = int(round(fill_cropped.height * scale_x))
    if desired_h > max_line_h:
        desired_h = max_line_h

    resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
    fill_resized = fill_cropped.resize((desired_w, max(1, desired_h)), resample)
    stroke_resized = stroke_cropped.resize((desired_w, max(1, desired_h)), resample)

    return fill_resized, stroke_resized, max(1, desired_h)


def _warp_word_masks(fill_mask, stroke_mask, warp_ratio=DEFAULT_WARP_RATIO, seed_key="", line_idx=0):
    """
    Apply a controlled, horizontally symmetric optical text warp strictly capped at `<= 5%`
    (`MAX_WARP_RATIO = 0.05`) using Pillow's MESH transform on both fill and stroke masks
    simultaneously so outlines, glow, shadow, and fill remain pixel-locked and centered.
    Returns `(warped_fill_L, warped_stroke_L, warped_h, applied_warp_ratio)`.
    """
    warp_r = max(0.0, min(MAX_WARP_RATIO, float(warp_ratio or 0.0)))
    lw, lh = fill_mask.size
    if warp_r <= 1e-4 or lw < 12 or lh < 8:
        return fill_mask, stroke_mask, lh, 0.0

    pad_x = max(8, int(math.ceil(lw * warp_r)) + 6)
    pad_y = max(8, int(math.ceil(lh * warp_r)) + 6)
    pw = lw + pad_x * 2
    ph = lh + pad_y * 2

    fill_pad = Image.new("L", (pw, ph), 0)
    stroke_pad = Image.new("L", (pw, ph), 0)
    fill_pad.paste(fill_mask, (pad_x, pad_y))
    stroke_pad.paste(stroke_mask, (pad_x, pad_y))

    seed = hashlib.sha256(f"{seed_key}:{line_idx}".encode("utf-8")).digest()
    variant = seed[0] % 3

    cx = pw / 2.0
    cy = ph / 2.0
    half_w = max(1.0, lw / 2.0)
    half_h = max(1.0, lh / 2.0)
    # Hard ceiling: vertical and horizontal displacements never exceed 5% of glyph dimensions
    amp_y = lh * min(MAX_WARP_RATIO, warp_r * 0.92)
    amp_x = lw * min(MAX_WARP_RATIO, warp_r * 0.55)

    def _inv_map(dx, dy):
        # Symmetric in u: disp_y(-u, v) == disp_y(u, v) and disp_x(-u, v) == -disp_x(u, v)
        u = max(-1.15, min(1.15, (dx - cx) / half_w))
        v = max(-1.15, min(1.15, (dy - cy) / half_h))
        if variant == 0:
            disp_y = -amp_y * math.cos(u * math.pi * 0.5)
            disp_x = amp_x * u * (1.0 - 0.30 * v * v)
        elif variant == 1:
            disp_y = amp_y * math.cos(u * math.pi * 0.5)
            disp_x = amp_x * u * (0.75 + 0.25 * abs(v))
        else:
            disp_y = amp_y * (0.65 * math.cos(u * math.pi * 0.5) - 0.35 * math.cos(u * math.pi * 1.5))
            disp_x = amp_x * u * (1.0 - 0.25 * v * v)
        # Clamp strictly within ±warp_r of original dimension
        max_dx = lw * warp_r
        max_dy = lh * warp_r
        disp_x = max(-max_dx, min(max_dx, disp_x))
        disp_y = max(-max_dy, min(max_dy, disp_y))
        return (dx - disp_x, dy - disp_y)

    cols = 16
    rows = 6
    mesh = []
    for r in range(rows):
        y0 = int(round((r * ph) / rows))
        y1 = int(round(((r + 1) * ph) / rows))
        for c in range(cols):
            x0 = int(round((c * pw) / cols))
            x1 = int(round(((c + 1) * pw) / cols))
            if x1 <= x0 or y1 <= y0:
                continue
            sx0, sy0 = _inv_map(x0, y0)
            sx1, sy1 = _inv_map(x0, y1)
            sx2, sy2 = _inv_map(x1, y1)
            sx3, sy3 = _inv_map(x1, y0)
            mesh.append(((x0, y0, x1, y1), (sx0, sy0, sx1, sy1, sx2, sy2, sx3, sy3)))

    mesh_mode = Image.Transform.MESH if hasattr(Image, "Transform") else Image.MESH
    bicubic = Image.Resampling.BICUBIC if hasattr(Image, "Resampling") else Image.BICUBIC
    fill_w = fill_pad.transform((pw, ph), mesh_mode, mesh, resample=bicubic)
    stroke_w_img = stroke_pad.transform((pw, ph), mesh_mode, mesh, resample=bicubic)

    bbox = stroke_w_img.getbbox() or fill_w.getbbox()
    if bbox:
        fill_w = fill_w.crop(bbox)
        stroke_w_img = stroke_w_img.crop(bbox)
    return fill_w, stroke_w_img, max(1, fill_w.height), round(warp_r, 4)


def _create_gradient_and_opacity_layer(
    w,
    h,
    stops,
    base_opacity=DEFAULT_BASE_OPACITY,
    line_idx=0,
    enforce_transparency_cap=True,
    fade_min=DEFAULT_FADE_MIN,
    fade_max=DEFAULT_FADE_MAX,
):
    """
    Creates an RGBA image of size (w, h) for a word line:
      - RGB channels: layered 3-gradient neon finish across the text:
          (1) Primary 3-stop horizontal/diagonal chromatic sweep (`stop_1 -> stop_2 -> stop_3`)
              derived from the opposite (+180°) of the smallest colors represented in the image,
          (2) Counter-diagonal luminous specular highlight gradient,
          (3) Vertical chrome-bevel luminance depth gradient.
      - Alpha channel: when `enforce_transparency_cap=True` (text fill), sweeps smoothly across
        a `10%` to `35%` gradient fade (`alpha in [0.65..0.90]`, i.e., `166..230`) so the top/focal
        strokes anchor clearly (~10% transparent) while the lower base and edges melt seamlessly
        into the background (~35% transparent).
    """
    s1, s2, s3 = stops[0], stops[1], stops[2]
    if line_idx % 2 == 1:
        s1, s2, s3 = stops[2], stops[1], stops[0]

    gw = min(w, 320)
    gh = min(h, 160)
    grad_small = Image.new("RGBA", (gw, gh))
    px = grad_small.load()

    if enforce_transparency_cap:
        eff_fade_min = max(MIN_FADE_TRANSPARENCY, min(MAX_FADE_TRANSPARENCY - 0.05, float(fade_min)))
        eff_fade_max = max(eff_fade_min + 0.05, min(MAX_FADE_TRANSPARENCY, float(fade_max)))
        # Honor caller's optional base_opacity bias while keeping full sweep inside [10%..35%] fade
        min_alpha = 1.0 - eff_fade_max  # 0.65 (35% transparent)
        max_alpha = 1.0 - eff_fade_min  # 0.90 (10% transparent)
    else:
        eff_op = max(0.10, min(1.0, float(base_opacity)))
        min_alpha = max(0.08, eff_op * 0.72)
        max_alpha = min(1.0, eff_op * 1.15)

    min_alpha_byte = int(round(255.0 * min_alpha))
    max_alpha_byte = int(round(255.0 * max_alpha))

    for y in range(gh):
        yf = y / max(1, gh - 1)
        # Gradient 3: subtle vertical neon chrome bevel (brighter upper face -> deeper grounded base)
        vert_bevel = 1.05 - 0.14 * yf

        for x in range(gw):
            xf = x / max(1, gw - 1)
            # Gradient 1: vivid 3-stop opposite-of-smallest-colors sweep across the width (s1 -> s2 -> s3)
            t1 = max(0.0, min(1.0, 0.84 * xf + 0.16 * yf))
            if t1 < 0.5:
                u = t1 * 2.0
                u = u * u * (3.0 - 2.0 * u)
                r = s1[0] * (1.0 - u) + s2[0] * u
                g = s1[1] * (1.0 - u) + s2[1] * u
                b = s1[2] * (1.0 - u) + s2[2] * u
            else:
                u = (t1 - 0.5) * 2.0
                u = u * u * (3.0 - 2.0 * u)
                r = s2[0] * (1.0 - u) + s3[0] * u
                g = s2[1] * (1.0 - u) + s3[1] * u
                b = s2[2] * (1.0 - u) + s3[2] * u

            # Gradient 2: counter-diagonal luminous highlight sheen across letter faces
            t2 = max(0.0, min(1.0, 0.34 * (1.0 - xf) + 0.66 * yf))
            sheen_band = math.exp(-((t2 - 0.36) ** 2) / 0.045) * 0.15
            r = r * vert_bevel + (255.0 - r) * sheen_band
            g = g * vert_bevel + (255.0 - g) * sheen_band
            b = b * vert_bevel + (255.0 - b) * sheen_band

            ri = max(0, min(255, int(round(r))))
            gi = max(0, min(255, int(round(g))))
            bi = max(0, min(255, int(round(b))))

            # Smooth spatial fade: top-center (~10% transparent) -> lower edges (~35% transparent)
            edge_dist = abs(xf - 0.5) * 2.0
            wave = 0.5 + 0.5 * math.sin((xf * 1.8 - yf * 0.9 + line_idx * 0.75) * math.pi)
            fade_t = max(0.0, min(1.0, 0.72 * (yf ** 1.15) + 0.20 * (edge_dist ** 1.45) + 0.08 * wave))
            # fade_t=0 -> max_alpha (90% opaque / 10% fade), fade_t=1 -> min_alpha (65% opaque / 35% fade)
            alpha_val = int(round(255.0 * (max_alpha - (max_alpha - min_alpha) * fade_t)))
            alpha_val = max(min_alpha_byte, min(max_alpha_byte, alpha_val))
            px[x, y] = (ri, gi, bi, alpha_val)

    resample = Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
    return grad_small.resize((w, h), resample)


def _apply_multiply_blend_with_bg(grad_rgba, orig_bg_rgb, x_pos, y_pos, multiply_strength=DEFAULT_MULTIPLY_STRENGTH):
    """
    Apply a true pixel-by-pixel Multiply blend between the colored text gradient (`grad_rgba`)
    and the underlying background image directly below the word (`orig_bg_rgb`), using a
    scene-brightness-adaptive shadow floor so dark nocturnal cover textures (wood grain, mist,
    chains, water reflections, specular lights) genuinely multiply through the letter color
    without crushing dark areas into unreadable black.
    """
    strength = max(0.0, min(1.0, float(multiply_strength if multiply_strength is not None else DEFAULT_MULTIPLY_STRENGTH)))
    if strength <= 1e-4:
        return grad_rgba

    lw, lh = grad_rgba.size
    bw, bh = orig_bg_rgb.size

    # Extract exact aligned background patch directly underneath the word (safely clamping edge overhang)
    bg_patch = Image.new("RGB", (lw, lh), (18, 18, 22))
    src_x0 = max(0, x_pos)
    src_y0 = max(0, y_pos)
    src_x1 = min(bw, x_pos + lw)
    src_y1 = min(bh, y_pos + lh)
    if src_x1 > src_x0 and src_y1 > src_y0:
        crop = orig_bg_rgb.crop((src_x0, src_y0, src_x1, src_y1))
        bg_patch.paste(crop, (src_x0 - x_pos, src_y0 - y_pos))

    # Measure underlying background brightness to calibrate the dark-scene multiply floor
    box_res = Image.Resampling.BOX if hasattr(Image, "Resampling") else Image.BOX
    tiny = bg_patch.resize((48, 24), box_res)
    vals = []
    for ty in range(24):
        for tx in range(48):
            tr, tg, tb = tiny.getpixel((tx, ty))
            vals.append((0.299 * tr + 0.587 * tg + 0.114 * tb) / 255.0)
    mean_v = sum(vals) / max(1, len(vals))

    # Bright backgrounds -> near-pure raw Multiply (floor ~0.08, gamma ~0.88)
    # Dark nocturnal backgrounds -> textured luminous Multiply (floor ~0.36..0.42, gamma ~0.52)
    # so reflections, highlights, wood grain & shadows multiply crisply into the colored text
    # while preserving unmistakable rich color contrast across the 3-stop gradient!
    adaptive_floor = max(0.08, min(0.42, 0.46 - mean_v * 0.95))
    gamma = max(0.50, min(0.88, 0.48 + mean_v * 0.78))

    lut = [
        max(0, min(255, int(round(255.0 * (adaptive_floor + (1.0 - adaptive_floor) * ((c / 255.0) ** gamma))))))
        for c in range(256)
    ]
    # Apply per-channel LUT to preserve background's true RGB hue/lighting variations (e.g., amber puddle glints!)
    bg_mod = bg_patch.point(lut * 3)

    grad_rgb = grad_rgba.convert("RGB")
    grad_alpha = grad_rgba.split()[3]
    multiplied_rgb = ImageChops.multiply(grad_rgb, bg_mod)
    blended_rgb = Image.blend(grad_rgb, multiplied_rgb, strength)
    # Restore rich velvet-neon chroma depth that dark-scene multiply naturally attenuates
    blended_rgb = ImageEnhance.Color(blended_rgb).enhance(1.38)
    blended_rgb = ImageEnhance.Brightness(blended_rgb).enhance(1.08)
    out_rgba = blended_rgb.convert("RGBA")
    out_rgba.putalpha(grad_alpha)
    return out_rgba


def _apply_adaptive_readability_scrim(img_rgba, text_top_y, text_bottom_y, top_mode=False):
    """
    Measures background luminance in the title zone and applies a subtle, feather-edged
    obsidian vignette (`0% -> up to 34%` alpha) ONLY when bright reflections, headlights,
    or busy midtones would reduce title contrast — kept light enough that Multiply text
    still reads the real image texture underneath cleanly.
    """
    w, h = img_rgba.size
    band_y0 = max(0, min(h - 1, text_top_y))
    band_y1 = max(band_y0 + 1, min(h, text_bottom_y))

    crop = img_rgba.crop((0, band_y0, w, band_y1)).convert("RGB")
    resample = Image.Resampling.BOX if hasattr(Image, "Resampling") else Image.BOX
    sample = crop.resize((64, 32), resample)
    lums = sorted(relative_luminance(sample.getpixel((x, y))) for y in range(32) for x in range(64))
    p80_lum = lums[int(len(lums) * 0.80)]

    # Light atmospheric anchor scrim (10% -> 34%) so background texture remains rich beneath faded/multiplied text
    peak_alpha = 0.10
    if p80_lum > 0.18:
        peak_alpha = min(0.34, 0.10 + (p80_lum - 0.18) * 0.55)

    scrim_small = Image.new("RGBA", (8, 128), (0, 0, 0, 0))
    spx = scrim_small.load()
    fade_margin = int(h * 0.10)

    if top_mode:
        fade_end = min(h, band_y1 + fade_margin)
        for sy in range(128):
            real_y = (sy / 127.0) * h
            if real_y >= fade_end:
                a = 0
            elif real_y <= band_y0:
                a = int(round(255 * peak_alpha))
            else:
                t = 1.0 - ((real_y - band_y0) / max(1.0, fade_end - band_y0))
                a = int(round(255 * peak_alpha * (t ** 1.4)))
            for sx in range(8):
                spx[sx, sy] = (4, 4, 10, a)
    else:
        fade_start = max(0, band_y0 - fade_margin)
        for sy in range(128):
            real_y = (sy / 127.0) * h
            if real_y <= fade_start:
                a = 0
            else:
                t = min(1.0, (real_y - fade_start) / max(1.0, h - fade_start))
                a = int(round(255 * peak_alpha * (t ** 1.35)))
            for sx in range(8):
                spx[sx, sy] = (4, 4, 10, a)

    bilin = Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR
    scrim_full = scrim_small.resize((w, h), bilin)
    return Image.alpha_composite(img_rgba, scrim_full)


def overlay_title(
    image_path,
    title,
    color_hex=None,
    output_path=None,
    glow=True,
    shadow=True,
    top=False,
    bottom=True,
    auto_color=True,
    opacity=DEFAULT_BASE_OPACITY,
    stacked=True,
    spacing=None,
    target_ratio=DEFAULT_TARGET_WIDTH_RATIO,
    album_anchor=None,
    is_album=False,
    warp_ratio=DEFAULT_WARP_RATIO,
    edge_allow_ratio=MAX_EDGE_ALLOW_RATIO,
    history_path=None,
    fade_min=DEFAULT_FADE_MIN,
    fade_max=DEFAULT_FADE_MAX,
    multiply_blend=True,
    multiply_strength=DEFAULT_MULTIPLY_STRENGTH,
):
    """
    Renders title in stacked 1-word-per-line full-width typography:
      - Gradient range derived from the opposite (+180°) of the smallest colors represented in
        the background image, with cross-album key color rotation (>= 55°).
      - Scene-integrated Multiply blend on the colored text fill based on the image pixels below.
      - Smooth 10% to 35% gradient fade (`opacity` in `[0.65, 0.90]`) so text looks fitted to the scene.
      - Controlled symmetric warp strictly <= 5%, allowing text up to 5% on/into the edges while
        mathematically centering the overall warped text block around `w / 2`.
    """
    img = Image.open(image_path).convert("RGBA")
    orig_bg_rgb = img.convert("RGB")
    w, h = img.size

    if color_hex and not auto_color:
        stops = ensure_luminous_hex_stops(color_hex, min_luminance=MIN_NEON_RELATIVE_LUMINANCE)
    else:
        stops = detect_least_used_gradient_colors(
            image_path,
            title=title,
            output_path=output_path,
            top=top,
            bottom=bottom,
            album_anchor=album_anchor,
            is_album=is_album,
            history_path=history_path,
        )

    eff_fade_min = max(MIN_FADE_TRANSPARENCY, min(MAX_FADE_TRANSPARENCY - 0.05, float(fade_min if fade_min is not None else DEFAULT_FADE_MIN)))
    eff_fade_max = max(eff_fade_min + 0.05, min(MAX_FADE_TRANSPARENCY, float(fade_max if fade_max is not None else DEFAULT_FADE_MAX)))
    eff_opacity = max(MIN_TEXT_OPACITY, min(MAX_TEXT_OPACITY, float(opacity if opacity is not None else DEFAULT_BASE_OPACITY)))
    eff_mult_strength = max(0.0, min(1.0, float(multiply_strength if multiply_strength is not None else DEFAULT_MULTIPLY_STRENGTH))) if multiply_blend else 0.0
    eff_warp = max(0.0, min(MAX_WARP_RATIO, float(warp_ratio if warp_ratio is not None else DEFAULT_WARP_RATIO)))
    eff_edge_allow = max(0.0, min(MAX_EDGE_ALLOW_RATIO, float(edge_allow_ratio if edge_allow_ratio is not None else MAX_EDGE_ALLOW_RATIO)))
    eff_target_ratio = max(0.75, min(1.0 + eff_edge_allow, float(target_ratio if target_ratio is not None else DEFAULT_TARGET_WIDTH_RATIO)))

    font_path = get_best_font_path()
    target_w = int(round(w * eff_target_ratio))
    stroke_w = max(3, int(w * 0.0040))
    shadow_offset_x = max(6, int(w * 0.0075))
    shadow_offset_y = max(7, int(w * 0.0090))

    styled_title = _stylize_if_ascii(title)

    if stacked:
        if "\n" in styled_title:
            lines = [ln.strip() for ln in styled_title.split("\n") if ln.strip()]
        else:
            lines = [wd.strip() for wd in styled_title.split() if wd.strip()]
    else:
        lines = [styled_title.strip()]

    if not lines:
        lines = [styled_title.strip() or "VØłĐƦłĐɆ"]

    max_total_text_h = int(h * 0.42)
    max_line_h = int(max_total_text_h / max(1, len(lines)))
    max_allowed_span = int(round(w * (1.0 + 2.0 * eff_edge_allow)))

    rendered_lines = []
    warp_seed = f"{os.path.basename(output_path or image_path)}:{title}"
    for l_idx, word in enumerate(lines):
        fill_mask, stroke_mask, _ = _render_word_mask_fitted(
            word, font_path, target_w=target_w, max_line_h=max_line_h, stroke_w=stroke_w
        )
        fill_mask, stroke_mask, line_h, _ = _warp_word_masks(
            fill_mask, stroke_mask, warp_ratio=eff_warp, seed_key=warp_seed, line_idx=l_idx
        )
        # Ensure warped line width never exceeds the <= 5% edge allowance on either side
        if fill_mask.width > max_allowed_span:
            scale_down = max_allowed_span / float(fill_mask.width)
            new_w = max(1, int(round(fill_mask.width * scale_down)))
            new_h = max(1, int(round(fill_mask.height * scale_down)))
            lanczos = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
            fill_mask = fill_mask.resize((new_w, new_h), lanczos)
            stroke_mask = stroke_mask.resize((new_w, new_h), lanczos)
            line_h = new_h
        rendered_lines.append((word, fill_mask, stroke_mask, line_h))

    avg_lh = sum(item[3] for item in rendered_lines) / len(rendered_lines)
    S = spacing if spacing is not None else max(10, int(avg_lh * 0.15))

    y_positions = [0] * len(rendered_lines)
    if top and not bottom:
        curr_top = S
        for i, (_, _, _, lh) in enumerate(rendered_lines):
            y_positions[i] = curr_top
            curr_top += lh + S
    else:
        curr_bottom = h - S
        for i in reversed(range(len(rendered_lines))):
            lh = rendered_lines[i][3]
            y_positions[i] = curr_bottom - lh
            curr_bottom = y_positions[i] - S

    # Apply subtle adaptive readability scrim behind the title zone before compositing text
    text_top_y = min(y_positions)
    text_bottom_y = max(y_positions[i] + rendered_lines[i][3] for i in range(len(rendered_lines)))
    img = _apply_adaptive_readability_scrim(img, text_top_y, text_bottom_y, top_mode=(top and not bottom))

    text_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    overall_left = w
    overall_right = 0
    alpha_samples_sum = 0.0
    alpha_samples_cnt = 0
    alpha_min_seen = 255
    alpha_max_seen = 0

    for idx, (word, fill_mask, stroke_mask, lh) in enumerate(rendered_lines):
        lw, lh_actual = fill_mask.size
        fb = fill_mask.getbbox() or (0, 0, lw, lh_actual)
        # Dead-center the warped ink bounding box horizontally around canvas center `w / 2`
        glyph_cx = (fb[0] + fb[2]) / 2.0
        x_pos = int(round((w / 2.0) - glyph_cx))
        y_pos = y_positions[idx]

        line_left = x_pos + fb[0]
        line_right = x_pos + fb[2]
        overall_left = min(overall_left, line_left)
        overall_right = max(overall_right, line_right)

        grad_fill = _create_gradient_and_opacity_layer(
            lw,
            lh_actual,
            stops,
            base_opacity=eff_opacity,
            line_idx=idx,
            enforce_transparency_cap=True,
            fade_min=eff_fade_min,
            fade_max=eff_fade_max,
        )
        # Apply pixel-by-pixel Multiply blend on the text color fill based on the image directly beneath it
        if eff_mult_strength > 1e-4:
            grad_fill = _apply_multiply_blend_with_bg(
                grad_fill, orig_bg_rgb, x_pos, y_pos, multiply_strength=eff_mult_strength
            )

        var_alpha_map = grad_fill.split()[3]
        # Track actual min/max/mean glyph interior fade transparency for telemetry
        hist_a = var_alpha_map.histogram()
        tot_px = sum(hist_a)
        if tot_px > 0:
            alpha_samples_sum += sum(val * cnt for val, cnt in enumerate(hist_a)) / 255.0
            alpha_samples_cnt += tot_px
            for val, cnt in enumerate(hist_a):
                if cnt > 0:
                    if val < alpha_min_seen:
                        alpha_min_seen = val
                    if val > alpha_max_seen:
                        alpha_max_seen = val

        canvas_fill_mask = Image.new("L", (w, h), 0)
        canvas_fill_mask.paste(fill_mask, (x_pos, y_pos))

        if shadow:
            # Modulate shadow proportionally to the 10%-35% fade so faded lower edges melt smoothly into the scene
            shadow_mod = var_alpha_map.point(lambda a: max(105, min(220, int(a * 0.85))))
            mod_stroke = ImageChops.multiply(stroke_mask, shadow_mod)

            soft_shadow_alpha = Image.new("L", (w, h), 0)
            soft_shadow_alpha.paste(
                mod_stroke.point(lambda p: int(p * 0.72)),
                (x_pos + int(shadow_offset_x * 1.45), y_pos + int(shadow_offset_y * 1.55)),
            )
            blur_r = max(4, int(w * 0.0055))
            soft_shadow_alpha = soft_shadow_alpha.filter(ImageFilter.GaussianBlur(radius=blur_r))
            soft_shadow_alpha = ImageChops.subtract(soft_shadow_alpha, canvas_fill_mask)
            soft_shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            soft_shadow_layer.paste((0, 0, 0, 255), (0, 0), soft_shadow_alpha)
            text_layer = Image.alpha_composite(text_layer, soft_shadow_layer)

            hard_shadow_alpha = Image.new("L", (w, h), 0)
            hard_shadow_alpha.paste(
                mod_stroke.point(lambda p: int(p * 0.78)),
                (x_pos + shadow_offset_x, y_pos + shadow_offset_y),
            )
            hard_shadow_alpha = ImageChops.subtract(hard_shadow_alpha, canvas_fill_mask)
            hard_shadow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            hard_shadow_layer.paste((0, 0, 0, 255), (0, 0), hard_shadow_alpha)
            text_layer = Image.alpha_composite(text_layer, hard_shadow_layer)

        if glow:
            glow_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            glow_grad = _create_gradient_and_opacity_layer(
                lw, lh_actual, stops, base_opacity=0.34, line_idx=idx, enforce_transparency_cap=False
            )
            outline_only = ImageChops.subtract(stroke_mask, fill_mask)
            glow_alpha = ImageChops.multiply(outline_only, glow_grad.split()[3])
            glow_grad.putalpha(glow_alpha)
            glow_layer.paste(glow_grad, (x_pos, y_pos), glow_grad)
            glow_blur = max(4, int(w * 0.005))
            glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=glow_blur))
            text_layer = Image.alpha_composite(text_layer, glow_layer)

        # Feather-matched outline follows the exact 10%-35% gradient fade so letters sit naturally inside the artwork
        outline_ring = ImageChops.subtract(stroke_mask, fill_mask)
        outline_mod = ImageChops.multiply(outline_ring, var_alpha_map.point(lambda a: max(110, min(215, int(a * 0.82)))))
        outline_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        outline_layer.paste((5, 5, 10, 255), (x_pos, y_pos), outline_mod)
        text_layer = Image.alpha_composite(text_layer, outline_layer)

        combined_fill_alpha = ImageChops.multiply(fill_mask, var_alpha_map)
        grad_fill.putalpha(combined_fill_alpha)

        word_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        word_layer.paste(grad_fill, (x_pos, y_pos), grad_fill)
        text_layer = Image.alpha_composite(text_layer, word_layer)

    result = Image.alpha_composite(img, text_layer)

    mean_opacity = (alpha_samples_sum / alpha_samples_cnt) if alpha_samples_cnt > 0 else eff_opacity
    mean_transparency = round(max(0.0, 1.0 - mean_opacity), 4)
    min_transparency_obs = round(max(0.0, 1.0 - (alpha_max_seen / 255.0)), 4) if alpha_samples_cnt > 0 else round(eff_fade_min, 4)
    max_transparency_obs = round(max(0.0, 1.0 - (alpha_min_seen / 255.0)), 4) if alpha_samples_cnt > 0 else round(eff_fade_max, 4)
    center_offset_px = round(((overall_left + overall_right) / 2.0) - (w / 2.0), 2) if overall_right > overall_left else 0.0
    width_coverage = round((overall_right - overall_left) / float(max(1, w)), 4) if overall_right > overall_left else 0.0

    # Persist layout, multiply blend & gradient fade telemetry alongside palette entry in `.cover_palettes.json`
    try:
        tdir = os.path.dirname(os.path.abspath(output_path or image_path))
        reg_p = os.path.join(tdir, ".cover_palettes.json")
        if os.path.exists(reg_p):
            ckey = os.path.splitext(os.path.basename(output_path or image_path))[0].lower()
            if ckey.endswith("_cover"):
                ckey = ckey[:-6]
            with open(reg_p, "r", encoding="utf-8") as rf:
                reg_d = json.load(rf)
            if isinstance(reg_d.get(ckey), dict):
                reg_d[ckey]["warp_ratio"] = round(eff_warp, 4)
                reg_d[ckey]["mean_transparency"] = mean_transparency
                reg_d[ckey]["fade_min_transparency"] = min_transparency_obs
                reg_d[ckey]["fade_max_transparency"] = max_transparency_obs
                reg_d[ckey]["multiply_blend"] = bool(eff_mult_strength > 1e-4)
                reg_d[ckey]["multiply_strength"] = round(eff_mult_strength, 3)
                reg_d[ckey]["center_offset_px"] = center_offset_px
                reg_d[ckey]["width_coverage"] = width_coverage
                reg_d[ckey]["edge_left_ratio"] = round(overall_left / float(max(1, w)), 4)
                reg_d[ckey]["edge_right_ratio"] = round((w - overall_right) / float(max(1, w)), 4)
                with open(reg_p, "w", encoding="utf-8") as wf:
                    json.dump(reg_d, wf, indent=2)
    except Exception:
        pass

    if output_path is None:
        base, ext = os.path.splitext(image_path)
        output_path = f"{base}-titled{ext}"

    is_jpg = output_path.lower().endswith((".jpg", ".jpeg"))
    if is_jpg:
        result.convert("RGB").save(output_path, "JPEG", quality=95)
    else:
        if not output_path.lower().endswith(".png"):
            output_path = os.path.splitext(output_path)[0] + ".png"
        result.save(output_path, "PNG")
        # Always write a companion <8MB RGB JPEG alongside large >=2800px PNGs for Telegram/SoundCloud delivery
        if w >= 2800 and h >= 2800:
            jpg_companion = os.path.splitext(output_path)[0] + ".jpg"
            try:
                result.convert("RGB").save(jpg_companion, "JPEG", quality=95)
            except Exception:
                pass

    stops_hex = "/".join(_rgb_to_hex(s) for s in stops)
    print(
        f"Saved: {output_path} (Lines: {len(rendered_lines)}, 3-Gradient: {stops_hex}, "
        f"Fade: {min_transparency_obs * 100:.1f}%-{max_transparency_obs * 100:.1f}% [avg {mean_transparency * 100:.1f}%], "
        f"Multiply: {eff_mult_strength * 100:.0f}%, Warp: {eff_warp * 100:.1f}% [<=5%], "
        f"Coverage: {width_coverage * 100:.1f}%, CenterOffset: {center_offset_px:+.1f}px, Stroke: {stroke_w}px)"
    )

    try:
        if os.path.exists(ARTWORK_COVERS_DIR):
            archive_path = os.path.join(ARTWORK_COVERS_DIR, os.path.basename(output_path))
            if os.path.abspath(output_path) != os.path.abspath(archive_path):
                shutil.copy2(output_path, archive_path)
    except Exception:
        pass

    return output_path


def main():
    parser = argparse.ArgumentParser(description="Overlay Unicode title onto cover art image")
    parser.add_argument("--image", required=True, help="Path to background image (PNG/WebP/JPEG)")
    parser.add_argument("--title", required=True, help="Unicode-styled track or album title to overlay")
    parser.add_argument("--color", default=None, help="Optional override color in hex or palette name")
    parser.add_argument("--auto-color", action="store_true", help="Automatically select rotating cross-album 3-stop neon gradient")
    parser.add_argument("--album-anchor", default=None, help="Optional path to album_cover_bg.png to lock palette cohesion")
    parser.add_argument("--opacity", type=float, default=DEFAULT_BASE_OPACITY, help="Base font fill opacity in [0.65, 0.90] (default: 0.78)")
    parser.add_argument("--fade-min", type=float, default=DEFAULT_FADE_MIN, help="Minimum gradient fade transparency in [0.10, 0.30] (default: 0.10)")
    parser.add_argument("--fade-max", type=float, default=DEFAULT_FADE_MAX, help="Maximum gradient fade transparency in [0.15, 0.35] (default: 0.35)")
    parser.add_argument("--multiply-strength", type=float, default=DEFAULT_MULTIPLY_STRENGTH, help="Underlying-image Multiply blend strength in [0.0, 1.0] (default: 0.84)")
    parser.add_argument("--no-multiply", action="store_true", help="Disable Multiply blend with underlying background image")
    parser.add_argument("--warp", type=float, default=DEFAULT_WARP_RATIO, help="Centered geometric text warp ratio in [0.0, 0.05] (<= 5%%; default: 0.04)")
    parser.add_argument("--edge-ratio", type=float, default=DEFAULT_TARGET_WIDTH_RATIO, help="Target word width ratio up to 1.05 (allows up to 5%% edge zone; default: 0.94)")
    parser.add_argument("--history-file", default=None, help="Optional cross-album key-color history JSON path")
    parser.add_argument("--output", default=None, help="Output file path (default: <input>-titled.png)")
    parser.add_argument("--no-glow", action="store_true", help="Skip neon glow effect")
    parser.add_argument("--no-shadow", action="store_true", help="Skip drop shadow effect")
    parser.add_argument("--top", action="store_true", help="Position title at top")
    parser.add_argument("--bottom", action="store_true", help="Position title at bottom")
    parser.add_argument("--stacked", action="store_true", help="Stack words one per line scaled to fill width (default for multi-word titles)")
    parser.add_argument("--single-line", action="store_true", help="Force single-line rendering")
    parser.add_argument("--album", action="store_true", help="Album title mode (rotates key color across albums & anchors album 3-stop family)")
    parser.add_argument("--spacing", type=int, default=None, help="Explicit vertical pixel spacing between lines and at bottom")

    args = parser.parse_args()

    if not os.path.exists(args.image):
        print(f"Error: Image not found: {args.image}", file=sys.stderr)
        sys.exit(1)

    is_stacked = not args.single_line

    overlay_title(
        image_path=args.image,
        title=args.title,
        color_hex=args.color,
        output_path=args.output,
        glow=not args.no_glow,
        shadow=not args.no_shadow,
        top=args.top,
        bottom=args.bottom or not args.top,
        auto_color=args.auto_color or (args.color is None),
        opacity=args.opacity,
        stacked=is_stacked,
        spacing=args.spacing,
        target_ratio=args.edge_ratio,
        album_anchor=args.album_anchor,
        is_album=args.album,
        warp_ratio=args.warp,
        history_path=args.history_file,
        fade_min=args.fade_min,
        fade_max=args.fade_max,
        multiply_blend=not args.no_multiply,
        multiply_strength=args.multiply_strength,
    )


if __name__ == "__main__":
    main()
