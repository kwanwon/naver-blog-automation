# -*- coding: utf-8 -*-
"""Pillow-based 9:16 photo framing, safe-zone Korean caption overlays, and outro cards."""

from __future__ import annotations

import os
import re
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from modules.sns.media_utils import resolve_korean_font
from modules.sns.models import OutroConfig

_THEME_HIGHLIGHT_COLORS = {
    "action": (250, 204, 21, 255),   # electric yellow
    "news": (253, 224, 71, 255),     # breaking yellow
    "kids": (103, 232, 249, 255),    # bright cyan
    "series": (251, 191, 36, 255),   # warm gold
}

_THEME_STROKE_COLORS = {
    "action": (0, 0, 0, 245),
    "news": (0, 0, 0, 250),
    "kids": (15, 23, 42, 245),
    "series": (15, 23, 42, 245),
}

_THEME_ACCENT_BAR_COLORS = {
    "action": (249, 115, 22, 255),   # vibrant orange
    "news": (220, 38, 38, 255),      # breaking red
    "kids": (20, 184, 166, 255),     # bright teal
    "series": (245, 158, 11, 255),   # warm gold
}

TOP_TICKER_Y = 52
TOP_TICKER_HEIGHT = 92

_THEME_TICKER_STYLES = {
    "series": {
        "bg": (250, 204, 21, 252),
        "rail": (15, 23, 42, 235),
        "text": (15, 23, 42, 255),
        "star": (180, 28, 28, 255),
        "stroke": None,
    },
    "action": {
        "bg": (249, 115, 22, 252),
        "rail": (254, 240, 138, 245),
        "text": (255, 255, 255, 255),
        "star": (254, 240, 138, 255),
        "stroke": (15, 23, 42, 210),
    },
    "kids": {
        "bg": (20, 184, 166, 252),
        "rail": (253, 224, 71, 245),
        "text": (255, 255, 255, 255),
        "star": (253, 224, 71, 255),
        "stroke": (15, 23, 42, 210),
    },
    "news": {
        "bg": (220, 38, 38, 252),
        "rail": (253, 224, 71, 245),
        "text": (255, 255, 255, 255),
        "star": (253, 224, 71, 255),
        "stroke": (0, 0, 0, 220),
    },
}

_NARRATION_STOPWORDS = frozenset({
    "그리고", "하지만", "그래서", "정말", "매우", "바로", "가장", "이렇게",
    "있습니다", "됩니다", "합니다", "거죠", "이죠", "때문", "수", "것",
    "다음", "오늘", "지금", "모두", "함께", "그대로",
})


def _even(value: float) -> int:
    iv = int(round(value))
    return iv if iv % 2 == 0 else iv + 1


def _load_font(size: int, bold: bool = True, preferred_path: str = "") -> ImageFont.FreeTypeFont:
    try:
        font_path, font_index = resolve_korean_font(bold=bold, preferred_path=preferred_path)
        return ImageFont.truetype(font_path, size=size, index=font_index)
    except (FileNotFoundError, OSError):
        return ImageFont.load_default()


