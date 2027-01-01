# -*- coding: utf-8 -*-
"""Beginner-friendly Flet UI for the v2.0 Shorts Studio (5 Dedicated Sub-Tabs: Dojang + Isolated News)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import weakref
import webbrowser
from typing import Any, Callable, Dict, List, Optional

import flet as ft

from modules.sns.bgm_generator import (
    MIXKIT_MUSIC_URL,
    YOUTUBE_AUDIO_LIBRARY_URL,
    ensure_default_bgms,
    get_bgm_for_mood,
    get_user_bgm_dir,
    import_bgm_from_downloads,
    list_bgm_catalog,
)
from modules.sns.blog_to_shorts import (
    _get_draft_queue_path,
    approve_and_publish_draft,
    dismiss_draft,
    enqueue_shorts_draft,
    load_draft_queue,
    plan_blog_to_shorts,
    update_draft_storyboard,
)
from modules.sns.comment_manager import (
    _get_comment_inbox_path,
    _get_tip_queue_path,
    get_comment_auto_settings,
    get_comment_notification_summary,
    load_comment_inbox,
    load_tip_queue,
    mark_comment_resolved,
    mark_tip_status,
    save_comment_auto_settings,
    send_manual_reply,
    sort_comments_newest_first,
    sync_and_triage_comments,
)
from modules.sns.media_utils import (
    IMAGE_EXTS,
    MOTION_EXTS,
    VIDEO_EXTS,
    expand_media_inputs,
    load_default_outro_config,
    pick_files_cross_platform,
    pick_folder_cross_platform,
)
from modules.sns.meta_uploader import connect_meta_account
from modules.sns.models import (
    DEFAULT_SPEECH_RATE,
    SPEECH_RATE_OPTIONS,
    SceneItem,
    ShortsStoryboard,
    format_speech_rate_key,
    speech_rate_to_speed_preset,
)
from modules.sns.news_researcher import (
    DOJO_NEWS_PRESET_QUERIES,
    PRESET_NEWS_QUERIES,
    anonymize_storyboard,
    build_daily_dojo_news_draft,
    fetch_article_body_text,
    get_dojo_news_automation_settings,
    load_case_folder,
    plan_case_storyline,
    plan_dojo_news_shorts,
    save_dojo_news_automation_settings,
    search_dojo_growth_news,
    search_hapkido_news,
)
from modules.sns.publish_scheduler import (
    DEFAULT_PLATFORM_DELAYS,
    cancel_scheduled_draft,
    default_platforms_for_source_type,
    ensure_sns_publish_daemon_started,
    get_auto_publish_settings,
    get_track_publish_policies,
    reschedule_all_scheduled_drafts,
    save_auto_publish_settings,
    save_track_publish_policy,
    schedule_drafts_in_order,
    schedule_news_drafts_in_order,
)
from modules.sns.reel_drive_watcher import (
    ensure_reel_drive_folder,
    get_reel_drive_settings,
    maybe_process_reel_drive_folder,
    save_reel_drive_settings,
)
from modules.sns.reel_editor import REEL_PRESET_SPECS, plan_field_reel_series
from modules.sns.shorts_editor_window import (
    launch_shorts_editor_window,
    mark_draft_popup_shown,
    open_blog_shorts_series_popup,
    show_upload_result_dialog,
    was_draft_popup_shown,
)
from modules.sns.shorts_pipeline import build_storyboard, render_storyboard, resolve_bgm_selection
from modules.sns.sns_dispatcher import (
    get_upload_history_path,
    load_upload_history,
    publish_video_to_platforms,
)
from modules.sns.storage_cleanup import (
    build_readable_output_filename,
    cleanup_sns_storage,
    remove_managed_output_artifacts,
)
from modules.sns.stock_media import get_custom_stickers_dir
from modules.sns.token_store import (
    clear_platform_credentials,
    get_connection_status,
    get_meta_config,
    get_sns_credentials_path,
    get_youtube_config,
    has_news_tab_password_configured,
    is_developer_machine,
    is_news_tab_unlocked_on_machine,
    save_news_tab_password,
    set_news_tab_unlocked_on_machine,
    verify_news_tab_password,
)
from modules.sns.topic_matcher import (
    TOPIC_PRESETS,
    get_motion_clips_dir,
    get_next_episode_number,
    match_topic_media,
)
from modules.sns.tts_narrator import VOICE_PROFILES
from modules.sns.two_track_automator import (
    build_daily_band_digest_draft,
    get_auto_shorts_target_duration,
    get_blog_shorts_max_parts,
    get_band_digest_settings,
    get_band_shorts_target_duration,
    get_shorts_speech_rate,
    get_stock_media_settings,
    get_studio_ui_defaults,
    load_sns_automation_settings,
    save_auto_shorts_target_duration,
    save_blog_shorts_max_parts,
    save_band_digest_settings,
    save_band_shorts_target_duration,
    save_shorts_speech_rate,
    save_stock_media_settings,
    save_studio_ui_defaults,
    update_sns_automation_settings,
)
from modules.sns.youtube_uploader import connect_youtube_account, upload_youtube_short
from utils.path_utils import get_app_data_dir

_THEME_OPTIONS = [
    ("action", "⚡ 파워 액션 (낙법·발차기·줄넘기)"),
    ("news", "🔥 이슈·뉴스 (합기도 뉴스·브리핑)"),
    ("kids", "🎉 키즈·활기 (레크레이션·도장 홍보)"),
    ("series", "📚 시리즈·티칭 (단계별 교육·EP)"),
    ("reel", "📸 현장 릴스 (유튜브·인스타·페북)"),
]

_DOJANG_THEME_OPTIONS = [opt for opt in _THEME_OPTIONS if opt[0] != "news"]

_PACE_OPTIONS = [
    ("fast", "⚡ 숏폼 임팩트 (15~22초)"),
    ("standard", "✅ 표준 (22~32초 · 추천)"),
    ("teaching", "📚 티칭·정보 (약 40초 · 추천)"),
    ("news", "📰 뉴스·심층 (60~85초)"),
]

_DOJANG_PACE_OPTIONS = [opt for opt in _PACE_OPTIONS if opt[0] != "news"]

_VOICE_OPTIONS = [(k, v["label"]) for k, v in VOICE_PROFILES.items()]

_MOTION_OPTIONS = [
    ("zoom_punch", "줌펀치 (임팩트)"),
    ("zoom_in", "줌인 (확대)"),
    ("zoom_out", "줌아웃 (축소)"),
    ("pan_left", "좌측 이동"),
    ("pan_right", "우측 이동"),
    ("none", "고정"),
]

_DURATION_OPTIONS = ["1.8", "2.0", "2.5", "3.0", "3.5", "4.0", "5.0", "6.0", "7.5", "9.0"]


def _open_path_in_os(path: str) -> bool:
    if not path or not os.path.exists(path):
        return False
    if sys.platform == "darwin":
        subprocess.Popen(["open", path])
    elif sys.platform == "win32":
        os.startfile(os.path.normpath(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", path])
    return True


def _open_containing_folder(file_path: str) -> bool:
    if not file_path or not os.path.exists(file_path):
        return False
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", file_path])
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(file_path)])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(file_path)])
    return True


class _AudioPreviewPlayer:
    """Lightweight cross-platform BGM preview player with play/stop toggle."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def is_playing(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
            self._proc = None

    def play(self, audio_path: str, on_done: Optional[Callable[[], None]] = None) -> None:
        self.stop()
        if not audio_path or not os.path.isfile(audio_path):
            return
        if sys.platform == "darwin":
            with self._lock:
                self._proc = subprocess.Popen(["afplay", audio_path])
                proc_ref = self._proc

            def _waiter() -> None:
                try:
                    proc_ref.wait()
                finally:
                    with self._lock:
                        if self._proc is proc_ref:
                            self._proc = None
                    if on_done:
                        on_done()

            threading.Thread(target=_waiter, daemon=True).start()
        else:
            _open_path_in_os(audio_path)


def _get_sns_outputs_dir() -> str:
    out_dir = os.path.join(get_app_data_dir(), "sns_outputs")
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def _build_section_card(title: str, subtitle: str, body: ft.Control) -> ft.Container:
    return ft.Container(
        padding=16,
        border_radius=12,
        bgcolor=ft.Colors.WHITE,
        border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
        content=ft.Column(
            [
                ft.Column(
                    [
                        ft.Text(title, size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900),
                        ft.Text(subtitle, size=12, color=ft.Colors.BLUE_GREY_600),
                    ],
                    spacing=2,
                ),
                ft.Divider(height=10, color=ft.Colors.BLUE_GREY_50),
                body,
            ],
            spacing=10,
        ),
    )


