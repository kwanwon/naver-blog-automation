# -*- coding: utf-8 -*-
"""Zero-cost motion extras for Shorts: built-in reaction GIF stickers + optional free stock video/GIF APIs.

- Built-in stickers are generated locally with Pillow (no network, no API key, Mac/Windows identical).
- Pixabay / Pexels (free video) and GIPHY (stickers, rating g) are optional and only used when the user saved a key.
- Every remote call is defensive: failures return "" and callers fall back to built-in stickers / photos.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import unicodedata
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw

from utils.path_utils import get_app_data_dir

_STICKER_PACK_VERSION = "v2"
_STICKER_LOCK = threading.RLock()
_USER_AGENT = "LionShortsStudio/1.0 (+https://github.com/kwanwon/naver-blog-automation)"
_MAX_DOWNLOAD_BYTES = 18 * 1024 * 1024
_HTTP_TIMEOUT = 12
_RATE_LIMITED = threading.Event()

STICKER_NAMES: Tuple[str, ...] = (
    "check_pop",
    "bulb_idea",
    "alert_wow",
    "thumbs_up",
    "fire_energy",
    "star_sparkle",
)

STICKER_LABELS: Dict[str, str] = {
    "check_pop": "체크 ✔",
    "bulb_idea": "아이디어 💡",
    "alert_wow": "주의 ❗",
    "thumbs_up": "엄지척 👍",
    "fire_energy": "에너지 🔥",
    "star_sparkle": "반짝 ⭐",
}


# ---------------------------------------------------------------------------
# Cache paths
# ---------------------------------------------------------------------------

def get_custom_stickers_dir(create: bool = True) -> str:
    """Return user's custom corner reaction sticker folder (<app_data_dir>/sns_custom_stickers)."""
    path = os.path.join(get_app_data_dir(), "sns_custom_stickers")
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def list_custom_reaction_stickers() -> List[str]:
    """List user-added .gif/.png corner reaction stickers inside sns_custom_stickers/."""
    root = get_custom_stickers_dir(create=False)
    if not os.path.isdir(root):
        return []
    found: List[str] = []
    allowed_exts = {".gif", ".png"}
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    for name in entries:
        if not name or name.startswith("."):
            continue
        full = os.path.join(root, name)
        if os.path.isfile(full):
            if os.path.splitext(name)[1].lower() in allowed_exts:
                try:
                    if os.path.getsize(full) > 512:
                        found.append(os.path.abspath(full))
                except OSError:
                    pass
        elif os.path.isdir(full):
            try:
                for sub_name in sorted(os.listdir(full)):
                    if not sub_name or sub_name.startswith("."):
                        continue
                    sub_full = os.path.join(full, sub_name)
                    if os.path.isfile(sub_full) and os.path.splitext(sub_name)[1].lower() in allowed_exts:
                        try:
                            if os.path.getsize(sub_full) > 512:
                                found.append(os.path.abspath(sub_full))
                        except OSError:
                            pass
            except OSError:
                pass
    return found


def get_stock_cache_dir(create: bool = True) -> str:
    path = os.path.join(get_app_data_dir(), "sns_stock_cache")
    if create:
        for sub in ("", "stickers", "videos", "giphy"):
            os.makedirs(os.path.join(path, sub) if sub else path, exist_ok=True)
    return path


def _sub_dir(name: str) -> str:
    base = get_stock_cache_dir(create=True)
    p = os.path.join(base, name)
    os.makedirs(p, exist_ok=True)
    return p


# ---------------------------------------------------------------------------
# Built-in animated reaction stickers (Pillow, supersampled 2x)
# ---------------------------------------------------------------------------

_BIG = 440
_OUT = 220
_FRAMES = 16
_FRAME_MS = 65


def _star_points(cx: float, cy: float, r_out: float, r_in: float, n: int = 5, rot: float = -math.pi / 2):
    pts = []
    for i in range(n * 2):
        r = r_out if i % 2 == 0 else r_in
        a = rot + i * math.pi / n
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _sparkle(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color=(255, 236, 140, 255)) -> None:
    if r < 2:
        return
    d.polygon(
        [(cx, cy - r), (cx + r * 0.28, cy - r * 0.28), (cx + r, cy), (cx + r * 0.28, cy + r * 0.28),
         (cx, cy + r), (cx - r * 0.28, cy + r * 0.28), (cx - r, cy), (cx - r * 0.28, cy - r * 0.28)],
        fill=color,
    )


