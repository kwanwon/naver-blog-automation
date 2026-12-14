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
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple
import unicodedata

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
import requests

from modules.sns.media_utils import IMAGE_EXTS, resolve_korean_font
from modules.sns.sns_copywriter import _resolve_api_keys, _strip_json_fences, get_gemini_model
from utils.path_utils import get_app_data_dir, get_resource_path

_CACHE_LOCK = threading.RLock()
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
    """Ask Gemini Vision ONLY which Set-of-Mark face IDs belong to non-Lion third parties."""
    if not faces:
        return False, []
    key = (api_key or "").strip()
    if not key:
        key, _ = _resolve_api_keys()
    if not key:
        return False, []

    b64 = _encode_annotated_som_jpeg(image_path, faces, max_side=1280)
    model_name = get_gemini_model()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"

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
        "(such as the 1st-place center medalist on a podium clearly wearing '라이온')."
    )
    response_schema = {
        "type": "OBJECT",
        "properties": {
            "is_public_event": {"type": "BOOLEAN"},
            "blur_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
        },
        "required": ["is_public_event", "blur_ids"],
    }

    resp = requests.post(
        url,
        headers={"x-goog-api-key": key},
        json={
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                        {"text": prompt},
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": response_schema,
            },
        },
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(f"Gemini Vision HTTP {resp.status_code}: {resp.text[:200]}")
    candidates = resp.json().get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini Vision returned empty/safety-blocked candidates")
    cand = (candidates[0].get("content") or {}).get("parts") or []
    raw_txt = str((cand[0] if cand else {}).get("text") or "").strip()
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

    key = (api_key or "").strip()
    if not key:
        key, _ = _resolve_api_keys()
    if not key:
        return {"is_public_event_or_has_third_party": False, "regions": [], "skipped_reason": "no_api_key"}

    is_public, blur_ids = select_third_party_face_ids(image_path, faces, api_key=key)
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
