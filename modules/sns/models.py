# -*- coding: utf-8 -*-
"""Data models and JSON storyboard schema for v2.0 Shorts/SNS automation."""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Tuple

VALID_MOTIONS = (
    "zoom_in",
    "zoom_out",
    "pan_left",
    "pan_right",
    "zoom_punch",
    "pan_diag_tl_br",
    "pan_diag_tr_bl",
    "none",
)
VALID_SPEECH_SPEEDS = ("slow", "normal", "fast")
DEFAULT_SPEECH_RATE = 1.3
MIN_SPEECH_RATE = 0.85
MAX_SPEECH_RATE = 1.50
SPEECH_RATE_OPTIONS: Tuple[Tuple[str, str], ...] = (
    ("0.95", "🐢 0.95배 (차분하게)"),
    ("1.0", "🗣️ 1.0배 (원속도)"),
    ("1.1", "🙂 1.1배 (약간 빠르게)"),
    ("1.2", "⚡ 1.2배 (빠르게)"),
    ("1.3", "🚀 1.3배 (기본 추천)"),
    ("1.4", "🔥 1.4배 (박진감)"),
    ("1.5", "⚡ 1.5배 (초고속)"),
)


def format_speech_rate_key(rate: float) -> str:
    """Format speech rate float to dropdown key ('1.0', '1.2', '0.95', etc.)."""
    try:
        val = float(rate)
    except (TypeError, ValueError):
        val = DEFAULT_SPEECH_RATE
    if not math.isfinite(val) or val <= 0.0:
        val = DEFAULT_SPEECH_RATE
    val = round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, val)), 2)
    text = f"{val:.2f}".rstrip("0").rstrip(".")
    if "." not in text:
        return f"{text}.0"
    return text


def speech_rate_to_speed_preset(rate: float) -> str:
    """Map numeric speech rate multiplier to legacy 'slow'|'normal'|'fast' preset."""
    try:
        val = float(rate)
    except (TypeError, ValueError):
        val = DEFAULT_SPEECH_RATE
    if val <= 1.05:
        return "slow"
    if val >= 1.28:
        return "fast"
    return "normal"
VALID_MEDIA_TYPES = ("image", "video")
VALID_MOODS = ("energetic", "warm", "epic", "news", "jump", "fun")
VALID_MODES = ("auto", "semi")
VALID_THEMES = ("action", "news", "kids", "series", "reel")
VALID_REEL_PRESETS = ("auto", "action_match", "kids_play", "growth_warm")
VALID_COLOR_GRADES = ("", "cinema_punch", "warm_bright", "clean_film")
VALID_VOICES = (
    "gemini_news",
    "gemini_story",
    "gemini_bright_f",
    "hyunsu_news",
    "hyunsu_bright",
    "male_news",
    "female_bright",
    "male_calm",
    "openai_news",
    "openai_story",
    "none",
)
VALID_CAPTION_MODES = ("auto", "summary", "full", "snapshot")
VALID_SCORE_SIDES = ("blue", "red", "gold")
VALID_STICKER_POS = ("top_right", "top_left", "mid_right", "bottom_right")
VALID_FRAMING_MODES = ("", "fullscreen_track", "group_pan")


def _coerce_rgb(value: Any, default: Tuple[int, int, int]) -> Tuple[int, int, int]:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return tuple(max(0, min(255, int(c))) for c in value)  # type: ignore[return-value]
        except (TypeError, ValueError):
            pass
    return default


def _safe_float(val: Any, default: float) -> float:
    if val is None or val == "":
        return default
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_int(val: Any, default: int) -> int:
    if val is None or val == "":
        return default
    try:
        f_val = float(val)
        if not math.isfinite(f_val):
            return default
        return int(f_val)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    return str(val)


