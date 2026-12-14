import os
import sys
import unicodedata
from pathlib import Path

SHARED_BLOG_CAFE_PHOTO_DIR_NAME = '자동포스팅용블로그-카페사진폴더'
LEGACY_BLOG_PHOTO_DIR_NAME = '블로그사진폴더'

# 🟢 블로그자동화_데이터 필수 표준 폴더 목록 (Windows / macOS 공통 완벽 보장)
DEFAULT_APP_DATA_SUBDIRS = [
    '밴드_수동이미지',
    '밴드_수동이미지_백업',
    '밴드_수동이미지_실패',
    '밴드사진폴더',
    '블로그_카페_수동이미지',
    '수동업로드',
    '수동이미지',
    'config',
    'data',
    'default_images',
    'drafts',
    'logs',
    'settings',
    'temp'
]


def _find_existing_subdir(base_dir: str, folder_name: str):
    """Resolve an existing subdirectory under base_dir across NFC/NFD normalization."""
    if not base_dir or not folder_name:
        return None
    for cand_name in (
        folder_name,
        unicodedata.normalize('NFC', folder_name),
        unicodedata.normalize('NFD', folder_name),
    ):
        cand_path = os.path.join(base_dir, cand_name)
        if os.path.isdir(cand_path):
            return cand_path
    return None


def _dir_has_non_hidden_content(dir_path: str) -> bool:
    """Return True if dir_path contains at least one non-hidden file."""
    if not dir_path or not os.path.isdir(dir_path):
        return False
    try:
        for _, dirnames, files in os.walk(dir_path):
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]
            if any(not f.startswith('.') for f in files):
                return True
    except Exception:
        pass
    return False


def resolve_blog_cafe_photo_dir(base_dir: str, create: bool = False) -> str:
    """Resolve unified Blog+Cafe photo root with cross-platform legacy fallback."""
    new_dir = _find_existing_subdir(base_dir, SHARED_BLOG_CAFE_PHOTO_DIR_NAME)
    legacy_dir = _find_existing_subdir(base_dir, LEGACY_BLOG_PHOTO_DIR_NAME)

    if new_dir and (not legacy_dir or _dir_has_non_hidden_content(new_dir)):
        return new_dir
    if legacy_dir:
        return legacy_dir

    target = os.path.join(base_dir, SHARED_BLOG_CAFE_PHOTO_DIR_NAME)
    if create:
        os.makedirs(target, exist_ok=True)
    return target


def _has_existing_user_data(base_path: str) -> bool:
    """Checks if a legacy Windows data directory already contains user settings or photos."""
    if not os.path.exists(base_path):
        return False
    if os.path.exists(os.path.join(base_path, 'config', 'user_settings.txt')):
        return True
    for folder_name in (SHARED_BLOG_CAFE_PHOTO_DIR_NAME, LEGACY_BLOG_PHOTO_DIR_NAME):
        photo_dir = _find_existing_subdir(base_path, folder_name)
        if photo_dir and _dir_has_non_hidden_content(photo_dir):
            return True
    return False


def _get_windows_documents_dir() -> str:
    """Resolves the actual Windows Explorer Documents folder (including OneDrive redirection)."""
    fallback = os.path.join(os.path.expanduser('~'), 'Documents')
    if sys.platform != 'win32':
        return fallback
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        # FOLDERID_Documents: {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
        folder_id = GUID(
            0xFDD39AD0, 0x238F, 0x46AF,
            (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7)
        )
        p_path = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(folder_id), 0, None, ctypes.byref(p_path)
        )
        if hr == 0 and p_path.value:
            resolved = p_path.value
            ctypes.windll.ole32.CoTaskMemFree(p_path)
            if os.path.isdir(resolved):
                return resolved
    except Exception:
        pass
    return fallback


