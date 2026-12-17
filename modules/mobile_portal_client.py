# -*- coding: utf-8 -*-
"""PC-side client & QR pairing dialog for the Lion Mobile Web Portal."""

import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
import platform
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import flet as ft
import requests

from utils.path_utils import get_app_data_dir, get_config_dir, get_data_dir, get_user_settings_path
from utils.security_utils import deobfuscate_dict_fields, obfuscate_dict_fields

PORTAL_WEB_BASE_URL = "https://kwanwon.github.io/naver-blog-automation/portal/"
DEFAULT_PORTAL_SUPABASE_URL = "https://igpafkrlbdrfcjtwdlvd.supabase.co"
DEFAULT_PORTAL_SUPABASE_ANON_KEY = "sb_publishable_MGDXoXZ1QE9jj7fYqu5T4A_0ZhZcBrV"
STORAGE_BUCKET = "portal-temp-photos"
POLL_INTERVAL_SECONDS = 6.0
DEFAULT_MONTHLY_PHOTO_LIMIT = 2000

PORTAL_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
PORTAL_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm"}
PORTAL_MEDIA_EXTS = PORTAL_IMAGE_EXTS | PORTAL_VIDEO_EXTS

PLATFORM_LABELS = {
    "blog": "블로그",
    "band": "밴드",
    "cafe": "카페",
    "youtube": "유튜브",
    "instagram": "인스타",
    "facebook": "페이스북",
    "wait": "시간대기",
    "blog_reply": "블로그답글",
    "band_reply": "밴드답글",
    "neighbor_visit": "이웃방문",
    "idle": "이웃소통",
}
_PENDING_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")


