# -*- coding: utf-8 -*-
"""Shared Flet dialog: browse free stock video candidates (thumbnails) and pick exactly one to download."""

from __future__ import annotations

import threading
import webbrowser
from typing import Any, Callable, Dict, List, Optional

import flet as ft

from modules.sns.stock_media import (
    STOCK_QUICK_PRESETS,
    download_stock_video_candidate,
    fetch_stock_thumbnail_b64,
    search_stock_video_candidates,
)


def open_stock_video_picker_dialog(
    page: ft.Page,
    *,
    initial_query: str = "",
    on_select_video: Callable[[str], None],
    notify_fn: Optional[Callable[..., None]] = None,
) -> None:
    """Open a modal where the user sees up to 6 safe candidates with thumbnails and picks one."""
    state: Dict[str, Any] = {"busy": False, "seq": 0}
    query_field = ft.TextField(
        label="검색어 (한글/영어)",
        value=(initial_query or "").strip(),
        dense=True,
        text_size=13,
        expand=True,
    )
    status_text = ft.Text("", size=12, color=ft.Colors.BLUE_GREY_800)
    result_list = ft.ListView(expand=True, spacing=10, padding=ft.padding.only(top=4))

    def _safe_update() -> None:
        try:
            page.update()
        except Exception:
            pass

    def _say(msg: str, color: str = ft.Colors.TEAL_700) -> None:
        if notify_fn:
            try:
                notify_fn(msg, color)
                return
            except Exception:
                pass

    def _close(_e=None) -> None:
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

    def _pick(cand: Dict[str, Any]) -> None:
        if state["busy"]:
            return
        state["busy"] = True
        status_text.value = "⏳ 선택한 영상 1개만 다운로드 중..."
        _safe_update()

        def _worker() -> None:
            path = download_stock_video_candidate(cand)
            state["busy"] = False
            if path:
                _close()
                try:
                    on_select_video(path)
                except Exception as ex:
                    _say(f"스톡 영상 적용 오류: {ex}", ft.Colors.RED_700)
            else:
                status_text.value = "❌ 다운로드 실패 (서버가 잠시 막았을 수 있어요). 1분 뒤 다시 눌러주세요."
                _safe_update()

        threading.Thread(target=_worker, daemon=True).start()

    def _build_card(cand: Dict[str, Any], thumb_b64: str) -> ft.Control:
        if thumb_b64:
            thumb: ft.Control = ft.Image(
                src_base64=thumb_b64, width=315, height=166, fit=ft.ImageFit.COVER, border_radius=8
            )
        else:
            thumb = ft.Container(
                width=315, height=166, bgcolor=ft.Colors.BLUE_GREY_100, border_radius=8,
                alignment=ft.alignment.center, content=ft.Icon(ft.Icons.MOVIE, size=40, color=ft.Colors.BLUE_GREY_400),
            )
        tags = ", ".join([t.strip() for t in str(cand.get("tags") or "").split(",") if t.strip()][:5])
        meta = f"⏱️ {int(round(float(cand.get('duration') or 0)))}초 · {cand.get('width')}×{cand.get('height')} · {str(cand.get('provider') or '').title()}"
        page_url = str(cand.get("page_url") or "")
        return ft.Container(
            width=335,
            padding=10,
            border_radius=10,
            bgcolor=ft.Colors.WHITE,
            border=ft.border.all(1, ft.Colors.BLUE_GREY_100),
            content=ft.Column(
                spacing=6,
                controls=[
                    thumb,
                    ft.Text(meta, size=12, weight=ft.FontWeight.BOLD),
                    ft.Text(tags or "-", size=11, color=ft.Colors.BLUE_GREY_600, max_lines=2),
                    ft.Row(
                        spacing=6,
                        controls=[
                            ft.OutlinedButton(
                                "▶ 웹 미리보기",
                                on_click=lambda _, u=page_url: webbrowser.open(u) if u else None,
                            ),
                            ft.ElevatedButton(
                                "✅ 이 영상 선택",
                                bgcolor=ft.Colors.TEAL_700,
                                color=ft.Colors.WHITE,
                                on_click=lambda _, c=cand: _pick(c),
                            ),
                        ],
                    ),
                ],
            ),
        )

    def _run_search(q: str) -> None:
        state["seq"] += 1
        my_seq = state["seq"]
        status_text.value = "⏳ 후보 불러오는 중..."
        result_list.controls = []
        _safe_update()

        def _worker() -> None:
            cands, msg = search_stock_video_candidates(q, limit=6)
            cards: List[ft.Control] = []
            row: List[ft.Control] = []
            for cand in cands:
                if state["seq"] != my_seq:
                    return
                b64 = fetch_stock_thumbnail_b64(str(cand.get("thumbnail_url") or ""), str(cand.get("id") or ""))
                row.append(_build_card(cand, b64))
                if len(row) == 2:
                    cards.append(ft.Row(spacing=10, controls=list(row)))
                    row = []
            if row:
                cards.append(ft.Row(spacing=10, controls=list(row)))
            if state["seq"] != my_seq:
                return
            result_list.controls = cards
            status_text.value = msg
            _safe_update()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_search(_e=None) -> None:
        _run_search((query_field.value or "").strip())

    query_field.on_submit = _on_search
    preset_buttons = [
        ft.OutlinedButton(
            label,
            height=30,
            on_click=lambda _, q=q_val: (setattr(query_field, "value", q), _run_search(q)),
        )
        for label, q_val in STOCK_QUICK_PRESETS
    ]

    dlg = ft.AlertDialog(
        modal=True,
        title=ft.Text("🌐 무료 스톡 영상 고르기 (직접 보고 선택)", weight=ft.FontWeight.BOLD),
        content=ft.Container(
            width=720,
            height=580,
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Row(
                        spacing=8,
                        controls=[query_field, ft.ElevatedButton("🔍 검색", on_click=_on_search)],
                    ),
                    ft.Row(spacing=6, wrap=True, controls=preset_buttons),
                    status_text,
                    result_list,
                ],
            ),
        ),
        actions=[ft.TextButton("닫기", on_click=_close)],
    )
    try:
        page.open(dlg)
    except Exception:
        try:
            page.dialog = dlg
            dlg.open = True
            _safe_update()
        except Exception:
            return
    _run_search((query_field.value or "").strip() or "child studying")
