# -*- coding: utf-8 -*-
"""Beginner-friendly onboarding wizard, photo box UX, and readiness status bar."""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unicodedata
import webbrowser
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

import flet as ft
import requests

from utils.path_utils import (
    SHARED_BLOG_CAFE_PHOTO_DIR_NAME,
    get_ai_settings_path,
    get_app_settings_path,
    get_config_dir,
    get_user_settings_path,
    resolve_blog_cafe_photo_dir,
)
from utils.security_utils import deobfuscate_dict_fields, obfuscate_dict_fields

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp")
MEDIA_EXTENSIONS = IMAGE_EXTENSIONS + (".mp4", ".mov", ".avi", ".mkv", ".webm")

BUSINESS_PRESETS: Dict[str, Dict[str, str]] = {
    "합기도": {
        "sport_label": "합기도",
        "tags_template": "{region}합기도, {name}, {region}줄넘기, {region}유아체육, {region}어린이운동, {region}방과후, {region}키성장, {region}자세교정, 호신술, 인성교육",
        "topics": "성장, 키성장, 자세교정, 바른자세운동, 낙법안전교육, 호신술기초, 집중력향상, 협응력훈련, 균형감각, 기초체력, 학교폭력예방, 자존감향상, 마음근력, 사회성향상, 유아체육, 스트레칭, 유연성운동, 소아비만예방",
        "first_sentence_template": "운동·교육·성장을 함께 연구하며 실천하는\n{name} 블로그를 찾아주셔서 감사합니다.",
        "slogan_template": "바른 인성과 건강한 체력을 함께 키우는\n{name}",
    },
    "태권도": {
        "sport_label": "태권도",
        "tags_template": "{region}태권도, {name}, {region}유아체육, {region}줄넘기, {region}어린이운동, {region}키성장, {region}인성교육, 품새, 발차기, 학교체육",
        "topics": "키성장운동, 바른자세교정, 태권도품새, 집중력향상, 기초체력, 예절과인성교육, 학교폭력예방, 자존감향상, 균형감각, 유연성운동, 유아체육, 음악줄넘기, 성장판자극, 사회성발달, 소아비만예방",
        "first_sentence_template": "아이들의 바른 인성과 건강한 성장을 함께하는\n{name}입니다.",
        "slogan_template": "자신감과 예의를 먼저 배우는\n{name}",
    },
    "유도/주짓수": {
        "sport_label": "유도/주짓수",
        "tags_template": "{region}주짓수, {region}유도, {name}, {region}호신술, {region}다이어트, {region}체력관리, {region}키즈주짓수, 자기방어, 코어운동, 생활체육",
        "topics": "안전낙법, 자기방어호신술, 전신코어운동, 집중력과멘탈, 기초체력향상, 스트레스해소, 다이어트운동, 유연성과관절보호, 키즈체육, 밸런스훈련, 예절과존중, 부상예방스트레칭, 성인취미운동, 끈기와도전",
        "first_sentence_template": "안전한 기술과 탄탄한 기본기를 나누는\n{name}입니다.",
        "slogan_template": "누구나 안전하게 배우고 성장하는\n{name}",
    },
    "검도/복싱/무술": {
        "sport_label": "검도/복싱/무술",
        "tags_template": "{region}복싱, {region}검도, {name}, {region}다이어트, {region}체력증진, {region}집중력, {region}어린이운동, {region}생활체육, 멘탈관리, 스트레스해소",
        "topics": "집중력향상, 바른자세와호흡, 순발력과민첩성, 전신유산소운동, 스트레스해소, 체중관리다이어트, 예절교육, 기초체력훈련, 어깨와코어강화, 심폐지구력, 자기조절능력, 부상예방준비운동",
        "first_sentence_template": "꾸준한 수련으로 몸과 마음을 단련하는\n{name}입니다.",
        "slogan_template": "집중력과 체력을 한 단계 높이는\n{name}",
    },
    "줄넘기/유아체육": {
        "sport_label": "줄넘기/유아체육",
        "tags_template": "{region}음악줄넘기, {region}유아체육, {name}, {region}키성장, {region}어린이운동, {region}방과후, {region}기초체력, 성장판자극, 협응력, 소아비만예방",
        "topics": "음악줄넘기, 성장판자극점프, 유아신체활동, 협응력과리듬감, 키성장운동, 소아비만관리, 심폐지구력향상, 바른자세습관, 또래사회성놀이, 발목무릎부상예방, 집중력놀이체육, 운동자신감",
        "first_sentence_template": "아이들이 즐겁게 뛰며 건강하게 자라는\n{name}입니다.",
        "slogan_template": "즐거운 움직임으로 성장의 골든타임을 채우는\n{name}",
    },
    "필라테스/헬스/요가": {
        "sport_label": "필라테스/헬스/요가",
        "tags_template": "{region}필라테스, {region}헬스, {name}, {region}체형교정, {region}다이어트, {region}코어운동, {region}재활운동, 거북목교정, 근력운동, 스트레칭",
        "topics": "거북목굽은등교정, 코어근육강화, 직장인스트레칭, 체형밸런스관리, 건강한체지방감량, 허리무릎통증예방, 바른호흡법, 수면질개선운동, 근력유지습관, 하루10분홈트, 라운드숄더관리, 유연성회복",
        "first_sentence_template": "건강한 움직임과 바른 체형을 함께 연구하는\n{name}입니다.",
        "slogan_template": "내 몸에 맞는 건강한 루틴을 만들어가는\n{name}",
    },
    "학원/교육/공부방": {
        "sport_label": "학원/교육/공부방",
        "tags_template": "{region}학원, {region}공부방, {name}, {region}자기주도학습, {region}초등교육, {region}학습습관, {region}집중력, 공부법, 독서습관, 학부모소통",
        "topics": "자기주도학습습관, 공부집중력높이기, 독서와문해력, 시험전멘탈관리, 오답노트활용법, 바른책상자세, 스마트폰시간관리, 수면과기억력, 아이칭찬대화법, 기초개념다지기, 방학학습루틴, 공부자신감",
        "first_sentence_template": "아이들의 배움과 성장을 진심으로 응원하는\n{name}입니다.",
        "slogan_template": "스스로 생각하고 끝까지 해내는 힘을 기르는\n{name}",
    },
    "일반 사업장/기타": {
        "sport_label": "일반 사업장",
        "tags_template": "{region}, {name}, {region}추천, {region}정보, 일상관리, 건강습관, 생활정보, 소통",
        "topics": "계절별건강관리, 일상생활꿀팁, 바른생활습관, 고객소통이야기, 환절기면역관리, 스트레스해소법, 수면과휴식, 가벼운스트레칭, 물마시기습관, 공간정리정돈, 안전생활수칙",
        "first_sentence_template": "정성과 신뢰로 함께하는\n{name} 블로그를 찾아주셔서 감사합니다.",
        "slogan_template": "변함없는 정성으로 보답하는\n{name}",
    },
}


