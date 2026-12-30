# -*- coding: utf-8 -*-
"""Pixel-exact portrait-rights privacy blur using local OpenCV YuNet face detection + Set-of-Mark ID selection."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import unicodedata

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
import requests

from modules.sns.media_utils import IMAGE_EXTS, find_ffmpeg, resolve_korean_font, run_subprocess_safe
from modules.sns.sns_copywriter import _resolve_api_keys, _strip_json_fences, get_gemini_model
from utils.path_utils import get_app_data_dir, get_resource_path

_CACHE_LOCK = threading.RLock()
_YUNET_BYTES_LOCK = threading.RLock()
_YUNET_BYTES_CACHE: Dict[str, bytes] = {}
_CARD_PREFIXES = ("edu_card_", "ai_illust_", "z_99_guide_card", "card_")
_SYNTHETIC_AI_PREFIXES = ("양양v4_", "ai_")
_FACE_CATEGORIES = {
    "referee_face",
    "opponent_face",
    "adult_third_party_face",
    "spectator_face",
    "face",
}
_VALID_CATEGORIES = _FACE_CATEGORIES | {"personal_name_text"}
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_YUNET_MODEL_REL = os.path.join("assets", "sns", "models", "face_detection_yunet_2023mar.onnx")
_YUNET_MODEL_PATH = os.path.join(_PROJECT_ROOT, _YUNET_MODEL_REL)


def _norm_path(path: str) -> str:
    if not path:
        return ""
    return os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(str(path))))


def _resolve_yunet_model_path(model_path: str = "") -> str:
    if model_path:
        return os.path.abspath(model_path)
    cand = get_resource_path(_YUNET_MODEL_REL)
    if os.path.isfile(cand):
        return cand
    return _YUNET_MODEL_PATH


def get_privacy_cache_dir(cache_dir: Optional[str] = None) -> str:
    """Return persistent directory for privacy-blurred photos and detection cache."""
    d = os.path.abspath(cache_dir) if cache_dir else os.path.join(get_app_data_dir(), "sns_privacy_cache")
    os.makedirs(d, exist_ok=True)
    return d


def is_visual_card_path(path: str) -> bool:
    """Return True if path points to a generated infographic card or AI illustration."""
    if not path:
        return False
    abs_p = os.path.abspath(str(path))
    base = unicodedata.normalize("NFC", os.path.basename(abs_p)).lower()
    parent = unicodedata.normalize("NFC", os.path.basename(os.path.dirname(abs_p))).lower()
    return base.startswith(_CARD_PREFIXES) or parent == "sns_visual_cards"


def is_synthetic_ai_photo_path(path: str) -> bool:
    """Return True if filename matches Lion synthetic AI-generated showcase assets."""
    if not path:
        return False
    base = unicodedata.normalize("NFC", os.path.basename(str(path))).strip().lower()
    return base.startswith(_SYNTHETIC_AI_PREFIXES)


def _cleanup_old_privacy_files(cache_dir: str, keep_days: int = 14) -> None:
    if not cache_dir or not os.path.isdir(cache_dir):
        return
    cutoff = datetime.now() - timedelta(days=max(1, int(keep_days)))
    try:
        for name in os.listdir(cache_dir):
            if name == "privacy_index.json":
                continue
            full = os.path.join(cache_dir, name)
            if not os.path.isfile(full):
                continue
            try:
                if datetime.fromtimestamp(os.path.getmtime(full)) < cutoff:
                    os.remove(full)
            except OSError:
                pass
    except OSError:
        pass


def _make_cache_key(image_path: str, mode: str) -> str:
    abs_p = os.path.abspath(image_path)
    st = os.stat(abs_p)
    sig = f"{abs_p}|{st.st_mtime_ns}|{st.st_size}"
    digest = hashlib.sha1(sig.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"v2:{mode}:{digest}"


def _load_privacy_index(cache_dir: str) -> Dict[str, Any]:
    idx_path = os.path.join(cache_dir, "privacy_index.json")
    with _CACHE_LOCK:
        if not os.path.isfile(idx_path):
            return {}
        try:
            with open(idx_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_privacy_index(cache_dir: str, index: Dict[str, Any]) -> None:
    idx_path = os.path.join(cache_dir, "privacy_index.json")
    os.makedirs(cache_dir, exist_ok=True)
    if len(index) > 500:
        sorted_items = sorted(
            index.items(),
            key=lambda kv: float((kv[1] or {}).get("ts") or 0.0),
            reverse=True,
        )[:500]
        index = dict(sorted_items)
    with _CACHE_LOCK:
        tmp = f"{idx_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, indent=2)
        os.replace(tmp, idx_path)


def _update_privacy_index_entry(cache_dir: str, cache_key: str, entry_data: Dict[str, Any]) -> None:
    with _CACHE_LOCK:
        latest = _load_privacy_index(cache_dir)
        latest[cache_key] = entry_data
        _save_privacy_index(cache_dir, latest)


def get_original_photo_path(path: str, cache_dir: Optional[str] = None) -> str:
    """Return original source image path if `path` is a cached privacy-blurred copy, else empty string."""
    if not path:
        return ""
    norm_p = _norm_path(path)
    cdir = get_privacy_cache_dir(cache_dir)
    if _norm_path(os.path.dirname(os.path.abspath(str(path)))) != _norm_path(cdir):
        return ""
    index = _load_privacy_index(cdir)
    for entry in index.values():
        if not isinstance(entry, dict):
            continue
        bpath = str(entry.get("blurred_path") or "")
        orig = str(entry.get("original_path") or "")
        if bpath and _norm_path(bpath) == norm_p and orig and os.path.isfile(orig):
            return orig
    return ""


def _filter_valid_regions(raw_regions: Any, mode: str = "third_party") -> List[Dict[str, Any]]:
    """Validate normalized [ymin, xmin, ymax, xmax] or pixel_box coordinates safely."""
    if not isinstance(raw_regions, list):
        return []
    valid: List[Dict[str, Any]] = []
    for item in raw_regions:
        if not isinstance(item, dict):
            continue
        cat = str(item.get("category") or "").strip().lower()
        if cat not in _VALID_CATEGORIES:
            cat = "face"

        pbox = item.get("pixel_box")
        if isinstance(pbox, (list, tuple)) and len(pbox) == 4:
            try:
                x1, y1, x2, y2 = [int(round(float(v))) for v in pbox]
                if x2 > x1 and y2 > y1:
                    entry: Dict[str, Any] = {
                        "category": cat,
                        "label": str(item.get("label") or "").strip()[:40],
                        "pixel_box": [max(0, x1), max(0, y1), x2, y2],
                    }
                    if isinstance(item.get("box_2d"), (list, tuple)) and len(item["box_2d"]) == 4:
                        entry["box_2d"] = list(item["box_2d"])
                    valid.append(entry)
                    continue
            except (TypeError, ValueError):
                pass

        box = item.get("box_2d")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        try:
            ymin, xmin, ymax, xmax = [int(round(float(v))) for v in box]
        except (TypeError, ValueError):
            continue
        ymin = max(0, min(1000, ymin))
        ymax = max(0, min(1000, ymax))
        xmin = max(0, min(1000, xmin))
        xmax = max(0, min(1000, xmax))
        if ymax <= ymin or xmax <= xmin:
            continue

        norm_w = xmax - xmin
        norm_h = ymax - ymin
        if cat == "personal_name_text":
            if norm_w < 8 or norm_h < 6 or norm_w > 320 or norm_h > 140:
                continue
        else:
            if norm_w < 8 or norm_h < 8 or norm_w > 320 or (norm_w * norm_h) > 180000:
                continue
            if norm_h > 180 and norm_w <= 300:
                if norm_w > 150:
                    cx = (xmin + xmax) / 2.0
                    head_w = min(130, max(70, int(norm_w * 0.55)))
                    xmin = max(0, int(round(cx - head_w / 2.0)))
                    xmax = min(1000, int(round(cx + head_w / 2.0)))
                head_h = min(130, max(75, int((xmax - xmin) * 1.15)))
                ymax = min(1000, ymin + head_h)
            norm_w = xmax - xmin
            norm_h = ymax - ymin
            if norm_w > 260 or norm_h > 220 or (norm_w * norm_h) > 55000:
                continue

        valid.append(
            {
                "category": cat,
                "label": str(item.get("label") or "").strip()[:40],
                "box_2d": [ymin, xmin, ymax, xmax],
            }
        )
    return valid


def detect_faces_yunet(
    image_path: str,
    min_score: float = 0.58,
    min_rel_height: float = 0.028,
    model_path: str = "",
) -> List[Dict[str, Any]]:
    """Detect all identifiable human faces locally using OpenCV YuNet with landmark-anchored pixel boxes."""
    import cv2
    import numpy as np

    resolved_model = _resolve_yunet_model_path(model_path)
    if not os.path.isfile(resolved_model):
        raise FileNotFoundError(f"YuNet model file missing: {resolved_model}")

    with Image.open(image_path) as raw_im:
        pil_im = ImageOps.exif_transpose(raw_im).convert("RGB")
    orig_w, orig_h = pil_im.size
    if orig_w < 16 or orig_h < 16:
        return []

    max_side = max(orig_w, orig_h)
    scale = 1600.0 / float(max_side) if max_side > 1600 else 1.0
    if scale < 1.0:
        work_w = max(16, int(round(orig_w * scale)))
        work_h = max(16, int(round(orig_h * scale)))
        work_im = pil_im.resize((work_w, work_h), Image.Resampling.LANCZOS)
    else:
        work_w, work_h = orig_w, orig_h
        work_im = pil_im

    bgr = cv2.cvtColor(np.array(work_im), cv2.COLOR_RGB2BGR)
    with open(resolved_model, "rb") as mf:
        model_bytes = mf.read()
    try:
        detector = cv2.FaceDetectorYN.create(
            "onnx",
            model_bytes,
            b"",
            (work_w, work_h),
            float(min_score),
            0.30,
            60,
        )
    except TypeError:
        detector = cv2.FaceDetectorYN.create(
            resolved_model,
            "",
            (work_w, work_h),
            score_threshold=float(min_score),
            nms_threshold=0.30,
            top_k=60,
        )
    _, raw_faces = detector.detect(bgr)
    if raw_faces is None or len(raw_faces) == 0:
        return []

    inv_scale = 1.0 / scale
    min_px_h = max(22, int(round(orig_h * float(min_rel_height))))
    candidates: List[Dict[str, Any]] = []

    for row in raw_faces:
        score = float(row[14])
        if score < float(min_score):
            continue
        x = float(row[0]) * inv_scale
        y = float(row[1]) * inv_scale
        fw = float(row[2]) * inv_scale
        fh = float(row[3]) * inv_scale
        if fh < min_px_h or fw < 14:
            continue

        lm_xs = [float(row[i]) * inv_scale for i in (4, 6, 8, 10, 12)]
        lm_ys = [float(row[i]) * inv_scale for i in (5, 7, 9, 11, 13)]

        lx1 = min(x, min(lm_xs) - fw * 0.22)
        lx2 = max(x + fw, max(lm_xs) + fw * 0.22)
        ly1 = min(y, min(lm_ys) - fh * 0.34)
        ly2 = max(y + fh, max(lm_ys) + fh * 0.26)

        bw = max(16.0, lx2 - lx1)
        bh = max(16.0, ly2 - ly1)
        pad_x = bw * 0.14
        pad_y_top = bh * 0.18
        pad_y_bot = bh * 0.12

        x1 = max(0, int(round(lx1 - pad_x)))
        y1 = max(0, int(round(ly1 - pad_y_top)))
        x2 = min(orig_w, int(round(lx2 + pad_x)))
        y2 = min(orig_h, int(round(ly2 + pad_y_bot)))
        if x2 <= x1 or y2 <= y1:
            continue

        box_2d = [
            max(0, min(1000, int(round(y1 * 1000.0 / orig_h)))),
            max(0, min(1000, int(round(x1 * 1000.0 / orig_w)))),
            max(0, min(1000, int(round(y2 * 1000.0 / orig_h)))),
            max(0, min(1000, int(round(x2 * 1000.0 / orig_w)))),
        ]
        candidates.append(
            {
                "category": "face",
                "pixel_box": [x1, y1, x2, y2],
                "box_2d": box_2d,
                "score": round(score, 4),
            }
        )

    candidates.sort(key=lambda item: (item["pixel_box"][0], item["pixel_box"][1]))
    for idx, item in enumerate(candidates, start=1):
        item["id"] = idx
        item["label"] = f"얼굴 #{idx}"
    return candidates


def _encode_annotated_som_jpeg(image_path: str, faces: Sequence[Dict[str, Any]], max_side: int = 1280) -> str:
    """Draw bright numbered Set-of-Mark IDs around detected faces for zero-drift Vision classification."""
    with Image.open(image_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im).convert("RGB")
    orig_w, orig_h = im.size
    scale = min(1.0, float(max_side) / float(max(orig_w, orig_h)))
    if scale < 1.0:
        im = im.resize((max(1, int(round(orig_w * scale))), max(1, int(round(orig_h * scale)))), Image.Resampling.LANCZOS)

    draw = ImageDraw.Draw(im)
    try:
        fpath, fidx = resolve_korean_font(bold=True)
        font = ImageFont.truetype(fpath, size=18, index=fidx)
    except Exception:
        font = ImageFont.load_default()

    for face in faces:
        fid = int(face.get("id") or 0)
        x1, y1, x2, y2 = face["pixel_box"]
        sx1 = int(round(x1 * scale))
        sy1 = int(round(y1 * scale))
        sx2 = int(round(x2 * scale))
        sy2 = int(round(y2 * scale))
        draw.rectangle([(sx1, sy1), (sx2, sy2)], outline=(250, 204, 21), width=3)
        tag = f"#{fid}"
        tb = draw.textbbox((0, 0), tag, font=font)
        tw = tb[2] - tb[0] + 8
        th = tb[3] - tb[1] + 6
        tx0 = max(0, sx1)
        ty0 = max(0, sy1 - th) if sy1 >= th else min(im.height - th, sy2)
        draw.rectangle([(tx0, ty0), (tx0 + tw, ty0 + th)], fill=(250, 204, 21))
        draw.text((tx0 + 4 - tb[0], ty0 + 3 - tb[1]), tag, font=font, fill=(15, 23, 42))

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=86)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def select_third_party_face_ids(
    image_path: str,
    faces: Sequence[Dict[str, Any]],
    api_key: str = "",
) -> Tuple[bool, List[int]]:
    """Ask Vision AI ONLY which Set-of-Mark face IDs belong to non-Lion third parties (Option A privacy-first)."""
    if not faces:
        return False, []
    forced_gem_key = (api_key or "").strip()
    gem_key, openai_key = _resolve_api_keys()
    key = forced_gem_key or gem_key
    if not key and not openai_key:
        return False, []

    from config.config import Config
    from modules.sns.sns_copywriter import get_ai_model

    b64 = _encode_annotated_som_jpeg(image_path, faces, max_side=1280)
    model_name = get_gemini_model()

    valid_ids = {int(f["id"]) for f in faces}
    id_summary = ", ".join(f"#{f['id']}" for f in faces)
    prompt = (
        f"Detected face boxes already labeled in yellow: {id_summary}.\n"
        "Decide ONLY which ID numbers belong to non-consenting THIRD PARTIES needing portrait-rights blur:\n\n"
        "Rule 1 (Indoor Lion Gym -> NO BLUR): If this is an INDOOR martial arts gym training session showing "
        "ONLY our dojo students and instructors (no tournament mat, no public stadium stands, no awards podium), "
        "set is_public_event=false and blur_ids=[].\n"
        "Rule 2 (Public Tournament / Stadium / Podium -> BLUR THIRD PARTIES): Set is_public_event=true and put ONLY "
        "the integer IDs of third-party faces in blur_ids:\n"
        "  - Tournament referees/judges wearing blazers/suits\n"
        "  - Seated VIP / association officials\n"
        "  - Opposing athletes NOT wearing '라이온' on their dobok/pants (including 2nd/3rd place podium medalists NOT wearing '라이온')\n"
        "  - Identifiable spectators or bystanders at the public venue\n"
        "Rule 3 (PROTECT OUR LION ATHLETES): NEVER include the ID of an athlete wearing '라이온' on their dobok/pants "
        "(such as the 1st-place center medalist on a podium clearly wearing '라이온').\n"
        'Reply strictly with JSON: {"is_public_event": true/false, "blur_ids": [1, 2]}'
    )
    response_schema = {
        "type": "OBJECT",
        "properties": {
            "is_public_event": {"type": "BOOLEAN"},
            "blur_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
        },
        "required": ["is_public_event", "blur_ids"],
    }

    raw_txt = ""

    def _blur_gem() -> str:
        return Config.call_gemini_rest(
            api_key=key,
            model=Config.get_gemini_model_for_tier("fast"),
            user_parts=[
                {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                {"text": prompt},
            ],
            temperature=0.0,
            max_output_tokens=512,
            thinking_level="minimal",
            response_mime_type="application/json",
            response_schema=response_schema,
            timeout=30,
        )

    def _blur_oai() -> str:
        return Config.call_openai_chat_rest(
            api_key=openai_key,
            model=Config.get_openai_model("fast"),
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"}},
                    ],
                }
            ],
            max_tokens=200,
            temperature=0.0,
            reasoning_effort="none",
            response_format={"type": "json_object"},
            prompt_cache_key="lion_privacy_blur",
            timeout=30,
        )

    if forced_gem_key or Config.prefer_gemini():
        if key:
            try:
                raw_txt = _blur_gem()
            except Exception as gem_err:
                print(f"[Warn] [PrivacyBlur] Gemini 비전 판별 실패, OpenAI 폴백 확인: {gem_err}")
        if not raw_txt and not forced_gem_key and openai_key:
            raw_txt = _blur_oai()
    else:
        if not forced_gem_key and openai_key:
            try:
                raw_txt = _blur_oai()
            except Exception as oai_err:
                print(f"[Warn] [PrivacyBlur] OpenAI 비전 판별 실패, Gemini 폴백 시도: {oai_err}")
        if not raw_txt and key:
            raw_txt = _blur_gem()

    if not raw_txt:
        raise RuntimeError("Vision API returned empty response for privacy face selection")
    parsed = json.loads(_strip_json_fences(raw_txt))
    is_public = bool(parsed.get("is_public_event")) if isinstance(parsed, dict) else False
    if not is_public:
        return False, []
    raw_ids = parsed.get("blur_ids") if isinstance(parsed, dict) else []
    selected_set = set()
    for x in (raw_ids or []):
        try:
            iv = int(x)
        except (TypeError, ValueError):
            continue
        if iv in valid_ids:
            selected_set.add(iv)
    return True, sorted(selected_set)


def detect_privacy_regions(
    image_path: str,
    mode: str = "third_party",
    api_key: str = "",
) -> Dict[str, Any]:
    """Detect pixel-exact human faces via local YuNet, filtered by Set-of-Mark ID selection for third_party mode."""
    faces = detect_faces_yunet(image_path)
    if not faces:
        return {"is_public_event_or_has_third_party": False, "regions": []}

    if mode == "all_faces":
        return {"is_public_event_or_has_third_party": True, "regions": faces}

    forced_key = (api_key or "").strip()
    gem_key, openai_key = _resolve_api_keys()
    if not forced_key and not gem_key and not openai_key:
        return {"is_public_event_or_has_third_party": False, "regions": [], "skipped_reason": "no_api_key"}

    is_public, blur_ids = select_third_party_face_ids(image_path, faces, api_key=forced_key)
    id_set = set(blur_ids)
    chosen = [f for f in faces if int(f.get("id") or 0) in id_set]
    return {
        "is_public_event_or_has_third_party": is_public and bool(chosen),
        "regions": chosen,
        "total_detected_faces": len(faces),
    }


def apply_privacy_blur(
    image_path: str,
    regions: Sequence[Dict[str, Any]],
    output_path: str,
) -> str:
    """Apply tight broadcast-style feathered blur over detected face pixel boxes without altering source file."""
    abs_in = os.path.abspath(image_path)
    abs_out = os.path.abspath(output_path)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with Image.open(abs_in) as raw_im:
        im = ImageOps.exif_transpose(raw_im).convert("RGB")
    w, h = im.size

    valid_regions = _filter_valid_regions(list(regions))
    if not valid_regions:
        im.save(abs_out, format="JPEG", quality=93, subsampling=0)
        return abs_out

    work = im.copy()
    for reg in valid_regions:
        cat = str(reg.get("category") or "")
        if "pixel_box" in reg:
            px1, py1, px2, py2 = [int(v) for v in reg["pixel_box"]]
            px1 = max(0, min(w - 1, px1))
            py1 = max(0, min(h - 1, py1))
            px2 = max(px1 + 1, min(w, px2))
            py2 = max(py1 + 1, min(h, py2))
        else:
            ymin, xmin, ymax, xmax = reg["box_2d"]
            x1 = int(round(xmin * w / 1000.0))
            y1 = int(round(ymin * h / 1000.0))
            x2 = int(round(xmax * w / 1000.0))
            y2 = int(round(ymax * h / 1000.0))
            bw_raw = max(1, x2 - x1)
            bh_raw = max(1, y2 - y1)
            pad_x = max(4, int(round(bw_raw * 0.14)))
            pad_y = max(4, int(round(bh_raw * 0.18)))
            px1 = max(0, x1 - pad_x)
            py1 = max(0, y1 - pad_y)
            px2 = min(w, x2 + pad_x)
            py2 = min(h, y2 + pad_y)

        bw = px2 - px1
        bh = py2 - py1
        if bw < 6 or bh < 6:
            continue

        roi = work.crop((px1, py1, px2, py2))
        if cat == "personal_name_text":
            mosaic = roi.resize((max(5, bw // 8), max(4, bh // 6)), Image.Resampling.BILINEAR)
            mosaic = mosaic.resize((bw, bh), Image.Resampling.BILINEAR)
            mosaic = mosaic.filter(ImageFilter.GaussianBlur(radius=max(8, int(min(bw, bh) * 0.28))))
            mask = Image.new("L", (bw, bh), 0)
            draw = ImageDraw.Draw(mask)
            inset_x = max(1, int(bw * 0.02))
            inset_y = max(1, int(bh * 0.02))
            draw.rounded_rectangle(
                [inset_x, inset_y, max(inset_x + 1, bw - inset_x), max(inset_y + 1, bh - inset_y)],
                radius=max(3, min(bw, bh) // 4),
                fill=255,
            )
            mask = mask.filter(ImageFilter.GaussianBlur(radius=max(2, min(bw, bh) // 12)))
        else:
            mosaic = roi.resize((max(5, bw // 9), max(5, bh // 9)), Image.Resampling.BILINEAR)
            mosaic = mosaic.resize((bw, bh), Image.Resampling.BILINEAR)
            mosaic = mosaic.filter(ImageFilter.GaussianBlur(radius=max(10, int(min(bw, bh) * 0.24))))
            mask = Image.new("L", (bw, bh), 0)
            draw = ImageDraw.Draw(mask)
            inset_x = max(1, int(bw * 0.02))
            inset_y = max(1, int(bh * 0.02))
            draw.ellipse(
                [inset_x, inset_y, max(inset_x + 1, bw - inset_x), max(inset_y + 1, bh - inset_y)],
                fill=255,
            )
            mask = mask.filter(ImageFilter.GaussianBlur(radius=max(3, min(bw, bh) // 11)))

        blended = Image.composite(mosaic, roi, mask)
        work.paste(blended, (px1, py1))

    work.save(abs_out, format="JPEG", quality=93, subsampling=0)
    return abs_out


def protect_image_privacy(
    image_path: str,
    mode: str = "third_party",
    force: bool = False,
    cache_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Check one photo for privacy targets and return pixel-exact blurred cache path if needed."""
    abs_in = os.path.abspath(str(image_path or ""))
    fallback = {
        "path": abs_in if abs_in else str(image_path or ""),
        "blurred": False,
        "regions_count": 0,
        "categories": [],
        "cached": False,
        "verified": True,
        "error": "",
    }
    if not abs_in or not os.path.isfile(abs_in):
        return {**fallback, "verified": False, "error": "file_missing"}
    ext = os.path.splitext(abs_in)[1].lower()
    if ext not in IMAGE_EXTS or is_visual_card_path(abs_in):
        return fallback
    if mode != "all_faces" and is_synthetic_ai_photo_path(abs_in):
        return fallback

    eff_mode = "all_faces" if mode == "all_faces" else "third_party"
    cdir = get_privacy_cache_dir(cache_dir)
    _cleanup_old_privacy_files(cdir)

    index = _load_privacy_index(cdir)
    orig_from_cache = get_original_photo_path(abs_in, cache_dir=cdir)
    if orig_from_cache:
        if eff_mode == "third_party" and not force:
            norm_b = _norm_path(abs_in)
            matched_cnt = 1
            matched_cats: List[str] = []
            for entry in index.values():
                if isinstance(entry, dict) and _norm_path(str(entry.get("blurred_path") or "")) == norm_b:
                    matched_cnt = max(1, int(entry.get("regions_count") or 1))
                    matched_cats = list(entry.get("categories") or [])
                    break
            return {**fallback, "blurred": True, "regions_count": matched_cnt, "categories": matched_cats, "cached": True}
        abs_in = orig_from_cache
    elif _norm_path(os.path.dirname(abs_in)) == _norm_path(cdir) and eff_mode == "third_party" and not force:
        return {**fallback, "blurred": True, "regions_count": 1, "cached": True}

    cache_key = _make_cache_key(abs_in, eff_mode)
    if not force and isinstance(index.get(cache_key), dict):
        cached = index[cache_key]
        needs_blur = bool(cached.get("needs_blur"))
        bpath = str(cached.get("blurred_path") or "")
        if not needs_blur:
            return {
                "path": abs_in,
                "blurred": False,
                "regions_count": 0,
                "categories": [],
                "cached": True,
                "verified": True,
                "error": "",
            }
        if bpath and os.path.isfile(bpath):
            return {
                "path": bpath,
                "blurred": True,
                "regions_count": max(1, int(cached.get("regions_count") or 1)),
                "categories": list(cached.get("categories") or []),
                "cached": True,
                "verified": True,
                "error": "",
            }

    try:
        det = detect_privacy_regions(abs_in, mode=eff_mode)
    except Exception as ex:
        print(f"[Step 2] [PrivacyBlur] 초상권 감지 미완료(원본 유지): {os.path.basename(abs_in)} - {ex}")
        return {**fallback, "verified": False, "error": str(ex)}

    if det.get("skipped_reason"):
        reason = str(det.get("skipped_reason"))
        print(f"[Step 2] [PrivacyBlur] 초상권 감지 건너뜀(미검증): {os.path.basename(abs_in)} ({reason})")
        return {**fallback, "verified": False, "error": reason}

    regions = list(det.get("regions") or [])
    if not regions:
        _update_privacy_index_entry(
            cdir,
            cache_key,
            {
                "needs_blur": False,
                "original_path": abs_in,
                "blurred_path": "",
                "regions_count": 0,
                "categories": [],
                "ts": time.time(),
            },
        )
        return {
            "path": abs_in,
            "blurred": False,
            "regions_count": 0,
            "categories": [],
            "cached": False,
            "verified": True,
            "error": "",
        }

    out_name = f"blur_{eff_mode}_{int(time.time())}_{secrets.token_hex(3)}.jpg"
    out_path = os.path.join(cdir, out_name)
    apply_privacy_blur(abs_in, regions, out_path)
    cats = sorted({str(r.get("category") or "") for r in regions if r.get("category")})
    _update_privacy_index_entry(
        cdir,
        cache_key,
        {
            "needs_blur": True,
            "original_path": abs_in,
            "blurred_path": out_path,
            "regions_count": len(regions),
            "categories": cats,
            "ts": time.time(),
        },
    )
    print(
        f"[Step 2] [PrivacyBlur] 정밀 초상권 보호 블러 적용: {os.path.basename(abs_in)} -> "
        f"얼굴 {len(regions)}곳 (상태: 성공)"
    )
    return {
        "path": out_path,
        "blurred": True,
        "regions_count": len(regions),
        "categories": cats,
        "cached": False,
        "verified": True,
        "error": "",
    }


