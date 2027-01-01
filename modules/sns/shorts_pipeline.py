# -*- coding: utf-8 -*-
"""High-level Full-Auto and Semi-Auto pipeline orchestrating storyboard creation and rendering."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from modules.sns.bgm_generator import pick_rotated_bgm
from modules.sns.media_utils import (
    detect_media_type,
    detect_video_highlight_start,
    expand_media_inputs,
    load_default_outro_config,
    probe_media,
)
from modules.sns.models import (
    DEFAULT_SPEECH_RATE,
    MAX_SPEECH_RATE,
    MIN_SPEECH_RATE,
    OutroConfig,
    RenderConfig,
    SceneItem,
    ShortsStoryboard,
    speech_rate_to_speed_preset,
)
from modules.sns.privacy_blur import is_visual_card_path
from modules.sns.shorts_maker import ProgressCallback, ShortsMaker
from modules.sns.sns_copywriter import ShortsCopywriter, _build_fallback_copy, _resolve_api_keys, _strip_json_fences, get_gemini_model
from modules.sns.tts_narrator import compute_scene_voice_padding


def _load_gemini_key() -> str:
    return _resolve_api_keys()[0]
from modules.sns.topic_matcher import (
    get_episode_roadmap_context,
    get_next_episode_number,
    get_series_history,
    match_topic_media,
    record_series_episode,
    record_used_media,
)
from utils.path_utils import get_app_data_dir

_MOTION_CYCLE = ("zoom_punch", "pan_diag_tl_br", "zoom_out", "pan_diag_tr_bl", "zoom_in")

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
    voice_style: str = "gemini_story",
    series_name: str = "",
    episode_number: int = 0,
    source_note: str = "",
    protect_privacy: bool = True,
    target_duration_sec: float = 0.0,
    speech_rate: Optional[float] = None,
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

    eff_target_dur = (
        max(15.0, min(90.0, float(target_duration_sec)))
        if (target_duration_sec is not None and float(target_duration_sec) > 0.0)
        else 0.0
    )
    if eff_target_dur > 0.0:
        target_sec = int(round(eff_target_dur))
        base_dur = round(
            max(1.8, min(8.0, (eff_target_dur + max(0, len(selected) - 1) * 0.22) / float(max(1, len(selected))))),
            1,
        )
    else:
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

    if speech_rate is not None and float(speech_rate) > 0.0:
        eff_speech_rate = round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, float(speech_rate))), 2)
    else:
        try:
            from modules.sns.two_track_automator import get_shorts_speech_rate

            eff_speech_rate = float(get_shorts_speech_rate())
        except Exception:
            eff_speech_rate = DEFAULT_SPEECH_RATE
    eff_speed_preset = speech_rate_to_speed_preset(eff_speech_rate)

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
        render=(
            RenderConfig(
                show_top_ticker=False,
                show_key_point_banner=False,
                full_bleed=True,
                transition_sfx=True,
                bgm_ducking=True,
                append_subscribe_cta=True,
                use_seasonal_intro=True,
                target_duration_sec=round(eff_target_dur, 1) if eff_target_dur > 0.0 else 0.0,
                speech_speed=eff_speed_preset,
                speech_rate=eff_speech_rate,
            )
            if theme not in ("news", "reel")
            else RenderConfig(
                target_duration_sec=round(eff_target_dur, 1) if eff_target_dur > 0.0 else 0.0,
                speech_speed=eff_speed_preset,
                speech_rate=eff_speech_rate,
            )
        ),
    )


def render_storyboard(
    storyboard: ShortsStoryboard,
    output_path: str,
    on_progress: ProgressCallback = None,
    target_date: Any = None,
) -> str:
    """Render any Full-Auto or user-edited Semi-Auto storyboard into an MP4 file."""
    from modules.sns.shorts_maker import parse_iso_date

    result_path = ShortsMaker().render(
        storyboard,
        output_path,
        on_progress=on_progress,
        target_date=parse_iso_date(target_date),
    )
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
    voice_style: str = "gemini_story",
    series_name: str = "",
    episode_number: int = 0,
    on_progress: ProgressCallback = None,
    protect_privacy: bool = True,
    speech_rate: Optional[float] = None,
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
        speech_rate=speech_rate,
    )

    if not output_path:
        temp_dir = os.path.join(get_app_data_dir(), "temp")
        os.makedirs(temp_dir, exist_ok=True)
        output_path = os.path.join(temp_dir, f"shorts_{int(time.time())}.mp4")

    rendered_path = render_storyboard(storyboard, output_path, on_progress=on_progress)
    return rendered_path, storyboard


_CHARS_PER_SEC = {
    "slow": 6.3,
    "normal": 7.1,
    "fast": 7.9,
}


_CPS_BASELINE_RATE = 1.2


def _effective_chars_per_sec(speech_speed: str, speech_rate: float = 0.0) -> float:
    """Compute Korean narration chars/sec for duration estimation (1.2x == 7.1 chars/sec)."""
    try:
        sr = float(speech_rate or 0.0)
    except (TypeError, ValueError):
        sr = 0.0
    if sr > 0.0:
        return round(max(4.5, min(10.0, (7.1 / _CPS_BASELINE_RATE) * sr)), 2)
    return _CHARS_PER_SEC.get(str(speech_speed or "normal").strip().lower(), 7.1)

_MISMATCHED_1MIN_META_RE = re.compile(
    r"(?:딱\s*)?1분\s*(?:만에|안에|동안)\s*(?:핵심만\s*)?(?=(?:알려|정리|확인|살펴|보여|짚어|설명))"
)


def has_mismatched_duration_phrase(text: str, target_sec: float) -> bool:
    """Return True when text contains a '1분 만에 알려...' meta-phrase while target_sec is <= 45s."""
    t_val = float(target_sec or 0.0)
    if not (0.0 < t_val <= 45.0):
        return False
    return bool(_MISMATCHED_1MIN_META_RE.search(str(text or "")))


def clean_mismatched_duration_phrases(text: str, target_sec: float) -> str:
    """Replace mismatched video-length '1분' meta-phrases without touching home-exercise routines."""
    raw = str(text or "")
    t_val = float(target_sec or 0.0)
    if not raw or not (0.0 < t_val <= 45.0):
        return raw
    if not _MISMATCHED_1MIN_META_RE.search(raw):
        return raw
    cleaned = _MISMATCHED_1MIN_META_RE.sub("핵심만 빠르게 ", raw)
    return re.sub(r"\s+", " ", cleaned).strip()


def _cta_to_spoken_teaser(cta: str, next_ep: int, target_sec: float = 40.0) -> str:
    """Convert a short headline CTA into a natural spoken Korean next-episode teaser."""
    cleaned = clean_mismatched_duration_phrases(str(cta or "").replace("*", ""), target_sec)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip("!?.~ ")
    if not cleaned:
        return f"이어지는 {next_ep}부에서 바로 확인해 보세요."

    if cleaned.endswith("공개"):
        stem = cleaned[:-2].rstrip(" ,")
        spoken = f"{stem}, 바로 공개합니다." if stem else f"{next_ep}부에서 바로 공개합니다."
    elif cleaned.endswith(("정리", "안내", "소개")):
        spoken = f"{cleaned}해 드립니다."
    elif cleaned.endswith("확인"):
        spoken = f"{cleaned}해 보세요."
    elif cleaned.endswith(("니다", "세요", "까요", "게요", "어요", "아요", "죠")):
        spoken = f"{cleaned}."
    else:
        spoken = f"{cleaned}, 바로 이어서 알려드립니다."

    if not re.search(rf"(?:{next_ep}\s*(?:부|편|화)|다음\s*(?:편|영상|부))", spoken):
        spoken = f"이어지는 {next_ep}부에서 {spoken}"
    elif spoken.startswith(f"{next_ep}부") and not spoken.startswith("이어지는"):
        spoken = f"이어지는 {spoken}"
    return re.sub(r"\s+", " ", spoken).strip()


_DANGLING_END_QUESTION_RE = re.compile(
    r"(?:언제\s*느끼시나요|어떻게\s*느끼시나요|어떤\s*순간에\s*느끼셨나요|느끼셨나요|"
    r"보셨나요|무엇이었나요|무엇인가요|어떠신가요|어떨까요|궁금하신가요|"
    r"알고\s*계신가요|체크해\s*보셨나요)\s*\??$"
)
_CLOSING_PREDICATE_RE = re.compile(
    r"(?:보세요|바랍니다|드립니다|두세요|주세요|챙기세요|기억하세요|"
    r"정리했습니다|알려드립니다|살펴봅니다|확인합니다|부탁드려요)[.!]?$"
)


def build_subscribe_cta_narration(storyboard: ShortsStoryboard) -> str:
    """Return a warm, natural, value-driven subscribe/like closing line appended after the main script."""
    ep_num = int(getattr(storyboard, "episode_number", 0) or 0)
    total_eps = int(getattr(storyboard, "total_episodes", 0) or 0)
    has_next_part = total_eps > 1 and 0 < ep_num < total_eps
    next_ep = ep_num + 1
    if has_next_part:
        pool = (
            f"{next_ep}부 영상과 앞으로 올라올 유익한 운동·건강 정보를 계속 받아보시려면, 구독과 좋아요 꼭 눌러주세요.",
            f"다음 {next_ep}부와 실생활에 도움 되는 운동·성장 정보를 계속 받아보시려면, 구독과 좋아요 눌러주세요.",
            f"{next_ep}부 내용부터 유익한 건강·운동 정보까지 놓치지 않고 계속 받아보시려면, 구독과 좋아요 꼭 눌러주세요.",
        )
    else:
        pool = (
            "앞으로도 유익한 운동과 건강 정보를 계속 받아보시려면, 구독과 좋아요 꼭 눌러주세요.",
            "다음에 올라올 유익한 운동·건강 정보도 놓치지 않으시려면, 구독과 좋아요 꼭 눌러주세요.",
            "실생활에 도움 되는 성장과 건강 정보, 계속 받아보시려면 구독과 좋아요 눌러주세요.",
        )
    seed_src = f"{getattr(storyboard, 'title', '')}:{getattr(storyboard, 'series_name', '')}:{ep_num}"
    seed = sum(ord(ch) for ch in seed_src)
    return pool[seed % len(pool)]


def polish_final_scene_narration(last_narration: str, ending_cta: str = "") -> str:
    """Ensure the closing narration ends with a complete declarative takeaway instead of a dangling/chopped stub."""
    text = re.sub(r"\s+", " ", str(last_narration or "")).strip()
    if not text:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    if len(sents) >= 2:
        tail = sents[-1]
        if tail.endswith("?"):
            tail_toks = set(re.findall(r"[가-힣]{2,}", tail))
            cta_toks = set(re.findall(r"[가-힣]{2,}", str(ending_cta or "")))
            overlap = 0.0
            if tail_toks and cta_toks:
                overlap = len(tail_toks & cta_toks) / float(min(len(tail_toks), len(cta_toks)))
            if overlap >= 0.55 or _DANGLING_END_QUESTION_RE.search(tail):
                sents[-1] = "오늘 핵심 기준을 기억하고 아이 속도에 맞춰 차근차근 실천해 보세요."
                return " ".join(sents)
        return text

    # Single-sentence ending guards (dangling question or chopped short stub)
    if text.endswith("?") and _DANGLING_END_QUESTION_RE.search(text):
        return f"{text} 오늘 핵심을 기억하고 꾸준히 실천해 보세요."
    compact_len = len(re.sub(r"\s+", "", text))
    if compact_len < 24 and not _CLOSING_PREDICATE_RE.search(text):
        lead = text if text.endswith((".", "!", "?")) else f"{text}."
        return f"{lead} 오늘 핵심을 기억하고 꾸준히 실천해 보세요."
    return text if text.endswith((".", "!", "?")) else f"{text}."


def ensure_ending_continuity(
    narration: str,
    storyboard: ShortsStoryboard,
    target_sec: float = 40.0,
    max_chars: int = 84,
) -> str:
    """Guarantee mid-series episodes end with a natural next-episode teaser instead of an abrupt cutoff."""
    cleaned = re.sub(r"\s+", " ", str(narration or "").replace("*", "")).strip()
    ep_num = int(getattr(storyboard, "episode_number", 0) or 0)
    total_eps = int(getattr(storyboard, "total_episodes", 0) or 0)
    theme_key = str(getattr(storyboard, "theme", "") or "").strip().lower()

    if not (total_eps > 1 and 0 < ep_num < total_eps):
        if cleaned and not cleaned.endswith((".", "!", "?")):
            cleaned += "."
        if cleaned and theme_key not in ("news", "reel"):
            cleaned = polish_final_scene_narration(cleaned, str(getattr(storyboard, "ending_cta", "") or ""))
        return cleaned

    next_ep = ep_num + 1
    bridge_re = rf"(?:{next_ep}\s*(?:부|편|화)|다음\s*(?:편|영상|부)|이어지는\s*(?:편|영상|{next_ep}\s*(?:부|편)))"
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()] if cleaned else []
    if sents and re.search(bridge_re, sents[-1]):
        return cleaned if cleaned.endswith((".", "!", "?")) else f"{cleaned}."

    teaser = _cta_to_spoken_teaser(str(getattr(storyboard, "ending_cta", "") or ""), next_ep, target_sec=target_sec)
    if not cleaned:
        return teaser

    if len(sents) >= 2 and sents[0].endswith("?"):
        return f"{sents[0]} {teaser}"
    if sents and len(sents[0]) + 1 + len(teaser) <= max(54, int(max_chars)):
        lead = sents[0] if sents[0].endswith((".", "!", "?")) else f"{sents[0]}."
        return f"{lead} {teaser}"
    if sents and sents[0].endswith("?"):
        return f"{sents[0]} {teaser}"
    if sents and re.search(bridge_re, cleaned):
        return f"{cleaned if cleaned.endswith(('.', '!', '?')) else cleaned + '.'} {teaser}"
    return teaser


def estimate_storyboard_duration(storyboard: ShortsStoryboard) -> Tuple[int, float]:
    """Return (total_narration_chars, estimated_total_seconds) reflecting speech speed and transitions."""
    ordered = storyboard.ordered_scenes()
    if not ordered:
        return 0, 0.0
    cfg = storyboard.render
    speed = str(getattr(cfg, "speech_speed", "normal") or "normal").strip().lower()
    sr = float(getattr(cfg, "speech_rate", 0.0) or 0.0)
    cps = _effective_chars_per_sec(speed, sr)
    t_sec = float(getattr(cfg, "transition_sec", 0.22) or 0.0)
    target_dur = float(getattr(cfg, "target_duration_sec", 0.0) or 0.0)
    tight = (speed == "fast") or (sr >= 1.25) or (0.0 < target_dur <= 45.0)
    use_tts = str(getattr(storyboard, "voice_style", "gemini_story") or "gemini_story") != "none"

    total_chars = 0
    scene_durs: List[float] = []
    n_scenes = len(ordered)
    for idx, sc in enumerate(ordered):
        txt = str(sc.narration or "").strip()
        clean_len = len(re.sub(r"\s+", "", txt))
        total_chars += clean_len
        if use_tts and txt:
            pad_lead, pad_tail = compute_scene_voice_padding(idx, n_scenes, t_sec, tight=tight)
            spoken_dur = max(1.8, (clean_len / cps) + pad_lead + pad_tail)
            scene_durs.append(max(float(sc.duration or 0.0) * 0.35, spoken_dur))
        else:
            scene_durs.append(max(1.0, float(sc.duration or 3.0)))

    outro_dur = float(storyboard.outro.duration or 0.0) if storyboard.outro.enabled else 0.0
    n_clips = n_scenes + (1 if storyboard.outro.enabled else 0)
    overlap = max(0, n_clips - 1) * t_sec
    est_total = max(1.5, sum(scene_durs) + outro_dur - overlap)
    return total_chars, round(est_total, 1)


_EXPLICIT_DANGLING_MODIFIER_RE = re.compile(
    r"(?:하는|되는|위한|대한|통한|관한|통하는|높이는|깨우는|지키는|"
    r"안전한|자연스러운|바른|빠른|좋은|큰|작은|새로운|중요한|핵심적인|건강한|신나는|"
    r"에서|으로|이랑|보다|까지|부터|처럼|같이)$|"
    r"^(?:꼭|바로|가장|더|매우|아주|함께|혼자|서로|정말|진짜|실제로|실전에서|집에서|오늘)$"
)
_SAFE_TRAILING_PARTICLE_RE = re.compile(r"(?:은|는|을|를|의|에|와)$")
_COMPLETE_KR_PREDICATE_RE = re.compile(
    r"(?:니다|세요|해요|어요|아요|예요|이에요|죠|거든요|잖아요|더라고요|까요|게요|네요|군요|래요|대요|나요|가요|된다|한다|있다|없다|좋다|크다|나다|오다|가다|다|요)[.!?]?$"
)


def _is_dangling_caption_tail(word: str, truncated: bool) -> bool:
    plain = word.replace("*", "").rstrip(".,;:!?")
    if not plain:
        return True
    if _EXPLICIT_DANGLING_MODIFIER_RE.search(plain):
        return True
    if truncated and _SAFE_TRAILING_PARTICLE_RE.search(plain):
        return True
    return False


def _clean_short_caption(text: str, max_chars: int = 14) -> str:
    """Shorten a caption on whole-word boundaries with balanced *emphasis* markers and zero dangling modifiers."""
    raw = re.sub(r"\s+", " ", str(text or "")).strip()
    if not raw:
        return ""
    if raw.count("*") % 2 == 1:
        raw = raw.replace("*", "")
    raw = raw.rstrip(" .,;:")
    plain_len = len(raw.replace("*", ""))
    truncated = plain_len > max_chars
    if not truncated:
        words = raw.split(" ")
    else:
        words = []
        cur = 0
        for w in raw.split(" "):
            w_plain = len(w.replace("*", ""))
            add = w_plain + (1 if words else 0)
            if cur + add <= max_chars:
                words.append(w)
                cur += add
            else:
                break
        if not words:
            return raw.replace("*", "")[:max_chars].rstrip(" .,;:")
    while len(words) > 1:
        tail_raw = words[-1]
        if not truncated and "*" in tail_raw:
            break
        if not _is_dangling_caption_tail(tail_raw, truncated=truncated):
            break
        words.pop()
    out = " ".join(words).rstrip(" .,;:")
    if out.count("*") % 2 == 1:
        out = out.replace("*", "")
    return out


def _offline_tighten_text(text: str, max_chars: int) -> str:
    """Shorten Korean narration cleanly on sentence/clause boundaries without ever chopping mid-phrase (e.g. '안전한.')."""
    clean = re.sub(r"\s+", " ", str(text or "").replace("*", "")).strip()
    if not clean:
        return ""
    max_c = max(16, int(max_chars))
    if len(clean) <= max_c:
        clean_end = clean.rstrip(" ,;:·")
        return clean_end if clean_end.endswith((".", "!", "?")) else f"{clean_end}."

    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    picked = ""
    for s in sents:
        cand = f"{picked} {s}".strip() if picked else s
        if len(cand) <= max_c:
            picked = cand
        else:
            break
    if picked and len(picked) >= 10:
        p_end = picked.rstrip(" ,;:·")
        return p_end if p_end.endswith((".", "!", "?")) else f"{p_end}."

    first_sent = (sents[0] if sents else clean).rstrip(" ,;:·")
    if not first_sent.endswith((".", "!", "?")):
        first_sent += "."

    # Prefer keeping one complete sentence intact over amputating its verb into a broken fragment
    if len(first_sent) <= int(max_c * 1.55):
        return first_sent

    # For very long single sentences, try keeping the main predicate clause after a comma
    if "," in first_sent:
        clauses = [c.strip() for c in first_sent.split(",") if c.strip()]
        for start_i in range(1, len(clauses)):
            tail_clause = ", ".join(clauses[start_i:]).strip().rstrip(" ,;:·")
            if 12 <= len(tail_clause) <= int(max_c * 1.35) and _COMPLETE_KR_PREDICATE_RE.search(tail_clause):
                return tail_clause if tail_clause.endswith((".", "!", "?")) else f"{tail_clause}."

    # Last-resort word trim ONLY if it ends on a clean non-dangling word; otherwise keep complete sentence
    words = first_sent.split(" ")
    buf_words: List[str] = []
    cur = 0
    for w in words:
        add = len(w) + (1 if buf_words else 0)
        if cur + add <= max_c:
            buf_words.append(w)
            cur += add
        else:
            break
    while buf_words and _is_dangling_caption_tail(buf_words[-1], truncated=True):
        buf_words.pop()
    if buf_words:
        cand_out = " ".join(buf_words).rstrip(" ,;:·")
        if len(cand_out) >= 12 and _COMPLETE_KR_PREDICATE_RE.search(cand_out):
            return cand_out if cand_out.endswith((".", "!", "?")) else f"{cand_out}."
    return first_sent


def _ai_compress_scenes(
    storyboard: ShortsStoryboard,
    per_scene_budget: int,
    total_char_budget: int,
    target_sec: float = 40.0,
) -> Optional[List[Dict[str, str]]]:
    gemini_key = _load_gemini_key()
    gemini_key_eff, openai_key_eff = _resolve_api_keys()
    ordered = storyboard.ordered_scenes()
    if not ordered or (not gemini_key and not gemini_key_eff and not openai_key_eff):
        return None

    t_int = int(round(float(target_sec or 40.0)))
    ep_num = int(getattr(storyboard, "episode_number", 0) or 0)
    total_eps = int(getattr(storyboard, "total_episodes", 0) or 0)
    series_name = str(getattr(storyboard, "series_name", "") or "").strip()
    ending_cta = str(getattr(storyboard, "ending_cta", "") or "").strip()
    last_idx = len(ordered) - 1
    is_mid_series = total_eps > 1 and 0 < ep_num < total_eps
    next_ep = ep_num + 1

    prompt_total = max(len(ordered) * 20, int(round(total_char_budget * 0.94)))
    prompt_per = max(20, int(round(per_scene_budget * 0.94)))
    hard_per = max(prompt_per + 6, int(round(per_scene_budget * 1.15)))

    is_news_theme = str(getattr(storyboard, "theme", "action") or "action").strip().lower() == "news"
    if is_mid_series:
        series_rule_block = (
            f"[시리즈 및 마지막 장면 필수 규칙 — 절대 생략 금지]\n"
            f"- 이 영상은 총 {total_eps}부작({series_name or '시리즈'}) 중 **{ep_num}/{total_eps}부**입니다.\n"
            f"- 다음 편 예고(ending_cta): \"{ending_cta or f'{next_ep}부에서 핵심 실전 루틴 공개!'}\"\n"
            f"- **마지막 장면(index {last_idx})은 길이가 짧더라도 절대 {next_ep}부 안내 문장을 빼거나 자르지 말고, 핵심 요약 + '이어지는 {next_ep}부에서 ~ 알려드립니다'로 완결하세요.**\n"
            f"  예: \"그럼 실제 호흡은 어떻게 잡아야 할까요? 이어지는 {next_ep}부에서 호흡법과 눈 피로 푸는 루틴까지 바로 알려드립니다.\"\n"
            f"- 절대 \"호흡법과 눈 피로 회복법입니다.\"처럼 다음 편 언급 없이 뚝 끊기게 끝내지 마세요!\n"
            f"- 단, \"~하는 {ep_num}부였습니다\", \"이상 {ep_num}부였습니다\" 같은 딱딱한 발표투는 금지합니다."
        )
    elif is_news_theme:
        ep_desc = f"총 {total_eps}부작 중 마지막 {ep_num}부" if total_eps > 1 else "단편 완결"
        series_rule_block = (
            f"[마지막 장면 마무리 규칙]\n"
            f"- 이 영상은 **{ep_desc}**입니다. 마무리 CTA: \"{ending_cta or '궁금한 점은 댓글로 남겨주세요!'}\"\n"
            f"- **마지막 장면(index {last_idx})은 전체 내용을 깔끔하게 정리하고 시청자 공감·댓글 유도(CTA)로 자연스럽게 완결하세요.** 명사형으로 뚝 끊기게 끝내지 마세요."
        )
    else:
        ep_desc = f"총 {total_eps}부작 중 마지막 {ep_num}부" if total_eps > 1 else "단편 완결"
        series_rule_block = (
            f"[마지막 장면 마무리 규칙]\n"
            f"- 이 영상은 **{ep_desc}**입니다. 마무리 CTA: \"{ending_cta or '오늘 핵심 포인트, 저장해 두세요!'}\"\n"
            f"- **마지막 장면(index {last_idx})은 본문 핵심을 따뜻하게 정리하는 완결된 평서형 마무리('~실천해 보세요.' / '~기억해 두세요.')에만 집중하세요. 구독·좋아요 멘트는 렌더링 마지막에 별도 추가되므로 대본에 억지로 넣지 말고, 어색한 질문('~보셨나요?', '~무엇이었나요?')으로 뚝 끊기게 끝내지 마세요.**"
        )

    items_json = [
        {
            "index": idx,
            "caption": str(sc.caption or ""),
            "narration": str(sc.narration or ""),
        }
        for idx, sc in enumerate(ordered)
    ]
    tone_rule = (
        "2. **객관 보도 화법 유지 (뉴스 테마)**: 공영방송 탐사보도 아나운서·기자 화법으로 객관적이고 절제된 문체를 유지하세요. "
        "도장 관장님·학부모 인사말이나 과장된 추임새는 절대 넣지 말고, 사실과 근거 위주로 간결하게 압축하세요.\n"
        if is_news_theme
        else (
            "2. **어미 비중 균형 필수**: 현직 도장 관장님이 학부모에게 신뢰감 있으면서도 편안하게 말하듯, **`~합니다 / ~됩니다 / ~보세요`(신뢰·핵심 설명 약 55~60%)**, **`~거든요 / ~잖아요 / ~더라고요` 및 문맥에 자연스러운 `~해요 / ~달라져요 / ~좋아요`(부드러운 현장 공감 약 30~35%)**, **짧은 의문문 `~할까요? / ~보셨나요?`(약 10~15%)** 비중으로 자연스럽게 교차하세요. 같은 종결 어미(`~니다` 또는 `~요`) 3문장 연속 금지! (어색한 `~먼저예요`, `~비결이에요`, 느낌표 남발 금지)\n"
        )
    )
    prompt = f"""아래 {len(ordered)}장면 숏츠 대본을 목표 영상 길이 **약 {t_int}초**에 맞춰 전체 공백 포함 **약 {prompt_total}자(장면당 약 {prompt_per}자)** 안팎으로 자연스럽게 다시 작성(길면 압축, 짧으면 핵심 설명 보강)하세요.