def open_folder_in_explorer(folder_path: str) -> bool:
    """Open a folder in Finder (macOS) or Explorer (Windows)."""
    try:
        os.makedirs(folder_path, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.Popen(["open", folder_path])
        elif sys.platform == "win32":
            os.startfile(folder_path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", folder_path])
        return True
    except Exception as ex:
        print(f"⚠️ 폴더 열기 실패 ({folder_path}): {ex}")
        return False


def pick_image_files_native(title: str = "블로그에 사용할 사진을 선택하세요") -> List[str]:
    """Open a native OS multi-file image picker safely across macOS and Windows."""
    try:
        if sys.platform == "darwin":
            safe_title = title.replace('"', '\\"')
            script = (
                f'set theFiles to choose file with prompt "{safe_title}" '
                'of type {"public.image"} with multiple selections allowed\n'
                'set outPaths to ""\n'
                'repeat with f in theFiles\n'
                'set outPaths to outPaths & (POSIX path of f) & linefeed\n'
                'end repeat\n'
                'return outPaths'
            )
            res = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if res.returncode == 0 and res.stdout:
                return [
                    line.strip()
                    for line in res.stdout.splitlines()
                    if line.strip() and os.path.isfile(line.strip())
                ]
            return []

        if sys.platform == "win32":
            safe_title = title.replace('"', "'")
            ps_cmd = f'''
            [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
            Add-Type -AssemblyName System.Windows.Forms
            $dlg = New-Object System.Windows.Forms.OpenFileDialog
            $dlg.Title = "{safe_title}"
            $dlg.Multiselect = $true
            $dlg.Filter = "Image Files (*.jpg;*.jpeg;*.png;*.webp;*.gif)|*.jpg;*.jpeg;*.png;*.webp;*.gif|All Files (*.*)|*.*"
            $form = New-Object System.Windows.Forms.Form
            $form.TopMost = $true
            if ($dlg.ShowDialog($form) -eq [System.Windows.Forms.DialogResult]::OK) {{
                foreach ($f in $dlg.FileNames) {{
                    Write-Output $f
                }}
            }}
            '''
            run_kwargs = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 180,
                "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            }
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                **run_kwargs,
            )
            if res.returncode == 0 and res.stdout:
                return [
                    line.strip()
                    for line in res.stdout.splitlines()
                    if line.strip() and os.path.isfile(line.strip())
                ]
            return []
    except Exception as ex:
        print(f"⚠️ 네이티브 사진 선택기 오류: {ex}")
    return []


def pick_folder_native(title: str = "폴더를 선택하세요") -> str:
    """Open a native OS folder picker safely across macOS and Windows."""
    try:
        if sys.platform == "darwin":
            safe_title = title.replace('"', '\\"')
            script = f'POSIX path of (choose folder with prompt "{safe_title}")'
            res = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if res.returncode == 0 and res.stdout.strip():
                chosen = res.stdout.strip().rstrip("/") or "/"
                if os.path.isdir(chosen):
                    return chosen
            return ""

        if sys.platform == "win32":
            safe_title = title.replace('"', "'")
            ps_cmd = f'''
            [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
            Add-Type -AssemblyName System.Windows.Forms
            $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
            $dlg.Description = "{safe_title}"
            $form = New-Object System.Windows.Forms.Form
            $form.TopMost = $true
            if ($dlg.ShowDialog($form) -eq [System.Windows.Forms.DialogResult]::OK) {{
                Write-Output $dlg.SelectedPath
            }}
            '''
            run_kwargs = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 180,
                "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            }
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                **run_kwargs,
            )
            if res.returncode == 0 and res.stdout.strip():
                chosen = res.stdout.strip()
                if os.path.isdir(chosen):
                    return chosen
            return ""
    except Exception as ex:
        print(f"⚠️ 네이티브 폴더 선택기 오류: {ex}")
    return ""


def _count_media_in_dir(dir_path: str) -> int:
    try:
        return sum(
            1
            for fname in os.listdir(dir_path)
            if not fname.startswith(".") and fname.lower().endswith(MEDIA_EXTENSIONS)
        )
    except Exception:
        return 0


def _get_platform_photo_summary(
    user_data_dir: str,
    root_folder_name: str,
    default_folder_name: str,
    default_display_label: str,
    resolved_root_dir: Optional[str] = None,
) -> dict:
    """Scan a platform photo folder (자동포스팅용블로그-카페사진폴더) and return counts + breakdown."""
    photo_root_dir = resolved_root_dir or os.path.join(user_data_dir, root_folder_name)
    default_dir = os.path.join(photo_root_dir, default_folder_name)
    os.makedirs(default_dir, exist_ok=True)

    folders_list: List[dict] = []
    total_count = 0

    root_cnt = _count_media_in_dir(photo_root_dir)
    if root_cnt > 0:
        total_count += root_cnt

    try:
        entries = os.listdir(photo_root_dir)
    except Exception:
        entries = []

    other_folders: List[dict] = []
    default_entry: Optional[dict] = None

    for item in entries:
        if item.startswith("."):
            continue
        full_path = os.path.join(photo_root_dir, item)
        if not os.path.isdir(full_path):
            continue
        cnt = _count_media_in_dir(full_path)
        total_count += cnt
        norm_name = unicodedata.normalize("NFC", item)
        if norm_name == default_folder_name:
            default_entry = {
                "name": default_display_label,
                "raw_name": item,
                "path": full_path,
                "count": cnt,
            }
        else:
            other_folders.append(
                {
                    "name": norm_name,
                    "raw_name": item,
                    "path": full_path,
                    "count": cnt,
                }
            )

    if default_entry is None:
        default_entry = {
            "name": default_display_label,
            "raw_name": default_folder_name,
            "path": default_dir,
            "count": _count_media_in_dir(default_dir),
        }

    other_folders.sort(key=lambda x: x["name"])
    folders_list = [default_entry] + other_folders

    return {
        "root_dir": photo_root_dir,
        "default_dir": default_dir,
        "total_photos": total_count,
        "folder_count": len(folders_list),
        "folders": folders_list,
    }


def get_blog_photo_summary(user_data_dir: str) -> dict:
    """Scan unified Blog+Cafe photo root and return total counts + per-folder breakdown."""
    shared_root = resolve_blog_cafe_photo_dir(user_data_dir, create=True)
    return _get_platform_photo_summary(
        user_data_dir=user_data_dir,
        root_folder_name=os.path.basename(shared_root) or SHARED_BLOG_CAFE_PHOTO_DIR_NAME,
        default_folder_name="default_images_1",
        default_display_label="기본 사진함 (default_images_1)",
        resolved_root_dir=shared_root,
    )


def get_cafe_photo_summary(user_data_dir: str) -> dict:
    """Scan unified Blog+Cafe photo root for Cafe tab and return counts + breakdown."""
    shared_root = resolve_blog_cafe_photo_dir(user_data_dir, create=True)
    return _get_platform_photo_summary(
        user_data_dir=user_data_dir,
        root_folder_name=os.path.basename(shared_root) or SHARED_BLOG_CAFE_PHOTO_DIR_NAME,
        default_folder_name="default_images_1",
        default_display_label="기본 사진함 (default_images_1)",
        resolved_root_dir=shared_root,
    )


def import_photos_to_folder(file_paths: List[str], dest_folder: str) -> int:
    """Copy selected photo files into dest_folder without overwriting existing files."""
    if not file_paths:
        return 0
    os.makedirs(dest_folder, exist_ok=True)
    copied = 0
    for src in file_paths:
        if not src or not os.path.isfile(src):
            continue
        base_name = os.path.basename(src)
        stem, ext = os.path.splitext(base_name)
        dest_path = os.path.join(dest_folder, base_name)
        counter = 1
        while os.path.exists(dest_path):
            dest_path = os.path.join(dest_folder, f"{stem}_{counter}{ext}")
            counter += 1
        try:
            shutil.copy2(src, dest_path)
            copied += 1
        except Exception as ex:
            print(f"⚠️ 사진 복사 실패 ({src}): {ex}")
    return copied


