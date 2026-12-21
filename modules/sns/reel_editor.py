# -*- coding: utf-8 -*-
"""Pro-grade Instagram & Facebook Field Reel Auto-Editor (highlight cuts, slow-mo climax, live audio + BGM ducking)."""

from __future__ import annotations

import base64
from datetime import datetime
import io
import json
import math
import os
import re
import secrets
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps
import requests

from modules.sns.blog_to_shorts import enqueue_shorts_draft
from modules.sns.card_renderer import render_reel_finish_snapshot_card
from modules.sns.media_utils import (
    detect_media_type,
    expand_media_inputs,
    find_ffmpeg,
    load_default_outro_config,
    probe_media,
    resolve_korean_font,
    run_subprocess_safe,
)
from modules.sns.models import RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.privacy_blur import blur_image_referee_faces_tight
from modules.sns.sns_copywriter import _resolve_api_keys, _strip_json_fences, get_gemini_model
from utils.path_utils import get_app_data_dir

_RMS_RE = re.compile(r"RMS level dB:\s*([-+]?\d+(?:\.\d+)?|-inf)")

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)

_BANNED_REEL_PHRASES: tuple[str, ...] = (
    "학부모님",
    "학부모",
    "어머님",
    "아버님",
    "부모님",
    "상담 문의",
    "등록 문의",
    "원생 모집",
    "관원 모집",
    "체험 신청",
    "체험 수업",
    "비결입니다",
    "알려드릴게요",
    "확인해 보세요",
    "확인해보세요",
    "지금 바로",
    "구독",
    "좋아요 눌러",
    "1분 루틴",
)

_SPARRING_BANNED_TERMS: tuple[str, ...] = (
    "테이크다운",
    "태클",
    "암바",
    "초크",
    "파운딩",
    "넉다운",
    "K.O.",
    "KO",
)

REEL_PRESET_SPECS: Dict[str, Dict[str, Any]] = {
    "action_match": {
        "label": "🔥 대련·대회·파워 액션",
        "mood": "epic",
        "color_grade": "cinema_punch",
        "clip_dur_range": (2.4, 3.8),
        "enable_slowmo": True,
        "slowmo_factor": 0.62,
        "transition_sec": 0.0,
        "bgm_volume": 0.34,
        "fallback_hooks": ["이 속도, 실전입니다", "매트 위 집중의 순간", "흔들림 없는 한 수"],
        "fallback_captions": ["순간의 거리 조절", "눈빛이 바뀌는 타이밍", "", "끝까지 집중", ""],
        "fallback_endings": [
            "매트 위의 집중 · 라이온",
            "실전이 증명하는 순간 · 라이온",
            "긴장감 속 한 수 · 라이온",
            "흔들림 없는 승부 · 라이온",
            "끝까지 몰아붙인 집중력 · 라이온",
            "땀으로 완성한 한 판 · 라이온",
        ],
        "fallback_title": "매트 위의 집중, 실전 한 수",
        "fallback_feed_caption": "매트 위에 서면 표정부터 달라집니다.\n거리와 타이밍을 읽는 짧은 순간, 오늘도 묵묵히 쌓이는 실전 감각.",
        "fallback_hashtags": ["합기도", "대련", "라이온합기도", "무도", "실전감각", "도장일상"],
    },
    "kids_play": {
        "label": "💛 유치부·초등 활기",
        "mood": "fun",
        "color_grade": "warm_bright",
        "clip_dur_range": (1.8, 2.9),
        "enable_slowmo": False,
        "slowmo_factor": 1.0,
        "transition_sec": 0.12,
        "bgm_volume": 0.36,
        "fallback_hooks": ["오늘 도장 분위기 실화?", "기합 소리부터 남다른 시간"],
        "fallback_captions": ["에너지 가득한 시작", "웃음과 기합이 함께", "", "끝까지 힘차게", ""],
        "fallback_endings": [
            "오늘도 에너지 가득한 도장 · 라이온",
            "웃음과 기합이 가득한 시간 · 라이온",
            "활기차게 뛰노는 오늘 · 라이온",
            "즐거운 땀방울의 기록 · 라이온",
            "에너지가 넘치는 매트 위 · 라이온",
            "함께 웃고 성장하는 하루 · 라이온",
        ],
        "fallback_title": "기합과 웃음이 가득한 오늘 도장",
        "fallback_feed_caption": "매트 위에서 신나게 뛰고 크게 소리 내는 시간.\n오늘도 도장 안이 활기찬 에너지로 가득 찼습니다.",
        "fallback_hashtags": ["합기도", "라이온합기도", "도장일상", "어린이체육", "기합", "운동기록"],
    },
    "growth_warm": {
        "label": "✨ 수련·심사·성장 기록",
        "mood": "warm",
        "color_grade": "clean_film",
        "clip_dur_range": (2.1, 3.1),
        "enable_slowmo": True,
        "slowmo_factor": 0.70,
        "transition_sec": 0.14,
        "bgm_volume": 0.32,
        "fallback_hooks": ["묵묵히 쌓이는 오늘의 땀", "집중할 때 달라지는 눈빛"],
        "fallback_captions": ["차분하게 자세부터", "한 동작씩 정성껏", "", "흔들림 없는 마무리", ""],
        "fallback_endings": [
            "매일 조금씩 단단해지는 시간 · 라이온",
            "땀방울이 쌓이는 도장 · 라이온",
            "기본기가 실력이 되는 순간 · 라이온",
            "묵묵히 쌓아 올린 오늘 · 라이온",
            "흔들림 없는 자세의 기록 · 라이온",
            "어제보다 단단해진 오늘 · 라이온",
        ],
        "fallback_title": "땀방울이 쌓이는 오늘의 수련",
        "fallback_feed_caption": "화려하지 않아도 매일 같은 자리에서 쌓이는 기본기.\n땀 흘린 만큼 조금씩 단단해지는 매트 위의 시간.",
        "fallback_hashtags": ["합기도", "라이온합기도", "수련기록", "기본기", "무도", "도장일상"],
    },
}

REEL_EVENT_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "sparring_competition": {
        "label": "🥊 대회·대련 경기",
        "preset": "action_match",
        "mood": "epic",
        "color_grade": "cinema_punch",
        "clip_dur_range": (2.6, 4.0),
        "enable_slowmo": True,
        "slowmo_factor": 0.62,
        "transition_sec": 0.0,
        "bgm_volume": 0.34,
        "hunt_focus": (
            "합기도 대련 경기 규칙에 맞춰 청·홍 선수가 직접 충돌·득점하는 결정적 순간만 선정: "
            "1) 얼굴·머리 상단 발차기(뒤돌려차기·돌려차기·회축 등 상단 2점 득점, head_kick), "
            "2) 호구 몸통 발차기 유효타(몸통 1점 득점, body_kick), "
            "3) 완벽한 메치기(상대가 매트에 완전히 눕고 공격자가 중심 유지 시에만 throw_score; 둘이 같이 넘어지거나 상대가 굴러 빠져나가면 실패), "
            "4) 청·홍 근접 연속 공방(combo_exchange) 및 전광판 점수 상승·주심 득점 선언·경기 종료 경례(score_finish)"
        ),
        "reject_focus": (
            "두 선수가 매트에 앉아 휴식·대기하는 장면, 헤드기어 정리·심판 회의·물 마시기, "
            "서로 스텝만 밟으며 거리 재기(반복 탐색전), 제자리 통통 뛰기, 관객이 화면 가림"
        ),
        "copy_tone": "긴장감 있고 품격 있는 합기도 실전 대련 하이라이트 톤 (MMA 용어·메치기 과장·홍보 문구 절대 금지)",
        "fallback_hooks": ["이 한 수, 실전입니다", "매트 위 결정적 순간", "빈틈을 파고드는 타격"],
        "fallback_captions": ["순간의 거리 돌파", "결정적 유효타", "", "끝까지 몰아붙이는 집중력", ""],
        "fallback_endings": [
            "매트 위 뜨거운 승부 · 라이온",
            "승패를 넘어선 실전의 기록 · 라이온",
            "긴장감 속 결정적 한 수 · 라이온",
            "끝까지 집중한 오늘의 한 판 · 라이온",
            "실전에서 빛난 순간 · 라이온",
            "흔들림 없는 승부의 기록 · 라이온",
        ],
        "fallback_title": "매트 위의 결정적 한 수, 실전 대련",
        "fallback_feed_caption": "매트 위에 서면 눈빛부터 달라집니다.\n거리와 타이밍을 읽고 들어가는 결정적 순간, 오늘도 실전에서 쌓이는 감각.",
        "fallback_hashtags": ["합기도", "대련", "합기도대회", "라이온합기도", "무도", "실전감각"],
    },
    "demonstration": {
        "label": "💥 시범·격파·공연",
        "preset": "action_match",
        "mood": "epic",
        "color_grade": "cinema_punch",
        "clip_dur_range": (2.2, 3.6),
        "enable_slowmo": True,
        "slowmo_factor": 0.60,
        "transition_sec": 0.0,
        "bgm_volume": 0.36,
        "hunt_focus": (
            "시범·공연의 하이라이트 정점 순간만 선정: "
            "공중·회전 발차기, 고난도 낙법·덤블링, 송판·격파 완파 임팩트 순간, "
            "호신술 제압 클라이맥스, 단체 군무/품새 피크, 관중 박수·환호"
        ),
        "reject_focus": "대기열 이동, 송판 세팅·준비, 마이크 멘트 중 가만히 서 있는 장면, 빈 무대",
        "copy_tone": "임팩트 있고 역동적인 무도 시범·격파 하이라이트 톤",
        "fallback_hooks": ["공기를 가르는 이 순간", "무대를 압도하는 격파", "완벽한 타이밍의 시범"],
        "fallback_captions": ["집중의 순간", "힘이 실리는 임팩트", "", "흔들림 없는 착지", ""],
        "fallback_endings": [
            "무대 위 완벽한 한 수 · 라이온",
            "땀으로 완성한 시범의 순간 · 라이온",
            "공기를 가른 짜릿한 임팩트 · 라이온",
            "관중을 사로잡은 집중력 · 라이온",
            "완벽한 타이밍의 기록 · 라이온",
            "무대 위 빛난 팀워크 · 라이온",
        ],
        "fallback_title": "무대를 압도하는 합기도 시범 하이라이트",
        "fallback_feed_caption": "단 몇 초의 시범을 위해 수없이 반복한 땀방울.\n공중을 가르는 발차기와 완벽한 격파의 순간.",
        "fallback_hashtags": ["합기도", "합기도시범", "격파", "라이온합기도", "무도", "시범단"],
    },
    "promotion_test": {
        "label": "🥋 승급·승단 심사",
        "preset": "growth_warm",
        "mood": "warm",
        "color_grade": "clean_film",
        "clip_dur_range": (2.2, 3.6),
        "enable_slowmo": True,
        "slowmo_factor": 0.68,
        "transition_sec": 0.10,
        "bgm_volume": 0.32,
        "hunt_focus": (
            "심사 핵심 평가 포인트만 선정: "
            "절도 있는 품새·형 완성 동작, 힘찬 발차기와 기합 시연, "
            "낙법·호신술 실기 평가, 격파 성공, 심사위원 앞 정중한 경례·띠 수여"
        ),
        "reject_focus": "줄 서서 차례 기다리기, 호명 대기, 빈 매트 이동, 카메라 흔들림",
        "copy_tone": "진지하고 묵직한 성취감·예의가 느껴지는 심사 기록 톤",
        "fallback_hooks": ["긴장 속에서 증명한 실력", "한 단계 올라서는 순간", "절도 있는 오늘의 심사"],
        "fallback_captions": ["차분하게 호흡부터", "절도 있는 동작", "", "흔들림 없는 마무리", ""],
        "fallback_endings": [
            "긴장 속에서 완성한 오늘의 심사 · 라이온",
            "한 단계 단단해진 시간 · 라이온",
            "절도 있게 증명한 노력 · 라이온",
            "새로운 도약을 향한 기록 · 라이온",
            "땀의 결실이 빛난 순간 · 라이온",
            "자신감으로 마무리한 심사 · 라이온",
        ],
        "fallback_title": "긴장 속에서 증명한 승급 심사 현장",
        "fallback_feed_caption": "그동안 묵묵히 연습해 온 동작을 심사 매트 위에서 증명하는 시간.\n긴장을 이겨내고 한 단계 더 단단해졌습니다.",
        "fallback_hashtags": ["합기도", "승급심사", "라이온합기도", "무도", "수련기록", "성장"],
    },
    "daily_training": {
        "label": "🔥 평소 정규 수련",
        "preset": "growth_warm",
        "mood": "energetic",
        "color_grade": "clean_film",
        "clip_dur_range": (2.2, 3.6),
        "enable_slowmo": True,
        "slowmo_factor": 0.70,
        "transition_sec": 0.10,
        "bgm_volume": 0.34,
        "hunt_focus": (
            "실제 땀과 기술이 살아있는 수련 동작만 선정: "
            "힘찬 미트·샌드백 발차기 타격 임팩트, 낙법·구르기 성공, "
            "파트너 호신술 연습, 지도자 직접 동작 교정 디테일, 몰입하는 눈빛"
        ),
        "reject_focus": "출석 체크, 줄 서서 대기, 물 마시기, 잡담·정리 시간, 빈 매트",
        "copy_tone": "꾸준한 땀방울과 도장의 생생한 에너지가 담긴 담백한 기록 톤",
        "fallback_hooks": ["오늘도 매트 위 집중", "땀방울이 쌓이는 도장", "기본기가 실력이 되는 시간"],
        "fallback_captions": ["힘찬 기합과 함께", "정확한 자세 교정", "", "끝까지 집중", ""],
        "fallback_endings": [
            "매일 조금씩 단단해지는 시간 · 라이온",
            "땀방울이 쌓이는 도장 · 라이온",
            "오늘도 매트 위 깊은 집중 · 라이온",
            "기본기가 실력이 되는 하루 · 라이온",
            "묵묵히 쌓이는 실전 감각 · 라이온",
            "어제보다 성장한 오늘 · 라이온",
        ],
        "fallback_title": "땀방울이 쌓이는 오늘의 정규 수련",
        "fallback_feed_caption": "화려하지 않아도 매일 같은 자리에서 쌓이는 기본기.\n땀 흘린 만큼 조금씩 단단해지는 매트 위의 시간.",
        "fallback_hashtags": ["합기도", "라이온합기도", "수련기록", "기본기", "무도", "도장일상"],
    },
    "camp_event": {
        "label": "🎉 캠프·행사·놀이체육",
        "preset": "kids_play",
        "mood": "fun",
        "color_grade": "warm_bright",
        "clip_dur_range": (2.2, 3.6),
        "enable_slowmo": False,
        "slowmo_factor": 1.0,
        "transition_sec": 0.12,
        "bgm_volume": 0.36,
        "hunt_focus": (
            "현장의 활기와 웃음이 폭발하는 피크 순간만 선정: "
            "게임·미션·장애물 결승 클라이맥스, 활짝 웃는 표정·하이파이브·단체 환호, "
            "단체 활동 에너지 피크, 단체 기념 포즈"
        ),
        "reject_focus": "규칙 설명 듣느라 앉아 있기, 이동·줄 세우기, 흐릿한 카메라 흔들림",
        "copy_tone": "밝고 활기차며 웃음 에너지가 자연스럽게 전달되는 현장 톤",
        "fallback_hooks": ["오늘 도장 분위기 실화?", "에너지 폭발한 현장", "웃음 가득한 특별한 하루"],
        "fallback_captions": ["에너지 가득한 시작", "환호와 웃음이 함께", "", "함께라서 더 즐거운 시간", ""],
        "fallback_endings": [
            "오늘도 에너지 가득한 도장 · 라이온",
            "웃음과 기합이 가득한 하루 · 라이온",
            "함께 뛰며 만든 특별한 추억 · 라이온",
            "환호와 활기가 넘친 현장 · 라이온",
            "즐거운 도전이 이어진 하루 · 라이온",
            "아이들의 웃음이 빛난 시간 · 라이온",
        ],
        "fallback_title": "웃음과 에너지가 가득한 도장 행사 현장",
        "fallback_feed_caption": "매트 위에서 신나게 뛰고 크게 웃으며 함께한 시간.\n오늘도 도장 안이 활기찬 에너지로 가득 찼습니다.",
        "fallback_hashtags": ["합기도", "라이온합기도", "도장행사", "도장일상", "어린이체육", "운동기록"],
    },
}

_SPARRING_MEMO_KEYWORDS = ("대련", "대회", "경기", "겨루기", "스파링", "시합", "선수", "청", "홍", "득점")
_DEMO_MEMO_KEYWORDS = ("시범", "공연", "격파", "송판", "시범단", "발표회")
_PROMOTION_MEMO_KEYWORDS = ("심사", "승급", "승단", "국기원", "품새", "승급심사", "띠")
_CAMP_MEMO_KEYWORDS = ("캠프", "합숙", "체험", "놀이", "레크", "게임", "유치부", "피구", "줄넘기", "행사", "파티")

