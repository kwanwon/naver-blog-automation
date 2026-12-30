# -*- coding: utf-8 -*-
"""Shared multi-platform SNS publishing dispatcher for PC Shorts Studio and Mobile Web Portal."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from modules.sns.meta_uploader import upload_facebook_reel, upload_instagram_reel
from modules.sns.shorts_pipeline import create_shorts_auto
from modules.sns.youtube_uploader import upload_youtube_short
from utils.path_utils import get_app_data_dir

_SUPPORTED_SNS = ("youtube", "instagram", "facebook")
_ALL_PUBLISH_PLATFORMS = ("youtube", "youtube_news", "instagram", "facebook")
_PLATFORM_LABELS = {
    "youtube": "유튜브 숏츠",
    "youtube_news": "뉴스 유튜브 (스포츠 팩트TV)",
    "instagram": "인스타 릴스",
    "facebook": "페이스북",
}
_UPLOAD_HISTORY_LOCK = threading.RLock()
_COPYRIGHT_ERR_KEYWORDS = (
    "copyright",
    "rights manager",
    "content id",
    "claim",
    "muted",
    "저작권",
    "음원",
)
_DIVERSE_TAG_POOL: Tuple[str, ...] = (
    "초등운동",
    "성장기운동",
    "아이체력",
    "집중력향상",
    "자신감키우기",
    "어린이무도",
    "생활호신술",
    "바른체형",
    "코어강화",
    "유연성훈련",
    "도장일상",
    "초등체력",
    "성장기자세",
    "아이성장기록",
    "운동습관",
    "학부모공감",
    "호신술기초",
    "균형감각",
    "반응속도",
    "두뇌발달",
    "신체감각",
    "바른자세습관",
    "키성장운동",
    "어린이호신술",
)


def get_upload_history_path(history_path: Optional[str] = None) -> str:
    """Return path to the persisted SNS upload history JSON file."""
    clean = str(history_path or "").strip()
    if clean:
        return clean
    cfg_dir = os.path.join(get_app_data_dir(), "config")
    os.makedirs(cfg_dir, exist_ok=True)
    return os.path.join(cfg_dir, "sns_upload_history.json")


def load_upload_history(
    limit: int = 30,
    history_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Load persisted SNS upload results (most recent first)."""
    path = get_upload_history_path(history_path=history_path)
    with _UPLOAD_HISTORY_LOCK:
        if not os.path.isfile(path):
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                return []
            cap = max(1, int(limit or 30))
            return [it for it in data if isinstance(it, dict)][:cap]
        except Exception:
            return []


