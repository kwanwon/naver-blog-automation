# -*- coding: utf-8 -*-
"""Settings ZIP backup/restore, cross-PC OBF re-encryption, and 1PC serial-bound cloud sync."""

import base64
import hashlib
import io
import json
import os
import platform
import posixpath
import socket
import subprocess
import sys
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import flet as ft
import requests

from utils.path_utils import get_config_dir, get_data_dir
from utils.security_utils import deobfuscate_dict_fields, get_machine_id, obfuscate_dict_fields

PORTABLE_CONFIG_FILES = (
    "user_settings.txt",
    "ai_settings.txt",
    "app_settings.json",
    "custom_prompts.txt",
    "marketing_persona.json",
    "programs.json",
    "rules_blog.txt",
    "rules_band.txt",
    "rules_band_detection.txt",
    "rules_cafe.txt",
    "rules_common.txt",
    "rules_social.txt",
    "smart_folder_rules.json",
    "smart_scheduler.json",
    "timer_settings.json",
    "image_positions.json",
)

PORTABLE_CONFIG_DIRS = ("training_planner",)

EXCLUDED_CONFIG_NAMES = {
    ".machine_id",
    "device_info.json",
    "serial_config.json",
    "portal_config.json",
    "portal_quota.json",
    "naver_cookies.json",
    "usage_stats.json",
    "model_usage_logs.json",
    "weather_cache.json",
    "news_cache.json",
    "visited_posts.json",
    "__pycache__",
}

OBF_JSON_FILES = {"user_settings.txt", "ai_settings.txt", "app_settings.json"}

SENSITIVE_KEY_HINTS = (
    "api_key",
    "gemini_api_key",
    "openai_api_key",
    "claude_api_key",
    "naver_client_secret",
    "secret",
    "password",
)

_SYNC_SALT = b"lion-blog-config-sync-v1"
_MAX_FILE_BYTES = 10 * 1024 * 1024
_MAX_TOTAL_BYTES = 25 * 1024 * 1024


def _is_sensitive_key(key_name: str) -> bool:
    low = str(key_name or "").lower()
    return any(hint in low for hint in SENSITIVE_KEY_HINTS)


def derive_serial_fernet_key(serial_number: str) -> bytes:
    """Derive a deterministic Fernet key from a normalized serial number."""
    norm = str(serial_number or "").strip().upper()
    if len(norm) < 4:
        raise ValueError("유효한 시리얼 번호가 필요합니다.")
    raw = hashlib.pbkdf2_hmac("sha256", norm.encode("utf-8"), _SYNC_SALT, 120000, dklen=32)
    return base64.urlsafe_b64encode(raw)


def encrypt_for_serial(raw_bytes: bytes, serial_number: str) -> str:
    from cryptography.fernet import Fernet

    token = Fernet(derive_serial_fernet_key(serial_number)).encrypt(raw_bytes)
    return token.decode("ascii")


def decrypt_for_serial(token_str: str, serial_number: str) -> bytes:
    from cryptography.fernet import Fernet

    return Fernet(derive_serial_fernet_key(serial_number)).decrypt(str(token_str or "").encode("ascii"))


def _is_safe_portable_rel(rel_posix: str) -> bool:
    if not rel_posix or rel_posix.startswith("/") or "\\" in rel_posix or ":" in rel_posix:
        return False
    norm = posixpath.normpath(rel_posix)
    if norm in ("", ".", "..") or norm.startswith("../") or "/../" in norm:
        return False
    parts = norm.split("/")
    if any(p in EXCLUDED_CONFIG_NAMES or p.startswith(".") for p in parts):
        return False
    if len(parts) == 1:
        return parts[0] in PORTABLE_CONFIG_FILES
    return parts[0] in PORTABLE_CONFIG_DIRS