_ACTION_MEMO_KEYWORDS = ("대련", "대회", "경기", "격파", "발차기", "호신술", "겨루기", "스파링", "시합", "선수", "시범")
_KIDS_MEMO_KEYWORDS = ("유치부", "놀이", "레크", "게임", "줄넘기", "웃음", "피구", "꼬마", "캠프", "합숙", "행사")


def sanitize_reel_copy(text: str, strip_emoji: bool = False, event_category: str = "") -> str:
    """Remove forbidden promotional/parent-targeted/AI-slop phrases (and MMA terms in Hapkido sparring)."""
    out = str(text or "").strip()
    if not out:
        return ""
    for phrase in _BANNED_REEL_PHRASES:
        if phrase in out:
            out = out.replace(phrase, "")
    if str(event_category or "").strip() in ("sparring_competition", "action_match"):
        for term in _SPARRING_BANNED_TERMS:
            if term in out:
                out = out.replace(term, "")
    if strip_emoji:
        out = _EMOJI_RE.sub("", out)
    # Collapse leftover spaces while preserving newlines
    lines = [" ".join(ln.split()).strip(" ,·-|/") for ln in out.splitlines()]
    cleaned = "\n".join(ln for ln in lines if ln)
    return cleaned.strip()


def infer_event_category_from_memo(memo: str) -> str:
    """Heuristically classify a dojo video into one of 5 martial arts event categories from Korean memo."""
    txt = str(memo or "").strip()
    if any(k in txt for k in _SPARRING_MEMO_KEYWORDS):
        return "sparring_competition"
    if any(k in txt for k in _DEMO_MEMO_KEYWORDS):
        return "demonstration"
    if any(k in txt for k in _PROMOTION_MEMO_KEYWORDS):
        return "promotion_test"
    if any(k in txt for k in _CAMP_MEMO_KEYWORDS):
        return "camp_event"
    return "daily_training"


def infer_reel_preset_from_memo(memo: str) -> str:
    """Heuristically choose a field-reel preset from Korean memo keywords."""
    txt = str(memo or "").strip()
    if any(k in txt for k in _ACTION_MEMO_KEYWORDS):
        return "action_match"
    if any(k in txt for k in _KIDS_MEMO_KEYWORDS):
        return "kids_play"
    return "growth_warm"


def _sample_audio_rms_per_sec(video_path: str, max_scan_sec: float = 600.0) -> List[float]:
    """Return true 1-second RMS dB values up to max_scan_sec via fast 8kHz mono s16le PCM decode."""
    try:
        import numpy as np

        ffmpeg = find_ffmpeg()
        sr = 8000
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-t",
            f"{max(1.0, float(max_scan_sec)):.2f}",
            "-i",
            video_path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "s16le",
            "pipe:1",
        ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=False, timeout=25)
        raw = proc.stdout or b""
        if proc.returncode != 0 or len(raw) < sr * 2:
            return []
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        n_secs = len(samples) // sr
        if n_secs <= 0:
            return []
        blocks = samples[: n_secs * sr].reshape(n_secs, sr)
        rms = np.sqrt(np.mean(blocks * blocks, axis=1) + 1e-12)
        db = np.clip(20.0 * np.log10(rms + 1e-9), -90.0, 0.0)
        return [round(float(v), 2) for v in db]
    except Exception:
        return []


def _sample_visual_motion_per_sec(video_path: str, total_dur: float, max_scan_sec: float = 600.0) -> List[float]:
    """Return camera-shake-compensated 1-second center-ROI motion scores via OpenCV."""
    scan_secs = max(1, int(min(total_dur, max_scan_sec)))
    step_sec = 2 if scan_secs > 120 else 1
    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return []
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            prev_gray = None
            sampled: List[Tuple[int, float]] = []
            for sec in range(0, scan_secs, step_sec):
                frame_idx = int(round((sec + 0.5) * fps))
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                if prev_gray is None:
                    sampled.append((sec, 0.0))
                else:
                    diff = cv2.absdiff(gray, prev_gray).astype(np.float32)
                    # Center mat ROI vs outer border ROI to suppress handheld camera pan/shake during breaks
                    center_roi = diff[20:78, 22:138]
                    top_b = diff[:16, :]
                    left_b = diff[:, :18]
                    right_b = diff[:, 142:]
                    center_m = float(np.mean(center_roi))
                    border_m = float(
                        (np.mean(top_b) + np.mean(left_b) + np.mean(right_b)) / 3.0
                    )
                    eff = max(0.0, center_m - 0.65 * max(0.0, border_m - 10.0))
                    if border_m > 34.0:
                        eff *= 0.20
                    sampled.append((sec, eff))
                prev_gray = gray
            if not sampled:
                return []
            if len(sampled) >= 2:
                sampled[0] = (sampled[0][0], sampled[1][1] * 0.75)
            # Expand back to 1-second resolution
            dense = [0.0] * scan_secs
            for idx_s, (s_pos, val) in enumerate(sampled):
                next_pos = sampled[idx_s + 1][0] if idx_s + 1 < len(sampled) else scan_secs
                for k in range(s_pos, min(scan_secs, next_pos)):
                    dense[k] = val
            return dense
        finally:
            cap.release()
    except Exception:
        return []


def _format_mmss(sec: float) -> str:
    tot = max(0, int(round(sec)))
    return f"{tot // 60:02d}:{tot % 60:02d}"


def estimate_athlete_focus_box(
    video_path: str,
    time_sec: float,
    focus_athlete: str = "blue",
) -> Dict[str, float]:
    """Locate competing Blue/Red athletes on the mat via 0-cost OpenCV HSV clustering for smart zoom & score popup."""
    default_out = {
        "focus_x": 0.50,
        "focus_y": 0.55,
        "zoom": 1.48,
        "popup_x": 0.52,
        "popup_y": 0.39,
    }
    if not video_path or not os.path.isfile(video_path):
        return default_out
    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return default_out
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(float(time_sec) * fps))))
            ok, frame = cap.read()
            if not ok or frame is None:
                return default_out
            h, w = int(frame.shape[0]), int(frame.shape[1])
            if w < 120 or h < 120:
                return default_out

            # Mat torso/headgear ROI avoids top bleachers, LED banners, and lower floor edges
            y0, y1 = int(h * 0.44), int(h * 0.76)
            x0, x1 = int(w * 0.18), int(w * 0.82)
            roi = frame[y0:y1, x0:x1]
            hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

            # Build human-sized white dobok mask (explicitly stripping huge white LED walls)
            w_raw = cv2.inRange(hsv, (0, 0, 165), (180, 58, 255))
            num_w, lbl_w, stats_w, _ = cv2.connectedComponentsWithStats(w_raw, connectivity=8)
            dobok_mask = np.zeros_like(w_raw)
            for wi in range(1, num_w):
                wbw = int(stats_w[wi, cv2.CC_STAT_WIDTH])
                wbh = int(stats_w[wi, cv2.CC_STAT_HEIGHT])
                warea = int(stats_w[wi, cv2.CC_STAT_AREA])
                if wbw > int(w * 0.24) or warea < max(40, int((w * h) * 0.00012)):
                    continue
                if wbh < max(12, int(h * 0.025)) or wbh > int(h * 0.45):
                    continue
                dobok_mask[lbl_w == wi] = 255

            # Deep royal blue & pure vivid red protector masks (reject pastel blue mat & orange mat)
            b_strict = cv2.inRange(hsv, (108, 135, 35), (134, 255, 225))
            r_strict = cv2.bitwise_or(
                cv2.inRange(hsv, (0, 155, 75), (6, 255, 255)),
                cv2.inRange(hsv, (170, 155, 75), (180, 255, 255)),
            )

            def _dobok_anchored_fighter(pmask: Any) -> Optional[Tuple[float, float, float]]:
                m = cv2.morphologyEx(pmask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
                m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 17)))
                num_l, _, stats_l, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
                best_pt: Optional[Tuple[float, float, float]] = None
                best_sc = 0.0
                for li in range(1, num_l):
                    lx = int(stats_l[li, cv2.CC_STAT_LEFT])
                    ty = int(stats_l[li, cv2.CC_STAT_TOP])
                    bw = int(stats_l[li, cv2.CC_STAT_WIDTH])
                    bh = int(stats_l[li, cv2.CC_STAT_HEIGHT])
                    if bw > int(w * 0.14) or bh > int(h * 0.28) or (bw / float(max(1, bh))) > 2.0:
                        continue
                    pix = int(np.count_nonzero(pmask[ty : ty + bh, lx : lx + bw]))
                    if pix < max(30, int((w * h) * 0.00002)):
                        continue
                    wy0 = max(0, ty)
                    wy1 = min(dobok_mask.shape[0], ty + int(bh * 2.2))
                    wx0 = max(0, lx - int(bw * 0.5))
                    wx1 = min(dobok_mask.shape[1], lx + int(bw * 1.5))
                    wpix = int(np.count_nonzero(dobok_mask[wy0:wy1, wx0:wx1]))
                    if wpix < max(80, int((w * h) * 0.00005)):
                        continue
                    cx_n = (lx + bw * 0.5 + x0) / float(w)
                    top_n = (ty + y0) / float(h)
                    cy_n = (ty + bh * 0.80 + y0) / float(h)
                    cbias = max(0.35, 1.0 - abs(cx_n - 0.48) * 1.0)
                    sc = (pix + 0.25 * wpix) * cbias
                    if sc > best_sc:
                        best_sc = sc
                        best_pt = (cx_n, top_n, cy_n)
                return best_pt

            b_pt = _dobok_anchored_fighter(b_strict)
            r_pt = _dobok_anchored_fighter(r_strict)

            # Fallback to simple HSV clustering for low-res / synthetic frames without dobok detail
            if not b_pt and not r_pt:
                fb_y0, fb_y1 = int(h * 0.38), int(h * 0.82)
                fb_x0, fb_x1 = int(w * 0.20), int(w * 0.88)
                fb_hsv = cv2.cvtColor(frame[fb_y0:fb_y1, fb_x0:fb_x1], cv2.COLOR_BGR2HSV)
                b_mask = cv2.inRange(fb_hsv, (108, 125, 40), (132, 255, 195))
                r_mask = cv2.bitwise_or(
                    cv2.inRange(fb_hsv, (0, 140, 80), (10, 255, 255)),
                    cv2.inRange(fb_hsv, (170, 140, 80), (180, 255, 255)),
                )

                def _largest_cluster(mask: Any) -> Optional[Tuple[float, float, float]]:
                    num_lbl, _, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
                    best_area = 0
                    best_idx = -1
                    max_blob_w = int((fb_x1 - fb_x0) * 0.55)
                    for li in range(1, num_lbl):
                        if int(stats[li, cv2.CC_STAT_WIDTH]) > max_blob_w:
                            continue
                        area = int(stats[li, cv2.CC_STAT_AREA])
                        if area > best_area:
                            best_area = area
                            best_idx = li
                    if best_idx < 0 or best_area < max(40, int((w * h) * 0.00015)):
                        return None
                    cx = (float(cents[best_idx][0]) + fb_x0) / float(w)
                    top_y = (float(stats[best_idx, cv2.CC_STAT_TOP]) + fb_y0) / float(h)
                    cy = (float(cents[best_idx][1]) + fb_y0) / float(h)
                    return cx, top_y, cy

                b_pt = _largest_cluster(b_mask)
                r_pt = _largest_cluster(r_mask)
                if not b_pt and not r_pt:
                    return default_out

            # Quality-safe adaptive zoom ceiling by source height (1080p up to 2.05x, 720p up to 1.65x)
            if h >= 1000:
                z_close, z_mid, z_wide, z_single = 1.98, 1.82, 1.65, 1.85
            elif h >= 680:
                z_close, z_mid, z_wide, z_single = 1.65, 1.55, 1.42, 1.58
            else:
                z_close, z_mid, z_wide, z_single = 1.62, 1.46, 1.28, 1.50

            if b_pt and r_pt:
                mid_x = max(0.22, min(0.78, (b_pt[0] + r_pt[0]) * 0.5))
                mid_y = max(0.42, min(0.68, (b_pt[2] + r_pt[2]) * 0.5))
                dist_x = abs(b_pt[0] - r_pt[0])
                zoom = z_close if dist_x < 0.16 else (z_mid if dist_x < 0.28 else z_wide)
            else:
                only = b_pt or r_pt
                assert only is not None
                mid_x = max(0.22, min(0.78, only[0]))
                mid_y = max(0.42, min(0.68, only[2]))
                zoom = z_single

            side_norm = str(focus_athlete or "blue").strip().lower()
            target_pt = b_pt if (side_norm != "red" and b_pt) else (r_pt or b_pt)
            pop_x = 0.52
            pop_y = 0.39
            if target_pt is not None:
                # Map target athlete position inside the zoomed foreground crop to 9:16 normalized coords
                crop_h = max(64.0, h / zoom)
                target_ar = 0.92 if zoom >= 2.20 else (1.02 if zoom >= 1.60 else 1.16)
                crop_w = min(float(w), max(64.0, crop_h * target_ar))
                cx0 = max(0.0, min(float(w) - crop_w, mid_x * w - crop_w * 0.5))
                cy0 = max(0.0, min(float(h) - crop_h, mid_y * h - crop_h * 0.5))
                rel_x = (target_pt[0] * w - cx0) / max(1.0, crop_w)
                rel_y = (target_pt[1] * h - cy0) / max(1.0, crop_h)
                fg_max_h = 1920.0 * (0.65 if zoom >= 2.20 else 0.62)
                fg_h = min(fg_max_h, 1080.0 / max(0.3, crop_w / max(1.0, crop_h)))
                fg_y0_norm = (1920.0 - fg_h) * 0.5 / 1920.0 - (40.0 / 1920.0)
                fg_h_norm = fg_h / 1920.0
                head_canvas_y = fg_y0_norm + rel_y * fg_h_norm
                pop_x = max(0.14, min(0.86, round(rel_x, 3)))
                pop_y = max(0.24, min(0.62, round(head_canvas_y - 0.035, 3)))

            return {
                "focus_x": round(mid_x, 3),
                "focus_y": round(mid_y, 3),
                "zoom": round(zoom, 2),
                "popup_x": round(pop_x, 3),
                "popup_y": round(pop_y, 3),
            }
        finally:
            cap.release()
    except Exception:
        return default_out