def _badge(im: Image.Image, d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, top, bottom) -> None:
    """Soft shadow + white ring + vertical gradient disc (anti-aliased via mask)."""
    d.ellipse([cx - r - 8, cy - r + 8, cx + r + 8, cy + r + 18], fill=(0, 0, 0, 70))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 255))
    ri = int(r - 10)
    size = 2 * ri
    grad = Image.new("RGBA", (size, size))
    gd = ImageDraw.Draw(grad)
    for y in range(size):
        t = y / float(max(1, size - 1))
        gd.line([(0, y), (size, y)], fill=tuple(int(top[j] + (bottom[j] - top[j]) * t) for j in range(3)) + (255,))
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size * 4 - 1, size * 4 - 1], fill=255)
    mask = mask.resize((size, size), Image.Resampling.LANCZOS)
    im.paste(grad, (int(cx - ri), int(cy - ri)), mask)


def _frame_canvas() -> Tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGBA", (_BIG, _BIG), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def _draw_check_pop(f: int) -> Image.Image:
    im, d = _frame_canvas()
    t = f / float(_FRAMES - 1)
    pop = 0.86 + 0.14 * math.sin(min(1.0, t * 2.2) * math.pi / 2)
    r = 150 * pop
    cx = cy = _BIG / 2
    _badge(im, d, cx, cy, r, (52, 211, 153), (5, 150, 105))
    prog = max(0.0, min(1.0, (t - 0.08) / 0.5))
    p1 = (cx - r * 0.42, cy + r * 0.02)
    p2 = (cx - r * 0.10, cy + r * 0.34)
    p3 = (cx + r * 0.46, cy - r * 0.28)
    w = int(r * 0.20)
    if prog > 0:
        seg1 = min(1.0, prog / 0.45)
        e1 = (p1[0] + (p2[0] - p1[0]) * seg1, p1[1] + (p2[1] - p1[1]) * seg1)
        d.line([p1, e1], fill=(255, 255, 255, 255), width=w)
        d.ellipse([p1[0] - w / 2, p1[1] - w / 2, p1[0] + w / 2, p1[1] + w / 2], fill=(255, 255, 255, 255))
        if prog > 0.45:
            seg2 = min(1.0, (prog - 0.45) / 0.55)
            e2 = (p2[0] + (p3[0] - p2[0]) * seg2, p2[1] + (p3[1] - p2[1]) * seg2)
            d.line([p2, e2], fill=(255, 255, 255, 255), width=w)
            d.ellipse([e2[0] - w / 2, e2[1] - w / 2, e2[0] + w / 2, e2[1] + w / 2], fill=(255, 255, 255, 255))
            d.ellipse([p2[0] - w / 2, p2[1] - w / 2, p2[0] + w / 2, p2[1] + w / 2], fill=(255, 255, 255, 255))
    for i, (ox, oy) in enumerate(((-0.95, -0.85), (0.98, -0.62), (0.82, 0.92))):
        phase = (t * 1.0 + i * 0.28) % 1.0
        _sparkle(d, cx + ox * r, cy + oy * r, 30 * math.sin(phase * math.pi))
    return im


def _draw_bulb_idea(f: int) -> Image.Image:
    im, d = _frame_canvas()
    t = f / float(_FRAMES - 1)
    cx = _BIG / 2
    cy = _BIG / 2 - 6 - 10 * math.sin(t * 2 * math.pi)
    pulse = 0.5 + 0.5 * math.sin(t * 2 * math.pi)
    for k in range(6):
        a = -math.pi / 2 + (k - 2.5) * (math.pi / 5.0)
        r0 = 128 + 8 * pulse
        r1 = 158 + 22 * pulse
        d.line(
            [(cx + r0 * math.cos(a), cy - 20 + r0 * math.sin(a)), (cx + r1 * math.cos(a), cy - 20 + r1 * math.sin(a))],
            fill=(255, 214, 79, 255), width=14,
        )
    d.ellipse([cx - 98, cy - 150, cx + 98, cy + 46 + 0], fill=(255, 205, 64, 255))
    d.ellipse([cx - 78, cy - 132, cx + 20, cy - 40], fill=(255, 236, 150, 255))
    d.polygon([(cx - 52, cy + 10), (cx + 52, cy + 10), (cx + 40, cy + 74), (cx - 40, cy + 74)], fill=(255, 205, 64, 255))
    d.rounded_rectangle([cx - 52, cy + 66, cx + 52, cy + 94], radius=10, fill=(120, 134, 160, 255))
    d.rounded_rectangle([cx - 40, cy + 94, cx + 40, cy + 120], radius=10, fill=(90, 104, 130, 255))
    d.line([(cx - 30, cy + 30), (cx - 8, cy + 54), (cx, cy + 30), (cx + 8, cy + 54), (cx + 30, cy + 30)], fill=(250, 140, 20, 255), width=8)
    return im


