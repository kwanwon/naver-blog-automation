# -*- coding: utf-8 -*-
"""Standalone Flet custom Shorts editor window and automatic blog-to-Shorts series popup."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
from typing import Any, Callable, Dict, List, Optional, Sequence

import flet as ft
from PIL import Image, ImageOps

from modules.sns.bgm_generator import ensure_default_bgms, list_bgm_catalog
from modules.sns.blog_to_shorts import (
    approve_and_publish_draft,
    dismiss_draft,
    enqueue_shorts_draft,
    load_draft_queue,
    update_draft_storyboard,
)
from modules.sns.card_renderer import build_thumbnail_series_texts, render_thumbnail_card
from modules.sns.media_utils import (
    IMAGE_EXTS,
    MOTION_EXTS,
    VIDEO_EXTS,
    detect_media_type,
    pick_files_cross_platform,
)
from modules.sns.models import (
    DEFAULT_SPEECH_RATE,
    SPEECH_RATE_OPTIONS,
    RenderConfig,
    SceneItem,
    ShortsStoryboard,
    format_speech_rate_key,
    speech_rate_to_speed_preset,
)
from modules.sns.privacy_blur import (
    get_original_photo_path,
    is_visual_card_path,
    prepare_safe_thumbnail_source,
    protect_image_privacy,
)
from modules.sns.publish_scheduler import (
    default_platforms_for_source_type,
    get_track_publish_policies,
    schedule_drafts_in_order,
    schedule_news_drafts_in_order,
)
from modules.sns.shorts_maker import parse_iso_date
from modules.sns.shorts_pipeline import (
    compress_storyboard_to_target_duration,
    estimate_storyboard_duration,
    has_mismatched_duration_phrase,
    render_storyboard,
    resolve_bgm_selection,
)
from modules.sns.sns_dispatcher import publish_video_to_platforms
from modules.sns.storage_cleanup import (
    _is_path_inside_dir,
    build_readable_output_filename,
    remove_managed_output_artifacts,
)
from modules.sns.token_store import get_connection_status
from modules.sns.tts_narrator import VOICE_PROFILES, resolve_effective_speech_rate
from modules.sns.two_track_automator import get_shorts_speech_rate
from modules.sns.youtube_uploader import upload_youtube_short
from utils.path_utils import get_app_data_dir

_VALID_SNS_PLATFORMS = ("youtube", "instagram", "facebook")
VALID_EDITOR_MODES = ("shorts", "reel", "news")
_POPPED_DRAFT_IDS: set[str] = set()
_POPPED_LOCK = threading.Lock()


def mark_draft_popup_shown(draft_ids: Sequence[str]) -> None:
    """Record draft IDs that already triggered a popup/editor so the background poller won't double-open."""
    with _POPPED_LOCK:
        for raw_id in (draft_ids or ()):
            clean = str(raw_id or "").strip()
            if clean:
                _POPPED_DRAFT_IDS.add(clean)


def was_draft_popup_shown(draft_id: str) -> bool:
    clean = str(draft_id or "").strip()
    if not clean:
        return False
    with _POPPED_LOCK:
        return clean in _POPPED_DRAFT_IDS


def is_news_editor_item(item: Optional[Dict[str, Any]], sb: Optional[ShortsStoryboard] = None) -> bool:
    """Return True if an editor session item belongs to isolated News mode (must never touch Dojang SNS)."""
    st = str((item or {}).get("source_type") or "").strip().lower()
    if st == "news":
        return True
    target_sb = sb if sb is not None else (item or {}).get("sb")
    if target_sb is not None:
        return str(getattr(target_sb, "theme", "") or "").strip().lower() == "news"
    sb_dict = (item or {}).get("storyboard")
    if isinstance(sb_dict, dict):
        return str(sb_dict.get("theme") or "").strip().lower() == "news"
    return False


def is_reel_editor_item(item: Optional[Dict[str, Any]], sb: Optional[ShortsStoryboard] = None) -> bool:
    """Return True if an editor session item belongs to Field/Drive Reel video mode."""
    st = str((item or {}).get("source_type") or "").strip().lower()
    if st in ("field_reel", "drive_reel"):
        return True
    target_sb = sb if sb is not None else (item or {}).get("sb")
    return bool(target_sb is not None and str(getattr(target_sb, "theme", "") or "").strip().lower() == "reel")


def resolve_editor_mode(
    item: Optional[Dict[str, Any]] = None,
    sb: Optional[ShortsStoryboard] = None,
    forced_mode: str = "",
) -> str:
    """Classify an editor session into one of 3 dedicated modes: 'news', 'reel', or 'shorts'."""
    if is_news_editor_item(item, sb):
        return "news"
    if is_reel_editor_item(item, sb):
        return "reel"
    fm = str(forced_mode or "").strip().lower()
    if fm in VALID_EDITOR_MODES:
        return fm
    return "shorts"


EDITOR_MODE_META: Dict[str, Dict[str, Any]] = {
    "shorts": {
        "window_title": "✏️ 도장 AI 숏츠 에디터",
        "header": "✏️ 도장 AI 숏츠 에디터 (사진 · AI 성우)",
        "color": ft.Colors.INDIGO_900,
        "settings_title": "1) 제목 · 훅 · 성우 · BGM 설정",
        "scenes_title": "2) 장면별 사진·영상 · 자막 · 성우 대본 편집",
        "preview_title": "9:16 숏츠 커버 미리보기",
        "summary_title": "📄 전체 성우 대본 미리보기",
        "upload_title": "바로 SNS 업로드",
    },
    "reel": {
        "window_title": "📸 현장 릴스 영상 에디터",
        "header": "📸 현장 릴스 영상 에디터 (동영상 하이라이트 · 현장음+BGM)",
        "color": ft.Colors.PINK_900,
        "settings_title": "1) 릴스 제목 · 프리셋 · 색감 · BGM 설정",
        "scenes_title": "2) 하이라이트 영상 컷 · 구간 · 슬로우 · 줌 편집",
        "preview_title": "9:16 릴스 프레임 미리보기",
        "summary_title": "🎞️ 릴스 타임라인 요약 (성우 OFF)",
        "upload_title": "릴스 업로드 채널 선택",
    },
    "news": {
        "window_title": "📰 뉴스 · 제보 브리핑 에디터",
        "header": "📰 뉴스 · 제보 브리핑 에디터 (뉴스 전용 유튜브 · 도장 분리)",
        "color": ft.Colors.RED_900,
        "settings_title": "1) 뉴스 제목 · 팩트체크 · 보도 성우 설정",
        "scenes_title": "2) 뉴스 컷 · 자료 출처 · 보도 대본 편집",
        "preview_title": "9:16 뉴스 커버 미리보기",
        "summary_title": "📄 뉴스 보도 대본 미리보기",
        "upload_title": "📺 뉴스 전용 유튜브 업로드",
    },
}


def resolve_editor_initial_platforms(
    item: Optional[Dict[str, Any]],
    sb: Optional[ShortsStoryboard] = None,
) -> List[str]:
    """Resolve initial Dojang SNS checkboxes for an editor item, honoring preferred/scheduled platforms."""
    if is_news_editor_item(item, sb):
        return []
    for key in ("preferred_platforms", "scheduled_platforms"):
        raw = (item or {}).get(key)
        if isinstance(raw, (list, tuple)):
            cleaned: List[str] = []
            for p in raw:
                v = str(p or "").strip().lower()
                if v in _VALID_SNS_PLATFORMS and v not in cleaned:
                    cleaned.append(v)
            if cleaned:
                return cleaned
    target_sb = sb if sb is not None else (item or {}).get("sb")
    sb_theme = str(getattr(target_sb, "theme", "") or "").strip().lower() if target_sb is not None else ""
    src_type = str((item or {}).get("source_type") or ("field_reel" if sb_theme == "reel" else "studio"))
    return default_platforms_for_source_type(src_type)


_SHORTS_THEME_OPTIONS = [
    ("action", "⚡ 파워 액션"),
    ("kids", "🎉 키즈·활기"),
    ("series", "📚 시리즈·티칭"),
]

_THEME_OPTIONS = [
    ("action", "⚡ 파워 액션"),
    ("news", "🔥 이슈·뉴스"),
    ("kids", "🎉 키즈·활기"),
    ("series", "📚 시리즈·티칭"),
    ("reel", "📸 현장 릴스 (인스타·페북)"),
]

_REEL_PRESET_OPTIONS = [
    ("auto", "🤖 자동 감지"),
    ("action_match", "🔥 대련·대회·파워 액션"),
    ("kids_play", "🎉 키즈·활기 수련"),
    ("growth_warm", "💛 성장·감동·심사"),
]

_COLOR_GRADE_OPTIONS = [
    ("", "원본 색감"),
    ("cinema_punch", "🎬 시네마 펀치 (대련 추천)"),
    ("warm_bright", "☀️ 웜 브라이트 (유치부/수련)"),
    ("clean_film", "🎞️ 클린 필름 (심사/기록)"),
]

_SPEED_FACTOR_OPTIONS = [
    ("1.0", "1.0x 정상"),
    ("0.6", "0.6x 슬로우"),
    ("0.45", "0.45x 극슬로우"),
    ("1.25", "1.25x 빠르게"),
]

_VIDEO_ZOOM_OPTIONS = [
    ("1.0", "1.0x 원본"),
    ("1.3", "1.3x 살짝 확대"),
    ("1.6", "1.6x 클로즈업"),
    ("1.8", "1.8x 대회 추천"),
    ("2.0", "2.0x 강확대"),
    ("2.3", "2.3x 근접"),
]

_MOTION_OPTIONS = [
    ("zoom_punch", "줌펀치 (임팩트)"),
    ("pan_diag_tl_br", "대각선 이동 ↘"),
    ("pan_diag_tr_bl", "대각선 이동 ↙"),
    ("zoom_in", "줌인 (확대)"),
    ("zoom_out", "줌아웃 (축소)"),
    ("pan_left", "좌측 이동"),
    ("pan_right", "우측 이동"),
    ("none", "고정"),
]

_DURATION_OPTIONS = ["1.8", "2.0", "2.5", "3.0", "3.5", "4.0", "5.0", "6.0", "7.5", "8.5", "9.0"]


def _open_path_in_os(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
    elif sys.platform == "win32":
        os.startfile(os.path.normpath(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", path])


def _open_containing_folder(file_path: str) -> None:
    if not file_path or not os.path.exists(file_path):
        return
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", file_path])
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(file_path)])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(file_path)])


def _safe_page_update(page: Any) -> None:
    try:
        page.update()
    except Exception:
        pass


def _notify(page: Any, msg: str, color: str = ft.Colors.TEAL_700) -> None:
    try:
        sb = ft.SnackBar(ft.Text(msg, color=ft.Colors.WHITE), bgcolor=color)
        page.open(sb)
        return
    except Exception:
        pass
    try:
        page.snack_bar = ft.SnackBar(ft.Text(msg, color=ft.Colors.WHITE), bgcolor=color)
        page.snack_bar.open = True
        page.update()
    except Exception:
        pass


def _open_dialog(page: Any, dlg: ft.AlertDialog) -> None:
    try:
        page.open(dlg)
        return
    except Exception:
        pass
    try:
        page.dialog = dlg
        dlg.open = True
        page.update()
    except Exception:
        pass


def _close_dialog(page: Any, dlg: ft.AlertDialog) -> None:
    try:
        page.close(dlg)
        return
    except Exception:
        pass
    try:
        dlg.open = False
        page.update()
    except Exception:
        pass


_SNS_DIALOG_LABELS = {
    "youtube": "🎬 유튜브 숏츠",
    "youtube_news": "📺 뉴스 유튜브 (스포츠 팩트TV)",
    "instagram": "📸 인스타 릴스",
    "facebook": "📘 페이스북",
}


def show_upload_result_dialog(
    page: Any,
    title: str,
    pub_res: Optional[Dict[str, Any]] = None,
    error_msg: str = "",
) -> Optional[ft.AlertDialog]:
    """Show a clear modal popup summarizing SNS upload results with direct verification links."""
    if page is None:
        return None

    res = pub_res if isinstance(pub_res, dict) else {}
    succeeded = [str(p).strip().lower() for p in (res.get("succeeded") or []) if str(p).strip()]
    failed = [str(p).strip().lower() for p in (res.get("failed") or []) if str(p).strip()]
    results_map = res.get("results") if isinstance(res.get("results"), dict) else {}
    clean_err = str(error_msg or "").strip()

    if clean_err or not succeeded:
        hdr_text = "❌ SNS 업로드 실패"
        hdr_color = ft.Colors.RED_800
    elif failed:
        hdr_text = "⚠️ SNS 일부 업로드 완료 (실패 항목 확인)"
        hdr_color = ft.Colors.ORANGE_800
    else:
        hdr_text = "✅ SNS 업로드 완료!"
        hdr_color = ft.Colors.GREEN_800

    ordered_plats: List[str] = []
    for p in ("youtube", "youtube_news", "instagram", "facebook"):
        if p in succeeded or p in failed or p in results_map:
            ordered_plats.append(p)
    for k in results_map.keys():
        kl = str(k).strip().lower()
        if kl and kl not in ordered_plats:
            ordered_plats.append(kl)

    rows: List[ft.Control] = [
        ft.Text(
            f"영상 제목: {str(title or '라이온 숏츠').strip()}",
            size=13,
            weight=ft.FontWeight.BOLD,
            color=ft.Colors.BLUE_GREY_900,
        )
    ]

    for plat in ordered_plats:
        lbl = _SNS_DIALOG_LABELS.get(plat, plat)
        p_info = results_map.get(plat) if isinstance(results_map.get(plat), dict) else {}
        url = str(p_info.get("url") or "").strip()
        p_err = str(p_info.get("error") or "").strip()
        is_ok = plat in succeeded and not p_err

        card_controls: List[ft.Control] = [
            ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text(
                        f"{'✅' if is_ok else '❌'} {lbl} — {'게시 완료' if is_ok else '업로드 실패'}",
                        size=13,
                        weight=ft.FontWeight.BOLD,
                        color=ft.Colors.GREEN_800 if is_ok else ft.Colors.RED_700,
                        expand=True,
                    ),
                    *(
                        [
                            ft.ElevatedButton(
                                "🔗 바로 확인",
                                icon=ft.Icons.OPEN_IN_NEW,
                                bgcolor=ft.Colors.BLUE_700,
                                color=ft.Colors.WHITE,
                                height=32,
                                on_click=lambda _, u=url: webbrowser.open(u),
                            )
                        ]
                        if (is_ok and url)
                        else []
                    ),
                ],
            )
        ]
        if is_ok and url:
            card_controls.append(
                ft.Text(url, size=11, color=ft.Colors.BLUE_800, selectable=True)
            )
        elif p_err:
            card_controls.append(
                ft.Text(p_err, size=11, color=ft.Colors.RED_700, selectable=True)
            )

        rows.append(
            ft.Container(
                padding=10,
                border_radius=8,
                bgcolor=ft.Colors.GREEN_50 if is_ok else ft.Colors.RED_50,
                border=ft.border.all(1, ft.Colors.GREEN_200 if is_ok else ft.Colors.RED_200),
                content=ft.Column(spacing=4, controls=card_controls),
            )
        )

    if clean_err:
        rows.append(
            ft.Container(
                padding=10,
                border_radius=8,
                bgcolor=ft.Colors.RED_50,
                border=ft.border.all(1, ft.Colors.RED_200),
                content=ft.Text(clean_err, size=12, color=ft.Colors.RED_800, selectable=True),
            )
        )

    rows.append(
        ft.Text(
            "모든 업로드 기록은 메인 앱 [📋 최근 SNS 업로드 내역]에도 자동 저장됩니다.",
            size=11,
            color=ft.Colors.BLUE_GREY_600,
        )
    )

    dlg = ft.AlertDialog(
        modal=True,
        title=ft.Text(hdr_text, weight=ft.FontWeight.BOLD, size=16, color=hdr_color),
        content=ft.Container(
            width=540,
            content=ft.Column(tight=True, spacing=8, controls=rows, scroll=ft.ScrollMode.AUTO),
        ),
        actions=[],
    )
    dlg.actions = [
        ft.ElevatedButton("닫기", bgcolor=ft.Colors.BLUE_GREY_700, color=ft.Colors.WHITE, on_click=lambda _: _close_dialog(page, dlg)),
    ]
    _open_dialog(page, dlg)
    return dlg


def _get_temp_dir() -> str:
    d = os.path.join(get_app_data_dir(), "temp")
    os.makedirs(d, exist_ok=True)
    return d


def _get_outputs_dir() -> str:
    d = os.path.join(get_app_data_dir(), "sns_outputs")
    os.makedirs(d, exist_ok=True)
    return d


def _pil_to_base64_jpeg(pil_img: Image.Image, max_size: tuple[int, int] = (432, 768), quality: int = 85) -> str:
    """Encode a PIL image as a compact JPEG base64 string for Unicode-safe Flet display."""
    copy_img = pil_img.copy()
    copy_img.thumbnail(max_size, Image.Resampling.LANCZOS)
    if copy_img.mode != "RGB":
        copy_img = copy_img.convert("RGB")
    buf = io.BytesIO()
    copy_img.save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _file_to_base64_jpeg(path: str, max_size: tuple[int, int] = (144, 204), quality: int = 80) -> str:
    """Load an image file with EXIF rotation applied and return a base64 JPEG string."""
    if not path or not os.path.isfile(path):
        return ""
    try:
        with Image.open(path) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            return _pil_to_base64_jpeg(img, max_size=max_size, quality=quality)
    except Exception:
        return ""


def _extract_video_frame_pil(video_path: str, sec: float = 0.0) -> Optional[Image.Image]:
    """Extract a single RGB PIL frame from a video file at timestamp sec (cross-platform, handle-safe)."""
    if not video_path or not os.path.isfile(video_path):
        return None
    cap = None
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return None
        ok = False
        frame = None
        if sec > 0.0:
            cap.set(cv2.CAP_PROP_POS_MSEC, float(sec) * 1000.0)
            ok, frame = cap.read()
        if not ok or frame is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        if not ok or frame is None:
            return None
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return Image.fromarray(rgb)
    except Exception:
        return None
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


def _video_frame_to_base64_jpeg(
    video_path: str,
    sec: float = 0.0,
    max_size: tuple[int, int] = (144, 204),
    quality: int = 80,
) -> str:
    """Extract a video frame at sec and return a compact JPEG base64 string for Flet thumbnails."""
    pil_img = _extract_video_frame_pil(video_path, sec=sec)
    if pil_img is None:
        return ""
    try:
        return _pil_to_base64_jpeg(pil_img, max_size=max_size, quality=quality)
    except Exception:
        return ""


