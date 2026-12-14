# -*- coding: utf-8 -*-
"""Active-draft-safe disk usage stats and automatic/manual cleanup for SNS Shorts folders."""

from __future__ import annotations

import os
import re
import shutil
import time
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from utils.path_utils import get_app_data_dir

_SNS_MANAGED_FOLDERS = (
    "sns_outputs",
    "temp",
    "sns_daily_pool",
    "sns_visual_cards",
    "sns_privacy_cache",
)

_SNS_TEMP_PREFIXES = (
    "editor_preview_",
    "shorts_editor_session_",
    "bot_",
    "sample_",
    "shorts_",
    "preview_",
)

_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DRAFT_STEM_RE = re.compile(r"^(draft_\d+_[0-9a-fA-F]+)(?:_|$)")


def _norm_path(path: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        resolved = os.path.realpath(os.path.abspath(raw))
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(unicodedata.normalize("NFC", resolved))


def _scan_dir_usage(root: str) -> Tuple[int, int]:
    if not root or not os.path.isdir(root):
        return 0, 0
    file_count = 0
    total_bytes = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                total_bytes += os.path.getsize(fp)
                file_count += 1
            except OSError:
                pass
    return file_count, total_bytes


def get_sns_storage_stats(app_data_dir: Optional[str] = None) -> Dict[str, Any]:
    """Return file counts and MB usage exclusively for the 5 SNS/temp managed folders."""
    base = os.path.abspath(app_data_dir) if app_data_dir else get_app_data_dir()
    folders: Dict[str, Dict[str, Any]] = {}
    total_files = 0
    total_bytes = 0
    for name in _SNS_MANAGED_FOLDERS:
        target = os.path.join(base, name)
        f_cnt, b_cnt = _scan_dir_usage(target)
        folders[name] = {
            "path": target,
            "files": f_cnt,
            "bytes": b_cnt,
            "mb": round(b_cnt / (1024 * 1024), 2),
        }
        total_files += f_cnt
        total_bytes += b_cnt
    return {
        "base_dir": base,
        "folders": folders,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
    }


def _collect_protected_targets(
    base_dir: str,
    queue_path: Optional[str] = None,
) -> Tuple[Set[str], Set[str]]:
    """Collect normalized file paths and daily-pool dirs referenced by active/failed Shorts drafts."""
    from modules.sns.blog_to_shorts import load_draft_queue

    protected_files: Set[str] = set()
    protected_dirs: Set[str] = set()
    norm_pool_root = _norm_path(os.path.join(base_dir, "sns_daily_pool"))

    for entry in load_draft_queue(queue_path=queue_path):
        if entry.get("status") not in ("pending_approval", "failed"):
            continue
        for key in ("output_mp4", "thumbnail_path"):
            val = str(entry.get(key) or "").strip()
            if val:
                np = _norm_path(val)
                if np:
                    protected_files.add(np)
        sb = entry.get("storyboard")
        if isinstance(sb, dict):
            for sc in sb.get("scenes") or []:
                if not isinstance(sc, dict):
                    continue
                mpath = str(sc.get("media_path") or "").strip()
                if not mpath:
                    continue
                np = _norm_path(mpath)
                if np:
                    protected_files.add(np)
                    parent_dir = _norm_path(os.path.dirname(mpath))
                    if parent_dir and norm_pool_root and parent_dir.startswith(norm_pool_root + os.sep):
                        protected_dirs.add(parent_dir)

    return protected_files, protected_dirs


def _safe_remove_file(path: str) -> Tuple[int, int]:
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    try:
        os.remove(path)
        return 1, size
    except OSError:
        return 0, 0


def _safe_remove_tree(dir_path: str) -> Tuple[int, int, int]:
    """Delete a directory tree and return (deleted_dirs, deleted_files, freed_bytes)."""
    f_cnt, b_cnt = _scan_dir_usage(dir_path)
    try:
        shutil.rmtree(dir_path)
        return 1, f_cnt, b_cnt
    except OSError:
        return 0, 0, 0


def _file_age_seconds(path: str, now_ts: float) -> float:
    try:
        return max(0.0, now_ts - os.path.getmtime(path))
    except OSError:
        return 0.0


def _file_age_days(path: str, now_ts: float) -> float:
    return _file_age_seconds(path, now_ts) / 86400.0


def _safe_listdir(dir_path: str) -> List[str]:
    try:
        return os.listdir(dir_path)
    except OSError:
        return []


def _cleanup_outputs_dir(
    outputs_dir: str,
    protected_files: Set[str],
    now_ts: float,
    outputs_keep_days: int,
    outputs_max_videos: int,
    aggressive: bool,
) -> Tuple[int, int]:
    if not os.path.isdir(outputs_dir):
        return 0, 0

    deleted_files = 0
    freed_bytes = 0
    mp4_entries: List[Tuple[float, str]] = []
    for name in _safe_listdir(outputs_dir):
        full = os.path.join(outputs_dir, name)
        if os.path.isfile(full) and name.lower().endswith(".mp4"):
            try:
                mtime = os.path.getmtime(full)
            except OSError:
                mtime = now_ts
            mp4_entries.append((mtime, full))

    mp4_entries.sort(key=lambda pair: pair[0], reverse=True)
    max_non_protected = 5 if aggressive else max(1, int(outputs_max_videos))
    seen_draft_prefixes: Set[str] = set()
    kept_non_protected = 0

    for _mtime, mp4_path in mp4_entries:
        norm_mp4 = _norm_path(mp4_path)
        stem = os.path.splitext(os.path.basename(mp4_path))[0]
        thumb_path = os.path.join(outputs_dir, f"{stem}_thumb.jpg")
        norm_thumb = _norm_path(thumb_path)

        if norm_mp4 in protected_files:
            m = _DRAFT_STEM_RE.match(stem)
            if m:
                seen_draft_prefixes.add(m.group(1))
            continue

        should_delete = False
        age_days = _file_age_days(mp4_path, now_ts)
        m = _DRAFT_STEM_RE.match(stem)
        if aggressive and m:
            d_prefix = m.group(1)
            has_protected_same_draft = any(
                os.path.basename(pf).startswith(f"{d_prefix}_") and pf.lower().endswith(".mp4")
                for pf in protected_files
            )
            if has_protected_same_draft or d_prefix in seen_draft_prefixes:
                should_delete = True
            else:
                seen_draft_prefixes.add(d_prefix)

        if not should_delete:
            if kept_non_protected >= max_non_protected:
                should_delete = True
            elif age_days >= (1.0 if aggressive else float(outputs_keep_days)):
                should_delete = True

        if should_delete:
            dc, fb = _safe_remove_file(mp4_path)
            deleted_files += dc
            freed_bytes += fb
            if os.path.isfile(thumb_path) and norm_thumb not in protected_files:
                dc2, fb2 = _safe_remove_file(thumb_path)
                deleted_files += dc2
                freed_bytes += fb2
        else:
            kept_non_protected += 1

    # Remove orphaned thumbnails lacking their source MP4
    for name in _safe_listdir(outputs_dir):
        if not name.lower().endswith("_thumb.jpg"):
            continue
        thumb_path = os.path.join(outputs_dir, name)
        if not os.path.isfile(thumb_path) or _norm_path(thumb_path) in protected_files:
            continue
        mp4_stem = name[: -len("_thumb.jpg")]
        if not os.path.isfile(os.path.join(outputs_dir, f"{mp4_stem}.mp4")):
            dc, fb = _safe_remove_file(thumb_path)
            deleted_files += dc
            freed_bytes += fb

    return deleted_files, freed_bytes


def _cleanup_temp_dir(
    temp_dir: str,
    protected_files: Set[str],
    now_ts: float,
    temp_keep_days: int,
    aggressive: bool,
    min_grace_sec: float = 600.0,
) -> Tuple[int, int, int]:
    if not os.path.isdir(temp_dir):
        return 0, 0, 0

    deleted_files = 0
    deleted_dirs = 0
    freed_bytes = 0

    for name in _safe_listdir(temp_dir):
        if name in ("news_poster_processed", "transcript_cache.json"):
            continue
        full = os.path.join(temp_dir, name)
        if _norm_path(full) in protected_files:
            continue

        if os.path.isdir(full):
            if name == "qa_frames":
                if (aggressive and _file_age_seconds(full, now_ts) >= min_grace_sec) or _file_age_days(full, now_ts) >= float(temp_keep_days):
                    dd, fc, fb = _safe_remove_tree(full)
                    deleted_dirs += dd
                    deleted_files += fc
                    freed_bytes += fb
            elif name == "evidence_cards":
                ev_days = max(3, int(temp_keep_days))
                for ev_name in _safe_listdir(full):
                    ev_path = os.path.join(full, ev_name)
                    if _norm_path(ev_path) in protected_files:
                        continue
                    if os.path.isfile(ev_path) and (
                        (aggressive and _file_age_seconds(ev_path, now_ts) >= min_grace_sec)
                        or _file_age_days(ev_path, now_ts) >= float(ev_days)
                    ):
                        dc, fb = _safe_remove_file(ev_path)
                        deleted_files += dc
                        freed_bytes += fb
            continue

        if os.path.isfile(full) and any(name.startswith(pref) for pref in _SNS_TEMP_PREFIXES):
            if (aggressive and _file_age_seconds(full, now_ts) >= min_grace_sec) or _file_age_days(full, now_ts) >= float(temp_keep_days):
                dc, fb = _safe_remove_file(full)
                deleted_files += dc
                freed_bytes += fb

    return deleted_files, deleted_dirs, freed_bytes


def _cleanup_daily_pool_dir(
    pool_dir: str,
    protected_dirs: Set[str],
    now_ts: float,
    daily_pool_keep_days: int,
    aggressive: bool,
    min_grace_sec: float = 600.0,
) -> Tuple[int, int, int]:
    if not os.path.isdir(pool_dir):
        return 0, 0, 0

    deleted_files = 0
    deleted_dirs = 0
    freed_bytes = 0

    for name in _safe_listdir(pool_dir):
        full = os.path.join(pool_dir, name)
        if not os.path.isdir(full):
            continue
        if _norm_path(full) in protected_dirs:
            continue

        if name.startswith("blog_src_"):
            if (aggressive and _file_age_seconds(full, now_ts) >= min_grace_sec) or _file_age_days(full, now_ts) >= float(daily_pool_keep_days):
                dd, fc, fb = _safe_remove_tree(full)
                deleted_dirs += dd
                deleted_files += fc
                freed_bytes += fb
        elif _DATE_DIR_RE.match(name):
            if _file_age_days(full, now_ts) >= float(daily_pool_keep_days):
                dd, fc, fb = _safe_remove_tree(full)
                deleted_dirs += dd
                deleted_files += fc
                freed_bytes += fb

    return deleted_files, deleted_dirs, freed_bytes


def _cleanup_cache_dir(
    cache_dir: str,
    protected_files: Set[str],
    now_ts: float,
    cache_keep_days: int,
    aggressive: bool,
    aggressive_prefixes: Tuple[str, ...],
    min_grace_sec: float = 600.0,
) -> Tuple[int, int]:
    if not os.path.isdir(cache_dir):
        return 0, 0

    deleted_files = 0
    freed_bytes = 0
    for name in _safe_listdir(cache_dir):
        if name == "privacy_index.json":
            continue
        full = os.path.join(cache_dir, name)
        if not os.path.isfile(full):
            continue
        if _norm_path(full) in protected_files:
            continue
        age_days = _file_age_days(full, now_ts)
        age_sec = _file_age_seconds(full, now_ts)
        # Preserve weekly AI illustration assets for 14 days so budget reuse keeps working
        if name.startswith("ai_illust_") and age_days < 14.0:
            continue
        if (aggressive and age_sec >= min_grace_sec and name.startswith(aggressive_prefixes)) or age_days >= float(cache_keep_days):
            dc, fb = _safe_remove_file(full)
            deleted_files += dc
            freed_bytes += fb

    return deleted_files, freed_bytes


def cleanup_sns_storage(
    app_data_dir: Optional[str] = None,
    queue_path: Optional[str] = None,
    outputs_keep_days: int = 7,
    outputs_max_videos: int = 15,
    temp_keep_days: int = 2,
    daily_pool_keep_days: int = 3,
    cache_keep_days: int = 7,
    aggressive: bool = False,
) -> Dict[str, Any]:
    """Safely prune stale SNS outputs/temp/caches while strictly protecting active drafts and source photos."""
    base = os.path.abspath(app_data_dir) if app_data_dir else get_app_data_dir()
    eff_queue = queue_path if queue_path is not None else (
        os.path.join(base, "config", "sns_draft_queue.json") if app_data_dir else None
    )
    now_ts = time.time()
    protected_files, protected_dirs = _collect_protected_targets(base, queue_path=eff_queue)

    total_deleted_files = 0
    total_deleted_dirs = 0
    total_freed_bytes = 0

    df, fb = _cleanup_outputs_dir(
        os.path.join(base, "sns_outputs"),
        protected_files=protected_files,
        now_ts=now_ts,
        outputs_keep_days=outputs_keep_days,
        outputs_max_videos=outputs_max_videos,
        aggressive=aggressive,
    )
    total_deleted_files += df
    total_freed_bytes += fb

    df, dd, fb = _cleanup_temp_dir(
        os.path.join(base, "temp"),
        protected_files=protected_files,
        now_ts=now_ts,
        temp_keep_days=temp_keep_days,
        aggressive=aggressive,
    )
    total_deleted_files += df
    total_deleted_dirs += dd
    total_freed_bytes += fb

    df, dd, fb = _cleanup_daily_pool_dir(
        os.path.join(base, "sns_daily_pool"),
        protected_dirs=protected_dirs,
        now_ts=now_ts,
        daily_pool_keep_days=daily_pool_keep_days,
        aggressive=aggressive,
    )
    total_deleted_files += df
    total_deleted_dirs += dd
    total_freed_bytes += fb

    df, fb = _cleanup_cache_dir(
        os.path.join(base, "sns_visual_cards"),
        protected_files=protected_files,
        now_ts=now_ts,
        cache_keep_days=cache_keep_days,
        aggressive=aggressive,
        aggressive_prefixes=("edu_card_",),
    )
    total_deleted_files += df
    total_freed_bytes += fb

    df, fb = _cleanup_cache_dir(
        os.path.join(base, "sns_privacy_cache"),
        protected_files=protected_files,
        now_ts=now_ts,
        cache_keep_days=cache_keep_days,
        aggressive=aggressive,
        aggressive_prefixes=("blur_",),
    )
    total_deleted_files += df
    total_freed_bytes += fb

    return {
        "deleted_files": total_deleted_files,
        "deleted_dirs": total_deleted_dirs,
        "freed_bytes": total_freed_bytes,
        "freed_mb": round(total_freed_bytes / (1024 * 1024), 2),
        "protected_count": len(protected_files),
    }
