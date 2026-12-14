# -*- coding: utf-8 -*-
"""Data models and JSON storyboard schema for v2.0 Shorts/SNS automation."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Tuple

VALID_MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right", "zoom_punch", "none")
VALID_MEDIA_TYPES = ("image", "video")
VALID_MOODS = ("energetic", "warm", "epic", "news", "jump", "fun")
VALID_MODES = ("auto", "semi")
VALID_THEMES = ("action", "news", "kids", "series")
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
VALID_CAPTION_MODES = ("auto", "summary", "full")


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
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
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

    def __post_init__(self) -> None:
        self.media_type = self.media_type if self.media_type in VALID_MEDIA_TYPES else "image"
        self.duration = max(1.0, _safe_float(self.duration, 3.0))
        self.start_sec = max(0.0, _safe_float(self.start_sec, 0.0))
        self.caption = _safe_str(self.caption).strip()
        self.narration = _safe_str(self.narration).strip()
        self.voice_path = _safe_str(self.voice_path).strip()
        self.motion = self.motion if self.motion in VALID_MOTIONS else "zoom_in"
        self.keep_original_audio = bool(self.keep_original_audio)
        self.order = _safe_int(self.order, 0)
        self.fact_source = _safe_str(self.fact_source).strip()
        self.caption_mode = self.caption_mode if self.caption_mode in VALID_CAPTION_MODES else "auto"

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
        )


@dataclass
class ShortsStoryboard:
    """Editable storyboard blueprint shared by Full-Auto and Semi-Auto workflows."""

    mode: str = "auto"
    theme: str = "action"
    voice_style: str = "female_bright"
    series_name: str = ""
    episode_number: int = 0
    total_episodes: int = 0
    episode_summary: str = ""
    fact_check_notes: List[str] = field(default_factory=list)
    hook_text: str = ""
    thumbnail_title: str = ""
    ending_cta: str = ""
    source_note: str = ""
    title: str = ""
    description: str = ""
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
        self.voice_style = self.voice_style if self.voice_style in VALID_VOICES else "female_bright"
        self.series_name = _safe_str(self.series_name).strip()
        self.episode_number = max(0, _safe_int(self.episode_number, 0))
        self.total_episodes = max(0, _safe_int(self.total_episodes, 0))
        self.episode_summary = _safe_str(self.episode_summary).strip()
        self.fact_check_notes = [str(n).strip() for n in (self.fact_check_notes or []) if str(n).strip()]
        self.hook_text = _safe_str(self.hook_text).strip()
        self.thumbnail_title = _safe_str(self.thumbnail_title).strip()
        self.ending_cta = _safe_str(self.ending_cta).strip()
        self.source_note = _safe_str(self.source_note).strip()
        self.title = _safe_str(self.title).strip()
        self.description = _safe_str(self.description).strip()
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
            "ending_cta": self.ending_cta,
            "source_note": self.source_note,
            "title": self.title,
            "description": self.description,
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
        scenes_raw = data.get("scenes") or []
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
            voice_style=_safe_str(data.get("voice_style"), "female_bright"),
            series_name=_safe_str(data.get("series_name"), ""),
            episode_number=_safe_int(data.get("episode_number"), 0),
            total_episodes=_safe_int(data.get("total_episodes"), 0),
            episode_summary=_safe_str(data.get("episode_summary"), ""),
            fact_check_notes=notes_list,
            hook_text=_safe_str(data.get("hook_text"), ""),
            thumbnail_title=_safe_str(data.get("thumbnail_title"), ""),
            ending_cta=_safe_str(data.get("ending_cta"), ""),
            source_note=_safe_str(data.get("source_note"), ""),
            title=_safe_str(data.get("title"), ""),
            description=_safe_str(data.get("description"), ""),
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