@dataclass
class SceneItem:
    """Single visual scene (photo or video clip) inside a Shorts storyboard."""

    media_path: str
    media_type: str = "image"
    duration: float = 3.0
    start_sec: float = 0.0
    caption: str = ""
    narration: str = ""
    voice_path: str = ""
    motion: str = "zoom_in"
    keep_original_audio: bool = True
    order: int = 0
    fact_source: str = ""
    caption_mode: str = "auto"
    speed_factor: float = 1.0
    reverse: bool = False
    video_zoom: float = 1.0
    video_focus_x: float = 0.5
    video_focus_y: float = 0.5
    replay_badge: str = ""
    score_popup_text: str = ""
    score_popup_x: float = 0.5
    score_popup_y: float = 0.42
    score_popup_delay: float = 0.35
    score_popup_side: str = "blue"
    coach_note: str = ""
    score_popups: List[Dict[str, Any]] = field(default_factory=list)
    sticker_path: str = ""
    sticker_pos: str = "top_right"
    framing_mode: str = ""
    track_points: List[List[float]] = field(default_factory=list)
    impact_zoom_start: float = 0.0
    impact_zoom_at_sec: float = 0.0
    impact_point_x: float = 0.0
    impact_point_y: float = 0.0
    impact_sec: float = 0.0
    thumbnail_sec: float = 0.0

    def __post_init__(self) -> None:
        self.media_type = self.media_type if self.media_type in VALID_MEDIA_TYPES else "image"
        self.duration = max(0.55, _safe_float(self.duration, 3.0))
        self.start_sec = max(0.0, _safe_float(self.start_sec, 0.0))
        self.caption = _safe_str(self.caption).strip()
        self.narration = _safe_str(self.narration).strip()
        self.voice_path = _safe_str(self.voice_path).strip()
        self.motion = self.motion if self.motion in VALID_MOTIONS else "zoom_in"
        self.keep_original_audio = bool(self.keep_original_audio)
        self.order = _safe_int(self.order, 0)
        self.fact_source = _safe_str(self.fact_source).strip()
        self.caption_mode = self.caption_mode if self.caption_mode in VALID_CAPTION_MODES else "auto"
        self.speed_factor = max(0.20, min(2.20, _safe_float(self.speed_factor, 1.0)))
        self.reverse = bool(self.reverse)
        self.video_zoom = max(1.0, min(4.50, _safe_float(self.video_zoom, 1.0)))
        self.video_focus_x = max(0.05, min(0.95, _safe_float(self.video_focus_x, 0.5)))
        self.video_focus_y = max(0.05, min(0.95, _safe_float(self.video_focus_y, 0.5)))
        self.replay_badge = _safe_str(self.replay_badge).strip()
        self.score_popup_text = _safe_str(self.score_popup_text).strip()
        self.score_popup_x = max(0.10, min(0.90, _safe_float(self.score_popup_x, 0.5)))
        self.score_popup_y = max(0.18, min(0.72, _safe_float(self.score_popup_y, 0.42)))
        self.score_popup_delay = max(0.0, min(10.0, _safe_float(self.score_popup_delay, 0.35)))
        s_side = _safe_str(self.score_popup_side, "blue").strip().lower()
        self.score_popup_side = s_side if s_side in VALID_SCORE_SIDES else "blue"
        self.coach_note = _safe_str(self.coach_note).strip()
        raw_popups = self.score_popups if isinstance(self.score_popups, list) else []
        cleaned_popups: List[Dict[str, Any]] = []
        for item in raw_popups[:3]:
            if not isinstance(item, dict):
                continue
            p_txt = _safe_str(item.get("text"), "").strip()
            if not p_txt:
                continue
            p_side = _safe_str(item.get("side"), "blue").strip().lower()
            cleaned_popups.append(
                {
                    "text": p_txt,
                    "x": max(0.10, min(0.90, _safe_float(item.get("x"), 0.5))),
                    "y": max(0.18, min(0.72, _safe_float(item.get("y"), 0.42))),
                    "delay": max(0.0, min(10.0, _safe_float(item.get("delay"), 0.35))),
                    "side": p_side if p_side in VALID_SCORE_SIDES else "blue",
                }
            )
        self.score_popups = cleaned_popups
        self.sticker_path = _safe_str(self.sticker_path).strip()
        st_pos = _safe_str(self.sticker_pos, "top_right").strip().lower()
        self.sticker_pos = st_pos if st_pos in VALID_STICKER_POS else "top_right"
        f_mode = _safe_str(self.framing_mode, "").strip().lower()
        self.framing_mode = f_mode if f_mode in VALID_FRAMING_MODES else ""
        raw_tp = self.track_points if isinstance(self.track_points, list) else []
        cleaned_tp: List[List[float]] = []
        for pt in raw_tp[:60]:
            if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                t_rel = max(0.0, _safe_float(pt[0], 0.0))
                cx_n = max(0.05, min(0.95, _safe_float(pt[1], 0.5)))
                cy_n = max(0.05, min(0.95, _safe_float(pt[2], 0.55)))
                cleaned_tp.append([round(t_rel, 3), round(cx_n, 4), round(cy_n, 4)])
        cleaned_tp.sort(key=lambda item: item[0])
        self.track_points = cleaned_tp
        iz0 = _safe_float(self.impact_zoom_start, 0.0)
        self.impact_zoom_start = 0.0 if iz0 <= 0.0 else max(1.0, min(2.20, iz0))
        self.impact_zoom_at_sec = max(0.0, min(15.0, _safe_float(self.impact_zoom_at_sec, 0.0)))
        ipx = _safe_float(self.impact_point_x, 0.0)
        ipy = _safe_float(self.impact_point_y, 0.0)
        self.impact_point_x = 0.0 if ipx <= 0.0 else max(0.05, min(0.95, ipx))
        self.impact_point_y = 0.0 if ipy <= 0.0 else max(0.05, min(0.95, ipy))
        self.impact_sec = max(0.0, _safe_float(self.impact_sec, 0.0))
        self.thumbnail_sec = max(0.0, _safe_float(self.thumbnail_sec, 0.0))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SceneItem":
        return cls(
            media_path=_safe_str(data.get("media_path"), ""),
            media_type=_safe_str(data.get("media_type"), "image"),
            duration=_safe_float(data.get("duration"), 3.0),
            start_sec=_safe_float(data.get("start_sec"), 0.0),
            caption=_safe_str(data.get("caption"), ""),
            narration=_safe_str(data.get("narration"), ""),
            voice_path=_safe_str(data.get("voice_path"), ""),
            motion=_safe_str(data.get("motion"), "zoom_in"),
            keep_original_audio=bool(True if data.get("keep_original_audio") is None else data.get("keep_original_audio")),
            order=_safe_int(data.get("order"), 0),
            fact_source=_safe_str(data.get("fact_source"), ""),
            caption_mode=_safe_str(data.get("caption_mode"), "auto"),
            speed_factor=_safe_float(data.get("speed_factor"), 1.0),
            reverse=bool(data.get("reverse", False)),
            video_zoom=_safe_float(data.get("video_zoom"), 1.0),
            video_focus_x=_safe_float(data.get("video_focus_x"), 0.5),
            video_focus_y=_safe_float(data.get("video_focus_y"), 0.5),
            replay_badge=_safe_str(data.get("replay_badge"), ""),
            score_popup_text=_safe_str(data.get("score_popup_text"), ""),
            score_popup_x=_safe_float(data.get("score_popup_x"), 0.5),
            score_popup_y=_safe_float(data.get("score_popup_y"), 0.42),
            score_popup_delay=_safe_float(data.get("score_popup_delay"), 0.35),
            score_popup_side=_safe_str(data.get("score_popup_side"), "blue"),
            coach_note=_safe_str(data.get("coach_note"), ""),
            score_popups=list(data.get("score_popups")) if isinstance(data.get("score_popups"), list) else [],
            sticker_path=_safe_str(data.get("sticker_path"), ""),
            sticker_pos=_safe_str(data.get("sticker_pos"), "top_right"),
            framing_mode=_safe_str(data.get("framing_mode"), ""),
            track_points=list(data.get("track_points")) if isinstance(data.get("track_points"), list) else [],
            impact_zoom_start=_safe_float(data.get("impact_zoom_start"), 0.0),
            impact_zoom_at_sec=_safe_float(data.get("impact_zoom_at_sec"), 0.0),
            impact_point_x=_safe_float(data.get("impact_point_x"), 0.0),
            impact_point_y=_safe_float(data.get("impact_point_y"), 0.0),
            impact_sec=_safe_float(data.get("impact_sec"), 0.0),
            thumbnail_sec=_safe_float(data.get("thumbnail_sec"), 0.0),
        )