def _create_platform_topic_photo_folder(
    user_data_dir: str,
    folder_name: str,
    root_folder_name: str,
    resolved_root_dir: Optional[str] = None,
) -> Tuple[bool, str, str]:
    """Create a sanitized topic subfolder inside the given platform photo root."""
    clean = unicodedata.normalize("NFC", (folder_name or "").strip())
    clean = re.sub(r'[\\/:*?"<>|]', "_", clean).strip(". ")
    if not clean:
        return False, "폴더 이름을 입력해 주세요.", ""
    photo_root_dir = resolved_root_dir or os.path.join(user_data_dir, root_folder_name)
    target = os.path.join(photo_root_dir, clean)
    try:
        os.makedirs(target, exist_ok=True)
        return True, clean, target
    except Exception as ex:
        return False, f"폴더 생성 실패: {ex}", ""


def create_topic_photo_folder(user_data_dir: str, folder_name: str) -> Tuple[bool, str, str]:
    """Create a sanitized topic subfolder inside unified Blog+Cafe photo root."""
    shared_root = resolve_blog_cafe_photo_dir(user_data_dir, create=True)
    return _create_platform_topic_photo_folder(
        user_data_dir,
        folder_name,
        SHARED_BLOG_CAFE_PHOTO_DIR_NAME,
        resolved_root_dir=shared_root,
    )


def create_cafe_topic_photo_folder(user_data_dir: str, folder_name: str) -> Tuple[bool, str, str]:
    """Create a sanitized topic subfolder inside unified Blog+Cafe photo root."""
    shared_root = resolve_blog_cafe_photo_dir(user_data_dir, create=True)
    return _create_platform_topic_photo_folder(
        user_data_dir,
        folder_name,
        SHARED_BLOG_CAFE_PHOTO_DIR_NAME,
        resolved_root_dir=shared_root,
    )


def test_gemini_api_key(api_key: str) -> Tuple[bool, str]:
    """Verify a Gemini API key against the public models endpoint."""
    key = (api_key or "").strip()
    if not key:
        return False, "❌ API 키를 먼저 입력해 주세요."
    try:
        resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={key}",
            timeout=10,
        )
        if resp.status_code == 200:
            return True, "✅ Gemini 연결 성공! 바로 AI 글쓰기를 시작할 수 있습니다."
        if resp.status_code in (400, 401, 403):
            return False, "❌ API 키가 올바르지 않습니다. Google AI Studio에서 키를 다시 복사해 주세요."
        if resp.status_code == 429:
            return True, "⚠️ 키는 유효하지만 현재 무료 호출 한도에 도달했습니다. 잠시 후 사용해 주세요."
        return False, f"⚠️ 연결 확인 실패 (응답 코드: {resp.status_code})"
    except requests.exceptions.Timeout:
        return False, "⚠️ 응답 시간이 초과되었습니다. 인터넷 연결을 확인해 주세요."
    except requests.exceptions.RequestException:
        return False, "⚠️ 네트워크 연결을 확인한 뒤 다시 시도해 주세요."


def extract_region_from_address(address: str) -> str:
    """Extract a short city/county/district token from a Korean address."""
    addr = (address or "").strip()
    if not addr:
        return ""
    tokens = addr.split()
    for tok in tokens:
        if tok.endswith(("구", "군")) and len(tok) >= 2:
            return tok
    for tok in tokens:
        if tok.endswith("시") and not tok.endswith(("특별시", "광역시")) and len(tok) >= 2:
            return tok
    return tokens[0] if tokens else ""


