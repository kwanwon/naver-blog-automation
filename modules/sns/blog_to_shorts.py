# -*- coding: utf-8 -*-
"""Informative blog-post -> multi-part (1/2/3부) Shorts planner and approval draft queue."""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

from modules.sns.bgm_generator import pick_rotated_bgm
from modules.sns.media_utils import detect_media_type, expand_media_inputs, load_default_outro_config
from modules.sns.models import OutroConfig, RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.privacy_blur import protect_media_paths_privacy
from modules.sns.shorts_pipeline import render_storyboard
from modules.sns.sns_copywriter import _resolve_api_keys, _strip_json_fences, get_gemini_model
from modules.sns.sns_dispatcher import publish_video_to_platforms
from modules.sns.topic_matcher import match_topic_media
from modules.sns.visual_cards import materialize_visual_card
from utils.path_utils import get_app_data_dir, get_config_dir

_DRAFT_LOCK = threading.RLock()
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
    clean = re.sub(r"\s+", " ", str(text or "").replace("*", "")).strip()
    clean = _clean_awkward_part_signoff(clean)
    if not clean:
        return ""
    clean = re.sub(r"([.!?])\s*[,;:·]+", r"\1", clean)
    clean = re.sub(r"[,;:·]+$", ".", clean)
    if not clean.endswith((".", "!", "?")):
        clean = f"{clean}."
    return clean


def estimate_blog_parts(title: str, body: str) -> Tuple[int, str]:
    """Recommend 1, 2, or 3 Shorts episodes prioritizing a rich ~1-minute 2-part retention structure."""
    cleaned_body = _clean_blog_text(body)
    compact_len = len(re.sub(r"\s+", "", cleaned_body))
    point_count = sum(1 for ln in str(body or "").splitlines() if _POINT_LINE_RE.match(ln))

    if compact_len < 550 and point_count < 3:
        return 1, "핵심 내용 1편 풍성 구성 (52~62초 단편)"
    if compact_len <= 3600 or point_count < 8:
        return 2, "체류시간·정보 밀도를 높인 2부작 풍성 구성 (각 55~62초 · 약 1분)"
    return 3, "초장문 심층 정보글 3부작 구성 (각 55~62초 · 약 1분)"


