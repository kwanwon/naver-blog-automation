# -*- coding: utf-8 -*-
"""Topic-to-folder auto-matcher (macOS NFD-safe), unused media rotation, and series tracker."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from modules.sns.media_utils import IMAGE_EXTS, MOTION_EXTS, VIDEO_EXTS, is_animated_media
from modules.sns.privacy_blur import get_original_photo_path, is_visual_card_path
from utils.path_utils import (
    get_app_data_dir,
    get_config_dir,
    get_resource_path,
    resolve_blog_cafe_photo_dir,
)

TOPIC_PRESETS: Dict[str, Dict[str, Any]] = {
    "낙법": {
        "keywords": ["낙법"],
        "theme": "action",
        "mood": "energetic",
        "voice": "gemini_story",
        "pace": "fast",
    },
    "음악 줄넘기": {
        "keywords": ["줄넘기", "음악줄넘기"],
        "theme": "action",
        "mood": "jump",
        "voice": "gemini_story",
        "pace": "fast",
    },
    "레크레이션": {
        "keywords": ["레크레이션", "놀이"],
        "theme": "kids",
        "mood": "fun",
        "voice": "gemini_story",
        "pace": "fast",
    },
    "라이온 티칭": {
        "keywords": ["호신술", "낙법", "발차기", "기계체조", "자세교정"],
        "theme": "series",
        "mood": "energetic",
        "voice": "gemini_news",
        "pace": "teaching",
    },
    "라이온 체육관 홍보": {
        "keywords": ["시범", "행사", "캠프", "예절", "인성", "외발자전거"],
        "theme": "kids",
        "mood": "warm",
        "voice": "gemini_story",
        "pace": "standard",
    },
    "합기도 뉴스": {
        "keywords": ["대회", "시범", "default_images"],
        "theme": "news",
        "mood": "news",
        "voice": "gemini_news",
        "pace": "news",
    },
}

SERIES_ROADMAPS: Dict[str, Dict[str, Any]] = {
    "낙법": {
        "aliases": ["낙법 마스터", "낙법 시리즈"],
        "episodes": [
            "전방 낙법 — 손목 안 다치는 턱 당기기 기초",
            "측방 낙법 — 옆으로 굴러 충격 분산하는 원리",
            "후방 낙법 — 뒤로 넘어질 때 머리 보호하는 핵심",
            "회전 낙법 — 실전 구르기와 대련 연결 동작",
        ],
        "next_series": "대련",
        "next_series_teaser": "다음 시리즈: 실전 대련 입문 1편에서 만나요!",
    },
    "대련": {
        "aliases": ["대련 입문", "실전 대련"],
        "episodes": [
            "기본 스탠스와 거리 감각",
            "스텝과 방어 자세",
            "낙법과 연결하는 안전 대련",
        ],
        "next_series": "호신술",
        "next_series_teaser": "다음 시리즈: 실전 호신술 1편에서 계속됩니다!",
    },
    "음악 줄넘기": {
        "aliases": ["줄넘기"],
        "episodes": [
            "줄 길이와 리듬 기본 뛰기",
            "엇갈려 뛰기·구보 뛰기 연결",
            "음악 맞춘 단체 안무 완성",
        ],
        "next_series": "레크레이션",
        "next_series_teaser": "다음 시리즈: 신나는 체육관 레크레이션 1편으로 이어집니다!",
    },
    "라이온 티칭": {
        "aliases": ["티칭"],
        "episodes": [
            "바른 자세와 호흡 기초",
            "넘어져도 안 다치는 낙법 기초",
            "자신감 키우는 발차기 밸런스",
            "생활 호신술 핵심 동작",
        ],
        "next_series": "대련",
        "next_series_teaser": "다음 시리즈: 실전 대련 입문 1편에서 만나요!",
    },
}


def _load_merged_roadmaps() -> Dict[str, Dict[str, Any]]:
    roadmaps: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in SERIES_ROADMAPS.items()}
    override_path = os.path.join(get_config_dir(), "sns_series_roadmaps.json")
    if os.path.isfile(override_path):
        try:
            with open(override_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for key, val in raw.items():
                    if isinstance(val, dict) and val.get("episodes"):
                        roadmaps[_nfc(key)] = dict(val)
        except Exception:
            pass
    return roadmaps


def get_series_roadmap(series_name: str) -> Dict[str, Any] | None:
    """Resolve a series roadmap (including user overrides) matching series_name or alias."""
    norm_target = _norm_key(series_name)
    if not norm_target:
        return None
    roadmaps = _load_merged_roadmaps()
    for key, entry in roadmaps.items():
        if _norm_key(key) == norm_target:
            res = dict(entry)
            res["series_key"] = key
            return res
        aliases = entry.get("aliases") or []
        if any(_norm_key(a) == norm_target or _norm_key(a) in norm_target for a in aliases):
            res = dict(entry)
            res["series_key"] = key
            return res
    for key, entry in roadmaps.items():
        if _norm_key(key) in norm_target:
            res = dict(entry)
            res["series_key"] = key
            return res
    return None


def get_episode_roadmap_context(series_name: str, episode_number: int) -> Dict[str, Any]:
    """Return structured curriculum context & authentic next-episode teaser hint for an episode."""
    ep = max(1, int(episode_number or 1))
    roadmap = get_series_roadmap(series_name)
    if not roadmap or not roadmap.get("episodes"):
        return {
            "matched": False,
            "series_key": _nfc(series_name),
            "episode_number": ep,
            "total_episodes": 0,
            "current_topic": "",
            "next_episode_topic": "",
            "is_series_finale": False,
            "next_series_name": "",
            "next_teaser_hint": "",
        }

    episodes: List[str] = [str(x).strip() for x in roadmap.get("episodes") or [] if str(x).strip()]
    total_eps = len(episodes)
    idx = min(ep - 1, total_eps - 1)
    current_topic = episodes[idx]
    is_finale = ep >= total_eps
    next_ep_topic = "" if is_finale else episodes[ep]
    next_series = str(roadmap.get("next_series") or "").strip()

    if not is_finale:
        teaser = f"다음 편 예고: {ep + 1}편({next_ep_topic})에서 계속됩니다!"
    else:
        teaser = str(roadmap.get("next_series_teaser") or "").strip()
        if not teaser and next_series:
            teaser = f"다음 시리즈: {next_series} 1편에서 만나요!"

    return {
        "matched": True,
        "series_key": str(roadmap.get("series_key") or _nfc(series_name)),
        "episode_number": ep,
        "total_episodes": total_eps,
        "current_topic": current_topic,
        "next_episode_topic": next_ep_topic,
        "is_series_finale": is_finale,
        "next_series_name": next_series,
        "next_teaser_hint": teaser,
    }


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).strip()


def _norm_key(text: str) -> str:
    cleaned = re.sub(r"[\s,._\-]+", "", _nfc(text).lower())
    return cleaned


def _get_media_history_path() -> str:
    return os.path.join(get_config_dir(), "sns_media_history.json")


_HISTORY_LOCK = threading.RLock()


def _norm_media_path(p: str) -> str:
    raw = str(p or "")
    if not raw:
        return ""
    try:
        resolved = os.path.realpath(os.path.abspath(raw))
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(unicodedata.normalize("NFC", resolved))


def _load_media_history_records() -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    """Load media usage history supporting both legacy list format and LRU timestamp/count records."""
    path = _get_media_history_path()
    with _HISTORY_LOCK:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    raw_recs = data.get("records") if isinstance(data.get("records"), dict) else {}
                    records: Dict[str, Dict[str, Any]] = {}
                    for raw_p, meta in raw_recs.items():
                        if not raw_p or not isinstance(meta, dict):
                            continue
                        try:
                            ts_v = float(meta.get("last_used_ts") or 0.0)
                            cnt_v = max(1, int(meta.get("count") or 1))
                        except (TypeError, ValueError):
                            continue
                        np = _norm_media_path(raw_p)
                        prev = records.get(np)
                        if prev is not None:
                            records[np] = {
                                "last_used_ts": max(prev["last_used_ts"], ts_v),
                                "count": max(prev["count"], cnt_v),
                            }
                        else:
                            records[np] = {"last_used_ts": ts_v, "count": cnt_v}
                    raw_order = data.get("order") if isinstance(data.get("order"), list) else []
                    order = [_norm_media_path(p) for p in raw_order if p]
                    if not order and records:
                        order = [k for k, _ in sorted(records.items(), key=lambda kv: kv[1]["last_used_ts"])]
                    return order, records
                if isinstance(data, list):
                    order = [_norm_media_path(p) for p in data if p]
                    records = {
                        p: {"last_used_ts": float(idx + 1), "count": 1}
                        for idx, p in enumerate(order)
                    }
                    return order, records
            except Exception:
                pass
    return [], {}


def _load_media_history() -> List[str]:
    order, _ = _load_media_history_records()
    return order


def record_used_media(media_paths: List[str]) -> None:
    """Record used media paths with LRU timestamps and usage counts for fair round-robin rotation."""
    if not media_paths:
        return
    path = _get_media_history_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _HISTORY_LOCK:
        existing, records = _load_media_history_records()
        max_prev_ts = max((float(v.get("last_used_ts") or 0.0) for v in records.values()), default=0.0)
        base_ts = max(time.time(), max_prev_ts + 0.01)
        seen_in_call: Set[str] = set()
        offset = 0
        for item in media_paths:
            if not item or is_visual_card_path(item):
                continue
            orig_item = get_original_photo_path(item) or item
            norm_item = _norm_media_path(orig_item)
            if not norm_item or norm_item in seen_in_call:
                continue
            seen_in_call.add(norm_item)
            prev = records.get(norm_item) or {}
            records[norm_item] = {
                "last_used_ts": base_ts + offset * 0.0001,
                "count": int(prev.get("count") or 0) + 1,
            }
            offset += 1
            existing = [p for p in existing if p != norm_item]
            existing.append(norm_item)

        if not seen_in_call:
            return

        # Keep up to 1000 records ordered by recency
        if len(records) > 1000:
            keep_keys = {
                k for k, _ in sorted(records.items(), key=lambda kv: kv[1]["last_used_ts"])[-1000:]
            }
            records = {k: v for k, v in records.items() if k in keep_keys}
        existing = existing[-1000:]
        payload = {"order": existing, "records": records}
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def _load_smart_folder_rules() -> Dict[str, List[str]]:
    rules: Dict[str, List[str]] = {}
    for cand in (
        os.path.join(get_config_dir(), "smart_folder_rules.json"),
        get_resource_path(os.path.join("config", "smart_folder_rules.json")),
        os.path.abspath(os.path.join("config", "smart_folder_rules.json")),
    ):
        if os.path.isfile(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for folder_key, info in raw.items():
                        kws = info.get("keywords") if isinstance(info, dict) else []
                        rules[_nfc(folder_key)] = [_nfc(k) for k in (kws or []) if str(k).strip()]
                break
            except Exception:
                pass
    return rules


def _candidate_photo_roots() -> List[str]:
    app_data = get_app_data_dir()
    roots = [
        resolve_blog_cafe_photo_dir(app_data, create=False),
        os.path.join(app_data, "블로그사진폴더"),
        os.path.join(app_data, "밴드사진폴더"),
        os.path.abspath("블로그사진폴더"),
        os.path.abspath("자동포스팅용블로그-카페사진폴더"),
        os.path.abspath("밴드사진폴더"),
    ]
    unique: List[str] = []
    seen: Set[str] = set()
    for r in roots:
        if r and os.path.isdir(r):
            norm_r = _norm_media_path(r)
            if norm_r and norm_r not in seen:
                seen.add(norm_r)
                unique.append(os.path.abspath(r))
    return unique


def _list_folder_media(folder_path: str) -> List[str]:
    supported = IMAGE_EXTS | VIDEO_EXTS | MOTION_EXTS
    items: List[str] = []
    try:
        for fn in sorted(os.listdir(folder_path)):
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext in supported:
                full = os.path.join(folder_path, fn)
                if os.path.isfile(full):
                    items.append(full)
    except OSError:
        pass
    return items


def _resolve_preset_meta(topic: str) -> Dict[str, Any]:
    nfc_topic = _nfc(topic)
    norm_topic = _norm_key(nfc_topic)
    for preset_name, meta in TOPIC_PRESETS.items():
        if _norm_key(preset_name) == norm_topic or _norm_key(preset_name) in norm_topic:
            return dict(meta)
    for preset_name, meta in TOPIC_PRESETS.items():
        if any(_norm_key(kw) in norm_topic for kw in meta.get("keywords", [])):
            return dict(meta)
    return {
        "keywords": [tok for tok in re.split(r"[\s,]+", nfc_topic) if tok],
        "theme": "action",
        "mood": "energetic",
        "voice": "gemini_story",
        "pace": "standard",
    }


def match_topic_media(
    topic: str,
    max_items: int = 8,
    exclude_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Match a topic string to local dojo photo/video folders and return unused-first / LRU-rotated media."""
    preset = _resolve_preset_meta(topic)
    raw_keywords: List[str] = list(preset.get("keywords") or [])
    for tok in re.split(r"[\s,/]+", _nfc(topic)):
        if tok and tok not in raw_keywords:
            raw_keywords.append(tok)

    norm_keywords = [_norm_key(kw) for kw in raw_keywords if _norm_key(kw)]
    smart_rules = _load_smart_folder_rules()

    scored_folders: List[Tuple[int, str, List[str]]] = []
    seen_folders: Set[str] = set()

    for root in _candidate_photo_roots():
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if entry.startswith("."):
                continue
            full_dir = os.path.join(root, entry)
            if not os.path.isdir(full_dir):
                continue
            abs_dir = os.path.abspath(full_dir)
            norm_dir = _norm_media_path(abs_dir)
            if norm_dir in seen_folders:
                continue
            seen_folders.add(norm_dir)

            media_list = _list_folder_media(abs_dir)
            if not media_list:
                continue

            nfc_entry = _nfc(entry)
            norm_entry = _norm_key(nfc_entry)
            rule_kws = [_norm_key(k) for k in smart_rules.get(nfc_entry, [])]

            score = 0
            for kw in norm_keywords:
                if kw == norm_entry:
                    score += 10
                elif kw in norm_entry or norm_entry in kw:
                    score += 6
                if any(kw == rk or kw in rk for rk in rule_kws):
                    score += 4

            if score > 0:
                scored_folders.append((score, abs_dir, media_list))

    scored_folders.sort(key=lambda item: (-item[0], item[1]))

    matched_folders = [item[1] for item in scored_folders]
    candidate_media: List[str] = []
    seen_media: Set[str] = set()
    for _, _, files in scored_folders:
        for fpath in files:
            nf = _norm_media_path(fpath)
            if nf and nf not in seen_media:
                seen_media.add(nf)
                candidate_media.append(fpath)

    # Separate oversized generated graphics (> 2.5MB .png) from real camera photos/videos
    def _is_oversized_png(p: str) -> bool:
        if os.path.splitext(p)[1].lower() != ".png":
            return False
        try:
            return os.path.getsize(p) > 2_500_000
        except OSError:
            return False

    regular_media = [p for p in candidate_media if not _is_oversized_png(p)]
    oversized_pngs = [p for p in candidate_media if _is_oversized_png(p)]

    excluded_set = {_norm_media_path(p) for p in (exclude_paths or []) if p}
    if excluded_set:
        filtered_regular = [p for p in regular_media if _norm_media_path(p) not in excluded_set]
        if filtered_regular:
            regular_media = filtered_regular
        filtered_pngs = [p for p in oversized_pngs if _norm_media_path(p) not in excluded_set]
        if filtered_pngs:
            oversized_pngs = filtered_pngs

    # Sort regular media: unused first, then least-used & oldest-used (true LRU round-robin)
    _, usage_records = _load_media_history_records()

    def _media_priority(p: str) -> Tuple[int, float, int, str]:
        rec = usage_records.get(_norm_media_path(p)) or {}
        use_count = int(rec.get("count") or 0)
        last_ts = float(rec.get("last_used_ts") or 0.0)
        bn = _nfc(os.path.basename(p))
        is_video = 0 if (os.path.splitext(p)[1].lower() in (VIDEO_EXTS | MOTION_EXTS) or is_animated_media(p)) else 1
        is_dojo_shot = 0 if ("양양" in bn or is_video == 0) else 1
        return (use_count, last_ts, is_dojo_shot, bn)

    regular_sorted = sorted(regular_media, key=_media_priority)
    if len(regular_sorted) >= min(3, max_items):
        pool = regular_sorted
    else:
        pool = regular_sorted + sorted(oversized_pngs, key=_media_priority)

    # Interleave videos/GIFs with real photos cleanly, capped to max_items
    videos = [
        p for p in pool
        if os.path.splitext(p)[1].lower() in (VIDEO_EXTS | MOTION_EXTS) or is_animated_media(p)
    ]
    video_set = set(videos)
    images = [p for p in pool if p not in video_set and os.path.splitext(p)[1].lower() in IMAGE_EXTS]
    ordered_pool: List[str] = []
    if videos and images:
        v_take = videos[:2]
        i_take = images[: max(1, max_items - len(v_take))]
        ordered_pool = i_take[:1] + v_take[:1] + i_take[1:2] + v_take[1:2] + i_take[2:]
        if len(ordered_pool) < max_items:
            picked_norms = {_norm_media_path(p) for p in ordered_pool}
            for extra in videos[2:] + pool:
                if len(ordered_pool) >= max_items:
                    break
                if _norm_media_path(extra) not in picked_norms:
                    picked_norms.add(_norm_media_path(extra))
                    ordered_pool.append(extra)
    else:
        ordered_pool = pool

    picked = ordered_pool[: max(1, int(max_items))]
    fresh_count = sum(1 for p in picked if int((usage_records.get(_norm_media_path(p)) or {}).get("count") or 0) == 0)
    recycled_count = len(picked) - fresh_count
    low_fresh_warning = bool(recycled_count > 0 and fresh_count < min(3, max(1, int(max_items))))
    if low_fresh_warning:
        print(
            f"[Step 2] [TopicMatcher] ⚠️ '{topic}' 폴더 새 사진 부족 "
            f"(신규 {fresh_count}개 · 오래된 사진 순환 {recycled_count}개 — 새 사진 보충 권장)"
        )

    return {
        "matched_folders": matched_folders,
        "media_paths": picked,
        "fresh_count": fresh_count,
        "recycled_count": recycled_count,
        "low_fresh_media_warning": low_fresh_warning,
        "recommended_theme": preset.get("theme", "action"),
        "recommended_mood": preset.get("mood", "energetic"),
        "recommended_voice": preset.get("voice", "gemini_story"),
        "recommended_pace": preset.get("pace", "standard"),
    }