def _build_timeline_contact_sheets(
    video_path: str,
    total_dur: float,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    max_tiles: int = 48,
) -> Tuple[List[bytes], List[Dict[str, Any]]]:
    """Extract timestamp-labeled contact sheets (24 tiles/sheet) so Gemini Vision sees the entire match."""
    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, max(w_st + 2.0, float(window_end)))
    span = max(1.0, w_en - w_st)
    if span >= 12.0:
        sample_st = w_st + 1.5
        sample_en = max(sample_st + 1.0, w_en - 1.5)
    else:
        sample_st = w_st
        sample_en = w_en

    n_tiles = min(max_tiles, max(8, int(round(span / 7.5))))
    if n_tiles == 1:
        times = [round((sample_st + sample_en) * 0.5, 2)]
    else:
        step = (sample_en - sample_st) / float(n_tiles - 1)
        times = [round(sample_st + i * step, 2) for i in range(n_tiles)]

    tile_w, tile_h = 320, 180
    extracted: List[Tuple[int, float, Image.Image]] = []
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        if cap.isOpened():
            try:
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
                if fps < 1.0 or fps > 240.0:
                    fps = 30.0
                for idx_t, t_sec in enumerate(times, start=1):
                    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(t_sec * fps))))
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        continue
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    pil_im = ImageOps.fit(
                        Image.fromarray(rgb),
                        (tile_w, tile_h),
                        method=Image.Resampling.LANCZOS,
                    )
                    extracted.append((idx_t, t_sec, pil_im))
            finally:
                cap.release()
    except Exception:
        pass

    if not extracted:
        return [], []

    try:
        fpath, fidx = resolve_korean_font(bold=True)
        badge_font = ImageFont.truetype(fpath, size=18, index=fidx)
    except Exception:
        badge_font = ImageFont.load_default()

    cols, rows = 4, 6
    per_sheet = cols * rows
    sheets: List[bytes] = []
    tile_meta: List[Dict[str, Any]] = []

    for s_off in range(0, len(extracted), per_sheet):
        batch = extracted[s_off : s_off + per_sheet]
        used_rows = max(1, (len(batch) + cols - 1) // cols)
        sheet = Image.new("RGB", (cols * tile_w, used_rows * tile_h), (12, 16, 24))
        draw = ImageDraw.Draw(sheet)
        for bi, (tid, t_sec, tile_im) in enumerate(batch):
            r = bi // cols
            c = bi % cols
            x0 = c * tile_w
            y0 = r * tile_h
            sheet.paste(tile_im, (x0, y0))
            tag = f"#{tid:02d} {_format_mmss(t_sec)}"
            tb = draw.textbbox((0, 0), tag, font=badge_font)
            tw = tb[2] - tb[0] + 12
            th = tb[3] - tb[1] + 8
            draw.rectangle([(x0 + 4, y0 + 4), (x0 + 4 + tw, y0 + 4 + th)], fill=(250, 204, 21))
            draw.text((x0 + 10 - tb[0], y0 + 8 - tb[1]), tag, font=badge_font, fill=(15, 23, 42))
            draw.rectangle([(x0, y0), (x0 + tile_w - 1, y0 + tile_h - 1)], outline=(51, 65, 85), width=1)
            tile_meta.append({"tile_id": tid, "time_sec": t_sec})

        buf = io.BytesIO()
        sheet.save(buf, format="JPEG", quality=74, optimize=True)
        sheets.append(buf.getvalue())

    return sheets, tile_meta


def _escape_ffmpeg_drawtext_fontpath(font_path: str) -> str:
    """Escape a font file path safely for FFmpeg drawtext on both macOS and Windows."""
    clean = str(font_path or "").strip().replace("\\", "/")
    if not clean:
        return ""
    clean = clean.replace(":", "\\:").replace("'", "\\'")
    return clean


def _build_analysis_proxy_video(
    video_path: str,
    total_dur: float,
    out_mp4: str,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    has_audio: bool = True,
) -> Tuple[str, float, float]:
    """Encode a lightweight burned-timecode proxy MP4 (<13.8MB) for Gemini Native Video analysis."""
    w_st = max(0.0, float(window_start or 0.0))
    raw_end = total_dur if window_end is None else min(total_dur, float(window_end))
    eff_end = min(raw_end, w_st + 1200.0)
    eff_span = max(0.0, eff_end - w_st)
    if eff_span < 2.0:
        return "", 0.0, 0.0

    if eff_span <= 480.0:
        fps_val, width_val, crf_val = 2.5, 448, 32
    elif eff_span <= 900.0:
        fps_val, width_val, crf_val = 1.5, 426, 33
    else:
        fps_val, width_val, crf_val = 1.0, 360, 35

    try:
        ffmpeg = find_ffmpeg()
    except Exception:
        return "", 0.0, 0.0

    esc_font = ""
    try:
        fpath, _ = resolve_korean_font(bold=True)
        if fpath and os.path.isfile(fpath):
            esc_font = _escape_ffmpeg_drawtext_fontpath(fpath)
    except Exception:
        esc_font = ""

    base_vf = f"fps={fps_val:g},scale={width_val}:-2"
    box_vf = "drawbox=x=4:y=4:w=116:h=34:color=black@0.85:t=fill"
    vf_candidates: List[str] = []
    if esc_font:
        vf_candidates.append(
            f"{base_vf},{box_vf},"
            f"drawtext=fontfile='{esc_font}':text='%{{eif\\:t\\:d}}s':x=12:y=10:fontsize=26:fontcolor=yellow"
        )
    vf_candidates.append(
        f"{base_vf},{box_vf},"
        "drawtext=text='%{eif\\:t\\:d}s':x=12:y=10:fontsize=26:fontcolor=yellow"
    )
    vf_candidates.append(base_vf)

    audio_args = ["-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "24k"] if has_audio else ["-an"]
    seek_args = ["-ss", f"{w_st:.2f}"] if w_st > 0.05 else []
    dur_args = ["-t", f"{eff_span:.2f}"] if (w_st > 0.05 or eff_end < total_dur - 0.25) else []

    encoded_ok = False
    for vf_expr in vf_candidates:
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *seek_args,
            *dur_args,
            "-i",
            video_path,
            "-vf",
            vf_expr,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            str(crf_val),
            "-pix_fmt",
            "yuv420p",
            *audio_args,
            "-movflags",
            "+faststart",
            out_mp4,
        ]
        try:
            proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode == 0 and os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > 1024:
                encoded_ok = True
                break
        except Exception:
            continue

    if not encoded_ok:
        return "", 0.0, 0.0

    # Inline base64 payload safety guard (<13.8 MB raw binary)
    max_raw_bytes = int(13.8 * 1024 * 1024)
    if os.path.getsize(out_mp4) > max_raw_bytes:
        retry_cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *seek_args,
            *dur_args,
            "-i",
            video_path,
            "-vf",
            "fps=1,scale=360:-2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "35",
            "-pix_fmt",
            "yuv420p",
            *audio_args,
            "-movflags",
            "+faststart",
            out_mp4,
        ]
        try:
            proc2 = run_subprocess_safe(retry_cmd, capture_output=True, text=True, timeout=120)
            if proc2.returncode != 0 or not os.path.isfile(out_mp4):
                return "", 0.0, 0.0
        except Exception:
            return "", 0.0, 0.0

    if os.path.getsize(out_mp4) > int(14.5 * 1024 * 1024):
        return "", 0.0, 0.0

    return out_mp4, w_st, eff_span


