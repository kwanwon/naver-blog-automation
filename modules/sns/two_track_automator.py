# -*- coding: utf-8 -*-
"""Two-Track Gym Shorts Automator (Track 1: Blog Auto-Draft, Track 2: 9PM Band Field Digest)."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
import secrets
import shutil
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from modules.sns.blog_to_shorts import enqueue_shorts_draft, load_draft_queue, plan_blog_to_shorts
from modules.sns.media_utils import IMAGE_EXTS, MOTION_EXTS, VIDEO_EXTS
from modules.sns.models import DEFAULT_SPEECH_RATE, MAX_SPEECH_RATE, MIN_SPEECH_RATE
from modules.sns.privacy_blur import protect_media_paths_privacy
from modules.sns.shorts_pipeline import build_storyboard
from utils.path_utils import get_app_data_dir, get_config_dir

_POOL_LOCK = threading.RLock()
_SETTINGS_FILE_LOCK = threading.RLock()
_DIGEST_INFLIGHT: set[str] = set()
_DIGEST_FAIL_STATE: Dict[str, Dict[str, Any]] = {}
_MORNING_TASK_TYPES = frozenset({"morning", "reservation_batch"})


def _get_band_pool_path() -> str:
    return os.path.join(get_config_dir(), "sns_band_daily_pool.json")


def _get_sns_automation_settings_path() -> str:
    return os.path.join(get_config_dir(), "sns_automation_settings.json")


def load_sns_automation_settings(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """Thread-safely load raw sns_automation_settings.json dict."""
    path = os.path.abspath(settings_path) if settings_path else _get_sns_automation_settings_path()
    with _SETTINGS_FILE_LOCK:
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def update_sns_automation_settings(
    updates: Dict[str, Any],
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Atomically merge keys into sns_automation_settings.json under a single shared lock."""
    path = os.path.abspath(settings_path) if settings_path else _get_sns_automation_settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _SETTINGS_FILE_LOCK:
        cur: Dict[str, Any] = {}
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    cur = loaded
            except Exception:
                try:
                    shutil.copy2(path, f"{path}.corrupt.{int(time.time())}")
                except OSError:
                    pass
        cur.update(updates)
        cur["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cur, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise
        return dict(cur)


def get_band_digest_settings(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """Return configured daily Band auto-Shorts schedule settings (defaults to 22:00 / enabled)."""
    default_cfg = {"hour": 22, "enabled": True}
    data = load_sns_automation_settings(settings_path=settings_path)
    if not data:
        return default_cfg
    try:
        raw_h = data.get("band_digest_hour", 22)
        hour = max(0, min(23, int(raw_h if raw_h is not None else 22)))
        enabled = bool(data.get("band_digest_enabled", True))
        return {"hour": hour, "enabled": enabled}
    except Exception:
        return default_cfg


def save_band_digest_settings(
    hour: int,
    enabled: bool = True,
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist daily Band auto-Shorts schedule hour and enabled flag safely."""
    clean_h = max(0, min(23, int(hour)))
    clean_en = bool(enabled)
    update_sns_automation_settings(
        {"band_digest_hour": clean_h, "band_digest_enabled": clean_en},
        settings_path=settings_path,
    )
    return {"hour": clean_h, "enabled": clean_en}


def get_auto_shorts_target_duration(settings_path: Optional[str] = None) -> int:
    """Return configured default target duration in seconds for automated Shorts (default 25s)."""
    data = load_sns_automation_settings(settings_path=settings_path)
    if not data or "auto_shorts_target_sec" not in data:
        return 25
    try:
        raw = int(float(data.get("auto_shorts_target_sec")))
        return 0 if raw <= 0 else max(20, min(75, raw))
    except Exception:
        return 25


def save_auto_shorts_target_duration(
    target_sec: int,
    settings_path: Optional[str] = None,
) -> int:
    """Persist default target duration in seconds for automated Shorts safely without clobbering other settings."""
    raw = int(target_sec)
    clean_sec = 0 if raw <= 0 else max(20, min(75, raw))
    update_sns_automation_settings(
        {"auto_shorts_target_sec": clean_sec},
        settings_path=settings_path,
    )
    return clean_sec


def get_shorts_speech_rate(settings_path: Optional[str] = None) -> float:
    """Return configured default AI narration speech rate multiplier (default 1.4x)."""
    data = load_sns_automation_settings(settings_path=settings_path)
    if not data or "shorts_speech_rate" not in data:
        return DEFAULT_SPEECH_RATE
    try:
        raw = float(data.get("shorts_speech_rate"))
        if raw <= 0.0:
            return DEFAULT_SPEECH_RATE
        return round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, raw)), 2)
    except Exception:
        return DEFAULT_SPEECH_RATE


def get_blog_shorts_max_parts(settings_path: Optional[str] = None) -> int:
    """Return configured max parts for informative blog-to-Shorts generation (default 1)."""
    data = load_sns_automation_settings(settings_path=settings_path)
    if not data or "blog_shorts_max_parts" not in data:
        return 1
    try:
        raw = int(float(data.get("blog_shorts_max_parts")))
        return max(1, min(2, raw))
    except Exception:
        return 1


def save_blog_shorts_max_parts(
    max_parts: int,
    settings_path: Optional[str] = None,
) -> int:
    """Persist max parts (1..2) for informative blog-to-Shorts generation safely."""
    clean_parts = max(1, min(2, int(max_parts)))
    update_sns_automation_settings(
        {"blog_shorts_max_parts": clean_parts},
        settings_path=settings_path,
    )
    return clean_parts


def save_shorts_speech_rate(
    rate: float,
    settings_path: Optional[str] = None,
) -> float:
    """Persist default AI narration speech rate multiplier safely without clobbering other settings."""
    clean_rate = round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, float(rate))), 2)
    update_sns_automation_settings(
        {"shorts_speech_rate": clean_rate},
        settings_path=settings_path,
    )
    return clean_rate


def get_band_shorts_target_duration(settings_path: Optional[str] = None) -> int:
    """Return configured target duration in seconds for daily Band auto-Shorts (falls back to auto_shorts_target_sec)."""
    data = load_sns_automation_settings(settings_path=settings_path)
    if data and "band_shorts_target_sec" in data:
        try:
            raw = int(float(data.get("band_shorts_target_sec")))
            return 0 if raw <= 0 else max(20, min(75, raw))
        except Exception:
            pass
    return get_auto_shorts_target_duration(settings_path=settings_path)


def save_band_shorts_target_duration(
    target_sec: int,
    settings_path: Optional[str] = None,
) -> int:
    """Persist Band-dedicated auto-Shorts target duration safely without clobbering blog duration or other settings."""
    raw = int(target_sec)
    clean_sec = 0 if raw <= 0 else max(20, min(75, raw))
    update_sns_automation_settings(
        {"band_shorts_target_sec": clean_sec},
        settings_path=settings_path,
    )
    return clean_sec


def get_stock_media_settings(settings_path: Optional[str] = None) -> Dict[str, bool]:
    """Return B-plan toggles (reaction GIF stickers / free stock video). Stickers default ON; stock video defaults OFF (needs human preview)."""
    data = load_sns_automation_settings(settings_path=settings_path)
    return {
        "stickers_enabled": bool(data.get("stock_stickers_enabled", True)),
        "stock_videos_enabled": bool(data.get("stock_videos_enabled", False)),
    }


def save_stock_media_settings(
    *,
    stickers_enabled: Optional[bool] = None,
    stock_videos_enabled: Optional[bool] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, bool]:
    updates: Dict[str, Any] = {}
    if stickers_enabled is not None:
        updates["stock_stickers_enabled"] = bool(stickers_enabled)
    if stock_videos_enabled is not None:
        updates["stock_videos_enabled"] = bool(stock_videos_enabled)
    if updates:
        update_sns_automation_settings(updates, settings_path=settings_path)
    return get_stock_media_settings(settings_path=settings_path)


def get_studio_ui_defaults(settings_path: Optional[str] = None) -> Dict[str, str]:
    """Return persisted Step 1 Studio dropdown defaults (theme, pace, voice, bgm)."""
    data = load_sns_automation_settings(settings_path=settings_path)
    return {
        "theme": str(data.get("studio_default_theme") or "action").strip() or "action",
        "pace": str(data.get("studio_default_pace") or "standard").strip() or "standard",
        "voice": str(data.get("studio_default_voice") or "gemini_story").strip() or "gemini_story",
        "bgm": str(data.get("studio_default_bgm") or "auto").strip() or "auto",
    }


def save_studio_ui_defaults(
    *,
    theme: Optional[str] = None,
    pace: Optional[str] = None,
    voice: Optional[str] = None,
    bgm: Optional[str] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, str]:
    """Atomically persist Step 1 Studio dropdown preferences into sns_automation_settings.json."""
    updates: Dict[str, Any] = {}
    if theme is not None and str(theme).strip():
        updates["studio_default_theme"] = str(theme).strip()
    if pace is not None and str(pace).strip():
        updates["studio_default_pace"] = str(pace).strip()
    if voice is not None and str(voice).strip():
        updates["studio_default_voice"] = str(voice).strip()
    if bgm is not None and str(bgm).strip():
        updates["studio_default_bgm"] = str(bgm).strip()
    if updates:
        update_sns_automation_settings(updates, settings_path=settings_path)
    return get_studio_ui_defaults(settings_path=settings_path)


def _get_daily_stage_root() -> str:
    root = os.path.join(get_app_data_dir(), "sns_daily_pool")
    os.makedirs(root, exist_ok=True)
    return root


def _today_str(now: Optional[datetime] = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d")


def _load_band_pool(pool_path: Optional[str] = None) -> Dict[str, Any]:
    path = os.path.abspath(pool_path) if pool_path else _get_band_pool_path()
    with _POOL_LOCK:
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _save_band_pool(data: Dict[str, Any], pool_path: Optional[str] = None) -> None:
    path = os.path.abspath(pool_path) if pool_path else _get_band_pool_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # Keep at most recent 14 days in JSON index
    trimmed = dict(sorted(data.items())[-14:])
    with _POOL_LOCK:
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def _cleanup_old_stage_dirs(
    stage_root: str,
    keep_days: int = 3,
    queue_path: Optional[str] = None,
    preserve_entry: str = "",
) -> None:
    if not stage_root or not os.path.isdir(stage_root):
        return
    protected_dirs: set[str] = set()
    try:
        from modules.sns.storage_cleanup import _collect_protected_targets, _norm_path

        base_dir = os.path.dirname(os.path.abspath(stage_root))
        _, protected_dirs = _collect_protected_targets(base_dir, queue_path=queue_path)
    except Exception:
        _norm_path = lambda p: os.path.normcase(os.path.abspath(str(p)))

    cutoff = (datetime.now() - timedelta(days=max(1, int(keep_days)))).strftime("%Y-%m-%d")
    try:
        for entry in os.listdir(stage_root):
            if preserve_entry and entry == preserve_entry:
                continue
            full = os.path.join(stage_root, entry)
            if not os.path.isdir(full):
                continue
            if _norm_path(full) in protected_dirs:
                continue
            if len(entry) == 10 and entry[4] == "-" and entry[7] == "-" and entry < cutoff:
                shutil.rmtree(full, ignore_errors=True)
            elif entry.startswith("blog_src_"):
                try:
                    mtime = datetime.fromtimestamp(os.path.getmtime(full))
                    if datetime.now() - mtime > timedelta(days=keep_days):
                        shutil.rmtree(full, ignore_errors=True)
                except OSError:
                    pass
    except OSError:
        pass


def record_band_field_media(
    media_paths: Sequence[str],
    memo: str = "",
    task_type: str = "detection",
    is_morning: bool = False,
    date_str: Optional[str] = None,
    pool_path: Optional[str] = None,
    stage_root: Optional[str] = None,
) -> Dict[str, Any]:
    """Stage afternoon Band field photos/videos for the 9PM daily digest (strictly excludes morning posts)."""
    norm_type = str(task_type or "").strip().lower()
    if is_morning or norm_type in _MORNING_TASK_TYPES or "아침" in str(task_type or ""):
        return {"recorded": 0, "skipped_reason": "morning_excluded", "pool_count": 0}

    supported = IMAGE_EXTS | VIDEO_EXTS | MOTION_EXTS
    valid_paths = [
        os.path.abspath(str(p))
        for p in (media_paths or [])
        if p and os.path.isfile(str(p)) and os.path.splitext(str(p))[1].lower() in supported
    ]
    if not valid_paths:
        return {"recorded": 0, "skipped_reason": "no_media", "pool_count": 0}

    day_key = (date_str or _today_str()).strip()
    root_dir = os.path.abspath(stage_root) if stage_root else _get_daily_stage_root()
    _cleanup_old_stage_dirs(root_dir, keep_days=3, preserve_entry=day_key)
    day_dir = os.path.join(root_dir, day_key)
    os.makedirs(day_dir, exist_ok=True)

    with _POOL_LOCK:
        pool = _load_band_pool(pool_path=pool_path)
        day_entry = pool.get(day_key) if isinstance(pool.get(day_key), dict) else {}
        items: List[Dict[str, Any]] = list(day_entry.get("items") or [])
        existing_keys = {
            (str(it.get("orig_name") or ""), int(it.get("size") or 0))
            for it in items
            if it.get("staged_path") and os.path.isfile(str(it.get("staged_path")))
        }

        added = 0
        clean_memo = " ".join(str(memo or "").strip().split())[:120]
        ts_prefix = time.strftime("%H%M%S")

        for idx, src in enumerate(valid_paths):
            bn = os.path.basename(src)
            ext = os.path.splitext(bn)[1].lower()
            try:
                fsize = os.path.getsize(src)
            except OSError:
                continue
            if (bn, fsize) in existing_keys:
                continue

            dest_name = f"{ts_prefix}_{len(items) + 1:03d}_{idx:02d}{ext}"
            dest_path = os.path.join(day_dir, dest_name)
            shutil.copy2(src, dest_path)

            items.append({
                "staged_path": dest_path,
                "orig_name": bn,
                "size": fsize,
                "is_video": ext in (VIDEO_EXTS | MOTION_EXTS),
                "memo": clean_memo,
                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            })
            existing_keys.add((bn, fsize))
            added += 1

        day_entry["items"] = items
        day_entry.setdefault("digest_created", False)
        day_entry.setdefault("digest_draft_id", "")
        pool[day_key] = day_entry
        _save_band_pool(pool, pool_path=pool_path)

    return {"recorded": added, "skipped_reason": "", "pool_count": len(items)}


def _select_digest_highlights(items: List[Dict[str, Any]], max_total: int = 7) -> List[str]:
    valid_items = [
        it for it in items if it.get("staged_path") and os.path.isfile(str(it["staged_path"]))
    ]
    if not valid_items:
        return []

    videos = [str(it["staged_path"]) for it in valid_items if it.get("is_video")]
    photos = [str(it["staged_path"]) for it in valid_items if not it.get("is_video")]

    chosen_videos = videos[:2]
    photo_budget = max(0, max_total - len(chosen_videos))
    if len(photos) <= photo_budget:
        chosen_photos = photos
    elif photo_budget == 1:
        chosen_photos = photos[:1]
    else:
        step = (len(photos) - 1) / float(photo_budget - 1)
        chosen_photos = [photos[round(i * step)] for i in range(photo_budget)]

    # Interleave videos softly between photos for dynamic Shorts pacing
    ordered: List[str] = []
    if chosen_videos and chosen_photos:
        ordered.extend(chosen_photos[:1])
        ordered.extend(chosen_videos[:1])
        ordered.extend(chosen_photos[1:2])
        if len(chosen_videos) > 1:
            ordered.extend(chosen_videos[1:2])
        ordered.extend(chosen_photos[2:])
    else:
        ordered = chosen_photos + chosen_videos
    return ordered[:max_total]


def build_daily_band_digest_draft(
    date_str: Optional[str] = None,
    force: bool = False,
    use_ai: bool = True,
    voice_style: str = "gemini_story",
    pool_path: Optional[str] = None,
    queue_path: Optional[str] = None,
    target_duration_sec: Optional[float] = None,
    settings_path: Optional[str] = None,
    speech_rate: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Build one daily Band highlight Shorts draft from today's staged afternoon media."""
    day_key = (date_str or _today_str()).strip()
    inflight_key = f"{day_key}:{os.path.abspath(pool_path) if pool_path else 'default'}"
    with _POOL_LOCK:
        if inflight_key in _DIGEST_INFLIGHT:
            return None
        _DIGEST_INFLIGHT.add(inflight_key)

    try:
        with _POOL_LOCK:
            pool = _load_band_pool(pool_path=pool_path)
            day_entry = pool.get(day_key) if isinstance(pool.get(day_key), dict) else {}
            if not day_entry:
                return None
            if day_entry.get("digest_created") and not force:
                return None

            items = [
                it
                for it in (day_entry.get("items") or [])
                if it.get("staged_path") and os.path.isfile(str(it.get("staged_path")))
            ]
            min_needed = 1 if force else 2
            if len(items) < min_needed:
                return None

        selected = _select_digest_highlights(items, max_total=7)
        if not selected:
            return None
        if use_ai:
            try:
                selected, blur_stats = protect_media_paths_privacy(selected, mode="third_party")
                if int(blur_stats.get("unverified_files") or 0) > 0:
                    print(
                        f"[Step 2] [TwoTrack] ⚠️ 밴드 하이라이트 초상권 미점검 {blur_stats['unverified_files']}장 "
                        f"({', '.join(blur_stats.get('unverified_reasons') or [])}) — 승인 전 확인 필요"
                    )
            except Exception as blur_err:
                print(f"[Step 2] [TwoTrack] 밴드 하이라이트 초상권 블러 건너뜀: {blur_err}")

        memos: List[str] = []
        for it in items:
            m = str(it.get("memo") or "").strip()
            if m and m not in memos:
                memos.append(m)
        combined_memo = " / ".join(memos[:4])[:140] or "오늘의 라이온 도장 수련 하이라이트"

        raw_target_dur = (
            float(target_duration_sec)
            if target_duration_sec is not None
            else float(get_band_shorts_target_duration(settings_path=settings_path))
        )
        eff_target_dur = raw_target_dur if raw_target_dur > 0.0 else 40.0
        eff_speech_rate = (
            float(speech_rate)
            if (speech_rate is not None and float(speech_rate) > 0.0)
            else get_shorts_speech_rate(settings_path=settings_path)
        )
        sb = build_storyboard(
            media_paths=selected,
            memo=combined_memo,
            mode="auto",
            use_ai=use_ai,
            use_vision=use_ai,
            bgm_path="auto",
            max_scenes=len(selected),
            pace="standard",
            topic="라이온 체육관 홍보",
            theme="kids",
            voice_style=voice_style,
            protect_privacy=False,
            target_duration_sec=eff_target_dur,
            speech_rate=eff_speech_rate,
        )
        sb.title = f"{day_key[5:].replace('-', '/')} 오늘의 도장 하이라이트 #Shorts"
        sb.hook_text = sb.hook_text or "오늘 도장에서 무슨 일이?"
        sb.outro.enabled = False
        sb.render.show_progress_bar = False
        sb.render.sync_narration_subtitles = True

        draft_entry = enqueue_shorts_draft(
            sb,
            source_type="band_daily",
            queue_path=queue_path,
        )

        try:
            from modules.sns.publish_scheduler import get_track_publish_policies, schedule_drafts_in_order

            shorts_pol = get_track_publish_policies(settings_path=settings_path).get("shorts", {})
            if shorts_pol.get("upload_mode") == "auto_schedule" and draft_entry.get("draft_id"):
                sched_res = schedule_drafts_in_order(
                    draft_ids=[draft_entry["draft_id"]],
                    platforms=None,
                    youtube_privacy="public",
                    queue_path=queue_path,
                    settings_path=settings_path,
                    auto_route_by_source=True,
                    start_daemon=(queue_path is None),
                )
                if sched_res:
                    draft_entry["status"] = "scheduled"
                    draft_entry["scheduled_publish_at"] = sched_res[0].get("scheduled_publish_at", "")
        except Exception as sched_err:
            print(f"[Step 2] [TwoTrack] 밴드 숏츠 자동 예약 건너뜀: {sched_err}")

        with _POOL_LOCK:
            pool = _load_band_pool(pool_path=pool_path)
            day_entry = pool.get(day_key) if isinstance(pool.get(day_key), dict) else {}
            day_entry["digest_created"] = True
            day_entry["digest_draft_id"] = draft_entry.get("draft_id", "")
            day_entry["digest_created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            pool[day_key] = day_entry
            _save_band_pool(pool, pool_path=pool_path)

        print(
            f"[Step 2] [TwoTrack] 오늘의 밴드 하이라이트 숏츠 초안 생성 완료 ({len(selected)}컷) -> {draft_entry.get('draft_id')} (상태: 성공)"
        )
        return draft_entry
    finally:
        with _POOL_LOCK:
            _DIGEST_INFLIGHT.discard(inflight_key)


def maybe_run_9pm_band_digest(
    now: Optional[datetime] = None,
    cutoff_hour: Optional[int] = None,
    pool_path: Optional[str] = None,
    queue_path: Optional[str] = None,
    use_ai: bool = True,
    settings_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Run the daily Band highlight digest once per day after configured hour (default 22:00) safely."""
    if cutoff_hour is None:
        cfg = get_band_digest_settings(settings_path=settings_path)
        if not cfg["enabled"]:
            return None
        eff_hour = int(cfg["hour"])
    else:
        eff_hour = int(cutoff_hour)

    cur_now = now or datetime.now()
    if cur_now.hour < eff_hour:
        return None

    day_key = _today_str(cur_now)
    inflight_key = f"{day_key}:{os.path.abspath(pool_path) if pool_path else 'default'}"
    now_ts = time.time()
    with _POOL_LOCK:
        if inflight_key in _DIGEST_INFLIGHT:
            return None
        fail_info = _DIGEST_FAIL_STATE.get(inflight_key)
        if fail_info:
            if int(fail_info.get("count") or 0) >= 3:
                return None
            if now_ts - float(fail_info.get("last_ts") or 0.0) < 900.0:
                return None

    try:
        res = build_daily_band_digest_draft(
            date_str=day_key,
            force=False,
            use_ai=use_ai,
            pool_path=pool_path,
            queue_path=queue_path,
            settings_path=settings_path,
        )
        if res is not None:
            with _POOL_LOCK:
                _DIGEST_FAIL_STATE.pop(inflight_key, None)
        return res
    except Exception as ex:
        with _POOL_LOCK:
            cur_fail = _DIGEST_FAIL_STATE.get(inflight_key) or {"count": 0, "last_ts": 0.0}
            _DIGEST_FAIL_STATE[inflight_key] = {
                "count": int(cur_fail.get("count") or 0) + 1,
                "last_ts": time.time(),
            }
        print(f"[Step 2] [TwoTrack] 밴드 일일 숏츠 자동 생성 오류(쿨다운 적용): {ex}")
        return None


def _stage_blog_source_images(image_paths: Optional[Sequence[str]], stage_root: Optional[str] = None) -> List[str]:
    if not image_paths:
        return []
    valid = [
        os.path.abspath(str(p))
        for p in image_paths
        if p and os.path.isfile(str(p)) and os.path.splitext(str(p))[1].lower() in (IMAGE_EXTS | VIDEO_EXTS | MOTION_EXTS)
    ]
    if not valid:
        return []
    root = os.path.abspath(stage_root) if stage_root else _get_daily_stage_root()
    _cleanup_old_stage_dirs(root, keep_days=3)
    sub_dir = os.path.join(root, f"blog_src_{int(time.time())}_{os.getpid()}_{secrets.token_hex(3)}")
    os.makedirs(sub_dir, exist_ok=True)
    staged: List[str] = []
    for idx, src in enumerate(valid[:12]):
        dest = os.path.join(sub_dir, f"{idx:02d}_{os.path.basename(src)}")
        shutil.copy2(src, dest)
        staged.append(dest)
    return staged


def on_informative_blog_published(
    title: str,
    content: str,
    image_paths: Optional[Sequence[str]] = None,
    is_field_post: bool = False,
    is_detection_mode: bool = False,
    dojang_name: str = "",
    voice_style: str = "gemini_story",
    use_ai: bool = True,
    queue_path: Optional[str] = None,
    async_run: bool = False,
    on_completed: Optional[Callable[[List[Dict[str, Any]], Dict[str, Any]], None]] = None,
    shared_illustration_path: str = "",
    stage_root: Optional[str] = None,
    target_duration_sec: Optional[float] = None,
    settings_path: Optional[str] = None,
    speech_rate: Optional[float] = None,
    max_parts: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Auto-generate 1..2 compressed Shorts approval drafts right after an informative Naver blog post succeeds."""
    if is_field_post or is_detection_mode:
        return []

    clean_title = str(title or "").strip()
    clean_body = str(content or "").strip()
    if not clean_title and not clean_body:
        return []

    staged_media = _stage_blog_source_images(image_paths, stage_root=stage_root)

    def _run_job() -> List[Dict[str, Any]]:
        try:
            eff_target_dur = (
                float(target_duration_sec)
                if target_duration_sec is not None
                else float(get_auto_shorts_target_duration(settings_path=settings_path))
            )
            eff_speech_rate = (
                float(speech_rate)
                if (speech_rate is not None and float(speech_rate) > 0.0)
                else get_shorts_speech_rate(settings_path=settings_path)
            )
            eff_max_parts = (
                max(1, min(2, int(max_parts)))
                if max_parts is not None
                else get_blog_shorts_max_parts(settings_path=settings_path)
            )
            plan = plan_blog_to_shorts(
                title=clean_title or "우리 아이 바른 성장 정보",
                body=clean_body or clean_title,
                media_paths=staged_media or None,
                dojang_name=dojang_name,
                voice_style=voice_style,
                use_ai=use_ai,
                max_parts=eff_max_parts,
                shared_illustration_path=shared_illustration_path,
                target_duration_sec=eff_target_dur,
                speech_rate=eff_speech_rate,
            )
            sbs_list = list(plan.get("storyboards") or [])
            created_rev: List[Dict[str, Any]] = []
            for sb in reversed(sbs_list):
                entry = enqueue_shorts_draft(sb, source_type="blog", queue_path=queue_path)
                created_rev.append(entry)
            created = list(reversed(created_rev))
            print(
                f"[Step 2] [TwoTrack] 정보성 블로그 숏츠 초안 {len(created)}건 승인대기함 등록 완료 (상태: 성공)"
            )
            if created:
                try:
                    from modules.sns.publish_scheduler import get_track_publish_policies, schedule_drafts_in_order

                    shorts_pol = get_track_publish_policies(settings_path=settings_path).get("shorts", {})
                    if shorts_pol.get("upload_mode") == "auto_schedule":
                        sched_res = schedule_drafts_in_order(
                            draft_ids=[str(d.get("draft_id") or "") for d in created if d.get("draft_id")],
                            platforms=None,
                            youtube_privacy="public",
                            queue_path=queue_path,
                            settings_path=settings_path,
                            auto_route_by_source=True,
                            start_daemon=(queue_path is None),
                        )
                        if sched_res:
                            slot_by_id = {str(r.get("draft_id") or ""): r for r in sched_res}
                            for d_ent in created:
                                r_info = slot_by_id.get(str(d_ent.get("draft_id") or ""))
                                if r_info:
                                    d_ent["status"] = "scheduled"
                                    d_ent["scheduled_publish_at"] = str(r_info.get("scheduled_publish_at") or "")
                            plan["auto_scheduled"] = True
                            plan["scheduled_results"] = sched_res
                except Exception as sched_err:
                    print(f"[Step 2] [TwoTrack] 블로그 숏츠 자동 예약 건너뜀: {sched_err}")
            if created and callable(on_completed):
                try:
                    on_completed(created, plan)
                except Exception as cb_err:
                    print(f"[Step 2] [TwoTrack] 블로그 숏츠 완료 콜백 오류(무시됨): {cb_err}")
            return created
        except Exception as ex:
            print(f"[Step 2] [TwoTrack] 블로그 숏츠 자동 초안 생성 건너뜀: {ex}")
            return []

    if async_run:
        threading.Thread(target=_run_job, daemon=True).start()
        return []
    return _run_job()


def get_pending_shorts_summary(
    pool_path: Optional[str] = None,
    queue_path: Optional[str] = None,
    date_str: Optional[str] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Return lightweight approval-queue and Band-pool state for Mobile Portal heartbeats."""
    drafts = [
        d
        for d in load_draft_queue(queue_path=queue_path)
        if d.get("status") in ("pending_approval", "scheduled", "publishing", "failed", "partial_failed")
        and str(d.get("source_type") or "").strip().lower() != "news"
    ]
    # Keep same-series episodes ordered ascending (1부 -> 2부) while preserving newest-first group order
    series_first_idx: Dict[str, int] = {}
    for i, d in enumerate(drafts):
        sn = str(d.get("series_name") or "").strip()
        if sn and sn not in series_first_idx:
            series_first_idx[sn] = i
    drafts = [
        d
        for _, d in sorted(
            enumerate(drafts),
            key=lambda pair: (
                series_first_idx.get(str(pair[1].get("series_name") or "").strip(), pair[0])
                if str(pair[1].get("series_name") or "").strip()
                else pair[0],
                int(pair[1].get("episode_number") or 0),
                pair[0],
            ),
        )
    ]
    lightweight: List[Dict[str, Any]] = []
    for d in drafts[:10]:
        sb = d.get("storyboard") if isinstance(d.get("storyboard"), dict) else {}
        scenes = sb.get("scenes") if isinstance(sb.get("scenes"), list) else []
        script_lines: List[str] = []
        for idx, sc in enumerate(scenes, start=1):
            if not isinstance(sc, dict):
                continue
            line_txt = str(sc.get("narration") or sc.get("caption") or "").strip().replace("*", "")
            if line_txt:
                script_lines.append(f"{idx}. {line_txt}")
        lightweight.append({
            "draft_id": str(d.get("draft_id") or ""),
            "status": str(d.get("status") or "pending_approval"),
            "source_type": str(d.get("source_type") or "blog"),
            "title": str(d.get("title") or ""),
            "series_name": str(d.get("series_name") or ""),
            "episode_number": int(d.get("episode_number") or 0),
            "total_episodes": int(d.get("total_episodes") or 0),
            "scene_count": len(scenes),
            "voice_style": str(sb.get("voice_style") or "gemini_story"),
            "preview_storage_path": str(d.get("preview_storage_path") or ""),
            "script_lines": script_lines,
            "created_at": str(d.get("created_at") or ""),
            "scheduled_publish_at": str(d.get("scheduled_publish_at") or ""),
            "last_error": str(d.get("last_error") or ""),
        })

    day_key = (date_str or _today_str()).strip()
    pool = _load_band_pool(pool_path=pool_path)
    day_entry = pool.get(day_key) if isinstance(pool.get(day_key), dict) else {}
    items = [
        it
        for it in (day_entry.get("items") or [])
        if it.get("staged_path") and os.path.isfile(str(it.get("staged_path")))
    ]
    band_cfg = get_band_digest_settings(settings_path=settings_path)
    return {
        "pending_shorts": lightweight,
        "band_daily_pool_count": len(items),
        "band_digest_created": bool(day_entry.get("digest_created", False)),
        "band_digest_hour": int(band_cfg["hour"]),
        "band_digest_enabled": bool(band_cfg["enabled"]),
    }
