# -*- coding: utf-8 -*-
"""High-level Full-Auto and Semi-Auto pipeline orchestrating storyboard creation and rendering."""

from __future__ import annotations

import os
import time
from typing import List, Optional, Tuple

from modules.sns.bgm_generator import pick_rotated_bgm
from modules.sns.media_utils import (
    detect_media_type,
    detect_video_highlight_start,
    expand_media_inputs,
    load_default_outro_config,
    probe_media,
)
from modules.sns.models import OutroConfig, SceneItem, ShortsStoryboard
from modules.sns.shorts_maker import ProgressCallback, ShortsMaker
from modules.sns.sns_copywriter import ShortsCopywriter, _build_fallback_copy
from modules.sns.topic_matcher import (
    get_episode_roadmap_context,
    get_next_episode_number,
    get_series_history,
    match_topic_media,
    record_series_episode,
    record_used_media,
)
from utils.path_utils import get_app_data_dir

_MOTION_CYCLE = ("zoom_punch", "pan_right", "zoom_out", "pan_left", "zoom_in")

PACE_TARGETS = {
    "fast": (18.0, 1.8, 3.0),
    "standard": (26.0, 2.2, 4.0),
    "teaching": (45.0, 3.2, 6.0),
    "news": (65.0, 4.5, 8.5),
    "relaxed": (36.0, 3.2, 6.0),
}


def _sample_even(paths: List[str], max_count: int) -> List[str]:
    if len(paths) <= max_count:
        return paths
    if max_count <= 1:
        return paths[:1]
    step = (len(paths) - 1) / float(max_count - 1)
    return [paths[round(i * step)] for i in range(max_count)]


def _compute_base_scene_duration(scene_count: int, pace: str = "standard") -> float:
    target_total, min_sec, max_sec = PACE_TARGETS.get(pace, PACE_TARGETS["standard"])
    count = max(1, int(scene_count))
    raw = (target_total + count * 0.22) / float(count)
    return round(max(min_sec, min(max_sec, raw)), 1)


def resolve_bgm_selection(bgm_path: str, mood: str = "energetic") -> str:
    """Resolve 'auto', 'none'/empty, or explicit file path to a concrete BGM file path."""
    cleaned = (bgm_path or "").strip()
    if cleaned.lower() in ("", "none"):
        return ""
    if cleaned.lower() == "auto":
        return pick_rotated_bgm(mood=mood)
    return cleaned