def get_motion_clips_dir(create: bool = True) -> str:
    """Return dedicated dojo GIF / short motion clips directory (<app_data_dir>/sns_motion_clips)."""
    d = os.path.join(get_app_data_dir(), "sns_motion_clips")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def pick_dojo_motion_clips(
    topic: str = "",
    max_clips: int = 2,
    exclude_paths: Optional[Sequence[str]] = None,
    dedicated_only: bool = False,
) -> List[str]:
    """Select clean caption-free dojo GIFs or short video clips to enrich photo-only Shorts.

    Priority:
      1. Dedicated user motion folder (<app_data_dir>/sns_motion_clips)
      2. (When dedicated_only=False) Raw short clips/GIFs inside dojo photo roots (blog/band folders).
    """
    want = max(0, int(max_clips or 0))
    if want <= 0:
        return []

    preset = _resolve_preset_meta(topic) if topic else {}
    raw_keywords: List[str] = list(preset.get("keywords") or [])
    for tok in re.split(r"[\s,/]+", _nfc(topic or "")):
        if tok and tok not in raw_keywords:
            raw_keywords.append(tok)
    norm_keywords = [_norm_key(kw) for kw in raw_keywords if _norm_key(kw)]

    excluded_set = {_norm_media_path(p) for p in (exclude_paths or []) if p}
    _, usage_records = _load_media_history_records()

    topic_blob = _nfc(f"{topic or ''} {' '.join(raw_keywords)}").lower()
    specific_clip_guards: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...]], ...] = (
        (("차량", "챠량", "탑승", "셔틀", "버스"), ("차량", "셔틀", "등하원", "승차", "통학", "하원")),
        (("금메달", "메달", "우승", "시상", "입상"), ("대회", "메달", "우승", "선수", "시합", "대련", "전국체전", "도지사", "대통령기", "국무총리")),
        (("득점", "방족", "겨루기", "발차기"), ("대련", "발차기", "대회", "시합", "호신", "겨루기", "합기도", "무도")),
        (("심사장", "승단", "승급"), ("심사", "승단", "승급", "합기도", "도장", "예절", "인사")),
        (("건물오르기", "간판"), ("도장", "체육관", "합기도", "운동", "성장", "체력", "운동회", "키성장", "자세", "체중", "비만", "부상", "집중력")),
    )
    clinical_terms = ("비염", "코막힘", "비염약", "알레르기", "감기", "독감", "아토피", "치아", "충치", "시력", "안과", "이비인후과")
    exercise_terms = ("합기도", "운동", "대련", "자세", "성장", "체력", "운동회", "스트레칭", "낙법", "호신")
    is_strictly_clinical = (
        dedicated_only
        and bool(topic_blob.strip())
        and any(ct in topic_blob for ct in clinical_terms)
        and not any(et in topic_blob for et in exercise_terms)
    )

    motion_exts = VIDEO_EXTS | MOTION_EXTS
    candidates: List[Tuple[int, int, float, str, str]] = []
    seen_paths: Set[str] = set()

    def _consider_file(fpath: str, base_bonus: int, folder_hint: str = "") -> None:
        if not fpath or not os.path.isfile(fpath):
            return
        ext = os.path.splitext(fpath)[1].lower()
        if ext not in motion_exts and not (ext == ".webp" and is_animated_media(fpath)):
            return
        norm_p = _norm_media_path(fpath)
        if not norm_p or norm_p in seen_paths or norm_p in excluded_set:
            return
        try:
            if os.path.getsize(fpath) < 10_240:
                return
        except OSError:
            return

        bn = _nfc(os.path.basename(fpath))
        norm_bn = _norm_key(f"{folder_hint} {bn}")
        kw_score = 0
        for kw in norm_keywords:
            if kw and kw in norm_bn:
                kw_score += 5

        if topic_blob.strip():
            bn_low = _nfc(f"{folder_hint} {bn}").lower()
            for clip_tokens, allowed_topic_tokens in specific_clip_guards:
                if any(ct in bn_low for ct in clip_tokens):
                    if not any(at in topic_blob for at in allowed_topic_tokens):
                        return
        if is_strictly_clinical and kw_score <= 0:
            return

        seen_paths.add(norm_p)
        if ext in MOTION_EXTS:
            kw_score += 2  # Slightly prefer crisp GIFs when equally relevant
        eff_bonus = base_bonus
        if dedicated_only and base_bonus == 12:
            bn_role_low = _nfc(f"{folder_hint} {bn}").lower()
            if any(rk in bn_role_low for rk in ("아기사자", "앵커", "anchor", "babylion", "baby_lion")):
                if not any(rk in topic_blob for rk in ("아기사자", "앵커", "anchor", "babylion", "baby_lion")):
                    eff_bonus = 4
        rec = usage_records.get(norm_p) or {}
        use_cnt = int(rec.get("count") or 0)
        last_ts = float(rec.get("last_used_ts") or 0.0)
        candidates.append((-(eff_bonus + kw_score), use_cnt, last_ts, bn, os.path.abspath(fpath)))

    # 1. Dedicated dojo GIF / motion clips folder (highest priority)
    motion_root = get_motion_clips_dir(create=False)
    if os.path.isdir(motion_root):
        try:
            for r, _ds, fs in os.walk(motion_root):
                for fn in sorted(fs):
                    if fn.startswith("."):
                        continue
                    rel_parent = os.path.basename(r) if os.path.abspath(r) != os.path.abspath(motion_root) else ""
                    _consider_file(os.path.join(r, fn), base_bonus=12, folder_hint=rel_parent)
        except OSError:
            pass

    # 2. Existing dojo photo roots (raw 5s training clips / GIFs inside blog & band folders)
    if not dedicated_only:
        for root in _candidate_photo_roots():
            try:
                for r, _ds, fs in os.walk(root):
                    rel_parent = os.path.basename(r)
                    for fn in sorted(fs):
                        if fn.startswith("."):
                            continue
                        _consider_file(os.path.join(r, fn), base_bonus=2, folder_hint=rel_parent)
            except OSError:
                pass

    if not candidates:
        return []

    if dedicated_only:
        # Fair LRU rotation across user-curated clips: unused clips first, then topic match, then oldest-used
        candidates.sort(key=lambda item: (item[1], item[0], item[2], item[3]))
    else:
        candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    picked: List[str] = []
    seen_basenames: Set[str] = set()
    for _, _, _, bn, abs_p in candidates:
        # Deduplicate identical clip copies across blog & band folders (e.g. same trailing stem)
        stem_key = re.sub(r"^(?:양양v\d+_\d+_|[0-9]{2}_)+", "", _nfc(bn).lower())
        if stem_key in seen_basenames:
            continue
        seen_basenames.add(stem_key)
        picked.append(abs_p)
        if len(picked) >= want:
            break
    return picked


