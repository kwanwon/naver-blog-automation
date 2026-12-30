# -*- coding: utf-8 -*-
"""Low-cost multimodal AI copywriter for YouTube Shorts, Instagram Reels, and Facebook Reels."""

from __future__ import annotations

import base64
import io
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

from modules.sns.media_utils import extract_preview_frames
from modules.sns.models import VALID_MOODS
from utils.path_utils import (
    get_ai_settings_path,
    get_api_key_path,
    get_app_data_dir,
    get_resource_path,
)
from utils.security_utils import deobfuscate

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")
_DEFAULT_HASHTAGS = ["합기도", "어린이운동", "키성장", "유아체육", "도장일상", "쇼츠"]


def _unwrap_secret(raw: Any) -> str:
    val = str(raw or "").strip()
    if val.startswith("OBF:"):
        return deobfuscate(val[4:]).strip()
    return val


def _load_dotenv_values_safe() -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        from dotenv import dotenv_values

        for cand in (
            os.path.abspath(".env"),
            get_resource_path(".env"),
            os.path.join(get_app_data_dir(), ".env"),
        ):
            if os.path.isfile(cand):
                loaded = dotenv_values(cand)
                for k, v in loaded.items():
                    if v:
                        values[k] = str(v).strip()
    except Exception:
        pass
    return values


def get_ai_model(tier: str = "main") -> str:
    """Resolve active Option A model ID for a logical tier from env/.env via central Config."""
    from config.config import Config

    return Config.get_model(tier)


def get_gemini_model(default: str = "gemini-3.5-flash-lite") -> str:
    """Resolve active Gemini model from env or .env with safe non-retired Option A migration."""
    from config.config import Config

    dotenv_map = _load_dotenv_values_safe()
    raw = (
        os.getenv("GEMINI_MODEL")
        or os.getenv("AI_MODEL_FALLBACK_GEMINI")
        or dotenv_map.get("GEMINI_MODEL")
        or dotenv_map.get("AI_MODEL_FALLBACK_GEMINI")
        or default
        or ""
    ).strip()
    if not raw:
        return Config.migrate_legacy_model(default)
    return Config.migrate_legacy_model(raw)


def _resolve_api_keys() -> Tuple[str, str]:
    """Resolve (gemini_api_key, openai_api_key) read-only from env, .env, and existing config files."""
    dotenv_map = _load_dotenv_values_safe()

    gemini_key = (os.getenv("GEMINI_API_KEY") or dotenv_map.get("GEMINI_API_KEY") or "").strip()
    openai_key = (os.getenv("OPENAI_API_KEY") or dotenv_map.get("OPENAI_API_KEY") or "").strip()

    ai_settings_candidates = [
        get_ai_settings_path(),
        get_resource_path(os.path.join("config", "ai_settings.txt")),
        os.path.abspath(os.path.join("config", "ai_settings.txt")),
    ]
    for path in ai_settings_candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    if not gemini_key and data.get("gemini_api_key"):
                        gemini_key = _unwrap_secret(data.get("gemini_api_key"))
                    if not openai_key and data.get("api_key"):
                        openai_key = _unwrap_secret(data.get("api_key"))
            except Exception:
                pass

    if not openai_key:
        for path in (
            get_api_key_path(),
            get_resource_path(os.path.join("config", "api_key.json")),
            os.path.abspath(os.path.join("config", "api_key.json")),
        ):
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and data.get("api_key"):
                        openai_key = _unwrap_secret(data.get("api_key"))
                        if openai_key:
                            break
                except Exception:
                    pass

    return gemini_key, openai_key


def _strip_json_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    match = _JSON_BLOCK_RE.search(text)
    return match.group(0) if match else text


def _trim_balanced_highlight(text: str, max_len: int) -> str:
    clean = " ".join(str(text or "").strip().split())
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