def _read_json_safe(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def has_configured_ai_key(user_data_dir: str) -> bool:
    """Check whether either a Gemini or OpenAI API key is configured."""
    ai_data = deobfuscate_dict_fields(_read_json_safe(get_ai_settings_path()))
    if (ai_data.get("gemini_api_key") or "").strip() or (ai_data.get("api_key") or "").strip():
        return True

    app_data = deobfuscate_dict_fields(_read_json_safe(get_app_settings_path()))
    if (app_data.get("gemini_api_key") or "").strip() or (app_data.get("api_key") or "").strip():
        return True

    if os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip():
        return True

    env_path = os.path.join(user_data_dir, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith(("GEMINI_API_KEY=", "OPENAI_API_KEY=")):
                        val = line.split("=", 1)[1].strip()
                        if val:
                            return True
        except Exception:
            pass
    return False


def get_readiness_status(
    user_data_dir: str,
    is_serial_valid: bool,
    is_naver_logged_in: bool,
) -> dict:
    """Aggregate startup readiness flags and photo counts."""
    summary = get_blog_photo_summary(user_data_dir)
    return {
        "serial": bool(is_serial_valid),
        "ai": has_configured_ai_key(user_data_dir),
        "naver": bool(is_naver_logged_in),
        "total_photos": summary["total_photos"],
        "folder_count": summary["folder_count"],
        "photos_ready": summary["total_photos"] > 0,
    }


def is_first_run_setup_needed(user_data_dir: str) -> bool:
    """Return True only when user has not completed setup AND lacks name or AI key."""
    app_data = _read_json_safe(get_app_settings_path())
    if app_data.get("setup_wizard_completed") is True:
        return False

    user_data = _read_json_safe(get_user_settings_path())
    dojang_name = (user_data.get("dojang_name") or "").strip()
    if not dojang_name:
        return True
    if not has_configured_ai_key(user_data_dir):
        return True
    return False


def _show_snackbar(page: ft.Page, message: str, bgcolor: str):
    try:
        page.snack_bar = ft.SnackBar(content=ft.Text(message), bgcolor=bgcolor)
        page.snack_bar.open = True
        page.update()
    except Exception:
        pass


def _make_pill(label_text: ft.Text, on_click_fn: Callable, tooltip: str) -> ft.Container:
    return ft.Container(
        content=label_text,
        padding=ft.padding.symmetric(horizontal=10, vertical=5),
        border_radius=16,
        border=ft.border.all(1, ft.Colors.GREY_300),
        bgcolor=ft.Colors.WHITE,
        on_click=on_click_fn,
        tooltip=tooltip,
        ink=True,
    )


def _is_naver_driver_alive(app) -> bool:
    """Check whether the tracked Selenium browser is actually open and past login.

    Thread-safe: if another thread holds app.browser_lock (actively posting),
    avoid touching Selenium concurrently and treat an attached driver as alive.
    Never clear the driver reference on transient errors (e.g. open alert popups).
    """
    lock = getattr(app, "browser_lock", None)
    acquired = False
    if lock is not None:
        acquired = lock.acquire(blocking=False)
        if not acquired:
            return any(getattr(app, attr, None) is not None for attr in ("browser_driver", "driver"))
    elif getattr(app, "is_browser_busy", False):
        return any(getattr(app, attr, None) is not None for attr in ("browser_driver", "driver"))

    dead_exc_names = {"InvalidSessionIdException", "NoSuchWindowException"}
    dead_msg_tokens = (
        "invalid session",
        "no such window",
        "target window already closed",
        "chrome not reachable",
        "not reachable",
        "disconnected",
        "connection refused",
        "max retries exceeded",
    )

    try:
        for attr in ("browser_driver", "driver"):
            drv = getattr(app, attr, None)
            if drv is None:
                continue
            try:
                handles = drv.window_handles
                if not handles:
                    setattr(app, attr, None)
                    continue
                cur_url = str(getattr(drv, "current_url", "") or "").lower()
                if "nidlogin" in cur_url:
                    return False
                return True
            except Exception as ex:
                exc_name = type(ex).__name__
                msg = str(ex).lower()
                if exc_name == "UnexpectedAlertPresentException" or "unexpected alert" in msg:
                    return True
                if exc_name in dead_exc_names or any(tok in msg for tok in dead_msg_tokens):
                    setattr(app, attr, None)
                    continue
                # Transient error (e.g. momentary timeout during navigation): keep driver reference
                return True
        return False
    finally:
        if acquired and lock is not None:
            lock.release()


def build_readiness_status_bar(
    page: ft.Page,
    app,
    tabs_control: ft.Tabs,
    open_wizard_cb: Callable,
    on_one_click_start: Optional[Callable] = None,
) -> Tuple[ft.Container, Callable]:
    """Create the top traffic-light readiness bar and its refresh callback."""
    serial_txt = ft.Text("🔑 인증 확인 중", size=12, weight=ft.FontWeight.W_600)
    ai_txt = ft.Text("🤖 AI 연결 확인 중", size=12, weight=ft.FontWeight.W_600)
    naver_txt = ft.Text("🟢 네이버 로그인 확인 중", size=12, weight=ft.FontWeight.W_600)
    photo_txt = ft.Text("📷 사진 확인 중", size=12, weight=ft.FontWeight.W_600)

    def _go_ai(_):
        if has_configured_ai_key(app.user_data_dir):
            tabs_control.selected_index = 10
            page.update()
        else:
            open_wizard_cb(initial_step=1)

    def _go_naver(_):
        tabs_control.selected_index = 1
        page.update()

    def _go_photos(_):
        summary = get_blog_photo_summary(app.user_data_dir)
        if summary["total_photos"] > 0:
            open_folder_in_explorer(summary["root_dir"])
        else:
            tabs_control.selected_index = 1
            page.update()
            _show_snackbar(
                page,
                "📷 [블로그 시작] 탭의 '간편 사진함'에서 사진을 추가해 주세요.",
                ft.Colors.ORANGE_700,
            )

    serial_pill = _make_pill(serial_txt, lambda _: open_wizard_cb(initial_step=0), "시리얼 라이선스 상태")
    ai_pill = _make_pill(ai_txt, _go_ai, "클릭하면 AI 연결 설정으로 이동합니다")
    naver_pill = _make_pill(naver_txt, _go_naver, "클릭하면 블로그 시작 탭으로 이동합니다")
    photo_pill = _make_pill(photo_txt, _go_photos, "클릭하면 블로그 사진 폴더를 엽니다")
    sns_comment_txt = ft.Text("💬 SNS 댓글", size=12, weight=ft.FontWeight.W_600, color=ft.Colors.BLUE_GREY_700)

    def _go_sns_comments(_):
        for idx, t in enumerate(getattr(tabs_control, "tabs", []) or []):
            if "숏츠 스튜디오" in str(getattr(t, "text", "") or ""):
                tabs_control.selected_index = idx
                break
        ctrl = getattr(app, "_shorts_studio_ctrl", None)
        if isinstance(ctrl, dict) and callable(ctrl.get("open_comments_tab")):
            try:
                ctrl["open_comments_tab"]()
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    sns_comment_pill = _make_pill(
        sns_comment_txt,
        _go_sns_comments,
        "클릭하면 유튜브·인스타·페북 댓글함으로 이동합니다",
    )

    def _refresh_sns_comment_pill():
        try:
            from modules.sns.comment_manager import get_comment_notification_summary

            sm = get_comment_notification_summary()
            by_p = sm.get("by_platform") or {}
            rec_p = sm.get("recent_unhandled_by_platform") or {}
            tot_p = sm.get("total_by_platform") or {}
            yt_a = int(by_p.get("youtube") or 0)
            ig_a = int(by_p.get("instagram") or 0)
            fb_a = int(by_p.get("facebook") or 0)
            tot_alert = yt_a + ig_a + fb_a
            if tot_alert == 0:
                yt_r = int(rec_p.get("youtube") or 0)
                ig_r = int(rec_p.get("instagram") or 0)
                fb_r = int(rec_p.get("facebook") or 0)
                if (yt_r + ig_r + fb_r) > 0:
                    yt_a, ig_a, fb_a = yt_r, ig_r, fb_r
                    tot_alert = yt_r + ig_r + fb_r
            if tot_alert > 0:
                sns_comment_txt.value = f"🔔 댓글 확인: 유튜브 {yt_a} · 인스타 {ig_a} · 페북 {fb_a}"
                sns_comment_txt.color = ft.Colors.DEEP_ORANGE_900
                sns_comment_pill.bgcolor = ft.Colors.AMBER_100
                sns_comment_pill.border = ft.border.all(1, ft.Colors.ORANGE_400)
            else:
                sns_comment_txt.value = (
                    f"💬 SNS 댓글 (유튜브 {int(tot_p.get('youtube') or 0)} · "
                    f"인스타 {int(tot_p.get('instagram') or 0)} · 페북 {int(tot_p.get('facebook') or 0)})"
                )
                sns_comment_txt.color = ft.Colors.GREEN_800
                sns_comment_pill.bgcolor = ft.Colors.GREEN_50
                sns_comment_pill.border = ft.border.all(1, ft.Colors.GREEN_200)
            sns_comment_pill.visible = True
        except Exception:
            sns_comment_pill.visible = False

    if isinstance(getattr(app, "_shorts_studio_ctrl", None), dict):
        app._shorts_studio_ctrl["refresh_global_comment_badge"] = _refresh_sns_comment_pill

    def refresh():
        try:
            serial_info = app.get_serial_status()
            is_serial_ok = "❌" not in str(serial_info.get("status", ""))
        except Exception:
            is_serial_ok = False

        cookies_path = os.path.join(get_config_dir(), "naver_cookies.json")
        is_naver_live = _is_naver_driver_alive(app)
        has_saved_cookie = os.path.exists(cookies_path)

        status = get_readiness_status(
            app.user_data_dir,
            is_serial_valid=is_serial_ok,
            is_naver_logged_in=is_naver_live,
        )

        if status["serial"]:
            serial_txt.value = "🔑 인증 완료 ✅"
            serial_txt.color = ft.Colors.GREEN_800
            serial_pill.bgcolor = ft.Colors.GREEN_50
            serial_pill.border = ft.border.all(1, ft.Colors.GREEN_300)
        else:
            serial_txt.value = "🔑 인증 필요 ❌"
            serial_txt.color = ft.Colors.RED_800
            serial_pill.bgcolor = ft.Colors.RED_50
            serial_pill.border = ft.border.all(1, ft.Colors.RED_300)

        if status["ai"]:
            ai_txt.value = "🤖 AI 연결 ✅"
            ai_txt.color = ft.Colors.GREEN_800
            ai_pill.bgcolor = ft.Colors.GREEN_50
            ai_pill.border = ft.border.all(1, ft.Colors.GREEN_300)
        else:
            ai_txt.value = "🤖 AI 키 필요 ❌ (눌러서 입력)"
            ai_txt.color = ft.Colors.RED_800
            ai_pill.bgcolor = ft.Colors.RED_50
            ai_pill.border = ft.border.all(1, ft.Colors.RED_300)

        if status["naver"]:
            naver_txt.value = "🟢 네이버 연결됨 ✅"
            naver_txt.color = ft.Colors.GREEN_800
            naver_pill.bgcolor = ft.Colors.GREEN_50
            naver_pill.border = ft.border.all(1, ft.Colors.GREEN_300)
        elif has_saved_cookie:
            naver_txt.value = "🟡 네이버 로그인 확인 (창 열기)"
            naver_txt.color = ft.Colors.ORANGE_900
            naver_pill.bgcolor = ft.Colors.AMBER_50
            naver_pill.border = ft.border.all(1, ft.Colors.AMBER_300)
        else:
            naver_txt.value = "🟢 네이버 로그인 필요 ❌"
            naver_txt.color = ft.Colors.ORANGE_900
            naver_pill.bgcolor = ft.Colors.ORANGE_50
            naver_pill.border = ft.border.all(1, ft.Colors.ORANGE_300)

        cnt = status["total_photos"]
        if cnt > 0:
            photo_txt.value = f"📷 블로그 사진 {cnt}장 ✅"
            photo_txt.color = ft.Colors.GREEN_800
            photo_pill.bgcolor = ft.Colors.GREEN_50
            photo_pill.border = ft.border.all(1, ft.Colors.GREEN_300)
        else:
            photo_txt.value = "📷 사진 없음 ⚠️ (추가하기)"
            photo_txt.color = ft.Colors.ORANGE_900
            photo_pill.bgcolor = ft.Colors.ORANGE_50
            photo_pill.border = ft.border.all(1, ft.Colors.ORANGE_300)

        _refresh_sns_comment_pill()

        try:
            page.update()
        except Exception:
            pass

    refresh_btn = ft.IconButton(
        icon=ft.Icons.REFRESH,
        icon_size=18,
        tooltip="준비 상태 새로고침",
        on_click=lambda _: refresh(),
    )

    row_controls = [
        ft.Text("준비 상태:", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_700),
        serial_pill,
        ai_pill,
        naver_pill,
        photo_pill,
        sns_comment_pill,
        refresh_btn,
    ]
    if on_one_click_start is not None:
        one_click_btn = ft.ElevatedButton(
            text="🚀 오늘 자동화 원클릭 시작",
            icon=ft.Icons.ROCKET_LAUNCH,
            bgcolor=ft.Colors.INDIGO_700,
            color=ft.Colors.WHITE,
            height=34,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=8)),
            tooltip="네이버 로그인 확인 → 스케줄러·드라이브 감지·모바일 연결을 한 번에 시작합니다",
            on_click=on_one_click_start,
        )
        row_controls.append(one_click_btn)

    bar = ft.Container(
        content=ft.Row(
            controls=row_controls,
            spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=ft.padding.symmetric(horizontal=6, vertical=2),
    )

    return bar, refresh


def _build_platform_photo_box(
    page: ft.Page,
    app,
    summary_fn: Callable[[str], dict],
    create_folder_fn: Callable[[str, str], Tuple[bool, str, str]],
    default_key: str,
    default_label: str,
    box_title: str,
    helper_text_str: str,
    picker_title: str,
    accent_color: str,
    title_color: str,
    bg_color: str,
    border_color: str,
    on_photos_changed: Optional[Callable] = None,
) -> Tuple[ft.Container, Callable]:
    """Create a reusable beginner-friendly photo box for Blog or Cafe tabs."""
    badge_text = ft.Text(
        "총 0장 등록됨",
        size=12,
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.ORANGE_800,
    )
    badge_box = ft.Container(
        content=badge_text,
        padding=ft.padding.symmetric(horizontal=10, vertical=4),
        border_radius=12,
        bgcolor=ft.Colors.ORANGE_100,
    )
    folder_dropdown = ft.Dropdown(
        label="사진을 넣을 폴더",
        options=[ft.dropdown.Option(key=default_key, text=f"{default_label} - 0장")],
        value=default_key,
        text_size=13,
        expand=True,
    )
    helper_hint = ft.Text(
        helper_text_str,
        size=11,
        color=ft.Colors.GREY_700,
    )

    def refresh(select_raw_name: Optional[str] = None):
        summary = summary_fn(app.user_data_dir)
        total = summary["total_photos"]
        f_cnt = summary["folder_count"]
        if total > 0:
            badge_text.value = f"총 {total}장 등록됨 (폴더 {f_cnt}개) ✅"
            badge_text.color = ft.Colors.GREEN_800
            badge_box.bgcolor = ft.Colors.GREEN_100
        else:
            badge_text.value = "사진 없음 (아래 버튼으로 추가) ⚠️"
            badge_text.color = ft.Colors.ORANGE_900
            badge_box.bgcolor = ft.Colors.ORANGE_100

        folder_dropdown.options = [
            ft.dropdown.Option(key=f["raw_name"], text=f"{f['name']} ({f['count']}장)")
            for f in summary["folders"]
        ]
        valid_keys = [f["raw_name"] for f in summary["folders"]]
        if select_raw_name and select_raw_name in valid_keys:
            folder_dropdown.value = select_raw_name
        elif folder_dropdown.value not in valid_keys and valid_keys:
            folder_dropdown.value = valid_keys[0]

        try:
            page.update()
        except Exception:
            pass

    def _on_add_photos_click(_):
        summary = summary_fn(app.user_data_dir)
        selected_key = folder_dropdown.value or default_key
        dest_folder = os.path.join(summary["root_dir"], selected_key)

        def _worker():
            files = pick_image_files_native(picker_title)
            if not files:
                return
            copied = import_photos_to_folder(files, dest_folder)
            refresh(select_raw_name=selected_key)
            if on_photos_changed:
                on_photos_changed()
            _show_snackbar(
                page,
                f"📷 사진 {copied}장을 추가했습니다!",
                ft.Colors.GREEN_700,
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_new_folder_click(_):
        name_input = ft.TextField(
            label="새 주제 폴더 이름",
            hint_text="예: 줄넘기, 대회, 여름캠프",
            autofocus=True,
        )
        err_label = ft.Text("", size=12, color=ft.Colors.RED_600, visible=False)

        def _close_dlg(_ev=None):
            create_dlg.open = False
            page.update()

        def _confirm_create(_ev):
            ok, msg_or_name, _path = create_folder_fn(app.user_data_dir, name_input.value or "")
            if not ok:
                err_label.value = msg_or_name
                err_label.visible = True
                page.update()
                return
            create_dlg.open = False
            refresh(select_raw_name=msg_or_name)
            if on_photos_changed:
                on_photos_changed()
            _show_snackbar(
                page,
                f"📁 '{msg_or_name}' 폴더를 만들었습니다. 이제 사진을 추가하세요!",
                accent_color,
            )

        create_dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("➕ 새 주제 사진 폴더 만들기", size=16, weight=ft.FontWeight.BOLD),
            content=ft.Column([name_input, err_label], tight=True, width=360),
            actions=[
                ft.TextButton("취소", on_click=_close_dlg),
                ft.ElevatedButton(
                    "만들기",
                    bgcolor=accent_color,
                    color=ft.Colors.WHITE,
                    on_click=_confirm_create,
                ),
            ],
        )
        page.overlay.append(create_dlg)
        create_dlg.open = True
        page.update()

    def _on_open_folder_click(_):
        summary = summary_fn(app.user_data_dir)
        open_folder_in_explorer(summary["root_dir"])

    container = ft.Container(
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(box_title, size=14, weight=ft.FontWeight.BOLD, color=title_color),
                        badge_box,
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                helper_hint,
                folder_dropdown,
                ft.Row(
                    [
                        ft.ElevatedButton(
                            "📷 사진 추가",
                            bgcolor=accent_color,
                            color=ft.Colors.WHITE,
                            on_click=_on_add_photos_click,
                        ),
                        ft.OutlinedButton(
                            "➕ 주제 폴더",
                            on_click=_on_new_folder_click,
                        ),
                        ft.OutlinedButton(
                            "📂 폴더 열기",
                            on_click=_on_open_folder_click,
                        ),
                    ],
                    spacing=8,
                    wrap=True,
                ),
            ],
            spacing=8,
        ),
        padding=12,
        bgcolor=bg_color,
        border_radius=8,
        border=ft.border.all(1, border_color),
    )

    return container, refresh