def _b64url_encode(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


class MobilePortalClient:
    """Manages device pairing token, background command polling, and instant photo cleanup."""

    def __init__(self, app=None, config_path: Optional[str] = None):
        self.app = app
        self.config_path = config_path or os.path.join(get_config_dir(), "portal_config.json")
        self.quota_path = os.path.join(os.path.dirname(self.config_path), "portal_quota.json")
        self._stop_event = threading.Event()
        self._exec_lock = threading.Lock()
        self._quota_lock = threading.Lock()
        self._worker_thread: Optional[threading.Thread] = None
        self._last_digest_check_ts = 0.0
        self.last_heartbeat_ok = False
        self.last_error = ""

        self.enabled: bool = True
        self.portal_token: str = ""
        self.supabase_url: str = ""
        self.supabase_anon_key: str = ""
        self.monthly_photo_limit: int = DEFAULT_MONTHLY_PHOTO_LIMIT

        self._load_config()

    def _load_config(self) -> None:
        data: Dict[str, Any] = {}
        try:
            if os.path.exists(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                data = deobfuscate_dict_fields(raw)
        except Exception as ex:
            print(f"[Step 1] [MobilePortal] 설정 로드 오류 (상태: 실패) - {ex}")

        self.enabled = bool(data.get("enabled", True))
        self.portal_token = str(data.get("portal_token", "") or "").strip()
        self.supabase_url = (
            str(data.get("supabase_url", "") or "").strip()
            or os.getenv("PORTAL_SUPABASE_URL", "").strip()
            or DEFAULT_PORTAL_SUPABASE_URL
        ).rstrip("/")
        self.supabase_anon_key = (
            str(data.get("supabase_anon_key", "") or "").strip()
            or os.getenv("PORTAL_SUPABASE_ANON_KEY", "").strip()
            or DEFAULT_PORTAL_SUPABASE_ANON_KEY
        )
        try:
            raw_limit = int(data.get("monthly_photo_limit", DEFAULT_MONTHLY_PHOTO_LIMIT) or DEFAULT_MONTHLY_PHOTO_LIMIT)
        except Exception:
            raw_limit = DEFAULT_MONTHLY_PHOTO_LIMIT
        self.monthly_photo_limit = max(100, min(50000, raw_limit))

        if len(self.portal_token) < 16:
            self.portal_token = secrets.token_urlsafe(24)
            self._save_config()

    def _save_config(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
            payload = {
                "enabled": self.enabled,
                "portal_token": self.portal_token,
                "supabase_url": self.supabase_url,
                "supabase_anon_key": self.supabase_anon_key,
                "monthly_photo_limit": self.monthly_photo_limit,
            }
            secured = obfuscate_dict_fields(
                payload, ("portal_token", "supabase_url", "supabase_anon_key")
            )
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(secured, f, ensure_ascii=False, indent=2)
        except Exception as ex:
            print(f"[Step 1] [MobilePortal] 설정 저장 오류 (상태: 실패) - {ex}")

    def update_monthly_photo_limit(self, limit: int) -> int:
        try:
            val = int(limit)
        except Exception:
            val = DEFAULT_MONTHLY_PHOTO_LIMIT
        self.monthly_photo_limit = max(100, min(50000, val))
        self._save_config()
        return self.monthly_photo_limit

    def _read_quota_file(self) -> Dict[str, Any]:
        cur_month = time.strftime("%Y-%m")
        data: Dict[str, Any] = {
            "month": cur_month,
            "photos_used": 0,
            "videos_used": 0,
            "traffic_units": 0,
            "bytes_used": 0,
        }
        if os.path.isfile(self.quota_path):
            try:
                with open(self.quota_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict) and loaded.get("month") == cur_month:
                    photos_val = max(0, int(loaded.get("photos_used", 0) or 0))
                    data["photos_used"] = photos_val
                    data["videos_used"] = max(0, int(loaded.get("videos_used", 0) or 0))
                    raw_units = loaded.get("traffic_units")
                    data["traffic_units"] = max(0, int(raw_units if raw_units is not None else photos_val))
                    data["bytes_used"] = max(0, int(loaded.get("bytes_used", 0) or 0))
                elif isinstance(loaded, dict):
                    self._write_quota_file(data)
            except Exception:
                pass
        return data

    def _write_quota_file(self, data: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.quota_path), exist_ok=True)
        tmp_path = f"{self.quota_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.quota_path)

    def get_monthly_photo_quota(self) -> Dict[str, Any]:
        with self._quota_lock:
            data = self._read_quota_file()
        photos_used = int(data.get("photos_used", 0) or 0)
        videos_used = int(data.get("videos_used", 0) or 0)
        used = int(data.get("traffic_units", photos_used) or 0)
        bytes_used = int(data.get("bytes_used", 0) or 0)
        limit = int(self.monthly_photo_limit or DEFAULT_MONTHLY_PHOTO_LIMIT)
        return {
            "month": str(data.get("month") or time.strftime("%Y-%m")),
            "used": used,
            "photos_used": photos_used,
            "videos_used": videos_used,
            "limit": limit,
            "remaining": max(0, limit - used),
            "mb_used": round(bytes_used / (1024 * 1024), 1),
        }

    def record_downloaded_photos(
        self,
        count: int,
        total_bytes: int = 0,
        video_count: int = 0,
        video_bytes: int = 0,
    ) -> Dict[str, Any]:
        photo_cnt = max(0, int(count or 0))
        vid_cnt = max(0, int(video_count or 0))
        vid_bytes = max(0, int(video_bytes or 0))
        vid_units = max(1, round(vid_bytes / 204800)) if vid_cnt > 0 else 0
        with self._quota_lock:
            data = self._read_quota_file()
            data["photos_used"] = max(0, int(data.get("photos_used", 0) or 0)) + photo_cnt
            data["videos_used"] = max(0, int(data.get("videos_used", 0) or 0)) + vid_cnt
            data["traffic_units"] = max(0, int(data.get("traffic_units", 0) or 0)) + photo_cnt + vid_units
            data["bytes_used"] = max(0, int(data.get("bytes_used", 0) or 0)) + max(0, int(total_bytes or 0))
            self._write_quota_file(data)
        return self.get_monthly_photo_quota()

    def update_server_settings(self, supabase_url: str, supabase_anon_key: str) -> None:
        self.supabase_url = (supabase_url or "").strip().rstrip("/")
        self.supabase_anon_key = (supabase_anon_key or "").strip()
        self._save_config()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self._save_config()
        if self.enabled and self.is_configured():
            self.start()
        elif not self.enabled:
            self.stop()

    def regenerate_token(self) -> str:
        self.portal_token = secrets.token_urlsafe(24)
        self._save_config()
        if self.is_configured():
            try:
                self.register_device()
            except Exception as ex:
                print(f"[Step 2] [MobilePortal] 재발급 토큰 서버 등록 실패: {ex}")
        return self.portal_token

    def is_configured(self) -> bool:
        return bool(self.supabase_url and self.supabase_anon_key)

    def is_running(self) -> bool:
        return self._worker_thread is not None and self._worker_thread.is_alive() and not self._stop_event.is_set()

    def get_serial_number(self) -> str:
        try:
            if self.app and getattr(self.app, "serial_auth", None):
                cfg = self.app.serial_auth.load_config() or {}
                serial = str(cfg.get("serial_number", "") or "").strip()
                if serial:
                    return serial
        except Exception:
            pass
        host_hash = hashlib.sha256(socket.gethostname().encode("utf-8", "ignore")).hexdigest()[:10].upper()
        return f"DEV-{host_hash}"

    def get_pairing_url(self) -> str:
        serial = quote(self.get_serial_number(), safe="")
        token = quote(self.portal_token, safe="")
        url = f"{PORTAL_WEB_BASE_URL}?s={serial}&t={token}"
        # 전용 서버 설정이 앱 로컬에만 입력된 경우 QR 스캔 한 번으로 즉시 연동되도록 전달
        if self.supabase_url and self.supabase_anon_key:
            if self.supabase_url != DEFAULT_PORTAL_SUPABASE_URL or self.supabase_anon_key != DEFAULT_PORTAL_SUPABASE_ANON_KEY:
                url += f"&u={_b64url_encode(self.supabase_url)}&k={_b64url_encode(self.supabase_anon_key)}"
        return url

    def generate_qr_base64(self, url: Optional[str] = None) -> str:
        target_url = url or self.get_pairing_url()
        try:
            import qrcode
            from PIL import Image

            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=8,
                border=2,
            )
            qr.add_data(target_url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
            if not isinstance(img, Image.Image):
                img = img.get_image()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as ex:
            print(f"[Step 1] [MobilePortal] QR 생성 실패: {ex}")
            return ""

    def _read_gym_name(self) -> str:
        try:
            u_path = get_user_settings_path()
            if os.path.exists(u_path):
                with open(u_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                name = str(data.get("dojang_name", "") or "").strip()
                if name:
                    return name
        except Exception:
            pass
        return "라이온 자동화 PC"

    def _read_today_post_count(self) -> int:
        try:
            usage_file = os.path.join(get_config_dir(), "usage_stats.json")
            if os.path.exists(usage_file):
                with open(usage_file, "r", encoding="utf-8") as f:
                    stats = json.load(f)
                today = time.strftime("%Y-%m-%d")
                return int(stats.get("daily", {}).get(today, 0) or 0)
        except Exception:
            pass
        return 0

    def _read_app_version(self) -> str:
        try:
            base_dir = getattr(self.app, "base_dir", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            ver_path = os.path.join(base_dir, "version.json")
            if os.path.exists(ver_path):
                with open(ver_path, "r", encoding="utf-8") as f:
                    return str(json.load(f).get("version", ""))
        except Exception:
            pass
        return ""

    def _get_pending_root(self) -> str:
        return os.path.join(get_data_dir(), "portal_pending")

    def _sanitize_pending_id(self, raw_id: str) -> str:
        val = str(raw_id or "").strip()
        if not _PENDING_ID_RE.match(val):
            raise ValueError("유효하지 않은 보관 작업 ID입니다.")
        return val

    def _save_pending_meta(self, job_dir: str, meta: Dict[str, Any]) -> None:
        os.makedirs(job_dir, exist_ok=True)
        meta_path = os.path.join(job_dir, "meta.json")
        tmp_path = f"{meta_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, meta_path)

    def _list_pending_photo_jobs(self) -> List[Dict[str, Any]]:
        root = self._get_pending_root()
        if not os.path.isdir(root):
            return []
        valid_exts = PORTAL_MEDIA_EXTS
        items: List[Dict[str, Any]] = []
        try:
            for entry in os.listdir(root):
                if entry.startswith(".") or not _PENDING_ID_RE.match(entry):
                    continue
                job_dir = os.path.join(root, entry)
                if not os.path.isdir(job_dir):
                    continue
                meta_path = os.path.join(job_dir, "meta.json")
                if not os.path.isfile(meta_path):
                    continue
                try:
                    with open(meta_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                except Exception:
                    continue
                disk_files = [
                    fn for fn in sorted(os.listdir(job_dir))
                    if os.path.splitext(fn)[1].lower() in valid_exts and not fn.startswith(".")
                ]
                items.append({
                    "pending_id": str(meta.get("pending_id") or entry),
                    "created_at": str(meta.get("created_at") or ""),
                    "memo": str(meta.get("memo") or ""),
                    "remaining_platforms": list(meta.get("remaining_platforms") or meta.get("platforms") or []),
                    "succeeded_platforms": list(meta.get("succeeded_platforms") or []),
                    "photo_count": len(disk_files),
                    "last_error": str(meta.get("last_error") or ""),
                    "reporter_mode": bool(meta.get("reporter_mode", False)),
                    "event_type": str(meta.get("event_type") or ""),
                    "event_stage": str(meta.get("event_stage") or ""),
                    "retry_count": int(meta.get("retry_count", 0) or 0),
                })
        except Exception as ex:
            print(f"[Step 1] [MobilePortal] 보관 사진 목록 조회 오류: {ex}")
            return []
        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items[:10]

    def collect_pc_status(self) -> Dict[str, Any]:
        naver_logged_in = False
        try:
            from modules.onboarding_helper import _is_naver_driver_alive
            if self.app:
                naver_logged_in = bool(_is_naver_driver_alive(self.app))
        except Exception:
            pass

        scheduler = getattr(self.app, "scheduler", None) if self.app else None
        scheduler_running = bool(getattr(scheduler, "running", False))
        scheduler_paused = bool(getattr(scheduler, "paused", False))

        tasks = list(getattr(scheduler, "tasks", None) or [])
        total_tasks = len(tasks)
        done_tasks = sum(1 for t in tasks if getattr(t, "is_completed", False))

        next_task_summary = "등록된 작업 없음"
        try:
            if total_tasks > 0:
                next_idx = next(
                    (i for i, t in enumerate(tasks) if not getattr(t, "is_completed", False)),
                    None,
                )
                if next_idx is not None:
                    next_t = tasks[next_idx]
                    plat = str(getattr(next_t, "platform", "") or "")
                    if plat == "wait":
                        target_t = str((getattr(next_t, "data", None) or {}).get("target_time", "") or "").strip()
                        after_lbl = ""
                        for follow in tasks[next_idx + 1:]:
                            f_plat = str(getattr(follow, "platform", "") or "")
                            if not getattr(follow, "is_completed", False) and f_plat != "wait":
                                after_lbl = PLATFORM_LABELS.get(f_plat, f_plat)
                                break
                        wait_part = f"{target_t} 대기" if target_t else "시간 대기"
                        next_task_summary = f"{done_tasks}/{total_tasks} · {wait_part}" + (f"→{after_lbl}" if after_lbl else "")
                    else:
                        lbl = PLATFORM_LABELS.get(plat, plat or "작업")
                        if getattr(next_t, "last_status", "") == "running":
                            next_task_summary = f"{done_tasks}/{total_tasks} · 진행중: {lbl}"
                        else:
                            next_task_summary = f"{done_tasks}/{total_tasks} · 다음: {lbl}"
                else:
                    if getattr(scheduler, "daily_auto_enabled", False):
                        start_t = str(getattr(scheduler, "daily_start_time", "07:00") or "07:00").strip()
                        next_task_summary = f"{done_tasks}/{total_tasks} 완료 · 내일 {start_t}"
                    else:
                        next_task_summary = f"{done_tasks}/{total_tasks} 오늘 완료 ✅"
        except Exception:
            next_task_summary = "-"

        drive_sys = getattr(self.app, "drive_auto_post_system", None) if self.app else None
        drive_watching = bool(getattr(drive_sys, "is_running", False))
        pending_photos = self._list_pending_photo_jobs()
        shorts_summary: Dict[str, Any] = {
            "pending_shorts": [],
            "band_daily_pool_count": 0,
            "band_digest_created": False,
        }
        try:
            from modules.sns.two_track_automator import get_pending_shorts_summary

            shorts_summary = get_pending_shorts_summary()
        except Exception:
            pass

        return {
            "gym_name": self._read_gym_name(),
            "naver_logged_in": naver_logged_in,
            "scheduler_running": scheduler_running,
            "scheduler_paused": scheduler_paused,
            "scheduler_progress": f"{done_tasks}/{total_tasks}",
            "drive_watching": drive_watching,
            "today_post_count": self._read_today_post_count(),
            "next_task_summary": next_task_summary,
            "pending_photos": pending_photos,
            "pending_shorts": shorts_summary.get("pending_shorts", []),
            "band_daily_pool_count": int(shorts_summary.get("band_daily_pool_count", 0) or 0),
            "band_digest_created": bool(shorts_summary.get("band_digest_created", False)),
            "band_digest_hour": int(shorts_summary["band_digest_hour"]) if shorts_summary.get("band_digest_hour") is not None else 22,
            "band_digest_enabled": bool(shorts_summary.get("band_digest_enabled", True)),
            "monthly_photo_quota": self.get_monthly_photo_quota(),
            "os_platform": platform.system(),
            "app_version": self._read_app_version(),
        }

    def _auth_headers(self, include_content_type: bool = True) -> Dict[str, str]:
        headers: Dict[str, str] = {"apikey": self.supabase_anon_key}
        if self.supabase_anon_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self.supabase_anon_key}"
        if include_content_type:
            headers["Content-Type"] = "application/json"
        return headers

    def _rpc_headers(self) -> Dict[str, str]:
        return self._auth_headers(include_content_type=True)

    def _call_rpc(self, fn_name: str, payload: Dict[str, Any], timeout: int = 12) -> Dict[str, Any]:
        if not self.is_configured():
            return {"ok": False, "error": "not_configured"}
        url = f"{self.supabase_url}/rest/v1/rpc/{fn_name}"
        resp = requests.post(url, headers=self._rpc_headers(), json=payload, timeout=timeout)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def register_device(self) -> bool:
        if not self.is_configured():
            return False
        status_snapshot = self.collect_pc_status()
        res = self._call_rpc(
            "portal_register_device",
            {
                "p_serial": self.get_serial_number(),
                "p_token": self.portal_token,
                "p_gym_name": status_snapshot.get("gym_name", ""),
                "p_status_json": status_snapshot,
            },
        )
        ok = bool(res.get("ok"))
        self.last_heartbeat_ok = ok
        self.last_error = "" if ok else str(res.get("error", "register_failed"))
        return ok

    def start(self) -> None:
        if not self.enabled or not self.is_configured():
            return
        if self.is_running():
            return
        self._stop_event.clear()
        self._worker_thread = threading.Thread(
            target=self._poll_loop,
            name="MobilePortalPoller",
            daemon=True,
        )
        self._worker_thread.start()
        print("[Step 1] [MobilePortal] 백그라운드 모바일 리모컨 리스너 시작 (상태: 성공)")

    def stop(self) -> None:
        self._stop_event.set()
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)
        self._worker_thread = None

    def _poll_loop(self) -> None:
        try:
            self.register_device()
        except Exception as ex:
            self.last_heartbeat_ok = False
            self.last_error = str(ex)
            print(f"[Step 2] [MobilePortal] 초기 기기 등록 실패: {ex}")

        while not self._stop_event.is_set():
            try:
                status_snapshot = self.collect_pc_status()
                res = self._call_rpc(
                    "portal_heartbeat_and_poll",
                    {
                        "p_serial": self.get_serial_number(),
                        "p_token": self.portal_token,
                        "p_status_json": status_snapshot,
                    },
                )
                if res.get("ok"):
                    self.last_heartbeat_ok = True
                    self.last_error = ""
                    cmd = res.get("command")
                    if isinstance(cmd, dict) and cmd.get("id"):
                        self._handle_command(cmd)
                else:
                    if res.get("error") == "unauthorized_device":
                        self.register_device()
                    else:
                        self.last_error = str(res.get("error", ""))
            except Exception as ex:
                self.last_heartbeat_ok = False
                self.last_error = str(ex)
                print(f"[Step 2] [MobilePortal] 폴링 오류: {ex}")

            now_ts = time.time()
            if now_ts - float(getattr(self, "_last_digest_check_ts", 0.0)) >= 60.0:
                self._last_digest_check_ts = now_ts
                try:
                    from modules.sns.two_track_automator import maybe_run_9pm_band_digest

                    threading.Thread(target=maybe_run_9pm_band_digest, daemon=True).start()
                except Exception:
                    pass
                try:
                    from modules.sns.publish_scheduler import maybe_run_scheduled_sns_publish

                    threading.Thread(target=maybe_run_scheduled_sns_publish, daemon=True).start()
                except Exception:
                    pass
                try:
                    from modules.sns.reel_drive_watcher import maybe_process_reel_drive_folder

                    threading.Thread(target=maybe_process_reel_drive_folder, daemon=True).start()
                except Exception:
                    pass

            self._stop_event.wait(POLL_INTERVAL_SECONDS)

    def _report_command(self, cmd_id: str, status: str, message: str) -> None:
        try:
            self._call_rpc(
                "portal_complete_command",
                {
                    "p_serial": self.get_serial_number(),
                    "p_token": self.portal_token,
                    "p_cmd_id": cmd_id,
                    "p_status": status,
                    "p_result_message": (message or "")[:800],
                },
            )
        except Exception as ex:
            print(f"[Step 3] [MobilePortal] 명령 결과 보고 실패 ({cmd_id}): {ex}")

    def _download_photos_safely(self, photo_paths: List[str], dest_dir: str) -> List[str]:
        """Download temporary photos/short videos to dest_dir, deleting from Storage ONLY after verify."""
        local_files: List[str] = []
        if not photo_paths:
            return local_files

        os.makedirs(dest_dir, exist_ok=True)
        headers = self._auth_headers(include_content_type=False)
        photo_cnt = 0
        video_cnt = 0
        video_bytes = 0

        for idx, obj_path in enumerate(photo_paths):
            ext = os.path.splitext(str(obj_path))[1].lower()
            is_video = ext in PORTAL_VIDEO_EXTS
            save_ext = ext if is_video else (ext if ext in PORTAL_IMAGE_EXTS else ".jpg")
            req_timeout = 90 if is_video else 25

            encoded = "/".join(quote(seg, safe="") for seg in str(obj_path).split("/"))
            download_urls = [
                f"{self.supabase_url}/storage/v1/object/authenticated/{STORAGE_BUCKET}/{encoded}",
                f"{self.supabase_url}/storage/v1/object/{STORAGE_BUCKET}/{encoded}",
            ]
            content_bytes = None
            last_err = None
            for _attempt in range(2):
                for dl_url in download_urls:
                    try:
                        resp = requests.get(dl_url, headers=headers, timeout=req_timeout)
                        if resp.status_code == 200 and resp.content:
                            content_bytes = resp.content
                            break
                    except Exception as req_err:
                        last_err = req_err
                if content_bytes:
                    break
                time.sleep(0.5)

            if not content_bytes:
                raise RuntimeError(f"임시 파일 다운로드 실패: {obj_path}" + (f" ({last_err})" if last_err else ""))

            local_name = f"mobile_{idx + 1:03d}{save_ext}"
            local_path = os.path.join(dest_dir, local_name)
            with open(local_path, "wb") as f:
                f.write(content_bytes)
            if not os.path.isfile(local_path) or os.path.getsize(local_path) <= 0:
                raise RuntimeError(f"임시 파일 저장 검증 실패: {local_name}")
            fsize = os.path.getsize(local_path)
            if is_video:
                video_cnt += 1
                video_bytes += fsize
            else:
                photo_cnt += 1
            local_files.append(local_path)

        if len(local_files) == len(photo_paths):
            try:
                total_bytes = sum(os.path.getsize(p) for p in local_files if os.path.isfile(p))
                self.record_downloaded_photos(
                    photo_cnt,
                    total_bytes,
                    video_count=video_cnt,
                    video_bytes=video_bytes,
                )
            except Exception as q_err:
                print(f"[Step 2] [MobilePortal] 월간 미디어 사용량 기록 실패(무시): {q_err}")
            self._delete_storage_objects(photo_paths)

        return local_files

    def _download_and_purge_photos(self, photo_paths: List[str], temp_dir: str) -> List[str]:
        """Backward-compatible wrapper delegating to _download_photos_safely."""
        return self._download_photos_safely(photo_paths, temp_dir)

    def _delete_storage_objects(self, photo_paths: List[str]) -> None:
        if not photo_paths or not self.is_configured():
            return
        try:
            del_url = f"{self.supabase_url}/storage/v1/object/{STORAGE_BUCKET}"
            resp = requests.delete(
                del_url,
                headers={**self._rpc_headers()},
                json={"prefixes": list(photo_paths)},
                timeout=20,
            )
            if resp.status_code in (200, 204):
                print(f"[Step 2] [MobilePortal] 임시 클라우드 사진 {len(photo_paths)}장 즉시 삭제 완료 (상태: 성공)")
            else:
                print(f"[Step 2] [MobilePortal] 임시 사진 일괄 삭제 응답 {resp.status_code}: {resp.text[:120]}")
        except Exception as ex:
            print(f"[Step 2] [MobilePortal] 임시 사진 삭제 중 오류 (상태: 실패) - {ex}")

    def _transcode_and_upload_shorts_preview(self, local_mp4: str, draft_id: str) -> str:
        """Transcode a lightweight 540p MP4 preview and upload temporarily for phone playback."""
        if not local_mp4 or not os.path.isfile(local_mp4):
            raise FileNotFoundError(f"미리보기 변환용 영상 파일이 없습니다: {local_mp4}")
        if not self.is_configured():
            raise RuntimeError("모바일 포탈 서버 설정이 완료되지 않았습니다.")

        from modules.sns.media_utils import find_ffmpeg, run_subprocess_safe

        ffmpeg = find_ffmpeg()
        serial = str(self.get_serial_number() or "").strip()
        token = str(self.portal_token or "").strip()
        if not serial or not token:
            raise RuntimeError("모바일 포탈 기기 인증 정보(시리얼/토큰)가 없습니다.")
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "", str(draft_id or "draft"))[:48] or "draft"
        storage_path = f"{serial}/{token}/shorts_previews/{safe_id}.mp4"

        fd, preview_tmp = tempfile.mkstemp(prefix="lion_portal_prev_", suffix=".mp4")
        os.close(fd)
        try:
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                local_mp4,
                "-vf",
                "scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:(ow-iw)/2:(oh-ih)/2",
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "28",
                "-movflags",
                "+faststart",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-ac",
                "2",
                preview_tmp,
            ]
            proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=120)
            upload_src = preview_tmp if (proc.returncode == 0 and os.path.isfile(preview_tmp) and os.path.getsize(preview_tmp) > 1024) else local_mp4
            with open(upload_src, "rb") as f:
                data = f.read()

            encoded = "/".join(quote(seg, safe="") for seg in storage_path.split("/"))
            up_url = f"{self.supabase_url}/storage/v1/object/{STORAGE_BUCKET}/{encoded}"
            headers = {
                **self._auth_headers(include_content_type=False),
                "Content-Type": "video/mp4",
                "x-upsert": "true",
            }
            resp = requests.post(up_url, headers=headers, data=data, timeout=90)
            if resp.status_code not in (200, 201):
                raise RuntimeError(f"포탈 미리보기 영상 업로드 실패 ({resp.status_code}): {resp.text[:160]}")
            print(f"[Step 2] [MobilePortal] 폰 미리보기 영상 업로드 완료 ({len(data) // 1024}KB -> {storage_path}) (상태: 성공)")
            return storage_path
        finally:
            if os.path.isfile(preview_tmp):
                try:
                    os.remove(preview_tmp)
                except OSError:
                    pass

    def _handle_command(self, cmd: Dict[str, Any]) -> None:
        cmd_id = str(cmd.get("id", ""))
        cmd_type = str(cmd.get("command_type", ""))
        payload = cmd.get("payload") or {}
        print(f"[Step 2] [MobilePortal] 원격 명령 수신: {cmd_type} (ID: {cmd_id}) (상태: 시도)")

        with self._exec_lock:
            try:
                msg = self._dispatch_command(cmd_type, payload, cmd_id=cmd_id)
                self._report_command(cmd_id, "done", msg)
                print(f"[Step 3] [MobilePortal] 원격 명령 완료: {cmd_type} -> {msg} (상태: 성공)")
            except Exception as ex:
                err_msg = f"실행 오류: {ex}"
                self._report_command(cmd_id, "failed", err_msg)
                print(f"[Step 3] [MobilePortal] 원격 명령 실패: {cmd_type} -> {err_msg} (상태: 실패)")

    def _run_drive_watch_toggle(self, enable: bool) -> str:
        drive_sys = getattr(self.app, "drive_auto_post_system", None)
        is_running = bool(getattr(drive_sys, "is_running", False))
        page_ref = getattr(self.app, "page_ref", None)

        if enable:
            if is_running:
                return "구글 드라이브 폴더 감시가 이미 켜져 있습니다."
            parent_folder = str((getattr(self.app, "settings", None) or {}).get("drive_parent_folder", "") or "").strip()
            if not parent_folder or not os.path.isdir(parent_folder):
                raise RuntimeError("PC 앱에서 구글 드라이브 상위 폴더를 먼저 지정해 주세요.")
            starter = getattr(self.app, "_start_drive_auto_post", None)
            if starter:
                starter(page_ref)
            else:
                if not drive_sys and hasattr(self.app, "_init_drive_auto_post"):
                    self.app._init_drive_auto_post()
                    drive_sys = getattr(self.app, "drive_auto_post_system", None)
                if not drive_sys or not drive_sys.start():
                    raise RuntimeError("드라이브 폴더 감시를 시작하지 못했습니다.")
            drive_sys = getattr(self.app, "drive_auto_post_system", None)
            if not bool(getattr(drive_sys, "is_running", False)):
                raise RuntimeError("드라이브 폴더 감시 시작을 확인하지 못했습니다.")
            return "구글 드라이브 폴더 감시를 켰습니다."

        if not is_running:
            return "구글 드라이브 폴더 감시가 이미 정지 상태입니다."
        stopper = getattr(self.app, "_stop_drive_auto_post", None)
        if stopper:
            stopper(page_ref)
        elif drive_sys:
            drive_sys.stop()
        return "구글 드라이브 폴더 감시를 껐습니다."

    def _run_idle_activity_now(self) -> str:
        from modules.onboarding_helper import _is_naver_driver_alive

        settings = getattr(self.app, "settings", None) or {}
        try:
            visit_count = max(1, min(15, int(settings.get("idle_visit_count", 5) or 5)))
        except Exception:
            visit_count = 5
        try:
            min_interval = max(1, int(settings.get("idle_min_interval", 1) or 1))
            max_interval = max(min_interval, int(settings.get("idle_max_interval", 3) or 3))
        except Exception:
            min_interval, max_interval = 1, 3
        do_like = bool(settings.get("idle_do_like", True))
        use_ai_comment = bool(settings.get("idle_use_ai_comment", True))
        use_ai_reply = bool(settings.get("idle_use_ai_reply", True))

        reply_count = 0
        visited_ok = False
        with self._acquire_browser_session():
            if not _is_naver_driver_alive(self.app):
                raise RuntimeError("PC에서 네이버 로그인이 먼저 필요합니다.")
            driver = getattr(self.app, "browser_driver", None) or self.app.get_or_create_driver()
            try:
                try:
                    from naver_blog_comment_reply import NaverBlogCommentReply
                    reply_bot = NaverBlogCommentReply(driver=driver, ai_handler=self.app.ai_handler)
                    reply_count = int(reply_bot.process_all_unanswered_comments(use_ai=use_ai_reply, limit=10) or 0)
                except Exception as reply_err:
                    print(f"[Step 2] [MobilePortal] 블로그 댓글 답글 중 오류 (이웃방문 계속): {reply_err}")

                from modules.idle_activity import IdleActivity
                idle_mod = IdleActivity(driver, self.app.ai_handler, getattr(self.app, "base_dir", ""))
                idle_mod.settings = settings
                visited_ok = bool(idle_mod.visit_and_interact(
                    count=visit_count,
                    do_like=do_like,
                    use_ai=use_ai_comment,
                    min_interval=min_interval,
                    max_interval=max_interval,
                ))
            finally:
                self._cleanup_extra_browser_tabs(getattr(self.app, "browser_driver", None))

        visit_txt = f"이웃방문 {visit_count}회" if visited_ok else "이웃방문 부분 완료"
        return f"이웃소통 완료 (답글 {reply_count}건 · {visit_txt})"

    def _dispatch_command(self, cmd_type: str, payload: Dict[str, Any], cmd_id: str = "") -> str:
        payload = payload if isinstance(payload, dict) else {}
        action = str(payload.get("action") or "").strip()
        effective_cmd = action or cmd_type

        if effective_cmd == "render_shorts_preview":
            from modules.sns.blog_to_shorts import load_draft_queue, update_draft_preview_info
            from modules.sns.models import ShortsStoryboard
            from modules.sns.shorts_pipeline import render_storyboard

            draft_id = str(payload.get("draft_id") or "").strip()
            if not draft_id:
                raise ValueError("미리보기를 만들 숏츠 초안 ID가 없습니다.")
            items = load_draft_queue()
            target = next((it for it in items if it.get("draft_id") == draft_id), None)
            if target is None:
                raise ValueError(f"숏츠 초안을 찾을 수 없습니다: {draft_id}")

            sb = ShortsStoryboard.from_dict(target.get("storyboard") or {})
            mp4_path = str(target.get("output_mp4") or "").strip()
            if not mp4_path or not os.path.isfile(mp4_path):
                from modules.sns.storage_cleanup import build_readable_output_filename

                out_dir = os.path.join(get_app_data_dir(), "sns_outputs")
                os.makedirs(out_dir, exist_ok=True)
                mp4_path = render_storyboard(sb, os.path.join(out_dir, build_readable_output_filename(sb, draft_id=draft_id)))
            thumb_cand = f"{os.path.splitext(mp4_path)[0]}_thumb.jpg"
            if not os.path.isfile(thumb_cand):
                thumb_cand = str(target.get("thumbnail_path") or "")

            storage_path = self._transcode_and_upload_shorts_preview(mp4_path, draft_id)
            update_draft_preview_info(
                draft_id,
                preview_storage_path=storage_path,
                output_mp4=mp4_path,
                thumbnail_path=thumb_cand,
            )
            return "🎬 미리보기 영상 준비 완료! 지금 [▶️ 폰에서 영상 재생] 버튼을 눌러 확인하세요."

        if effective_cmd == "approve_shorts_draft":
            from modules.sns.blog_to_shorts import approve_and_publish_draft, load_draft_queue, update_draft_preview_info
            from modules.sns.publish_scheduler import _effective_routed_platforms
            from modules.sns.token_store import get_connection_status

            draft_id = str(payload.get("draft_id") or "").strip()
            if not draft_id:
                raise ValueError("승인할 숏츠 초안 ID가 없습니다.")
            cur_items = load_draft_queue()
            cur_target = next((it for it in cur_items if it.get("draft_id") == draft_id), None) or {}
            prev_storage_path = str(cur_target.get("preview_storage_path") or "").strip()
            cur_sb = cur_target.get("storyboard") if isinstance(cur_target.get("storyboard"), dict) else {}
            if (
                str(cur_target.get("source_type") or "").strip().lower() == "news"
                or str(cur_sb.get("theme") or "").strip().lower() == "news"
            ):
                raise RuntimeError(
                    "뉴스 영상은 도장 채널로 업로드할 수 없습니다. PC [뉴스 · 제보] 탭에서 뉴스 전용 유튜브로 올려주세요."
                )

            req_plats = payload.get("platforms")
            if isinstance(req_plats, list) and req_plats:
                platforms = [str(p).strip().lower() for p in req_plats if str(p).strip()]
            else:
                st_map = get_connection_status()
                connected = [p for p in ("youtube", "instagram", "facebook") if st_map.get(p, {}).get("connected")]
                routed = _effective_routed_platforms(cur_target) if cur_target else list(connected)
                if cur_target and not routed:
                    raise RuntimeError("뉴스 영상은 도장 채널로 업로드할 수 없습니다.")
                platforms = [p for p in routed if p in connected]
                if not platforms:
                    if not connected:
                        raise RuntimeError("연결된 SNS 계정(유튜브·인스타·페북)이 없습니다.")
                    raise RuntimeError(f"선택된 채널({', '.join(routed)}) 계정이 연결되어 있지 않습니다.")
            if not platforms:
                raise RuntimeError("연결된 SNS 계정(유튜브·인스타·페북)이 없습니다.")
            pub_res = approve_and_publish_draft(
                draft_id,
                platforms=platforms,
                youtube_privacy=str(payload.get("youtube_privacy") or "public"),
            )
            if prev_storage_path:
                self._delete_storage_objects([prev_storage_path])
                update_draft_preview_info(draft_id, preview_storage_path="")
            msgs = list(pub_res.get("success_msgs") or []) + list(pub_res.get("failure_msgs") or [])
            return " | ".join(msgs) or "숏츠 업로드를 완료했습니다."

        if effective_cmd == "dismiss_shorts_draft":
            from modules.sns.blog_to_shorts import dismiss_draft, load_draft_queue

            draft_id = str(payload.get("draft_id") or "").strip()
            if not draft_id:
                raise ValueError("삭제할 숏츠 초안 ID가 없습니다.")
            cur_items = load_draft_queue()
            cur_target = next((it for it in cur_items if it.get("draft_id") == draft_id), None) or {}
            prev_storage_path = str(cur_target.get("preview_storage_path") or "").strip()
            ok = dismiss_draft(draft_id)
            if prev_storage_path:
                self._delete_storage_objects([prev_storage_path])
            return "승인 대기 숏츠 초안을 삭제했습니다." if ok else "이미 삭제되었거나 초안을 찾을 수 없습니다."

        if effective_cmd == "generate_band_daily_shorts":
            from modules.sns.two_track_automator import build_daily_band_digest_draft

            draft = build_daily_band_digest_draft(force=True)
            if not draft:
                return "오늘 수집된 오후 밴드 현장 사진이 없습니다."
            return f"오늘의 도장 하이라이트 숏츠 초안 생성 완료: {draft.get('title', '')}"

        if effective_cmd == "set_band_digest_hour":
            from modules.sns.two_track_automator import save_band_digest_settings

            raw_h = payload.get("hour", 22)
            enabled = bool(payload.get("enabled", True))
            saved_cfg = save_band_digest_settings(int(raw_h), enabled=enabled)
            h_val = int(saved_cfg["hour"])
            lbl = f"{'오후' if h_val < 21 else '밤'} {h_val - 12}시({h_val:02d}:00)" if h_val > 12 else f"{h_val:02d}:00"
            return f"밴드 자동 숏츠 생성 시각을 {lbl}로 설정했습니다." if saved_cfg["enabled"] else "밴드 자동 숏츠 생성을 껐습니다."

        if not self.app:
            raise RuntimeError("PC 앱 인스턴스가 연결되지 않았습니다.")

        if effective_cmd == "start_scheduler":
            act = getattr(self.app, "_start_scheduler_action", None)
            if act:
                act()
            elif getattr(self.app, "scheduler", None):
                self.app.scheduler.start()
            return "스케줄러를 시작했습니다."

        if effective_cmd == "stop_scheduler":
            act = getattr(self.app, "_stop_scheduler_action", None)
            if act:
                act()
            elif getattr(self.app, "scheduler", None):
                self.app.scheduler.stop()
            return "스케줄러를 중지하고 초기화했습니다."

        if effective_cmd == "pause_scheduler":
            scheduler = getattr(self.app, "scheduler", None)
            if not scheduler or not getattr(scheduler, "running", False):
                raise RuntimeError("현재 스케줄러가 실행 중이 아닙니다.")
            if getattr(scheduler, "paused", False):
                return "스케줄러가 이미 일시정지 상태입니다."
            act = getattr(self.app, "_pause_scheduler_action", None)
            if act:
                act()
            else:
                scheduler.pause()
            return "스케줄러를 일시정지했습니다."

        if effective_cmd == "resume_scheduler":
            scheduler = getattr(self.app, "scheduler", None)
            if not scheduler or not getattr(scheduler, "running", False):
                raise RuntimeError("현재 스케줄러가 실행 중이 아닙니다.")
            if getattr(scheduler, "paused_by_special", False):
                raise RuntimeError("특별 예약(폴더 감지) 시간 중에는 임의로 재개할 수 없습니다.")
            if not getattr(scheduler, "paused", False):
                return "스케줄러가 이미 실행 중입니다."
            act = getattr(self.app, "_resume_scheduler_action", None)
            if act:
                act()
            else:
                scheduler.resume()
            return "스케줄러를 재개했습니다."

        if effective_cmd == "start_drive_watch":
            return self._run_drive_watch_toggle(True)

        if effective_cmd == "stop_drive_watch":
            return self._run_drive_watch_toggle(False)

        if effective_cmd == "run_idle_activity":
            return self._run_idle_activity_now()

        if effective_cmd == "post_blog_now":
            return self._run_blog_now(topic=str(payload.get("topic", "") or "").strip())

        if effective_cmd == "retry_pending":
            return self._retry_pending_photo_job(str(payload.get("pending_id", "") or ""))

        if effective_cmd == "discard_pending":
            return self._discard_pending_photo_job(str(payload.get("pending_id", "") or ""))

        if effective_cmd == "instant_photo_post":
            platforms = payload.get("platforms") or ["blog"]
            memo = str(payload.get("memo", "") or "").strip()
            photo_paths = list(payload.get("photo_paths") or [])
            reporter_mode = bool(payload.get("reporter_mode", False))
            event_type = str(payload.get("event_type", "") or "").strip()
            event_stage = str(payload.get("event_stage", "") or "").strip()
            return self._run_instant_photo_post(
                platforms,
                memo,
                photo_paths,
                reporter_mode=reporter_mode,
                event_type=event_type,
                event_stage=event_stage,
                cmd_id=cmd_id,
            )

        raise ValueError(f"지원하지 않는 명령입니다: {effective_cmd}")

    def _cleanup_extra_browser_tabs(self, driver) -> None:
        """Close unintended extra browser tabs and return focus to main tab."""
        if not driver:
            return
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        try:
            handles = list(driver.window_handles)
            if len(handles) <= 1:
                return
            keep = handles[0]
            for h in handles[1:]:
                try:
                    driver.switch_to.window(h)
                    driver.close()
                except Exception:
                    pass
            driver.switch_to.window(keep)
        except Exception:
            pass

    @contextmanager
    def _acquire_browser_session(self):
        """Acquire app.browser_lock (RLock) and flag is_browser_busy to prevent timer/keep-alive collisions."""
        lock = getattr(self.app, "browser_lock", None) if self.app else None
        prev_busy = bool(getattr(self.app, "is_browser_busy", False)) if self.app else False
        acquired = False
        if lock is not None:
            lock.acquire()
            acquired = True
        try:
            if self.app is not None:
                self.app.is_browser_busy = True
                if hasattr(self.app, "update_activity_time"):
                    self.app.update_activity_time()
            yield
        finally:
            if self.app is not None:
                self.app.is_browser_busy = prev_busy
                if hasattr(self.app, "update_activity_time"):
                    self.app.update_activity_time()
            if acquired and lock is not None:
                lock.release()

    def _extract_published_url(self, driver, plat: str, fallback_url: str = "") -> str:
        """Best-effort extraction of published URL without affecting publish status on failure."""
        if not driver:
            return fallback_url or ""
        try:
            if plat == "blog":
                try:
                    driver.switch_to.default_content()
                except Exception:
                    pass
                for attempt in range(2):
                    cur = str(getattr(driver, "current_url", "") or "").strip()
                    low = cur.lower()
                    if (
                        "blog.naver.com" in low
                        and "postwrite" not in low
                        and "redirect=write" not in low
                        and ("postview" in low or re.search(r"blog\.naver\.com/[^/?#]+/\d+", low))
                    ):
                        return cur
                    if attempt == 0:
                        time.sleep(0.8)
                try:
                    driver.switch_to.frame("mainFrame")
                    inner_url = str(driver.execute_script("return window.location.href;") or "").strip()
                    driver.switch_to.default_content()
                    ilow = inner_url.lower()
                    if "blog.naver.com" in ilow and "postwrite" not in ilow and ("postview" in ilow or re.search(r"blog\.naver\.com/[^/?#]+/\d+", ilow)):
                        return inner_url
                except Exception:
                    try:
                        driver.switch_to.default_content()
                    except Exception:
                        pass
                return ""

            if plat == "cafe":
                cur = str(getattr(driver, "current_url", "") or "").strip()
                low = cur.lower()
                if "cafe.naver.com" in low and "write" not in low:
                    return cur
                return ""

            if plat == "band":
                cur = str(getattr(driver, "current_url", "") or "").strip()
                if "band.us/band/" in cur.lower():
                    return cur
                return fallback_url or ""
        except Exception:
            return fallback_url or ""
        return fallback_url or ""

    def _run_blog_now(
        self,
        topic: str = "",
        target_folder: Optional[str] = None,
        is_detection_mode: bool = False,
        task_type: Optional[str] = None,
        event_type: str = "",
        event_stage: str = "",
    ) -> str:
        from modules.onboarding_helper import _is_naver_driver_alive

        chosen_topic = topic or self.app.select_sequential_topic("blog") or "체육관 수업 이야기"
        resolved_task_type = task_type or (
            self.app._get_time_based_task_type() if hasattr(self.app, "_get_time_based_task_type") else "regular"
        )
        result = self.app.ai_handler.generate_platform_content(
            chosen_topic,
            platform="blog",
            task_type=resolved_task_type,
            target_time=None,
            event_type=event_type,
            event_stage=event_stage,
        )
        if not result or not result.get("content"):
            raise RuntimeError("AI 블로그 글 생성에 실패했습니다.")

        title = result.get("title", chosen_topic)
        content = result.get("content", "")
        ai_tags = result.get("tags", "")
        pub_url = ""
        with self._acquire_browser_session():
            if not _is_naver_driver_alive(self.app):
                raise RuntimeError("PC에서 네이버 로그인이 먼저 필요합니다.")
            success = self.app._execute_unified_blog_posting(
                self.app.page_ref,
                chosen_topic,
                content,
                target_folder=target_folder,
                title=title,
                ai_tags=ai_tags,
                is_detection_mode=is_detection_mode,
                skip_greeting_slogan=(resolved_task_type == "reporter"),
                event_type=event_type or "",
                is_field_post=bool(is_detection_mode or resolved_task_type in ("detection", "reporter") or (event_type or "").strip()),
            )
            if success:
                pub_url = self._extract_published_url(getattr(self.app, "browser_driver", None), "blog")
        if not success:
            raise RuntimeError("블로그 발행에 실패했습니다.")
        return f"블로그 발행 완료: {title[:30]}" + (f" {pub_url}" if pub_url else "")

    def _resolve_today_band_curriculum(self) -> str:
        """Fetch today's curriculum text from band_sheet_url using xlsx mode."""
        sheet_url = (self.app.settings.get("band_sheet_url") or "").strip()
        if not sheet_url:
            return ""
        try:
            from modules.sheets_reader import GoogleSheetsReader

            reader = GoogleSheetsReader(sheet_url, read_mode="xlsx")
            content = reader.get_today_content()
            return (content or "").strip()
        except Exception as e:
            print(f"⚠️ [MobilePortal] 수련계획표 조회 실패 (무시하고 진행): {e}")
            return ""

    def _execute_photo_post_platforms(
        self,
        local_files: List[str],
        target_dir: str,
        platforms: List[str],
        memo: str,
        reporter_mode: bool = False,
        event_type: str = "",
        event_stage: str = "",
    ) -> Tuple[List[str], List[str], List[str], List[str]]:
        """Execute instant photo posting across selected platforms with upfront login pre-check."""
        from modules.onboarding_helper import _is_naver_driver_alive

        naver_platforms = [p for p in ("blog", "band", "cafe") if p in platforms]
        sns_platforms = [p for p in ("youtube", "instagram", "facebook") if p in platforms]
        if not naver_platforms and not sns_platforms:
            naver_platforms = ["blog"]
        target_task_type = "reporter" if reporter_mode else "detection"
        topic = memo or ("오늘 체육관 행사 현장" if reporter_mode else "오늘 체육관 현장 소식")

        image_files = [p for p in local_files if os.path.splitext(p)[1].lower() not in PORTAL_VIDEO_EXTS]
        video_files = [p for p in local_files if os.path.splitext(p)[1].lower() in PORTAL_VIDEO_EXTS]

        succeeded_plats: List[str] = []
        failed_plats: List[str] = []
        success_msgs: List[str] = []
        failure_msgs: List[str] = []

        if naver_platforms:
            with self._acquire_browser_session():
                if not _is_naver_driver_alive(self.app):
                    failed_plats.extend(naver_platforms)
                    failure_msgs.append("PC 네이버 로그인이 필요합니다.")
                else:
                    for plat in naver_platforms:
                        try:
                            if plat == "blog":
                                blog_target_dir: Optional[str] = target_dir if image_files else None
                                blog_img_dir: Optional[str] = None
                                try:
                                    if video_files and image_files:
                                        blog_img_dir = os.path.join(target_dir, "_blog_images_only")
                                        os.makedirs(blog_img_dir, exist_ok=True)
                                        for img_p in image_files:
                                            shutil.copy2(img_p, os.path.join(blog_img_dir, os.path.basename(img_p)))
                                        blog_target_dir = blog_img_dir
                                    msg = self._run_blog_now(
                                        topic=topic,
                                        target_folder=blog_target_dir,
                                        is_detection_mode=bool(image_files),
                                        task_type=target_task_type,
                                        event_type=event_type,
                                        event_stage=event_stage,
                                    )
                                finally:
                                    if blog_img_dir and os.path.isdir(blog_img_dir):
                                        shutil.rmtree(blog_img_dir, ignore_errors=True)
                                succeeded_plats.append("blog")
                                success_msgs.append(f"블로그 ✅ ({msg})")

                            elif plat == "band":
                                from naver_band_auto import NaverBandAutomation

                                band_url = self.app.settings.get("band_url", "")
                                if not band_url:
                                    raise RuntimeError("PC 앱에 밴드 URL이 설정되지 않았습니다.")

                                if reporter_mode:
                                    band_topic = topic
                                    band_platform = "band"
                                    band_task_type = "reporter"
                                else:
                                    raw_memo = (memo or "").strip()
                                    curriculum = self._resolve_today_band_curriculum()
                                    if not raw_memo:
                                        band_topic = f"수련내용: {curriculum}" if curriculum else topic
                                    elif re.match(r'^[\w가-힣]{1,6}부$', raw_memo):
                                        band_topic = (
                                            f"[{raw_memo}] 오늘의 수련\n수련내용: {curriculum}"
                                            if curriculum else f"[{raw_memo}] 오늘의 수련"
                                        )
                                    else:
                                        band_topic = (
                                            f"{raw_memo}\n수련내용: {curriculum}"
                                            if curriculum and curriculum not in raw_memo else raw_memo
                                        )
                                    band_platform = "drive_auto"
                                    band_task_type = "detection"

                                band_res = self.app.ai_handler.generate_platform_content(
                                    band_topic,
                                    platform=band_platform,
                                    task_type=band_task_type,
                                    target_time=None,
                                    event_type=event_type,
                                    event_stage=event_stage,
                                )
                                if not band_res or not band_res.get("content"):
                                    raise RuntimeError("AI 밴드 글 생성 실패")
                                band_media_files = image_files + video_files
                                driver = self.app.get_or_create_driver()
                                ok = NaverBandAutomation(driver).post_to_band(
                                    band_url,
                                    band_res["content"],
                                    image_paths=band_media_files,
                                    reservation_time=None,
                                )
                                if not ok:
                                    raise RuntimeError("밴드 발행 실패")
                                band_pub_url = self._extract_published_url(driver, "band", fallback_url=band_url)
                                succeeded_plats.append("band")
                                if not reporter_mode and band_media_files:
                                    try:
                                        from modules.sns.two_track_automator import record_band_field_media

                                        record_band_field_media(
                                            band_media_files,
                                            memo=memo,
                                            task_type=band_task_type,
                                            is_morning=False,
                                        )
                                    except Exception as _band_pool_err:
                                        print(f"⚠️ [TwoTrack] 밴드 현장 사진 수집 건너뜀: {_band_pool_err}")
                                if video_files and image_files:
                                    band_cnt_label = f"사진 {len(image_files)}장 · 영상 {len(video_files)}개"
                                elif video_files:
                                    band_cnt_label = f"영상 {len(video_files)}개"
                                else:
                                    band_cnt_label = f"{len(image_files)}장"
                                success_msgs.append(f"밴드 ✅ ({band_cnt_label})" + (f" {band_pub_url}" if band_pub_url else ""))

                            elif plat == "cafe":
                                from naver_cafe_auto import NaverCafeAutomation

                                cafe_url = self.app.settings.get("cafe_url", "")
                                menu_id = self.app.settings.get("cafe_menu_id", "")
                                if not cafe_url or not menu_id:
                                    raise RuntimeError("PC 앱에 카페 URL/메뉴 ID가 설정되지 않았습니다.")
                                cafe_res = self.app.ai_handler.generate_platform_content(
                                    topic,
                                    platform="cafe",
                                    task_type=target_task_type,
                                    target_time=None,
                                    event_type=event_type,
                                    event_stage=event_stage,
                                )
                                if not cafe_res or not cafe_res.get("content"):
                                    raise RuntimeError("AI 카페 글 생성 실패")

                                cafe_upload_files = list(image_files)
                                cafe_img_handler = None
                                if cafe_upload_files:
                                    try:
                                        from modules.news_poster.image_handler import ImageHandler
                                        cafe_img_handler = ImageHandler(getattr(self.app, "settings", None))
                                        cafe_img_handler.cleanup()
                                        processed_folder = cafe_img_handler.process_and_watermark(cafe_upload_files)
                                        if processed_folder and os.path.exists(processed_folder):
                                            valid_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
                                            processed_list = sorted(
                                                os.path.join(processed_folder, fn)
                                                for fn in os.listdir(processed_folder)
                                                if os.path.splitext(fn)[1].lower() in valid_exts and not fn.startswith(".")
                                            )
                                            if processed_list:
                                                cafe_upload_files = processed_list
                                                print(f"[Step 2] [MobilePortal] 카페 이미지 중복 회피 후처리 완료 ({len(cafe_upload_files)}장) (상태: 성공)")
                                    except Exception as img_err:
                                        print(f"[Step 2] [MobilePortal] 카페 이미지 후처리 오류(원본 사용): {img_err}")

                                cafe_pub_url = ""
                                try:
                                    driver = self.app.get_or_create_driver()
                                    cafe_title = cafe_res.get("title") or topic[:40]
                                    ok = NaverCafeAutomation(driver).post_to_cafe(
                                        cafe_url,
                                        menu_id,
                                        cafe_title,
                                        cafe_res["content"],
                                        image_paths=cafe_upload_files,
                                    )
                                    if not ok:
                                        raise RuntimeError("카페 발행 실패")
                                    cafe_pub_url = self._extract_published_url(driver, "cafe")
                                finally:
                                    if cafe_img_handler is not None:
                                        try:
                                            cafe_img_handler.cleanup()
                                        except Exception:
                                            pass
                                succeeded_plats.append("cafe")
                                success_msgs.append(f"카페 ✅ ({len(image_files)}장)" + (f" {cafe_pub_url}" if cafe_pub_url else ""))
                        except Exception as plat_err:
                            print(f"[Step 2] [MobilePortal] {plat} 발행 오류 (다음 플랫폼 계속 진행): {plat_err}")
                            failed_plats.append(plat)
                            plat_lbl = PLATFORM_LABELS.get(plat, plat)
                            failure_msgs.append(f"{plat_lbl} ❌ ({plat_err})")
                        finally:
                            try:
                                self._cleanup_extra_browser_tabs(getattr(self.app, "browser_driver", None))
                            except Exception:
                                pass

        if sns_platforms:
            try:
                from modules.sns.sns_dispatcher import publish_portal_media_to_sns

                sns_ok, sns_fail, sns_ok_msgs, sns_fail_msgs = publish_portal_media_to_sns(
                    local_files=local_files,
                    platforms=sns_platforms,
                    memo=memo,
                    reporter_mode=reporter_mode,
                )
                succeeded_plats.extend(sns_ok)
                failed_plats.extend(sns_fail)
                success_msgs.extend(sns_ok_msgs)
                failure_msgs.extend(sns_fail_msgs)
            except Exception as sns_err:
                print(f"[Step 2] [MobilePortal] SNS 업로드 오류: {sns_err}")
                for sp in sns_platforms:
                    if sp not in succeeded_plats and sp not in failed_plats:
                        failed_plats.append(sp)
                        failure_msgs.append(f"{PLATFORM_LABELS.get(sp, sp)} ❌ ({sns_err})")

        return succeeded_plats, failed_plats, success_msgs, failure_msgs

    def _run_instant_photo_post(
        self,
        platforms: List[str],
        memo: str,
        photo_paths: List[str],
        reporter_mode: bool = False,
        event_type: str = "",
        event_stage: str = "",
        cmd_id: str = "",
    ) -> str:
        safe_cmd = re.sub(r"[^A-Za-z0-9_-]", "", str(cmd_id or ""))[:16]
        pending_id = f"job_{int(time.time())}_{safe_cmd or secrets.token_hex(4)}"
        job_dir = os.path.join(self._get_pending_root(), pending_id)
        os.makedirs(job_dir, exist_ok=True)

        ordered_platforms = [p for p in ("blog", "band", "cafe", "youtube", "instagram", "facebook") if p in (platforms or [])] or ["blog"]

        try:
            local_files = self._download_photos_safely(photo_paths, job_dir)
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

        meta: Dict[str, Any] = {
            "pending_id": pending_id,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "memo": memo,
            "platforms": ordered_platforms,
            "remaining_platforms": list(ordered_platforms),
            "succeeded_platforms": [],
            "photo_files": [os.path.basename(p) for p in local_files],
            "reporter_mode": bool(reporter_mode),
            "event_type": event_type,
            "event_stage": event_stage,
            "retry_count": 0,
            "last_error": "",
        }
        self._save_pending_meta(job_dir, meta)

        try:
            succeeded_plats, failed_plats, success_msgs, failure_msgs = self._execute_photo_post_platforms(
                local_files,
                job_dir,
                ordered_platforms,
                memo,
                reporter_mode=reporter_mode,
                event_type=event_type,
                event_stage=event_stage,
            )
        except Exception as exec_err:
            meta["last_error"] = str(exec_err)[:300]
            self._save_pending_meta(job_dir, meta)
            raise RuntimeError(f"발행 중 오류 ({exec_err}) | 사진 {len(local_files)}장 PC 안전 보관됨 — 복구 후 재시도 가능") from exec_err

        if not failed_plats:
            shutil.rmtree(job_dir, ignore_errors=True)
            summary = " / ".join(success_msgs)
            return summary if summary else "처리 완료"

        meta["remaining_platforms"] = failed_plats
        meta["succeeded_platforms"] = succeeded_plats
        meta["last_error"] = " / ".join(failure_msgs)[:300]
        self._save_pending_meta(job_dir, meta)

        summary = " / ".join(success_msgs + failure_msgs)
        raise RuntimeError(f"{summary} | 사진 {len(local_files)}장 PC 안전 보관됨 — 복구 후 [재시도] 가능")

    def _retry_pending_photo_job(self, pending_id: str) -> str:
        safe_id = self._sanitize_pending_id(pending_id)
        job_dir = os.path.join(self._get_pending_root(), safe_id)
        meta_path = os.path.join(job_dir, "meta.json")
        if not os.path.isfile(meta_path):
            raise RuntimeError("보관된 현장 사진 작업을 찾을 수 없습니다.")

        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)

        valid_exts = PORTAL_MEDIA_EXTS
        photo_files = [
            os.path.join(job_dir, fn)
            for fn in (meta.get("photo_files") or [])
            if os.path.isfile(os.path.join(job_dir, fn))
        ]
        if not photo_files:
            photo_files = [
                os.path.join(job_dir, fn)
                for fn in sorted(os.listdir(job_dir))
                if os.path.splitext(fn)[1].lower() in valid_exts and not fn.startswith(".")
            ]

        target_platforms = list(meta.get("remaining_platforms") or meta.get("platforms") or ["blog"])
        memo = str(meta.get("memo") or "")
        reporter_mode = bool(meta.get("reporter_mode", False))
        event_type = str(meta.get("event_type") or "")
        event_stage = str(meta.get("event_stage") or "")

        succeeded_plats, failed_plats, success_msgs, failure_msgs = self._execute_photo_post_platforms(
            photo_files,
            job_dir,
            target_platforms,
            memo,
            reporter_mode=reporter_mode,
            event_type=event_type,
            event_stage=event_stage,
        )

        if not failed_plats:
            shutil.rmtree(job_dir, ignore_errors=True)
            return f"🔄 보관 사진 재발행 완료: {' / '.join(success_msgs) or '성공'}"

        prev_ok = list(meta.get("succeeded_platforms") or [])
        meta["succeeded_platforms"] = list(dict.fromkeys(prev_ok + succeeded_plats))
        meta["remaining_platforms"] = failed_plats
        meta["retry_count"] = int(meta.get("retry_count", 0) or 0) + 1
        meta["last_error"] = " / ".join(failure_msgs)[:300]
        self._save_pending_meta(job_dir, meta)

        summary = " / ".join(success_msgs + failure_msgs)
        raise RuntimeError(f"재발행 실패 ({summary}) — 사진 {len(photo_files)}장 계속 보관됨")

    def _discard_pending_photo_job(self, pending_id: str) -> str:
        safe_id = self._sanitize_pending_id(pending_id)
        job_dir = os.path.join(self._get_pending_root(), safe_id)
        if os.path.isdir(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)
            return "보관된 현장 사진 작업을 삭제했습니다."
        return "이미 정리된 보관 사진 작업입니다."


