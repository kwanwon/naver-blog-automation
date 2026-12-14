# -*- coding: utf-8 -*-
"""Shared multi-platform SNS publishing dispatcher for PC Shorts Studio and Mobile Web Portal."""

from __future__ import annotations

import os
import secrets
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from modules.sns.meta_uploader import upload_facebook_reel, upload_instagram_reel
from modules.sns.shorts_pipeline import create_shorts_auto
from modules.sns.youtube_uploader import upload_youtube_short
from utils.path_utils import get_app_data_dir

_SUPPORTED_SNS = ("youtube", "instagram", "facebook")
_PLATFORM_LABELS = {
    "youtube": "유튜브 숏츠",
    "instagram": "인스타 릴스",
    "facebook": "페이스북",
}


def _format_social_caption(title: str, description: str, hashtags: Optional[Sequence[str]]) -> str:
    clean_title = str(title or "").strip()
    clean_desc = str(description or "").strip()
    tags_list = [f"#{str(t).strip().lstrip('#')}" for t in (hashtags or []) if str(t).strip()]
    tags_line = " ".join(tags_list[:12])
    parts = [p for p in (clean_title, clean_desc, tags_line) if p]
    return "\n\n".join(parts)[:2200]


def publish_video_to_platforms(
    video_path: str,
    platforms: Sequence[str],
    title: str,
    description: str = "",
    hashtags: Optional[Sequence[str]] = None,
    thumbnail_path: str = "",
    youtube_privacy: str = "unlisted",
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Publish a 9:16 MP4 video across selected SNS platforms with per-platform error isolation."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"업로드할 완성 영상이 없습니다: {video_path}")

    ordered: List[str] = []
    for raw_p in (platforms or []):
        p = str(raw_p or "").strip().lower()
        if p in _SUPPORTED_SNS and p not in ordered:
            ordered.append(p)
    if not ordered:
        raise ValueError("업로드할 SNS 플랫폼(유튜브/인스타/페북)을 1개 이상 선택해주세요.")

    caption_full = _format_social_caption(title, description, hashtags)
    clean_tags = [str(t).strip().lstrip("#") for t in (hashtags or []) if str(t).strip()]

    succeeded: List[str] = []
    failed: List[str] = []
    results: Dict[str, Dict[str, Any]] = {}
    success_msgs: List[str] = []
    failure_msgs: List[str] = []

    print(f"[Step 1] [SNSDispatcher] 멀티 플랫폼 업로드 시작 ({', '.join(ordered)}) (상태: 시도)")

    for plat in ordered:
        lbl = _PLATFORM_LABELS.get(plat, plat)
        try:
            if plat == "youtube":
                res = upload_youtube_short(
                    video_path=video_path,
                    title=title,
                    description=caption_full,
                    tags=clean_tags,
                    privacy_status=youtube_privacy,
                    thumbnail_path=thumbnail_path,
                    config_path=config_path,
                )
            elif plat == "instagram":
                res = upload_instagram_reel(
                    video_path=video_path,
                    caption=caption_full,
                    config_path=config_path,
                )
            else:
                res = upload_facebook_reel(
                    video_path=video_path,
                    description=caption_full,
                    config_path=config_path,
                )

            succeeded.append(plat)
            results[plat] = res
            url = str(res.get("url") or "").strip()
            success_msgs.append(f"{lbl} ✅" + (f" {url}" if url else ""))
        except Exception as ex:
            failed.append(plat)
            results[plat] = {"platform": plat, "error": str(ex)}
            err_str = str(ex)
            err_preview = err_str if len(err_str) <= 240 else f"{err_str[:120]} ... {err_str[-100:]}"
            failure_msgs.append(f"{lbl} ❌ ({err_preview})")
            print(f"[Step 2] [SNSDispatcher] {lbl} 업로드 실패: {ex} (상태: 실패)")

    print(
        f"[Step 3] [SNSDispatcher] SNS 업로드 종료 (성공 {len(succeeded)} / 실패 {len(failed)}) (상태: {'성공' if succeeded else '실패'})"
    )
    return {
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
        "success_msgs": success_msgs,
        "failure_msgs": failure_msgs,
    }


def publish_portal_media_to_sns(
    local_files: Sequence[str],
    platforms: Sequence[str],
    memo: str = "",
    reporter_mode: bool = False,
    youtube_privacy: str = "public",
    config_path: Optional[str] = None,
) -> Tuple[List[str], List[str], List[str], List[str]]:
    """Convert raw Mobile Portal photos/videos into 9:16 Shorts and publish to YouTube/Instagram/Facebook."""
    media_list = [p for p in (local_files or []) if p and os.path.isfile(p)]
    if not media_list:
        req_plats = {str(p or "").strip().lower() for p in (platforms or [])}
        ordered = [p for p in _SUPPORTED_SNS if p in req_plats]
        return [], ordered, [], [f"{_PLATFORM_LABELS.get(p, p)} ❌ (미디어 없음)" for p in ordered]

    out_dir = os.path.join(get_app_data_dir(), "sns_outputs")
    os.makedirs(out_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_mp4 = os.path.join(out_dir, f"portal_shorts_{ts}_{secrets.token_hex(3)}.mp4")

    print(f"[Step 1] [SNSDispatcher] 모바일 포탈 미디어 -> 9:16 숏츠 자동 생성 시작 ({len(media_list)}개) (상태: 시도)")
    rendered_path, sb = create_shorts_auto(
        media_paths=media_list,
        output_path=out_mp4,
        memo=(memo or "").strip() or ("합기도 대회·행사 현장 소식" if reporter_mode else "오늘의 도장 수련 하이라이트"),
        topic="합기도 뉴스" if reporter_mode else "라이온 체육관 홍보",
        theme="news" if reporter_mode else "kids",
        pace="standard",
        voice_style="female_bright" if not reporter_mode else "hyunsu_news",
        use_ai=True,
        use_vision=True,
    )
    thumb_cand = f"{os.path.splitext(rendered_path)[0]}_thumb.jpg"
    thumb_jpg = thumb_cand if os.path.isfile(thumb_cand) else ""

    pub_res = publish_video_to_platforms(
        video_path=rendered_path,
        platforms=platforms,
        title=sb.title or sb.hook_text or "라이온 합기도 숏츠 #Shorts",
        description=sb.description,
        hashtags=sb.hashtags,
        thumbnail_path=thumb_jpg,
        youtube_privacy=youtube_privacy,
        config_path=config_path,
    )
    return (
        list(pub_res["succeeded"]),
        list(pub_res["failed"]),
        list(pub_res["success_msgs"]),
        list(pub_res["failure_msgs"]),
    )
