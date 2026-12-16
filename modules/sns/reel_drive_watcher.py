# -*- coding: utf-8 -*-
"""Google Drive dedicated Field Reel folder auto-watcher (multi-part 1~2부, 20m YT+IG+FB series schedule, auto-delete on completion)."""

from __future__ import annotations

from datetime import datetime
import glob
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence

from modules.sns.blog_to_shorts import enqueue_shorts_draft, load_draft_queue
from modules.sns.media_utils import VIDEO_EXTS, probe_media
from modules.sns.publish_scheduler import schedule_drafts_in_order
from modules.sns.reel_editor import plan_field_reel_series
from modules.sns.storage_cleanup import _is_path_inside_dir
from modules.sns.two_track_automator import (
    load_sns_automation_settings,
    update_sns_automation_settings,
)
from utils.path_utils import get_app_data_dir, get_config_dir

_WATCHER_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()
_DEFAULT_FOLDER_NAME = "릴스자동업로드"
_TEMP_FILE_SUFFIXES = (".tmp", ".part", ".crdownload", ".gdownload", ".download")
_NOISY_STEM_RE = re.compile(
    r"^(?:img|vid|mov|pxl|kakaotalk|video|clip|reel|screen|recording|20\d{6})[\s_\-\d]*$",
    re.IGNORECASE,
)


def _norm_nfc_path(path: str) -> str:
    if not path:
        return ""
    return os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(str(path))))


def _get_state_path(state_path: Optional[str] = None) -> str:
    if state_path:
        return os.path.abspath(state_path)
    return os.path.join(get_config_dir(), "sns_reel_drive_state.json")


def _load_watcher_state(state_path: Optional[str] = None) -> Dict[str, Any]:
    path = _get_state_path(state_path)
    with _STATE_LOCK:
        if not os.path.isfile(path):
            return {"seen_stability": {}, "processed_signatures": {}}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {"seen_stability": {}, "processed_signatures": {}}
            data.setdefault("seen_stability", {})
            data.setdefault("processed_signatures", {})
            return data
        except Exception:
            return {"seen_stability": {}, "processed_signatures": {}}