_FEMALE_VOICE_KEYS = frozenset({"gemini_bright_f", "female_bright", "openai_story"})
_MALE_VOICE_KEYS = frozenset(
    {"gemini_story", "gemini_news", "hyunsu_news", "hyunsu_bright", "male_news", "male_calm", "openai_news"}
)
_FEMALE_ANCHOR_TOKENS = ("여자", "암사자", "여성", "여사자", "female", "lioness", "woman", "girl")
_THUMBNAIL_ROTATION_CYCLE = ("photo", "photo", "anchor", "baby_lion")


def get_voice_gender(voice_style: str) -> str:
    """Return 'female', 'male', or '' for a configured TTS voice key."""
    key = str(voice_style or "").strip().lower()
    if key in _FEMALE_VOICE_KEYS:
        return "female"
    if key in _MALE_VOICE_KEYS:
        return "male"
    return ""


def is_anchor_clip_path(path: str) -> bool:
    """Return True when the file basename denotes a Lion Anchor opening clip."""
    if not path:
        return False
    low = _nfc(os.path.basename(str(path))).lower()
    return "앵커" in low or "anchor" in low


def is_baby_lion_clip_path(path: str) -> bool:
    """Return True when the file basename denotes a Baby Lion clip."""
    if not path:
        return False
    low = _nfc(os.path.basename(str(path))).lower()
    return any(tok in low for tok in ("아기사자", "babylion", "baby_lion"))


