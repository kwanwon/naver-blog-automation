# -*- coding: utf-8 -*-
"""Active-draft-safe disk usage stats and automatic/manual cleanup for SNS Shorts folders."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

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
_DRAFT_ID_HEX_RE = re.compile(r"^draft_\d+_([0-9a-fA-F]{6,})$")
_NON_DRAFT_TS_RE = re.compile(r"_(?:\d{4}|\d{8})_\d{6}(?:_thumb|_plan)?$")
_DATE_ONLY_SUFFIX_RE = re.compile(r"_\d{8}(?:_thumb|_plan)?$")
_READABLE_DRAFT_PREFIXED_RE = re.compile(r"_d([0-9a-fA-F]{6,})(?:_thumb|_plan)?$")
_READABLE_DRAFT_SUFFIX_RE = re.compile(r"_([0-9a-fA-F]{6,})(?:_thumb|_plan)?$")
_WIN_RESERVED_STEMS = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

_ARCHIVE_NOT_PERSON_NAMES: Set[str] = {
    "하이라이트", "결승", "결승전", "준결승", "예선", "대련", "겨루기", "시합", "경기",
    "영상", "실전", "선수", "코너", "부작", "시리즈", "합기도", "라이온", "대회",
    "남자", "여자", "일반부", "고등부", "중등부", "초등부", "유치부",
    "밴텀급", "페더급", "플라이급", "라이트급", "웰터급", "미들급", "헤비급", "핀급",
    "청선수", "홍선수", "대표", "우리", "도장", "아이", "초등", "중등", "고등", "대학",
}

_ATHLETE_PAT_PAREN = re.compile(r"(?:^|[\s\[_])(?:청|홍)\s*\(\s*([가-힣]{2,4})\s*(?:선수)?\s*\)")
_ATHLETE_PAT_SIDE = re.compile(r"(?:^|[\s\[_\(])(?:청|홍)(?:\s*선수)?[\s_]+([가-힣]{2,4})(?:\s*선수)?(?:[\s\]\.\(\),_-]|$)")
_ATHLETE_PAT_SUFFIX = re.compile(r"([가-힣]{2,4})\s*선수")


def _clean_valid_athlete_name(raw_name: str) -> str:
    clean = unicodedata.normalize("NFC", str(raw_name or "")).strip()
    clean = re.sub(r"선수$", "", clean).strip()
    clean = re.sub(r"[^가-힣A-Za-z0-9]", "", clean)
    if not clean or len(clean) < 2 or len(clean) > 4:
        return ""
    if clean in _ARCHIVE_NOT_PERSON_NAMES:
        return ""
    if "/" in clean or "\\" in clean or ".." in clean:
        return ""
    return clean


def extract_athlete_name_for_archive(
    title: str = "",
    series_name: str = "",
    parsed_meta: Optional[Dict[str, Any]] = None,
    source_files: Optional[Sequence[str]] = None,
    source_type: str = "",
    theme: str = "",
) -> str:
    """Extract a valid athlete folder name for archiving finished athlete Shorts/Reels (MP4-only)."""
    st = str(source_type or "").strip().lower()
    th = str(theme or "").strip().lower()
    if st in ("news", "blog") or th == "news":
        return ""

    if isinstance(parsed_meta, dict):
        meta_name = _clean_valid_athlete_name(str(parsed_meta.get("athlete_name") or ""))
        if meta_name:
            return meta_name

    texts: List[str] = []
    if title:
        texts.append(unicodedata.normalize("NFC", str(title)))
    if series_name:
        texts.append(unicodedata.normalize("NFC", str(series_name)))
    for sf in (source_files or ()):
        if sf:
            stem = os.path.splitext(os.path.basename(str(sf)))[0]
            texts.append(unicodedata.normalize("NFC", stem))

    for pat in (_ATHLETE_PAT_PAREN, _ATHLETE_PAT_SIDE, _ATHLETE_PAT_SUFFIX):
        for txt in texts:
            m = pat.search(txt)
            if m:
                cand = _clean_valid_athlete_name(m.group(1))
                if cand:
                    return cand
    return ""


def archive_athlete_shorts_video(
    mp4_path: str,
    athlete_name: str,
    *,
    storyboard: Any = None,
    title: str = "",
    app_data_dir: Optional[str] = None,
    move: bool = True,
) -> str:
    """Move (or copy) a finished athlete Shorts/Reel MP4 into '<app_data_dir>/선수별_하이라이트/<선수명>/'."""
    src = str(mp4_path or "").strip()
    if not src or not os.path.isfile(src) or not src.lower().endswith(".mp4"):
        return ""
    safe_name = _clean_valid_athlete_name(athlete_name)
    if not safe_name:
        return ""

    base = os.path.abspath(app_data_dir) if app_data_dir else get_app_data_dir()
    dest_dir = os.path.join(base, "선수별_하이라이트", safe_name)
    os.makedirs(dest_dir, exist_ok=True)

    # Derive clean MP4 filename stripped of internal draft/timestamp suffixes
    raw_name = build_readable_output_filename(storyboard=storyboard, title=title)
    stem = os.path.splitext(raw_name)[0]
    stem = re.sub(r"_d[0-9a-fA-F]{6,}$", "", stem)
    stem = re.sub(r"_\d{4}_\d{6}$", "", stem)
    stem = re.sub(r"_\d{8}_\d{6}$", "", stem)
    stem = re.sub(r"_\d{6}_\d{6}$", "", stem).strip(" _-.")
    if not stem:
        orig_stem = os.path.splitext(os.path.basename(src))[0]
        stem = re.sub(r"_d?[0-9a-fA-F]{6,}$", "", unicodedata.normalize("NFC", orig_stem)).strip(" _-.") or f"{safe_name}_하이라이트"

    dest_path = os.path.join(dest_dir, f"{stem}.mp4")
    if os.path.exists(dest_path):
        idx = 2
        while os.path.exists(os.path.join(dest_dir, f"{stem}_{idx}.mp4")):
            idx += 1
        dest_path = os.path.join(dest_dir, f"{stem}_{idx}.mp4")

    outputs_dir = os.path.join(base, "sns_outputs")
    if move and _is_path_inside_dir(src, outputs_dir):
        shutil.move(src, dest_path)
    else:
        shutil.copy2(src, dest_path)
    print(f"[Step 3] [Archive] 선수별 하이라이트 자동 보관: {dest_path} (상태: 성공)")
    return dest_path


def _canonical_draft_token(draft_id: str) -> str:
    """Return a deterministic lowercase hex token for any draft_id."""
    clean = str(draft_id or "").strip()
    if not clean:
        return ""
    m_hex = _DRAFT_ID_HEX_RE.match(clean)
    if m_hex:
        return m_hex.group(1).lower()
    return hashlib.sha1(clean.encode("utf-8")).hexdigest()[:8]


def _extract_draft_group_key(stem: str) -> str:
    """Return a canonical draft group key shared by legacy draft_<ts>_<hex> and readable Korean *_d<hex> stems."""
    clean = str(stem or "").strip()
    if not clean:
        return ""
    m_leg = _DRAFT_STEM_RE.match(clean)
    if m_leg:
        base_id = m_leg.group(1)
        m_hex = _DRAFT_ID_HEX_RE.match(base_id)
        return m_hex.group(1).lower() if m_hex else base_id.lower()
    if _NON_DRAFT_TS_RE.search(clean):
        return ""
    m_pref = _READABLE_DRAFT_PREFIXED_RE.search(clean)
    if m_pref:
        return m_pref.group(1).lower()
    if _DATE_ONLY_SUFFIX_RE.search(clean):
        return ""
    m_suf = _READABLE_DRAFT_SUFFIX_RE.search(clean)
    if m_suf:
        return m_suf.group(1).lower()
    return ""


def build_readable_output_filename(
    storyboard: Any = None,
    draft_id: str = "",
    title: str = "",
    episode_number: int = 0,
    total_episodes: int = 0,
    fallback_ts: str = "",
) -> str:
    """Build an OS-safe, Finder-friendly Korean MP4 filename (e.g. '1부_아이_대련이_두뇌를_깨우는_a39bae.mp4')."""
    raw_candidates = [
        getattr(storyboard, "title", "") if storyboard is not None else "",
        getattr(storyboard, "hook_text", "") if storyboard is not None else "",
        getattr(storyboard, "series_name", "") if storyboard is not None else "",
        title or "",
    ]
    chosen = ""
    for cand in raw_candidates:
        txt = unicodedata.normalize("NFC", str(cand or "")).strip()
        if not txt:
            continue
        txt = re.sub(r"#(?:shorts|쇼츠|reels|릴스)\b", "", txt, flags=re.I)
        txt = re.sub(r"[\(\[\{]\s*\d+\s*(?:/\s*\d+\s*)?부\s*[\)\]\}]", "", txt)
        txt = re.sub(r"[*<>:\"/\\|?]+", " ", txt)
        txt = re.sub(r"[^가-힣0-9A-Za-z()\s_-]+", " ", txt)
        txt = re.sub(r"\(\s*\)", " ", txt)
        txt = re.sub(r"\s+", " ", txt).strip(" _-")
        if txt.count("(") != txt.count(")"):
            txt = txt.replace("(", "").replace(")", "").strip(" _-")
        if txt:
            chosen = txt
            break

    ep_num = int(episode_number or (getattr(storyboard, "episode_number", 0) if storyboard is not None else 0) or 0)
    if ep_num > 0 and chosen:
        chosen = re.sub(rf"^{ep_num}\s*부[\s:·_-]*", "", chosen).strip(" _-")

    # Trim on word boundary to <= 22 chars
    words = [w for w in re.split(r"[\s_]+", chosen) if w]
    slug_parts: List[str] = []
    cur_len = 0
    for w in words:
        add_len = len(w) + (1 if slug_parts else 0)
        if cur_len + add_len <= 22:
            slug_parts.append(w)
            cur_len += add_len
        else:
            break
    slug = "_".join(slug_parts) if slug_parts else (chosen[:22].replace(" ", "_").strip("_-") or "라이온_숏츠")
    slug = re.sub(r"_+", "_", slug).strip("._-") or "라이온_숏츠"

    prefix = f"{ep_num}부_" if ep_num > 0 else ""

    clean_did = str(draft_id or "").strip()
    if clean_did:
        tok = _canonical_draft_token(clean_did)
        suffix = f"_d{tok}" if tok else ""
    else:
        ts_part = re.sub(r"[^0-9A-Za-z_-]+", "", str(fallback_ts or ""))[:20] or time.strftime("%m%d_%H%M%S")
        suffix = f"_{ts_part}"

    stem = f"{prefix}{slug}{suffix}".rstrip(". ")
    if stem.upper() in _WIN_RESERVED_STEMS or slug.upper() in _WIN_RESERVED_STEMS and not prefix and not suffix:
        stem = f"lion_{stem}"
    return f"{stem}.mp4"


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


def _is_path_inside_dir(target_path: str, root_dir: str) -> bool:
    """Return True strictly when target_path resolves inside root_dir (never equal to root_dir)."""
    norm_root = _norm_path(root_dir)
    norm_target = _norm_path(target_path)
    if not norm_root or not norm_target or norm_target == norm_root:
        return False
    try:
        return os.path.commonpath([norm_root, norm_target]) == norm_root
    except ValueError:
        return False


def _collect_protected_targets(
    base_dir: str,
    queue_path: Optional[str] = None,
    exclude_draft_id: str = "",
) -> Tuple[Set[str], Set[str]]:
    """Collect normalized file paths and daily-pool dirs referenced by active/failed Shorts drafts."""
    from modules.sns.blog_to_shorts import load_draft_queue

    protected_files: Set[str] = set()
    protected_dirs: Set[str] = set()
    norm_pool_root = _norm_path(os.path.join(base_dir, "sns_daily_pool"))
    skip_did = str(exclude_draft_id or "").strip()

    for entry in load_draft_queue(queue_path=queue_path):
        if entry.get("status") not in ("pending_approval", "scheduled", "publishing", "failed", "partial_failed"):
            continue
        if skip_did and str(entry.get("draft_id") or "").strip() == skip_did:
            continue
        for key in ("output_mp4", "thumbnail_path"):
            val = str(entry.get(key) or "").strip()
            if val and os.path.isfile(val):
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
                    spec_cand = f"{os.path.splitext(mpath)[0]}.spec.json"
                    if os.path.isfile(spec_cand):
                        np_spec = _norm_path(spec_cand)
                        if np_spec:
                            protected_files.add(np_spec)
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
            d_key = _extract_draft_group_key(stem)
            if d_key:
                seen_draft_prefixes.add(d_key)
            continue

        should_delete = False
        age_days = _file_age_days(mp4_path, now_ts)
        d_key = _extract_draft_group_key(stem)
        if d_key:
            has_protected_same_draft = any(
                pf.lower().endswith(".mp4")
                and _extract_draft_group_key(os.path.splitext(os.path.basename(pf))[0]) == d_key
                for pf in protected_files
            )
            if has_protected_same_draft or d_key in seen_draft_prefixes:
                should_delete = True
            else:
                seen_draft_prefixes.add(d_key)

        if not should_delete:
            if kept_non_protected >= max_non_protected:
                should_delete = True
            elif age_days >= (1.0 if aggressive else float(outputs_keep_days)):
                should_delete = True

        if should_delete:
            dc, fb = _safe_remove_file(mp4_path)
            deleted_files += dc
            freed_bytes += fb
            if dc > 0:
                if os.path.isfile(thumb_path) and norm_thumb not in protected_files:
                    dc2, fb2 = _safe_remove_file(thumb_path)
                    deleted_files += dc2
                    freed_bytes += fb2
                plan_path = os.path.join(outputs_dir, f"{stem}_plan.json")
                if os.path.isfile(plan_path) and _norm_path(plan_path) not in protected_files:
                    dc3, fb3 = _safe_remove_file(plan_path)
                    deleted_files += dc3
                    freed_bytes += fb3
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
    keep_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Safely prune stale SNS outputs/temp/caches while strictly protecting active drafts and source photos."""
    base = os.path.abspath(app_data_dir) if app_data_dir else get_app_data_dir()
    eff_queue = queue_path if queue_path is not None else (
        os.path.join(base, "config", "sns_draft_queue.json") if app_data_dir else None
    )
    now_ts = time.time()
    protected_files, protected_dirs = _collect_protected_targets(base, queue_path=eff_queue)
    for kp in (keep_paths or ()):
        clean_kp = str(kp or "").strip()
        if not clean_kp:
            continue
        nkp = _norm_path(clean_kp)
        if nkp:
            protected_files.add(nkp)
        if clean_kp.lower().endswith(".mp4"):
            k_stem = os.path.splitext(clean_kp)[0]
            for sib in (f"{k_stem}_thumb.jpg", f"{k_stem}_plan.json"):
                nsib = _norm_path(sib)
                if nsib:
                    protected_files.add(nsib)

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


