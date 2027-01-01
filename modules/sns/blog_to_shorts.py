# -*- coding: utf-8 -*-
"""Informative blog-post -> multi-part (1/2/3부) Shorts planner and approval draft queue."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import re
import secrets
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import requests

from modules.sns.bgm_generator import pick_rotated_bgm
from modules.sns.media_utils import detect_media_type, expand_media_inputs, load_default_outro_config
from modules.sns.models import OutroConfig, RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.privacy_blur import protect_media_paths_privacy
from modules.sns.shorts_pipeline import (
    _clean_short_caption,
    _offline_tighten_text,
    clean_mismatched_duration_phrases,
    compress_storyboard_to_target_duration,
    ensure_ending_continuity,
    estimate_storyboard_duration,
    polish_final_scene_narration,
    render_storyboard,
)
from modules.sns.sns_copywriter import _resolve_api_keys, _strip_json_fences, get_gemini_model
from modules.sns.sns_dispatcher import publish_video_to_platforms
from modules.sns.storage_cleanup import remove_managed_output_artifacts
from modules.sns.stock_media import pick_free_stock_video, pick_reaction_sticker
from modules.sns.topic_matcher import (
    is_anchor_clip_path,
    is_baby_lion_clip_path,
    match_topic_media,
    pick_anchor_opening_clip,
    pick_dojo_motion_clips,
    record_used_media,
)
from modules.sns.visual_cards import materialize_visual_card
from utils.path_utils import get_app_data_dir, get_config_dir

_DRAFT_LOCK = threading.RLock()
_XPROC_LOCK_STATE = threading.local()


@contextmanager
def _cross_process_lock(target_file: str, timeout_sec: float = 15.0) -> Iterator[None]:
    """Re-entrant cross-process file lock (fcntl on POSIX, msvcrt on Windows) for JSON queue safety."""
    lock_path = f"{os.path.abspath(target_file)}.lock"
    depths: Dict[str, int] = getattr(_XPROC_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _XPROC_LOCK_STATE.depths = depths
    if depths.get(lock_path, 0) > 0:
        depths[lock_path] += 1
        try:
            yield
        finally:
            depths[lock_path] -= 1
        return

    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    fobj = None
    locked = False
    try:
        fobj = open(lock_path, "a+b")
        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    fobj.seek(0)
                    msvcrt.locking(fobj.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fobj.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        depths[lock_path] = 1
        yield
    finally:
        if depths.get(lock_path, 0) > 0:
            depths[lock_path] -= 1
        if fobj is not None:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        fobj.seek(0)
                        msvcrt.locking(fobj.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fobj.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                fobj.close()
            except OSError:
                pass


_HANJA_TO_HANGUL: Dict[str, str] = {
    "急": "급", "大": "대", "小": "소", "中": "중", "高": "고", "低": "저", "强": "강", "弱": "약",
    "新": "신", "無": "무", "有": "유", "非": "비", "不": "불", "再": "재", "前": "전", "後": "후",
    "上": "상", "下": "하", "多": "다", "少": "소", "長": "장", "短": "단", "心": "심", "身": "신",
    "腦": "뇌", "體": "체", "氣": "기", "力": "력", "正": "정", "誤": "오", "必": "필", "要": "요",
    "重": "중", "速": "속", "安": "안", "危": "위", "生": "생", "活": "활", "學": "학", "習": "습",
    "動": "동", "感": "감", "情": "정", "目": "목", "標": "표", "數": "수", "量": "량", "質": "질",
    "度": "도", "率": "률", "期": "기", "間": "간", "時": "시", "日": "일", "年": "년", "月": "월",
    "週": "주", "回": "회", "次": "차", "部": "부", "約": "약", "超": "초", "極": "극", "最": "최",
    "初": "초", "全": "전", "各": "각", "每": "매", "特": "특", "主": "주", "本": "본", "基": "기",
    "原": "원", "理": "리", "因": "인", "果": "과", "效": "효", "害": "해", "病": "병", "痛": "통",
    "藥": "약", "醫": "의", "食": "식", "水": "수", "睡": "수", "眠": "면", "息": "식", "休": "휴",
    "疲": "피", "骨": "골", "筋": "근", "肉": "육", "血": "혈", "鼻": "비", "眼": "안", "手": "수",
    "足": "족", "頭": "두", "首": "수", "肩": "견", "腰": "요", "膝": "슬", "運": "운", "會": "회",
    "育": "육", "館": "관", "兒": "아", "童": "동", "成": "성", "健": "건", "康": "강", "呼": "호",
    "吸": "흡", "集": "집", "準": "준", "備": "비",
}
_PAREN_HANJA_RE = re.compile(r"\s*\([\u4e00-\u9fff\u3400-\u4dbf\s]+\)")
_STRAY_HANJA_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
_MIDWORD_STAR_RE = re.compile(r"\*([가-힣0-9A-Za-z]+)\*([가-힣]+)")


def _sanitize_hanja_in_korean(text: str) -> str:
    """Convert common Hanja chars to Hangul and strip parenthesized or stray CJK ideographs."""
    s = str(text or "")
    if not s:
        return ""
    s = _PAREN_HANJA_RE.sub("", s)
    if _STRAY_HANJA_RE.search(s):
        s = "".join(_HANJA_TO_HANGUL.get(ch, ch) for ch in s)
        s = _STRAY_HANJA_RE.sub("", s)
    s = _MIDWORD_STAR_RE.sub(r"*\1\2*", s)
    return re.sub(r"\s+", " ", s).strip()


def _trim_balanced_text(text: str, max_len: int) -> str:
    clean = _sanitize_hanja_in_korean(re.sub(r"\s+", " ", str(text or "")).strip())
    if not clean:
        return ""
    if len(clean) > max_len:
        trimmed = clean[:max_len]
        if " " in trimmed:
            last_sp = trimmed.rfind(" ")
            if last_sp >= max_len // 2:
                trimmed = trimmed[:last_sp]
        clean = trimmed.rstrip(" ,·")
    if clean.count("*") % 2 == 1:
        clean = clean.replace("*", "")
    return clean
_MOTION_CYCLE = ("zoom_punch", "pan_right", "zoom_out", "pan_left", "zoom_in")
_POINT_LINE_RE = re.compile(r"^\s*(?:\d+[.)]|[-•■▶✅\*]|#+\s)\s*\S")


def _clean_blog_text(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", str(raw or ""))
    text = re.sub(r"[#*_`>]+", " ", text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


_AWKWARD_PART_SIGNOFF_PATTERNS = (
    re.compile(r"(?:^|(?<=[.!?])\s+)[^.!?]{0,40}?\b[1-9]\s*부\s*(?:였|이었)습니다[.!?]*\s*"),
    re.compile(r"(?:^|(?<=[.!?])\s+)이상\s*[1-9]\s*부[^.!?]{0,30}[.!?]*\s*"),
    re.compile(r"(?:^|(?<=[.!?])\s+)[^.!?]{0,25}\b[1-9]\s*부를?\s*(?:마치|마무리)[^.!?]{0,20}[.!?]*\s*"),
)


def _clean_awkward_part_signoff(text: str) -> str:
    """Strip robotic meta-signoff phrases such as '1부였습니다!' while never emptying text."""
    orig = re.sub(r"\s+", " ", str(text or "")).strip()
    if not orig:
        return ""
    cleaned = orig
    for pat in _AWKWARD_PART_SIGNOFF_PATTERNS:
        cleaned = pat.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or orig


def _normalize_narration_sentence(text: str) -> str:
    """Clean emphasis markers and guarantee clean sentence-ending punctuation without trailing commas."""
    clean = _sanitize_hanja_in_korean(re.sub(r"\s+", " ", str(text or "").replace("*", "")).strip())
    clean = _clean_awkward_part_signoff(clean)
    if not clean:
        return ""
    clean = re.sub(r"([.!?])\s*[,;:·]+", r"\1", clean)
    clean = re.sub(r"[,;:·]+$", ".", clean)
    if not clean.endswith((".", "!", "?")):
        clean = f"{clean}."
    return clean


def estimate_blog_parts(title: str, body: str, target_duration_sec: float = 40.0) -> Tuple[int, str]:
    """Recommend 1, 2, or 3 Shorts episodes scaled to target_duration_sec (default ~40s)."""
    cleaned_body = _clean_blog_text(body)
    compact_len = len(re.sub(r"\s+", "", cleaned_body))
    point_count = sum(1 for ln in str(body or "").splitlines() if _POINT_LINE_RE.match(ln))
    t_int = int(round(target_duration_sec)) if (target_duration_sec and float(target_duration_sec) > 0) else 40
    lo = max(20, t_int - 4)
    hi = t_int + 4

    if compact_len < 550 and point_count < 3:
        return 1, f"핵심 내용 1편 집중 구성 ({lo}~{hi}초 단편 · 약 {t_int}초)"
    if compact_len <= 3600 or point_count < 8:
        return 2, f"체류시간·완주율을 높인 2부작 압축 구성 (각 {lo}~{hi}초 · 약 {t_int}초)"
    return 3, f"초장문 심층 정보글 3부작 구성 (각 {lo}~{hi}초 · 약 {t_int}초)"


_BANNED_BLOG_CTA_EXACT = (
    "우리 아이 성장 고민, 댓글로 나눠주세요",
    "우리 아이 성장 고민, 댓글로 자유롭게 나눠주세요",
    "우리 아이 성장 고민 댓글로 나눠주세요",
    "우리 아이 운동 고민, 댓글로 남겨주세요",
    "궁금한 점은 댓글로 물어보세요",
    "궁금한 점은 댓글로 남겨주세요",
    "여러분 생각은? 댓글로 알려주세요",
    "여러분 생각은? 댓글로 남겨주세요",
)

_REPEATED_NARR_CTA_RE = re.compile(
    r"(?:\s*(?:우리\s*아이\s*(?:성장|운동)\s*고민[,\s]*(?:지금\s*바로\s*)?(?:자유롭게\s*)?댓글로\s*(?:나눠|남겨|알려)주세요[.!?]?))$"
)


def _norm_cta_key(text: str) -> str:
    return re.sub(r"[^가-힣0-9a-zA-Z]+", "", str(text or "").strip().lower())


def _load_recent_blog_ending_ctas(limit: int = 10, queue_path: Optional[str] = None) -> List[str]:
    """Load recent blog/shorts ending_cta phrases from draft queue to prevent repetition."""
    out: List[str] = []
    seen: set[str] = set()
    try:
        items = load_draft_queue(queue_path=queue_path)
    except Exception:
        return out
    for entry in items:
        if not isinstance(entry, dict):
            continue
        src = str(entry.get("source_type") or "").strip().lower()
        if src in ("news", "field_reel", "drive_reel"):
            continue
        sb = entry.get("storyboard")
        if not isinstance(sb, dict):
            continue
        cta = str(sb.get("ending_cta") or "").strip()
        nk = _norm_cta_key(cta)
        if cta and nk and nk not in seen:
            seen.add(nk)
            out.append(cta)
            if len(out) >= limit:
                break
    return out


def _extract_cta_topic_phrase(title: str, body: str = "") -> str:
    """Extract a concise 2-10 char Korean topic phrase from blog title/body for tailored CTAs."""
    clean = re.sub(r"#(?:shorts|쇼츠|reels|릴스)\b", "", str(title or ""), flags=re.I)
    clean = re.sub(r"[\(\[\{]\s*\d+\s*(?:/\s*\d+\s*)?부\s*[\)\]\}]", "", clean)
    clean = re.sub(r"\d+\s*부\b", "", clean)
    clean = re.sub(r"[^가-힣0-9A-Za-z\s]", " ", clean)
    clean = " ".join(clean.split()).strip()

    keyword_pairs = (
        ("거북목", "거북목 예방"),
        ("자세", "바른 자세"),
        ("비만", "아이 비만 관리"),
        ("집중력", "아이 집중력"),
        ("부상", "부상 예방"),
        ("낙법", "안전 낙법"),
        ("호신술", "호신술 습관"),
        ("대련", "대련 반응력"),
        ("두뇌", "아이 두뇌 발달"),
        ("키성장", "아이 키성장"),
        ("성장판", "성장판 자극"),
        ("줄넘기", "줄넘기 습관"),
        ("호흡", "바른 호흡법"),
        ("체력", "기초 체력"),
        ("감정", "감정 조절"),
        ("자신감", "아이 자신감"),
        ("균형", "균형 감각"),
        ("스트레칭", "스트레칭 습관"),
    )
    src_blob = f"{clean} {str(body or '')[:200]}"
    for needle, label in keyword_pairs:
        if needle in clean:
            return label
    for needle, label in keyword_pairs:
        if needle in src_blob:
            return label

    stop = {"우리", "아이", "초등학생", "초등", "방법", "이유", "진짜", "핵심", "원리", "건강하게", "키우는", "법", "관리하세요"}
    toks = [t for t in clean.split() if len(t) >= 2 and t not in stop]
    if toks:
        phrase = " ".join(toks[:2])
        if len(phrase) <= 10:
            return phrase
        return toks[0][:10]
    return "아이 운동 습관"


def _is_repeated_or_banned_blog_cta(
    cta: str,
    recent_ctas: Sequence[str],
    title: str = "",
    body: str = "",
    part_num: int = 1,
    n_parts: int = 1,
) -> bool:
    clean = str(cta or "").strip()
    if not clean:
        return True
    nk = _norm_cta_key(clean)
    if not nk:
        return True
    for banned in _BANNED_BLOG_CTA_EXACT:
        if nk == _norm_cta_key(banned):
            return True
    # Guard against LLM blindly copying "아이 집중력" into non-focus topics
    src_blob = f"{title} {body}"
    if part_num < n_parts and "집중력" in clean and "집중" not in src_blob:
        return True
    if part_num < n_parts and f"{part_num + 1}부" not in clean and f"{part_num + 1}편" not in clean:
        return True
    recent_keys = {_norm_cta_key(r) for r in (recent_ctas or []) if r}
    if nk in recent_keys:
        return True
    # Token overlap guard against near-duplicates of recent CTAs
    cand_toks = set(re.findall(r"[가-힣]{2,}", clean))
    if len(cand_toks) >= 3:
        for r in (recent_ctas or []):
            r_toks = set(re.findall(r"[가-힣]{2,}", str(r or "")))
            if len(r_toks) >= 3:
                inter = len(cand_toks & r_toks)
                if inter / float(max(len(cand_toks), len(r_toks))) >= 0.78:
                    return True
    return False


def _pick_varied_blog_ending_cta(
    title: str,
    body: str,
    part_num: int,
    n_parts: int,
    recent_ctas: Sequence[str] = (),
    candidate: str = "",
) -> str:
    """Return a topic-tailored, non-repeating ending CTA for blog Shorts."""
    clean_cand = _trim_balanced_text(str(candidate or "").replace("*", "").strip(), 30)
    if clean_cand and not _is_repeated_or_banned_blog_cta(
        clean_cand, recent_ctas, title=title, body=body, part_num=part_num, n_parts=n_parts
    ):
        return clean_cand

    kw = _extract_cta_topic_phrase(title, body)
    next_p = part_num + 1
    if part_num < n_parts:
        pool = [
            f"{next_p}부에서 {kw} 실전 변화 확인!",
            f"이어지는 {next_p}부, {kw} 핵심 정리!",
            f"{kw} 진짜 변화는 {next_p}부에서!",
            f"{next_p}부에서 {kw} 원리 더 깊게!",
            f"다음 {next_p}부, {kw} 체크 포인트!",
            f"{next_p}부에서 {kw} 일상 적용법 계속!",
        ]
    else:
        pool = [
            f"우리 아이 {kw}, 요즘 어떤가요?",
            f"{kw} 고민, 편하게 댓글 남겨요!",
            f"{kw}에서 가장 어려운 점은 뭔가요?",
            f"오늘 {kw} 포인트, 저장해 두세요!",
            f"{kw} 경험, 댓글로 함께 나눠요!",
            f"우리 아이 {kw} 습관, 체크해 보세요!",
            f"{kw} 궁금한 점 질문 남겨주세요!",
            f"다음엔 어떤 {kw} 주제가 궁금하세요?",
        ]

    seed = sum(ord(ch) for ch in f"{title}:{part_num}:{len(recent_ctas)}")
    recent_keys = {_norm_cta_key(r) for r in (recent_ctas or []) if r}
    for offset in range(len(pool)):
        cand = _trim_balanced_text(pool[(seed + offset) % len(pool)], 30)
        if _norm_cta_key(cand) not in recent_keys:
            return cand
    return _trim_balanced_text(pool[seed % len(pool)], 30)


def _polish_final_scene_ending(last_narration: str, ending_cta: str = "") -> str:
    """Ensure the closing narration ends with a clean declarative takeaway instead of a dangling/chopped stub."""
    return polish_final_scene_narration(last_narration, ending_cta)


def _call_gemini_blog_parts(
    title: str,
    body: str,
    n_parts: int,
    scenes_per_part: int,
    dojang_name: str,
    target_duration_sec: float = 40.0,
    recent_ctas: Optional[Sequence[str]] = None,
    speech_rate: float = 1.3,
) -> Optional[List[Dict[str, Any]]]:
    gemini_key, openai_key = _resolve_api_keys()
    if not gemini_key and not openai_key:
        return None

    model_name = get_gemini_model()
    dojo = dojang_name or "라이온 체육관"
    part_desc = "1편 완결" if n_parts == 1 else f"총 {n_parts}부작(1부~{n_parts}부)"
    t_sec = max(20.0, min(75.0, float(target_duration_sec or 40.0)))
    t_int = int(round(t_sec))
    lo_sec = max(18, t_int - 4)
    hi_sec = t_int + 4
    rate_scale = max(0.85, min(1.50, float(speech_rate or 1.2))) / 1.2
    speak_sec = max(11.0, t_sec - (scenes_per_part * 0.72))
    per_min = max(16, int(round((speak_sec * 4.9 * rate_scale) / max(1, scenes_per_part))))
    per_max = max(per_min + 7, int(round((speak_sec * 5.9 * rate_scale) / max(1, scenes_per_part))))

    if n_parts == 2:
        structure_guide = f"""[2부작 약 {t_int}초 완주율 극대화 심층 구성 (각 {scenes_per_part}장면 · {lo_sec}~{hi_sec}초)]