def get_anchor_clip_gender(path: str) -> str:
    """Return 'female', 'male', or '' (non-anchor) based on anchor clip filename."""
    if not is_anchor_clip_path(path):
        return ""
    low = _nfc(os.path.basename(str(path))).lower()
    if any(tok in low for tok in _FEMALE_ANCHOR_TOKENS):
        return "female"
    return "male"


def _scan_role_motion_clips_list(
    role_tokens: Tuple[str, ...],
    exclude_paths: Optional[Sequence[str]] = None,
    prefer_tokens: Tuple[str, ...] = (),
) -> List[str]:
    """Return all valid motion clips matching role_tokens sorted by fair LRU order."""
    motion_root = get_motion_clips_dir(create=False)
    if not os.path.isdir(motion_root):
        return []
    excluded_set = {_norm_media_path(p) for p in (exclude_paths or []) if p}
    _, usage_records = _load_media_history_records()
    motion_exts = VIDEO_EXTS | MOTION_EXTS
    candidates: List[Tuple[int, int, float, str, str]] = []
    seen_paths: Set[str] = set()
    try:
        for r, _ds, fs in os.walk(motion_root):
            for fn in sorted(fs):
                if fn.startswith("."):
                    continue
                fpath = os.path.join(r, fn)
                if not os.path.isfile(fpath):
                    continue
                ext = os.path.splitext(fpath)[1].lower()
                if ext not in motion_exts and not (ext == ".webp" and is_animated_media(fpath)):
                    continue
                norm_p = _norm_media_path(fpath)
                if not norm_p or norm_p in seen_paths or norm_p in excluded_set:
                    continue
                try:
                    if os.path.getsize(fpath) < 10_240:
                        continue
                except OSError:
                    continue
                bn = _nfc(os.path.basename(fpath))
                low = bn.lower()
                if not any(tok in low for tok in role_tokens):
                    continue
                seen_paths.add(norm_p)
                rec = usage_records.get(norm_p) or {}
                use_cnt = int(rec.get("count") or 0)
                last_ts = float(rec.get("last_used_ts") or 0.0)
                pref_rank = 0 if (prefer_tokens and any(pk in low for pk in prefer_tokens)) else 1
                candidates.append((use_cnt, pref_rank, last_ts, bn, os.path.abspath(fpath)))
    except OSError:
        return []
    if not candidates:
        return []
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return [item[4] for item in candidates]