def build_shorts_studio_tab(
    page: ft.Page,
    controller: Optional[Dict[str, Any]] = None,
    *,
    start_background_tasks: Optional[bool] = None,
) -> ft.Control:
    """Build the isolated v2.0 Shorts Studio UI tab with 5 dedicated sub-tabs (Dojang + Isolated News)."""
    if start_background_tasks is None:
        _in_test = (
            "unittest" in sys.modules
            or "pytest" in sys.modules
            or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        )
        run_bg_tasks = not _in_test
    else:
        run_bg_tasks = bool(start_background_tasks)
    try:
        ensure_default_bgms()
    except Exception as bgm_init_err:
        print(f"[Step 1] [ShortsStudio] 기본 BGM 초기화 건너뜀: {bgm_init_err}")
    audio_player = _AudioPreviewPlayer()
    default_outro = load_default_outro_config()
    default_outro.enabled = False

    state: Dict[str, Any] = {
        "media_paths": [],
        "reel_videos": [],
        "storyboard": None,
        "case_folder_path": "",
        "series_storyboards": [],
        "active_series_idx": 0,
        "last_output_mp4": "",
        "last_thumb_jpg": "",
        "last_rendered_sb_key": None,
        "reel_storyboards": [],
        "reel_draft_ids": [],
        "reel_output_mp4": "",
        "reel_thumb_jpg": "",
        "news_media_paths": [],
        "news_storyboard": None,
        "news_series_storyboards": [],
        "news_draft_ids": [],
        "news_active_series_idx": 0,
        "news_episode_outputs": {},
        "news_output_mp4": "",
        "news_thumb_jpg": "",
        "news_unlocked": is_news_tab_unlocked_on_machine(),
        "news_yt_connected": False,
        "busy": False,
        "bgm_catalog": list_bgm_catalog(),
        "active_subtab": 0,
        "comment_tab": "must_see",
        "comment_platform_filter": "all",
        "draft_badge_count": 0,
        "tip_count": 0,
        "must_see_count": 0,
        "seen_comment_ids": set(),
        "seen_needs_setup_ids": set(),
        "seen_auto_popup_ids": set(),
    }

    def _safe_update() -> None:
        try:
            page.update()
        except Exception:
            pass

    def _notify(msg: str, color: str = ft.Colors.TEAL_700) -> None:
        sb_ctrl = ft.SnackBar(content=ft.Text(msg, color=ft.Colors.WHITE), bgcolor=color)
        try:
            page.open(sb_ctrl)
            return
        except Exception:
            pass
        try:
            page.overlay.append(sb_ctrl)
            sb_ctrl.open = True
            page.update()
        except Exception:
            pass

    def _open_dialog(dlg: ft.AlertDialog) -> None:
        try:
            page.open(dlg)
            return
        except Exception:
            pass
        try:
            page.dialog = dlg
            dlg.open = True
            _safe_update()
        except Exception:
            pass

    def _close_dialog(dlg: ft.AlertDialog) -> None:
        try:
            page.close(dlg)
            return
        except Exception:
            pass
        try:
            dlg.open = False
            _safe_update()
        except Exception:
            pass

    def _open_path_or_notify(path: str, label: str = "파일/폴더") -> None:
        if not _open_path_in_os(path):
            _notify(f"{label} 경로를 찾을 수 없습니다.", ft.Colors.ORANGE_700)

    def _guard_busy() -> bool:
        if state.get("busy"):
            _notify("⏳ 다른 작업이 진행 중입니다. 완료 후 다시 눌러주세요.", ft.Colors.ORANGE_700)
            return True
        return False

    # --- Unified Cross-Platform File & Folder Pickers (2 controls in page.overlay) ---
    file_picker_slot: Dict[str, Any] = {"fn": None}
    folder_picker_slot: Dict[str, Any] = {"fn": None}

    def _on_studio_file_picker_result(e: ft.FilePickerResultEvent) -> None:
        cb = file_picker_slot.get("fn")
        if callable(cb):
            cb(e)

    def _on_studio_folder_picker_result(e: ft.FilePickerResultEvent) -> None:
        cb = folder_picker_slot.get("fn")
        if callable(cb):
            cb(e)

    studio_file_picker = ft.FilePicker(on_result=_on_studio_file_picker_result)
    studio_folder_picker = ft.FilePicker(on_result=_on_studio_folder_picker_result)
    try:
        page.overlay.append(studio_file_picker)
        page.overlay.append(studio_folder_picker)
    except Exception:
        pass

    allowed_media_exts = sorted(ext.lstrip(".") for ext in (IMAGE_EXTS | VIDEO_EXTS | MOTION_EXTS))
    allowed_video_exts = sorted(ext.lstrip(".") for ext in VIDEO_EXTS)

    def _pick_files(
        on_paths: Callable[[List[str]], None],
        *,
        prompt: str,
        allowed_extensions: Optional[List[str]] = None,
        allow_multiple: bool = True,
    ) -> None:
        pick_files_cross_platform(
            studio_file_picker,
            on_paths,
            prompt=prompt,
            allowed_extensions=allowed_extensions,
            allow_multiple=allow_multiple,
            callback_slot=file_picker_slot,
            on_error=lambda m: _notify(m, ft.Colors.RED_700),
        )

    def _pick_folder(on_folder: Callable[[str], None], *, prompt: str) -> None:
        pick_folder_cross_platform(
            studio_folder_picker,
            on_folder,
            prompt=prompt,
            callback_slot=folder_picker_slot,
            on_error=lambda m: _notify(m, ft.Colors.RED_700),
        )

    # --- Persisted Automation Settings ---
    _raw_auto_cfg = load_sns_automation_settings()
    _saved_auto_route = bool(_raw_auto_cfg.get("auto_route_by_source", True))
    _comment_auto_cfg = get_comment_auto_settings()
    _saved_auto_sync = bool(_comment_auto_cfg.get("auto_sync_enabled", True))
    _saved_auto_green = bool(_comment_auto_cfg.get("auto_reply_green", True))
    _saved_auto_like_meta = bool(_comment_auto_cfg.get("auto_like_meta_green", True))
    _saved_auto_reply_meta = bool(_comment_auto_cfg.get("auto_reply_meta_green", False))
    _saved_auto_red = bool(_comment_auto_cfg.get("auto_reply_red", True))

    # --- Top Connection Badges (Header & Settings mirror) ---
    yt_status_chip = ft.Container(padding=ft.padding.symmetric(horizontal=8, vertical=4), border_radius=8)
    ig_status_chip = ft.Container(padding=ft.padding.symmetric(horizontal=8, vertical=4), border_radius=8)
    fb_status_chip = ft.Container(padding=ft.padding.symmetric(horizontal=8, vertical=4), border_radius=8)
    yt_settings_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)
    ig_settings_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)
    fb_settings_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)
    news_yt_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)
    news_yt_status_chip = ft.Container(
        padding=ft.padding.symmetric(horizontal=8, vertical=4),
        border_radius=8,
        visible=bool(state.get("news_unlocked")),
    )
    news_yt_settings_chip = ft.Container(
        padding=ft.padding.symmetric(horizontal=10, vertical=6),
        border_radius=8,
        visible=bool(state.get("news_unlocked")),
    )
    btn_news_yt_settings_ref: Dict[str, Any] = {"btn": None}
    btn_news_upload_yt_ref: Dict[str, Any] = {"btn": None}
    news_only_controls: List[ft.Control] = []

    def _sync_news_upload_btn_state() -> None:
        btn = btn_news_upload_yt_ref.get("btn")
        if btn is None:
            return
        mp4_ok = bool(state.get("news_output_mp4")) and os.path.isfile(str(state.get("news_output_mp4") or ""))
        btn.disabled = not (mp4_ok and bool(state.get("news_yt_connected")))

    def _refresh_sns_status_badges() -> None:
        st = get_connection_status()
        news_unlocked = bool(state.get("news_unlocked"))
        yt_prefix = "🎬 도장 유튜브" if news_unlocked else "🎬 유튜브"
        pairs = [
            ((yt_status_chip, yt_settings_chip), yt_prefix, st.get("youtube", {})),
            ((ig_status_chip, ig_settings_chip), "📸 인스타", st.get("instagram", {})),
            ((fb_status_chip, fb_settings_chip), "📘 페북", st.get("facebook", {})),
        ]
        for containers, title_prefix, info in pairs:
            ok = bool(info.get("connected"))
            expired = bool(info.get("expired"))
            lbl = str(info.get("label") or ("연결됨" if ok else "미연결"))
            if ok:
                bg_c = ft.Colors.GREEN_50
                bd_c = ft.Colors.GREEN_300
                txt_color = ft.Colors.GREEN_900
            elif expired:
                bg_c = ft.Colors.ORANGE_50
                bd_c = ft.Colors.ORANGE_400
                txt_color = ft.Colors.DEEP_ORANGE_900
            else:
                bg_c = ft.Colors.GREY_100
                bd_c = ft.Colors.GREY_300
                txt_color = ft.Colors.BLUE_GREY_600
            for idx_c, container in enumerate(containers):
                container.bgcolor = bg_c
                container.border = ft.border.all(1, bd_c)
                container.content = ft.Text(
                    f"{title_prefix}: {lbl}",
                    size=11 if idx_c == 0 else 12,
                    weight=ft.FontWeight.W_600,
                    color=txt_color,
                )

        news_yt_info = st.get("youtube_news", {})
        news_yt_ok = bool(news_yt_info.get("connected"))
        state["news_yt_connected"] = news_yt_ok
        news_yt_lbl = str(news_yt_info.get("label") or ("연결됨" if news_yt_ok else "미연결"))
        news_bg_c = ft.Colors.GREEN_50 if news_yt_ok else ft.Colors.GREY_100
        news_bd_c = ft.Colors.GREEN_300 if news_yt_ok else ft.Colors.GREY_300
        news_txt_c = ft.Colors.GREEN_900 if news_yt_ok else ft.Colors.BLUE_GREY_700

        news_yt_chip.bgcolor = news_bg_c
        news_yt_chip.border = ft.border.all(1, news_bd_c)
        news_yt_chip.content = ft.Text(
            f"📺 뉴스 전용 유튜브: {news_yt_lbl}",
            size=12,
            weight=ft.FontWeight.W_600,
            color=news_txt_c,
        )

        news_yt_status_chip.visible = news_unlocked
        news_yt_status_chip.bgcolor = news_bg_c
        news_yt_status_chip.border = ft.border.all(1, news_bd_c)
        news_yt_status_chip.content = ft.Text(
            f"📺 뉴스 유튜브: {news_yt_lbl}",
            size=11,
            weight=ft.FontWeight.W_600,
            color=news_txt_c,
        )

        news_yt_settings_chip.visible = news_unlocked
        news_yt_settings_chip.bgcolor = news_bg_c
        news_yt_settings_chip.border = ft.border.all(1, news_bd_c)
        news_yt_settings_chip.content = ft.Text(
            f"📺 뉴스 유튜브: {news_yt_lbl}",
            size=12,
            weight=ft.FontWeight.W_600,
            color=news_txt_c,
        )

        btn_news_yt_settings = btn_news_yt_settings_ref.get("btn")
        if btn_news_yt_settings is not None:
            btn_news_yt_settings.visible = news_unlocked
        for n_ctrl in news_only_controls:
            try:
                n_ctrl.visible = news_unlocked
            except Exception:
                pass

        _sync_news_upload_btn_state()
        _safe_update()

    # --- Studio Creation Controls (Sub-tab 2: Dojang AI Shorts ONLY) ---
    topic_field = ft.TextField(
        label="주제 (예: 낙법, 음악 줄넘기, 자세 교정)",
        hint_text="주제를 입력하거나 위 칩을 누르고 [폴더 자동 불러오기]를 누르세요",
        expand=True,
        text_size=13,
    )

    series_field = ft.TextField(
        label="시리즈 이름 (선택 · 비우면 단편)",
        hint_text="예: 낙법 마스터, 라이온 티칭",
        width=220,
        text_size=13,
    )
    ep_badge_text = ft.Text("단편", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_600)

    def _on_series_change(_e=None) -> None:
        s_name = (series_field.value or "").strip()
        if s_name:
            next_ep = get_next_episode_number(s_name)
            ep_badge_text.value = f"다음 회차: EP.{next_ep:02d}"
            ep_badge_text.color = ft.Colors.ORANGE_800
        else:
            ep_badge_text.value = "단편"
            ep_badge_text.color = ft.Colors.BLUE_GREY_600
        _safe_update()

    series_field.on_change = _on_series_change

    _saved_studio = get_studio_ui_defaults()
    _valid_theme_keys = {k for k, _ in _DOJANG_THEME_OPTIONS}
    _valid_pace_keys = {k for k, _ in _DOJANG_PACE_OPTIONS}
    _init_theme = _saved_studio["theme"] if _saved_studio["theme"] in _valid_theme_keys else "action"
    _init_pace = _saved_studio["pace"] if _saved_studio["pace"] in _valid_pace_keys else "standard"
    default_voice = _saved_studio["voice"] if _saved_studio["voice"] in VOICE_PROFILES else "gemini_story"

    def _on_studio_default_change(_e=None) -> None:
        try:
            save_studio_ui_defaults(
                theme=str(theme_dropdown.value or "action"),
                pace=str(pace_dropdown.value or "standard"),
                voice=str(voice_dropdown.value or default_voice),
                bgm=str(bgm_dropdown.value or "auto"),
            )
        except Exception:
            pass
        cur_sb: Optional[ShortsStoryboard] = state.get("storyboard")
        if cur_sb is not None and cur_sb.theme not in ("news", "reel"):
            cur_sb.voice_style = str(voice_dropdown.value or cur_sb.voice_style)
            try:
                from modules.sns.topic_matcher import sync_storyboard_anchor_clip_for_voice

                if sync_storyboard_anchor_clip_for_voice(cur_sb, record_usage=False):
                    _notify(
                        f"🦁 성우 성별에 맞춰 사자 앵커를 자동 교체했습니다 ({os.path.basename(cur_sb.scenes[0].media_path)})",
                        ft.Colors.TEAL_700,
                    )
            except Exception:
                pass

    theme_dropdown = ft.Dropdown(
        label="시각 테마",
        value=_init_theme,
        width=250,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _DOJANG_THEME_OPTIONS],
        text_size=13,
        on_change=_on_studio_default_change,
    )
    pace_dropdown = ft.Dropdown(
        label="수동 제작 길이 템포",
        value=_init_pace,
        width=235,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _DOJANG_PACE_OPTIONS],
        text_size=13,
        on_change=_on_studio_default_change,
    )
    _blog_auto_dur_sync_targets: List[ft.Dropdown] = []

    def _snap_auto_dur_option(sec: int) -> str:
        if sec <= 28:
            return "25"
        if sec <= 35:
            return "30"
        if sec <= 47:
            return "40"
        return "55"

    def _on_blog_auto_dur_change(e=None) -> None:
        raw_val = getattr(getattr(e, "control", None), "value", None)
        try:
            chosen_sec = int(raw_val or get_auto_shorts_target_duration() or 25)
        except (TypeError, ValueError):
            chosen_sec = 25
        saved_sec = save_auto_shorts_target_duration(chosen_sec)
        saved_str = _snap_auto_dur_option(saved_sec)
        for dd in _blog_auto_dur_sync_targets:
            dd.value = saved_str
        _safe_update()
        _notify(f"📝 블로그 자동 숏츠 길이: {saved_sec}초 내외로 저장 완료", ft.Colors.TEAL_700)

    _init_blog_auto_dur = get_auto_shorts_target_duration()
    blog_auto_dur_dd = ft.Dropdown(
        label="블로그 자동 숏츠 길이",
        value=_snap_auto_dur_option(_init_blog_auto_dur),
        width=210,
        options=[
            ft.dropdown.Option("25", "🔥 25초 (20~28초 · 추천)"),
            ft.dropdown.Option("30", "⚡ 30초 (초압축)"),
            ft.dropdown.Option("40", "🎯 40초 (표준)"),
            ft.dropdown.Option("55", "📺 55초 (설명형)"),
        ],
        text_size=13,
        on_change=_on_blog_auto_dur_change,
    )
    _blog_auto_dur_sync_targets.append(blog_auto_dur_dd)

    _blog_max_parts_sync_targets: List[ft.Dropdown] = []

    def _on_blog_max_parts_change(e=None) -> None:
        raw_val = getattr(getattr(e, "control", None), "value", None)
        try:
            chosen_parts = int(raw_val or get_blog_shorts_max_parts() or 1)
        except (TypeError, ValueError):
            chosen_parts = 1
        saved_parts = save_blog_shorts_max_parts(chosen_parts)
        saved_str = str(saved_parts)
        for dd in _blog_max_parts_sync_targets:
            dd.value = saved_str
        _safe_update()
        _notify(
            f"📝 블로그 숏츠 편수: {'1편 완결' if saved_parts == 1 else '2부작 (1·2부 분할)'}로 저장 완료",
            ft.Colors.TEAL_700,
        )

    _init_blog_parts = str(get_blog_shorts_max_parts())
    blog_parts_dd = ft.Dropdown(
        label="블로그 숏츠 편수",
        value=_init_blog_parts,
        width=195,
        options=[
            ft.dropdown.Option("1", "⚡ 1편 완결 (추천)"),
            ft.dropdown.Option("2", "📚 2부작 (1·2부 분할)"),
        ],
        text_size=13,
        on_change=_on_blog_max_parts_change,
    )
    _blog_max_parts_sync_targets.append(blog_parts_dd)
    voice_dropdown = ft.Dropdown(
        label="AI 성우 목소리 (기본 유료 초실사 · 무료 0원 선택 가능)",
        value=default_voice,
        width=300,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _VOICE_OPTIONS],
        text_size=13,
        on_change=_on_studio_default_change,
    )
    _speech_rate_sync_targets: List[ft.Dropdown] = []

    def _on_speech_rate_change(e=None) -> None:
        raw_val = getattr(getattr(e, "control", None), "value", None)
        try:
            chosen_rate = float(raw_val or get_shorts_speech_rate() or DEFAULT_SPEECH_RATE)
        except (TypeError, ValueError):
            chosen_rate = DEFAULT_SPEECH_RATE
        saved_rate = save_shorts_speech_rate(chosen_rate)
        saved_key = format_speech_rate_key(saved_rate)
        for dd in _speech_rate_sync_targets:
            dd.value = saved_key
        cur_sb: Optional[ShortsStoryboard] = state.get("storyboard")
        if cur_sb is not None:
            cur_sb.render.speech_rate = saved_rate
            cur_sb.render.speech_speed = speech_rate_to_speed_preset(saved_rate)
        _safe_update()
        _notify(
            f"🗣️ AI 성우 말속도: {saved_rate:g}배로 저장 완료 (앞으로 자동·수동 숏츠 기본 적용)",
            ft.Colors.TEAL_700,
        )

    _init_speech_rate_key = format_speech_rate_key(get_shorts_speech_rate())
    speech_rate_dd = ft.Dropdown(
        label="성우 말속도",
        value=_init_speech_rate_key,
        width=190,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in SPEECH_RATE_OPTIONS],
        text_size=13,
        on_change=_on_speech_rate_change,
    )
    _speech_rate_sync_targets.append(speech_rate_dd)
    anonymize_checkbox = ft.Checkbox(
        label="🛡️ 실명 익명화 보호 모드 (뉴스·제보 영상 시 학생·제보자·실명 자동 비공개 · 법적 안전)",
        value=True,
    )
    transcribe_audio_checkbox = ft.Checkbox(
        label="🎙️ 사건 폴더 내 녹취(.m4a/.mp3) 자동 듣기·전사 (최초 1회 약 25원 · 캐시 재사용)",
        value=True,
    )
    folder_hint_text = ft.Text(
        "📁 기본 스캔 폴더: 문서/블로그자동화_데이터/(자동포스팅용블로그-카페사진폴더 · 밴드사진폴더)",
        size=11,
        color=ft.Colors.BLUE_GREY_500,
    )

    media_summary_text = ft.Text(
        "아직 선택된 사진·영상이 없습니다. 주제 칩을 누르거나 직접 골라주세요.",
        size=13,
        weight=ft.FontWeight.W_600,
        color=ft.Colors.BLUE_GREY_700,
    )
    media_preview_chips = ft.Row([], wrap=True, spacing=6, run_spacing=6)

    memo_field = ft.TextField(
        label="현장 한 줄 메모 / 핵심 내용",
        hint_text="예: 초등학생이 넘어져도 안 다치는 낙법 비결",
        multiline=True,
        min_lines=1,
        max_lines=2,
        text_size=13,
    )

    def _build_bgm_options() -> List[ft.dropdown.Option]:
        opts = [ft.dropdown.Option("auto", "🎵 자동 랜덤 추천 (최근 곡 제외 · 안 겹침)")]
        for item in state["bgm_catalog"]:
            opts.append(ft.dropdown.Option(item["path"], item["label"]))
        opts.append(ft.dropdown.Option("none", "🔇 배경음악 없음 (성우/현장음만)"))
        return opts

    _init_bgm_opts = _build_bgm_options()
    _valid_bgm_keys = {opt.key for opt in _init_bgm_opts}
    _init_bgm = _saved_studio["bgm"] if _saved_studio["bgm"] in _valid_bgm_keys else "auto"

    bgm_dropdown = ft.Dropdown(
        label="배경음악 (저작권 안심 무료)",
        value=_init_bgm,
        width=310,
        options=_init_bgm_opts,
        text_size=13,
        on_change=_on_studio_default_change,
    )
    news_bgm_dd = ft.Dropdown(
        label="뉴스 배경음악 (저작권 안심 무료)",
        value="auto",
        width=290,
        dense=True,
        options=_build_bgm_options(),
        text_size=12,
    )

    use_vision_checkbox = ft.Checkbox(
        label="AI가 사진·영상을 직접 보고 조회수용 훅·자막·성우 대본 작성 (거의 0원)",
        value=True,
    )

    preview_btn = ft.OutlinedButton(text="🔊 미리듣기", icon=ft.Icons.PLAY_ARROW)

    def _sync_preview_btn_label() -> None:
        if audio_player.is_playing():
            preview_btn.text = "⏹ 정지"
            preview_btn.icon = ft.Icons.STOP
        else:
            preview_btn.text = "🔊 미리듣기"
            preview_btn.icon = ft.Icons.PLAY_ARROW
        _safe_update()

    def _on_preview_bgm_click(_e) -> None:
        if audio_player.is_playing():
            audio_player.stop()
            _sync_preview_btn_label()
            return
        val = str(bgm_dropdown.value or "auto")
        if val == "none":
            _notify("배경음악 없음이 선택되어 있습니다.", ft.Colors.BLUE_GREY_700)
            return
        target = get_bgm_for_mood("energetic") if val == "auto" else val
        if not target or not os.path.isfile(target):
            _notify("미리듣기할 음원 파일을 찾지 못했습니다.", ft.Colors.ORANGE_700)
            return
        audio_player.play(target, on_done=_sync_preview_btn_label)
        _sync_preview_btn_label()

    preview_btn.on_click = _on_preview_bgm_click

    def _refresh_bgm_list(_e=None) -> None:
        state["bgm_catalog"] = list_bgm_catalog()
        bgm_dropdown.options = _build_bgm_options()
        news_bgm_dd.options = _build_bgm_options()
        valid_keys = {opt.key for opt in bgm_dropdown.options}
        if bgm_dropdown.value not in valid_keys:
            bgm_dropdown.value = "auto"
        if news_bgm_dd.value not in valid_keys:
            news_bgm_dd.value = "auto"
        _safe_update()
        if _e is not None:
            _notify("배경음악 목록을 새로고침했습니다.")

    def _on_import_downloads(_e) -> None:
        imported = import_bgm_from_downloads()
        _refresh_bgm_list()
        if imported:
            _notify(f"다운로드 폴더에서 새 음원 {len(imported)}곡을 가져왔습니다!", ft.Colors.GREEN_700)
        else:
            _notify("다운로드 폴더에 새로 가져올 MP3/음원 파일이 없습니다.", ft.Colors.BLUE_GREY_700)

    def _refresh_media_summary() -> None:
        paths: List[str] = state["media_paths"]
        if not paths:
            media_summary_text.value = "아직 선택된 사진·영상이 없습니다. 주제 칩을 누르거나 직접 골라주세요."
            media_summary_text.color = ft.Colors.BLUE_GREY_700
            media_preview_chips.controls = []
            _safe_update()
            return

        img_cnt = sum(1 for p in paths if os.path.splitext(p)[1].lower() in IMAGE_EXTS)
        vid_cnt = sum(1 for p in paths if os.path.splitext(p)[1].lower() in (VIDEO_EXTS | MOTION_EXTS))
        media_summary_text.value = f"✅ 총 {len(paths)}개 선택됨 (사진 {img_cnt}장 · 영상/움짤 {vid_cnt}개 · 안 쓴 자료 우선 매칭)"
        media_summary_text.color = ft.Colors.TEAL_800

        chips: List[ft.Control] = []
        for idx, p in enumerate(paths[:8]):
            is_vid = os.path.splitext(p)[1].lower() in (VIDEO_EXTS | MOTION_EXTS)
            chips.append(
                ft.Container(
                    padding=ft.padding.symmetric(horizontal=8, vertical=4),
                    border_radius=8,
                    bgcolor=ft.Colors.BLUE_50 if is_vid else ft.Colors.GREY_100,
                    content=ft.Text(
                        f"{'🎬' if is_vid else '📷'} {idx + 1}. {os.path.basename(p)[:18]}",
                        size=11,
                        color=ft.Colors.BLUE_GREY_800,
                    ),
                )
            )
        if len(paths) > 8:
            chips.append(
                ft.Container(
                    padding=ft.padding.symmetric(horizontal=8, vertical=4),
                    border_radius=8,
                    bgcolor=ft.Colors.TEAL_50,
                    content=ft.Text(f"+{len(paths) - 8}개 더", size=11, weight=ft.FontWeight.BOLD),
                )
            )
        media_preview_chips.controls = chips
        _safe_update()

    def _apply_topic_auto_match(topic_text: str) -> None:
        clean = topic_text.strip()
        if not clean:
            _notify("먼저 주제를 입력하거나 칩을 선택해주세요.", ft.Colors.ORANGE_700)
            return
        res = match_topic_media(clean, max_items=8)
        rec_theme = str(res.get("recommended_theme") or "action")
        rec_pace = str(res.get("recommended_pace") or "standard")
        theme_dropdown.value = rec_theme if rec_theme in _valid_theme_keys else "action"
        pace_dropdown.value = rec_pace if rec_pace in _valid_pace_keys else "standard"
        voice_dropdown.value = res.get("recommended_voice", "gemini_story")

        if clean == "라이온 티칭" or theme_dropdown.value == "series":
            if not (series_field.value or "").strip():
                series_field.value = clean
                _on_series_change()

        matched = res.get("media_paths") or []
        if matched:
            state["media_paths"] = matched
            _refresh_media_summary()
            folder_names = ", ".join(os.path.basename(d) for d in (res.get("matched_folders") or [])[:2])
            _notify(f"'{clean}' 폴더({folder_names})에서 {len(matched)}개 자료를 자동 불러왔습니다!")
        else:
            _safe_update()
            _notify(f"'{clean}' 테마/목소리는 맞췄지만 일치하는 폴더 사진이 없어 직접 선택해주세요.", ft.Colors.ORANGE_700)

    def _on_topic_chip_click(preset_name: str) -> None:
        topic_field.value = preset_name
        _apply_topic_auto_match(preset_name)

    topic_chips_row = ft.Row(
        wrap=True,
        spacing=6,
        run_spacing=6,
        controls=[
            ft.OutlinedButton(
                text=name,
                on_click=lambda _, n=name: _on_topic_chip_click(n),
            )
            for name in TOPIC_PRESETS.keys()
            if name != "합기도 뉴스"
        ],
    )

    def _apply_picked_media_files(picked: List[str]) -> None:
        if not picked:
            return
        state["media_paths"] = expand_media_inputs(list(state["media_paths"]) + picked)
        _refresh_media_summary()

    def _apply_picked_media_folder(picked_dir: str) -> None:
        if not picked_dir:
            return
        state["media_paths"] = expand_media_inputs(list(state["media_paths"]) + [picked_dir])
        _refresh_media_summary()

    # --- Dedicated News Workspace Controls (Sub-tab 3: Dojo Growth News 0-won default / Sports Fact TV isolated) ---
    news_default_voice = "gemini_news" if "gemini_news" in VOICE_PROFILES else default_voice
    _init_dn_cfg = get_dojo_news_automation_settings()
    news_workspace_mode_dd = ft.Dropdown(
        label="뉴스 모드 선택",
        value="dojo_news",
        width=360,
        dense=True,
        options=[
            ft.dropdown.Option("dojo_news", "🦁 라이온 소식 · 성장 뉴스 (도장 채널 · 0원 추천)"),
            ft.dropdown.Option("sports_fact", "📺 스포츠 팩트TV (별도 뉴스 채널)"),
        ],
        text_size=12,
    )

    def _is_dojo_news_mode() -> bool:
        return str(news_workspace_mode_dd.value or "dojo_news").strip().lower() == "dojo_news"

    dojo_news_anchor_cb = ft.Checkbox(
        label="🦁 사자 앵커 3초 오프닝 자동 넣기 (0원 · sns_motion_clips/앵커)",
        value=bool(_init_dn_cfg.get("use_anchor", True)),
        on_change=lambda e: save_dojo_news_automation_settings(use_anchor=bool(dojo_news_anchor_cb.value)),
    )
    dojo_news_use_ai_cb = ft.Checkbox(
        label="🤖 AI 팩트 요약 · 카드 맞춤 대본 (편당 ~2원 · 강력 추천)",
        value=bool(_init_dn_cfg.get("use_ai", True)),
        on_change=lambda e: save_dojo_news_automation_settings(use_ai=bool(dojo_news_use_ai_cb.value)),
    )
    news_series_field = ft.TextField(
        label="뉴스 시리즈 이름 (선택)",
        hint_text="예: 라이온 성장 뉴스, 양양 체육 소식",
        width=240,
        dense=True,
        text_size=12,
    )
    def _on_news_voice_change(_e=None) -> None:
        if not _is_dojo_news_mode():
            return
        try:
            save_dojo_news_automation_settings(voice_style=str(news_voice_dd.value or "female_bright"))
        except Exception:
            pass
        nsb: Optional[ShortsStoryboard] = state.get("news_storyboard")
        if nsb is not None and nsb.theme not in ("news", "reel"):
            nsb.voice_style = str(news_voice_dd.value or nsb.voice_style)
            try:
                from modules.sns.topic_matcher import sync_storyboard_anchor_clip_for_voice

                if sync_storyboard_anchor_clip_for_voice(nsb, record_usage=False):
                    _notify(
                        f"🦁 성우 성별에 맞춰 사자 앵커를 자동 교체했습니다 ({os.path.basename(nsb.scenes[0].media_path)})",
                        ft.Colors.TEAL_700,
                    )
            except Exception:
                pass

    _init_dn_voice = str(_init_dn_cfg.get("voice_style") or "female_bright").strip()
    news_voice_dd = ft.Dropdown(
        label="뉴스 성우 목소리",
        value=_init_dn_voice if _init_dn_voice in VOICE_PROFILES else ("female_bright" if "female_bright" in VOICE_PROFILES else news_default_voice),
        width=280,
        dense=True,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _VOICE_OPTIONS],
        text_size=12,
        on_change=_on_news_voice_change,
    )
    news_speech_rate_dd = ft.Dropdown(
        label="뉴스 말속도",
        value=_init_speech_rate_key,
        width=185,
        dense=True,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in SPEECH_RATE_OPTIONS],
        text_size=12,
    )
    news_media_summary_txt = ft.Text(
        "선택된 자료가 없습니다. [🔍 양양·성장 뉴스 자동 검색] 또는 아래 메모 입력 후 기획하세요.",
        size=12,
        color=ft.Colors.BLUE_GREY_600,
    )
    news_memo_field = ft.TextField(
        label="수집된 뉴스 기사 · 사건 메모 (도장 숏츠 메모와 완전 분리)",
        hint_text="뉴스 검색 결과, 사건 자료 요약, 녹취 핵심 내용이 여기에 들어갑니다.",
        multiline=True,
        min_lines=3,
        max_lines=6,
        text_size=12,
    )
    news_progress_bar = ft.ProgressBar(value=0, visible=False, color=ft.Colors.TEAL_700)
    news_status_text = ft.Text(
        "🦁 라이온 성장 뉴스 모드입니다. 0원 오프라인 기획 후 도장 유튜브(라이온체육관)로 발행할 수 있습니다.",
        size=12,
        color=ft.Colors.TEAL_800,
    )
    news_overview_text = ft.Text("", size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900)
    news_fact_notes_text = ft.Text("", size=11, color=ft.Colors.BLUE_GREY_700)
    news_ep_buttons_row = ft.Row([], wrap=True, spacing=6, run_spacing=6)
    news_hook_field = ft.TextField(label="뉴스 상단 훅 문구", text_size=12, dense=True, expand=True)
    news_title_field = ft.TextField(label="뉴스 영상 제목", text_size=12, dense=True, expand=True)
    news_script_preview_text = ft.Text("", size=11, color=ft.Colors.BLUE_GREY_900, selectable=True)
    news_series_switcher = ft.Container(
        visible=False,
        padding=12,
        border_radius=10,
        bgcolor=ft.Colors.RED_50,
        border=ft.border.all(1, ft.Colors.RED_200),
        content=ft.Column(
            spacing=8,
            controls=[
                news_overview_text,
                news_ep_buttons_row,
                news_fact_notes_text,
                ft.Row([news_hook_field, news_title_field], spacing=8),
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.WHITE,
                    border=ft.border.all(1, ft.Colors.RED_100),
                    content=news_script_preview_text,
                ),
            ],
        ),
    )

    btn_news_single_plan = ft.OutlinedButton(
        text="✨ 단편 뉴스 기획서 만들기",
        icon=ft.Icons.AUTO_AWESOME,
        height=42,
    )
    btn_news_render = ft.ElevatedButton(
        text="🎬 이 편 뉴스 영상 만들기 (로컬 저장 · 도장 업로드 안 함)",
        icon=ft.Icons.MOVIE_CREATION,
        bgcolor=ft.Colors.RED_700,
        color=ft.Colors.WHITE,
        height=42,
        disabled=True,
    )
    btn_news_open_editor = ft.ElevatedButton(
        text="🦁 성장 뉴스 새 창 에디터",
        icon=ft.Icons.OPEN_IN_NEW,
        bgcolor=ft.Colors.TEAL_700,
        color=ft.Colors.WHITE,
        height=38,
        disabled=False,
    )
    btn_news_play = ft.ElevatedButton(
        text="▶️ 뉴스 영상 재생",
        icon=ft.Icons.PLAY_CIRCLE_FILLED,
        bgcolor=ft.Colors.GREEN_600,
        color=ft.Colors.WHITE,
        height=38,
        disabled=True,
    )
    btn_news_thumb = ft.OutlinedButton(
        text="🖼️ 썸네일 보기",
        icon=ft.Icons.IMAGE,
        height=38,
        disabled=True,
    )
    btn_news_open_folder = ft.OutlinedButton(
        text="📂 완성 폴더 열기",
        icon=ft.Icons.FOLDER_OPEN,
        height=38,
    )
    btn_news_copy_meta = ft.OutlinedButton(
        text="📋 제목·설명·해시태그 복사",
        icon=ft.Icons.CONTENT_COPY,
        height=38,
        disabled=True,
    )

    def _refresh_news_media_summary() -> None:
        paths: List[str] = list(state.get("news_media_paths") or [])
        cdir = str(state.get("case_folder_path") or "").strip()
        is_dojo_m = _is_dojo_news_mode()
        if not paths and not cdir:
            news_media_summary_txt.value = (
                "선택된 자료가 없습니다. [🔍 양양·성장 뉴스 자동 검색] 또는 아래 메모 입력 후 기획하세요."
                if is_dojo_m
                else "선택된 뉴스 자료가 없습니다. [🔍 합기도 뉴스 자동 검색] 또는 [📂 사건·자료 폴더 분석]을 눌러주세요."
            )
            news_media_summary_txt.color = ft.Colors.BLUE_GREY_600
        else:
            img_cnt = sum(1 for p in paths if os.path.splitext(p)[1].lower() in IMAGE_EXTS)
            vid_cnt = sum(1 for p in paths if os.path.splitext(p)[1].lower() in VIDEO_EXTS)
            folder_note = f"사건 폴더: {os.path.basename(os.path.realpath(cdir))} · " if cdir else ""
            news_media_summary_txt.value = f"✅ {folder_note}뉴스 자료 {len(paths)}개 (사진 {img_cnt}장 · 영상 {vid_cnt}개)"
            news_media_summary_txt.color = ft.Colors.TEAL_800 if is_dojo_m else ft.Colors.RED_800
        _safe_update()

    def _apply_picked_news_media(picked: List[str]) -> None:
        if not picked:
            return
        state["news_media_paths"] = expand_media_inputs(list(state.get("news_media_paths") or []) + picked)
        _refresh_news_media_summary()

    def _sync_news_episode_output_state(ep_idx: Optional[int] = None) -> None:
        idx = int(state.get("news_active_series_idx") or 0) if ep_idx is None else int(ep_idx)
        ep_map = state.get("news_episode_outputs")
        ep_out = ep_map.get(idx, {}) if isinstance(ep_map, dict) else {}
        mp4 = str(ep_out.get("mp4") or "").strip()
        if not (mp4 and os.path.isfile(mp4)):
            mp4 = ""
        thumb = str(ep_out.get("thumb") or "").strip()
        if not (thumb and os.path.isfile(thumb)):
            thumb = ""
        state["news_output_mp4"] = mp4
        state["news_thumb_jpg"] = thumb
        btn_news_play.disabled = not bool(mp4)
        btn_news_thumb.disabled = not bool(thumb)
        _sync_news_upload_btn_state()

    def _clear_news_workspace(_e=None) -> None:
        state["news_media_paths"] = []
        state["case_folder_path"] = ""
        state["news_storyboard"] = None
        state["selected_dojo_article"] = None
        state["news_series_storyboards"] = []
        state["news_draft_ids"] = []
        state["news_active_series_idx"] = 0
        state["news_episode_outputs"] = {}
        news_memo_field.value = ""
        news_series_field.value = ""
        news_hook_field.value = ""
        news_title_field.value = ""
        news_overview_text.value = ""
        news_fact_notes_text.value = ""
        news_script_preview_text.value = ""
        news_series_switcher.visible = False
        _sync_news_episode_output_state(0)
        _refresh_news_media_summary()
        _refresh_news_preview()
        _notify("뉴스 작업 화면과 메모를 초기화했습니다.", ft.Colors.BLUE_GREY_700)

    def _sync_news_fields_to_sb() -> Optional[ShortsStoryboard]:
        nsb: Optional[ShortsStoryboard] = state.get("news_storyboard")
        if nsb is None:
            return None
        idx_cur = int(state.get("news_active_series_idx") or 0)
        dids_cur = list(state.get("news_draft_ids") or [])
        cur_ndid = str(dids_cur[idx_cur] or "").strip() if 0 <= idx_cur < len(dids_cur) else ""
        live_m = None
        if cur_ndid:
            try:
                live_m = next((d for d in load_draft_queue() if d.get("draft_id") == cur_ndid), None)
            except Exception:
                live_m = None
        if live_m is not None:
            is_dojo_cur = str(live_m.get("source_type") or "").strip().lower() == "dojo_news"
        else:
            is_dojo_cur = _is_dojo_news_mode() and str(getattr(nsb, "theme", "") or "").strip().lower() != "news"
        if is_dojo_cur:
            if not nsb.theme or str(nsb.theme).strip().lower() == "news":
                nsb.theme = "kids"
            bgm_mood = "kids"
        else:
            nsb.theme = "news"
            bgm_mood = nsb.mood or "news"
        nsb.voice_style = str(news_voice_dd.value or news_default_voice)
        try:
            n_sr = float(news_speech_rate_dd.value or DEFAULT_SPEECH_RATE)
        except (TypeError, ValueError):
            n_sr = DEFAULT_SPEECH_RATE
        nsb.render.speech_rate = n_sr
        nsb.render.speech_speed = speech_rate_to_speed_preset(n_sr)
        nsb.series_name = (news_series_field.value or "").strip()
        if (news_hook_field.value or "").strip():
            nsb.hook_text = (news_hook_field.value or "").strip()
        if (news_title_field.value or "").strip():
            nsb.title = (news_title_field.value or "").strip()
        nsb.bgm_path = resolve_bgm_selection(str(news_bgm_dd.value or "auto"), mood=bgm_mood)
        return nsb

    def _refresh_news_preview() -> None:
        sbs: List[ShortsStoryboard] = list(state.get("news_series_storyboards") or [])
        cur_sb: Optional[ShortsStoryboard] = state.get("news_storyboard")
        if cur_sb is None and sbs:
            cur_sb = sbs[0]
            state["news_storyboard"] = cur_sb
            state["news_active_series_idx"] = 0
        if cur_sb is None:
            news_series_switcher.visible = False
            btn_news_render.disabled = True
            btn_news_copy_meta.disabled = True
            _safe_update()
            return

        active_idx = int(state.get("news_active_series_idx") or 0)
        if sbs and active_idx >= len(sbs):
            active_idx = 0
            state["news_active_series_idx"] = 0

        btns: List[ft.Control] = []
        for idx, ep_sb in enumerate(sbs):
            is_act = idx == active_idx
            btns.append(
                ft.ElevatedButton(
                    text=f"EP.{ep_sb.episode_number:02d} · {ep_sb.hook_text[:14]}",
                    bgcolor=ft.Colors.RED_700 if is_act else ft.Colors.WHITE,
                    color=ft.Colors.WHITE if is_act else ft.Colors.RED_900,
                    on_click=lambda _, i=idx: _select_news_episode(i),
                )
            )
        news_ep_buttons_row.controls = btns
        notes = cur_sb.fact_check_notes or []
        srcs = sorted({sc.fact_source for sc in cur_sb.scenes if getattr(sc, "fact_source", "")})
        notes_line = " | ".join(notes[:2])
        src_line = f"근거: {', '.join(srcs[:4])}" if srcs else ""
        news_fact_notes_text.value = " · ".join(p for p in (notes_line, src_line) if p)
        news_hook_field.value = cur_sb.hook_text
        news_title_field.value = cur_sb.title
        lines = [
            f"{i + 1}컷: {(sc.narration or sc.caption or '').strip()}"
            for i, sc in enumerate(cur_sb.ordered_scenes())
            if (sc.narration or sc.caption or "").strip()
        ]
        news_script_preview_text.value = "\n".join(lines) if lines else "(대본 없음)"
        news_series_switcher.visible = True
        btn_news_render.disabled = bool(state.get("busy"))
        btn_news_open_editor.disabled = False
        btn_news_copy_meta.disabled = False
        _safe_update()

    def _select_news_episode(idx: int, skip_sync: bool = False) -> None:
        sbs: List[ShortsStoryboard] = list(state.get("news_series_storyboards") or [])
        if 0 <= idx < len(sbs):
            if not skip_sync:
                _sync_news_fields_to_sb()
            state["news_active_series_idx"] = idx
            state["news_storyboard"] = sbs[idx]
            news_series_field.value = sbs[idx].series_name
            cur_n_sr = float(getattr(sbs[idx].render, "speech_rate", 0.0) or 0.0)
            if cur_n_sr > 0.0:
                sr_k = format_speech_rate_key(cur_n_sr)
                if sr_k in {str(o.key) for o in (news_speech_rate_dd.options or [])}:
                    news_speech_rate_dd.value = sr_k
            _sync_news_episode_output_state(idx)
            _refresh_news_preview()

    def _apply_picked_case_folder(folder_path: str) -> None:
        if not folder_path:
            return
        try:
            state["case_folder_path"] = folder_path
            case_info = load_case_folder(folder_path, transcribe_audio=False)
            doc_summary = str(case_info.get("summary_text") or "").strip()
            media = list(case_info.get("media_paths") or [])
            audios = list(case_info.get("audio_files") or [])
            if doc_summary:
                news_memo_field.value = doc_summary[:1800]
            if media:
                state["news_media_paths"] = media[:12]
            _refresh_news_media_summary()
            anonymize_checkbox.value = True
            if not (news_series_field.value or "").strip():
                news_series_field.value = os.path.basename(os.path.realpath(folder_path)) or "합기도 뉴스"
            _safe_update()
            _notify(
                f"사건 폴더 스캔 완료: 문서 {len(case_info.get('documents') or [])}건 · "
                f"녹취 {len(audios)}건 · 자료 {len(media)}개 ([AI 스토리라인 자동 기획]을 눌러주세요)",
                ft.Colors.RED_700,
            )
        except Exception as ex:
            _notify(f"자료 폴더 불러오기 오류: {ex}", ft.Colors.RED_700)

    def _apply_picked_yt_secret(paths: List[str]) -> None:
        if not paths:
            return
        secret_path = paths[0]
        if not secret_path or not os.path.isfile(secret_path):
            return
        if _guard_busy():
            return
        _set_busy(True, "유튜브 구글 로그인 창 여는 중... 브라우저에서 권한을 허용해주세요.")

        def _bg() -> None:
            try:
                info = connect_youtube_account(secret_path)
                _refresh_sns_status_badges()
                _notify(f"유튜브 연결 완료! ({info.get('channel_title') or '채널'})", ft.Colors.GREEN_700)
            except Exception as ex:
                _notify(f"유튜브 연결 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    def _on_connect_dojang_yt_click(_e=None) -> None:
        existing_secret = str(
            get_youtube_config(account="dojang").get("client_secret_path")
            or get_youtube_config(account="news").get("client_secret_path")
            or ""
        ).strip()
        if existing_secret and os.path.isfile(existing_secret):
            _apply_picked_yt_secret([existing_secret])
            return
        _pick_files(
            _apply_picked_yt_secret,
            prompt="구글 클라우드 client_secret.json 파일을 선택하세요",
            allowed_extensions=["json"],
            allow_multiple=False,
        )

    # --- Output / Preview Controls (Shared across Studio & Reel tabs) ---
    progress_bar = ft.ProgressBar(value=0, visible=False, color=ft.Colors.TEAL_600)
    status_text = ft.Text(
        "대기 중 (주제 칩 또는 사진·영상을 고르고 위 버튼을 눌러주세요)",
        size=13,
        color=ft.Colors.BLUE_GREY_700,
    )
    btn_play_result = ft.ElevatedButton(
        text="▶️ 완성 영상 바로 재생",
        icon=ft.Icons.PLAY_CIRCLE_FILLED,
        bgcolor=ft.Colors.GREEN_600,
        color=ft.Colors.WHITE,
        disabled=True,
    )
    btn_view_thumb = ft.OutlinedButton(
        text="🖼️ 썸네일 보기",
        icon=ft.Icons.IMAGE,
        disabled=True,
    )
    btn_open_folder = ft.OutlinedButton(
        text="📂 완성 영상 폴더 열기",
        icon=ft.Icons.FOLDER_OPEN,
        disabled=False,
    )
    btn_copy_meta = ft.OutlinedButton(
        text="📋 제목·설명·해시태그 복사",
        icon=ft.Icons.CONTENT_COPY,
        disabled=True,
    )

    # Inline Reel Preview Controls (Sub-tab 1)
    reel_progress_bar = ft.ProgressBar(value=0, visible=False, color=ft.Colors.PINK_600)
    inline_reel_status_txt = ft.Text(
        "AI 성우 OFF · 실제 도장 현장음 + BGM 오토덕킹 · 하이라이트 자동 컷편집 · 인스타 세이프존 자막",
        size=12,
        color=ft.Colors.BLUE_GREY_700,
    )
    btn_reel_play = ft.ElevatedButton(
        text="▶️ 방금 만든 릴스 재생",
        icon=ft.Icons.PLAY_CIRCLE_FILLED,
        bgcolor=ft.Colors.GREEN_600,
        color=ft.Colors.WHITE,
        disabled=True,
    )
    btn_reel_open_editor = ft.ElevatedButton(
        text="🎬 릴스 전용 편집·확인창",
        icon=ft.Icons.VIDEO_SETTINGS,
        bgcolor=ft.Colors.PINK_600,
        color=ft.Colors.WHITE,
    )
    btn_reel_open_folder = ft.OutlinedButton(
        text="📂 완성 폴더 열기",
        icon=ft.Icons.FOLDER_OPEN,
    )

    selected_mp4_text = ft.Text(
        "업로드 대기 영상: [📂 완성된 MP4 직접 불러오기]로 고르거나 숏츠/릴스를 제작하세요.",
        size=12,
        color=ft.Colors.BLUE_GREY_600,
    )
    upload_title_field = ft.TextField(
        label="직접 올릴 제목 (#Shorts · 비우면 대본 제목 사용)",
        text_size=12,
        dense=True,
        width=360,
    )

    def _set_output_ready(mp4_path: str, thumb_path: str = "", title: str = "") -> None:
        valid_mp4 = mp4_path if (mp4_path and os.path.isfile(mp4_path)) else ""
        if not thumb_path and valid_mp4:
            cand = f"{os.path.splitext(valid_mp4)[0]}_thumb.jpg"
            if os.path.isfile(cand):
                thumb_path = cand
        valid_thumb = thumb_path if (thumb_path and os.path.isfile(thumb_path)) else ""
        state["last_output_mp4"] = valid_mp4
        state["last_thumb_jpg"] = valid_thumb
        has_mp4 = bool(valid_mp4)
        btn_play_result.disabled = not has_mp4
        btn_view_thumb.disabled = not bool(valid_thumb)
        btn_copy_meta.disabled = state.get("storyboard") is None
        if has_mp4:
            selected_mp4_text.value = f"🎬 업로드 대기 영상: {os.path.basename(valid_mp4)}"
            selected_mp4_text.color = ft.Colors.BLUE_800
            if not (upload_title_field.value or "").strip():
                base_stem = os.path.splitext(os.path.basename(valid_mp4))[0].replace("_", " ").strip()
                upload_title_field.value = title or (f"{base_stem} #Shorts" if base_stem else "라이온 합기도 숏츠 #Shorts")
        _safe_update()

    def _set_reel_output_ready(
        mp4_path: str,
        thumb_path: str = "",
        draft_ids: Optional[List[str]] = None,
        storyboards: Optional[List[ShortsStoryboard]] = None,
    ) -> None:
        valid_mp4 = mp4_path if (mp4_path and os.path.isfile(mp4_path)) else ""
        if not thumb_path and valid_mp4:
            cand = f"{os.path.splitext(valid_mp4)[0]}_thumb.jpg"
            if os.path.isfile(cand):
                thumb_path = cand
        valid_thumb = thumb_path if (thumb_path and os.path.isfile(thumb_path)) else ""
        state["reel_output_mp4"] = valid_mp4
        state["reel_thumb_jpg"] = valid_thumb
        if draft_ids is not None:
            state["reel_draft_ids"] = list(draft_ids)
        if storyboards is not None:
            state["reel_storyboards"] = list(storyboards)
        btn_reel_play.disabled = not bool(valid_mp4)
        _safe_update()

    def _apply_picked_mp4(paths: List[str]) -> None:
        if not paths:
            return
        picked_mp4 = paths[0]
        if not picked_mp4 or not os.path.isfile(picked_mp4):
            return
        _set_output_ready(picked_mp4)
        _notify(f"MP4 불러오기 완료: {os.path.basename(picked_mp4)}")

    # --- Inline Field Reel Builder (Sub-tab 1) ---
    inline_reel_files_txt = ft.Text(
        "아직 선택된 동영상이 없습니다. [🎥 도장 동영상 선택] 버튼으로 1~6개 골라주세요.",
        size=12,
        color=ft.Colors.BLUE_GREY_600,
    )
    inline_reel_memo_field = ft.TextField(
        label="한 줄 현장 메모 (선택 · 비워도 AI가 영상을 보고 자동 연출)",
        hint_text="예: 전국체전 이서율, 초등부 대련, 승급심사, 유치부 놀이체육",
        text_size=12,
        dense=True,
    )
    inline_reel_preset_dd = ft.Dropdown(
        label="릴스 분위기 프리셋",
        value="auto",
        width=260,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("auto", "✨ AI 자동 감지 (대련·시범·심사·수련·캠프)"),
            ft.dropdown.Option("action_match", REEL_PRESET_SPECS["action_match"]["label"]),
            ft.dropdown.Option("kids_play", REEL_PRESET_SPECS["kids_play"]["label"]),
            ft.dropdown.Option("growth_warm", REEL_PRESET_SPECS["growth_warm"]["label"]),
        ],
    )
    inline_reel_dur_dd = ft.Dropdown(
        label="릴스 목표 길이",
        value="28",
        width=210,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("20", "⚡ 20초 (초단기)"),
            ft.dropdown.Option("28", "🎬 27~29초 (30초 미만 추천)"),
            ft.dropdown.Option("30", "🎞️ 30초 (최대)"),
        ],
    )
    inline_reel_focus_dd = ft.Dropdown(
        label="주인공 포커스 (대회용)",
        value="",
        width=200,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("", "🎯 자동 (전체 균형)"),
            ft.dropdown.Option("blue", "🔵 청선수 집중"),
            ft.dropdown.Option("red", "🔴 홍선수 집중"),
        ],
    )
    inline_reel_parts_dd = ft.Dropdown(
        label="제작 편수",
        value="1",
        width=160,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("1", "🎬 1편 단편 (추천)"),
            ft.dropdown.Option("2", "🎞️ 1~2부 분할"),
        ],
    )
    cb_reel_yt = ft.Checkbox(label="🎬 유튜브 숏츠", value=True)
    cb_reel_ig = ft.Checkbox(label="📸 인스타 릴스", value=True)
    cb_reel_fb = ft.Checkbox(label="📘 페이스북 릴스", value=True)

    def _selected_inline_reel_platforms() -> List[str]:
        plats: List[str] = []
        if cb_reel_yt.value:
            plats.append("youtube")
        if cb_reel_ig.value:
            plats.append("instagram")
        if cb_reel_fb.value:
            plats.append("facebook")
        return plats

    def _refresh_inline_reel_files_txt() -> None:
        vids: List[str] = list(state.get("reel_videos") or [])
        if not vids:
            inline_reel_files_txt.value = "아직 선택된 동영상이 없습니다. [🎥 도장 동영상 선택] 버튼으로 1~6개 골라주세요."
            inline_reel_files_txt.color = ft.Colors.BLUE_GREY_600
        else:
            names = ", ".join(os.path.basename(p) for p in vids[:4])
            tail = f" 외 {len(vids) - 4}개" if len(vids) > 4 else ""
            inline_reel_files_txt.value = f"✅ 선택된 동영상 {len(vids)}개: {names}{tail}"
            inline_reel_files_txt.color = ft.Colors.PINK_800
        _safe_update()

    def _apply_inline_reel_videos(picked: List[str]) -> None:
        if not picked:
            return
        state["reel_videos"] = picked[:6]
        _refresh_inline_reel_files_txt()

    def _clear_inline_reel_videos(_e=None) -> None:
        state["reel_videos"] = []
        _refresh_inline_reel_files_txt()

    def _run_inline_reel_build(_e=None) -> None:
        vids = list(state.get("reel_videos") or [])
        if not vids:
            inline_reel_status_txt.value = "⚠️ 먼저 [🎥 도장 동영상 선택]으로 동영상 파일을 1개 이상 골라주세요."
            inline_reel_status_txt.color = ft.Colors.ORANGE_800
            _notify("먼저 도장 동영상을 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
            _safe_update()
            return
        picked_reel_plats = _selected_inline_reel_platforms()
        if not picked_reel_plats:
            inline_reel_status_txt.value = "⚠️ 올릴 SNS 채널(유튜브·인스타·페북)을 1개 이상 체크해주세요."
            inline_reel_status_txt.color = ft.Colors.ORANGE_800
            _notify("올릴 채널을 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
            _safe_update()
            return
        if _guard_busy():
            return
        _set_busy(True, "📸 현장 릴스 하이라이트 분석 & 프로 자동 편집 중...")
        reel_progress_bar.visible = True
        reel_progress_bar.value = None
        inline_reel_status_txt.value = "1/3 동영상 소리·움직임 피크 분석 및 하이라이트 컷 선정 중..."
        inline_reel_status_txt.color = ft.Colors.PINK_800
        _safe_update()

        memo_val = (inline_reel_memo_field.value or "").strip()
        preset_val = str(inline_reel_preset_dd.value or "auto")
        dur_val = float(inline_reel_dur_dd.value or 28.0)
        focus_val = str(inline_reel_focus_dd.value or "")
        try:
            parts_val = max(1, min(2, int(inline_reel_parts_dd.value or "1")))
        except (TypeError, ValueError):
            parts_val = 1

        def _bg() -> None:
            try:
                sbs = plan_field_reel_series(
                    media_paths=vids,
                    memo=memo_val,
                    preset=preset_val,
                    target_duration_sec=dur_val,
                    bgm_path="auto",
                    use_ai=True,
                    use_vision=bool(use_vision_checkbox.value),
                    max_parts=parts_val,
                    include_finish_snapshot=True,
                    focus_athlete=focus_val,
                    show_score_popups=False,
                )
                sb = sbs[0]
                inline_reel_status_txt.value = (
                    f"2/3 총 {len(sbs)}부작 구성 완료 — 1부 색감 보정 · 슬로우모션 · 마무리 스샷 렌더링 중..."
                    if len(sbs) > 1
                    else "2/3 색감 보정 · 슬로우모션 · 현장음+BGM 오토덕킹 · 마무리 스샷 렌더링 중..."
                )
                _safe_update()
                out_dir = _get_sns_outputs_dir()
                out_mp4 = os.path.join(out_dir, build_readable_output_filename(sb))

                def _on_reel_prog(step: int, total: int, msg: str) -> None:
                    frac = step / float(max(1, total))
                    reel_progress_bar.value = frac
                    progress_bar.value = frac
                    inline_reel_status_txt.value = f"[{step}/{total}] {msg}"
                    status_text.value = f"[{step}/{total}] {msg}"
                    _safe_update()

                rendered_mp4 = render_storyboard(sb, out_mp4, on_progress=_on_reel_prog)
                thumb_cand = f"{os.path.splitext(rendered_mp4)[0]}_thumb.jpg"
                thumb_path = thumb_cand if os.path.isfile(thumb_cand) else ""
                created_entries: List[Dict[str, Any]] = []
                for ep_i, sb_ep in enumerate(sbs):
                    created_entries.append(
                        enqueue_shorts_draft(
                            sb_ep,
                            source_type="field_reel",
                            output_mp4=rendered_mp4 if ep_i == 0 else "",
                            thumbnail_path=thumb_path if ep_i == 0 else "",
                            extra_fields={"preferred_platforms": list(picked_reel_plats)},
                        )
                    )
                draft_entry = created_entries[0]
                created_reel_ids = [str(e.get("draft_id") or "") for e in created_entries if e.get("draft_id")]
                mark_draft_popup_shown(created_reel_ids)
                _set_reel_output_ready(
                    rendered_mp4,
                    thumb_path,
                    draft_ids=created_reel_ids,
                    storyboards=sbs,
                )
                reel_pol = get_track_publish_policies().get("reel", {})
                auto_sched_res: List[Dict[str, Any]] = []
                if reel_pol.get("upload_mode") == "auto_schedule" and created_reel_ids:
                    auto_sched_res = schedule_drafts_in_order(
                        draft_ids=created_reel_ids,
                        platforms=None,
                        youtube_privacy="public",
                        auto_route_by_source=True,
                        first_slot_immediate=True,
                    )
                _render_draft_queue()
                preset_lbl = REEL_PRESET_SPECS.get(sb.render.reel_preset, {}).get("label", "현장 릴스")
                plat_ko_map = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}
                plats_lbl = "·".join(plat_ko_map.get(p, p) for p in picked_reel_plats)
                part_note = f" · 총 {len(sbs)}부작 자동 분할 (시리즈 20분 간격 예약 가능)" if len(sbs) > 1 else ""
                if auto_sched_res:
                    done_msg = f"✅ {plats_lbl} 현장 릴스 완성 & 자동 예약 완료! ({preset_lbl} · {len(auto_sched_res)}건)"
                else:
                    done_msg = f"✅ {plats_lbl} 현장 릴스 완성! ({preset_lbl} · {len(sb.scenes)}컷{part_note})"
                inline_reel_status_txt.value = done_msg
                inline_reel_status_txt.color = ft.Colors.GREEN_800
                status_text.value = done_msg
                if auto_sched_res:
                    _notify(
                        f"📸 현장 릴스 {len(sbs)}편 완성 & 자동 스케줄 등록 완료! ({plats_lbl})",
                        ft.Colors.PINK_700,
                    )
                else:
                    _notify(
                        f"📸 현장 릴스 {len(sbs)}편 완성! ({draft_entry.get('title', '')}) — 릴스 창에서 확인 후 스케줄 등록하세요.",
                        ft.Colors.PINK_700,
                    )
                    if reel_pol.get("auto_open_editor", True) and run_bg_tasks and created_reel_ids:
                        launch_shorts_editor_window(
                            draft_id=created_reel_ids[0],
                            page=page,
                            editor_mode="reel",
                        )
            except Exception as ex:
                inline_reel_status_txt.value = f"❌ 현장 릴스 생성 오류: {ex}"
                inline_reel_status_txt.color = ft.Colors.RED_700
                status_text.value = f"❌ 현장 릴스 생성 오류: {ex}"
                _notify(f"현장 릴스 생성 오류: {ex}", ft.Colors.RED_700)
            finally:
                reel_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    btn_reel_build = ft.ElevatedButton(
        text="🎬 현장 릴스 자동 편집 시작",
        icon=ft.Icons.MOVIE_FILTER,
        bgcolor=ft.Colors.PINK_700,
        color=ft.Colors.WHITE,
        height=44,
        on_click=_run_inline_reel_build,
    )

    # --- Dialogs (News Search, Blog-to-Shorts, Meta Connect) ---
    def _open_news_search_dialog(_e=None) -> None:
        is_dojo_m = _is_dojo_news_mode()
        active_presets = DOJO_NEWS_PRESET_QUERIES if is_dojo_m else PRESET_NEWS_QUERIES
        news_query_field = ft.TextField(
            label="검색어",
            value=active_presets[0],
            expand=True,
            text_size=13,
        )
        news_status = ft.Text("키워드를 선택하거나 입력 후 [검색]을 누르세요.", size=12, color=ft.Colors.BLUE_GREY_600)
        news_list_col = ft.Column([], spacing=6, scroll=ft.ScrollMode.AUTO, height=280)
        found_checks: List[tuple[ft.Checkbox, Dict[str, str]]] = []

        def _do_search(q_override: str = "") -> None:
            q = (q_override or news_query_field.value or "").strip()
            if not q:
                return
            news_query_field.value = q
            news_status.value = f"🔍 '{q}' 최신 뉴스 검색 중..."
            news_list_col.controls = []
            found_checks.clear()
            _safe_update()

            def _bg() -> None:
                try:
                    items = search_dojo_growth_news(q, max_items=8) if is_dojo_m else search_hapkido_news(q, max_items=8)
                    if not items:
                        news_status.value = "검색 결과가 없습니다. 다른 키워드로 시도해 보세요."
                    else:
                        news_status.value = f"✅ {len(items)}건 찾음 · 대본에 반영할 기사를 체크하세요."
                        for it in items:
                            cb = ft.Checkbox(
                                label=f"[{it['source']}] {it['title']}",
                                value=(len(found_checks) < (1 if is_dojo_m else 2)),
                            )
                            found_checks.append((cb, it))
                            news_list_col.controls.append(
                                ft.Container(
                                    padding=8,
                                    border_radius=8,
                                    bgcolor=ft.Colors.GREY_50,
                                    content=ft.Column(
                                        [
                                            cb,
                                            ft.Text(
                                                f"   {it['pub_date']} · {it['summary'][:100]}",
                                                size=11,
                                                color=ft.Colors.BLUE_GREY_600,
                                            ),
                                        ],
                                        spacing=2,
                                    ),
                                )
                            )
                except Exception as ex:
                    news_status.value = f"❌ 검색 오류: {ex}"
                _safe_update()

            threading.Thread(target=_bg, daemon=True).start()

        def _apply_selected(_ev) -> None:
            picked = [it for cb, it in found_checks if cb.value]
            if not picked:
                _notify("반영할 기사를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
                return
            if is_dojo_m:
                if not (news_series_field.value or "").strip():
                    news_series_field.value = "라이온 성장 뉴스"
                chosen = picked[0]
                news_status.value = "📄 선택한 기사 본문까지 불러오는 중..."
                _safe_update()

                def _bg_apply() -> None:
                    body_txt = fetch_article_body_text(
                        chosen.get("link") or "",
                        title_hint=chosen.get("title") or "",
                    )
                    state["selected_dojo_article"] = {**chosen, "body": body_txt}
                    content_txt = (body_txt or chosen.get("summary") or "").strip()
                    news_memo_field.value = f"[{chosen.get('source') or '뉴스 보도'}] {chosen.get('title') or ''}\n{content_txt}"[:2400]
                    _close_dialog(dlg)
                    _safe_update()
                    if len(body_txt) >= 200:
                        _notify(f"기사 본문까지 반영했습니다! ({len(body_txt)}자 · 40초 알찬 기획 가능)", ft.Colors.TEAL_700)
                    else:
                        _notify("⚠️ 이 링크는 짧은 요약만 추출됐습니다. 다른 언론사 기사를 고르면 더 알차집니다.", ft.Colors.ORANGE_700)

                threading.Thread(target=_bg_apply, daemon=True).start()
                return
            summary_lines = [f"- [{it['source']}] {it['title']}: {it['summary']}" for it in picked]
            news_memo_field.value = "\n".join(summary_lines)[:1800]
            anonymize_checkbox.value = True
            if not (news_series_field.value or "").strip():
                news_series_field.value = "합기도 뉴스"
            _close_dialog(dlg)
            _safe_update()
            _notify(f"선택한 기사 {len(picked)}건을 뉴스 탭 메모에 반영했습니다!", ft.Colors.RED_700)

        preset_row = ft.Row(
            wrap=True,
            spacing=6,
            controls=[
                ft.OutlinedButton(text=pq, on_click=lambda _, q=pq: _do_search(q))
                for pq in active_presets
            ],
        )
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text(
                "🦁 양양 · 아이 성장 뉴스 자동 검색" if is_dojo_m else "📰 합기도 뉴스 자동 검색",
                weight=ft.FontWeight.BOLD,
            ),
            content=ft.Container(
                width=680,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[
                        preset_row,
                        ft.Row(
                            [
                                news_query_field,
                                ft.ElevatedButton(
                                    text="검색",
                                    icon=ft.Icons.SEARCH,
                                    on_click=lambda _: _do_search(),
                                ),
                            ],
                            spacing=8,
                        ),
                        news_status,
                        news_list_col,
                    ],
                ),
            ),
            actions=[
                ft.TextButton("닫기", on_click=lambda _: _close_dialog(dlg)),
                ft.ElevatedButton(
                    "선택 기사 반영",
                    bgcolor=ft.Colors.TEAL_700,
                    color=ft.Colors.WHITE,
                    on_click=_apply_selected,
                ),
            ],
        )
        _open_dialog(dlg)
        _do_search(active_presets[0])

    def _open_blog_to_shorts_dialog(_e=None) -> None:
        from modules.sns.visual_cards import get_ai_illustration_budget_status, set_ai_illustration_enabled

        budget_st = get_ai_illustration_budget_status()
        b_title = ft.TextField(label="블로그 정보성 글 제목", hint_text="예: 초등학생 바른 자세와 키 성장 습관 3가지", text_size=13)
        b_body = ft.TextField(
            label="블로그 본문 붙여넣기 (길이에 따라 1~2부 · 약 40초 내외 자동 분할)",
            multiline=True,
            min_lines=5,
            max_lines=10,
            text_size=12,
        )
        cb_ai_illust = ft.Checkbox(
            label=f"🎨 주간 AI 일러스트 자동 삽입 (이번 주 {budget_st['used_this_week']}/{budget_st['weekly_limit']}회 사용 · 초과 시 0원 인포카드)",
            value=bool(budget_st["enabled"]),
            on_change=lambda ev: set_ai_illustration_enabled(bool(ev.control.value)),
        )
        dlg_parts_dd = ft.Dropdown(
            label="생성 편수",
            value=str(get_blog_shorts_max_parts()),
            width=230,
            dense=True,
            text_size=12,
            options=[
                ft.dropdown.Option("1", "⚡ 1편 완결 (추천)"),
                ft.dropdown.Option("2", "📚 2부작 (1·2부 분할)"),
            ],
            on_change=_on_blog_max_parts_change,
        )
        cb_queue_draft = ft.Checkbox(label="생성 후 대기함에도 함께 저장", value=True)
        dlg_msg = ft.Text(
            "본문 분량과 도장 사진을 매칭해 약 40초 내외(자동화 기본 길이·편수 설정 반영) 1편 완결 또는 1·2부작 + 인포그래픽 카드를 자동 작성합니다.",
            size=11,
            color=ft.Colors.BLUE_GREY_600,
        )

        def _plan_now(_ev) -> None:
            t_val = (b_title.value or "").strip()
            body_val = (b_body.value or "").strip()
            if not t_val and not body_val:
                _notify("블로그 제목 또는 본문을 입력해주세요.", ft.Colors.ORANGE_700)
                return
            dlg_msg.value = "⏳ 블로그 글 요약 · 인포카드 생성 · 도장 사진 매칭 중..."
            _safe_update()

            def _bg() -> None:
                try:
                    res = plan_blog_to_shorts(
                        title=t_val or "우리 아이 성장 가이드",
                        body=body_val or t_val,
                        media_paths=list(state.get("media_paths") or []) or None,
                        voice_style=str(voice_dropdown.value or default_voice),
                        use_ai=True,
                        allow_ai_illustration=bool(cb_ai_illust.value),
                        target_duration_sec=float(get_auto_shorts_target_duration() or 40),
                        speech_rate=float(speech_rate_dd.value or DEFAULT_SPEECH_RATE),
                        max_parts=int(dlg_parts_dd.value or get_blog_shorts_max_parts()),
                    )
                    sbs = list(res.get("storyboards") or [])
                    if not sbs:
                        raise RuntimeError("블로그 숏츠 생성 결과가 비어 있습니다.")
                    state["series_storyboards"] = sbs
                    state["active_series_idx"] = 0
                    state["storyboard"] = sbs[0]
                    created_entries: List[Dict[str, Any]] = []
                    if cb_queue_draft.value:
                        for sb_item in sbs:
                            created_entries.append(enqueue_shorts_draft(sb_item, source_type="blog"))
                        created_ids = [
                            str(d.get("draft_id") or "")
                            for d in created_entries
                            if d.get("draft_id")
                        ]
                        for cid in created_ids:
                            state["seen_auto_popup_ids"].add(cid)
                        mark_draft_popup_shown(created_ids)
                        shorts_pol = get_track_publish_policies().get("shorts", {})
                        if shorts_pol.get("upload_mode") == "auto_schedule" and created_ids:
                            sched_res = schedule_drafts_in_order(
                                draft_ids=created_ids,
                                platforms=None,
                                youtube_privacy=str(yt_privacy_dropdown.value or "public"),
                                auto_route_by_source=True,
                            )
                            if sched_res:
                                res = dict(res)
                                res["auto_scheduled"] = True
                                res["scheduled_results"] = sched_res
                        _render_draft_queue()
                    series_overview_text.value = (
                        f"📝 블로그 → 숏츠 기획: 총 {len(sbs)}부작 ({res.get('reason', '')})"
                    )
                    _select_series_episode(0, skip_sync=True)
                    _close_dialog(dlg)
                    _safe_update()
                    _notify(f"블로그 글 -> {len(sbs)}부작 숏츠 기획 완료!", ft.Colors.TEAL_700)
                    if created_entries:
                        open_blog_shorts_series_popup(
                            page,
                            created_entries,
                            res,
                            on_drafts_changed=_render_draft_queue,
                        )
                except Exception as ex:
                    dlg_msg.value = f"❌ 기획 실패: {ex}"
                    _safe_update()

            threading.Thread(target=_bg, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("📝 블로그 정보글 → 1부/2부+ 숏츠 자동 기획", weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=620,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[b_title, b_body, dlg_parts_dd, cb_ai_illust, cb_queue_draft, dlg_msg],
                ),
            ),
            actions=[
                ft.TextButton("닫기", on_click=lambda _: _close_dialog(dlg)),
                ft.ElevatedButton("✨ 숏츠 기획 생성", bgcolor=ft.Colors.TEAL_700, color=ft.Colors.WHITE, on_click=_plan_now),
            ],
        )
        _open_dialog(dlg)

    def _on_open_editor_window(_e=None) -> None:
        sb = _sync_editor_back_to_storyboard()
        series_sbs = list(state.get("series_storyboards") or [])
        if sb is None and not series_sbs:
            pending = [
                d
                for d in load_draft_queue()
                if d.get("status") in ("pending_approval", "scheduled", "failed", "partial_failed")
                and str(d.get("source_type") or "").strip().lower() not in ("news", "field_reel", "drive_reel")
            ]
            if pending:
                launch_shorts_editor_window(
                    draft_id=str(pending[0].get("draft_id") or ""),
                    page=page,
                    editor_mode="shorts",
                )
                return
        launch_shorts_editor_window(
            storyboard=sb,
            series_storyboards=series_sbs or None,
            page=page,
            editor_mode="shorts",
        )

    def _on_open_reel_editor_window(_e=None) -> None:
        live_queue = load_draft_queue()
        live_by_id = {str(d.get("draft_id") or ""): d for d in live_queue if d.get("draft_id")}
        reel_needs_setup = [
            d
            for d in live_queue
            if d.get("status") == "needs_setup"
            and str(d.get("source_type") or "").strip().lower() in ("field_reel", "drive_reel")
        ]
        if reel_needs_setup:
            launch_shorts_editor_window(
                draft_id=str(reel_needs_setup[0].get("draft_id") or ""),
                page=page,
                editor_mode="reel",
            )
            return
        for rid in list(state.get("reel_draft_ids") or []):
            if rid in live_by_id:
                launch_shorts_editor_window(draft_id=rid, page=page, editor_mode="reel")
                return
        reel_pending = [
            d
            for d in live_queue
            if d.get("status") in ("pending_approval", "scheduled", "failed", "partial_failed")
            and str(d.get("source_type") or "").strip().lower() in ("field_reel", "drive_reel")
        ]
        if reel_pending:
            launch_shorts_editor_window(
                draft_id=str(reel_pending[0].get("draft_id") or ""),
                page=page,
                editor_mode="reel",
            )
            return
        reel_sbs = list(state.get("reel_storyboards") or [])
        launch_shorts_editor_window(
            storyboard=reel_sbs[0] if reel_sbs else None,
            series_storyboards=reel_sbs or None,
            page=page,
            editor_mode="reel",
        )

    def _clear_media(_e) -> None:
        state["media_paths"] = []
        _refresh_media_summary()

    btn_build_plan = ft.ElevatedButton(
        text="✨ 1단계: AI 대본·성우 기획서 만들기 (세미 자동 추천)",
        icon=ft.Icons.AUTO_AWESOME,
        bgcolor=ft.Colors.TEAL_700,
        color=ft.Colors.WHITE,
        height=44,
    )
    btn_storyline_plan = ft.ElevatedButton(
        text="📋 AI 스토리라인 자동 기획 (몇 부작 자동 결정)",
        icon=ft.Icons.AUTO_STORIES,
        bgcolor=ft.Colors.INDIGO_700,
        color=ft.Colors.WHITE,
        height=42,
        tooltip="사건 폴더의 문서·녹취(.m4a/.mp3)·영상을 모두 읽고 최적 부작 수 + 2차 팩트검증을 수행합니다",
    )
    btn_full_auto = ft.ElevatedButton(
        text="⚡ 원클릭 바로 만들기 (완전 자동)",
        icon=ft.Icons.BOLT,
        bgcolor=ft.Colors.DEEP_ORANGE_600,
        color=ft.Colors.WHITE,
        height=44,
    )

    # --- Series Storyline Switcher ---
    series_overview_text = ft.Text("", size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.INDIGO_900)
    series_fact_notes_text = ft.Text("", size=11, color=ft.Colors.BLUE_GREY_700)
    series_ep_buttons_row = ft.Row([], wrap=True, spacing=6, run_spacing=6)
    series_switcher_container = ft.Container(
        visible=False,
        padding=12,
        border_radius=10,
        bgcolor=ft.Colors.INDIGO_50,
        border=ft.border.all(1, ft.Colors.INDIGO_200),
        content=ft.Column(
            [series_overview_text, series_ep_buttons_row, series_fact_notes_text],
            spacing=6,
        ),
    )

    # --- Step 2 Controls (Semi-Auto Editor) ---
    editor_empty_hint = ft.Text(
        "위에서 [✨ 1단계: AI 대본·성우 기획서 만들기]를 누르면 상단 훅, 자막, 성우 대본, 댓글 유도 문구가 여기에 나타납니다.",
        size=12,
        color=ft.Colors.BLUE_GREY_500,
    )
    hook_field = ft.TextField(label="상단 고정 시선 문구 (훅)", text_size=13, expand=True)
    title_field = ft.TextField(label="유튜브·SNS 제목 (#Shorts)", text_size=13, expand=True)
    thumb_title_field = ft.TextField(label="커버 썸네일 문구 (*단어* 노랑 강조)", text_size=12, expand=True)
    ending_cta_field = ft.TextField(label="마지막 댓글 유도 문구", text_size=12, expand=True)
    hashtags_field = ft.TextField(label="해시태그 (공백 또는 쉼표 구분)", text_size=12)
    scenes_column = ft.Column([], spacing=8)

    outro_switch = ft.Switch(
        label="마지막 도장 전화번호 아웃트로 붙이기 (※ 숏츠 조회수는 끄는 게 유리)",
        value=False,
    )
    outro_name_field = ft.TextField(label="도장명", value=default_outro.dojang_name, text_size=12, expand=True)
    outro_sub_field = ft.TextField(label="위치/슬로건", value=default_outro.subtitle, text_size=12, expand=True)
    outro_phone_field = ft.TextField(label="상담 전화", value=default_outro.phone, text_size=12, width=190)

    btn_render_semi = ft.ElevatedButton(
        text="🎬 이 내용으로 성우 더빙 + 숏츠 만들기",
        icon=ft.Icons.MOVIE_FILTER,
        bgcolor=ft.Colors.INDIGO_600,
        color=ft.Colors.WHITE,
        height=46,
    )

    editor_body = ft.Column(
        visible=False,
        spacing=10,
        controls=[
            ft.Row([hook_field, title_field], spacing=10),
            ft.Row([thumb_title_field, ending_cta_field], spacing=10),
            hashtags_field,
            ft.Text("장면별 화면 자막(*강조*) · AI 성우 대본 · 순서", size=13, weight=ft.FontWeight.BOLD),
            scenes_column,
            ft.Divider(height=10, color=ft.Colors.BLUE_GREY_50),
            outro_switch,
            ft.Row([outro_name_field, outro_sub_field, outro_phone_field], spacing=10),
            ft.Row([btn_render_semi], alignment=ft.MainAxisAlignment.END),
        ],
    )

    def _sync_editor_back_to_storyboard() -> Optional[ShortsStoryboard]:
        sb: Optional[ShortsStoryboard] = state.get("storyboard")
        if sb is None:
            return None
        sb.theme = str(theme_dropdown.value or sb.theme)
        sb.voice_style = str(voice_dropdown.value or sb.voice_style)
        try:
            sr_val = float(speech_rate_dd.value or DEFAULT_SPEECH_RATE)
        except (TypeError, ValueError):
            sr_val = DEFAULT_SPEECH_RATE
        sb.render.speech_rate = sr_val
        sb.render.speech_speed = speech_rate_to_speed_preset(sr_val)
        sb.series_name = (series_field.value or "").strip()
        sb.hook_text = (hook_field.value or "").strip()
        sb.title = (title_field.value or "").strip()
        sb.thumbnail_title = (thumb_title_field.value or "").strip()
        sb.ending_cta = (ending_cta_field.value or "").strip()
        raw_tags = (hashtags_field.value or "").replace(",", " ").split()
        sb.hashtags = [t.strip().lstrip("#") for t in raw_tags if t.strip()]
        sb.bgm_path = resolve_bgm_selection(str(bgm_dropdown.value or "auto"), mood=sb.mood)
        sb.outro.enabled = bool(outro_switch.value)
        sb.outro.dojang_name = (outro_name_field.value or "").strip()
        sb.outro.subtitle = (outro_sub_field.value or "").strip()
        sb.outro.phone = (outro_phone_field.value or "").strip()
        return sb

    def _rebuild_scene_rows() -> None:
        sb: Optional[ShortsStoryboard] = state.get("storyboard")
        if sb is None:
            editor_body.visible = False
            editor_empty_hint.visible = True
            _safe_update()
            return

        editor_empty_hint.visible = False
        editor_body.visible = True
        hook_field.value = sb.hook_text
        title_field.value = sb.title
        thumb_title_field.value = sb.thumbnail_title
        ending_cta_field.value = sb.ending_cta
        hashtags_field.value = " ".join(f"#{t}" for t in sb.hashtags)
        outro_switch.value = sb.outro.enabled
        outro_name_field.value = sb.outro.dojang_name
        outro_sub_field.value = sb.outro.subtitle
        outro_phone_field.value = sb.outro.phone

        ordered = sb.ordered_scenes()
        for i, sc in enumerate(ordered):
            sc.order = i
        sb.scenes = ordered

        rows: List[ft.Control] = []
        for idx, scene in enumerate(ordered):
            def _make_handlers(scene_idx: int, scene_obj: SceneItem):
                def _on_caption_change(e) -> None:
                    scene_obj.caption = (e.control.value or "").strip()

                def _on_narration_change(e) -> None:
                    scene_obj.narration = (e.control.value or "").strip()

                def _on_dur_change(e) -> None:
                    try:
                        scene_obj.duration = float(e.control.value)
                    except Exception:
                        pass

                def _on_motion_change(e) -> None:
                    scene_obj.motion = str(e.control.value or "zoom_punch")

                def _on_audio_toggle(e) -> None:
                    scene_obj.keep_original_audio = bool(e.control.value)

                def _move(delta: int) -> None:
                    _sync_editor_back_to_storyboard()
                    new_idx = scene_idx + delta
                    if 0 <= new_idx < len(sb.scenes):
                        sb.scenes[scene_idx], sb.scenes[new_idx] = sb.scenes[new_idx], sb.scenes[scene_idx]
                        for k, item in enumerate(sb.scenes):
                            item.order = k
                        _rebuild_scene_rows()

                def _remove(_e) -> None:
                    if len(sb.scenes) <= 1:
                        _notify("최소 1개 이상의 장면이 필요합니다.", ft.Colors.ORANGE_700)
                        return
                    _sync_editor_back_to_storyboard()
                    sb.scenes.pop(scene_idx)
                    for k, item in enumerate(sb.scenes):
                        item.order = k
                    _rebuild_scene_rows()

                return _on_caption_change, _on_narration_change, _on_dur_change, _on_motion_change, _on_audio_toggle, _move, _remove

            on_cap, on_nar, on_dur, on_mot, on_aud, move_fn, del_fn = _make_handlers(idx, scene)

            dur_str = f"{scene.duration:.1f}"
            dur_opts = list(_DURATION_OPTIONS)
            if dur_str not in dur_opts:
                dur_opts.append(dur_str)
                dur_opts.sort(key=float)

            media_badge = "🎬 영상" if scene.media_type == "video" else "📷 사진"
            if scene.media_type == "video":
                right_opt: ft.Control = ft.Checkbox(
                    label="현장음 유지",
                    value=scene.keep_original_audio,
                    on_change=on_aud,
                )
            else:
                right_opt = ft.Dropdown(
                    label="움직임",
                    value=scene.motion,
                    width=145,
                    dense=True,
                    text_size=12,
                    options=[ft.dropdown.Option(k, lbl) for k, lbl in _MOTION_OPTIONS],
                    on_change=on_mot,
                )

            card = ft.Container(
                padding=10,
                border_radius=10,
                bgcolor=ft.Colors.GREY_50,
                border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                content=ft.Column(
                    spacing=6,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text(
                                    f"#{idx + 1} · {media_badge} · {os.path.basename(scene.media_path)}",
                                    size=12,
                                    weight=ft.FontWeight.W_600,
                                    color=ft.Colors.BLUE_GREY_800,
                                ),
                                ft.Row(
                                    spacing=0,
                                    controls=[
                                        ft.IconButton(
                                            icon=ft.Icons.ARROW_UPWARD,
                                            icon_size=16,
                                            tooltip="위로",
                                            disabled=(idx == 0),
                                            on_click=lambda _, fn=move_fn: fn(-1),
                                        ),
                                        ft.IconButton(
                                            icon=ft.Icons.ARROW_DOWNWARD,
                                            icon_size=16,
                                            tooltip="아래로",
                                            disabled=(idx == len(ordered) - 1),
                                            on_click=lambda _, fn=move_fn: fn(1),
                                        ),
                                        ft.IconButton(
                                            icon=ft.Icons.DELETE_OUTLINE,
                                            icon_size=16,
                                            icon_color=ft.Colors.RED_400,
                                            tooltip="장면 빼기",
                                            on_click=del_fn,
                                        ),
                                    ],
                                ),
                            ],
                        ),
                        ft.Row(
                            spacing=8,
                            controls=[
                                ft.TextField(
                                    label="화면 자막 (*강조*)",
                                    value=scene.caption,
                                    text_size=12,
                                    dense=True,
                                    expand=True,
                                    on_change=on_cap,
                                ),
                                ft.Dropdown(
                                    label="길이(초)",
                                    value=dur_str,
                                    width=105,
                                    dense=True,
                                    text_size=12,
                                    options=[ft.dropdown.Option(d, f"{d}초") for d in dur_opts],
                                    on_change=on_dur,
                                ),
                                right_opt,
                            ],
                        ),
                        ft.TextField(
                            label="성우 내레이션 대본 (성우 켜짐 시 이 문장에 맞춰 장면 길이가 자동 조절됩니다)",
                            value=scene.narration,
                            text_size=12,
                            dense=True,
                            on_change=on_nar,
                        ),
                    ],
                ),
            )
            rows.append(card)

        scenes_column.controls = rows
        _safe_update()

    def _on_play_result(_e) -> None:
        out_mp4 = str(state.get("last_output_mp4") or "")
        _open_path_or_notify(out_mp4, "완성 영상")

    def _on_view_thumb(_e) -> None:
        thumb = str(state.get("last_thumb_jpg") or "")
        _open_path_or_notify(thumb, "썸네일 이미지")

    def _on_open_result_folder(_e) -> None:
        out_mp4 = str(state.get("last_output_mp4") or "")
        if out_mp4 and os.path.isfile(out_mp4):
            _open_containing_folder(out_mp4)
        else:
            _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더")

    def _on_copy_meta(_e) -> None:
        sb: Optional[ShortsStoryboard] = state.get("storyboard")
        if sb is None:
            _notify("복사할 대본 정보가 아직 없습니다.", ft.Colors.ORANGE_700)
            return
        _sync_editor_back_to_storyboard()
        tags_str = " ".join(f"#{t}" for t in sb.hashtags)
        clip_txt = f"{sb.title}\n\n{sb.description}\n\n{tags_str}".strip()
        try:
            page.set_clipboard(clip_txt)
        except Exception:
            try:
                import pyperclip

                pyperclip.copy(clip_txt)
            except Exception:
                pass
        _notify("제목 · 본문 · 해시태그를 클립보드에 복사했습니다!")

    btn_play_result.on_click = _on_play_result
    btn_reel_play.on_click = lambda _: _open_path_or_notify(str(state.get("reel_output_mp4") or ""), "현장 릴스 영상")
    btn_reel_open_editor.on_click = _on_open_reel_editor_window
    btn_view_thumb.on_click = _on_view_thumb
    btn_open_folder.on_click = _on_open_result_folder
    btn_reel_open_folder.on_click = lambda _: (
        _open_containing_folder(str(state.get("reel_output_mp4") or ""))
        if os.path.isfile(str(state.get("reel_output_mp4") or ""))
        else _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더")
    )
    btn_copy_meta.on_click = _on_copy_meta

    def _set_busy(busy: bool, msg: str = "") -> None:
        state["busy"] = busy
        btn_build_plan.disabled = busy
        btn_storyline_plan.disabled = busy
        btn_news_single_plan.disabled = busy
        btn_news_render.disabled = busy or (state.get("news_storyboard") is None)
        btn_full_auto.disabled = busy
        btn_render_semi.disabled = busy
        btn_reel_build.disabled = busy
        progress_bar.visible = busy
        if busy:
            progress_bar.value = None
        if msg:
            status_text.value = msg
        _safe_update()

    def _render_current_storyboard(sb: ShortsStoryboard) -> None:
        ts = time.strftime("%Y%m%d_%H%M%S")
        out_dir = _get_sns_outputs_dir()
        prev_mp4 = str(state.get("last_output_mp4") or "")
        prev_thumb = str(state.get("last_thumb_jpg") or "")
        sb_render_key = (id(sb), str(sb.series_name or ""), int(sb.episode_number or 0))
        same_sb_rerender = bool(prev_mp4 and state.get("last_rendered_sb_key") == sb_render_key)
        out_mp4 = os.path.join(out_dir, build_readable_output_filename(sb, fallback_ts=ts))
        plan_json = f"{os.path.splitext(out_mp4)[0]}_plan.json"
        sb.save(plan_json)

        def _on_prog(step: int, total: int, message: str) -> None:
            progress_bar.value = step / float(max(1, total))
            status_text.value = f"[{step}/{total}] {message}"
            _safe_update()

        final_path = render_storyboard(sb, out_mp4, on_progress=_on_prog)
        if same_sb_rerender:
            try:
                remove_managed_output_artifacts(
                    mp4_path=prev_mp4,
                    thumb_path=prev_thumb,
                    keep_mp4=final_path,
                )
            except Exception:
                pass
        thumb_path = f"{os.path.splitext(final_path)[0]}_thumb.jpg"
        state["last_rendered_sb_key"] = sb_render_key
        _set_output_ready(final_path, thumb_path if os.path.isfile(thumb_path) else "", title=sb.title)
        _on_series_change()
        status_text.value = f"🎉 완성! {os.path.basename(final_path)} (유튜브·인스타·페북 규격 & 썸네일 저장)"
        _notify("숏츠 영상 제작 완료! [완성 영상 바로 재생]을 눌러 확인해보세요.", ft.Colors.GREEN_700)

    def _run_generate_plan(auto_render: bool) -> None:
        if _guard_busy():
            return
        paths: List[str] = list(state["media_paths"])
        topic_val = (topic_field.value or "").strip()
        if not paths and not topic_val:
            _notify("주제 칩을 선택하거나 사진·영상을 1개 이상 골라주세요.", ft.Colors.ORANGE_700)
            return

        _set_busy(True, "AI가 사진·영상을 분석하고 조회수용 대본과 성우 스크립트를 짜는 중...")

        def _worker() -> None:
            try:
                print(f"[Step 1] [ShortsStudio] 기획서 생성 시작 (auto_render={auto_render}) (상태: 시도)")
                sb = build_storyboard(
                    media_paths=paths,
                    memo=(memo_field.value or "").strip(),
                    mode="auto" if auto_render else "semi",
                    use_ai=True,
                    use_vision=bool(use_vision_checkbox.value),
                    bgm_path=str(bgm_dropdown.value or "auto"),
                    outro=default_outro,
                    pace=str(pace_dropdown.value or "standard"),
                    topic=topic_val,
                    theme=str(theme_dropdown.value or "action"),
                    voice_style=str(voice_dropdown.value or default_voice),
                    series_name=(series_field.value or "").strip(),
                    speech_rate=float(speech_rate_dd.value or DEFAULT_SPEECH_RATE),
                )
                state["storyboard"] = sb
                if not paths and sb.scenes:
                    state["media_paths"] = [s.media_path for s in sb.scenes]
                    _refresh_media_summary()
                _rebuild_scene_rows()
                print("[Step 2] [ShortsStudio] 기획서 생성 완료 (상태: 성공)")

                if auto_render:
                    _render_current_storyboard(sb)
                else:
                    status_text.value = "✨ AI 대본·성우 기획서 준비 완료! ②번 칸에서 10초만 보고 [최종 숏츠 만들기]를 눌러주세요."
                    _notify("AI 기획서 준비 완료! 아래 ②번 칸에서 자막·대본을 확인해보세요.")
            except Exception as ex:
                print(f"[Step 3] [ShortsStudio] 작업 실패: {ex} (상태: 실패)")
                status_text.value = f"❌ 오류: {ex}"
                _notify(f"오류가 발생했습니다: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_render_semi_click(_e) -> None:
        if _guard_busy():
            return
        sb = _sync_editor_back_to_storyboard()
        if sb is None:
            _notify("먼저 1단계 기획서를 만들어주세요.", ft.Colors.ORANGE_700)
            return

        _set_busy(True, "AI 성우 더빙 + 4종 테마 렌더링 중...")

        def _worker() -> None:
            try:
                _render_current_storyboard(sb)
            except Exception as ex:
                print(f"[Step 3] [ShortsStudio] 세미자동 렌더링 실패: {ex} (상태: 실패)")
                status_text.value = f"❌ 렌더링 오류: {ex}"
                _notify(f"렌더링 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_series_switcher() -> None:
        sbs: List[ShortsStoryboard] = list(state.get("series_storyboards") or [])
        if not sbs:
            series_switcher_container.visible = False
            _safe_update()
            return
        active_idx = int(state.get("active_series_idx") or 0)
        if active_idx >= len(sbs):
            active_idx = 0
            state["active_series_idx"] = 0

        btns: List[ft.Control] = []
        for idx, ep_sb in enumerate(sbs):
            is_active = idx == active_idx
            btns.append(
                ft.ElevatedButton(
                    text=f"EP.{ep_sb.episode_number:02d} · {ep_sb.hook_text[:12]}",
                    bgcolor=ft.Colors.INDIGO_700 if is_active else ft.Colors.WHITE,
                    color=ft.Colors.WHITE if is_active else ft.Colors.INDIGO_900,
                    on_click=lambda _, i=idx: _select_series_episode(i),
                )
            )
        series_ep_buttons_row.controls = btns
        cur_sb = sbs[active_idx]
        notes = cur_sb.fact_check_notes or []
        srcs = sorted({sc.fact_source for sc in cur_sb.scenes if getattr(sc, "fact_source", "")})
        notes_line = " | ".join(notes[:2])
        src_line = f"근거: {', '.join(srcs[:4])}" if srcs else ""
        series_fact_notes_text.value = " · ".join(p for p in (notes_line, src_line) if p)
        series_switcher_container.visible = True
        _safe_update()

    def _select_series_episode(idx: int, skip_sync: bool = False) -> None:
        sbs: List[ShortsStoryboard] = list(state.get("series_storyboards") or [])
        if 0 <= idx < len(sbs):
            if not skip_sync:
                _sync_editor_back_to_storyboard()
            state["active_series_idx"] = idx
            state["storyboard"] = sbs[idx]
            theme_dropdown.value = sbs[idx].theme
            voice_dropdown.value = sbs[idx].voice_style
            series_field.value = sbs[idx].series_name
            _rebuild_scene_rows()
            _refresh_series_switcher()

    def _run_storyline_plan(_e=None) -> None:
        if _guard_busy():
            return
        case_dir = str(state.get("case_folder_path") or "").strip()
        memo_val = (news_memo_field.value or "").strip()
        if not case_dir and not memo_val:
            _pick_folder(_apply_picked_case_folder, prompt="스토리라인을 짤 사건·자료 폴더 선택")
            return

        news_progress_bar.visible = True
        news_progress_bar.value = None
        news_status_text.value = "1/3 사건 문서·녹취(.m4a/.mp3) 분석 및 전체 스토리라인 기획 중..."
        news_status_text.color = ft.Colors.RED_800
        _set_busy(True, "뉴스 스토리라인 기획 중...")

        def _worker() -> None:
            try:
                if case_dir:
                    news_status_text.value = "1/3 사건 폴더 문서 읽기 + 녹취 자동 듣기·전사 중..."
                    _safe_update()
                    case_info = load_case_folder(
                        case_dir,
                        transcribe_audio=bool(transcribe_audio_checkbox.value),
                    )
                else:
                    case_info = {
                        "folder": "",
                        "documents": [],
                        "audio_files": [],
                        "transcripts": [],
                        "summary_text": memo_val,
                        "media_paths": list(state.get("news_media_paths") or []),
                        "video_info": {},
                        "image_info": {},
                        "asset_inventory_text": "",
                    }

                news_status_text.value = "2/3 AI 최적 부작 결정 & 2차 팩트·역풍 검증 중..."
                _safe_update()
                plan = plan_case_storyline(
                    case_info=case_info,
                    series_name=(news_series_field.value or "").strip() or "합기도 뉴스",
                    target_episodes=0,
                    anonymize=bool(anonymize_checkbox.value),
                    voice_style=str(news_voice_dd.value or news_default_voice),
                    run_fact_check=True,
                    speech_rate=float(news_speech_rate_dd.value or DEFAULT_SPEECH_RATE),
                )
                sbs: List[ShortsStoryboard] = list(plan.get("storyboards") or [])
                if not sbs:
                    raise RuntimeError("스토리라인 생성 결과가 비어 있습니다.")

                state["news_series_storyboards"] = sbs
                state["news_active_series_idx"] = 0
                state["news_storyboard"] = sbs[0]
                state["news_episode_outputs"] = {}
                created_news_ids: List[str] = []
                for sb_n in sbs:
                    n_ent = enqueue_shorts_draft(sb_n, source_type="news")
                    if n_ent.get("draft_id"):
                        created_news_ids.append(str(n_ent["draft_id"]))
                state["news_draft_ids"] = created_news_ids
                for cid_n in created_news_ids:
                    state["seen_auto_popup_ids"].add(cid_n)
                mark_draft_popup_shown(created_news_ids)
                news_pol = get_track_publish_policies().get("news", {})
                auto_news_sched: List[Dict[str, Any]] = []
                if (
                    news_pol.get("upload_mode") == "auto_schedule"
                    and state.get("news_yt_connected")
                    and created_news_ids
                ):
                    auto_news_sched = schedule_news_drafts_in_order(
                        draft_ids=created_news_ids,
                        youtube_privacy=str(news_yt_privacy_dd.value or "unlisted"),
                    )
                news_overview_text.value = (
                    f"📚 뉴스 AI 추천 스토리라인: 총 {len(sbs)}부작 "
                    f"({plan.get('official_event_name') or plan.get('series_name')}) — {plan.get('rationale', '')}"
                )
                _select_news_episode(0, skip_sync=True)
                _render_news_draft_queue()
                if auto_news_sched:
                    news_status_text.value = (
                        f"3/3 총 {len(sbs)}부작 뉴스 스토리라인 완료 & 스포츠 팩트TV 자동 예약 {len(auto_news_sched)}건!"
                    )
                    _notify(f"📺 뉴스 {len(auto_news_sched)}편 스포츠 팩트TV 자동 예약 완료!", ft.Colors.RED_700)
                else:
                    news_status_text.value = (
                        f"3/3 총 {len(sbs)}부작 뉴스 스토리라인 + 팩트 검증 완료! (도장 채널 대기함에는 추가되지 않습니다)"
                    )
                    _notify(f"총 {len(sbs)}부작 뉴스 스토리라인 및 팩트체크 완료!", ft.Colors.RED_700)
                    if news_pol.get("auto_open_editor", True) and run_bg_tasks and created_news_ids:
                        launch_shorts_editor_window(
                            draft_id=created_news_ids[0],
                            page=page,
                            editor_mode="news",
                        )
                news_status_text.color = ft.Colors.GREEN_800
            except Exception as ex:
                print(f"[Step 3] [ShortsStudio] 뉴스 스토리라인 자동 기획 실패: {ex} (상태: 실패)")
                news_status_text.value = f"❌ 스토리라인 오류: {ex}"
                news_status_text.color = ft.Colors.RED_700
                _notify(f"뉴스 스토리라인 기획 오류: {ex}", ft.Colors.RED_700)
            finally:
                news_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_news_single_plan(_e=None) -> None:
        if _guard_busy():
            return
        memo_val = (news_memo_field.value or "").strip()
        paths = list(state.get("news_media_paths") or [])
        if not memo_val and not paths:
            _notify("먼저 뉴스를 검색하거나 사건 자료/메모를 입력해주세요.", ft.Colors.ORANGE_700)
            return

        is_dojo_m = _is_dojo_news_mode()
        news_progress_bar.visible = True
        news_progress_bar.value = None
        news_status_text.value = (
            "🦁 라이온 소식·성장 뉴스 0원 기획서 작성 중..."
            if is_dojo_m
            else "✨ 단편 뉴스 기획서 작성 중..."
        )
        news_status_text.color = ft.Colors.TEAL_800 if is_dojo_m else ft.Colors.RED_800
        _set_busy(True, "단편 뉴스 기획서 작성 중...")

        def _worker() -> None:
            try:
                if is_dojo_m:
                    sel_art = state.get("selected_dojo_article") if isinstance(state.get("selected_dojo_article"), dict) else None
                    sel_title_key = str((sel_art or {}).get("title") or "").strip()[:12]
                    matched_meta = sel_art if (sel_art and sel_title_key and sel_title_key in memo_val) else None
                    is_local_flag = ("양양" in memo_val) or ("양양" in (news_series_field.value or ""))
                    sb = plan_dojo_news_shorts(
                        memo=memo_val,
                        media_paths=paths,
                        series_name=(news_series_field.value or "").strip() or ("양양 라이온 소식" if is_local_flag else "라이온 성장 뉴스"),
                        voice_style=str(news_voice_dd.value or "female_bright"),
                        speech_rate=float(news_speech_rate_dd.value or DEFAULT_SPEECH_RATE),
                        bgm_path=str(news_bgm_dd.value or "auto"),
                        use_ai=bool(dojo_news_use_ai_cb.value),
                        use_anchor_opening=bool(dojo_news_anchor_cb.value),
                        target_duration_sec=40.0,
                        article_meta=matched_meta,
                        is_local_topic=is_local_flag,
                    )
                    est_sec = int(round(sum(float(s.duration or 0.0) for s in sb.scenes) + (3.0 if sb.render.append_subscribe_cta else 0.0)))
                    state["news_series_storyboards"] = [sb]
                    state["news_active_series_idx"] = 0
                    state["news_storyboard"] = sb
                    state["news_episode_outputs"] = {}
                    n_ent = enqueue_shorts_draft(
                        sb,
                        source_type="dojo_news",
                        extra_fields={"preferred_platforms": ["youtube"]},
                    )
                    n_did = str(n_ent.get("draft_id") or "")
                    state["news_draft_ids"] = [n_did] if n_did else []
                    for cid_n in state["news_draft_ids"]:
                        state["seen_auto_popup_ids"].add(cid_n)
                    mark_draft_popup_shown(state["news_draft_ids"])
                    dn_cfg = get_dojo_news_automation_settings()
                    auto_dn_sched = []
                    if dn_cfg.get("upload_mode") == "auto_schedule" and state.get("yt_connected") and n_did:
                        auto_dn_sched = schedule_drafts_in_order(
                            draft_ids=[n_did],
                            platforms=["youtube"],
                            youtube_privacy="public",
                        )
                    news_overview_text.value = f"🦁 라이온 성장 뉴스 기획 완료 ({len(sb.scenes)}컷 · 약 {est_sec}초 · {'AI 다듬기' if dojo_news_use_ai_cb.value else '0원 오프라인'})"
                    _select_news_episode(0, skip_sync=True)
                    _render_draft_queue()
                    if auto_dn_sched:
                        news_status_text.value = "✅ 라이온 성장 뉴스 기획 완료 & 도장 유튜브 자동 예약 등록!"
                        _notify("🦁 라이온 성장 뉴스 도장 유튜브 자동 예약 완료!", ft.Colors.TEAL_700)
                    else:
                        news_status_text.value = "✅ 라이온 성장 뉴스 기획 완료! [🎬 이 편 성장 뉴스 만들기] 또는 도장 에디터에서 확인하세요."
                        _notify("🦁 라이온 성장 뉴스 기획서 준비 완료!", ft.Colors.TEAL_700)
                        if dn_cfg.get("auto_open_editor", True) and run_bg_tasks and n_did:
                            launch_shorts_editor_window(
                                draft_id=n_did,
                                page=page,
                                editor_mode="shorts",
                            )
                    news_status_text.color = ft.Colors.GREEN_800
                    return

                sb = build_storyboard(
                    media_paths=paths,
                    memo=memo_val,
                    mode="semi",
                    use_ai=True,
                    use_vision=bool(use_vision_checkbox.value),
                    bgm_path=str(news_bgm_dd.value or "auto"),
                    outro=default_outro,
                    pace="news",
                    topic="합기도 뉴스",
                    theme="news",
                    voice_style=str(news_voice_dd.value or news_default_voice),
                    series_name=(news_series_field.value or "").strip() or "합기도 뉴스",
                    speech_rate=float(news_speech_rate_dd.value or DEFAULT_SPEECH_RATE),
                )
                if anonymize_checkbox.value:
                    anonymize_storyboard(sb)
                state["news_series_storyboards"] = [sb]
                state["news_active_series_idx"] = 0
                state["news_storyboard"] = sb
                state["news_episode_outputs"] = {}
                n_ent = enqueue_shorts_draft(sb, source_type="news")
                n_did = str(n_ent.get("draft_id") or "")
                state["news_draft_ids"] = [n_did] if n_did else []
                for cid_n in state["news_draft_ids"]:
                    state["seen_auto_popup_ids"].add(cid_n)
                mark_draft_popup_shown(state["news_draft_ids"])
                news_pol = get_track_publish_policies().get("news", {})
                auto_news_sched = []
                if (
                    news_pol.get("upload_mode") == "auto_schedule"
                    and state.get("news_yt_connected")
                    and n_did
                ):
                    auto_news_sched = schedule_news_drafts_in_order(
                        draft_ids=[n_did],
                        youtube_privacy=str(news_yt_privacy_dd.value or "unlisted"),
                    )
                news_overview_text.value = f"📰 단편 뉴스 기획 완료 ({len(sb.scenes)}컷)"
                _select_news_episode(0, skip_sync=True)
                _render_news_draft_queue()
                if auto_news_sched:
                    news_status_text.value = "✅ 단편 뉴스 기획 완료 & 스포츠 팩트TV 자동 예약 등록!"
                    _notify("📺 단편 뉴스 스포츠 팩트TV 자동 예약 완료!", ft.Colors.RED_700)
                else:
                    news_status_text.value = "✅ 단편 뉴스 기획 완료! 뉴스 새 창 에디터에서 확인 후 예약·업로드하세요."
                    _notify("단편 뉴스 기획서 준비 완료!", ft.Colors.RED_700)
                    if news_pol.get("auto_open_editor", True) and run_bg_tasks and n_did:
                        launch_shorts_editor_window(
                            draft_id=n_did,
                            page=page,
                            editor_mode="news",
                        )
                news_status_text.color = ft.Colors.GREEN_800
            except Exception as ex:
                news_status_text.value = f"❌ 뉴스 기획 오류: {ex}"
                news_status_text.color = ft.Colors.RED_700
                _notify(f"뉴스 기획 오류: {ex}", ft.Colors.RED_700)
            finally:
                news_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_worker, daemon=True).start()

    def _current_news_draft_id(ep_idx: Optional[int] = None) -> str:
        idx = int(state.get("news_active_series_idx") or 0) if ep_idx is None else int(ep_idx)
        dids = list(state.get("news_draft_ids") or [])
        if 0 <= idx < len(dids):
            return str(dids[idx] or "").strip()
        return ""

    def _run_news_render(_e=None) -> None:
        if _guard_busy():
            return
        nsb = _sync_news_fields_to_sb()
        if nsb is None:
            _notify("먼저 뉴스 기획서를 만들어주세요.", ft.Colors.ORANGE_700)
            return
        is_dojo_render = str(getattr(nsb, "theme", "") or "").strip().lower() != "news"
        render_idx = int(state.get("news_active_series_idx") or 0)
        news_progress_bar.visible = True
        news_progress_bar.value = None
        news_progress_bar.color = ft.Colors.TEAL_700 if is_dojo_render else ft.Colors.RED_700
        news_status_text.value = (
            "🦁 라이온 성장 뉴스 영상 렌더링 중..."
            if is_dojo_render
            else "🎬 뉴스 영상 렌더링 중 (로컬 저장 · 도장 자동 업로드 안 함)..."
        )
        news_status_text.color = ft.Colors.TEAL_800 if is_dojo_render else ft.Colors.RED_800
        _set_busy(True, "라이온 성장 뉴스 렌더링 중..." if is_dojo_render else "뉴스 영상 렌더링 중...")

        def _worker() -> None:
            try:
                ts = time.strftime("%Y%m%d_%H%M%S")
                out_dir = _get_sns_outputs_dir()
                out_mp4 = os.path.join(out_dir, build_readable_output_filename(nsb, fallback_ts=ts))

                def _on_prog(step: int, total: int, msg: str) -> None:
                    news_progress_bar.value = step / float(max(1, total))
                    news_status_text.value = f"[{step}/{total}] {msg}"
                    _safe_update()

                render_did = _current_news_draft_id(render_idx)
                live_match = None
                sched_target_date = None
                if render_did:
                    try:
                        live_match = next((d for d in load_draft_queue() if d.get("draft_id") == render_did), None)
                        if live_match is not None:
                            from modules.sns.shorts_maker import parse_iso_date

                            sched_target_date = parse_iso_date(live_match.get("scheduled_publish_at"))
                    except Exception:
                        live_match = None
                        sched_target_date = None

                final_mp4 = render_storyboard(
                    nsb,
                    out_mp4,
                    on_progress=_on_prog,
                    target_date=sched_target_date,
                )
                thumb_cand = f"{os.path.splitext(final_mp4)[0]}_thumb.jpg"
                thumb_ok = thumb_cand if os.path.isfile(thumb_cand) else ""
                ep_outputs = state.get("news_episode_outputs")
                if not isinstance(ep_outputs, dict):
                    ep_outputs = {}
                    state["news_episode_outputs"] = ep_outputs
                ep_outputs[render_idx] = {"mp4": final_mp4, "thumb": thumb_ok}
                if render_did:
                    try:
                        if live_match is None:
                            live_match = next((d for d in load_draft_queue() if d.get("draft_id") == render_did), None)
                        if live_match is not None and str(live_match.get("status") or "") not in ("published", "publishing"):
                            update_draft_storyboard(
                                render_did,
                                nsb,
                                output_mp4=final_mp4,
                                thumbnail_path=thumb_ok,
                                clear_stale_mp4=False,
                                rendered_bgm_path=str(nsb.bgm_path or ""),
                                extra_updates={
                                    "rendered_seasonal_intro": bool(getattr(nsb, "_last_render_seasonal_intro", False)),
                                },
                            )
                            _render_draft_queue()
                            _render_news_draft_queue()
                    except Exception:
                        pass
                if int(state.get("news_active_series_idx") or 0) == render_idx:
                    _sync_news_episode_output_state(render_idx)
                btn_news_copy_meta.disabled = False
                news_status_text.value = (
                    f"🎉 라이온 성장 뉴스 완성: {os.path.basename(final_mp4)} ([🚀 도장 유튜브에 올리기] 또는 대기함에서 발행하세요)"
                    if is_dojo_render
                    else f"🎉 뉴스 영상 로컬 저장 완료: {os.path.basename(final_mp4)} (도장 채널 대기함 미등록 · 별도 보관)"
                )
                news_status_text.color = ft.Colors.GREEN_800
                _notify(
                    "🦁 라이온 성장 뉴스 렌더링 완료!"
                    if is_dojo_render
                    else "뉴스 영상 렌더링 완료! (완성 폴더에 별도 저장됨)",
                    ft.Colors.GREEN_700,
                )
            except Exception as ex:
                news_status_text.value = f"❌ 뉴스 렌더링 오류: {ex}"
                news_status_text.color = ft.Colors.RED_700
                _notify(f"뉴스 렌더링 오류: {ex}", ft.Colors.RED_700)
            finally:
                news_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_news_open_editor(_e=None) -> None:
        nsb = _sync_news_fields_to_sb()
        nsbs = list(state.get("news_series_storyboards") or [])
        live_queue = load_draft_queue()
        live_by_id = {str(d.get("draft_id") or ""): d for d in live_queue if d.get("draft_id")}
        news_dids = list(state.get("news_draft_ids") or [])
        ep_outputs = state.get("news_episode_outputs") if isinstance(state.get("news_episode_outputs"), dict) else {}
        synced_any = False
        for i, ndid in enumerate(news_dids):
            if ndid in live_by_id and i < len(nsbs):
                live_st = str(live_by_id[ndid].get("status") or "")
                if live_st not in ("published", "publishing"):
                    ep_out = ep_outputs.get(i, {}) if isinstance(ep_outputs.get(i), dict) else {}
                    ep_mp4 = str(ep_out.get("mp4") or live_by_id[ndid].get("output_mp4") or "").strip()
                    ep_thumb = str(ep_out.get("thumb") or live_by_id[ndid].get("thumbnail_path") or "").strip()
                    update_draft_storyboard(
                        ndid,
                        nsbs[i],
                        output_mp4=ep_mp4,
                        thumbnail_path=ep_thumb,
                        clear_stale_mp4=False,
                        rendered_bgm_path=str(nsbs[i].bgm_path or ""),
                    )
                    synced_any = True
        active_idx = int(state.get("news_active_series_idx") or 0)
        preferred_ndid = (
            news_dids[active_idx]
            if (0 <= active_idx < len(news_dids) and news_dids[active_idx] in live_by_id)
            else next((ndid for ndid in news_dids if ndid in live_by_id), "")
        )
        is_dojo_draft = (
            (preferred_ndid in live_by_id and str(live_by_id[preferred_ndid].get("source_type") or "").strip().lower() == "dojo_news")
            or (_is_dojo_news_mode() and nsb is not None and str(getattr(nsb, "theme", "") or "").lower() != "news")
        )
        eff_editor_mode = "shorts" if is_dojo_draft else "news"
        if preferred_ndid:
            if synced_any:
                _render_draft_queue()
                _render_news_draft_queue()
            launch_shorts_editor_window(draft_id=preferred_ndid, page=page, editor_mode=eff_editor_mode)
            return
        if nsb is not None or nsbs:
            launch_shorts_editor_window(
                storyboard=nsb,
                series_storyboards=nsbs or None,
                page=page,
                editor_mode=eff_editor_mode,
            )
            return
        if _is_dojo_news_mode():
            dojo_pending = [
                d
                for d in live_queue
                if d.get("status") in ("pending_approval", "scheduled", "failed", "partial_failed")
                and str(d.get("source_type") or "").strip().lower() == "dojo_news"
            ]
            if dojo_pending:
                launch_shorts_editor_window(
                    draft_id=str(dojo_pending[0].get("draft_id") or ""),
                    page=page,
                    editor_mode="shorts",
                )
                return
            blank_dojo_sb = ShortsStoryboard(
                mode="semi",
                theme="kids",
                voice_style=str(news_voice_dd.value or "female_bright"),
                series_name=(news_series_field.value or "").strip() or "라이온 성장 뉴스",
                title="새 라이온 성장 뉴스 #Shorts",
                hook_text="라이온 성장 뉴스 핵심 훅",
                thumbnail_title="라이온 성장 *핵심 소식*",
                ending_cta="양양 아이들의 성장을 함께 응원합니다",
                hashtags=["양양라이온합기도", "양양군", "아이성장"],
                scenes=[],
            )
            launch_shorts_editor_window(
                storyboard=blank_dojo_sb,
                page=page,
                editor_mode="shorts",
            )
            return
        news_pending = [
            d
            for d in live_queue
            if d.get("status") in ("pending_approval", "scheduled", "failed", "partial_failed")
            and str(d.get("source_type") or "").strip().lower() == "news"
        ]
        if news_pending:
            launch_shorts_editor_window(
                draft_id=str(news_pending[0].get("draft_id") or ""),
                page=page,
                editor_mode="news",
            )
            return
        launch_shorts_editor_window(page=page, editor_mode="news")

    def _on_news_copy_meta(_e=None) -> None:
        nsb = _sync_news_fields_to_sb()
        if nsb is None:
            _notify("복사할 뉴스 기획서가 없습니다.", ft.Colors.ORANGE_700)
            return
        tags_str = " ".join(f"#{t}" for t in nsb.hashtags)
        clip_txt = f"{nsb.title}\n\n{nsb.description}\n\n{tags_str}".strip()
        try:
            page.set_clipboard(clip_txt)
        except Exception:
            try:
                import pyperclip

                pyperclip.copy(clip_txt)
            except Exception:
                pass
        _notify("뉴스 제목 · 설명 · 해시태그를 클립보드에 복사했습니다!")

    btn_build_plan.on_click = lambda _: _run_generate_plan(auto_render=False)
    btn_storyline_plan.on_click = _run_storyline_plan
    btn_news_single_plan.on_click = _run_news_single_plan
    btn_news_render.on_click = _run_news_render
    btn_news_open_editor.on_click = _on_news_open_editor
    btn_news_play.on_click = lambda _: _open_path_or_notify(str(state.get("news_output_mp4") or ""), "뉴스 영상")
    btn_news_thumb.on_click = lambda _: _open_path_or_notify(str(state.get("news_thumb_jpg") or ""), "뉴스 썸네일")
    btn_news_open_folder.on_click = lambda _: (
        _open_containing_folder(str(state.get("news_output_mp4") or ""))
        if os.path.isfile(str(state.get("news_output_mp4") or ""))
        else _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더")
    )
    btn_news_copy_meta.on_click = _on_news_copy_meta
    btn_full_auto.on_click = lambda _: _run_generate_plan(auto_render=True)
    btn_render_semi.on_click = _on_render_semi_click

    # --- News Dedicated YouTube Channel Connect & Manual Upload (Strictly Isolated from Dojang) ---
    news_yt_privacy_dd = ft.Dropdown(
        label="뉴스 공개 설정",
        value="unlisted",
        width=155,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("unlisted", "🔗 일부 공개 (추천)"),
            ft.dropdown.Option("private", "🔒 비공개"),
            ft.dropdown.Option("public", "🌐 전체 공개"),
        ],
    )

    def _connect_news_youtube_with_secret(secret_path: str) -> None:
        if not secret_path or not os.path.isfile(secret_path):
            _notify("client_secret.json 파일을 찾을 수 없습니다.", ft.Colors.ORANGE_700)
            return
        if _guard_busy():
            return
        _set_busy(True, "뉴스 전용 유튜브 구글 로그인 창 여는 중... 뉴스 채널 계정으로 로그인하세요.")

        def _bg() -> None:
            try:
                info = connect_youtube_account(secret_path, account="news")
                _refresh_sns_status_badges()
                _notify(
                    f"📺 뉴스 전용 유튜브 연결 완료! ({info.get('channel_title') or '뉴스 채널'})",
                    ft.Colors.GREEN_700,
                )
            except Exception as ex:
                _notify(f"뉴스 유튜브 연결 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    def _on_connect_news_yt_click(_e=None) -> None:
        existing_secret = str(
            get_youtube_config(account="news").get("client_secret_path")
            or get_youtube_config(account="dojang").get("client_secret_path")
            or ""
        ).strip()
        if existing_secret and os.path.isfile(existing_secret):
            _connect_news_youtube_with_secret(existing_secret)
            return
        _pick_files(
            lambda paths: _connect_news_youtube_with_secret(paths[0]) if paths else None,
            prompt="뉴스 전용 유튜브 연결용 client_secret.json 선택",
            allowed_extensions=["json"],
            allow_multiple=False,
        )

    def _on_disconnect_news_yt_click(_e=None) -> None:
        clear_platform_credentials("youtube_news")
        _refresh_sns_status_badges()
        _notify("뉴스 전용 유튜브 연결을 해제했습니다.", ft.Colors.BLUE_GREY_700)

    def _on_upload_news_youtube(_e=None) -> None:
        mp4_p = str(state.get("news_output_mp4") or "").strip()
        if not mp4_p or not os.path.isfile(mp4_p):
            _notify("먼저 뉴스 영상을 렌더링해주세요.", ft.Colors.ORANGE_700)
            return
        nsb = _sync_news_fields_to_sb()
        cur_ndid = _current_news_draft_id()
        live_entry = (
            next((d for d in load_draft_queue() if d.get("draft_id") == cur_ndid), None)
            if cur_ndid
            else None
        )
        is_dojo_upload = (
            (live_entry is not None and str(live_entry.get("source_type") or "").strip().lower() == "dojo_news")
            or (_is_dojo_news_mode() and (nsb is None or str(getattr(nsb, "theme", "") or "").lower() != "news"))
        )
        target_plat = "youtube" if is_dojo_upload else "youtube_news"
        target_src = "dojo_news" if is_dojo_upload else "news"
        target_lbl = "도장 유튜브(라이온체육관)" if is_dojo_upload else "뉴스 전용 유튜브"
        if is_dojo_upload and not state.get("yt_connected"):
            _notify("먼저 [설정 · 계정]에서 도장 유튜브 채널을 연결해주세요.", ft.Colors.ORANGE_700)
            return
        if (not is_dojo_upload) and not state.get("news_yt_connected"):
            _notify("먼저 [🔗 뉴스 전용 유튜브 연결]로 별도 채널을 연결해주세요.", ft.Colors.ORANGE_700)
            return
        if _guard_busy():
            return
        if live_entry is not None:
            live_st = str(live_entry.get("status") or "")
            if live_st == "published":
                _notify(f"이미 {target_lbl}에 업로드 완료된 회차입니다.", ft.Colors.ORANGE_700)
                return
            if live_st == "publishing":
                _notify("이미 업로드가 진행 중인 뉴스 회차입니다.", ft.Colors.ORANGE_700)
                return
        title_txt = (nsb.title if nsb else os.path.splitext(os.path.basename(mp4_p))[0]) or ("라이온 성장 뉴스 #Shorts" if is_dojo_upload else "합기도 뉴스 #Shorts")
        desc_txt = nsb.description if nsb else ""
        tags_list = list(nsb.hashtags) if nsb else (["양양라이온합기도", "아이성장", "Shorts"] if is_dojo_upload else ["합기도", "뉴스", "Shorts"])
        thumb_p = str(state.get("news_thumb_jpg") or "")
        priv_val = str(news_yt_privacy_dd.value or "unlisted")
        use_draft_id = cur_ndid if live_entry is not None else ""
        news_progress_bar.visible = True
        news_progress_bar.value = None
        news_status_text.value = f"🚀 {target_lbl} 채널에 업로드 중..."
        news_status_text.color = ft.Colors.TEAL_800 if is_dojo_upload else ft.Colors.RED_800
        _set_busy(True, f"{target_lbl} 업로드 중...")

        def _bg() -> None:
            try:
                if use_draft_id:
                    if nsb is not None:
                        update_draft_storyboard(
                            use_draft_id,
                            nsb,
                            output_mp4=mp4_p,
                            thumbnail_path=thumb_p,
                            clear_stale_mp4=False,
                            rendered_bgm_path=str(nsb.bgm_path or ""),
                        )
                    pub_res = approve_and_publish_draft(
                        use_draft_id,
                        platforms=[target_plat],
                        youtube_privacy=priv_val,
                    )
                else:
                    pub_res = publish_video_to_platforms(
                        video_path=mp4_p,
                        platforms=[target_plat],
                        title=title_txt,
                        description=desc_txt,
                        hashtags=tags_list,
                        thumbnail_path=thumb_p,
                        youtube_privacy=priv_val,
                        source_type=target_src,
                    )
                yt_res = (pub_res.get("results") or {}).get(target_plat) or {}
                url = str(yt_res.get("url") or "")
                if pub_res.get("succeeded"):
                    news_status_text.value = f"✅ {target_lbl} 게시 완료! {url}"
                    news_status_text.color = ft.Colors.GREEN_800
                    _notify(f"📺 {target_lbl} 업로드 완료!", ft.Colors.GREEN_700)
                else:
                    err_line = " / ".join(pub_res.get("failure_msgs") or ["업로드 실패"])
                    news_status_text.value = f"❌ {target_lbl} 업로드 실패: {err_line}"
                    news_status_text.color = ft.Colors.RED_700
                    _notify(f"{target_lbl} 업로드 실패: {err_line}", ft.Colors.RED_700)
                _render_upload_history()
                _render_draft_queue()
                _render_news_draft_queue()
                dlg_title = f"[라이온 성장 뉴스] {title_txt}" if is_dojo_upload else f"[뉴스 채널] {title_txt}"
                show_upload_result_dialog(page, dlg_title, pub_res=pub_res)
            except Exception as ex:
                news_status_text.value = f"❌ {target_lbl} 업로드 오류: {ex}"
                news_status_text.color = ft.Colors.RED_700
                _notify(f"{target_lbl} 업로드 오류: {ex}", ft.Colors.RED_700)
                dlg_title = f"[라이온 성장 뉴스] {title_txt}" if is_dojo_upload else f"[뉴스 채널] {title_txt}"
                show_upload_result_dialog(page, dlg_title, error_msg=str(ex))
            finally:
                news_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    btn_news_upload_yt = ft.ElevatedButton(
        text="🚀 뉴스 전용 유튜브에 올리기",
        icon=ft.Icons.CLOUD_UPLOAD,
        bgcolor=ft.Colors.RED_700,
        color=ft.Colors.WHITE,
        disabled=True,
        on_click=_on_upload_news_youtube,
    )
    btn_news_upload_yt_ref["btn"] = btn_news_upload_yt

    # --- Meta Account Connect Dialog ---
    def _open_meta_connect_dialog(_e=None) -> None:
        saved_meta = get_meta_config()
        saved_app_id = str(saved_meta.get("app_id") or "").strip()
        saved_app_secret = str(saved_meta.get("app_secret") or "").strip()
        explorer_url = (
            f"https://developers.facebook.com/tools/explorer/?app_id={saved_app_id}"
            if saved_app_id
            else "https://developers.facebook.com/tools/explorer/"
        )

        tok_field = ft.TextField(
            label="2단계: 새 Meta 액세스 토큰 붙여넣기 (User Access Token)",
            password=True,
            can_reveal_password=True,
            text_size=12,
        )
        app_id_field = ft.TextField(
            label="앱 ID (자동 입력 · 장기/영구 토큰 변환)",
            value=saved_app_id,
            text_size=12,
            expand=True,
        )
        app_sec_field = ft.TextField(
            label="앱 시크릿 (자동 입력)",
            value=saved_app_secret,
            password=True,
            can_reveal_password=True,
            text_size=12,
            expand=True,
        )
        guide_box = ft.Container(
            padding=10,
            border_radius=8,
            bgcolor=ft.Colors.INDIGO_50,
            border=ft.border.all(1, ft.Colors.INDIGO_100),
            content=ft.Column(
                spacing=4,
                tight=True,
                controls=[
                    ft.Text("1) 아래 [🌐 1단계] 버튼 클릭 → 우측 [Generate Access Token] 눌러 페이스북 로그인", size=11, color=ft.Colors.INDIGO_900),
                    ft.Text("2) 생성된 토큰을 복사해서 아래 첫 번째 칸에 붙여넣기 (앱 ID·시크릿은 이미 입력됨)", size=11, color=ft.Colors.INDIGO_900),
                    ft.Text("3) [연동 저장] 클릭하면 영구 페이지 토큰으로 자동 변환되어 저장됩니다.", size=11, color=ft.Colors.INDIGO_900),
                    ft.Text("※ 인스타·페북 댓글 자동 좋아요까지 쓰려면 Graph API Explorer 권한에서 instagram_manage_engagement, pages_manage_engagement 2개를 추가 체크한 뒤 토큰을 발급해 주세요.", size=11, color=ft.Colors.DEEP_ORANGE_800),
                ],
            ),
        )
        btn_open_explorer = ft.OutlinedButton(
            text="🌐 1단계: Meta 토큰 발급 페이지 열기",
            icon=ft.Icons.OPEN_IN_NEW,
            on_click=lambda _: webbrowser.open(explorer_url),
        )
        dlg_status = ft.Text(
            "페이스북 페이지와 연결된 인스타 프로페셔널 계정을 자동으로 찾아 저장합니다.",
            size=11,
            color=ft.Colors.BLUE_GREY_600,
        )

        def _connect_now(_ev) -> None:
            raw_tok = (tok_field.value or "").strip()
            if not raw_tok:
                _notify("Meta 액세스 토큰을 입력해주세요.", ft.Colors.ORANGE_700)
                return
            dlg_status.value = "연결 확인 중..."
            _safe_update()

            def _bg() -> None:
                try:
                    info = connect_meta_account(
                        user_access_token=raw_tok,
                        app_id=(app_id_field.value or "").strip(),
                        app_secret=(app_sec_field.value or "").strip(),
                    )
                    _close_dialog(dlg)
                    _refresh_sns_status_badges()
                    if info.get("ig_user_id"):
                        cb_pub_ig.value = True
                    if info.get("page_id"):
                        cb_pub_fb.value = True
                    _render_draft_queue()
                    _notify(f"Meta 연동 완료! (페북: {info.get('page_name')})", ft.Colors.GREEN_700)
                except Exception as ex:
                    dlg_status.value = f"❌ 연동 실패: {ex}"
                    _safe_update()

            threading.Thread(target=_bg, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("📸 인스타 · 페이스북 계정 연동", weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=580,
                content=ft.Column(
                    tight=True,
                    spacing=10,
                    controls=[
                        guide_box,
                        btn_open_explorer,
                        tok_field,
                        ft.Row([app_id_field, app_sec_field], spacing=8),
                        dlg_status,
                    ],
                ),
            ),
            actions=[
                ft.TextButton("닫기", on_click=lambda _: _close_dialog(dlg)),
                ft.ElevatedButton("연동 저장", bgcolor=ft.Colors.INDIGO_700, color=ft.Colors.WHITE, on_click=_connect_now),
            ],
        )
        _open_dialog(dlg)

    # --- Queue, Direct Upload, Scheduler & History Controls (Sub-tab 0 & Sub-tab 4) ---
    cb_pub_yt = ft.Checkbox(label="🎬 유튜브 숏츠", value=True)
    cb_pub_ig = ft.Checkbox(label="📸 인스타 릴스", value=True)
    cb_pub_fb = ft.Checkbox(label="📘 페이스북 릴스", value=True)

    def _on_auto_route_change(_e=None) -> None:
        val = bool(auto_route_sw.value)
        try:
            update_sns_automation_settings({"auto_route_by_source": val})
        except Exception:
            pass
        _refresh_queue_pacing_summary()
        _notify(
            "🔀 채널 자동 배정: ON (자동 블로그→유튜브 전용 / 현장·숏츠 영상→유튜브·인스타·페북)"
            if val
            else "🔀 채널 자동 배정: OFF (직접 체크한 채널로 업로드)",
            ft.Colors.INDIGO_700,
        )

    auto_route_sw = ft.Switch(
        label="🔀 채널 자동 배정 (자동 블로그→유튜브 전용 · 현장/숏츠 영상→유튜브·인스타·페북)",
        value=_saved_auto_route,
        on_change=_on_auto_route_change,
    )

    # --- Corner reaction GIF stickers (0-won: user custom folder priority + built-in 6) ---
    _stock_cfg = get_stock_media_settings()

    def _on_stock_toggle(_e=None) -> None:
        try:
            save_stock_media_settings(
                stickers_enabled=bool(sw_stock_stickers.value),
                stock_videos_enabled=False,
            )
        except Exception:
            pass
        _notify(
            f"✨ 리액션 GIF 스티커 {'ON' if sw_stock_stickers.value else 'OFF'} (다음 블로그 쇼츠 기획부터 적용)",
            ft.Colors.INDIGO_700,
        )

    sw_stock_stickers = ft.Switch(
        label="화면 구석 리액션 GIF 스티커 자동 얹기 (내 스티커 폴더 우선 · 없으면 내장 6종)",
        value=bool(_stock_cfg.get("stickers_enabled", True)),
        on_change=_on_stock_toggle,
    )

    yt_privacy_dropdown = ft.Dropdown(
        label="유튜브 공개 설정",
        value="public",
        width=210,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("public", "전체공개 (바로 게시)"),
            ft.dropdown.Option("unlisted", "일부공개 (검수 추천)"),
            ft.dropdown.Option("private", "비공개 (나만 보기)"),
        ],
    )
    upload_progress_bar = ft.ProgressBar(value=None, visible=False, color=ft.Colors.BLUE_700)
    upload_result_text = ft.Text("", size=12, color=ft.Colors.BLUE_GREY_700, weight=ft.FontWeight.W_600, selectable=True)
    upload_history_col = ft.Column([], spacing=6, scroll=ft.ScrollMode.AUTO, height=220)
    _HIST_PLATFORM_LABELS = {
        "youtube": "🎬 도장 유튜브",
        "youtube_news": "📺 뉴스 유튜브",
        "instagram": "📸 인스타 릴스",
        "facebook": "📘 페이스북",
    }

    def _render_upload_history() -> None:
        raw_history_items = load_upload_history(limit=20)
        news_unlocked = bool(state.get("news_unlocked"))
        history_items = [
            rec
            for rec in raw_history_items
            if news_unlocked
            or (
                str(rec.get("source_type") or "").strip().lower() != "news"
                and set(str(p).strip().lower() for p in (rec.get("platforms") or rec.get("succeeded") or [])) != {"youtube_news"}
            )
        ][:15]
        if not history_items:
            upload_history_col.controls = [
                ft.Text(
                    "아직 업로드된 SNS 영상 기록이 없습니다. 업로드하면 여기에 플랫폼별 바로가기 링크가 저장됩니다.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_500,
                )
            ]
            _safe_update()
            return

        cards: List[ft.Control] = []
        for rec in history_items:
            rec_title = str(rec.get("title") or rec.get("video_name") or "라이온 숏츠").strip()
            rec_time = str(rec.get("uploaded_at") or "").strip()
            rec_succ = [str(p).strip().lower() for p in (rec.get("succeeded") or []) if str(p).strip()]
            rec_fail = [str(p).strip().lower() for p in (rec.get("failed") or []) if str(p).strip()]
            rec_res = rec.get("results") if isinstance(rec.get("results"), dict) else {}

            if rec_succ and not rec_fail:
                badge_txt = f"✅ {len(rec_succ)}곳 게시 완료"
                card_bg = ft.Colors.GREEN_50
                badge_col = ft.Colors.GREEN_800
            elif rec_succ and rec_fail:
                badge_txt = f"⚠️ {len(rec_succ)}곳 성공 · {len(rec_fail)}곳 실패"
                card_bg = ft.Colors.AMBER_50
                badge_col = ft.Colors.ORANGE_800
            else:
                badge_txt = "❌ 업로드 실패"
                card_bg = ft.Colors.RED_50
                badge_col = ft.Colors.RED_700

            action_controls: List[ft.Control] = []
            seen_plats: List[str] = []
            for p in ("youtube", "youtube_news", "instagram", "facebook"):
                if p in rec_succ or p in rec_fail or p in rec_res:
                    seen_plats.append(p)
            for k in rec_res.keys():
                kl = str(k).strip().lower()
                if kl and kl not in seen_plats:
                    seen_plats.append(kl)

            for plat in seen_plats:
                p_lbl = _HIST_PLATFORM_LABELS.get(plat, plat)
                p_info = rec_res.get(plat) if isinstance(rec_res.get(plat), dict) else {}
                p_url = str(p_info.get("url") or "").strip()
                p_err = str(p_info.get("error") or "").strip()
                if plat in rec_succ and p_url:
                    action_controls.append(
                        ft.OutlinedButton(
                            text=f"🔗 {p_lbl} 바로 보기",
                            height=30,
                            on_click=lambda _, u=p_url: webbrowser.open(u),
                        )
                    )
                elif plat in rec_succ:
                    action_controls.append(
                        ft.Text(f"✅ {p_lbl} 완료", size=11, color=ft.Colors.GREEN_800, weight=ft.FontWeight.BOLD)
                    )
                else:
                    err_short = p_err[:50] if p_err else "실패"
                    action_controls.append(
                        ft.Text(f"❌ {p_lbl} 실패: {err_short}", size=11, color=ft.Colors.RED_700)
                    )

            cards.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=card_bg,
                    border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                    content=ft.Column(
                        spacing=4,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Text(rec_title, size=12, weight=ft.FontWeight.BOLD, expand=True),
                                    ft.Text(f"{badge_txt} · {rec_time}", size=11, color=badge_col, weight=ft.FontWeight.W_600),
                                ],
                            ),
                            ft.Row(spacing=6, wrap=True, controls=action_controls),
                        ],
                    ),
                )
            )
        upload_history_col.controls = cards
        _safe_update()

    def _on_direct_upload(_e) -> None:
        if _guard_busy():
            return
        mp4 = str(state.get("last_output_mp4") or "")
        if not mp4 or not os.path.isfile(mp4):
            warn_msg = "⚠️ 선택된 MP4가 없습니다. [📂 완성된 MP4 직접 불러오기]로 고르거나 위 대기함의 [🚀 지금 업로드]를 눌러주세요."
            upload_result_text.value = warn_msg
            upload_result_text.color = ft.Colors.ORANGE_800
            _notify("먼저 MP4 파일을 불러오거나 숏츠/릴스를 만들어 주세요.", ft.Colors.ORANGE_700)
            _safe_update()
            return
        targets: List[str] = []
        if cb_pub_yt.value:
            targets.append("youtube")
        if cb_pub_ig.value:
            targets.append("instagram")
        if cb_pub_fb.value:
            targets.append("facebook")
        if not targets:
            _notify("업로드할 SNS를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
            return

        sb = _sync_editor_back_to_storyboard()
        override_title = (upload_title_field.value or "").strip()
        title_txt = override_title or (sb.title if sb and sb.title else "라이온 합기도 숏츠 #Shorts")
        desc_txt = sb.description if sb else ""
        tags_list = sb.hashtags if sb else ["합기도", "숏츠"]
        thumb = str(state.get("last_thumb_jpg") or "")

        btn_direct_upload.text = "⏳ 업로드 중..."
        btn_direct_upload.disabled = True
        upload_progress_bar.visible = True
        upload_progress_bar.value = None
        upload_result_text.value = "🚀 SNS 업로드 시작 중... (완료 팝업이 뜰 때까지 기다려주세요)"
        upload_result_text.color = ft.Colors.BLUE_700
        _set_busy(True, "선택한 SNS에 영상 업로드 중...")

        def _on_up_progress(step: int, total: int, msg: str) -> None:
            upload_progress_bar.value = (step / float(max(1, total))) if step > 0 else None
            upload_result_text.value = msg
            upload_result_text.color = ft.Colors.BLUE_700
            _safe_update()

        def _bg() -> None:
            try:
                res = publish_video_to_platforms(
                    video_path=mp4,
                    platforms=targets,
                    title=title_txt,
                    description=desc_txt,
                    hashtags=tags_list,
                    thumbnail_path=thumb,
                    youtube_privacy=str(yt_privacy_dropdown.value or "unlisted"),
                    on_progress=_on_up_progress,
                    bgm_path=(sb.bgm_path if sb else ""),
                    thumb_offset_ms=(int(getattr(sb, "thumbnail_offset_ms", 0) or 0) if sb else 0),
                )
                msgs = list(res.get("success_msgs") or []) + list(res.get("failure_msgs") or [])
                is_all_ok = bool(res.get("succeeded")) and not bool(res.get("failed"))
                if is_all_ok:
                    try:
                        from modules.sns.storage_cleanup import (
                            archive_athlete_shorts_video,
                            extract_athlete_name_for_archive,
                        )

                        ath_name = extract_athlete_name_for_archive(
                            title=title_txt or (sb.title if sb else ""),
                            series_name=(sb.series_name if sb else ""),
                            theme=(str(getattr(sb, "theme", "") or "") if sb else ""),
                        )
                        if ath_name and mp4 and os.path.isfile(mp4):
                            archive_athlete_shorts_video(
                                mp4,
                                ath_name,
                                storyboard=sb,
                                title=title_txt,
                                move=True,
                            )
                    except Exception:
                        pass
                    try:
                        removed = remove_managed_output_artifacts(mp4_path=mp4, thumb_path=thumb)
                        if removed > 0:
                            state["last_output_mp4"] = ""
                            state["last_thumb_jpg"] = ""
                            selected_mp4_text.value = "✅ 업로드 완료 (임시 완성 영상 자동 정리됨)"
                            selected_mp4_text.color = ft.Colors.GREEN_700
                            btn_play_result.disabled = True
                            btn_view_thumb.disabled = True
                    except Exception:
                        pass
                upload_result_text.value = " | ".join(msgs)
                upload_result_text.color = (
                    ft.Colors.GREEN_800
                    if is_all_ok
                    else (ft.Colors.ORANGE_800 if res.get("succeeded") else ft.Colors.RED_700)
                )
                _render_upload_history()
                _notify("업로드 결과: " + " / ".join(msgs), ft.Colors.GREEN_700 if not res.get("failed") else ft.Colors.ORANGE_800)
                show_upload_result_dialog(page, title_txt, pub_res=res)
            except Exception as ex:
                upload_result_text.value = f"❌ 업로드 실패: {ex}"
                upload_result_text.color = ft.Colors.RED_700
                _notify(f"업로드 오류: {ex}", ft.Colors.RED_700)
                show_upload_result_dialog(page, title_txt, error_msg=str(ex))
            finally:
                btn_direct_upload.text = "🚀 선택한 SNS에 바로 업로드"
                btn_direct_upload.disabled = False
                upload_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    btn_direct_upload = ft.ElevatedButton(
        text="🚀 선택한 SNS에 바로 업로드",
        icon=ft.Icons.CLOUD_UPLOAD,
        bgcolor=ft.Colors.BLUE_700,
        color=ft.Colors.WHITE,
        on_click=_on_direct_upload,
    )

    band_cfg_now = get_band_digest_settings()

    def _on_band_digest_cfg_change(_e=None) -> None:
        try:
            chosen_h = int(band_hour_dd.value or 22)
        except (TypeError, ValueError):
            chosen_h = 22
        saved_cfg = save_band_digest_settings(chosen_h, bool(band_auto_sw.value))
        h_lbl = f"오후 {saved_cfg['hour'] - 12}시" if saved_cfg["hour"] < 21 else f"밤 {saved_cfg['hour'] - 12}시"
        if saved_cfg["enabled"]:
            _notify(f"매일 밴드 사진 숏츠 자동 생성 시각: {h_lbl}({saved_cfg['hour']:02d}:00) 저장 완료", ft.Colors.TEAL_700)
        else:
            _notify("매일 밴드 사진 숏츠 자동 생성을 잠시 껐습니다.", ft.Colors.BLUE_GREY_700)

    band_auto_sw = ft.Switch(
        label="🌙 매일 밴드 현장 사진 숏츠 자동 생성",
        value=bool(band_cfg_now.get("enabled", True)),
        on_change=_on_band_digest_cfg_change,
    )
    band_hour_dd = ft.Dropdown(
        label="밴드 자동 생성 시각",
        width=185,
        dense=True,
        text_size=12,
        value=str(band_cfg_now.get("hour", 22)),
        options=[
            ft.dropdown.Option(
                str(h),
                f"{'오후' if h < 21 else '밤'} {h - 12}시 ({h:02d}:00)",
            )
            for h in range(18, 24)
        ],
        on_change=_on_band_digest_cfg_change,
    )
    band_dur_now = get_band_shorts_target_duration()

    def _on_band_dur_cfg_change(_e=None) -> None:
        try:
            chosen_sec = int(band_dur_dd.value or 40)
        except (TypeError, ValueError):
            chosen_sec = 40
        saved_sec = save_band_shorts_target_duration(chosen_sec)
        _notify(f"🌙 밴드 자동 숏츠 길이: {saved_sec}초 내외로 저장 완료", ft.Colors.TEAL_700)

    band_dur_dd = ft.Dropdown(
        label="밴드 자동 숏츠 길이",
        width=210,
        dense=True,
        text_size=12,
        value=_snap_auto_dur_option(band_dur_now),
        options=[
            ft.dropdown.Option("25", "🔥 25초 (20~28초 · 추천)"),
            ft.dropdown.Option("30", "⚡ 30초 (초압축)"),
            ft.dropdown.Option("40", "🎯 40초 (표준)"),
            ft.dropdown.Option("55", "📺 55초 (설명형)"),
        ],
        on_change=_on_band_dur_cfg_change,
    )
    auto_dur_now = get_auto_shorts_target_duration()

    auto_dur_dd = ft.Dropdown(
        label="블로그 자동 숏츠 길이",
        width=210,
        dense=True,
        text_size=12,
        value=_snap_auto_dur_option(auto_dur_now),
        options=[
            ft.dropdown.Option("25", "🔥 25초 (20~28초 · 추천)"),
            ft.dropdown.Option("30", "⚡ 30초 (초압축)"),
            ft.dropdown.Option("40", "🎯 40초 (표준)"),
            ft.dropdown.Option("55", "📺 55초 (설명형)"),
        ],
        on_change=_on_blog_auto_dur_change,
    )
    _blog_auto_dur_sync_targets.append(auto_dur_dd)

    auto_blog_parts_dd = ft.Dropdown(
        label="블로그 숏츠 편수",
        width=195,
        dense=True,
        text_size=12,
        value=str(get_blog_shorts_max_parts()),
        options=[
            ft.dropdown.Option("1", "⚡ 1편 완결 (추천)"),
            ft.dropdown.Option("2", "📚 2부작 (1·2부 분할)"),
        ],
        on_change=_on_blog_max_parts_change,
    )
    _blog_max_parts_sync_targets.append(auto_blog_parts_dd)

    auto_speech_rate_dd = ft.Dropdown(
        label="성우 말속도 (기본 1.3배)",
        width=195,
        dense=True,
        text_size=12,
        value=_init_speech_rate_key,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in SPEECH_RATE_OPTIONS],
        on_change=_on_speech_rate_change,
    )
    _speech_rate_sync_targets.append(auto_speech_rate_dd)

    pub_sched_cfg = get_auto_publish_settings()
    queue_pacing_summary_txt = ft.Text("", size=12, color=ft.Colors.BLUE_GREY_700)

    def _refresh_queue_pacing_summary() -> None:
        cfg = get_auto_publish_settings()
        on_lbl = "ON" if cfg.get("enabled", True) else "일시중지"
        cap_lbl = "행사 모드(최대 5편/일)" if cfg.get("event_mode") else f"하루 최대 {cfg.get('daily_limit', 3)}편"
        route_lbl = "채널 자동 분리 ON" if bool(auto_route_sw.value) else "수동 채널 선택"
        delays = cfg.get("platform_delays") if isinstance(cfg.get("platform_delays"), dict) else DEFAULT_PLATFORM_DELAYS
        delay_parts = [
            f"도장YT {int(delays.get('youtube', 150))}분",
            f"인스타 {int(delays.get('instagram', 120))}분",
            f"페북 {int(delays.get('facebook', 120))}분",
        ]
        if state.get("news_unlocked"):
            delay_parts.insert(1, f"스포츠팩트TV {int(delays.get('youtube_news', 120))}분")
        queue_pacing_summary_txt.value = (
            f"🗓️ 자동 발행 {on_lbl} · {cap_lbl} · 🔀 {route_lbl} · ⏱️ 딜레이({' / '.join(delay_parts)})"
        )
        _safe_update()

    def _selected_step4_platforms() -> List[str]:
        plats: List[str] = []
        if cb_pub_yt.value:
            plats.append("youtube")
        if cb_pub_ig.value:
            plats.append("instagram")
        if cb_pub_fb.value:
            plats.append("facebook")
        return plats

    def _on_auto_pub_cfg_change(_e=None) -> None:
        prev_cfg = get_auto_publish_settings()
        try:
            cap_val = int(daily_cap_dd.value or 3)
        except (TypeError, ValueError):
            cap_val = 3
        new_event = bool(event_mode_sw.value)
        pacing_changed = (cap_val != int(prev_cfg.get("daily_limit", 3))) or (
            new_event != bool(prev_cfg.get("event_mode", False))
        )
        saved = save_auto_publish_settings(
            enabled=bool(auto_pub_sw.value),
            daily_limit=cap_val,
            event_mode=new_event,
        )
        resched = reschedule_all_scheduled_drafts() if pacing_changed else []
        _refresh_queue_pacing_summary()
        _render_draft_queue()
        _render_news_draft_queue()
        mode_lbl = "🎉 행사 모드(최대 5편/일)" if saved["event_mode"] else f"일반(하루 최대 {saved['daily_limit']}편)"
        extra = f" · 기존 예약 {len(resched)}건 시간 재계산 완료" if resched else ""
        _notify(
            f"자동 순서 발행: {'켜짐' if saved['enabled'] else '일시중지'} · {mode_lbl}{extra}",
            ft.Colors.INDIGO_700,
        )

    auto_pub_sw = ft.Switch(
        label="🗓️ 자동 순서 발행 ON",
        value=bool(pub_sched_cfg.get("enabled", True)),
        on_change=_on_auto_pub_cfg_change,
    )
    daily_cap_dd = ft.Dropdown(
        label="하루 최대",
        width=125,
        dense=True,
        text_size=12,
        value=str(pub_sched_cfg.get("daily_limit", 3)) if str(pub_sched_cfg.get("daily_limit", 3)) in ("2", "3", "4", "5") else "3",
        options=[
            ft.dropdown.Option("2", "2편/일"),
            ft.dropdown.Option("3", "3편/일 (추천)"),
            ft.dropdown.Option("4", "4편/일"),
            ft.dropdown.Option("5", "5편/일"),
        ],
        on_change=_on_auto_pub_cfg_change,
    )
    event_mode_sw = ft.Switch(
        label="🎉 행사 모드 (최대 5편)",
        value=bool(pub_sched_cfg.get("event_mode", False)),
        on_change=_on_auto_pub_cfg_change,
    )

    def _on_schedule_all_pending(_e=None) -> None:
        use_auto_route = bool(auto_route_sw.value)
        plats = None if use_auto_route else _selected_step4_platforms()
        if not use_auto_route and not plats:
            _notify("예약할 SNS를 1개 이상 체크해주세요.", ft.Colors.ORANGE_700)
            return
        res = schedule_drafts_in_order(
            draft_ids=None,
            platforms=plats,
            youtube_privacy=str(yt_privacy_dropdown.value or "public"),
            auto_route_by_source=use_auto_route,
        )
        _render_draft_queue()
        if not res:
            _notify("예약할 승인 대기 초안이 없습니다.", ft.Colors.BLUE_GREY_700)
            return
        first_slot = str(res[0].get("scheduled_publish_at") or "")[5:16].replace("T", " ")
        route_note = " · 자동 블로그→유튜브 / 현장·숏츠→유튜브·인스타·페북 자동 배정" if use_auto_route else ""
        _notify(
            f"🗓️ {len(res)}편 자동 순서 예약 완료! (첫 발행 {first_slot}{route_note})",
            ft.Colors.INDIGO_700,
        )

    btn_schedule_all = ft.ElevatedButton(
        text="🗓️ 대기 초안 전부 순서 예약",
        icon=ft.Icons.SCHEDULE_SEND,
        bgcolor=ft.Colors.INDIGO_700,
        color=ft.Colors.WHITE,
        on_click=_on_schedule_all_pending,
    )

    draft_queue_col = ft.Column([], spacing=8, scroll=ft.ScrollMode.AUTO, height=320)

    # Forward-declared subtab badge updater hook
    nav_buttons: List[ft.ElevatedButton] = []

    def _refresh_subtab_labels() -> None:
        if len(nav_buttons) < 5:
            return
        d_cnt = int(state.get("draft_badge_count") or 0)
        t_cnt = int(state.get("tip_count") or 0)
        m_cnt = int(state.get("must_see_count") or 0)
        news_unlocked = bool(state.get("news_unlocked"))
        nav_buttons[0].text = f"📥 대기함 · 예약 ({d_cnt})" if d_cnt > 0 else "📥 대기함 · 예약"
        nav_buttons[1].text = "📸 현장 릴스 · 드라이브"
        nav_buttons[2].text = "🎬 도장 AI 숏츠"
        if news_unlocked:
            nav_buttons[3].text = f"📰 뉴스 · 제보 ({t_cnt})" if t_cnt > 0 else "📰 뉴스 · 제보"
        else:
            nav_buttons[3].text = "🔒 뉴스 · 제보"
        nav_buttons[4].text = f"⚙️ 설정 · 계정 · 댓글 🔔({m_cnt})" if m_cnt > 0 else "⚙️ 설정 · 계정 · 댓글"

    def _render_draft_queue() -> None:
        status_rank = {"needs_setup": 0, "publishing": 1, "scheduled": 2, "pending_approval": 3, "partial_failed": 4, "failed": 5}
        drafts = [
            d
            for d in load_draft_queue()
            if d.get("status") in ("needs_setup", "pending_approval", "scheduled", "publishing", "partial_failed", "failed")
            and str(d.get("source_type") or "").strip().lower() != "news"
        ]
        state["draft_badge_count"] = len(drafts)
        _refresh_subtab_labels()

        drafts.sort(
            key=lambda d: (
                status_rank.get(str(d.get("status") or ""), 9),
                str(d.get("scheduled_publish_at") or "9999"),
                int(d.get("episode_number") or 0),
            )
        )
        if not drafts:
            draft_queue_col.controls = [
                ft.Text("현재 승인 대기 또는 예약 중인 숏츠·릴스 초안이 없습니다.", size=12, color=ft.Colors.BLUE_GREY_500)
            ]
            _safe_update()
            return

        plat_ko = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}
        src_ko = {
            "blog": "블로그 쇼츠",
            "dojo_news": "라이온 성장 뉴스",
            "field_reel": "현장 릴스",
            "drive_reel": "드라이브 릴스",
            "band_daily": "밴드 쇼츠",
            "studio": "스튜디오 쇼츠",
            "manual": "직접 제작",
            "news": "뉴스(별도채널)",
        }
        rows: List[ft.Control] = []
        for d in drafts[:20]:
            did = str(d.get("draft_id") or "")
            d_src = str(d.get("source_type") or "blog")
            d_src_lbl = src_ko.get(d_src, d_src)
            pref_plats = [
                str(p).strip().lower()
                for p in (d.get("preferred_platforms") or [])
                if str(p).strip().lower() in ("youtube", "instagram", "facebook")
            ]
            default_plats = [] if d_src == "news" else (pref_plats or default_platforms_for_source_type(d_src))
            default_p_lbl = (
                "·".join(plat_ko.get(p, p) for p in default_plats)
                if default_plats
                else "별도 뉴스 채널 (자동 제외)"
            )
            d_status = str(d.get("status") or "pending_approval")
            d_mp4 = str(d.get("output_mp4") or "").strip()
            ep_info = (
                f" ({d.get('episode_number')}/{d.get('total_episodes')}부)"
                if int(d.get("total_episodes") or 0) > 1
                else ""
            )
            if d_status == "needs_setup":
                st_lbl = "⚙️ 커스텀 설정 필요 (파일명에 선수·주제 정보 없음 — 편집창에서 설정 후 제작)"
                card_bg = ft.Colors.AMBER_50
            elif d_status == "scheduled":
                plat_slots = d.get("platform_scheduled_at") if isinstance(d.get("platform_scheduled_at"), dict) else {}
                done_set = {str(p).strip().lower() for p in (d.get("succeeded_platforms") or []) if str(p).strip()}
                failed_set = {str(p).strip().lower() for p in (d.get("failed_platforms") or []) if str(p).strip()}
                sched_plats = [str(p).strip().lower() for p in (d.get("scheduled_platforms") or ["youtube"]) if str(p).strip()]
                rem_sched = [p for p in sched_plats if p not in done_set and p not in failed_set]
                rem_times = {p: str(plat_slots.get(p) or d.get("scheduled_publish_at") or "")[5:16].replace("T", " ") for p in rem_sched}
                done_prefix = (
                    f"✅ {'·'.join(plat_ko.get(p, p) for p in sorted(done_set))} 완료 · "
                    if done_set
                    else ""
                )
                fail_prefix = (
                    f"⚠️ {'·'.join(plat_ko.get(p, p) for p in sorted(failed_set))} 실패 · "
                    if failed_set
                    else ""
                )
                if len(set(rem_times.values())) > 1:
                    detail_s = " · ".join(f"{plat_ko.get(p, p)} {rem_times[p]}" for p in rem_sched)
                    st_lbl = f"{done_prefix}{fail_prefix}🗓️ 예약됨: {detail_s}"
                else:
                    slot_txt = str(d.get("scheduled_publish_at") or "")[5:16].replace("T", " ")
                    p_list = "·".join(plat_ko.get(p, p) for p in (rem_sched or sched_plats))
                    st_lbl = f"{done_prefix}{fail_prefix}🗓️ 예약됨: {slot_txt} ({p_list})"
                card_bg = ft.Colors.INDIGO_50
            elif d_status == "publishing":
                st_lbl = "🚀 자동 업로드 진행 중..."
                card_bg = ft.Colors.BLUE_50
            elif d_status == "pending_approval":
                st_lbl = f"⏳ 승인대기 (기본 채널: {default_p_lbl})"
                card_bg = ft.Colors.PINK_50 if d_src in ("field_reel", "drive_reel") else ft.Colors.TEAL_50
            elif d_status == "partial_failed":
                rem_p = "·".join(plat_ko.get(str(p), str(p)) for p in (d.get("remaining_platforms") or []))
                st_lbl = f"⚠️ 일부 실패 — {rem_p or '실패 채널'} 재시도 가능"
                card_bg = ft.Colors.ORANGE_50
            else:
                st_lbl = f"❌ 재시도 필요 ({str(d.get('last_error') or '')[:30]})"
                card_bg = ft.Colors.RED_50

            rem_plats_for_row = [str(p).strip().lower() for p in (d.get("remaining_platforms") or []) if str(p).strip()]
            succ_plats_for_row = [str(p).strip().lower() for p in (d.get("succeeded_platforms") or []) if str(p).strip()]

            def _make_draft_handlers(
                target_id: str,
                target_title: str,
                partial_rem: List[str],
                row_source: str,
                row_pref_plats: List[str],
                row_succ_plats: List[str],
            ):
                row_succ_set = {str(p).strip().lower() for p in (row_succ_plats or []) if str(p).strip()}

                def _resolve_row_targets() -> List[str]:
                    if bool(auto_route_sw.value):
                        if row_source == "news":
                            _notify(
                                "뉴스 초안은 도장 채널에 자동 업로드되지 않습니다. 별도 뉴스 채널 연동 후 이용하세요.",
                                ft.Colors.ORANGE_800,
                            )
                            return []
                        if row_pref_plats:
                            return list(row_pref_plats)
                        return default_platforms_for_source_type(row_source)
                    return _selected_step4_platforms()

                def _approve(_ev) -> None:
                    if _guard_busy():
                        return
                    base_targets = list(partial_rem) if partial_rem else _resolve_row_targets()
                    targets = [p for p in base_targets if p not in row_succ_set]
                    if not targets:
                        _notify("업로드할 남은 SNS 채널이 없습니다.", ft.Colors.ORANGE_700)
                        return
                    upload_progress_bar.visible = True
                    upload_progress_bar.value = None
                    upload_result_text.value = "🚀 승인된 초안 SNS 업로드 시작 중..."
                    upload_result_text.color = ft.Colors.BLUE_700
                    _set_busy(True, "승인된 초안을 렌더링/업로드 중...")

                    def _on_draft_progress(step: int, total: int, msg: str) -> None:
                        upload_progress_bar.value = (step / float(max(1, total))) if step > 0 else None
                        upload_result_text.value = msg
                        upload_result_text.color = ft.Colors.BLUE_700
                        _safe_update()

                    def _bg() -> None:
                        try:
                            pub = approve_and_publish_draft(
                                target_id,
                                platforms=targets,
                                youtube_privacy=str(yt_privacy_dropdown.value or "unlisted"),
                                on_progress=_on_draft_progress,
                            )
                            _render_draft_queue()
                            _render_upload_history()
                            msgs = list(pub.get("success_msgs") or []) + list(pub.get("failure_msgs") or [])
                            is_all_ok = bool(pub.get("succeeded")) and not bool(pub.get("failed"))
                            upload_result_text.value = " | ".join(msgs) or "업로드 완료"
                            upload_result_text.color = (
                                ft.Colors.GREEN_800
                                if is_all_ok
                                else (ft.Colors.ORANGE_800 if pub.get("succeeded") else ft.Colors.RED_700)
                            )
                            _notify("승인 업로드 완료: " + " / ".join(msgs))
                            show_upload_result_dialog(page, target_title or "라이온 숏츠", pub_res=pub)
                        except Exception as ex:
                            _render_draft_queue()
                            upload_result_text.value = f"❌ 초안 업로드 오류: {ex}"
                            upload_result_text.color = ft.Colors.RED_700
                            _notify(f"초안 업로드 오류: {ex}", ft.Colors.RED_700)
                            show_upload_result_dialog(page, target_title or "라이온 숏츠", error_msg=str(ex))
                        finally:
                            upload_progress_bar.visible = False
                            _set_busy(False)

                    threading.Thread(target=_bg, daemon=True).start()

                def _schedule_one(_ev) -> None:
                    targets = _resolve_row_targets()
                    if not targets:
                        _notify("예약할 SNS를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
                        return
                    res = schedule_drafts_in_order(
                        draft_ids=[target_id],
                        platforms=targets,
                        youtube_privacy=str(yt_privacy_dropdown.value or "public"),
                    )
                    _render_draft_queue()
                    if res:
                        slot_s = str(res[0].get("scheduled_publish_at") or "")[5:16].replace("T", " ")
                        p_names = "·".join(plat_ko.get(p, p) for p in targets)
                        _notify(f"🗓️ 자동 순서 예약 완료 ({slot_s} · {p_names})", ft.Colors.INDIGO_700)

                def _cancel_sched(_ev) -> None:
                    if cancel_scheduled_draft(target_id):
                        _render_draft_queue()
                        _notify("⏸️ 예약을 취소하고 승인 대기 상태로 되돌렸습니다.", ft.Colors.BLUE_GREY_700)

                def _dismiss(_ev) -> None:
                    dismiss_draft(target_id)
                    _render_draft_queue()

                return _approve, _schedule_one, _cancel_sched, _dismiss

            approve_fn, sched_one_fn, cancel_sched_fn, dismiss_fn = _make_draft_handlers(
                did,
                str(d.get("title") or ""),
                rem_plats_for_row if d_status in ("partial_failed", "scheduled") else [],
                d_src,
                pref_plats,
                succ_plats_for_row,
            )
            action_btns: List[ft.Control] = []
            if d_status == "needs_setup":
                action_btns.append(
                    ft.ElevatedButton(
                        "🎨 커스텀 설정 & 영상 만들기",
                        on_click=lambda _, edit_id=did: launch_shorts_editor_window(
                            draft_id=edit_id,
                            page=page,
                            editor_mode="reel",
                        ),
                        bgcolor=ft.Colors.PINK_700,
                        color=ft.Colors.WHITE,
                        height=34,
                    )
                )
                action_btns.append(ft.TextButton("삭제", on_click=dismiss_fn))
            else:
                if d_mp4 and os.path.isfile(d_mp4):
                    action_btns.append(
                        ft.OutlinedButton(
                            "▶️ 재생",
                            on_click=lambda _, p=d_mp4: _open_path_or_notify(p, "초안 영상"),
                            height=34,
                        )
                    )
                row_editor_mode = (
                    "reel"
                    if d_src in ("field_reel", "drive_reel")
                    else ("news" if d_src == "news" else "shorts")
                )
                row_editor_lbl = (
                    "🎬 릴스 편집"
                    if row_editor_mode == "reel"
                    else ("📰 뉴스 편집" if row_editor_mode == "news" else "✏️ 숏츠 편집")
                )
                action_btns.append(
                    ft.OutlinedButton(
                        row_editor_lbl,
                        on_click=lambda _, edit_id=did, em=row_editor_mode: launch_shorts_editor_window(
                            draft_id=edit_id,
                            page=page,
                            editor_mode=em,
                        ),
                        height=34,
                    )
                )
                if d_status == "scheduled":
                    action_btns.append(ft.OutlinedButton("⏸️ 예약취소", on_click=cancel_sched_fn, height=34))
                elif d_status != "publishing":
                    action_btns.append(ft.OutlinedButton("🗓️ 순서 예약", on_click=sched_one_fn, height=34))
                if d_status != "publishing":
                    if d_status == "partial_failed":
                        action_btns.append(
                            ft.ElevatedButton(
                                "🔄 실패 채널만 재시도",
                                on_click=approve_fn,
                                bgcolor=ft.Colors.ORANGE_700,
                                color=ft.Colors.WHITE,
                                height=34,
                            )
                        )
                    else:
                        action_btns.append(
                            ft.ElevatedButton(
                                "🚀 지금 업로드",
                                on_click=approve_fn,
                                bgcolor=ft.Colors.TEAL_700,
                                color=ft.Colors.WHITE,
                                height=34,
                            )
                        )
                    action_btns.append(ft.TextButton("삭제", on_click=dismiss_fn))

            rows.append(
                ft.Container(
                    padding=10,
                    border_radius=8,
                    bgcolor=card_bg,
                    border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                    content=ft.Column(
                        spacing=6,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Column(
                                        spacing=2,
                                        expand=True,
                                        controls=[
                                            ft.Text(f"[{d_src_lbl}] {d.get('title', '')}{ep_info}", size=13, weight=ft.FontWeight.BOLD),
                                            ft.Text(f"{st_lbl} · {d.get('created_at', '')}", size=11, color=ft.Colors.BLUE_GREY_700),
                                        ],
                                    ),
                                ],
                            ),
                            ft.Row(spacing=6, wrap=True, controls=action_btns),
                        ],
                    ),
                )
            )
        draft_queue_col.controls = rows
        _safe_update()

    def _on_build_band_digest_now(_e) -> None:
        if _guard_busy():
            return
        _set_busy(True, "오늘 오후 밴드 현장 사진으로 하이라이트 숏츠 초안 만드는 중...")

        def _bg() -> None:
            try:
                draft = build_daily_band_digest_draft(force=True)
                _render_draft_queue()
                if draft:
                    _notify(f"오늘 도장 하이라이트 초안 생성 완료! ({draft.get('title', '')})", ft.Colors.TEAL_700)
                else:
                    _notify("오늘 수집된 오후 밴드 현장 사진이 아직 없습니다.", ft.Colors.ORANGE_700)
            except Exception as ex:
                _notify(f"초안 생성 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    # --- Google Drive Reel Watcher Controls (Sub-tab 1) ---
    reel_drive_cfg = get_reel_drive_settings()
    if run_bg_tasks and reel_drive_cfg.get("enabled") and reel_drive_cfg.get("folder"):
        try:
            ensure_reel_drive_folder(reel_drive_cfg["folder"])
        except Exception:
            pass
    reel_drive_path_txt = ft.Text(
        f"📂 현재 감시 폴더: {reel_drive_cfg.get('folder') or '미지정 (폴더 변경 클릭)'}",
        size=12,
        weight=ft.FontWeight.W_600,
        color=ft.Colors.PINK_900 if reel_drive_cfg.get("folder") else ft.Colors.BLUE_GREY_600,
        selectable=True,
    )

    saved_drive_plats = list(reel_drive_cfg.get("platforms") or ["youtube", "instagram", "facebook"])
    cb_drive_yt = ft.Checkbox(label="🎬 유튜브 숏츠", value="youtube" in saved_drive_plats)
    cb_drive_ig = ft.Checkbox(label="📸 인스타 릴스", value="instagram" in saved_drive_plats)
    cb_drive_fb = ft.Checkbox(label="📘 페이스북 릴스", value="facebook" in saved_drive_plats)

    def _selected_drive_platforms() -> List[str]:
        plats: List[str] = []
        if cb_drive_yt.value:
            plats.append("youtube")
        if cb_drive_ig.value:
            plats.append("instagram")
        if cb_drive_fb.value:
            plats.append("facebook")
        return plats

    def _on_reel_drive_cfg_change(e=None) -> None:
        sel_plats = _selected_drive_platforms()
        if not sel_plats:
            if e is not None and getattr(e, "control", None) is not None:
                e.control.value = True
            else:
                cb_drive_yt.value = True
            _safe_update()
            _notify("드라이브 자동 업로드 채널은 최소 1개 이상 선택해야 합니다.", ft.Colors.ORANGE_700)
            return
        saved = save_reel_drive_settings(
            enabled=bool(reel_drive_sw.value),
            auto_schedule=bool(reel_autosched_sw.value),
            auto_delete=bool(reel_autodel_sw.value),
            max_parts=max(1, min(2, int(reel_drive_parts_dd.value or "1"))),
            platforms=sel_plats,
        )
        _sync_track_policy_controls_from_disk()
        if saved.get("enabled") and saved.get("folder"):
            ensure_reel_drive_folder(saved["folder"])
        reel_drive_path_txt.value = f"📂 현재 감시 폴더: {saved.get('folder') or '미지정'}"
        _safe_update()
        p_ko = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}
        p_lbl = "·".join(p_ko.get(p, p) for p in saved.get("platforms", sel_plats))
        _notify(
            f"구글 드라이브 릴스 감시: {'켜짐' if saved['enabled'] else '꺼짐'} · "
            f"자동 업로드 {'ON' if saved.get('auto_schedule') else 'OFF(대기함 확인)'} · "
            f"채널 [{p_lbl}] · 원본 자동 삭제 {'ON' if saved['auto_delete'] else 'OFF'}",
            ft.Colors.PINK_700,
        )

    cb_drive_yt.on_change = _on_reel_drive_cfg_change
    cb_drive_ig.on_change = _on_reel_drive_cfg_change
    cb_drive_fb.on_change = _on_reel_drive_cfg_change

    def _apply_reel_drive_dir(folder_p: str) -> None:
        if not folder_p:
            return
        saved = save_reel_drive_settings(folder=folder_p, enabled=True)
        reel_drive_sw.value = True
        reel_drive_path_txt.value = f"📂 현재 감시 폴더: {saved['folder']}"
        reel_drive_path_txt.color = ft.Colors.PINK_900
        _safe_update()
        _notify(f"릴스 전용 폴더 변경 완료: {saved['folder']}", ft.Colors.PINK_700)

    def _on_scan_reel_drive_now(_e=None) -> None:
        if _guard_busy():
            return
        _set_busy(True, "구글 드라이브 릴스 전용 폴더 스캔 및 1~2부 자동 편집 중...")

        def _bg() -> None:
            try:
                res = maybe_process_reel_drive_folder(stability_sec_override=0)
                _render_draft_queue()
                if res and res.get("needs_setup_draft_ids"):
                    setup_id = str(res["needs_setup_draft_ids"][0] or "")
                    if setup_id:
                        state["seen_needs_setup_ids"].add(setup_id)
                        state["seen_auto_popup_ids"].add(setup_id)
                        mark_draft_popup_shown([setup_id])
                        _notify(
                            "⚙️ 파일명에 선수·주제 정보가 없어 커스텀 편집창을 엽니다. 선수(청/홍)·줌 설정 후 영상을 만드세요!",
                            ft.Colors.PINK_700,
                        )
                        if run_bg_tasks:
                            launch_shorts_editor_window(draft_id=setup_id, page=page, editor_mode="reel")
                elif res and res.get("parts_count"):
                    if res.get("scheduled"):
                        _notify(
                            f"📸 구글 드라이브 영상 감지 -> {res['parts_count']}부작 생성 & 유튜브·인스타·페북 시리즈 20분 간격 예약 완료!",
                            ft.Colors.PINK_700,
                        )
                    else:
                        new_ids = [str(d.get("draft_id") or "") for d in (res.get("drafts") or []) if d.get("draft_id")]
                        mark_draft_popup_shown(new_ids)
                        _notify(
                            f"📸 드라이브 영상 편집·미리보기 완료 ({res['parts_count']}부작) — 릴스 편집창에서 확인 후 예약·업로드하세요!",
                            ft.Colors.PINK_700,
                        )
                        if (
                            new_ids
                            and run_bg_tasks
                            and get_track_publish_policies().get("reel", {}).get("auto_open_editor", True)
                        ):
                            launch_shorts_editor_window(draft_id=new_ids[0], page=page, editor_mode="reel")
                else:
                    _notify("릴스 전용 폴더에 새로 처리할 동영상이 없습니다.", ft.Colors.BLUE_GREY_700)
            except Exception as ex:
                _notify(f"드라이브 릴스 스캔 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    reel_drive_sw = ft.Switch(
        label="📁 구글 드라이브 릴스 자동 감시 ON (60초마다 감지)",
        value=bool(reel_drive_cfg.get("enabled", False)),
        on_change=_on_reel_drive_cfg_change,
    )
    reel_drive_parts_dd = ft.Dropdown(
        label="드라이브 기본 편수",
        value=str(reel_drive_cfg.get("max_parts", 1)) if str(reel_drive_cfg.get("max_parts", 1)) in ("1", "2") else "1",
        width=175,
        dense=True,
        text_size=12,
        options=[
            ft.dropdown.Option("1", "🎬 1편 단편 (추천)"),
            ft.dropdown.Option("2", "🎞️ 1~2부 분할"),
        ],
        on_change=_on_reel_drive_cfg_change,
    )
    reel_autosched_sw = ft.Switch(
        label="🚀 편집 후 자동 업로드 예약 (끄면 대기함에서 직접 재생·확인 후 수동 업로드)",
        value=bool(reel_drive_cfg.get("auto_schedule", False)),
        on_change=_on_reel_drive_cfg_change,
    )
    reel_autodel_sw = ft.Switch(
        label="🗑️ 업로드 완료 시 드라이브 원본 자동 삭제",
        value=bool(reel_drive_cfg.get("auto_delete", False)),
        on_change=_on_reel_drive_cfg_change,
    )

    # --- Per-Track Approval/Auto-Schedule Policies & 4-Lane Platform Delay Controls ---
    _init_policies = get_track_publish_policies()
    _init_delays = dict(pub_sched_cfg.get("platform_delays") or DEFAULT_PLATFORM_DELAYS)
    _policy_sync_guard = {"active": False}

    _UPLOAD_MODE_OPTIONS = [
        ft.dropdown.Option("review", "👁️ 확인 후 직접 등록 (추천)"),
        ft.dropdown.Option("auto_schedule", "🤖 검수 없이 자동 예약"),
    ]
    _DELAY_OPTIONS = [
        ft.dropdown.Option("15", "15분"),
        ft.dropdown.Option("30", "30분"),
        ft.dropdown.Option("45", "45분"),
        ft.dropdown.Option("60", "60분 (1시간)"),
        ft.dropdown.Option("90", "90분 (1시간 30분)"),
        ft.dropdown.Option("120", "120분 (2시간)"),
        ft.dropdown.Option("150", "150분 (2시간 30분)"),
        ft.dropdown.Option("180", "180분 (3시간)"),
        ft.dropdown.Option("240", "240분 (4시간)"),
        ft.dropdown.Option("360", "360분 (6시간)"),
    ]
    _VALID_DELAY_KEYS = {opt.key for opt in _DELAY_OPTIONS}

    def _nearest_delay_key(val: Any, fallback: str) -> str:
        s = str(int(val or fallback))
        return s if s in _VALID_DELAY_KEYS else fallback

    shorts_mode_dd = ft.Dropdown(
        label="도장 숏츠 발행 방식",
        width=215,
        dense=True,
        text_size=12,
        value=str(_init_policies["shorts"]["upload_mode"]),
        options=list(_UPLOAD_MODE_OPTIONS),
    )
    shorts_autopopup_sw = ft.Switch(
        label="🪟 새 초안 시 숏츠 창 자동 열기",
        value=bool(_init_policies["shorts"]["auto_open_editor"]),
    )
    shorts_autosched_tab_sw = ft.Switch(
        label="🤖 블로그·밴드 숏츠 검수 없이 자동 예약 (끄면 확인 후 등록)",
        value=(_init_policies["shorts"]["upload_mode"] == "auto_schedule"),
    )
    shorts_autopopup_tab_sw = ft.Switch(
        label="🪟 새 초안 시 숏츠 창 자동 열기",
        value=bool(_init_policies["shorts"]["auto_open_editor"]),
    )

    reel_mode_dd = ft.Dropdown(
        label="현장 릴스 발행 방식",
        width=215,
        dense=True,
        text_size=12,
        value=str(_init_policies["reel"]["upload_mode"]),
        options=list(_UPLOAD_MODE_OPTIONS),
    )
    reel_autopopup_sw = ft.Switch(
        label="🪟 새 릴스 감지 시 릴스 창 자동 열기",
        value=bool(_init_policies["reel"]["auto_open_editor"]),
    )
    reel_autopopup_settings_sw = ft.Switch(
        label="🪟 새 릴스 감지 시 릴스 창 자동 열기",
        value=bool(_init_policies["reel"]["auto_open_editor"]),
    )

    news_mode_dd = ft.Dropdown(
        label="뉴스 · 제보 발행 방식",
        width=215,
        dense=True,
        text_size=12,
        value=str(_init_policies["news"]["upload_mode"]),
        options=list(_UPLOAD_MODE_OPTIONS),
    )
    news_autopopup_sw = ft.Switch(
        label="🪟 뉴스 기획 시 뉴스 창 자동 열기",
        value=bool(_init_policies["news"]["auto_open_editor"]),
    )
    news_autosched_tab_sw = ft.Switch(
        label="🤖 뉴스 기획 후 스포츠 팩트TV 자동 예약 (끄면 확인 후 등록)",
        value=(_init_policies["news"]["upload_mode"] == "auto_schedule"),
    )
    news_autopopup_tab_sw = ft.Switch(
        label="🪟 뉴스 기획 시 뉴스 창 자동 열기",
        value=bool(_init_policies["news"]["auto_open_editor"]),
    )

    def _sync_track_policy_controls_from_disk() -> None:
        if _policy_sync_guard["active"]:
            return
        _policy_sync_guard["active"] = True
        try:
            pols = get_track_publish_policies()
            shorts_mode_dd.value = pols["shorts"]["upload_mode"]
            shorts_autopopup_sw.value = bool(pols["shorts"]["auto_open_editor"])
            shorts_autosched_tab_sw.value = pols["shorts"]["upload_mode"] == "auto_schedule"
            shorts_autopopup_tab_sw.value = bool(pols["shorts"]["auto_open_editor"])

            reel_mode_dd.value = pols["reel"]["upload_mode"]
            reel_autosched_sw.value = pols["reel"]["upload_mode"] == "auto_schedule"
            reel_autopopup_sw.value = bool(pols["reel"]["auto_open_editor"])
            reel_autopopup_settings_sw.value = bool(pols["reel"]["auto_open_editor"])

            news_mode_dd.value = pols["news"]["upload_mode"]
            news_autopopup_sw.value = bool(pols["news"]["auto_open_editor"])
            news_autosched_tab_sw.value = pols["news"]["upload_mode"] == "auto_schedule"
            news_autopopup_tab_sw.value = bool(pols["news"]["auto_open_editor"])
        finally:
            _policy_sync_guard["active"] = False
        _safe_update()

    def _save_policy_and_sync(
        track: str,
        *,
        upload_mode: Optional[str] = None,
        auto_open_editor: Optional[bool] = None,
    ) -> None:
        if _policy_sync_guard["active"]:
            return
        saved = save_track_publish_policy(
            track,
            upload_mode=upload_mode,
            auto_open_editor=auto_open_editor,
        )
        _sync_track_policy_controls_from_disk()
        t_lbl = {"shorts": "도장 숏츠", "reel": "현장 릴스", "news": "뉴스 · 제보"}.get(track, track)
        m_lbl = "검수 없이 자동 예약" if saved["upload_mode"] == "auto_schedule" else "확인 후 직접 등록"
        p_lbl = "자동 창 열기 ON" if saved["auto_open_editor"] else "자동 창 열기 OFF"
        _notify(f"🛡️ [{t_lbl}] 정책 저장: {m_lbl} · {p_lbl}", ft.Colors.INDIGO_700)

    shorts_mode_dd.on_change = lambda _: _save_policy_and_sync("shorts", upload_mode=str(shorts_mode_dd.value or "review"))
    shorts_autopopup_sw.on_change = lambda _: _save_policy_and_sync("shorts", auto_open_editor=bool(shorts_autopopup_sw.value))
    shorts_autosched_tab_sw.on_change = lambda _: _save_policy_and_sync(
        "shorts",
        upload_mode="auto_schedule" if bool(shorts_autosched_tab_sw.value) else "review",
    )
    shorts_autopopup_tab_sw.on_change = lambda _: _save_policy_and_sync("shorts", auto_open_editor=bool(shorts_autopopup_tab_sw.value))

    reel_mode_dd.on_change = lambda _: _save_policy_and_sync("reel", upload_mode=str(reel_mode_dd.value or "review"))
    reel_autopopup_sw.on_change = lambda _: _save_policy_and_sync("reel", auto_open_editor=bool(reel_autopopup_sw.value))
    reel_autopopup_settings_sw.on_change = lambda _: _save_policy_and_sync("reel", auto_open_editor=bool(reel_autopopup_settings_sw.value))

    news_mode_dd.on_change = lambda _: _save_policy_and_sync("news", upload_mode=str(news_mode_dd.value or "review"))
    news_autopopup_sw.on_change = lambda _: _save_policy_and_sync("news", auto_open_editor=bool(news_autopopup_sw.value))
    news_autosched_tab_sw.on_change = lambda _: _save_policy_and_sync(
        "news",
        upload_mode="auto_schedule" if bool(news_autosched_tab_sw.value) else "review",
    )
    news_autopopup_tab_sw.on_change = lambda _: _save_policy_and_sync("news", auto_open_editor=bool(news_autopopup_tab_sw.value))

    delay_dd_yt = ft.Dropdown(
        label="🎬 도장 유튜브 (라이온합기도)",
        width=210,
        dense=True,
        text_size=12,
        value=_nearest_delay_key(_init_delays.get("youtube", 150), "150"),
        options=list(_DELAY_OPTIONS),
    )
    delay_dd_yt_news = ft.Dropdown(
        label="📺 뉴스 유튜브 (스포츠 팩트TV)",
        width=210,
        dense=True,
        text_size=12,
        value=_nearest_delay_key(_init_delays.get("youtube_news", 120), "120"),
        options=list(_DELAY_OPTIONS),
        visible=bool(state.get("news_unlocked")),
    )
    delay_dd_ig = ft.Dropdown(
        label="📸 인스타그램 딜레이",
        width=185,
        dense=True,
        text_size=12,
        value=_nearest_delay_key(_init_delays.get("instagram", 120), "120"),
        options=list(_DELAY_OPTIONS),
    )
    delay_dd_fb = ft.Dropdown(
        label="📘 페이스북 딜레이",
        width=185,
        dense=True,
        text_size=12,
        value=_nearest_delay_key(_init_delays.get("facebook", 120), "120"),
        options=list(_DELAY_OPTIONS),
    )

    def _on_platform_delay_change(_e=None) -> None:
        new_delays = {
            "youtube": int(delay_dd_yt.value or 150),
            "youtube_news": int(delay_dd_yt_news.value or 120),
            "instagram": int(delay_dd_ig.value or 120),
            "facebook": int(delay_dd_fb.value or 120),
        }
        save_auto_publish_settings(platform_delays=new_delays)
        resched = reschedule_all_scheduled_drafts()
        _refresh_queue_pacing_summary()
        _render_draft_queue()
        _render_news_draft_queue()
        extra = f" · 기존 예약 {len(resched)}건 재계산 완료" if resched else ""
        _notify(
            f"⏱️ 플랫폼별 딜레이 저장: 도장YT {new_delays['youtube']}분 · 인스타 {new_delays['instagram']}분 · 페북 {new_delays['facebook']}분{extra}",
            ft.Colors.INDIGO_700,
        )

    delay_dd_yt.on_change = _on_platform_delay_change
    delay_dd_yt_news.on_change = _on_platform_delay_change
    delay_dd_ig.on_change = _on_platform_delay_change
    delay_dd_fb.on_change = _on_platform_delay_change

    news_policy_row = ft.Row(
        spacing=10,
        wrap=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        visible=bool(state.get("news_unlocked")),
        controls=[
            ft.Text("📰 뉴스 · 제보", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900, width=105),
            news_mode_dd,
            news_autopopup_sw,
        ],
    )
    news_only_controls.extend([delay_dd_yt_news, news_policy_row])

    # --- Isolated News Draft & Schedule Queue Controls (Sub-tab 3 ONLY) ---
    news_draft_queue_col = ft.Column([], spacing=8, scroll=ft.ScrollMode.AUTO, height=220)

    def _on_schedule_all_news_pending(_e=None) -> None:
        if not state.get("news_yt_connected"):
            _notify("먼저 [🔗 뉴스 전용 유튜브 연결]로 스포츠 팩트TV 채널을 연결해주세요.", ft.Colors.ORANGE_700)
            return
        res = schedule_news_drafts_in_order(
            draft_ids=None,
            youtube_privacy=str(news_yt_privacy_dd.value or "unlisted"),
        )
        _render_news_draft_queue()
        if not res:
            _notify("예약할 뉴스 대기 초안이 없습니다.", ft.Colors.BLUE_GREY_700)
            return
        first_slot = str(res[0].get("scheduled_publish_at") or "")[5:16].replace("T", " ")
        _notify(f"📺 뉴스 {len(res)}편 스포츠 팩트TV 순서 예약 완료! (첫 발행 {first_slot})", ft.Colors.RED_700)

    def _render_news_draft_queue() -> None:
        status_rank = {"publishing": 0, "scheduled": 1, "pending_approval": 2, "partial_failed": 3, "failed": 4}
        news_drafts = [
            d
            for d in load_draft_queue()
            if str(d.get("source_type") or "").strip().lower() == "news"
            and d.get("status") in ("pending_approval", "scheduled", "publishing", "partial_failed", "failed")
        ]
        news_drafts.sort(
            key=lambda d: (
                status_rank.get(str(d.get("status") or ""), 9),
                str(d.get("scheduled_publish_at") or "9999"),
                int(d.get("episode_number") or 0),
            )
        )
        if not news_drafts:
            news_draft_queue_col.controls = [
                ft.Text(
                    "현재 대기 중이거나 예약된 뉴스 영상이 없습니다. 위에서 뉴스 기획서를 만들거나 [📰 뉴스 새 창]에서 저장하세요.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_500,
                )
            ]
            _safe_update()
            return

        rows: List[ft.Control] = []
        for nd in news_drafts[:20]:
            ndid = str(nd.get("draft_id") or "")
            n_status = str(nd.get("status") or "pending_approval")
            n_mp4 = str(nd.get("output_mp4") or "").strip()
            ep_info = (
                f" ({nd.get('episode_number')}/{nd.get('total_episodes')}부)"
                if int(nd.get("total_episodes") or 0) > 1
                else ""
            )
            if n_status == "scheduled":
                slot_txt = str(nd.get("scheduled_publish_at") or "")[5:16].replace("T", " ")
                st_lbl = f"🗓️ 스포츠 팩트TV 예약됨: {slot_txt}"
                card_bg = ft.Colors.RED_50
            elif n_status == "publishing":
                st_lbl = "🚀 스포츠 팩트TV 업로드 중..."
                card_bg = ft.Colors.ORANGE_50
            elif n_status == "pending_approval":
                st_lbl = "⏳ 뉴스 검수 대기 (도장 채널과 완전 분리)"
                card_bg = ft.Colors.WHITE
            else:
                st_lbl = f"❌ 재시도 필요 ({str(nd.get('last_error') or '')[:30]})"
                card_bg = ft.Colors.RED_50

            def _mk_news_row_handlers(target_id: str, target_title: str):
                def _sched_news(_ev) -> None:
                    if not state.get("news_yt_connected"):
                        _notify("먼저 [🔗 뉴스 전용 유튜브 연결]을 완료해주세요.", ft.Colors.ORANGE_700)
                        return
                    res = schedule_news_drafts_in_order(
                        draft_ids=[target_id],
                        youtube_privacy=str(news_yt_privacy_dd.value or "unlisted"),
                    )
                    _render_news_draft_queue()
                    if res:
                        slot_s = str(res[0].get("scheduled_publish_at") or "")[5:16].replace("T", " ")
                        _notify(f"📺 스포츠 팩트TV 예약 완료 ({slot_s})", ft.Colors.RED_700)

                def _cancel_news(_ev) -> None:
                    if cancel_scheduled_draft(target_id):
                        _render_news_draft_queue()
                        _notify("⏸️ 뉴스 예약을 취소했습니다.", ft.Colors.BLUE_GREY_700)

                def _upload_now_news(_ev) -> None:
                    if _guard_busy():
                        return
                    if not state.get("news_yt_connected"):
                        _notify("먼저 [🔗 뉴스 전용 유튜브 연결]을 완료해주세요.", ft.Colors.ORANGE_700)
                        return
                    news_progress_bar.visible = True
                    news_progress_bar.value = None
                    news_status_text.value = "🚀 스포츠 팩트TV 업로드 시작 중..."
                    news_status_text.color = ft.Colors.RED_800
                    _set_busy(True, "스포츠 팩트TV 업로드 중...")

                    def _bg_n() -> None:
                        try:
                            pub = approve_and_publish_draft(
                                target_id,
                                platforms=["youtube_news"],
                                youtube_privacy=str(news_yt_privacy_dd.value or "unlisted"),
                            )
                            _render_news_draft_queue()
                            _render_upload_history()
                            msgs = list(pub.get("success_msgs") or []) + list(pub.get("failure_msgs") or [])
                            news_status_text.value = " | ".join(msgs) or "뉴스 업로드 완료"
                            news_status_text.color = ft.Colors.GREEN_800 if pub.get("succeeded") else ft.Colors.RED_700
                            _notify("📺 스포츠 팩트TV 업로드 완료!", ft.Colors.GREEN_700)
                            show_upload_result_dialog(page, f"[뉴스 채널] {target_title}", pub_res=pub)
                        except Exception as ex:
                            _render_news_draft_queue()
                            news_status_text.value = f"❌ 뉴스 업로드 오류: {ex}"
                            news_status_text.color = ft.Colors.RED_700
                            _notify(f"뉴스 업로드 오류: {ex}", ft.Colors.RED_700)
                            show_upload_result_dialog(page, f"[뉴스 채널] {target_title}", error_msg=str(ex))
                        finally:
                            news_progress_bar.visible = False
                            _set_busy(False)

                    threading.Thread(target=_bg_n, daemon=True).start()

                def _del_news(_ev) -> None:
                    dismiss_draft(target_id)
                    _render_news_draft_queue()

                return _sched_news, _cancel_news, _upload_now_news, _del_news

            sched_n_fn, cancel_n_fn, up_n_fn, del_n_fn = _mk_news_row_handlers(ndid, str(nd.get("title") or "합기도 뉴스"))
            n_btns: List[ft.Control] = []
            if n_mp4 and os.path.isfile(n_mp4):
                n_btns.append(
                    ft.OutlinedButton("▶️ 재생", on_click=lambda _, p=n_mp4: _open_path_or_notify(p, "뉴스 영상"), height=32)
                )
            n_btns.append(
                ft.OutlinedButton(
                    "📰 뉴스 편집",
                    on_click=lambda _, edit_id=ndid: launch_shorts_editor_window(
                        draft_id=edit_id,
                        page=page,
                        editor_mode="news",
                    ),
                    height=32,
                )
            )
            if n_status == "scheduled":
                n_btns.append(ft.OutlinedButton("⏸️ 예약취소", on_click=cancel_n_fn, height=32))
            elif n_status != "publishing":
                n_btns.append(ft.OutlinedButton("🗓️ 순서 예약", on_click=sched_n_fn, height=32))
            if n_status != "publishing":
                n_btns.append(
                    ft.ElevatedButton(
                        "📺 지금 올리기",
                        on_click=up_n_fn,
                        bgcolor=ft.Colors.RED_700,
                        color=ft.Colors.WHITE,
                        height=32,
                    )
                )
                n_btns.append(ft.TextButton("삭제", on_click=del_n_fn))

            rows.append(
                ft.Container(
                    padding=10,
                    border_radius=8,
                    bgcolor=card_bg,
                    border=ft.border.all(1, ft.Colors.RED_100),
                    content=ft.Column(
                        spacing=6,
                        controls=[
                            ft.Text(f"[스포츠 팩트TV] {nd.get('title', '')}{ep_info}", size=13, weight=ft.FontWeight.BOLD),
                            ft.Text(f"{st_lbl} · {nd.get('created_at', '')}", size=11, color=ft.Colors.BLUE_GREY_700),
                            ft.Row(spacing=6, wrap=True, controls=n_btns),
                        ],
                    ),
                )
            )
        news_draft_queue_col.controls = rows
        _safe_update()

    # --- News Tip Inbox Controls (Sub-tab 3: Isolated News Tab) ---
    news_tip_count_txt = ft.Text("", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_800)
    news_tip_list_col = ft.Column([], spacing=6, scroll=ft.ScrollMode.AUTO, height=220)

    def _render_news_tips() -> None:
        tips = load_tip_queue()
        unreviewed = [t for t in tips if str(t.get("status") or "new") != "reviewed"]
        state["tip_count"] = len(unreviewed)
        _refresh_subtab_labels()
        news_tip_count_txt.value = f"🕵️ 수집된 제보 전체 {len(tips)}건 · 미검토 {len(unreviewed)}건"
        tip_cards: List[ft.Control] = []
        if not tips:
            tip_cards.append(ft.Text("수집된 제보 댓글이 없습니다.", size=12, color=ft.Colors.BLUE_GREY_500))
        for t_item in tips[:40]:
            t_cid = str(t_item.get("comment_id") or "")
            t_plat = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}.get(t_item.get("platform", ""), "SNS")

            def _mk_review(cid_val: str):
                return lambda _ev: (mark_tip_status(cid_val, "reviewed"), _render_news_tips())

            tip_cards.append(
                ft.Container(
                    padding=10,
                    border_radius=8,
                    bgcolor=ft.Colors.AMBER_50,
                    border=ft.border.all(1, ft.Colors.AMBER_200),
                    content=ft.Column(
                        spacing=4,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Text(
                                        f"[{t_plat}] 🕵️ 제보 ({t_item.get('status', 'new')}) · {t_item.get('author', '제보자')}",
                                        size=12,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    ft.TextButton("검토 완료", on_click=_mk_review(t_cid)),
                                ],
                            ),
                            ft.Text(str(t_item.get("text") or ""), size=12, color=ft.Colors.BLUE_GREY_900),
                        ],
                    ),
                )
            )
        news_tip_list_col.controls = tip_cards
        _safe_update()

    # --- Comment Inbox Controls (Sub-tab 4: Dojang Settings & Comments) ---
    def _on_comment_auto_cfg_change(_e=None) -> None:
        try:
            save_comment_auto_settings(
                auto_sync_enabled=bool(cb_auto_sync_comments.value),
                auto_reply_green=bool(cb_auto_green.value),
                auto_like_meta_green=bool(cb_auto_like_meta.value),
                auto_reply_meta_green=bool(cb_auto_reply_meta.value),
                auto_reply_red=bool(cb_auto_red.value),
            )
        except Exception:
            pass

    cb_auto_sync_comments = ft.Switch(
        label="🤖 댓글 자동 수집 (유튜브 15분 · 인스타·페북 2시간)",
        value=_saved_auto_sync,
        on_change=_on_comment_auto_cfg_change,
    )
    cb_auto_green = ft.Checkbox(
        label="🎬 유튜브 일반 댓글 AI 맞춤 답글 (애매하면 직접 확인함 이동)",
        value=_saved_auto_green,
        on_change=_on_comment_auto_cfg_change,
    )
    cb_auto_like_meta = ft.Checkbox(
        label="❤️ 인스타·페북 일반 댓글 자동 좋아요만 (답글 안 닮 · 좋아요 권한 필요)",
        value=_saved_auto_like_meta,
        on_change=_on_comment_auto_cfg_change,
    )
    cb_auto_reply_meta = ft.Checkbox(
        label="💬 인스타·페북 일반 댓글에도 AI 답글 달기 (선택)",
        value=_saved_auto_reply_meta,
        on_change=_on_comment_auto_cfg_change,
    )
    cb_auto_red = ft.Checkbox(
        label="🔴 체험·수강료 문의 1차 AI 안내 답글 (전 플랫폼)",
        value=_saved_auto_red,
        on_change=_on_comment_auto_cfg_change,
    )
    comment_counts_text = ft.Text("", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.TEAL_800)
    comment_status_text = ft.Text(
        "🟡 항의·논쟁·전화번호·답하기 애매한 댓글은 절대 지어내지 않고 [🔔 내가 봐야 할 댓글]에 모아드립니다.\n"
        "💡 여기서 [답글 전송]을 누르면 유튜브·인스타·페북에 직접 접속하지 않아도 실제 채널에 바로 답글이 등록됩니다.",
        size=12,
        color=ft.Colors.AMBER_900,
    )
    comment_inbox_col = ft.Column([], spacing=6, scroll=ft.ScrollMode.AUTO, height=340)

    def _select_comment_tab(tab_key: str) -> None:
        state["comment_tab"] = tab_key
        _render_comment_inbox()

    def _select_comment_platform(plat_key: str) -> None:
        state["comment_platform_filter"] = plat_key
        _render_comment_inbox()

    btn_cmt_must_see = ft.ElevatedButton(
        text="🔔 내가 봐야 할 댓글 (0)",
        height=34,
        on_click=lambda _: _select_comment_tab("must_see"),
    )
    btn_cmt_replied = ft.ElevatedButton(
        text="✅ 답글·좋아요 완료 (0)",
        height=34,
        on_click=lambda _: _select_comment_tab("replied"),
    )
    btn_cmt_all = ft.ElevatedButton(
        text="📋 전체 댓글 (0)",
        height=34,
        on_click=lambda _: _select_comment_tab("all"),
    )
    comment_tab_row = ft.Row(
        spacing=8,
        wrap=True,
        controls=[btn_cmt_must_see, btn_cmt_replied, btn_cmt_all],
    )

    btn_cmt_plat_all = ft.OutlinedButton(text="전체 (0)", height=30, on_click=lambda _: _select_comment_platform("all"))
    btn_cmt_plat_yt = ft.OutlinedButton(text="🎬 유튜브 (0)", height=30, on_click=lambda _: _select_comment_platform("youtube"))
    btn_cmt_plat_ig = ft.OutlinedButton(text="📸 인스타 (0)", height=30, on_click=lambda _: _select_comment_platform("instagram"))
    btn_cmt_plat_fb = ft.OutlinedButton(text="📘 페북 (0)", height=30, on_click=lambda _: _select_comment_platform("facebook"))
    comment_plat_filter_row = ft.Row(
        spacing=6,
        wrap=True,
        controls=[btn_cmt_plat_all, btn_cmt_plat_yt, btn_cmt_plat_ig, btn_cmt_plat_fb],
    )

    comment_alert_chip = ft.Container(
        padding=ft.padding.symmetric(horizontal=8, vertical=4),
        border_radius=8,
        bgcolor=ft.Colors.GREY_100,
        border=ft.border.all(1, ft.Colors.GREY_300),
        ink=True,
        tooltip="클릭하면 유튜브·인스타·페북 댓글함으로 이동합니다",
        on_click=lambda _: (_select_subtab(4), _select_comment_tab("must_see")),
        content=ft.Text("🔔 댓글: 유튜브 0 · 인스타 0 · 페북 0", size=11, weight=ft.FontWeight.W_600, color=ft.Colors.BLUE_GREY_700),
    )

    def _is_verified_replied(item: Dict[str, Any]) -> bool:
        rep_mode = str(item.get("reply_mode") or "").strip()
        sent_txt = str(item.get("reply_text") or "").strip()
        return bool(item.get("replied")) and (rep_mode in ("auto", "manual", "external") or bool(sent_txt))

    def _is_handled_comment(item: Dict[str, Any]) -> bool:
        return _is_verified_replied(item) or bool(item.get("liked"))

    def _format_comment_pub_date(item: Dict[str, Any]) -> str:
        raw = str(item.get("published_at") or item.get("created_at") or "").strip()
        if not raw:
            return ""
        if "T" in raw and len(raw) >= 16:
            return raw[:16].replace("T", " ")
        return raw[:10]

    def _render_comment_inbox() -> None:
        raw_items = load_comment_inbox()
        tips = load_tip_queue()
        newest_items = sort_comments_newest_first(raw_items, attention_first=False)
        must_see_all = [
            it
            for it in newest_items
            if (it.get("needs_attention") and not it.get("resolved"))
            or (it.get("reply_pending_ai") and not _is_verified_replied(it) and not it.get("resolved"))
        ]
        replied_all = [it for it in newest_items if _is_handled_comment(it)]
        all_sorted_full = sort_comments_newest_first(raw_items, attention_first=True)

        yt_ms = sum(1 for it in must_see_all if str(it.get("platform") or "").lower() == "youtube")
        ig_ms = sum(1 for it in must_see_all if str(it.get("platform") or "").lower() == "instagram")
        fb_ms = sum(1 for it in must_see_all if str(it.get("platform") or "").lower() == "facebook")
        total_ms = len(must_see_all)
        state["must_see_count"] = total_ms

        if total_ms > 0:
            comment_alert_chip.bgcolor = ft.Colors.AMBER_100
            comment_alert_chip.border = ft.border.all(1, ft.Colors.ORANGE_400)
            comment_alert_chip.content = ft.Text(
                f"🔔 댓글: 유튜브 {yt_ms} · 인스타 {ig_ms} · 페북 {fb_ms}",
                size=11,
                weight=ft.FontWeight.BOLD,
                color=ft.Colors.DEEP_ORANGE_900,
            )
        else:
            comment_alert_chip.bgcolor = ft.Colors.GREEN_50
            comment_alert_chip.border = ft.border.all(1, ft.Colors.GREEN_200)
            comment_alert_chip.content = ft.Text(
                "💬 댓글: 유튜브 0 · 인스타 0 · 페북 0",
                size=11,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.GREEN_800,
            )

        if isinstance(controller, dict) and callable(controller.get("refresh_global_comment_badge")):
            try:
                controller["refresh_global_comment_badge"]()
            except Exception:
                pass

        _refresh_subtab_labels()
        _render_news_tips()

        cur_cmt_tab = str(state.get("comment_tab") or "must_see")
        cur_plat_filter = str(state.get("comment_platform_filter") or "all").strip().lower()
        base_for_plat = must_see_all if cur_cmt_tab == "must_see" else (replied_all if cur_cmt_tab == "replied" else all_sorted_full)
        p_yt = sum(1 for it in base_for_plat if str(it.get("platform") or "").lower() == "youtube")
        p_ig = sum(1 for it in base_for_plat if str(it.get("platform") or "").lower() == "instagram")
        p_fb = sum(1 for it in base_for_plat if str(it.get("platform") or "").lower() == "facebook")
        btn_cmt_plat_all.text = f"전체 ({len(base_for_plat)})"
        btn_cmt_plat_yt.text = f"🎬 유튜브 ({p_yt})"
        btn_cmt_plat_ig.text = f"📸 인스타 ({p_ig})"
        btn_cmt_plat_fb.text = f"📘 페북 ({p_fb})"
        for btn_p, key_p in (
            (btn_cmt_plat_all, "all"),
            (btn_cmt_plat_yt, "youtube"),
            (btn_cmt_plat_ig, "instagram"),
            (btn_cmt_plat_fb, "facebook"),
        ):
            active = (cur_plat_filter == key_p)
            btn_p.style = ft.ButtonStyle(
                bgcolor=ft.Colors.INDIGO_50 if active else ft.Colors.WHITE,
                color=ft.Colors.INDIGO_900 if active else ft.Colors.BLUE_GREY_700,
            )

        def _apply_plat(seq: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            if cur_plat_filter in ("youtube", "instagram", "facebook"):
                return [it for it in seq if str(it.get("platform") or "").lower() == cur_plat_filter]
            return seq

        must_see_items = _apply_plat(must_see_all)
        replied_items = _apply_plat(replied_all)
        all_sorted = _apply_plat(all_sorted_full)

        if state.get("news_unlocked"):
            comment_counts_text.value = (
                f"📊 전체 {len(all_sorted_full)}건 · 🔔 내가 봐야 할 댓글 {len(must_see_all)}건 "
                f"(유튜브 {yt_ms} · 인스타 {ig_ms} · 페북 {fb_ms}) · "
                f"✅ 답글·좋아요 완료 {len(replied_all)}건 · 🕵️ 제보(뉴스 탭 분리) {len(tips)}건"
            )
        else:
            comment_counts_text.value = (
                f"📊 전체 {len(all_sorted_full)}건 · 🔔 내가 봐야 할 댓글 {len(must_see_all)}건 "
                f"(유튜브 {yt_ms} · 인스타 {ig_ms} · 페북 {fb_ms}) · ✅ 답글·좋아요 완료 {len(replied_all)}건"
            )

        btn_cmt_must_see.text = f"🔔 내가 봐야 할 댓글 ({len(must_see_all)})"
        btn_cmt_replied.text = f"✅ 답글·좋아요 완료 ({len(replied_all)})"
        btn_cmt_all.text = f"📋 전체 댓글 ({len(all_sorted_full)})"
        btn_cmt_must_see.bgcolor = ft.Colors.AMBER_800 if cur_cmt_tab == "must_see" else ft.Colors.WHITE
        btn_cmt_must_see.color = ft.Colors.WHITE if cur_cmt_tab == "must_see" else ft.Colors.BLUE_GREY_800
        btn_cmt_replied.bgcolor = ft.Colors.GREEN_700 if cur_cmt_tab == "replied" else ft.Colors.WHITE
        btn_cmt_replied.color = ft.Colors.WHITE if cur_cmt_tab == "replied" else ft.Colors.BLUE_GREY_800
        btn_cmt_all.bgcolor = ft.Colors.TEAL_700 if cur_cmt_tab == "all" else ft.Colors.WHITE
        btn_cmt_all.color = ft.Colors.WHITE if cur_cmt_tab == "all" else ft.Colors.BLUE_GREY_800

        if cur_cmt_tab == "replied":
            filtered = replied_items
        elif cur_cmt_tab == "all":
            filtered = all_sorted
        else:
            filtered = must_see_items

        cards: List[ft.Control] = []
        if not filtered:
            empty_msg = (
                "✅ 지금 직접 확인하거나 답글 달아야 할 댓글이 없습니다. 최근 자동 답글·좋아요 내역은 위 [✅ 답글·좋아요 완료] 탭에서 최신순으로 확인하세요."
                if cur_cmt_tab == "must_see"
                else (
                    "아직 답글·좋아요 완료된 댓글이 없습니다."
                    if cur_cmt_tab == "replied"
                    else "수집된 댓글이 없습니다."
                )
            )
            cards.append(
                ft.Text(
                    empty_msg,
                    size=12,
                    color=ft.Colors.BLUE_GREY_500,
                )
            )
        for item in filtered[:40]:
            prio = str(item.get("priority") or "green")
            badge = "🟡 주의·직접확인" if prio == "yellow" else ("🔴 체험·상담문의" if prio == "red" else "🟢 일반응원")
            bg = ft.Colors.AMBER_50 if prio == "yellow" else (ft.Colors.RED_50 if prio == "red" else ft.Colors.GREEN_50)
            plat_key = str(item.get("platform") or "").strip().lower()
            plat_lbl = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}.get(plat_key, "SNS")
            is_replied = bool(item.get("replied"))
            is_liked = bool(item.get("liked"))
            like_perm_miss = bool(item.get("like_permission_missing"))
            pub_date = _format_comment_pub_date(item)
            vid_title = str(item.get("video_title") or "").strip()
            meta_suffix = f" · {pub_date}" if pub_date else ""
            if vid_title:
                meta_suffix += f" · 🎬 {vid_title[:28]}"

            def _make_resolve_fn(c_obj: Dict[str, Any]):
                def _resolve(_ev) -> None:
                    mark_comment_resolved(str(c_obj["comment_id"]), platform=str(c_obj.get("platform") or ""))
                    _render_comment_inbox()

                return _resolve

            res_fn = _make_resolve_fn(item)

            rep_mode = str(item.get("reply_mode") or "").strip()
            sent_txt = str(item.get("reply_text") or "").strip()
            is_verified_replied = _is_verified_replied(item)
            like_tag = " · ❤️ 좋아요 완료" if is_liked else (" · ⚠️ 좋아요 권한 필요" if like_perm_miss else "")

            if is_verified_replied:
                if rep_mode == "manual":
                    mode_lbl = "✍️ 직접 답글 완료"
                elif rep_mode == "external":
                    mode_lbl = "📌 채널 답글 확인됨"
                else:
                    mode_lbl = "🤖 AI 자동 답글 완료"
                rep_at = str(item.get("replied_at") or "").replace("T", " ")[5:16]
                status_tag = (f"{mode_lbl} ({rep_at})" if rep_at else mode_lbl) + like_tag
                bottom_ctrl: ft.Control = ft.Container(
                    padding=ft.padding.symmetric(horizontal=10, vertical=6),
                    border_radius=6,
                    bgcolor=ft.Colors.WHITE,
                    border=ft.border.all(1, ft.Colors.GREEN_200),
                    content=ft.Text(
                        f"💬 등록된 답글: {sent_txt}" if sent_txt else "💬 채널 답글이 이미 등록되었습니다.",
                        size=12,
                        color=ft.Colors.GREEN_900,
                        selectable=True,
                    ),
                )
            else:
                skip_reason = str(item.get("auto_reply_skipped_reason") or "").strip()
                if is_liked and not is_replied:
                    status_tag = "❤️ 좋아요 완료"
                elif is_replied:
                    status_tag = "💬 기존 대댓글 있음 (직접 답글 가능)" + like_tag
                elif prio == "yellow":
                    status_tag = "🟡 직접 답글 필요 (자동 차단)" + like_tag
                elif skip_reason:
                    status_tag = f"⏸️ {skip_reason}" + like_tag
                elif item.get("reply_pending_ai"):
                    status_tag = "⏳ AI 답글 대기 중" + like_tag
                else:
                    status_tag = "⏳ 미답글" + like_tag

                reply_box = ft.TextField(
                    label="직접 답글 작성",
                    value=str(item.get("suggested_reply") or ""),
                    text_size=12,
                    dense=True,
                    expand=True,
                )

                def _make_send_fn(c_obj: Dict[str, Any], r_field: ft.TextField, p_label: str):
                    def _send(_ev) -> None:
                        r_txt = (r_field.value or "").strip()
                        if not r_txt:
                            return
                        p_code = str(c_obj["platform"])
                        cid_val = str(c_obj["comment_id"])

                        def _bg_send() -> None:
                            try:
                                send_manual_reply(p_code, cid_val, r_txt)
                                _render_comment_inbox()
                                _notify(f"✅ [{p_label}] 실제 플랫폼에 답글을 바로 등록했습니다!", ft.Colors.GREEN_700)
                            except Exception as ex:
                                _notify(f"답글 전송 오류: {ex}", ft.Colors.RED_700)

                        threading.Thread(target=_bg_send, daemon=True).start()

                    return _send

                bottom_ctrl = ft.Row(
                    [reply_box, ft.ElevatedButton("답글 전송", on_click=_make_send_fn(item, reply_box, plat_lbl), height=36)],
                    spacing=6,
                )

            header_right: List[ft.Control] = []
            permalink_url = str(item.get("permalink") or "").strip()
            if permalink_url.startswith(("http://", "https://")):
                header_right.append(
                    ft.TextButton("🔗 원글", on_click=lambda _, u=permalink_url: webbrowser.open(u))
                )
            if not item.get("resolved") and not (cur_cmt_tab == "replied" and _is_handled_comment(item)):
                header_right.append(ft.TextButton("확인 완료", on_click=res_fn))

            cards.append(
                ft.Container(
                    padding=10,
                    border_radius=8,
                    bgcolor=bg,
                    border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                    content=ft.Column(
                        spacing=4,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                wrap=True,
                                controls=[
                                    ft.Text(
                                        f"[{plat_lbl}] {badge} · {item.get('author', '시청자')}{meta_suffix} ({status_tag})",
                                        size=12,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    ft.Row(spacing=2, controls=header_right),
                                ],
                            ),
                            ft.Text(str(item.get("text") or ""), size=12, color=ft.Colors.BLUE_GREY_900),
                            bottom_ctrl,
                        ],
                    ),
                )
            )
        comment_inbox_col.controls = cards
        _safe_update()

    def _on_sync_comments(_e) -> None:
        if _guard_busy():
            return
        _set_busy(True, "유튜브·인스타·페북 댓글 수집 및 3단계 분류 중...")

        def _bg() -> None:
            try:
                res = sync_and_triage_comments(
                    auto_reply_green=bool(cb_auto_green.value),
                    auto_like_meta_green=bool(cb_auto_like_meta.value),
                    auto_reply_meta_green=bool(cb_auto_reply_meta.value),
                    auto_reply_red=bool(cb_auto_red.value),
                )
                perm_note = " · ⚠️ 좋아요 권한 재연결 필요" if res.get("like_permission_missing") else ""
                comment_status_text.value = (
                    f"✅ 수집 {res['fetched']}건 · 신규 {res['new_count']}건 · "
                    f"❤️ 좋아요 {res.get('auto_liked', 0)}건 · 자동답글 {res['auto_replied']}건 · "
                    f"🔔 꼭 봐야 할 댓글 {res['must_see_count']}건{perm_note}"
                )
                _render_comment_inbox()
                _notify("댓글 동기화 · 좋아요 · 자동 답글 완료!")
            except Exception as ex:
                _notify(f"댓글 수집 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    def _on_cleanup_storage_click(_e=None) -> None:
        def _bg_clean() -> None:
            try:
                res = cleanup_sns_storage(aggressive=True)
                _notify(
                    f"🧹 정리 완료: 파일 {res['deleted_files']}개 · 폴더 {res['deleted_dirs']}개 삭제 ({res['freed_mb']:.1f}MB 확보 · 대기 초안 보호됨)",
                    ft.Colors.TEAL_700,
                )
            except Exception as ex:
                _notify(f"정리 중 오류: {ex}", ft.Colors.RED_700)

        threading.Thread(target=_bg_clean, daemon=True).start()

    # =========================================================================
    # News Tab Password Lock Gate (Admin-Only · Locked for Distributed Users)
    # =========================================================================
    panel_news_lock = ft.Container(expand=True, padding=24, alignment=ft.alignment.top_center)

    def _relock_news_tab(_e=None) -> None:
        try:
            set_news_tab_unlocked_on_machine(False)
        except Exception:
            pass
        state["news_unlocked"] = False
        _refresh_subtab_labels()
        _refresh_sns_status_badges()
        _refresh_queue_pacing_summary()
        _render_upload_history()
        _render_comment_inbox()
        _rebuild_news_lock_view()
        if state.get("active_subtab") == 3:
            subtab_host.content = panel_news_lock
        _safe_update()
        _notify("🔒 뉴스 · 제보 탭을 다시 잠갔습니다.", ft.Colors.BLUE_GREY_700)

    def _open_change_news_pw_dialog(_e=None) -> None:
        cur_pw_f = ft.TextField(label="현재 비밀번호", password=True, can_reveal_password=True, text_size=12)
        new_pw_f = ft.TextField(label="새 비밀번호 (4자 이상)", password=True, can_reveal_password=True, text_size=12)
        cfm_pw_f = ft.TextField(label="새 비밀번호 확인", password=True, can_reveal_password=True, text_size=12)
        dlg_err = ft.Text("", size=12, color=ft.Colors.RED_700)

        def _do_change(_ev) -> None:
            if has_news_tab_password_configured() and not verify_news_tab_password(cur_pw_f.value or ""):
                dlg_err.value = "❌ 현재 비밀번호가 일치하지 않습니다."
                _safe_update()
                return
            npw = (new_pw_f.value or "").strip()
            if len(npw) < 4:
                dlg_err.value = "❌ 새 비밀번호는 4자 이상이어야 합니다."
                _safe_update()
                return
            if npw != (cfm_pw_f.value or "").strip():
                dlg_err.value = "❌ 새 비밀번호 확인이 일치하지 않습니다."
                _safe_update()
                return
            try:
                save_news_tab_password(npw)
                set_news_tab_unlocked_on_machine(True)
                _close_dialog(dlg)
                _notify("🔑 뉴스 · 제보 탭 비밀번호를 변경했습니다.", ft.Colors.GREEN_700)
            except Exception as ex:
                dlg_err.value = f"❌ 저장 오류: {ex}"
                _safe_update()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("🔑 뉴스 · 제보 탭 비밀번호 변경", weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=400,
                content=ft.Column(
                    tight=True,
                    spacing=8,
                    controls=[cur_pw_f, new_pw_f, cfm_pw_f, dlg_err],
                ),
            ),
            actions=[
                ft.TextButton("취소", on_click=lambda _: _close_dialog(dlg)),
                ft.ElevatedButton("변경 저장", bgcolor=ft.Colors.RED_700, color=ft.Colors.WHITE, on_click=_do_change),
            ],
        )
        _open_dialog(dlg)

    def _rebuild_news_lock_view() -> None:
        has_pw = has_news_tab_password_configured()
        is_dev = is_developer_machine()
        lock_msg = ft.Text("", size=12, color=ft.Colors.RED_700)

        if has_pw or not is_dev:
            pw_input = ft.TextField(
                label="관리자 비밀번호 입력",
                password=True,
                can_reveal_password=True,
                width=320,
                text_size=13,
            )
            cb_remember = ft.Checkbox(label="이 PC에서 잠금 해제 유지", value=True)

            def _try_unlock(_ev=None) -> None:
                raw_pw = (pw_input.value or "").strip()
                if verify_news_tab_password(raw_pw):
                    state["news_unlocked"] = True
                    if cb_remember.value:
                        try:
                            set_news_tab_unlocked_on_machine(True)
                        except Exception:
                            pass
                    pw_input.value = ""
                    _refresh_subtab_labels()
                    _refresh_sns_status_badges()
                    _refresh_queue_pacing_summary()
                    _render_news_draft_queue()
                    _render_news_tips()
                    _render_upload_history()
                    _render_comment_inbox()
                    if len(subtab_panels) > 3:
                        subtab_host.content = subtab_panels[3]
                    _safe_update()
                    _notify("🔓 뉴스 · 제보 탭 잠금이 해제되었습니다.", ft.Colors.GREEN_700)
                else:
                    pw_input.value = ""
                    lock_msg.value = (
                        "❌ 비밀번호가 일치하지 않습니다."
                        if has_pw
                        else "❌ 이 배포 버전에서는 관리자 전용 기능이 잠겨 있습니다."
                    )
                    _safe_update()

            pw_input.on_submit = _try_unlock
            card_controls: List[ft.Control] = [
                ft.Text("🔒 관리자 전용 공간 — 뉴스 · 제보", size=17, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900),
                ft.Text(
                    "이 탭은 도장 운영자(대표자) 전용 기능입니다.\n"
                    "배포 버전에서는 기본적으로 잠겨 있으며, 관리자 비밀번호를 입력해야 열 수 있습니다.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_700,
                ),
                pw_input,
                cb_remember,
                ft.ElevatedButton(
                    text="🔓 잠금 해제",
                    icon=ft.Icons.LOCK_OPEN,
                    bgcolor=ft.Colors.RED_700,
                    color=ft.Colors.WHITE,
                    on_click=_try_unlock,
                ),
                lock_msg,
            ]
        else:
            # First-time setup ONLY on developer's machine (modules/.developer_mode is stripped from release builds)
            new_pw = ft.TextField(
                label="관리자 비밀번호 설정 (4자 이상)",
                password=True,
                can_reveal_password=True,
                width=320,
                text_size=13,
            )
            cfm_pw = ft.TextField(
                label="비밀번호 확인",
                password=True,
                can_reveal_password=True,
                width=320,
                text_size=13,
            )
            cb_remember = ft.Checkbox(label="이 PC에서 잠금 해제 유지", value=True)

            def _setup_first_pw(_ev=None) -> None:
                p1 = (new_pw.value or "").strip()
                p2 = (cfm_pw.value or "").strip()
                if len(p1) < 4:
                    lock_msg.value = "❌ 비밀번호는 4자 이상으로 입력해주세요."
                    _safe_update()
                    return
                if p1 != p2:
                    lock_msg.value = "❌ 비밀번호 확인이 일치하지 않습니다."
                    _safe_update()
                    return
                try:
                    save_news_tab_password(p1)
                    if cb_remember.value:
                        set_news_tab_unlocked_on_machine(True)
                    state["news_unlocked"] = True
                    _refresh_subtab_labels()
                    _refresh_sns_status_badges()
                    _refresh_queue_pacing_summary()
                    _render_news_draft_queue()
                    _render_news_tips()
                    _render_upload_history()
                    _render_comment_inbox()
                    if len(subtab_panels) > 3:
                        subtab_host.content = subtab_panels[3]
                    _safe_update()
                    _notify("🔐 관리자 비밀번호 설정 및 잠금 해제 완료!", ft.Colors.GREEN_700)
                except Exception as ex:
                    lock_msg.value = f"❌ 설정 오류: {ex}"
                    _safe_update()

            cfm_pw.on_submit = _setup_first_pw
            card_controls = [
                ft.Text("🔑 관리자 전용 비밀번호 최초 설정", size=17, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_900),
                ft.Text(
                    "대표님 전용 [뉴스 · 제보] 탭 비밀번호를 한 번만 설정해 두면,\n"
                    "배포자 PC에서는 잠겨 있고 대표님만 비밀번호로 열 수 있습니다. (단방향 암호화 해시 저장)",
                    size=12,
                    color=ft.Colors.BLUE_GREY_700,
                ),
                new_pw,
                cfm_pw,
                cb_remember,
                ft.ElevatedButton(
                    text="🔐 비밀번호 설정 및 열기",
                    icon=ft.Icons.VPN_KEY,
                    bgcolor=ft.Colors.RED_700,
                    color=ft.Colors.WHITE,
                    on_click=_setup_first_pw,
                ),
                lock_msg,
            ]

        panel_news_lock.content = ft.Container(
            width=480,
            padding=24,
            border_radius=14,
            bgcolor=ft.Colors.WHITE,
            border=ft.border.all(1, ft.Colors.RED_200),
            content=ft.Column(spacing=12, tight=True, controls=card_controls),
        )

    # =========================================================================
    # Build 5 Dedicated Sub-Tab Panels (Dojang 0..2, Isolated News 3, Settings 4)
    # =========================================================================
    subtab_host = ft.Container(expand=True)
    subtab_panels: List[ft.Control] = []

    def _select_subtab(idx: int) -> None:
        if not (0 <= idx < len(subtab_panels)):
            return
        state["active_subtab"] = idx
        for i, btn in enumerate(nav_buttons):
            is_sel = i == idx
            if is_sel:
                btn.bgcolor = ft.Colors.RED_700 if i == 3 else ft.Colors.TEAL_700
                btn.color = ft.Colors.WHITE
            else:
                btn.bgcolor = ft.Colors.WHITE
                btn.color = ft.Colors.RED_800 if i == 3 else ft.Colors.BLUE_GREY_800
        if idx == 3:
            if state.get("news_unlocked"):
                subtab_host.content = subtab_panels[3]
                _refresh_sns_status_badges()
                _render_news_draft_queue()
                _render_news_tips()
            else:
                _rebuild_news_lock_view()
                subtab_host.content = panel_news_lock
        else:
            subtab_host.content = subtab_panels[idx]
            if idx == 0:
                _render_draft_queue()
                _render_upload_history()
            elif idx == 4:
                _refresh_sns_status_badges()
                _render_comment_inbox()
        _safe_update()

    # --- Panel 0: 📥 대기함 · 예약 ---
    panel_queue = ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.padding.only(left=12, right=12, bottom=16),
        controls=[
            _build_section_card(
                "📥 승인 대기 · 자동 예약 숏츠함",
                "블로그·밴드·구글 드라이브에서 자동 생성된 숏츠/릴스를 미리보고 예약·업로드합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                btn_schedule_all,
                                ft.OutlinedButton(
                                    text="🌙 오늘 밴드 사진 초안 만들기",
                                    on_click=_on_build_band_digest_now,
                                ),
                                ft.OutlinedButton(
                                    text="⚙️ 발행 규칙 변경",
                                    on_click=lambda _: _select_subtab(4),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    tooltip="대기함 새로고침",
                                    on_click=lambda _: (_render_draft_queue(), _notify("대기함을 새로고침했습니다.")),
                                ),
                            ],
                        ),
                        queue_pacing_summary_txt,
                        draft_queue_col,
                        upload_progress_bar,
                        upload_result_text,
                    ],
                ),
            ),
            _build_section_card(
                "📂 완성된 MP4 직접 바로 올리기",
                "PC에 있는 완성 MP4 파일을 골라 선택한 채널로 즉시 올립니다.",
                ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.OutlinedButton(
                                    text="📂 완성된 MP4 직접 불러오기",
                                    icon=ft.Icons.VIDEO_FILE,
                                    on_click=lambda _: _pick_files(
                                        _apply_picked_mp4,
                                        prompt="업로드할 완성 MP4 영상을 선택하세요",
                                        allowed_extensions=["mp4", "mov", "m4v"],
                                        allow_multiple=False,
                                    ),
                                ),
                                selected_mp4_text,
                            ],
                        ),
                        upload_title_field,
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[cb_pub_yt, cb_pub_ig, cb_pub_fb, yt_privacy_dropdown, btn_direct_upload],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "📋 최근 SNS 업로드 완료 내역",
                "게시 완료된 영상의 유튜브·인스타·페북 링크를 클릭해 바로 확인합니다.",
                ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.END,
                            controls=[
                                ft.OutlinedButton(
                                    text="🔄 내역 새로고침",
                                    height=30,
                                    on_click=lambda _: (_render_upload_history(), _notify("업로드 내역을 새로고침했습니다.")),
                                ),
                            ],
                        ),
                        upload_history_col,
                    ],
                ),
            ),
        ],
    )

    # --- Panel 1: 📸 현장 릴스 · 드라이브 ---
    panel_reels = ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.padding.only(left=12, right=12, bottom=16),
        controls=[
            _build_section_card(
                "📁 구글 드라이브 릴스 자동 감시 (폰에서 올리면 자동 완성!)",
                "폰으로 찍은 도장·대회 영상을 구글 드라이브 전용 폴더에 넣기만 하면 알아서 1~2부 편집·예약·원본 정리까지 끝냅니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Container(
                            padding=12,
                            border_radius=10,
                            bgcolor=ft.Colors.PINK_50,
                            border=ft.border.all(1, ft.Colors.PINK_200),
                            content=ft.Column(
                                spacing=4,
                                controls=[
                                    ft.Text("📱 스마트 파일명 자동 커스텀 & 편집창 자동 열기", size=13, weight=ft.FontWeight.BOLD, color=ft.Colors.PINK_900),
                                    ft.Text("1. 파일명에 선수·주제를 적으면 자동 맞춤 편집 (예: 여자대학일반부 밴텀급 홍 이예린선수 하이라이트.mp4)", size=12, color=ft.Colors.BLUE_GREY_900),
                                    ft.Text("2. 파일명에 특정 정보가 없으면(IMG_1234.mp4, 결승.mp4 등) 봇이 추측하지 않고 자동으로 [커스텀 편집창]이 열립니다.", size=12, color=ft.Colors.BLUE_GREY_900),
                                    ft.Text("3. 기본 1편 단편 제작 · 자동 업로드 OFF(대기함에서 직접 재생·확인 후 수동 업로드)", size=12, color=ft.Colors.BLUE_GREY_900),
                                ],
                            ),
                        ),
                        ft.Row(spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER, controls=[reel_drive_sw, reel_drive_parts_dd, reel_autosched_sw, reel_autopopup_sw, reel_autodel_sw]),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text("📤 드라이브 자동 업로드 채널:", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.PINK_900),
                                cb_drive_yt,
                                cb_drive_ig,
                                cb_drive_fb,
                            ],
                        ),
                        reel_drive_path_txt,
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.ElevatedButton(
                                    text="📂 릴스 폴더 열기",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    bgcolor=ft.Colors.PINK_700,
                                    color=ft.Colors.WHITE,
                                    on_click=lambda _: _open_path_or_notify(
                                        ensure_reel_drive_folder() or get_reel_drive_settings().get("folder", ""),
                                        "구글 드라이브 릴스 폴더",
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="📁 폴더 변경",
                                    icon=ft.Icons.DRIVE_FILE_MOVE,
                                    on_click=lambda _: _pick_folder(
                                        _apply_reel_drive_dir,
                                        prompt="구글 드라이브 릴스 전용 폴더 선택",
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="🔄 지금 바로 스캔",
                                    icon=ft.Icons.SYNC,
                                    on_click=_on_scan_reel_drive_now,
                                ),
                            ],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "🎬 PC 동영상으로 현장 릴스 직접 만들기",
                "PC에 저장된 도장·대회 영상을 골라 바로 20~30초 현장 릴스(1~2부)로 편집합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.ElevatedButton(
                                    text="🎥 도장 동영상 선택 (1~6개 · MP4/MOV)",
                                    icon=ft.Icons.VIDEO_LIBRARY,
                                    bgcolor=ft.Colors.BLUE_GREY_800,
                                    color=ft.Colors.WHITE,
                                    on_click=lambda _: _pick_files(
                                        _apply_inline_reel_videos,
                                        prompt="현장 릴스로 만들 도장 동영상을 선택하세요 (1~6개)",
                                        allowed_extensions=allowed_video_exts,
                                        allow_multiple=True,
                                    ),
                                ),
                                ft.TextButton("🗑️ 선택 비우기", on_click=_clear_inline_reel_videos),
                            ],
                        ),
                        inline_reel_files_txt,
                        inline_reel_memo_field,
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[inline_reel_preset_dd, inline_reel_dur_dd, inline_reel_focus_dd, inline_reel_parts_dd],
                        ),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text("📤 올릴 채널 선택:", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.PINK_900),
                                cb_reel_yt,
                                cb_reel_ig,
                                cb_reel_fb,
                            ],
                        ),
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                btn_reel_build,
                                btn_reel_play,
                                btn_reel_open_editor,
                                btn_reel_open_folder,
                                ft.OutlinedButton(
                                    text="📥 대기함에서 확인",
                                    on_click=lambda _: _select_subtab(0),
                                ),
                            ],
                        ),
                        reel_progress_bar,
                        inline_reel_status_txt,
                    ],
                ),
            ),
        ],
    )

    # --- Panel 2: 🎬 도장 AI 숏츠 (뉴스 기능 완전 분리됨) ---
    panel_studio = ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.padding.only(left=12, right=12, bottom=16),
        controls=[
            _build_section_card(
                "⚡ 빠른 시작 (도장 숏츠 제작)",
                "자동 블로그 글은 유튜브 전용으로, 밴드·도장 직접 제작 숏츠는 유튜브·인스타·페북 3곳 모두 올릴 수 있습니다.",
                ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.ElevatedButton(
                                    text="📝 블로그 정보글 → 숏츠 기획 (유튜브)",
                                    icon=ft.Icons.ARTICLE,
                                    bgcolor=ft.Colors.TEAL_700,
                                    color=ft.Colors.WHITE,
                                    on_click=_open_blog_to_shorts_dialog,
                                ),
                                ft.OutlinedButton(
                                    text="🌙 오늘 밴드 사진 → 숏츠 초안",
                                    on_click=_on_build_band_digest_now,
                                ),
                                ft.ElevatedButton(
                                    text="🎬 도장 숏츠 새 창 에디터",
                                    icon=ft.Icons.OPEN_IN_NEW,
                                    bgcolor=ft.Colors.INDIGO_700,
                                    color=ft.Colors.WHITE,
                                    on_click=_on_open_editor_window,
                                ),
                            ],
                        ),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[shorts_autosched_tab_sw, shorts_autopopup_tab_sw],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "① 주제 · 사진·영상 · 성우 · 배경음악 설정",
                "주제 칩을 누르거나 사진·영상을 고르면 테마·성우·BGM을 맞춰 숏츠를 제작합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        topic_chips_row,
                        ft.Row(
                            spacing=8,
                            controls=[
                                topic_field,
                                ft.ElevatedButton(
                                    text="🪄 주제 폴더 자동 불러오기",
                                    on_click=lambda _: _apply_topic_auto_match(topic_field.value or ""),
                                    bgcolor=ft.Colors.BLUE_GREY_700,
                                    color=ft.Colors.WHITE,
                                ),
                            ],
                        ),
                        folder_hint_text,
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.ElevatedButton(
                                    text="📷 사진·영상·움짤 선택",
                                    icon=ft.Icons.ADD_PHOTO_ALTERNATE,
                                    on_click=lambda _: _pick_files(
                                        _apply_picked_media_files,
                                        prompt="숏츠로 만들 사진·영상·GIF 움짤을 선택하세요",
                                        allowed_extensions=allowed_media_exts,
                                        allow_multiple=True,
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="📁 폴더 불러오기",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    on_click=lambda _: _pick_folder(
                                        _apply_picked_media_folder,
                                        prompt="숏츠로 만들 사진/영상 폴더 선택",
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="🎞️ 움짤·모션 폴더",
                                    icon=ft.Icons.MOVIE_FILTER,
                                    tooltip="전체 화면 1컷으로 자동 반영되는 도장 짧은 영상(MP4)·움짤(.gif) 폴더 (sns_motion_clips · 2~5초 추천)",
                                    on_click=lambda _: _open_path_or_notify(
                                        get_motion_clips_dir(create=True),
                                        "도장 전체화면 움짤·모션 폴더 (sns_motion_clips · 2~5초 MP4/GIF 넣기)",
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="✨ 리액션 스티커 폴더",
                                    icon=ft.Icons.AUTO_AWESOME,
                                    tooltip="화면 구석에 작게 얹는 내 리액션 움짤(.gif/.png) 폴더 (sns_custom_stickers) — 파일 넣으면 블로그 쇼츠에 우선 적용",
                                    on_click=lambda _: _open_path_or_notify(
                                        get_custom_stickers_dir(create=True),
                                        "내 리액션 스티커 폴더 (여기에 화면 구석용 .gif/.png 넣기)",
                                    ),
                                ),
                                ft.TextButton(text="🗑️ 비우기", on_click=_clear_media),
                            ],
                        ),
                        media_summary_text,
                        media_preview_chips,
                        memo_field,
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            controls=[theme_dropdown, pace_dropdown, blog_auto_dur_dd, blog_parts_dd, voice_dropdown, speech_rate_dd, series_field, ep_badge_text],
                        ),
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                bgm_dropdown,
                                preview_btn,
                                ft.OutlinedButton(
                                    text="🌐 유튜브 무료음원",
                                    on_click=lambda _: webbrowser.open(YOUTUBE_AUDIO_LIBRARY_URL),
                                ),
                                ft.OutlinedButton(
                                    text="🌐 Mixkit 무료음원",
                                    on_click=lambda _: webbrowser.open(MIXKIT_MUSIC_URL),
                                ),
                                ft.OutlinedButton(
                                    text="📥 다운로드 MP3",
                                    on_click=_on_import_downloads,
                                ),
                                ft.OutlinedButton(
                                    text="📂 내 BGM 폴더",
                                    icon=ft.Icons.LIBRARY_MUSIC,
                                    on_click=lambda _: _open_path_or_notify(get_user_bgm_dir(create=True), "BGM 폴더"),
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    tooltip="배경음악 목록 새로고침",
                                    on_click=_refresh_bgm_list,
                                ),
                            ],
                        ),
                        use_vision_checkbox,
                        ft.Row(spacing=10, wrap=True, controls=[btn_build_plan, btn_full_auto]),
                    ],
                ),
            ),
            _build_section_card(
                "② 10초 간편 수정 (세미 자동 편집기)",
                "훅 문구·자막(*강조*)·성우 대본을 빠르게 다듬고 렌더링합니다.",
                ft.Column(
                    [series_switcher_container, editor_empty_hint, editor_body],
                    spacing=8,
                ),
            ),
            _build_section_card(
                "③ 제작 진행 & 완성 영상 + 썸네일",
                "완성된 9:16 세로 영상과 커버 썸네일을 바로 재생·확인합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        progress_bar,
                        status_text,
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            controls=[btn_play_result, btn_view_thumb, btn_open_folder, btn_copy_meta],
                        ),
                    ],
                ),
            ),
        ],
    )

    # --- Panel 3: 🦁 라이온 소식·성장 뉴스 (도장 채널 · 0원 기본) / 📺 스포츠 팩트TV (별도 채널) ---
    dojo_news_header_box = ft.Container(
        visible=True,
        padding=14,
        border_radius=12,
        bgcolor=ft.Colors.TEAL_50,
        border=ft.border.all(1, ft.Colors.TEAL_200),
        content=ft.Column(
            spacing=6,
            controls=[
                ft.Text(
                    "🦁 라이온 소식 · 성장 뉴스 모드 (도장 채널 연동 · 편당 ~2원)",
                    size=14,
                    weight=ft.FontWeight.BOLD,
                    color=ft.Colors.TEAL_900,
                ),
                ft.Text(
                    "• 7:3 전략: 전국 아이 성장·체력·안전 정보(70%) + 양양군 체육회·학교·라이온 소식(30%)을 도장 유튜브(라이온체육관)로 발행합니다.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_900,
                ),
                ft.Text(
                    "• 무료 성우(0원) + 사자 앵커 오프닝(0원) + 아기사자 엔딩(0원) + AI 팩트 요약·카드 대본(편당 ~2원)으로 실속 있게 제작됩니다.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_900,
                ),
            ],
        ),
    )
    sports_fact_header_box = ft.Container(
        visible=False,
        padding=14,
        border_radius=12,
        bgcolor=ft.Colors.RED_50,
        border=ft.border.all(1, ft.Colors.RED_200),
        content=ft.Column(
            spacing=6,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    wrap=True,
                    spacing=8,
                    controls=[
                        ft.Text(
                            "📺 뉴스 · 이슈 전용 공간 (도장 채널과 완전 분리 · 관리자 전용)",
                            size=15,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.RED_900,
                        ),
                        ft.Row(
                            spacing=6,
                            wrap=True,
                            controls=[
                                ft.OutlinedButton(
                                    text="📂 완성 영상 폴더",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    height=32,
                                    on_click=lambda _: _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더"),
                                ),
                                ft.OutlinedButton(
                                    text="🔑 비번 변경",
                                    height=32,
                                    on_click=_open_change_news_pw_dialog,
                                ),
                                ft.OutlinedButton(
                                    text="🔒 다시 잠그기",
                                    height=32,
                                    on_click=_relock_news_tab,
                                ),
                            ],
                        ),
                    ],
                ),
                ft.Text(
                    "• 도장 채널(라이온체육관)과 계정이 완전히 분리되어 있으며, 뉴스 영상은 절대 도장 자동 업로드 대기함에 섞이지 않습니다.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_900,
                ),
                ft.Text(
                    "• 아래에서 뉴스 전용 유튜브 채널을 별도 연결하면, 완성된 뉴스 영상을 뉴스 채널로만 수동 업로드할 수 있습니다. (실수로 도장 채널 선택 시 자동 차단)",
                    size=12,
                    color=ft.Colors.BLUE_GREY_900,
                ),
                ft.Divider(height=6, color=ft.Colors.RED_100),
                ft.Row(
                    spacing=8,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        news_yt_chip,
                        ft.ElevatedButton(
                            text="🔗 뉴스 전용 유튜브 연결",
                            bgcolor=ft.Colors.RED_700,
                            color=ft.Colors.WHITE,
                            height=34,
                            on_click=_on_connect_news_yt_click,
                        ),
                        ft.OutlinedButton(
                            text="📂 다른 인증 JSON 선택",
                            height=34,
                            on_click=lambda _: _pick_files(
                                lambda paths: _connect_news_youtube_with_secret(paths[0]) if paths else None,
                                prompt="뉴스 전용 유튜브 client_secret.json 파일 선택",
                                allowed_extensions=["json"],
                                allow_multiple=False,
                            ),
                        ),
                        ft.TextButton("🔌 연결 해제", on_click=_on_disconnect_news_yt_click),
                    ],
                ),
            ],
        ),
    )
    sports_fact_queue_card = _build_section_card(
        "🗓️ 뉴스 전용 업로드 대기 · 예약함 (스포츠 팩트TV 전용)",
        "도장 대기함과 완전히 분리되어 있으며, 스포츠 팩트TV 전용 딜레이 시간에 맞춰 순서대로 자동 발행됩니다.",
        ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        ft.ElevatedButton(
                            text="🗓️ 뉴스 대기 전부 순서 예약",
                            icon=ft.Icons.SCHEDULE_SEND,
                            bgcolor=ft.Colors.RED_700,
                            color=ft.Colors.WHITE,
                            on_click=_on_schedule_all_news_pending,
                        ),
                        ft.OutlinedButton(
                            text="🔄 뉴스 대기함 새로고침",
                            height=34,
                            on_click=lambda _: (_render_news_draft_queue(), _notify("뉴스 대기함을 새로고침했습니다.")),
                        ),
                    ],
                ),
                news_draft_queue_col,
            ],
        ),
    )
    sports_fact_queue_card.visible = False
    btn_news_search = ft.ElevatedButton(
        text="🔍 양양·성장 뉴스 자동 검색",
        icon=ft.Icons.NEWSPAPER,
        bgcolor=ft.Colors.TEAL_700,
        color=ft.Colors.WHITE,
        on_click=_open_news_search_dialog,
    )
    dojo_news_opts_row = ft.Row(
        spacing=12,
        wrap=True,
        controls=[dojo_news_anchor_cb, dojo_news_use_ai_cb],
    )

    dojo_news_auto_sw = ft.Switch(
        label="🌅 매일 아침 자동 생성 ON (끄면 내가 직접 생성만)",
        value=bool(_init_dn_cfg.get("enabled", False)),
    )
    dojo_news_hour_dd = ft.Dropdown(
        label="아침 자동 생성 시간",
        width=155,
        dense=True,
        text_size=12,
        value=str(int(_init_dn_cfg.get("hour", 8))),
        options=[ft.dropdown.Option(str(h), f"매일 아침 {h:02d}시") for h in range(6, 13)],
    )
    dojo_news_upload_mode_dd = ft.Dropdown(
        label="성장 뉴스 업로드 방식",
        width=260,
        dense=True,
        text_size=12,
        value=str(_init_dn_cfg.get("upload_mode") or "review"),
        options=[
            ft.dropdown.Option("review", "👁️ 확인 후 내가 직접 업로드 (추천)"),
            ft.dropdown.Option("auto_schedule", "🤖 검수 없이 도장 유튜브 자동 예약"),
        ],
    )
    dojo_news_autopopup_sw = ft.Switch(
        label="🪟 아침 초안 생성 시 편집창 자동 열기",
        value=bool(_init_dn_cfg.get("auto_open_editor", True)),
    )

    def _on_dojo_news_auto_cfg_change(_e=None) -> None:
        saved = save_dojo_news_automation_settings(
            enabled=bool(dojo_news_auto_sw.value),
            hour=int(dojo_news_hour_dd.value or 8),
            upload_mode=str(dojo_news_upload_mode_dd.value or "review"),
            auto_open_editor=bool(dojo_news_autopopup_sw.value),
            use_ai=bool(dojo_news_use_ai_cb.value),
            use_anchor=bool(dojo_news_anchor_cb.value),
        )
        en_lbl = f"매일 아침 {saved['hour']:02d}시 자동 생성 ON" if saved["enabled"] else "직접 생성 모드"
        up_lbl = "도장 유튜브 자동 예약" if saved["upload_mode"] == "auto_schedule" else "확인 후 직접 업로드"
        _notify(f"🦁 성장 뉴스 설정 저장: {en_lbl} · {up_lbl}", ft.Colors.TEAL_700)

    dojo_news_auto_sw.on_change = _on_dojo_news_auto_cfg_change
    dojo_news_hour_dd.on_change = _on_dojo_news_auto_cfg_change
    dojo_news_upload_mode_dd.on_change = _on_dojo_news_auto_cfg_change
    dojo_news_autopopup_sw.on_change = _on_dojo_news_auto_cfg_change

    def _on_run_dojo_news_auto_now(_e=None) -> None:
        if _guard_busy():
            return
        news_progress_bar.visible = True
        news_progress_bar.value = None
        news_progress_bar.color = ft.Colors.TEAL_700
        news_status_text.value = "🦁 오늘의 라이온 성장 뉴스 기사를 자동 수집·기획 중 (0원)..."
        news_status_text.color = ft.Colors.TEAL_800
        _set_busy(True, "오늘 성장 뉴스 자동 생성 중...")

        def _bg_dn() -> None:
            try:
                res = build_daily_dojo_news_draft(force=True)
                if not res.get("created"):
                    reason = str(res.get("reason") or "새 안전한 기사를 찾지 못했습니다")
                    news_status_text.value = f"⚠️ 성장 뉴스 자동 생성 건너뜀 ({reason}). 아래에서 키워드로 직접 검색해 보세요."
                    news_status_text.color = ft.Colors.ORANGE_800
                    _notify("새 안전한 성장 뉴스 기사가 없어 건너뛰었습니다.", ft.Colors.ORANGE_700)
                    return
                sb = res.get("storyboard")
                did = str(res.get("draft_id") or "")
                picked_items = list(res.get("items") or [])
                first_title = str(picked_items[0].get("title") or "") if picked_items else ""
                bucket_lbl = "양양 지역 소식" if res.get("bucket") == "local" else "전국 성장 정보"
                if sb is not None:
                    state["news_series_storyboards"] = [sb]
                    state["news_active_series_idx"] = 0
                    state["news_storyboard"] = sb
                    state["news_episode_outputs"] = {}
                state["news_draft_ids"] = [did] if did else []
                if did:
                    state["seen_auto_popup_ids"].add(did)
                    mark_draft_popup_shown([did])
                est_sec = (
                    int(round(sum(float(s.duration or 0.0) for s in sb.scenes) + (3.0 if sb.render.append_subscribe_cta else 0.0)))
                    if sb is not None
                    else 0
                )
                news_overview_text.value = (
                    f"🦁 자동 생성 완료 ({bucket_lbl} · {res.get('query') or ''} · {len(sb.scenes)}컷 · 약 {est_sec}초)"
                    if sb is not None
                    else f"🦁 자동 생성 완료 ({bucket_lbl} · {res.get('query') or ''})"
                )
                _select_news_episode(0, skip_sync=True)
                _render_draft_queue()
                if res.get("scheduled"):
                    slot_s = str(res.get("scheduled_publish_at") or "")[5:16].replace("T", " ")
                    news_status_text.value = f"✅ [{bucket_lbl}] '{first_title[:36]}' 자동 생성 & 도장 유튜브 예약({slot_s}) 완료!"
                    _notify("🦁 성장 뉴스 자동 생성 & 자동 예약 완료!", ft.Colors.TEAL_700)
                else:
                    news_status_text.value = f"✅ [{bucket_lbl}] '{first_title[:36]}' 초안 생성 완료! 확인 후 업로드하거나 삭제하세요."
                    _notify("🦁 오늘 성장 뉴스 초안 1편 준비 완료!", ft.Colors.TEAL_700)
                    if bool(dojo_news_autopopup_sw.value) and run_bg_tasks and did:
                        launch_shorts_editor_window(
                            draft_id=did,
                            page=page,
                            editor_mode="shorts",
                        )
                news_status_text.color = ft.Colors.GREEN_800
            except Exception as ex:
                news_status_text.value = f"❌ 성장 뉴스 자동 생성 오류: {ex}"
                news_status_text.color = ft.Colors.RED_700
                _notify(f"성장 뉴스 자동 생성 오류: {ex}", ft.Colors.RED_700)
            finally:
                news_progress_bar.visible = False
                _set_busy(False)

        threading.Thread(target=_bg_dn, daemon=True).start()

    btn_dojo_news_auto_now = ft.ElevatedButton(
        text="🦁 오늘 성장 뉴스 지금 1편 자동 생성",
        icon=ft.Icons.AUTO_AWESOME,
        bgcolor=ft.Colors.TEAL_700,
        color=ft.Colors.WHITE,
        height=38,
        on_click=_on_run_dojo_news_auto_now,
    )
    dojo_news_auto_card = _build_section_card(
        "🌅 라이온 성장 뉴스 자동 생성 · 업로드 방식",
        "매일 아침 7:3 비율(전국 아이 성장정보 70% + 양양 체육·학교 소식 30%)로 0원 초안을 알아서 만들어 둡니다.",
        ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    spacing=10,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[dojo_news_auto_sw, dojo_news_hour_dd, dojo_news_upload_mode_dd],
                ),
                ft.Row(
                    spacing=10,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[dojo_news_autopopup_sw, btn_dojo_news_auto_now],
                ),
            ],
        ),
    )
    dojo_news_auto_card.visible = True
    sports_fact_policy_box = ft.Column(
        visible=False,
        spacing=6,
        controls=[
            ft.Divider(height=6, color=ft.Colors.RED_100),
            ft.Row(
                spacing=10,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[news_autosched_tab_sw, news_autopopup_tab_sw],
            ),
        ],
    )

    def _apply_news_mode_visibility(_e=None) -> None:
        is_dojo_m = _is_dojo_news_mode()
        dojo_news_header_box.visible = is_dojo_m
        dojo_news_auto_card.visible = is_dojo_m
        sports_fact_header_box.visible = not is_dojo_m
        sports_fact_queue_card.visible = not is_dojo_m
        sports_fact_policy_box.visible = not is_dojo_m
        dojo_news_opts_row.visible = is_dojo_m
        anonymize_checkbox.visible = not is_dojo_m
        transcribe_audio_checkbox.visible = not is_dojo_m
        btn_storyline_plan.visible = not is_dojo_m
        btn_news_search.text = "🔍 양양·성장 뉴스 자동 검색" if is_dojo_m else "🔍 합기도 뉴스 자동 검색"
        btn_news_search.bgcolor = ft.Colors.TEAL_700 if is_dojo_m else ft.Colors.RED_700
        btn_news_single_plan.text = "✨ 0원 라이온 성장 뉴스 기획" if is_dojo_m else "✨ 단편 뉴스 기획서 만들기"
        btn_news_render.text = "🎬 이 편 성장 뉴스 만들기" if is_dojo_m else "🎬 이 편 뉴스 영상 만들기 (로컬 저장 · 도장 업로드 안 함)"
        btn_news_render.bgcolor = ft.Colors.TEAL_700 if is_dojo_m else ft.Colors.RED_700
        btn_news_open_editor.text = "🦁 성장 뉴스 새 창 에디터" if is_dojo_m else "📰 뉴스 전용 새 창 에디터"
        btn_news_open_editor.bgcolor = ft.Colors.TEAL_700 if is_dojo_m else ft.Colors.RED_700
        btn_news_upload_yt.text = "🚀 도장 유튜브에 올리기" if is_dojo_m else "🚀 뉴스 전용 유튜브에 올리기"
        btn_news_upload_yt.bgcolor = ft.Colors.TEAL_700 if is_dojo_m else ft.Colors.RED_700
        news_progress_bar.color = ft.Colors.TEAL_700 if is_dojo_m else ft.Colors.RED_700
        if not state.get("news_storyboard"):
            news_status_text.value = (
                "🦁 라이온 성장 뉴스 모드입니다. 0원 오프라인 기획 후 도장 유튜브(라이온체육관)로 발행할 수 있습니다."
                if is_dojo_m
                else "뉴스 전용 공간입니다. 완성 영상은 로컬 폴더에만 저장되며 도장 채널에 자동 업로드되지 않습니다."
            )
            news_status_text.color = ft.Colors.TEAL_800 if is_dojo_m else ft.Colors.BLUE_GREY_700
        _refresh_news_media_summary()
        if is_dojo_m and news_voice_dd.value == news_default_voice and "female_bright" in VOICE_PROFILES:
            news_voice_dd.value = "female_bright"
        elif (not is_dojo_m) and news_voice_dd.value == "female_bright":
            news_voice_dd.value = news_default_voice
        _safe_update()

    news_workspace_mode_dd.on_change = _apply_news_mode_visibility
    anonymize_checkbox.visible = False
    transcribe_audio_checkbox.visible = False
    btn_storyline_plan.visible = False
    btn_news_single_plan.text = "✨ 0원 라이온 성장 뉴스 기획"
    btn_news_render.text = "🎬 이 편 성장 뉴스 만들기"
    btn_news_render.bgcolor = ft.Colors.TEAL_700
    btn_news_upload_yt.text = "🚀 도장 유튜브에 올리기"
    btn_news_upload_yt.bgcolor = ft.Colors.TEAL_700

    panel_news = ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.padding.only(left=12, right=12, bottom=16),
        controls=[
            ft.Container(
                padding=10,
                border_radius=10,
                bgcolor=ft.Colors.WHITE,
                border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
                content=ft.Row(
                    spacing=10,
                    wrap=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        news_workspace_mode_dd,
                        ft.OutlinedButton(
                            text="📂 완성 영상 폴더",
                            icon=ft.Icons.FOLDER_OPEN,
                            height=34,
                            on_click=lambda _: _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더"),
                        ),
                    ],
                ),
            ),
            dojo_news_header_box,
            dojo_news_auto_card,
            sports_fact_header_box,
            _build_section_card(
                "📰 뉴스 · 자료 수집 & 기획",
                "라이온 성장 뉴스(0원 · 도장 채널) 또는 스포츠 팩트TV(별도 채널)를 한곳에서 전환해 제작합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                btn_news_search,
                                ft.OutlinedButton(
                                    text="📂 사건·자료 폴더 분석",
                                    icon=ft.Icons.POLICY,
                                    on_click=lambda _: _pick_folder(
                                        _apply_picked_case_folder,
                                        prompt="뉴스/사건 자료 폴더 선택",
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="📷 뉴스 자료 사진·영상 추가",
                                    icon=ft.Icons.ADD_PHOTO_ALTERNATE,
                                    on_click=lambda _: _pick_files(
                                        _apply_picked_news_media,
                                        prompt="뉴스 영상에 쓸 사진·영상을 선택하세요",
                                        allowed_extensions=allowed_media_exts,
                                        allow_multiple=True,
                                    ),
                                ),
                                ft.TextButton("🗑️ 화면 초기화", on_click=_clear_news_workspace),
                            ],
                        ),
                        news_media_summary_txt,
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[news_series_field, news_voice_dd, news_speech_rate_dd, news_bgm_dd],
                        ),
                        dojo_news_opts_row,
                        news_memo_field,
                        anonymize_checkbox,
                        transcribe_audio_checkbox,
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[btn_storyline_plan, btn_news_single_plan],
                        ),
                        news_series_switcher,
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                btn_news_render,
                                btn_news_open_editor,
                                btn_news_play,
                                btn_news_thumb,
                                btn_news_open_folder,
                                btn_news_copy_meta,
                            ],
                        ),
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[news_yt_privacy_dd, btn_news_upload_yt],
                        ),
                        news_progress_bar,
                        news_status_text,
                        sports_fact_policy_box,
                    ],
                ),
            ),
            sports_fact_queue_card,
            _build_section_card(
                "🕵️ 제보함 (시청자 제보 댓글 모음)",
                "제보로 분류된 댓글은 자동 답글하지 않고 이 뉴스 전용 탭에만 따로 모아 관리합니다.",
                ft.Column(
                    spacing=8,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                news_tip_count_txt,
                                ft.OutlinedButton(
                                    text="🔄 제보함 새로고침",
                                    height=30,
                                    on_click=lambda _: (_render_news_tips(), _notify("제보함을 새로고침했습니다.")),
                                ),
                            ],
                        ),
                        news_tip_list_col,
                    ],
                ),
            ),
        ],
    )

    # --- Panel 4: ⚙️ 설정 · 계정 · 댓글 ---
    btn_news_yt_settings_connect = ft.OutlinedButton(
        text="📺 뉴스 유튜브 연결",
        on_click=_on_connect_news_yt_click,
        visible=bool(state.get("news_unlocked")),
    )
    btn_news_yt_settings_ref["btn"] = btn_news_yt_settings_connect

    panel_settings = ft.ListView(
        expand=True,
        spacing=12,
        padding=ft.padding.only(left=12, right=12, bottom=16),
        controls=[
            _build_section_card(
                "🔗 SNS 계정 연결 (유튜브 · 인스타 · 페북)",
                "연결된 유튜브·인스타·페북 계정을 한눈에 확인하고 자동 업로드와 AI 댓글 관리를 사용합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[yt_settings_chip, news_yt_settings_chip, ig_settings_chip, fb_settings_chip],
                        ),
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.OutlinedButton(
                                    text="🔗 유튜브 연결 (client_secret.json)",
                                    on_click=_on_connect_dojang_yt_click,
                                ),
                                btn_news_yt_settings_connect,
                                ft.OutlinedButton(
                                    text="🔗 인스타·페북 연동 (Meta 토큰)",
                                    on_click=_open_meta_connect_dialog,
                                ),
                            ],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "🛡️ 카테고리별 검수·자동 업로드 & 플랫폼별 예약 딜레이",
                "도장 숏츠·현장 릴스·뉴스 각각 '확인 후 직접 등록' vs '검수 없이 자동 예약'을 따로 고르고, 채널별 업로드 간격(딜레이)을 독립 설정합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Text("1) 카테고리별 승인 · 자동 창 열기 정책", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text("🎬 도장 숏츠", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.INDIGO_900, width=105),
                                shorts_mode_dd,
                                shorts_autopopup_sw,
                            ],
                        ),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text("📸 현장 릴스", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.PINK_900, width=105),
                                reel_mode_dd,
                                reel_autopopup_settings_sw,
                            ],
                        ),
                        news_policy_row,
                        ft.Divider(height=6, color=ft.Colors.BLUE_GREY_50),
                        ft.Text(
                            "2) 플랫폼·채널별 업로드 예약 딜레이 시간 (각 채널이 서로 방해하지 않고 독립 간격 적용)",
                            size=12,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.BLUE_GREY_900,
                        ),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[delay_dd_yt, delay_dd_yt_news, delay_dd_ig, delay_dd_fb],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "⚙️ 자동화 규칙 & 용량 정리",
                "자동 생성 시각, 쇼츠 기본 길이, 하루 업로드 한도, 채널 분리 규칙을 설정합니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[band_auto_sw, band_hour_dd, band_dur_dd],
                        ),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text("📝 블로그 자동 숏츠", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.INDIGO_900),
                                auto_dur_dd,
                                auto_blog_parts_dd,
                                auto_speech_rate_dd,
                                ft.Text("(도장 AI 숏츠 탭과 연동 · 25~30초 설정 시 AI가 핵심만 함축)", size=11, color=ft.Colors.BLUE_GREY_600),
                            ],
                        ),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[auto_pub_sw, daily_cap_dd, event_mode_sw],
                        ),
                        auto_route_sw,
                        ft.Divider(height=6, color=ft.Colors.BLUE_GREY_50),
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.OutlinedButton(
                                    text="🧹 임시·옛 영상 정리",
                                    icon=ft.Icons.CLEANING_SERVICES,
                                    on_click=_on_cleanup_storage_click,
                                ),
                                ft.OutlinedButton(
                                    text="📂 완성 영상 폴더 열기",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    on_click=lambda _: _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더"),
                                ),
                            ],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "✨ 리액션 GIF 스티커 · 도장 움짤 (0원)",
                "블로그 쇼츠 사진 컷 구석에 작게 얹는 리액션 스티커(.gif/.png)와 전체화면 움짤 폴더를 관리합니다.",
                ft.Column(
                    spacing=8,
                    controls=[
                        sw_stock_stickers,
                        ft.Text(
                            "• 전체화면 1컷 영상(2~5초 MP4/GIF 자동 반영): sns_motion_clips/   ·   • 구석 아이콘 스티커: sns_custom_stickers/",
                            size=11,
                            color=ft.Colors.BLUE_GREY_600,
                        ),
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            controls=[
                                ft.ElevatedButton(
                                    text="✨ 내 리액션 스티커 폴더 열기",
                                    icon=ft.Icons.AUTO_AWESOME,
                                    on_click=lambda _: _open_path_or_notify(
                                        get_custom_stickers_dir(create=True),
                                        "내 리액션 스티커 폴더 (화면 구석용 .gif/.png)",
                                    ),
                                ),
                                ft.OutlinedButton(
                                    text="🎞️ 전체화면 움짤·모션 폴더 열기",
                                    icon=ft.Icons.MOVIE_FILTER,
                                    on_click=lambda _: _open_path_or_notify(
                                        get_motion_clips_dir(create=True),
                                        "도장 전체화면 움짤·모션 폴더 (sns_motion_clips)",
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
            ),
            _build_section_card(
                "🔔 댓글함 (내가 봐야 할 댓글 · 답글·좋아요 완료 분리)",
                "유튜브 일반 댓글은 AI가 사실 기반으로 맞춤 답글하고, 인스타·페북 일반 댓글은 자동 좋아요만(답글 OFF) 남깁니다. 항의·논쟁·애매한 댓글은 절대 지어내지 않고 [🔔 내가 봐야 할 댓글] 탭에 모아드립니다.",
                ft.Column(
                    spacing=10,
                    controls=[
                        comment_counts_text,
                        cb_auto_sync_comments,
                        ft.Column(spacing=2, controls=[cb_auto_green, cb_auto_like_meta, cb_auto_reply_meta, cb_auto_red]),
                        ft.Row(
                            spacing=10,
                            wrap=True,
                            controls=[
                                ft.ElevatedButton(
                                    text="🔄 새 댓글 가져오기 + 좋아요 · 답글 실행",
                                    icon=ft.Icons.FORUM,
                                    bgcolor=ft.Colors.TEAL_700,
                                    color=ft.Colors.WHITE,
                                    on_click=_on_sync_comments,
                                ),
                            ],
                        ),
                        comment_tab_row,
                        comment_plat_filter_row,
                        comment_status_text,
                        comment_inbox_col,
                    ],
                ),
            ),
        ],
    )

    subtab_panels.extend([panel_queue, panel_reels, panel_studio, panel_news, panel_settings])

    # --- Compact Top Bar + 5 Sub-Tab Pill Buttons ---
    nav_specs = [
        "📥 대기함 · 예약",
        "📸 현장 릴스 · 드라이브",
        "🎬 도장 AI 숏츠",
        "📰 뉴스 · 제보" if state.get("news_unlocked") else "🔒 뉴스 · 제보",
        "⚙️ 설정 · 계정 · 댓글",
    ]
    for idx_tab, lbl in enumerate(nav_specs):
        nav_buttons.append(
            ft.ElevatedButton(
                text=lbl,
                height=38,
                bgcolor=ft.Colors.TEAL_700 if idx_tab == 0 else ft.Colors.WHITE,
                color=(
                    ft.Colors.WHITE
                    if idx_tab == 0
                    else (ft.Colors.RED_800 if idx_tab == 3 else ft.Colors.BLUE_GREY_800)
                ),
                on_click=lambda _, target_idx=idx_tab: _select_subtab(target_idx),
            )
        )

    btn_top_shorts_editor = ft.ElevatedButton(
        text="🎬 숏츠 새 창",
        icon=ft.Icons.OPEN_IN_NEW,
        bgcolor=ft.Colors.INDIGO_700,
        color=ft.Colors.WHITE,
        height=34,
        on_click=_on_open_editor_window,
    )
    btn_top_reel_editor = ft.ElevatedButton(
        text="📸 릴스 새 창",
        icon=ft.Icons.OPEN_IN_NEW,
        bgcolor=ft.Colors.PINK_700,
        color=ft.Colors.WHITE,
        height=34,
        on_click=_on_open_reel_editor_window,
    )
    btn_top_news_editor = ft.ElevatedButton(
        text="📰 뉴스 새 창",
        icon=ft.Icons.OPEN_IN_NEW,
        bgcolor=ft.Colors.RED_700,
        color=ft.Colors.WHITE,
        height=34,
        visible=bool(state.get("news_unlocked")),
        on_click=_on_news_open_editor,
    )
    news_only_controls.append(btn_top_news_editor)

    top_header_and_nav = ft.Container(
        padding=ft.padding.symmetric(horizontal=14, vertical=10),
        bgcolor=ft.Colors.TEAL_50,
        border=ft.border.only(bottom=ft.BorderSide(1, ft.Colors.TEAL_200)),
        content=ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    wrap=True,
                    spacing=8,
                    controls=[
                        ft.Row(
                            spacing=8,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Text(
                                    "🎬 라이온 숏츠·릴스 스튜디오",
                                    size=16,
                                    weight=ft.FontWeight.BOLD,
                                    color=ft.Colors.TEAL_900,
                                ),
                                yt_status_chip,
                                news_yt_status_chip,
                                ig_status_chip,
                                fb_status_chip,
                                comment_alert_chip,
                            ],
                        ),
                        ft.Row(
                            spacing=6,
                            wrap=True,
                            controls=[
                                btn_top_shorts_editor,
                                btn_top_reel_editor,
                                btn_top_news_editor,
                                ft.OutlinedButton(
                                    text="📂 완성 폴더",
                                    icon=ft.Icons.FOLDER_OPEN,
                                    height=34,
                                    on_click=lambda _: _open_path_or_notify(_get_sns_outputs_dir(), "완성 영상 폴더"),
                                ),
                            ],
                        ),
                    ],
                ),
                ft.Row(spacing=8, wrap=True, controls=nav_buttons),
            ],
        ),
    )

    # Record pre-existing draft IDs at startup so restarting never spams auto-popup editor windows
    try:
        _boot_queue = load_draft_queue()
        state["seen_needs_setup_ids"] = {
            str(d.get("draft_id") or "")
            for d in _boot_queue
            if d.get("status") == "needs_setup" and d.get("draft_id")
        }
        state["seen_auto_popup_ids"] = {
            str(d.get("draft_id") or "")
            for d in _boot_queue
            if d.get("draft_id")
        }
    except Exception:
        state["seen_needs_setup_ids"] = set()
        state["seen_auto_popup_ids"] = set()

    try:
        state["seen_comment_ids"] = {
            f"{str(it.get('platform') or '').lower()}:{it.get('comment_id') or ''}"
            for it in load_comment_inbox()
            if it.get("comment_id")
        }
    except Exception:
        state["seen_comment_ids"] = set()

    # Initial population
    _refresh_sns_status_badges()
    _refresh_queue_pacing_summary()
    _render_draft_queue()
    _render_news_draft_queue()
    _render_upload_history()
    _render_comment_inbox()
    subtab_host.content = subtab_panels[0]

    if run_bg_tasks:
        try:
            threading.Thread(target=cleanup_sns_storage, kwargs={"aggressive": False}, daemon=True).start()
        except Exception:
            pass
        try:
            ensure_sns_publish_daemon_started()
        except Exception:
            pass

    def _start_studio_auto_refresh() -> None:
        page_ref = weakref.ref(page)
        watched = {
            "queue": _get_draft_queue_path(),
            "history": get_upload_history_path(),
            "creds": get_sns_credentials_path(),
            "comments": _get_comment_inbox_path(),
            "tips": _get_tip_queue_path(),
        }

        def _file_sig(path: str) -> tuple[int, int]:
            try:
                st = os.stat(path)
                return (int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
            except OSError:
                return (0, 0)

        prev_sigs = {k: _file_sig(p) for k, p in watched.items()}

        def _poll() -> None:
            while True:
                time.sleep(15.0)
                pg = page_ref()
                if pg is None:
                    break
                if state.get("busy"):
                    continue
                try:
                    cur_sigs = {k: _file_sig(p) for k, p in watched.items()}
                    if cur_sigs["queue"] != prev_sigs["queue"]:
                        prev_sigs["queue"] = cur_sigs["queue"]
                        _render_draft_queue()
                        _render_news_draft_queue()
                        try:
                            live_q = load_draft_queue()
                            new_setup = [
                                str(d.get("draft_id") or "")
                                for d in live_q
                                if d.get("status") == "needs_setup"
                                and d.get("draft_id")
                                and str(d.get("draft_id") or "") not in state["seen_needs_setup_ids"]
                            ]
                            if new_setup:
                                for sid in new_setup:
                                    state["seen_needs_setup_ids"].add(sid)
                                    state["seen_auto_popup_ids"].add(sid)
                                mark_draft_popup_shown(new_setup)
                                _notify(
                                    "⚙️ 구글 드라이브에 커스텀 설정이 필요한 새 영상이 감지되어 릴스 편집창을 엽니다!",
                                    ft.Colors.PINK_700,
                                )
                                launch_shorts_editor_window(
                                    draft_id=new_setup[0],
                                    page=pg,
                                    editor_mode="reel",
                                )
                            else:
                                pols = get_track_publish_policies()
                                opened_one = False
                                for d in live_q:
                                    did_v = str(d.get("draft_id") or "").strip()
                                    if not did_v or did_v in state["seen_auto_popup_ids"]:
                                        continue
                                    state["seen_auto_popup_ids"].add(did_v)
                                    if (
                                        opened_one
                                        or d.get("status") != "pending_approval"
                                        or bool(d.get("editor_popup_shown"))
                                        or was_draft_popup_shown(did_v)
                                    ):
                                        continue
                                    src_v = str(d.get("source_type") or "").strip().lower()
                                    if src_v in ("field_reel", "drive_reel"):
                                        tr_key = "reel"
                                    elif src_v == "news":
                                        if not state.get("news_unlocked"):
                                            continue
                                        tr_key = "news"
                                    elif src_v == "dojo_news":
                                        dn_cfg = get_dojo_news_automation_settings()
                                        if dn_cfg.get("upload_mode") == "review" and dn_cfg.get("auto_open_editor", True):
                                            mark_draft_popup_shown([did_v])
                                            _notify("🪟 새 [라이온 성장 뉴스] 초안이 도착해 편집창을 엽니다!", ft.Colors.TEAL_700)
                                            launch_shorts_editor_window(
                                                draft_id=did_v,
                                                page=pg,
                                                editor_mode="shorts",
                                            )
                                            opened_one = True
                                        continue
                                    elif src_v in ("blog", "band_daily"):
                                        tr_key = "shorts"
                                    else:
                                        continue
                                    tr_pol = pols.get(tr_key, {})
                                    if tr_pol.get("upload_mode") == "review" and tr_pol.get("auto_open_editor", True):
                                        mark_draft_popup_shown([did_v])
                                        tr_lbl = {"shorts": "도장 숏츠", "reel": "현장 릴스", "news": "뉴스"}[tr_key]
                                        tr_col = {"shorts": ft.Colors.INDIGO_700, "reel": ft.Colors.PINK_700, "news": ft.Colors.RED_700}[tr_key]
                                        _notify(f"🪟 새 [{tr_lbl}] 초안이 도착해 전용 편집창을 엽니다!", tr_col)
                                        launch_shorts_editor_window(
                                            draft_id=did_v,
                                            page=pg,
                                            editor_mode=tr_key,
                                        )
                                        opened_one = True
                        except Exception:
                            pass
                    if cur_sigs["history"] != prev_sigs["history"]:
                        prev_sigs["history"] = cur_sigs["history"]
                        _render_upload_history()
                    if cur_sigs["creds"] != prev_sigs["creds"]:
                        prev_sigs["creds"] = cur_sigs["creds"]
                        _refresh_sns_status_badges()
                    if cur_sigs["comments"] != prev_sigs["comments"]:
                        prev_sigs["comments"] = cur_sigs["comments"]
                        live_comments = load_comment_inbox()
                        new_by_plat: Dict[str, int] = {}
                        for it in live_comments:
                            ck = f"{str(it.get('platform') or '').lower()}:{it.get('comment_id') or ''}"
                            if it.get("comment_id") and ck not in state["seen_comment_ids"]:
                                state["seen_comment_ids"].add(ck)
                                pk = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}.get(
                                    str(it.get("platform") or "").lower(), "SNS"
                                )
                                new_by_plat[pk] = new_by_plat.get(pk, 0) + 1
                        if new_by_plat:
                            new_sum = " · ".join(f"{k} {v}건" for k, v in new_by_plat.items())
                            _notify(
                                f"🔔 새 댓글 도착! ({new_sum}) — 설정·댓글 탭에서 확인하세요",
                                ft.Colors.DEEP_ORANGE_700,
                            )
                        if state.get("active_subtab") != 4 or state.get("comment_tab") == "replied" or len(comment_inbox_col.controls) <= 1:
                            _render_comment_inbox()
                        else:
                            sm_c = get_comment_notification_summary()
                            state["must_see_count"] = int(sm_c.get("total_must_see") or 0)
                            _refresh_subtab_labels()
                            if isinstance(controller, dict) and callable(controller.get("refresh_global_comment_badge")):
                                try:
                                    controller["refresh_global_comment_badge"]()
                                except Exception:
                                    pass
                            _safe_update()
                    if cur_sigs["tips"] != prev_sigs["tips"]:
                        prev_sigs["tips"] = cur_sigs["tips"]
                        _render_news_tips()
                except Exception:
                    break

        threading.Thread(target=_poll, name="sns-studio-ui-sync", daemon=True).start()

    if run_bg_tasks:
        try:
            _start_studio_auto_refresh()
        except Exception:
            pass

    if isinstance(controller, dict):
        controller["refresh_drafts"] = _render_draft_queue
        controller["refresh_badges"] = _refresh_sns_status_badges
        controller["refresh_upload_history"] = _render_upload_history
        controller["select_subtab"] = _select_subtab
        controller["open_comments_tab"] = lambda: (_select_subtab(4), _select_comment_tab("must_see"))

    return ft.Column(
        expand=True,
        spacing=10,
        controls=[top_header_and_nav, subtab_host],
    )


def _standalone_main(page: ft.Page) -> None:
    page.title = "라이온 숏츠·릴스 스튜디오 (v2.0)"
    page.window.width = 1040
    page.window.height = 880
    page.bgcolor = ft.Colors.BLUE_GREY_50
    page.add(build_shorts_studio_tab(page))


if __name__ == "__main__":
    ft.app(target=_standalone_main)
