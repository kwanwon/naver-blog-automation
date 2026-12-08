# -*- coding: utf-8 -*-
"""PC-side client & QR pairing dialog for the Lion Mobile Web Portal."""

import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
import platform
import secrets
import shutil
import socket
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import flet as ft
import requests

from utils.path_utils import get_config_dir, get_user_settings_path
from utils.security_utils import deobfuscate_dict_fields, obfuscate_dict_fields

PORTAL_WEB_BASE_URL = "https://kwanwon.github.io/naver-blog-automation/portal/"
DEFAULT_PORTAL_SUPABASE_URL = "https://igpafkrlbdrfcjtwdlvd.supabase.co"
DEFAULT_PORTAL_SUPABASE_ANON_KEY = "sb_publishable_MGDXoXZ1QE9jj7fYqu5T4A_0ZhZcBrV"
STORAGE_BUCKET = "portal-temp-photos"
POLL_INTERVAL_SECONDS = 6.0


def _b64url_encode(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


class MobilePortalClient:
    """Manages device pairing token, background command polling, and instant photo cleanup."""

    def __init__(self, app=None, config_path: Optional[str] = None):
        self.app = app
        self.config_path = config_path or os.path.join(get_config_dir(), "portal_config.json")
        self._stop_event = threading.Event()
        self._exec_lock = threading.Lock()
        self._worker_thread: Optional[threading.Thread] = None
        self.last_heartbeat_ok = False
        self.last_error = ""

        self.enabled: bool = True
        self.portal_token: str = ""
        self.supabase_url: str = ""
        self.supabase_anon_key: str = ""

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
            }
            secured = obfuscate_dict_fields(
                payload, ("portal_token", "supabase_url", "supabase_anon_key")
            )
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(secured, f, ensure_ascii=False, indent=2)
        except Exception as ex:
            print(f"[Step 1] [MobilePortal] 설정 저장 오류 (상태: 실패) - {ex}")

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

        next_task_summary = "-"
        try:
            if scheduler and getattr(scheduler, "tasks", None):
                for t in scheduler.tasks:
                    if not getattr(t, "is_completed", False):
                        plat = getattr(t, "platform", "")
                        sched_time = getattr(t, "scheduled_time", "") or "순차"
                        next_task_summary = f"{plat} ({sched_time})"
                        break
        except Exception:
            pass

        return {
            "gym_name": self._read_gym_name(),
            "naver_logged_in": naver_logged_in,
            "scheduler_running": scheduler_running,
            "scheduler_paused": scheduler_paused,
            "today_post_count": self._read_today_post_count(),
            "next_task_summary": next_task_summary,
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
                    "p_result_message": (message or "")[:500],
                },
            )
        except Exception as ex:
            print(f"[Step 3] [MobilePortal] 명령 결과 보고 실패 ({cmd_id}): {ex}")

    def _download_and_purge_photos(self, photo_paths: List[str], temp_dir: str) -> List[str]:
        """Download temporary photos to temp_dir and delete them from Supabase Storage immediately."""
        local_files: List[str] = []
        if not photo_paths:
            return local_files

        headers = self._auth_headers(include_content_type=False)

        try:
            for idx, obj_path in enumerate(photo_paths):
                encoded = "/".join(quote(seg, safe="") for seg in str(obj_path).split("/"))
                download_urls = [
                    f"{self.supabase_url}/storage/v1/object/authenticated/{STORAGE_BUCKET}/{encoded}",
                    f"{self.supabase_url}/storage/v1/object/{STORAGE_BUCKET}/{encoded}",
                ]
                content_bytes = None
                for dl_url in download_urls:
                    resp = requests.get(dl_url, headers=headers, timeout=25)
                    if resp.status_code == 200 and resp.content:
                        content_bytes = resp.content
                        break
                if not content_bytes:
                    raise RuntimeError(f"임시 사진 다운로드 실패: {obj_path}")

                local_name = f"mobile_{idx + 1:03d}.jpg"
                local_path = os.path.join(temp_dir, local_name)
                with open(local_path, "wb") as f:
                    f.write(content_bytes)
                local_files.append(local_path)
        finally:
            self._delete_storage_objects(photo_paths)

        return local_files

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

    def _handle_command(self, cmd: Dict[str, Any]) -> None:
        cmd_id = str(cmd.get("id", ""))
        cmd_type = str(cmd.get("command_type", ""))
        payload = cmd.get("payload") or {}
        print(f"[Step 2] [MobilePortal] 원격 명령 수신: {cmd_type} (ID: {cmd_id}) (상태: 시도)")

        with self._exec_lock:
            try:
                msg = self._dispatch_command(cmd_type, payload)
                self._report_command(cmd_id, "done", msg)
                print(f"[Step 3] [MobilePortal] 원격 명령 완료: {cmd_type} -> {msg} (상태: 성공)")
            except Exception as ex:
                err_msg = f"실행 오류: {ex}"
                self._report_command(cmd_id, "failed", err_msg)
                print(f"[Step 3] [MobilePortal] 원격 명령 실패: {cmd_type} -> {err_msg} (상태: 실패)")

    def _dispatch_command(self, cmd_type: str, payload: Dict[str, Any]) -> str:
        if not self.app:
            raise RuntimeError("PC 앱 인스턴스가 연결되지 않았습니다.")

        if cmd_type == "start_scheduler":
            action = getattr(self.app, "_start_scheduler_action", None)
            if action:
                action()
            elif getattr(self.app, "scheduler", None):
                self.app.scheduler.start()
            return "스케줄러를 시작했습니다."

        if cmd_type == "stop_scheduler":
            action = getattr(self.app, "_stop_scheduler_action", None)
            if action:
                action()
            elif getattr(self.app, "scheduler", None):
                self.app.scheduler.stop()
            return "스케줄러를 중지하고 초기화했습니다."

        if cmd_type == "post_blog_now":
            return self._run_blog_now(topic=str(payload.get("topic", "") or "").strip())

        if cmd_type == "instant_photo_post":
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
            )

        raise ValueError(f"지원하지 않는 명령입니다: {cmd_type}")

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
        if not success:
            raise RuntimeError("블로그 발행에 실패했습니다.")
        return f"블로그 발행 완료: {title[:30]}"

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

    def _run_instant_photo_post(
        self,
        platforms: List[str],
        memo: str,
        photo_paths: List[str],
        reporter_mode: bool = False,
        event_type: str = "",
        event_stage: str = "",
    ) -> str:
        temp_dir = tempfile.mkdtemp(prefix="portal_photos_")
        successes: List[str] = []
        failures: List[str] = []
        ordered_platforms = [p for p in ("blog", "band", "cafe") if p in platforms]
        if not ordered_platforms:
            ordered_platforms = ["blog"]
        target_task_type = "reporter" if reporter_mode else "detection"

        try:
            local_files = self._download_and_purge_photos(photo_paths, temp_dir)
            topic = memo or ("오늘 체육관 행사 현장" if reporter_mode else "오늘 체육관 현장 소식")

            with self._acquire_browser_session():
                for plat in ordered_platforms:
                    try:
                        if plat == "blog":
                            msg = self._run_blog_now(
                                topic=topic,
                                target_folder=temp_dir,
                                is_detection_mode=bool(local_files),
                                task_type=target_task_type,
                                event_type=event_type,
                                event_stage=event_stage,
                            )
                            successes.append(f"블로그 ✅ ({msg})")

                        elif plat == "band":
                            from naver_band_auto import NaverBandAutomation
                            import re
                            band_url = self.app.settings.get("band_url", "")
                            if not band_url:
                                raise RuntimeError("PC 앱에 밴드 URL이 설정되지 않았습니다.")

                            if reporter_mode:
                                band_topic = topic
                                band_platform = "band"
                                band_task_type = "reporter"
                            else:
                                # Everyday field mode: use drive_auto 5-pattern concise flow + enrich with today's sheet curriculum when memo is empty or class-time only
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
                            driver = self.app.get_or_create_driver()
                            ok = NaverBandAutomation(driver).post_to_band(
                                band_url,
                                band_res["content"],
                                image_paths=local_files,
                                reservation_time=None,
                            )
                            if not ok:
                                raise RuntimeError("밴드 발행 실패")
                            successes.append(f"밴드 ✅ ({len(local_files)}장)")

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

                            cafe_upload_files = list(local_files)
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
                            finally:
                                if cafe_img_handler is not None:
                                    try:
                                        cafe_img_handler.cleanup()
                                    except Exception:
                                        pass
                            successes.append(f"카페 ✅ ({len(local_files)}장)")
                    except Exception as plat_err:
                        print(f"[Step 2] [MobilePortal] {plat} 발행 오류 (다음 플랫폼 계속 진행): {plat_err}")
                        failures.append(f"{plat} ❌ ({plat_err})")
                    finally:
                        try:
                            self._cleanup_extra_browser_tabs(getattr(self.app, "browser_driver", None))
                        except Exception:
                            pass

            summary = " / ".join(successes + failures)
            if not successes and failures:
                raise RuntimeError(summary)
            return summary if summary else "처리 완료"
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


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