@dataclass
class OutroConfig:
    """Optional branding outro card configuration (disabled by default for retention)."""

    enabled: bool = False
    duration: float = 2.8
    dojang_name: str = ""
    subtitle: str = ""
    phone: str = ""
    cta_text: str = "체험 수업 · 상담 문의"
    logo_path: str = ""
    bg_color: Tuple[int, int, int] = (15, 23, 42)
    accent_color: Tuple[int, int, int] = (245, 158, 11)

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        self.duration = max(1.2, min(6.0, _safe_float(self.duration, 2.8)))
        self.dojang_name = _safe_str(self.dojang_name).strip()
        self.subtitle = _safe_str(self.subtitle).strip()
        self.phone = _safe_str(self.phone).strip()
        self.cta_text = _safe_str(self.cta_text, "체험 수업 · 상담 문의").strip() or "체험 수업 · 상담 문의"
        self.logo_path = _safe_str(self.logo_path).strip()
        self.bg_color = _coerce_rgb(self.bg_color, (15, 23, 42))
        self.accent_color = _coerce_rgb(self.accent_color, (245, 158, 11))

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["bg_color"] = list(self.bg_color)
        data["accent_color"] = list(self.accent_color)
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OutroConfig":
        return cls(
            enabled=bool(data.get("enabled", False)),
            duration=_safe_float(data.get("duration"), 2.8),
            dojang_name=_safe_str(data.get("dojang_name"), ""),
            subtitle=_safe_str(data.get("subtitle"), ""),
            phone=_safe_str(data.get("phone"), ""),
            cta_text=_safe_str(data.get("cta_text"), "체험 수업 · 상담 문의"),
            logo_path=_safe_str(data.get("logo_path"), ""),
            bg_color=_coerce_rgb(data.get("bg_color"), (15, 23, 42)),
            accent_color=_coerce_rgb(data.get("accent_color"), (245, 158, 11)),
        )