def record_upload_history(
    entry: Dict[str, Any],
    history_path: Optional[str] = None,
    max_items: int = 50,
) -> Dict[str, Any]:
    """Prepend a publish result record to the persisted SNS upload history file atomically."""
    path = get_upload_history_path(history_path=history_path)
    from modules.sns.blog_to_shorts import _cross_process_lock

    with _UPLOAD_HISTORY_LOCK, _cross_process_lock(path):
        existing: List[Dict[str, Any]] = []
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, list):
                    existing = [it for it in loaded if isinstance(it, dict)]
            except Exception:
                try:
                    shutil.copy2(path, f"{path}.corrupt.{int(time.time())}")
                except OSError:
                    pass
        items = [dict(entry)] + existing
        items = items[: max(1, int(max_items or 50))]
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            for attempt in range(4):
                try:
                    os.replace(tmp_path, path)
                    break
                except PermissionError:
                    if attempt >= 3:
                        raise
                    time.sleep(0.08 * (attempt + 1))
        finally:
            try:
                if os.path.isfile(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
    return dict(entry)


def _format_social_caption(title: str, description: str, hashtags: Optional[Sequence[str]]) -> str:
    clean_title = str(title or "").strip()
    clean_desc = str(description or "").strip()
    tags_list = [f"#{str(t).strip().lstrip('#')}" for t in (hashtags or []) if str(t).strip()]
    tags_line = " ".join(tags_list[:12])
    parts = [p for p in (clean_title, clean_desc, tags_line) if p]
    return "\n\n".join(parts)[:2200]


def _is_news_history_entry(entry: Dict[str, Any]) -> bool:
    """Return True if an upload history record belongs to isolated News YouTube (never Dojang)."""
    if str(entry.get("source_type") or "").strip().lower() == "news":
        return True
    plats = [str(p).strip().lower() for p in (entry.get("platforms") or []) if str(p).strip()]
    if plats == ["youtube_news"]:
        return True
    succ = [str(p).strip().lower() for p in (entry.get("succeeded") or []) if str(p).strip()]
    return "youtube_news" in succ


def diversify_hashtags_against_history(
    hashtags: Sequence[str],
    history_path: Optional[str] = None,
    max_overlap_ratio: float = 0.70,
    lookback: int = 3,
    source_type: str = "",
) -> Tuple[List[str], bool]:
    """Prevent copy-paste hashtag spam by rotating overlapping tags when >=70% match recent uploads."""
    clean: List[str] = []
    seen_low: set[str] = set()
    for raw in (hashtags or []):
        tag = str(raw or "").strip().lstrip("#")
        low = tag.lower()
        if tag and low not in seen_low:
            seen_low.add(low)
            clean.append(tag)
        if len(clean) >= 10:
            break

    if str(source_type or "").strip().lower() == "news":
        return clean, False

    if len(clean) < 2:
        return clean, False

    all_recent = load_upload_history(limit=30, history_path=history_path)
    recent_entries = [
        e for e in all_recent if e.get("succeeded") and not _is_news_history_entry(e)
    ][: max(1, int(lookback or 3))]
    recent_tag_sets: List[set[str]] = []
    tag_freq: Dict[str, int] = {}
    for entry in recent_entries:
        raw_prev = entry.get("hashtags") or []
        prev_set = {str(t).strip().lstrip("#").lower() for t in raw_prev if str(t).strip()}
        if prev_set:
            recent_tag_sets.append(prev_set)
            for t_low in prev_set:
                tag_freq[t_low] = tag_freq.get(t_low, 0) + 1

    if not recent_tag_sets:
        return clean, False

    cur_set = {t.lower() for t in clean}
    max_overlap = max(len(cur_set & prev_set) / float(max(1, len(cur_set))) for prev_set in recent_tag_sets)
    if max_overlap < float(max_overlap_ratio):
        return clean, False

    union_recent = set().union(*recent_tag_sets)
    # Preserve up to 2 most specific / least-repeated core tags
    scored = sorted(
        enumerate(clean),
        key=lambda pair: (tag_freq.get(pair[1].lower(), 0), pair[1].lower() in ("shorts", "쇼츠", "릴스"), pair[0]),
    )
    kept: List[str] = [tag for _, tag in scored[:2]]
    kept_low = {t.lower() for t in kept}

    target_count = max(4, min(len(clean), 8))
    fresh_candidates = [t for t in _DIVERSE_TAG_POOL if t.lower() not in union_recent and t.lower() not in kept_low]
    if len(fresh_candidates) < target_count - len(kept):
        fresh_candidates.extend(
            t for t in _DIVERSE_TAG_POOL if t.lower() not in kept_low and t not in fresh_candidates
        )
    rot_offset = len(recent_entries) % max(1, len(fresh_candidates)) if fresh_candidates else 0
    rotated = fresh_candidates[rot_offset:] + fresh_candidates[:rot_offset]

    diversified = list(kept)
    for cand in rotated:
        if len(diversified) >= target_count:
            break
        if cand.lower() not in kept_low:
            diversified.append(cand)
            kept_low.add(cand.lower())

    return diversified, True


def publish_video_to_platforms(
    video_path: str,
    platforms: Sequence[str],
    title: str,
    description: str = "",
    hashtags: Optional[Sequence[str]] = None,
    thumbnail_path: str = "",
    youtube_privacy: str = "unlisted",
    config_path: Optional[str] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    history_path: Optional[str] = None,
    draft_id: str = "",
    record_history: bool = True,
    bgm_path: str = "",
    diversify_tags: bool = True,
    source_type: str = "",
    thumb_offset_ms: int = 0,
    first_comment: str = "",
) -> Dict[str, Any]:
    """Publish a 9:16 MP4 video across selected SNS platforms with per-platform error isolation."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"업로드할 완성 영상이 없습니다: {video_path}")

    ordered: List[str] = []
    for raw_p in (platforms or []):
        p = str(raw_p or "").strip().lower()
        if p in _ALL_PUBLISH_PLATFORMS and p not in ordered:
            ordered.append(p)
    if not ordered:
        raise ValueError("업로드할 SNS 플랫폼(유튜브/인스타/페북)을 1개 이상 선택해주세요.")
    if "youtube_news" in ordered and any(p != "youtube_news" for p in ordered):
        raise ValueError("뉴스 유튜브와 도장 SNS 채널은 동시에 업로드할 수 없습니다.")

    eff_hist_path = history_path or (
        os.path.join(os.path.dirname(os.path.abspath(config_path)), "sns_upload_history.json")
        if config_path
        else None
    )
    clean_tags = [str(t).strip().lstrip("#") for t in (hashtags or []) if str(t).strip()]
    is_news_publish = (str(source_type or "").strip().lower() == "news") or (ordered == ["youtube_news"])
    was_diversified = False
    if diversify_tags and clean_tags and not is_news_publish:
        clean_tags, was_diversified = diversify_hashtags_against_history(
            clean_tags,
            history_path=eff_hist_path,
            source_type=source_type,
        )
        if was_diversified:
            print(f"[Step 1] [SNSDispatcher] 해시태그 복붙 방지 자동 변형 적용 ({', '.join(clean_tags[:6])})")
    caption_full = _format_social_caption(title, description, clean_tags)

    succeeded: List[str] = []
    failed: List[str] = []
    results: Dict[str, Dict[str, Any]] = {}
    success_msgs: List[str] = []
    failure_msgs: List[str] = []

    def _emit_progress(step: int, total: int, msg: str) -> None:
        if callable(on_progress):
            try:
                on_progress(step, total, msg)
            except Exception:
                pass

    total_cnt = len(ordered)
    print(f"[Step 1] [SNSDispatcher] 멀티 플랫폼 업로드 시작 ({', '.join(ordered)}) (상태: 시도)")

    for idx, plat in enumerate(ordered, start=1):
        lbl = _PLATFORM_LABELS.get(plat, plat)
        _emit_progress(idx - 1, total_cnt, f"🚀 [{idx}/{total_cnt}] {lbl} 업로드 중... (파일 전송·처리 대기)")
        try:
            if plat == "youtube":
                yt_kwargs: Dict[str, Any] = {
                    "video_path": video_path,
                    "title": title,
                    "description": caption_full,
                    "tags": clean_tags,
                    "privacy_status": youtube_privacy,
                    "thumbnail_path": thumbnail_path,
                    "config_path": config_path,
                }
                fc_clean = str(first_comment or "").strip()
                if fc_clean and not is_news_publish:
                    yt_kwargs["first_comment"] = fc_clean
                res = upload_youtube_short(**yt_kwargs)
            elif plat == "youtube_news":
                res = upload_youtube_short(
                    video_path=video_path,
                    title=title,
                    description=caption_full,
                    tags=clean_tags,
                    privacy_status=youtube_privacy,
                    thumbnail_path=thumbnail_path,
                    config_path=config_path,
                    account="news",
                )
            elif plat == "instagram":
                ig_kwargs: Dict[str, Any] = {
                    "video_path": video_path,
                    "caption": caption_full,
                    "config_path": config_path,
                }
                if int(thumb_offset_ms or 0) > 0:
                    ig_kwargs["thumb_offset_ms"] = int(thumb_offset_ms)
                res = upload_instagram_reel(**ig_kwargs)
            else:
                fb_kwargs: Dict[str, Any] = {
                    "video_path": video_path,
                    "description": caption_full,
                    "config_path": config_path,
                }
                if thumbnail_path and os.path.isfile(thumbnail_path):
                    fb_kwargs["thumbnail_path"] = thumbnail_path
                res = upload_facebook_reel(**fb_kwargs)

            succeeded.append(plat)
            results[plat] = res
            url = str(res.get("url") or "").strip()
            success_msgs.append(f"{lbl} ✅" + (f" {url}" if url else ""))
            _emit_progress(idx, total_cnt, f"✅ [{idx}/{total_cnt}] {lbl} 업로드 완료")
        except Exception as ex:
            failed.append(plat)
            results[plat] = {"platform": plat, "error": str(ex)}
            err_str = str(ex)
            err_preview = err_str if len(err_str) <= 240 else f"{err_str[:120]} ... {err_str[-100:]}"
            failure_msgs.append(f"{lbl} ❌ ({err_preview})")
            print(f"[Step 2] [SNSDispatcher] {lbl} 업로드 실패: {ex} (상태: 실패)")
            _emit_progress(idx, total_cnt, f"❌ [{idx}/{total_cnt}] {lbl} 업로드 실패")

    print(
        f"[Step 3] [SNSDispatcher] SNS 업로드 종료 (성공 {len(succeeded)} / 실패 {len(failed)}) (상태: {'성공' if succeeded else '실패'})"
    )

    if bgm_path:
        try:
            from modules.sns.bgm_generator import record_bgm_publish_outcome

            cp_reason = ""
            for fm in failure_msgs:
                low_fm = str(fm or "").lower()
                if any(kw in low_fm for kw in _COPYRIGHT_ERR_KEYWORDS):
                    cp_reason = str(fm)
                    break
            if succeeded or cp_reason:
                record_bgm_publish_outcome(
                    bgm_path=bgm_path,
                    succeeded_platforms=succeeded,
                    flagged_reason=cp_reason,
                )
        except Exception:
            pass

    if record_history:
        try:
            record_upload_history(
                {
                    "record_id": f"up_{int(time.time())}_{secrets.token_hex(3)}",
                    "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "title": str(title or "").strip(),
                    "video_path": str(video_path or ""),
                    "video_name": os.path.basename(str(video_path or "")),
                    "draft_id": str(draft_id or "").strip(),
                    "source_type": str(source_type or ("news" if ordered == ["youtube_news"] else "")).strip(),
                    "hashtags": list(clean_tags),
                    "bgm_path": str(bgm_path or ""),
                    "platforms": list(ordered),
                    "succeeded": list(succeeded),
                    "failed": list(failed),
                    "results": results,
                    "success_msgs": list(success_msgs),
                    "failure_msgs": list(failure_msgs),
                },
                history_path=eff_hist_path,
            )
        except Exception as hist_err:
            print(f"[Step 3] [SNSDispatcher] 업로드 이력 저장 건너뜀: {hist_err}")

    return {
        "succeeded": succeeded,
        "failed": failed,
        "results": results,
        "success_msgs": success_msgs,
        "failure_msgs": failure_msgs,
        "hashtags": list(clean_tags),
        "hashtags_diversified": was_diversified,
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
        voice_style="gemini_bright_f" if not reporter_mode else "gemini_news",
        use_ai=True,
        use_vision=True,
    )
    thumb_cand = f"{os.path.splitext(rendered_path)[0]}_thumb.jpg"
    thumb_jpg = thumb_cand if os.path.isfile(thumb_cand) else ""

    pub_portal_kwargs: Dict[str, Any] = {
        "video_path": rendered_path,
        "platforms": platforms,
        "title": sb.title or sb.hook_text or "라이온 합기도 숏츠 #Shorts",
        "description": sb.description,
        "hashtags": sb.hashtags,
        "thumbnail_path": thumb_jpg,
        "youtube_privacy": youtube_privacy,
        "config_path": config_path,
        "thumb_offset_ms": int(getattr(sb, "thumbnail_offset_ms", 0) or 0),
    }
    fc_portal = str(getattr(sb, "first_comment", "") or "").strip()
    if fc_portal and str(getattr(sb, "theme", "") or "").strip().lower() != "news":
        pub_portal_kwargs["first_comment"] = fc_portal
    pub_res = publish_video_to_platforms(**pub_portal_kwargs)
    return (
        list(pub_res["succeeded"]),
        list(pub_res["failed"]),
        list(pub_res["success_msgs"]),
        list(pub_res["failure_msgs"]),
    )