- 1부 (핵심 원리 — 아이 성장·발달의 중요성과 종목이 주는 역할):
  · 1컷(index 0): 학부모가 바로 멈춰 설 아이 성장·두뇌·발달 핵심 질문/통찰 오프닝 훅
  · 2컷(index 1): 왜 이 성장·발달(두뇌·지능·자세·감각 등)이 결정적인지 구체적 신체·신경 원리와 근거 해설
  · 3컷(index 2 · ⭐비교표 인포카드): 단편·수동 자극 vs 종목·수련이 주는 복합 발달 자극 비교표(compare_table)로 핵심 차이를 명쾌하게 해설
  · 4컷(index 3): 해당 종목·수련이 어떤 메커니즘으로 아이 성장·두뇌를 돕는지 원리 중심 설명 (단순 체육관 동작 자랑 금지)
  · 5컷(index 4): 이 원리가 쌓일 때 실제 아이에게 나타나는 핵심 발달 변화 (반응·집중·자세·자신감 등)
  · 6컷(index 5): 1부 핵심을 1짧은 구절로 정리하고, 반드시 **공백 포함 26~42자 안팎**으로 `'이어지는 2부에서 ~ 자세히 알려드립니다.'`처럼 2부 **심화 주제 안내**를 절대 자르지 않고 완결하기 ('1부였습니다' 같은 딱딱한 발표투 금지. 구독·좋아요 안내 멘트는 영상 맨 끝에 별도로 자동 추가되므로 6컷 본문 대본 시간에 넣지 마세요.)
- 2부 (1부의 심화 — 성장·발달 메커니즘 심층 해설 & 지도자의 관점):
  · 1컷(index 0): 1부 핵심 원리를 1문장으로 잇고, 한 단계 더 깊은 심화 질문으로 여는 오프닝 훅
  · 2컷(index 1): 1부에서 다 못 다룬 두뇌·지능·정서·신체 발달의 심층 연결고리(예: 즉각 판단→충동 조절→학습 집중력·회복탄력성 등)를 학부모가 무릎 탁 칠 수준으로 깊이 해설
  · 3컷(index 2 · ⭐핵심 기준 인포카드): 부모가 아이 성장·발달을 바라볼 때 꼭 알아둘 핵심 기준 3가지(key_points)를 화면에 띄우며 해설
  · 4컷(index 3): 흔히 놓치는 오해 vs 아이 성장을 연구하는 지도자가 현장에서 보는 진짜 발달 포인트 (단순 체력 소모와 진짜 발달 자극의 차이)
  · 5컷(index 4 · ⭐심화 비교 또는 성장 요약 카드): 단기 체력 소모 vs 장기 성장 발달 변화(compare_table) 또는 지도자가 강조하는 발달 3원칙(key_points) 시각화 — **억지 '집에서 1분 홈 루틴'(step_guide)이나 겉핥기 동작 따라하기 카드 금지!**
  · 6컷(index 5): 1·2부를 관통하는 아이의 성장을 함께 고민하는 지도자의 **완결된 평서형 요약 마무리(`~해 보세요.` / `~기억해 두세요.`, 공백 포함 26~44자 안팎)** — 구독·좋아요 안내 멘트는 영상 맨 끝에 별도로 자동 추가되므로 6컷 본문 대본 시간에 넣지 말고, 질문형(`~보셨나요?`, `~무엇이었나요?`, `~느끼시나요?`)으로 뚝 끊거나 `ending_cta`와 중복하지 마세요 (상업 광고·전화번호·가짜 꿀팁 유도 절대 금지)"""
    elif n_parts == 1:
        structure_guide = f"""[1편 완결 약 {t_int}초 구성 ({scenes_per_part}장면 · {lo_sec}~{hi_sec}초)]