def direct_reel_video_with_gemini(
    video_path: str,
    memo: str = "",
    preset_override: str = "auto",
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    max_picks: int = 16,
    use_ai: bool = True,
    focus_athlete: str = "",
) -> Optional[Dict[str, Any]]:
    """Use Gemini Native Video (gemini-2.5-flash + MEDIA_RESOLUTION_LOW) to classify event & pick decisive highlights."""
    if not use_ai:
        return None
    api_key, _ = _resolve_api_keys()
    if not api_key:
        return None
    if not video_path or not os.path.isfile(video_path):
        return None

    info = probe_media(video_path)
    total_dur = float(info.get("duration") or 0.0)
    if total_dur < 8.0:
        return None
    has_audio = bool(info.get("has_audio"))

    tmp_dir = tempfile.mkdtemp(prefix="lion_reel_proxy_")
    try:
        proxy_path = os.path.join(tmp_dir, "analysis_proxy.mp4")
        built_path, eff_start, eff_span = _build_analysis_proxy_video(
            video_path=video_path,
            total_dur=total_dur,
            out_mp4=proxy_path,
            window_start=window_start,
            window_end=window_end,
            has_audio=has_audio,
        )
        if not built_path or not os.path.isfile(built_path) or eff_span < 2.0:
            return None

        with open(built_path, "rb") as f:
            b64_video = base64.b64encode(f.read()).decode("ascii")

        max_s_int = max(1, int(math.floor(eff_span)))
        eff_end = eff_start + eff_span
        forced_preset = preset_override if preset_override in REEL_PRESET_SPECS else ""

        cat_guide = "\n".join(
            f"  - {k} ({v['label']}): 선정 기준=[{v['hunt_focus']}] / 제외 기준=[{v['reject_focus']}]"
            for k, v in REEL_EVENT_CATEGORIES.items()
        )
        norm_focus = str(focus_athlete or "").strip().lower()
        focus_block = ""
        if norm_focus == "blue":
            focus_block = (
                "\n[주인공 선수 집중 지시 — 청선수(파란 호구·헤드기어)]\n"
                "- 우리 도장 주인공은 **청선수(파란 보호구)**다. 청선수가 득점(+1점, +2점)하거나 상단 뒤돌려차기·들어찍기·돌려차기·강한 공방으로 상대를 압도/휘청이게 만드는 장면을 최우선으로 선정하라.\n"
                "- 상대 홍선수는 방족술(넘기기 +2점)·상단(+2점) 등 **2점 이상 큰 기술** 반격 1장면만 scorer='red', points=2, needs_replay=false(정상 속도 + 점수 팝업만 표시, 슬로우/되돌리기 금지)로 포함할 수 있다.\n"
                "- **+1점 몸통 득점은 주인공 청선수에게만 부여하라. 상대 홍선수의 +1점 몸통 타격은 절대 포함하거나 점수를 주지 마라.**\n"
                "- 각 하이라이트에 scorer('blue'/'red'/'none'), points(0/1/2), impact_sec(발·기술이 실제 적중하는 정확한 시점 초), needs_replay(주인공 청선수의 상단 빠른 발차기·뒤돌려차기·들어찍기 등 확대 슬로우+느린 역재생+재타격 추천 여부 true/false)를 함께 기록하라.\n"
            )
        elif norm_focus == "red":
            focus_block = (
                "\n[주인공 선수 집중 지시 — 홍선수(빨간 호구·헤드기어)]\n"
                "- 우리 도장 주인공은 **홍선수(빨간 보호구)**다. 홍선수가 득점(+1점, +2점)하거나 상단 발차기·방족술·강한 공방으로 활약하는 장면을 최우선으로 선정하라.\n"
                "- 상대 청선수는 방족술(넘기기 +2점)·상단(+2점) 등 **2점 이상 큰 기술** 반격 1장면만 scorer='blue', points=2, needs_replay=false(정상 속도 + 점수 팝업만 표시, 슬로우/되돌리기 금지)로 포함할 수 있다.\n"
                "- **+1점 몸통 득점은 주인공 홍선수에게만 부여하라. 상대 청선수의 +1점 몸통 타격은 절대 포함하거나 점수를 주지 마라.**\n"
                "- 각 하이라이트에 scorer('blue'/'red'/'none'), points(0/1/2), impact_sec(발·기술이 실제 적중하는 정확한 시점 초), needs_replay(주인공 홍선수의 확대 슬로우·리플레이 추천 여부 true/false)를 함께 기록하라.\n"
            )
        prompt = (
            f"너는 대한민국 합기도·무도 전문 하이라이트 릴스 감독이다.\n"
            f"이 {max_s_int}초 길이의 영상을 처음부터 끝까지 영상과 소리를 함께 주의 깊게 시청하고 JSON으로 답하라.\n"
            f"참고 메모: {memo.strip() or '(없음 — 화면과 현장음을 보고 직접 판단)'}\n"
            f"지정 프리셋: {forced_preset or 'auto'}\n"
            f"{focus_block}\n"
            "[필수 시간 규칙]\n"
            f"- 화면 왼쪽 상단 노란색 초 시계(0s ~ {max_s_int}s)를 정확히 읽어 start_sec, end_sec를 적어라.\n"
            f"- 절대로 {max_s_int}보다 큰 숫자를 출력하지 마라 (예: 6분 13초는 373초이지 613초가 아니다).\n\n"
            "[1단계: 상황별 영상 분류 (event_category)]\n"
            f"{cat_guide}\n\n"
            "[2단계: 결정적 하이라이트 선정 (highlights, 최대 %d개)]\n"
            "- 영상 초반·중반·후반에 골고루 분포되도록 서로 겹치지 않는 결정적 순간만 시간순으로 골라라.\n"
            "- 두 선수가 매트에 앉아 쉬거나, 서서 대기·대화하거나, 헤드기어를 고쳐 쓰는 구간, 반복 스텝 탐색전은 절대 넣지 마라.\n"
            "- 특히 합기도 대회·대련(sparring_competition) 규칙을 엄격히 지켜라:\n"
            "  * 전광판 점수뿐 아니라 **실제 타격·접촉 장면(영상 판독 기준)**을 최우선으로 판별하라. 상단 들어찍기·뒤돌려차기처럼 헤드기어에 닿은 명백한 2점 타격이나 몸통 연속 2연타(1점+1점)는 심판이 놓쳐 전광판에 반영되지 않았더라도 반드시 핵심 하이라이트로 선정하라.\n"
            "  * 호구 몸통 타격(1점, body_kick), 얼굴·머리 상단 발차기(뒤돌려차기·들어찍기·돌려차기 등 2점, head_kick), 방족술 넘기기(2점, throw), 청·홍 근접 공방(combo_exchange), 경기 종료 경례·악수(score_finish)를 정확히 구분하라.\n"
            "  * 메치기 시도 중 둘이 같이 넘어지거나 상대가 구르기로 빠져나간 장면은 '메치기 실패'이므로 절대 '메치기 한판/성공'이라 쓰지 마라.\n"
            "  * '테이크다운', '태클', '암바', '초크', 'KO' 같은 MMA 용어는 합기도 대련에서 절대 사용 금지.\n"
            "  * 기술명이 100%% 확실하지 않으면 절대 기술명을 지어내지 말고, '치열한 근접 공방', '선취점의 순간', '흐름을 바꾼 반격' 같은 중립적 현장 자막을 써라.\n"
            "- impact_score: 1~10 정수 (10=상단 2점 발차기·결정적 득점·격파 완파, 8=몸통 1점 유효타·치열한 근접 공방, "
            "6=깔끔한 공격/방어, 5 이하 장면은 애초에 넣지 마라).\n"
            "- caption_hint_ko: 해당 컷의 실제 장면에 맞는 0~14자 한국어 자막 힌트 (이모지·'학부모'·홍보 멘트·MMA 용어 절대 금지).\n"
            "- reason_ko: 화면에서 실제로 일어난 구체적 동작 설명 (예: '홍 선수가 뒤돌려차기로 청 선수 상단 적중 후 주심 득점 선언').\n\n"
            "[3단계: 클라이맥스 & 마무리 스냅샷]\n"
            "- climax_index: highlights 중 슬로우모션 1순위로 가장 극적인 인덱스 (0-based).\n"
            "- finish_sec: 영상 후반부에서 경기 종료 인사/악수/승자 선언/단체 포즈 등 마무리 스냅샷으로 가장 선명하고 품격 있는 시점(초).\n"
            "- scene_summary: 영상 전체 내용을 담은 담백한 한국어 1문장 ('학부모'/홍보체 금지)."
            % max(6, int(max_picks))
        )

        response_schema = {
            "type": "OBJECT",
            "properties": {
                "event_category": {
                    "type": "STRING",
                    "enum": list(REEL_EVENT_CATEGORIES.keys()),
                },
                "highlights": {
                    "type": "ARRAY",
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "start_sec": {"type": "NUMBER"},
                            "end_sec": {"type": "NUMBER"},
                            "action_tag": {"type": "STRING"},
                            "reason_ko": {"type": "STRING"},
                            "impact_score": {"type": "INTEGER"},
                            "caption_hint_ko": {"type": "STRING"},
                            "scorer": {"type": "STRING"},
                            "points": {"type": "INTEGER"},
                            "impact_sec": {"type": "NUMBER"},
                            "needs_replay": {"type": "BOOLEAN"},
                        },
                        "required": [
                            "start_sec",
                            "end_sec",
                            "action_tag",
                            "reason_ko",
                            "impact_score",
                            "caption_hint_ko",
                        ],
                    },
                },
                "climax_index": {"type": "INTEGER"},
                "finish_sec": {"type": "NUMBER"},
                "scene_summary": {"type": "STRING"},
            },
            "required": [
                "event_category",
                "highlights",
                "climax_index",
                "finish_sec",
                "scene_summary",
            ],
        }

        from modules.sns.sns_copywriter import get_ai_model

        primary_vid_model = get_ai_model("video")
        fallback_vid_model = get_ai_model("high_fallback")
        model_chain = [primary_vid_model]
        if fallback_vid_model and fallback_vid_model != primary_vid_model:
            model_chain.append(fallback_vid_model)

        parsed: Optional[Dict[str, Any]] = None
        used_model = ""
        for model_name in model_chain:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            try:
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": api_key},
                    json={
                        "contents": [
                            {
                                "role": "user",
                                "parts": [
                                    {"inline_data": {"mime_type": "video/mp4", "data": b64_video}},
                                    {"text": prompt},
                                ],
                            }
                        ],
                        "generationConfig": {
                            "temperature": 0.1,
                            "mediaResolution": "MEDIA_RESOLUTION_LOW",
                            "responseMimeType": "application/json",
                            "responseSchema": response_schema,
                            "thinkingConfig": {"thinkingLevel": "low"},
                        },
                    },
                    timeout=120,
                )
                if not resp.ok:
                    print(f"[Step 2] [ReelEditor] 네이티브 비디오 감독 {model_name} HTTP {resp.status_code}")
                    continue
                cands = resp.json().get("candidates") or []
                if not cands:
                    continue
                txt_parts = (cands[0].get("content") or {}).get("parts") or []
                non_thought = [
                    str(p.get("text") or "")
                    for p in txt_parts
                    if isinstance(p, dict) and not p.get("thought") and p.get("text")
                ]
                all_txt = [str(p.get("text") or "") for p in txt_parts if isinstance(p, dict) and p.get("text")]
                raw_json = "\n".join(non_thought or all_txt).strip()
                cand_parsed = json.loads(_strip_json_fences(raw_json))
                if isinstance(cand_parsed, dict) and isinstance(cand_parsed.get("highlights"), list):
                    parsed = cand_parsed
                    used_model = model_name
                    break
            except Exception as ex:
                print(f"[Step 2] [ReelEditor] 네이티브 비디오 감독 {model_name} 오류: {ex}")
                continue

        if not parsed:
            return None

        raw_cat = str(parsed.get("event_category") or "").strip()
        event_cat = raw_cat if raw_cat in REEL_EVENT_CATEGORIES else infer_event_category_from_memo(memo)
        cat_spec = REEL_EVENT_CATEGORIES[event_cat]
        final_preset = forced_preset or str(cat_spec["preset"])

        raw_hl = parsed.get("highlights") or []
        climax_raw_idx = -1
        try:
            climax_raw_idx = int(parsed.get("climax_index", -1))
        except (TypeError, ValueError):
            climax_raw_idx = -1

        cleaned: List[Dict[str, Any]] = []
        for orig_i, h in enumerate(raw_hl):
            if not isinstance(h, dict):
                continue
            try:
                rel_st = float(h.get("start_sec"))
                rel_en = float(h.get("end_sec"))
            except (TypeError, ValueError):
                continue
            # Strictly reject hallucinated out-of-range timestamps (e.g. 638s on a 419s video)
            if rel_st < -0.5 or rel_st >= eff_span - 0.8:
                continue
            abs_st = max(eff_start, eff_start + max(0.0, rel_st))
            abs_en = eff_start + max(rel_st + 1.6, rel_en)
            abs_en = min(eff_end, max(abs_st + 1.6, abs_en))
            try:
                imp = max(1, min(10, int(h.get("impact_score") or 7)))
            except (TypeError, ValueError):
                imp = 7
            try:
                pts_val = max(0, min(3, int(h.get("points") or 0)))
            except (TypeError, ValueError):
                pts_val = 0
            scorer_val = str(h.get("scorer") or "").strip().lower()
            if scorer_val not in ("blue", "red", "none"):
                scorer_val = ""
            impact_abs: Optional[float] = None
            raw_imp = h.get("impact_sec")
            if raw_imp is not None and raw_imp != "":
                try:
                    rel_imp = float(raw_imp)
                    cand_imp = eff_start + max(0.0, rel_imp)
                    if abs_st <= cand_imp <= abs_en:
                        impact_abs = round(cand_imp, 2)
                except (TypeError, ValueError):
                    impact_abs = None
            cleaned.append({
                "start_sec": round(abs_st, 2),
                "end_sec": round(abs_en, 2),
                "action_tag": str(h.get("action_tag") or "action").strip()[:32],
                "reason_ko": sanitize_reel_copy(str(h.get("reason_ko") or ""), strip_emoji=True, event_category=event_cat)[:120],
                "impact_score": imp,
                "caption_hint_ko": sanitize_reel_copy(str(h.get("caption_hint_ko") or ""), strip_emoji=True, event_category=event_cat)[:16],
                "is_climax": (orig_i == climax_raw_idx),
                "scorer": scorer_val,
                "points": pts_val,
                "impact_sec": impact_abs,
                "needs_replay": bool(h.get("needs_replay", False)),
            })

        if not cleaned:
            return None

        # Deduplicate overlapping highlights (< 2.0s apart), keeping the higher impact_score
        cleaned.sort(key=lambda x: (-x["impact_score"], x["start_sec"]))
        deduped: List[Dict[str, Any]] = []
        for item in cleaned:
            if any(abs(item["start_sec"] - kept["start_sec"]) < 2.0 for kept in deduped):
                continue
            deduped.append(item)
        deduped.sort(key=lambda x: x["start_sec"])

        climax_item = next((x for x in deduped if x.get("is_climax")), None)
        if climax_item is None:
            climax_item = max(deduped, key=lambda x: x["impact_score"])
            climax_item["is_climax"] = True
        climax_time = float(climax_item["start_sec"])

        finish_time: Optional[float] = None
        try:
            raw_fin = float(parsed.get("finish_sec"))
            if 0.0 <= raw_fin <= eff_span:
                finish_time = round(eff_start + raw_fin, 2)
        except (TypeError, ValueError):
            finish_time = None

        summary = sanitize_reel_copy(str(parsed.get("scene_summary") or ""), strip_emoji=True, event_category=event_cat)
        print(
            f"[Step 2] [ReelEditor] 네이티브 비디오 감독({used_model}) 완료: {os.path.basename(video_path)} -> "
            f"상황={cat_spec['label']}, 결정적 하이라이트 {len(deduped)}개 선정 "
            f"(클라이맥스 {_format_mmss(climax_time)}, 프리셋 {final_preset}) (상태: 성공)"
        )
        return {
            "event_category": event_cat,
            "preset": final_preset,
            "highlights": deduped,
            "action_times": [float(x["start_sec"]) for x in deduped],
            "climax_time": climax_time,
            "finish_time": finish_time,
            "scene_summary": summary,
            "video_duration": total_dur,
            "director_mode": "native_video",
        }
    except Exception as ex:
        print(f"[Step 2] [ReelEditor] 네이티브 비디오 감독 폴백: {ex}")
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _build_cuts_from_directed_highlights(
    video_path: str,
    highlights: Sequence[Dict[str, Any]],
    total_dur: float,
    max_segments: int,
    clip_dur_range: Tuple[float, float] = (1.8, 3.0),
    window_start: float = 0.0,
    window_end: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Convert Gemini-directed highlights into exact pre-rolled cuts without blind +/-3s audio drifting."""
    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, float(window_end))
    min_d, max_d = float(clip_dur_range[0]), max(float(clip_dur_range[1]), 3.2)

    valid = [
        dict(h) for h in (highlights or [])
        if isinstance(h, dict) and w_st - 1.0 <= float(h.get("start_sec", -1.0)) <= w_en - 0.6
    ]
    if not valid:
        return []

    # Drop weak filler (<6) whenever enough high-impact (>=7) highlights exist
    strong = [h for h in valid if int(h.get("impact_score") or 7) >= 7]
    pool = strong if len(strong) >= max(2, min(len(valid), max_segments)) else valid

    # Select top max_segments prioritizing impact_score and climax flag, then restore chronological order
    if len(pool) > max_segments:
        pool = sorted(
            pool,
            key=lambda h: (1 if h.get("is_climax") else 0, int(h.get("impact_score") or 7), -float(h["start_sec"])),
            reverse=True,
        )[:max_segments]
    pool.sort(key=lambda h: float(h["start_sec"]))

    cuts: List[Dict[str, Any]] = []
    for h in pool:
        raw_st = float(h["start_sec"])
        raw_en = float(h.get("end_sec") or (raw_st + 2.4))
        seg_dur = round(max(min_d, min(max_d, (raw_en - raw_st) + 0.55)), 2)
        max_start = max(w_st, w_en - seg_dur)
        # Crisp 0.35s pre-roll so the launch/wind-up before kick/throw impact is clearly visible
        cut_start = round(max(w_st, min(max_start, raw_st - 0.35)), 2)
        if any(abs(cut_start - c["start_sec"]) < 1.0 for c in cuts):
            continue
        imp = max(1, min(10, int(h.get("impact_score") or 7)))
        is_climax = bool(h.get("is_climax"))
        cuts.append({
            "media_path": video_path,
            "media_type": "video",
            "start_sec": cut_start,
            "duration": seg_dur,
            "score": round(imp / 10.0 + (0.25 if is_climax else 0.0), 4),
            "impact_score": imp,
            "video_duration": total_dur,
            "speed_factor": 1.0,
            "is_climax": is_climax,
            "action_tag": str(h.get("action_tag") or ""),
            "reason_ko": str(h.get("reason_ko") or ""),
            "caption_hint_ko": str(h.get("caption_hint_ko") or ""),
            "scorer": str(h.get("scorer") or ""),
            "points": int(h.get("points") or 0),
            "impact_sec": h.get("impact_sec"),
            "needs_replay": bool(h.get("needs_replay", False)),
        })

    cuts.sort(key=lambda c: c["start_sec"])
    return cuts


def select_action_timestamps_with_vision(
    video_path: str,
    memo: str = "",
    preset_override: str = "auto",
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    max_picks: int = 16,
    use_ai: bool = True,
) -> Optional[Dict[str, Any]]:
    """Use Gemini Vision on timestamped contact sheets to pick REAL action moments and reject resting/idle frames."""
    if not use_ai:
        return None
    api_key, openai_key = _resolve_api_keys()
    if not api_key and not openai_key:
        return None

    info = probe_media(video_path)
    total_dur = float(info.get("duration") or 0.0)
    if total_dur < 10.0:
        return None

    sheets, tile_meta = _build_timeline_contact_sheets(
        video_path, total_dur, window_start=window_start, window_end=window_end, max_tiles=48
    )
    if not sheets or not tile_meta:
        return None

    id_to_sec = {int(t["tile_id"]): float(t["time_sec"]) for t in tile_meta}
    tile_step = (
        abs(tile_meta[1]["time_sec"] - tile_meta[0]["time_sec"])
        if len(tile_meta) >= 2
        else 5.0
    )
    forced_preset = preset_override if preset_override in REEL_PRESET_SPECS else ""

    prompt = (
        f"You are an expert Korean martial arts / Hapkido highlight video director reviewing a {len(tile_meta)}-tile "
        f"timeline contact sheet of a raw dojo/tournament video (total {int(round(total_dur))}s).\n"
        f"Context memo: {memo.strip() or '(none — judge purely from the video tiles)'}\n"
        f"Forced preset: {forced_preset or 'auto'}\n\n"
        "Inspect EVERY yellow-numbered tile (#01..#%02d) carefully:\n"
        "1. STRICTLY REJECT (NEVER include in action_tile_ids):\n"
        "   - Break / resting time between rounds, sitting/kneeling idle, drinking water, wiping sweat\n"
        "   - Waiting before match starts, standing around doing nothing, referee long talking\n"
        "   - Empty mat, blurry ceiling/floor/camera swing, spectators blocking camera\n"
        "2. STRICTLY PICK ONLY REAL ACTIVE ACTION TILES in action_tile_ids (up to %d tiles, ranked most exciting FIRST):\n"
        "   - Active sparring / fighting on the mat (fighters engaging, kicking, punching, throwing, grappling, dodging, scoring)\n"
        "   - Active martial arts training (kicking pads, falling/rolling, board breaking, crisp drills)\n"
        "3. climax_tile_id: single most dynamic, dramatic action peak tile ID (ideal for slow-motion highlight).\n"
        "4. finish_tile_id: single cleanest, sharpest dignified wrap-up / bow / handshake / standing pose tile ID "
        "in the LATTER HALF of the video (ideal for a Training Finish Snapshot ending card).\n"
        "5. preset: 'action_match' (sparring/tournament/breaking/intense kicking), 'kids_play' (young kids playful energy), "
        "or 'growth_warm' (steady basic training/belt test).\n"
        "6. scene_summary: 1 concise Korean sentence describing the actual video content (NO '학부모' or ad tone)."
        % (len(tile_meta), max(6, int(max_picks)))
    )

    response_schema = {
        "type": "OBJECT",
        "properties": {
            "preset": {"type": "STRING", "enum": ["action_match", "kids_play", "growth_warm"]},
            "action_tile_ids": {"type": "ARRAY", "items": {"type": "INTEGER"}},
            "climax_tile_id": {"type": "INTEGER"},
            "finish_tile_id": {"type": "INTEGER"},
            "scene_summary": {"type": "STRING"},
        },
        "required": ["preset", "action_tile_ids", "climax_tile_id", "finish_tile_id", "scene_summary"],
    }

    parts: List[Dict[str, Any]] = []
    for raw_sheet in sheets:
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(raw_sheet).decode("ascii"),
            }
        })
    parts.append({"text": prompt})

    try:
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        raw_json = ""
        if openai_key:
            try:
                content_parts: List[Dict[str, Any]] = [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(s).decode('ascii')}", "detail": "low"}}
                    for s in sheets
                ]
                content_parts.append({"type": "text", "text": prompt})
                raw_json = Config.call_openai_chat_rest(
                    api_key=openai_key,
                    model=get_ai_model("main"),
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Return ONLY a valid JSON object with exact keys: "
                                "preset ('action_match'|'kids_play'|'growth_warm'), "
                                "action_tile_ids (list of int tile IDs), "
                                "climax_tile_id (int), finish_tile_id (int), scene_summary (Korean string)."
                            ),
                        },
                        {"role": "user", "content": content_parts},
                    ],
                    max_tokens=1000,
                    temperature=0.1,
                    reasoning_effort="low",
                    response_format={"type": "json_object"},
                    prompt_cache_key="lion_reel_director",
                    timeout=45,
                )
            except Exception as oai_err:
                print(f"[Step 2] [ReelEditor] OpenAI 비전 타임라인 감독 실패(Gemini 폴백): {oai_err}")

        if not raw_json and api_key:
            raw_json = Config.call_gemini_rest(
                api_key=api_key,
                model=get_gemini_model(),
                user_parts=parts,
                temperature=0.1,
                max_output_tokens=2048,
                thinking_level="minimal",
                response_mime_type="application/json",
                response_schema=response_schema,
                timeout=45,
            )
        if not raw_json:
            return None
        parsed = json.loads(_strip_json_fences(raw_json))
        if not isinstance(parsed, dict):
            return None

        action_times: List[float] = []
        seen_ids: set[int] = set()
        for raw_id in (parsed.get("action_tile_ids") or []):
            try:
                tid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if tid in id_to_sec and tid not in seen_ids:
                seen_ids.add(tid)
                action_times.append(id_to_sec[tid])

        if not action_times:
            return None

        try:
            climax_tid = int(parsed.get("climax_tile_id") or 0)
        except (TypeError, ValueError):
            climax_tid = 0
        climax_time = id_to_sec.get(climax_tid, action_times[0])

        try:
            finish_tid = int(parsed.get("finish_tile_id") or 0)
        except (TypeError, ValueError):
            finish_tid = 0
        finish_time = id_to_sec.get(finish_tid)

        det_preset = str(parsed.get("preset") or "").strip()
        final_preset = forced_preset or (det_preset if det_preset in REEL_PRESET_SPECS else infer_reel_preset_from_memo(memo))
        summary = sanitize_reel_copy(str(parsed.get("scene_summary") or ""), strip_emoji=True, event_category=final_preset)

        print(
            f"[Step 2] [ReelEditor] AI 비전 타임라인 감독 완료: {os.path.basename(video_path)} -> "
            f"실제 액션 {len(action_times)}구간 선정 (클라이맥스 {_format_mmss(climax_time)}, 프리셋 {final_preset}) (상태: 성공)"
        )
        return {
            "preset": final_preset,
            "action_times": action_times,
            "climax_time": climax_time,
            "finish_time": finish_time,
            "scene_summary": summary,
            "tile_step_sec": tile_step,
            "video_duration": total_dur,
        }
    except Exception as ex:
        print(f"[Step 2] [ReelEditor] 비전 타임라인 감독 폴백: {ex}")
        return None


def _snap_action_times_to_cuts(
    video_path: str,
    action_times: Sequence[float],
    total_dur: float,
    audio_rms: Sequence[float],
    max_segments: int,
    seg_dur: float,
    climax_time: Optional[float] = None,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Turn Vision-verified action timestamps into non-overlapping cuts snapped to local audio peaks."""
    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, float(window_end))
    max_start = max(w_st, w_en - seg_dur)
    min_gap = seg_dur + 0.85

    picked: List[Dict[str, Any]] = []
    for rank_idx, raw_t in enumerate(action_times):
        if len(picked) >= max(1, int(max_segments)):
            break
        if raw_t < w_st - 1.5 or raw_t > w_en + 1.5:
            continue
        # Snap within [raw_t - 3.0, raw_t + 3.0] onto loudest local audio peak (kiai / kick hit / cheer)
        best_st = max(w_st, min(max_start, float(raw_t) - seg_dur * 0.35))
        if audio_rms:
            lo_s = max(int(w_st), int(raw_t - 3.0))
            hi_s = min(len(audio_rms) - 1, int(min(max_start, raw_t + 3.0)))
            if hi_s >= lo_s:
                peak_s = max(range(lo_s, hi_s + 1), key=lambda s: audio_rms[s])
                best_st = max(w_st, min(max_start, float(peak_s) - 0.35))

        if any(abs(best_st - p["start_sec"]) < min_gap for p in picked):
            continue
        is_climax = climax_time is not None and abs(float(raw_t) - float(climax_time)) <= 4.0
        score = round(1.0 - (rank_idx * 0.04) + (0.25 if is_climax else 0.0), 4)
        picked.append({
            "media_path": video_path,
            "media_type": "video",
            "start_sec": round(best_st, 2),
            "duration": seg_dur,
            "score": score,
            "video_duration": total_dur,
            "speed_factor": 1.0,
            "is_climax": is_climax,
        })

    picked.sort(key=lambda c: c["start_sec"])
    return picked


def _normalize_series(vals: Sequence[float]) -> List[float]:
    if not vals:
        return []
    lo = min(vals)
    hi = max(vals)
    span = hi - lo
    if span <= 1e-6:
        return [0.5 for _ in vals]
    return [(float(v) - lo) / span for v in vals]


def determine_reel_part_count(total_video_sec: float, max_parts: int = 3) -> int:
    """Decide how many 15-20s Reel episodes to split a video drop into (1, 2, or 3 parts)."""
    sec = max(0.0, float(total_video_sec or 0.0))
    cap = max(1, min(3, int(max_parts or 3)))
    if sec < 38.0:
        return 1
    if sec < 85.0:
        return min(2, cap)
    return min(3, cap)