def _scan_role_motion_clips(
    role_tokens: Tuple[str, ...],
    exclude_paths: Optional[Sequence[str]] = None,
    prefer_tokens: Tuple[str, ...] = (),
) -> str:
    """Pick the least-recently-used motion clip matching role_tokens inside sns_motion_clips/."""
    found = _scan_role_motion_clips_list(
        role_tokens=role_tokens,
        exclude_paths=exclude_paths,
        prefer_tokens=prefer_tokens,
    )
    return found[0] if found else ""


def pick_anchor_opening_clip(
    exclude_paths: Optional[Sequence[str]] = None,
    voice_style: str = "",
    gender: str = "",
) -> str:
    """Select the next Lion Anchor opening clip from sns_motion_clips/ matching voice gender via LRU."""
    all_anchors = _scan_role_motion_clips_list(
        role_tokens=("앵커", "anchor"),
        exclude_paths=exclude_paths,
        prefer_tokens=("사자", "라이온", "lion"),
    )
    if not all_anchors:
        return ""
    target_gender = str(gender or "").strip().lower() or get_voice_gender(voice_style)
    if target_gender in ("male", "female"):
        matched = [p for p in all_anchors if get_anchor_clip_gender(p) == target_gender]
        if matched:
            return matched[0]
    return all_anchors[0]