def _normalize_copy_payload(
    parsed: Dict[str, Any],
    scene_count: int,
    memo: str,
    dojang_name: str,
    theme: str = "action",
) -> Dict[str, Any]:
    hook_text = _trim_balanced_highlight(parsed.get("hook_text") or "", 24)
    if not hook_text:
        hook_text = (memo[:18] if memo else "이것만 알아도 달라집니다").strip()

    raw_captions = parsed.get("scene_captions") or []
    if not isinstance(raw_captions, list):
        raw_captions = []

    fallback_pool = [
        memo[:20] if memo else "오늘도 *힘차게* 시작!",
        "집중하는 *눈빛*이 달라집니다",
        "기초부터 *탄탄하게* 다져요",
        "작은 습관이 *큰 차이*를 만듭니다",
        "여러분 생각은 *어떠신가요*?",
    ]
    captions: List[str] = []
    for idx in range(scene_count):
        raw_c = raw_captions[idx] if idx < len(raw_captions) else None
        cleaned_c = _trim_balanced_highlight(raw_c if raw_c is not None else "", 28)
        captions.append(cleaned_c or fallback_pool[idx % len(fallback_pool)])

    raw_narrations = parsed.get("scene_narrations") or []
    if not isinstance(raw_narrations, list):
        raw_narrations = []
    narrations: List[str] = []
    for idx in range(scene_count):
        raw_n = raw_narrations[idx] if idx < len(raw_narrations) else None
        cleaned_n = " ".join(str(raw_n if raw_n is not None else "").replace("*", "").strip().split())
        narrations.append(cleaned_n or captions[idx].replace("*", ""))

    thumbnail_title = _trim_balanced_highlight(parsed.get("thumbnail_title") or "", 30)
    if not thumbnail_title:
        thumbnail_title = hook_text

    ending_cta = " ".join(str(parsed.get("ending_cta") or "").strip().split())
    ending_cta = re.sub(r"[\U00010000-\U0010FFFF\u2600-\u27BF\uFE0F\u200D]+", "", ending_cta).strip()
    if len(ending_cta) > 34:
        ending_cta = ending_cta[:34].rsplit(" ", 1)[0].strip() or ending_cta[:34]
    if not ending_cta:
        pool = (
            [
                "이 사안, 어떻게 보시나요?",
                "현장의 생각, 댓글로 들려주세요!",
                "핵심 쟁점, 의견 남겨주세요!",
            ]
            if theme == "news"
            else [
                "오늘 내용, 어떻게 보셨나요?",
                "우리 아이 운동 이야기 나눠요!",
                "궁금한 주제 댓글로 추천해요!",
                "오늘 핵심 포인트 저장해 두세요!",
            ]
        )
        seed = sum(ord(ch) for ch in f"{memo}:{dojang_name}:{scene_count}")
        ending_cta = pool[seed % len(pool)]

    title = " ".join(str(parsed.get("title") or "").strip().split())
    if not title:
        base_title = memo[:30] if memo else f"{dojang_name or '우리 도장'} 하이라이트"
        title = f"{base_title} #Shorts"
    if "#shorts" not in title.lower():
        title = f"{title} #Shorts"

    description = str(parsed.get("description") or "").strip()
    if not description:
        description = (
            f"{dojang_name or '우리 도장'} 현장 이야기입니다.\n"
            f"{memo or '아이들의 바른 자세와 자신감을 키워가는 시간!'}"
        ).strip()

    raw_tags = parsed.get("hashtags") or []
    if isinstance(raw_tags, str):
        raw_tags = [t.strip() for t in re.split(r"[,#\s]+", raw_tags) if t.strip()]
    hashtags: List[str] = []
    for tag in raw_tags:
        clean = str(tag or "").strip().lstrip("#")
        if clean and clean not in hashtags:
            hashtags.append(clean)
    if not hashtags:
        hashtags = list(_DEFAULT_HASHTAGS)

    default_mood = "news" if theme == "news" else "energetic"
    mood = str(parsed.get("mood") or default_mood).strip().lower()
    if mood not in VALID_MOODS:
        mood = default_mood

    return {
        "hook_text": hook_text,
        "thumbnail_title": thumbnail_title,
        "scene_captions": captions,
        "scene_narrations": narrations,
        "ending_cta": ending_cta,
        "title": title,
        "description": description,
        "hashtags": hashtags[:10],
        "mood": mood,
    }