def extract_sharp_finish_snapshot(
    video_path: str,
    out_jpg_path: str,
    window_start_sec: Optional[float] = None,
    window_end_sec: Optional[float] = None,
) -> str:
    """Extract the sharpest finishing-moment frame from the last 22% of a video window (Laplacian variance)."""
    info = probe_media(video_path)
    total_dur = float(info.get("duration") or 0.0)
    w_start = max(0.0, float(window_start_sec or 0.0))
    w_end = total_dur if window_end_sec is None else min(total_dur, max(w_start + 0.8, float(window_end_sec)))
    span = max(0.5, w_end - w_start)

    # Sample 6 frames in the final 22% (avoiding last 0.35s camera drop)
    tail_end = max(w_start + 0.2, w_end - min(0.35, span * 0.08))
    tail_start = max(w_start, tail_end - max(1.2, span * 0.22))
    sample_times = [
        round(tail_start + (tail_end - tail_start) * (i / 5.0), 2)
        for i in range(6)
    ]

    os.makedirs(os.path.dirname(os.path.abspath(out_jpg_path)), exist_ok=True)
    best_bgr = None
    best_sharpness = -1.0
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        if cap.isOpened():
            try:
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
                if fps < 1.0 or fps > 240.0:
                    fps = 30.0
                for t_sec in sample_times:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(t_sec * fps))))
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        continue
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
                    if sharp > best_sharpness:
                        best_sharpness = sharp
                        best_bgr = frame
                if best_bgr is not None:
                    rgb = cv2.cvtColor(best_bgr, cv2.COLOR_BGR2RGB)
                    Image.fromarray(rgb).save(out_jpg_path, format="JPEG", quality=94)
                    if os.path.isfile(out_jpg_path) and os.path.getsize(out_jpg_path) > 1024:
                        return out_jpg_path
            finally:
                cap.release()
    except Exception:
        pass

    # FFmpeg fallback if OpenCV cannot decode codec
    try:
        ffmpeg = find_ffmpeg()
        pick_t = sample_times[len(sample_times) // 2]
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{pick_t:.2f}",
            "-i",
            video_path,
            "-frames:v",
            "1",
            "-q:v",
            "2",
            out_jpg_path,
        ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=12)
        if proc.returncode == 0 and os.path.isfile(out_jpg_path) and os.path.getsize(out_jpg_path) > 512:
            return out_jpg_path
    except Exception:
        pass
    return ""


def _norm_reel_ending_key(text: str) -> str:
    return re.sub(r"[^가-힣0-9a-zA-Z]+", "", str(text or "").strip().lower())


def _load_recent_reel_endings(limit: int = 8) -> List[str]:
    """Load recent field/drive reel ending_cta lines from draft queue to avoid repeating the same line."""
    out: List[str] = []
    seen: set[str] = set()
    try:
        from modules.sns.blog_to_shorts import load_draft_queue

        items = load_draft_queue()
    except Exception:
        return out
    for entry in items:
        if not isinstance(entry, dict):
            continue
        src = str(entry.get("source_type") or "").strip().lower()
        sb = entry.get("storyboard")
        if not isinstance(sb, dict):
            continue
        if src not in ("field_reel", "drive_reel") and str(sb.get("theme") or "") != "reel":
            continue
        txt = str(sb.get("ending_cta") or "").strip()
        nk = _norm_reel_ending_key(txt)
        if txt and nk and nk not in seen:
            seen.add(nk)
            out.append(txt)
            if len(out) >= limit:
                break
    return out


def _pick_varied_reel_ending(
    spec: Optional[Dict[str, Any]] = None,
    memo: str = "",
    recent_endings: Sequence[str] = (),
    candidate: str = "",
    event_category: str = "",
) -> str:
    """Choose a fresh, non-repeating reel closing line from candidate or category pool."""
    recent_keys = {_norm_reel_ending_key(r) for r in (recent_endings or []) if r}
    clean_cand = sanitize_reel_copy(candidate, strip_emoji=True, event_category=event_category)
    if clean_cand and _norm_reel_ending_key(clean_cand) not in recent_keys:
        return clean_cand[:24]

    pool: List[str] = []
    if isinstance(spec, dict):
        pool.extend(
            sanitize_reel_copy(x, strip_emoji=True, event_category=event_category)
            for x in (spec.get("fallback_endings") or [])
            if str(x or "").strip()
        )
    if not pool:
        pool = [
            "매트 위 뜨거운 승부 · 라이온",
            "끝까지 집중한 오늘의 한 판 · 라이온",
            "실전에서 빛난 순간 · 라이온",
            "땀방울이 쌓이는 도장 · 라이온",
            "매일 조금씩 단단해지는 시간 · 라이온",
            "흔들림 없는 집중의 기록 · 라이온",
        ]
    seed = sum(ord(ch) for ch in f"{memo}:{event_category}:{len(recent_endings)}")
    for offset in range(len(pool)):
        pick = pool[(seed + offset) % len(pool)]
        if pick and _norm_reel_ending_key(pick) not in recent_keys:
            return pick[:24]
    return pool[seed % len(pool)][:24]


def _build_finish_snapshot_scene(
    source_video_path: str,
    closing_text: str,
    part_num: int = 0,
    total_parts: int = 0,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    order: int = 0,
    blur_referee_faces: bool = False,
    crop_zoom: float = 1.0,
    crop_focus_x: float = 0.5,
    crop_focus_y: float = 0.5,
) -> Optional[SceneItem]:
    """Create a persistent Training Finish Snapshot ending card SceneItem for a Field Reel."""
    if not source_video_path or not os.path.isfile(source_video_path):
        return None
    cards_dir = os.path.join(get_app_data_dir(), "sns_visual_cards")
    os.makedirs(cards_dir, exist_ok=True)
    ts = int(time.time())
    tok = secrets.token_hex(3)
    raw_frame_jpg = os.path.join(cards_dir, f"reel_raw_{ts}_{tok}.jpg")
    blurred_frame_jpg = os.path.join(cards_dir, f"reel_refblur_{ts}_{tok}.jpg")
    zoomed_frame_jpg = os.path.join(cards_dir, f"reel_zoom_{ts}_{tok}.jpg")
    card_jpg = os.path.join(cards_dir, f"reel_snap_{ts}_{tok}.jpg")
    try:
        extracted = extract_sharp_finish_snapshot(
            source_video_path,
            raw_frame_jpg,
            window_start_sec=window_start,
            window_end_sec=window_end,
        )
        if not extracted or not os.path.isfile(extracted):
            return None

        snap_src = extracted
        if blur_referee_faces:
            try:
                blur_image_referee_faces_tight(extracted, blurred_frame_jpg)
                if os.path.isfile(blurred_frame_jpg) and os.path.getsize(blurred_frame_jpg) > 1024:
                    snap_src = blurred_frame_jpg
            except Exception as snap_blur_err:
                print(f"[Step 2] [ReelEditor] 스냅샷 심판 얼굴 블러 건너뜀: {snap_blur_err}")

        z_val = max(1.0, min(4.5, float(crop_zoom or 1.0)))
        if z_val > 1.02:
            try:
                with Image.open(snap_src) as raw_z:
                    zim = ImageOps.exif_transpose(raw_z).convert("RGB")
                zw, zh = zim.size
                if zw >= 120 and zh >= 120:
                    fx = max(0.05, min(0.95, float(crop_focus_x or 0.5)))
                    fy = max(0.05, min(0.95, float(crop_focus_y or 0.5)))
                    ch = max(64, int(round(zh / z_val)))
                    cw = max(64, min(zw, int(round(ch * 1.05))))
                    cx0 = max(0, min(zw - cw, int(round(fx * zw - cw * 0.5))))
                    cy0 = max(0, min(zh - ch, int(round(fy * zh - ch * 0.5))))
                    zim.crop((cx0, cy0, cx0 + cw, cy0 + ch)).save(zoomed_frame_jpg, format="JPEG", quality=94)
                    snap_src = zoomed_frame_jpg
            except Exception as z_err:
                print(f"[Step 2] [ReelEditor] 스냅샷 줌 크롭 건너뜀: {z_err}")

        if total_parts > 1 and 0 < part_num < total_parts:
            eff_closing = f"{part_num + 1}부에서 계속 · 라이온"
            part_lbl = f"{part_num}/{total_parts}부"
        elif total_parts > 1 and part_num == total_parts:
            eff_closing = sanitize_reel_copy(closing_text, strip_emoji=True) or _pick_varied_reel_ending(
                recent_endings=_load_recent_reel_endings()
            )
            part_lbl = f"{part_num}/{total_parts}부 · FIN"
        else:
            eff_closing = sanitize_reel_copy(closing_text, strip_emoji=True) or _pick_varied_reel_ending(
                recent_endings=_load_recent_reel_endings()
            )
            part_lbl = "LION HAPKIDO"

        card_im = render_reel_finish_snapshot_card(
            image_path=snap_src,
            closing_text=eff_closing,
            date_label=datetime.now().strftime("%Y.%m.%d"),
            part_label=part_lbl,
        )
        card_im.save(card_jpg, format="JPEG", quality=93)
    finally:
        for tmp_p in (raw_frame_jpg, blurred_frame_jpg, zoomed_frame_jpg):
            try:
                if os.path.isfile(tmp_p):
                    os.remove(tmp_p)
            except OSError:
                pass

    if not os.path.isfile(card_jpg):
        return None
    return SceneItem(
        media_path=card_jpg,
        media_type="image",
        duration=2.2,
        start_sec=0.0,
        caption="",
        narration="",
        motion="zoom_out",
        keep_original_audio=False,
        order=order,
        caption_mode="snapshot",
    )


def analyze_video_highlight_segments(
    video_path: str,
    max_segments: int = 4,
    min_seg_dur: float = 1.6,
    max_seg_dur: float = 2.8,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Analyze audio energy + visual motion to extract non-overlapping highlight segments within an optional window."""
    info = probe_media(video_path)
    total_dur = float(info.get("duration") or 0.0)
    has_audio = bool(info.get("has_audio"))
    seg_dur = round(max(min_seg_dur, min(max_seg_dur, (min_seg_dur + max_seg_dur) * 0.5)), 2)

    if total_dur <= 0.1:
        return [{"start_sec": 0.0, "duration": seg_dur, "score": 0.5, "video_duration": total_dur}]

    w_start = max(0.0, min(total_dur - 0.5, float(window_start or 0.0)))
    w_end = total_dur if window_end is None else min(total_dur, max(w_start + 1.0, float(window_end)))
    win_dur = max(0.5, w_end - w_start)

    if win_dur <= max_seg_dur + 0.6:
        return [{
            "start_sec": round(w_start, 2),
            "duration": round(max(1.2, min(max_seg_dur, win_dur)), 2),
            "score": 0.85,
            "video_duration": total_dur,
        }]

    scan_cap = min(total_dur, max(60.0, w_end + 1.0))
    audio_rms = _sample_audio_rms_per_sec(video_path, max_scan_sec=scan_cap) if has_audio else []
    motion_vals = _sample_visual_motion_per_sec(video_path, total_dur, max_scan_sec=scan_cap)

    n_secs = max(len(audio_rms), len(motion_vals), max(1, int(scan_cap)))
    a_norm = _normalize_series(audio_rms) if audio_rms else []
    m_norm = _normalize_series(motion_vals) if motion_vals else []

    per_sec_scores: List[float] = []
    for s in range(n_secs):
        a_v = a_norm[s] if s < len(a_norm) else 0.5
        m_v = m_norm[s] if s < len(m_norm) else 0.5
        if a_norm and m_norm:
            sc = 0.55 * m_v + 0.45 * a_v
        elif m_norm:
            sc = m_v
        elif a_norm:
            sc = a_v
        else:
            sc = 0.5
        # Penalize camera-lift intro and camera-drop outro on longer videos
        if total_dur >= 6.0 and (s == 0 or s >= n_secs - 1):
            sc *= 0.72
        per_sec_scores.append(sc)

    win_secs = max(1, int(round(seg_dur)))
    max_start = max(w_start, w_end - seg_dur)
    start_idx = max(0, int(w_start))
    end_bound = min(n_secs, max(start_idx + 1, int(w_end)))
    candidates: List[Dict[str, Any]] = []
    for s in range(start_idx, end_bound):
        st = min(max_start, max(w_start, float(s)))
        if st > max_start + 0.05:
            break
        end_idx = min(end_bound, s + win_secs)
        win_slice = per_sec_scores[s:end_idx] or [0.5]
        peak_score = 0.6 * max(win_slice) + 0.4 * (sum(win_slice) / float(len(win_slice)))
        candidates.append({
            "start_sec": round(st, 2),
            "duration": seg_dur,
            "score": round(peak_score, 4),
            "video_duration": total_dur,
        })

    candidates.sort(key=lambda c: c["score"], reverse=True)
    picked: List[Dict[str, Any]] = []
    min_gap = seg_dur + 0.45
    for cand in candidates:
        if len(picked) >= max(1, int(max_segments)):
            break
        if all(abs(cand["start_sec"] - p["start_sec"]) >= min_gap for p in picked):
            picked.append(cand)

    if not picked:
        picked.append({
            "start_sec": round(min(max_start, w_start + win_dur * 0.2), 2),
            "duration": seg_dur,
            "score": 0.5,
            "video_duration": total_dur,
        })

    picked.sort(key=lambda c: c["start_sec"])
    return picked


def select_reel_cut_plan(
    media_paths: Sequence[str],
    target_duration_sec: float = 24.0,
    preset: str = "action_match",
    window_start: float = 0.0,
    window_end: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Assemble a rhythmic 20-26s multi-cut plan with cold-open hook and optional climax slow-mo."""
    resolved = expand_media_inputs(list(media_paths or []))
    if not resolved:
        raise ValueError("현장 릴스로 만들 영상 또는 사진 파일이 없습니다.")

    eff_preset = preset if preset in REEL_PRESET_SPECS else "action_match"
    spec = REEL_PRESET_SPECS[eff_preset]
    min_d, max_d = spec["clip_dur_range"]
    target = max(14.0, min(32.0, float(target_duration_sec or 24.0)))

    videos: List[str] = []
    images: List[str] = []
    for p in resolved:
        try:
            mt = detect_media_type(p)
        except ValueError:
            continue
        if mt == "video":
            videos.append(p)
        else:
            images.append(p)

    cuts: List[Dict[str, Any]] = []
    if len(videos) == 1:
        desired_cuts = max(4, min(6, int(round(target / ((min_d + max_d) * 0.5)))))
        segs = analyze_video_highlight_segments(
            videos[0],
            max_segments=desired_cuts,
            min_seg_dur=min_d,
            max_seg_dur=max_d,
            window_start=window_start,
            window_end=window_end,
        )
        for seg in segs:
            cuts.append({
                "media_path": videos[0],
                "media_type": "video",
                "start_sec": seg["start_sec"],
                "duration": seg["duration"],
                "score": seg["score"],
                "video_duration": seg.get("video_duration", 0.0),
                "speed_factor": 1.0,
            })
    elif len(videos) > 1:
        use_vids = videos[:6]
        per_vid_max = 2 if len(use_vids) <= 3 else 1
        for vp in use_vids:
            segs = analyze_video_highlight_segments(
                vp, max_segments=per_vid_max, min_seg_dur=min_d, max_seg_dur=max_d
            )
            for seg in segs:
                cuts.append({
                    "media_path": vp,
                    "media_type": "video",
                    "start_sec": seg["start_sec"],
                    "duration": seg["duration"],
                    "score": seg["score"],
                    "video_duration": seg.get("video_duration", 0.0),
                    "speed_factor": 1.0,
                })
        if len(cuts) > 7:
            top_indices = sorted(
                range(len(cuts)), key=lambda i: cuts[i]["score"], reverse=True
            )[:7]
            cuts = [cuts[i] for i in sorted(top_indices)]

    # Include photos only when no videos or total video footage is too short (<8s)
    video_total = sum(float(c["duration"]) for c in cuts)
    if (not videos or video_total < 8.0) and images:
        needed = max(1, min(len(images), int(round(max(4.0, target - video_total) / 2.2))))
        for img_p in images[:needed]:
            cuts.append({
                "media_path": img_p,
                "media_type": "image",
                "start_sec": 0.0,
                "duration": 2.2,
                "score": 0.4,
                "video_duration": 0.0,
                "speed_factor": 1.0,
            })

    if not cuts:
        raise ValueError("지원되는 영상/사진을 찾지 못했습니다.")

    # Cold-open hook: move 2nd highest scoring cut (or #1 if only 2-3 cuts) to index 0
    if len(cuts) >= 4:
        ranked = sorted(range(len(cuts)), key=lambda i: cuts[i]["score"], reverse=True)
        hook_idx = ranked[1] if len(ranked) >= 2 else ranked[0]
        if hook_idx != 0:
            hook_cut = cuts.pop(hook_idx)
            cuts.insert(0, hook_cut)

    # Scale durations proportionally to fit target duration cleanly
    raw_sum = sum(float(c["duration"]) for c in cuts)
    if raw_sum > 0.1 and (raw_sum < target - 2.0 or raw_sum > target + 2.5):
        scale = target / raw_sum
        for c in cuts:
            new_d = round(max(2.0, min(4.6, float(c["duration"]) * scale)), 2)
            vid_d = float(c.get("video_duration") or 0.0)
            if c["media_type"] == "video" and vid_d > 0.5:
                avail = max(1.2, vid_d - float(c["start_sec"]))
                new_d = round(min(new_d, avail), 2)
            c["duration"] = max(1.2, new_d)

    # Assign climax slow-mo on the single strongest non-opening video cut when preset enables slow-mo
    if spec.get("enable_slowmo") and len(cuts) >= 2:
        slow_factor = float(spec.get("slowmo_factor") or 0.62)
        video_candidates = [
            i for i in range(1, len(cuts))
            if cuts[i]["media_type"] == "video"
        ]
        if video_candidates:
            best_i = max(video_candidates, key=lambda i: cuts[i]["score"])
            c = cuts[best_i]
            vid_d = float(c.get("video_duration") or 0.0)
            needed_src = float(c["duration"]) * slow_factor + 0.25
            if vid_d <= 0.0 or (vid_d - float(c["start_sec"])) >= needed_src:
                c["speed_factor"] = slow_factor

    return cuts


def _extract_cut_preview_jpegs(cut_plan: Sequence[Dict[str, Any]], max_images: int = 6, max_dim: int = 512) -> List[bytes]:
    """Extract lightweight JPEG midpoint frames for Gemini Vision scene direction."""
    frames: List[bytes] = []
    ffmpeg = ""
    try:
        ffmpeg = find_ffmpeg()
    except Exception:
        pass

    for cut in list(cut_plan)[:max_images]:
        path = str(cut.get("media_path") or "")
        if not path or not os.path.isfile(path):
            continue
        try:
            if cut.get("media_type") == "image":
                with Image.open(path) as im:
                    rgb = ImageOps.exif_transpose(im).convert("RGB")
                    rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=72, optimize=True)
                    frames.append(buf.getvalue())
            elif ffmpeg:
                mid_sec = float(cut.get("start_sec") or 0.0) + float(cut.get("duration") or 2.0) * 0.45
                cmd = [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{max(0.0, mid_sec):.2f}",
                    "-i",
                    path,
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale='min({max_dim},iw)':-2",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "-q:v",
                    "5",
                    "pipe:1",
                ]
                proc = run_subprocess_safe(cmd, capture_output=True, text=False, timeout=8)
                if proc.returncode == 0 and proc.stdout:
                    frames.append(proc.stdout)
        except Exception:
            continue
    return frames