class SettingsBackupManager:
    """Manages portable config ZIP export/import and 1PC serial-bound Supabase cloud backup."""

    def __init__(self, app=None, config_dir: Optional[str] = None, data_dir: Optional[str] = None):
        self.app = app
        self.config_dir = config_dir or get_config_dir()
        self.data_dir = data_dir or get_data_dir()

    def get_device_fingerprint(self) -> Tuple[str, str]:
        machine_id = str(get_machine_id() or "").strip()
        os_name = platform.system()
        digest = hashlib.sha256(f"{machine_id}|{os_name}".encode("utf-8", "ignore")).hexdigest()[:32]
        try:
            host = socket.gethostname() or "PC"
        except Exception:
            host = "PC"
        return digest, f"{host} ({os_name})"

    def _get_serial_number(self) -> str:
        try:
            if self.app and getattr(self.app, "serial_auth", None):
                cfg = self.app.serial_auth.load_config() or {}
                serial = str(cfg.get("serial_number", "") or "").strip()
                if serial:
                    return serial
        except Exception:
            pass
        return ""

    def _get_cloud_credentials(self) -> Tuple[str, str]:
        portal = getattr(self.app, "mobile_portal", None) if self.app else None
        if portal and getattr(portal, "supabase_url", "") and getattr(portal, "supabase_anon_key", ""):
            return str(portal.supabase_url).rstrip("/"), str(portal.supabase_anon_key)

        from modules.mobile_portal_client import (
            DEFAULT_PORTAL_SUPABASE_ANON_KEY,
            DEFAULT_PORTAL_SUPABASE_URL,
        )

        p_cfg = os.path.join(self.config_dir, "portal_config.json")
        if os.path.isfile(p_cfg):
            try:
                with open(p_cfg, "r", encoding="utf-8") as f:
                    raw = deobfuscate_dict_fields(json.load(f))
                u = str(raw.get("supabase_url", "") or "").strip().rstrip("/")
                k = str(raw.get("supabase_anon_key", "") or "").strip()
                if u and k:
                    return u, k
            except Exception:
                pass
        return DEFAULT_PORTAL_SUPABASE_URL.rstrip("/"), DEFAULT_PORTAL_SUPABASE_ANON_KEY

    def _read_app_version(self) -> str:
        try:
            base_dir = getattr(self.app, "base_dir", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            ver_path = os.path.join(base_dir, "version.json")
            if os.path.isfile(ver_path):
                with open(ver_path, "r", encoding="utf-8") as f:
                    return str(json.load(f).get("version", ""))
        except Exception:
            pass
        return ""

    def _collect_portable_files(self) -> List[Tuple[str, str]]:
        """Return list of (abs_path, rel_posix_under_config)."""
        collected: List[Tuple[str, str]] = []
        if not os.path.isdir(self.config_dir):
            return collected

        for fname in PORTABLE_CONFIG_FILES:
            full = os.path.join(self.config_dir, fname)
            if os.path.isfile(full):
                collected.append((full, fname))

        for dname in PORTABLE_CONFIG_DIRS:
            dir_root = os.path.join(self.config_dir, dname)
            if not os.path.isdir(dir_root):
                continue
            for root, dirnames, files in os.walk(dir_root):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in EXCLUDED_CONFIG_NAMES)
                for fn in sorted(files):
                    if fn.startswith(".") or fn in EXCLUDED_CONFIG_NAMES:
                        continue
                    abs_f = os.path.join(root, fn)
                    rel = os.path.relpath(abs_f, self.config_dir).replace(os.sep, "/")
                    if _is_safe_portable_rel(rel):
                        collected.append((abs_f, rel))
        return collected

    def export_bundle_bytes(self, include_api_keys: bool = True) -> Tuple[bytes, List[str]]:
        """Serialize portable config files into a ZIP byte buffer with OBF fields decoded for portability."""
        collected = self._collect_portable_files()
        obf_keys_map: Dict[str, List[str]] = {}
        exported_rels: List[str] = []

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for abs_path, rel_posix in collected:
                if rel_posix in OBF_JSON_FILES:
                    try:
                        with open(abs_path, "r", encoding="utf-8") as f:
                            raw_obj = json.load(f)
                        if isinstance(raw_obj, dict):
                            obf_keys = [
                                k for k, v in raw_obj.items()
                                if (isinstance(v, str) and v.startswith("OBF:")) or _is_sensitive_key(k)
                            ]
                            decoded = deobfuscate_dict_fields(raw_obj)
                            if not include_api_keys:
                                for k in list(decoded.keys()):
                                    if _is_sensitive_key(k) or k in obf_keys:
                                        decoded[k] = ""
                            if obf_keys:
                                obf_keys_map[rel_posix] = obf_keys
                            payload_bytes = json.dumps(decoded, ensure_ascii=False, indent=2).encode("utf-8")
                            zf.writestr(f"config/{rel_posix}", payload_bytes)
                            exported_rels.append(f"config/{rel_posix}")
                            continue
                    except Exception:
                        pass

                with open(abs_path, "rb") as f:
                    zf.writestr(f"config/{rel_posix}", f.read())
                exported_rels.append(f"config/{rel_posix}")

            manifest = {
                "schema_version": 1,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "source_os": platform.system(),
                "app_version": self._read_app_version(),
                "files": exported_rels,
                "obfuscated_keys": obf_keys_map,
            }
            zf.writestr("backup_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

        return buf.getvalue(), exported_rels

    def export_zip(self, dest_path: Optional[str] = None, include_api_keys: bool = True) -> Tuple[str, int]:
        zip_bytes, files = self.export_bundle_bytes(include_api_keys=include_api_keys)
        if not dest_path:
            desktop = os.path.join(os.path.expanduser("~"), "Desktop")
            target_dir = desktop if os.path.isdir(desktop) else os.path.join(self.data_dir, "backups")
            os.makedirs(target_dir, exist_ok=True)
            dest_path = os.path.join(target_dir, f"LionBlog_Backup_{time.strftime('%Y%m%d_%H%M')}.zip")
        else:
            os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)

        tmp_path = f"{dest_path}.tmp"
        with open(tmp_path, "wb") as f:
            f.write(zip_bytes)
        os.replace(tmp_path, dest_path)
        print(f"[Step 2] [SettingsBackup] ZIP 백업 저장 완료: {dest_path} ({len(files)}개 파일) (상태: 성공)")
        return dest_path, len(files)

    def _normalize_restored_json(self, fname: str, data: Dict[str, Any], obf_keys: List[str]) -> Dict[str, Any]:
        out = dict(data)
        if fname in ("app_settings.json", "user_settings.txt"):
            for folder_key in ("blog_manual_folder", "cafe_manual_folder"):
                val = out.get(folder_key)
                if isinstance(val, str) and val.strip() and not os.path.isdir(val.strip()):
                    fallback_dir = os.path.join(self.data_dir, "블로그_카페_수동이미지")
                    os.makedirs(fallback_dir, exist_ok=True)
                    out[folder_key] = fallback_dir

        keys_to_obf = [
            k for k in set(list(obf_keys or []) + [k for k in out.keys() if _is_sensitive_key(k)])
            if isinstance(out.get(k), str) and out[k].strip() and not out[k].startswith("OBF:")
        ]
        if keys_to_obf:
            out = obfuscate_dict_fields(out, keys_to_obf)
        return out

    def import_bundle_bytes(self, zip_bytes: bytes, create_rollback: bool = True) -> Dict[str, Any]:
        """Validate ZIP entries, back up existing config, and restore files with target-PC OBF re-encryption."""
        os.makedirs(self.config_dir, exist_ok=True)

        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            infos = zf.infolist()
            total_size = 0
            entries: List[Tuple[zipfile.ZipInfo, str]] = []
            manifest: Dict[str, Any] = {}

            for info in infos:
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ":" in name or ".." in name.split("/"):
                    raise ValueError(f"안전하지 않은 백업 경로가 감지되었습니다: {info.filename}")
                if info.file_size > _MAX_FILE_BYTES:
                    raise ValueError(f"백업 파일 크기가 허용 한도를 초과했습니다: {info.filename}")
                total_size += info.file_size
                if total_size > _MAX_TOTAL_BYTES:
                    raise ValueError("전체 백업 압축 해제 크기가 허용 한도를 초과했습니다.")

                if name == "backup_manifest.json":
                    manifest = json.loads(zf.read(info).decode("utf-8"))
                    continue

                if not name.startswith("config/"):
                    raise ValueError(f"허용되지 않은 백업 경로입니다: {info.filename}")
                rel = name[len("config/"):]
                if not _is_safe_portable_rel(rel):
                    raise ValueError(f"복원 대상이 아닌 경로가 포함되어 있습니다: {info.filename}")
                entries.append((info, rel))

            if not entries:
                raise ValueError("복원할 유효한 설정 파일이 백업에 없습니다.")

            rollback_path = ""
            if create_rollback and self._collect_portable_files():
                rb_dir = os.path.join(self.data_dir, "backups")
                os.makedirs(rb_dir, exist_ok=True)
                rollback_path = os.path.join(rb_dir, f"auto_rollback_{time.strftime('%Y%m%d_%H%M%S')}.zip")
                self.export_zip(dest_path=rollback_path, include_api_keys=True)

            obf_map = manifest.get("obfuscated_keys") if isinstance(manifest, dict) else {}
            if not isinstance(obf_map, dict):
                obf_map = {}

            restored: List[str] = []
            for info, rel in entries:
                raw_bytes = zf.read(info)
                dest = os.path.abspath(os.path.join(self.config_dir, rel.replace("/", os.sep)))
                cfg_root = os.path.abspath(self.config_dir)
                if not dest.startswith(cfg_root + os.sep):
                    raise ValueError(f"경로 탈출이 차단되었습니다: {rel}")

                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if rel in OBF_JSON_FILES:
                    try:
                        parsed = json.loads(raw_bytes.decode("utf-8"))
                        if isinstance(parsed, dict):
                            normalized = self._normalize_restored_json(rel, parsed, obf_map.get(rel) or [])
                            raw_bytes = json.dumps(normalized, ensure_ascii=False, indent=2).encode("utf-8")
                    except Exception:
                        pass

                tmp_dest = f"{dest}.tmp"
                with open(tmp_dest, "wb") as f:
                    f.write(raw_bytes)
                os.replace(tmp_dest, dest)
                restored.append(rel)

        print(f"[Step 3] [SettingsBackup] 설정 {len(restored)}개 파일 복원 완료 (상태: 성공)")
        return {
            "restored_files": restored,
            "restored_count": len(restored),
            "rollback_path": rollback_path,
        }

    def import_zip(self, zip_path: str, create_rollback: bool = True) -> Dict[str, Any]:
        if not zip_path or not os.path.isfile(zip_path):
            raise FileNotFoundError("선택한 백업 ZIP 파일을 찾을 수 없습니다.")
        with open(zip_path, "rb") as f:
            data = f.read()
        return self.import_bundle_bytes(data, create_rollback=create_rollback)

    def _call_cloud_rpc(self, fn_name: str, payload: Dict[str, Any], timeout: int = 15) -> Dict[str, Any]:
        supa_url, supa_key = self._get_cloud_credentials()
        if not supa_url or not supa_key:
            return {"ok": False, "error": "not_configured"}
        headers: Dict[str, str] = {"apikey": supa_key, "Content-Type": "application/json"}
        if supa_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {supa_key}"
        try:
            resp = requests.post(
                f"{supa_url}/rest/v1/rpc/{fn_name}",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            if resp.status_code == 404:
                return {"ok": False, "error": "cloud_schema_not_installed"}
            if resp.status_code >= 400:
                body_txt = resp.text[:300]
                if "PGRST202" in body_txt or "Could not find the function" in body_txt:
                    return {"ok": False, "error": "cloud_schema_not_installed"}
                return {"ok": False, "error": f"http_{resp.status_code}: {body_txt}"}
            return resp.json() if resp.content else {"ok": True}
        except Exception as ex:
            return {"ok": False, "error": f"network_error: {ex}"}

    def get_binding_status(self, serial_number: Optional[str] = None) -> Dict[str, Any]:
        serial = str(serial_number or self._get_serial_number() or "").strip()
        if not serial:
            return {"ok": False, "error": "no_serial"}
        device_id, _ = self.get_device_fingerprint()
        return self._call_cloud_rpc(
            "serial_get_binding_status",
            {"p_serial": serial, "p_device_id": device_id},
        )

    def claim_or_verify_device(
        self, serial_number: Optional[str] = None, force_transfer: bool = False
    ) -> Dict[str, Any]:
        serial = str(serial_number or self._get_serial_number() or "").strip()
        if not serial:
            return {"ok": False, "error": "no_serial"}
        device_id, device_label = self.get_device_fingerprint()
        return self._call_cloud_rpc(
            "serial_claim_or_verify_device",
            {
                "p_serial": serial,
                "p_device_id": device_id,
                "p_device_label": device_label,
                "p_force_transfer": bool(force_transfer),
            },
        )

    def upload_cloud_backup(
        self, serial_number: Optional[str] = None, include_api_keys: bool = True
    ) -> Dict[str, Any]:
        serial = str(serial_number or self._get_serial_number() or "").strip()
        if not serial:
            return {"ok": False, "error": "no_serial"}

        claim_res = self.claim_or_verify_device(serial, force_transfer=False)
        if not claim_res.get("ok"):
            return claim_res

        raw_zip, files = self.export_bundle_bytes(include_api_keys=include_api_keys)
        encrypted_b64 = encrypt_for_serial(raw_zip, serial)
        device_id, _ = self.get_device_fingerprint()
        up_res = self._call_cloud_rpc(
            "serial_upload_config_backup",
            {
                "p_serial": serial,
                "p_device_id": device_id,
                "p_encrypted_b64": encrypted_b64,
                "p_app_version": self._read_app_version(),
            },
            timeout=25,
        )
        if up_res.get("ok"):
            up_res["file_count"] = len(files)
        return up_res

    def restore_cloud_backup(
        self, serial_number: Optional[str] = None, force_transfer: bool = False
    ) -> Dict[str, Any]:
        serial = str(serial_number or self._get_serial_number() or "").strip()
        if not serial:
            return {"ok": False, "error": "no_serial"}

        claim_res = self.claim_or_verify_device(serial, force_transfer=force_transfer)
        if not claim_res.get("ok"):
            return claim_res

        device_id, _ = self.get_device_fingerprint()
        dl_res = self._call_cloud_rpc(
            "serial_download_config_backup",
            {"p_serial": serial, "p_device_id": device_id},
            timeout=25,
        )
        if not dl_res.get("ok"):
            return dl_res

        enc = dl_res.get("encrypted_b64") or ""
        if not enc:
            return {"ok": False, "error": "no_backup"}

        try:
            raw_zip = decrypt_for_serial(enc, serial)
            restored = self.import_bundle_bytes(raw_zip, create_rollback=True)
        except Exception as ex:
            return {"ok": False, "error": f"decrypt_or_restore_failed: {ex}"}

        return {
            "ok": True,
            "transferred": bool(claim_res.get("transferred", False)),
            "transfers_used": claim_res.get("transfers_used", 0),
            "max_monthly_transfers": claim_res.get("max_monthly_transfers", 3),
            **restored,
        }


def build_settings_backup_dialog(page: ft.Page, app, manager: SettingsBackupManager) -> None:
    """Open unified Settings Backup/Restore (ZIP + 1PC Serial Cloud Sync) dialog."""
    include_keys_cb = ft.Checkbox(
        label="AI·네이버 API 키 함께 백업 (새 PC 자동 재암호화)",
        value=True,
    )
    cloud_status_badge = ft.Container(
        content=ft.Text("상태 확인 중...", size=11, weight=ft.FontWeight.BOLD),
        padding=ft.padding.symmetric(horizontal=10, vertical=4),
        border_radius=12,
        bgcolor=ft.Colors.GREY_200,
    )
    cloud_info_txt = ft.Text("", size=12, color=ft.Colors.GREY_800)
    confirm_transfer_box = ft.Container(visible=False)

    def _snack(msg: str, color: str = ft.Colors.TEAL_700):
        try:
            page.snack_bar = ft.SnackBar(content=ft.Text(msg), bgcolor=color)
            page.snack_bar.open = True
            page.update()
        except Exception:
            pass

    def _reload_after_restore(summary: Dict[str, Any]):
        try:
            if hasattr(app, "load_settings"):
                app.settings = app.load_settings()
            if getattr(app, "_refresh_readiness_bar", None):
                app._refresh_readiness_bar()
        except Exception:
            pass
        cnt = summary.get("restored_count", 0)
        _snack(
            f"✅ 설정 {cnt}개 복원 완료! 모든 탭에 완전히 적용하려면 앱을 한 번 재시작해 주세요.",
            ft.Colors.GREEN_700,
        )

    def _refresh_cloud_status():
        serial = manager._get_serial_number()
        badge_txt = cloud_status_badge.content
        if not serial:
            badge_txt.value = "⚪ 시리얼 미인증"
            badge_txt.color = ft.Colors.GREY_800
            cloud_status_badge.bgcolor = ft.Colors.GREY_200
            cloud_info_txt.value = "시리얼 인증 완료 후 클라우드 기기 이전 및 백업을 사용할 수 있습니다."
            try:
                page.update()
            except Exception:
                pass
            return

        def _worker():
            res = manager.get_binding_status(serial)
            err = str(res.get("error") or "")
            if err == "cloud_schema_not_installed":
                badge_txt.value = "🟠 클라우드 SQL 미적용"
                badge_txt.color = ft.Colors.ORANGE_900
                cloud_status_badge.bgcolor = ft.Colors.ORANGE_100
                cloud_info_txt.value = (
                    "Supabase SQL Editor에서 docs/portal/supabase_cloud_sync_migration.sql을 1회 실행하면 "
                    "클라우드 이전이 활성화됩니다. (ZIP 백업/복원은 지금 바로 사용 가능)"
                )
            elif not res.get("ok"):
                badge_txt.value = "⚪ 서버 확인 불가"
                badge_txt.color = ft.Colors.GREY_800
                cloud_status_badge.bgcolor = ft.Colors.GREY_200
                cloud_info_txt.value = f"시리얼: {serial}\n네트워크 상태를 확인해 주세요."
            else:
                bound = bool(res.get("bound"))
                is_cur = bool(res.get("is_current_device"))
                used = int(res.get("transfers_used", 0) or 0)
                max_t = int(res.get("max_monthly_transfers", 3) or 3)
                remain = max(0, max_t - used)
                label = str(res.get("device_label") or "-")
                b_at = str(res.get("backup_updated_at") or "-")[:19].replace("T", " ")
                has_bak = bool(res.get("has_backup"))
                if not bound or is_cur:
                    badge_txt.value = "🟢 현재 PC 활성"
                    badge_txt.color = ft.Colors.GREEN_900
                    cloud_status_badge.bgcolor = ft.Colors.GREEN_100
                else:
                    badge_txt.value = "⚠️ 다른 PC에 등록됨"
                    badge_txt.color = ft.Colors.ORANGE_900
                    cloud_status_badge.bgcolor = ft.Colors.ORANGE_100
                cloud_info_txt.value = (
                    f"시리얼: {serial}\n"
                    f"등록된 PC: {label}\n"
                    f"이번 달 기기 이전 잔여: {remain} / {max_t}회 · 클라우드 백업: {'있음 (' + b_at + ')' if has_bak else '없음'}"
                )
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_export_zip(_):
        try:
            out_path, count = manager.export_zip(include_api_keys=bool(include_keys_cb.value))
            _snack(f"📦 ZIP 백업 완료 ({count}개 파일): {out_path}", ft.Colors.GREEN_700)
            try:
                from modules.onboarding_helper import open_folder_in_explorer
                open_folder_in_explorer(os.path.dirname(out_path))
            except Exception:
                pass
        except Exception as ex:
            _snack(f"❌ ZIP 내보내기 오류: {ex}", ft.Colors.RED_700)

    def _handle_selected_zip(zip_path: str):
        try:
            res = manager.import_zip(zip_path, create_rollback=True)
            _reload_after_restore(res)
        except Exception as ex:
            _snack(f"❌ ZIP 복원 오류: {ex}", ft.Colors.RED_700)

    def _on_import_zip(_):
        if sys.platform == "darwin":
            def _mac_pick():
                try:
                    script = 'POSIX path of (choose file with prompt "복원할 설정 백업 ZIP 파일을 선택하세요" of type {"zip"})'
                    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=60)
                    if proc.returncode == 0 and proc.stdout.strip():
                        _handle_selected_zip(proc.stdout.strip())
                except Exception as ex:
                    _snack(f"❌ 파일 선택 오류: {ex}", ft.Colors.RED_700)
            threading.Thread(target=_mac_pick, daemon=True).start()
            return

        picker = ft.FilePicker(
            on_result=lambda ev: _handle_selected_zip(ev.files[0].path) if (ev.files and ev.files[0].path) else None
        )
        page.overlay.append(picker)
        page.update()
        picker.pick_files(
            dialog_title="복원할 설정 백업 ZIP 선택",
            allow_multiple=False,
            allowed_extensions=["zip"],
        )

    def _on_cloud_upload(_):
        serial = manager._get_serial_number()
        if not serial:
            _snack("시리얼 인증이 먼저 필요합니다.", ft.Colors.ORANGE_700)
            return

        def _worker():
            res = manager.upload_cloud_backup(serial, include_api_keys=bool(include_keys_cb.value))
            if res.get("ok"):
                _snack(f"☁️ 클라우드 백업 완료! ({res.get('file_count', 0)}개 파일 암호화 저장)", ft.Colors.GREEN_700)
                _refresh_cloud_status()
            elif res.get("error") == "device_mismatch":
                _snack("⚠️ 다른 PC에 등록된 시리얼입니다. 먼저 [클라우드 불러오기 / 기기 이전]을 진행해 주세요.", ft.Colors.ORANGE_800)
            else:
                _snack(f"❌ 클라우드 백업 실패: {res.get('error')}", ft.Colors.RED_700)

        threading.Thread(target=_worker, daemon=True).start()

    def _execute_cloud_restore(force_transfer: bool):
        confirm_transfer_box.visible = False
        serial = manager._get_serial_number()
        if not serial:
            _snack("시리얼 인증이 먼저 필요합니다.", ft.Colors.ORANGE_700)
            return

        def _worker():
            res = manager.restore_cloud_backup(serial, force_transfer=force_transfer)
            err = str(res.get("error") or "")
            if res.get("ok"):
                _reload_after_restore(res)
                _refresh_cloud_status()
            elif err == "device_mismatch":
                other_lbl = str(res.get("active_device_label") or "기존 PC")
                used = int(res.get("transfers_used", 0) or 0)
                max_t = int(res.get("max_monthly_transfers", 3) or 3)
                confirm_transfer_box.content = ft.Column(
                    [
                        ft.Text(
                            f"⚠️ 이 시리얼은 현재 '{other_lbl}'에 등록되어 있습니다.\n"
                            f"이 PC로 이전하면 기존 PC 인증이 자동 해제되고 이번 달 이전 횟수 1회가 차감됩니다. ({used}/{max_t} 사용 중)",
                            size=11,
                            color=ft.Colors.ORANGE_900,
                        ),
                        ft.ElevatedButton(
                            "🔁 기존 PC 해제하고 이 PC로 이전·복원",
                            bgcolor=ft.Colors.ORANGE_700,
                            color=ft.Colors.WHITE,
                            on_click=lambda _: _execute_cloud_restore(True),
                        ),
                    ],
                    spacing=6,
                )
                confirm_transfer_box.visible = True
                try:
                    page.update()
                except Exception:
                    pass
            elif err == "transfer_limit_exceeded":
                _snack("❌ 이번 달 기기 이전 한도(월 3회)를 모두 사용했습니다.", ft.Colors.RED_700)
            elif err == "no_backup":
                _snack("ℹ️ 이 시리얼로 저장된 클라우드 백업이 아직 없습니다.", ft.Colors.ORANGE_700)
            else:
                _snack(f"❌ 클라우드 복원 실패: {err}", ft.Colors.RED_700)

        threading.Thread(target=_worker, daemon=True).start()

    _refresh_cloud_status()

    def _close(_):
        dlg.open = False
        page.update()

    dlg = ft.AlertDialog(
        modal=True,
        title=ft.Text("💾 설정 백업 · 새 PC 이전", size=17, weight=ft.FontWeight.BOLD),
        content=ft.Container(
            width=450,
            content=ft.Column(
                [
                    include_keys_cb,
                    ft.Container(
                        padding=12,
                        border_radius=10,
                        bgcolor=ft.Colors.BLUE_GREY_50,
                        border=ft.border.all(1, ft.Colors.BLUE_GREY_200),
                        content=ft.Column(
                            [
                                ft.Text("📦 1. 오프라인 ZIP 백업 / 복원 (USB·이메일 보관)", size=13, weight=ft.FontWeight.BOLD),
                                ft.Text("도장 정보·프롬프트·폴더 규칙·스케줄을 ZIP 1개로 저장하거나 복원합니다. (복원 전 자동 롤백 보관)", size=11, color=ft.Colors.GREY_700),
                                ft.Row(
                                    [
                                        ft.ElevatedButton("📦 ZIP 내보내기", icon=ft.Icons.ARCHIVE, bgcolor=ft.Colors.TEAL_700, color=ft.Colors.WHITE, on_click=_on_export_zip),
                                        ft.OutlinedButton("📂 ZIP에서 복원", icon=ft.Icons.UNARCHIVE, on_click=_on_import_zip),
                                    ],
                                    spacing=8,
                                    wrap=True,
                                ),
                            ],
                            spacing=8,
                        ),
                    ),
                    ft.Container(
                        padding=12,
                        border_radius=10,
                        bgcolor=ft.Colors.INDIGO_50,
                        border=ft.border.all(1, ft.Colors.INDIGO_200),
                        content=ft.Column(
                            [
                                ft.Row([ft.Text("☁️ 2. 시리얼 클라우드 백업 (1PC 1기기)", size=13, weight=ft.FontWeight.BOLD), cloud_status_badge], alignment=ft.MainAxisAlignment.SPACE_BETWEEN, wrap=True),
                                cloud_info_txt,
                                ft.Row(
                                    [
                                        ft.ElevatedButton("☁️ 클라우드에 저장", icon=ft.Icons.CLOUD_UPLOAD, bgcolor=ft.Colors.INDIGO_700, color=ft.Colors.WHITE, on_click=_on_cloud_upload),
                                        ft.OutlinedButton("⬇️ 클라우드에서 복원", icon=ft.Icons.CLOUD_DOWNLOAD, on_click=lambda _: _execute_cloud_restore(False)),
                                    ],
                                    spacing=8,
                                    wrap=True,
                                ),
                                confirm_transfer_box,
                            ],
                            spacing=8,
                        ),
                    ),
                ],
                spacing=12,
                tight=True,
                scroll=ft.ScrollMode.AUTO,
            ),
        ),
        actions=[ft.TextButton("닫기", on_click=_close)],
    )

    page.overlay.append(dlg)
    dlg.open = True
    page.update()