def _save_watcher_state(state: Dict[str, Any], state_path: Optional[str] = None) -> None:
    path = _get_state_path(state_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _STATE_LOCK:
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def discover_default_reel_drive_folder() -> str:
    """Discover default '<Google Drive Root>/릴스자동업로드' next to existing Blog/Band/Cafe Drive folders."""
    app_cfg_path = os.path.join(get_config_dir(), "app_settings.json")
    if os.path.isfile(app_cfg_path):
        try:
            with open(app_cfg_path, "r", encoding="utf-8") as f:
                app_cfg = json.load(f)
            if isinstance(app_cfg, dict):
                for key in ("blog_drive_folder", "drive_parent_folder", "cafe_drive_folder"):
                    raw = str(app_cfg.get(key) or "").strip()
                    if not raw:
                        continue
                    parent = os.path.dirname(raw.rstrip("/\\"))
                    if parent and os.path.isdir(parent):
                        return os.path.join(parent, _DEFAULT_FOLDER_NAME)
        except Exception:
            pass

    home = os.path.expanduser("~")
    candidates: List[str] = []
    if sys.platform == "darwin":
        for pat in (
            os.path.join(home, "내 드라이브*"),
            os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*", "내 드라이브"),
            os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*", "My Drive"),
            os.path.join(home, "Google Drive*"),
            os.path.join(home, "GoogleDrive*"),
        ):
            candidates.extend(glob.glob(pat))
        candidates.sort(key=lambda p: ("@" in p), reverse=True)
    elif sys.platform == "win32":
        user_prof = os.environ.get("USERPROFILE", home)
        candidates.extend([
            r"G:\내 드라이브",
            r"G:\My Drive",
            os.path.join(user_prof, "Google Drive", "내 드라이브"),
            os.path.join(user_prof, "Google Drive"),
            os.path.join(user_prof, "GoogleDrive"),
        ])

    for root in candidates:
        if root and os.path.isdir(root):
            return os.path.join(root, _DEFAULT_FOLDER_NAME)
    return ""


_VALID_REEL_PLATFORMS = ("youtube", "instagram", "facebook")


def _normalize_reel_platforms(raw_plats: Any) -> List[str]:
    if not isinstance(raw_plats, (list, tuple, set)):
        return list(_VALID_REEL_PLATFORMS)
    cleaned: List[str] = []
    for p in raw_plats:
        v = str(p or "").strip().lower()
        if v in _VALID_REEL_PLATFORMS and v not in cleaned:
            cleaned.append(v)
    return cleaned or list(_VALID_REEL_PLATFORMS)


def get_reel_drive_settings(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """Return persisted Google Drive dedicated Reel watcher settings with smart defaults."""
    data = load_sns_automation_settings(settings_path=settings_path)
    folder = str(data.get("reel_drive_folder") or "").strip()
    if not folder:
        folder = discover_default_reel_drive_folder()
    parent_exists = bool(folder and os.path.isdir(os.path.dirname(folder.rstrip("/\\"))))
    default_enabled = bool(folder and (os.path.isdir(folder) or parent_exists))
    return {
        "folder": folder,
        "enabled": bool(data.get("reel_drive_watch_enabled", default_enabled)),
        "auto_delete": bool(data.get("reel_drive_auto_delete", True)),
        "auto_schedule": bool(data.get("reel_drive_auto_schedule", True)),
        "stability_sec": max(0, min(300, int(data.get("reel_drive_stability_sec", 25) or 25))),
        "platforms": _normalize_reel_platforms(data.get("reel_drive_platforms")),
    }


def save_reel_drive_settings(
    *,
    folder: Optional[str] = None,
    enabled: Optional[bool] = None,
    auto_delete: Optional[bool] = None,
    auto_schedule: Optional[bool] = None,
    stability_sec: Optional[int] = None,
    platforms: Optional[Sequence[str]] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist Google Drive Reel watcher settings atomically into sns_automation_settings.json."""
    updates: Dict[str, Any] = {}
    if folder is not None:
        updates["reel_drive_folder"] = str(folder).strip()
    if enabled is not None:
        updates["reel_drive_watch_enabled"] = bool(enabled)
    if auto_delete is not None:
        updates["reel_drive_auto_delete"] = bool(auto_delete)
    if auto_schedule is not None:
        updates["reel_drive_auto_schedule"] = bool(auto_schedule)
    if stability_sec is not None:
        updates["reel_drive_stability_sec"] = max(0, min(300, int(stability_sec)))
    if platforms is not None:
        updates["reel_drive_platforms"] = _normalize_reel_platforms(list(platforms))
    if updates:
        update_sns_automation_settings(updates, settings_path=settings_path)
    return get_reel_drive_settings(settings_path=settings_path)


def ensure_reel_drive_folder(
    folder_path: str = "",
    settings_path: Optional[str] = None,
) -> str:
    """Create the dedicated '릴스자동업로드' folder if its parent Drive root exists and return its path."""
    target = str(folder_path or "").strip() or get_reel_drive_settings(settings_path=settings_path).get("folder", "")
    if not target:
        return ""
    if os.path.isdir(target):
        return target
    parent = os.path.dirname(target.rstrip("/\\"))
    if parent and os.path.isdir(parent):
        os.makedirs(target, exist_ok=True)
        return target
    return ""


def _infer_memo_from_filenames(paths: Sequence[str]) -> str:
    """Extract a clean Korean memo hint from meaningful filenames (ignoring generic camera names)."""
    hints: List[str] = []
    for p in paths:
        stem = unicodedata.normalize("NFC", os.path.splitext(os.path.basename(p))[0]).strip()
        if not stem or _NOISY_STEM_RE.match(stem):
            continue
        clean = re.sub(r"[_\-]+", " ", stem).strip()
        if len(clean) >= 2 and clean not in hints:
            hints.append(clean)
    return " / ".join(hints[:2])[:80]


def _list_candidate_videos(folder: str) -> List[str]:
    """List top-level video files inside the dedicated Drive reel folder, skipping temp/hidden files."""
    if not folder or not os.path.isdir(folder):
        return []
    found: List[str] = []
    try:
        for name in sorted(os.listdir(folder)):
            if not name or name.startswith(".") or name.startswith("~$") or name.startswith("._"):
                continue
            low = name.lower()
            if any(low.endswith(suf) for suf in _TEMP_FILE_SUFFIXES):
                continue
            ext = os.path.splitext(low)[1]
            if ext not in VIDEO_EXTS:
                continue
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                found.append(full)
    except OSError:
        return []
    return found


def maybe_process_reel_drive_folder(
    settings_path: Optional[str] = None,
    queue_path: Optional[str] = None,
    state_path: Optional[str] = None,
    stability_sec_override: Optional[int] = None,
    use_ai: bool = True,
    use_vision: bool = True,
    now: Optional[datetime] = None,
    start_daemon: bool = True,
) -> Optional[Dict[str, Any]]:
    """Poll the dedicated Google Drive reel folder; auto-split 1~2부 Reels and schedule 20m apart on YT+IG+FB."""
    if not _WATCHER_LOCK.acquire(blocking=False):
        return None
    try:
        cfg = get_reel_drive_settings(settings_path=settings_path)
        if not cfg.get("enabled", False):
            return None
        folder = str(cfg.get("folder") or "").strip()
        if not folder or not os.path.isdir(folder):
            return None

        stab_sec = (
            max(0, int(stability_sec_override))
            if stability_sec_override is not None
            else int(cfg.get("stability_sec", 25))
        )
        candidates = _list_candidate_videos(folder)
        if not candidates:
            return None

        state = _load_watcher_state(state_path=state_path)
        seen_stab: Dict[str, Dict[str, Any]] = dict(state.get("seen_stability") or {})
        processed: Dict[str, Any] = dict(state.get("processed_signatures") or {})
        now_ts = time.time()
        ready_paths: List[str] = []
        ready_sigs: Dict[str, str] = {}
        state_dirty = False

        for vpath in candidates:
            try:
                st = os.stat(vpath)
            except OSError:
                continue
            if st.st_size < 1024:
                continue
            nkey = _norm_nfc_path(vpath)
            sig = f"{nkey}|{st.st_size}|{st.st_mtime_ns}"
            if sig in processed:
                continue

            prev = seen_stab.get(nkey)
            if (
                isinstance(prev, dict)
                and int(prev.get("size") or 0) == st.st_size
                and int(prev.get("mtime_ns") or 0) == st.st_mtime_ns
            ):
                first_ts = float(prev.get("first_stable_ts") or now_ts)
            else:
                first_ts = now_ts
                seen_stab[nkey] = {
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "first_stable_ts": now_ts,
                }
                state_dirty = True

            if (now_ts - first_ts) < stab_sec:
                continue

            # Validate video stream integrity before ingesting
            try:
                vinfo = probe_media(vpath)
                if float(vinfo.get("duration") or 0.0) < 1.5 or int(vinfo.get("width") or 0) <= 0:
                    continue
            except Exception:
                continue

            ready_paths.append(vpath)
            ready_sigs[vpath] = sig

        if state_dirty and not ready_paths:
            state["seen_stability"] = seen_stab
            _save_watcher_state(state, state_path=state_path)
            return None

        if not ready_paths:
            return None

        # Copy ready Drive videos to a local staging directory so 2h-later Part 2/3 never fail if Drive hiccups
        stage_root = os.path.join(get_app_data_dir(), "sns_daily_pool")
        stage_dir = os.path.join(stage_root, f"drive_reel_{int(now_ts)}_{secrets.token_hex(3)}")
        os.makedirs(stage_dir, exist_ok=True)
        staged_videos: List[str] = []
        for idx, src in enumerate(ready_paths):
            ext = os.path.splitext(src)[1].lower()
            dest = os.path.join(stage_dir, f"{idx:02d}_{os.path.basename(src)}")
            shutil.copy2(src, dest)
            staged_videos.append(dest)

        inferred_memo = _infer_memo_from_filenames(ready_paths)
        print(
            f"[Step 1] [ReelDrive] 구글 드라이브 릴스 영상 {len(ready_paths)}개 감지 -> "
            f"자동 1~2부 분할 편집 시작 (메모: '{inferred_memo or '자동'}') (상태: 시도)"
        )
        storyboards = plan_field_reel_series(
            media_paths=staged_videos,
            memo=inferred_memo,
            preset="auto",
            target_duration_sec=28.0,
            bgm_path="auto",
            use_ai=use_ai,
            use_vision=use_vision,
            max_parts=2,
            include_finish_snapshot=True,
        )

        drive_plats = _normalize_reel_platforms(cfg.get("platforms"))
        created_drafts: List[Dict[str, Any]] = []
        for sb in storyboards:
            entry = enqueue_shorts_draft(
                sb,
                source_type="drive_reel",
                queue_path=queue_path,
                extra_fields={
                    "source_drive_files": list(ready_paths),
                    "staged_source_dir": stage_dir,
                    "preferred_platforms": list(drive_plats),
                },
            )
            created_drafts.append(entry)

        # Persist processed signatures so we never re-ingest while parts wait 2h apart
        for vp, sig in ready_sigs.items():
            processed[sig] = {
                "path": vp,
                "draft_ids": [d["draft_id"] for d in created_drafts],
                "ingested_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            seen_stab.pop(_norm_nfc_path(vp), None)
        state["seen_stability"] = seen_stab
        state["processed_signatures"] = processed
        _save_watcher_state(state, state_path=state_path)

        scheduled_res: List[Dict[str, Any]] = []
        if cfg.get("auto_schedule", True) and created_drafts:
            scheduled_res = schedule_drafts_in_order(
                draft_ids=[d["draft_id"] for d in created_drafts],
                platforms=None,
                youtube_privacy="public",
                queue_path=queue_path,
                settings_path=settings_path,
                now=now,
                start_daemon=start_daemon,
                auto_route_by_source=True,
                first_slot_immediate=True,
            )

        print(
            f"[Step 3] [ReelDrive] 구글 드라이브 릴스 {len(created_drafts)}부작 생성 완료 "
            f"(유튜브·인스타·페북 시리즈 20분 간격 예약 {len(scheduled_res)}건) (상태: 성공)"
        )
        return {
            "source_files": list(ready_paths),
            "drafts": created_drafts,
            "scheduled": scheduled_res,
            "parts_count": len(created_drafts),
        }
    except Exception as ex:
        print(f"[Step 3] [ReelDrive] 구글 드라이브 릴스 감시 오류: {ex} (상태: 실패)")
        return None
    finally:
        _WATCHER_LOCK.release()


def cleanup_completed_drive_reel_sources(
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    state_path: Optional[str] = None,
) -> List[str]:
    """Delete Google Drive original video(s) ONLY when ALL parts (1~3부) referencing them are published."""
    cfg = get_reel_drive_settings(settings_path=settings_path)
    if not cfg.get("auto_delete", True):
        return []
    reel_folder = str(cfg.get("folder") or "").strip()
    if not reel_folder or not os.path.isdir(reel_folder):
        return []

    items = load_draft_queue(queue_path=queue_path)
    active_statuses = {"pending_approval", "scheduled", "publishing", "partial_failed", "failed"}

    # Map normalized drive file -> {orig_path, published_count, active_count, staged_dirs}
    tracker: Dict[str, Dict[str, Any]] = {}
    for it in items:
        src_list = it.get("source_drive_files") or []
        if not isinstance(src_list, list) or not src_list:
            continue
        st = str(it.get("status") or "")
        sdir = str(it.get("staged_source_dir") or "").strip()
        for raw_p in src_list:
            p = str(raw_p or "").strip()
            if not p:
                continue
            nk = _norm_nfc_path(p)
            rec = tracker.setdefault(
                nk,
                {"path": p, "published_cnt": 0, "active_cnt": 0, "staged_dirs": set()},
            )
            if st == "published":
                rec["published_cnt"] += 1
            elif st in active_statuses:
                rec["active_cnt"] += 1
            if sdir:
                rec["staged_dirs"].add(sdir)

    deleted_paths: List[str] = []
    state = _load_watcher_state(state_path=state_path)
    processed: Dict[str, Any] = dict(state.get("processed_signatures") or {})
    state_changed = False

    for nk, rec in tracker.items():
        if rec["published_cnt"] <= 0 or rec["active_cnt"] > 0:
            continue
        target_p = rec["path"]
        # Safety gate: strictly delete ONLY files inside the configured dedicated Drive reel folder
        if not _is_path_inside_dir(target_p, reel_folder):
            continue
        if os.path.isfile(target_p):
            try:
                os.remove(target_p)
                deleted_paths.append(target_p)
                print(
                    f"[Step 3] [ReelDrive] 전체 파트 업로드 완료 -> 구글 드라이브 원본 자동 삭제: "
                    f"{os.path.basename(target_p)} (상태: 성공)"
                )
            except OSError as rm_err:
                print(f"[Step 3] [ReelDrive] 드라이브 원본 삭제 실패: {os.path.basename(target_p)} - {rm_err}")
                continue
        for sdir in rec["staged_dirs"]:
            if sdir and os.path.isdir(sdir) and "drive_reel_" in os.path.basename(sdir):
                shutil.rmtree(sdir, ignore_errors=True)
        for sig_k in list(processed.keys()):
            if sig_k.startswith(nk + "|"):
                processed.pop(sig_k, None)
                state_changed = True

    if state_changed:
        state["processed_signatures"] = processed
        _save_watcher_state(state, state_path=state_path)

    return deleted_paths