def _fallback_reel_copy(
    cut_count: int,
    preset: str,
    memo: str = "",
    event_category: str = "",
) -> Dict[str, Any]:
    cat_spec = REEL_EVENT_CATEGORIES.get(event_category) if event_category in REEL_EVENT_CATEGORIES else None
    spec = cat_spec or REEL_PRESET_SPECS.get(preset) or REEL_PRESET_SPECS["growth_warm"]
    clean_memo = sanitize_reel_copy(memo, strip_emoji=True)
    hook = spec["fallback_hooks"][0]
    if clean_memo and 3 <= len(clean_memo) <= 16:
        hook = clean_memo
    raw_caps = list(spec["fallback_captions"])
    scene_caps = [raw_caps[i % len(raw_caps)] for i in range(max(1, cut_count))]
    if len(scene_caps) >= 3:
        scene_caps[0] = ""  # Let hook shine on cut 0
    recent_endings = _load_recent_reel_endings(limit=8)
    return {
        "preset": preset,
        "hook_text": sanitize_reel_copy(hook, strip_emoji=True),
        "scene_captions": [sanitize_reel_copy(c, strip_emoji=True) for c in scene_caps],
        "ending_text": _pick_varied_reel_ending(
            spec=spec,
            memo=clean_memo,
            recent_endings=recent_endings,
            event_category=event_category,
        ),
        "title": sanitize_reel_copy(clean_memo or spec["fallback_title"], strip_emoji=True),
        "caption": sanitize_reel_copy(spec["fallback_feed_caption"], strip_emoji=False),
        "hashtags": [t for t in spec["fallback_hashtags"] if "학부모" not in t],
    }


def _analyze_reel_copy_with_vision(
    cut_plan: Sequence[Dict[str, Any]],
    memo: str = "",
    preset_override: str = "auto",
    use_ai: bool = True,
    use_vision: bool = True,
    event_category: str = "",
    focus_athlete: str = "",
) -> Dict[str, Any]:
    """Use Gemini Vision as a minimalist Reels PD to pick preset and write authentic non-ad Korean copy."""
    forced_preset = preset_override if preset_override in REEL_PRESET_SPECS else ""
    eff_cat = event_category if event_category in REEL_EVENT_CATEGORIES else infer_event_category_from_memo(memo)
    cat_spec = REEL_EVENT_CATEGORIES[eff_cat]
    fallback_preset = forced_preset or (str(cat_spec["preset"]) if event_category in REEL_EVENT_CATEGORIES else infer_reel_preset_from_memo(memo))
    fallback = _fallback_reel_copy(len(cut_plan), fallback_preset, memo=memo, event_category=event_category)

    if not use_ai:
        return fallback
    api_key, openai_key = _resolve_api_keys()
    if not api_key and not openai_key:
        return fallback

    frames = _extract_cut_preview_jpegs(cut_plan, max_images=6, max_dim=512) if use_vision else []
    n_cuts = len(cut_plan)
    cut_detail_lines: List[str] = []
    for ci, cut in enumerate(cut_plan):
        tag = str(cut.get("action_tag") or "").strip()
        reason = str(cut.get("reason_ko") or "").strip()
        hint = str(cut.get("caption_hint_ko") or "").strip()
        if tag or reason or hint:
            cut_detail_lines.append(
                f"  - 컷 {ci + 1}: [{tag or 'action'}] {reason or ''} (자막힌트: {hint or '없음'})"
            )
    cut_details_block = (
        "\n[컷별 실제 감지된 핵심 동작 (이 실제 동작에 맞춰 자막·본문 작성)]\n" + "\n".join(cut_detail_lines) + "\n"
        if cut_detail_lines
        else ""
    )
    cat_context = (
        f"감지된 현장 성격: {cat_spec['label']} ({eff_cat})\n"
        f"연출 톤: {cat_spec['copy_tone']}\n"
        if event_category in REEL_EVENT_CATEGORIES
        else ""
    )
    focus_norm = str(focus_athlete or "").strip().lower()
    focus_line = (
        "주인공 선수 포커스: 청선수(파란 보호구) 활약을 중심으로 박진감 있게 자막·본문 작성\n"
        if focus_norm == "blue"
        else (
            "주인공 선수 포커스: 홍선수(빨간 보호구) 활약을 중심으로 박진감 있게 자막·본문 작성\n"
            if focus_norm == "red"
            else ""
        )
    )
    recent_endings = _load_recent_reel_endings(limit=8)
    recent_endings_note = (
        f" 최근 사용한 아래 문구들은 절대 재사용하지 마라: {', '.join(repr(x) for x in recent_endings[:5])}."
        if recent_endings
        else ""
    )
    prompt = (
        "너는 인스타그램/페이스북에서 자연스럽게 반응이 터지는 대한민국 무도·합기도 도장 릴스 전문 PD다.\n"
        f"총 {n_cuts}개 컷으로 편집된 26~29초 현장 릴스의 연출과 카피를 JSON으로 작성해라.\n"
        f"참고 메모: {memo.strip() or '(없음 — 화면을 보고 직접 판단)'}\n"
        f"{cat_context}"
        f"{focus_line}"
        f"지정 프리셋: {forced_preset or 'auto (화면을 보고 직접 분류)'}\n"
        f"{cut_details_block}\n"
        "[필수 규칙]\n"
        "1. preset 분류:\n"
        "   - action_match: 대련, 시합, 대회, 격파, 시범, 강한 발차기, 실전 호신술 등 긴장감·파워 중심\n"
        "   - kids_play: 유치부/저학년 활기찬 놀이, 캠프, 행사, 웃음, 밝은 체육 활동 중심\n"
        "   - growth_warm: 기본기 수련, 승급심사, 집중하는 표정, 땀과 성장 기록 중심\n"
        "2. 절대 금지 (홍보·AI 정보체·MMA 오판 용어 원천 차단):\n"
        "   - '학부모', '어머님', '아버님', '부모님', '상담 문의', '등록', '원생 모집', '체험 수업' 절대 쓰지 마라.\n"
        "   - '비결입니다', '알려드릴게요', '확인해 보세요', '1분 루틴', '구독' 같은 AI/유튜브 말투 절대 금지.\n"
        "   - 합기도 대련에서 '테이크다운', '태클', '암바', '초크', 'KO' 같은 MMA 용어 절대 금지.\n"
        "   - 메치기 시도 실패(둘이 같이 넘어지거나 상대가 굴러 탈출)를 '메치기 한판/성공'으로 과장하지 마라.\n"
        "   - 기술명이 100% 확실하지 않으면 절대 기술명을 지어내지 말고, '치열한 근접 공방', '선취점의 순간', '흐름을 바꾼 반격' 같은 중립 현장 표현을 써라.\n"
        "   - 화면 자막(hook_text, scene_captions, ending_text)에는 이모지(🔥🦁 등) 넣지 마라.\n"
        "3. 자막 스타일:\n"
        "   - hook_text: 첫 2초 시선 고정 1줄 (8~16자, 담백하고 임팩트 있게 — 실제 장면 반영)\n"
        "   - scene_captions: 정확히 컷 수와 같은 길이 배열. 각 0~14자. 확실한 득점/기술(예: 뒤돌려차기 상단 2점, 몸통 발차기 적중) 또는 현장 긴장감을 살리고, 액션이 돋보여야 할 1~2컷은 빈 문자열 \"\"로 비워 화면이 숨 쉬게 해라.\n"
        f"   - ending_text: 마지막 1.5초 시그니처 1줄 (10~18자). 이번 영상의 실제 경기·수련 분위기를 담아 매번 새롭게 작성해라(똑같은 문구 반복 금지, 유치한 표현 금지).{recent_endings_note}\n"
        "   - title: 릴스 제목 1줄 (#Shorts 붙이지 마라)\n"
        "   - caption: 인스타/페북 피드 본문 2~3줄 (지도자가 현장의 에너지와 결정적 순간을 담백하게 기록하는 톤)\n"
        "   - hashtags: 6~8개 한국어 태그 (# 제외, '학부모'·'테이크다운' 포함 금지)"
    )

    response_schema = {
        "type": "OBJECT",
        "properties": {
            "preset": {"type": "STRING", "enum": ["action_match", "kids_play", "growth_warm"]},
            "hook_text": {"type": "STRING"},
            "scene_captions": {"type": "ARRAY", "items": {"type": "STRING"}},
            "ending_text": {"type": "STRING"},
            "title": {"type": "STRING"},
            "caption": {"type": "STRING"},
            "hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["preset", "hook_text", "scene_captions", "ending_text", "title", "caption", "hashtags"],
    }

    parts: List[Dict[str, Any]] = []
    for raw_jpg in frames:
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(raw_jpg).decode("ascii"),
            }
        })
    parts.append({"text": prompt})

    try:
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        raw_json = ""
        if openai_key:
            try:
                content_parts: List[Dict[str, Any]] = [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(f).decode('ascii')}", "detail": "low"}}
                    for f in frames
                ]
                content_parts.append({"type": "text", "text": prompt})
                raw_json = Config.call_openai_chat_rest(
                    api_key=openai_key,
                    model=get_ai_model("main"),
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Return ONLY a valid JSON object with exact keys: "
                                "preset ('action_match'|'kids_play'|'growth_warm'), "
                                "hook_text (string), scene_captions (list of strings), "
                                "ending_text (string), title (string), caption (string), hashtags (list of strings)."
                            ),
                        },
                        {"role": "user", "content": content_parts},
                    ],
                    max_tokens=1200,
                    temperature=0.45,
                    reasoning_effort="low",
                    response_format={"type": "json_object"},
                    prompt_cache_key="lion_reel_copy",
                    timeout=35,
                )
            except Exception as oai_err:
                print(f"[Step 2] [ReelEditor] OpenAI 릴스 카피 실패(Gemini 폴백): {oai_err}")

        if not raw_json and api_key:
            raw_json = Config.call_gemini_rest(
                api_key=api_key,
                model=get_gemini_model(),
                user_parts=parts,
                temperature=0.45,
                max_output_tokens=2048,
                thinking_level="minimal",
                response_mime_type="application/json",
                response_schema=response_schema,
                timeout=35,
            )
        if not raw_json:
            return fallback
        parsed = json.loads(_strip_json_fences(raw_json))
        if not isinstance(parsed, dict):
            return fallback

        det_preset = str(parsed.get("preset") or "").strip()
        final_preset = forced_preset or (det_preset if det_preset in REEL_PRESET_SPECS else fallback_preset)
        fb_for_preset = _fallback_reel_copy(n_cuts, final_preset, memo=memo, event_category=event_category)
        san_cat = "sparring_competition" if (eff_cat == "sparring_competition" or final_preset == "action_match") else ""

        hook = sanitize_reel_copy(str(parsed.get("hook_text") or ""), strip_emoji=True, event_category=san_cat) or fb_for_preset["hook_text"]
        spec_for_pick = REEL_EVENT_CATEGORIES.get(eff_cat) or REEL_PRESET_SPECS.get(final_preset)
        ending = _pick_varied_reel_ending(
            spec=spec_for_pick,
            memo=memo,
            recent_endings=recent_endings,
            candidate=str(parsed.get("ending_text") or ""),
            event_category=san_cat,
        )
        title = sanitize_reel_copy(str(parsed.get("title") or "").replace("#Shorts", ""), strip_emoji=True, event_category=san_cat) or fb_for_preset["title"]
        feed_cap = sanitize_reel_copy(str(parsed.get("caption") or ""), strip_emoji=False, event_category=san_cat) or fb_for_preset["caption"]

        raw_caps = parsed.get("scene_captions")
        caps: List[str] = []
        if isinstance(raw_caps, list):
            for i in range(n_cuts):
                val = str(raw_caps[i]) if i < len(raw_caps) else ""
                caps.append(sanitize_reel_copy(val, strip_emoji=True, event_category=san_cat)[:18])
        else:
            caps = list(fb_for_preset["scene_captions"])

        raw_tags = parsed.get("hashtags") if isinstance(parsed.get("hashtags"), list) else []
        clean_tags: List[str] = []
        for t in raw_tags:
            ct = sanitize_reel_copy(str(t).lstrip("#").replace(" ", ""), strip_emoji=True, event_category=san_cat)
            if ct and ct not in clean_tags:
                clean_tags.append(ct)
        if len(clean_tags) < 4:
            for t in fb_for_preset["hashtags"]:
                if t not in clean_tags:
                    clean_tags.append(t)

        return {
            "preset": final_preset,
            "hook_text": hook[:22],
            "scene_captions": caps,
            "ending_text": ending[:24],
            "title": title[:48],
            "caption": feed_cap,
            "hashtags": clean_tags[:8],
        }
    except Exception as ex:
        print(f"[Step 2] [ReelEditor] Gemini Vision 연출 폴백 사용: {ex}")
        return fallback