def _draw_alert_wow(f: int) -> Image.Image:
    im, d = _frame_canvas()
    t = f / float(_FRAMES - 1)
    cx = cy = _BIG / 2
    for k in range(2):
        ph = (t + k * 0.5) % 1.0
        rr = 150 + 56 * ph
        a = int(190 * (1 - ph))
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(248, 113, 113, a), width=10)
    bounce = 1.0 + 0.07 * math.sin(t * 4 * math.pi)
    r = 140 * bounce
    _badge(im, d, cx, cy, r, (251, 113, 113), (220, 38, 38))
    d.rounded_rectangle([cx - 16, cy - r * 0.60, cx + 16, cy + r * 0.12], radius=14, fill=(255, 255, 255, 255))
    d.ellipse([cx - 19, cy + r * 0.30, cx + 19, cy + r * 0.30 + 38], fill=(255, 255, 255, 255))
    return im


def _draw_thumbs_up(f: int) -> Image.Image:
    im, d = _frame_canvas()
    t = f / float(_FRAMES - 1)
    cx = cy = _BIG / 2
    _badge(im, d, cx, cy, 150, (96, 165, 250), (37, 99, 235))
    ang = math.sin(t * 2 * math.pi) * 0.12
    icon = Image.new("RGBA", (_BIG, _BIG), (0, 0, 0, 0))
    id_ = ImageDraw.Draw(icon)
    skin = (255, 255, 255, 255)
    id_.rounded_rectangle([cx - 92, cy - 14, cx - 48, cy + 84], radius=10, fill=skin)
    id_.rounded_rectangle([cx - 36, cy - 18, cx + 88, cy + 84], radius=26, fill=skin)
    id_.rounded_rectangle([cx - 36, cy - 66, cx + 2, cy - 8], radius=16, fill=skin)
    id_.polygon([(cx - 30, cy - 18), (cx + 24, cy - 18), (cx + 8, cy - 110), (cx - 18, cy - 112)], fill=skin)
    id_.ellipse([cx - 28, cy - 126, cx + 26, cy - 72], fill=skin)
    icon = icon.rotate(math.degrees(ang), resample=Image.Resampling.BICUBIC, center=(cx, cy))
    im.alpha_composite(icon)
    d2 = ImageDraw.Draw(im)
    for i, (ox, oy) in enumerate(((-1.0, -0.9), (1.0, -0.8))):
        phase = (t + i * 0.45) % 1.0
        _sparkle(d2, cx + ox * 150, cy + oy * 140, 30 * math.sin(phase * math.pi))
    return im


def _draw_fire_energy(f: int) -> Image.Image:
    im, d = _frame_canvas()
    t = f / float(_FRAMES - 1)
    cx = _BIG / 2
    base_y = _BIG / 2 + 150
    sway = math.sin(t * 2 * math.pi) * 10
    grow = 1.0 + 0.06 * math.sin(t * 4 * math.pi)

    def flame(scale: float, col, dx: float) -> None:
        h = 300 * scale * grow
        w = 190 * scale
        x = cx + dx + sway * scale
        d.polygon(
            [(x, base_y - h), (x + w * 0.30, base_y - h * 0.62), (x + w * 0.5, base_y - h * 0.28),
             (x + w * 0.38, base_y - h * 0.04), (x, base_y + 6), (x - w * 0.38, base_y - h * 0.04),
             (x - w * 0.5, base_y - h * 0.28), (x - w * 0.24, base_y - h * 0.60)],
            fill=col,
        )
        d.ellipse([x - w * 0.5, base_y - h * 0.40, x + w * 0.5, base_y + 8], fill=col)

    flame(1.0, (249, 115, 22, 255), 0)
    flame(0.66, (251, 191, 36, 255), 4)
    flame(0.34, (254, 243, 199, 255), 6)
    for i in range(3):
        ph = (t + i / 3.0) % 1.0
        x = cx + (i - 1) * 70 + sway
        y = base_y - 150 - ph * 140
        r = 11 * (1 - ph) + 3
        d.ellipse([x - r, y - r, x + r, y + r], fill=(253, 186, 116, int(255 * (1 - ph))))
    return im