@dataclass
class RenderConfig:
    """Output video encoding and canvas layout settings (supports 15s-90s Shorts/Reels)."""

    width: int = 1080
    height: int = 1920
    fps: int = 30
    transition_sec: float = 0.22
    max_total_duration: float = 88.0
    video_bitrate: str = "6M"
    audio_bitrate: str = "128k"
    font_path: str = ""
    show_progress_bar: bool = False
    sync_narration_subtitles: bool = True
    show_top_ticker: bool = True
    top_ticker_text: str = ""
    full_bleed: bool = False
    show_key_point_banner: bool = True
    transition_sfx: bool = False
    target_duration_sec: float = 0.0
    speech_speed: str = "normal"
    speech_rate: float = 0.0
    dynamic_cut_split: bool = True
    subtitle_max_chars: int = 16
    reel_preset: str = ""
    color_grade: str = ""
    bgm_ducking: bool = False
    blur_referee_faces: bool = False
    append_subscribe_cta: bool = False
    use_seasonal_intro: bool = False

    def __post_init__(self) -> None:
        self.width = max(360, _safe_int(self.width, 1080))
        self.height = max(640, _safe_int(self.height, 1920))
        if self.width % 2 != 0:
            self.width += 1
        if self.height % 2 != 0:
            self.height += 1
        self.fps = max(24, min(60, _safe_int(self.fps, 30)))
        self.transition_sec = max(0.0, min(1.0, _safe_float(self.transition_sec, 0.22)))
        self.max_total_duration = max(10.0, min(90.0, _safe_float(self.max_total_duration, 88.0)))
        self.video_bitrate = _safe_str(self.video_bitrate, "6M").strip() or "6M"
        self.audio_bitrate = _safe_str(self.audio_bitrate, "128k").strip() or "128k"
        self.font_path = _safe_str(self.font_path).strip()
        self.show_progress_bar = bool(self.show_progress_bar)
        self.sync_narration_subtitles = bool(self.sync_narration_subtitles)
        self.show_top_ticker = bool(self.show_top_ticker)
        self.top_ticker_text = _safe_str(self.top_ticker_text).strip()
        self.full_bleed = bool(self.full_bleed)
        self.show_key_point_banner = bool(self.show_key_point_banner)
        self.transition_sfx = bool(self.transition_sfx)
        t_dur = _safe_float(self.target_duration_sec, 0.0)
        self.target_duration_sec = 0.0 if t_dur <= 0.0 else max(15.0, min(90.0, t_dur))
        sp = _safe_str(self.speech_speed, "normal").strip().lower()
        self.speech_speed = sp if sp in VALID_SPEECH_SPEEDS else "normal"
        sr = _safe_float(self.speech_rate, 0.0)
        self.speech_rate = 0.0 if sr <= 0.0 else round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, sr)), 2)
        self.dynamic_cut_split = bool(self.dynamic_cut_split)
        self.subtitle_max_chars = max(10, min(32, _safe_int(self.subtitle_max_chars, 16)))
        rp = _safe_str(self.reel_preset, "").strip().lower()
        self.reel_preset = rp if rp in ("", "action_match", "kids_play", "growth_warm") else ""
        cg = _safe_str(self.color_grade, "").strip().lower()
        self.color_grade = cg if cg in VALID_COLOR_GRADES else ""
        self.bgm_ducking = bool(self.bgm_ducking)
        self.blur_referee_faces = bool(self.blur_referee_faces)
        self.append_subscribe_cta = bool(self.append_subscribe_cta)
        self.use_seasonal_intro = bool(self.use_seasonal_intro)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RenderConfig":
        return cls(
            width=_safe_int(data.get("width"), 1080),
            height=_safe_int(data.get("height"), 1920),
            fps=_safe_int(data.get("fps"), 30),
            transition_sec=_safe_float(data.get("transition_sec"), 0.22),
            max_total_duration=_safe_float(data.get("max_total_duration"), 88.0),
            video_bitrate=_safe_str(data.get("video_bitrate"), "6M"),
            audio_bitrate=_safe_str(data.get("audio_bitrate"), "128k"),
            font_path=_safe_str(data.get("font_path"), ""),
            show_progress_bar=bool(data.get("show_progress_bar", False)),
            sync_narration_subtitles=bool(True if data.get("sync_narration_subtitles") is None else data.get("sync_narration_subtitles")),
            show_top_ticker=bool(True if data.get("show_top_ticker") is None else data.get("show_top_ticker")),
            top_ticker_text=_safe_str(data.get("top_ticker_text"), ""),
            full_bleed=bool(data.get("full_bleed", False)),
            show_key_point_banner=bool(True if data.get("show_key_point_banner") is None else data.get("show_key_point_banner")),
            transition_sfx=bool(data.get("transition_sfx", False)),
            target_duration_sec=_safe_float(data.get("target_duration_sec"), 0.0),
            speech_speed=_safe_str(data.get("speech_speed"), "normal"),
            speech_rate=_safe_float(data.get("speech_rate"), 0.0),
            dynamic_cut_split=bool(True if data.get("dynamic_cut_split") is None else data.get("dynamic_cut_split")),
            subtitle_max_chars=_safe_int(data.get("subtitle_max_chars"), 16),
            reel_preset=_safe_str(data.get("reel_preset"), ""),
            color_grade=_safe_str(data.get("color_grade"), ""),
            bgm_ducking=bool(data.get("bgm_ducking", False)),
            blur_referee_faces=bool(data.get("blur_referee_faces", False)),
            append_subscribe_cta=bool(data.get("append_subscribe_cta", False)),
            use_seasonal_intro=bool(data.get("use_seasonal_intro", False)),
        )


