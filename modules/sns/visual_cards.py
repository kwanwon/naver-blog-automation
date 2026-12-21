# -*- coding: utf-8 -*-
"""Educational visual card materializer & weekly-capped AI illustration generator (0-won fallback)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
import json
import os
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from modules.sns.card_renderer import render_blog_guide_card, render_edu_info_card
from modules.sns.sns_copywriter import _load_dotenv_values_safe, _resolve_api_keys
from utils.path_utils import get_app_data_dir, get_config_dir

_BUDGET_LOCK = threading.RLock()
_OWNED_CARD_PREFIXES = ("edu_card_", "ai_illust_", "home_illust_")


def _get_visual_budget_path() -> str:
    return os.path.join(get_config_dir(), "sns_visual_budget.json")


def _cleanup_old_visual_cards(cards_dir: str, keep_days: int = 14) -> None:
    if not cards_dir or not os.path.isdir(cards_dir):
        return
    cutoff = datetime.now() - timedelta(days=max(1, int(keep_days)))
    try:
        for name in os.listdir(cards_dir):
            if not name.startswith(_OWNED_CARD_PREFIXES):
                continue
            full = os.path.join(cards_dir, name)
            if not os.path.isfile(full):
                continue
            try:
                if datetime.fromtimestamp(os.path.getmtime(full)) < cutoff:
                    os.remove(full)
            except OSError:
                pass
    except OSError:
        pass


def get_visual_cards_dir() -> str:
    """Return persistent directory for generated 9:16 infographic cards and AI illustrations."""
    d = os.path.join(get_app_data_dir(), "sns_visual_cards")
    os.makedirs(d, exist_ok=True)
    return d


def _iso_week_key(dt: Optional[datetime] = None) -> str:
    iso = (dt or datetime.now()).isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def load_visual_budget(budget_path: Optional[str] = None) -> Dict[str, Any]:
    """Load weekly AI illustration budget configuration and usage history."""
    path = os.path.abspath(budget_path) if budget_path else _get_visual_budget_path()
    default_data: Dict[str, Any] = {"enabled": True, "weekly_limit": 2, "history": []}
    with _BUDGET_LOCK:
        if not os.path.isfile(path):
            return default_data
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return default_data
            raw_limit = data.get("weekly_limit")
            return {
                "enabled": bool(data.get("enabled", True)),
                "weekly_limit": max(0, int(raw_limit) if raw_limit is not None else 2),
                "history": [h for h in (data.get("history") or []) if isinstance(h, dict)][-60:],
            }
        except Exception:
            return default_data


def save_visual_budget(data: Dict[str, Any], budget_path: Optional[str] = None) -> None:
    """Atomically persist weekly AI illustration budget state."""
    path = os.path.abspath(budget_path) if budget_path else _get_visual_budget_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw_limit = data.get("weekly_limit")
    trimmed = {
        "enabled": bool(data.get("enabled", True)),
        "weekly_limit": max(0, int(raw_limit) if raw_limit is not None else 2),
        "history": [h for h in (data.get("history") or []) if isinstance(h, dict)][-60:],
    }
    with _BUDGET_LOCK:
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(trimmed, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise


def set_ai_illustration_enabled(
    enabled: bool,
    weekly_limit: Optional[int] = None,
    budget_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Toggle weekly AI illustration generation ON/OFF and optionally adjust weekly limit."""
    with _BUDGET_LOCK:
        data = load_visual_budget(budget_path=budget_path)
        data["enabled"] = bool(enabled)
        if weekly_limit is not None:
            data["weekly_limit"] = max(0, int(weekly_limit))
        save_visual_budget(data, budget_path=budget_path)
        return get_ai_illustration_budget_status(budget_path=budget_path)