def _draw_star_sparkle(f: int) -> Image.Image:
    im, d = _frame_canvas()
    t = f / float(_FRAMES - 1)
    cx = cy = _BIG / 2
    s = 1.0 + 0.10 * math.sin(t * 2 * math.pi)
    d.polygon(_star_points(cx + 4, cy + 14, 150 * s, 66 * s), fill=(0, 0, 0, 60))
    d.polygon(_star_points(cx, cy, 150 * s, 66 * s), fill=(251, 191, 36, 255))
    d.polygon(_star_points(cx, cy, 112 * s, 50 * s), fill=(253, 224, 71, 255))
    for i, (ox, oy) in enumerate(((-1.0, -0.9), (1.05, -0.7), (-0.9, 0.95), (0.95, 0.9))):
        phase = (t + i * 0.25) % 1.0
        _sparkle(d, cx + ox * 150, cy + oy * 150, 32 * math.sin(phase * math.pi), (255, 255, 255, 255))
    return im


_DRAWERS = {
    "check_pop": _draw_check_pop,
    "bulb_idea": _draw_bulb_idea,
    "alert_wow": _draw_alert_wow,
    "thumbs_up": _draw_thumbs_up,
    "fire_energy": _draw_fire_energy,
    "star_sparkle": _draw_star_sparkle,
}


def _quantize_rgba_frame(rgba: Image.Image) -> Image.Image:
    """Palette frame with transparent index 255 (no dark halo around anti-aliased edges)."""
    alpha = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    pal = rgb.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    mask = alpha.point(lambda a: 255 if a < 100 else 0)
    pal.paste(255, mask=mask)
    return pal


def _save_sticker_gif(name: str, out_path: str) -> None:
    drawer = _DRAWERS[name]
    frames: List[Image.Image] = []
    for f in range(_FRAMES):
        big = drawer(f)
        small = big.resize((_OUT, _OUT), Image.Resampling.LANCZOS)
        frames.append(_quantize_rgba_frame(small))
    frames[0].save(
        out_path,
        save_all=True,
        append_images=frames[1:],
        duration=_FRAME_MS,
        loop=0,
        transparency=255,
        disposal=2,
        optimize=False,
    )


def ensure_builtin_reaction_stickers() -> Dict[str, str]:
    """Generate (once) and return {name: gif_path} for the 6 built-in animated stickers."""
    out_dir = _sub_dir("stickers")
    marker = os.path.join(out_dir, f".sticker_pack_{_STICKER_PACK_VERSION}")
    paths = {n: os.path.join(out_dir, f"{n}.gif") for n in STICKER_NAMES}
    with _STICKER_LOCK:
        ok = os.path.isfile(marker) and all(os.path.isfile(p) and os.path.getsize(p) > 512 for p in paths.values())
        if not ok:
            for n, p in paths.items():
                tmp = p + ".tmp.gif"
                _save_sticker_gif(n, tmp)
                os.replace(tmp, p)
            with open(marker, "w", encoding="utf-8") as mf:
                mf.write(_STICKER_PACK_VERSION)
    return paths


# ---------------------------------------------------------------------------
# Context-based sticker picker
# ---------------------------------------------------------------------------

_STICKER_RULES: Tuple[Tuple[str, Tuple[str, ...], str], ...] = (
    ("alert_wow", ("주의", "문제", "위험", "거북목", "비만", "고민", "부상", "스트레스", "오해", "실수", "통증"), "warning exclamation"),
    ("bulb_idea", ("원리", "비결", "집중", "두뇌", "이유", "핵심", "포인트", "꿀팁", "비밀", "뇌"), "lightbulb idea"),
    ("check_pop", ("체크", "방법", "자세", "습관", "루틴", "실천", "해결", "정리", "3가지", "가지"), "checkmark yes"),
    ("fire_energy", ("체력", "운동", "발차기", "훈련", "대련", "에너지", "성장", "키", "근력"), "fire energy"),
    ("thumbs_up", ("응원", "자신감", "변화", "최고", "칭찬", "시작", "함께", "도전"), "thumbs up"),
)