def build_storyboard(
    media_paths: Optional[List[str]] = None,
    memo: str = "",
    mode: str = "auto",
    use_ai: bool = True,
    use_vision: bool = True,
    bgm_path: str = "auto",
    outro: Optional[OutroConfig] = None,
    max_scenes: int = 10,
    pace: str = "standard",
    topic: str = "",
    theme: str = "action",
    voice_style: str = "female_bright",
    series_name: str = "",
    episode_number: int = 0,
    source_note: str = "",
    protect_privacy: bool = True,
) -> ShortsStoryboard:
    """Create a complete editable ShortsStoryboard from media files or a matched topic."""
    raw_inputs = list(media_paths or [])
    if not raw_inputs and topic:
        match_res = match_topic_media(topic, max_items=max_scenes)
        raw_inputs = list(match_res.get("media_paths") or [])

    resolved_files = expand_media_inputs(raw_inputs)
    if not resolved_files:
        raise ValueError("No supported image or video files were found in the provided inputs.")

    selected = _sample_even(resolved_files, max(1, int(max_scenes)))
    if protect_privacy and use_ai:
        try:
            from modules.sns.privacy_blur import protect_media_paths_privacy

            selected, blur_stats = protect_media_paths_privacy(selected, mode="third_party")
            if int(blur_stats.get("unverified_files") or 0) > 0:
                print(
                    f"[Step 2] [ShortsPipeline] ⚠️ 초상권 자동 점검 미완료 {blur_stats['unverified_files']}장 "
                    f"({', '.join(blur_stats.get('unverified_reasons') or [])}) — 게시 전 얼굴 확인 권장"
                )
        except Exception as blur_err:
            print(f"[Step 2] [ShortsPipeline] ⚠️ 초상권 자동 보호 건너뜀: {blur_err}")

    if outro is not None:
        outro_cfg = outro
    else:
        outro_cfg = load_default_outro_config()
        outro_cfg.enabled = False

    base_dur = _compute_base_scene_duration(len(selected), pace=pace)
    target_sec = int(PACE_TARGETS.get(pace, PACE_TARGETS["standard"])[0])

    resolved_ep = episode_number
    prev_titles: List[str] = []
    roadmap_ctx: dict = {}
    if series_name.strip():
        if resolved_ep <= 0:
            resolved_ep = get_next_episode_number(series_name)
        prev_titles = get_series_history(series_name)
        roadmap_ctx = get_episode_roadmap_context(series_name, resolved_ep)

    next_teaser_hint = str(roadmap_ctx.get("next_teaser_hint") or "")
    total_eps = int(roadmap_ctx.get("total_episodes") or 0)
    current_ep_topic = str(roadmap_ctx.get("current_topic") or "").strip()

    effective_memo = memo.strip() or topic.strip()
    if current_ep_topic and current_ep_topic not in effective_memo:
        effective_memo = f"{effective_memo} (이번 편 핵심: {current_ep_topic})".strip()

    if use_ai:
        copy = ShortsCopywriter().generate_copy(
            media_paths=selected,
            memo=effective_memo,
            dojang_name=outro_cfg.dojang_name,
            scene_count=len(selected),
            use_vision=use_vision,
            theme=theme,
            target_duration_sec=target_sec,
            series_name=series_name,
            episode_number=resolved_ep,
            prev_episodes=prev_titles,
            include_narration=(voice_style != "none"),
            next_episode_hint=next_teaser_hint,
        )
    else:
        copy = _build_fallback_copy(
            scene_count=len(selected),
            memo=effective_memo,
            dojang_name=outro_cfg.dojang_name,
            theme=theme,
        )
        if next_teaser_hint:
            short_teaser = next_teaser_hint.replace("다음 편 예고: ", "").strip()[:26]
            copy["ending_cta"] = short_teaser or copy.get("ending_cta", "")

    captions = copy.get("scene_captions") or []
    narrations = copy.get("scene_narrations") or []
    scenes: List[SceneItem] = []

    for idx, path in enumerate(selected):
        mtype = detect_media_type(path)
        caption = captions[idx] if idx < len(captions) else ""
        narration = narrations[idx] if idx < len(narrations) else ""
        if mtype == "video":
            info = probe_media(path)
            vid_dur = float(info.get("duration") or base_dur)
            clip_dur = round(max(1.8, min(base_dur + 0.8, vid_dur)), 2)
            start_sec = detect_video_highlight_start(path, clip_duration=clip_dur)
            scenes.append(
                SceneItem(
                    media_path=path,
                    media_type="video",
                    duration=clip_dur,
                    start_sec=start_sec,
                    caption=caption,
                    narration=narration,
                    motion="none",
                    keep_original_audio=True,
                    order=idx,
                )
            )
        else:
            scenes.append(
                SceneItem(
                    media_path=path,
                    media_type="image",
                    duration=base_dur,
                    start_sec=0.0,
                    caption=caption,
                    narration=narration,
                    motion=_MOTION_CYCLE[idx % len(_MOTION_CYCLE)],
                    keep_original_audio=False,
                    order=idx,
                )
            )

    mood = str(copy.get("mood") or ("news" if theme == "news" else "energetic"))
    chosen_bgm = resolve_bgm_selection(bgm_path, mood=mood)

    return ShortsStoryboard(
        mode=mode,
        theme=theme,
        voice_style=voice_style,
        series_name=series_name,
        episode_number=resolved_ep,
        total_episodes=total_eps,
        episode_summary=current_ep_topic,
        hook_text=str(copy.get("hook_text") or ""),
        thumbnail_title=str(copy.get("thumbnail_title") or ""),
        ending_cta=str(copy.get("ending_cta") or ""),
        source_note=source_note,
        title=str(copy.get("title") or ""),
        description=str(copy.get("description") or ""),
        hashtags=list(copy.get("hashtags") or []),
        mood=mood,
        bgm_path=chosen_bgm,
        bgm_volume=0.26,
        scenes=scenes,
        outro=outro_cfg,
    )


def render_storyboard(
    storyboard: ShortsStoryboard,
    output_path: str,
    on_progress: ProgressCallback = None,
) -> str:
    """Render any Full-Auto or user-edited Semi-Auto storyboard into an MP4 file."""
    result_path = ShortsMaker().render(storyboard, output_path, on_progress=on_progress)
    try:
        record_used_media([s.media_path for s in storyboard.scenes])
        if storyboard.series_name and storyboard.episode_number > 0:
            record_series_episode(storyboard.series_name, storyboard.episode_number, storyboard.title)
    except Exception:
        pass
    return result_path


def create_shorts_auto(
    media_paths: Optional[List[str]] = None,
    memo: str = "",
    output_path: str = "",
    use_ai: bool = True,
    use_vision: bool = True,
    bgm_path: str = "auto",
    outro: Optional[OutroConfig] = None,
    max_scenes: int = 10,
    pace: str = "standard",
    topic: str = "",
    theme: str = "action",
    voice_style: str = "female_bright",
    series_name: str = "",
    episode_number: int = 0,
    on_progress: ProgressCallback = None,
    protect_privacy: bool = True,
) -> Tuple[str, ShortsStoryboard]:
    """One-shot Full-Auto pipeline: analyze inputs, generate storyboard, and render MP4."""
    storyboard = build_storyboard(
        media_paths=media_paths,
        memo=memo,
        mode="auto",
        use_ai=use_ai,
        use_vision=use_vision,
        bgm_path=bgm_path,
        outro=outro,
        max_scenes=max_scenes,
        pace=pace,
        topic=topic,
        theme=theme,
        voice_style=voice_style,
        series_name=series_name,
        episode_number=episode_number,
        protect_privacy=protect_privacy,
    )

    if not output_path:
        temp_dir = os.path.join(get_app_data_dir(), "temp")
        os.makedirs(temp_dir, exist_ok=True)
        output_path = os.path.join(temp_dir, f"shorts_{int(time.time())}.mp4")

    rendered_path = render_storyboard(storyboard, output_path, on_progress=on_progress)
    return rendered_path, storyboard