def _call_gemini_blog_parts(
    title: str,
    body: str,
    n_parts: int,
    scenes_per_part: int,
    dojang_name: str,
) -> Optional[List[Dict[str, Any]]]:
    gemini_key, _ = _resolve_api_keys()
    if not gemini_key:
        return None

    model_name = get_gemini_model()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
    dojo = dojang_name or "라이온 체육관"
    part_desc = "1편 완결" if n_parts == 1 else f"총 {n_parts}부작(1부~{n_parts}부)"

    if n_parts == 2:
        structure_guide = """[2부작 약 1분 체류시간 극대화 구성 (각 6장면 · 55~62초)]
- 1부 (핵심 원리 & 성장기 아이·운동자의 실제 변화):
  · 1컷(index 0): 블로그 제목의 핵심 약속/질문으로 호기심 폭발 오프닝 훅
  · 2컷(index 1): 왜 그런 효과가 나타나는지 구체적 신체·신경 원리와 근거 설명
  · 3컷(index 2 · ⭐비교표 인포카드): 블로그 핵심 개념 비교표(compare_table)를 화면에 띄우며 성장기 신체·두뇌 차이를 명쾌하게 해설
  · 4컷(index 3): 실제 수련·생활에서 나타나는 자세·밸런스·체력 변화
  · 5컷(index 4): 정서·집중력·자신감·자기방어 본능 등 내면 성장 변화
  · 6컷(index 5): 1부 핵심 공감을 짧게 짚고, '바로 이어지는 다음 편에서 ~ 공개할게요!'처럼 자연스럽게 2부 실전 체크포인트·가정 꿀팁으로 넘어가기 ('1부였습니다' 같은 딱딱한 발표투 절대 금지)
- 2부 (실전 적용법 & 집에서 바로 쓰는 학부모·운동자 꿀팁):
  · 1컷(index 0): 1부 핵심을 1문장으로 짚고 실전 적용법을 약속하는 오프닝 훅
  · 2컷(index 1): 블로그 본문에 나온 운동 효과를 높이는 자세·호흡 핵심 포인트
  · 3컷(index 2 · ⭐체크리스트 인포카드): 흔한 실수 vs 올바른 기준 핵심 체크리스트(key_points)를 화면에 띄우며 해설
  · 4컷(index 3): 도장에서 지도자와 함께 다질 수 있는 실전 응용 감각
  · 5컷(index 4 · ⭐1분 홈 루틴 일러스트 가이드 카드): 글 본문의 1분 홈 루틴 3단계(step_guide + illust_prompt_en)를 화면에 띄워 부모·아이가 보고 따라 하게 안내
  · 6컷(index 5): 전체 핵심 요약 + 학부모·시청자 경험/질문을 부르는 댓글 유도 (상업 광고·전화번호 절대 금지)"""
    elif n_parts == 1:
        structure_guide = """[1편 완결 약 1분 구성 (6장면 · 52~62초)]
- 1컷(index 0): 블로그 제목의 핵심 궁금증을 찌르는 강력한 훅
- 2컷(index 1): 핵심 원리 및 왜 중요한지 구체적 근거 설명
- 3컷(index 2 · ⭐비교/요약 카드): 핵심 비교표(compare_table) 또는 핵심 포인트(key_points) 카드와 함께 해설
- 4컷(index 3): 성장기 아이와 운동하는 사람에게 주는 실질적 변화
- 5컷(index 4 · ⭐실전 가이드 카드): 집·일상에서 바로 따라 하는 3단계 루틴(step_guide + illust_prompt_en)
- 6컷(index 5): 핵심 요약 + 학부모·시청자 경험/질문을 부르는 댓글 유도"""
    else:
        structure_guide = f"""[{n_parts}부작 심층 시리즈 구성 (각 {scenes_per_part}장면 · 55~62초)]
- 블로그 제목의 핵심 주제를 1부(원리·이유) → 중간 부(구체적 변화·사례) → 마지막 부(가정 실천법·체크리스트) 순서로 군더더기 없이 분배하세요.
- 각 부의 index 2(비교/체크 카드)와 마지막 부의 index 4(step_guide + illust_prompt_en)에 visual_cards를 설계하세요."""

    prompt = f"""당신은 성장기 자녀를 둔 학부모와 생활체육·무도 운동인이 지루해하지 않고 끝까지 시청하며 저장·공유하는 **약 55~60초** 숏폼 쇼츠 전문 호스트/PD입니다.
아래 블로그 정보성 글을 바탕으로 {part_desc} 쇼츠 대본과 화면용 인포그래픽 카드 기획안을 JSON으로 작성하세요.
도장명: {dojo}
블로그 제목: {title}
블로그 본문:
{body[:5000]}

{structure_guide}

[작성 규칙]
1. 반드시 [블로그 제목]이 약속한 핵심 주제(예: 성장, 바른 자세, 대련이 주는 신체·두뇌·인성 변화 등)에 정면으로 맞추세요. 제목과 동떨어진 뜬금없는 팁이나 '정말 좋아요/큰 도움이 됩니다' 같은 알맹이 없는 빈말은 금지하고, 왜·어떻게 도움이 되는지 구체적으로 설명하세요.
2. 반드시 블로그 본문에 있는 정보와 상식 범위 안에서만 작성하고 없는 수치·의학 효능은 지어내지 마세요. (가짜 % 숫자 창작 금지!)
3. 각 부는 정확히 {scenes_per_part}개 장면(index 0~{scenes_per_part - 1})으로 구성하세요 (총 50~60초 분량).
4. scene_captions는 화면 중앙 하단 요약 자막(16자 이내, 핵심 1단어 *별표* 강조).
5. scene_narrations는 **지루하고 딱딱한 설명문/논문투("~하는 행위를 넘어", "고도의 신경", "~이끌어내기 어렵습니다", "~하는 것이 중요합니다")를 절대 쓰지 말고**, 옆에서 에너지 넘치게 말 거는 **인기 쇼츠 크리에이터/사범님 구어체**로 작성하세요:
   - 각 장면은 **88~115자(리듬감 있는 짧은 2~3문장, 6장면 합쳐 530~660자 → 실제 빠른 성우 낭독 기준 약 55~62초 분량)**로 쫀득하게 채우세요.
   - "'~하는 1부였습니다', '이상 1부였습니다', '1부를 마칩니다', '2부였습니다' 같은 딱딱한 발표투·보고서식 마무리 절대 금지!"
   - 1컷(index 0)은 호기심을 확 끄는 질문·반전 훅으로 시작하세요(예: "우리 아이 대련, 그냥 힘겨루기라고 보셨나요? 알고 보면 두뇌가 풀가동되는 순간입니다!").
   - 장면 중간에 "진짜 핵심은 바로 여기입니다!", "딱 1분만 같이 해볼까요?", "의외로 많은 부모님이 놓치시는 부분인데요!" 같은 생동감 있는 추임새와 물음표(?)/느낌표(!)를 자연스럽게 섞으세요.
   - 문장 중간 호흡이 바뀌는 절에만 쉼표(,)를 쓰고, **각 장면 대본의 맨 끝은 반드시 마침표(.), 느낌표(!), 물음표(?) 중 하나로 완결하세요. 장면 끝을 쉼표(,)로 끝내면 성우 억양이 올라가며 어색해지므로 절대 금지!**
   - 대본에 '*' 기호를 넣지 마세요.
6. visual_cards 규칙 (도장 사진이 있어도 학부모 이해·저장을 돕기 위해 편당 1~2장 필수 생성!):
   - `kind`: `"compare_table"` (비교표: `left_title`, `left_items` 2~3개, `right_title`, `right_items` 2~3개) / `"key_points"` (핵심 체크리스트: `items` 3개) / `"step_guide"` (3단계 실천 가이드: `items` 3개 + 해당 동작을 묘사하는 글자 없는 영문 일러스트 프롬프트 `illust_prompt_en`)
   - 카드 안의 모든 텍스트는 한눈에 읽히도록 간결하게(각 항목 18~28자 이내) 쓰세요.
7. 마지막 부가 아닌 편(1부 등)의 ending_cta는 다음 부의 구체적 내용을 예고하세요(예: "2부에서 효과 2배 높이는 실전 루틴 공개!"). 마지막 부는 학부모·시청자 질문 유도 1줄(예: "우리 아이 운동 고민, 댓글로 남겨주세요!").
8. title 끝에는 반드시 '#Shorts'를 붙이세요.

순수 JSON만 출력:
{{
  "parts": [
    {{
      "part_number": 1,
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

    try:
        resp = requests.post(
            url,
            headers={"x-goog-api-key": gemini_key},
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.45,
                    "maxOutputTokens": 4200,
                    "responseMimeType": "application/json",
                },
            },
            timeout=50,
        )
        if not resp.ok:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:200]}")
        candidates = resp.json().get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini returned empty candidates.")
        cand = (candidates[0].get("content") or {}).get("parts") or []
        raw = str((cand[0] if cand else {}).get("text") or "").strip()
        parsed = json.loads(_strip_json_fences(raw))
        parts = parsed.get("parts") if isinstance(parsed, dict) else None
        if isinstance(parts, list) and parts:
            return [p for p in parts[:n_parts] if isinstance(p, dict)]
    except Exception as ex:
        print(f"[Step 2] [BlogToShorts] Gemini 블로그 요약 실패(오프라인 분할 폴백): {ex}")
    return None


def _split_body_for_fallback(title: str, body: str, n_parts: int, scenes_per_part: int) -> List[Dict[str, Any]]:
    cleaned = _clean_blog_text(body)
    raw_sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", cleaned)
        if s.strip() and len(s.strip()) >= 6
    ]
    clean_title = (title or "성장기 아이 운동·자세 가이드").strip()
    if not raw_sentences:
        raw_sentences = [f"{clean_title}의 핵심 원리와 실천 포인트를 알아봅니다."]

    # Pair adjacent sentences into fuller 2-sentence voiceover blocks so retention runs ~50-55s per episode
    paired_blocks: List[str] = []
    idx_s = 0
    while idx_s < len(raw_sentences):
        first = _normalize_narration_sentence(raw_sentences[idx_s])
        if idx_s + 1 < len(raw_sentences) and len(first) < 88:
            second = _normalize_narration_sentence(raw_sentences[idx_s + 1])
            combined = f"{first} {second}".strip()
            if len(combined) <= 145:
                paired_blocks.append(combined)
                idx_s += 2
                continue
        paired_blocks.append(first[:145])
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
            short_cap = re.sub(r"[^가-힣0-9A-Za-z\s]", "", block).strip()[:15] or f"핵심 *포인트 {s_idx + 1}*"
            captions.append(short_cap)
            narrations.append(_normalize_narration_sentence(block)[:145])

        is_last = part_num == n_parts
        ending_cta = (
            "우리 아이 운동·성장 궁금한 점 댓글 주세요!"
            if is_last
            else f"{part_num + 1}부에서 핵심 실천법이 이어집니다!"
        )
        ep_tag = f" ({part_num}/{n_parts}부)" if n_parts > 1 else ""
        parts_data.append(
            {
                "part_number": part_num,
                "hook_text": f"{clean_title[:14]}{f' {part_num}부' if n_parts > 1 else ''}".strip(),
                "thumbnail_title": f"*{clean_title[:14]}*{ep_tag}".strip(),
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
            "핵심 원리를 알고 바르게 움직이기",
            "과한 힘은 빼고 호흡과 중심 유지",
            "집에서 하루 1분씩 꾸준히 반복하기",
        ]

    if n_parts == 1:
        return [
            {
                "scene_index": 2,
                "kind": "compare_table",
                "kicker": "핵심 원리 비교",
                "title": clean_title,
                "left_title": "무작정 따라 하기",
                "left_items": ["정해진 동작만 기계적 반복", "자세 흐트러짐 체크 부족"],
                "right_title": "원리 기반 바른 수련",
                "right_items": pts[:2],
            },
            {
                "scene_index": 4,
                "kind": "step_guide",
                "kicker": "1분 실천 가이드",
                "title": "오늘 밤 집에서 바로 따라 해요",
                "items": pts[:3],
                "illust_prompt_en": "",
            },
        ]

    if p_idx == 0:
        return [
            {
                "scene_index": 2,
                "kind": "compare_table",
                "kicker": "핵심 효과 비교",
                "title": f"{clean_title}",
                "left_title": "단순 반복 운동",
                "left_items": ["예측 가능한 패턴 위주", "체력 소모 중심의 자극"],
                "right_title": "감각 깨우는 맞춤 수련",
                "right_items": pts[:2],
            }
        ]

    return [
        {
            "scene_index": 2,
            "kind": "key_points",
            "kicker": "실전 체크리스트",
            "title": "효과 2배 높이는 3가지 기준",
            "items": pts[:3],
        },
        {
            "scene_index": 4,
            "kind": "step_guide",
            "kicker": "오늘 밤 1분 홈 루틴",
            "title": "집에서 부모와 함께 따라 하기",
            "items": [
                re.sub(r"[\*]+", "", str(x or "")).strip()[:28]
                for x in (narrations[3:6] if len(narrations) >= 5 else pts)
            ][:3],
            "illust_prompt_en": "",
        },
    ]


def plan_blog_to_shorts(
    title: str,
    body: str,
    media_paths: Optional[List[str]] = None,
    dojang_name: str = "",
    voice_style: str = "female_bright",
    use_ai: bool = True,
    max_parts: int = 2,
    include_visual_cards: bool = True,
    allow_ai_illustration: bool = True,
    shared_illustration_path: str = "",
    visual_budget_path: Optional[str] = None,
    auto_privacy_blur: bool = True,
) -> Dict[str, Any]:
    """Convert an informative blog post + matching dojo photos into 1..max_parts ~1-minute Shorts storyboards."""
    rec_parts, reason = estimate_blog_parts(title, body)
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

    ai_parts = (
        _call_gemini_blog_parts(title, body, n_parts, scenes_per_part, dojo)
        if use_ai
        else None
    )
    parts_payload = ai_parts or _split_body_for_fallback(title, body, n_parts, scenes_per_part)
    n_parts = len(parts_payload)

    series_title = (title or "도장 정보 브리핑").strip()[:36]
    theme = "series" if n_parts > 1 else "kids"

    storyboards: List[ShortsStoryboard] = []
    media_cursor = 0
    used_ai_illust_path = str(shared_illustration_path or "").strip()

    for p_idx, p_data in enumerate(parts_payload):
        part_num = p_idx + 1
        raw_caps = p_data.get("scene_captions")
        captions = [str(c) for c in raw_caps] if isinstance(raw_caps, list) else ([str(raw_caps)] if isinstance(raw_caps, str) and raw_caps.strip() else [])
        raw_narrs = p_data.get("scene_narrations")
        narrations = [str(n) for n in raw_narrs] if isinstance(raw_narrs, list) else ([str(raw_narrs)] if isinstance(raw_narrs, str) and raw_narrs.strip() else [])

        card_map: Dict[int, str] = {}
        if include_visual_cards:
            raw_cards = p_data.get("visual_cards")
            specs: List[Dict[str, Any]] = []
            if isinstance(raw_cards, list):
                for c in raw_cards[:2]:
                    if isinstance(c, dict):
                        specs.append(c)
            if not specs:
                specs = _build_default_visual_cards_for_part(p_idx, n_parts, series_title, captions, narrations)
            elif p_idx == n_parts - 1 and not any(str(s.get("kind") or "").lower() == "step_guide" for s in specs):
                fallback_last = _build_default_visual_cards_for_part(p_idx, n_parts, series_title, captions, narrations)
                step_spec = next((s for s in fallback_last if s.get("kind") == "step_guide"), None)
                if step_spec and len(specs) < 2:
                    specs.append(step_spec)

            seen_slots: set[int] = set()
            for spec in specs[:2]:
                raw_val = spec.get("scene_index", 2)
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
                card_path, generated_illust = materialize_visual_card(
                    spec=spec,
                    shared_illustration_path=used_ai_illust_path,
                    allow_ai_illustration=can_use_ai_here,
                    topic=series_title,
                    budget_path=visual_budget_path,
                )
                if generated_illust and not used_ai_illust_path:
                    used_ai_illust_path = generated_illust
                if card_path and os.path.isfile(card_path):
                    card_map[s_idx] = card_path

        scenes: List[SceneItem] = []
        for s_idx in range(scenes_per_part):
            cap = str(captions[s_idx] if s_idx < len(captions) else f"핵심 *포인트 {s_idx + 1}*")[:24]
            raw_narr = str(narrations[s_idx] if s_idx < len(narrations) else cap.replace("*", ""))
            narr = _normalize_narration_sentence(raw_narr)

            if s_idx in card_map:
                mpath = card_map[s_idx]
                mtype = "image"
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
                    duration=9.5,
                    start_sec=0.0,
                    caption=cap,
                    narration=narr,
                    motion=motion,
                    keep_original_audio=keep_orig,
                    order=s_idx,
                )
            )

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

        sb = ShortsStoryboard(
            mode="auto",
            theme=theme,
            voice_style=voice_style,
            series_name=series_title if n_parts > 1 else "",
            episode_number=part_num if n_parts > 1 else 0,
            total_episodes=n_parts if n_parts > 1 else 0,
            episode_summary=f"{series_title} {part_num}/{n_parts}부" if n_parts > 1 else series_title,
            hook_text=str(p_data.get("hook_text") or series_title)[:22],
            thumbnail_title=str(p_data.get("thumbnail_title") or series_title)[:30],
            ending_cta=str(p_data.get("ending_cta") or "궁금한 점은 댓글로 물어보세요!")[:30],
            title=str(p_data.get("title") or f"{series_title} #Shorts"),
            description=str(p_data.get("description") or series_title),
            hashtags=ep_tags,
            mood=mood,
            bgm_path=bgm,
            bgm_volume=0.24,
            scenes=scenes,
            outro=OutroConfig.from_dict(outro_cfg.to_dict()),
            render=RenderConfig(show_progress_bar=False, sync_narration_subtitles=True),
        )
        if "#shorts" not in sb.title.lower():
            sb.title = f"{sb.title} #Shorts"
        storyboards.append(sb)

    return {
        "recommended_parts": n_parts,
        "reason": reason,
        "series_name": series_title,
        "storyboards": storyboards,
        "matched_media": resolved_media,
    }


def _get_draft_queue_path() -> str:
    return os.path.join(get_config_dir(), "sns_draft_queue.json")


def load_draft_queue(queue_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load persisted Shorts approval draft items thread-safely."""
    path = os.path.abspath(queue_path) if queue_path else _get_draft_queue_path()
    with _DRAFT_LOCK:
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
    with _DRAFT_LOCK:
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items[:100], f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def enqueue_shorts_draft(
    storyboard: ShortsStoryboard,
    source_type: str = "blog",
    output_mp4: str = "",
    thumbnail_path: str = "",
    queue_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Save a generated Shorts draft into the approval queue waiting for user confirmation."""
    draft_id = f"draft_{int(time.time())}_{secrets.token_hex(3)}"
    entry: Dict[str, Any] = {
        "draft_id": draft_id,
        "status": "pending_approval",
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
) -> Dict[str, Any]:
    """Render MP4 if missing, publish approved draft to selected SNS platforms, and update queue status."""
    items = load_draft_queue(queue_path=queue_path)
    target = next((it for it in items if it.get("draft_id") == draft_id), None)
    if target is None:
        raise ValueError(f"승인 대기 초안을 찾을 수 없습니다: {draft_id}")

    sb = ShortsStoryboard.from_dict(target.get("storyboard") or {})
    mp4_path = str(target.get("output_mp4") or "").strip()
    thumb_path = str(target.get("thumbnail_path") or "").strip()
    if not mp4_path or not os.path.isfile(mp4_path):
        out_dir = os.path.join(get_app_data_dir(), "sns_outputs")
        os.makedirs(out_dir, exist_ok=True)
        mp4_path = os.path.join(out_dir, f"{draft_id}.mp4")
        mp4_path = render_storyboard(sb, mp4_path)
        thumb_cand = f"{os.path.splitext(mp4_path)[0]}_thumb.jpg"
        if os.path.isfile(thumb_cand):
            thumb_path = thumb_cand

    def _commit_draft_fields(fields: Dict[str, Any]) -> None:
        with _DRAFT_LOCK:
            latest = load_draft_queue(queue_path=queue_path)
            latest_target = next((it for it in latest if it.get("draft_id") == draft_id), None)
            if latest_target is not None:
                latest_target.update(fields)
                save_draft_queue(latest, queue_path=queue_path)

    try:
        pub_res = publish_video_to_platforms(
            video_path=mp4_path,
            platforms=platforms,
            title=sb.title or target.get("title") or "라이온 숏츠 #Shorts",
            description=sb.description,
            hashtags=sb.hashtags,
            thumbnail_path=thumb_path,
            youtube_privacy=youtube_privacy,
            config_path=config_path,
        )
        updates: Dict[str, Any] = {
            "output_mp4": mp4_path,
            "thumbnail_path": thumb_path,
            "publish_results": pub_res,
        }
        if pub_res.get("succeeded"):
            updates["status"] = "published"
            updates["published_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            updates["last_error"] = "; ".join(pub_res.get("failure_msgs") or [])
        else:
            updates["status"] = "failed"
            updates["last_error"] = "; ".join(pub_res.get("failure_msgs") or ["업로드 실패"])
        _commit_draft_fields(updates)
        if queue_path is None and pub_res.get("succeeded"):
            try:
                from modules.sns.storage_cleanup import cleanup_sns_storage

                cleanup_sns_storage(aggressive=False)
            except Exception:
                pass
        return pub_res
    except Exception as exc:
        _commit_draft_fields({
            "output_mp4": mp4_path,
            "thumbnail_path": thumb_path,
            "status": "failed",
            "last_error": str(exc),
        })
        raise


def update_draft_storyboard(
    draft_id: str,
    storyboard: ShortsStoryboard,
    output_mp4: str = "",
    thumbnail_path: str = "",
    clear_stale_mp4: bool = True,
    queue_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Persist edits made in the custom editor back to a queued draft entry."""
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        target = next((it for it in items if it.get("draft_id") == draft_id), None)
        if target is None:
            return None

        target["storyboard"] = storyboard.to_dict()
        target["title"] = storyboard.title or storyboard.hook_text or str(target.get("title") or "")
        target["series_name"] = storyboard.series_name
        target["episode_number"] = storyboard.episode_number
        target["total_episodes"] = storyboard.total_episodes

        clean_mp4 = str(output_mp4 or "").strip()
        if clean_mp4:
            target["output_mp4"] = clean_mp4
        elif clear_stale_mp4:
            target["output_mp4"] = ""
            target["preview_storage_path"] = ""

        clean_thumb = str(thumbnail_path or "").strip()
        if clean_thumb:
            target["thumbnail_path"] = clean_thumb

        save_draft_queue(items, queue_path=queue_path)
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
    """Remove a draft item from the approval queue."""
    with _DRAFT_LOCK:
        items = load_draft_queue(queue_path=queue_path)
        filtered = [it for it in items if it.get("draft_id") != draft_id]
        if len(filtered) == len(items):
            return False
        save_draft_queue(filtered, queue_path=queue_path)
    if queue_path is None:
        try:
            from modules.sns.storage_cleanup import cleanup_sns_storage

            cleanup_sns_storage(aggressive=False)
        except Exception:
            pass
    return True