def remove_managed_output_artifacts(
    mp4_path: str = "",
    thumb_path: str = "",
    draft_id: str = "",
    keep_mp4: str = "",
    app_data_dir: Optional[str] = None,
    queue_path: Optional[str] = None,
) -> int:
    """Safely delete managed MP4/thumbnail/plan files strictly inside sns_outputs/.

    External user files outside sns_outputs/ and files referenced by other active drafts
    are never removed.
    """
    base = os.path.abspath(app_data_dir) if app_data_dir else get_app_data_dir()
    outputs_dir = os.path.join(base, "sns_outputs")
    if not os.path.isdir(outputs_dir):
        return 0

    clean_did = str(draft_id or "").strip()
    eff_queue = queue_path if queue_path is not None else (
        os.path.join(base, "config", "sns_draft_queue.json") if app_data_dir else None
    )
    protected_files, _ = _collect_protected_targets(
        base,
        queue_path=eff_queue,
        exclude_draft_id=clean_did,
    )

    keep_set: Set[str] = set()
    clean_keep = str(keep_mp4 or "").strip()
    if clean_keep:
        keep_set.add(_norm_path(clean_keep))
        k_stem = os.path.splitext(clean_keep)[0]
        keep_set.add(_norm_path(f"{k_stem}_thumb.jpg"))
        keep_set.add(_norm_path(f"{k_stem}_plan.json"))

    candidates: List[str] = []
    clean_mp4 = str(mp4_path or "").strip()
    if clean_mp4:
        candidates.append(clean_mp4)
        m_stem = os.path.splitext(clean_mp4)[0]
        candidates.append(f"{m_stem}_thumb.jpg")
        candidates.append(f"{m_stem}_plan.json")
    clean_thumb = str(thumb_path or "").strip()
    if clean_thumb:
        candidates.append(clean_thumb)
    if clean_did:
        m_hex = _DRAFT_ID_HEX_RE.match(clean_did)
        legacy_hex_tok = m_hex.group(1).lower() if m_hex else ""
        prefixed_tok = _canonical_draft_token(clean_did)
        for name in _safe_listdir(outputs_dir):
            if name.startswith(f"{clean_did}.") or name.startswith(f"{clean_did}_"):
                candidates.append(os.path.join(outputs_dir, name))
                continue
            stem_low = os.path.splitext(name)[0].lower()
            if _NON_DRAFT_TS_RE.search(stem_low):
                continue
            if prefixed_tok and stem_low.endswith(
                (f"_d{prefixed_tok}", f"_d{prefixed_tok}_thumb", f"_d{prefixed_tok}_plan")
            ):
                candidates.append(os.path.join(outputs_dir, name))
            elif legacy_hex_tok and not _DATE_ONLY_SUFFIX_RE.search(stem_low) and stem_low.endswith(
                (f"_{legacy_hex_tok}", f"_{legacy_hex_tok}_thumb", f"_{legacy_hex_tok}_plan")
            ):
                candidates.append(os.path.join(outputs_dir, name))

    removed = 0
    seen_norms: Set[str] = set()
    for cand in candidates:
        nc = _norm_path(cand)
        if not nc or nc in seen_norms or nc in keep_set or nc in protected_files:
            continue
        seen_norms.add(nc)
        if not _is_path_inside_dir(cand, outputs_dir):
            continue
        if os.path.isfile(cand):
            dc, _ = _safe_remove_file(cand)
            removed += dc
    return removed