def build_blog_photo_box(
    page: ft.Page,
    app,
    on_photos_changed: Optional[Callable] = None,
) -> Tuple[ft.Container, Callable]:
    """Create the beginner-friendly photo box inside the Blog Start tab."""
    return _build_platform_photo_box(
        page=page,
        app=app,
        summary_fn=get_blog_photo_summary,
        create_folder_fn=create_topic_photo_folder,
        default_key="default_images_1",
        default_label="기본 사진함 (default_images_1)",
        box_title="📷 블로그·카페 통합 사진함 (자동포스팅용블로그-카페사진폴더)",
        helper_text_str="폴더를 직접 찾아 들어갈 필요 없이 아래 버튼으로 바로 사진을 넣으세요.",
        picker_title="블로그에 사용할 사진을 선택하세요 (여러 장 가능)",
        accent_color=ft.Colors.BLUE_700,
        title_color=ft.Colors.BLUE_900,
        bg_color=ft.Colors.BLUE_50,
        border_color=ft.Colors.BLUE_200,
        on_photos_changed=on_photos_changed,
    )


def build_cafe_photo_box(
    page: ft.Page,
    app,
    on_photos_changed: Optional[Callable] = None,
) -> Tuple[ft.Container, Callable]:
    """Create the beginner-friendly photo box inside the Cafe tab."""
    return _build_platform_photo_box(
        page=page,
        app=app,
        summary_fn=get_cafe_photo_summary,
        create_folder_fn=create_cafe_topic_photo_folder,
        default_key="default_images_1",
        default_label="기본 사진함 (default_images_1)",
        box_title="☕ 카페 통합 사진함 (블로그와 같은 폴더 공유)",
        helper_text_str="블로그와 같은 주제별 폴더에서 6~10장을 랜덤 선택해 발행합니다. (동영상은 카페에서 자동 제외)",
        picker_title="카페에 사용할 사진을 선택하세요 (여러 장 가능)",
        accent_color=ft.Colors.BROWN_700,
        title_color=ft.Colors.BROWN_900,
        bg_color=ft.Colors.BROWN_50,
        border_color=ft.Colors.BROWN_200,
        on_photos_changed=on_photos_changed,
    )