def get_ai_illustration_budget_status(
    budget_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Return current ISO-week usage summary for AI illustration calls."""
    data = load_visual_budget(budget_path=budget_path)
    week_key = _iso_week_key(now)
    used_this_week = sum(
        1 for entry in (data.get("history") or []) if str(entry.get("week_key") or "") == week_key
    )
    limit = max(0, int(data.get("weekly_limit", 2)))
    enabled = bool(data.get("enabled", True))
    remaining = max(0, limit - used_this_week) if enabled else 0
    return {
        "enabled": enabled,
        "weekly_limit": limit,
        "used_this_week": used_this_week,
        "remaining": remaining,
        "week_key": week_key,
    }


def can_use_ai_illustration(
    budget_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """Return True only when AI illustrations are enabled and weekly quota remains."""
    status = get_ai_illustration_budget_status(budget_path=budget_path, now=now)
    return bool(status["enabled"] and status["remaining"] > 0)


def record_ai_illustration_use(
    topic: str,
    image_path: str,
    budget_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Record one AI illustration generation event for the current ISO week."""
    cur_now = now or datetime.now()
    with _BUDGET_LOCK:
        data = load_visual_budget(budget_path=budget_path)
        history = list(data.get("history") or [])
        history.append(
            {
                "week_key": _iso_week_key(cur_now),
                "created_at": cur_now.strftime("%Y-%m-%dT%H:%M:%S"),
                "topic": str(topic or "")[:60],
                "image_path": str(image_path or ""),
            }
        )
        data["history"] = history[-60:]
        save_visual_budget(data, budget_path=budget_path)
        return get_ai_illustration_budget_status(budget_path=budget_path, now=cur_now)


def generate_home_routine_illustration(
    concept_prompt_en: str,
    topic: str = "",
    output_dir: Optional[str] = None,
    budget_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> str:
    """Generate one clean text-free illustration via Gemini Image API if weekly quota allows."""
    if not can_use_ai_illustration(budget_path=budget_path, now=now):
        return ""
    gemini_key, _ = _resolve_api_keys()
    if not gemini_key:
        return ""

    clean_concept = " ".join(str(concept_prompt_en or "").strip().split())
    if not clean_concept:
        clean_concept = "A Korean elementary student practicing a safe, calm posture balance exercise indoors"

    dotenv_map = _load_dotenv_values_safe()
    model = (os.getenv("GEMINI_IMAGE_MODEL") or dotenv_map.get("GEMINI_IMAGE_MODEL") or "gemini-2.5-flash-image").strip() or "gemini-2.5-flash-image"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    full_prompt = (
        f"{clean_concept}. "
        "Style: warm, bright, modern flat Korean health/education vector illustration on a soft cream/mint backdrop. "
        "Clear posture demonstration suitable for parents and children. "
        "CRITICAL: strictly NO text, NO letters, NO Korean characters, NO English words, NO numbers, NO watermarks."
    )

    try:
        resp = requests.post(
            url,
            headers={"x-goog-api-key": gemini_key},
            json={
                "contents": [{"parts": [{"text": full_prompt}]}],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            },
            timeout=45,
        )
        if not resp.ok:
            raise RuntimeError(f"Gemini Image HTTP {resp.status_code}: {resp.text[:200]}")
        candidates = resp.json().get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        b64_img = ""
        for part in parts:
            inline = part.get("inlineData") if isinstance(part, dict) else None
            if isinstance(inline, dict) and inline.get("data"):
                b64_img = str(inline["data"])
                break
        if not b64_img:
            return ""

        raw_bytes = base64.b64decode(b64_img)
        if len(raw_bytes) < 2048:
            return ""

        target_dir = os.path.abspath(output_dir) if output_dir else get_visual_cards_dir()
        os.makedirs(target_dir, exist_ok=True)
        _cleanup_old_visual_cards(target_dir)

        out_path = os.path.join(target_dir, f"ai_illust_{int(time.time())}_{secrets.token_hex(3)}.png")
        with open(out_path, "wb") as f:
            f.write(raw_bytes)

        record_ai_illustration_use(topic=topic, image_path=out_path, budget_path=budget_path, now=now)
        print(f"[Step 2] [VisualCards] 주간 AI 일러스트 생성 완료 -> {os.path.basename(out_path)} (상태: 성공)")
        return out_path
    except Exception as ex:
        print(f"[Step 2] [VisualCards] AI 일러스트 생성 건너뜀(0원 인포카드 폴백): {ex}")
        return ""


def _coerce_str_list(val: Any) -> List[str]:
    if isinstance(val, list):
        return [str(x) for x in val if x is not None]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def get_visual_card_spec_path(card_path: str) -> str:
    """Return sidecar JSON spec path used to render animated motion infographic cards."""
    if not card_path:
        return ""
    return f"{os.path.splitext(str(card_path))[0]}.spec.json"


def materialize_visual_card(
    spec: Dict[str, Any],
    shared_illustration_path: str = "",
    allow_ai_illustration: bool = True,
    topic: str = "",
    output_dir: Optional[str] = None,
    budget_path: Optional[str] = None,
    backdrop_image_path: str = "",
) -> Tuple[str, str]:
    """Render a 9:16 educational infographic card image and return (card_path, used_illustration_path)."""
    kind = str(spec.get("kind") or "step_guide").strip().lower()
    if kind not in ("compare_table", "step_guide", "key_points"):
        kind = "step_guide"

    used_illust = ""
    if kind == "step_guide":
        if shared_illustration_path and os.path.isfile(shared_illustration_path):
            used_illust = shared_illustration_path
        elif allow_ai_illustration:
            illust_prompt = str(spec.get("illust_prompt_en") or "").strip()
            if illust_prompt:
                used_illust = generate_home_routine_illustration(
                    concept_prompt_en=illust_prompt,
                    topic=topic or str(spec.get("title") or ""),
                    output_dir=output_dir,
                    budget_path=budget_path,
                )

    img = render_edu_info_card(
        kind=kind,
        title=str(spec.get("title") or ""),
        kicker=str(spec.get("kicker") or ""),
        items=_coerce_str_list(spec.get("items")),
        left_title=str(spec.get("left_title") or ""),
        left_items=_coerce_str_list(spec.get("left_items")),
        right_title=str(spec.get("right_title") or ""),
        right_items=_coerce_str_list(spec.get("right_items")),
        illustration_path=used_illust,
        backdrop_image_path=backdrop_image_path,
    )
    target_dir = os.path.abspath(output_dir) if output_dir else get_visual_cards_dir()
    os.makedirs(target_dir, exist_ok=True)
    _cleanup_old_visual_cards(target_dir)

    out_path = os.path.join(target_dir, f"edu_card_{int(time.time())}_{secrets.token_hex(3)}.jpg")
    img.save(out_path, format="JPEG", quality=92)
    try:
        spec_payload = {
            "kind": kind,
            "title": str(spec.get("title") or ""),
            "kicker": str(spec.get("kicker") or ""),
            "items": _coerce_str_list(spec.get("items")),
            "left_title": str(spec.get("left_title") or ""),
            "left_items": _coerce_str_list(spec.get("left_items")),
            "right_title": str(spec.get("right_title") or ""),
            "right_items": _coerce_str_list(spec.get("right_items")),
            "illustration_path": used_illust,
            "backdrop_image_path": backdrop_image_path,
        }
        spec_path = get_visual_card_spec_path(out_path)
        with open(spec_path, "w", encoding="utf-8") as sf:
            json.dump(spec_payload, sf, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return out_path, used_illust


def _extract_home_guide_from_blog(title: str, content: str) -> Tuple[str, List[str], str]:
    """Extract a concise guide title, 3 short actionable steps, and an English scene prompt from blog text."""
    clean_body = re.sub(r"\s+", " ", str(content or "")).strip()
    m_tip = re.search(r"바로\s*['\"]?([^'\"\n.!?]{3,32})['\"]?\s*(?:입니다|이에요|예요)", clean_body)
    guide_title = m_tip.group(1).strip() if m_tip else (str(title or "오늘 밤 1분 실천 루틴").strip()[:28])

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", clean_body)
        if s.strip() and 10 <= len(s.strip()) <= 95
    ]
    action_kw = ("의자", "허리", "눈", "호흡", "무릎", "어깨", "손", "벽", "발", "숨", "천천히", "자세", "반복", "스트레칭")
    picked = [s for s in sentences if any(k in s for k in action_kw)][-3:]
    if len(picked) < 3:
        picked = sentences[-3:] if len(sentences) >= 3 else [
            "허리를 바르게 세우고 어깨 힘을 편안히 빼세요",
            "호흡을 천천히 고르며 1분 동안 집중해서 따라 해요",
            "무리하지 않고 매일 조금씩 반복하는 것이 핵심이에요",
        ]
    steps = [re.sub(r"[,;]+$", "", s)[:44].strip() for s in picked[:3]]

    joined = f"{guide_title} {' '.join(steps)}"
    if "눈" in joined or "8자" in joined:
        prompt_en = "A child sitting upright on a chair with eyes gently relaxed practicing calm eye rotation exercise in a warm home living room"
    elif "호흡" in joined or "명상" in joined:
        prompt_en = "A parent and child sitting comfortably upright practicing calm deep belly breathing together in a cozy sunlit room"
    elif "목" in joined or "거북목" in joined or "어깨" in joined or "벽" in joined:
        prompt_en = "A child standing against a clean wall demonstrating upright neck and shoulder posture alignment exercise"
    else:
        prompt_en = "An athletic child in clean martial arts uniform practicing single-leg posture balance safely on a soft mat"

    return guide_title, steps, prompt_en


def prepare_blog_visual_asset(
    title: str,
    content: str,
    output_dir: str,
    allow_ai_illustration: bool = True,
    budget_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a 1080x1080 blog guide card (+ weekly-capped AI illustration) inside output_dir for Blog & Shorts reuse."""
    if not output_dir or not os.path.isdir(output_dir):
        return {}
    try:
        guide_title, steps, prompt_en = _extract_home_guide_from_blog(title, content)
        illust_path = ""
        used_ai = False
        if allow_ai_illustration and can_use_ai_illustration(budget_path=budget_path):
            illust_path = generate_home_routine_illustration(
                concept_prompt_en=prompt_en,
                topic=title or guide_title,
                budget_path=budget_path,
            )
            used_ai = bool(illust_path and os.path.isfile(illust_path))

        card_img = render_blog_guide_card(
            title=guide_title,
            kicker="오늘 밤 1분 홈 루틴",
            items=steps,
            illustration_path=illust_path,
        )
        blog_card_path = os.path.join(os.path.abspath(output_dir), "z_99_guide_card.jpg")
        card_img.save(blog_card_path, format="JPEG", quality=92)
        return {
            "blog_card_path": blog_card_path,
            "illustration_path": illust_path,
            "used_ai": used_ai,
            "guide_title": guide_title,
            "steps": steps,
        }
    except Exception as ex:
        print(f"[Step 2] [VisualCards] 블로그 가이드 카드 생성 건너뜀: {ex}")
        return {}