- 1컷(index 0): 학부모가 바로 멈춰 설 아이 성장·발달 핵심 질문/통찰 훅
- 2컷(index 1): 핵심 원리 및 왜 아이 성장·두뇌·발달에 중요한지 구체적 근거 해설
- 3컷(index 2 · ⭐비교/요약 카드): 핵심 비교표(compare_table) 또는 핵심 포인트(key_points) 카드와 함께 해설
- 4컷(index 3): 해당 종목·수련이 아이 성장과 일상에 주는 실질적 발달 변화
- 5컷(index 4 · ⭐핵심 관점 카드): 부모가 알아둘 아이 성장·발달 핵심 관점 3가지(key_points) — 억지 '집에서 1분 루틴' 금지
- 6컷(index 5): 지도자의 진정성 있는 **완결된 평서형 핵심 요약 마무리(`~해 보세요.` / `~기억해 두세요.`, 공백 포함 26~44자 안팎)** — 구독·좋아요 안내 멘트는 영상 맨 끝에 별도로 자동 추가되므로 6컷 본문 대본 시간에 넣지 말고, 질문형(`~보셨나요?`, `~무엇이었나요?`, `~느끼시나요?`)으로 뚝 끊지 마세요"""
    else:
        structure_guide = f"""[{n_parts}부작 심층 시리즈 구성 (각 {scenes_per_part}장면 · {lo_sec}~{hi_sec}초)]
- 블로그 제목의 핵심 주제를 1부(아이 성장·발달의 중요성과 핵심 원리) → 중간 부(종목·수련이 두뇌·신체 발달에 주는 심층 효과) → 마지막 부(일상·학습·정서 변화와 부모·지도자의 성장 관점) 순서로 군더더기 없이 분배하세요.
- 각 부의 index 2와 마지막 부의 index 4에는 `compare_table` 또는 `key_points` 중심의 visual_cards를 설계하세요(억지 '집에서 1분 홈 루틴' 카드 금지)."""

    recent_cta_list = [str(c).strip() for c in (recent_ctas or []) if str(c).strip()][:6]
    recent_cta_note = (
        f" 최근 이미 사용한 아래 문구들과 절대 겹치지 마세요: {', '.join(repr(c) for c in recent_cta_list)}."
        if recent_cta_list
        else ""
    )

    prompt = f"""당신은 아이들의 성장과 두뇌·정서 발달을 깊이 연구하고 현장에서 지도하는 신뢰감 있는 전문 지도자이자, 학부모가 끝까지 시청하며 저장·공유하는 **약 {t_int}초({lo_sec}~{hi_sec}초)** 숏폼 기획자입니다. (블로그 정보성 글의 화자와 100% 동일한 시선과 통일성을 유지하세요.)
아래 블로그 정보성 글을 바탕으로 {part_desc} 쇼츠 대본과 화면용 인포그래픽 카드 기획안을 JSON으로 작성하세요.
도장명: {dojo}
블로그 제목: {title}
블로그 본문:
{body[:5000]}

{structure_guide}

[작성 규칙]
0. **시선 정지 후킹 & 제목 규칙 (최우선! 클릭률 결정)**:
   - 교과서·공공기관 안내문 같은 제목(`~원리`, `~기준`, `~안전한 참여가 먼저`, `~1부`, `~2부`로 시작하는 제목)을 절대 금지하세요.
   - 반드시 **호기심 · 흔한 부모 실수 · 구체적 숫자 · 손실 회피**형으로 작성하세요 (예: ❌ "운동회 준비, 기록보다 안전한 참여가 먼저" → ✅ "운동회 전날, 부모가 제일 많이 하는 실수 1가지" / "아이 키 멈추는 습관, 이 1가지만 체크하세요").
   - `hook_text`: 반드시 **10~18자 이내**의 강렬한 2줄 후킹 문구 + 핵심 1단어 `*강조*` (절대 `"OO 2부"` 금지!).
   - **Scene 0(index 0)**은 처음 본 시청자가 1.5초 안에 멈추도록 **16~26자 이내의 짧고 묵직한 첫 문장(약 2.5~3.2초)**으로 시작하세요.
   - **2부 독립성 규칙**: 2부작이더라도 2부는 1부를 안 본 99%의 시청자가 바로 몰입하는 독립 영상이어야 합니다. 2부 첫 문장에 `"1부에서는 ~를 살펴봤습니다"` / `"지난 편에 이어"` 금지, `hook_text`나 `title` 앞 15자에 `"2부"` 금지!
   - **한자 절대 금지**: `急`, `大` 등 한자를 절대 섞지 말고 **100% 순수 한글만** 작성하세요.
1. **아이 성장·발달 중심 & 종목의 실질적 역할 (70:30 황금 비율)**: 체육관 운동·동작 자체에 치우치거나 막연한 운동 홍보로 흐르지 마세요. 대중(학부모)이 진짜 관심 있는 **'아이의 성장·발달(두뇌·지능·집중력·감정조절·자세·성장)이 왜 중요한지' 약 70% + 해당 종목·수련(대련·발차기·낙법·호신술 등)과의 상관관계·실질적 도움 약 30%** 비율로 균형을 맞추세요.
   - **적정 전문성 수위 & 뇌·지능 심층 해설**: 학부모가 단번에 이해하면서도 전문성을 느끼는 수준(**전두엽·소뇌·실행기능·상황 판단·충동 조절·위기 대처 회로** 등)으로 쉽게 풀어 쓰고, 과도한 의학 논문 전문용어나 영문 약어 남발은 피하세요. 주제에 뇌·두뇌·지능·집중력·반응속도·감정조절이 나오면 "두뇌가 좋아집니다" 같은 겉핥기는 절대 금지하고, 이 원리가 실제 아이의 학습 집중력·문제 해결력·자신감으로 어떻게 이어지는지 구체적으로 설명하세요.
   - **억지 '집에서 1분 루틴' 및 겉핥기 동작 꿀팁 전면 금지**: 영상으로 동작을 자세히 시범 보일 수 없는데 마치 대단한 동작 꿀팁이나 1분 홈 루틴을 알려주는 척하지 마세요. 블로그 본문 맨 끝에 부록처럼 덧붙은 짧은 홈케어 팁(예: 눈 8자 굴리기 등)이 있더라도 그것을 억지로 2부 메인 주제로 끌어와 본래 주제에서 이탈하지 말고, 오직 블로그 핵심 주제(성장·발달 원리와 종목의 역할)를 1부→2부 심화로 끝까지 깊이 있게 이어가세요.
2. 반드시 블로그 본문에 있는 정보와 상식 범위 안에서만 작성하고 없는 수치·의학 효능은 지어내지 마세요. (가짜 % 숫자 창작 금지!)
3. 각 부는 정확히 {scenes_per_part}개 장면(index 0~{scenes_per_part - 1})으로 구성하세요 (총 {lo_sec}~{hi_sec}초 분량, 약 {t_int}초).
4. scene_captions는 화면 중앙 하단 요약 자막(16자 이내, 핵심 1단어 *별표* 강조).
5. scene_narrations는 **지루하고 딱딱한 설명문/논문투("~하는 행위를 넘어", "고도의 신경", "~이끌어내기 어렵습니다", "~하는 것이 중요합니다"), 뻔한 AI·백과사전 상투어("단순한 ~가 아닙니다", "~하는 순간입니다", "~하는 과정입니다", "~하는 법을 익힙니다", "~하는 지름길입니다", "극대화", "풀가동", "시각 정보", "신체 반응", "정교하게 연결", "예측 불허", "진짜 실전 편입니다!", "핵심 포인트, 지금 바로 확인해 보세요", "이게 바로 첫 번째 비결입니다!", "의외로 많은 부모님이 놓치시는 부분인데요!", "포착됐습니다"), 어색하거나 가벼운 어미("~먼저예요", "~해요" 도배, 느낌표 남발)를 절대 쓰지 말고**, 아이의 성장과 발달에 진심인 현직 지도자가 학부모에게 신뢰감 있고 담백하게 들려주는 구어체로 작성하세요:
   - **어미 비중 균형 필수**: `~합니다 / ~됩니다 / ~보세요`(신뢰·핵심 설명 약 55~60%) + `~거든요 / ~잖아요 / ~더라고요` 및 문맥에 자연스러운 `~해요 / ~달라져요 / ~좋아요`(부드러운 현장 공감 약 30~35%) + 짧은 의문문 `~할까요? / ~보셨나요?`(약 10~15%) 비중으로 섞어 쓰세요. 같은 종결 어미(`~니다` 또는 `~요`) 3문장 연속 금지! (어색한 `~먼저예요`, `~비결이에요` 금지)
   - 현장 일상어 예시: ❌ "상대의 눈빛과 발을 읽고 즉각 반응합니다. 시각 정보와 신체 반응이 정교하게 연결됩니다." → ✅ "상대 움직임을 보고 0.5초 안에 판단해야 하거든요. 이때 아이 뇌에서 판단을 맡는 전두엽이 크게 깨어납니다."
   - 각 장면은 **공백 포함 {per_min}~{per_max}자(1~2문장)**로 간결하게 채워 전체 영상이 약 {t_int}초 내외로 끝나게 맞추되, **성우 강약·리듬감**이 살도록 `[짧은 핵심 한마디 8~16자]` + `[구체적 이유·원리 20~36자]`로 길고 짧은 문장을 교차 배치하세요.
   - 도입이나 전환 컷에 짧은 의문문("왜 책상 앞에만 앉아선 안 될까요?")이나 대비 문장을 넣어 성우 억양의 강약·높낮이가 자연스럽게 살도록 하세요.
   - 영상 길이를 '1분 만에 알려드릴게요', '딱 1분 안에'처럼 잘못 말하지 마세요(이번 영상 목표 길이는 약 {t_int}초입니다).
   - "'~하는 1부였습니다', '이상 1부였습니다', '1부를 마칩니다', '2부였습니다' 같은 딱딱한 발표투·보고서식 마무리 절대 금지!"
   - 느낌표는 꼭 강조할 1~2곳 이하로 절제해 쓰세요.
   - 문장 중간 호흡이 바뀌는 절에만 쉼표(,)를 쓰고, **각 장면 대본의 맨 끝은 반드시 마침표(.), 느낌표(!), 물음표(?) 중 하나로 완결하세요. 장면 끝을 쉼표(,)로 끝내면 성우 억양이 올라가며 어색해지므로 절대 금지!**
   - 대본에 '*' 기호를 넣지 마세요.