def open_onboarding_wizard(
    page: ft.Page,
    app,
    reload_callbacks: Optional[Dict[str, Callable]] = None,
    initial_step: int = 0,
):
    """Open the 3-step beginner setup wizard modal."""
    reload_callbacks = reload_callbacks or {}
    user_data_dir = app.user_data_dir

    existing_user = _read_json_safe(get_user_settings_path())
    existing_ai = deobfuscate_dict_fields(_read_json_safe(get_ai_settings_path()))

    current_step = {"idx": max(0, min(2, int(initial_step)))}

    preset_options = list(BUSINESS_PRESETS.keys())
    saved_sport = existing_user.get("gym_sport", "")
    initial_sport = saved_sport if saved_sport in BUSINESS_PRESETS else preset_options[0]

    # Step 1 controls
    name_tf = ft.TextField(
        label="상호명 / 도장 이름 (필수)",
        hint_text="예: 한국체대 라이온 합기도",
        value=existing_user.get("dojang_name", ""),
    )
    sport_dd = ft.Dropdown(
        label="업종 / 종목",
        options=[ft.dropdown.Option(k) for k in preset_options],
        value=initial_sport,
    )
    addr_tf = ft.TextField(
        label="주소 (날씨 지역 자동 설정)",
        hint_text="예: 강원도 양양군 양양읍 양양로 110",
        value=existing_user.get("address", ""),
    )
    phone_tf = ft.TextField(
        label="연락처 (선택)",
        hint_text="예: 010-1234-5678",
        value=existing_user.get("phone", ""),
    )
    blog_url_tf = ft.TextField(
        label="네이버 블로그 주소 또는 아이디 (선택)",
        hint_text="예: https://blog.naver.com/내아이디",
        value=existing_user.get("blog_url", ""),
    )

    # Step 2 controls
    gemini_tf = ft.TextField(
        label="무료 Gemini API 키",
        hint_text="AIzaSy... 로 시작하는 키를 붙여 넣으세요",
        value=existing_ai.get("gemini_api_key", ""),
        password=True,
        can_reveal_password=True,
        expand=True,
    )
    test_status_txt = ft.Text(
        "키를 입력한 뒤 [연결 테스트] 버튼을 눌러 확인하세요.",
        size=12,
        color=ft.Colors.GREY_700,
    )

    def _on_test_gemini(_):
        key = (gemini_tf.value or "").strip()
        test_status_txt.value = "🔄 Google 서버에 연결 확인 중..."
        test_status_txt.color = ft.Colors.BLUE_700
        page.update()

        def _worker():
            ok, msg = test_gemini_api_key(key)
            test_status_txt.value = msg
            test_status_txt.color = ft.Colors.GREEN_700 if ok else ft.Colors.RED_700
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    # Step 3 controls (1. 정기/예약 사진 창고 vs 2. 폰 업로드 드라이브 감지 폴더)
    photo_count_txt = ft.Text("", size=13, weight=ft.FontWeight.BOLD)
    drive_folder_tf = ft.TextField(
        label="구글 드라이브 감지 폴더 경로 (선택)",
        hint_text="구글 드라이브 동기화 폴더 선택 (안 쓰면 비워두세요)",
        value=existing_user.get("blog_drive_folder", ""),
        text_size=12,
        expand=True,
    )

    def _on_pick_drive_folder(_):
        def _worker():
            chosen = pick_folder_native("폰에서 사진을 올릴 구글 드라이브 폴더를 선택하세요")
            if chosen:
                drive_folder_tf.value = chosen
                try:
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_wizard_photo_count():
        summary = get_blog_photo_summary(user_data_dir)
        cnt = summary["total_photos"]
        if cnt > 0:
            photo_count_txt.value = f"현재 등록된 블로그 사진: {cnt}장 ✅"
            photo_count_txt.color = ft.Colors.GREEN_800
        else:
            photo_count_txt.value = "현재 등록된 블로그 사진: 0장 ⚠️ (사진을 1장 이상 넣어주세요)"
            photo_count_txt.color = ft.Colors.ORANGE_800

    _refresh_wizard_photo_count()

    def _on_wizard_add_photos(_):
        summary = get_blog_photo_summary(user_data_dir)

        def _worker():
            files = pick_image_files_native("블로그에 올릴 사진을 선택하세요 (여러 장 가능)")
            if not files:
                return
            copied = import_photos_to_folder(files, summary["default_dir"])
            _refresh_wizard_photo_count()
            try:
                page.update()
            except Exception:
                pass
            _show_snackbar(page, f"📷 기본 사진함에 {copied}장을 추가했습니다!", ft.Colors.GREEN_700)

        threading.Thread(target=_worker, daemon=True).start()

    step1_container = ft.Column(
        [
            ft.Text("1단계: 우리 업체 / 도장 기본 정보", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_800),
            ft.Text("아래 정보만 입력하면 태그, 추천 주제, 날씨 지역이 자동으로 채워집니다.", size=12, color=ft.Colors.GREY_700),
            name_tf,
            sport_dd,
            addr_tf,
            phone_tf,
            blog_url_tf,
        ],
        spacing=10,
        visible=True,
    )

    step2_container = ft.Column(
        [
            ft.Text("2단계: 무료 AI(Gemini) 연결하기", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_800),
            ft.Text(
                "유료 결제가 필요 없는 무료 Gemini 키 1개만 연결하면 AI 글쓰기가 작동합니다.",
                size=12,
                color=ft.Colors.GREY_700,
            ),
            ft.Row(
                [
                    ft.ElevatedButton(
                        "🔗 Google AI Studio 키 발급 사이트 열기",
                        bgcolor=ft.Colors.TEAL_600,
                        color=ft.Colors.WHITE,
                        on_click=lambda _: webbrowser.open("https://aistudio.google.com/app/apikey"),
                    ),
                ]
            ),
            ft.Row(
                [
                    gemini_tf,
                    ft.ElevatedButton(
                        "🔍 연결 테스트",
                        bgcolor=ft.Colors.BLUE_700,
                        color=ft.Colors.WHITE,
                        on_click=_on_test_gemini,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            test_status_txt,
        ],
        spacing=12,
        visible=False,
    )

    step3_container = ft.Column(
        [
            ft.Text("3단계: 사진 연결 & 마무리", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_800),
            ft.Container(
                content=ft.Column(
                    [
                        ft.Text("① 정기·예약 자동 포스팅용 사진 창고 (필수)", size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_900),
                        ft.Text(
                            "미리 사진을 넣어두면 예약/스케줄 글 작성 시 AI가 주제에 맞게 알아서 골라 씁니다.",
                            size=11,
                            color=ft.Colors.GREY_700,
                        ),
                        photo_count_txt,
                        ft.Row(
                            [
                                ft.ElevatedButton(
                                    "📷 지금 사진 바로 넣기",
                                    bgcolor=ft.Colors.BLUE_700,
                                    color=ft.Colors.WHITE,
                                    on_click=_on_wizard_add_photos,
                                ),
                                ft.OutlinedButton(
                                    "📂 사진 폴더 열기",
                                    on_click=lambda _: open_folder_in_explorer(
                                        get_blog_photo_summary(user_data_dir)["root_dir"]
                                    ),
                                ),
                            ],
                            spacing=10,
                            wrap=True,
                        ),
                    ],
                    spacing=8,
                ),
                padding=12,
                bgcolor=ft.Colors.BLUE_50,
                border_radius=8,
                border=ft.border.all(1, ft.Colors.BLUE_200),
            ),
            ft.Container(
                content=ft.Column(
                    [
                        ft.Text("② 폰 업로드 자동 감지 폴더 (선택)", size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_900),
                        ft.Text(
                            "구글 드라이브 폴더를 연결해 두면 폰에서 사진 업로드 시 자동 감지해 포스팅합니다.",
                            size=11,
                            color=ft.Colors.GREY_700,
                        ),
                        ft.Row(
                            [
                                drive_folder_tf,
                                ft.OutlinedButton(
                                    "📂 드라이브 폴더 선택",
                                    on_click=_on_pick_drive_folder,
                                ),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=8,
                ),
                padding=12,
                bgcolor=ft.Colors.GREEN_50,
                border_radius=8,
                border=ft.border.all(1, ft.Colors.GREEN_200),
            ),
            ft.Text(
                "💡 저장 후 [블로그 시작] 화면에서 [네이버 로그인]을 1회만 진행하면 바로 포스팅할 수 있습니다!",
                size=11,
                color=ft.Colors.GREY_700,
            ),
        ],
        spacing=10,
        visible=False,
    )

    step_pills = [
        ft.Container(content=ft.Text("1. 기본 정보", size=12, weight=ft.FontWeight.BOLD), padding=8, border_radius=8),
        ft.Container(content=ft.Text("2. AI 연결", size=12, weight=ft.FontWeight.BOLD), padding=8, border_radius=8),
        ft.Container(content=ft.Text("3. 사진·완료", size=12, weight=ft.FontWeight.BOLD), padding=8, border_radius=8),
    ]

    err_text = ft.Text("", size=12, color=ft.Colors.RED_600, visible=False)
    prev_btn = ft.OutlinedButton("이전")
    next_btn = ft.ElevatedButton("다음 ▶", bgcolor=ft.Colors.BLUE_700, color=ft.Colors.WHITE)
    save_btn = ft.ElevatedButton("✅ 설정 저장하고 시작하기", bgcolor=ft.Colors.GREEN_700, color=ft.Colors.WHITE)

    def _sync_step_ui():
        idx = current_step["idx"]
        step1_container.visible = idx == 0
        step2_container.visible = idx == 1
        step3_container.visible = idx == 2
        prev_btn.visible = idx > 0
        next_btn.visible = idx < 2
        save_btn.visible = idx == 2
        err_text.visible = False

        for i, pill in enumerate(step_pills):
            if i == idx:
                pill.bgcolor = ft.Colors.BLUE_700
                pill.content.color = ft.Colors.WHITE
            elif i < idx:
                pill.bgcolor = ft.Colors.GREEN_100
                pill.content.color = ft.Colors.GREEN_900
            else:
                pill.bgcolor = ft.Colors.GREY_200
                pill.content.color = ft.Colors.GREY_700

        if idx == 2:
            _refresh_wizard_photo_count()
        page.update()

    def _on_prev(_):
        if current_step["idx"] > 0:
            current_step["idx"] -= 1
            _sync_step_ui()

    def _on_next(_):
        if current_step["idx"] == 0 and not (name_tf.value or "").strip():
            err_text.value = "상호명 / 도장 이름을 먼저 입력해 주세요."
            err_text.visible = True
            page.update()
            return
        if current_step["idx"] < 2:
            current_step["idx"] += 1
            _sync_step_ui()

    def _on_close(_):
        wizard_dlg.open = False
        page.update()

    def _on_save(_):
        dojang = (name_tf.value or "").strip()
        if not dojang:
            current_step["idx"] = 0
            _sync_step_ui()
            err_text.value = "상호명 / 도장 이름을 입력해 주세요."
            err_text.visible = True
            page.update()
            return

        sport_key = sport_dd.value if sport_dd.value in BUSINESS_PRESETS else preset_options[0]
        preset = BUSINESS_PRESETS[sport_key]
        address_val = (addr_tf.value or "").strip()
        phone_val = (phone_tf.value or "").strip()
        blog_url_val = (blog_url_tf.value or "").strip()
        if blog_url_val and not blog_url_val.startswith("http"):
            blog_url_val = f"https://blog.naver.com/{blog_url_val}"

        region = extract_region_from_address(address_val) or "우리동네"
        weather_loc = extract_region_from_address(address_val)

        # 1. user_settings.txt 병합 저장 (기존 댓글/답글 등 유지, 빈 필드만 프리셋 자동 채움)
        user_path = get_user_settings_path()
        user_settings = _read_json_safe(user_path)
        user_settings["dojang_name"] = dojang
        user_settings["gym_sport"] = sport_key
        user_settings["address"] = address_val
        user_settings["phone"] = phone_val
        drive_folder_val = (drive_folder_tf.value or "").strip()
        user_settings["blog_drive_folder"] = drive_folder_val
        if blog_url_val:
            user_settings["blog_url"] = blog_url_val
        if weather_loc and not (user_settings.get("weather_location") or "").strip():
            user_settings["weather_location"] = weather_loc
        if not (user_settings.get("blog_tags") or "").strip():
            user_settings["blog_tags"] = preset["tags_template"].format(region=region, name=dojang)
        if not (user_settings.get("blog_topics") or "").strip():
            user_settings["blog_topics"] = preset["topics"]
        if not (user_settings.get("blog_first_sentence") or "").strip():
            user_settings["blog_first_sentence"] = preset["first_sentence_template"].format(name=dojang)
        if not (user_settings.get("blog_slogan") or "").strip():
            user_settings["blog_slogan"] = preset["slogan_template"].format(name=dojang)
        user_settings["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        os.makedirs(os.path.dirname(user_path), exist_ok=True)
        with open(user_path, "w", encoding="utf-8") as f:
            json.dump(user_settings, f, ensure_ascii=False, indent=2)

        # 2. ai_settings.txt & .env 병합 저장 (암호화 유지)
        gemini_key = (gemini_tf.value or "").strip()
        ai_path = get_ai_settings_path()
        ai_settings = deobfuscate_dict_fields(_read_json_safe(ai_path))
        if gemini_key:
            ai_settings["gemini_api_key"] = gemini_key
        from config.config import Config
        models = Config.resolve_selected_models(
            list(ai_settings.get("selected_models") or []),
            has_openai=bool((ai_settings.get("api_key") or "").strip() or Config.GPT_API_KEY),
            has_gemini=bool(gemini_key or Config.GEMINI_API_KEY),
        )
        ai_settings["selected_models"] = models
        ai_settings["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        to_obf = [
            k for k in ("api_key", "gemini_api_key", "brave_key")
            if isinstance(ai_settings.get(k), str) and ai_settings[k].strip()
        ]
        ai_to_save = obfuscate_dict_fields(ai_settings, to_obf) if to_obf else ai_settings
        os.makedirs(os.path.dirname(ai_path), exist_ok=True)
        with open(ai_path, "w", encoding="utf-8") as f:
            json.dump(ai_to_save, f, ensure_ascii=False, indent=2)

        # .env 동기화 (기존 OPENAI_API_KEY 보존)
        env_path = os.path.join(user_data_dir, ".env")
        env_map: Dict[str, str] = {}
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as ef:
                    for line in ef:
                        if "=" in line and not line.strip().startswith("#"):
                            k_env, v_env = line.strip().split("=", 1)
                            env_map[k_env] = v_env
            except Exception:
                pass
        if gemini_key:
            env_map["GEMINI_API_KEY"] = gemini_key
        env_map.setdefault("GEMINI_MODEL", Config.get_model("fallback_gemini"))
        env_map.setdefault("AI_MODEL_MAIN", Config.get_model("main"))
        env_map.setdefault("AI_MODEL_FAST", Config.get_model("fast"))
        env_map.setdefault("AI_MODEL_HIGH", Config.get_model("high"))
        try:
            with open(env_path, "w", encoding="utf-8") as ef:
                for k_env, v_env in env_map.items():
                    ef.write(f"{k_env}={v_env}\n")
        except Exception as ex:
            print(f"⚠️ .env 저장 경고: {ex}")

        # 3. 완료 플래그 저장 및 AIHandler 재초기화
        app._save_setting("setup_wizard_completed", True)
        if drive_folder_val:
            app._save_setting("blog_drive_folder", drive_folder_val)
        for attr_name in ("user_blog_drive_folder", "blog_drive_folder_path"):
            ctrl = getattr(app, attr_name, None)
            if ctrl is not None and hasattr(ctrl, "value"):
                ctrl.value = drive_folder_val
        if gemini_key or (ai_settings.get("api_key") or "").strip():
            app._save_setting("use_dummy", False)
            app.use_dummy = False
        try:
            from modules.ai_handler import AIHandler
            app.ai_handler = AIHandler(use_dummy=app.use_dummy)
        except Exception as ex:
            print(f"⚠️ AIHandler 재초기화 경고: {ex}")

        # 4. UI 콜백 새로고침
        for fn_name in ("load_user_settings", "load_gpt_settings", "load_app_settings"):
            fn = reload_callbacks.get(fn_name)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass

        for cb_attr in ("_refresh_blog_photo_box", "_refresh_readiness_bar"):
            cb = getattr(app, cb_attr, None)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass

        tabs_ctrl = reload_callbacks.get("tabs")
        if tabs_ctrl is not None:
            try:
                tabs_ctrl.selected_index = 1
            except Exception:
                pass

        wizard_dlg.open = False
        page.update()
        _show_snackbar(
            page,
            "✅ 초기 설정이 저장되었습니다! [네이버 로그인] 후 바로 포스팅을 시작해 보세요.",
            ft.Colors.GREEN_700,
        )

    prev_btn.on_click = _on_prev
    next_btn.on_click = _on_next
    save_btn.on_click = _on_save

    wizard_dlg = ft.AlertDialog(
        modal=True,
        title=ft.Row(
            [
                ft.Icon(ft.Icons.AUTO_AWESOME, color=ft.Colors.BLUE_700),
                ft.Text("✨ 3분 간편 초기 설정", size=18, weight=ft.FontWeight.BOLD),
            ],
            spacing=8,
        ),
        content=ft.Container(
            content=ft.Column(
                [
                    ft.Row(step_pills, spacing=8, run_spacing=6, wrap=True),
                    ft.Divider(height=8),
                    step1_container,
                    step2_container,
                    step3_container,
                    err_text,
                ],
                spacing=10,
                scroll=ft.ScrollMode.AUTO,
            ),
            width=500,
            height=430,
        ),
        actions=[
            ft.TextButton("닫기(나중에)", on_click=_on_close),
            prev_btn,
            next_btn,
            save_btn,
        ],
        actions_alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
    )

    page.overlay.append(wizard_dlg)
    wizard_dlg.open = True
    _sync_step_ui()