def _classify_sticker(text: str, is_last: bool) -> Tuple[str, str]:
    blob = str(text or "")
    for name, keys, gq in _STICKER_RULES:
        if any(k in blob for k in keys):
            if is_last and name not in ("alert_wow",):
                return "thumbs_up", "thumbs up"
            return name, gq
    if is_last:
        return "thumbs_up", "thumbs up"
    return "star_sparkle", "sparkle star"


def pick_reaction_sticker(
    topic: str,
    caption: str = "",
    narration: str = "",
    scene_idx: int = 0,
    total_scenes: int = 6,
    allow_remote: bool = True,
    exclude_paths: Optional[Sequence[str]] = None,
) -> str:
    """Return a sticker file path (GIF/PNG). Prefers user's custom stickers; falls back to built-in stickers."""
    excluded_set = {
        os.path.normcase(os.path.abspath(str(p)))
        for p in (exclude_paths or [])
        if p
    }
    try:
        custom_files = [
            p
            for p in list_custom_reaction_stickers()
            if os.path.normcase(os.path.abspath(p)) not in excluded_set
        ]
    except Exception:
        custom_files = []

    if custom_files:
        blob = unicodedata.normalize("NFC", f"{caption} {narration} {topic}").lower()
        seed = int(scene_idx) + sum(ord(ch) for ch in str(topic or ""))
        scored: List[Tuple[int, int, str]] = []
        for idx_c, path_c in enumerate(custom_files):
            stem = unicodedata.normalize("NFC", os.path.splitext(os.path.basename(path_c))[0]).lower()
            tokens = [tok for tok in re.split(r"[\s_\-.,/]+", stem) if len(tok) >= 2]
            score = sum(1 for tok in tokens if tok in blob)
            rot_rank = (idx_c - seed) % len(custom_files)
            scored.append((-score, rot_rank, path_c))
        scored.sort(key=lambda item: (item[0], item[1]))
        if scored[0][0] < 0:
            return scored[0][2]
        return custom_files[seed % len(custom_files)]

    try:
        paths = ensure_builtin_reaction_stickers()
    except Exception as ex:
        print(f"[Step 2] [StockMedia] 내장 스티커 생성 실패: {ex} (상태: 실패)")
        return ""
    is_last = int(scene_idx) >= int(total_scenes) - 1
    name, giphy_q = _classify_sticker(f"{caption} {narration} {topic}", is_last)
    if allow_remote:
        try:
            keys = _load_keys()
            if keys.get("giphy_api_key"):
                remote = search_and_cache_giphy_sticker(giphy_q, keys["giphy_api_key"])
                if remote and os.path.normcase(os.path.abspath(remote)) not in excluded_set:
                    return remote
        except Exception:
            pass
    chosen = paths.get(name, "")
    if chosen and os.path.normcase(os.path.abspath(chosen)) in excluded_set:
        for alt_name in STICKER_NAMES:
            alt_p = paths.get(alt_name, "")
            if alt_p and os.path.normcase(os.path.abspath(alt_p)) not in excluded_set:
                return alt_p
    return chosen


# ---------------------------------------------------------------------------
# Remote helpers (defensive)
# ---------------------------------------------------------------------------

def _load_keys() -> Dict[str, str]:
    try:
        from modules.sns.token_store import get_stock_media_keys

        return get_stock_media_keys()
    except Exception:
        return {"pixabay_api_key": "", "pexels_api_key": "", "giphy_api_key": ""}