def _build_fallback_copy(
    scene_count: int,
    memo: str = "",
    dojang_name: str = "",
    theme: str = "action",
) -> Dict[str, Any]:
    """Offline/no-API fallback that produces high-contrast Shorts copy & narrations."""
    clean_memo = " ".join((memo or "").strip().split())
    dojo = (dojang_name or "우리 도장").strip()
    if theme == "news":
        hook = clean_memo[:18] if clean_memo else "합기도계 핵심 쟁점 3가지"
        base_captions = [
            "지금 *현장*에서 주목하는 이슈",
            "핵심 *쟁점*부터 짚어봅니다",
            "*학부모와 지도자*가 볼 포인트",
            "앞으로의 *변화*가 중요합니다",
        ]
        base_narrations = [
            f"합기도계에서 지금 주목받고 있는 핵심 이슈, {clean_memo or '현장 쟁점'}을 정리해 드립니다.",
            "관련 논의와 문제 제기가 이어지면서 현장 지도자와 학부모들의 관심이 높아지고 있습니다.",
            "무엇보다 투명한 기준과 안전한 수련 환경이 핵심 포인트로 꼽히고 있습니다.",
            "앞으로 어떤 변화가 이어질지 여러분의 생각도 댓글로 함께 나눠주세요.",
        ]
        ending_cta = "여러분 생각은? 댓글로 알려주세요!"
        mood = "news"
    else:
        hook = clean_memo[:18] if clean_memo else "초등학생이 *안 다치는* 비결!"
        base_captions = [
            clean_memo[:20] if clean_memo else "시작부터 *집중력*이 다릅니다",
            "기초 동작이 *안전*을 결정합니다",
            "반복 훈련으로 *자신감* 상승!",
            "땀 흘리며 *성장*하는 시간",
            f"*{dojo}* 오늘의 수련",
        ]
        base_narrations = [
            f"오늘 {dojo}에서는 {clean_memo or '안전하고 탄탄한 기초 수련'}이 진행됐습니다.",
            "아이들이 다치지 않고 자신감을 키우려면 올바른 기본 자세가 가장 중요합니다.",
            "하나씩 반복하면서 몸의 밸런스와 집중력이 눈에 띄게 달라집니다.",
            "서로 응원하며 끝까지 해내는 모습, 정말 멋지죠?",
            "우리 아이 수련에 대해 궁금한 점이 있다면 댓글로 편하게 물어보세요.",
        ]
        ending_cta = "궁금한 점은 댓글로 물어보세요!"
        mood = "energetic"

    cnt = max(1, scene_count)
    captions = [base_captions[i % len(base_captions)] for i in range(cnt)]
    narrations = [base_narrations[i % len(base_narrations)] for i in range(cnt)]
    title_core = clean_memo[:32] if clean_memo else f"{dojo} 현장 하이라이트"
    return {
        "hook_text": hook.replace("*", ""),
        "thumbnail_title": hook,
        "scene_captions": captions,
        "scene_narrations": narrations,
        "ending_cta": ending_cta,
        "title": f"{title_core} #Shorts",
        "description": f"{dojo}의 현장 이야기입니다.\n{clean_memo or '아이들의 건강한 성장을 응원합니다.'}",
        "hashtags": list(_DEFAULT_HASHTAGS),
        "mood": mood,
    }