@dataclass
class ShortsStoryboard:
    """Editable storyboard blueprint shared by Full-Auto and Semi-Auto workflows."""

    mode: str = "auto"
    theme: str = "action"
    voice_style: str = "gemini_story"
    series_name: str = ""
    episode_number: int = 0
    total_episodes: int = 0
    episode_summary: str = ""
    fact_check_notes: List[str] = field(default_factory=list)
    hook_text: str = ""
    thumbnail_title: str = ""
    thumbnail_subtitle: str = ""
    thumbnail_offset_ms: int = 0
    ending_cta: str = ""
    source_note: str = ""
    title: str = ""
    description: str = ""
    first_comment: str = ""
    hashtags: List[str] = field(default_factory=list)
    mood: str = "energetic"
    bgm_path: str = ""
    bgm_volume: float = 0.26
    scenes: List[SceneItem] = field(default_factory=list)
    outro: OutroConfig = field(default_factory=OutroConfig)
    render: RenderConfig = field(default_factory=RenderConfig)

    def __post_init__(self) -> None:
        self.mode = self.mode if self.mode in VALID_MODES else "auto"
        self.theme = self.theme if self.theme in VALID_THEMES else "action"
        self.voice_style = self.voice_style if self.voice_style in VALID_VOICES else "gemini_story"
        self.series_name = _safe_str(self.series_name).strip()
        self.episode_number = max(0, _safe_int(self.episode_number, 0))
        self.total_episodes = max(0, _safe_int(self.total_episodes, 0))
        if self.total_episodes > 0 and self.episode_number > self.total_episodes:
            self.total_episodes = self.episode_number
        self.episode_summary = _safe_str(self.episode_summary).strip()
        self.fact_check_notes = [str(n).strip() for n in (self.fact_check_notes or []) if str(n).strip()]
        self.hook_text = _safe_str(self.hook_text).strip()
        self.thumbnail_title = _safe_str(self.thumbnail_title).strip()
        self.thumbnail_subtitle = _safe_str(self.thumbnail_subtitle).strip()
        self.thumbnail_offset_ms = max(0, _safe_int(self.thumbnail_offset_ms, 0))
        self.ending_cta = _safe_str(self.ending_cta).strip()
        self.source_note = _safe_str(self.source_note).strip()
        self.title = _safe_str(self.title).strip()
        self.description = _safe_str(self.description).strip()
        self.first_comment = _safe_str(self.first_comment).strip()
        self.hashtags = [str(tag).strip().lstrip("#") for tag in (self.hashtags or []) if str(tag).strip()]
        self.mood = self.mood if self.mood in VALID_MOODS else "energetic"
        self.bgm_path = _safe_str(self.bgm_path).strip()
        self.bgm_volume = max(0.0, min(1.0, _safe_float(self.bgm_volume, 0.26)))

    def ordered_scenes(self) -> List[SceneItem]:
        """Return scenes sorted by explicit order while preserving original sequence on ties."""
        return [
            scene
            for _, scene in sorted(enumerate(self.scenes), key=lambda pair: (pair[1].order, pair[0]))
        ]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "theme": self.theme,
            "voice_style": self.voice_style,
            "series_name": self.series_name,
            "episode_number": self.episode_number,
            "total_episodes": self.total_episodes,
            "episode_summary": self.episode_summary,
            "fact_check_notes": list(self.fact_check_notes),
            "hook_text": self.hook_text,
            "thumbnail_title": self.thumbnail_title,
            "thumbnail_subtitle": self.thumbnail_subtitle,
            "thumbnail_offset_ms": self.thumbnail_offset_ms,
            "ending_cta": self.ending_cta,
            "source_note": self.source_note,
            "title": self.title,
            "description": self.description,
            "first_comment": self.first_comment,
            "hashtags": list(self.hashtags),
            "mood": self.mood,
            "bgm_path": self.bgm_path,
            "bgm_volume": self.bgm_volume,
            "scenes": [scene.to_dict() for scene in self.ordered_scenes()],
            "outro": self.outro.to_dict(),
            "render": self.render.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ShortsStoryboard":
        raw_scenes = data.get("scenes")
        scenes_raw = raw_scenes if isinstance(raw_scenes, list) else []
        outro_raw = data.get("outro") or {}
        render_raw = data.get("render") or {}
        raw_tags = data.get("hashtags")
        if isinstance(raw_tags, str):
            tags_list = [t for t in raw_tags.replace(",", " ").split() if t.strip()]
        elif isinstance(raw_tags, list):
            tags_list = raw_tags
        else:
            tags_list = []
        raw_notes = data.get("fact_check_notes")
        notes_list = raw_notes if isinstance(raw_notes, list) else ([str(raw_notes)] if raw_notes else [])
        return cls(
            mode=_safe_str(data.get("mode"), "auto"),
            theme=_safe_str(data.get("theme"), "action"),
            voice_style=_safe_str(data.get("voice_style"), "gemini_story"),
            series_name=_safe_str(data.get("series_name"), ""),
            episode_number=_safe_int(data.get("episode_number"), 0),
            total_episodes=_safe_int(data.get("total_episodes"), 0),
            episode_summary=_safe_str(data.get("episode_summary"), ""),
            fact_check_notes=notes_list,
            hook_text=_safe_str(data.get("hook_text"), ""),
            thumbnail_title=_safe_str(data.get("thumbnail_title"), ""),
            thumbnail_subtitle=_safe_str(data.get("thumbnail_subtitle"), ""),
            thumbnail_offset_ms=_safe_int(data.get("thumbnail_offset_ms"), 0),
            ending_cta=_safe_str(data.get("ending_cta"), ""),
            source_note=_safe_str(data.get("source_note"), ""),
            title=_safe_str(data.get("title"), ""),
            description=_safe_str(data.get("description"), ""),
            first_comment=_safe_str(data.get("first_comment"), ""),
            hashtags=tags_list,
            mood=_safe_str(data.get("mood"), "energetic"),
            bgm_path=_safe_str(data.get("bgm_path"), ""),
            bgm_volume=_safe_float(data.get("bgm_volume"), 0.26),
            scenes=[SceneItem.from_dict(item) for item in scenes_raw if isinstance(item, dict)],
            outro=OutroConfig.from_dict(outro_raw if isinstance(outro_raw, dict) else {}),
            render=RenderConfig.from_dict(render_raw if isinstance(render_raw, dict) else {}),
        )

    def save(self, json_path: str) -> str:
        """Persist storyboard JSON for Semi-Auto inspection or editing."""
        abs_path = os.path.abspath(json_path)
        parent = os.path.dirname(abs_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(abs_path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        return abs_path

    @classmethod
    def load(cls, json_path: str) -> "ShortsStoryboard":
        """Load storyboard JSON created by the pipeline or edited by the user."""
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Invalid storyboard JSON root object.")
        return cls.from_dict(data)