def build_mobile_portal_dialog(page: ft.Page, app, portal_client: MobilePortalClient) -> None:
    """Open QR pairing & remote connection settings dialog on the PC app."""
    qr_image = ft.Image(
        src_base64="",
        width=210,
        height=210,
        fit=ft.ImageFit.CONTAIN,
        visible=False,
    )
    qr_placeholder = ft.Container(
        content=ft.Text("QR 생성 불가 (qrcode 모듈 확인)", size=12, color=ft.Colors.GREY_600),
        width=210,
        height=210,
        alignment=ft.alignment.center,
        bgcolor=ft.Colors.GREY_100,
        border_radius=12,
        visible=False,
    )
    status_badge = ft.Container(
        content=ft.Text("", size=12, weight=ft.FontWeight.BOLD),
        padding=ft.padding.symmetric(horizontal=10, vertical=4),
        border_radius=12,
    )
    pairing_url_field = ft.TextField(
        label="스마트폰 포털 접속 주소",
        read_only=True,
        text_size=11,
        dense=True,
    )
    supa_url_field = ft.TextField(
        label="전용 Supabase Project URL",
        hint_text="https://xxxx.supabase.co",
        value=portal_client.supabase_url,
        text_size=12,
        dense=True,
    )
    supa_key_field = ft.TextField(
        label="전용 Supabase Anon Key",
        hint_text="eyJ...",
        value=portal_client.supabase_anon_key,
        password=True,
        can_reveal_password=True,
        text_size=12,
        dense=True,
    )

    quota_limit_field = ft.TextField(
        label="월간 현장 사진 안전 한도 (장 · 매월 1일 초기화)",
        value=str(portal_client.monthly_photo_limit),
        hint_text="2000 (여러 도장 공유 2000 / 단독 사용 10000~20000)",
        text_size=12,
        dense=True,
    )
    quota_summary_txt = ft.Text("", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.TEAL_800)
    pending_list_col = ft.Column([], spacing=6)
    pending_box = ft.Container(
        visible=False,
        padding=10,
        border_radius=10,
        bgcolor=ft.Colors.AMBER_50,
        border=ft.border.all(1, ft.Colors.AMBER_400),
        content=ft.Column(
            [
                ft.Text(
                    "📦 미발행 보관 현장 사진 (재시도 가능)",
                    size=12,
                    weight=ft.FontWeight.BOLD,
                    color=ft.Colors.AMBER_900,
                ),
                pending_list_col,
            ],
            spacing=6,
        ),
    )

    def _run_pending_retry(pid: str):
        def _worker():
            try:
                msg = portal_client._retry_pending_photo_job(pid)
                snack_color = ft.Colors.GREEN_700
            except Exception as ex:
                msg = f"❌ 재발행 실패: {ex}"
                snack_color = ft.Colors.RED_700
            try:
                page.snack_bar = ft.SnackBar(content=ft.Text(msg), bgcolor=snack_color)
                page.snack_bar.open = True
                _refresh_dialog_state()
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True).start()

    def _run_pending_discard(pid: str):
        try:
            msg = portal_client._discard_pending_photo_job(pid)
            page.snack_bar = ft.SnackBar(content=ft.Text(msg), bgcolor=ft.Colors.GREY_700)
            page.snack_bar.open = True
        except Exception as ex:
            page.snack_bar = ft.SnackBar(content=ft.Text(f"삭제 오류: {ex}"), bgcolor=ft.Colors.RED_700)
            page.snack_bar.open = True
        _refresh_dialog_state()

    def _refresh_dialog_state():
        pairing_url = portal_client.get_pairing_url()
        pairing_url_field.value = pairing_url
        b64 = portal_client.generate_qr_base64(pairing_url)
        if b64:
            qr_image.src_base64 = b64
            qr_image.visible = True
            qr_placeholder.visible = False
        else:
            qr_image.visible = False
            qr_placeholder.visible = True

        badge_text = status_badge.content
        if not portal_client.is_configured():
            badge_text.value = "🟠 아래 [전용 서버 설정] 입력 필요"
            badge_text.color = ft.Colors.ORANGE_900
            status_badge.bgcolor = ft.Colors.ORANGE_100
        elif portal_client.enabled and portal_client.last_heartbeat_ok:
            badge_text.value = "🟢 모바일 리모컨 연결 활성 (6초 주기)"
            badge_text.color = ft.Colors.GREEN_900
            status_badge.bgcolor = ft.Colors.GREEN_100
        elif portal_client.enabled:
            badge_text.value = "🔵 서버 연결 대기 중..."
            badge_text.color = ft.Colors.BLUE_900
            status_badge.bgcolor = ft.Colors.BLUE_100
        else:
            badge_text.value = "⚪ 원격 제어 꺼짐"
            badge_text.color = ft.Colors.GREY_800
            status_badge.bgcolor = ft.Colors.GREY_200

        pending_jobs = portal_client._list_pending_photo_jobs()
        pending_list_col.controls.clear()
        if pending_jobs:
            pending_box.visible = True
            for job in pending_jobs[:5]:
                pid = job["pending_id"]
                plats = ", ".join(PLATFORM_LABELS.get(p, p) for p in job.get("remaining_platforms") or [])
                memo_txt = (job.get("memo") or "메모 없음")[:28]
                cnt = job.get("photo_count", 0)
                pending_list_col.controls.append(
                    ft.Container(
                        bgcolor=ft.Colors.WHITE,
                        border=ft.border.all(1, ft.Colors.AMBER_200),
                        border_radius=8,
                        padding=8,
                        content=ft.Column(
                            [
                                ft.Text(f"📷 {cnt}장 · 남은 플랫폼: {plats}", size=11, weight=ft.FontWeight.BOLD),
                                ft.Text(f"메모: {memo_txt}", size=11, color=ft.Colors.GREY_700),
                                ft.Row(
                                    [
                                        ft.ElevatedButton(
                                            "🔄 지금 재발행",
                                            bgcolor=ft.Colors.TEAL_700,
                                            color=ft.Colors.WHITE,
                                            height=30,
                                            on_click=lambda _, jid=pid: _run_pending_retry(jid),
                                        ),
                                        ft.OutlinedButton(
                                            "🗑️ 삭제",
                                            height=30,
                                            on_click=lambda _, jid=pid: _run_pending_discard(jid),
                                        ),
                                    ],
                                    spacing=6,
                                ),
                            ],
                            spacing=4,
                        ),
                    )
                )
        else:
            pending_box.visible = False

        q_info = portal_client.get_monthly_photo_quota()
        quota_summary_txt.value = (
            f"📊 이번 달 포털 사진: {q_info['used']:,} / {q_info['limit']:,}장 사용 "
            f"(남은 한도 {q_info['remaining']:,}장 · {q_info['mb_used']}MB)"
        )

        try:
            page.update()
        except Exception:
            pass

    def _on_toggle_change(e):
        portal_client.set_enabled(bool(e.control.value))
        _refresh_dialog_state()

    def _on_copy_url(_):
        try:
            page.set_clipboard(portal_client.get_pairing_url())
            page.snack_bar = ft.SnackBar(
                content=ft.Text("📋 스마트폰 포털 주소를 복사했습니다!"),
                bgcolor=ft.Colors.TEAL_700,
            )
            page.snack_bar.open = True
            page.update()
        except Exception:
            pass

    def _on_regen_qr(_):
        portal_client.regenerate_token()
        _refresh_dialog_state()
        page.snack_bar = ft.SnackBar(
            content=ft.Text("🔄 새 QR 토큰을 발급했습니다. 기존 폰 연결은 자동 해제됩니다."),
            bgcolor=ft.Colors.BLUE_700,
        )
        page.snack_bar.open = True
        page.update()

    def _on_save_server(_):
        portal_client.update_server_settings(supa_url_field.value, supa_key_field.value)
        portal_client.update_monthly_photo_limit(quota_limit_field.value)
        if portal_client.is_configured() and portal_client.enabled:
            portal_client.stop()
            portal_client.start()
        _refresh_dialog_state()
        page.snack_bar = ft.SnackBar(
            content=ft.Text("✅ 모바일 포털 전용 서버 설정을 저장하고 연결을 시작했습니다!"),
            bgcolor=ft.Colors.GREEN_700,
        )
        page.snack_bar.open = True
        page.update()

    def _close_dlg(_):
        dlg.open = False
        page.update()

    enable_switch = ft.Switch(
        label="스마트폰 원격 수신 켜기",
        value=portal_client.enabled,
        on_change=_on_toggle_change,
    )

    advanced_panel = ft.ExpansionTile(
        title=ft.Text("⚙️ 고급: 전용 서버 설정 (체육관 관리 DB와 분리)", size=12, weight=ft.FontWeight.W_600),
        initially_expanded=not portal_client.is_configured(),
        controls=[
            ft.Column(
                [
                    supa_url_field,
                    supa_key_field,
                    quota_limit_field,
                    ft.ElevatedButton(
                        "저장 및 즉시 연결",
                        icon=ft.Icons.CLOUD_DONE,
                        bgcolor=ft.Colors.TEAL_700,
                        color=ft.Colors.WHITE,
                        on_click=_on_save_server,
                    ),
                ],
                spacing=8,
            )
        ],
    )

    _refresh_dialog_state()

    dlg = ft.AlertDialog(
        modal=True,
        title=ft.Row(
            [
                ft.Text("📱 스마트폰 모바일 포털 연결", size=17, weight=ft.FontWeight.BOLD),
                status_badge,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            wrap=True,
        ),
        content=ft.Container(
            width=430,
            content=ft.Column(
                [
                    enable_switch,
                    quota_summary_txt,
                    ft.Text(
                        "1. 휴대폰 기본 카메라로 아래 QR 코드를 스캔하세요.\n"
                        "2. 열린 화면에서 '홈 화면에 추가'를 누르면 앱처럼 바로 실행됩니다.\n"
                        "3. 밖에서도 스케줄 시작·중지 및 현장 사진 10~50장 즉석 발행 가능!",
                        size=12,
                        color=ft.Colors.GREY_800,
                    ),
                    ft.Container(
                        content=ft.Column(
                            [qr_image, qr_placeholder],
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        alignment=ft.alignment.center,
                        padding=10,
                        bgcolor=ft.Colors.WHITE,
                        border=ft.border.all(1, ft.Colors.GREY_300),
                        border_radius=12,
                    ),
                    ft.Row(
                        [
                            pairing_url_field,
                            ft.IconButton(
                                icon=ft.Icons.COPY,
                                tooltip="주소 복사",
                                on_click=_on_copy_url,
                            ),
                        ],
                        spacing=4,
                    ),
                    ft.OutlinedButton(
                        "🔄 QR 재발급 (보안 초기화)",
                        on_click=_on_regen_qr,
                    ),
                    pending_box,
                    advanced_panel,
                ],
                spacing=10,
                tight=True,
                scroll=ft.ScrollMode.AUTO,
            ),
        ),
        actions=[
            ft.TextButton("닫기", on_click=_close_dlg),
        ],
    )

    page.overlay.append(dlg)
    dlg.open = True
    page.update()