class ShortsCopywriter:
    """Generates Shorts hooks, scene captions, titles, and hashtags with multimodal AI."""

    def __init__(
        self,
        gemini_api_key: Optional[str] = None,
        openai_api_key: Optional[str] = None,
    ) -> None:
        resolved_gem, resolved_oai = _resolve_api_keys()
        self.gemini_api_key = (gemini_api_key if gemini_api_key is not None else resolved_gem).strip()
        self.openai_api_key = (openai_api_key if openai_api_key is not None else resolved_oai).strip()

    def _build_prompt(
        self,
        scene_count: int,
        memo: str,
        dojang_name: str,
        theme: str = "action",
        target_duration_sec: int = 25,
        series_name: str = "",
        episode_number: int = 0,
        prev_episodes: Optional[List[str]] = None,
        include_narration: bool = True,
        next_episode_hint: str = "",
    ) -> str:
        dojo = dojang_name or "무도 체육관"
        memo_text = memo.strip() if memo and memo.strip() else "(별도 메모 없음 — 첨부된 사진/영상 장면을 보고 자연스럽게 작성)"
        approx_chars_per_scene = max(28, int((target_duration_sec * 8.2) / max(1, scene_count)))

        if theme == "news":
            theme_guide = (
                "뉴스·이슈 브리핑 스타일입니다. 감정적 비난·단정적 유죄 표현은 절대 금지하고,\n"
                "  '~라는 문제가 제기됐습니다', '~라는 보도가 나왔습니다', '핵심 쟁점 3가지를 짚어봅니다'처럼 객관적 보도 화법을 사용하세요.\n"
                "  hook_text와 thumbnail_title은 클릭하고 싶은 궁금증·쟁점 요약형으로 쓰세요."
            )
        elif theme == "series":
            ep_str = f"EP.{episode_number:02d}" if episode_number > 0 else "시리즈"
            prev_str = ", ".join(prev_episodes or []) or "없음"
            theme_guide = (
                f"교육/티칭 시리즈({series_name or '라이온 티칭'} {ep_str})입니다. 기존 편({prev_str})과 겹치지 않는 새로운 포인트로,\n"
                "  아이의 성장·두뇌·정서 발달에 진심인 지도자의 시선으로, 체육관 동작 자랑이나 겉핥기 꿀팁 대신 발달의 중요성과 종목이 주는 실질적 원리를 깊이 있게 풀어내세요."
            )
        else:
            theme_guide = (
                "조회수 터지는 숏폼(호기심/반전/숫자/질문형) 스타일입니다.\n"
                "  '우리 아이 안전 지킴이' 같은 뻔한 학원 홍보 문구는 금지! 예: '초등학생이 넘어져도 *안 다치는* 단 1가지 이유', '줄넘기 10개 못 넘던 아이의 변화'"
            )

        narr_rule = (
            f"4. scene_narrations: 정확히 {scene_count}개의 성우 내레이션 대본 배열 (각 {approx_chars_per_scene}자 안팎). 전체 합쳐 약 {target_duration_sec}초 분량.\n"
            "   - 딱딱한 번역투·AI/백과사전 상투어('단순한 ~가 아닙니다', '~하는 순간입니다', '~하는 과정입니다', '~하는 법을 익힙니다', '극대화', '풀가동', '시각 정보', '신체 반응', '정교하게 연결', '예측 불허', '진짜 실전 편입니다!', '핵심 포인트, 지금 바로 확인해 보세요', '이게 바로 첫 번째 비결입니다!', '의외로 많은 부모님이 놓치시는 부분인데요!', '포착됐습니다', '~하는 1부였습니다') 및 가벼운 어미('~먼저예요', '~해요' 도배, 느낌표 남발) 절대 금지!\n"
            "   - 어미 비중 균형 필수: '~합니다 / ~됩니다 / ~보세요'(신뢰·핵심 설명 약 55~60%) + '~거든요 / ~잖아요 / ~더라고요' 및 문맥에 자연스러운 '~해요 / ~달라져요 / ~좋아요'(부드러운 현장 공감 약 30~35%) + 짧은 의문문 '~할까요? / ~보셨나요?'(약 10~15%) 비중으로 자연스럽게 교차하고, 같은 종결 어미('~니다' 또는 '~요') 3문장 연속 금지!(어색한 '~먼저예요'/'~비결이에요' 금지, 뉴스 테마는 객관 보도 화법 유지, '*' 기호 금지).\n"
            "   - 현장 구어체 예시: ❌ '시각 정보와 신체 반응이 정교하게 연결됩니다.' → ✅ '상대 눈빛이랑 발을 보고 바로 피해야 하거든요. 눈으로 보고 몸이 움직이는 속도가 확 빨라집니다.'\n"
            "   - 성우 강약·리듬감이 살도록 [짧은 핵심 한마디 8~16자] + [구체적 이유·방법 20~36자]로 길고 짧은 문장을 교차 구성하고, 도입·전환 컷에 짧은 의문문('왜 금방 지칠까요?')이나 대비 문장을 넣어 억양 강약이 자연스럽게 살아나게 하세요.\n"
            "   - 호흡이 바뀌는 절 경계마다 자연스러운 쉼표(,)를 넣고, 각 장면 끝은 반드시 마침표(.), 물음표(?), 느낌표(!) 중 하나로 완결하세요(쉼표 끝 금지).\n"
            if include_narration
            else f"4. scene_narrations: 빈 배열 [] 또는 짧은 요약.\n"
        )

        teaser_hint_clean = str(next_episode_hint or "").strip()
        if teaser_hint_clean:
            cta_rule = (
                f"5. ending_cta: 시리즈 로드맵에 따라 반드시 다음 예고 문구 취지를 반영하세요 -> \"{teaser_hint_clean}\" "
                "(공백 포함 26자 이내, 마지막 장면 내레이션 끝맺음에도 다음 편 연결을 자연스럽게 언급). 이모지·전화번호 금지!"
            )
        else:
            cta_rule = (
                "5. ending_cta: 영상 맨 끝에 띄울 주제 맞춤형 댓글 유도 질문 1줄 (공백 포함 22자 이내! 이모지 금지! 전화번호/상담홍보 금지! "
                "기획되지 않은 가짜 '다음 편에서 비법 공개' 같은 낚시성 예고와 '우리 아이 성장 고민, 댓글로 나눠주세요' 같은 상투적 복붙 문구 절대 금지! 이번 영상 주제에 맞게 매번 다르게 작성하세요)."
            )

        return f"""당신은 대한민국 조회수 높은 숏폼(유튜브 쇼츠 · 인스타 릴스 · 페이스북 릴스) 전문 PD 겸 카피라이터입니다.
채널/도장명: {dojo}
테마: {theme}

[스타일 지침]
{theme_guide}

[현장 메모 / 주제]
{memo_text}

[작성 규칙]
1. 반드시 첨부 이미지에 실제로 보이거나 [현장 메모]에 적힌 사실만 사용하세요. 없는 사실·날짜·메달·인물명은 절대 지어내지 마세요.
2. hook_text: 상단 고정 시선 집중 문구 (공백 포함 18자 이내, 궁금증/반전/질문형).
3. thumbnail_title: 세로 커버 썸네일용 강력한 2줄 문구 (강조할 핵심 단어 1~2개 앞뒤에 *별표* 감싸기, 예: "초등학생 *안 다치는* 낙법 비밀").
4. scene_captions: 정확히 {scene_count}개의 짧은 화면 자막 (각 16자 이내! 강조할 핵심 1단어만 *별표*로 감싸기, 예: "기초 *자세*가 핵심!").
{narr_rule}{cta_rule}
6. title: 유튜브 쇼츠용 자극적·궁금증 유발 제목 (45자 이내, 끝에 반드시 '#Shorts' 포함).
7. description: 인스타/페북/유튜브 공용 설명 2~3줄.
8. hashtags: '#' 뺀 해시태그 6~8개 배열.
9. mood: 'energetic', 'warm', 'epic', 'news', 'jump', 'fun' 중 1개만 선택.

아래 순수 JSON만 출력하세요:
{{
  "hook_text": "...",
  "thumbnail_title": "...",
  "scene_captions": ["...", "..."],
  "scene_narrations": ["...", "..."],
  "ending_cta": "...",
  "title": "... #Shorts",
  "description": "...",
  "hashtags": ["합기도", "쇼츠"],
  "mood": "energetic"
}}"""

    def _call_gemini_rest(self, prompt: str, frame_bytes: List[bytes], model_name: str) -> str:
        from config.config import Config

        parts: List[Dict[str, Any]] = []
        for raw in frame_bytes:
            parts.append({
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(raw).decode("ascii"),
                }
            })
        parts.append({"text": prompt})

        return Config.call_gemini_rest(
            api_key=self.gemini_api_key,
            model=model_name,
            user_parts=parts,
            temperature=0.6,
            max_output_tokens=2400,
            thinking_level="minimal",
            response_mime_type="application/json",
            timeout=45,
        )

    def _call_gemini(self, prompt: str, frame_bytes: List[bytes]) -> str:
        from config.config import Config

        return self._call_gemini_rest(prompt, frame_bytes, Config.get_gemini_model_for_tier("main"))

    def _call_openai(self, prompt: str, frame_bytes: List[bytes]) -> str:
        from openai import OpenAI
        from config.config import Config

        client = OpenAI(api_key=self.openai_api_key, timeout=45.0)
        user_content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
        for raw in frame_bytes:
            b64 = base64.b64encode(raw).decode("ascii")
            user_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "low"},
            })

        return Config.call_openai_chat_sdk(
            client=client,
            model=Config.get_openai_model("main"),
            messages=[
                {"role": "system", "content": "Always reply with valid JSON only."},
                {"role": "user", "content": user_content},
            ],
            max_tokens=2400,
            temperature=0.6,
            reasoning_effort="low",
            response_format={"type": "json_object"},
            prompt_cache_key="lion_shorts_copy",
        )

    def parse_response_json(
        self,
        raw_text: str,
        scene_count: int,
        memo: str = "",
        dojang_name: str = "",
        theme: str = "action",
    ) -> Dict[str, Any]:
        """Parse and normalize an AI JSON response, raising ValueError if unparseable."""
        cleaned = _strip_json_fences(raw_text)
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("AI response JSON must be an object.")
        return _normalize_copy_payload(
            parsed, scene_count=scene_count, memo=memo, dojang_name=dojang_name, theme=theme
        )

    def generate_copy(
        self,
        media_paths: List[str],
        memo: str = "",
        dojang_name: str = "",
        scene_count: Optional[int] = None,
        use_vision: bool = True,
        theme: str = "action",
        target_duration_sec: int = 25,
        series_name: str = "",
        episode_number: int = 0,
        prev_episodes: Optional[List[str]] = None,
        include_narration: bool = True,
        next_episode_hint: str = "",
    ) -> Dict[str, Any]:
        """Generate Shorts copy, hook, captions & narrations using Gemini/OpenAI with fallback."""
        count = max(1, int(scene_count if scene_count is not None else len(media_paths) or 1))
        frame_bytes = extract_preview_frames(media_paths, max_images=6, max_dim=512) if use_vision else []
        prompt = self._build_prompt(
            count,
            memo,
            dojang_name,
            theme=theme,
            target_duration_sec=target_duration_sec,
            series_name=series_name,
            episode_number=episode_number,
            prev_episodes=prev_episodes,
            include_narration=include_narration,
            next_episode_hint=next_episode_hint,
        )

        from config.config import Config

        def _try_gemini() -> Optional[Dict[str, Any]]:
            if not self.gemini_api_key:
                return None
            print(f"[Step 1] [ShortsCopywriter] Gemini 비전 카피 생성 시도 (이미지 {len(frame_bytes)}장, 테마 {theme}) (상태: 시도)")
            raw = self._call_gemini(prompt, frame_bytes)
            result = self.parse_response_json(
                raw, scene_count=count, memo=memo, dojang_name=dojang_name, theme=theme
            )
            print("[Step 2] [ShortsCopywriter] Gemini 카피 생성 완료 (상태: 성공)")
            return result

        def _try_openai() -> Optional[Dict[str, Any]]:
            if not self.openai_api_key:
                return None
            print(f"[Step 1] [ShortsCopywriter] OpenAI 비전 카피 생성 시도 (이미지 {len(frame_bytes)}장, 테마 {theme}) (상태: 시도)")
            raw = self._call_openai(prompt, frame_bytes)
            result = self.parse_response_json(
                raw, scene_count=count, memo=memo, dojang_name=dojang_name, theme=theme
            )
            print("[Step 2] [ShortsCopywriter] OpenAI 카피 생성 완료 (상태: 성공)")
            return result

        if Config.prefer_gemini():
            if self.gemini_api_key:
                try:
                    res = _try_gemini()
                    if res is not None:
                        return res
                except Exception as gem_err:
                    print(f"[Step 2] [ShortsCopywriter] Gemini 카피 생성 실패, OpenAI 폴백 확인: {gem_err} (상태: 실패)")
            if self.openai_api_key:
                try:
                    res = _try_openai()
                    if res is not None:
                        return res
                except Exception as oai_err:
                    print(f"[Step 2] [ShortsCopywriter] OpenAI 카피 생성 실패, 오프라인 기본값 사용: {oai_err} (상태: 실패)")
        else:
            if self.openai_api_key:
                try:
                    res = _try_openai()
                    if res is not None:
                        return res
                except Exception as oai_err:
                    print(f"[Step 2] [ShortsCopywriter] OpenAI 카피 생성 실패, Gemini 폴백 확인: {oai_err} (상태: 실패)")
            if self.gemini_api_key:
                try:
                    res = _try_gemini()
                    if res is not None:
                        return res
                except Exception as gem_err:
                    print(f"[Step 2] [ShortsCopywriter] Gemini 카피 생성 실패, 오프라인 기본값 사용: {gem_err} (상태: 실패)")

        print("[Step 2] [ShortsCopywriter] 오프라인 기본 자막 생성 사용 (상태: 성공)")
        return _build_fallback_copy(scene_count=count, memo=memo, dojang_name=dojang_name, theme=theme)