def sync_storyboard_anchor_clip_for_voice(storyboard: Any, record_usage: bool = False) -> bool:
    """Swap any Lion Anchor video scene so its gender matches storyboard.voice_style."""
    if storyboard is None or str(getattr(storyboard, "theme", "") or "") in ("news", "reel"):
        return False
    target_gender = get_voice_gender(str(getattr(storyboard, "voice_style", "") or ""))
    if target_gender not in ("male", "female"):
        return False
    scenes = getattr(storyboard, "scenes", None) or []
    swapped = False
    for sc in scenes:
        if getattr(sc, "media_type", "") != "video":
            continue
        cur_path = str(getattr(sc, "media_path", "") or "")
        if not is_anchor_clip_path(cur_path):
            continue
        if get_anchor_clip_gender(cur_path) == target_gender:
            continue
        new_clip = pick_anchor_opening_clip(exclude_paths=[cur_path], gender=target_gender)
        if new_clip and os.path.isfile(new_clip) and get_anchor_clip_gender(new_clip) == target_gender:
            sc.media_path = new_clip
            sc.start_sec = 0.0
            sc.keep_original_audio = False
            if record_usage:
                record_used_media([new_clip])
            swapped = True
    return swapped


def _get_thumbnail_rotation_path() -> str:
    return os.path.join(get_config_dir(), "sns_thumbnail_rotation.json")


