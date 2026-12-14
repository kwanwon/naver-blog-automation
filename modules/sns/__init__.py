# -*- coding: utf-8 -*-
"""Independent v2.0 Shorts & SNS automation package (lazy-loaded to protect frozen startup)."""

from __future__ import annotations

import importlib
from typing import Any, Dict, Tuple

_EXPORT_MAP: Dict[str, Tuple[str, str]] = {
    "ensure_default_bgms": ("modules.sns.bgm_generator", "ensure_default_bgms"),
    "get_bgm_for_mood": ("modules.sns.bgm_generator", "get_bgm_for_mood"),
    "import_bgm_from_downloads": ("modules.sns.bgm_generator", "import_bgm_from_downloads"),
    "list_bgm_catalog": ("modules.sns.bgm_generator", "list_bgm_catalog"),
    "pick_rotated_bgm": ("modules.sns.bgm_generator", "pick_rotated_bgm"),
    "approve_and_publish_draft": ("modules.sns.blog_to_shorts", "approve_and_publish_draft"),
    "dismiss_draft": ("modules.sns.blog_to_shorts", "dismiss_draft"),
    "enqueue_shorts_draft": ("modules.sns.blog_to_shorts", "enqueue_shorts_draft"),
    "load_draft_queue": ("modules.sns.blog_to_shorts", "load_draft_queue"),
    "plan_blog_to_shorts": ("modules.sns.blog_to_shorts", "plan_blog_to_shorts"),
    "update_draft_preview_info": ("modules.sns.blog_to_shorts", "update_draft_preview_info"),
    "update_draft_storyboard": ("modules.sns.blog_to_shorts", "update_draft_storyboard"),
    "classify_comment": ("modules.sns.comment_manager", "classify_comment"),
    "load_comment_inbox": ("modules.sns.comment_manager", "load_comment_inbox"),
    "load_tip_queue": ("modules.sns.comment_manager", "load_tip_queue"),
    "mark_comment_resolved": ("modules.sns.comment_manager", "mark_comment_resolved"),
    "mark_tip_status": ("modules.sns.comment_manager", "mark_tip_status"),
    "send_manual_reply": ("modules.sns.comment_manager", "send_manual_reply"),
    "sync_and_triage_comments": ("modules.sns.comment_manager", "sync_and_triage_comments"),
    "connect_meta_account": ("modules.sns.meta_uploader", "connect_meta_account"),
    "fetch_facebook_comments": ("modules.sns.meta_uploader", "fetch_facebook_comments"),
    "fetch_instagram_comments": ("modules.sns.meta_uploader", "fetch_instagram_comments"),
    "upload_facebook_reel": ("modules.sns.meta_uploader", "upload_facebook_reel"),
    "upload_instagram_reel": ("modules.sns.meta_uploader", "upload_instagram_reel"),
    "OutroConfig": ("modules.sns.models", "OutroConfig"),
    "RenderConfig": ("modules.sns.models", "RenderConfig"),
    "SceneItem": ("modules.sns.models", "SceneItem"),
    "ShortsStoryboard": ("modules.sns.models", "ShortsStoryboard"),
    "AUDIO_EXTS": ("modules.sns.news_researcher", "AUDIO_EXTS"),
    "anonymize_storyboard": ("modules.sns.news_researcher", "anonymize_storyboard"),
    "audit_series_facts": ("modules.sns.news_researcher", "audit_series_facts"),
    "generate_news_series_plan": ("modules.sns.news_researcher", "generate_news_series_plan"),
    "load_case_folder": ("modules.sns.news_researcher", "load_case_folder"),
    "plan_case_storyline": ("modules.sns.news_researcher", "plan_case_storyline"),
    "search_hapkido_news": ("modules.sns.news_researcher", "search_hapkido_news"),
    "transcribe_audio_file": ("modules.sns.news_researcher", "transcribe_audio_file"),
    "detect_faces_yunet": ("modules.sns.privacy_blur", "detect_faces_yunet"),
    "get_original_photo_path": ("modules.sns.privacy_blur", "get_original_photo_path"),
    "is_synthetic_ai_photo_path": ("modules.sns.privacy_blur", "is_synthetic_ai_photo_path"),
    "is_visual_card_path": ("modules.sns.privacy_blur", "is_visual_card_path"),
    "protect_image_privacy": ("modules.sns.privacy_blur", "protect_image_privacy"),
    "protect_media_paths_privacy": ("modules.sns.privacy_blur", "protect_media_paths_privacy"),
    "launch_shorts_editor_window": ("modules.sns.shorts_editor_window", "launch_shorts_editor_window"),
    "open_blog_shorts_series_popup": ("modules.sns.shorts_editor_window", "open_blog_shorts_series_popup"),
    "ShortsMaker": ("modules.sns.shorts_maker", "ShortsMaker"),
    "build_storyboard": ("modules.sns.shorts_pipeline", "build_storyboard"),
    "create_shorts_auto": ("modules.sns.shorts_pipeline", "create_shorts_auto"),
    "render_storyboard": ("modules.sns.shorts_pipeline", "render_storyboard"),
    "ShortsCopywriter": ("modules.sns.sns_copywriter", "ShortsCopywriter"),
    "publish_portal_media_to_sns": ("modules.sns.sns_dispatcher", "publish_portal_media_to_sns"),
    "publish_video_to_platforms": ("modules.sns.sns_dispatcher", "publish_video_to_platforms"),
    "cleanup_sns_storage": ("modules.sns.storage_cleanup", "cleanup_sns_storage"),
    "get_sns_storage_stats": ("modules.sns.storage_cleanup", "get_sns_storage_stats"),
    "clear_platform_credentials": ("modules.sns.token_store", "clear_platform_credentials"),
    "get_connection_status": ("modules.sns.token_store", "get_connection_status"),
    "get_sns_credentials_path": ("modules.sns.token_store", "get_sns_credentials_path"),
    "SERIES_ROADMAPS": ("modules.sns.topic_matcher", "SERIES_ROADMAPS"),
    "TOPIC_PRESETS": ("modules.sns.topic_matcher", "TOPIC_PRESETS"),
    "get_episode_roadmap_context": ("modules.sns.topic_matcher", "get_episode_roadmap_context"),
    "get_next_episode_number": ("modules.sns.topic_matcher", "get_next_episode_number"),
    "match_topic_media": ("modules.sns.topic_matcher", "match_topic_media"),
    "VOICE_PROFILES": ("modules.sns.tts_narrator", "VOICE_PROFILES"),
    "synthesize_text": ("modules.sns.tts_narrator", "synthesize_text"),
    "build_daily_band_digest_draft": ("modules.sns.two_track_automator", "build_daily_band_digest_draft"),
    "get_band_digest_settings": ("modules.sns.two_track_automator", "get_band_digest_settings"),
    "get_pending_shorts_summary": ("modules.sns.two_track_automator", "get_pending_shorts_summary"),
    "maybe_run_9pm_band_digest": ("modules.sns.two_track_automator", "maybe_run_9pm_band_digest"),
    "on_informative_blog_published": ("modules.sns.two_track_automator", "on_informative_blog_published"),
    "record_band_field_media": ("modules.sns.two_track_automator", "record_band_field_media"),
    "save_band_digest_settings": ("modules.sns.two_track_automator", "save_band_digest_settings"),
    "get_ai_illustration_budget_status": ("modules.sns.visual_cards", "get_ai_illustration_budget_status"),
    "prepare_blog_visual_asset": ("modules.sns.visual_cards", "prepare_blog_visual_asset"),
    "set_ai_illustration_enabled": ("modules.sns.visual_cards", "set_ai_illustration_enabled"),
    "connect_youtube_account": ("modules.sns.youtube_uploader", "connect_youtube_account"),
    "fetch_youtube_comments": ("modules.sns.youtube_uploader", "fetch_youtube_comments"),
    "upload_youtube_short": ("modules.sns.youtube_uploader", "upload_youtube_short"),
}

__all__ = sorted(_EXPORT_MAP.keys())


def __getattr__(name: str) -> Any:
    target = _EXPORT_MAP.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals().keys()) | set(__all__))