def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = _HTTP_TIMEOUT) -> Any:
    hdr = {"User-Agent": _USER_AGENT}
    if headers:
        hdr.update(headers)
    req = urllib.request.Request(url, headers=hdr)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _download_file(url: str, dest: str, headers: Optional[Dict[str, str]] = None) -> bool:
    hdr = {"User-Agent": _USER_AGENT}
    if headers:
        hdr.update(headers)
    tmp = dest + ".part"
    try:
        req = urllib.request.Request(url, headers=hdr)
        total = 0
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp, open(tmp, "wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_DOWNLOAD_BYTES:
                    raise ValueError("download too large")
                out.write(chunk)
        if total < 2048:
            raise ValueError("download too small")
        os.replace(tmp, dest)
        return True
    except Exception as ex:
        if "429" in str(ex):
            _RATE_LIMITED.set()
        print(f"[Step 2] [StockMedia] 다운로드 실패: {ex} (상태: 실패)")
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def search_and_cache_giphy_sticker(query: str, api_key: str) -> str:
    """Search GIPHY stickers (rating g) and cache the first small GIF. Returns "" on any failure."""
    if not api_key or not query:
        return ""
    cache_dir = _sub_dir("giphy")
    cache_name = hashlib.sha1(query.encode("utf-8")).hexdigest()[:16] + ".gif"
    cache_path = os.path.join(cache_dir, cache_name)
    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 2048:
        return cache_path
    try:
        params = urllib.parse.urlencode({"api_key": api_key, "q": query, "limit": 8, "rating": "g", "lang": "en"})
        data = _http_get_json(f"https://api.giphy.com/v1/stickers/search?{params}")
        for item in (data.get("data") or []):
            imgs = item.get("images") or {}
            for key in ("fixed_width_small", "fixed_width", "downsized"):
                url = str((imgs.get(key) or {}).get("url") or "")
                if url.startswith("https://") and _download_file(url, cache_path):
                    return cache_path
    except Exception as ex:
        print(f"[Step 2] [StockMedia] GIPHY 검색 실패: {ex} (상태: 실패)")
    return ""


_KO_QUERY_MAP: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("집중력", "두뇌", "뇌", "학습", "공부"), "child studying"),
    (("비만", "체중", "살", "체력", "달리기"), "kids running"),
    (("거북목", "자세", "척추", "허리"), "stretching exercise"),
    (("스트레칭", "유연"), "stretching exercise"),
    (("자신감", "성장", "키", "가족"), "happy child outdoor"),
    (("합기도", "태권도", "무술", "대련", "발차기", "부상", "낙법", "안전"), "martial arts"),
    (("스트레스", "마음", "정서"), "child happy playing"),
)

STOCK_QUICK_PRESETS: List[Tuple[str, str]] = [
    ("📚 공부·집중", "child studying"),
    ("🏃 어린이 운동", "kids running"),
    ("🤸 스트레칭", "stretching exercise"),
    ("🥋 무술·수련", "martial arts"),
    ("😊 야외·성장", "happy child outdoor"),
]

_UNSAFE_STOCK_TAGS = frozenset(
    {
        "bikini", "swimsuit", "swimwear", "lingerie", "sexy", "underwear", "beachwear", "cleavage",
        "sensual", "erotic", "nude", "alcohol", "beer", "wine", "cigarette", "smoking", "vape",
        "gun", "weapon", "blood", "horror", "casino", "gambling",
    }
)


_UNSAFE_STOCK_TAGS_KO = (
    "비키니", "수영복", "속옷", "란제리", "섹시", "선정", "누드", "노출", "술", "맥주", "와인", "소주",
    "담배", "흡연", "총", "무기", "칼", "피", "공포", "카지노", "도박",
)


def _is_safe_stock_hit(tags: str, page_url: str = "") -> bool:
    """False when tags/url mention anything unsuitable for a kids dojo channel."""
    blob = f"{tags or ''} {page_url or ''}".lower()
    words = set(re.split(r"[^a-z0-9]+", blob))
    if words & _UNSAFE_STOCK_TAGS:
        return False
    return not any(k in blob for k in _UNSAFE_STOCK_TAGS_KO)


def korean_topic_to_stock_queries(topic: str, body: str = "") -> List[str]:
    blob = f"{topic or ''} {str(body or '')[:600]}"
    out: List[str] = []
    for keys, q in _KO_QUERY_MAP:
        if any(k in blob for k in keys) and q not in out:
            out.append(q)
    if "martial arts" not in out:
        out.append("martial arts")
    return out[:3]