def protect_media_paths_privacy(
    media_paths: Sequence[str],
    mode: str = "third_party",
    cache_dir: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Run pixel-exact privacy blur across a media list, preserving order and skipping videos/cards."""
    updated: List[str] = []
    blurred_files = 0
    total_regions = 0
    unverified_files = 0
    unverified_reasons: List[str] = []
    for p in media_paths:
        res = protect_image_privacy(str(p or ""), mode=mode, cache_dir=cache_dir)
        updated.append(res["path"])
        if res.get("verified") is False:
            unverified_files += 1
            err = str(res.get("error") or "unknown").strip()
            if err and err not in unverified_reasons:
                unverified_reasons.append(err)
        if res["blurred"]:
            blurred_files += 1
            total_regions += max(1, int(res.get("regions_count") or 0))
    return updated, {
        "blurred_files": blurred_files,
        "total_regions": total_regions,
        "total_checked": len(updated),
        "unverified_files": unverified_files,
        "unverified_reasons": unverified_reasons,
    }


def prepare_safe_thumbnail_source(
    image_path: str,
    cache_dir: Optional[str] = None,
) -> str:
    """Return a cached all-faces blurred copy for real-photo thumbnails without mutating source files."""
    if not image_path:
        return ""
    abs_in = os.path.abspath(str(image_path))
    if not os.path.isfile(abs_in):
        return image_path
    ext = os.path.splitext(abs_in)[1].lower()
    if ext not in IMAGE_EXTS or is_visual_card_path(abs_in) or is_synthetic_ai_photo_path(abs_in):
        return image_path
    try:
        res = protect_image_privacy(abs_in, mode="all_faces", force=False, cache_dir=cache_dir)
        cand = str(res.get("path") or "").strip()
        if cand and os.path.isfile(cand):
            return cand
    except Exception as ex:
        print(f"[Step 2] [PrivacyBlur] 썸네일 얼굴 보호 건너뜀(원본 유지): {os.path.basename(abs_in)} - {ex}")
    return image_path


def _load_yunet_model_bytes(model_path: str = "") -> Tuple[str, bytes]:
    """Thread-safely load and cache YuNet ONNX model bytes for fast multi-frame video inference."""
    resolved = _resolve_yunet_model_path(model_path)
    if not os.path.isfile(resolved):
        raise FileNotFoundError(f"YuNet model file missing: {resolved}")
    with _YUNET_BYTES_LOCK:
        cached = _YUNET_BYTES_CACHE.get(resolved)
        if cached is not None:
            return resolved, cached
        with open(resolved, "rb") as mf:
            data = mf.read()
        _YUNET_BYTES_CACHE[resolved] = data
        return resolved, data


def _create_yunet_detector(resolved_model: str, model_bytes: bytes, size_wh: Tuple[int, int], min_score: float) -> Any:
    """Create an OpenCV FaceDetectorYN instance with cross-version constructor fallback."""
    import cv2

    try:
        return cv2.FaceDetectorYN.create(
            "onnx",
            model_bytes,
            b"",
            size_wh,
            float(min_score),
            0.30,
            60,
        )
    except TypeError:
        return cv2.FaceDetectorYN.create(
            resolved_model,
            "",
            size_wh,
            score_threshold=float(min_score),
            nms_threshold=0.30,
            top_k=60,
        )


def detect_tournament_bystander_faces(
    image_bgr_or_path: Any,
    min_score: float = 0.56,
    min_rel_height: float = 0.014,
    tight_scale: float = 0.78,
    model_path: str = "",
    detector: Any = None,
) -> List[Dict[str, Any]]:
    """Detect tight small face boxes for tournament referees/officials while protecting wall portraits and athletes."""
    import cv2
    import numpy as np

    if isinstance(image_bgr_or_path, (str, os.PathLike)):
        with Image.open(str(image_bgr_or_path)) as raw_im:
            pil_im = ImageOps.exif_transpose(raw_im).convert("RGB")
        bgr_orig = cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)
    else:
        bgr_orig = image_bgr_or_path
        if bgr_orig is None or not hasattr(bgr_orig, "shape") or len(bgr_orig.shape) < 2:
            return []

    orig_h, orig_w = int(bgr_orig.shape[0]), int(bgr_orig.shape[1])
    if orig_w < 16 or orig_h < 16:
        return []

    max_side = max(orig_w, orig_h)
    scale = 1600.0 / float(max_side) if max_side > 1600 else 1.0
    if scale < 1.0:
        work_w = max(16, int(round(orig_w * scale)))
        work_h = max(16, int(round(orig_h * scale)))
        work_bgr = cv2.resize(bgr_orig, (work_w, work_h), interpolation=cv2.INTER_AREA)
    else:
        work_w, work_h = orig_w, orig_h
        work_bgr = bgr_orig

    if detector is None:
        resolved_model, model_bytes = _load_yunet_model_bytes(model_path)
        detector = _create_yunet_detector(resolved_model, model_bytes, (work_w, work_h), min_score)
    else:
        try:
            detector.setInputSize((work_w, work_h))
        except Exception:
            pass

    _, raw_faces = detector.detect(work_bgr)
    if raw_faces is None or len(raw_faces) == 0:
        return []

    hsv_orig = cv2.cvtColor(bgr_orig, cv2.COLOR_BGR2HSV)
    inv_scale = 1.0 / scale
    min_px_h = max(14, int(round(orig_h * float(min_rel_height))))
    w_scale = max(0.55, min(1.05, float(tight_scale)))
    h_scale = max(0.60, min(1.05, w_scale + 0.04))

    results: List[Dict[str, Any]] = []
    for row in raw_faces:
        score = float(row[14])
        if score < float(min_score):
            continue
        rx = float(row[0]) * inv_scale
        ry = float(row[1]) * inv_scale
        rfw = float(row[2]) * inv_scale
        rfh = float(row[3]) * inv_scale
        if rfh < min_px_h or rfw < 10:
            continue

        raw_x1 = max(0, int(round(rx)))
        raw_y1 = max(0, int(round(ry)))
        raw_x2 = min(orig_w, int(round(rx + rfw)))
        raw_y2 = min(orig_h, int(round(ry + rfh)))
        if raw_x2 <= raw_x1 or raw_y2 <= raw_y1:
            continue

        face_hsv = hsv_orig[raw_y1:raw_y2, raw_x1:raw_x2]
        if face_hsv.size == 0:
            continue
        mean_sat = float(np.mean(face_hsv[:, :, 1]))

        # Exclude monochrome wall portraits / banners (e.g. Dojunim portrait)
        if mean_sat < 18.0 or (mean_sat < 28.0 and (raw_y1 < orig_h * 0.08 or rfh > orig_h * 0.11)):
            continue
        # Exclude solid neon red/blue headgear false positives
        if mean_sat > 125.0:
            continue

        # Protect competing athletes wearing red/blue chest hogu in the central mat area
        cx = rx + rfw * 0.5
        cy = ry + rfh * 0.5
        ty1 = min(orig_h, raw_y2)
        ty2 = min(orig_h, raw_y2 + int(round(rfh * 2.6)))
        tx1 = max(0, int(round(rx - rfw * 0.5)))
        tx2 = min(orig_w, int(round(rx + rfw * 1.5)))
        if ty2 > ty1 and tx2 > tx1:
            torso_hsv = hsv_orig[ty1:ty2, tx1:tx2]
            g_mask = (
                (torso_hsv[:, :, 0] >= 55)
                & (torso_hsv[:, :, 0] <= 100)
                & (torso_hsv[:, :, 1] >= 45)
                & (torso_hsv[:, :, 2] >= 60)
            )
            green_jacket_ratio = float(np.mean(g_mask))
            r_hogu = (
                ((torso_hsv[:, :, 0] <= 10) | (torso_hsv[:, :, 0] >= 168))
                & (torso_hsv[:, :, 1] >= 120)
                & (torso_hsv[:, :, 2] >= 75)
            )
            b_hogu = (
                (torso_hsv[:, :, 0] >= 102)
                & (torso_hsv[:, :, 0] <= 130)
                & (torso_hsv[:, :, 1] >= 120)
                & (torso_hsv[:, :, 2] >= 75)
            )
            hogu_ratio = float(np.mean(r_hogu | b_hogu))
            in_center_mat = (orig_w * 0.18 <= cx <= orig_w * 0.82) and (raw_y2 >= orig_h * 0.28)
            if in_center_mat and green_jacket_ratio < 0.06 and hogu_ratio >= 0.18:
                continue

        # Tight small face-core box centered on raw face rectangle (no large head/neck padding)
        tw = max(8.0, rfw * w_scale)
        th = max(8.0, rfh * h_scale)
        x1 = max(0, int(round(cx - tw * 0.5)))
        y1 = max(0, int(round(cy - th * 0.5)))
        x2 = min(orig_w, int(round(cx + tw * 0.5)))
        y2 = min(orig_h, int(round(cy + th * 0.5)))
        if x2 - x1 < 6 or y2 - y1 < 6:
            continue

        results.append(
            {
                "category": "referee_face",
                "pixel_box": [x1, y1, x2, y2],
                "center": [round(cx, 2), round(cy, 2)],
                "score": round(score, 4),
            }
        )

    results.sort(key=lambda item: (item["pixel_box"][0], item["pixel_box"][1]))
    for idx, item in enumerate(results, start=1):
        item["id"] = idx
    return results


def apply_tight_face_blur_bgr(frame_bgr: Any, boxes: Sequence[Dict[str, Any]]) -> Any:
    """Apply tight, subtle elliptical face blur in-place onto a BGR OpenCV frame."""
    import cv2
    import numpy as np

    if frame_bgr is None or not boxes:
        return frame_bgr
    h, w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])

    for item in boxes:
        pbox = item.get("pixel_box") if isinstance(item, dict) else item
        if not pbox or len(pbox) != 4:
            continue
        x1 = max(0, min(w - 1, int(round(pbox[0]))))
        y1 = max(0, min(h - 1, int(round(pbox[1]))))
        x2 = max(x1 + 1, min(w, int(round(pbox[2]))))
        y2 = max(y1 + 1, min(h, int(round(pbox[3]))))
        bw = x2 - x1
        bh = y2 - y1
        if bw < 6 or bh < 6:
            continue

        roi = frame_bgr[y1:y2, x1:x2]
        # Mild downscale-upsample + tight Gaussian blur so small referee faces stay cleanly obscured
        small_w = max(5, bw // 6)
        small_h = max(5, bh // 6)
        blurred = cv2.resize(roi, (small_w, small_h), interpolation=cv2.INTER_LINEAR)
        blurred = cv2.resize(blurred, (bw, bh), interpolation=cv2.INTER_LINEAR)
        ksize = min(31, max(9, (min(bw, bh) // 3) * 2 + 1))
        blurred = cv2.GaussianBlur(blurred, (ksize, ksize), 0)

        mask = np.zeros((bh, bw), dtype=np.float32)
        ax = max(2, int(round(bw * 0.46)))
        ay = max(2, int(round(bh * 0.46)))
        cv2.ellipse(mask, (bw // 2, bh // 2), (ax, ay), 0, 0, 360, 1.0, -1)
        f_ksize = min(15, max(3, (min(bw, bh) // 6) * 2 + 1))
        mask = cv2.GaussianBlur(mask, (f_ksize, f_ksize), 0)
        alpha = mask[:, :, None]

        blended = (blurred.astype(np.float32) * alpha + roi.astype(np.float32) * (1.0 - alpha))
        frame_bgr[y1:y2, x1:x2] = np.clip(blended, 0, 255).astype(np.uint8)

    return frame_bgr


def blur_image_referee_faces_tight(
    image_path: str,
    output_path: str,
    tight_scale: float = 0.78,
) -> str:
    """Apply local 0-cost tight referee/official face blur to one tournament frame or thumbnail."""
    import cv2
    import numpy as np

    abs_in = os.path.abspath(str(image_path))
    abs_out = os.path.abspath(str(output_path))
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with Image.open(abs_in) as raw_im:
        pil_im = ImageOps.exif_transpose(raw_im).convert("RGB")
    bgr = cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)
    faces = detect_tournament_bystander_faces(bgr, tight_scale=tight_scale)
    if faces:
        apply_tight_face_blur_bgr(bgr, faces)
    out_rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    Image.fromarray(out_rgb).save(abs_out, format="JPEG", quality=93, subsampling=0)
    return abs_out


def _interpolate_tracked_face_boxes(
    prev_boxes: Sequence[Dict[str, Any]],
    next_boxes: Sequence[Dict[str, Any]],
    alpha: float,
) -> List[Dict[str, Any]]:
    """Smoothly interpolate detected referee boxes between keyframes by nearest-center matching."""
    if not prev_boxes and not next_boxes:
        return []
    if not prev_boxes:
        return [dict(b) for b in next_boxes]
    if not next_boxes:
        return [dict(b) for b in prev_boxes]

    matched_next: set[int] = set()
    blended: List[Dict[str, Any]] = []
    for pb in prev_boxes:
        px1, py1, px2, py2 = pb["pixel_box"]
        pcx = (px1 + px2) * 0.5
        pcy = (py1 + py2) * 0.5
        pbh = max(10.0, float(py2 - py1))
        max_dist = max(42.0, pbh * 1.6)
        best_j = -1
        best_d = max_dist + 1.0
        for j, nb in enumerate(next_boxes):
            if j in matched_next:
                continue
            nx1, ny1, nx2, ny2 = nb["pixel_box"]
            ncx = (nx1 + nx2) * 0.5
            ncy = (ny1 + ny2) * 0.5
            dist = ((ncx - pcx) ** 2 + (ncy - pcy) ** 2) ** 0.5
            if dist <= max_dist and dist < best_d:
                best_d = dist
                best_j = j
        if best_j >= 0:
            matched_next.add(best_j)
            nb = next_boxes[best_j]
            nx1, ny1, nx2, ny2 = nb["pixel_box"]
            blended.append(
                {
                    "pixel_box": [
                        int(round(px1 + (nx1 - px1) * alpha)),
                        int(round(py1 + (ny1 - py1) * alpha)),
                        int(round(px2 + (nx2 - px2) * alpha)),
                        int(round(py2 + (ny2 - py2) * alpha)),
                    ]
                }
            )
        elif alpha < 0.65:
            blended.append({"pixel_box": [px1, py1, px2, py2]})

    for j, nb in enumerate(next_boxes):
        if j not in matched_next and alpha >= 0.35:
            blended.append({"pixel_box": list(nb["pixel_box"])})
    return blended


def blur_video_clip_referee_faces(
    video_path: str,
    output_path: str,
    start_sec: float = 0.0,
    duration: float = 0.0,
    sample_every: int = 3,
    tight_scale: float = 0.78,
) -> str:
    """Trim a tournament video clip and apply tight local YuNet referee face blur, preserving audio."""
    import cv2

    abs_in = os.path.abspath(str(video_path))
    abs_out = os.path.abspath(str(output_path))
    if not os.path.isfile(abs_in):
        raise FileNotFoundError(f"Video file missing: {abs_in}")
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)

    ffmpeg = find_ffmpeg()
    step = max(1, int(sample_every or 3))
    tmp_dir = tempfile.mkdtemp(prefix="lion_vblur_")
    try:
        trim_mp4 = os.path.join(tmp_dir, "trim_src.mp4")
        trim_cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        if start_sec > 0.01:
            trim_cmd.extend(["-ss", f"{float(start_sec):.3f}"])
        if duration > 0.05:
            trim_cmd.extend(["-t", f"{float(duration):.3f}"])
        trim_cmd.extend(
            [
                "-i",
                abs_in,
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "16",
                "-pix_fmt",
                "yuv420p",
                "-an",
                trim_mp4,
            ]
        )
        proc_trim = run_subprocess_safe(trim_cmd, capture_output=True, text=True, timeout=60)
        if proc_trim.returncode != 0 or not os.path.isfile(trim_mp4):
            raise RuntimeError(f"FFmpeg trim failed: {(proc_trim.stderr or '')[:200]}")

        cap = cv2.VideoCapture(trim_mp4)
        if not cap.isOpened():
            raise RuntimeError(f"OpenCV failed to open trimmed clip: {trim_mp4}")

        frames: List[Any] = []
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                frames.append(frame)
        finally:
            cap.release()

        if not frames:
            raise RuntimeError("Trimmed video clip contained zero readable frames")

        h, w = int(frames[0].shape[0]), int(frames[0].shape[1])
        max_side = max(w, h)
        scale = 1600.0 / float(max_side) if max_side > 1600 else 1.0
        work_w = max(16, int(round(w * scale))) if scale < 1.0 else w
        work_h = max(16, int(round(h * scale))) if scale < 1.0 else h
        resolved_model, model_bytes = _load_yunet_model_bytes()
        detector = _create_yunet_detector(resolved_model, model_bytes, (work_w, work_h), 0.56)

        n_frames = len(frames)
        key_indices = list(range(0, n_frames, step))
        if key_indices[-1] != n_frames - 1:
            key_indices.append(n_frames - 1)

        key_dets: Dict[int, List[Dict[str, Any]]] = {}
        for ki in key_indices:
            key_dets[ki] = detect_tournament_bystander_faces(
                frames[ki],
                min_score=0.56,
                min_rel_height=0.014,
                tight_scale=tight_scale,
                detector=detector,
            )

        # Build per-frame boxes with smooth interpolation between keyframes
        enc_cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{w}x{h}",
            "-r",
            f"{fps:.4f}",
            "-i",
            "pipe:0",
        ]
        if start_sec > 0.01:
            enc_cmd.extend(["-ss", f"{float(start_sec):.3f}"])
        if duration > 0.05:
            enc_cmd.extend(["-t", f"{float(duration):.3f}"])
        enc_cmd.extend(
            [
                "-i",
                abs_in,
                "-map",
                "0:v:0",
                "-map",
                "1:a?",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-shortest",
                abs_out,
            ]
        )

        stderr_log = os.path.join(tmp_dir, "ffmpeg_err.log")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        with open(stderr_log, "wb") as err_f:
            proc = subprocess.Popen(
                enc_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=err_f,
                creationflags=creationflags,
            )
            try:
                assert proc.stdin is not None
                for k_pos, ki in enumerate(key_indices):
                    next_ki = key_indices[k_pos + 1] if k_pos + 1 < len(key_indices) else ki
                    end_i = next_ki if k_pos + 1 < len(key_indices) else n_frames
                    prev_b = key_dets[ki]
                    next_b = key_dets[next_ki]
                    span_i = max(1, next_ki - ki)
                    for fi in range(ki, end_i):
                        if fi == ki:
                            cur_boxes = prev_b
                        else:
                            alpha = float(fi - ki) / float(span_i)
                            cur_boxes = _interpolate_tracked_face_boxes(prev_b, next_b, alpha)
                        if cur_boxes:
                            apply_tight_face_blur_bgr(frames[fi], cur_boxes)
                        proc.stdin.write(frames[fi].tobytes())
            finally:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
                ret = proc.wait(timeout=120)

        if ret != 0 or not os.path.isfile(abs_out) or os.path.getsize(abs_out) <= 1024:
            err_msg = ""
            try:
                with open(stderr_log, "r", encoding="utf-8", errors="ignore") as ef:
                    err_msg = ef.read()[:300]
            except OSError:
                pass
            raise RuntimeError(f"FFmpeg blurred video encode failed (rc={ret}): {err_msg}")
        return abs_out
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