6. visual_cards 규칙 (도장 사진이 있어도 학부모 이해·저장을 돕기 위해 편당 1~2장 필수 생성!):
   - `kind`: **`"compare_table"`** (발달·변화 비교표: `left_title`, `left_items` 2~3개, `right_title`, `right_items` 2~3개) / **`"key_points"`** (부모·지도자 핵심 발달 기준: `items` 3개)를 기본으로 사용하세요. (`"step_guide"`는 본문 핵심 자체가 명확한 단계별 가이드일 때만 선택 사용하며, 억지 '1분 홈 루틴' 카드는 절대 만들지 마세요.)
   - 카드 안의 모든 텍스트는 큰 글씨로 시원하게 읽히도록 **각 항목 14~22자 이내**로 핵심 정보만 간결하고 굵직하게 쓰세요.
7. ending_cta & 마지막 컷 마무리 규칙 (매 영상 완전히 다르게!):
   - 마지막 부가 아닌 편(1부 등)의 ending_cta는 반드시 **이번 블로그 제목('{title}')의 실제 다음 부 핵심 주제**만 예고하세요(글과 무관한 '아이 집중력' 같은 단어 복붙 절대 금지, 반드시 '{n_parts if n_parts == 2 else 2}부' 등 다음 회차 번호 포함).
   - 마지막 부(또는 단편)의 **마지막 컷(index 5) 내레이션**은 반드시 결론이 닫히는 따뜻한 평서형(`~해 보세요.`, `~기억해 두세요.`)으로 끝맺고, `ending_cta`와 똑같은 질문을 반복하거나 어색한 질문(`~언제 느끼시나요?`, `~어떠신가요?`)으로 뚝 끊지 마세요. 하단 `ending_cta`에는 14~22자 이내의 별도 저장/질문 문구만 넣으세요. '우리 아이 성장 고민, 댓글로 나눠주세요' 같은 상투적 복붙 문구 절대 금지!{recent_cta_note}
8. title 끝에는 반드시 '#Shorts'를 붙이세요.
9. 2부작 이상 시리즈일 때는 1부와 2부 썸네일이 한눈에 이어지는 시리즈로 보이도록 **반드시 이번 블로그 제목의 핵심 주제로만** 공통 짧은 시리즈 제목 `"series_short_title"`(8~14자)을 모든 편에 동일하게 넣고(다른 주제 예시 복사 절대 금지!), 2부 이상의 hook_text/thumbnail_title에도 시리즈 연관성과 '2부'가 자연스럽게 드러나게 쓰세요.