def _rounded_mask(size: Tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle([(0, 0), (size[0] - 1, size[1] - 1)], radius=radius, fill=255)
    return mask


def _cover_resize(img: Image.Image, target_w: int, target_h: int, y_bias: float = 0.5) -> Image.Image:
    src_w, src_h = img.size
    scale = max(target_w / float(src_w), target_h / float(src_h))
    new_w = max(target_w, int(round(src_w * scale)))
    new_h = max(target_h, int(round(src_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = max(0, (new_w - target_w) // 2)
    top = max(0, int(round((new_h - target_h) * y_bias)))
    top = min(top, max(0, new_h - target_h))
    return resized.crop((left, top, left + target_w, top + target_h))


def prepare_photo_canvas(
    image_path: str,
    width: int = 1080,
    height: int = 1920,
    scale_factor: float = 1.12,
) -> Image.Image:
    """Build an oversized 9:16 RGB canvas ready for smooth FFmpeg zoompan motion."""
    cw = _even(width * scale_factor)
    ch = _even(height * scale_factor)

    with Image.open(image_path) as raw:
        img = ImageOps.exif_transpose(raw).convert("RGB")

    src_w, src_h = img.size
    aspect = src_w / float(max(1, src_h))

    if aspect <= 0.60:
        # Already 9:16 portrait (e.g. rendered investigative evidence card): pass through edge-to-edge
        return _cover_resize(img, cw, ch, y_bias=0.5)

    if aspect <= 0.78:
        # Portrait photo: fill canvas with upward crop bias so faces/heads stay clear
        return _cover_resize(img, cw, ch, y_bias=0.38)

    # Landscape or square photo: blurred ambient backdrop + larger centered vertical-friendly panel
    bg = _cover_resize(img, cw, ch, y_bias=0.5).filter(ImageFilter.GaussianBlur(radius=30))
    scrim = Image.new("RGB", (cw, ch), (10, 15, 28))
    bg = Image.blend(bg, scrim, alpha=0.45)

    fg_w = int(cw * 0.94)
    target_aspect = max(1.08, min(aspect, 1.32))
    fg_h = min(int(ch * 0.428), max(2, int(round(fg_w / target_aspect))))
    fg = _cover_resize(img, fg_w, fg_h, y_bias=0.45)

    radius = max(16, int(round(26 * scale_factor)))
    fg_rgba = fg.convert("RGBA")
    fg_rgba.putalpha(_rounded_mask((fg_w, fg_h), radius=radius))

    # Crisp thin border for visual separation
    border_draw = ImageDraw.Draw(fg_rgba)
    border_draw.rounded_rectangle(
        [(0, 0), (fg_w - 1, fg_h - 1)],
        radius=radius,
        outline=(255, 255, 255, 110),
        width=max(2, int(round(2 * scale_factor))),
    )

    # Soft shadow behind the framed photo
    pad = 36
    shadow_layer = Image.new("RGBA", (fg_w + pad * 2, fg_h + pad * 2), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    shadow_draw.rounded_rectangle(
        [(pad, pad + 8), (pad + fg_w, pad + fg_h + 8)],
        radius=radius,
        fill=(0, 0, 0, 155),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=18))

    fg_x = (cw - fg_w) // 2
    fg_y = max(int(ch * 0.222), int(ch * 0.432) - fg_h // 2)

    canvas = bg.convert("RGBA")
    canvas.alpha_composite(shadow_layer, dest=(fg_x - pad, fg_y - pad))
    canvas.alpha_composite(fg_rgba, dest=(fg_x, fg_y))
    return canvas.convert("RGB")


def _measure_text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> float:
    bbox = draw.textbbox((0, 0), text, font=font)
    return float(bbox[2] - bbox[0])


def wrap_korean_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 2,
) -> List[str]:
    """Wrap Korean text cleanly by spaces with character-level fallback."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return []

    lines: List[str] = []
    current = ""

    for word in cleaned.split(" "):
        candidate = f"{current} {word}".strip() if current else word
        if _measure_text_width(draw, candidate, font) <= max_width:
            current = candidate
            continue

        if current:
            lines.append(current)
            current = ""
            if len(lines) >= max_lines:
                break

        if _measure_text_width(draw, word, font) <= max_width:
            current = word
        else:
            # Break overly long token by characters
            buf = ""
            for ch in word:
                if _measure_text_width(draw, buf + ch, font) <= max_width:
                    buf += ch
                else:
                    if buf:
                        lines.append(buf)
                    buf = ch
                    if len(lines) >= max_lines:
                        buf = ""
                        break
            current = buf

    if current and len(lines) < max_lines:
        lines.append(current)

    return lines[:max_lines]


def _draw_progress_bar(
    draw: ImageDraw.ImageDraw,
    width: int,
    scene_index: int,
    total_scenes: int,
) -> None:
    total = max(1, total_scenes)
    bar_x0 = 64
    bar_x1 = width - 64
    bar_y = 20
    bar_h = 8
    gap = 10
    total_gaps = gap * max(0, total - 1)
    seg_w = max(12.0, (bar_x1 - bar_x0 - total_gaps) / float(total))

    for i in range(total):
        x0 = int(round(bar_x0 + i * (seg_w + gap)))
        x1 = int(round(x0 + seg_w))
        if i < scene_index:
            color = (245, 158, 11, 240)
        elif i == scene_index:
            color = (255, 255, 255, 250)
        else:
            color = (255, 255, 255, 85)
        draw.rounded_rectangle([(x0, bar_y), (x1, bar_y + bar_h)], radius=4, fill=color)


def _fit_single_line_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    start_size: int,
    min_size: int,
    font_path: str,
) -> ImageFont.FreeTypeFont:
    for size in range(start_size, min_size - 1, -2):
        font = _load_font(size=size, bold=True, preferred_path=font_path)
        if _measure_text_width(draw, text, font) <= max_width:
            return font
    return _load_font(size=min_size, bold=True, preferred_path=font_path)


_EMOJI_STRIP_RE = re.compile(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F\u200D]+")


def _clean_render_text(text: str) -> str:
    """Remove unsupported emoji/symbol codepoints so Pillow never renders tofu boxes."""
    stripped = _EMOJI_STRIP_RE.sub("", str(text or ""))
    return " ".join(stripped.strip().split())


def _parse_highlight_words(text: str) -> List[Tuple[str, bool]]:
    """Tokenize text into (word, is_highlighted) preserving *highlighted* spans."""
    cleaned = _clean_render_text(text)
    if not cleaned:
        return []
    tokens: List[Tuple[str, bool]] = []
    # Split preserving *...* spans
    parts = re.split(r"(\*[^*]+\*)", cleaned)
    for part in parts:
        if not part:
            continue
        is_hl = part.startswith("*") and part.endswith("*") and len(part) >= 2
        inner = part[1:-1] if is_hl else part
        for word in inner.strip().split(" "):
            if word:
                tokens.append((word, is_hl))
    return tokens


def _auto_highlight_narration_chunk(text: str) -> str:
    """Wrap 1 focal keyword/number token with *...* for subtle gold accent inside narration subtitles."""
    clean = " ".join(str(text or "").strip().split())
    if not clean or "*" in clean:
        return clean

    words = clean.split(" ")
    if not words:
        return clean

    # 1. Prefer numeric/counter token (e.g. '1초', '3가지', '90%') + at most 1 focal word
    digit_idx = -1
    for i, w in enumerate(words):
        stripped = w.strip(".,!?\"'()[]")
        if re.search(r"\d+[가-힣%]+", stripped):
            digit_idx = i
            break

    if digit_idx >= 0:
        words[digit_idx] = f"*{words[digit_idx]}*"
        return " ".join(words)

    # 2. Pick 1 high-impact Korean content word near center/front of chunk
    center_f = (len(words) - 1) / 2.0
    best_idx = -1
    best_score = -1.0
    for i, w in enumerate(words):
        core = re.sub(r"[^가-힣0-9A-Za-z]", "", w)
        if len(core) < 2 or core in _NARRATION_STOPWORDS:
            continue
        # Skip plain sentence-final polite endings if other content words exist
        is_final_verb = (i == len(words) - 1) and bool(re.search(r"(습니다|합니다|됩니다|거죠|이죠|세요|네요)$", core))
        score = min(len(core), 5) * 2.0 - abs(i - center_f) * 0.6 - (3.0 if is_final_verb else 0.0)
        if score > best_score:
            best_score = score
            best_idx = i

    if best_idx >= 0:
        words[best_idx] = f"*{words[best_idx]}*"
    return " ".join(words)


def _wrap_rich_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 2,
    auto_highlight_last_line: bool = True,
) -> List[List[Tuple[str, bool]]]:
    """Wrap *highlighted* text into lines without splitting highlight semantics."""
    words = _parse_highlight_words(text)
    if not words:
        return []

    lines: List[List[Tuple[str, bool]]] = []
    current_line: List[Tuple[str, bool]] = []

    for word, is_hl in words:
        candidate_str = " ".join([w for w, _ in current_line] + [word])
        if _measure_text_width(draw, candidate_str, font) <= max_width:
            current_line.append((word, is_hl))
            continue

        if current_line:
            lines.append(current_line)
            current_line = []
            if len(lines) >= max_lines:
                break

        if _measure_text_width(draw, word, font) <= max_width:
            current_line = [(word, is_hl)]
        else:
            # Split long token cleanly
            buf = ""
            for ch in word:
                if _measure_text_width(draw, buf + ch, font) <= max_width:
                    buf += ch
                else:
                    if buf:
                        lines.append([(buf, is_hl)])
                    buf = ch
                    if len(lines) >= max_lines:
                        buf = ""
                        break
            current_line = [(buf, is_hl)] if buf else []

    if current_line and len(lines) < max_lines:
        lines.append(current_line)

    # Auto-highlight second line if the author didn't provide explicit *...* markers
    if auto_highlight_last_line:
        has_explicit_hl = any(hl for line in lines for _, hl in line)
        if not has_explicit_hl and len(lines) >= 2:
            lines[-1] = [(w, True) for w, _ in lines[-1]]

    return lines[:max_lines]


def _draw_top_vignette(
    overlay: Image.Image,
    height_px: int = 480,
    max_alpha: int = 135,
    start_y: int = 0,
) -> None:
    """Draw a smooth top dark gradient without any hard seam."""
    w, h = overlay.size
    y0 = max(0, int(start_y))
    grad_h = max(1, min(h - y0, height_px - y0))
    strip = Image.new("RGBA", (1, grad_h), (0, 0, 0, 0))
    px = strip.load()
    for y in range(grad_h):
        if y0 > 0 and y < 28:
            # Smooth fade-in from 0 alpha just below progress bar strip
            t_in = y / 28.0
            ratio = 1.0 - (y / float(max(1, grad_h - 1)))
            alpha = int(round(max_alpha * t_in * (ratio ** 1.3)))
        else:
            ratio = 1.0 - (y / float(max(1, grad_h - 1)))
            alpha = int(round(max_alpha * (ratio ** 1.4)))
        px[0, y] = (8, 12, 22, alpha)
    scaled = strip.resize((w, grad_h), Image.Resampling.BILINEAR)
    overlay.alpha_composite(scaled, dest=(0, y0))


def _draw_bottom_vignette(overlay: Image.Image, start_y: int = 1140, max_alpha: int = 165) -> None:
    """Draw a smooth vertical dark gradient in the lower safe area for high subtitle contrast."""
    w, h = overlay.size
    grad_h = max(1, h - start_y)
    strip = Image.new("RGBA", (1, grad_h), (0, 0, 0, 0))
    px = strip.load()
    for y in range(grad_h):
        ratio = y / float(max(1, grad_h - 1))
        alpha = int(round(max_alpha * (ratio ** 1.35)))
        px[0, y] = (8, 12, 22, alpha)
    scaled = strip.resize((w, grad_h), Image.Resampling.BILINEAR)
    overlay.alpha_composite(scaled, dest=(0, start_y))


def _draw_stroked_rich_lines(
    draw: ImageDraw.ImageDraw,
    lines: List[List[Tuple[str, bool]]],
    font: ImageFont.FreeTypeFont,
    center_x: int,
    start_y: int,
    normal_fill: Tuple[int, int, int, int],
    hl_fill: Tuple[int, int, int, int],
    stroke_fill: Tuple[int, int, int, int],
    stroke_width: int = 8,
    line_gap: int = 18,
) -> int:
    cur_y = start_y
    for line in lines:
        plain_str = " ".join(w for w, _ in line)
        bb = draw.textbbox((0, 0), plain_str, font=font)
        total_w = draw.textlength(plain_str, font=font)
        line_h = bb[3] - bb[1]
        cur_x = center_x - total_w / 2.0
        draw_y = cur_y - bb[1]

        for idx, (word, is_hl) in enumerate(line):
            token = word if idx == len(line) - 1 else f"{word} "
            fill = hl_fill if is_hl else normal_fill
            # Soft shadow + crisp thick outline
            draw.text(
                (cur_x + 3, draw_y + 4),
                token,
                font=font,
                fill=(0, 0, 0, 150),
                stroke_width=stroke_width,
                stroke_fill=(0, 0, 0, 150),
            )
            draw.text(
                (cur_x, draw_y),
                token,
                font=font,
                fill=fill,
                stroke_width=stroke_width,
                stroke_fill=stroke_fill,
            )
            cur_x += draw.textlength(token, font=font)

        cur_y += line_h + line_gap
    return cur_y


def _draw_pill_badge(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    center_x: int,
    y: int,
    bg_fill: Tuple[int, int, int, int],
    text_fill: Tuple[int, int, int, int],
    outline_fill: Optional[Tuple[int, int, int, int]] = None,
    pad_x: int = 34,
    pad_y: int = 16,
    radius: int = 999,
) -> int:
    bb = draw.textbbox((0, 0), text, font=font)
    tw = bb[2] - bb[0]
    th = bb[3] - bb[1]
    pw = min(940, tw + pad_x * 2)
    ph = th + pad_y * 2
    x0 = int(round(center_x - pw / 2.0))
    y0 = y
    draw.rounded_rectangle(
        [(x0, y0), (x0 + pw, y0 + ph)],
        radius=min(radius, ph // 2),
        fill=bg_fill,
        outline=outline_fill,
        width=2 if outline_fill else 0,
    )
    tx = x0 + (pw - tw) // 2 - bb[0]
    ty = y0 + (ph - th) // 2 - bb[1]
    draw.text((tx, ty), text, font=font, fill=text_fill)
    return y0 + ph


def _draw_top_headline_2line(
    draw: ImageDraw.ImageDraw,
    text: str,
    width: int,
    norm_theme: str,
    font_path: str,
    start_sizes: Tuple[int, ...] = (94, 86, 78, 70, 62, 54, 46),
    top_y_2line: int = 168,
    top_y_1line: int = 224,
    stroke_width: int = 12,
) -> int:
    """Render a giant, thumbnail-grade 2-line Korean top headline cleanly above y=414."""
    clean = _clean_render_text(text)
    if not clean:
        return top_y_1line

    total_words = len(_parse_highlight_words(clean))
    max_w = width - 72
    line_gap = 20
    chosen_font = _load_font(size=start_sizes[-1], bold=True, preferred_path=font_path)
    chosen_lines = _wrap_rich_lines(draw, clean, chosen_font, max_width=max_w, max_lines=2)

    for sz in start_sizes:
        cand_font = _load_font(size=sz, bold=True, preferred_path=font_path)
        cand_lines = _wrap_rich_lines(draw, clean, cand_font, max_width=max_w, max_lines=2)
        rendered_words = sum(len(ln) for ln in cand_lines)
        if not (cand_lines and rendered_words >= total_words):
            continue
        est_h = 0
        for li, ln in enumerate(cand_lines):
            plain = " ".join(w for w, _ in ln)
            lbb = draw.textbbox((0, 0), plain, font=cand_font)
            est_h += (lbb[3] - lbb[1])
            if li + 1 < len(cand_lines):
                est_h += line_gap
        if len(cand_lines) == 1 or est_h <= 242:
            chosen_font = cand_font
            chosen_lines = cand_lines
            break

    if not chosen_lines:
        return top_y_1line

    # Balance 1 overly wide line or 1-word trailing orphan into 2 even lines for designer-grade top framing
    if len(chosen_lines) == 1 and len(chosen_lines[0]) >= 4:
        toks = chosen_lines[0]
        mid = (len(toks) + 1) // 2
        l1 = [(w, False) for w, _ in toks[:mid]]
        l2 = [(w, True) for w, _ in toks[mid:]]
        if (
            _measure_text_width(draw, " ".join(w for w, _ in l1), chosen_font) <= max_w
            and _measure_text_width(draw, " ".join(w for w, _ in l2), chosen_font) <= max_w
        ):
            chosen_lines = [l1, l2]
    elif len(chosen_lines) == 2 and len(chosen_lines[1]) == 1 and total_words >= 4:
        flat = chosen_lines[0] + chosen_lines[1]
        mid = (len(flat) + 1) // 2
        l1 = [(w, False) for w, _ in flat[:mid]]
        l2 = [(w, True) for w, _ in flat[mid:]]
        if (
            _measure_text_width(draw, " ".join(w for w, _ in l1), chosen_font) <= max_w
            and _measure_text_width(draw, " ".join(w for w, _ in l2), chosen_font) <= max_w
        ):
            chosen_lines = [l1, l2]

    y0 = top_y_2line if len(chosen_lines) >= 2 else top_y_1line
    return _draw_stroked_rich_lines(
        draw,
        chosen_lines,
        chosen_font,
        center_x=width // 2,
        start_y=y0,
        normal_fill=(255, 255, 255, 255),
        hl_fill=_THEME_HIGHLIGHT_COLORS[norm_theme],
        stroke_fill=_THEME_STROKE_COLORS[norm_theme],
        stroke_width=stroke_width,
        line_gap=line_gap,
    )


def render_top_ticker_strip(
    text: str,
    width: int = 1080,
    bar_height: int = TOP_TICKER_HEIGHT,
    theme: str = "action",
    font_path: str = "",
) -> Tuple[Image.Image, int]:
    """Render a seamless horizontal scrolling marquee strip (overlay text only) for top ticker band."""
    clean = _clean_render_text(text).replace("*", "") or "라이온 체육관 · 성장 & 바른자세 가이드"
    norm_theme = theme if theme in _THEME_TICKER_STYLES else "action"
    t_style = _THEME_TICKER_STYLES[norm_theme]
    unit_text = f"   ★   {clean}   "

    font_size = max(24, int(round(bar_height * 0.50)))
    t_font = _load_font(size=font_size, bold=True, preferred_path=font_path)
    tmp_draw = ImageDraw.Draw(Image.new("RGBA", (10, 10), (0, 0, 0, 0)))
    unit_w = max(320, int(round(tmp_draw.textlength(unit_text, font=t_font))) + 24)
    repeats = max(2, int((width + unit_w * 2) // unit_w) + 1)
    loop_w = unit_w
    total_w = unit_w * repeats

    strip = Image.new("RGBA", (total_w, bar_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(strip)

    star_txt = "★"
    star_w = int(round(draw.textlength(star_txt, font=t_font)))
    star_color = t_style["star"]
    text_color = t_style["text"]
    stroke_c = t_style["stroke"]
    bb = draw.textbbox((0, 0), clean, font=t_font)
    text_y = (bar_height - (bb[3] - bb[1])) // 2 - bb[1]
    gap_px = max(18, int(round(font_size * 0.45)))

    for idx in range(repeats):
        base_x = idx * unit_w + 22
        if stroke_c:
            draw.text((base_x, text_y), star_txt, font=t_font, fill=star_color, stroke_width=2, stroke_fill=stroke_c)
            draw.text((base_x + star_w + gap_px, text_y), clean, font=t_font, fill=text_color, stroke_width=3, stroke_fill=stroke_c)
        else:
            draw.text((base_x, text_y), star_txt, font=t_font, fill=star_color)
            draw.text((base_x + star_w + gap_px, text_y), clean, font=t_font, fill=text_color)

    return strip, loop_w


def _draw_top_ticker_ribbon_bg(
    draw: ImageDraw.ImageDraw,
    width: int,
    norm_theme: str,
    y0: int = TOP_TICKER_Y,
    height_px: int = TOP_TICKER_HEIGHT,
) -> int:
    """Draw a bold high-contrast top broadcast ribbon with dark/gold rails."""
    t_style = _THEME_TICKER_STYLES.get(norm_theme, _THEME_TICKER_STYLES["action"])
    draw.rectangle([(0, y0 + height_px), (width, y0 + height_px + 8)], fill=(0, 0, 0, 95))
    draw.rectangle([(0, y0), (width, y0 + height_px)], fill=t_style["bg"])
    draw.rectangle([(0, y0), (width, y0 + 5)], fill=t_style["rail"])
    draw.rectangle([(0, y0 + height_px - 5), (width, y0 + height_px)], fill=t_style["rail"])
    return y0 + height_px


def _draw_key_point_banner(
    draw: ImageDraw.ImageDraw,
    badge_label: str,
    takeaway_text: str,
    center_x: int,
    y: int,
    norm_theme: str,
    font_path: str,
) -> int:
    """Draw a large, unmissable 핵심 N banner directly beneath the framed photo and above subtitles."""
    box_w = 900
    box_h = 84
    bx0 = center_x - box_w // 2
    by0 = y
    accent = _THEME_ACCENT_BAR_COLORS[norm_theme]
    hl_c = _THEME_HIGHLIGHT_COLORS[norm_theme]

    draw.rounded_rectangle(
        [(bx0 + 3, by0 + 5), (bx0 + box_w + 3, by0 + box_h + 5)],
        radius=20,
        fill=(0, 0, 0, 130),
    )
    draw.rounded_rectangle(
        [(bx0, by0), (bx0 + box_w, by0 + box_h)],
        radius=20,
        fill=(15, 23, 42, 238),
        outline=accent,
        width=3,
    )

    b_font = _load_font(size=30, bold=True, preferred_path=font_path)
    b_bb = draw.textbbox((0, 0), badge_label, font=b_font)
    bw = (b_bb[2] - b_bb[0]) + 34
    bh = (b_bb[3] - b_bb[1]) + 20
    px0 = bx0 + 18
    py0 = by0 + (box_h - bh) // 2
    draw.rounded_rectangle([(px0, py0), (px0 + bw, py0 + bh)], radius=13, fill=accent)
    draw.text(
        (px0 + 17 - b_bb[0], py0 + 10 - b_bb[1]),
        badge_label,
        font=b_font,
        fill=(15, 23, 42, 255) if norm_theme in ("action", "series") else (255, 255, 255, 255),
    )

    msg = _clean_render_text(takeaway_text).replace("*", "") or "라이온 체육관 · 바른 자세 성장 가이드"
    avail_w = (bx0 + box_w - 22) - (px0 + bw + 18)
    t_font = _fit_single_line_font(draw, msg, max_width=avail_w, start_size=38, min_size=26, font_path=font_path)
    if _measure_text_width(draw, msg, t_font) > avail_w:
        while len(msg) > 4 and _measure_text_width(draw, msg + "…", t_font) > avail_w:
            msg = msg[:-1]
        msg = msg.rstrip() + "…"
    t_bb = draw.textbbox((0, 0), msg, font=t_font)
    tx = px0 + bw + 18 - t_bb[0]
    ty = by0 + (box_h - (t_bb[3] - t_bb[1])) // 2 - t_bb[1]
    draw.text((tx, ty), msg, font=t_font, fill=hl_c)
    return by0 + box_h


def render_caption_overlay(
    width: int = 1080,
    height: int = 1920,
    caption: str = "",
    hook_text: str = "",
    scene_index: int = 0,
    total_scenes: int = 1,
    font_path: str = "",
    theme: str = "action",
    series_name: str = "",
    episode_number: int = 0,
    ending_cta: str = "",
    source_note: str = "",
    is_last_scene: bool = False,
    is_text_card: bool = False,
    total_episodes: int = 0,
    show_progress_bar: bool = False,
    is_narration_sub: bool = False,
    bottom_tag: str = "",
    show_top_ticker: bool = True,
    static_ticker_text: str = "",
) -> Image.Image:
    """Render an RGBA transparent overlay with top ticker ribbon, 2-line headline, big 핵심 N banner, and lower subtitles."""
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    _draw_top_vignette(overlay, height_px=470, max_alpha=205, start_y=36)
    _draw_bottom_vignette(overlay, start_y=int(height * 0.62), max_alpha=185)
    draw = ImageDraw.Draw(overlay)

    if show_progress_bar:
        _draw_progress_bar(draw, width, scene_index, total_scenes)

    norm_theme = theme if theme in _THEME_HIGHLIGHT_COLORS else "action"
    hook_clean = _clean_render_text(hook_text)
    if episode_number > 0 and total_episodes > 1:
        ep_badge = f"EP.{episode_number:02d}/{total_episodes:02d}"
    elif episode_number > 0:
        ep_badge = f"EP.{episode_number:02d}"
    else:
        ep_badge = ""

    ribbon_bottom = TOP_TICKER_Y
    if show_top_ticker:
        ribbon_bottom = _draw_top_ticker_ribbon_bg(
            draw, width, norm_theme, y0=TOP_TICKER_Y, height_px=TOP_TICKER_HEIGHT
        )
        if static_ticker_text:
            strip_im, _ = render_top_ticker_strip(
                static_ticker_text,
                width=width,
                bar_height=TOP_TICKER_HEIGHT,
                theme=norm_theme,
                font_path=font_path,
            )
            overlay.alpha_composite(strip_im.crop((0, 0, width, TOP_TICKER_HEIGHT)), dest=(0, TOP_TICKER_Y))

    # 1. Top Header Area per Theme directly beneath ticker ribbon (No EP.01/EP.02 pills for kids/series/action)
    if norm_theme == "news":
        tag_text = f"LIVE · 합기도 뉴스  {ep_badge}".strip()
        tag_font = _load_font(size=28, bold=True, preferred_path=font_path)
        tag_bottom = _draw_pill_badge(
            draw,
            tag_text,
            tag_font,
            center_x=width // 2,
            y=(ribbon_bottom + 12) if show_top_ticker else 72,
            bg_fill=(220, 38, 38, 240),
            text_fill=(255, 255, 255, 255),
            pad_x=26,
            pad_y=9,
            radius=14,
        )
        if hook_clean:
            _draw_top_headline_2line(
                draw,
                hook_clean,
                width=width,
                norm_theme=norm_theme,
                font_path=font_path,
                start_sizes=(76, 68, 60, 52, 44),
                top_y_2line=tag_bottom + 14,
                top_y_1line=tag_bottom + 28,
                stroke_width=10,
            )
    else:
        top_title = hook_clean or _clean_render_text(series_name)
        if top_title:
            _draw_top_headline_2line(
                draw,
                top_title,
                width=width,
                norm_theme=norm_theme,
                font_path=font_path,
                start_sizes=(94, 86, 78, 70, 62, 54, 46),
                top_y_2line=(ribbon_bottom + 24) if show_top_ticker else 128,
                top_y_1line=(ribbon_bottom + 72) if show_top_ticker else 196,
                stroke_width=12,
            )

    safe_center_x = width // 2 - 22  # Leaves generous clearance for right-side Reels/Shorts icons

    # 2. Big, unmissable 핵심 N banner right below the framed photo / edu card (y=1264..1348)
    if norm_theme != "news":
        takeaway_label = f"핵심 {scene_index + 1}" if norm_theme == "series" else f"포인트 {scene_index + 1}"
        takeaway_msg = bottom_tag or (series_name or "라이온 체육관 · 바른 자세 성장 가이드")
        _draw_key_point_banner(
            draw,
            badge_label=takeaway_label,
            takeaway_text=takeaway_msg,
            center_x=safe_center_x,
            y=1264,
            norm_theme=norm_theme,
            font_path=font_path,
        )

    # 3. Safe-zone narration subtitle card directly underneath 핵심 N (y=1368..1548)
    cap_clean = " ".join((caption or "").strip().split())
    cap_bottom_y = 1520

    if cap_clean:
        if norm_theme == "news":
            if is_text_card:
                cap_font = _load_font(size=36, bold=True, preferred_path=font_path)
                rich_lines = _wrap_rich_lines(draw, cap_clean, cap_font, max_width=790, max_lines=2)
                line_h = 44
                line_gap = 10
                box_w = 850
                by0 = 1388 if len(rich_lines) <= 1 else 1370
                box_pad = 24
            else:
                cap_font = _load_font(size=46, bold=True, preferred_path=font_path)
                rich_lines = _wrap_rich_lines(draw, cap_clean, cap_font, max_width=810, max_lines=2)
                line_h = 56
                line_gap = 14
                box_w = 880
                by0 = 1368
                box_pad = 32
            if rich_lines:
                box_h = len(rich_lines) * (line_h + line_gap) + box_pad
                bx0 = safe_center_x - box_w // 2
                draw.rounded_rectangle(
                    [(bx0, by0), (bx0 + box_w, by0 + box_h)],
                    radius=18,
                    fill=(10, 15, 28, 212 if is_text_card else 228),
                    outline=(71, 85, 105, 170),
                    width=2,
                )
                draw.rounded_rectangle(
                    [(bx0, by0 + 12), (bx0 + 10, by0 + box_h - 12)],
                    radius=4,
                    fill=(220, 38, 38, 255),
                )
                cap_bottom_y = _draw_stroked_rich_lines(
                    draw,
                    rich_lines,
                    cap_font,
                    center_x=safe_center_x + 4,
                    start_y=by0 + (18 if is_text_card else 22),
                    normal_fill=(255, 255, 255, 255),
                    hl_fill=_THEME_HIGHLIGHT_COLORS[norm_theme],
                    stroke_fill=(0, 0, 0, 220),
                    stroke_width=4,
                    line_gap=line_gap,
                )
                cap_bottom_y = max(cap_bottom_y, by0 + box_h)
        else:
            if is_narration_sub:
                cap_font = _load_font(size=46, bold=True, preferred_path=font_path)
                styled_cap = _auto_highlight_narration_chunk(cap_clean)
                rich_lines = _wrap_rich_lines(
                    draw,
                    styled_cap,
                    cap_font,
                    max_width=800,
                    max_lines=2,
                    auto_highlight_last_line=False,
                )
                if (
                    len(rich_lines) == 2
                    and (len(rich_lines[1]) == 1 or sum(len(w) for w, _ in rich_lines[1]) <= 4)
                ):
                    cap_font = _load_font(size=41, bold=True, preferred_path=font_path)
                    rich_lines = _wrap_rich_lines(
                        draw,
                        styled_cap,
                        cap_font,
                        max_width=800,
                        max_lines=2,
                        auto_highlight_last_line=False,
                    )
                if rich_lines:
                    line_h = 56 if cap_font.size >= 45 else 50
                    line_gap = 14 if cap_font.size >= 45 else 12
                    box_w = 880
                    box_pad = 30
                    box_h = len(rich_lines) * (line_h + line_gap) + box_pad
                    by0 = 1368 if len(rich_lines) >= 2 else 1394
                    bx0 = safe_center_x - box_w // 2
                    draw.rounded_rectangle(
                        [(bx0 + 4, by0 + 6), (bx0 + box_w + 4, by0 + box_h + 6)],
                        radius=20,
                        fill=(0, 0, 0, 120),
                    )
                    draw.rounded_rectangle(
                        [(bx0, by0), (bx0 + box_w, by0 + box_h)],
                        radius=20,
                        fill=(10, 15, 28, 224),
                        outline=(255, 255, 255, 85),
                        width=2,
                    )
                    draw.rounded_rectangle(
                        [(bx0 + 12, by0 + 16), (bx0 + 22, by0 + box_h - 16)],
                        radius=5,
                        fill=_THEME_ACCENT_BAR_COLORS[norm_theme],
                    )
                    cap_bottom_y = _draw_stroked_rich_lines(
                        draw,
                        rich_lines,
                        cap_font,
                        center_x=safe_center_x + 8,
                        start_y=by0 + 20,
                        normal_fill=(255, 255, 255, 255),
                        hl_fill=_THEME_HIGHLIGHT_COLORS[norm_theme],
                        stroke_fill=(0, 0, 0, 230),
                        stroke_width=5,
                        line_gap=line_gap,
                    )
                    cap_bottom_y = max(cap_bottom_y, by0 + box_h)
            else:
                font_size = 58 if norm_theme == "action" else 54
                cap_font = _load_font(size=font_size, bold=True, preferred_path=font_path)
                rich_lines = _wrap_rich_lines(draw, cap_clean, cap_font, max_width=780, max_lines=2)
                if rich_lines:
                    cap_bottom_y = _draw_stroked_rich_lines(
                        draw,
                        rich_lines,
                        cap_font,
                        center_x=safe_center_x,
                        start_y=1388,
                        normal_fill=(255, 255, 255, 255),
                        hl_fill=_THEME_HIGHLIGHT_COLORS[norm_theme],
                        stroke_fill=_THEME_STROKE_COLORS[norm_theme],
                        stroke_width=8,
                        line_gap=18,
                    )

    # 4. Comment-inducing CTA pill on the final scene (below subtitle card)
    cta_clean = _clean_render_text(ending_cta).replace("*", "")
    strip_y = min(1576, max(1552, cap_bottom_y + 18))
    if is_last_scene and cta_clean:
        cta_font = _fit_single_line_font(
            draw, cta_clean, max_width=820, start_size=34, min_size=22, font_path=font_path
        )
        _draw_pill_badge(
            draw,
            cta_clean,
            cta_font,
            center_x=safe_center_x,
            y=strip_y,
            bg_fill=(250, 204, 21, 242),
            text_fill=(15, 23, 42, 255),
            outline_fill=(255, 255, 255, 220),
            pad_x=28,
            pad_y=14,
            radius=999,
        )

    # 4. Subtle source attribution for news theme
    if norm_theme == "news" and source_note:
        src_font = _load_font(size=24, bold=False, preferred_path=font_path)
        draw.text((64, 1665), _clean_render_text(source_note)[:45], font=src_font, fill=(226, 232, 240, 210))

    return overlay


def render_thumbnail_card(
    image_path: str,
    title_text: str,
    theme: str = "action",
    badge_text: str = "",
    width: int = 1080,
    height: int = 1920,
    font_path: str = "",
    subtitle_text: str = "",
    footer_text: str = "",
) -> Image.Image:
    """Render a bold 9:16 viral cover thumbnail matching the top ribbon & giant 2-line video header."""
    base = prepare_photo_canvas(image_path, width=width, height=height, scale_factor=1.0).convert("RGBA")
    _draw_top_vignette(base, height_px=480, max_alpha=215, start_y=0)
    _draw_bottom_vignette(base, start_y=int(height * 0.64), max_alpha=195)
    draw = ImageDraw.Draw(base)

    norm_theme = theme if theme in _THEME_HIGHLIGHT_COLORS else "action"
    badge_clean = _clean_render_text(badge_text)
    foot_clean = _clean_render_text(footer_text).replace("*", "")
    if not foot_clean and norm_theme != "news":
        foot_clean = "라이온 체육관 · 성장 & 바른자세"

    ribbon_bottom = _draw_top_ticker_ribbon_bg(
        draw, width, norm_theme, y0=TOP_TICKER_Y, height_px=TOP_TICKER_HEIGHT
    )
    ribbon_txt = (
        (badge_clean if norm_theme != "news" else "")
        or foot_clean
        or "라이온 체육관 · 바른 자세 & 성장 가이드"
    )
    strip_im, _ = render_top_ticker_strip(
        ribbon_txt,
        width=width,
        bar_height=TOP_TICKER_HEIGHT,
        theme=norm_theme,
        font_path=font_path,
    )
    base.alpha_composite(strip_im.crop((0, 0, width, TOP_TICKER_HEIGHT)), dest=(0, TOP_TICKER_Y))
    draw = ImageDraw.Draw(base)

    if norm_theme == "news" and badge_clean:
        b_font = _load_font(size=30, bold=True, preferred_path=font_path)
        tag_bottom = _draw_pill_badge(
            draw,
            badge_clean,
            b_font,
            center_x=width // 2,
            y=ribbon_bottom + 14,
            bg_fill=(220, 38, 38, 245),
            text_fill=(255, 255, 255, 255),
            pad_x=30,
            pad_y=10,
            radius=16,
        )
        top_2 = tag_bottom + 14
        top_1 = tag_bottom + 30
        thumb_sizes: Tuple[int, ...] = (78, 70, 62, 54, 46)
    else:
        top_2 = ribbon_bottom + 24
        top_1 = ribbon_bottom + 72
        thumb_sizes = (96, 88, 80, 72, 64, 56, 48)

    clean_title = _clean_render_text(title_text)
    if clean_title:
        _draw_top_headline_2line(
            draw,
            clean_title,
            width=width,
            norm_theme=norm_theme,
            font_path=font_path,
            start_sizes=thumb_sizes,
            top_y_2line=top_2,
            top_y_1line=top_1,
            stroke_width=12,
        )

    # Bottom Zone below centered photo (y=1375..1640): Highlight sub-card + Dojo label pill
    sub_clean = _clean_render_text(subtitle_text).replace("*", "")
    if not sub_clean and norm_theme != "news":
        sub_clean = "끝까지 보고 집에서 바로 따라 해보세요!"
    card_bottom = 1380
    if sub_clean:
        sub_font = _load_font(size=42, bold=True, preferred_path=font_path)
        sub_lines = _wrap_rich_lines(
            draw,
            _auto_highlight_narration_chunk(sub_clean),
            sub_font,
            max_width=810,
            max_lines=2,
            auto_highlight_last_line=True,
        )
        if not sub_lines:
            sub_font = _load_font(size=34, bold=True, preferred_path=font_path)
            sub_lines = _wrap_rich_lines(draw, sub_clean, sub_font, max_width=810, max_lines=2)
        if sub_lines:
            box_w = 910
            bx0 = (width - box_w) // 2
            by0 = 1378
            box_h = len(sub_lines) * 58 + 38
            draw.rounded_rectangle(
                [(bx0, by0), (bx0 + box_w, by0 + box_h)],
                radius=22,
                fill=(15, 23, 42, 228),
                outline=(255, 255, 255, 90),
                width=2,
            )
            draw.rounded_rectangle(
                [(bx0 + 14, by0 + 18), (bx0 + 24, by0 + box_h - 18)],
                radius=5,
                fill=_THEME_ACCENT_BAR_COLORS[norm_theme],
            )
            _draw_stroked_rich_lines(
                draw,
                sub_lines,
                sub_font,
                center_x=width // 2 + 6,
                start_y=by0 + 22,
                normal_fill=(255, 255, 255, 255),
                hl_fill=_THEME_HIGHLIGHT_COLORS[norm_theme],
                stroke_fill=(0, 0, 0, 220),
                stroke_width=4,
                line_gap=14,
            )
            card_bottom = by0 + box_h

    if foot_clean:
        f_font = _fit_single_line_font(draw, foot_clean, max_width=760, start_size=30, min_size=22, font_path=font_path)
        _draw_pill_badge(
            draw,
            foot_clean,
            f_font,
            center_x=width // 2,
            y=min(1600, card_bottom + 20),
            bg_fill=(30, 41, 59, 255),
            text_fill=(253, 224, 71, 255),
            outline_fill=(245, 158, 11, 220),
            pad_x=32,
            pad_y=12,
            radius=999,
        )

    return base.convert("RGB")


def _make_vertical_gradient(
    width: int,
    height: int,
    top_rgb: Tuple[int, int, int],
    bottom_rgb: Tuple[int, int, int],
) -> Image.Image:
    grad = Image.new("RGB", (1, height))
    pixels = grad.load()
    for y in range(height):
        t = y / float(max(1, height - 1))
        r = int(round(top_rgb[0] * (1 - t) + bottom_rgb[0] * t))
        g = int(round(top_rgb[1] * (1 - t) + bottom_rgb[1] * t))
        b = int(round(top_rgb[2] * (1 - t) + bottom_rgb[2] * t))
        pixels[0, y] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
    return grad.resize((width, height), Image.Resampling.BILINEAR)


def _draw_centered_lines(
    draw: ImageDraw.ImageDraw,
    lines: List[str],
    font: ImageFont.FreeTypeFont,
    center_x: int,
    start_y: int,
    fill: Tuple[int, int, int, int],
    line_gap: int = 14,
) -> int:
    cur_y = start_y
    for line in lines:
        bb = draw.textbbox((0, 0), line, font=font)
        tw = bb[2] - bb[0]
        th = bb[3] - bb[1]
        tx = center_x - tw // 2 - bb[0]
        ty = cur_y - bb[1]
        draw.text((tx, ty), line, font=font, fill=fill)
        cur_y += th + line_gap
    return cur_y


def render_outro_card(
    outro: OutroConfig,
    width: int = 1080,
    height: int = 1920,
    font_path: str = "",
) -> Image.Image:
    """Render a clean, high-contrast dojo branding outro card in 1080x1920 RGB."""
    top_rgb = outro.bg_color
    bottom_rgb = tuple(min(255, c + 18) for c in top_rgb)  # type: ignore[assignment]
    accent = outro.accent_color

    base = _make_vertical_gradient(width, height, top_rgb, bottom_rgb).convert("RGBA")
    draw = ImageDraw.Draw(base)

    # Decorative top and bottom accent bars
    draw.rounded_rectangle([(width // 2 - 90, 260), (width // 2 + 90, 268)], radius=4, fill=(*accent, 230))
    draw.rounded_rectangle([(width // 2 - 90, 1550), (width // 2 + 90, 1558)], radius=4, fill=(*accent, 180))

    cur_y = 370
    # Optional circular logo badge
    if outro.logo_path and os.path.isfile(outro.logo_path):
        try:
            badge_size = 240
            bx0 = (width - badge_size) // 2
            by0 = cur_y
            draw.ellipse(
                [(bx0 - 8, by0 - 8), (bx0 + badge_size + 8, by0 + badge_size + 8)],
                fill=(*accent, 230),
            )
            draw.ellipse(
                [(bx0, by0), (bx0 + badge_size, by0 + badge_size)],
                fill=(255, 255, 255, 245),
            )
            with Image.open(outro.logo_path) as raw_logo:
                logo = ImageOps.exif_transpose(raw_logo).convert("RGBA")
            inner = badge_size - 16
            logo = ImageOps.fit(logo, (inner, inner), method=Image.Resampling.LANCZOS)
            circle_mask = Image.new("L", (inner, inner), 0)
            ImageDraw.Draw(circle_mask).ellipse([(0, 0), (inner - 1, inner - 1)], fill=255)
            logo_alpha = logo.getchannel("A")
            combined_alpha = Image.composite(logo_alpha, Image.new("L", (inner, inner), 0), circle_mask)
            logo.putalpha(combined_alpha)
            lx = bx0 + (badge_size - inner) // 2
            ly = by0 + (badge_size - inner) // 2
            base.alpha_composite(logo, dest=(lx, ly))
            cur_y += badge_size + 76
        except Exception:
            cur_y = 520
    else:
        cur_y = 540

    # Dojo name
    dojang_text = outro.dojang_name or "우리 도장 이야기"
    name_font = _load_font(size=64, bold=True, preferred_path=font_path)
    name_lines = wrap_korean_text(draw, dojang_text, name_font, max_width=width - 160, max_lines=2)
    cur_y = _draw_centered_lines(
        draw,
        name_lines,
        name_font,
        center_x=width // 2,
        start_y=cur_y,
        fill=(255, 255, 255, 255),
        line_gap=16,
    )
    cur_y += 22

    # Subtitle / location
    if outro.subtitle:
        sub_font = _load_font(size=36, bold=False, preferred_path=font_path)
        sub_lines = wrap_korean_text(draw, outro.subtitle, sub_font, max_width=width - 180, max_lines=2)
        cur_y = _draw_centered_lines(
            draw,
            sub_lines,
            sub_font,
            center_x=width // 2,
            start_y=cur_y,
            fill=(203, 213, 225, 255),
            line_gap=12,
        )
        cur_y += 42
    else:
        cur_y += 28

    # CTA Pill
    cta_text = outro.cta_text or "체험 수업 · 상담 문의"
    cta_font = _load_font(size=40, bold=True, preferred_path=font_path)
    cb = draw.textbbox((0, 0), cta_text, font=cta_font)
    cw_txt = cb[2] - cb[0]
    ch_txt = cb[3] - cb[1]
    pill_w = min(width - 140, cw_txt + 96)
    pill_h = ch_txt + 44
    px0 = (width - pill_w) // 2
    py0 = cur_y + 10
    draw.rounded_rectangle(
        [(px0, py0), (px0 + pill_w, py0 + pill_h)],
        radius=pill_h // 2,
        fill=(*accent, 255),
    )
    ctx = px0 + (pill_w - cw_txt) // 2 - cb[0]
    cty = py0 + (pill_h - ch_txt) // 2 - cb[1]
    draw.text((ctx, cty), cta_text, font=cta_font, fill=(15, 23, 42, 255))
    cur_y = py0 + pill_h + 44

    # Phone number
    if outro.phone:
        phone_font = _fit_single_line_font(
            draw,
            outro.phone,
            max_width=width - 160,
            start_size=56,
            min_size=38,
            font_path=font_path,
        )
        _draw_centered_lines(
            draw,
            [outro.phone],
            phone_font,
            center_x=width // 2,
            start_y=cur_y,
            fill=(253, 224, 71, 255),
        )

    return base.convert("RGB")


def _build_news_studio_backdrop(width: int, height: int) -> Image.Image:
    """Create a dark investigative broadcast studio 9:16 backdrop with subtle scanlines."""
    base = _make_vertical_gradient(width, height, (9, 14, 28), (19, 29, 52)).convert("RGBA")
    scan = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(scan)
    for y in range(0, height, 6):
        sdraw.line([(0, y), (width, y)], fill=(255, 255, 255, 6), width=1)
    # Subtle red/slate glow panel behind central evidence safe window (y=350..1210)
    sdraw.rounded_rectangle(
        [(54, 348), (width - 54, 1212)],
        radius=28,
        fill=(15, 23, 42, 215),
        outline=(51, 65, 85, 200),
        width=2,
    )
    base.alpha_composite(scan)
    return base


def render_evidence_card(
    kind: str,
    title: str = "",
    kicker: str = "",
    items: Optional[List[str]] = None,
    quote_text: str = "",
    speaker: str = "",
    left_title: str = "",
    left_body: str = "",
    right_title: str = "",
    right_body: str = "",
    evidence_image_path: str = "",
    redact_boxes: Optional[List[Tuple[float, float, float, float]]] = None,
    crop_box: Optional[Tuple[float, float, float, float]] = None,
    evidence_label: str = "",
    width: int = 1080,
    height: int = 1920,
    font_path: str = "",
) -> Image.Image:
    """Render a 1080x1920 journalistic evidence card framed cleanly inside y=350..1210."""
    base = _build_news_studio_backdrop(width, height)
    draw = ImageDraw.Draw(base)
    norm_kind = (kind or "fact_timeline").strip().lower()

    content_x0 = 96
    content_x1 = width - 96
    content_w = content_x1 - content_x0
    cur_y = 382

    kicker_clean = _clean_render_text(kicker)
    if kicker_clean:
        k_font = _load_font(size=28, bold=True, preferred_path=font_path)
        k_bb = draw.textbbox((0, 0), kicker_clean, font=k_font)
        kw = min(content_w, (k_bb[2] - k_bb[0]) + 44)
        kh = (k_bb[3] - k_bb[1]) + 20
        draw.rounded_rectangle(
            [(content_x0, cur_y), (content_x0 + kw, cur_y + kh)],
            radius=12,
            fill=(220, 38, 38, 240),
        )
        draw.text(
            (content_x0 + 22 - k_bb[0], cur_y + 10 - k_bb[1]),
            kicker_clean,
            font=k_font,
            fill=(255, 255, 255, 255),
        )
        cur_y += kh + 20

    title_clean = _clean_render_text(title)
    if title_clean:
        t_font = _load_font(size=46, bold=True, preferred_path=font_path)
        t_lines = wrap_korean_text(draw, title_clean, t_font, max_width=content_w, max_lines=2)
        for ln in t_lines:
            bb = draw.textbbox((0, 0), ln, font=t_font)
            draw.text((content_x0 - bb[0], cur_y - bb[1]), ln, font=t_font, fill=(248, 250, 252, 255))
            cur_y += (bb[3] - bb[1]) + 12
        cur_y += 16

    if norm_kind == "quote":
        panel_top = max(cur_y, 500)
        panel_bot = 1170
        draw.rounded_rectangle(
            [(content_x0, panel_top), (content_x1, panel_bot)],
            radius=22,
            fill=(23, 33, 58, 240),
            outline=(239, 68, 68, 175),
            width=2,
        )
        draw.rounded_rectangle(
            [(content_x0 + 18, panel_top + 28), (content_x0 + 30, panel_bot - 28)],
            radius=6,
            fill=(220, 38, 38, 255),
        )
        q_y = panel_top + 46
        speaker_clean = _clean_render_text(speaker)
        if speaker_clean:
            s_font = _load_font(size=32, bold=True, preferred_path=font_path)
            s_bb = draw.textbbox((0, 0), speaker_clean, font=s_font)
            sw = min(content_w - 80, (s_bb[2] - s_bb[0]) + 40)
            sh = (s_bb[3] - s_bb[1]) + 20
            draw.rounded_rectangle(
                [(content_x0 + 54, q_y), (content_x0 + 54 + sw, q_y + sh)],
                radius=12,
                fill=(250, 204, 21, 240),
            )
            draw.text(
                (content_x0 + 74 - s_bb[0], q_y + 10 - s_bb[1]),
                speaker_clean,
                font=s_font,
                fill=(15, 23, 42, 255),
            )
            q_y += sh + 34

        q_clean = _clean_render_text(quote_text)
        if q_clean:
            q_font = _load_font(size=50, bold=True, preferred_path=font_path)
            q_rich = _wrap_rich_lines(draw, q_clean, q_font, max_width=content_w - 90, max_lines=6)
            for line in q_rich:
                lx = content_x0 + 54
                for idx_w, (word, is_hl) in enumerate(line):
                    tok = word if idx_w == len(line) - 1 else f"{word} "
                    bb = draw.textbbox((0, 0), tok, font=q_font)
                    fill_c = (253, 224, 71, 255) if is_hl else (255, 255, 255, 255)
                    draw.text((lx, q_y - bb[1]), tok, font=q_font, fill=fill_c)
                    lx += draw.textlength(tok, font=q_font)
                q_y += 72

    elif norm_kind == "rule_compare":
        box_top = max(cur_y + 4, 490)
        box_h = 290
        gap_y = 28

        # Upper Blue Panel: Official Rule
        draw.rounded_rectangle(
            [(content_x0, box_top), (content_x1, box_top + box_h)],
            radius=20,
            fill=(15, 45, 78, 235),
            outline=(56, 189, 248, 210),
            width=3,
        )
        rt_font = _load_font(size=34, bold=True, preferred_path=font_path)
        rb_font = _load_font(size=38, bold=True, preferred_path=font_path)
        draw.text(
            (content_x0 + 28, box_top + 26),
            _clean_render_text(left_title or "공식 규정 기준"),
            font=rt_font,
            fill=(125, 211, 252, 255),
        )
        l_lines = wrap_korean_text(draw, _clean_render_text(left_body), rb_font, max_width=content_w - 56, max_lines=3)
        ly = box_top + 88
        for ln in l_lines:
            bb = draw.textbbox((0, 0), ln, font=rb_font)
            draw.text((content_x0 + 28 - bb[0], ly - bb[1]), ln, font=rb_font, fill=(255, 255, 255, 255))
            ly += (bb[3] - bb[1]) + 14

        # Lower Crimson Panel: Actual Handling
        bot_top = box_top + box_h + gap_y
        draw.rounded_rectangle(
            [(content_x0, bot_top), (content_x1, bot_top + box_h)],
            radius=20,
            fill=(69, 15, 28, 235),
            outline=(248, 113, 113, 220),
            width=3,
        )
        draw.text(
            (content_x0 + 28, bot_top + 26),
            _clean_render_text(right_title or "실제 현장 처리"),
            font=rt_font,
            fill=(252, 165, 165, 255),
        )
        r_lines = wrap_korean_text(draw, _clean_render_text(right_body), rb_font, max_width=content_w - 56, max_lines=3)
        ry = bot_top + 88
        for ln in r_lines:
            bb = draw.textbbox((0, 0), ln, font=rb_font)
            draw.text((content_x0 + 28 - bb[0], ry - bb[1]), ln, font=rb_font, fill=(253, 224, 71, 255))
            ry += (bb[3] - bb[1]) + 14

    elif norm_kind == "redacted_evidence" and evidence_image_path and os.path.isfile(evidence_image_path):
        with Image.open(evidence_image_path) as raw_ev:
            ev = ImageOps.exif_transpose(raw_ev).convert("RGB")
        if crop_box and len(crop_box) == 4:
            ew, eh = ev.size
            cx0 = max(0, min(ew - 2, int(round(ew * crop_box[0]))))
            cy0 = max(0, min(eh - 2, int(round(eh * crop_box[1]))))
            cx1 = max(cx0 + 2, min(ew, int(round(ew * crop_box[2]))))
            cy1 = max(cy0 + 2, min(eh, int(round(eh * crop_box[3]))))
            ev = ev.crop((cx0, cy0, cx1, cy1))

        ew, eh = ev.size
        for box in redact_boxes or []:
            if len(box) != 4:
                continue
            rx0 = max(0, min(ew - 1, int(round(ew * box[0]))))
            ry0 = max(0, min(eh - 1, int(round(eh * box[1]))))
            rx1 = max(rx0 + 2, min(ew, int(round(ew * box[2]))))
            ry1 = max(ry0 + 2, min(eh, int(round(eh * box[3]))))
            patch = ev.crop((rx0, ry0, rx1, ry1)).filter(ImageFilter.GaussianBlur(radius=24))
            ev.paste(patch, (rx0, ry0))
            rdraw = ImageDraw.Draw(ev)
            rdraw.rectangle([(rx0, ry0), (rx1, ry1)], fill=(15, 23, 42))
            rfont = _load_font(size=max(18, min(32, (ry1 - ry0) // 2)), bold=True, preferred_path=font_path)
            rdraw.text((rx0 + 12, ry0 + max(4, ((ry1 - ry0) // 2) - 14)), "[신원 비공개]", font=rfont, fill=(226, 232, 240))

        avail_w = content_w - 20
        avail_h = max(320, 1110 - cur_y)
        sc = min(avail_w / float(max(1, ew)), avail_h / float(max(1, eh)))
        nw = max(2, int(round(ew * sc)))
        nh = max(2, int(round(eh * sc)))
        ev_resized = ev.resize((nw, nh), Image.Resampling.LANCZOS).convert("RGBA")
        ev_resized.putalpha(_rounded_mask((nw, nh), radius=20))
        ImageDraw.Draw(ev_resized).rounded_rectangle(
            [(0, 0), (nw - 1, nh - 1)],
            radius=20,
            outline=(248, 113, 113, 210),
            width=3,
        )
        ex = (width - nw) // 2
        ey = cur_y + max(0, (avail_h - nh) // 2)
        base.alpha_composite(ev_resized, dest=(ex, ey))

        lbl_clean = _clean_render_text(evidence_label or "제출 자료 일부 · 개인정보 비공개 처리")
        if lbl_clean:
            l_font = _load_font(size=26, bold=True, preferred_path=font_path)
            draw.text((content_x0, min(1165, ey + nh + 16)), lbl_clean, font=l_font, fill=(203, 213, 225, 235))

    else:  # fact_timeline
        list_items = [str(it).strip() for it in (items or []) if str(it).strip()][:3]
        item_y = max(cur_y + 6, 515)
        card_h = 190
        card_gap = 22
        num_font = _load_font(size=36, bold=True, preferred_path=font_path)
        body_font = _load_font(size=38, bold=True, preferred_path=font_path)

        for idx_i, item_txt in enumerate(list_items):
            draw.rounded_rectangle(
                [(content_x0, item_y), (content_x1, item_y + card_h)],
                radius=18,
                fill=(23, 33, 58, 235),
                outline=(71, 85, 105, 190),
                width=2,
            )
            # Number badge
            bx = content_x0 + 24
            by = item_y + 28
            draw.rounded_rectangle([(bx, by), (bx + 62, by + 62)], radius=14, fill=(220, 38, 38, 250))
            n_str = f"0{idx_i + 1}"
            nbb = draw.textbbox((0, 0), n_str, font=num_font)
            draw.text(
                (bx + (62 - (nbb[2] - nbb[0])) // 2 - nbb[0], by + (62 - (nbb[3] - nbb[1])) // 2 - nbb[1]),
                n_str,
                font=num_font,
                fill=(255, 255, 255, 255),
            )
            lines = wrap_korean_text(
                draw, _clean_render_text(item_txt), body_font, max_width=content_w - 132, max_lines=3
            )
            ty = item_y + 28
            for ln in lines:
                bb = draw.textbbox((0, 0), ln, font=body_font)
                draw.text((content_x0 + 108 - bb[0], ty - bb[1]), ln, font=body_font, fill=(248, 250, 252, 255))
                ty += (bb[3] - bb[1]) + 12
            item_y += card_h + card_gap

    return base.convert("RGB")


def render_edu_info_card(
    kind: str = "step_guide",
    title: str = "",
    kicker: str = "",
    items: Optional[List[str]] = None,
    left_title: str = "",
    left_items: Optional[List[str]] = None,
    right_title: str = "",
    right_items: Optional[List[str]] = None,
    illustration_path: str = "",
    width: int = 1080,
    height: int = 1920,
    font_path: str = "",
) -> Image.Image:
    """Render a 1080x1920 bright educational infographic card inside safe center window (y=300..1180)."""
    base = _make_vertical_gradient(width, height, (15, 30, 56), (18, 52, 74)).convert("RGBA")

    panel_x0 = 76
    panel_x1 = width - 76
    panel_y0 = 426
    panel_y1 = 1248
    panel_w = panel_x1 - panel_x0
    panel_h = panel_y1 - panel_y0

    # Soft shadow behind white educational card panel
    shadow_pad = 24
    shadow_img = Image.new("RGBA", (panel_w + shadow_pad * 2, panel_h + shadow_pad * 2), (0, 0, 0, 0))
    ImageDraw.Draw(shadow_img).rounded_rectangle(
        [(shadow_pad, shadow_pad + 6), (shadow_pad + panel_w, shadow_pad + panel_h + 6)],
        radius=32,
        fill=(0, 0, 0, 140),
    )
    shadow_img = shadow_img.filter(ImageFilter.GaussianBlur(radius=14))
    base.alpha_composite(shadow_img, dest=(panel_x0 - shadow_pad, panel_y0 - shadow_pad))

    draw = ImageDraw.Draw(base)
    draw.rounded_rectangle(
        [(panel_x0, panel_y0), (panel_x1, panel_y1)],
        radius=32,
        fill=(248, 250, 252, 248),
        outline=(203, 213, 225, 230),
        width=2,
    )
    # Top teal accent stripe
    draw.rounded_rectangle(
        [(panel_x0 + 36, panel_y0 + 18), (panel_x1 - 36, panel_y0 + 28)],
        radius=5,
        fill=(20, 184, 166, 255),
    )

    inner_x0 = panel_x0 + 44
    inner_x1 = panel_x1 - 44
    inner_w = inner_x1 - inner_x0
    cur_y = panel_y0 + 46

    norm_kind = (kind or "step_guide").strip().lower()
    kicker_clean = _clean_render_text(kicker) or (
        "한눈에 보는 비교" if norm_kind == "compare_table" else ("실전 체크 포인트" if norm_kind == "key_points" else "1분 실천 가이드")
    )
    k_font = _load_font(size=26, bold=True, preferred_path=font_path)
    k_bb = draw.textbbox((0, 0), kicker_clean, font=k_font)
    kw = min(inner_w, (k_bb[2] - k_bb[0]) + 40)
    kh = (k_bb[3] - k_bb[1]) + 18
    k_bg = (79, 70, 229, 255) if norm_kind == "compare_table" else ((217, 119, 6, 255) if norm_kind == "key_points" else (15, 118, 110, 255))
    draw.rounded_rectangle([(inner_x0, cur_y), (inner_x0 + kw, cur_y + kh)], radius=12, fill=k_bg)
    draw.text((inner_x0 + 20 - k_bb[0], cur_y + 9 - k_bb[1]), kicker_clean, font=k_font, fill=(255, 255, 255, 255))
    cur_y += kh + 18

    title_clean = _clean_render_text(title) or "핵심 정리"
    t_font = _load_font(size=42, bold=True, preferred_path=font_path)
    t_lines = wrap_korean_text(draw, title_clean, t_font, max_width=inner_w, max_lines=2)
    for ln in t_lines:
        bb = draw.textbbox((0, 0), ln, font=t_font)
        draw.text((inner_x0 - bb[0], cur_y - bb[1]), ln, font=t_font, fill=(15, 23, 42, 255))
        cur_y += (bb[3] - bb[1]) + 10
    cur_y += 14

    if norm_kind == "compare_table":
        avail_h = max(420, (panel_y1 - 36) - cur_y)
        gap_h = 34
        box_h = max(190, (avail_h - gap_h) // 2)
        hdr_font = _load_font(size=30, bold=True, preferred_path=font_path)
        item_font = _load_font(size=36, bold=True, preferred_path=font_path)

        l_list = [_clean_render_text(x) for x in (left_items or []) if _clean_render_text(x)][:3]
        r_list = [_clean_render_text(x) for x in (right_items or []) if _clean_render_text(x)][:3]

        panels = [
            (
                cur_y,
                (239, 246, 255, 255),
                (96, 165, 250, 230),
                (29, 78, 216, 255),
                _clean_render_text(left_title) or "일반 연습 · 기존 방식",
                l_list or ["정해진 패턴 반복 위주", "수동적 동작 습득"],
                (30, 41, 59, 255),
            ),
            (
                cur_y + box_h + gap_h,
                (236, 253, 245, 255),
                (20, 184, 166, 240),
                (15, 118, 110, 255),
                _clean_render_text(right_title) or "핵심 운동 · 개선 포인트",
                r_list or ["예측 불가 상황 즉각 반응", "균형·집중력 동시 향상"],
                (15, 23, 42, 255),
            ),
        ]

        for box_y, bg_c, border_c, badge_c, h_txt, b_items, txt_c in panels:
            draw.rounded_rectangle(
                [(inner_x0, box_y), (inner_x1, box_y + box_h)],
                radius=22,
                fill=bg_c,
                outline=border_c,
                width=3,
            )
            h_bb = draw.textbbox((0, 0), h_txt, font=hdr_font)
            hw = min(inner_w - 48, (h_bb[2] - h_bb[0]) + 34)
            hh = (h_bb[3] - h_bb[1]) + 14
            draw.rounded_rectangle([(inner_x0 + 24, box_y + 20), (inner_x0 + 24 + hw, box_y + 20 + hh)], radius=10, fill=badge_c)
            draw.text((inner_x0 + 41 - h_bb[0], box_y + 27 - h_bb[1]), h_txt, font=hdr_font, fill=(255, 255, 255, 255))

            iy = box_y + 20 + hh + 18
            for row_txt in b_items:
                if iy + 36 > box_y + box_h - 14:
                    break
                wrapped = wrap_korean_text(draw, f"• {row_txt}", item_font, max_width=inner_w - 52, max_lines=2)
                for wln in wrapped:
                    if iy + 34 > box_y + box_h - 12:
                        break
                    wbb = draw.textbbox((0, 0), wln, font=item_font)
                    draw.text((inner_x0 + 26 - wbb[0], iy - wbb[1]), wln, font=item_font, fill=txt_c)
                    iy += (wbb[3] - wbb[1]) + 10
                iy += 4

        # Centered VS badge cleanly bridging the two boxes
        vs_cy = cur_y + box_h + gap_h // 2
        vs_cx = width // 2
        vs_r = 30
        draw.ellipse([(vs_cx - vs_r, vs_cy - vs_r), (vs_cx + vs_r, vs_cy + vs_r)], fill=(245, 158, 11, 255), outline=(255, 255, 255, 255), width=3)
        vs_font = _load_font(size=24, bold=True, preferred_path=font_path)
        vbb = draw.textbbox((0, 0), "VS", font=vs_font)
        draw.text((vs_cx - (vbb[2] - vbb[0]) // 2 - vbb[0], vs_cy - (vbb[3] - vbb[1]) // 2 - vbb[1]), "VS", font=vs_font, fill=(15, 23, 42, 255))

    else:
        has_illust = bool(illustration_path and os.path.isfile(illustration_path))
        list_items = [_clean_render_text(x) for x in (items or []) if _clean_render_text(x)][:3]
        if not list_items:
            list_items = ["허리를 바르게 세우고 편안히 호흡해요", "무리하지 않고 천천히 동작을 따라 해요", "하루 1분씩 꾸준히 반복하는 게 핵심이에요"]

        if norm_kind == "step_guide" and has_illust:
            try:
                with Image.open(illustration_path) as raw_ill:
                    ill_im = ImageOps.exif_transpose(raw_ill).convert("RGB")
                ill_h = min(335, max(230, (panel_y1 - 310) - cur_y))
                edge_rgb = ill_im.getpixel((min(8, ill_im.width - 1), min(8, ill_im.height - 1)))
                ill_bg = Image.new("RGBA", (inner_w, ill_h), (*edge_rgb, 255))
                contained = ImageOps.contain(ill_im, (inner_w - 16, ill_h - 16), method=Image.Resampling.LANCZOS).convert("RGBA")
                ix = (inner_w - contained.width) // 2
                iy = (ill_h - contained.height) // 2
                ill_bg.alpha_composite(contained, dest=(ix, iy))
                ill_bg.putalpha(_rounded_mask((inner_w, ill_h), radius=20))
                ImageDraw.Draw(ill_bg).rounded_rectangle(
                    [(0, 0), (inner_w - 1, ill_h - 1)],
                    radius=20,
                    outline=(203, 213, 225, 220),
                    width=2,
                )
                base.alpha_composite(ill_bg, dest=(inner_x0, cur_y))
                cur_y += ill_h + 16
            except Exception:
                has_illust = False

        n_rows = max(1, len(list_items))
        avail_h = max(240, (panel_y1 - 28) - cur_y)
        row_gap = 12 if has_illust else 18
        row_h = min(176, max(82, (avail_h - row_gap * max(0, n_rows - 1)) // n_rows))
        num_font = _load_font(size=26 if has_illust else 32, bold=True, preferred_path=font_path)
        body_font = _load_font(size=29 if has_illust else 35, bold=True, preferred_path=font_path)

        is_key = norm_kind == "key_points"
        card_bg = (255, 251, 235, 255) if is_key else (255, 255, 255, 255)
        card_border = (252, 211, 77, 230) if is_key else (203, 213, 225, 220)
        badge_bg = (217, 119, 6, 255) if is_key else (13, 148, 136, 255)

        for idx_i, row_txt in enumerate(list_items):
            draw.rounded_rectangle(
                [(inner_x0, cur_y), (inner_x1, cur_y + row_h)],
                radius=18,
                fill=card_bg,
                outline=card_border,
                width=2,
            )
            b_size = 46 if has_illust else 56
            bx = inner_x0 + 20
            by = cur_y + (row_h - b_size) // 2
            draw.rounded_rectangle([(bx, by), (bx + b_size, by + b_size)], radius=13, fill=badge_bg)
            b_str = f"0{idx_i + 1}" if not is_key else f"{idx_i + 1}"
            nbb = draw.textbbox((0, 0), b_str, font=num_font)
            draw.text(
                (bx + (b_size - (nbb[2] - nbb[0])) // 2 - nbb[0], by + (b_size - (nbb[3] - nbb[1])) // 2 - nbb[1]),
                b_str,
                font=num_font,
                fill=(255, 255, 255, 255),
            )
            text_x = bx + b_size + 20
            lines = wrap_korean_text(draw, row_txt, body_font, max_width=inner_x1 - text_x - 20, max_lines=2)
            total_txt_h = len(lines) * (body_font.size + 6)
            ty = cur_y + max(14, (row_h - total_txt_h) // 2)
            for ln in lines:
                bb = draw.textbbox((0, 0), ln, font=body_font)
                draw.text((text_x - bb[0], ty - bb[1]), ln, font=body_font, fill=(15, 23, 42, 255))
                ty += (bb[3] - bb[1]) + 10
            cur_y += row_h + row_gap

    return base.convert("RGB")


def render_blog_guide_card(
    title: str,
    kicker: str = "오늘 밤 1분 홈 루틴",
    items: Optional[List[str]] = None,
    illustration_path: str = "",
    size: int = 1080,
    font_path: str = "",
) -> Image.Image:
    """Render a crisp 1080x1080 square guide card suitable for embedding inside Naver Blog posts."""
    base = _make_vertical_gradient(size, size, (240, 253, 250), (248, 250, 252)).convert("RGBA")
    draw = ImageDraw.Draw(base)

    pad = 56
    inner_x0 = pad
    inner_x1 = size - pad
    inner_w = inner_x1 - inner_x0
    cur_y = 52

    kicker_clean = _clean_render_text(kicker) or "오늘 밤 1분 홈 루틴"
    k_font = _load_font(size=28, bold=True, preferred_path=font_path)
    k_bb = draw.textbbox((0, 0), kicker_clean, font=k_font)
    kw = min(inner_w, (k_bb[2] - k_bb[0]) + 42)
    kh = (k_bb[3] - k_bb[1]) + 18
    draw.rounded_rectangle([(inner_x0, cur_y), (inner_x0 + kw, cur_y + kh)], radius=14, fill=(13, 148, 136, 255))
    draw.text((inner_x0 + 21 - k_bb[0], cur_y + 9 - k_bb[1]), kicker_clean, font=k_font, fill=(255, 255, 255, 255))
    cur_y += kh + 18

    title_clean = _clean_render_text(title) or "집에서 1분 실천 가이드"
    t_font = _load_font(size=44, bold=True, preferred_path=font_path)
    t_lines = wrap_korean_text(draw, title_clean, t_font, max_width=inner_w, max_lines=2)
    for ln in t_lines:
        bb = draw.textbbox((0, 0), ln, font=t_font)
        draw.text((inner_x0 - bb[0], cur_y - bb[1]), ln, font=t_font, fill=(15, 23, 42, 255))
        cur_y += (bb[3] - bb[1]) + 10
    cur_y += 16

    has_illust = bool(illustration_path and os.path.isfile(illustration_path))
    if has_illust:
        try:
            with Image.open(illustration_path) as raw_ill:
                ill_im = ImageOps.exif_transpose(raw_ill).convert("RGB")
            ill_h = 450
            edge_rgb = ill_im.getpixel((min(8, ill_im.width - 1), min(8, ill_im.height - 1)))
            ill_bg = Image.new("RGBA", (inner_w, ill_h), (*edge_rgb, 255))
            contained = ImageOps.contain(ill_im, (inner_w - 16, ill_h - 16), method=Image.Resampling.LANCZOS).convert("RGBA")
            ill_bg.alpha_composite(contained, dest=((inner_w - contained.width) // 2, (ill_h - contained.height) // 2))
            ill_bg.putalpha(_rounded_mask((inner_w, ill_h), radius=24))
            ImageDraw.Draw(ill_bg).rounded_rectangle(
                [(0, 0), (inner_w - 1, ill_h - 1)],
                radius=24,
                outline=(203, 213, 225, 230),
                width=2,
            )
            base.alpha_composite(ill_bg, dest=(inner_x0, cur_y))
            cur_y += ill_h + 20
        except Exception:
            has_illust = False

    list_items = [_clean_render_text(x) for x in (items or []) if _clean_render_text(x)][:3]
    if not list_items:
        list_items = ["허리를 곧게 펴고 편안하게 준비 자세를 잡아요", "호흡을 고르며 무리 없이 1분 동안 천천히 움직여요", "매일 잠들기 전 5회씩 가볍게 반복해 보세요"]

    avail_h = max(240, (size - 48) - cur_y)
    gap = 14
    row_h = min(190, max(84, (avail_h - gap * max(0, len(list_items) - 1)) // max(1, len(list_items))))
    num_font = _load_font(size=28 if has_illust else 34, bold=True, preferred_path=font_path)
    body_font = _load_font(size=30 if has_illust else 36, bold=True, preferred_path=font_path)

    for idx_i, row_txt in enumerate(list_items):
        draw.rounded_rectangle(
            [(inner_x0, cur_y), (inner_x1, cur_y + row_h)],
            radius=18,
            fill=(255, 255, 255, 248),
            outline=(153, 246, 228, 255),
            width=2,
        )
        b_size = 50 if has_illust else 60
        bx = inner_x0 + 20
        by = cur_y + (row_h - b_size) // 2
        draw.rounded_rectangle([(bx, by), (bx + b_size, by + b_size)], radius=14, fill=(15, 118, 110, 255))
        b_str = f"0{idx_i + 1}"
        nbb = draw.textbbox((0, 0), b_str, font=num_font)
        draw.text(
            (bx + (b_size - (nbb[2] - nbb[0])) // 2 - nbb[0], by + (b_size - (nbb[3] - nbb[1])) // 2 - nbb[1]),
            b_str,
            font=num_font,
            fill=(255, 255, 255, 255),
        )
        text_x = bx + b_size + 20
        lines = wrap_korean_text(draw, row_txt, body_font, max_width=inner_x1 - text_x - 20, max_lines=2)
        total_txt_h = len(lines) * (body_font.size + 6)
        ty = cur_y + max(14, (row_h - total_txt_h) // 2)
        for ln in lines:
            bb = draw.textbbox((0, 0), ln, font=body_font)
            draw.text((text_x - bb[0], ty - bb[1]), ln, font=body_font, fill=(15, 23, 42, 255))
            ty += (bb[3] - bb[1]) + 10
        cur_y += row_h + gap

    return base.convert("RGB")