def launch_shorts_editor_window(
    draft_id: str = "",
    storyboard: Optional[ShortsStoryboard] = None,
    series_storyboards: Optional[List[ShortsStoryboard]] = None,
    page: Any = None,
    editor_mode: str = "",
) -> bool:
    """Launch the dedicated 3-mode editor (shorts / reel / news) in a detached window or wide modal."""
    clean_did = str(draft_id or "").strip()
    if clean_did:
        mark_draft_popup_shown([clean_did])
    norm_mode = str(editor_mode or "").strip().lower()
    if norm_mode not in VALID_EDITOR_MODES:
        norm_mode = ""
    session_path = ""

    if not clean_did:
        items: List[ShortsStoryboard] = []
        if series_storyboards:
            items = [sb for sb in series_storyboards if isinstance(sb, ShortsStoryboard)]
        elif storyboard is not None:
            items = [storyboard]
        if items and not norm_mode:
            norm_mode = resolve_editor_mode(None, items[0])
        if items:
            session_path = os.path.join(_get_temp_dir(), f"shorts_editor_session_{int(time.time())}.json")
            with open(session_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "editor_mode": norm_mode or resolve_editor_mode(None, items[0]),
                        "storyboards": [sb.to_dict() for sb in items],
                        "active_index": 0,
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
    elif not norm_mode:
        try:
            q_match = next((d for d in load_draft_queue() if d.get("draft_id") == clean_did), None)
            if q_match is not None:
                sb_dict = q_match.get("storyboard") if isinstance(q_match.get("storyboard"), dict) else {}
                norm_mode = resolve_editor_mode(
                    q_match,
                    ShortsStoryboard.from_dict(sb_dict) if sb_dict else None,
                )
        except Exception:
            pass

    eff_mode = norm_mode if norm_mode in VALID_EDITOR_MODES else "shorts"

    if not getattr(sys, "frozen", False):
        project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        cmd = [sys.executable, "-m", "modules.sns.shorts_editor_window"]
        if clean_did:
            cmd.extend(["--draft-id", clean_did])
        elif session_path:
            cmd.extend(["--session-file", session_path])
        if eff_mode:
            cmd.extend(["--mode", eff_mode])

        sub_env = os.environ.copy()
        sub_env["LION_EDITOR_SUBPROCESS"] = "1"
        popen_kwargs: Dict[str, Any] = {
            "cwd": project_root,
            "env": sub_env,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(cmd, **popen_kwargs)
        print(f"[Step 2] [ShortsEditor] 독립 커스텀 에디터 새 창 실행 완료 (mode={eff_mode}, draft_id={clean_did or '-'})")
        return True

    if page is not None:
        editor_ctrl = build_shorts_editor_view(
            page,
            draft_id=clean_did,
            session_file=session_path,
            editor_mode=eff_mode,
        )

        def _close_modal(_e=None) -> None:
            cleanup_fn = getattr(editor_ctrl, "data", None)
            if callable(cleanup_fn):
                try:
                    cleanup_fn()
                except Exception:
                    pass
            _close_dialog(page, dlg)

        modal_meta = EDITOR_MODE_META.get(eff_mode, EDITOR_MODE_META["shorts"])
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(modal_meta["window_title"], weight=ft.FontWeight.BOLD, color=modal_meta["color"]),
            content=ft.Container(width=1060, height=680, content=editor_ctrl),
            actions=[ft.TextButton("닫기", on_click=_close_modal)],
        )
        _open_dialog(page, dlg)
        return True

    return False


def build_shorts_editor_view(
    page: ft.Page,
    draft_id: str = "",
    session_file: str = "",
    queue_path: Optional[str] = None,
    config_path: Optional[str] = None,
    editor_mode: str = "",
) -> ft.Control:
    """Build the 2-column 3-mode editor view (shorts / reel / news) with live previews, render, and upload."""
    try:
        ensure_default_bgms()
    except Exception as bgm_init_err:
        print(f"[Step 1] [ShortsEditor] 기본 BGM 초기화 건너뜀: {bgm_init_err}")
    bgm_catalog = list_bgm_catalog()

    # Session items: [{"draft_id": str, "source_type": str, "output_mp4": str, "thumbnail_path": str, "sb": ShortsStoryboard}]
    session_items: List[Dict[str, Any]] = []
    active_idx = 0
    session_mode = ""

    clean_did = str(draft_id or "").strip()
    clean_sfile = str(session_file or "").strip()
    req_mode = str(editor_mode or "").strip().lower()
    if req_mode not in VALID_EDITOR_MODES:
        req_mode = ""

    if clean_did:
        queue = load_draft_queue(queue_path=queue_path)
        primary = next((d for d in queue if d.get("draft_id") == clean_did), None)
        if primary is not None:
            primary_is_news = is_news_editor_item(primary)
            series_key = str(primary.get("series_name") or "").strip()
            if series_key:
                siblings = [
                    d
                    for d in queue
                    if str(d.get("series_name") or "").strip() == series_key
                    and is_news_editor_item(d) == primary_is_news
                    and d.get("status") in ("pending_approval", "scheduled", "failed", "partial_failed")
                ]
                if all(d.get("draft_id") != clean_did for d in siblings):
                    siblings.insert(0, primary)
                siblings.sort(key=lambda d: (int(d.get("episode_number") or 0), str(d.get("draft_id") or "")))
                picked_list = siblings
            else:
                picked_list = [primary]

            for idx, d in enumerate(picked_list):
                if d.get("draft_id") == clean_did:
                    active_idx = idx
                session_items.append(
                    {
                        "draft_id": str(d.get("draft_id") or ""),
                        "status": str(d.get("status") or "pending_approval"),
                        "needs_custom_setup": bool(d.get("needs_custom_setup", False) or d.get("status") == "needs_setup"),
                        "source_type": str(d.get("source_type") or "blog"),
                        "source_media_paths": list(d.get("source_media_paths") or []),
                        "custom_focus_athlete": str(d.get("custom_focus_athlete") or ""),
                        "parsed_filename_meta": dict(d.get("parsed_filename_meta") or {}),
                        "preferred_platforms": list(d.get("preferred_platforms") or []),
                        "scheduled_platforms": list(d.get("scheduled_platforms") or []),
                        "output_mp4": str(d.get("output_mp4") or ""),
                        "thumbnail_path": str(d.get("thumbnail_path") or ""),
                        "rendered_bgm_path": str(d.get("rendered_bgm_path") or ""),
                        "dirty_since_render": False,
                        "sb": ShortsStoryboard.from_dict(d.get("storyboard") or {}),
                    }
                )

    if not session_items and clean_sfile and os.path.isfile(clean_sfile):
        try:
            with open(clean_sfile, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if isinstance(payload, dict):
                sm = str(payload.get("editor_mode") or "").strip().lower()
                if sm in VALID_EDITOR_MODES:
                    session_mode = sm
            raw_sbs = payload.get("storyboards") if isinstance(payload, dict) else []
            for raw_sb in (raw_sbs or []):
                if isinstance(raw_sb, dict):
                    loaded_sb = ShortsStoryboard.from_dict(raw_sb)
                    inferred_src = (
                        "news"
                        if loaded_sb.theme == "news"
                        else ("field_reel" if loaded_sb.theme == "reel" else "studio")
                    )
                    session_items.append(
                        {
                            "draft_id": "",
                            "source_type": inferred_src,
                            "output_mp4": "",
                            "thumbnail_path": "",
                            "sb": loaded_sb,
                        }
                    )
            active_idx = max(0, min(int((payload or {}).get("active_index") or 0), max(0, len(session_items) - 1)))
        except Exception:
            pass

    forced_mode = req_mode or session_mode

    if not session_items and not clean_did and not clean_sfile:
        raw_pending = [
            d
            for d in load_draft_queue(queue_path=queue_path)
            if d.get("status") in ("needs_setup", "pending_approval", "scheduled", "failed", "partial_failed")
        ]
        if forced_mode == "reel":
            pending = [d for d in raw_pending if str(d.get("source_type") or "").strip().lower() in ("field_reel", "drive_reel")]
        elif forced_mode == "news":
            pending = [d for d in raw_pending if str(d.get("source_type") or "").strip().lower() == "news"]
        else:
            pending = [
                d
                for d in raw_pending
                if str(d.get("source_type") or "").strip().lower() not in ("news", "field_reel", "drive_reel")
            ]
        if pending:
            first_series = str(pending[0].get("series_name") or "").strip()
            if first_series:
                group = [d for d in pending if str(d.get("series_name") or "").strip() == first_series]
                group.sort(key=lambda d: int(d.get("episode_number") or 0))
            else:
                group = [pending[0]]
            for d in group:
                session_items.append(
                    {
                        "draft_id": str(d.get("draft_id") or ""),
                        "status": str(d.get("status") or "pending_approval"),
                        "needs_custom_setup": bool(d.get("needs_custom_setup", False) or d.get("status") == "needs_setup"),
                        "source_type": str(d.get("source_type") or "blog"),
                        "source_media_paths": list(d.get("source_media_paths") or []),
                        "custom_focus_athlete": str(d.get("custom_focus_athlete") or ""),
                        "parsed_filename_meta": dict(d.get("parsed_filename_meta") or {}),
                        "preferred_platforms": list(d.get("preferred_platforms") or []),
                        "scheduled_platforms": list(d.get("scheduled_platforms") or []),
                        "output_mp4": str(d.get("output_mp4") or ""),
                        "thumbnail_path": str(d.get("thumbnail_path") or ""),
                        "sb": ShortsStoryboard.from_dict(d.get("storyboard") or {}),
                    }
                )

    def _make_blank_item_for_mode(mode_name: str) -> Dict[str, Any]:
        m_val = str(mode_name or "shorts").strip().lower()
        if m_val == "reel":
            return {
                "draft_id": "",
                "source_type": "field_reel",
                "preferred_platforms": ["youtube", "instagram", "facebook"],
                "output_mp4": "",
                "thumbnail_path": "",
                "sb": ShortsStoryboard(
                    mode="auto",
                    theme="reel",
                    voice_style="none",
                    bgm_path="auto",
                    title="새 현장 릴스 #Reels",
                    hook_text="",
                    thumbnail_title="",
                    ending_cta="",
                    hashtags=["합기도", "라이온체육관", "릴스"],
                    scenes=[],
                ),
            }
        if m_val == "news":
            return {
                "draft_id": "",
                "source_type": "news",
                "output_mp4": "",
                "thumbnail_path": "",
                "sb": ShortsStoryboard(
                    mode="semi",
                    theme="news",
                    voice_style="gemini_news" if "gemini_news" in VOICE_PROFILES else "gemini_bright_f",
                    bgm_path="auto",
                    title="새 합기도 뉴스 #Shorts",
                    hook_text="뉴스 핵심 훅 문구",
                    thumbnail_title="뉴스 *핵심* 제목",
                    ending_cta="",
                    hashtags=["합기도", "뉴스", "Shorts"],
                    scenes=[],
                ),
            }
        return {
            "draft_id": "",
            "source_type": "manual",
            "output_mp4": "",
            "thumbnail_path": "",
            "sb": ShortsStoryboard(
                mode="semi",
                theme="action",
                voice_style="gemini_story",
                title="새 라이온 숏츠 #Shorts",
                hook_text="여기에 상단 훅 문구 입력",
                thumbnail_title="커버 *핵심* 문구",
                ending_cta="궁금한 점은 댓글로 남겨주세요!",
                hashtags=["합기도", "라이온체육관", "쇼츠"],
                scenes=[],
                render=RenderConfig(use_seasonal_intro=True),
            ),
        }

    if not session_items:
        session_items.append(_make_blank_item_for_mode(forced_mode))

    state: Dict[str, Any] = {
        "items": session_items,
        "active_idx": active_idx,
        "replace_scene_idx": -1,
        "busy": False,
        "preview_img_path": "",
        "loading_ui": False,
    }

    def _current_item() -> Dict[str, Any]:
        return state["items"][state["active_idx"]]

    def _current_sb() -> ShortsStoryboard:
        return _current_item()["sb"]

    def _current_mode() -> str:
        return resolve_editor_mode(_current_item(), _current_sb(), forced_mode=forced_mode)

    def _resolve_item_target_date(target_item: Dict[str, Any], draft_id_val: str) -> Any:
        raw_s = str(target_item.get("scheduled_publish_at") or "").strip()
        if not raw_s and draft_id_val:
            try:
                live_d = next((d for d in load_draft_queue(queue_path=queue_path) if d.get("draft_id") == draft_id_val), None)
                if live_d:
                    raw_s = str(live_d.get("scheduled_publish_at") or "").strip()
            except Exception:
                raw_s = ""
        return parse_iso_date(raw_s)

    video_frame_cache: Dict[tuple, str] = {}

    def _get_video_thumb_b64(path: str, sec: float = 0.0, max_size: tuple[int, int] = (144, 204)) -> str:
        key = (str(path or ""), round(max(0.0, float(sec or 0.0)), 1), max_size)
        if key in video_frame_cache:
            return video_frame_cache[key]
        b64 = _video_frame_to_base64_jpeg(path, sec=sec, max_size=max_size, quality=80)
        if b64:
            video_frame_cache[key] = b64
        return b64

    # --- Controls ---
    ep_switcher_row = ft.Row([], spacing=6, wrap=True)
    header_title_text = ft.Text(
        "✏️ 도장 AI 숏츠 에디터 (사진 · AI 성우)",
        size=17,
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.INDIGO_900,
    )
    header_sub_text = ft.Text("", size=12, color=ft.Colors.TEAL_800)
    settings_title_text = ft.Text("1) 제목 · 훅 · 성우 · BGM 설정", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900)
    scenes_title_text = ft.Text("2) 장면별 사진·영상 · 자막 · 성우 대본 편집", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900)
    preview_title_text = ft.Text("9:16 숏츠 커버 미리보기", size=14, weight=ft.FontWeight.BOLD)
    summary_title_text = ft.Text("📄 전체 성우 대본 미리보기", size=13, weight=ft.FontWeight.BOLD)
    upload_title_text = ft.Text("바로 SNS 업로드", size=13, weight=ft.FontWeight.BOLD)

    news_fact_banner_text = ft.Text("", size=11, color=ft.Colors.RED_900, selectable=True)
    news_fact_banner = ft.Container(
        visible=False,
        padding=10,
        border_radius=8,
        bgcolor=ft.Colors.RED_50,
        border=ft.border.all(1, ft.Colors.RED_200),
        content=news_fact_banner_text,
    )

    reel_custom_banner_text = ft.Text(
        "🎯 선수(청/홍)·제목·줌을 지정하고 [✨ AI 자동 구성 & 영상 만들기]를 누르면 맞춤 하이라이트가 완성됩니다.",
        size=12,
        weight=ft.FontWeight.W_600,
        color=ft.Colors.PINK_900,
    )
    reel_custom_memo_field = ft.TextField(
        label="제목 / 선수·부별 메모 (예: 여자대학일반부 밴텀급 홍 이예린 하이라이트)",
        text_size=12,
        dense=True,
    )
    reel_custom_focus_dd = ft.Dropdown(
        label="주인공 선수",
        value="",
        width=165,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("", "🎯 자동 (균형)"),
            ft.dropdown.Option("blue", "🔵 청선수 집중"),
            ft.dropdown.Option("red", "🔴 홍선수 집중"),
        ],
    )
    reel_custom_zoom_dd = ft.Dropdown(
        label="화면 확대(줌)",
        value="0",
        width=175,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("0", "🔍 자동 스마트 줌 (추천)"),
            ft.dropdown.Option("1.6", "1.6x 클로즈업"),
            ft.dropdown.Option("1.8", "1.8x 대회 추천"),
            ft.dropdown.Option("2.0", "2.0x 강확대"),
            ft.dropdown.Option("1.0", "1.0x 원본 그대로"),
        ],
    )
    reel_custom_parts_dd = ft.Dropdown(
        label="제작 편수",
        value="1",
        width=155,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("1", "🎬 1편 단편 (추천)"),
            ft.dropdown.Option("2", "🎞️ 1~2부 분할"),
        ],
    )
    btn_reel_ai_rebuild = ft.ElevatedButton(
        text="✨ 이 설정으로 AI 하이라이트 자동 구성 & 영상 만들기",
        icon=ft.Icons.AUTO_AWESOME,
        bgcolor=ft.Colors.PINK_700,
        color=ft.Colors.WHITE,
        height=40,
    )
    reel_custom_setup_panel = ft.Container(
        visible=False,
        padding=12,
        border_radius=10,
        bgcolor=ft.Colors.AMBER_50,
        border=ft.border.all(1.5, ft.Colors.PINK_300),
        content=ft.Column(
            spacing=8,
            controls=[
                reel_custom_banner_text,
                reel_custom_memo_field,
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[reel_custom_focus_dd, reel_custom_zoom_dd, reel_custom_parts_dd],
                ),
                btn_reel_ai_rebuild,
            ],
        ),
    )

    hook_field = ft.TextField(label="상단 고정 훅 문구", text_size=13, expand=True)
    title_field = ft.TextField(label="SNS 제목 (#Shorts)", text_size=13, expand=True)
    thumb_field = ft.TextField(label="커버 썸네일 문구 (*강조*)", text_size=12, expand=True)
    cta_field = ft.TextField(label="마지막 댓글 유도 문구", text_size=12, expand=True)
    tags_field = ft.TextField(label="해시태그 (공백 또는 쉼표 구분)", text_size=12)

    theme_dd = ft.Dropdown(
        label="시각 테마",
        value="action",
        width=170,
        dense=True,
        text_size=12,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _SHORTS_THEME_OPTIONS],
    )
    voice_dd = ft.Dropdown(
        label="AI 성우",
        value="gemini_story",
        width=260,
        dense=True,
        text_size=12,
        options=[ft.dropdown.Option(k, v["label"]) for k, v in VOICE_PROFILES.items()],
    )
    reel_preset_dd = ft.Dropdown(
        label="릴스 프리셋",
        value="auto",
        width=210,
        dense=True,
        text_size=12,
        visible=False,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _REEL_PRESET_OPTIONS],
    )
    color_grade_dd = ft.Dropdown(
        label="색감 보정",
        value="cinema_punch",
        width=210,
        dense=True,
        text_size=12,
        visible=False,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _COLOR_GRADE_OPTIONS],
    )
    bgm_options = [ft.dropdown.Option("auto", "🎵 자동 추천 BGM")]
    for bgm_item in bgm_catalog:
        bgm_options.append(ft.dropdown.Option(bgm_item["path"], bgm_item["label"]))
    bgm_options.append(ft.dropdown.Option("none", "🔇 BGM 끄기"))
    bgm_dd = ft.Dropdown(
        label="배경음악",
        value="auto",
        width=260,
        dense=True,
        text_size=12,
        options=bgm_options,
    )
    full_bleed_sw = ft.Switch(
        label="📱 전체화면 9:16 신버전 (전광판·포인트바 제거 + 스마트 추적 + 전환효과음)",
        value=True,
    )
    outro_sw = ft.Switch(label="마지막 도장 아웃트로 붙이기", value=False)
    seasonal_intro_sw = ft.Switch(
        label="🌅 새해 일출 인트로 붙이기 (1/1~1/7·설연휴 자동)",
        value=True,
    )
    dynamic_cut_sw = ft.Switch(label="🎞️ 긴 사진 자연스러운 왕복 무빙 (줌인→아웃·좌→우)", value=True)
    ticker_sw = ft.Switch(label="🎞️ 상단 흐르는 띠(전광판)", value=True)
    ticker_field = ft.TextField(label="상단 흐르는 띠 문구 (비우면 자동)", text_size=12, dense=True, expand=True)

    target_dur_dd = ft.Dropdown(
        label="목표 길이",
        value="0",
        width=185,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("0", "⏱️ 자동 (원본 대본)"),
            ft.dropdown.Option("25", "🔥 25초 (20~28초 · 추천)"),
            ft.dropdown.Option("30", "⚡ 30초 (초압축)"),
            ft.dropdown.Option("40", "🎯 40초 (표준)"),
            ft.dropdown.Option("55", "📺 55초 (설명형)"),
        ],
    )
    def _parse_speed_dd_rate(raw_val: Any) -> float:
        text = str(raw_val or "").strip().lower()
        if text == "fast":
            return 1.3
        if text == "slow":
            return 1.05
        if text == "normal" or not text:
            return float(get_shorts_speech_rate() or DEFAULT_SPEECH_RATE)
        try:
            parsed = float(text)
            return parsed if parsed > 0.0 else DEFAULT_SPEECH_RATE
        except (TypeError, ValueError):
            return DEFAULT_SPEECH_RATE

    speed_dd = ft.Dropdown(
        label="말속도",
        value=format_speech_rate_key(get_shorts_speech_rate()),
        width=190,
        dense=True,
        text_size=12,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in SPEECH_RATE_OPTIONS],
    )
    btn_compress = ft.ElevatedButton(
        text="✨ 목표 길이에 맞춰 AI 대본 다시 쓰기",
        icon=ft.Icons.AUTO_FIX_HIGH,
        bgcolor=ft.Colors.DEEP_ORANGE_600,
        color=ft.Colors.WHITE,
    )
    scenes_col = ft.Column([], spacing=8)

    # Right column preview + script preview + render + upload
    preview_frame = ft.Container(
        width=230,
        height=408,
        border_radius=12,
        bgcolor=ft.Colors.BLUE_GREY_900,
        alignment=ft.alignment.center,
        padding=6,
        content=ft.Text(
            "사진 장면이 추가되면\n9:16 커버 미리보기가 표시됩니다.",
            color=ft.Colors.WHITE70,
            size=12,
            text_align=ft.TextAlign.CENTER,
        ),
    )
    script_preview_text = ft.Text(
        "장면이 추가되면 전체 성우 대본이 여기에 표시됩니다.",
        size=11,
        color=ft.Colors.BLUE_GREY_800,
        selectable=True,
    )

    progress_bar = ft.ProgressBar(value=0, visible=False, color=ft.Colors.TEAL_600)
    status_text = ft.Text("편집 준비 완료 · 왼쪽에서 장면을 자유롭게 수정하세요.", size=12, color=ft.Colors.BLUE_GREY_700)

    btn_play_mp4 = ft.ElevatedButton(
        text="영상 만들고 바로 재생",
        icon=ft.Icons.PLAY_ARROW,
        bgcolor=ft.Colors.INDIGO_600,
        color=ft.Colors.WHITE,
        disabled=False,
    )
    btn_open_dir = ft.OutlinedButton(
        text="📂 완성 영상 폴더",
        icon=ft.Icons.FOLDER_OPEN,
        disabled=False,
    )
    btn_save = ft.ElevatedButton(
        "💾 초안 저장",
        icon=ft.Icons.SAVE,
        bgcolor=ft.Colors.TEAL_700,
        color=ft.Colors.WHITE,
    )
    btn_render = ft.ElevatedButton(
        "🎬 영상 렌더링",
        icon=ft.Icons.MOVIE_FILTER,
        bgcolor=ft.Colors.INDIGO_600,
        color=ft.Colors.WHITE,
    )
    btn_upload = ft.ElevatedButton(
        "🚀 SNS 업로드",
        icon=ft.Icons.CLOUD_UPLOAD,
        bgcolor=ft.Colors.BLUE_700,
        color=ft.Colors.WHITE,
    )
    btn_schedule_top = ft.ElevatedButton(
        "🗓️ 자동 순서 예약",
        icon=ft.Icons.SCHEDULE_SEND,
        bgcolor=ft.Colors.DEEP_PURPLE_700,
        color=ft.Colors.WHITE,
        tooltip="도배 방지 랜덤 간격으로 1부→2부 순서 자동 업로드 예약 (오른쪽 SNS 체크박스 기준)",
    )
    btn_schedule_draft = ft.ElevatedButton(
        text="🗓️ 자동 순서 예약",
        icon=ft.Icons.SCHEDULE_SEND,
        bgcolor=ft.Colors.DEEP_PURPLE_700,
        color=ft.Colors.WHITE,
        height=38,
    )
    btn_delete_draft = ft.OutlinedButton(
        "🗑️ 이 편 삭제",
        icon=ft.Icons.DELETE_OUTLINE,
        style=ft.ButtonStyle(color=ft.Colors.RED_700),
        tooltip="현재 초안을 대기함에서 삭제하고 초기화합니다 (마음에 안 들 때 사용)",
    )

    conn = get_connection_status(config_path=config_path)
    cb_yt = ft.Checkbox(label="🎬 유튜브", value=True)
    cb_ig = ft.Checkbox(label="📸 인스타", value=False)
    cb_fb = ft.Checkbox(label="📘 페북", value=False)
    yt_priv_dd = ft.Dropdown(
        label="유튜브 공개",
        value="public",
        width=165,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("public", "전체공개"),
            ft.dropdown.Option("unlisted", "일부공개"),
            ft.dropdown.Option("private", "비공개"),
        ],
    )
    upload_result_txt = ft.Text("", size=11, color=ft.Colors.BLUE_GREY_700)

    def _sync_fields_to_sb() -> ShortsStoryboard:
        sb = _current_sb()
        mode = _current_mode()
        sb.hook_text = (hook_field.value or "").strip()
        sb.title = (title_field.value or "").strip()
        sb.thumbnail_title = (thumb_field.value or "").strip()
        raw_tags = (tags_field.value or "").replace(",", " ").split()
        sb.hashtags = [t.strip().lstrip("#") for t in raw_tags if t.strip()]
        bgm_val = str(bgm_dd.value or "auto")
        if bgm_val == "none":
            sb.bgm_path = ""
            sb.bgm_volume = 0.0
        elif bgm_val == "auto":
            sb.bgm_path = "auto"
            if float(sb.bgm_volume or 0.0) <= 0.0:
                sb.bgm_volume = 0.30
        else:
            sb.bgm_path = bgm_val
            if float(sb.bgm_volume or 0.0) <= 0.0:
                sb.bgm_volume = 0.30

        if mode == "reel":
            sb.theme = "reel"
            sb.voice_style = "none"
            sb.ending_cta = ""
            sb.outro.enabled = False
            sb.render.show_top_ticker = False
            sb.render.reel_preset = str(reel_preset_dd.value or "auto")
            sb.render.color_grade = str(color_grade_dd.value or "")
            sb.render.use_seasonal_intro = False
        elif mode == "news":
            sb.theme = "news"
            sb.ending_cta = ""
            sb.outro.enabled = False
            sb.render.use_seasonal_intro = False
            if voice_dd.value:
                sb.voice_style = str(voice_dd.value)
            sb.render.show_top_ticker = bool(ticker_sw.value)
            sb.render.top_ticker_text = (ticker_field.value or "").strip()
            try:
                sb.render.target_duration_sec = float(target_dur_dd.value or 0.0)
            except Exception:
                sb.render.target_duration_sec = 0.0
            sr_val = _parse_speed_dd_rate(speed_dd.value)
            sb.render.speech_rate = sr_val
            sb.render.speech_speed = speech_rate_to_speed_preset(sr_val)
            sb.render.dynamic_cut_split = bool(dynamic_cut_sw.value)
        else:
            sb.ending_cta = (cta_field.value or "").strip()
            if theme_dd.value:
                sb.theme = str(theme_dd.value)
            if voice_dd.value:
                sb.voice_style = str(voice_dd.value)
            sb.outro.enabled = bool(outro_sw.value)
            fb_on = bool(full_bleed_sw.value)
            sb.render.full_bleed = fb_on
            sb.render.show_key_point_banner = (not fb_on)
            sb.render.transition_sfx = fb_on
            if fb_on:
                sb.render.bgm_ducking = True
            sb.render.append_subscribe_cta = True
            sb.render.use_seasonal_intro = bool(seasonal_intro_sw.value)
            sb.render.show_top_ticker = bool(ticker_sw.value)
            sb.render.top_ticker_text = (ticker_field.value or "").strip()
            try:
                sb.render.target_duration_sec = float(target_dur_dd.value or 0.0)
            except Exception:
                sb.render.target_duration_sec = 0.0
            sr_val = _parse_speed_dd_rate(speed_dd.value)
            sb.render.speech_rate = sr_val
            sb.render.speech_speed = speech_rate_to_speed_preset(sr_val)
            sb.render.dynamic_cut_split = bool(dynamic_cut_sw.value)
        return sb

    def _refresh_script_preview() -> None:
        sb = _current_sb()
        mode = _current_mode()
        ordered = sb.ordered_scenes()
        if not ordered:
            script_preview_text.value = (
                "동영상 컷이 추가되면 릴스 타임라인 요약이 여기에 표시됩니다."
                if mode == "reel"
                else "장면이 추가되면 전체 성우 대본이 여기에 표시됩니다."
            )
            return
        if mode == "reel":
            total_play = sum(
                float(sc.duration or 3.0) / max(0.25, float(getattr(sc, "speed_factor", 1.0) or 1.0))
                for sc in ordered
            )
            lines = [f"[총 {len(ordered)}컷 · 예상 재생 약 {total_play:.1f}초 · 현장음+BGM]"]
            for i, sc in enumerate(ordered, start=1):
                sf = float(getattr(sc, "speed_factor", 1.0) or 1.0)
                zm = float(getattr(sc, "video_zoom", 1.0) or 1.0)
                tags: List[str] = [f"{sc.start_sec:.1f}s부터 {sc.duration:.1f}s"]
                if abs(sf - 1.0) > 0.05:
                    tags.append(f"{sf:.2g}x")
                if zm > 1.05:
                    tags.append(f"줌 {zm:.1f}x")
                if getattr(sc, "reverse", False):
                    tags.append("역재생")
                cap = str(sc.caption or "").strip()
                cap_part = f' — "{cap}"' if cap else ""
                kind = "🎬" if sc.media_type == "video" else "🖼️"
                lines.append(f"{i}컷 {kind} [{', '.join(tags)}]{cap_part}")
            script_preview_text.value = "\n".join(lines)
            return
        est_chars, est_sec = estimate_storyboard_duration(sb)
        eff_rate_prev = resolve_effective_speech_rate(
            getattr(sb.render, "speech_speed", "normal"),
            getattr(sb.render, "speech_rate", 0.0),
        )
        target_part = f" (목표 {int(sb.render.target_duration_sec)}초)" if sb.render.target_duration_sec > 0 else ""
        lines = [f"[총 {len(ordered)}컷 · {est_chars}자 · {format_speech_rate_key(eff_rate_prev)}배속 · 예상 약 {est_sec:.1f}초{target_part}]"]
        for i, sc in enumerate(ordered, start=1):
            narr = str(sc.narration or "").strip() or "(대본 없음)"
            cap = str(sc.caption or "").strip()
            cap_part = f" ({cap})" if cap else ""
            lines.append(f"{i}컷{cap_part}: {narr}")
        if sb.ending_cta and mode == "shorts":
            lines.append(f"마무리: {sb.ending_cta}")
        script_preview_text.value = "\n".join(lines)

    def _refresh_cover_preview(_e=None, sync: bool = True) -> None:
        if sync and not state.get("loading_ui"):
            sb = _sync_fields_to_sb()
            _current_item()["dirty_since_render"] = True
        else:
            sb = _current_sb()
        mode = _current_mode()
        _refresh_script_preview()

        first_img = ""
        first_vid_scene: Optional[SceneItem] = None
        for sc in sb.ordered_scenes():
            if not sc.media_path or not os.path.isfile(sc.media_path):
                continue
            if sc.media_type == "image" and not first_img:
                first_img = sc.media_path
            elif sc.media_type == "video" and first_vid_scene is None:
                first_vid_scene = sc

        use_video_frame = (mode == "reel" and first_vid_scene is not None) or (not first_img and first_vid_scene is not None)
        if use_video_frame and first_vid_scene is not None:
            sample_t = float(first_vid_scene.start_sec or 0.0) + min(0.5, float(first_vid_scene.duration or 2.0) * 0.3)
            vid_pil = _extract_video_frame_pil(first_vid_scene.media_path, sec=sample_t)
            if vid_pil is not None:
                z_prev = float(getattr(first_vid_scene, "video_zoom", 1.0) or 1.0)
                if mode == "reel" and z_prev > 1.02:
                    vw, vh = vid_pil.size
                    if vw >= 120 and vh >= 120:
                        fx_p = max(0.05, min(0.95, float(getattr(first_vid_scene, "video_focus_x", 0.5) or 0.5)))
                        fy_p = max(0.05, min(0.95, float(getattr(first_vid_scene, "video_focus_y", 0.5) or 0.5)))
                        ch_p = max(64, int(round(vh / z_prev)))
                        cw_p = max(64, min(vw, int(round(ch_p * (1.02 if z_prev >= 1.60 else 1.16)))))
                        cx0_p = max(0, min(vw - cw_p, int(round(fx_p * vw - cw_p * 0.5))))
                        cy0_p = max(0, min(vh - ch_p, int(round(fy_p * vh - ch_p * 0.5))))
                        vid_pil = vid_pil.crop((cx0_p, cy0_p, cx0_p + cw_p, cy0_p + ch_p))
                tmp_frame_path = os.path.join(_get_temp_dir(), "editor_video_cover_frame.jpg")
                try:
                    vid_pil.convert("RGB").save(tmp_frame_path, format="JPEG", quality=88)
                    first_img = tmp_frame_path
                except Exception:
                    pass

        if not first_img:
            empty_msg = (
                "동영상 컷이 추가되면\n9:16 릴스 프레임 미리보기가 표시됩니다."
                if mode == "reel"
                else "사진·영상 자료가 추가되면\n9:16 커버 미리보기가 표시됩니다."
            )
            preview_frame.content = ft.Text(
                empty_msg,
                color=ft.Colors.WHITE70,
                size=12,
                text_align=ft.TextAlign.CENTER,
            )
            _safe_page_update(page)
            return

        try:
            first_cap = sb.scenes[0].caption if sb.scenes else ""
            t_texts = build_thumbnail_series_texts(sb, first_caption=first_cap)
            preview_src = prepare_safe_thumbnail_source(first_img) if sb.theme != "reel" else first_img
            card_img = render_thumbnail_card(
                image_path=preview_src,
                title_text=t_texts["title_text"],
                theme=sb.theme,
                badge_text=t_texts["badge_text"],
                subtitle_text=t_texts["subtitle_text"],
                footer_text=t_texts["footer_text"],
                series_name=sb.series_name,
                episode_number=sb.episode_number,
                total_episodes=sb.total_episodes,
                show_top_ticker=bool(getattr(sb.render, "show_top_ticker", True)),
                fill_fullscreen=bool(getattr(sb.render, "full_bleed", False) and sb.theme != "news"),
            )
            b64 = _pil_to_base64_jpeg(card_img, max_size=(432, 768), quality=85)
            preview_frame.content = ft.Image(
                src_base64=b64,
                width=218,
                height=396,
                fit=ft.ImageFit.CONTAIN,
                border_radius=10,
            )
        except Exception as ex:
            preview_frame.content = ft.Text(
                f"미리보기 생성 실패:\n{ex}",
                color=ft.Colors.ORANGE_200,
                size=11,
                text_align=ft.TextAlign.CENTER,
            )
            status_text.value = f"⚠️ 썸네일 미리보기 생성 건너뜀: {ex}"
        _safe_page_update(page)

    def _refresh_output_buttons() -> None:
        mp4 = str(_current_item().get("output_mp4") or "")
        exists = bool(mp4 and os.path.isfile(mp4))
        if exists:
            btn_play_mp4.text = "완성 영상 바로 재생"
            btn_play_mp4.bgcolor = ft.Colors.GREEN_600
        else:
            btn_play_mp4.text = "영상 만들고 바로 재생"
            btn_play_mp4.bgcolor = ft.Colors.INDIGO_600
        is_busy = bool(state.get("busy"))
        btn_play_mp4.disabled = is_busy
        btn_save.disabled = is_busy
        btn_render.disabled = is_busy
        btn_upload.disabled = is_busy
        btn_schedule_top.disabled = is_busy
        btn_schedule_draft.disabled = is_busy
        btn_compress.disabled = is_busy
        btn_reel_ai_rebuild.disabled = is_busy
        btn_delete_draft.disabled = is_busy
        target_dur_dd.disabled = is_busy
        btn_open_dir.disabled = False
        for sw_btn in ep_switcher_row.controls:
            try:
                sw_btn.disabled = is_busy
            except Exception:
                pass

    def _needs_duration_compression(
        sb: ShortsStoryboard,
        target_sec: float,
        margin_sec: float = 4.0,
    ) -> bool:
        t_val = float(target_sec or 0.0)
        if t_val <= 0.0 or not sb.scenes:
            return False
        _, est_sec = estimate_storyboard_duration(sb)
        if est_sec > t_val + float(margin_sec):
            return True
        return any(has_mismatched_duration_phrase(sc.narration or "", t_val) for sc in sb.scenes)

    def _persist_editor_state(
        clear_stale_mp4: bool = False,
        target_item: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if target_item is None:
            sb = _sync_fields_to_sb()
            item = _current_item()
        else:
            item = target_item
            sb = item["sb"]
        did = str(item.get("draft_id") or "").strip()
        if clear_stale_mp4:
            item["output_mp4"] = ""
            item["thumbnail_path"] = ""
            item["rendered_bgm_path"] = ""
            item["dirty_since_render"] = False
        if did:
            updated = update_draft_storyboard(
                did,
                sb,
                output_mp4=str(item.get("output_mp4") or ""),
                thumbnail_path=str(item.get("thumbnail_path") or ""),
                clear_stale_mp4=clear_stale_mp4,
                queue_path=queue_path,
                rendered_bgm_path=str(item.get("rendered_bgm_path") or ""),
            )
            if updated is not None:
                _refresh_output_buttons()
                return True
        if clean_sfile:
            try:
                with open(clean_sfile, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "storyboards": [it["sb"].to_dict() for it in state["items"]],
                            "active_index": state["active_idx"],
                        },
                        f,
                        ensure_ascii=False,
                        indent=2,
                    )
                return True
            except Exception:
                pass
        return False

    def _rebuild_ep_switcher() -> None:
        items = state["items"]
        if len(items) <= 1:
            ep_switcher_row.controls = []
            return
        btns: List[ft.Control] = []
        for idx, it in enumerate(items):
            sb_it: ShortsStoryboard = it["sb"]
            ep_no = sb_it.episode_number or (idx + 1)
            selected = idx == state["active_idx"]

            def _mk_switch(target_i: int):
                def _on_click(_e) -> None:
                    if state.get("busy"):
                        return
                    _persist_editor_state(clear_stale_mp4=False)
                    state["active_idx"] = target_i
                    _load_active_episode_into_ui()

                return _on_click

            btns.append(
                ft.ElevatedButton(
                    text=f"{ep_no}부",
                    bgcolor=ft.Colors.INDIGO_700 if selected else ft.Colors.WHITE,
                    color=ft.Colors.WHITE if selected else ft.Colors.INDIGO_900,
                    height=34,
                    on_click=_mk_switch(idx),
                )
            )
        ep_switcher_row.controls = btns

    def _rebuild_scene_rows() -> None:
        sb = _current_sb()
        ordered = sb.ordered_scenes()
        for i, sc in enumerate(ordered):
            sc.order = i
        sb.scenes = ordered

        if not ordered:
            scenes_col.controls = [
                ft.Container(
                    padding=18,
                    border_radius=10,
                    bgcolor=ft.Colors.GREY_100,
                    content=ft.Text(
                        "아직 장면이 없습니다. [➕ 사진·영상 장면 추가] 버튼으로 장면을 추가하세요.",
                        size=12,
                        color=ft.Colors.BLUE_GREY_600,
                    ),
                )
            ]
            _safe_page_update(page)
            return

        rows: List[ft.Control] = []
        for idx, scene in enumerate(ordered):
            def _mk_handlers(scene_idx: int, sc_obj: SceneItem):
                def _cap_ch(e) -> None:
                    sc_obj.caption = (e.control.value or "").strip()
                    _current_item()["dirty_since_render"] = True
                    _refresh_script_preview()
                    _safe_page_update(page)

                def _nar_ch(e) -> None:
                    sc_obj.narration = (e.control.value or "").strip()
                    _current_item()["dirty_since_render"] = True
                    _refresh_script_preview()
                    _safe_page_update(page)

                def _dur_ch(e) -> None:
                    try:
                        sc_obj.duration = float(e.control.value)
                        _current_item()["dirty_since_render"] = True
                        _refresh_script_preview()
                        _safe_page_update(page)
                    except Exception:
                        pass

                def _mot_ch(e) -> None:
                    sc_obj.motion = str(e.control.value or "zoom_punch")
                    _current_item()["dirty_since_render"] = True

                def _aud_ch(e) -> None:
                    sc_obj.keep_original_audio = bool(e.control.value)
                    _current_item()["dirty_since_render"] = True

                def _start_ch(e) -> None:
                    try:
                        val = max(0.0, float(str(e.control.value or "0").strip()))
                        sc_obj.start_sec = val
                        _current_item()["dirty_since_render"] = True
                        _refresh_script_preview()
                        _safe_page_update(page)
                    except Exception:
                        pass

                def _speed_ch(e) -> None:
                    try:
                        sc_obj.speed_factor = max(0.25, min(2.0, float(e.control.value)))
                        _current_item()["dirty_since_render"] = True
                        _refresh_script_preview()
                        _safe_page_update(page)
                    except Exception:
                        pass

                def _zoom_ch(e) -> None:
                    try:
                        sc_obj.video_zoom = max(1.0, min(2.5, float(e.control.value)))
                        _current_item()["dirty_since_render"] = True
                        _refresh_script_preview()
                        _safe_page_update(page)
                    except Exception:
                        pass

                def _rev_ch(e) -> None:
                    sc_obj.reverse = bool(e.control.value)
                    _current_item()["dirty_since_render"] = True
                    _refresh_script_preview()
                    _safe_page_update(page)

                def _move(delta: int) -> None:
                    if state.get("busy"):
                        return
                    _sync_fields_to_sb()
                    nxt = scene_idx + delta
                    if 0 <= nxt < len(sb.scenes):
                        sb.scenes[scene_idx], sb.scenes[nxt] = sb.scenes[nxt], sb.scenes[scene_idx]
                        for k, it in enumerate(sb.scenes):
                            it.order = k
                        _current_item()["dirty_since_render"] = True
                        _rebuild_scene_rows()
                        _refresh_cover_preview()

                def _pick_replace(_e) -> None:
                    if state.get("busy"):
                        return
                    state["replace_scene_idx"] = scene_idx
                    pick_files_cross_platform(
                        replace_media_picker,
                        _apply_replaced_media_paths,
                        prompt="교체할 사진·영상을 선택하세요",
                        allowed_extensions=allowed_exts,
                        allow_multiple=False,
                        callback_slot=replace_picker_slot,
                        on_error=lambda m: _notify(page, m, ft.Colors.RED_700),
                    )

                def _delete(_e) -> None:
                    if state.get("busy"):
                        return
                    if len(sb.scenes) <= 1:
                        _notify(page, "최소 1개 이상의 장면이 필요합니다.", ft.Colors.ORANGE_700)
                        return
                    _sync_fields_to_sb()
                    sb.scenes.pop(scene_idx)
                    for k, it in enumerate(sb.scenes):
                        it.order = k
                    _current_item()["dirty_since_render"] = True
                    _rebuild_scene_rows()
                    _refresh_cover_preview()

                def _blur_scene(_e) -> None:
                    if sc_obj.media_type != "image" or not sc_obj.media_path or not os.path.isfile(sc_obj.media_path):
                        _notify(page, "이미지 장면에만 초상권 블러를 적용할 수 있습니다.", ft.Colors.ORANGE_700)
                        return
                    if is_visual_card_path(sc_obj.media_path):
                        _notify(page, "인포그래픽 카드는 블러 대상이 아닙니다.", ft.Colors.BLUE_GREY_700)
                        return
                    if state.get("busy"):
                        return
                    target_item = _current_item()
                    target_idx = state["active_idx"]
                    state["busy"] = True
                    _refresh_output_buttons()
                    status_text.value = f"🛡️ 장면 #{scene_idx + 1} 얼굴/이름 초상권 보호 분석 중..."
                    _safe_page_update(page)

                    def _bg_blur() -> None:
                        try:
                            res = protect_image_privacy(sc_obj.media_path, mode="third_party")
                            if not res.get("blurred"):
                                res = protect_image_privacy(sc_obj.media_path, mode="all_faces", force=True)
                            if res.get("blurred") and res.get("path") and os.path.isfile(res["path"]):
                                sc_obj.media_path = res["path"]
                                _persist_editor_state(clear_stale_mp4=True, target_item=target_item)
                                if state["active_idx"] == target_idx:
                                    _rebuild_scene_rows()
                                    _refresh_cover_preview(sync=False)
                                cnt = int(res.get("regions_count") or 0)
                                status_text.value = f"🛡️ 장면 #{scene_idx + 1} 블러 적용 완료 ({cnt}개 영역)"
                                _notify(page, f"장면 #{scene_idx + 1} 얼굴/이름 {cnt}곳 모자이크 적용 완료!", ft.Colors.TEAL_700)
                            elif res.get("verified") is False:
                                reason = str(res.get("error") or "감지 엔진 오류")
                                status_text.value = f"⚠️ 장면 #{scene_idx + 1} 초상권 자동 점검 미완료 ({reason}) — 얼굴 직접 확인 필요"
                                _notify(page, f"초상권 자동 점검 미완료: {reason}", ft.Colors.ORANGE_700)
                            else:
                                status_text.value = f"ℹ️ 장면 #{scene_idx + 1}에서 감지된 얼굴/이름이 없습니다."
                                _notify(page, "감지된 얼굴/이름이 없어 원본을 유지했습니다.", ft.Colors.BLUE_GREY_700)
                        except Exception as ex:
                            status_text.value = f"⚠️ 블러 처리 오류: {ex}"
                            _notify(page, f"블러 처리 오류: {ex}", ft.Colors.ORANGE_700)
                        finally:
                            state["busy"] = False
                            _refresh_output_buttons()
                            _safe_page_update(page)

                    threading.Thread(target=_bg_blur, daemon=True).start()

                def _restore_orig(_e) -> None:
                    orig = get_original_photo_path(sc_obj.media_path)
                    if not orig or not os.path.isfile(orig):
                        _notify(page, "복구할 원본 경로를 찾지 못했습니다.", ft.Colors.BLUE_GREY_700)
                        return
                    sc_obj.media_path = orig
                    _persist_editor_state(clear_stale_mp4=True)
                    _rebuild_scene_rows()
                    _refresh_cover_preview()
                    status_text.value = f"↩️ 장면 #{scene_idx + 1} 원본 사진으로 복구 완료"
                    _notify(page, f"장면 #{scene_idx + 1} 모자이크 없는 원본 사진으로 복구했습니다!", ft.Colors.TEAL_700)

                return (
                    _cap_ch,
                    _nar_ch,
                    _dur_ch,
                    _mot_ch,
                    _aud_ch,
                    _start_ch,
                    _speed_ch,
                    _zoom_ch,
                    _rev_ch,
                    _move,
                    _pick_replace,
                    _delete,
                    _blur_scene,
                    _restore_orig,
                )

            (
                cap_ch,
                nar_ch,
                dur_ch,
                mot_ch,
                aud_ch,
                start_ch,
                speed_ch,
                zoom_ch,
                rev_ch,
                move_fn,
                rep_fn,
                del_fn,
                blur_fn,
                restore_fn,
            ) = _mk_handlers(idx, scene)

            cur_mode = _current_mode()
            dur_str = f"{scene.duration:.1f}"
            dur_opts = list(_DURATION_OPTIONS)
            if dur_str not in dur_opts:
                dur_opts.append(dur_str)
                dur_opts.sort(key=float)

            if scene.media_type == "image":
                thumb_b64 = _file_to_base64_jpeg(scene.media_path, max_size=(144, 204), quality=80)
            else:
                thumb_b64 = _get_video_thumb_b64(scene.media_path, sec=float(scene.start_sec or 0.0), max_size=(144, 204))

            if thumb_b64:
                thumb_img_ctrl = ft.Image(
                    src_base64=thumb_b64,
                    width=72,
                    height=102,
                    fit=ft.ImageFit.COVER,
                    border_radius=8,
                )
                if scene.media_type == "video":
                    thumb_box: ft.Control = ft.Stack(
                        width=72,
                        height=102,
                        controls=[
                            thumb_img_ctrl,
                            ft.Container(
                                left=2,
                                bottom=2,
                                padding=ft.padding.symmetric(horizontal=4, vertical=1),
                                border_radius=4,
                                bgcolor=ft.Colors.BLACK87,
                                content=ft.Text(f"🎬 {scene.start_sec:.0f}s", size=9, color=ft.Colors.WHITE),
                            ),
                        ],
                    )
                else:
                    thumb_box = thumb_img_ctrl
            else:
                thumb_box = ft.Container(
                    width=72,
                    height=102,
                    border_radius=8,
                    bgcolor=ft.Colors.BLUE_GREY_900,
                    alignment=ft.alignment.center,
                    content=ft.Text(
                        "🎬 영상" if scene.media_type == "video" else "📷 없음",
                        size=11,
                        color=ft.Colors.WHITE,
                        weight=ft.FontWeight.BOLD,
                    ),
                )

            if scene.media_type == "video":
                opt_ctrl: ft.Control = ft.Checkbox(label="현장음 유지", value=scene.keep_original_audio, on_change=aud_ch)
            else:
                opt_ctrl = ft.Dropdown(
                    label="움직임",
                    value=scene.motion if any(k == scene.motion for k, _ in _MOTION_OPTIONS) else "zoom_punch",
                    width=135,
                    dense=True,
                    text_size=12,
                    options=[ft.dropdown.Option(k, lbl) for k, lbl in _MOTION_OPTIONS],
                    on_change=mot_ch,
                )

            bn = os.path.basename(scene.media_path or "") or "(파일 없음)"
            show_blur_btn = scene.media_type == "image" and not is_visual_card_path(scene.media_path)
            header_actions: List[ft.Control] = [
                ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=16, tooltip="위로", on_click=lambda _, m=move_fn: m(-1)),
                ft.IconButton(icon=ft.Icons.ARROW_DOWNWARD, icon_size=16, tooltip="아래로", on_click=lambda _, m=move_fn: m(1)),
            ]
            if show_blur_btn:
                header_actions.append(ft.TextButton("🛡️ 블러", tooltip="이 장면 제3자/얼굴 모자이크", on_click=blur_fn))
            if scene.media_type == "image" and get_original_photo_path(scene.media_path):
                header_actions.append(ft.TextButton("↩️ 원본", tooltip="모자이크 전 원본으로 되돌리기", on_click=restore_fn))
            header_actions.extend(
                [
                    ft.TextButton("🎬 교체" if cur_mode == "reel" else "📷 교체", on_click=rep_fn),
                    ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, icon_size=16, icon_color=ft.Colors.RED_600, tooltip="삭제", on_click=del_fn),
                ]
            )

            scene_body_controls: List[ft.Control] = [
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text(f"장면 #{idx + 1} · {bn}", size=12, weight=ft.FontWeight.BOLD, expand=True),
                        ft.Row(spacing=2, controls=header_actions),
                    ],
                )
            ]

            if cur_mode == "news" and str(getattr(scene, "fact_source", "") or "").strip():
                scene_body_controls.append(
                    ft.Text(
                        f"📎 자료 출처: {str(scene.fact_source).strip()}",
                        size=11,
                        color=ft.Colors.RED_800,
                        weight=ft.FontWeight.W_600,
                    )
                )

            if cur_mode == "reel" and scene.media_type == "video":
                sf_val = f"{float(getattr(scene, 'speed_factor', 1.0) or 1.0):.2g}"
                sf_opts = list(_SPEED_FACTOR_OPTIONS)
                if not any(k == sf_val for k, _ in sf_opts):
                    sf_opts.append((sf_val, f"{sf_val}x"))
                zm_val = f"{float(getattr(scene, 'video_zoom', 1.0) or 1.0):.1f}"
                zm_opts = list(_VIDEO_ZOOM_OPTIONS)
                if not any(k == zm_val for k, _ in zm_opts):
                    zm_opts.append((zm_val, f"{zm_val}x"))
                scene_body_controls.append(
                    ft.Row(
                        spacing=8,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.TextField(
                                label="시작(초)",
                                value=f"{float(scene.start_sec or 0.0):.1f}",
                                width=82,
                                dense=True,
                                text_size=12,
                                on_change=start_ch,
                            ),
                            ft.Dropdown(
                                label="길이(초)",
                                value=dur_str,
                                width=92,
                                dense=True,
                                text_size=12,
                                options=[ft.dropdown.Option(d, f"{d}초") for d in dur_opts],
                                on_change=dur_ch,
                            ),
                            ft.Dropdown(
                                label="배속",
                                value=sf_val,
                                width=116,
                                dense=True,
                                text_size=12,
                                options=[ft.dropdown.Option(k, lbl) for k, lbl in sf_opts],
                                on_change=speed_ch,
                            ),
                            ft.Dropdown(
                                label="줌 확대",
                                value=zm_val,
                                width=116,
                                dense=True,
                                text_size=12,
                                options=[ft.dropdown.Option(k, lbl) for k, lbl in zm_opts],
                                on_change=zoom_ch,
                            ),
                            ft.Checkbox(label="역재생", value=bool(getattr(scene, "reverse", False)), on_change=rev_ch),
                            ft.Checkbox(label="현장음", value=bool(scene.keep_original_audio), on_change=aud_ch),
                        ],
                    )
                )
                scene_body_controls.append(
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.TextField(
                                label="짧은 화면 자막 (비워도 됨)",
                                value=scene.caption,
                                expand=True,
                                dense=True,
                                text_size=12,
                                on_change=cap_ch,
                            ),
                        ],
                    )
                )
            else:
                scene_body_controls.append(
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.TextField(
                                label="보도 자막 (*강조*)" if cur_mode == "news" else "화면 자막 (*강조*)",
                                value=scene.caption,
                                expand=True,
                                dense=True,
                                text_size=12,
                                on_change=cap_ch,
                            ),
                            ft.Dropdown(
                                label="길이(초)",
                                value=dur_str,
                                width=98,
                                dense=True,
                                text_size=12,
                                options=[ft.dropdown.Option(d, f"{d}초") for d in dur_opts],
                                on_change=dur_ch,
                            ),
                            opt_ctrl,
                        ],
                    )
                )
                if cur_mode != "reel":
                    scene_body_controls.append(
                        ft.TextField(
                            label="뉴스 보도 내레이션 대본" if cur_mode == "news" else "AI 성우 내레이션 대본",
                            value=scene.narration,
                            multiline=True,
                            min_lines=2,
                            max_lines=3,
                            text_size=12,
                            dense=True,
                            on_change=nar_ch,
                        )
                    )

            rows.append(
                ft.Container(
                    padding=10,
                    border_radius=10,
                    bgcolor=ft.Colors.WHITE,
                    border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                    content=ft.Row(
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                        controls=[
                            thumb_box,
                            ft.Column(
                                expand=True,
                                spacing=6,
                                controls=scene_body_controls,
                            ),
                        ],
                    ),
                )
            )
        scenes_col.controls = rows
        _safe_page_update(page)

    def _load_active_episode_into_ui() -> None:
        state["loading_ui"] = True
        try:
            item = _current_item()
            sb: ShortsStoryboard = item["sb"]
            mode = _current_mode()
            meta = EDITOR_MODE_META.get(mode, EDITOR_MODE_META["shorts"])
            did = str(item.get("draft_id") or "")
            ep_part = f" · {sb.episode_number}/{sb.total_episodes}부" if sb.total_episodes > 1 else ""
            header_title_text.value = meta["header"]
            header_title_text.color = meta["color"]
            header_sub_text.value = f"{'초안 ID: ' + did if did else '세션 편집 중'}{ep_part}"
            settings_title_text.value = meta["settings_title"]
            scenes_title_text.value = meta["scenes_title"]
            preview_title_text.value = meta["preview_title"]
            summary_title_text.value = meta["summary_title"]
            upload_title_text.value = meta["upload_title"]
            try:
                page.title = meta["window_title"]
            except Exception:
                pass

            hook_field.value = sb.hook_text
            title_field.value = sb.title
            thumb_field.value = sb.thumbnail_title
            cta_field.value = sb.ending_cta
            tags_field.value = " ".join(f"#{t}" for t in sb.hashtags)
            theme_dd.value = sb.theme if any(k == sb.theme for k, _ in _SHORTS_THEME_OPTIONS) else "action"
            voice_dd.value = sb.voice_style if sb.voice_style in VOICE_PROFILES else ("gemini_news" if mode == "news" and "gemini_news" in VOICE_PROFILES else "gemini_story")
            rp_val = str(getattr(sb.render, "reel_preset", "auto") or "auto")
            reel_preset_dd.value = rp_val if any(k == rp_val for k, _ in _REEL_PRESET_OPTIONS) else "auto"
            cg_val = str(getattr(sb.render, "color_grade", "") or "")
            color_grade_dd.value = cg_val if any(k == cg_val for k, _ in _COLOR_GRADE_OPTIONS) else ""
            if not str(sb.bgm_path or "").strip():
                bgm_dd.value = "none"
            elif str(sb.bgm_path).strip().lower() == "auto":
                bgm_dd.value = "auto"
            else:
                norm_sb_bgm = os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(str(sb.bgm_path))))
                matched_opt_key = ""
                for o in bgm_options:
                    ok = str(o.key or "")
                    if ok in ("auto", "none"):
                        continue
                    if ok == sb.bgm_path or os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(ok))) == norm_sb_bgm:
                        matched_opt_key = ok
                        break
                if not matched_opt_key and os.path.isfile(str(sb.bgm_path)):
                    custom_bgm_key = str(sb.bgm_path)
                    bgm_options.append(ft.dropdown.Option(custom_bgm_key, f"🎵 {os.path.basename(custom_bgm_key)}"))
                    bgm_dd.options = bgm_options
                    matched_opt_key = custom_bgm_key
                bgm_dd.value = matched_opt_key or "auto"
            outro_sw.value = False if mode in ("reel", "news") else bool(sb.outro.enabled)
            seasonal_intro_sw.value = False if mode in ("reel", "news") else bool(getattr(sb.render, "use_seasonal_intro", False))
            ticker_sw.value = False if mode == "reel" else bool(getattr(sb.render, "show_top_ticker", True))
            ticker_field.value = str(getattr(sb.render, "top_ticker_text", "") or "")
            t_dur_val = float(getattr(sb.render, "target_duration_sec", 0.0) or 0.0)
            t_key = str(int(round(t_dur_val))) if t_dur_val > 0 else "0"
            if t_key not in {str(o.key) for o in (target_dur_dd.options or [])}:
                target_dur_dd.options.append(ft.dropdown.Option(t_key, f"🎯 {t_key}초 (사용자 지정)"))
            target_dur_dd.value = t_key
            eff_rate_ui = resolve_effective_speech_rate(
                str(getattr(sb.render, "speech_speed", "normal") or "normal"),
                float(getattr(sb.render, "speech_rate", 0.0) or 0.0),
            )
            sr_key_ui = format_speech_rate_key(eff_rate_ui)
            if sr_key_ui not in {str(o.key) for o in (speed_dd.options or [])}:
                speed_dd.options.append(ft.dropdown.Option(sr_key_ui, f"🗣️ {sr_key_ui}배"))
            speed_dd.value = sr_key_ui
            dynamic_cut_sw.value = bool(getattr(sb.render, "dynamic_cut_split", True))

            if mode == "reel":
                theme_dd.visible = False
                voice_dd.visible = False
                reel_preset_dd.visible = True
                color_grade_dd.visible = True
                reel_custom_setup_panel.visible = True
                is_needs_setup = bool(item.get("needs_custom_setup") or item.get("status") == "needs_setup")
                reel_custom_setup_panel.bgcolor = ft.Colors.AMBER_50 if is_needs_setup else ft.Colors.PINK_50
                reel_custom_banner_text.value = (
                    "⚙️ 드라이브에 새 영상이 들어왔습니다! 선수(청/홍)·제목·줌 설정 후 [✨ AI 자동 구성 & 영상 만들기]를 눌러주세요."
                    if is_needs_setup
                    else "🎯 선수(청/홍)·제목·줌·편수를 바꿔 [✨ AI 하이라이트 다시 구성 & 영상 만들기]를 실행할 수 있습니다."
                )
                p_meta = item.get("parsed_filename_meta") if isinstance(item.get("parsed_filename_meta"), dict) else {}
                reel_custom_memo_field.value = str(p_meta.get("raw_hint") or sb.title or "").strip()
                saved_f = str(item.get("custom_focus_athlete") or p_meta.get("focus_athlete") or "").strip().lower()
                reel_custom_focus_dd.value = saved_f if saved_f in ("blue", "red") else ""
                cta_field.visible = False
                pacing_compress_row.visible = False
                ticker_row.visible = False
                switches_row.visible = False
                news_fact_banner.visible = False
                btn_auto_blur.visible = False
                btn_add_media.text = "➕ 영상 컷 추가"
                btn_add_media.bgcolor = ft.Colors.PINK_600
                cb_yt.label = "🎬 유튜브"
                cb_ig.visible = True
                cb_ig.disabled = False
                cb_fb.visible = True
                cb_fb.disabled = False
                btn_upload.text = "🚀 릴스 업로드"
                btn_upload.bgcolor = ft.Colors.PINK_700
                btn_save.text = "💾 릴스 초안 저장"
                btn_schedule_top.text = "🗓️ 순서 예약"
                btn_schedule_top.visible = True
                btn_schedule_draft.text = "🗓️ 업로드 스케줄 등록"
                btn_schedule_draft.visible = True
                routed_plats = resolve_editor_initial_platforms(item, sb)
                cb_yt.value = "youtube" in routed_plats
                cb_ig.value = "instagram" in routed_plats
                cb_fb.value = "facebook" in routed_plats
            elif mode == "news":
                theme_dd.visible = False
                voice_dd.visible = True
                reel_preset_dd.visible = False
                color_grade_dd.visible = False
                reel_custom_setup_panel.visible = False
                cta_field.visible = False
                pacing_compress_row.visible = True
                ticker_row.visible = True
                switches_row.visible = True
                outro_sw.visible = False
                seasonal_intro_sw.visible = False
                seasonal_intro_sw.value = False
                full_bleed_sw.visible = False
                full_bleed_sw.value = False
                dynamic_cut_sw.visible = True
                btn_auto_blur.visible = True
                btn_add_media.text = "➕ 뉴스 자료 추가"
                btn_add_media.bgcolor = ft.Colors.RED_700
                notes = list(getattr(sb, "fact_check_notes", None) or [])
                srcs = sorted({sc.fact_source for sc in sb.scenes if getattr(sc, "fact_source", "")})
                fact_lines: List[str] = []
                if notes:
                    fact_lines.append("🔍 팩트체크 메모: " + " | ".join(notes[:3]))
                if srcs:
                    fact_lines.append("📎 근거 출처: " + ", ".join(srcs[:5]))
                if not fact_lines:
                    fact_lines.append("📰 뉴스 전용 모드: 도장 아웃트로·도장 대기함·인스타/페북 업로드가 완전 차단됩니다.")
                news_fact_banner_text.value = "\n".join(fact_lines)
                news_fact_banner.visible = True
                news_yt_ok = bool(get_connection_status(config_path=config_path).get("youtube_news", {}).get("connected"))
                cb_yt.label = "📺 뉴스 전용 유튜브"
                cb_yt.value = news_yt_ok
                cb_yt.disabled = False
                cb_ig.visible = False
                cb_ig.value = False
                cb_ig.disabled = True
                cb_fb.visible = False
                cb_fb.value = False
                cb_fb.disabled = True
                yt_priv_dd.value = "unlisted"
                btn_upload.text = "📺 뉴스 유튜브 업로드"
                btn_upload.bgcolor = ft.Colors.RED_700
                btn_save.text = "💾 뉴스 초안 저장"
                btn_schedule_top.text = "🗓️ 뉴스 예약"
                btn_schedule_top.visible = True
                btn_schedule_draft.text = "🗓️ 스포츠 팩트TV 순서 예약"
                btn_schedule_draft.visible = True
            else:
                theme_dd.visible = True
                voice_dd.visible = True
                reel_preset_dd.visible = False
                color_grade_dd.visible = False
                reel_custom_setup_panel.visible = False
                cta_field.visible = True
                pacing_compress_row.visible = True
                ticker_row.visible = True
                switches_row.visible = True
                outro_sw.visible = True
                seasonal_intro_sw.visible = True
                full_bleed_sw.visible = True
                full_bleed_sw.value = bool(getattr(sb.render, "full_bleed", False))
                dynamic_cut_sw.visible = True
                news_fact_banner.visible = False
                btn_auto_blur.visible = True
                btn_add_media.text = "➕ 사진·영상 장면 추가"
                btn_add_media.bgcolor = ft.Colors.TEAL_600
                cb_yt.label = "🎬 유튜브"
                cb_ig.visible = True
                cb_ig.disabled = False
                cb_fb.visible = True
                cb_fb.disabled = False
                btn_upload.text = "🚀 SNS 업로드"
                btn_upload.bgcolor = ft.Colors.BLUE_700
                btn_save.text = "💾 초안 저장"
                btn_schedule_top.text = "🗓️ 순서 예약"
                btn_schedule_top.visible = True
                btn_schedule_draft.text = "🗓️ 업로드 스케줄 등록"
                btn_schedule_draft.visible = True
                routed_plats = resolve_editor_initial_platforms(item, sb)
                cb_yt.value = "youtube" in routed_plats
                cb_ig.value = "instagram" in routed_plats
                cb_fb.value = "facebook" in routed_plats

            _rebuild_ep_switcher()
            _rebuild_scene_rows()
            _refresh_cover_preview(sync=False)
            _refresh_output_buttons()
            if mode != "reel" and _needs_duration_compression(sb, t_dur_val, margin_sec=5.0):
                _, est_sec = estimate_storyboard_duration(sb)
                status_text.value = (
                    f"⚠️ 현재 대본은 약 {est_sec:.1f}초(목표 {int(round(t_dur_val))}초 초과)입니다. "
                    "길이에 맞게 줄이려면 [✨ 목표 길이에 맞춰 AI 대본 다시 쓰기] 버튼을 눌러주세요."
                )
                status_text.color = ft.Colors.ORANGE_800
            else:
                status_text.color = ft.Colors.BLUE_GREY_700
        finally:
            state["loading_ui"] = False
        _safe_page_update(page)

    # --- File Pickers for Adding/Replacing Scene Media ---
    allowed_exts = sorted(ext.lstrip(".") for ext in (IMAGE_EXTS | VIDEO_EXTS | MOTION_EXTS))
    add_picker_slot: Dict[str, Any] = {"fn": None}
    replace_picker_slot: Dict[str, Any] = {"fn": None}

    def _apply_added_media_paths(paths: List[str]) -> None:
        if state.get("busy") or not paths:
            return
        sb = _sync_fields_to_sb()
        added_cnt = 0
        skipped_names: List[str] = []
        for fpath in paths:
            if not fpath or not os.path.isfile(fpath):
                continue
            try:
                mtype = detect_media_type(fpath)
            except ValueError:
                skipped_names.append(os.path.basename(fpath))
                continue
            sb.scenes.append(
                SceneItem(
                    media_path=fpath,
                    media_type=mtype,
                    duration=5.0,
                    caption="핵심 *포인트*",
                    narration="새 장면 설명을 입력하세요.",
                    motion="none" if mtype == "video" else "zoom_punch",
                    keep_original_audio=(mtype == "video"),
                    order=len(sb.scenes),
                )
            )
            added_cnt += 1
        if skipped_names:
            _notify(page, f"지원하지 않는 파일 제외됨: {', '.join(skipped_names[:3])}", ft.Colors.ORANGE_700)
        if added_cnt > 0:
            _current_item()["dirty_since_render"] = True
            _rebuild_scene_rows()
            _refresh_cover_preview()

    def _apply_replaced_media_paths(paths: List[str]) -> None:
        idx = int(state.get("replace_scene_idx", -1))
        state["replace_scene_idx"] = -1
        if state.get("busy") or not paths or idx < 0:
            return
        fpath = paths[0]
        if not fpath or not os.path.isfile(fpath):
            return
        sb = _current_sb()
        if 0 <= idx < len(sb.scenes):
            try:
                mtype = detect_media_type(fpath)
            except ValueError:
                _notify(page, f"지원하지 않는 미디어 형식입니다: {os.path.basename(fpath)}", ft.Colors.ORANGE_700)
                return
            sb.scenes[idx].media_path = fpath
            sb.scenes[idx].media_type = mtype
            if mtype == "video":
                sb.scenes[idx].motion = "none"
            elif sb.scenes[idx].motion == "none":
                sb.scenes[idx].motion = "zoom_punch"
            _current_item()["dirty_since_render"] = True
            _rebuild_scene_rows()
            _refresh_cover_preview()

    def _on_add_media_result(e: ft.FilePickerResultEvent) -> None:
        cb = add_picker_slot.get("fn")
        if callable(cb):
            cb(e)
            return
        if not e.files:
            return
        _apply_added_media_paths([f.path for f in e.files if getattr(f, "path", None)])

    def _on_replace_media_result(e: ft.FilePickerResultEvent) -> None:
        cb = replace_picker_slot.get("fn")
        if callable(cb):
            cb(e)
            return
        if not e.files:
            return
        _apply_replaced_media_paths([f.path for f in e.files if getattr(f, "path", None)])

    add_media_picker = ft.FilePicker(on_result=_on_add_media_result)
    replace_media_picker = ft.FilePicker(on_result=_on_replace_media_result)
    try:
        page.overlay.append(add_media_picker)
        page.overlay.append(replace_media_picker)
    except Exception:
        pass

    # --- Actions: Save / Enqueue / Render / Upload ---
    def _run_compress(
        target_sec: float,
        save_as_new_if_missing: bool = False,
        reason_prefix: str = "",
    ) -> None:
        if state.get("busy"):
            return
        sb = _sync_fields_to_sb()
        if not sb.scenes:
            _notify(page, "장면을 먼저 1개 이상 추가해주세요.", ft.Colors.ORANGE_700)
            return
        raw_t = float(target_sec or 0.0)
        if raw_t <= 0:
            raw_t = 40.0
            target_dur_dd.value = "40"
            sb.render.target_duration_sec = 40.0
        sr_val = _parse_speed_dd_rate(speed_dd.value)
        sp_val = speech_rate_to_speed_preset(sr_val)

        target_item = _current_item()
        target_idx = state["active_idx"]
        state["busy"] = True
        btn_compress.text = "⏳ AI 대본 다시 쓰는 중..."
        _refresh_output_buttons()
        progress_bar.visible = True
        progress_bar.value = None
        status_text.value = f"✨ {reason_prefix}목표 {int(round(raw_t))}초에 맞춰 AI가 대본·장면 리듬 다시 쓰는 중..."
        status_text.color = ft.Colors.BLUE_700
        _safe_page_update(page)

        def _bg_cmp() -> None:
            try:
                res = compress_storyboard_to_target_duration(
                    sb,
                    target_sec=raw_t,
                    speech_speed=sp_val,
                    use_ai=True,
                    speech_rate=sr_val,
                )
                if save_as_new_if_missing and not target_item.get("draft_id") and not is_news_editor_item(target_item, sb):
                    saved_entry = enqueue_shorts_draft(
                        sb,
                        source_type=str(target_item.get("source_type") or "studio"),
                        queue_path=queue_path,
                        extra_fields={"editor_popup_shown": True},
                    )
                    target_item["draft_id"] = str(saved_entry.get("draft_id") or "")
                _persist_editor_state(clear_stale_mp4=True, target_item=target_item)
                if state["active_idx"] == target_idx:
                    _rebuild_scene_rows()
                    _refresh_cover_preview(sync=False)
                msg = (
                    f"✂️ {reason_prefix}{res['before_est_sec']:.1f}초 → {res['after_est_sec']:.1f}초 "
                    f"({res['before_chars']}자 → {res['after_chars']}자) 정리 및 저장 완료!"
                )
                status_text.value = msg
                status_text.color = ft.Colors.TEAL_800
                _notify(page, msg, ft.Colors.TEAL_700)
            except Exception as ex:
                status_text.value = f"⚠️ 대본 압축 실패: {ex}"
                status_text.color = ft.Colors.ORANGE_800
                _notify(page, f"대본 압축 실패: {ex}", ft.Colors.ORANGE_700)
            finally:
                state["busy"] = False
                btn_compress.text = "✨ 목표 길이에 맞춰 AI 대본 다시 쓰기"
                progress_bar.visible = False
                _refresh_output_buttons()
                _safe_page_update(page)

        threading.Thread(target=_bg_cmp, daemon=True).start()

    def _on_save_click(_e) -> None:
        if state.get("busy"):
            return
        sb = _sync_fields_to_sb()
        item = _current_item()
        if is_news_editor_item(item, sb):
            item["dirty_since_render"] = True
            plan_base = os.path.splitext(build_readable_output_filename(sb))[0]
            local_plan = os.path.join(_get_outputs_dir(), f"{plan_base}_plan.json")
            try:
                sb.save(local_plan)
            except Exception:
                pass
            if not item.get("draft_id"):
                saved_news = enqueue_shorts_draft(
                    sb,
                    source_type="news",
                    queue_path=queue_path,
                    extra_fields={"editor_popup_shown": True},
                )
                item["draft_id"] = str(saved_news.get("draft_id") or "")
                mark_draft_popup_shown([item["draft_id"]])
            _persist_editor_state(clear_stale_mp4=True)
            if clean_sfile and os.path.isfile(clean_sfile):
                try:
                    with open(clean_sfile, "w", encoding="utf-8") as sf:
                        json.dump(
                            {
                                "editor_mode": "news",
                                "storyboards": [it["sb"].to_dict() for it in state["items"]],
                                "active_index": state["active_idx"],
                            },
                            sf,
                            ensure_ascii=False,
                            indent=2,
                        )
                except Exception:
                    pass
            _notify(page, "📰 뉴스 초안을 뉴스 전용 대기함에 저장했습니다. (도장 대기함과는 완전 분리)", ft.Colors.RED_700)
            _load_active_episode_into_ui()
            return
        if not item.get("draft_id"):
            saved_entry = enqueue_shorts_draft(
                sb,
                source_type=str(item.get("source_type") or "studio"),
                queue_path=queue_path,
                extra_fields={"editor_popup_shown": True},
            )
            item["draft_id"] = str(saved_entry.get("draft_id") or "")
            _persist_editor_state(clear_stale_mp4=True)
            _notify(page, f"승인 대기함에 새 초안으로 저장했습니다! ({item['draft_id']})", ft.Colors.TEAL_700)
        else:
            _persist_editor_state(clear_stale_mp4=True)
            _notify(page, "수정 내용을 초안에 저장했습니다! (메인 앱·폰 포탈 반영)", ft.Colors.TEAL_700)
        _load_active_episode_into_ui()

    def _start_render(auto_play: bool = False) -> None:
        if state["busy"]:
            return
        sb = _sync_fields_to_sb()
        if not sb.scenes:
            _notify(page, "최소 1개 이상의 장면을 추가해주세요.", ft.Colors.ORANGE_700)
            return

        state["busy"] = True
        target_item = _current_item()
        target_idx = state["active_idx"]
        state["busy"] = True
        _refresh_output_buttons()
        progress_bar.visible = True
        progress_bar.value = None
        status_text.value = "🎬 성우 더빙 및 9:16 숏츠 영상 렌더링 중..."
        _safe_page_update(page)

        def _bg() -> None:
            try:
                item = target_item
                did = str(item.get("draft_id") or "").strip()
                prev_mp4 = str(item.get("output_mp4") or "").strip()
                prev_thumb = str(item.get("thumbnail_path") or "").strip()

                outputs_dir = _get_outputs_dir()
                if did:
                    out_path = os.path.join(outputs_dir, build_readable_output_filename(sb, draft_id=did))
                else:
                    out_path = os.path.join(outputs_dir, build_readable_output_filename(sb))

                # On Windows, if the existing MP4 is locked by a media player, pick a clean non-locked variant
                if os.path.isfile(out_path):
                    try:
                        with open(out_path, "ab"):
                            pass
                    except OSError:
                        base_o, ext_o = os.path.splitext(out_path)
                        for v_i in range(2, 6):
                            cand_o = f"{base_o}_v{v_i}{ext_o}"
                            if not os.path.isfile(cand_o):
                                out_path = cand_o
                                break

                def _cb(step: int, total: int, msg: str) -> None:
                    progress_bar.value = step / float(max(1, total))
                    status_text.value = f"[{step}/{total}] {msg}"
                    _safe_page_update(page)

                render_sb = ShortsStoryboard.from_dict(sb.to_dict())
                t_date = _resolve_item_target_date(item, did)
                rendered = render_storyboard(render_sb, out_path, on_progress=_cb, target_date=t_date)
                sb.thumbnail_offset_ms = int(getattr(render_sb, "thumbnail_offset_ms", 0) or 0)
                item["rendered_seasonal_intro"] = bool(getattr(render_sb, "_last_render_seasonal_intro", False))
                item["output_mp4"] = rendered
                item["rendered_bgm_path"] = str(render_sb.bgm_path or "").strip()
                item["dirty_since_render"] = False
                thumb_cand = f"{os.path.splitext(rendered)[0]}_thumb.jpg"
                if os.path.isfile(thumb_cand):
                    item["thumbnail_path"] = thumb_cand
                    if state["active_idx"] == target_idx:
                        t_b64 = _file_to_base64_jpeg(thumb_cand, max_size=(432, 768), quality=85)
                        if t_b64:
                            preview_frame.content = ft.Image(
                                src_base64=t_b64,
                                width=218,
                                height=396,
                                fit=ft.ImageFit.CONTAIN,
                                border_radius=10,
                            )
                if did:
                    update_draft_storyboard(
                        did,
                        sb,
                        output_mp4=rendered,
                        thumbnail_path=str(item.get("thumbnail_path") or ""),
                        clear_stale_mp4=False,
                        queue_path=queue_path,
                        rendered_bgm_path=str(item.get("rendered_bgm_path") or ""),
                        extra_updates={"rendered_seasonal_intro": item["rendered_seasonal_intro"]},
                    )
                try:
                    remove_managed_output_artifacts(
                        mp4_path=prev_mp4,
                        thumb_path=prev_thumb,
                        draft_id=did,
                        keep_mp4=rendered,
                        queue_path=queue_path,
                    )
                except Exception:
                    pass
                status_text.value = f"✅ 렌더링 완료: {os.path.basename(rendered)}"
                _notify(page, f"영상 제작 완료! ({os.path.basename(rendered)})", ft.Colors.GREEN_700)
                if auto_play and rendered and os.path.isfile(rendered):
                    _open_path_in_os(rendered)
            except Exception as ex:
                status_text.value = f"❌ 렌더링 실패: {ex}"
                _notify(page, f"렌더링 오류: {ex}", ft.Colors.RED_700)
            finally:
                state["busy"] = False
                progress_bar.visible = False
                _refresh_output_buttons()
                _safe_page_update(page)

        threading.Thread(target=_bg, daemon=True).start()

    def _on_render_click(_e) -> None:
        _start_render(auto_play=False)

    def _on_upload_click(_e) -> None:
        if state["busy"]:
            return
        sb = _sync_fields_to_sb()
        item = _current_item()
        is_news = is_news_editor_item(item, sb)
        did = str(item.get("draft_id") or "").strip()

        if is_news:
            if not cb_yt.value:
                _notify(page, "뉴스 전용 유튜브 체크박스를 선택해주세요. (인스타·페북·도장 채널은 차단됩니다)", ft.Colors.ORANGE_700)
                return
            if not get_connection_status(config_path=config_path).get("youtube_news", {}).get("connected"):
                _notify(
                    page,
                    "먼저 [뉴스 · 제보] 탭에서 [🔗 뉴스 전용 유튜브 연결]을 완료해주세요. (도장 채널 업로드는 차단됩니다)",
                    ft.Colors.ORANGE_700,
                )
                return
            targets: List[str] = ["youtube"]
        else:
            targets = []
            if cb_yt.value:
                targets.append("youtube")
            if cb_ig.value:
                targets.append("instagram")
            if cb_fb.value:
                targets.append("facebook")
            if not targets:
                _notify(page, "업로드할 SNS를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
                return

        if not did and not sb.scenes:
            _notify(page, "장면이 없어 업로드할 수 없습니다.", ft.Colors.ORANGE_700)
            return

        state["busy"] = True
        btn_upload.text = "⏳ 업로드 중..."
        _refresh_output_buttons()
        progress_bar.visible = True
        progress_bar.value = None
        start_msg = "🚀 SNS 업로드 시작 중... (완료 팝업이 뜰 때까지 창을 닫지 마세요)"
        status_text.value = start_msg
        status_text.color = ft.Colors.BLUE_700
        upload_result_txt.value = start_msg
        upload_result_txt.color = ft.Colors.BLUE_700
        _safe_page_update(page)

        def _on_up_progress(step: int, total: int, msg: str) -> None:
            progress_bar.value = (step / float(max(1, total))) if step > 0 else None
            status_text.value = msg
            status_text.color = ft.Colors.BLUE_700
            upload_result_txt.value = msg
            upload_result_txt.color = ft.Colors.BLUE_700
            _safe_page_update(page)

        def _bg() -> None:
            title_for_dlg = sb.title or sb.hook_text or "라이온 숏츠 #Shorts"
            is_dirty = bool(item.get("dirty_since_render"))
            try:
                if is_news:
                    if did:
                        if is_dirty:
                            item["output_mp4"] = ""
                            item["thumbnail_path"] = ""
                            item["rendered_bgm_path"] = ""
                        update_draft_storyboard(
                            did,
                            sb,
                            output_mp4=str(item.get("output_mp4") or ""),
                            thumbnail_path=str(item.get("thumbnail_path") or ""),
                            clear_stale_mp4=is_dirty,
                            queue_path=queue_path,
                            rendered_bgm_path=str(item.get("rendered_bgm_path") or ""),
                        )
                        pub = approve_and_publish_draft(
                            did,
                            platforms=["youtube_news"],
                            youtube_privacy=str(yt_priv_dd.value or "unlisted"),
                            queue_path=queue_path,
                            config_path=config_path,
                            on_progress=_on_up_progress,
                        )
                        item["dirty_since_render"] = False
                    else:
                        mp4 = "" if is_dirty else str(item.get("output_mp4") or "").strip()
                        if not mp4 or not os.path.isfile(mp4):
                            _on_up_progress(0, 1, "🎬 완성 뉴스 영상이 없어 먼저 렌더링 중...")
                            render_sb = ShortsStoryboard.from_dict(sb.to_dict())
                            mp4 = render_storyboard(
                                render_sb,
                                os.path.join(_get_outputs_dir(), build_readable_output_filename(render_sb)),
                            )
                            item["output_mp4"] = mp4
                            item["rendered_bgm_path"] = render_sb.bgm_path
                            item["dirty_since_render"] = False
                            thumb_cand = f"{os.path.splitext(mp4)[0]}_thumb.jpg"
                            if os.path.isfile(thumb_cand):
                                item["thumbnail_path"] = thumb_cand
                        pub = publish_video_to_platforms(
                            video_path=mp4,
                            platforms=["youtube_news"],
                            title=title_for_dlg,
                            description=sb.description,
                            hashtags=sb.hashtags,
                            thumbnail_path=str(item.get("thumbnail_path") or ""),
                            youtube_privacy=str(yt_priv_dd.value or "unlisted"),
                            config_path=config_path,
                            on_progress=_on_up_progress,
                            bgm_path=str(item.get("rendered_bgm_path") or sb.bgm_path or ""),
                            source_type="news",
                        )
                elif did:
                    if is_dirty:
                        item["output_mp4"] = ""
                        item["thumbnail_path"] = ""
                        item["rendered_bgm_path"] = ""
                    update_draft_storyboard(
                        did,
                        sb,
                        output_mp4=str(item.get("output_mp4") or ""),
                        thumbnail_path=str(item.get("thumbnail_path") or ""),
                        clear_stale_mp4=is_dirty,
                        queue_path=queue_path,
                        rendered_bgm_path=str(item.get("rendered_bgm_path") or ""),
                    )
                    pub = approve_and_publish_draft(
                        did,
                        platforms=targets,
                        youtube_privacy=str(yt_priv_dd.value or "public"),
                        queue_path=queue_path,
                        config_path=config_path,
                        on_progress=_on_up_progress,
                    )
                    item["dirty_since_render"] = False
                else:
                    mp4 = "" if is_dirty else str(item.get("output_mp4") or "").strip()
                    used_bgm_path = str(item.get("rendered_bgm_path") or "").strip() or sb.bgm_path
                    if not mp4 or not os.path.isfile(mp4):
                        _on_up_progress(0, len(targets), "🎬 완성 영상이 없어 먼저 렌더링 중...")
                        render_sb = ShortsStoryboard.from_dict(sb.to_dict())
                        mp4 = render_storyboard(
                            render_sb,
                            os.path.join(_get_outputs_dir(), build_readable_output_filename(render_sb)),
                        )
                        sb.thumbnail_offset_ms = int(getattr(render_sb, "thumbnail_offset_ms", 0) or 0)
                        used_bgm_path = render_sb.bgm_path
                        item["output_mp4"] = mp4
                        item["rendered_bgm_path"] = used_bgm_path
                        item["dirty_since_render"] = False
                        thumb_cand = f"{os.path.splitext(mp4)[0]}_thumb.jpg"
                        if os.path.isfile(thumb_cand):
                            item["thumbnail_path"] = thumb_cand
                    pub = publish_video_to_platforms(
                        video_path=mp4,
                        platforms=targets,
                        title=title_for_dlg,
                        description=sb.description,
                        hashtags=sb.hashtags,
                        thumbnail_path=str(item.get("thumbnail_path") or ""),
                        youtube_privacy=str(yt_priv_dd.value or "public"),
                        config_path=config_path,
                        on_progress=_on_up_progress,
                        bgm_path=used_bgm_path,
                        thumb_offset_ms=int(getattr(sb, "thumbnail_offset_ms", 0) or 0),
                    )
                msgs = list(pub.get("success_msgs") or []) + list(pub.get("failure_msgs") or [])
                summary_line = " | ".join(msgs) or "업로드 완료"
                is_all_ok = bool(pub.get("succeeded")) and not bool(pub.get("failed"))
                if is_all_ok and not is_news:
                    if did:
                        item["output_mp4"] = ""
                        item["thumbnail_path"] = ""
                    else:
                        try:
                            from modules.sns.storage_cleanup import (
                                archive_athlete_shorts_video,
                                extract_athlete_name_for_archive,
                            )

                            eff_app_dir = os.path.dirname(os.path.abspath(queue_path)) if queue_path else None
                            ath_name = extract_athlete_name_for_archive(
                                title=title_for_dlg or sb.title or "",
                                series_name=sb.series_name,
                                source_type=str(item.get("source_type") or ""),
                                theme=str(getattr(sb, "theme", "") or ""),
                            )
                            cand_mp4 = str(item.get("output_mp4") or "")
                            if ath_name and cand_mp4 and os.path.isfile(cand_mp4):
                                archive_athlete_shorts_video(
                                    cand_mp4,
                                    ath_name,
                                    storyboard=sb,
                                    title=title_for_dlg or sb.title or "",
                                    app_data_dir=eff_app_dir,
                                    move=True,
                                )
                        except Exception:
                            pass
                        try:
                            removed = remove_managed_output_artifacts(
                                mp4_path=str(item.get("output_mp4") or ""),
                                thumb_path=str(item.get("thumbnail_path") or ""),
                                queue_path=queue_path,
                            )
                            if removed > 0:
                                item["output_mp4"] = ""
                                item["thumbnail_path"] = ""
                        except Exception:
                            pass
                res_color = (
                    ft.Colors.GREEN_800
                    if is_all_ok
                    else (ft.Colors.ORANGE_800 if pub.get("succeeded") else ft.Colors.RED_700)
                )
                status_text.value = f"{'✅' if pub.get('succeeded') else '❌'} {summary_line}"
                status_text.color = res_color
                upload_result_txt.value = summary_line
                upload_result_txt.color = res_color
                _refresh_output_buttons()
                _notify(
                    page,
                    "업로드 결과: " + " / ".join(msgs),
                    ft.Colors.GREEN_700 if not pub.get("failed") else ft.Colors.ORANGE_800,
                )
                show_upload_result_dialog(
                    page,
                    f"[뉴스 채널] {title_for_dlg}" if is_news else title_for_dlg,
                    pub_res=pub,
                )
            except Exception as ex:
                err_line = f"❌ 업로드 오류: {ex}"
                status_text.value = err_line
                status_text.color = ft.Colors.RED_700
                upload_result_txt.value = err_line
                upload_result_txt.color = ft.Colors.RED_700
                _notify(page, f"업로드 실패: {ex}", ft.Colors.RED_700)
                show_upload_result_dialog(
                    page,
                    f"[뉴스 채널] {title_for_dlg}" if is_news else title_for_dlg,
                    error_msg=str(ex),
                )
            finally:
                state["busy"] = False
                cur_m = _current_mode()
                btn_upload.text = (
                    "📺 뉴스 유튜브 업로드"
                    if cur_m == "news"
                    else ("🚀 릴스 업로드" if cur_m == "reel" else "🚀 SNS 업로드")
                )
                progress_bar.visible = False
                _refresh_output_buttons()
                _safe_page_update(page)

        threading.Thread(target=_bg, daemon=True).start()

    def _on_play_or_render_click(_e) -> None:
        mp4 = str(_current_item().get("output_mp4") or "")
        if mp4 and os.path.isfile(mp4):
            _open_path_in_os(mp4)
            return
        _start_render(auto_play=True)

    def _on_open_dir_click(_e=None) -> None:
        mp4 = str(_current_item().get("output_mp4") or "")
        if mp4 and os.path.isfile(mp4):
            _open_containing_folder(mp4)
        else:
            _open_path_in_os(_get_outputs_dir())

    btn_play_mp4.on_click = _on_play_or_render_click
    btn_open_dir.on_click = _on_open_dir_click
    _THEME_TO_MOOD = {
        "action": "energetic",
        "news": "news",
        "kids": "fun",
        "series": "warm",
    }

    def _on_theme_change(_e=None) -> None:
        if state.get("loading_ui"):
            return
        sb = _sync_fields_to_sb()
        sb.mood = _THEME_TO_MOOD.get(sb.theme, sb.mood)
        _refresh_cover_preview()

    def _on_pacing_option_change(_e=None) -> None:
        if state.get("loading_ui"):
            return
        sb = _sync_fields_to_sb()
        _current_item()["dirty_since_render"] = True
        if _e is not None and getattr(_e, "control", None) is voice_dd and sb.theme not in ("news", "reel"):
            try:
                from modules.sns.topic_matcher import sync_storyboard_anchor_clip_for_voice

                if sync_storyboard_anchor_clip_for_voice(sb, record_usage=False):
                    _rebuild_scene_rows()
                    _refresh_cover_preview(sync=False)
                    status_text.value = (
                        f"🦁 성우 성별에 맞춰 사자 앵커를 자동 교체했습니다 "
                        f"({os.path.basename(sb.scenes[0].media_path)})"
                    )
                    status_text.color = ft.Colors.TEAL_800
                    _safe_page_update(page)
                    return
            except Exception:
                pass
        _refresh_script_preview()
        if _e is not None and getattr(_e, "control", None) is speed_dd and sb.scenes:
            _, est_sec = estimate_storyboard_duration(sb)
            sr_key = format_speech_rate_key(float(sb.render.speech_rate or DEFAULT_SPEECH_RATE))
            status_text.value = f"🗣️ 말속도 {sr_key}배 적용 (예상 약 {est_sec:.1f}초 · 다시 렌더링 시 반영)"
            status_text.color = ft.Colors.TEAL_800
        _safe_page_update(page)

    def _on_target_dur_change(_e=None) -> None:
        if state.get("loading_ui"):
            return
        sb = _sync_fields_to_sb()
        _current_item()["dirty_since_render"] = True
        _refresh_script_preview()
        raw_t = float(sb.render.target_duration_sec or 0.0)
        if raw_t > 0.0 and sb.scenes:
            _, est_sec = estimate_storyboard_duration(sb)
            if _needs_duration_compression(sb, raw_t, margin_sec=3.5):
                status_text.value = (
                    f"⚠️ 현재 대본은 약 {est_sec:.1f}초(목표 {int(round(raw_t))}초 초과)입니다. "
                    "대본을 줄이려면 [✨ 목표 길이에 맞춰 AI 대본 다시 쓰기] 버튼을 눌러주세요."
                )
                status_text.color = ft.Colors.ORANGE_800
            else:
                status_text.value = f"✅ 목표 길이 {int(round(raw_t))}초 설정됨 (현재 예상 약 {est_sec:.1f}초)"
                status_text.color = ft.Colors.TEAL_800
        else:
            status_text.value = "ℹ️ 목표 길이: 자동(원본 대본 길이 그대로)"
            status_text.color = ft.Colors.BLUE_GREY_700
        _safe_page_update(page)

    def _on_compress_click(_e=None) -> None:
        raw_t = float(target_dur_dd.value or 0.0)
        _run_compress(raw_t, save_as_new_if_missing=False, reason_prefix="")

    def _on_reel_custom_rebuild(_e=None) -> None:
        if state.get("busy"):
            return
        item = _current_item()
        sb = _sync_fields_to_sb()
        src_vids: List[str] = []
        for p in list(item.get("source_media_paths") or []):
            if p and os.path.isfile(str(p)) and str(p) not in src_vids:
                src_vids.append(str(p))
        if not src_vids:
            for sc in sb.ordered_scenes():
                if sc.media_type == "video" and sc.media_path and os.path.isfile(sc.media_path) and sc.media_path not in src_vids:
                    src_vids.append(sc.media_path)
        if not src_vids:
            _notify(page, "먼저 [➕ 영상 컷 추가]로 원본 동영상을 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
            return

        memo_val = (reel_custom_memo_field.value or "").strip() or (title_field.value or "").strip()
        focus_val = str(reel_custom_focus_dd.value or "").strip().lower()
        try:
            zoom_ovr = float(reel_custom_zoom_dd.value or "0")
        except (TypeError, ValueError):
            zoom_ovr = 0.0
        try:
            parts_val = max(1, min(2, int(reel_custom_parts_dd.value or "1")))
        except (TypeError, ValueError):
            parts_val = 1
        preset_val = str(reel_preset_dd.value or "auto")
        sel_plats: List[str] = []
        if cb_yt.value:
            sel_plats.append("youtube")
        if cb_ig.value:
            sel_plats.append("instagram")
        if cb_fb.value:
            sel_plats.append("facebook")
        if not sel_plats:
            sel_plats = ["youtube", "instagram", "facebook"]

        state["busy"] = True
        target_idx = state["active_idx"]
        _refresh_output_buttons()
        progress_bar.visible = True
        progress_bar.value = None
        status_text.value = "✨ 커스텀 설정으로 AI 하이라이트 분석 & 영상 렌더링 중..."
        status_text.color = ft.Colors.PINK_800
        _safe_page_update(page)

        def _bg_rebuild() -> None:
            try:
                from modules.sns.reel_editor import plan_field_reel_series

                sbs = plan_field_reel_series(
                    media_paths=src_vids,
                    memo=memo_val,
                    preset=preset_val,
                    target_duration_sec=28.0,
                    bgm_path=str(sb.bgm_path or "").strip(),
                    use_ai=True,
                    use_vision=True,
                    max_parts=parts_val,
                    include_finish_snapshot=True,
                    focus_athlete=focus_val,
                    show_score_popups=False,
                    default_zoom_override=zoom_ovr,
                    title_override=memo_val[:48] if memo_val else "",
                )
                first_sb = sbs[0]
                item["sb"] = first_sb
                item["needs_custom_setup"] = False
                item["status"] = "pending_approval"
                item["custom_focus_athlete"] = focus_val
                item["preferred_platforms"] = list(sel_plats)
                item["source_media_paths"] = list(src_vids)

                did = str(item.get("draft_id") or "").strip()
                outputs_dir = _get_outputs_dir()
                out_path = os.path.join(
                    outputs_dir,
                    build_readable_output_filename(first_sb, draft_id=did) if did else build_readable_output_filename(first_sb),
                )

                def _cb_rb(step: int, total: int, msg: str) -> None:
                    progress_bar.value = step / float(max(1, total))
                    status_text.value = f"[{step}/{total}] {msg}"
                    _safe_page_update(page)

                render_sb = ShortsStoryboard.from_dict(first_sb.to_dict())
                rendered = render_storyboard(render_sb, out_path, on_progress=_cb_rb)
                first_sb.thumbnail_offset_ms = int(getattr(render_sb, "thumbnail_offset_ms", 0) or 0)
                thumb_cand = f"{os.path.splitext(rendered)[0]}_thumb.jpg"
                thumb_p = thumb_cand if os.path.isfile(thumb_cand) else ""
                item["output_mp4"] = rendered
                item["thumbnail_path"] = thumb_p
                item["rendered_bgm_path"] = str(render_sb.bgm_path or "").strip()
                item["dirty_since_render"] = False

                if did:
                    update_draft_storyboard(
                        did,
                        first_sb,
                        output_mp4=rendered,
                        thumbnail_path=thumb_p,
                        clear_stale_mp4=False,
                        queue_path=queue_path,
                        rendered_bgm_path=item["rendered_bgm_path"],
                        status="pending_approval",
                        extra_updates={
                            "needs_custom_setup": False,
                            "custom_focus_athlete": focus_val,
                            "preferred_platforms": list(sel_plats),
                            "source_media_paths": list(src_vids),
                            "editor_popup_shown": True,
                        },
                    )
                else:
                    saved = enqueue_shorts_draft(
                        first_sb,
                        source_type="field_reel",
                        output_mp4=rendered,
                        thumbnail_path=thumb_p,
                        queue_path=queue_path,
                        extra_fields={
                            "preferred_platforms": list(sel_plats),
                            "source_media_paths": list(src_vids),
                            "custom_focus_athlete": focus_val,
                            "editor_popup_shown": True,
                        },
                    )
                    item["draft_id"] = str(saved.get("draft_id") or "")

                # Append Part 2 if user chose 2-part split
                for extra_sb in sbs[1:]:
                    extra_entry = enqueue_shorts_draft(
                        extra_sb,
                        source_type=str(item.get("source_type") or "field_reel"),
                        queue_path=queue_path,
                        extra_fields={
                            "preferred_platforms": list(sel_plats),
                            "source_media_paths": list(src_vids),
                            "custom_focus_athlete": focus_val,
                            "editor_popup_shown": True,
                        },
                    )
                    state["items"].append(
                        {
                            "draft_id": str(extra_entry.get("draft_id") or ""),
                            "status": "pending_approval",
                            "needs_custom_setup": False,
                            "source_type": str(extra_entry.get("source_type") or "field_reel"),
                            "source_media_paths": list(src_vids),
                            "custom_focus_athlete": focus_val,
                            "preferred_platforms": list(sel_plats),
                            "scheduled_platforms": [],
                            "output_mp4": "",
                            "thumbnail_path": "",
                            "sb": extra_sb,
                        }
                    )

                if state["active_idx"] == target_idx:
                    _load_active_episode_into_ui()
                status_text.value = f"✅ 커스텀 하이라이트 완성 ({len(sbs)}편) — [완성 영상 바로 재생]으로 확인하세요!"
                status_text.color = ft.Colors.GREEN_800
                _notify(page, f"📸 커스텀 릴스 완성! ({os.path.basename(rendered)})", ft.Colors.GREEN_700)
            except Exception as ex:
                status_text.value = f"❌ 커스텀 구성 실패: {ex}"
                status_text.color = ft.Colors.RED_700
                _notify(page, f"커스텀 구성 오류: {ex}", ft.Colors.RED_700)
            finally:
                state["busy"] = False
                progress_bar.visible = False
                _refresh_output_buttons()
                _safe_page_update(page)

        threading.Thread(target=_bg_rebuild, daemon=True).start()

    def _on_full_bleed_change(_e=None) -> None:
        if state.get("loading_ui"):
            return
        if bool(full_bleed_sw.value):
            ticker_sw.value = False
        _sync_fields_to_sb()
        _current_item()["dirty_since_render"] = True
        _refresh_cover_preview(sync=False)
        status_text.value = (
            "📱 전체화면 9:16 신버전 적용 ([🎬 영상 렌더링]을 누르면 새 영상에 반영됩니다)"
            if bool(full_bleed_sw.value)
            else "🖼️ 기존 박스형 화면 선택 ([🎬 영상 렌더링]을 누르면 새 영상에 반영됩니다)"
        )
        status_text.color = ft.Colors.TEAL_800
        _safe_page_update(page)

    theme_dd.on_change = _on_theme_change
    voice_dd.on_change = _on_pacing_option_change
    bgm_dd.on_change = _on_pacing_option_change
    outro_sw.on_change = _on_pacing_option_change
    seasonal_intro_sw.on_change = _on_pacing_option_change
    full_bleed_sw.on_change = _on_full_bleed_change
    ticker_sw.on_change = lambda e: (_on_pacing_option_change(e), _refresh_cover_preview(sync=False))
    reel_preset_dd.on_change = _on_pacing_option_change
    color_grade_dd.on_change = _on_pacing_option_change
    target_dur_dd.on_change = _on_target_dur_change
    speed_dd.on_change = _on_pacing_option_change
    dynamic_cut_sw.on_change = _on_pacing_option_change
    btn_compress.on_click = _on_compress_click
    btn_reel_ai_rebuild.on_click = _on_reel_custom_rebuild

    def _on_delete_draft_click(_e=None) -> None:
        if state.get("busy"):
            return
        idx = int(state.get("active_idx") or 0)
        item = _current_item()
        cur_mode = _current_mode()
        did = str(item.get("draft_id") or "").strip()
        if did:
            dismiss_draft(did, queue_path=queue_path)
        items_list = state["items"]
        if 0 <= idx < len(items_list):
            items_list.pop(idx)
        if items_list:
            state["active_idx"] = max(0, min(idx, len(items_list) - 1))
            _load_active_episode_into_ui()
            status_text.value = "🗑️ 현재 편 초안을 삭제했습니다."
            _notify(page, "🗑️ 현재 편 초안을 삭제했습니다.", ft.Colors.BLUE_GREY_700)
        else:
            state["items"] = [_make_blank_item_for_mode(cur_mode)]
            state["active_idx"] = 0
            if clean_sfile:
                try:
                    with open(clean_sfile, "w", encoding="utf-8") as sf:
                        json.dump(
                            {
                                "editor_mode": cur_mode,
                                "storyboards": [],
                                "active_index": 0,
                            },
                            sf,
                            ensure_ascii=False,
                            indent=2,
                        )
                except Exception:
                    pass
            _load_active_episode_into_ui()
            status_text.value = "🗑️ 초안을 삭제하고 빈 화면으로 초기화했습니다."
            _notify(page, "🗑️ 초안을 삭제하고 빈 화면으로 초기화했습니다.", ft.Colors.BLUE_GREY_700)
        _safe_page_update(page)

    btn_save.on_click = _on_save_click
    btn_render.on_click = _on_render_click
    btn_upload.on_click = _on_upload_click
    btn_delete_draft.on_click = _on_delete_draft_click

    top_bar = ft.Container(
        padding=ft.padding.symmetric(horizontal=14, vertical=10),
        bgcolor=ft.Colors.WHITE,
        border_radius=12,
        border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            wrap=True,
            controls=[
                ft.Column(
                    spacing=2,
                    controls=[
                        header_title_text,
                        header_sub_text,
                    ],
                ),
                ep_switcher_row,
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        ft.OutlinedButton("📂 완성 영상 폴더", icon=ft.Icons.FOLDER_OPEN, on_click=_on_open_dir_click),
                        btn_save,
                        btn_render,
                        btn_upload,
                        btn_schedule_top,
                        btn_delete_draft,
                    ],
                ),
            ],
        ),
    )

    def _on_auto_privacy_blur_click(_e) -> None:
        if state.get("busy"):
            return
        sb = _sync_fields_to_sb()
        if not sb.scenes:
            return
        target_item = _current_item()
        target_idx = state["active_idx"]
        state["busy"] = True
        _refresh_output_buttons()
        status_text.value = "🛡️ 모든 장면 심판·관중·타선수 얼굴 및 이름 자동 분석 중..."
        _safe_page_update(page)

        def _bg_all() -> None:
            try:
                blurred_cnt = 0
                region_cnt = 0
                unverified_cnt = 0
                for sc in sb.scenes:
                    if sc.media_type != "image" or not sc.media_path or is_visual_card_path(sc.media_path):
                        continue
                    res = protect_image_privacy(sc.media_path, mode="third_party")
                    if res.get("verified") is False:
                        unverified_cnt += 1
                    if res.get("blurred") and res.get("path") and os.path.isfile(res["path"]):
                        if res["path"] != sc.media_path:
                            sc.media_path = res["path"]
                        blurred_cnt += 1
                        region_cnt += int(res.get("regions_count") or 0)
                if blurred_cnt > 0:
                    _persist_editor_state(clear_stale_mp4=True, target_item=target_item)
                    if state["active_idx"] == target_idx:
                        _rebuild_scene_rows()
                        _refresh_cover_preview(sync=False)
                    warn_tail = f" (미점검 {unverified_cnt}장 확인 필요)" if unverified_cnt > 0 else ""
                    status_text.value = f"🛡️ 초상권 보호 완료: 사진 {blurred_cnt}장 / {region_cnt}개 영역 모자이크 적용{warn_tail}"
                    _notify(page, f"초상권 보호 블러 완료! (사진 {blurred_cnt}장 · {region_cnt}곳){warn_tail}", ft.Colors.TEAL_700)
                elif unverified_cnt > 0:
                    status_text.value = f"⚠️ 초상권 자동 점검 미완료({unverified_cnt}장) — 업로드 전 얼굴 블러를 직접 확인하세요."
                    _notify(page, f"초상권 자동 점검 미완료({unverified_cnt}장) — 직접 확인이 필요합니다.", ft.Colors.ORANGE_700)
                else:
                    status_text.value = "ℹ️ 모든 사진이 도장 내부/보호 완료 상태로 확인되었습니다."
                    _notify(page, "제3자·관중·심판 얼굴이 감지되지 않았습니다.", ft.Colors.BLUE_GREY_700)
            except Exception as ex:
                status_text.value = f"⚠️ 자동 블러 오류: {ex}"
                _notify(page, f"자동 블러 오류: {ex}", ft.Colors.ORANGE_700)
            finally:
                state["busy"] = False
                _refresh_output_buttons()
                _safe_page_update(page)

        threading.Thread(target=_bg_all, daemon=True).start()

    pacing_compress_row = ft.Row([target_dur_dd, speed_dd, btn_compress], spacing=8, wrap=True)
    ticker_row = ft.Row([ticker_sw, ticker_field], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    switches_row = ft.Row([full_bleed_sw, seasonal_intro_sw, outro_sw, dynamic_cut_sw], spacing=14, wrap=True)
    btn_auto_blur = ft.OutlinedButton(
        text="🛡️ 초상권 자동 모자이크",
        on_click=_on_auto_privacy_blur_click,
    )
    video_only_exts = sorted(ext.lstrip(".") for ext in VIDEO_EXTS)
    btn_add_media = ft.ElevatedButton(
        text="➕ 사진·영상 장면 추가",
        icon=ft.Icons.ADD_PHOTO_ALTERNATE,
        bgcolor=ft.Colors.TEAL_600,
        color=ft.Colors.WHITE,
        on_click=lambda _: pick_files_cross_platform(
            add_media_picker,
            _apply_added_media_paths,
            prompt="추가할 동영상을 선택하세요" if _current_mode() == "reel" else "추가할 사진·영상을 선택하세요",
            allowed_extensions=video_only_exts if _current_mode() == "reel" else allowed_exts,
            allow_multiple=True,
            callback_slot=add_picker_slot,
            on_error=lambda m: _notify(page, m, ft.Colors.RED_700),
        ),
    )

    left_col = ft.ListView(
        expand=3,
        spacing=10,
        padding=4,
        controls=[
            ft.Container(
                padding=14,
                border_radius=12,
                bgcolor=ft.Colors.WHITE,
                border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                content=ft.Column(
                    spacing=8,
                    controls=[
                        settings_title_text,
                        reel_custom_setup_panel,
                        news_fact_banner,
                        ft.Row([hook_field, title_field], spacing=8),
                        ft.Row([thumb_field, cta_field], spacing=8),
                        tags_field,
                        ft.Row([theme_dd, voice_dd, reel_preset_dd, color_grade_dd, bgm_dd], spacing=8, wrap=True),
                        pacing_compress_row,
                        ticker_row,
                        switches_row,
                    ],
                ),
            ),
            ft.Container(
                padding=14,
                border_radius=12,
                bgcolor=ft.Colors.WHITE,
                border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                content=ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                scenes_title_text,
                                ft.Row(
                                    spacing=6,
                                    wrap=True,
                                    controls=[
                                        btn_auto_blur,
                                        btn_add_media,
                                    ],
                                ),
                            ],
                        ),
                        scenes_col,
                    ],
                ),
            ),
        ],
    )

    def _on_schedule_draft_click(_e) -> None:
        if state["busy"]:
            return
        sb = _sync_fields_to_sb()
        item = _current_item()
        is_news = is_news_editor_item(item, sb)
        if is_news:
            if not cb_yt.value:
                _notify(page, "뉴스 전용 유튜브 체크박스를 선택해주세요.", ft.Colors.ORANGE_700)
                return
            if not get_connection_status(config_path=config_path).get("youtube_news", {}).get("connected"):
                _notify(
                    page,
                    "먼저 [뉴스 · 제보] 탭에서 [🔗 뉴스 전용 유튜브 연결]을 완료해주세요.",
                    ft.Colors.ORANGE_700,
                )
                return
            targets: List[str] = ["youtube_news"]
        else:
            targets = []
            if cb_yt.value:
                targets.append("youtube")
            if cb_ig.value:
                targets.append("instagram")
            if cb_fb.value:
                targets.append("facebook")
            if not targets:
                _notify(page, "예약할 SNS를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
                return
        if not sb.scenes:
            _notify(page, "장면을 먼저 1개 이상 추가해주세요.", ft.Colors.ORANGE_700)
            return
        did = str(item.get("draft_id") or "").strip()
        is_dirty = bool(item.get("dirty_since_render"))
        if did:
            live_q = load_draft_queue(queue_path=queue_path)
            live_entry = next((d for d in live_q if d.get("draft_id") == did), None)
            live_st = str((live_entry or {}).get("status") or "")
            if live_st in ("published", "publishing"):
                _notify(page, f"이미 {'업로드 완료' if live_st == 'published' else '업로드 진행 중'}인 초안이라 예약할 수 없습니다.", ft.Colors.ORANGE_700)
                return
            if is_dirty:
                item["output_mp4"] = ""
                item["thumbnail_path"] = ""
                item["rendered_bgm_path"] = ""
            update_draft_storyboard(
                did,
                sb,
                output_mp4=str(item.get("output_mp4") or ""),
                thumbnail_path=str(item.get("thumbnail_path") or ""),
                clear_stale_mp4=is_dirty,
                queue_path=queue_path,
                rendered_bgm_path=str(item.get("rendered_bgm_path") or ""),
            )
            item["dirty_since_render"] = False
        else:
            src_save = "news" if is_news else str(item.get("source_type") or "studio")
            saved_entry = enqueue_shorts_draft(
                sb,
                source_type=src_save,
                queue_path=queue_path,
                extra_fields={"editor_popup_shown": True},
            )
            did = str(saved_entry.get("draft_id") or "")
            item["draft_id"] = did
            item["dirty_since_render"] = False
            mark_draft_popup_shown([did])
        if is_news:
            res = schedule_news_drafts_in_order(
                draft_ids=[did],
                youtube_privacy=str(yt_priv_dd.value or "unlisted"),
                queue_path=queue_path,
                start_daemon=(os.environ.get("LION_EDITOR_SUBPROCESS") != "1"),
            )
        else:
            res = schedule_drafts_in_order(
                draft_ids=[did],
                platforms=targets,
                youtube_privacy=str(yt_priv_dd.value or "public"),
                queue_path=queue_path,
                start_daemon=(os.environ.get("LION_EDITOR_SUBPROCESS") != "1"),
            )
        if res:
            plat_ko = {
                "youtube": "도장YT",
                "youtube_news": "스포츠팩트TV",
                "instagram": "인스타",
                "facebook": "페북",
            }
            p_slots = res[0].get("platform_scheduled_at") if isinstance(res[0].get("platform_scheduled_at"), dict) else {}
            uniq_times = set(p_slots.values())
            if len(uniq_times) > 1:
                slot_detail = " · ".join(
                    f"{plat_ko.get(k, k)} {str(v)[5:16].replace('T', ' ')}"
                    for k, v in p_slots.items()
                )
                msg = f"🗓️ 플랫폼별 딜레이 예약 완료! ({slot_detail})"
            else:
                slot_s = str(res[0].get("scheduled_publish_at") or "")[5:16].replace("T", " ")
                ch_lbl = "스포츠 팩트TV" if is_news else "자동 순서"
                msg = f"🗓️ {ch_lbl} 예약 완료! ({slot_s} 자동 발행 예정)"
            upload_result_txt.value = msg
            upload_result_txt.color = ft.Colors.RED_800 if is_news else ft.Colors.INDIGO_800
            status_text.value = msg
            status_text.color = ft.Colors.RED_800 if is_news else ft.Colors.INDIGO_800
            _notify(page, msg, ft.Colors.RED_700 if is_news else ft.Colors.INDIGO_700)
            _safe_page_update(page)
        else:
            _notify(page, "예약 가능한 상태가 아닙니다. 초안 상태를 확인해주세요.", ft.Colors.ORANGE_700)

    btn_schedule_top.on_click = _on_schedule_draft_click
    btn_schedule_draft.on_click = _on_schedule_draft_click

    right_col = ft.Container(
        expand=2,
        padding=14,
        border_radius=12,
        bgcolor=ft.Colors.WHITE,
        border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
        content=ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        preview_title_text,
                        ft.OutlinedButton("🔄 미리보기 갱신", on_click=_refresh_cover_preview),
                    ],
                ),
                preview_frame,
                progress_bar,
                status_text,
                ft.Row([btn_play_mp4, btn_open_dir], spacing=8, alignment=ft.MainAxisAlignment.CENTER),
                ft.Divider(height=8, color=ft.Colors.BLUE_GREY_100),
                summary_title_text,
                ft.Container(
                    width=360,
                    height=120,
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.GREY_50,
                    border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                    content=ft.Column([script_preview_text], scroll=ft.ScrollMode.AUTO, spacing=4),
                ),
                ft.Divider(height=8, color=ft.Colors.BLUE_GREY_100),
                upload_title_text,
                ft.Row([cb_yt, cb_ig, cb_fb], wrap=True, spacing=6, alignment=ft.MainAxisAlignment.CENTER),
                ft.Row([yt_priv_dd, btn_schedule_draft], wrap=True, spacing=8, alignment=ft.MainAxisAlignment.CENTER),
                upload_result_txt,
            ],
        ),
    )

    _load_active_episode_into_ui()

    def _cleanup_overlay_pickers() -> None:
        for picker in (add_media_picker, replace_media_picker):
            try:
                if picker in page.overlay:
                    page.overlay.remove(picker)
            except Exception:
                pass

    return ft.Column(
        expand=True,
        spacing=10,
        data=_cleanup_overlay_pickers,
        controls=[
            top_bar,
            ft.Row(expand=True, spacing=12, vertical_alignment=ft.CrossAxisAlignment.STRETCH, controls=[left_col, right_col]),
        ],
    )