def _prefer_duration(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items.sort(key=lambda r: (0 if 2.0 <= float(r.get("duration") or 0) <= 60.0 else 1))
    return items


def search_pixabay_videos(query: str, api_key: str, per_page: int = 6, lang: str = "en") -> List[Dict[str, Any]]:
    params = urllib.parse.urlencode(
        {
            "key": api_key, "q": query, "safesearch": "true", "lang": lang,
            "per_page": max(3, min(20, per_page)), "video_type": "film",
        }
    )
    data = _http_get_json(f"https://pixabay.com/api/videos/?{params}")
    results: List[Dict[str, Any]] = []
    for hit in (data.get("hits") or []):
        tags = str(hit.get("tags") or "")
        page_url = str(hit.get("pageURL") or "")
        if not _is_safe_stock_hit(tags, page_url):
            continue
        vids = hit.get("videos") or {}
        for size in ("medium", "small", "tiny"):
            rec = vids.get(size) or {}
            url = str(rec.get("url") or "")
            if url.startswith("https://"):
                thumb = str(rec.get("thumbnail") or (vids.get("small") or {}).get("thumbnail") or "")
                results.append(
                    {
                        "id": f"px{hit.get('id')}", "provider": "pixabay", "url": url,
                        "thumbnail_url": thumb, "page_url": page_url,
                        "duration": float(hit.get("duration") or 0),
                        "width": int(rec.get("width") or 0), "height": int(rec.get("height") or 0),
                        "tags": tags,
                    }
                )
                break
    return _prefer_duration(results)


def search_pexels_videos(query: str, api_key: str, per_page: int = 6) -> List[Dict[str, Any]]:
    params = urllib.parse.urlencode({"query": query, "per_page": max(3, min(20, per_page)), "size": "medium"})
    data = _http_get_json(f"https://api.pexels.com/videos/search?{params}", headers={"Authorization": api_key})
    results: List[Dict[str, Any]] = []
    for v in (data.get("videos") or []):
        page_url = str(v.get("url") or "")
        tags = " ".join(str(t) for t in (v.get("tags") or [])) or page_url.rsplit("/", 2)[-2].replace("-", " ")
        if not _is_safe_stock_hit(tags, page_url):
            continue
        files = [f for f in (v.get("video_files") or []) if str(f.get("file_type") or "") == "video/mp4"]
        files.sort(key=lambda f: abs(int(f.get("height") or 0) - 1080))
        for f in files:
            url = str(f.get("link") or "")
            if url.startswith("https://"):
                results.append(
                    {
                        "id": f"pe{v.get('id')}", "provider": "pexels", "url": url,
                        "thumbnail_url": str(v.get("image") or ""), "page_url": page_url,
                        "duration": float(v.get("duration") or 0),
                        "width": int(f.get("width") or 0), "height": int(f.get("height") or 0),
                        "tags": tags,
                    }
                )
                break
    return _prefer_duration(results)


_HANGUL_RE = re.compile(r"[가-힣]")


def search_stock_video_candidates(query: str, limit: int = 6) -> Tuple[List[Dict[str, Any]], str]:
    """Search all configured providers and return (safe candidates, status message). Metadata only, no video download."""
    keys = _load_keys()
    px_key, pe_key = keys.get("pixabay_api_key", ""), keys.get("pexels_api_key", "")
    if not (px_key or pe_key):
        return [], "무료 스톡 API 키가 설정되지 않았습니다. 설정 탭에서 Pixabay 키를 입력해 주세요."
    q = str(query or "").strip() or "child studying"
    en_query, ko_direct = q, False
    if _HANGUL_RE.search(q):
        mapped = korean_topic_to_stock_queries(q)
        en_query = mapped[0] if mapped else "martial arts"
        ko_direct = True
    seen: set = set()
    out: List[Dict[str, Any]] = []
    errors: List[str] = []
    if px_key:
        try:
            hits = search_pixabay_videos(q if ko_direct else en_query, px_key, per_page=12, lang="ko" if ko_direct else "en")
            if ko_direct and not hits:
                hits = search_pixabay_videos(en_query, px_key, per_page=12)
            for h in hits:
                if h["id"] not in seen:
                    seen.add(h["id"])
                    out.append(h)
        except Exception as ex:
            errors.append(f"Pixabay: {ex}")
    if pe_key:
        try:
            for h in search_pexels_videos(en_query, pe_key, per_page=12):
                if h["id"] not in seen:
                    seen.add(h["id"])
                    out.append(h)
        except Exception as ex:
            errors.append(f"Pexels: {ex}")
    out = out[: max(1, int(limit))]
    if not out:
        return [], ("검색 실패: " + "; ".join(errors)) if errors else "조건에 맞는 안전한 후보가 없습니다. 다른 검색어를 써보세요."
    return out, f"✅ {len(out)}개 후보 — 눈으로 확인 후 [이 영상 선택]을 누르세요 (선택한 1개만 다운로드)"


def fetch_stock_thumbnail_b64(thumbnail_url: str, cache_id: str) -> str:
    """Return base64 JPEG of a candidate thumbnail (cached on disk). '' on failure."""
    import base64

    if not thumbnail_url or not thumbnail_url.startswith("https://"):
        return ""
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(cache_id))[:60] or "thumb"
    path = os.path.join(_sub_dir("thumbs"), f"{safe_id}.jpg")
    if not (os.path.isfile(path) and os.path.getsize(path) > 500):
        if not _download_file(thumbnail_url, path):
            return ""
    try:
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except OSError:
        return ""


