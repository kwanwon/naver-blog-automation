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
from typing import Any, Callable, Dict, List, Optional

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
from modules.sns.card_renderer import render_thumbnail_card
from modules.sns.media_utils import IMAGE_EXTS, VIDEO_EXTS, detect_media_type
from modules.sns.models import SceneItem, ShortsStoryboard
from modules.sns.privacy_blur import get_original_photo_path, is_visual_card_path, protect_image_privacy
from modules.sns.shorts_pipeline import render_storyboard, resolve_bgm_selection
from modules.sns.sns_dispatcher import publish_video_to_platforms
from modules.sns.token_store import get_connection_status
from modules.sns.tts_narrator import VOICE_PROFILES
from utils.path_utils import get_app_data_dir

_THEME_OPTIONS = [
    ("action", "⚡ 파워 액션"),
    ("news", "🔥 이슈·뉴스"),
    ("kids", "🎉 키즈·활기"),
    ("series", "📚 시리즈·티칭"),
]

_MOTION_OPTIONS = [
    ("zoom_punch", "줌펀치 (임팩트)"),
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


def launch_shorts_editor_window(
    draft_id: str = "",
    storyboard: Optional[ShortsStoryboard] = None,
    series_storyboards: Optional[List[ShortsStoryboard]] = None,
    page: Any = None,
) -> bool:
    """Launch the dedicated Shorts custom editor in a detached native OS window (or wide modal in frozen mode)."""
    clean_did = str(draft_id or "").strip()
    session_path = ""

    if not clean_did:
        items: List[ShortsStoryboard] = []
        if series_storyboards:
            items = [sb for sb in series_storyboards if isinstance(sb, ShortsStoryboard)]
        elif storyboard is not None:
            items = [storyboard]
        if items:
            session_path = os.path.join(_get_temp_dir(), f"shorts_editor_session_{int(time.time())}.json")
            with open(session_path, "w", encoding="utf-8") as f:
                json.dump({"storyboards": [sb.to_dict() for sb in items], "active_index": 0}, f, ensure_ascii=False, indent=2)

    if not getattr(sys, "frozen", False):
        project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        cmd = [sys.executable, "-m", "modules.sns.shorts_editor_window"]
        if clean_did:
            cmd.extend(["--draft-id", clean_did])
        elif session_path:
            cmd.extend(["--session-file", session_path])

        popen_kwargs: Dict[str, Any] = {
            "cwd": project_root,
            "env": os.environ.copy(),
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(cmd, **popen_kwargs)
        print(f"[Step 2] [ShortsEditor] 독립 커스텀 에디터 새 창 실행 완료 (draft_id={clean_did or '-'})")
        return True

    if page is not None:
        editor_ctrl = build_shorts_editor_view(page, draft_id=clean_did, session_file=session_path)

        def _close_modal(_e=None) -> None:
            cleanup_fn = getattr(editor_ctrl, "data", None)
            if callable(cleanup_fn):
                try:
                    cleanup_fn()
                except Exception:
                    pass
            _close_dialog(page, dlg)

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("✏️ 라이온 숏츠 커스텀 에디터", weight=ft.FontWeight.BOLD),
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
) -> ft.Control:
    """Build the 2-column custom Shorts editor view with scene thumbnails, live 9:16 preview, render, and upload."""
    try:
        ensure_default_bgms()
    except Exception as bgm_init_err:
        print(f"[Step 1] [ShortsEditor] 기본 BGM 초기화 건너뜀: {bgm_init_err}")
    bgm_catalog = list_bgm_catalog()

    # Session items: [{"draft_id": str, "source_type": str, "output_mp4": str, "thumbnail_path": str, "sb": ShortsStoryboard}]
    session_items: List[Dict[str, Any]] = []
    active_idx = 0

    clean_did = str(draft_id or "").strip()
    clean_sfile = str(session_file or "").strip()

    if clean_did:
        queue = load_draft_queue(queue_path=queue_path)
        primary = next((d for d in queue if d.get("draft_id") == clean_did), None)
        if primary is not None:
            series_key = str(primary.get("series_name") or "").strip()
            if series_key:
                siblings = [
                    d
                    for d in queue
                    if str(d.get("series_name") or "").strip() == series_key
                    and d.get("status") in ("pending_approval", "failed")
                ]
                siblings.sort(key=lambda d: int(d.get("episode_number") or 0))
                if all(d.get("draft_id") != clean_did for d in siblings):
                    siblings.insert(0, primary)
                picked_list = siblings
            else:
                picked_list = [primary]

            for idx, d in enumerate(picked_list):
                if d.get("draft_id") == clean_did:
                    active_idx = idx
                session_items.append(
                    {
                        "draft_id": str(d.get("draft_id") or ""),
                        "source_type": str(d.get("source_type") or "blog"),
                        "output_mp4": str(d.get("output_mp4") or ""),
                        "thumbnail_path": str(d.get("thumbnail_path") or ""),
                        "sb": ShortsStoryboard.from_dict(d.get("storyboard") or {}),
                    }
                )

    if not session_items and clean_sfile and os.path.isfile(clean_sfile):
        try:
            with open(clean_sfile, "r", encoding="utf-8") as f:
                payload = json.load(f)
            raw_sbs = payload.get("storyboards") if isinstance(payload, dict) else []
            for raw_sb in (raw_sbs or []):
                if isinstance(raw_sb, dict):
                    session_items.append(
                        {
                            "draft_id": "",
                            "source_type": "studio",
                            "output_mp4": "",
                            "thumbnail_path": "",
                            "sb": ShortsStoryboard.from_dict(raw_sb),
                        }
                    )
            active_idx = max(0, min(int((payload or {}).get("active_index") or 0), max(0, len(session_items) - 1)))
        except Exception:
            pass

    if not session_items and not clean_did and not clean_sfile:
        pending = [d for d in load_draft_queue(queue_path=queue_path) if d.get("status") in ("pending_approval", "failed")]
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
                        "source_type": str(d.get("source_type") or "blog"),
                        "output_mp4": str(d.get("output_mp4") or ""),
                        "thumbnail_path": str(d.get("thumbnail_path") or ""),
                        "sb": ShortsStoryboard.from_dict(d.get("storyboard") or {}),
                    }
                )

    if not session_items:
        session_items.append(
            {
                "draft_id": "",
                "source_type": "manual",
                "output_mp4": "",
                "thumbnail_path": "",
                "sb": ShortsStoryboard(
                    mode="semi",
                    theme="action",
                    voice_style="female_bright",
                    title="새 라이온 숏츠 #Shorts",
                    hook_text="여기에 상단 훅 문구 입력",
                    thumbnail_title="커버 *핵심* 문구",
                    ending_cta="궁금한 점은 댓글로 남겨주세요!",
                    hashtags=["합기도", "라이온체육관", "쇼츠"],
                    scenes=[],
                ),
            }
        )

    state: Dict[str, Any] = {
        "items": session_items,
        "active_idx": active_idx,
        "replace_scene_idx": -1,
        "busy": False,
        "preview_img_path": "",
    }

    def _current_item() -> Dict[str, Any]:
        return state["items"][state["active_idx"]]

    def _current_sb() -> ShortsStoryboard:
        return _current_item()["sb"]

    # --- Controls ---
    ep_switcher_row = ft.Row([], spacing=6, wrap=True)
    header_sub_text = ft.Text("", size=12, color=ft.Colors.TEAL_800)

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
        options=[ft.dropdown.Option(k, lbl) for k, lbl in _THEME_OPTIONS],
    )
    voice_dd = ft.Dropdown(
        label="AI 성우",
        value="female_bright",
        width=260,
        dense=True,
        text_size=12,
        options=[ft.dropdown.Option(k, v["label"]) for k, v in VOICE_PROFILES.items()],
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
    outro_sw = ft.Switch(label="마지막 도장 아웃트로 붙이기", value=False)
    ticker_sw = ft.Switch(label="🎞️ 상단 흐르는 띠(전광판)", value=True)
    ticker_field = ft.TextField(label="상단 흐르는 띠 문구 (비우면 자동)", text_size=12, dense=True, expand=True)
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

    conn = get_connection_status(config_path=config_path)
    cb_yt = ft.Checkbox(label="🎬 유튜브", value=bool(conn.get("youtube", {}).get("connected")) or True)
    cb_ig = ft.Checkbox(label="📸 인스타", value=bool(conn.get("instagram", {}).get("connected")))
    cb_fb = ft.Checkbox(label="📘 페북", value=bool(conn.get("facebook", {}).get("connected")))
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
        sb.hook_text = (hook_field.value or "").strip()
        sb.title = (title_field.value or "").strip()
        sb.thumbnail_title = (thumb_field.value or "").strip()
        sb.ending_cta = (cta_field.value or "").strip()
        raw_tags = (tags_field.value or "").replace(",", " ").split()
        sb.hashtags = [t.strip().lstrip("#") for t in raw_tags if t.strip()]
        if theme_dd.value:
            sb.theme = str(theme_dd.value)
        if voice_dd.value:
            sb.voice_style = str(voice_dd.value)
        bgm_val = str(bgm_dd.value or "auto")
        if bgm_val == "none":
            sb.bgm_path = ""
        elif bgm_val == "auto":
            sb.bgm_path = "auto"
        else:
            sb.bgm_path = bgm_val
        sb.outro.enabled = bool(outro_sw.value)
        sb.render.show_top_ticker = bool(ticker_sw.value)
        sb.render.top_ticker_text = (ticker_field.value or "").strip()
        return sb

    def _refresh_script_preview() -> None:
        sb = _current_sb()
        ordered = sb.ordered_scenes()
        if not ordered:
            script_preview_text.value = "장면이 추가되면 전체 성우 대본이 여기에 표시됩니다."
            return
        total_sec = sum(float(sc.duration or 0.0) for sc in ordered)
        lines: List[str] = [f"[총 {len(ordered)}컷 · 약 {total_sec:.1f}초]"]
        for i, sc in enumerate(ordered, start=1):
            narr = str(sc.narration or "").strip() or "(대본 없음)"
            cap = str(sc.caption or "").strip()
            cap_part = f" ({cap})" if cap else ""
            lines.append(f"{i}컷{cap_part}: {narr}")
        if sb.ending_cta:
            lines.append(f"마무리: {sb.ending_cta}")
        script_preview_text.value = "\n".join(lines)

    def _refresh_cover_preview(_e=None) -> None:
        sb = _sync_fields_to_sb()
        _refresh_script_preview()
        first_img = ""
        for sc in sb.ordered_scenes():
            if sc.media_path and os.path.isfile(sc.media_path) and sc.media_type == "image":
                first_img = sc.media_path
                break
        if not first_img:
            preview_frame.content = ft.Text(
                "사진 장면이 추가되면\n9:16 커버 미리보기가 표시됩니다.",
                color=ft.Colors.WHITE70,
                size=12,
                text_align=ft.TextAlign.CENTER,
            )
            _safe_page_update(page)
            return

        try:
            badge = "합기도 뉴스" if sb.theme == "news" else ""
            title_txt = sb.hook_text or sb.thumbnail_title or sb.title.replace("#Shorts", "").strip()
            sub_txt = (
                sb.thumbnail_title
                if (sb.thumbnail_title and sb.thumbnail_title != title_txt)
                else (sb.ending_cta or (sb.scenes[0].caption if sb.scenes else ""))
            )
            footer_txt = (sb.outro.dojang_name or "라이온 체육관") if sb.theme != "news" else ""
            card_img = render_thumbnail_card(
                image_path=first_img,
                title_text=title_txt,
                theme=sb.theme,
                badge_text=badge,
                subtitle_text=sub_txt,
                footer_text=footer_txt,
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
        btn_play_mp4.disabled = bool(state.get("busy"))
        btn_open_dir.disabled = False

    def _persist_editor_state(clear_stale_mp4: bool = False) -> bool:
        sb = _sync_fields_to_sb()
        if str(sb.bgm_path or "").strip().lower() == "auto":
            sb.bgm_path = resolve_bgm_selection("auto", mood=sb.mood)
        item = _current_item()
        did = str(item.get("draft_id") or "").strip()
        if clear_stale_mp4:
            item["output_mp4"] = ""
        if did:
            updated = update_draft_storyboard(
                did,
                sb,
                output_mp4=str(item.get("output_mp4") or ""),
                thumbnail_path=str(item.get("thumbnail_path") or ""),
                clear_stale_mp4=clear_stale_mp4,
                queue_path=queue_path,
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
                    _refresh_script_preview()
                    _safe_page_update(page)

                def _nar_ch(e) -> None:
                    sc_obj.narration = (e.control.value or "").strip()
                    _refresh_script_preview()
                    _safe_page_update(page)

                def _dur_ch(e) -> None:
                    try:
                        sc_obj.duration = float(e.control.value)
                        _refresh_script_preview()
                        _safe_page_update(page)
                    except Exception:
                        pass

                def _mot_ch(e) -> None:
                    sc_obj.motion = str(e.control.value or "zoom_punch")

                def _aud_ch(e) -> None:
                    sc_obj.keep_original_audio = bool(e.control.value)

                def _move(delta: int) -> None:
                    _sync_fields_to_sb()
                    nxt = scene_idx + delta
                    if 0 <= nxt < len(sb.scenes):
                        sb.scenes[scene_idx], sb.scenes[nxt] = sb.scenes[nxt], sb.scenes[scene_idx]
                        for k, it in enumerate(sb.scenes):
                            it.order = k
                        _rebuild_scene_rows()
                        _refresh_cover_preview()

                def _pick_replace(_e) -> None:
                    state["replace_scene_idx"] = scene_idx
                    replace_media_picker.pick_files(
                        allow_multiple=False,
                        allowed_extensions=allowed_exts,
                    )

                def _delete(_e) -> None:
                    if len(sb.scenes) <= 1:
                        _notify(page, "최소 1개 이상의 장면이 필요합니다.", ft.Colors.ORANGE_700)
                        return
                    _sync_fields_to_sb()
                    sb.scenes.pop(scene_idx)
                    for k, it in enumerate(sb.scenes):
                        it.order = k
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
                    state["busy"] = True
                    status_text.value = f"🛡️ 장면 #{scene_idx + 1} 얼굴/이름 초상권 보호 분석 중..."
                    _safe_page_update(page)

                    def _bg_blur() -> None:
                        try:
                            res = protect_image_privacy(sc_obj.media_path, mode="third_party")
                            if not res.get("blurred"):
                                res = protect_image_privacy(sc_obj.media_path, mode="all_faces", force=True)
                            if res.get("blurred") and res.get("path") and os.path.isfile(res["path"]):
                                sc_obj.media_path = res["path"]
                                _persist_editor_state(clear_stale_mp4=True)
                                _rebuild_scene_rows()
                                _refresh_cover_preview()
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

                return _cap_ch, _nar_ch, _dur_ch, _mot_ch, _aud_ch, _move, _pick_replace, _delete, _blur_scene, _restore_orig

            cap_ch, nar_ch, dur_ch, mot_ch, aud_ch, move_fn, rep_fn, del_fn, blur_fn, restore_fn = _mk_handlers(idx, scene)

            dur_str = f"{scene.duration:.1f}"
            dur_opts = list(_DURATION_OPTIONS)
            if dur_str not in dur_opts:
                dur_opts.append(dur_str)
                dur_opts.sort(key=float)

            thumb_b64 = _file_to_base64_jpeg(scene.media_path, max_size=(144, 204), quality=80) if scene.media_type == "image" else ""
            if thumb_b64:
                thumb_box: ft.Control = ft.Image(
                    src_base64=thumb_b64,
                    width=72,
                    height=102,
                    fit=ft.ImageFit.COVER,
                    border_radius=8,
                )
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
                                controls=[
                                    ft.Row(
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        controls=[
                                            ft.Text(f"장면 #{idx + 1} · {bn}", size=12, weight=ft.FontWeight.BOLD, expand=True),
                                            ft.Row(
                                                spacing=2,
                                                controls=[
                                                    ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=16, tooltip="위로", on_click=lambda _, m=move_fn: m(-1)),
                                                    ft.IconButton(icon=ft.Icons.ARROW_DOWNWARD, icon_size=16, tooltip="아래로", on_click=lambda _, m=move_fn: m(1)),
                                                    ft.TextButton("🛡️ 블러", tooltip="이 장면 제3자/얼굴 모자이크", on_click=blur_fn),
                                                    *(
                                                        [ft.TextButton("↩️ 원본", tooltip="모자이크 전 원본으로 되돌리기", on_click=restore_fn)]
                                                        if (scene.media_type == "image" and get_original_photo_path(scene.media_path))
                                                        else []
                                                    ),
                                                    ft.TextButton("📷 교체", on_click=rep_fn),
                                                    ft.IconButton(icon=ft.Icons.DELETE_OUTLINE, icon_size=16, icon_color=ft.Colors.RED_600, tooltip="삭제", on_click=del_fn),
                                                ],
                                            ),
                                        ],
                                    ),
                                    ft.Row(
                                        spacing=8,
                                        controls=[
                                            ft.TextField(label="화면 자막 (*강조*)", value=scene.caption, expand=True, dense=True, text_size=12, on_change=cap_ch),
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
                                    ),
                                    ft.TextField(
                                        label="AI 성우 내레이션 대본",
                                        value=scene.narration,
                                        multiline=True,
                                        min_lines=2,
                                        max_lines=3,
                                        text_size=12,
                                        dense=True,
                                        on_change=nar_ch,
                                    ),
                                ],
                            ),
                        ],
                    ),
                )
            )
        scenes_col.controls = rows
        _safe_page_update(page)

    def _load_active_episode_into_ui() -> None:
        item = _current_item()
        sb: ShortsStoryboard = item["sb"]
        did = str(item.get("draft_id") or "")
        ep_part = f" · {sb.episode_number}/{sb.total_episodes}부" if sb.total_episodes > 1 else ""
        header_sub_text.value = f"{'초안 ID: ' + did if did else '세션 편집 중'}{ep_part}"

        hook_field.value = sb.hook_text
        title_field.value = sb.title
        thumb_field.value = sb.thumbnail_title
        cta_field.value = sb.ending_cta
        tags_field.value = " ".join(f"#{t}" for t in sb.hashtags)
        theme_dd.value = sb.theme if any(k == sb.theme for k, _ in _THEME_OPTIONS) else "action"
        voice_dd.value = sb.voice_style if sb.voice_style in VOICE_PROFILES else "female_bright"
        if not str(sb.bgm_path or "").strip():
            bgm_dd.value = "none"
        elif str(sb.bgm_path).strip().lower() == "auto":
            bgm_dd.value = "auto"
        elif any(o.key == sb.bgm_path for o in bgm_options):
            bgm_dd.value = sb.bgm_path
        else:
            bgm_dd.value = "auto"
        outro_sw.value = bool(sb.outro.enabled)
        ticker_sw.value = bool(getattr(sb.render, "show_top_ticker", True))
        ticker_field.value = str(getattr(sb.render, "top_ticker_text", "") or "")

        _rebuild_ep_switcher()
        _rebuild_scene_rows()
        _refresh_cover_preview()
        _refresh_output_buttons()
        _safe_page_update(page)

    # --- File Pickers for Adding/Replacing Scene Media ---
    allowed_exts = sorted(ext.lstrip(".") for ext in (IMAGE_EXTS | VIDEO_EXTS))

    def _on_add_media_result(e: ft.FilePickerResultEvent) -> None:
        if not e.files:
            return
        sb = _sync_fields_to_sb()
        for fobj in e.files:
            fpath = getattr(fobj, "path", "") or ""
            if not fpath or not os.path.isfile(fpath):
                continue
            mtype = detect_media_type(fpath)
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
        _rebuild_scene_rows()
        _refresh_cover_preview()

    def _on_replace_media_result(e: ft.FilePickerResultEvent) -> None:
        idx = int(state.get("replace_scene_idx", -1))
        state["replace_scene_idx"] = -1
        if not e.files or idx < 0:
            return
        fpath = getattr(e.files[0], "path", "") or ""
        if not fpath or not os.path.isfile(fpath):
            return
        sb = _current_sb()
        if 0 <= idx < len(sb.scenes):
            mtype = detect_media_type(fpath)
            sb.scenes[idx].media_path = fpath
            sb.scenes[idx].media_type = mtype
            if mtype == "video":
                sb.scenes[idx].motion = "none"
            elif sb.scenes[idx].motion == "none":
                sb.scenes[idx].motion = "zoom_punch"
            _rebuild_scene_rows()
            _refresh_cover_preview()

    add_media_picker = ft.FilePicker(on_result=_on_add_media_result)
    replace_media_picker = ft.FilePicker(on_result=_on_replace_media_result)
    try:
        page.overlay.append(add_media_picker)
        page.overlay.append(replace_media_picker)
    except Exception:
        pass

    # --- Actions: Save / Enqueue / Render / Upload ---
    def _on_save_click(_e) -> None:
        sb = _sync_fields_to_sb()
        if str(sb.bgm_path or "").strip().lower() == "auto":
            sb.bgm_path = resolve_bgm_selection("auto", mood=sb.mood)
        item = _current_item()
        if not item.get("draft_id"):
            saved_entry = enqueue_shorts_draft(sb, source_type=str(item.get("source_type") or "studio"), queue_path=queue_path)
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
        if str(sb.bgm_path or "").strip().lower() == "auto":
            sb.bgm_path = resolve_bgm_selection("auto", mood=sb.mood)
        if not sb.scenes:
            _notify(page, "최소 1개 이상의 장면을 추가해주세요.", ft.Colors.ORANGE_700)
            return

        state["busy"] = True
        _refresh_output_buttons()
        progress_bar.visible = True
        progress_bar.value = None
        status_text.value = "🎬 성우 더빙 및 9:16 숏츠 영상 렌더링 중..."
        _safe_page_update(page)

        def _bg() -> None:
            try:
                item = _current_item()
                did = str(item.get("draft_id") or "").strip()
                out_name = f"{did}_{int(time.time())}.mp4" if did else f"custom_{int(time.time())}.mp4"
                out_path = os.path.join(_get_outputs_dir(), out_name)

                def _cb(step: int, total: int, msg: str) -> None:
                    progress_bar.value = step / float(max(1, total))
                    status_text.value = f"[{step}/{total}] {msg}"
                    _safe_page_update(page)

                rendered = render_storyboard(sb, out_path, on_progress=_cb)
                item["output_mp4"] = rendered
                thumb_cand = f"{os.path.splitext(rendered)[0]}_thumb.jpg"
                if os.path.isfile(thumb_cand):
                    item["thumbnail_path"] = thumb_cand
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
                    )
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
        targets: List[str] = []
        if cb_yt.value:
            targets.append("youtube")
        if cb_ig.value:
            targets.append("instagram")
        if cb_fb.value:
            targets.append("facebook")
        if not targets:
            _notify(page, "업로드할 SNS를 1개 이상 선택해주세요.", ft.Colors.ORANGE_700)
            return

        sb = _sync_fields_to_sb()
        if str(sb.bgm_path or "").strip().lower() == "auto":
            sb.bgm_path = resolve_bgm_selection("auto", mood=sb.mood)
        item = _current_item()
        did = str(item.get("draft_id") or "").strip()
        if not did and not sb.scenes:
            _notify(page, "장면이 없어 업로드할 수 없습니다.", ft.Colors.ORANGE_700)
            return

        state["busy"] = True
        progress_bar.visible = True
        progress_bar.value = None
        upload_result_txt.value = "🚀 렌더링 확인 및 SNS 업로드 진행 중..."
        upload_result_txt.color = ft.Colors.BLUE_GREY_700
        _safe_page_update(page)

        def _bg() -> None:
            try:
                if did:
                    update_draft_storyboard(
                        did,
                        sb,
                        output_mp4=str(item.get("output_mp4") or ""),
                        thumbnail_path=str(item.get("thumbnail_path") or ""),
                        clear_stale_mp4=False,
                        queue_path=queue_path,
                    )
                    pub = approve_and_publish_draft(
                        did,
                        platforms=targets,
                        youtube_privacy=str(yt_priv_dd.value or "public"),
                        queue_path=queue_path,
                        config_path=config_path,
                    )
                else:
                    mp4 = str(item.get("output_mp4") or "").strip()
                    if not mp4 or not os.path.isfile(mp4):
                        mp4 = render_storyboard(sb, os.path.join(_get_outputs_dir(), f"custom_{int(time.time())}.mp4"))
                        item["output_mp4"] = mp4
                        thumb_cand = f"{os.path.splitext(mp4)[0]}_thumb.jpg"
                        if os.path.isfile(thumb_cand):
                            item["thumbnail_path"] = thumb_cand
                    pub = publish_video_to_platforms(
                        video_path=mp4,
                        platforms=targets,
                        title=sb.title or sb.hook_text or "라이온 숏츠 #Shorts",
                        description=sb.description,
                        hashtags=sb.hashtags,
                        thumbnail_path=str(item.get("thumbnail_path") or ""),
                        youtube_privacy=str(yt_priv_dd.value or "public"),
                        config_path=config_path,
                    )
                msgs = list(pub.get("success_msgs") or []) + list(pub.get("failure_msgs") or [])
                upload_result_txt.value = " | ".join(msgs) or "업로드 완료"
                upload_result_txt.color = ft.Colors.GREEN_800 if pub.get("succeeded") else ft.Colors.RED_700
                _refresh_output_buttons()
                _notify(page, "업로드 결과: " + " / ".join(msgs), ft.Colors.GREEN_700 if not pub.get("failed") else ft.Colors.ORANGE_800)
            except Exception as ex:
                upload_result_txt.value = f"❌ 업로드 오류: {ex}"
                upload_result_txt.color = ft.Colors.RED_700
                _notify(page, f"업로드 실패: {ex}", ft.Colors.RED_700)
            finally:
                state["busy"] = False
                progress_bar.visible = False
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
                        ft.Text("✏️ 라이온 숏츠 커스텀 에디터 (독립 새 창)", size=17, weight=ft.FontWeight.BOLD, color=ft.Colors.INDIGO_900),
                        header_sub_text,
                    ],
                ),
                ep_switcher_row,
                ft.Row(
                    spacing=8,
                    wrap=True,
                    controls=[
                        ft.OutlinedButton("📂 완성 영상 폴더", icon=ft.Icons.FOLDER_OPEN, on_click=_on_open_dir_click),
                        ft.ElevatedButton("💾 초안 저장", icon=ft.Icons.SAVE, bgcolor=ft.Colors.TEAL_700, color=ft.Colors.WHITE, on_click=_on_save_click),
                        ft.ElevatedButton("🎬 영상 렌더링", icon=ft.Icons.MOVIE_FILTER, bgcolor=ft.Colors.INDIGO_600, color=ft.Colors.WHITE, on_click=_on_render_click),
                        ft.ElevatedButton("🚀 SNS 업로드", icon=ft.Icons.CLOUD_UPLOAD, bgcolor=ft.Colors.BLUE_700, color=ft.Colors.WHITE, on_click=_on_upload_click),
                    ],
                ),
            ],
        ),
    )

    def _on_auto_privacy_blur_click(_e) -> None:
        if state.get("busy"):
            return
        sb = _sync_fields_to_sb()
        if str(sb.bgm_path or "").strip().lower() == "auto":
            sb.bgm_path = resolve_bgm_selection("auto", mood=sb.mood)
        if not sb.scenes:
            return
        state["busy"] = True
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
                    _persist_editor_state(clear_stale_mp4=True)
                    _rebuild_scene_rows()
                    _refresh_cover_preview()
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
                _safe_page_update(page)

        threading.Thread(target=_bg_all, daemon=True).start()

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
                        ft.Text("1) 제목 · 훅 · 성우 · BGM 설정", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900),
                        ft.Row([hook_field, title_field], spacing=8),
                        ft.Row([thumb_field, cta_field], spacing=8),
                        tags_field,
                        ft.Row([theme_dd, voice_dd, bgm_dd], spacing=8, wrap=True),
                        ft.Row([ticker_sw, ticker_field], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        outro_sw,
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
                                ft.Text("2) 장면별 사진·영상 · 자막 · 성우 대본 편집", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.BLUE_GREY_900),
                                ft.Row(
                                    spacing=6,
                                    wrap=True,
                                    controls=[
                                        ft.OutlinedButton(
                                            text="🛡️ 초상권 자동 모자이크",
                                            on_click=_on_auto_privacy_blur_click,
                                        ),
                                        ft.ElevatedButton(
                                            text="➕ 사진·영상 장면 추가",
                                            icon=ft.Icons.ADD_PHOTO_ALTERNATE,
                                            bgcolor=ft.Colors.TEAL_600,
                                            color=ft.Colors.WHITE,
                                            on_click=lambda _: add_media_picker.pick_files(
                                                allow_multiple=True,
                                                allowed_extensions=allowed_exts,
                                            ),
                                        ),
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
                        ft.Text("9:16 커버 미리보기", size=14, weight=ft.FontWeight.BOLD),
                        ft.OutlinedButton("🔄 미리보기 갱신", on_click=_refresh_cover_preview),
                    ],
                ),
                preview_frame,
                progress_bar,
                status_text,
                ft.Row([btn_play_mp4, btn_open_dir], spacing=8, alignment=ft.MainAxisAlignment.CENTER),
                ft.Divider(height=8, color=ft.Colors.BLUE_GREY_100),
                ft.Text("📄 전체 성우 대본 미리보기", size=13, weight=ft.FontWeight.BOLD),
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
                ft.Text("바로 SNS 업로드", size=13, weight=ft.FontWeight.BOLD),
                ft.Row([cb_yt, cb_ig, cb_fb], wrap=True, spacing=6, alignment=ft.MainAxisAlignment.CENTER),
                ft.Row([yt_priv_dd], alignment=ft.MainAxisAlignment.CENTER),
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
) -> Optional[ft.AlertDialog]:
    """Show an interactive 1..3-part series approval popup immediately after blog->Shorts planning."""
    if page is None or not drafts:
        return None

    sorted_drafts = sorted(drafts, key=lambda d: int(d.get("episode_number") or 0))
    conn = get_connection_status(config_path=config_path)
    cb_yt = ft.Checkbox(label="🎬 유튜브", value=bool(conn.get("youtube", {}).get("connected")) or True)
    cb_ig = ft.Checkbox(label="📸 인스타", value=bool(conn.get("instagram", {}).get("connected")))
    cb_fb = ft.Checkbox(label="📘 페북", value=bool(conn.get("facebook", {}).get("connected")))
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

        def _mk_item_actions(target_did: str):
            def _on_edit(_e) -> None:
                launch_shorts_editor_window(draft_id=target_did, page=page)

            def _on_up(_e) -> None:
                plats = _selected_platforms()
                if not plats:
                    _notify(page, "업로드할 SNS를 1개 이상 체크해주세요.", ft.Colors.ORANGE_700)
                    return
                info = item_states[target_did]
                if info.get("status") in ("uploading", "published", "dismissed"):
                    return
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
                        if res.get("succeeded"):
                            info["status"] = "published"
                            info["label"].value = "✅ 업로드 완료: " + " / ".join(msgs)
                            info["label"].color = ft.Colors.GREEN_800
                        else:
                            info["status"] = "failed"
                            info["btn_up"].disabled = False
                            info["label"].value = "❌ 실패: " + " / ".join(msgs)
                            info["label"].color = ft.Colors.RED_700
                        if callable(on_drafts_changed):
                            on_drafts_changed()
                    except Exception as ex:
                        info["status"] = "failed"
                        info["btn_up"].disabled = False
                        info["label"].value = f"❌ 오류: {ex}"
                        info["label"].color = ft.Colors.RED_700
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

        edit_fn, up_fn, dis_fn = _mk_item_actions(did)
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
            btn_upload_all,
        ],
        actions_alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
    )
    _open_dialog(page, dlg)
    return dlg


def _standalone_main(draft_id: str = "", session_file: str = "") -> None:
    def _target(page: ft.Page) -> None:
        page.title = "✏️ 라이온 숏츠 커스텀 에디터"
        page.window.width = 1240
        page.window.height = 840
        page.theme_mode = ft.ThemeMode.LIGHT
        page.bgcolor = ft.Colors.BLUE_GREY_50
        page.padding = 12
        page.add(build_shorts_editor_view(page, draft_id=draft_id, session_file=session_file))

    ft.app(target=_target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Lion Shorts Custom Editor Window")
    parser.add_argument("--draft-id", default="", help="Queued draft ID to edit")
    parser.add_argument("--session-file", default="", help="Temporary session JSON path")
    args = parser.parse_args()
    _standalone_main(draft_id=args.draft_id, session_file=args.session_file)