def open_blog_shorts_series_popup(
    page: ft.Page,
    drafts: List[Dict[str, Any]],
    plan_info: Optional[Dict[str, Any]] = None,
    on_drafts_changed: Optional[Callable[[], None]] = None,
    queue_path: Optional[str] = None,
    config_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    force_open: bool = False,
) -> Optional[ft.AlertDialog]:
    """Show an interactive 1..3-part series approval popup immediately after blog->Shorts planning."""
    if page is None or not drafts:
        return None

    mark_draft_popup_shown([str(d.get("draft_id") or "") for d in drafts if d.get("draft_id")])
    if not force_open:
        if isinstance(plan_info, dict) and plan_info.get("auto_scheduled"):
            _notify(
                page,
                f"🗓️ 도장 숏츠 {len(drafts)}편 자동 스케줄 예약 완료! (검수 생략 모드)",
                ft.Colors.INDIGO_700,
            )
            return None
        shorts_pol = get_track_publish_policies(settings_path=settings_path).get("shorts", {})
        if not shorts_pol.get("auto_open_editor", True):
            _notify(
                page,
                f"📥 도장 숏츠 초안 {len(drafts)}편이 대기함에 저장되었습니다. (자동 팝업 OFF)",
                ft.Colors.TEAL_700,
            )
            return None

    sorted_drafts = sorted(drafts, key=lambda d: int(d.get("episode_number") or 0))
    conn = get_connection_status(config_path=config_path)
    cb_yt = ft.Checkbox(label="🎬 유튜브", value=True)
    cb_ig = ft.Checkbox(label="📸 인스타", value=False)
    cb_fb = ft.Checkbox(label="📘 페북", value=False)
    yt_priv_dd = ft.Dropdown(
        label="유튜브 공개",
        value="public",
        width=145,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("public", "전체공개"),
            ft.dropdown.Option("unlisted", "일부공개"),
            ft.dropdown.Option("private", "비공개"),
        ],
    )

    reason_str = str((plan_info or {}).get("reason") or "").strip()
    subtitle = (
        f"{reason_str} · 창을 닫아도 승인 대기함과 스마트폰 포탈에 안전하게 보관됩니다."
        if reason_str
        else "창을 닫아도 승인 대기함과 스마트폰 포탈에 안전하게 보관됩니다."
    )
    overall_status = ft.Text(subtitle, size=12, color=ft.Colors.TEAL_800)

    def _selected_platforms() -> List[str]:
        plats: List[str] = []
        if cb_yt.value:
            plats.append("youtube")
        if cb_ig.value:
            plats.append("instagram")
        if cb_fb.value:
            plats.append("facebook")
        return plats

    item_states: Dict[str, Dict[str, Any]] = {}
    ep_cards: List[ft.Control] = []
    popup_busy = {"active": False}

    for d in sorted_drafts:
        did = str(d.get("draft_id") or "")
        sb_dict = d.get("storyboard") if isinstance(d.get("storyboard"), dict) else {}
        scenes = sb_dict.get("scenes") if isinstance(sb_dict.get("scenes"), list) else []
        script_lines = [
            f"{i + 1}컷: {str(sc.get('narration') or '').strip()}"
            for i, sc in enumerate(scenes)
            if str(sc.get("narration") or "").strip()
        ]
        if sb_dict.get("ending_cta"):
            script_lines.append(f"마무리: {str(sb_dict.get('ending_cta') or '').strip()}")
        full_script_preview = "\n".join(script_lines)
        ep_no = int(d.get("episode_number") or 0)
        ep_tot = int(d.get("total_episodes") or len(sorted_drafts))
        badge_lbl = f"{ep_no}/{ep_tot}부" if ep_tot > 1 else "단편"

        st_label = ft.Text("⏳ 승인 대기 중", size=11, color=ft.Colors.BLUE_GREY_700)
        btn_edit = ft.OutlinedButton("✏️ 새 창 편집")
        btn_upload = ft.ElevatedButton("🚀 이 편 업로드", bgcolor=ft.Colors.TEAL_700, color=ft.Colors.WHITE, height=34)
        btn_dismiss = ft.TextButton("🗑️ 제외")
        card_box = ft.Container(
            padding=10,
            border_radius=10,
            bgcolor=ft.Colors.TEAL_50,
            border=ft.border.all(1, ft.Colors.TEAL_200),
        )
        item_states[did] = {"status": "pending", "label": st_label, "card": card_box, "btn_up": btn_upload, "btn_dis": btn_dismiss}

        def _mk_item_actions(target_did: str, target_title: str = ""):
            def _on_edit(_e) -> None:
                launch_shorts_editor_window(draft_id=target_did, page=page, editor_mode="shorts")

            def _on_up(_e) -> None:
                if popup_busy["active"]:
                    _notify(page, "다른 편 업로드가 진행 중입니다. 완료 후 눌러주세요.", ft.Colors.ORANGE_700)
                    return
                plats = _selected_platforms()
                if not plats:
                    _notify(page, "업로드할 SNS를 1개 이상 체크해주세요.", ft.Colors.ORANGE_700)
                    return
                info = item_states[target_did]
                if info.get("status") in ("uploading", "published", "dismissed"):
                    return
                popup_busy["active"] = True
                info["status"] = "uploading"
                info["btn_up"].disabled = True
                info["label"].value = "⏳ 렌더링 및 SNS 업로드 중..."
                info["label"].color = ft.Colors.INDIGO_700
                _safe_page_update(page)

                def _bg() -> None:
                    try:
                        res = approve_and_publish_draft(
                            target_did,
                            platforms=plats,
                            youtube_privacy=str(yt_priv_dd.value or "public"),
                            queue_path=queue_path,
                            config_path=config_path,
                        )
                        msgs = list(res.get("success_msgs") or []) + list(res.get("failure_msgs") or [])
                        if res.get("succeeded") and not res.get("failed"):
                            info["status"] = "published"
                            info["label"].value = "✅ 업로드 완료: " + " / ".join(msgs)
                            info["label"].color = ft.Colors.GREEN_800
                        elif res.get("succeeded") and res.get("failed"):
                            info["status"] = "partial_failed"
                            info["btn_up"].disabled = False
                            info["label"].value = "⚠️ 일부 실패(재시도 가능): " + " / ".join(msgs)
                            info["label"].color = ft.Colors.ORANGE_800
                        else:
                            info["status"] = "failed"
                            info["btn_up"].disabled = False
                            info["label"].value = "❌ 실패: " + " / ".join(msgs)
                            info["label"].color = ft.Colors.RED_700
                        if callable(on_drafts_changed):
                            on_drafts_changed()
                        show_upload_result_dialog(page, target_title or "라이온 숏츠", pub_res=res)
                    except Exception as ex:
                        info["status"] = "failed"
                        info["btn_up"].disabled = False
                        info["label"].value = f"❌ 오류: {ex}"
                        info["label"].color = ft.Colors.RED_700
                        show_upload_result_dialog(page, target_title or "라이온 숏츠", error_msg=str(ex))
                    finally:
                        popup_busy["active"] = False
                        _safe_page_update(page)

                threading.Thread(target=_bg, daemon=True).start()

            def _on_dis(_e) -> None:
                dismiss_draft(target_did, queue_path=queue_path)
                info = item_states[target_did]
                info["status"] = "dismissed"
                info["card"].opacity = 0.45
                info["btn_up"].disabled = True
                info["btn_dis"].disabled = True
                info["label"].value = "🗑️ 제외됨"
                if callable(on_drafts_changed):
                    on_drafts_changed()
                _safe_page_update(page)

            return _on_edit, _on_up, _on_dis

        edit_fn, up_fn, dis_fn = _mk_item_actions(did, str(d.get("title") or ""))
        btn_edit.on_click = edit_fn
        btn_upload.on_click = up_fn
        btn_dismiss.on_click = dis_fn

        card_box.content = ft.Column(
            spacing=4,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text(f"[{badge_lbl}] {d.get('title') or ''}", size=13, weight=ft.FontWeight.BOLD, expand=True),
                        st_label,
                    ],
                ),
                ft.Text(
                    f"훅: {sb_dict.get('hook_text') or '-'} · {len(scenes)}컷",
                    size=11,
                    color=ft.Colors.BLUE_GREY_700,
                ),
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.WHITE,
                    border=ft.border.all(1, ft.Colors.TEAL_100),
                    content=ft.Text(
                        full_script_preview or "(대본 없음)",
                        size=11,
                        color=ft.Colors.BLUE_GREY_900,
                        selectable=True,
                    ),
                ),
                ft.Row([btn_edit, btn_upload, btn_dismiss], spacing=8),
            ],
        )
        ep_cards.append(card_box)

    btn_schedule_series = ft.ElevatedButton(
        text="🗓️ 전체 자동 순서 예약 (1부→2부)",
        icon=ft.Icons.SCHEDULE_SEND,
        bgcolor=ft.Colors.INDIGO_700,
        color=ft.Colors.WHITE,
    )

    def _on_schedule_series(_e) -> None:
        plats = _selected_platforms()
        if not plats:
            _notify(page, "예약할 SNS를 1개 이상 체크해주세요.", ft.Colors.ORANGE_700)
            return
        pending_ids = [
            str(d.get("draft_id") or "")
            for d in sorted_drafts
            if item_states.get(str(d.get("draft_id") or ""), {}).get("status") not in ("published", "dismissed", "uploading")
        ]
        if not pending_ids:
            _notify(page, "예약할 남은 편이 없습니다.", ft.Colors.BLUE_GREY_700)
            return
        res = schedule_drafts_in_order(
            draft_ids=pending_ids,
            platforms=plats,
            youtube_privacy=str(yt_priv_dd.value or "public"),
            queue_path=queue_path,
        )
        slot_by_id = {str(r.get("draft_id") or ""): str(r.get("scheduled_publish_at") or "")[5:16].replace("T", " ") for r in res}
        for tid in pending_ids:
            info = item_states.get(tid)
            if info and tid in slot_by_id:
                info["status"] = "scheduled"
                info["label"].value = f"🗓️ 예약됨: {slot_by_id[tid]}"
                info["label"].color = ft.Colors.INDIGO_800
        if callable(on_drafts_changed):
            on_drafts_changed()
        overall_status.value = f"🗓️ {len(res)}편 자동 순서 예약 완료! (1부→2부 도배 방지 랜덤 간격 적용)"
        overall_status.color = ft.Colors.INDIGO_800
        _notify(page, overall_status.value, ft.Colors.INDIGO_700)
        _safe_page_update(page)

    btn_schedule_series.on_click = _on_schedule_series

    btn_upload_all = ft.ElevatedButton(
        text="🚀 전체 시리즈 한 번에 업로드",
        icon=ft.Icons.ROCKET_LAUNCH,
        bgcolor=ft.Colors.BLUE_700,
        color=ft.Colors.WHITE,
    )

    def _on_upload_all(_e) -> None:
        plats = _selected_platforms()
        if not plats:
            _notify(page, "업로드할 SNS를 1개 이상 체크해주세요.", ft.Colors.ORANGE_700)
            return
        pending_ids = [
            str(d.get("draft_id") or "")
            for d in sorted_drafts
            if item_states.get(str(d.get("draft_id") or ""), {}).get("status") not in ("published", "dismissed", "uploading")
        ]
        if not pending_ids:
            _notify(page, "업로드할 남은 편이 없습니다.", ft.Colors.BLUE_GREY_700)
            return

        for tid in pending_ids:
            if tid in item_states:
                item_states[tid]["status"] = "uploading"
                item_states[tid]["btn_up"].disabled = True
        btn_upload_all.disabled = True
        overall_status.value = f"⏳ 전체 {len(pending_ids)}편 순차 렌더링·업로드 중..."
        _safe_page_update(page)

        def _bg_all() -> None:
            ok_cnt = 0
            for idx, tid in enumerate(pending_ids, start=1):
                info = item_states[tid]
                info["btn_up"].disabled = True
                info["label"].value = f"⏳ ({idx}/{len(pending_ids)}) 업로드 중..."
                _safe_page_update(page)
                try:
                    res = approve_and_publish_draft(
                        tid,
                        platforms=plats,
                        youtube_privacy=str(yt_priv_dd.value or "public"),
                        queue_path=queue_path,
                        config_path=config_path,
                    )
                    msgs = list(res.get("success_msgs") or []) + list(res.get("failure_msgs") or [])
                    if res.get("succeeded"):
                        ok_cnt += 1
                        info["status"] = "published"
                        info["label"].value = "✅ 완료: " + " / ".join(msgs)
                        info["label"].color = ft.Colors.GREEN_800
                    else:
                        info["status"] = "failed"
                        info["btn_up"].disabled = False
                        info["label"].value = "❌ 실패: " + " / ".join(msgs)
                        info["label"].color = ft.Colors.RED_700
                except Exception as ex:
                    info["status"] = "failed"
                    info["btn_up"].disabled = False
                    info["label"].value = f"❌ 오류: {ex}"
                    info["label"].color = ft.Colors.RED_700
                _safe_page_update(page)

            if callable(on_drafts_changed):
                on_drafts_changed()
            overall_status.value = f"✅ 시리즈 업로드 완료 ({ok_cnt}/{len(pending_ids)}편 성공)"
            btn_upload_all.disabled = False
            _safe_page_update(page)

        threading.Thread(target=_bg_all, daemon=True).start()

    btn_upload_all.on_click = _on_upload_all

    ep_count = len(sorted_drafts)
    title_str = (
        f"🎬 블로그 발행 완료 → {ep_count}부작 숏츠 시리즈 자동 완성!"
        if ep_count > 1
        else "🎬 블로그 발행 완료 → 숏츠 초안 자동 완성!"
    )
    dlg = ft.AlertDialog(
        modal=True,
        title=ft.Text(title_str, weight=ft.FontWeight.BOLD, size=16),
        content=ft.Container(
            width=760,
            content=ft.Column(
                tight=True,
                spacing=10,
                controls=[
                    overall_status,
                    ft.Row([cb_yt, cb_ig, cb_fb, yt_priv_dd], wrap=True, spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    ft.Column(ep_cards, spacing=8, scroll=ft.ScrollMode.AUTO, height=340),
                ],
            ),
        ),
        actions=[
            ft.TextButton("닫기 (대기함 보관)", on_click=lambda _: _close_dialog(page, dlg)),
            btn_schedule_series,
            btn_upload_all,
        ],
        actions_alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
    )
    _open_dialog(page, dlg)
    return dlg


def _standalone_main(draft_id: str = "", session_file: str = "", editor_mode: str = "") -> None:
    def _target(page: ft.Page) -> None:
        m = str(editor_mode or "").strip().lower()
        meta = EDITOR_MODE_META.get(m, EDITOR_MODE_META["shorts"])
        page.title = meta["window_title"]
        page.window.width = 1240
        page.window.height = 840
        page.theme_mode = ft.ThemeMode.LIGHT
        page.bgcolor = ft.Colors.BLUE_GREY_50
        page.padding = 12
        page.add(build_shorts_editor_view(page, draft_id=draft_id, session_file=session_file, editor_mode=m))

    ft.app(target=_target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Lion Shorts Custom Editor Window")
    parser.add_argument("--draft-id", default="", help="Queued draft ID to edit")
    parser.add_argument("--session-file", default="", help="Temporary session JSON path")
    parser.add_argument("--mode", default="", help="Dedicated editor mode: shorts | reel | news")
    args = parser.parse_args()
    _standalone_main(draft_id=args.draft_id, session_file=args.session_file, editor_mode=args.mode)