def build_field_reel_storyboard(
    media_paths: Sequence[str],
    memo: str = "",
    preset: str = "auto",
    target_duration_sec: float = 28.0,
    bgm_path: str = "auto",
    use_ai: bool = True,
    use_vision: bool = True,
    include_finish_snapshot: bool = True,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    series_name: str = "",
    episode_number: int = 0,
    total_episodes: int = 0,
    preselected_cuts: Optional[List[Dict[str, Any]]] = None,
    finish_time_hint: Optional[float] = None,
    event_category: str = "",
    focus_athlete: str = "",
    show_score_popups: bool = True,
    default_zoom_override: float = 0.0,
    title_override: str = "",
) -> ShortsStoryboard:
    """Build a pro-grade Instagram/Facebook Field Reel storyboard with Native Video Director & finish snapshot."""
    detected_category = event_category if event_category in REEL_EVENT_CATEGORIES else ""
    initial_preset = (
        preset
        if preset in REEL_PRESET_SPECS
        else (
            str(REEL_EVENT_CATEGORIES[detected_category]["preset"])
            if detected_category
            else infer_reel_preset_from_memo(memo)
        )
    )
    # Reserve ~2.4s for the Training Finish Snapshot ending card so total stays ~27-29.5s (<30s)
    video_budget_sec = max(16.0, float(target_duration_sec or 28.0) - (2.4 if include_finish_snapshot else 0.0))

    resolved_finish_hint = finish_time_hint
    eff_memo = memo
    if preselected_cuts:
        cut_plan = [dict(c) for c in preselected_cuts]
    else:
        # Try Native Video Director FIRST (watches video+audio continuously), then contact-sheet Vision, then offline
        vision_cuts: Optional[List[Dict[str, Any]]] = None
        resolved_all = expand_media_inputs(list(media_paths or []))
        vid_only = [p for p in resolved_all if os.path.isfile(p) and detect_media_type(p) == "video"]
        if use_ai and use_vision and len(vid_only) == 1:
            v_p = vid_only[0]
            v_info = probe_media(v_p)
            v_dur = float(v_info.get("duration") or 0.0)
            if v_dur >= 8.0:
                nv_dir = direct_reel_video_with_gemini(
                    v_p,
                    memo=memo,
                    preset_override=preset,
                    window_start=window_start,
                    window_end=window_end,
                    max_picks=10,
                    use_ai=use_ai,
                    focus_athlete=focus_athlete,
                )
                if nv_dir and nv_dir.get("highlights"):
                    if nv_dir.get("event_category") in REEL_EVENT_CATEGORIES:
                        detected_category = str(nv_dir["event_category"])
                    if preset == "auto" and nv_dir.get("preset") in REEL_PRESET_SPECS:
                        initial_preset = str(nv_dir["preset"])
                    if nv_dir.get("scene_summary") and not eff_memo:
                        eff_memo = str(nv_dir["scene_summary"])
                    if resolved_finish_hint is None and nv_dir.get("finish_time") is not None:
                        resolved_finish_hint = float(nv_dir["finish_time"])
                    cat_s0 = REEL_EVENT_CATEGORIES.get(detected_category) or REEL_PRESET_SPECS[initial_preset]
                    min_d0, max_d0 = cat_s0["clip_dur_range"]
                    seg_d0 = round((min_d0 + max_d0) * 0.5, 2)
                    desired_n = max(4, min(6, int(round(video_budget_sec / seg_d0))))
                    vision_cuts = _build_cuts_from_directed_highlights(
                        video_path=v_p,
                        highlights=nv_dir["highlights"],
                        total_dur=v_dur,
                        max_segments=desired_n,
                        clip_dur_range=(min_d0, max_d0),
                        window_start=window_start,
                        window_end=window_end,
                    )
                    if vision_cuts:
                        raw_s = sum(float(c["duration"]) for c in vision_cuts)
                        if raw_s > 0.1:
                            sc_f = video_budget_sec / raw_s
                            for c in vision_cuts:
                                new_d = round(max(2.2, min(4.8, float(c["duration"]) * sc_f)), 2)
                                vd = float(c.get("video_duration") or 0.0)
                                if vd > 0.5:
                                    new_d = round(min(new_d, max(1.4, vd - float(c["start_sec"]))), 2)
                                c["duration"] = max(1.4, new_d)
                        if cat_s0.get("enable_slowmo") and len(vision_cuts) >= 2:
                            norm_f0 = str(focus_athlete or "").strip().lower()
                            slow_cands = [
                                i for i in range(1, len(vision_cuts))
                                if not (
                                    norm_f0 in ("blue", "red")
                                    and str(vision_cuts[i].get("scorer") or "").strip().lower() in ("blue", "red")
                                    and str(vision_cuts[i].get("scorer") or "").strip().lower() != norm_f0
                                )
                            ]
                            if slow_cands:
                                best_ci = max(slow_cands, key=lambda i: vision_cuts[i]["score"])
                                vision_cuts[best_ci]["speed_factor"] = float(cat_s0.get("slowmo_factor") or 0.62)

            if not vision_cuts and v_dur >= 14.0:
                v_dir = select_action_timestamps_with_vision(
                    v_p,
                    memo=memo,
                    preset_override=preset,
                    window_start=window_start,
                    window_end=window_end,
                    max_picks=10,
                    use_ai=use_ai,
                )
                if v_dir and v_dir.get("action_times"):
                    if preset == "auto" and v_dir.get("preset") in REEL_PRESET_SPECS:
                        initial_preset = v_dir["preset"]
                    if v_dir.get("scene_summary") and not eff_memo:
                        eff_memo = v_dir["scene_summary"]
                    if resolved_finish_hint is None and v_dir.get("finish_time") is not None:
                        resolved_finish_hint = float(v_dir["finish_time"])
                    spec0 = REEL_PRESET_SPECS[initial_preset]
                    min_d0, max_d0 = spec0["clip_dur_range"]
                    seg_d0 = round((min_d0 + max_d0) * 0.5, 2)
                    desired_n = max(4, min(6, int(round(video_budget_sec / seg_d0))))
                    aud_rms = _sample_audio_rms_per_sec(v_p, max_scan_sec=v_dur) if v_info.get("has_audio") else []
                    vision_cuts = _snap_action_times_to_cuts(
                        video_path=v_p,
                        action_times=v_dir["action_times"],
                        total_dur=v_dur,
                        audio_rms=aud_rms,
                        max_segments=desired_n,
                        seg_dur=seg_d0,
                        climax_time=v_dir.get("climax_time"),
                        window_start=window_start,
                        window_end=window_end,
                    )
                    if vision_cuts:
                        raw_s = sum(float(c["duration"]) for c in vision_cuts)
                        if raw_s > 0.1:
                            sc_f = video_budget_sec / raw_s
                            for c in vision_cuts:
                                new_d = round(max(2.2, min(4.8, float(c["duration"]) * sc_f)), 2)
                                vd = float(c.get("video_duration") or 0.0)
                                if vd > 0.5:
                                    new_d = round(min(new_d, max(1.4, vd - float(c["start_sec"]))), 2)
                                c["duration"] = max(1.4, new_d)
                        if spec0.get("enable_slowmo") and len(vision_cuts) >= 2:
                            best_ci = max(range(1, len(vision_cuts)), key=lambda i: vision_cuts[i]["score"])
                            vision_cuts[best_ci]["speed_factor"] = float(spec0.get("slowmo_factor") or 0.62)

        if vision_cuts:
            cut_plan = vision_cuts
        else:
            cut_plan = select_reel_cut_plan(
                media_paths=media_paths,
                target_duration_sec=video_budget_sec,
                preset=initial_preset,
                window_start=window_start,
                window_end=window_end,
            )

    copy_info = _analyze_reel_copy_with_vision(
        cut_plan=cut_plan,
        memo=eff_memo,
        preset_override=preset if preset != "auto" else initial_preset,
        use_ai=use_ai,
        use_vision=use_vision,
        event_category=detected_category,
        focus_athlete=focus_athlete,
    )
    resolved_preset = copy_info["preset"]
    if not preselected_cuts and resolved_preset != initial_preset:
        spec_new = REEL_PRESET_SPECS[resolved_preset]
        if not spec_new.get("enable_slowmo"):
            for c in cut_plan:
                c["speed_factor"] = 1.0

    cat_override = REEL_EVENT_CATEGORIES.get(detected_category) if detected_category in REEL_EVENT_CATEGORIES else None
    spec = cat_override if (cat_override and str(cat_override["preset"]) == resolved_preset) else REEL_PRESET_SPECS[resolved_preset]
    caps = list(copy_info.get("scene_captions") or [])
    scenes: List[SceneItem] = []
    last_video_path = ""
    last_video_cut: Optional[Dict[str, Any]] = None
    is_tournament_blur = (detected_category == "sparring_competition" or resolved_preset == "action_match")
    norm_focus_ath = str(focus_athlete or "").strip().lower()
    inserted_replay = False
    for idx, cut in enumerate(cut_plan):
        cap_txt = str(cut.get("caption_override") or (caps[idx] if idx < len(caps) else ""))
        if cut["media_type"] == "video":
            last_video_path = str(cut["media_path"])
            last_video_cut = cut

        # Auto-compute smart zoom & immediate impact score popup on sparring cuts when focus_athlete is set
        v_zoom = float(cut.get("video_zoom") or 1.0)
        v_fx = float(cut.get("video_focus_x") or 0.5)
        v_fy = float(cut.get("video_focus_y") or 0.5)
        pop_txt = str(cut.get("score_popup_text") or "")
        pop_x = float(cut.get("score_popup_x") or 0.5)
        pop_y = float(cut.get("score_popup_y") or 0.42)
        pop_delay = float(cut.get("score_popup_delay") or 0.35)
        pop_side = str(cut.get("score_popup_side") or (norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue"))
        scorer_val = str(cut.get("scorer") or "").strip().lower()
        pts_val = int(cut.get("points") or 0)
        is_opponent_cut = bool(
            norm_focus_ath in ("blue", "red")
            and scorer_val in ("blue", "red")
            and scorer_val != norm_focus_ath
        )
        eff_speed = 1.0 if is_opponent_cut else float(cut.get("speed_factor") or 1.0)
        eff_reverse = False if is_opponent_cut else bool(cut.get("reverse", False))
        # Opponent +1pt body kicks are suppressed; only major opponent techniques (>= +2pt) show normal-speed popups
        if is_opponent_cut and pts_val == 1 and pop_txt.strip() == "+1점":
            pop_txt = ""

        # Auto-compute smart zoom on wide tournament shots (even when focus_athlete is auto) & optional score popup
        zoom_ovr = float(default_zoom_override or 0.0)
        is_landscape_vid = False
        if cut["media_type"] == "video" and os.path.isfile(str(cut["media_path"])):
            try:
                is_landscape_vid = not bool(probe_media(str(cut["media_path"])).get("is_portrait"))
            except Exception:
                is_landscape_vid = False
        should_auto_track = (
            cut["media_type"] == "video"
            and is_tournament_blur
            and v_zoom <= 1.01
            and not eff_reverse
            and (norm_focus_ath in ("blue", "red") or is_landscape_vid or zoom_ovr > 1.02)
        )
        if should_auto_track:
            cut_st_f = float(cut.get("start_sec") or 0.0)
            cut_dur_f = float(cut.get("duration") or 2.0)
            mid_t = cut_st_f + cut_dur_f * 0.45
            sample_t = mid_t
            raw_imp_t = cut.get("impact_sec")
            if raw_imp_t is not None and raw_imp_t != "":
                try:
                    imp_t_val = float(raw_imp_t)
                    if cut_st_f <= imp_t_val <= cut_st_f + cut_dur_f:
                        sample_t = imp_t_val
                except (TypeError, ValueError):
                    pass
            eff_side = scorer_val if scorer_val in ("blue", "red") else (norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue")
            fbox = estimate_athlete_focus_box(str(cut["media_path"]), sample_t, focus_athlete=eff_side)
            if zoom_ovr >= 1.0:
                v_zoom = round(max(1.0, min(2.45, zoom_ovr)), 2)
            else:
                v_zoom = fbox["zoom"]
            v_fx = fbox["focus_x"]
            v_fy = fbox["focus_y"]
            allow_auto_popup = (
                bool(show_score_popups)
                and norm_focus_ath in ("blue", "red")
                and (pts_val in (1, 2))
                and (not is_opponent_cut or pts_val >= 2)
            )
            if not pop_txt and allow_auto_popup:
                pop_txt = f"+{pts_val}점"
                pop_x = fbox["popup_x"]
                pop_y = fbox["popup_y"]
                cut_dur = float(cut.get("duration") or 2.5)
                cut_st = float(cut.get("start_sec") or 0.0)
                raw_imp = cut.get("impact_sec")
                imp_delay: Optional[float] = None
                if raw_imp is not None and raw_imp != "":
                    try:
                        imp_val = float(raw_imp)
                        if cut_st <= imp_val < cut_st + cut_dur - 0.35:
                            imp_delay = round(max(0.10, min(max(0.15, cut_dur - 0.55), imp_val - cut_st)), 2)
                    except (TypeError, ValueError):
                        imp_delay = None
                pop_delay = (
                    imp_delay
                    if imp_delay is not None
                    else round(min(0.85, max(0.25, cut_dur * 0.30)), 2)
                )
                pop_side = eff_side
        elif cut["media_type"] == "video" and zoom_ovr >= 1.0 and v_zoom <= 1.01:
            v_zoom = round(max(1.0, min(2.45, zoom_ovr)), 2)

        scenes.append(
            SceneItem(
                media_path=str(cut["media_path"]),
                media_type=str(cut["media_type"]),
                duration=float(cut["duration"]),
                start_sec=float(cut.get("start_sec") or 0.0),
                caption=cap_txt,
                narration="",
                motion="zoom_in" if cut["media_type"] == "image" else "none",
                keep_original_audio=bool(cut.get("keep_original_audio", True)),
                order=len(scenes),
                speed_factor=eff_speed,
                reverse=eff_reverse,
                video_zoom=v_zoom,
                video_focus_x=v_fx,
                video_focus_y=v_fy,
                replay_badge=str(cut.get("replay_badge") or ""),
                score_popup_text=pop_txt,
                score_popup_x=pop_x,
                score_popup_y=pop_y,
                score_popup_delay=pop_delay,
                score_popup_side=pop_side,
                coach_note=str(cut.get("coach_note") or ""),
            )
        )

        # Auto-insert zoomed Slow Impact -> Slow Rewind -> Re-Impact ONLY for our focus athlete (anchored on impact_sec, no clutter badges)
        is_hero_cut = not is_opponent_cut
        if (
            not inserted_replay
            and is_hero_cut
            and cut["media_type"] == "video"
            and is_tournament_blur
            and (bool(cut.get("needs_replay")) or (str(cut.get("action_tag") or "") == "head_kick" and pts_val >= 2))
            and not any(bool(c.get("reverse")) for c in cut_plan)
            and float(cut.get("duration") or 0.0) >= 1.6
        ):
            inserted_replay = True
            cut_st_r = float(cut.get("start_sec") or 0.0)
            cut_dur_r = float(cut.get("duration") or 2.0)
            rep_start = cut_st_r + min(1.0, cut_dur_r * 0.30)
            raw_imp_r = cut.get("impact_sec")
            if raw_imp_r is not None and raw_imp_r != "":
                try:
                    imp_r_val = float(raw_imp_r)
                    if cut_st_r <= imp_r_val <= cut_st_r + cut_dur_r:
                        rep_start = round(max(cut_st_r, imp_r_val - 0.50), 2)
                except (TypeError, ValueError):
                    pass
            zoom_close = round(min(2.45, max(2.20, v_zoom + 0.35)), 2)
            scenes.append(
                SceneItem(
                    media_path=str(cut["media_path"]),
                    media_type="video",
                    duration=1.70,
                    start_sec=rep_start,
                    caption=cap_txt or "결정적 상단 타격",
                    narration="",
                    motion="none",
                    keep_original_audio=True,
                    order=len(scenes),
                    speed_factor=0.38,
                    reverse=False,
                    video_zoom=zoom_close,
                    video_focus_x=v_fx,
                    video_focus_y=v_fy,
                    replay_badge="",
                )
            )
            scenes.append(
                SceneItem(
                    media_path=str(cut["media_path"]),
                    media_type="video",
                    duration=1.20,
                    start_sec=rep_start,
                    caption="",
                    narration="",
                    motion="none",
                    keep_original_audio=False,
                    order=len(scenes),
                    speed_factor=0.48,
                    reverse=True,
                    video_zoom=min(2.48, round(zoom_close + 0.03, 2)),
                    video_focus_x=v_fx,
                    video_focus_y=v_fy,
                    replay_badge="",
                )
            )
            scenes.append(
                SceneItem(
                    media_path=str(cut["media_path"]),
                    media_type="video",
                    duration=2.50,
                    start_sec=rep_start,
                    caption="",
                    narration="",
                    motion="none",
                    keep_original_audio=True,
                    order=len(scenes),
                    speed_factor=0.40,
                    reverse=False,
                    video_zoom=zoom_close,
                    video_focus_x=v_fx,
                    video_focus_y=v_fy,
                    replay_badge="",
                )
            )

    if include_finish_snapshot and last_video_path:
        snap_w_st = window_start
        snap_w_en = window_end
        if resolved_finish_hint is not None and resolved_finish_hint > 0.5:
            snap_w_st = max(0.0, resolved_finish_hint - 2.5)
            snap_w_en = resolved_finish_hint + 2.5
        elif last_video_cut is not None:
            # Anchor Part 1/2 Finish Snapshot to the last picked action cut (never an idle break at window_end)
            lc_st = max(0.0, float(last_video_cut.get("start_sec") or 0.0))
            lc_dur = max(1.0, float(last_video_cut.get("duration") or 2.2))
            snap_w_st = lc_st
            snap_w_en = lc_st + lc_dur
        snap_zoom = 1.0
        snap_fx = 0.5
        snap_fy = 0.5
        for prev_sc in reversed(scenes):
            if prev_sc.media_type == "video" and float(prev_sc.video_zoom or 1.0) > 1.05:
                snap_zoom = min(1.85, float(prev_sc.video_zoom))
                snap_fx = float(prev_sc.video_focus_x or 0.5)
                snap_fy = float(prev_sc.video_focus_y or 0.5)
                break
        snap_scene = _build_finish_snapshot_scene(
            source_video_path=last_video_path,
            closing_text=str(copy_info["ending_text"]),
            part_num=episode_number,
            total_parts=total_episodes,
            window_start=snap_w_st,
            window_end=snap_w_en,
            order=len(scenes),
            blur_referee_faces=is_tournament_blur,
            crop_zoom=snap_zoom,
            crop_focus_x=snap_fx,
            crop_focus_y=snap_fy,
        )
        if snap_scene is not None:
            scenes.append(snap_scene)

    outro_cfg = load_default_outro_config()
    outro_cfg.enabled = False
    render_cfg = RenderConfig(
        transition_sec=float(spec["transition_sec"]),
        show_progress_bar=False,
        sync_narration_subtitles=False,
        show_top_ticker=False,
        target_duration_sec=float(target_duration_sec),
        dynamic_cut_split=False,
        reel_preset=resolved_preset,
        color_grade=str(spec["color_grade"]),
        bgm_ducking=True,
        blur_referee_faces=is_tournament_blur,
    )

    clean_series = sanitize_reel_copy(series_name, strip_emoji=True)
    clean_title_ovr = sanitize_reel_copy(title_override, strip_emoji=True)
    base_title = clean_title_ovr or str(copy_info["title"])
    if total_episodes > 1 and episode_number > 0:
        eff_series = clean_series or base_title
        eff_title = f"{eff_series} {episode_number}부"
    else:
        eff_series = clean_series
        eff_title = base_title

    return ShortsStoryboard(
        mode="auto",
        theme="reel",
        voice_style="none",
        series_name=eff_series,
        episode_number=episode_number if total_episodes > 1 else 0,
        total_episodes=total_episodes if total_episodes > 1 else 0,
        episode_summary=f"{eff_series} {episode_number}/{total_episodes}부" if total_episodes > 1 else eff_title,
        hook_text=str(copy_info["hook_text"]),
        thumbnail_title=str(copy_info["hook_text"]),
        ending_cta=str(copy_info["ending_text"]),
        title=eff_title,
        description=str(copy_info["caption"]),
        hashtags=list(copy_info["hashtags"]),
        mood=str(spec["mood"]),
        bgm_path=str(bgm_path or "auto").strip() or "auto",
        bgm_volume=float(spec["bgm_volume"]),
        scenes=scenes,
        outro=outro_cfg,
        render=render_cfg,
    )


def plan_field_reel_series(
    media_paths: Sequence[str],
    memo: str = "",
    preset: str = "auto",
    target_duration_sec: float = 28.0,
    bgm_path: str = "auto",
    use_ai: bool = True,
    use_vision: bool = True,
    max_parts: int = 2,
    include_finish_snapshot: bool = True,
    focus_athlete: str = "",
    show_score_popups: bool = True,
    default_zoom_override: float = 0.0,
    title_override: str = "",
) -> List[ShortsStoryboard]:
    """Automatically split long video drops into 1 or 2 punchy (<30s) chronological Reel episodes."""
    resolved = expand_media_inputs(list(media_paths or []))
    if not resolved:
        raise ValueError("현장 릴스로 만들 영상 파일이 없습니다.")

    videos: List[str] = []
    total_vid_dur = 0.0
    vid_durs: Dict[str, float] = {}
    for p in resolved:
        try:
            if detect_media_type(p) == "video":
                d = float(probe_media(p).get("duration") or 0.0)
                videos.append(p)
                vid_durs[p] = d
                total_vid_dur += d
        except Exception:
            continue

    n_parts = determine_reel_part_count(total_vid_dur, max_parts=max_parts) if videos else 1
    if n_parts <= 1:
        return [
            build_field_reel_storyboard(
                media_paths=resolved,
                memo=memo,
                preset=preset,
                target_duration_sec=target_duration_sec,
                bgm_path=bgm_path,
                use_ai=use_ai,
                use_vision=use_vision,
                include_finish_snapshot=include_finish_snapshot,
                focus_athlete=focus_athlete,
                show_score_popups=show_score_popups,
                default_zoom_override=default_zoom_override,
                title_override=title_override,
            )
        ]

    # Build 2 or 3 disjoint chronological episodes
    storyboards: List[ShortsStoryboard] = []
    shared_series_name = ""
    shared_preset = preset

    # Identify dominant long video (>=75% of total duration, e.g. 420s match + 8s bonus clip)
    longest_vid = max(videos, key=lambda p: vid_durs.get(p, 0.0))
    longest_dur = float(vid_durs.get(longest_vid, 0.0))
    use_dominant_split = (len(videos) == 1) or (total_vid_dur > 0 and (longest_dur / total_vid_dur) >= 0.75)

    if use_dominant_split:
        v_path = longest_vid
        v_dur = max(1.0, longest_dur)
        bonus_short_vids = [p for p in videos if p != v_path and float(vid_durs.get(p, 0.0)) >= 2.0]
        video_budget_sec = max(16.0, float(target_duration_sec or 28.0) - (2.4 if include_finish_snapshot else 0.0))

        # Run Native Video Director ONCE across the entire dominant video (fallback to contact-sheet Vision)
        native_dir = (
            direct_reel_video_with_gemini(
                v_path,
                memo=memo,
                preset_override=preset,
                max_picks=min(18, n_parts * 6),
                use_ai=use_ai,
                focus_athlete=focus_athlete,
            )
            if (use_ai and use_vision and v_dur >= 8.0)
            else None
        )
        vision_dir = (
            None
            if (native_dir and native_dir.get("highlights"))
            else (
                select_action_timestamps_with_vision(
                    v_path,
                    memo=memo,
                    preset_override=preset,
                    max_picks=min(24, n_parts * 7),
                    use_ai=use_ai,
                )
                if (use_ai and use_vision and v_dur >= 14.0)
                else None
            )
        )
        active_dir = native_dir if (native_dir and native_dir.get("highlights")) else vision_dir
        shared_category = (
            str(native_dir.get("event_category") or "")
            if (native_dir and native_dir.get("event_category") in REEL_EVENT_CATEGORIES)
            else ""
        )
        if active_dir and active_dir.get("preset") in REEL_PRESET_SPECS and shared_preset == "auto":
            shared_preset = str(active_dir["preset"])
        eff_preset_key = shared_preset if shared_preset in REEL_PRESET_SPECS else infer_reel_preset_from_memo(memo)
        cat_dom = REEL_EVENT_CATEGORIES.get(shared_category) if shared_category in REEL_EVENT_CATEGORIES else None
        spec_dom = cat_dom if (cat_dom and str(cat_dom["preset"]) == eff_preset_key) else REEL_PRESET_SPECS[eff_preset_key]
        min_d_dom, max_d_dom = spec_dom["clip_dur_range"]
        seg_d_dom = round((min_d_dom + max_d_dom) * 0.5, 2)
        vision_summary = str((active_dir or {}).get("scene_summary") or "").strip()

        # Partition verified active highlights chronologically across n_parts (ZERO resting/stance-bouncing scenes!)
        part_cut_lists: List[Optional[List[Dict[str, Any]]]] = [None] * n_parts
        if native_dir and native_dir.get("highlights"):
            chrono_hl = sorted(native_dir["highlights"], key=lambda h: float(h["start_sec"]))
            # Reduce n_parts if fewer than n_parts * 3 decisive highlights exist so no part gets padded with filler
            if len(chrono_hl) < n_parts * 3:
                n_parts = max(1, min(n_parts, max(1, len(chrono_hl) // 3)))
                part_cut_lists = [None] * n_parts
            per_part_max = max(4, min(6, int(round(video_budget_sec / seg_d_dom))))
            for p_idx in range(n_parts):
                lo_i = (p_idx * len(chrono_hl)) // n_parts
                hi_i = ((p_idx + 1) * len(chrono_hl)) // n_parts
                chunk_hl = chrono_hl[lo_i:hi_i]
                if not chunk_hl:
                    continue
                cuts_p = _build_cuts_from_directed_highlights(
                    video_path=v_path,
                    highlights=chunk_hl,
                    total_dur=v_dur,
                    max_segments=per_part_max,
                    clip_dur_range=(min_d_dom, max_d_dom),
                )
                if p_idx == n_parts - 1 and bonus_short_vids and len(cuts_p) < 6:
                    bv = bonus_short_vids[0]
                    bd = float(vid_durs.get(bv, 0.0))
                    b_segs = analyze_video_highlight_segments(
                        bv, max_segments=1, min_seg_dur=2.4, max_seg_dur=3.8
                    )
                    b_st = float(b_segs[0]["start_sec"]) if b_segs else round(max(0.0, bd - 3.2), 2)
                    b_dur = float(b_segs[0]["duration"]) if b_segs else round(min(3.4, max(1.8, bd * 0.6)), 2)
                    cuts_p.append({
                        "media_path": bv,
                        "media_type": "video",
                        "start_sec": round(b_st, 2),
                        "duration": round(b_dur, 2),
                        "score": 0.78,
                        "impact_score": 8,
                        "video_duration": bd,
                        "speed_factor": 1.0,
                    })
                if cuts_p:
                    raw_s = sum(float(c["duration"]) for c in cuts_p)
                    if raw_s > 0.1:
                        sc_f = video_budget_sec / raw_s
                        for c in cuts_p:
                            new_d = round(max(2.2, min(4.8, float(c["duration"]) * sc_f)), 2)
                            vd = float(c.get("video_duration") or 0.0)
                            if vd > 0.5:
                                new_d = round(min(new_d, max(1.4, vd - float(c["start_sec"]))), 2)
                            c["duration"] = max(1.4, new_d)
                    if spec_dom.get("enable_slowmo") and len(cuts_p) >= 2:
                        norm_fp = str(focus_athlete or "").strip().lower()
                        slow_cands_p = [
                            i for i in range(1, len(cuts_p))
                            if not (
                                norm_fp in ("blue", "red")
                                and str(cuts_p[i].get("scorer") or "").strip().lower() in ("blue", "red")
                                and str(cuts_p[i].get("scorer") or "").strip().lower() != norm_fp
                            )
                        ]
                        if slow_cands_p:
                            best_ci = max(slow_cands_p, key=lambda i: cuts_p[i]["score"])
                            cuts_p[best_ci]["speed_factor"] = float(spec_dom.get("slowmo_factor") or 0.62)
                    part_cut_lists[p_idx] = cuts_p
        elif vision_dir and vision_dir.get("action_times"):
            aud_rms_full = _sample_audio_rms_per_sec(v_path, max_scan_sec=v_dur)
            chrono_times = sorted(set(float(t) for t in vision_dir["action_times"]))
            if len(chrono_times) < n_parts * 2:
                n_parts = max(1, min(n_parts, max(1, len(chrono_times) // 2)))
                part_cut_lists = [None] * n_parts
            per_part_max = max(4, min(6, int(round(video_budget_sec / seg_d_dom))))
            climax_t = vision_dir.get("climax_time")
            for p_idx in range(n_parts):
                lo_i = (p_idx * len(chrono_times)) // n_parts
                hi_i = ((p_idx + 1) * len(chrono_times)) // n_parts
                chunk_ts = chrono_times[lo_i:hi_i]
                if not chunk_ts:
                    continue
                cuts_p = _snap_action_times_to_cuts(
                    video_path=v_path,
                    action_times=chunk_ts,
                    total_dur=v_dur,
                    audio_rms=aud_rms_full,
                    max_segments=per_part_max,
                    seg_dur=seg_d_dom,
                    climax_time=climax_t,
                )
                if p_idx == n_parts - 1 and bonus_short_vids and len(cuts_p) < 6:
                    bv = bonus_short_vids[0]
                    bd = float(vid_durs.get(bv, 0.0))
                    b_segs = analyze_video_highlight_segments(
                        bv, max_segments=1, min_seg_dur=2.4, max_seg_dur=3.8
                    )
                    b_st = float(b_segs[0]["start_sec"]) if b_segs else round(max(0.0, bd - 3.2), 2)
                    b_dur = float(b_segs[0]["duration"]) if b_segs else round(min(3.4, max(1.8, bd * 0.6)), 2)
                    cuts_p.append({
                        "media_path": bv,
                        "media_type": "video",
                        "start_sec": round(b_st, 2),
                        "duration": round(b_dur, 2),
                        "score": 0.85,
                        "video_duration": bd,
                        "speed_factor": 1.0,
                    })
                if cuts_p:
                    raw_s = sum(float(c["duration"]) for c in cuts_p)
                    if raw_s > 0.1:
                        sc_f = video_budget_sec / raw_s
                        for c in cuts_p:
                            new_d = round(max(2.2, min(4.8, float(c["duration"]) * sc_f)), 2)
                            vd = float(c.get("video_duration") or 0.0)
                            if vd > 0.5:
                                new_d = round(min(new_d, max(1.4, vd - float(c["start_sec"]))), 2)
                            c["duration"] = max(1.4, new_d)
                    if spec_dom.get("enable_slowmo") and len(cuts_p) >= 2:
                        norm_fp = str(focus_athlete or "").strip().lower()
                        slow_cands_p = [
                            i for i in range(1, len(cuts_p))
                            if not (
                                norm_fp in ("blue", "red")
                                and str(cuts_p[i].get("scorer") or "").strip().lower() in ("blue", "red")
                                and str(cuts_p[i].get("scorer") or "").strip().lower() != norm_fp
                            )
                        ]
                        if slow_cands_p:
                            best_ci = max(slow_cands_p, key=lambda i: cuts_p[i]["score"])
                            cuts_p[best_ci]["speed_factor"] = float(spec_dom.get("slowmo_factor") or 0.62)
                    part_cut_lists[p_idx] = cuts_p

        win_len = v_dur / float(n_parts)
        for p_idx in range(n_parts):
            ep_num = p_idx + 1
            w_st = round(p_idx * win_len, 2)
            w_en = round(v_dur if ep_num == n_parts else (p_idx + 1) * win_len, 2)
            base_m = memo or vision_summary
            part_memo = f"{base_m} ({ep_num}/{n_parts}부)".strip() if base_m else ""
            finish_hint = (
                float(active_dir["finish_time"])
                if (active_dir and ep_num == n_parts and active_dir.get("finish_time") is not None)
                else None
            )
            sb = build_field_reel_storyboard(
                media_paths=[v_path],
                memo=part_memo,
                preset=shared_preset,
                target_duration_sec=target_duration_sec,
                bgm_path=bgm_path,
                use_ai=use_ai,
                use_vision=use_vision,
                include_finish_snapshot=include_finish_snapshot,
                window_start=w_st,
                window_end=w_en,
                series_name=shared_series_name,
                episode_number=ep_num,
                total_episodes=n_parts,
                preselected_cuts=part_cut_lists[p_idx],
                finish_time_hint=finish_hint,
                event_category=shared_category,
                focus_athlete=focus_athlete,
                show_score_popups=show_score_popups,
                default_zoom_override=default_zoom_override,
                title_override=title_override,
            )
            if not shared_series_name:
                shared_series_name = sb.series_name or sb.title
            if shared_preset == "auto" and sb.render.reel_preset:
                shared_preset = sb.render.reel_preset
            storyboards.append(sb)
    else:
        # Distribute multiple videos chronologically across n_parts buckets
        buckets: List[List[str]] = [[] for _ in range(n_parts)]
        for idx, vp in enumerate(videos):
            buckets[min(n_parts - 1, (idx * n_parts) // len(videos))].append(vp)
        non_empty = [b for b in buckets if b]
        eff_parts = len(non_empty)
        for p_idx, grp_vids in enumerate(non_empty):
            ep_num = p_idx + 1
            part_memo = f"{memo} ({ep_num}/{eff_parts}부)".strip() if memo else ""
            sb = build_field_reel_storyboard(
                media_paths=grp_vids,
                memo=part_memo,
                preset=shared_preset,
                target_duration_sec=target_duration_sec,
                bgm_path=bgm_path,
                use_ai=use_ai,
                use_vision=use_vision,
                include_finish_snapshot=include_finish_snapshot,
                series_name=shared_series_name,
                episode_number=ep_num,
                total_episodes=eff_parts,
                focus_athlete=focus_athlete,
                show_score_popups=show_score_popups,
                default_zoom_override=default_zoom_override,
                title_override=title_override,
            )
            if not shared_series_name:
                shared_series_name = sb.series_name or sb.title
            if shared_preset == "auto" and sb.render.reel_preset:
                shared_preset = sb.render.reel_preset
            storyboards.append(sb)

    return storyboards


def create_field_reel_draft(
    media_paths: Sequence[str],
    memo: str = "",
    preset: str = "auto",
    target_duration_sec: float = 28.0,
    bgm_path: str = "auto",
    use_ai: bool = True,
    use_vision: bool = True,
    output_mp4: str = "",
    thumbnail_path: str = "",
    queue_path: Optional[str] = None,
    focus_athlete: str = "",
) -> Dict[str, Any]:
    """Build a Field Reel storyboard and enqueue it as a 'field_reel' draft targeting Instagram + Facebook."""
    sb = build_field_reel_storyboard(
        media_paths=media_paths,
        memo=memo,
        preset=preset,
        target_duration_sec=target_duration_sec,
        bgm_path=bgm_path,
        use_ai=use_ai,
        use_vision=use_vision,
        focus_athlete=focus_athlete,
    )
    return enqueue_shorts_draft(
        sb,
        source_type="field_reel",
        output_mp4=output_mp4,
        thumbnail_path=thumbnail_path,
        queue_path=queue_path,
    )