[원본 장면]
{json.dumps(items_json, ensure_ascii=False)}

{series_rule_block}

[압축 및 자연스러운 구어체 규칙 — 매우 중요]
1. **새로 재구성 필수 (중간 잘라내기 절대 금지!)**: 원본 문장을 중간에서 잘라내어 "안전한.", "눈운동."처럼 말이 끊기거나 형용사·조사로 끝나는 어색한 문장을 절대 만들지 마세요. 목표 길이({t_int}초)에 맞춰 각 장면의 핵심 의미만 살려 **장면당 공백 포함 {prompt_per}자 안팎(최대 {hard_per}자 이내)의 완전하고 자연스러운 새 문장(주어+서술어 완결 1~2문장)**으로 처음부터 다시 쓰세요.
{tone_rule}3. **AI·백과사전 상투어 절대 금지**: "단순한 ~가 아닙니다", "~하는 순간입니다", "~하는 과정입니다", "~하는 법을 익힙니다", "~하는 지름길입니다", "극대화", "풀가동", "시각 정보", "신체 반응", "정교하게 연결", "예측 불허", "진짜 실전 편입니다", "핵심 포인트, 지금 바로 확인해 보세요", "이게 바로 첫 번째 비결입니다", "의외로 많은 부모님이 놓치시는", "포착됐습니다", "~하는 1부였습니다"를 쓰지 말고 현장 일상어로 풀어쓰세요.
   - ❌ "상대의 눈빛과 발을 읽고 즉각 반응합니다. 시각 정보와 신체 반응이 정교하게 연결됩니다."
   - ✅ "상대 눈빛이랑 발 움직임을 보고 바로 피해야 하거든요. 눈으로 보고 몸이 움직이는 속도가 확 빨라집니다."
   - ❌ "혼자 하는 운동과는 다릅니다. 예측 불허의 상대를 마주하며 판단력을 기르는 과정입니다."
   - ✅ "혼자 뛰는 운동이랑은 완전히 다릅니다. 상대가 언제 들어올지 모르니까, 스스로 판단하는 힘이 붙거든요."