순수 JSON만 출력:
{{
  "parts": [
    {{
      "part_number": 1,
      "series_short_title": "이번 글 핵심 주제의 공통 짧은 시리즈명(8~14자)",
      "hook_text": "18자 이내 상단 훅",
      "thumbnail_title": "커버 *핵심* 문구",
      "scene_captions": ["자막1", "자막2", "자막3", "자막4", "자막5", "자막6"],
      "scene_narrations": ["2문장 대본1.", "2문장 대본2.", "2문장 대본3.", "2문장 대본4.", "2문장 대본5.", "2문장 대본6."],
      "visual_cards": [
        {{
          "scene_index": 2,
          "kind": "compare_table",
          "kicker": "한눈에 비교",
          "title": "비교 제목",
          "left_title": "기존 방식",
          "left_items": ["짧은 항목 1", "짧은 항목 2"],
          "right_title": "핵심 운동 효과",
          "right_items": ["짧은 항목 1", "짧은 항목 2"],
          "items": [],
          "illust_prompt_en": ""
        }}
      ],
      "ending_cta": "24자 이내 마무리",
      "title": "클릭률 높은 제목 #Shorts",
      "description": "학부모·운동인 안내 2줄",
      "hashtags": ["어린이성장", "바른자세", "합기도", "학부모정보", "쇼츠"],
      "mood": "warm"
    }}
  ]
}}"""

    from config.config import Config

    gem_main_model = Config.get_gemini_model_for_tier("main")
    oai_main_model = Config.get_openai_model("main")

    def _run_gem() -> str:
        return Config.call_gemini_rest(
            api_key=gemini_key,
            model=gem_main_model,
            user_parts=[{"text": prompt}],
            temperature=0.45,
            max_output_tokens=4200,
            thinking_level="minimal",
            response_mime_type="application/json",
            timeout=50,
        )

    def _run_oai() -> str:
        return Config.call_openai_chat_rest(
            api_key=openai_key,
            model=oai_main_model,
            messages=[
                {"role": "system", "content": "당신은 어린이 성장·발달 전문 지도자이자 숏폼 기획자입니다. 반드시 순수 JSON 객체만 출력하세요."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=4200,
            temperature=0.45,
            reasoning_effort="low",
            response_format={"type": "json_object"},
            prompt_cache_key="lion_blog_to_shorts",
            timeout=50,
        )

    raw = ""
    if Config.prefer_gemini():
        if gemini_key:
            try:
                raw = _run_gem()
            except Exception as ex:
                print(f"[Step 2] [BlogToShorts] Gemini 블로그 요약 실패(OpenAI 폴백 확인): {ex}")
        if not raw and openai_key:
            try:
                raw = _run_oai()
            except Exception as oai_ex:
                print(f"[Step 2] [BlogToShorts] OpenAI 블로그 요약 실패(오프라인 분할 폴백): {oai_ex}")
    else:
        if openai_key:
            try:
                raw = _run_oai()
            except Exception as oai_ex:
                print(f"[Step 2] [BlogToShorts] OpenAI 블로그 요약 실패(Gemini 폴백): {oai_ex}")
        if not raw and gemini_key:
            try:
                raw = _run_gem()
            except Exception as ex:
                print(f"[Step 2] [BlogToShorts] Gemini 블로그 요약 실패(오프라인 분할 폴백): {ex}")

    if not raw:
        return None
    try:
        parsed = json.loads(_strip_json_fences(raw))
        parts = parsed.get("parts") if isinstance(parsed, dict) else None
        if isinstance(parts, list) and parts:
            valid_parts = [p for p in parts[:n_parts] if isinstance(p, dict)]
            if valid_parts:
                valid_parts.sort(key=lambda p: int(p.get("part_number") or 0))
                return valid_parts
    except Exception as ex:
        print(f"[Step 2] [BlogToShorts] 블로그 요약 JSON 파싱 실패(오프라인 분할 폴백): {ex}")
    return None


def _split_body_for_fallback(
    title: str,
    body: str,
    n_parts: int,
    scenes_per_part: int,
    target_duration_sec: float = 40.0,
) -> List[Dict[str, Any]]:
    cleaned = _clean_blog_text(body)
    raw_sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", cleaned)
        if s.strip() and len(s.strip()) >= 6
    ]
    clean_title = (title or "성장기 아이 운동·자세 가이드").strip()
    if not raw_sentences:
        raw_sentences = [f"{clean_title}의 핵심 원리와 실천 포인트를 알아봅니다."]

    t_sec = max(20.0, min(75.0, float(target_duration_sec or 40.0)))
    max_chars = max(36, int(round(((t_sec - 2.5) * 9.2) / max(1, scenes_per_part))))
    pair_thresh = int(max_chars * 0.62)

    paired_blocks: List[str] = []
    idx_s = 0
    while idx_s < len(raw_sentences):
        first = _normalize_narration_sentence(raw_sentences[idx_s])
        if idx_s + 1 < len(raw_sentences) and len(first) < pair_thresh:
            second = _normalize_narration_sentence(raw_sentences[idx_s + 1])
            combined = f"{first} {second}".strip()
            if len(combined) <= max_chars:
                paired_blocks.append(combined)
                idx_s += 2
                continue
        paired_blocks.append(_offline_tighten_text(first, max_chars))
        idx_s += 1

    total_needed = n_parts * scenes_per_part
    while len(paired_blocks) < total_needed:
        paired_blocks.extend(paired_blocks)

    parts_data: List[Dict[str, Any]] = []
    chunk_size = max(scenes_per_part, len(paired_blocks) // n_parts)
    for p_idx in range(n_parts):
        start = p_idx * chunk_size
        slice_blocks = paired_blocks[start : start + scenes_per_part]
        while len(slice_blocks) < scenes_per_part:
            slice_blocks.append(paired_blocks[(start + len(slice_blocks)) % len(paired_blocks)])

        part_num = p_idx + 1
        captions: List[str] = []
        narrations: List[str] = []
        for s_idx, block in enumerate(slice_blocks):
            clean_block = re.sub(r"[^가-힣0-9A-Za-z\s]", "", block).strip()
            short_cap = _clean_short_caption(clean_block, max_chars=15) or f"핵심 *포인트 {s_idx + 1}*"
            captions.append(short_cap)
            tight_nar = _offline_tighten_text(
                clean_mismatched_duration_phrases(_normalize_narration_sentence(block), t_sec),
                max_chars,
            )
            narrations.append(_normalize_narration_sentence(tight_nar))

        ending_cta = _pick_varied_blog_ending_cta(
            title=clean_title,
            body=body,
            part_num=part_num,
            n_parts=n_parts,
            recent_ctas=[],
            candidate="",
        )
        ep_tag = f" ({part_num}/{n_parts}부)" if n_parts > 1 else ""
        safe_title = clean_title.replace("*", "").strip()
        parts_data.append(
            {
                "part_number": part_num,
                "hook_text": _trim_balanced_text(f"{safe_title[:14]}{f' {part_num}부' if n_parts > 1 else ''}", 22),
                "thumbnail_title": f"*{safe_title[:14]}*{ep_tag}".strip(),
                "scene_captions": captions,
                "scene_narrations": narrations,
                "ending_cta": ending_cta[:28],
                "title": f"{clean_title[:32]}{ep_tag} #Shorts",
                "description": f"{clean_title}{ep_tag}\n학부모님과 운동하는 분들이 바로 활용하는 유익한 정보입니다.",
                "hashtags": ["어린이성장", "바른자세", "학부모정보", "라이온체육관", "쇼츠"],
                "mood": "warm",
            }
        )
    return parts_data


def _distribute_media_across_parts(media: List[str], n_parts: int, scenes_per_part: int) -> List[List[str]]:
    if not media:
        return [[] for _ in range(n_parts)]
    buckets: List[List[str]] = []
    idx = 0
    for _ in range(n_parts):
        group: List[str] = []
        for _ in range(scenes_per_part):
            group.append(media[idx % len(media)])
            idx += 1
        buckets.append(group)
    return buckets


def _build_default_visual_cards_for_part(
    p_idx: int,
    n_parts: int,
    title: str,
    captions: Sequence[str],
    narrations: Sequence[str],
) -> List[Dict[str, Any]]:
    """Build deterministic 0-won educational card specs so episodes always include rich visual structure."""
    clean_title = (title or "핵심 운동 가이드").strip()[:24]
    pts = [
        re.sub(r"[\*]+", "", str(n or "")).strip()[:28]
        for n in narrations[:3]
        if str(n or "").strip()
    ]
    if len(pts) < 3:
        pts = [
            "아이 성장·발달의 핵심 원리 이해",
            "종목 수련이 주는 두뇌·신체 자극",
            "꾸준한 경험으로 쌓이는 일상 변화",
        ]

    if n_parts == 1:
        return [
            {
                "scene_index": 2,
                "kind": "compare_table",
                "kicker": "핵심 발달 비교",
                "title": clean_title,
                "left_title": "단편적 반복 자극",
                "left_items": ["기계적 반복 위주의 활동", "사고·감정 조절 자극 부족"],
                "right_title": "성장·발달 맞춤 수련",
                "right_items": pts[:2],
            },
            {
                "scene_index": 4,
                "kind": "key_points",
                "kicker": "성장·발달 핵심 포인트",
                "title": "부모가 알아둘 3가지 관점",
                "items": pts[:3],
            },
        ]

    if p_idx == 0:
        return [
            {
                "scene_index": 2,
                "kind": "compare_table",
                "kicker": "핵심 발달 비교",
                "title": f"{clean_title}",
                "left_title": "단순 체력 소모",
                "left_items": ["예측 가능한 반복 패턴 위주", "두뇌·감각 자극 연결 부족"],
                "right_title": "두뇌·신체 복합 자극",
                "right_items": pts[:2],
            }
        ]

    deep_items = [
        re.sub(r"[\*]+", "", str(x or "")).strip()[:28]
        for x in (narrations[3:6] if len(narrations) >= 5 else pts)
        if str(x or "").strip()
    ][:2] or pts[:2]
    return [
        {
            "scene_index": 2,
            "kind": "key_points",
            "kicker": "심화 발달 포인트",
            "title": "아이 성장·발달 핵심 기준 3가지",
            "items": pts[:3],
        },
        {
            "scene_index": 4,
            "kind": "compare_table",
            "kicker": "단기 vs 장기 변화",
            "title": "단순 운동 vs 진짜 성장 발달",
            "left_title": "단순 땀 빼기 운동",
            "left_items": ["기계적 동작 반복 위주", "사고·감정 조절 자극 부족"],
            "right_title": "성장을 보는 맞춤 수련",
            "right_items": deep_items,
        },
    ]


def plan_blog_to_shorts(
    title: str,
    body: str,
    media_paths: Optional[List[str]] = None,
    dojang_name: str = "",
    voice_style: str = "gemini_story",
    use_ai: bool = True,
    max_parts: int = 2,
    include_visual_cards: bool = True,
    allow_ai_illustration: bool = True,
    shared_illustration_path: str = "",
    visual_budget_path: Optional[str] = None,
    auto_privacy_blur: bool = True,
    target_duration_sec: float = 40.0,
    include_motion_clips: Optional[bool] = None,
    include_reaction_stickers: Optional[bool] = None,
    include_stock_videos: Optional[bool] = None,
    speech_rate: Optional[float] = None,
    include_anchor_opening: Optional[bool] = None,
) -> Dict[str, Any]:
    """Convert an informative blog post + matching dojo photos into 1..max_parts ~40s Shorts storyboards."""
    eff_target = (
        max(20.0, min(75.0, float(target_duration_sec)))
        if (target_duration_sec is not None and float(target_duration_sec) > 0.0)
        else 40.0
    )
    from modules.sns.models import (
        DEFAULT_SPEECH_RATE,
        MAX_SPEECH_RATE,
        MIN_SPEECH_RATE,
        speech_rate_to_speed_preset,
    )

    if speech_rate is not None and float(speech_rate) > 0.0:
        eff_speech_rate = round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, float(speech_rate))), 2)
    else:
        try:
            from modules.sns.two_track_automator import get_shorts_speech_rate

            eff_speech_rate = float(get_shorts_speech_rate())
        except Exception:
            eff_speech_rate = DEFAULT_SPEECH_RATE
    eff_speed_preset = speech_rate_to_speed_preset(eff_speech_rate)
    rec_parts, reason = estimate_blog_parts(title, body, target_duration_sec=eff_target)
    n_parts = max(1, min(int(max_parts or 2), rec_parts))
    scenes_per_part = 6

    resolved_media = expand_media_inputs(list(media_paths or []))
    if not resolved_media:
        matched = match_topic_media(title, max_items=max(12, n_parts * scenes_per_part))
        resolved_media = list(matched.get("media_paths") or [])
    if not resolved_media:
        fallback_match = match_topic_media("라이온 체육관 홍보", max_items=max(12, n_parts * scenes_per_part))
        resolved_media = list(fallback_match.get("media_paths") or [])
    if not resolved_media:
        raise ValueError("블로그 요약 쇼츠에 사용할 도장 사진 또는 영상이 없습니다.")

    if auto_privacy_blur and use_ai:
        try:
            resolved_media, blur_stats = protect_media_paths_privacy(resolved_media, mode="third_party")
            if blur_stats.get("blurred_files", 0) > 0:
                print(
                    f"[Step 2] [BlogToShorts] 초상권 보호: 사진 {blur_stats['blurred_files']}장 / "
                    f"제3자·이름 {blur_stats['total_regions']}건 자동 블러 완료 (상태: 성공)"
                )
            if int(blur_stats.get("unverified_files") or 0) > 0:
                print(
                    f"[Step 2] [BlogToShorts] ⚠️ 초상권 자동 점검 미완료 {blur_stats['unverified_files']}장 "
                    f"({', '.join(blur_stats.get('unverified_reasons') or [])}) — 승인 전 확인 필요"
                )
        except Exception as blur_err:
            print(f"[Step 2] [BlogToShorts] 초상권 자동 블러 건너뜀: {blur_err}")

    outro_cfg = load_default_outro_config()
    outro_cfg.enabled = False
    dojo = (dojang_name or outro_cfg.dojang_name or "라이온 체육관").strip()

    recent_ctas = _load_recent_blog_ending_ctas(limit=10)
    ai_parts = (
        _call_gemini_blog_parts(
            title,
            body,
            n_parts,
            scenes_per_part,
            dojo,
            target_duration_sec=eff_target,
            recent_ctas=recent_ctas,
            speech_rate=eff_speech_rate,
        )
        if use_ai
        else None
    )
    parts_payload = ai_parts or _split_body_for_fallback(
        title, body, n_parts, scenes_per_part, target_duration_sec=eff_target
    )
    n_parts = len(parts_payload)

    series_title = (title or "도장 정보 브리핑").strip()[:36]
    canonical_series_name = ""
    if n_parts > 1:
        source_blob = f"{title or ''} {body or ''}"
        for p_item in parts_payload:
            cand_short = str(p_item.get("series_short_title") or "").strip()
            cand_short = re.sub(r"\s*[\(\[]?\d+\s*(?:/\s*\d+\s*)?부[\)\]]?\s*$", "", cand_short).strip(" ·:-")
            if not cand_short:
                continue
            if "공통 짧은 시리즈" in cand_short or "시리즈명(" in cand_short:
                continue
            if cand_short == "대련이 뇌를 깨운다" and "대련" not in source_blob:
                continue
            canonical_series_name = cand_short[:18]
            break
        if not canonical_series_name:
            canonical_series_name = series_title
    theme = "series" if n_parts > 1 else "kids"

    want_anchor = (
        bool(include_anchor_opening)
        if include_anchor_opening is not None
        else bool(include_motion_clips is not False and str(voice_style or "").strip().lower() != "none")
    )
    desired_motion_cuts = 1
    motion_clips: List[str] = []
    if include_motion_clips is not False:
        has_existing_motion = any(detect_media_type(p) == "video" for p in resolved_media if os.path.isfile(p))
        if not has_existing_motion:
            try:
                motion_clips = pick_dojo_motion_clips(
                    topic=series_title,
                    max_clips=max(2, n_parts * desired_motion_cuts),
                    exclude_paths=resolved_media,
                    dedicated_only=True,
                )
            except Exception as mc_err:
                print(f"[Step 2] [BlogToShorts] 도장 모션 클립 조회 건너뜀: {mc_err}")

    if include_reaction_stickers is None or include_stock_videos is None:
        try:
            from modules.sns.two_track_automator import get_stock_media_settings

            _sm_cfg = get_stock_media_settings()
        except Exception:
            _sm_cfg = {"stickers_enabled": True, "stock_videos_enabled": False}
        if include_reaction_stickers is None:
            include_reaction_stickers = bool(_sm_cfg.get("stickers_enabled", True))
        if include_stock_videos is None:
            include_stock_videos = bool(_sm_cfg.get("stock_videos_enabled", False))

    stock_video_path = ""
    if include_stock_videos and use_ai:
        try:
            stock_video_path = pick_free_stock_video(series_title, body, allow_remote=True, exclude_paths=resolved_media)
        except Exception as sv_err:
            print(f"[Step 2] [BlogToShorts] 무료 스톡 영상 조회 건너뜀: {sv_err}")
            stock_video_path = ""

    storyboards: List[ShortsStoryboard] = []
    media_cursor = 0
    motion_cursor = 0
    used_ai_illust_path = str(shared_illustration_path or "").strip()
    session_used_ctas: List[str] = list(recent_ctas)

    for p_idx, p_data in enumerate(parts_payload):
        part_num = p_idx + 1
        raw_caps = p_data.get("scene_captions")
        captions = (
            [str(c).strip() if c is not None else "" for c in raw_caps]
            if isinstance(raw_caps, list)
            else ([str(raw_caps).strip()] if isinstance(raw_caps, str) and raw_caps.strip() else [])
        )
        raw_narrs = p_data.get("scene_narrations")
        narrations = (
            [str(n).strip() if n is not None else "" for n in raw_narrs]
            if isinstance(raw_narrs, list)
            else ([str(raw_narrs).strip()] if isinstance(raw_narrs, str) and raw_narrs.strip() else [])
        )

        card_map: Dict[int, str] = {}
        max_cards_per_part = 1 if eff_target <= 32.0 else 2
        if include_visual_cards:
            raw_cards = p_data.get("visual_cards")
            specs: List[Dict[str, Any]] = []
            if isinstance(raw_cards, list):
                for c in raw_cards[:max_cards_per_part]:
                    if isinstance(c, dict):
                        specs.append(c)
            if not specs:
                specs = _build_default_visual_cards_for_part(p_idx, n_parts, series_title, captions, narrations)[:max_cards_per_part]

            image_backdrops = [p for p in resolved_media if detect_media_type(p) == "image" and os.path.isfile(p)]
            seen_slots: set[int] = set()
            for spec_i, spec in enumerate(specs[:max_cards_per_part]):
                clean_spec = dict(spec)
                for sk in ("kicker", "title", "left_title", "right_title"):
                    if clean_spec.get(sk):
                        clean_spec[sk] = _sanitize_hanja_in_korean(str(clean_spec[sk]))
                for lk in ("items", "left_items", "right_items"):
                    if isinstance(clean_spec.get(lk), list):
                        clean_spec[lk] = [_sanitize_hanja_in_korean(str(x)) for x in clean_spec[lk]]
                raw_val = clean_spec.get("scene_index", 2)
                try:
                    raw_idx = int(float(raw_val)) if raw_val not in (None, "") else 2
                except (TypeError, ValueError):
                    m_si = re.search(r"\d+", str(raw_val))
                    raw_idx = int(m_si.group(0)) if m_si else 2
                s_idx = max(1, min(scenes_per_part - 2, raw_idx))
                if s_idx in seen_slots:
                    s_idx = 4 if 4 not in seen_slots else (2 if 2 not in seen_slots else s_idx)
                if s_idx in seen_slots:
                    continue
                seen_slots.add(s_idx)

                can_use_ai_here = bool(allow_ai_illustration and not used_ai_illust_path)
                backdrop_photo = (
                    image_backdrops[(p_idx + spec_i) % len(image_backdrops)]
                    if image_backdrops
                    else ""
                )
                card_path, generated_illust = materialize_visual_card(
                    spec=clean_spec,
                    shared_illustration_path=used_ai_illust_path,
                    allow_ai_illustration=can_use_ai_here,
                    topic=series_title,
                    budget_path=visual_budget_path,
                    backdrop_image_path=backdrop_photo,
                )
                if generated_illust and not used_ai_illust_path:
                    used_ai_illust_path = generated_illust
                if card_path and os.path.isfile(card_path):
                    card_map[s_idx] = card_path

        part_anchor_clip = ""
        if want_anchor:
            try:
                part_anchor_clip = pick_anchor_opening_clip(voice_style=voice_style)
                if part_anchor_clip and os.path.isfile(part_anchor_clip):
                    record_used_media([part_anchor_clip])
                else:
                    part_anchor_clip = ""
            except Exception as anc_err:
                print(f"[Step 2] [BlogToShorts] 사자 앵커 오프닝 조회 건너뜀: {anc_err}")
                part_anchor_clip = ""

        motion_slot_map: Dict[int, str] = {}
        if motion_clips:
            mid_pool = (
                [
                    c
                    for c in motion_clips
                    if c != part_anchor_clip and not is_anchor_clip_path(c) and not is_baby_lion_clip_path(c)
                ]
                if part_anchor_clip
                else list(motion_clips)
            )
            if mid_pool:
                cand_motion_slots = (1, 3, 4) if part_anchor_clip else (0, 1, 3, 4)
                avail_slots = [s_i for s_i in cand_motion_slots if s_i < scenes_per_part and s_i not in card_map]
                avail_slots.sort(
                    key=lambda s_i: (len(str(narrations[s_i] or "").strip()) if s_i < len(narrations) else 999, s_i)
                )
                max_mix = min(desired_motion_cuts, len(avail_slots), len(mid_pool))
                for slot_i in avail_slots[:max_mix]:
                    motion_slot_map[slot_i] = mid_pool[motion_cursor % len(mid_pool)]
                    motion_cursor += 1

        stock_slot_idx = -1
        if stock_video_path and p_idx == 0 and os.path.isfile(stock_video_path):
            cand_stock_slots = (3, 1) if part_anchor_clip else (0, 3, 1)
            for cand_slot in cand_stock_slots:
                if cand_slot < scenes_per_part and cand_slot not in card_map and cand_slot not in motion_slot_map:
                    stock_slot_idx = cand_slot
                    break

        scenes: List[SceneItem] = []
        base_scene_dur = round(
            max(2.5, min(9.5, (eff_target + max(0, scenes_per_part - 1) * 0.22) / float(max(1, scenes_per_part)))),
            1,
        )
        for s_idx in range(scenes_per_part):
            raw_cap_i = captions[s_idx] if s_idx < len(captions) else ""
            cap = _trim_balanced_text(raw_cap_i or f"핵심 *포인트 {s_idx + 1}*", 24) or f"핵심 *포인트 {s_idx + 1}*"
            raw_narr_i = narrations[s_idx] if s_idx < len(narrations) else ""
            raw_narr = raw_narr_i or cap.replace("*", "")
            narr = _normalize_narration_sentence(clean_mismatched_duration_phrases(raw_narr, eff_target))
            scene_dur = base_scene_dur

            if s_idx == 0 and part_anchor_clip:
                mpath = part_anchor_clip
                mtype = "video"
                motion = "none"
                keep_orig = False
                scene_dur = min(base_scene_dur, 3.2)
            elif s_idx in card_map:
                mpath = card_map[s_idx]
                mtype = "image"
                motion = "none"
                keep_orig = False
            elif s_idx in motion_slot_map:
                mpath = motion_slot_map[s_idx]
                mtype = "video"
                motion = "none"
                keep_orig = False
            elif s_idx == stock_slot_idx:
                mpath = stock_video_path
                mtype = "video"
                motion = "none"
                keep_orig = False
            else:
                mpath = resolved_media[media_cursor % len(resolved_media)]
                media_cursor += 1
                mtype = detect_media_type(mpath)
                motion = "none" if mtype == "video" else _MOTION_CYCLE[s_idx % len(_MOTION_CYCLE)]
                keep_orig = True if mtype == "video" else False

            scenes.append(
                SceneItem(
                    media_path=mpath,
                    media_type=mtype,
                    duration=scene_dur,
                    start_sec=0.0,
                    caption=cap,
                    narration=narr,
                    motion=motion,
                    keep_original_audio=keep_orig,
                    order=s_idx,
                )
            )

        if include_reaction_stickers:
            placed_slots: List[int] = []
            used_stickers: List[str] = []
            for cand_slot in (0, 3, 5, 2, 4, 1):
                if len(placed_slots) >= 2:
                    break
                if cand_slot >= len(scenes) or cand_slot in card_map:
                    continue
                if any(abs(cand_slot - ps) < 2 for ps in placed_slots):
                    continue
                cand_scene = scenes[cand_slot]
                if cand_scene.media_type != "image":
                    continue
                try:
                    stk = pick_reaction_sticker(
                        series_title,
                        cand_scene.caption,
                        cand_scene.narration,
                        cand_slot,
                        scenes_per_part,
                        allow_remote=bool(use_ai),
                        exclude_paths=used_stickers,
                    )
                except Exception as stk_err:
                    print(f"[Step 2] [BlogToShorts] 리액션 스티커 건너뜀: {stk_err}")
                    stk = ""
                if stk and os.path.isfile(stk):
                    cand_scene.sticker_path = stk
                    cand_scene.sticker_pos = "top_right" if not placed_slots else "top_left"
                    placed_slots.append(cand_slot)
                    used_stickers.append(stk)

        mood = str(p_data.get("mood") or "warm").strip().lower()
        if mood not in ("energetic", "warm", "epic", "news", "jump", "fun"):
            mood = "warm"
        bgm = pick_rotated_bgm(mood=mood)

        raw_tags = p_data.get("hashtags")
        if isinstance(raw_tags, str):
            ep_tags = [t.strip().lstrip("#") for t in re.split(r"[\s,]+", raw_tags) if t.strip()]
        elif isinstance(raw_tags, list):
            ep_tags = [str(t).strip().lstrip("#") for t in raw_tags if str(t).strip()]
        else:
            ep_tags = []
        if not ep_tags:
            ep_tags = ["어린이성장", "합기도", "쇼츠"]

        varied_ending_cta = _pick_varied_blog_ending_cta(
            title=series_title,
            body=body,
            part_num=part_num,
            n_parts=n_parts,
            recent_ctas=session_used_ctas,
            candidate=str(p_data.get("ending_cta") or ""),
        )
        session_used_ctas.insert(0, varied_ending_cta)

        if scenes and part_num == n_parts:
            last_n = scenes[-1].narration
            cleaned_last_n = _REPEATED_NARR_CTA_RE.sub("", last_n).strip()
            if cleaned_last_n and cleaned_last_n != last_n:
                scenes[-1].narration = _normalize_narration_sentence(cleaned_last_n)
            scenes[-1].narration = _polish_final_scene_ending(scenes[-1].narration, varied_ending_cta)

        effective_series_name = canonical_series_name if n_parts > 1 else ""
        sb = ShortsStoryboard(
            mode="auto",
            theme=theme,
            voice_style=voice_style,
            series_name=effective_series_name,
            episode_number=part_num if n_parts > 1 else 0,
            total_episodes=n_parts if n_parts > 1 else 0,
            episode_summary=f"{effective_series_name} {part_num}/{n_parts}부" if n_parts > 1 else series_title,
            hook_text=_trim_balanced_text(str(p_data.get("hook_text") or series_title), 22),
            thumbnail_title=_trim_balanced_text(str(p_data.get("thumbnail_title") or series_title), 30),
            ending_cta=_sanitize_hanja_in_korean(varied_ending_cta),
            title=_sanitize_hanja_in_korean(str(p_data.get("title") or f"{series_title} #Shorts")),
            description=_sanitize_hanja_in_korean(str(p_data.get("description") or series_title)),
            hashtags=ep_tags,
            mood=mood,
            bgm_path=bgm,
            bgm_volume=0.22,
            scenes=scenes,
            outro=OutroConfig.from_dict(outro_cfg.to_dict()),
            render=RenderConfig(
                show_progress_bar=False,
                sync_narration_subtitles=True,
                show_top_ticker=False,
                show_key_point_banner=False,
                full_bleed=True,
                transition_sfx=True,
                bgm_ducking=True,
                append_subscribe_cta=True,
                use_seasonal_intro=True,
                target_duration_sec=round(eff_target, 1),
                speech_speed=eff_speed_preset,
                speech_rate=eff_speech_rate,
            ),
        )
        if "#shorts" not in sb.title.lower():
            sb.title = f"{sb.title} #Shorts"
        if use_ai and bool(ai_parts):
            _, est_sec = estimate_storyboard_duration(sb)
            if est_sec > eff_target + 2.5:
                compress_storyboard_to_target_duration(
                    sb,
                    target_sec=eff_target,
                    speech_speed=sb.render.speech_speed,
                    use_ai=True,
                    speech_rate=eff_speech_rate,
                )
        if sb.scenes and n_parts > 1 and part_num < n_parts:
            sb.scenes[-1].narration = ensure_ending_continuity(
                sb.scenes[-1].narration,
                sb,
                target_sec=eff_target,
            )
        elif sb.scenes and n_parts == 1:
            cleaned_single_end = (
                re.sub(r"이어지는\s*2부에서[^.!?]*[.!?]?", "", sb.scenes[-1].narration).strip()
                or sb.scenes[-1].narration
            )
            sb.scenes[-1].narration = _polish_final_scene_ending(cleaned_single_end, sb.ending_cta)
        elif sb.scenes and part_num == n_parts:
            sb.scenes[-1].narration = _polish_final_scene_ending(sb.scenes[-1].narration, sb.ending_cta)
        storyboards.append(sb)

    return {
        "recommended_parts": n_parts,
        "reason": reason,
        "series_name": canonical_series_name if n_parts > 1 else series_title,
        "storyboards": storyboards,
        "matched_media": resolved_media,
    }


def _get_draft_queue_path() -> str:
    return os.path.join(get_config_dir(), "sns_draft_queue.json")


def load_draft_queue(queue_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load persisted Shorts approval draft items thread-safely and cross-process-safely."""
    path = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()
    with _DRAFT_LOCK:
        if not os.path.isfile(path):
            return []
        with _cross_process_lock(path):
            if not os.path.isfile(path):
                return []
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
            except Exception:
                return []