def next_thumbnail_role(
    available_roles: Sequence[str],
    state_path: Optional[str] = None,
) -> str:
    """Rotate thumbnail selection across photo:photo:anchor:baby_lion (2:1:1)."""
    avail_list = [str(r).strip().lower() for r in (available_roles or ()) if str(r).strip()]
    avail = set(avail_list)
    if not avail:
        return ""
    path = os.path.abspath(state_path) if state_path else _get_thumbnail_rotation_path()
    with _HISTORY_LOCK:
        idx = 0
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    idx = max(0, int(data.get("index") or 0)) % len(_THUMBNAIL_ROTATION_CYCLE)
            except Exception:
                idx = 0
        chosen = ""
        next_idx = idx
        for offset in range(len(_THUMBNAIL_ROTATION_CYCLE)):
            pos = (idx + offset) % len(_THUMBNAIL_ROTATION_CYCLE)
            cand = _THUMBNAIL_ROTATION_CYCLE[pos]
            if cand in avail:
                chosen = cand
                next_idx = (pos + 1) % len(_THUMBNAIL_ROTATION_CYCLE)
                break
        if not chosen:
            return avail_list[0]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "index": next_idx,
            "last_role": chosen,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass
        return chosen


def pick_subscribe_closing_clip(exclude_paths: Optional[Sequence[str]] = None) -> str:
    """Select the next Baby Lion subscribe/like closing clip from sns_motion_clips/ using fair LRU rotation."""
    return _scan_role_motion_clips(
        role_tokens=("아기사자", "babylion", "baby_lion", "구독"),
        exclude_paths=exclude_paths,
    )