4. 성우 강약·리듬감이 살도록 [짧은 핵심 한마디 8~16자] + [구체적 이유·방법 20~36자]로 길고 짧은 문장을 교차하고, 필요 시 짧은 질문이나 대비 문장을 넣어 억양이 살아나게 하세요.
5. 각 장면 `narration`은 반드시 마침표(.), 느낌표(!), 물음표(?) 중 하나로 끝내세요(쉼표 끝 금지, `*` 기호 금지).
6. `caption`은 화면 하단 짧은 자막용으로 **6~12자 이내의 완결된 2~3어절 제목**(필요 시 핵심 1단어만 `*단어*` 강조, 마침표 금지, '안전한'처럼 형용사·조사로 끝내기 금지 — 예: `안전한 *실전 수련*`, `눈 피로 *8자 운동*`)으로 새로 쓰세요.
7. 원본 대본에 '1분 만에 알려드릴게요', '1분 안에', '딱 1분' 등 목표 길이({t_int}초)와 맞지 않는 영상 길이 언급이 있으면 반드시 삭제하거나 목표 길이에 맞게 자연스럽게 고치세요.

순수 JSON만 출력:
{{"scenes": [{{"index": 0, "caption": "짧은 *자막*", "narration": "자연스러운 구어체 대본."}}]}}"""

    from config.config import Config
    from modules.sns.sns_copywriter import get_ai_model

    def _run_gem() -> str:
        return Config.call_gemini_rest(
            api_key=gemini_key or gemini_key_eff,
            model=Config.get_gemini_model_for_tier("fast"),
            user_parts=[{"text": prompt}],
            temperature=0.55,
            max_output_tokens=2000,
            thinking_level="minimal",
            response_mime_type="application/json",
            timeout=30,
        )

    def _run_oai() -> str:
        return Config.call_openai_chat_rest(
            api_key=openai_key_eff,
            model=Config.get_openai_model("fast"),
            messages=[
                {"role": "system", "content": "순수 JSON만 출력하세요."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=2000,
            temperature=0.55,
            reasoning_effort="none",
            response_format={"type": "json_object"},
            prompt_cache_key="lion_shorts_compress",
            timeout=30,
        )

    raw = ""
    if Config.prefer_gemini():
        if gemini_key or gemini_key_eff:
            try:
                raw = _run_gem()
            except Exception as gem_err:
                print(f"[Step 2] [ShortsPipeline] Gemini 대본 압축 실패(OpenAI 폴백 확인): {gem_err}")
        if not raw and openai_key_eff:
            try:
                raw = _run_oai()
            except Exception as oai_err:
                print(f"[Step 2] [ShortsPipeline] OpenAI 대본 압축 오류: {oai_err}")
    else:
        if openai_key_eff:
            try:
                raw = _run_oai()
            except Exception as oai_err:
                print(f"[Step 2] [ShortsPipeline] OpenAI 대본 압축 실패(Gemini 폴백): {oai_err}")
        if not raw and (gemini_key or gemini_key_eff):
            try:
                raw = _run_gem()
            except Exception as gem_err:
                print(f"[Step 2] [ShortsPipeline] Gemini 대본 압축 오류: {gem_err}")

    try:
        if not raw:
            return None
        parsed = json.loads(_strip_json_fences(raw))
        rows = parsed.get("scenes") if isinstance(parsed, dict) else None
        if isinstance(rows, list) and len(rows) == len(ordered) and all(isinstance(r, dict) for r in rows):
            indexed: Dict[int, Dict[str, Any]] = {}
            for r in rows:
                try:
                    ri = int(r.get("index"))
                except (TypeError, ValueError):
                    ri = -1
                if 0 <= ri < len(ordered) and ri not in indexed:
                    indexed[ri] = r
            if len(indexed) == len(ordered):
                return [indexed[i] for i in range(len(ordered))]
            return list(rows)
    except Exception as ex:
        print(f"[Step 2] [ShortsPipeline] AI 대본 압축 실패(규칙 압축 폴백): {ex}")
    return None


def compress_storyboard_to_target_duration(
    storyboard: ShortsStoryboard,
    target_sec: float = 40.0,
    speech_speed: str = "normal",
    use_ai: bool = True,
    speech_rate: Optional[float] = None,
) -> Dict[str, Any]:
    """Compress storyboard narrations, captions, motions, and cut durations to fit target_sec (e.g. 30/40/55s)."""
    ordered = storyboard.ordered_scenes()
    t_sec = max(15.0, min(90.0, float(target_sec or 40.0)))
    sp = str(speech_speed or "normal").strip().lower()
    if sp not in ("slow", "normal", "fast"):
        sp = "normal"

    eff_sr = 0.0
    if speech_rate is not None and float(speech_rate) > 0.0:
        eff_sr = round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, float(speech_rate))), 2)
        sp = speech_rate_to_speed_preset(eff_sr)
    elif sp == "normal":
        existing_sr = float(getattr(storyboard.render, "speech_rate", 0.0) or 0.0)
        if existing_sr > 0.0:
            eff_sr = existing_sr

    before_chars, before_est = estimate_storyboard_duration(storyboard)

    if not ordered:
        storyboard.render.target_duration_sec = round(t_sec, 1)
        storyboard.render.speech_speed = sp
        if eff_sr > 0.0:
            storyboard.render.speech_rate = eff_sr
        return {
            "ok": True,
            "used_ai": False,
            "before_chars": 0,
            "after_chars": 0,
            "before_est_sec": 0.0,
            "after_est_sec": 0.0,
            "target_sec": round(t_sec, 1),
            "duration_warning": False,
        }

    n_scenes = len(ordered)
    trans = float(getattr(storyboard.render, "transition_sec", 0.22) or 0.0)
    outro_dur = float(storyboard.outro.duration or 0.0) if storyboard.outro.enabled else 0.0
    n_clips = n_scenes + (1 if storyboard.outro.enabled else 0)
    overlap = max(0, n_clips - 1) * trans
    tight = (sp == "fast") or (eff_sr >= 1.25) or (t_sec <= 45.0)
    total_pad_overhead = (
        sum(sum(compute_scene_voice_padding(i, n_scenes, trans, tight=tight)) for i in range(n_scenes))
        - overlap
    )

    available_speech_sec = max(
        n_scenes * 1.4,
        t_sec - outro_dur - total_pad_overhead,
    )
    cps = _effective_chars_per_sec(sp, eff_sr)
    non_space_total = max(n_scenes * 16, int(round(available_speech_sec * cps)))
    non_space_per_scene = max(16, int(round(non_space_total / float(n_scenes))))
    with_space_total = int(round(non_space_total * 1.28))
    with_space_per_scene = max(22, int(round(with_space_total / float(n_scenes))))

    ai_rows = (
        _ai_compress_scenes(storyboard, with_space_per_scene, with_space_total, target_sec=t_sec)
        if use_ai
        else None
    )
    used_ai = ai_rows is not None

    storyboard.render.target_duration_sec = round(t_sec, 1)
    storyboard.render.speech_speed = sp
    if eff_sr > 0.0:
        storyboard.render.speech_rate = eff_sr

    ep_num_cmp = int(getattr(storyboard, "episode_number", 0) or 0)
    total_eps_cmp = int(getattr(storyboard, "total_episodes", 0) or 0)
    is_mid_series_cmp = total_eps_cmp > 1 and 0 < ep_num_cmp < total_eps_cmp
    bridge_re_cmp = (
        rf"(?:{ep_num_cmp + 1}\s*(?:부|편|화)|다음\s*(?:편|영상|부)|이어지는\s*(?:편|영상|{ep_num_cmp + 1}\s*(?:부|편)))"
        if is_mid_series_cmp
        else ""
    )
    img_cycle = 0
    prev_img_motion = ""
    for idx, sc in enumerate(ordered):
        is_last = idx == n_scenes - 1
        if ai_rows and idx < len(ai_rows):
            row = ai_rows[idx]
            new_nar = clean_mismatched_duration_phrases(
                str(row.get("narration") or "").replace("*", "").strip(),
                t_sec,
            )
            new_cap = str(row.get("caption") or "").strip()
            if new_nar:
                cap_mult = 1.65 if is_last else 1.38
                hard_mult = 1.95 if is_last else 1.75
                ns_len = len(re.sub(r"\s+", "", new_nar))
                if ns_len > int(non_space_per_scene * cap_mult):
                    ai_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", new_nar) if s.strip()]
                    if len(ai_sents) >= 2:
                        if is_last:
                            pair_cand = f"{ai_sents[0]} {ai_sents[-1]}".strip()
                            if len(re.sub(r"\s+", "", pair_cand)) <= int(non_space_per_scene * hard_mult):
                                new_nar = pair_cand
                            elif is_mid_series_cmp and bridge_re_cmp:
                                bridge_sents = [s for s in ai_sents if re.search(bridge_re_cmp, s)]
                                if bridge_sents:
                                    b_last = bridge_sents[-1]
                                    lead_b = f"{ai_sents[0]} {b_last}".strip() if ai_sents[0] != b_last else b_last
                                    if len(re.sub(r"\s+", "", lead_b)) <= int(non_space_per_scene * hard_mult):
                                        new_nar = lead_b
                                    else:
                                        new_nar = b_last
                                else:
                                    new_nar = ai_sents[-1]
                            elif _DANGLING_END_QUESTION_RE.search(ai_sents[-1]):
                                new_nar = ai_sents[0]
                            else:
                                new_nar = ai_sents[-1]
                        else:
                            kept_sents = ""
                            for s_item in ai_sents:
                                cand_s = f"{kept_sents} {s_item}".strip() if kept_sents else s_item
                                if len(re.sub(r"\s+", "", cand_s)) <= int(non_space_per_scene * cap_mult):
                                    kept_sents = cand_s
                                else:
                                    break
                            new_nar = kept_sents or ai_sents[0]
                    if len(re.sub(r"\s+", "", new_nar)) > int(non_space_per_scene * hard_mult):
                        new_nar = _offline_tighten_text(new_nar, int(with_space_per_scene * (1.45 if is_last else 1.25)))
                new_nar = new_nar.rstrip(" ,;:·")
                sc.narration = new_nar if new_nar.endswith((".", "!", "?")) else f"{new_nar}."
            elif sc.narration:
                cleaned_nar = clean_mismatched_duration_phrases(sc.narration, t_sec)
                sc.narration = _offline_tighten_text(
                    cleaned_nar, int(with_space_per_scene * (1.45 if is_last else 1.0))
                )
            if new_cap:
                sc.caption = _clean_short_caption(new_cap, max_chars=14)
            elif sc.caption:
                sc.caption = _clean_short_caption(sc.caption, max_chars=14)
        else:
            if sc.narration:
                cleaned_nar = clean_mismatched_duration_phrases(sc.narration, t_sec)
                target_budget = int(with_space_per_scene * (1.45 if is_last else 1.0))
                if is_last:
                    off_sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned_nar) if s.strip()]
                    if len(off_sents) >= 2 and len(cleaned_nar) > target_budget:
                        pair_off = f"{off_sents[0]} {off_sents[-1]}".strip()
                        if len(pair_off) <= int(target_budget * 1.15):
                            out_nar = pair_off
                        elif is_mid_series_cmp and bridge_re_cmp:
                            b_off = [s for s in off_sents if re.search(bridge_re_cmp, s)]
                            out_nar = b_off[-1] if b_off else _offline_tighten_text(off_sents[-1], target_budget)
                        elif _DANGLING_END_QUESTION_RE.search(off_sents[-1]):
                            out_nar = _offline_tighten_text(off_sents[0], target_budget)
                        else:
                            out_nar = _offline_tighten_text(off_sents[-1], target_budget)
                    else:
                        out_nar = _offline_tighten_text(cleaned_nar, target_budget)
                else:
                    out_nar = _offline_tighten_text(cleaned_nar, target_budget)
                sc.narration = out_nar
            if sc.caption:
                sc.caption = _clean_short_caption(sc.caption, max_chars=14)
        if is_last:
            sc.narration = ensure_ending_continuity(
                sc.narration,
                storyboard,
                target_sec=t_sec,
                max_chars=max(64, int(with_space_per_scene * 1.45)),
            )
        sc.voice_path = ""
        if sc.media_type == "image":
            if is_visual_card_path(sc.media_path):
                sc.motion = "none"
                prev_img_motion = ""
            elif sc.motion == "none":
                prev_img_motion = ""
            else:
                cur_mot = str(sc.motion or "").strip()
                if not cur_mot or cur_mot == prev_img_motion:
                    next_mot = ""
                    if idx + 1 < n_scenes:
                        nxt = ordered[idx + 1]
                        if nxt.media_type == "image" and not is_visual_card_path(nxt.media_path):
                            next_mot = str(nxt.motion or "").strip()
                    for offset in range(len(_MOTION_CYCLE)):
                        cand = _MOTION_CYCLE[(img_cycle + offset) % len(_MOTION_CYCLE)]
                        if cand != prev_img_motion and cand != next_mot:
                            cur_mot = cand
                            img_cycle = (img_cycle + offset + 1) % len(_MOTION_CYCLE)
                            break
                    else:
                        for offset in range(len(_MOTION_CYCLE)):
                            cand = _MOTION_CYCLE[(img_cycle + offset) % len(_MOTION_CYCLE)]
                            if cand != prev_img_motion:
                                cur_mot = cand
                                img_cycle = (img_cycle + offset + 1) % len(_MOTION_CYCLE)
                                break
                    sc.motion = cur_mot
                prev_img_motion = sc.motion
        else:
            prev_img_motion = ""

    # Redistribute cut durations to hit target_sec cleanly
    weights = [max(10, len(re.sub(r"\s+", "", sc.narration or sc.caption or ""))) for sc in ordered]
    w_sum = float(sum(weights) or n_scenes)
    scene_total_target = max(n_scenes * 1.8, t_sec - outro_dur + overlap)
    max_per_scene = min(15.0, max(8.0, scene_total_target / float(max(1, n_scenes))))
    for sc, w in zip(ordered, weights):
        sc.duration = round(max(1.8, min(max_per_scene, scene_total_target * (w / w_sum))), 2)

    after_chars, after_est = estimate_storyboard_duration(storyboard)
    return {
        "ok": True,
        "used_ai": used_ai,
        "before_chars": before_chars,
        "after_chars": after_chars,
        "before_est_sec": before_est,
        "after_est_sec": after_est,
        "target_sec": round(t_sec, 1),
        "duration_warning": after_est > t_sec + 5.0,
    }