def download_stock_video_candidate(candidate: Dict[str, Any]) -> str:
    """Download exactly the one candidate the user picked. Returns local mp4 path or ''."""
    cid = re.sub(r"[^A-Za-z0-9_-]", "_", str(candidate.get("id") or ""))
    url = str(candidate.get("url") or "")
    if not cid or not url.startswith("https://"):
        return ""
    dest = os.path.join(_sub_dir("videos"), f"{cid}.mp4")
    if os.path.isfile(dest) and os.path.getsize(dest) > 2048:
        return dest
    return dest if _download_file(url, dest) else ""


def _load_video_index() -> Dict[str, Any]:
    path = os.path.join(_sub_dir("videos"), "stock_index.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_video_index(data: Dict[str, Any]) -> None:
    path = os.path.join(_sub_dir("videos"), "stock_index.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def pick_free_stock_video(
    topic: str,
    body: str = "",
    allow_remote: bool = True,
    exclude_paths: Optional[Sequence[str]] = None,
) -> str:
    """Return a cached/downloaded free stock MP4 path matching the topic, or "" when unavailable."""
    _RATE_LIMITED.clear()
    excl = {os.path.abspath(p) for p in (exclude_paths or []) if p}
    queries = korean_topic_to_stock_queries(topic, body)
    index = _load_video_index()
    for q in queries:
        for rec in (index.get(q) or []):
            p = str(rec.get("path") or "")
            if p and os.path.isfile(p) and os.path.abspath(p) not in excl:
                return p
    if not allow_remote:
        return ""
    keys = _load_keys()
    vid_dir = _sub_dir("videos")
    for q in queries:
        for provider, key, fn in (
            ("pixabay", keys.get("pixabay_api_key", ""), search_pixabay_videos),
            ("pexels", keys.get("pexels_api_key", ""), search_pexels_videos),
        ):
            if not key:
                continue
            try:
                hits = fn(q, key)
            except Exception as ex:
                print(f"[Step 2] [StockMedia] {provider} 검색 실패: {ex} (상태: 실패)")
                continue
            for h in hits[:3]:
                if _RATE_LIMITED.is_set():
                    return ""
                dest = os.path.join(vid_dir, f"{h['id']}.mp4")
                if os.path.abspath(dest) in excl:
                    continue
                if os.path.isfile(dest) or _download_file(h["url"], dest):
                    index.setdefault(q, []).append({"path": dest, "provider": provider, "id": h["id"]})
                    _save_video_index(index)
                    return dest
    return ""


def test_stock_api_key(provider: str, api_key: str) -> Tuple[bool, str]:
    """Light 1-request connectivity test for 'pixabay' / 'pexels' / 'giphy'."""
    prov = str(provider or "").strip().lower()
    key = str(api_key or "").strip()
    if not key:
        return False, "키가 비어 있습니다."
    try:
        if prov == "pixabay":
            res = search_pixabay_videos("kids", key, per_page=3)
            return (True, f"Pixabay 연결 정상 (영상 {len(res)}건 조회)") if res else (False, "조회 결과가 없습니다. 키를 확인하세요.")
        if prov == "pexels":
            res = search_pexels_videos("kids", key, per_page=3)
            return (True, f"Pexels 연결 정상 (영상 {len(res)}건 조회)") if res else (False, "조회 결과가 없습니다. 키를 확인하세요.")
        if prov == "giphy":
            params = urllib.parse.urlencode({"api_key": key, "q": "thumbs up", "limit": 1, "rating": "g"})
            data = _http_get_json(f"https://api.giphy.com/v1/stickers/search?{params}")
            return (True, "GIPHY 연결 정상") if data.get("data") else (False, "조회 결과가 없습니다. 키를 확인하세요.")
    except Exception as ex:
        return False, f"연결 실패: {ex}"
    return False, "알 수 없는 제공자입니다."