def _get_series_state_path() -> str:
    return os.path.join(get_config_dir(), "sns_series_state.json")


def _load_series_state() -> Dict[str, Any]:
    path = _get_series_state_path()
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def get_next_episode_number(series_name: str) -> int:
    """Return next episode number (1-indexed) for a named series."""
    key = _nfc(series_name)
    if not key:
        return 1
    state = _load_series_state()
    entry = state.get(key) or {}
    last_ep = int(entry.get("last_episode", 0) or 0)
    return max(1, last_ep + 1)


def get_series_history(series_name: str) -> List[str]:
    """Return recent episode titles for a named series to avoid repeating topics."""
    key = _nfc(series_name)
    if not key:
        return []
    state = _load_series_state()
    entry = state.get(key) or {}
    titles = entry.get("titles") or []
    return [str(t) for t in titles if str(t).strip()][-8:]


def record_series_episode(series_name: str, episode_number: int, title: str) -> None:
    """Persist episode progress after a series Shorts is generated/rendered."""
    key = _nfc(series_name)
    if not key:
        return
    path = _get_series_state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    state = _load_series_state()
    entry = state.get(key) if isinstance(state.get(key), dict) else {}
    titles = list(entry.get("titles") or [])
    clean_title = str(title or "").strip()
    if clean_title and clean_title not in titles:
        titles.append(clean_title)
    state[key] = {
        "last_episode": max(int(entry.get("last_episode", 0) or 0), int(episode_number or 1)),
        "titles": titles[-20:],
    }
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
