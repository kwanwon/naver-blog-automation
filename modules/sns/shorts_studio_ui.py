# -*- coding: utf-8 -*-
"""Beginner-friendly Flet UI for the v2.0 Shorts Studio (Semi-Auto & Full-Auto)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Any, Dict, List, Optional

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
    approve_and_publish_draft,
    dismiss_draft,
    enqueue_shorts_draft,
    load_draft_queue,
    plan_blog_to_shorts,
)
from modules.sns.shorts_editor_window import launch_shorts_editor_window, open_blog_shorts_series_popup
from modules.sns.comment_manager import (
    load_comment_inbox,
    load_tip_queue,
    mark_comment_resolved,
    mark_tip_status,
    send_manual_reply,
    sync_and_triage_comments,
)
from modules.sns.media_utils import (
    IMAGE_EXTS,
    VIDEO_EXTS,
    expand_media_inputs,
    load_default_outro_config,
)
from modules.sns.meta_uploader import connect_meta_account
from modules.sns.models import SceneItem, ShortsStoryboard
from modules.sns.news_researcher import (
    PRESET_NEWS_QUERIES,
    anonymize_storyboard,
    load_case_folder,
    plan_case_storyline,
    search_hapkido_news,
)
from modules.sns.shorts_pipeline import build_storyboard, render_storyboard, resolve_bgm_selection
from modules.sns.sns_copywriter import _resolve_api_keys
from modules.sns.sns_dispatcher import publish_video_to_platforms
from modules.sns.storage_cleanup import cleanup_sns_storage
from modules.sns.token_store import get_connection_status
from modules.sns.topic_matcher import TOPIC_PRESETS, get_next_episode_number, match_topic_media
from modules.sns.two_track_automator import (
    build_daily_band_digest_draft,
    get_band_digest_settings,
    save_band_digest_settings,
)
from modules.sns.tts_narrator import VOICE_PROFILES
from modules.sns.youtube_uploader import connect_youtube_account
from utils.path_utils import get_app_data_dir

_THEME_OPTIONS = [
    ("action", "⚡ 파워 액션 (낙법·발차기·줄넘기)"),
    ("news", "🔥 이슈·뉴스 (합기도 뉴스·브리핑)"),
    ("kids", "🎉 키즈·활기 (레크레이션·도장 홍보)"),
    ("series", "📚 시리즈·티칭 (단계별 교육·EP)"),
]

_PACE_OPTIONS = [
    ("fast", "⚡ 숏폼 임팩트 (15~22초)"),
    ("standard", "✅ 표준 (22~32초 · 추천)"),
    ("teaching", "📚 티칭·정보 (40~60초)"),
    ("news", "📰 뉴스·심층 (60~85초)"),
]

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

    def play(self, audio_path: str, on_done=None) -> None:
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
                        ft.Text(title, size=16, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900),
                        ft.Text(subtitle, size=12, color=ft.Colors.BLUE_GREY_600),
                    ],
                    spacing=2,
                ),
                ft.Divider(height=12, color=ft.Colors.BLUE_GREY_50),
                body,
            ],
            spacing=10,
        ),
    )


def build_shorts_studio_tab(page: ft.Page, controller: Optional[Dict[str, Any]] = None) -> ft.Control:
    """Build the isolated v2.0 Shorts Studio UI tab (Semi-Auto & Full-Auto)."""
    try:
        ensure_default_bgms()
    except Exception as bgm_init_err:
        print(f"[Step 1] [ShortsStudio] 기본 BGM 초기화 건너뜀: {bgm_init_err}")
    audio_player = _AudioPreviewPlayer()
    default_outro = load_default_outro_config()
    default_outro.enabled = False

    state: Dict[str, object] = {
        "media_paths": [],
        "storyboard": None,
        "case_folder_path": "",
        "series_storyboards": [],
        "active_series_idx": 0,
        "last_output_mp4": "",
        "last_thumb_jpg": "",
        "busy": False,
        "bgm_catalog": list_bgm_catalog(),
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

    # --- Step 1 Controls ---
    topic_field = ft.TextField(
        label="주제 (예: 낙법, 음악 줄넘기, 합기도 뉴스)",
        hint_text="주제를 입력하거나 위 칩을 누르고 [폴더 자동 불러오기]를 누르세요",
        expand=True,
        text_size=13,
    )

    series_field = ft.TextField(
        label="시리즈 이름 (선택 · 비우면 단편)",
        hint_text="예: 낙법 마스터, 합기도 뉴스",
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

    theme_dropdown = ft.Dropdown(
        label="시각 테마",
        value="action",
        width=260,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _THEME_OPTIONS],
        text_size=13,
    )
    pace_dropdown = ft.Dropdown(
        label="영상 길이 템포",
        value="standard",
        width=240,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _PACE_OPTIONS],
        text_size=13,
    )
    default_voice = "female_bright"
    voice_dropdown = ft.Dropdown(
        label="AI 성우 목소리 (기본 무료 0원 · 유료 초실사 선택 가능)",
        value=default_voice,
        width=310,
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _VOICE_OPTIONS],
        text_size=13,
    )
    anonymize_checkbox = ft.Checkbox(
        label="🛡️ 실명 익명화 보호 모드 (뉴스·제보 영상 시 학생·제보자·실명 자동 비공개 · 법적 안전)",
        value=True,
    )
    transcribe_audio_checkbox = ft.Checkbox(
        label="🎙️ 사건 폴더 내 녹취(.m4a/.mp3) 자동 듣기·전사 (최초 1회 약 25원 · 캐시 재사용)",
        value=True,
    )
    folder_hint_text = ft.Text(
        "📁 기본 스캔 폴더: 문서/블로그자동화_데이터/(자동포스팅용블로그-카페사진폴더 · 밴드사진폴더) — 바탕화면 임의 스캔 없음",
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
        label="현장 한 줄 메모 / 뉴스 핵심 내용",
        hint_text="예: 초등학생이 넘어져도 안 다치는 비결, 또는 합기도 공청회 핵심 쟁점 3가지",
        multiline=True,
        min_lines=1,
        max_lines=2,
        text_size=13,
    )

    def _build_bgm_options() -> List[ft.dropdown.Option]:
        opts = [ft.dropdown.Option("auto", "🎵 자동 랜덤 추천 (최근 곡 제외 · 안 겹침)")]
        for item in state["bgm_catalog"]:  # type: ignore[index]
            opts.append(ft.dropdown.Option(item["path"], item["label"]))
        opts.append(ft.dropdown.Option("none", "🔇 배경음악 없음 (성우/현장음만)"))
        return opts

    bgm_dropdown = ft.Dropdown(
        label="배경음악 (저작권 안심 무료)",
        value="auto",
        width=320,
        options=_build_bgm_options(),
        text_size=13,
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
        valid_keys = {opt.key for opt in bgm_dropdown.options}
        if bgm_dropdown.value not in valid_keys:
            bgm_dropdown.value = "auto"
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
        paths: List[str] = state["media_paths"]  # type: ignore[assignment]
        if not paths:
            media_summary_text.value = "아직 선택된 사진·영상이 없습니다. 주제 칩을 누르거나 직접 골라주세요."
            media_summary_text.color = ft.Colors.BLUE_GREY_700
            media_preview_chips.controls = []
            _safe_update()
            return

        img_cnt = sum(1 for p in paths if os.path.splitext(p)[1].lower() in IMAGE_EXTS)
        vid_cnt = sum(1 for p in paths if os.path.splitext(p)[1].lower() in VIDEO_EXTS)
        media_summary_text.value = f"✅ 총 {len(paths)}개 선택됨 (사진 {img_cnt}장 · 영상 {vid_cnt}개 · 안 쓴 자료 우선 매칭)"
        media_summary_text.color = ft.Colors.TEAL_800

        chips: List[ft.Control] = []
        for idx, p in enumerate(paths[:8]):
            is_vid = os.path.splitext(p)[1].lower() in VIDEO_EXTS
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
        theme_dropdown.value = res.get("recommended_theme", "action")
        pace_dropdown.value = res.get("recommended_pace", "standard")
        voice_dropdown.value = res.get("recommended_voice", "female_bright")

        if clean in ("합기도 뉴스", "라이온 티칭") or theme_dropdown.value in ("news", "series"):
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
        ],
    )

    def _on_files_picked(e: ft.FilePickerResultEvent) -> None:
        if not e.files:
            return
        picked = [f.path for f in e.files if getattr(f, "path", None)]
        state["media_paths"] = expand_media_inputs(list(state["media_paths"]) + picked)  # type: ignore[arg-type]
        _refresh_media_summary()

    def _on_folder_picked(e: ft.FilePickerResultEvent) -> None:
        if not e.path:
            return
        picked_dir = e.path
        state["media_paths"] = expand_media_inputs(list(state["media_paths"]) + [picked_dir])  # type: ignore[arg-type]
        _refresh_media_summary()

    def _on_case_folder_picked(e: ft.FilePickerResultEvent) -> None:
        if not e.path:
            return
        try:
            state["case_folder_path"] = e.path
            case_info = load_case_folder(e.path, transcribe_audio=False)
            doc_summary = str(case_info.get("summary_text") or "").strip()
            media = list(case_info.get("media_paths") or [])
            audios = list(case_info.get("audio_files") or [])
            if doc_summary:
                memo_field.value = doc_summary[:1800]
            if media:
                state["media_paths"] = media[:12]
                _refresh_media_summary()
            theme_dropdown.value = "news"
            pace_dropdown.value = "news"
            voice_dropdown.value = default_voice
            anonymize_checkbox.value = True
            if not (series_field.value or "").strip():
                series_field.value = os.path.basename(os.path.realpath(e.path)) or "합기도 뉴스"
                _on_series_change()
            _safe_update()
            _notify(
                f"사건 폴더 스캔 완료: 문서 {len(case_info.get('documents') or [])}건 · "
                f"녹취 {len(audios)}건 · 자료 {len(media)}개 ([AI 스토리라인 자동 기획]을 눌러주세요)",
                ft.Colors.TEAL_700,
            )
        except Exception as ex:
            _notify(f"자료 폴더 불러오기 오류: {ex}", ft.Colors.RED_700)

    def _on_yt_secret_picked(e: ft.FilePickerResultEvent) -> None:
        if not e.files:
            return
        secret_path = getattr(e.files[0], "path", "") or ""
        if not secret_path:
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

    def _on_mp4_picked(e: ft.FilePickerResultEvent) -> None:
        if not e.files:
            return
        picked_mp4 = getattr(e.files[0], "path", "") or ""
        if not picked_mp4 or not os.path.isfile(picked_mp4):
            return
        state["last_output_mp4"] = picked_mp4
        base_stem = os.path.splitext(os.path.basename(picked_mp4))[0].replace("_", " ").strip()
        if not (upload_title_field.value or "").strip():
            upload_title_field.value = f"{base_stem} #Shorts" if base_stem else "라이온 합기도 숏츠 #Shorts"
        selected_mp4_text.value = f"🎬 업로드 대기 영상: {os.path.basename(picked_mp4)}"
        selected_mp4_text.color = ft.Colors.BLUE_800
        _safe_update()
        _notify(f"MP4 불러오기 완료: {os.path.basename(picked_mp4)}")

    media_file_picker = ft.FilePicker(on_result=_on_files_picked)
    media_folder_picker = ft.FilePicker(on_result=_on_folder_picked)
    case_folder_picker = ft.FilePicker(on_result=_on_case_folder_picked)
    yt_secret_picker = ft.FilePicker(on_result=_on_yt_secret_picked)
    mp4_file_picker = ft.FilePicker(on_result=_on_mp4_picked)
    try:
        page.overlay.append(media_file_picker)
        page.overlay.append(media_folder_picker)
        page.overlay.append(case_folder_picker)
        page.overlay.append(yt_secret_picker)
        page.overlay.append(mp4_file_picker)
    except Exception:
        pass

    def _open_news_search_dialog(_e=None) -> None:
        news_query_field = ft.TextField(
            label="검색어",
            value=PRESET_NEWS_QUERIES[0],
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
                    items = search_hapkido_news(q, max_items=8)
                    if not items:
                        news_status.value = "검색 결과가 없습니다. 다른 키워드로 시도해 보세요."
                    else:
                        news_status.value = f"✅ {len(items)}건 찾음 · 대본에 반영할 기사를 체크하세요."
                        for it in items:
                            cb = ft.Checkbox(
                                label=f"[{it['source']}] {it['title']}",
                                value=(len(found_checks) < 2),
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
            summary_lines = [f"- [{it['source']}] {it['title']}: {it['summary']}" for it in picked]
            memo_field.value = "\n".join(summary_lines)[:1800]
            theme_dropdown.value = "news"
            pace_dropdown.value = "news"
            voice_dropdown.value = default_voice
            anonymize_checkbox.value = True
            if not (series_field.value or "").strip():
                series_field.value = "합기도 뉴스"
                _on_series_change()
            dlg.open = False
            _safe_update()
            _notify(f"선택한 기사 {len(picked)}건을 뉴스 대본 메모에 반영했습니다!")

        preset_row = ft.Row(
            wrap=True,
            spacing=6,
            controls=[
                ft.OutlinedButton(text=pq, on_click=lambda _, q=pq: _do_search(q))
                for pq in PRESET_NEWS_QUERIES
            ],
        )
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("📰 합기도 뉴스 자동 검색", weight=ft.FontWeight.BOLD),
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
                ft.TextButton("닫기", on_click=lambda _: (setattr(dlg, "open", False), _safe_update())),
                ft.ElevatedButton(
                    "선택 기사 반영",
                    bgcolor=ft.Colors.TEAL_700,
                    color=ft.Colors.WHITE,
                    on_click=_apply_selected,
                ),
            ],
        )
        try:
            page.open(dlg)
        except Exception:
            page.dialog = dlg
            dlg.open = True
            _safe_update()
        _do_search(PRESET_NEWS_QUERIES[0])

    allowed_media_exts = sorted(ext.lstrip(".") for ext in (IMAGE_EXTS | VIDEO_EXTS))

    def _open_blog_to_shorts_dialog(_e=None) -> None:
        from modules.sns.visual_cards import get_ai_illustration_budget_status, set_ai_illustration_enabled

        budget_st = get_ai_illustration_budget_status()
        b_title = ft.TextField(label="블로그 정보성 글 제목", hint_text="예: 초등학생 바른 자세와 키 성장 습관 3가지", text_size=13)
        b_body = ft.TextField(
            label="블로그 본문 붙여넣기 (길이에 따라 1~2부 · 약 1분 풍성 분할)",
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
        cb_queue_draft = ft.Checkbox(label="생성 후 Step 4 승인 대기 숏츠함에도 함께 저장", value=True)
        dlg_msg = ft.Text(
            "본문 분량과 도장 사진을 매칭해 55~62초(약 1분) 풍성한 1~2부 + 인포그래픽 카드를 자동 작성합니다.",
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
                        media_paths=list(state.get("media_paths") or []) or None,  # type: ignore[arg-type]
                        voice_style=str(voice_dropdown.value or default_voice),
                        use_ai=True,
                        allow_ai_illustration=bool(cb_ai_illust.value),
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
                        _render_draft_queue()
                    series_overview_text.value = (
                        f"📝 블로그 → 숏츠 기획: 총 {len(sbs)}부작 ({res.get('reason', '')})"
                    )
                    _select_series_episode(0, skip_sync=True)
                    dlg.open = False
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
                    controls=[b_title, b_body, cb_ai_illust, cb_queue_draft, dlg_msg],
                ),
            ),
            actions=[
                ft.TextButton("닫기", on_click=lambda _: (setattr(dlg, "open", False), _safe_update())),
                ft.ElevatedButton("✨ 숏츠 기획 생성", bgcolor=ft.Colors.TEAL_700, color=ft.Colors.WHITE, on_click=_plan_now),
            ],
        )
        try:
            page.open(dlg)
        except Exception:
            page.dialog = dlg
            dlg.open = True
            _safe_update()

    def _on_open_editor_window(_e=None) -> None:
        sb = _sync_editor_back_to_storyboard()
        series_sbs = list(state.get("series_storyboards") or [])  # type: ignore[arg-type]
        if sb is None and not series_sbs:
            pending = [d for d in load_draft_queue() if d.get("status") in ("pending_approval", "failed")]
            if pending:
                launch_shorts_editor_window(draft_id=str(pending[0].get("draft_id") or ""), page=page)
                return
        launch_shorts_editor_window(storyboard=sb, series_storyboards=series_sbs or None, page=page)

    def _on_test_blog_popup(_e=None) -> None:
        if state["busy"]:
            return
        _set_busy(True, "🧪 블로그 → 숏츠 시리즈 팝업 샘플 생성 중...")

        def _bg() -> None:
            try:
                sample_title = "초등학생 거북목 예방과 바른 자세 습관 3가지"
                sample_dojo = (default_outro.dojang_name or "우리 체육관").strip()
                sample_body = (
                    "1. 스마트폰과 태블릿 사용 시간이 길어지면서 초등학생 거북목과 굽은 어깨가 빠르게 늘고 있습니다.\n"
                    "2. 첫째, 30분 집중 후에는 반드시 3분간 목과 어깨를 펴는 스트레칭을 함께 해주세요.\n"
                    "3. 둘째, 전신 낙법과 하체 중심 균형 운동은 코어 근육을 길러 척추 정렬을 바로잡는 데 큰 도움이 됩니다.\n"
                    f"4. 셋째, {sample_dojo}에서는 아이 눈높이에 맞춘 바른 자세·기초 체력 프로그램을 매일 지도하고 있습니다."
                )
                res = plan_blog_to_shorts(
                    title=sample_title,
                    body=sample_body,
                    media_paths=list(state.get("media_paths") or []) or None,  # type: ignore[arg-type]
                    voice_style=str(voice_dropdown.value or default_voice),
                    use_ai=True,
                )
                sbs = list(res.get("storyboards") or [])
                if not sbs:
                    raise RuntimeError("샘플 블로그 숏츠 생성 결과가 비어 있습니다.")
                created_entries = [enqueue_shorts_draft(sb_item, source_type="blog") for sb_item in sbs]
                state["series_storyboards"] = sbs
                state["active_series_idx"] = 0
                state["storyboard"] = sbs[0]
                series_overview_text.value = (
                    f"📝 블로그 → 숏츠 기획: 총 {len(sbs)}부작 ({res.get('reason', '')})"
                )
                _select_series_episode(0, skip_sync=True)
                _render_draft_queue()
                open_blog_shorts_series_popup(
                    page,
                    created_entries,
                    res,
                    on_drafts_changed=_render_draft_queue,
                )
            except Exception as ex:
                _notify(f"팝업 테스트 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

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
        height=44,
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
        sb: Optional[ShortsStoryboard] = state.get("storyboard")  # type: ignore[assignment]
        if sb is None:
            return None
        sb.theme = str(theme_dropdown.value or sb.theme)
        sb.voice_style = str(voice_dropdown.value or sb.voice_style)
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
        sb: Optional[ShortsStoryboard] = state.get("storyboard")  # type: ignore[assignment]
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

    # --- Step 3 Controls (Progress & Output) ---
    progress_bar = ft.ProgressBar(value=0, visible=False, color=ft.Colors.TEAL_600)
    status_text = ft.Text("대기 중 (주제 칩 또는 사진·영상을 고르고 위 버튼을 눌러주세요)", size=13, color=ft.Colors.BLUE_GREY_700)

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

    def _on_play_result(_e) -> None:
        out_mp4 = str(state.get("last_output_mp4") or "")
        if out_mp4 and os.path.isfile(out_mp4):
            _open_path_in_os(out_mp4)

    def _on_view_thumb(_e) -> None:
        thumb = str(state.get("last_thumb_jpg") or "")
        if thumb and os.path.isfile(thumb):
            _open_path_in_os(thumb)

    def _on_open_result_folder(_e) -> None:
        out_mp4 = str(state.get("last_output_mp4") or "")
        if out_mp4 and os.path.isfile(out_mp4):
            _open_containing_folder(out_mp4)
        else:
            _open_path_in_os(_get_sns_outputs_dir())

    def _on_copy_meta(_e) -> None:
        sb: Optional[ShortsStoryboard] = state.get("storyboard")  # type: ignore[assignment]
        if sb is None:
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
    btn_view_thumb.on_click = _on_view_thumb
    btn_open_folder.on_click = _on_open_result_folder
    btn_copy_meta.on_click = _on_copy_meta

    def _set_busy(busy: bool, msg: str = "") -> None:
        state["busy"] = busy
        btn_build_plan.disabled = busy
        btn_storyline_plan.disabled = busy
        btn_full_auto.disabled = busy
        btn_render_semi.disabled = busy
        progress_bar.visible = busy
        if busy:
            progress_bar.value = None
        if msg:
            status_text.value = msg
        _safe_update()

    def _render_current_storyboard(sb: ShortsStoryboard) -> None:
        ts = time.strftime("%Y%m%d_%H%M%S")
        out_dir = _get_sns_outputs_dir()
        out_mp4 = os.path.join(out_dir, f"shorts_{ts}.mp4")
        plan_json = os.path.join(out_dir, f"shorts_{ts}_plan.json")
        sb.save(plan_json)

        def _on_prog(step: int, total: int, message: str) -> None:
            progress_bar.value = step / float(max(1, total))
            status_text.value = f"[{step}/{total}] {message}"
            _safe_update()

        final_path = render_storyboard(sb, out_mp4, on_progress=_on_prog)
        thumb_path = f"{os.path.splitext(final_path)[0]}_thumb.jpg"
        state["last_output_mp4"] = final_path
        state["last_thumb_jpg"] = thumb_path if os.path.isfile(thumb_path) else ""
        selected_mp4_text.value = f"🎬 업로드 대기 영상: {os.path.basename(final_path)}"
        selected_mp4_text.color = ft.Colors.BLUE_800
        if not (upload_title_field.value or "").strip() and sb.title:
            upload_title_field.value = sb.title

        btn_play_result.disabled = False
        btn_view_thumb.disabled = not bool(state["last_thumb_jpg"])
        btn_open_folder.disabled = False
        btn_copy_meta.disabled = False
        _on_series_change()
        status_text.value = f"🎉 완성! {os.path.basename(final_path)} (유튜브·인스타·페북 규격 & 썸네일 저장)"
        _notify("숏츠 영상 제작 완료! [완성 영상 바로 재생]을 눌러 확인해보세요.", ft.Colors.GREEN_700)

    def _run_generate_plan(auto_render: bool) -> None:
        if state["busy"]:
            return
        paths: List[str] = list(state["media_paths"])  # type: ignore[arg-type]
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
                )
                if anonymize_checkbox.value:
                    anonymize_storyboard(sb)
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
        if state["busy"]:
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
        sbs: List[ShortsStoryboard] = list(state.get("series_storyboards") or [])  # type: ignore[arg-type]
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
        sbs: List[ShortsStoryboard] = list(state.get("series_storyboards") or [])  # type: ignore[arg-type]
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
        if state["busy"]:
            return
        case_dir = str(state.get("case_folder_path") or "").strip()
        memo_val = (memo_field.value or "").strip()
        if not case_dir and not memo_val:
            case_folder_picker.get_directory_path(dialog_title="스토리라인을 짤 사건·자료 폴더 선택")
            return

        _set_busy(True, "1/3 사건 문서·녹취(.m4a/.mp3) 분석 및 전체 스토리라인 기획 중...")

        def _worker() -> None:
            try:
                if case_dir:
                    status_text.value = "1/3 사건 폴더 문서 읽기 + 녹취 자동 듣기·전사 중..."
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
                        "media_paths": list(state.get("media_paths") or []),
                        "video_info": {},
                        "image_info": {},
                        "asset_inventory_text": "",
                    }

                status_text.value = "2/3 AI 최적 부작 결정 & 2차 팩트·역풍 검증 중..."
                _safe_update()
                plan = plan_case_storyline(
                    case_info=case_info,
                    series_name=(series_field.value or "").strip(),
                    target_episodes=0,
                    anonymize=bool(anonymize_checkbox.value),
                    voice_style=str(voice_dropdown.value or default_voice),
                    run_fact_check=True,
                )
                sbs: List[ShortsStoryboard] = list(plan.get("storyboards") or [])
                if not sbs:
                    raise RuntimeError("스토리라인 생성 결과가 비어 있습니다.")

                state["series_storyboards"] = sbs
                state["active_series_idx"] = 0
                state["storyboard"] = sbs[0]
                series_overview_text.value = (
                    f"📚 AI 추천 스토리라인: 총 {len(sbs)}부작 "
                    f"({plan.get('official_event_name') or plan.get('series_name')}) — {plan.get('rationale', '')}"
                )
                _select_series_episode(0, skip_sync=True)
                status_text.value = (
                    f"3/3 총 {len(sbs)}부작 스토리라인 + 팩트 검증 완료! 위 EP 버튼으로 편마다 검수·렌더링하세요."
                )
                _notify(f"총 {len(sbs)}부작 스토리라인 및 팩트체크 완료!", ft.Colors.INDIGO_700)
            except Exception as ex:
                print(f"[Step 3] [ShortsStudio] 스토리라인 자동 기획 실패: {ex} (상태: 실패)")
                status_text.value = f"❌ 스토리라인 오류: {ex}"
                _notify(f"스토리라인 기획 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_worker, daemon=True).start()

    btn_build_plan.on_click = lambda _: _run_generate_plan(auto_render=False)
    btn_storyline_plan.on_click = _run_storyline_plan
    btn_full_auto.on_click = lambda _: _run_generate_plan(auto_render=True)
    btn_render_semi.on_click = _on_render_semi_click

    step1_card = _build_section_card(
        "① 주제 · 사진·영상 고르기 & AI 성우/테마 설정",
        "주제만 누르면 해당 폴더의 안 쓴 사진·영상을 자동으로 끌어오고, 테마·성우·음원까지 한 번에 맞춥니다.",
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
                            text="📷 사진·영상 직접 선택",
                            icon=ft.Icons.ADD_PHOTO_ALTERNATE,
                            on_click=lambda _: media_file_picker.pick_files(
                                allow_multiple=True,
                                allowed_extensions=allowed_media_exts,
                            ),
                        ),
                        ft.OutlinedButton(
                            text="📁 폴더 불러오기",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=lambda _: media_folder_picker.get_directory_path(
                                dialog_title="숏츠로 만들 사진/영상 폴더 선택"
                            ),
                        ),
                        ft.OutlinedButton(
                            text="📂 사건·자료 폴더 분석",
                            icon=ft.Icons.POLICY,
                            tooltip="노천종 사건 폴더처럼 문서(MD/PDF/DOCX) + 사진·영상을 한 번에 불러옵니다",
                            on_click=lambda _: case_folder_picker.get_directory_path(
                                dialog_title="뉴스/사건 자료 폴더 선택"
                            ),
                        ),
                        ft.ElevatedButton(
                            text="🔍 합기도 뉴스 자동 검색",
                            icon=ft.Icons.NEWSPAPER,
                            bgcolor=ft.Colors.RED_700,
                            color=ft.Colors.WHITE,
                            on_click=_open_news_search_dialog,
                        ),
                        ft.ElevatedButton(
                            text="📝 블로그 정보글 → 숏츠 기획",
                            icon=ft.Icons.ARTICLE,
                            bgcolor=ft.Colors.TEAL_700,
                            color=ft.Colors.WHITE,
                            tooltip="블로그 건강·자세 정보글을 1~3부작 쇼츠로 자동 요약·기획합니다",
                            on_click=_open_blog_to_shorts_dialog,
                        ),
                        ft.ElevatedButton(
                            text="🧪 블로그→숏츠 자동 팝업 테스트",
                            icon=ft.Icons.AUTO_AWESOME_MOTION,
                            bgcolor=ft.Colors.DEEP_PURPLE_600,
                            color=ft.Colors.WHITE,
                            tooltip="블로그 발행 직후 자동 시리즈 팝업과 새 창 에디터를 5초 만에 미리 확인합니다",
                            on_click=_on_test_blog_popup,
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
                    controls=[theme_dropdown, pace_dropdown, voice_dropdown, series_field, ep_badge_text],
                ),
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        bgm_dropdown,
                        preview_btn,
                        ft.OutlinedButton(
                            text="🌐 유튜브 무료음원 열기",
                            tooltip="유튜브 스튜디오 → 오디오 라이브러리에서 '저작자 표시 불필요' MP3 다운로드",
                            on_click=lambda _: webbrowser.open(YOUTUBE_AUDIO_LIBRARY_URL),
                        ),
                        ft.OutlinedButton(
                            text="🌐 Mixkit 무료음원",
                            tooltip="Mixkit 상업용 무료 배경음원 사이트 열기",
                            on_click=lambda _: webbrowser.open(MIXKIT_MUSIC_URL),
                        ),
                        ft.OutlinedButton(
                            text="📥 다운로드 MP3 가져오기",
                            tooltip="방금 다운로드 받은 MP3를 자동으로 내 BGM 폴더로 복사합니다",
                            on_click=_on_import_downloads,
                        ),
                        ft.OutlinedButton(
                            text="📂 내 BGM 폴더",
                            icon=ft.Icons.LIBRARY_MUSIC,
                            on_click=lambda _: _open_path_in_os(get_user_bgm_dir(create=True)),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.REFRESH,
                            tooltip="배경음악 목록 새로고침",
                            on_click=_refresh_bgm_list,
                        ),
                    ],
                ),
                use_vision_checkbox,
                anonymize_checkbox,
                transcribe_audio_checkbox,
                ft.Row(spacing=10, wrap=True, controls=[btn_build_plan, btn_storyline_plan, btn_full_auto]),
            ],
        ),
    )

    step2_card = _build_section_card(
        "② 10초 간편 수정 (세미 자동 편집기)",
        "자극적인 훅 문구·자막(*강조*)·성우 대본을 10초만 다듬고 최종 렌더링할 수 있습니다. (넓은 화면은 새 창 편집 버튼 사용)",
        ft.Column(
            [
                ft.Row(
                    [
                        ft.ElevatedButton(
                            text="🖥️ 넓은 새 창에서 자유롭게 편집하기",
                            icon=ft.Icons.OPEN_IN_NEW,
                            bgcolor=ft.Colors.INDIGO_700,
                            color=ft.Colors.WHITE,
                            on_click=_on_open_editor_window,
                        ),
                        ft.Text("사진 교체 · 장면 추가 · 9:16 실시간 미리보기를 새 창에서 바로 할 수 있습니다.", size=11, color=ft.Colors.BLUE_GREY_600),
                    ],
                    wrap=True,
                    spacing=8,
                ),
                series_switcher_container,
                editor_empty_hint,
                editor_body,
            ],
            spacing=8,
        ),
    )

    step3_card = _build_section_card(
        "③ 제작 진행 & 완성 영상 + 썸네일",
        "15초~1분 30초 세로 영상과 커버 썸네일이 함께 저장됩니다. (유튜브·인스타·페북 규격 100% 호환)",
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
    )

    # --- Step 4 Controls (Account Link, Direct Upload & Must-See Comment Inbox) ---
    yt_status_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)
    ig_status_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)
    fb_status_chip = ft.Container(padding=ft.padding.symmetric(horizontal=10, vertical=6), border_radius=8)

    def _refresh_sns_status_badges() -> None:
        st = get_connection_status()
        pairs = [
            (yt_status_chip, "🎬 유튜브", st.get("youtube", {})),
            (ig_status_chip, "📸 인스타", st.get("instagram", {})),
            (fb_status_chip, "📘 페이스북", st.get("facebook", {})),
        ]
        for container, title_prefix, info in pairs:
            ok = bool(info.get("connected"))
            lbl = str(info.get("label") or ("연결됨" if ok else "미연결"))
            container.bgcolor = ft.Colors.GREEN_50 if ok else ft.Colors.GREY_100
            container.border = ft.border.all(1, ft.Colors.GREEN_300 if ok else ft.Colors.GREY_300)
            container.content = ft.Text(
                f"{title_prefix}: {lbl}",
                size=12,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.GREEN_900 if ok else ft.Colors.BLUE_GREY_600,
            )
        _safe_update()

    _refresh_sns_status_badges()

    def _open_meta_connect_dialog(_e=None) -> None:
        tok_field = ft.TextField(label="Meta 액세스 토큰 (User Access Token)", password=True, can_reveal_password=True, text_size=12)
        app_id_field = ft.TextField(label="앱 ID (선택 · 60일 장기 토큰 자동 변환)", text_size=12, expand=True)
        app_sec_field = ft.TextField(label="앱 시크릿 (선택)", password=True, can_reveal_password=True, text_size=12, expand=True)
        dlg_status = ft.Text("페이스북 페이지와 연결된 인스타 프로페셔널 계정을 자동으로 찾아 저장합니다.", size=11, color=ft.Colors.BLUE_GREY_600)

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
                    dlg.open = False
                    _refresh_sns_status_badges()
                    _notify(f"Meta 연동 완료! (페북: {info.get('page_name')})", ft.Colors.GREEN_700)
                except Exception as ex:
                    dlg_status.value = f"❌ 연동 실패: {ex}"
                    _safe_update()

            threading.Thread(target=_bg, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("📸 인스타 · 페이스북 계정 연동", weight=ft.FontWeight.BOLD),
            content=ft.Container(
                width=560,
                content=ft.Column(
                    tight=True,
                    spacing=10,
                    controls=[
                        tok_field,
                        ft.Row([app_id_field, app_sec_field], spacing=8),
                        dlg_status,
                    ],
                ),
            ),
            actions=[
                ft.TextButton("닫기", on_click=lambda _: (setattr(dlg, "open", False), _safe_update())),
                ft.ElevatedButton("연동 저장", bgcolor=ft.Colors.INDIGO_700, color=ft.Colors.WHITE, on_click=_connect_now),
            ],
        )
        try:
            page.open(dlg)
        except Exception:
            page.dialog = dlg
            dlg.open = True
            _safe_update()

    _init_conn = get_connection_status()
    cb_pub_yt = ft.Checkbox(label="🎬 유튜브 숏츠", value=bool(_init_conn.get("youtube", {}).get("connected")) or True)
    cb_pub_ig = ft.Checkbox(label="📸 인스타 릴스", value=bool(_init_conn.get("instagram", {}).get("connected")))
    cb_pub_fb = ft.Checkbox(label="📘 페이스북 릴스", value=bool(_init_conn.get("facebook", {}).get("connected")))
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
    selected_mp4_text = ft.Text(
        "업로드 대기 영상: 위에서 만들거나 [📂 완성된 MP4 직접 불러오기]로 고르세요.",
        size=12,
        color=ft.Colors.BLUE_GREY_600,
    )
    upload_title_field = ft.TextField(
        label="직접 올릴 제목 (#Shorts · 비우면 대본 제목 사용)",
        text_size=12,
        dense=True,
        width=360,
    )
    upload_result_text = ft.Text("", size=12, color=ft.Colors.BLUE_GREY_700)

    def _on_direct_upload(_e) -> None:
        if state["busy"]:
            return
        mp4 = str(state.get("last_output_mp4") or "")
        if not mp4 or not os.path.isfile(mp4):
            _notify("먼저 위에서 숏츠를 만들거나 MP4 파일을 직접 불러와 주세요.", ft.Colors.ORANGE_700)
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

        _set_busy(True, "선택한 SNS에 영상 업로드 중...")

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
                )
                msgs = list(res.get("success_msgs") or []) + list(res.get("failure_msgs") or [])
                upload_result_text.value = " | ".join(msgs)
                upload_result_text.color = ft.Colors.GREEN_800 if res.get("succeeded") else ft.Colors.RED_700
                _notify("업로드 결과: " + " / ".join(msgs), ft.Colors.GREEN_700 if not res.get("failed") else ft.Colors.ORANGE_800)
            except Exception as ex:
                upload_result_text.value = f"❌ 업로드 실패: {ex}"
                upload_result_text.color = ft.Colors.RED_700
                _notify(f"업로드 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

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
        label="자동 생성 시각",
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

    draft_queue_col = ft.Column([], spacing=6, scroll=ft.ScrollMode.AUTO, height=160)

    def _render_draft_queue() -> None:
        drafts = [d for d in load_draft_queue() if d.get("status") in ("pending_approval", "failed")]
        if not drafts:
            draft_queue_col.controls = [
                ft.Text("현재 승인 대기 중인 숏츠 초안이 없습니다.", size=12, color=ft.Colors.BLUE_GREY_500)
            ]
            _safe_update()
            return

        rows: List[ft.Control] = []
        for d in drafts[:20]:
            did = str(d.get("draft_id") or "")
            ep_info = (
                f" ({d.get('episode_number')}/{d.get('total_episodes')}부)"
                if int(d.get("total_episodes") or 0) > 1
                else ""
            )
            st_lbl = "⏳ 승인대기" if d.get("status") == "pending_approval" else f"❌ 재시도 필요 ({str(d.get('last_error') or '')[:30]})"

            def _make_draft_handlers(target_id: str):
                def _approve(_ev) -> None:
                    if state["busy"]:
                        return
                    targets = []
                    if cb_pub_yt.value:
                        targets.append("youtube")
                    if cb_pub_ig.value:
                        targets.append("instagram")
                    if cb_pub_fb.value:
                        targets.append("facebook")
                    if not targets:
                        _notify("업로드할 SNS를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
                        return
                    _set_busy(True, "승인된 초안을 렌더링/업로드 중...")

                    def _bg() -> None:
                        try:
                            pub = approve_and_publish_draft(
                                target_id,
                                platforms=targets,
                                youtube_privacy=str(yt_privacy_dropdown.value or "unlisted"),
                            )
                            _render_draft_queue()
                            msgs = list(pub.get("success_msgs") or []) + list(pub.get("failure_msgs") or [])
                            _notify("승인 업로드 완료: " + " / ".join(msgs))
                        except Exception as ex:
                            _render_draft_queue()
                            _notify(f"초안 업로드 오류: {ex}", ft.Colors.RED_700)
                        finally:
                            _set_busy(False)

                    threading.Thread(target=_bg, daemon=True).start()

                def _dismiss(_ev) -> None:
                    dismiss_draft(target_id)
                    _render_draft_queue()

                return _approve, _dismiss

            approve_fn, dismiss_fn = _make_draft_handlers(did)
            rows.append(
                ft.Container(
                    padding=8,
                    border_radius=8,
                    bgcolor=ft.Colors.TEAL_50 if d.get("status") == "pending_approval" else ft.Colors.RED_50,
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Column(
                                spacing=2,
                                expand=True,
                                controls=[
                                    ft.Text(f"[{d.get('source_type', 'blog')}] {d.get('title', '')}{ep_info}", size=12, weight=ft.FontWeight.BOLD),
                                    ft.Text(f"{st_lbl} · {d.get('created_at', '')}", size=11, color=ft.Colors.BLUE_GREY_700),
                                ],
                            ),
                            ft.Row(
                                spacing=6,
                                controls=[
                                    ft.OutlinedButton(
                                        "✏️ 새 창 편집",
                                        on_click=lambda _, edit_id=did: launch_shorts_editor_window(draft_id=edit_id, page=page),
                                        height=34,
                                    ),
                                    ft.ElevatedButton("🚀 승인 & 업로드", on_click=approve_fn, bgcolor=ft.Colors.TEAL_700, color=ft.Colors.WHITE, height=34),
                                    ft.TextButton("삭제", on_click=dismiss_fn),
                                ],
                            ),
                        ],
                    ),
                )
            )
        draft_queue_col.controls = rows
        _safe_update()

    def _on_build_band_digest_now(_e) -> None:
        if state["busy"]:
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

    _render_draft_queue()

    cb_auto_green = ft.Checkbox(label="🟢 응원·칭찬 댓글 자동 답글", value=True)
    cb_auto_red = ft.Checkbox(label="🔴 체험·수강료 문의 1차 안내 자동 답글", value=True)
    cb_must_see_only = ft.Checkbox(label="🔔 꼭 봐야 할 댓글만 보기 (🔴 문의 · 🟡 항의/제보)", value=True)
    cb_tip_only = ft.Checkbox(label="🕵️ 제보함만 보기", value=False)
    comment_status_text = ft.Text(
        "🟡 민감·항의·법적·제보 댓글은 절대 자동 답글하지 않고 여기에 따로 모아드립니다.",
        size=12,
        color=ft.Colors.AMBER_900,
    )
    comment_inbox_col = ft.Column([], spacing=6, scroll=ft.ScrollMode.AUTO, height=230)

    def _render_comment_inbox() -> None:
        if bool(cb_tip_only.value):
            tips = load_tip_queue()
            tip_cards: List[ft.Control] = []
            if not tips:
                tip_cards.append(ft.Text("수집된 제보 댓글이 없습니다.", size=12, color=ft.Colors.BLUE_GREY_500))
            for t_item in tips[:40]:
                t_cid = str(t_item.get("comment_id") or "")
                t_plat = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}.get(t_item.get("platform", ""), "SNS")

                def _mk_review(cid_val: str):
                    return lambda _ev: (mark_tip_status(cid_val, "reviewed"), _render_comment_inbox())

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
            comment_inbox_col.controls = tip_cards
            _safe_update()
            return

        all_items = load_comment_inbox()
        show_must_see = bool(cb_must_see_only.value)
        filtered = [it for it in all_items if (it.get("needs_attention") and not it.get("resolved"))] if show_must_see else all_items

        cards: List[ft.Control] = []
        if not filtered:
            cards.append(
                ft.Text(
                    "현재 확인할 새 댓글이 없습니다." if show_must_see else "수집된 댓글이 없습니다.",
                    size=12,
                    color=ft.Colors.BLUE_GREY_500,
                )
            )
        for item in filtered[:40]:
            prio = str(item.get("priority") or "green")
            badge = "🟡 주의·직접확인" if prio == "yellow" else ("🔴 체험·상담문의" if prio == "red" else "🟢 일반응원")
            bg = ft.Colors.AMBER_50 if prio == "yellow" else (ft.Colors.RED_50 if prio == "red" else ft.Colors.GREEN_50)
            plat_lbl = {"youtube": "유튜브", "instagram": "인스타", "facebook": "페북"}.get(item.get("platform", ""), "SNS")
            reply_box = ft.TextField(
                label="답글 작성",
                value=str(item.get("reply_text") or item.get("suggested_reply") or ""),
                text_size=12,
                dense=True,
                expand=True,
            )

            def _make_actions(c_obj: Dict[str, object], r_field: ft.TextField):
                def _send(_ev) -> None:
                    r_txt = (r_field.value or "").strip()
                    if not r_txt:
                        return
                    try:
                        send_manual_reply(str(c_obj["platform"]), str(c_obj["comment_id"]), r_txt)
                        _render_comment_inbox()
                        _notify("댓글 답글을 등록했습니다!", ft.Colors.GREEN_700)
                    except Exception as ex:
                        _notify(f"답글 전송 오류: {ex}", ft.Colors.RED_700)

                def _resolve(_ev) -> None:
                    mark_comment_resolved(str(c_obj["comment_id"]))
                    _render_comment_inbox()

                return _send, _resolve

            send_fn, res_fn = _make_actions(item, reply_box)
            status_tag = f"✅ 답글됨" if item.get("replied") else "⏳ 미답글"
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
                                controls=[
                                    ft.Text(
                                        f"[{plat_lbl}] {badge} · {item.get('author', '시청자')} ({status_tag})",
                                        size=12,
                                        weight=ft.FontWeight.BOLD,
                                    ),
                                    ft.TextButton("확인 완료", on_click=res_fn),
                                ],
                            ),
                            ft.Text(str(item.get("text") or ""), size=12, color=ft.Colors.BLUE_GREY_900),
                            ft.Row([reply_box, ft.ElevatedButton("답글 전송", on_click=send_fn, height=36)], spacing=6),
                        ],
                    ),
                )
            )
        comment_inbox_col.controls = cards
        _safe_update()

    cb_must_see_only.on_change = lambda _: _render_comment_inbox()
    cb_tip_only.on_change = lambda _: _render_comment_inbox()
    _render_comment_inbox()

    def _on_sync_comments(_e) -> None:
        if state["busy"]:
            return
        _set_busy(True, "유튜브·인스타·페북 댓글 수집 및 3단계 분류 중...")

        def _bg() -> None:
            try:
                res = sync_and_triage_comments(
                    auto_reply_green=bool(cb_auto_green.value),
                    auto_reply_red=bool(cb_auto_red.value),
                )
                comment_status_text.value = (
                    f"✅ 수집 {res['fetched']}건 · 신규 {res['new_count']}건 · "
                    f"자동답글 {res['auto_replied']}건 · 🔔 꼭 봐야 할 댓글 {res['must_see_count']}건"
                )
                _render_comment_inbox()
                _notify("댓글 동기화 및 자동 답글 완료!")
            except Exception as ex:
                _notify(f"댓글 수집 오류: {ex}", ft.Colors.RED_700)
            finally:
                _set_busy(False)

        threading.Thread(target=_bg, daemon=True).start()

    step4_card = _build_section_card(
        "④ SNS 계정 연결 · 바로 업로드 & 🔔 꼭 봐야 할 댓글함",
        "유튜브·인스타·페북 계정을 한 번만 연결해두면 PC에서도, 밖에서 스마트폰 포탈로도 바로 올리고 댓글까지 정리합니다.",
        ft.Column(
            spacing=10,
            controls=[
                ft.Row(spacing=8, wrap=True, controls=[yt_status_chip, ig_status_chip, fb_status_chip]),
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        ft.OutlinedButton(
                            text="🔗 유튜브 연결 (client_secret.json)",
                            on_click=lambda _: yt_secret_picker.pick_files(
                                allow_multiple=False, allowed_extensions=["json"]
                            ),
                        ),
                        ft.OutlinedButton(
                            text="🔗 인스타·페북 연동 (Meta 토큰)",
                            on_click=_open_meta_connect_dialog,
                        ),
                    ],
                ),
                ft.Divider(height=8, color=ft.Colors.BLUE_GREY_50),
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        ft.OutlinedButton(
                            text="📂 완성된 MP4 직접 불러오기",
                            icon=ft.Icons.VIDEO_FILE,
                            tooltip="채팅이나 외부에서 만든 완성 MP4를 골라 유튜브·인스타·페북에 바로 올립니다",
                            on_click=lambda _: mp4_file_picker.pick_files(
                                allow_multiple=False,
                                allowed_extensions=["mp4", "mov", "m4v"],
                            ),
                        ),
                        selected_mp4_text,
                    ],
                ),
                upload_title_field,
                ft.Row(
                    spacing=10,
                    wrap=True,
                    controls=[
                        cb_pub_yt,
                        cb_pub_ig,
                        cb_pub_fb,
                        yt_privacy_dropdown,
                        ft.ElevatedButton(
                            text="🚀 선택한 SNS에 바로 업로드",
                            icon=ft.Icons.CLOUD_UPLOAD,
                            bgcolor=ft.Colors.BLUE_700,
                            color=ft.Colors.WHITE,
                            on_click=_on_direct_upload,
                        ),
                    ],
                ),
                upload_result_text,
                ft.Divider(height=10, color=ft.Colors.BLUE_GREY_50),
                ft.Row(
                    spacing=8,
                    wrap=True,
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("📥 승인 대기 숏츠함 (블로그/자동 초안 승인 후 게시)", size=14, weight=ft.FontWeight.BOLD),
                        ft.Row(
                            spacing=6,
                            controls=[
                                ft.OutlinedButton(
                                    text="🌙 오늘 밴드 현장 사진으로 지금 초안 만들기",
                                    on_click=_on_build_band_digest_now,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    tooltip="승인 대기함 새로고침",
                                    on_click=lambda _: _render_draft_queue(),
                                ),
                            ],
                        ),
                    ],
                ),
                ft.Container(
                    padding=8,
                    border_radius=10,
                    bgcolor=ft.Colors.TEAL_50,
                    border=ft.border.all(1, ft.Colors.TEAL_200),
                    content=ft.Row(
                        spacing=10,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[band_auto_sw, band_hour_dd],
                    ),
                ),
                draft_queue_col,
                ft.Divider(height=10, color=ft.Colors.BLUE_GREY_50),
                ft.Text("🔔 꼭 봐야 할 댓글함 (통합 댓글 자동 답글 + 중요 댓글 · 제보 분리)", size=14, weight=ft.FontWeight.BOLD),
                ft.Row(spacing=10, wrap=True, controls=[cb_auto_green, cb_auto_red, cb_must_see_only, cb_tip_only]),
                ft.Row(
                    spacing=10,
                    controls=[
                        ft.ElevatedButton(
                            text="🔄 새 댓글 가져오기 + 자동 답글 실행",
                            icon=ft.Icons.FORUM,
                            bgcolor=ft.Colors.TEAL_700,
                            color=ft.Colors.WHITE,
                            on_click=_on_sync_comments,
                        ),
                    ],
                ),
                comment_status_text,
                comment_inbox_col,
            ],
        ),
    )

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

    try:
        threading.Thread(target=cleanup_sns_storage, kwargs={"aggressive": False}, daemon=True).start()
    except Exception:
        pass

    header_banner = ft.Container(
        padding=14,
        border_radius=12,
        bgcolor=ft.Colors.TEAL_50,
        border=ft.border.all(1, ft.Colors.TEAL_200),
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            wrap=True,
            controls=[
                ft.Column(
                    spacing=2,
                    controls=[
                        ft.Text(
                            "🎬 라이온 숏츠 스튜디오 (v2.0 · 조회수 업그레이드판)",
                            size=18,
                            weight=ft.FontWeight.BOLD,
                            color=ft.Colors.TEAL_900,
                        ),
                        ft.Text(
                            "4종 테마 · 무료 AI 성우 더빙(0원 기본) · 15~88초 지원 · 자동 용량 관리 (기존 네이버 기능과 100% 분리)",
                            size=12,
                            color=ft.Colors.TEAL_700,
                        ),
                    ],
                ),
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        ft.ElevatedButton(
                            text="🖥️ 커스텀 에디터 새 창 열기",
                            icon=ft.Icons.OPEN_IN_NEW,
                            bgcolor=ft.Colors.INDIGO_700,
                            color=ft.Colors.WHITE,
                            on_click=_on_open_editor_window,
                        ),
                        ft.OutlinedButton(
                            text="📂 완성 영상 폴더",
                            icon=ft.Icons.FOLDER_OPEN,
                            tooltip="만든 쇼츠 MP4가 모여 있는 sns_outputs 폴더를 바로 엽니다",
                            on_click=lambda _: _open_path_in_os(_get_sns_outputs_dir()),
                        ),
                        ft.OutlinedButton(
                            text="🧹 임시·옛 영상 정리",
                            icon=ft.Icons.CLEANING_SERVICES,
                            tooltip="대기 중인 초안과 원본 사진은 지키고 옛 임시·중복 파일만 바로 비웁니다",
                            on_click=_on_cleanup_storage_click,
                        ),
                        ft.Container(
                            padding=ft.padding.symmetric(horizontal=10, vertical=5),
                            border_radius=20,
                            bgcolor=ft.Colors.WHITE,
                            content=ft.Text("무료 성우 + 6종 BGM 내장", size=11, weight=ft.FontWeight.BOLD, color=ft.Colors.TEAL_800),
                        ),
                    ],
                ),
            ],
        ),
    )

    if isinstance(controller, dict):
        controller["refresh_drafts"] = _render_draft_queue
        controller["refresh_badges"] = _refresh_sns_status_badges

    return ft.ListView(
        expand=True,
        spacing=12,
        padding=16,
        controls=[header_banner, step1_card, step2_card, step3_card, step4_card],
    )


def _standalone_main(page: ft.Page) -> None:
    page.title = "라이온 숏츠 스튜디오 (v2.0)"
    page.window.width = 1040
    page.window.height = 880
    page.bgcolor = ft.Colors.BLUE_GREY_50
    page.add(build_shorts_studio_tab(page))


if __name__ == "__main__":
    ft.app(target=_standalone_main)