def get_app_data_dir() -> str:
    """
    Returns the platform-specific application data directory.
    - macOS: ~/Documents/블로그자동화_데이터
    - Windows: legacy ~/Documents/블로그자동화_데이터 if populated, else Explorer Documents (OneDrive-aware)/블로그자동화_데이터
    """
    if sys.platform == 'win32':
        legacy_dir = os.path.join(os.path.expanduser('~'), 'Documents')
        legacy_base = os.path.join(legacy_dir, '블로그자동화_데이터')
        if _has_existing_user_data(legacy_base):
            base_path = legacy_base
        else:
            base_path = os.path.join(_get_windows_documents_dir(), '블로그자동화_데이터')
    else:
        documents_dir = os.path.join(os.path.expanduser('~'), 'Documents')
        base_path = os.path.join(documents_dir, '블로그자동화_데이터')
    
    # Ensure base directory exists
    os.makedirs(base_path, exist_ok=True)

    # Ensure all standard subdirectories exist
    for sub in DEFAULT_APP_DATA_SUBDIRS:
        sub_path = os.path.join(base_path, sub)
        try:
            os.makedirs(sub_path, exist_ok=True)
        except Exception:
            pass

    # Ensure unified Blog+Cafe photo root exists without shadowing legacy 블로그사진폴더
    try:
        resolve_blog_cafe_photo_dir(base_path, create=True)
    except Exception:
        pass

    # 🆕 필수 설정 파일 자동 시딩 (초기 설치 후 user_settings.txt 또는 app_settings.json이 없을 때 기본값 안전 복사)
    try:
        import shutil
        config_dir = os.path.join(base_path, 'config')
        dest_user_settings = os.path.join(config_dir, 'user_settings.txt')
        if not os.path.exists(dest_user_settings):
            src_user = get_resource_path('config/user_settings.txt')
            if not os.path.exists(src_user) and getattr(sys, 'frozen', False):
                candidate = os.path.join(os.path.dirname(sys.executable), 'config', 'user_settings.txt')
                if os.path.exists(candidate):
                    src_user = candidate
            if os.path.exists(src_user):
                shutil.copy2(src_user, dest_user_settings)
                print(f"✅ 기본 user_settings.txt 자동 시딩 완료: {dest_user_settings}")

        dest_app_settings = os.path.join(config_dir, 'app_settings.json')
        if not os.path.exists(dest_app_settings):
            src_app = get_resource_path('config/app_settings.json')
            if not os.path.exists(src_app) and getattr(sys, 'frozen', False):
                candidate = os.path.join(os.path.dirname(sys.executable), 'config', 'app_settings.json')
                if os.path.exists(candidate):
                    src_app = candidate
            if os.path.exists(src_app):
                shutil.copy2(src_app, dest_app_settings)
                print(f"✅ 기본 app_settings.json 자동 시딩 완료: {dest_app_settings}")
    except Exception as ex_seed:
        pass

    return base_path

def get_log_dir() -> str:
    path = os.path.join(get_app_data_dir(), 'logs')
    os.makedirs(path, exist_ok=True)
    return path

def get_config_dir() -> str:
    path = os.path.join(get_app_data_dir(), 'config')
    os.makedirs(path, exist_ok=True)
    return path

def get_data_dir() -> str:
    path = os.path.join(get_app_data_dir(), 'data')
    os.makedirs(path, exist_ok=True)
    return path

def get_resource_path(relative_path: str) -> str:
    """Resolve read-only resources across macOS .app Resources, Windows onedir, PyInstaller _MEIPASS, and dev mode."""
    rel = str(relative_path or "").lstrip("/\\")
    candidates = []

    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if sys.platform == "darwin" and "Contents/MacOS" in exe_dir:
            candidates.append(os.path.join(os.path.dirname(exe_dir), "Resources"))
        candidates.append(exe_dir)
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(meipass)
    else:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates.append(project_root)
        candidates.append(os.path.abspath("."))

    deduped = []
    for base in candidates:
        if base and base not in deduped:
            deduped.append(base)

    for base in deduped:
        full = os.path.join(base, rel) if rel else base
        if os.path.exists(full):
            return full

    primary = deduped[0] if deduped else os.path.abspath(".")
    return os.path.join(primary, rel) if rel else primary

def get_app_settings_path() -> str:
    """Returns the path to the main application settings file."""
    return os.path.join(get_config_dir(), 'app_settings.json')

def get_ai_settings_path() -> str:
    """AI 설정 파일(ai_settings.txt)의 전체 경로를 반환합니다."""
    return os.path.join(get_config_dir(), 'ai_settings.txt')

def get_gpt_settings_path() -> str:
    """(Deprecated) 하위 호환성을 위해 유지"""
    return os.path.join(get_config_dir(), 'gpt_settings.txt')

def get_api_key_path() -> str:
    """Returns the path to the API key file."""
    return os.path.join(get_config_dir(), 'api_key.json')

def get_user_settings_path() -> str:
    """Returns the path to the user settings file."""
    return os.path.join(get_config_dir(), 'user_settings.txt')

def get_custom_prompts_path() -> str:
    """Returns the path to the custom prompts file."""
    return os.path.join(get_config_dir(), 'custom_prompts.txt')