def save_draft_queue(items: List[Dict[str, Any]], queue_path: Optional[str] = None) -> None:
    """Atomically persist Shorts approval draft queue (newest entries kept at head [:100])."""
    path = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _DRAFT_LOCK, _cross_process_lock(path):
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(items[:100], f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise


def enqueue_shorts_draft(
    storyboard: ShortsStoryboard,
    source_type: str = "blog",
    output_mp4: str = "",
    thumbnail_path: str = "",
    queue_path: Optional[str] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    status: str = "pending_approval",
) -> Dict[str, Any]:
    """Save a generated Shorts draft into the approval queue waiting for user confirmation."""
    draft_id = f"draft_{int(time.time())}_{secrets.token_hex(3)}"
    entry: Dict[str, Any] = {
        "draft_id": draft_id,
        "status": str(status or "pending_approval").strip() or "pending_approval",
        "source_type": str(source_type or "blog").strip(),
        "title": storyboard.title or storyboard.hook_text or "라이온 쇼츠 초안 #Shorts",
        "series_name": storyboard.series_name,
        "episode_number": storyboard.episode_number,
        "total_episodes": storyboard.total_episodes,
        "output_mp4": str(output_mp4 or "").strip(),
        "thumbnail_path": str(thumbnail_path or "").strip(),
        "storyboard": storyboard.to_dict(),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "published_at": "",
        "publish_results": {},
        "last_error": "",
    }
    if isinstance(extra_fields, dict):
        for ek, ev in extra_fields.items():
            if ek not in entry:
                entry[ek] = ev
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        items.insert(0, entry)
        save_draft_queue(items, queue_path=queue_path)
    return entry


def approve_and_publish_draft(
    draft_id: str,
    platforms: Sequence[str],
    youtube_privacy: str = "unlisted",
    queue_path: Optional[str] = None,
    config_path: Optional[str] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    already_claimed: bool = False,
    history_path: Optional[str] = None,
    expected_total_platforms: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Render MP4 if missing, publish approved draft to selected SNS platforms, and update queue status."""
    eff_qpath = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()

    def _commit_draft_fields(fields: Dict[str, Any]) -> None:
        with _DRAFT_LOCK, _cross_process_lock(eff_qpath):
            latest = load_draft_queue(queue_path=queue_path)
            latest_target = next((it for it in latest if it.get("draft_id") == draft_id), None)
            if latest_target is not None:
                latest_target.update(fields)
                save_draft_queue(latest, queue_path=queue_path)

    with _DRAFT_LOCK, _cross_process_lock(eff_qpath):
        items = load_draft_queue(queue_path=queue_path)
        target_live = next((it for it in items if it.get("draft_id") == draft_id), None)
        if target_live is None:
            raise ValueError(f"승인 대기 초안을 찾을 수 없습니다: {draft_id}")
        cur_status = str(target_live.get("status") or "")
        if not already_claimed:
            if cur_status == "needs_setup":
                raise RuntimeError("먼저 [🎨 커스텀 설정]에서 선수·주제를 설정하고 영상을 만들어 주세요.")
            if cur_status == "publishing":
                raise RuntimeError("이미 업로드가 진행 중인 초안입니다. 중복 방지를 위해 잠시 기다려 주세요.")
            if cur_status == "published":
                raise RuntimeError("이미 업로드가 완료된 초안입니다.")
            target_live["status"] = "publishing"
            target_live["publishing_started_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            save_draft_queue(items, queue_path=queue_path)
        target = dict(target_live)

    sb = ShortsStoryboard.from_dict(target.get("storyboard") or {})
    is_news_draft = (
        str(target.get("source_type") or "").strip().lower() == "news"
        or str(getattr(sb, "theme", "") or "").strip().lower() == "news"
    )
    req_plats_pre = [str(p).strip().lower() for p in (platforms or ()) if str(p).strip()]
    if is_news_draft:
        if not req_plats_pre or any(p != "youtube_news" for p in req_plats_pre):
            if not already_claimed:
                _commit_draft_fields({"status": cur_status or "pending_approval"})
            raise ValueError("뉴스 초안은 뉴스 전용 유튜브(youtube_news)로만 업로드할 수 있습니다.")
    elif "youtube_news" in req_plats_pre:
        if not already_claimed:
            _commit_draft_fields({"status": cur_status or "pending_approval"})
        raise ValueError("도장 초안은 뉴스 전용 유튜브(youtube_news)로 업로드할 수 없습니다.")

    mp4_path = str(target.get("output_mp4") or "").strip()
    thumb_path = str(target.get("thumbnail_path") or "").strip()
    rendered_bgm = str(target.get("rendered_bgm_path") or "").strip()

    try:
        need_render = (not mp4_path or not os.path.isfile(mp4_path))
        had_seasonal = target.get("rendered_seasonal_intro")
        if (
            not need_render
            and had_seasonal is not None
            and not target.get("succeeded_platforms")
            and not is_news_draft
            and str(getattr(sb, "theme", "") or "").strip().lower() not in ("news", "reel")
        ):
            from modules.sns.shorts_maker import resolve_active_seasonal_intro_path

            want_seasonal = bool(
                getattr(sb.render, "use_seasonal_intro", False)
                and resolve_active_seasonal_intro_path()
            )
            if bool(had_seasonal) != want_seasonal:
                print(
                    f"[Step 1] [BlogToShorts] 예약일 시즌 인트로 상태 변경 감지 "
                    f"(기존={bool(had_seasonal)} -> 현재={want_seasonal}) -> 재렌더링 진행"
                )
                need_render = True

        did_render_now = False
        rendered_seasonal_val: Optional[bool] = None
        if need_render:
            if callable(on_progress):
                try:
                    on_progress(0, max(1, len(platforms or [])), "🎬 업로드 시점에 맞춰 영상 렌더링 중...")
                except Exception:
                    pass
            out_dir = os.path.join(get_app_data_dir(), "sns_outputs")
            os.makedirs(out_dir, exist_ok=True)
            from modules.sns.storage_cleanup import build_readable_output_filename

            mp4_path = os.path.join(out_dir, build_readable_output_filename(sb, draft_id=draft_id))
            mp4_path = render_storyboard(sb, mp4_path)
            did_render_now = True
            rendered_seasonal_val = bool(getattr(sb, "_last_render_seasonal_intro", False))
            rendered_bgm = str(sb.bgm_path or "").strip()
            thumb_cand = f"{os.path.splitext(mp4_path)[0]}_thumb.jpg"
            if os.path.isfile(thumb_cand):
                thumb_path = thumb_cand

        eff_bgm_path = (
            rendered_bgm
            if (rendered_bgm and str(sb.bgm_path or "").strip().lower() in ("", "auto"))
            else str(sb.bgm_path or "").strip()
        )
        pub_kwargs: Dict[str, Any] = {
            "video_path": mp4_path,
            "platforms": platforms,
            "title": sb.title or target.get("title") or "라이온 숏츠 #Shorts",
            "description": sb.description,
            "hashtags": sb.hashtags,
            "thumbnail_path": thumb_path,
            "youtube_privacy": youtube_privacy,
            "config_path": config_path,
            "draft_id": draft_id,
            "bgm_path": eff_bgm_path,
            "source_type": str(target.get("source_type") or "").strip(),
        }
        t_off_ms = int(getattr(sb, "thumbnail_offset_ms", 0) or 0)
        if t_off_ms > 0:
            pub_kwargs["thumb_offset_ms"] = t_off_ms
        fc_txt = str(getattr(sb, "first_comment", "") or "").strip()
        if fc_txt and str(target.get("source_type") or "").strip().lower() != "news":
            pub_kwargs["first_comment"] = fc_txt
        if on_progress is not None:
            pub_kwargs["on_progress"] = on_progress
        if history_path:
            pub_kwargs["history_path"] = history_path
        elif queue_path and config_path is None:
            pub_kwargs["history_path"] = os.path.join(
                os.path.dirname(os.path.abspath(queue_path)),
                "sns_upload_history.json",
            )
        pub_res = publish_video_to_platforms(**pub_kwargs)
        req_plats = [str(p).strip().lower() for p in (platforms or ()) if str(p).strip()]
        prev_succ = [str(p).strip().lower() for p in (target.get("succeeded_platforms") or []) if str(p).strip()]
        prev_fail = (
            [str(p).strip().lower() for p in (target.get("failed_platforms") or []) if str(p).strip()]
            if expected_total_platforms is not None
            else []
        )
        now_succ = [str(p).strip().lower() for p in (pub_res.get("succeeded") or []) if str(p).strip()]
        now_fail = [str(p).strip().lower() for p in (pub_res.get("failed") or []) if str(p).strip()]
        merged_succ = sorted(set(prev_succ) | set(now_succ))
        merged_succ_set = set(merged_succ)
        merged_fail = [p for p in dict.fromkeys(prev_fail + now_fail) if p not in merged_succ_set]
        merged_fail_set = set(merged_fail)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        plat_pub_at = dict(target.get("platform_published_at") or {}) if isinstance(target.get("platform_published_at"), dict) else {}
        for sp in now_succ:
            plat_pub_at[sp] = now_iso

        all_expected = [
            str(p).strip().lower()
            for p in (expected_total_platforms or req_plats)
            if str(p).strip()
        ]
        still_scheduled = [p for p in all_expected if p not in merged_succ_set and p not in merged_fail_set]
        unpub_all = [p for p in dict.fromkeys(all_expected + merged_fail) if p not in merged_succ_set]

        prev_err = str(target.get("last_error") or "").strip()
        new_err = "; ".join(pub_res.get("failure_msgs") or []).strip()
        if new_err and prev_err and new_err not in prev_err:
            combined_err = f"{prev_err} | {new_err}"
        else:
            combined_err = new_err or prev_err

        updates: Dict[str, Any] = {
            "output_mp4": mp4_path,
            "thumbnail_path": thumb_path,
            "rendered_bgm_path": eff_bgm_path,
            "publish_results": pub_res,
            "succeeded_platforms": merged_succ,
            "failed_platforms": merged_fail,
            "remaining_platforms": unpub_all,
            "platform_published_at": plat_pub_at,
        }
        if did_render_now:
            updates["storyboard"] = sb.to_dict()
            updates["rendered_seasonal_intro"] = bool(rendered_seasonal_val)
        if now_succ and not merged_fail and not still_scheduled:
            updates["status"] = "published"
            updates["published_at"] = now_iso
            updates["remaining_platforms"] = []
            updates["failed_platforms"] = []
            updates["last_error"] = ""
        elif still_scheduled:
            updates["status"] = "scheduled"
            updates["failed_platforms"] = merged_fail
            updates["remaining_platforms"] = unpub_all
            updates["last_error"] = combined_err if merged_fail else ""
            plat_sched_map = target.get("platform_scheduled_at") if isinstance(target.get("platform_scheduled_at"), dict) else {}
            next_slots = [str(plat_sched_map.get(p) or "").strip() for p in still_scheduled if str(plat_sched_map.get(p) or "").strip()]
            if next_slots:
                next_earliest = min(next_slots)
                updates["scheduled_publish_at"] = next_earliest
                updates["_platform_sched_base"] = next_earliest
        elif merged_succ and merged_fail:
            updates["status"] = "partial_failed"
            updates["failed_platforms"] = merged_fail
            updates["remaining_platforms"] = unpub_all
            updates["last_error"] = combined_err or "일부 플랫폼 업로드 실패"
        else:
            updates["status"] = "failed"
            updates["failed_platforms"] = merged_fail or list(req_plats)
            updates["remaining_platforms"] = unpub_all or list(req_plats)
            updates["last_error"] = combined_err or "업로드 실패"
        _commit_draft_fields(updates)
        if updates.get("status") == "published" and not is_news_draft:
            try:
                from modules.sns.storage_cleanup import (
                    archive_athlete_shorts_video,
                    extract_athlete_name_for_archive,
                )

                eff_app_dir = os.path.dirname(os.path.abspath(queue_path)) if queue_path else None
                ath_name = extract_athlete_name_for_archive(
                    title=sb.title or target.get("title") or "",
                    series_name=sb.series_name,
                    parsed_meta=target.get("parsed_filename_meta"),
                    source_files=target.get("source_drive_files"),
                    source_type=str(target.get("source_type") or ""),
                    theme=str(getattr(sb, "theme", "") or ""),
                )
                if ath_name and mp4_path and os.path.isfile(mp4_path):
                    archived_p = archive_athlete_shorts_video(
                        mp4_path,
                        ath_name,
                        storyboard=sb,
                        title=sb.title or target.get("title") or "",
                        app_data_dir=eff_app_dir,
                        move=True,
                    )
                    if archived_p:
                        _commit_draft_fields({"archived_mp4": archived_p})
            except Exception as arc_err:
                print(f"[Step 3] [ShortsQueue] 선수별 보관함 자동 이동 건너뜀: {arc_err}")
            try:
                remove_managed_output_artifacts(
                    mp4_path=mp4_path,
                    thumb_path=thumb_path,
                    draft_id=draft_id,
                    queue_path=queue_path,
                )
                clear_fields: Dict[str, Any] = {}
                if not mp4_path or not os.path.isfile(mp4_path):
                    clear_fields["output_mp4"] = ""
                if not thumb_path or not os.path.isfile(thumb_path):
                    clear_fields["thumbnail_path"] = ""
                if clear_fields:
                    _commit_draft_fields(clear_fields)
            except Exception:
                pass
            try:
                from modules.sns.reel_drive_watcher import cleanup_completed_drive_reel_sources

                cleanup_completed_drive_reel_sources(queue_path=queue_path)
            except Exception:
                pass
        if queue_path is None and pub_res.get("succeeded"):
            try:
                from modules.sns.storage_cleanup import cleanup_sns_storage

                cleanup_sns_storage(aggressive=False)
            except Exception:
                pass
        return pub_res
    except Exception as exc:
        prev_succ_err = [str(p).strip().lower() for p in (target.get("succeeded_platforms") or []) if str(p).strip()]
        prev_succ_set = set(prev_succ_err)
        prev_fail_err = [str(p).strip().lower() for p in (target.get("failed_platforms") or []) if str(p).strip()]
        all_exp_err = [
            str(p).strip().lower()
            for p in (expected_total_platforms or target.get("scheduled_platforms") or req_plats_pre)
            if str(p).strip()
        ]
        merged_fail_err = [p for p in dict.fromkeys(prev_fail_err + req_plats_pre) if p not in prev_succ_set]
        still_sched_err = (
            [p for p in all_exp_err if p not in prev_succ_set and p not in set(merged_fail_err)]
            if expected_total_platforms is not None
            else []
        )
        computed_rem_err = [p for p in dict.fromkeys(all_exp_err + merged_fail_err) if p not in prev_succ_set]
        prev_rem_err = [
            str(p).strip().lower()
            for p in (target.get("remaining_platforms") or [])
            if str(p).strip() and str(p).strip().lower() not in prev_succ_set
        ]
        final_rem_err = computed_rem_err or prev_rem_err
        prev_err_msg = str(target.get("last_error") or "").strip()
        exc_msg = str(exc)
        comb_err_msg = f"{prev_err_msg} | {exc_msg}" if (prev_err_msg and exc_msg not in prev_err_msg) else exc_msg
        err_updates: Dict[str, Any] = {
            "output_mp4": mp4_path,
            "thumbnail_path": thumb_path,
            "failed_platforms": merged_fail_err,
            "remaining_platforms": final_rem_err,
            "last_error": comb_err_msg,
        }
        if prev_succ_err:
            err_updates["succeeded_platforms"] = prev_succ_err
        if still_sched_err:
            err_updates["status"] = "scheduled"
            plat_sched_map = target.get("platform_scheduled_at") if isinstance(target.get("platform_scheduled_at"), dict) else {}
            next_slots = [str(plat_sched_map.get(p) or "").strip() for p in still_sched_err if str(plat_sched_map.get(p) or "").strip()]
            if next_slots:
                next_earliest = min(next_slots)
                err_updates["scheduled_publish_at"] = next_earliest
                err_updates["_platform_sched_base"] = next_earliest
        else:
            err_updates["status"] = "partial_failed" if (prev_succ_err and final_rem_err) else "failed"
        _commit_draft_fields(err_updates)
        raise


def update_draft_storyboard(
    draft_id: str,
    storyboard: ShortsStoryboard,
    output_mp4: str = "",
    thumbnail_path: str = "",
    clear_stale_mp4: bool = True,
    queue_path: Optional[str] = None,
    rendered_bgm_path: str = "",
    status: Optional[str] = None,
    extra_updates: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Persist edits made in the custom editor back to a queued draft entry."""
    eff_qpath = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()
    with _DRAFT_LOCK, _cross_process_lock(eff_qpath):
        items = load_draft_queue(queue_path=queue_path)
        target = next((it for it in items if it.get("draft_id") == draft_id), None)
        if target is None:
            return None

        target["storyboard"] = storyboard.to_dict()
        target["title"] = storyboard.title or storyboard.hook_text or str(target.get("title") or "")
        target["series_name"] = storyboard.series_name
        target["episode_number"] = storyboard.episode_number
        target["total_episodes"] = storyboard.total_episodes
        if status is not None and str(status).strip():
            target["status"] = str(status).strip()
        if isinstance(extra_updates, dict):
            for uk, uv in extra_updates.items():
                if uk != "draft_id":
                    target[uk] = uv

        prev_mp4 = str(target.get("output_mp4") or "").strip()
        prev_thumb = str(target.get("thumbnail_path") or "").strip()
        clean_mp4 = str(output_mp4 or "").strip()
        removed_stale = False
        if clean_mp4:
            target["output_mp4"] = clean_mp4
        elif clear_stale_mp4:
            target["output_mp4"] = ""
            target["preview_storage_path"] = ""
            target["rendered_bgm_path"] = ""
            target["rendered_seasonal_intro"] = None
            removed_stale = True

        clean_thumb = str(thumbnail_path or "").strip()
        if clean_thumb:
            target["thumbnail_path"] = clean_thumb
        elif removed_stale:
            target["thumbnail_path"] = ""

        clean_bgm = str(rendered_bgm_path or "").strip()
        if clean_bgm:
            target["rendered_bgm_path"] = clean_bgm

        save_draft_queue(items, queue_path=queue_path)
    if removed_stale:
        try:
            remove_managed_output_artifacts(
                mp4_path=prev_mp4,
                thumb_path=prev_thumb,
                draft_id=draft_id,
                queue_path=queue_path,
            )
        except Exception:
            pass
    return target


def update_draft_preview_info(
    draft_id: str,
    preview_storage_path: Optional[str] = None,
    output_mp4: Optional[str] = None,
    thumbnail_path: Optional[str] = None,
    queue_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Update rendered preview MP4 / Supabase storage path metadata on a queued draft."""
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        target = next((it for it in items if it.get("draft_id") == draft_id), None)
        if target is None:
            return None
        if preview_storage_path is not None:
            target["preview_storage_path"] = str(preview_storage_path).strip()
        if output_mp4 is not None and str(output_mp4).strip():
            target["output_mp4"] = str(output_mp4).strip()
        if thumbnail_path is not None and str(thumbnail_path).strip():
            target["thumbnail_path"] = str(thumbnail_path).strip()
        save_draft_queue(items, queue_path=queue_path)
        return target


def dismiss_draft(draft_id: str, queue_path: Optional[str] = None) -> bool:
    """Remove a draft item from the approval queue and clean up its managed output files."""
    removed_mp4 = ""
    removed_thumb = ""
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        victim = next((it for it in items if it.get("draft_id") == draft_id), None)
        filtered = [it for it in items if it.get("draft_id") != draft_id]
        if len(filtered) == len(items):
            return False
        if victim is not None:
            removed_mp4 = str(victim.get("output_mp4") or "").strip()
            removed_thumb = str(victim.get("thumbnail_path") or "").strip()
        save_draft_queue(filtered, queue_path=queue_path)
    try:
        remove_managed_output_artifacts(
            mp4_path=removed_mp4,
            thumb_path=removed_thumb,
            draft_id=draft_id,
            queue_path=queue_path,
        )
    except Exception:
        pass
    if queue_path is None:
        try:
            from modules.sns.storage_cleanup import cleanup_sns_storage

            cleanup_sns_storage(aggressive=False)
        except Exception:
            pass
    return True
