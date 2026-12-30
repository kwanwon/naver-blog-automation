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


def _build_main_court_mat(
    mat_union: Any,
    x0: int,
    y0: int,
    rw: int,
    rh: int,
    w: int,
    h: int,
    sw: int,
    sh: int,
) -> Any:
    """Keep foreground main-court mat components (area>=7% & bot_y>=0.70), excluding distant adjacent courts."""
    import cv2
    import numpy as np

    if mat_union is None or np.count_nonzero(mat_union) == 0:
        return mat_union
    nm, lm, sm, _ = cv2.connectedComponentsWithStats(mat_union, connectivity=8)
    main_m = np.zeros_like(mat_union)
    min_main_area = int(sw * sh * 0.07)
    kept = 0
    for mi in range(1, nm):
        area = int(sm[mi, cv2.CC_STAT_AREA])
        bot_y_n = (
            y0 + (int(sm[mi, cv2.CC_STAT_TOP]) + int(sm[mi, cv2.CC_STAT_HEIGHT])) * (rh / float(max(1, sh)))
        ) / float(max(1, h))
        if area >= min_main_area and bot_y_n >= 0.70:
            main_m[lm == mi] = 255
            kept += 1
    if kept == 0:
        return mat_union
    # Bridge small gaps from standing athletes/judges inside the main court without bridging to distant upper courts
    return cv2.dilate(main_m, np.ones((7, 7), np.uint8))


def _detect_athlete_candidates_in_frame(
    frame: Any,
    sb_box_cached: Optional[Tuple[int, int, int, int]] = None,
) -> Dict[str, Any]:
    """Detect RED/BLUE athlete candidates at 640px with connected-component adaptive floor-mat & off-mat rejection."""
    empty: Dict[str, Any] = {
        "red_cands": [],
        "blue_cands": [],
        "sb_box": sb_box_cached,
        "sb_y_bot_n": None,
        "blue_mat_bg": None,
        "red_mat_bg": None,
        "dobok_mask": None,
        "w_raw": None,
        "dark_mask": None,
        "roi_box": None,
        "mat_union": None,
        "main_court_mat": None,
        "has_floor_mat": False,
        "sw": 0,
        "sh": 0,
        "s_scale": 1.0,
    }
    if frame is None:
        return empty
    try:
        import cv2
        import numpy as np

        h, w = int(frame.shape[0]), int(frame.shape[1])
        if w < 120 or h < 120:
            return empty

        y0, y1 = int(h * 0.24), int(h * 0.88)
        x0, x1 = int(w * 0.06), int(w * 0.94)
        roi = frame[y0:y1, x0:x1]
        rh, rw = roi.shape[:2]
        sw = min(640, max(320, rw))
        sh = max(80, int(round(sw * rh / float(max(1, rw)))))
        small = cv2.resize(roi, (sw, sh))
        s_scale = sw / 320.0
        s_area = s_scale * s_scale

        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

        # Shaded-dobok-friendly white mask (includes both sunlit and shaded white doboks)
        w_raw = cv2.inRange(hsv, (0, 0, 122), (180, 52, 255))
        # Dark trousers mask (referees & corner judges wear dark/navy dress trousers)
        dark_mask = V < 85
        # Secondary banner-stripped white dobok mask
        num_w, lbl_w, stats_w, _ = cv2.connectedComponentsWithStats(w_raw, connectivity=8)
        dobok_mask = np.zeros_like(w_raw)
        for wi in range(1, num_w):
            wbw = int(stats_w[wi, cv2.CC_STAT_WIDTH])
            wbh = int(stats_w[wi, cv2.CC_STAT_HEIGHT])
            warea = int(stats_w[wi, cv2.CC_STAT_AREA])
            if (
                wbw > int(sw * 0.26)
                or warea < int(24 * s_area)
                or wbh < int(7 * s_scale)
                or wbh > int(sh * 0.62)
            ):
                continue
            dobok_mask[lbl_w == wi] = 255

        # Connected-component-only adaptive blue floor-mat mask (never globally erase darker protectors or wall banners)
        b_seed = ((H >= 95) & (H <= 114) & (S >= 52) & (V >= 168)).astype(np.uint8) * 255
        b_seed_c = cv2.morphologyEx(b_seed, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        nbm, lbm, sbm, _ = cv2.connectedComponentsWithStats(b_seed_c, connectivity=8)
        min_b_mat = max(int(200 * s_area), int(sw * sh * 0.014))
        blue_mat_bg = np.zeros_like(b_seed)
        for mi in range(1, nbm):
            area_m = int(sbm[mi, cv2.CC_STAT_AREA])
            bw_m = int(sbm[mi, cv2.CC_STAT_WIDTH])
            bh_m = int(sbm[mi, cv2.CC_STAT_HEIGHT])
            comp_bot_y_n = (y0 + (int(sbm[mi, cv2.CC_STAT_TOP]) + bh_m) * (rh / float(sh))) / float(h)
            if comp_bot_y_n < 0.48:
                continue
            if area_m >= min_b_mat or (area_m >= int(75 * s_area) and bw_m >= int(sw * 0.10) and bw_m > bh_m * 1.4):
                blue_mat_bg[lbm == mi] = 255
        b_mat_stats: Optional[Tuple[float, float, float]] = None
        if np.count_nonzero(blue_mat_bg) > int(300 * s_area):
            bp = hsv[blue_mat_bg > 0]
            b_mat_stats = (
                float(np.median(bp[:, 0])),
                float(np.percentile(bp[:, 1], 92)),
                float(np.percentile(bp[:, 2], 12)),
            )
            blue_mat_bg = cv2.dilate(blue_mat_bg, np.ones((3, 3), np.uint8))

        # Connected-component-only adaptive red/pink floor-mat mask
        r_seed = (((H <= 14) | (H >= 158)) & (S >= 52) & (V >= 145)).astype(np.uint8) * 255
        r_seed_c = cv2.morphologyEx(r_seed, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        nrm, lrm, srm, _ = cv2.connectedComponentsWithStats(r_seed_c, connectivity=8)
        min_r_mat = max(int(100 * s_area), int(sw * sh * 0.007))
        red_mat_bg = np.zeros_like(r_seed)
        for mi in range(1, nrm):
            area_m = int(srm[mi, cv2.CC_STAT_AREA])
            bw_m = int(srm[mi, cv2.CC_STAT_WIDTH])
            bh_m = int(srm[mi, cv2.CC_STAT_HEIGHT])
            comp_bot_y_n = (y0 + (int(srm[mi, cv2.CC_STAT_TOP]) + bh_m) * (rh / float(sh))) / float(h)
            if comp_bot_y_n < 0.48:
                continue
            if area_m >= min_r_mat or (area_m >= int(45 * s_area) and bw_m >= int(sw * 0.09) and bw_m > bh_m * 1.4):
                red_mat_bg[lrm == mi] = 255
        r_mat_stats: Optional[Tuple[float, float, float]] = None
        if np.count_nonzero(red_mat_bg) > int(150 * s_area):
            rp = hsv[red_mat_bg > 0]
            rh_s = np.where(rp[:, 0] < 90, rp[:, 0].astype(np.int32) + 180, rp[:, 0].astype(np.int32))
            r_mat_stats = (
                float(np.median(rh_s)),
                float(np.percentile(rp[:, 1], 92)),
                float(np.percentile(rp[:, 2], 12)),
            )
            red_mat_bg = cv2.dilate(red_mat_bg, np.ones((3, 3), np.uint8))

        mat_union = cv2.bitwise_or(blue_mat_bg, red_mat_bg)
        has_floor_mat = float(np.mean(mat_union > 0)) >= 0.16
        main_court_mat = (
            _build_main_court_mat(mat_union, x0, y0, rw, rh, w, h, sw, sh)
            if has_floor_mat
            else mat_union
        )

        # Protector masks (deep royal blue & rich crimson red, strictly minus connected floor-mat sheets)
        b_mask = cv2.bitwise_and(
            cv2.inRange(hsv, (104, 95, 45), (138, 255, 225)),
            cv2.bitwise_not(blue_mat_bg),
        )
        r_raw = cv2.bitwise_or(
            cv2.inRange(hsv, (0, 108, 55), (10, 255, 255)),
            cv2.inRange(hsv, (165, 108, 55), (180, 255, 255)),
        )
        r_mask = cv2.bitwise_and(r_raw, cv2.bitwise_not(red_mat_bg))

        # Explicitly mask out verified upper-court scoreboard monitor only (never mask mid-court athletes!)
        sb_box = sb_box_cached if sb_box_cached is not None else _detect_scoreboard_bbox_in_frame(frame)
        sb_y_top_n: Optional[float] = None
        sb_y_bot_n: Optional[float] = None
        if sb_box is not None:
            sx0, sy0, sx1, sy1 = sb_box
            sb_is_compact_upper = ((sx1 - sx0) < w * 0.30 and sy1 <= int(h * 0.56))
            if sb_is_compact_upper:
                sb_y_top_n = float(sy0) / float(h)
                sb_y_bot_n = float(sy1) / float(h)
                pad_px = max(10, int(round(w * 0.010)))
                mx0 = max(0, int(round((max(0, sx0 - pad_px) - x0) * (sw / float(max(1, rw))))))
                my0 = max(0, int(round((max(0, sy0 - pad_px) - y0) * (sh / float(max(1, rh))))))
                mx1 = min(sw, int(round((min(w, sx1 + pad_px) - x0) * (sw / float(max(1, rw))))))
                my1 = min(sh, int(round((min(h, sy1 + pad_px) - y0) * (sh / float(max(1, rh))))))
                if mx1 > mx0 and my1 > my0:
                    r_mask[my0:my1, mx0:mx1] = 0
                    b_mask[my0:my1, mx0:mx1] = 0
                    dobok_mask[my0:my1, mx0:mx1] = 0

        def _is_black_pants_official(lx: int, ty: int, bw: int, bh: int) -> bool:
            ly0 = min(sh - 1, ty + int(bh * 0.88))
            ly1 = min(sh, ty + int(bh * 2.30))
            lx0 = max(0, lx - int(bw * 0.25))
            lx1 = min(sw, lx + int(bw * 1.25))
            if ly1 <= ly0 + 2 or lx1 <= lx0 + 2:
                return False
            dr = float(np.mean(dark_mask[ly0:ly1, lx0:lx1]))
            wr = float(np.mean(w_raw[ly0:ly1, lx0:lx1] > 0))
            return dr >= 0.24 and wr < 0.22

        def _extract_cands(
            pmask: Any,
            mat_stats: Optional[Tuple[float, float, float]],
            is_red: bool = False,
        ) -> List[Dict[str, Any]]:
            kx = max(3, int(round(4 * s_scale)))
            ky = max(7, int(round(10 * s_scale)))
            m = cv2.morphologyEx(pmask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
            m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky)))
            nl, _, st_l, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
            cands: List[Dict[str, Any]] = []
            min_pix = max(12, int(round(11 * s_area)))
            min_wpix = max(18, int(round(20 * s_area)))
            for li in range(1, nl):
                lx = int(st_l[li, cv2.CC_STAT_LEFT])
                ty = int(st_l[li, cv2.CC_STAT_TOP])
                bw = int(st_l[li, cv2.CC_STAT_WIDTH])
                bh = int(st_l[li, cv2.CC_STAT_HEIGHT])
                if bw > int(sw * 0.16) or bh > int(sh * 0.50) or bh < int(6 * s_scale):
                    continue
                sub_m = pmask[ty : ty + bh, lx : lx + bw]
                pix = int(np.count_nonzero(sub_m))
                if pix < min_pix:
                    continue
                ys_p, xs_p = np.nonzero(sub_m)
                real_w = int(xs_p.max() - xs_p.min() + 1) if xs_p.size else 0
                real_h = int(ys_p.max() - ys_p.min() + 1) if ys_p.size else 0
                # Reject ultra-thin red neckties & flat horizontal mat slivers
                if real_w < int(4 * s_scale) or (real_w > real_h * 1.85 and real_h < int(14 * s_scale)):
                    continue
                # Reject mat-border slivers whose color matches this arena's bright/low-sat floor mat envelope
                if mat_stats is not None:
                    sub_hsv = hsv[ty : ty + bh, lx : lx + bw][sub_m > 0]
                    med_s = float(np.median(sub_hsv[:, 1]))
                    med_v = float(np.median(sub_hsv[:, 2]))
                    if is_red:
                        hs = np.where(
                            sub_hsv[:, 0] < 90,
                            sub_hsv[:, 0].astype(np.int32) + 180,
                            sub_hsv[:, 0].astype(np.int32),
                        )
                        med_h = float(np.median(hs))
                    else:
                        med_h = float(np.median(sub_hsv[:, 0]))
                    mat_h, mat_s92, mat_v12 = mat_stats
                    if abs(med_h - mat_h) <= 4.0 and med_s <= mat_s92 + 6.0 and med_v >= mat_v12 - 12.0:
                        continue
                if _is_black_pants_official(lx, ty, bw, bh):
                    continue
                wy0 = max(0, ty)
                wy1 = min(sh, ty + int(bh * 2.2))
                wx0 = max(0, lx - int(bw * 0.55))
                wx1 = min(sw, lx + int(bw * 1.55))
                wpix = int(np.count_nonzero(dobok_mask[wy0:wy1, wx0:wx1]))
                if wpix < min_wpix:
                    wpix_raw = int(np.count_nonzero(w_raw[wy0:wy1, wx0:wx1]))
                    if wpix_raw < int(min_wpix * 1.6):
                        continue
                    wpix = wpix_raw // 2
                # On-mat grounding check: reject off-mat bleacher/bench waiting athletes
                mat_mult = 1.0
                if has_floor_mat:
                    my_ft0 = min(sh - 1, ty + int(bh * 0.75))
                    my_ft1 = min(sh, ty + int(bh * 1.85))
                    mx_ft0 = max(0, lx - int(bw * 0.85))
                    mx_ft1 = min(sw, lx + int(bw * 1.85))
                    if my_ft1 > my_ft0 + 2 and mx_ft1 > mx_ft0 + 2:
                        on_mat_r = float(np.mean(main_court_mat[my_ft0:my_ft1, mx_ft0:mx_ft1] > 0))
                        if on_mat_r < 0.04:
                            continue
                        if on_mat_r < 0.14:
                            mat_mult = 0.45
                cx_n = (x0 + (lx + bw * 0.5) * (rw / float(sw))) / float(w)
                cy_n = (y0 + (ty + bh * 0.65) * (rh / float(sh))) / float(h)
                if cy_n < 0.28 or cy_n > 0.84 or cx_n < 0.04 or cx_n > 0.96:
                    continue
                # Only apply a full-width upper cutoff when the scoreboard is genuinely mounted high on the far back wall;
                # oblique-angle side-table scoreboards sit at y_bot=0.45..0.56 LOWER than the upper half of the main court!
                if sb_y_top_n is not None and sb_y_top_n <= 0.33 and cy_n < sb_y_top_n + 0.02:
                    continue
                if sb_y_bot_n is not None and 0.34 <= sb_y_bot_n <= 0.40 and cy_n < sb_y_bot_n - 0.015:
                    continue
                head_y_n = (y0 + (ty + int(ys_p.min())) * (rh / float(sh))) / float(h) if ys_p.size else cy_n - 0.08
                bot_y_n = (y0 + (ty + int(ys_p.max())) * (rh / float(sh))) / float(h) if ys_p.size else cy_n + 0.06
                body_y_n = head_y_n * 0.35 + bot_y_n * 0.65
                prot_h_n = max(0.02, (real_h * (rh / float(sh))) / float(h))
                # Reject foreground walkway/waiting athletes crossing right in front of the camera lens at bottom edge
                if has_floor_mat and cy_n >= 0.70 and (bot_y_n >= 0.79 or prot_h_n >= 0.23):
                    continue
                if has_floor_mat and cy_n >= 0.72:
                    mat_mult *= 0.15
                cbias = max(0.30, 1.0 - abs(cx_n - 0.50) * 0.90)
                sc = (pix / s_area + 0.18 * min(wpix / s_area, 260.0)) * cbias * mat_mult
                cands.append({
                    "sc": float(sc),
                    "cx": float(cx_n),
                    "cy": float(cy_n),
                    "head_y": float(max(0.18, min(0.82, head_y_n))),
                    "body_y": float(max(0.22, min(0.86, body_y_n))),
                    "bot_y": float(max(0.26, min(0.90, bot_y_n))),
                    "prot_h": float(prot_h_n),
                })
            cands.sort(key=lambda item: item["sc"], reverse=True)
            return cands[:6]

        return {
            "red_cands": _extract_cands(r_mask, r_mat_stats, is_red=True),
            "blue_cands": _extract_cands(b_mask, b_mat_stats, is_red=False),
            "sb_box": sb_box,
            "sb_y_bot_n": sb_y_bot_n,
            "b_mask": b_mask,
            "r_mask": r_mask,
            "dobok_mask": dobok_mask,
            "w_raw": w_raw,
            "dark_mask": dark_mask,
            "roi_box": (x0, y0, rw, rh, w, h),
            "mat_union": mat_union,
            "main_court_mat": main_court_mat,
            "has_floor_mat": has_floor_mat,
            "sw": sw,
            "sh": sh,
            "s_scale": s_scale,
        }
    except Exception:
        return empty


def _detect_athletes_in_frame_detailed(frame: Any) -> Dict[str, Any]:
    """Detect RED/BLUE athletes with head/body/bottom protector coords, rejecting mats and black-pants officials."""
    empty: Dict[str, Any] = {"red": None, "blue": None}
    if frame is None:
        return empty
    try:
        import cv2
        import numpy as np

        res = _detect_athlete_candidates_in_frame(frame)
        r_cands = res.get("red_cands") or []
        b_cands = res.get("blue_cands") or []

        def _strip_meta(d: Dict[str, Any]) -> Dict[str, float]:
            return {
                "cx": float(d["cx"]),
                "cy": float(d["cy"]),
                "head_y": float(d["head_y"]),
                "body_y": float(d["body_y"]),
                "bot_y": float(d["bot_y"]),
            }

        r_info: Optional[Dict[str, float]] = _strip_meta(r_cands[0]) if r_cands else None
        b_info: Optional[Dict[str, float]] = _strip_meta(b_cands[0]) if b_cands else None
        if r_cands and b_cands:
            best_pair_sc = -1.0
            for rd in r_cands[:3]:
                for bd in b_cands[:3]:
                    dx = abs(rd["cx"] - bd["cx"])
                    dy = abs(rd["cy"] - bd["cy"])
                    if dx <= 0.38 and dy <= 0.18:
                        psc = (rd["sc"] + bd["sc"]) * (1.25 - dx)
                        if psc > best_pair_sc:
                            best_pair_sc = psc
                            r_info = _strip_meta(rd)
                            b_info = _strip_meta(bd)

        # Secondary dobok-first fallback only when either fighter was missed above (using adaptive mat masks)
        if (b_info is None or r_info is None) and res.get("dobok_mask") is not None and res.get("roi_box") is not None:
            dobok_mask = res["dobok_mask"]
            b_mask = res["b_mask"]
            r_mask = res["r_mask"]
            w_raw = res["w_raw"]
            dark_mask = res["dark_mask"]
            mat_union = res["mat_union"]
            has_floor_mat = bool(res.get("has_floor_mat"))
            x0, y0, rw, rh, w, h = res["roi_box"]
            sw, sh = int(res["sw"]), int(res["sh"])
            s_scale = float(res["s_scale"])
            s_area = s_scale * s_scale

            best_b_sc = 0.0
            best_r_sc = 0.0
            d_merged = cv2.dilate(
                dobok_mask,
                cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(round(3 * s_scale))), max(7, int(round(9 * s_scale))))),
            )
            nd, _, st_d, _ = cv2.connectedComponentsWithStats(d_merged, connectivity=8)
            for di in range(1, nd):
                lx = int(st_d[di, cv2.CC_STAT_LEFT])
                ty = int(st_d[di, cv2.CC_STAT_TOP])
                bw = int(st_d[di, cv2.CC_STAT_WIDTH])
                bh = int(st_d[di, cv2.CC_STAT_HEIGHT])
                d_area = int(st_d[di, cv2.CC_STAT_AREA])
                if bw > int(sw * 0.26) or bh < int(10 * s_scale) or bh > int(sh * 0.65) or d_area < int(35 * s_area):
                    continue
                ly0 = min(sh - 1, ty + int(bh * 0.88))
                ly1 = min(sh, ty + int(bh * 2.30))
                lx0 = max(0, lx - int(bw * 0.25))
                lx1 = min(sw, lx + int(bw * 1.25))
                if ly1 > ly0 + 2 and lx1 > lx0 + 2:
                    if float(np.mean(dark_mask[ly0:ly1, lx0:lx1])) >= 0.24 and float(np.mean(w_raw[ly0:ly1, lx0:lx1] > 0)) < 0.22:
                        continue
                if has_floor_mat:
                    my_ft0 = min(sh - 1, ty + int(bh * 0.75))
                    my_ft1 = min(sh, ty + int(bh * 1.85))
                    mx_ft0 = max(0, lx - int(bw * 0.85))
                    mx_ft1 = min(sw, lx + int(bw * 1.85))
                    if my_ft1 > my_ft0 + 2 and mx_ft1 > mx_ft0 + 2:
                        if float(np.mean(mat_union[my_ft0:my_ft1, mx_ft0:mx_ft1] > 0)) < 0.04:
                            continue
                w_area = int(np.count_nonzero(dobok_mask[ty : ty + bh, lx : lx + bw]))
                if w_area < int(28 * s_area):
                    continue
                uy0 = max(0, ty - int(bh * 0.22))
                uy1 = min(sh, ty + int(bh * 0.72))
                ux0 = max(0, lx - int(bw * 0.20))
                ux1 = min(sw, lx + int(bw * 1.20))
                b_pix = int(np.count_nonzero(b_mask[uy0:uy1, ux0:ux1]))
                r_pix = int(np.count_nonzero(r_mask[uy0:uy1, ux0:ux1]))
                cx_n = (x0 + (lx + bw * 0.5) * (rw / float(sw))) / float(w)
                cy_n = (y0 + (ty + bh * 0.42) * (rh / float(sh))) / float(h)
                if cy_n < 0.30 or cy_n > 0.80 or cx_n < 0.12 or cx_n > 0.88:
                    continue
                head_y_n = (y0 + uy0 * (rh / float(sh))) / float(h)
                bot_y_n = (y0 + uy1 * (rh / float(sh))) / float(h)
                body_y_n = head_y_n * 0.35 + bot_y_n * 0.65
                d_obj = {
                    "cx": float(cx_n),
                    "cy": float(cy_n),
                    "head_y": float(max(0.18, min(0.82, head_y_n))),
                    "body_y": float(max(0.22, min(0.86, body_y_n))),
                    "bot_y": float(max(0.26, min(0.90, bot_y_n))),
                }
                cbias = max(0.40, 1.0 - abs(cx_n - 0.50) * 0.7)
                min_fb_pix = max(8, int(round(8 * s_area)))
                if b_info is None and b_pix >= min_fb_pix and b_pix > r_pix * 1.15:
                    sc_b = (b_pix / s_area + 0.30 * (w_area / s_area)) * cbias
                    if sc_b > best_b_sc:
                        best_b_sc = sc_b
                        b_info = d_obj
                elif r_info is None and r_pix >= min_fb_pix and r_pix > b_pix * 1.15:
                    sc_r = (r_pix / s_area + 0.30 * (w_area / s_area)) * cbias
                    if sc_r > best_r_sc:
                        best_r_sc = sc_r
                        r_info = d_obj

        return {"red": r_info, "blue": b_info}
    except Exception:
        return empty


def _locate_strike_impact_point(
    video_path: str,
    impact_sec: float,
    focus_athlete: str,
    hit_zone: str = "body",
) -> Dict[str, float]:
    """Measure normalized source coordinates of the actual strike contact point & zoom target."""
    default_out: Dict[str, float] = {
        "impact_x": 0.50,
        "impact_y": 0.48 if str(hit_zone or "").lower() == "head" else 0.54,
        "zoom_x": 0.50,
        "zoom_y": 0.52,
        "mid_x": 0.50,
        "mid_y": 0.54,
        "pair_dx": 0.14,
    }
    if not video_path or not os.path.isfile(video_path):
        return default_out
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return default_out
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            norm_focus = str(focus_athlete or "").strip().lower()
            zone = str(hit_zone or "body").strip().lower()
            best_det: Dict[str, Any] = {"red": None, "blue": None}
            best_score = -1
            for off in (0.0, -0.06, 0.06):
                t_s = max(0.0, float(impact_sec) + off)
                cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(t_s * fps))))
                ok, fr = cap.read()
                if not ok or fr is None:
                    continue
                det = _detect_athletes_in_frame_detailed(fr)
                sc = (1 if det.get("red") else 0) + (1 if det.get("blue") else 0)
                if sc > best_score:
                    best_score = sc
                    best_det = det
                    if sc == 2:
                        break
            r_d = best_det.get("red")
            b_d = best_det.get("blue")
            if not r_d and not b_d:
                return default_out
            if norm_focus == "red":
                attacker, target = r_d, b_d
            elif norm_focus == "blue":
                attacker, target = b_d, r_d
            else:
                attacker, target = r_d, b_d

            if r_d and b_d:
                mid_x = (r_d["cx"] + b_d["cx"]) * 0.5
                mid_y = (r_d["body_y"] + b_d["body_y"]) * 0.5
                pair_dx = abs(r_d["cx"] - b_d["cx"])
            else:
                only = r_d or b_d
                assert only is not None
                mid_x, mid_y, pair_dx = only["cx"], only["body_y"], 0.14

            if target and attacker:
                if zone == "head":
                    imp_x = target["cx"] * 0.72 + attacker["cx"] * 0.28
                    imp_y = target["head_y"]
                elif zone == "throw":
                    imp_x = (target["cx"] + attacker["cx"]) * 0.5
                    imp_y = max(target["body_y"], attacker["body_y"])
                else:
                    imp_x = target["cx"] * 0.72 + attacker["cx"] * 0.28
                    imp_y = target["body_y"]
            else:
                ref = target or attacker
                assert ref is not None
                imp_x = ref["cx"]
                imp_y = ref["head_y"] if zone == "head" else (ref["bot_y"] if zone == "throw" else ref["body_y"])

            zoom_x = imp_x * 0.68 + mid_x * 0.32
            zoom_y = imp_y * 0.72 + mid_y * 0.28
            return {
                "impact_x": round(max(0.08, min(0.92, imp_x)), 4),
                "impact_y": round(max(0.15, min(0.86, imp_y)), 4),
                "zoom_x": round(max(0.12, min(0.88, zoom_x)), 4),
                "zoom_y": round(max(0.20, min(0.82, zoom_y)), 4),
                "mid_x": round(max(0.10, min(0.90, mid_x)), 4),
                "mid_y": round(max(0.20, min(0.82, mid_y)), 4),
                "pair_dx": round(max(0.0, min(0.60, pair_dx)), 4),
            }
        finally:
            cap.release()
    except Exception:
        return default_out


def _project_point_to_fullscreen_canvas(
    src_w: int,
    src_h: int,
    out_w: int,
    out_h: int,
    impact_x: float,
    impact_y: float,
    t_src: float,
    track_points: Sequence[Sequence[float]],
    default_fx: float,
    default_fy: float,
    video_zoom: float,
    impact_zoom_start: float = 0.0,
    zoom_target_x: float = 0.0,
    zoom_target_y: float = 0.0,
) -> Tuple[float, float]:
    """Project a normalized source frame point (impact_x, impact_y) onto 9:16 output canvas coords for popup placement."""
    from modules.sns.shorts_maker import _eval_piecewise_linear

    sw = max(120, int(src_w or 1920))
    sh = max(120, int(src_h or 1080))
    target_ar = float(max(1, out_w)) / float(max(1, out_h))
    eff_zoom = max(1.0, min(2.20, float(video_zoom or 1.0)))
    iz0 = float(impact_zoom_start or 0.0)
    use_punch = iz0 >= 1.0 and eff_zoom >= iz0 + 0.10

    if use_punch:
        base_h = max(64, sh - (sh % 2))
        base_w = max(64, min(sw, int(round(base_h * target_ar))))
        base_w -= base_w % 2
        base_h = max(64, min(sh, int(round(base_w / target_ar))))
        base_h -= base_h % 2
        b_max_x = max(0, sw - base_w)
        b_max_y = max(0, sh - base_h)
        b_def_x = max(0.0, min(float(b_max_x), default_fx * sw - base_w * 0.5))
        b_def_y = max(0.0, min(float(b_max_y), default_fy * sh - base_h * 0.5))
        bx_pts: List[Tuple[float, float]] = []
        by_pts: List[Tuple[float, float]] = []
        for pt in (track_points or []):
            if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                t_r = max(0.0, float(pt[0]))
                bx_pts.append((t_r, max(0.0, min(float(b_max_x), float(pt[1]) * sw - base_w * 0.5))))
                by_pts.append((t_r, max(0.0, min(float(b_max_y), float(pt[2]) * sh - base_h * 0.5))))
        bx0 = _eval_piecewise_linear(bx_pts, max(0.0, float(t_src)), b_def_x)
        by0 = _eval_piecewise_linear(by_pts, max(0.0, float(t_src)), b_def_y)
        fx_imp = zoom_target_x if zoom_target_x > 0.01 else default_fx
        fy_imp = zoom_target_y if zoom_target_y > 0.01 else default_fy
        rx = max(0.14, min(0.86, (fx_imp * sw - bx0) / float(max(1, base_w))))
        ry = max(0.14, min(0.86, (fy_imp * sh - by0) / float(max(1, base_h))))
        zw = base_w / eff_zoom
        zh = base_h / eff_zoom
        zx0 = max(0.0, min(base_w - zw, base_w * rx - zw * 0.5))
        zy0 = max(0.0, min(base_h - zh, base_h * ry - zh * 0.5))
        rel_bx = (impact_x * sw - bx0)
        rel_by = (impact_y * sh - by0)
        cx_norm = (rel_bx - zx0) / float(max(1.0, zw))
        cy_norm = (rel_by - zy0) / float(max(1.0, zh))
        offset_y = 0.075
    else:
        crop_h = max(64, int(round(sh / eff_zoom)))
        crop_h -= crop_h % 2
        crop_w = max(64, min(sw, int(round(crop_h * target_ar))))
        crop_w -= crop_w % 2
        crop_h = max(64, min(sh, int(round(crop_w / target_ar))))
        crop_h -= crop_h % 2
        max_x = max(0, sw - crop_w)
        max_y = max(0, sh - crop_h)
        def_x = max(0.0, min(float(max_x), default_fx * sw - crop_w * 0.5))
        def_y = max(0.0, min(float(max_y), default_fy * sh - crop_h * 0.5))
        x_pts: List[Tuple[float, float]] = []
        y_pts: List[Tuple[float, float]] = []
        for pt in (track_points or []):
            if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                t_r = max(0.0, float(pt[0]))
                x_pts.append((t_r, max(0.0, min(float(max_x), float(pt[1]) * sw - crop_w * 0.5))))
                y_pts.append((t_r, max(0.0, min(float(max_y), float(pt[2]) * sh - crop_h * 0.5))))
        cx0 = _eval_piecewise_linear(x_pts, max(0.0, float(t_src)), def_x)
        cy0 = _eval_piecewise_linear(y_pts, max(0.0, float(t_src)), def_y)
        cx_norm = (impact_x * sw - cx0) / float(max(1.0, crop_w))
        cy_norm = (impact_y * sh - cy0) / float(max(1.0, crop_h))
        offset_y = 0.055

    pop_x = max(0.16, min(0.84, round(cx_norm, 3)))
    pop_y = max(0.22, min(0.68, round(cy_norm - offset_y, 3)))
    return pop_x, pop_y


def _compute_wide_angle_framing_zoom(
    src_w: int,
    src_h: int,
    med_prot_h: float,
    p90_pair_dx: float,
    is_ceremony: bool = False,
) -> float:
    """Compute steady, distance-adaptive framing zoom for wide-angle 1080p sparring footage without clipping either fighter."""
    if is_ceremony:
        return 1.00
    if int(src_h or 0) >= 1000 and 0.02 < float(med_prot_h or 0.0) < 0.135:
        raw_z = min(1.34, max(1.14, 0.142 / max(0.06, float(med_prot_h))))
        max_safe_z = (float(src_h) * (9.0 / 16.0) / float(max(1, src_w))) / max(0.22, float(p90_pair_dx or 0.14) + 0.08)
        return round(max(1.02, min(raw_z, max_safe_z)), 2)
    return 1.02


def _compute_homography_shadow_free_fg(
    cur_small: Any,
    bg_refs_half: Sequence[Tuple[Any, Any]],
) -> Tuple[Optional[Any], bool]:
    """Align sampled reference ROI frames via half-res RANSAC homography and return a shadow-free Lab FG mask."""
    try:
        import cv2
        import numpy as np

        sh, sw = int(cur_small.shape[0]), int(cur_small.shape[1])
        sw_h = max(160, sw // 2)
        sh_h = max(80, sh // 2)
        sx = sw / float(max(1, sw_h))
        sy = sh / float(max(1, sh_h))
        cur_g = cv2.cvtColor(cur_small, cv2.COLOR_BGR2GRAY)
        cur_g_h = cv2.resize(cur_g, (sw_h, sh_h))
        pts0 = cv2.goodFeaturesToTrack(cur_g_h, maxCorners=200, qualityLevel=0.015, minDistance=10)
        if pts0 is None or len(pts0) < 12:
            return None, False

        S = np.array([[sx, 0.0, 0.0], [0.0, sy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        S_inv = np.array([[1.0 / sx, 0.0, 0.0], [0.0, 1.0 / sy, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        ones = np.full((sh, sw), 255, dtype=np.uint8)
        warped_list: List[Any] = []
        valid_masks: List[Any] = []

        for ref_sm, ref_g_h in bg_refs_half:
            pts1, st, _err = cv2.calcOpticalFlowPyrLK(cur_g_h, ref_g_h, pts0, None, winSize=(19, 19), maxLevel=3)
            if pts1 is None or st is None:
                continue
            ok_m = st.ravel() == 1
            if int(np.count_nonzero(ok_m)) < 12:
                continue
            p_cur = pts0[ok_m].reshape(-1, 2)
            p_ref = pts1[ok_m].reshape(-1, 2)
            H_h, inliers = cv2.findHomography(p_ref, p_cur, cv2.RANSAC, 2.5, maxIters=500)
            if H_h is None or inliers is None or int(np.count_nonzero(inliers)) < 10:
                continue
            H_full = S @ H_h @ S_inv
            det = float(H_full[0, 0] * H_full[1, 1] - H_full[0, 1] * H_full[1, 0])
            if det < 0.45 or det > 2.20 or abs(float(H_full[2, 0])) > 0.002 or abs(float(H_full[2, 1])) > 0.002:
                continue
            w_img = cv2.warpPerspective(ref_sm, H_full, (sw, sh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            w_msk = cv2.warpPerspective(ones, H_full, (sw, sh), flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0) > 0
            if not np.any(w_msk):
                continue
            w_g = cv2.cvtColor(w_img, cv2.COLOR_BGR2GRAY)
            med_err = float(np.median(cv2.absdiff(cur_g, w_g)[w_msk]))
            if med_err > 10.0:
                continue
            warped_list.append(w_img)
            valid_masks.append(w_msk)

        if len(warped_list) < 3:
            return None, False
        bg_med = np.median(np.stack(warped_list, axis=0), axis=0).astype(np.uint8)
        valid_bg = np.sum(np.stack(valid_masks, axis=0), axis=0) >= max(3, len(warped_list) // 2)

        c_blur = cv2.GaussianBlur(cur_small, (3, 3), 0)
        b_blur = cv2.GaussianBlur(bg_med, (3, 3), 0)
        c_lab = cv2.cvtColor(c_blur, cv2.COLOR_BGR2LAB).astype(np.int16)
        b_lab = cv2.cvtColor(b_blur, cv2.COLOR_BGR2LAB).astype(np.int16)
        k5 = np.ones((5, 5), np.uint8)
        b_a_u8 = b_lab[:, :, 1].astype(np.uint8)
        b_b_u8 = b_lab[:, :, 2].astype(np.uint8)
        b_l_u8 = b_lab[:, :, 0].astype(np.uint8)
        da = np.maximum(
            0,
            np.maximum(
                cv2.erode(b_a_u8, k5).astype(np.int16) - c_lab[:, :, 1],
                c_lab[:, :, 1] - cv2.dilate(b_a_u8, k5).astype(np.int16),
            ),
        )
        db = np.maximum(
            0,
            np.maximum(
                cv2.erode(b_b_u8, k5).astype(np.int16) - c_lab[:, :, 2],
                c_lab[:, :, 2] - cv2.dilate(b_b_u8, k5).astype(np.int16),
            ),
        )
        dC = da + db
        dL_pos = np.maximum(0, c_lab[:, :, 0] - cv2.dilate(b_l_u8, k5).astype(np.int16))

        c_hsv = cv2.cvtColor(c_blur, cv2.COLOR_BGR2HSV).astype(np.int16)
        b_hsv = cv2.cvtColor(b_blur, cv2.COLOR_BGR2HSV).astype(np.int16)
        dS = np.maximum(0, c_hsv[:, :, 1] - cv2.dilate(b_hsv[:, :, 1].astype(np.uint8), k5).astype(np.int16))

        fg_chroma = valid_bg & ((dC >= 16) | (dL_pos >= 22) | ((dS >= 26) & (c_hsv[:, :, 2] >= 75)))
        fg_u8 = cv2.morphologyEx(fg_chroma.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        fg_ratio = float(np.mean(fg_u8 > 0))
        if fg_ratio < 0.0015 or fg_ratio > 0.55:
            return None, False
        return fg_u8, True
    except Exception:
        return None, False


def _merge_fg_athlete_candidates(
    frame: Any,
    base_det: Dict[str, Any],
    fg_mask: Any,
) -> Dict[str, Any]:
    """Fuse moving Lab-FG athlete detections (immune to matching-color floor mats) with static-suppressed base candidates."""
    if frame is None or fg_mask is None or base_det.get("roi_box") is None:
        return base_det
    try:
        import cv2
        import numpy as np

        x0, y0, rw, rh, w, h = base_det["roi_box"]
        sw, sh = int(base_det["sw"]), int(base_det["sh"])
        s_scale = float(base_det["s_scale"])
        s_area = s_scale * s_scale
        if fg_mask.shape[:2] != (sh, sw):
            fg_mask = cv2.resize(fg_mask, (sw, sh), interpolation=cv2.INTER_NEAREST)

        small = cv2.resize(frame[y0 : y0 + rh, x0 : x0 + rw], (sw, sh))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        w_raw = base_det["w_raw"]
        dark_mask = hsv[:, :, 2] < 92
        has_floor_mat = bool(base_det.get("has_floor_mat"))
        main_mat = base_det.get("main_court_mat")
        if main_mat is None:
            main_mat = base_det.get("mat_union")
        sb_box = base_det.get("sb_box")

        b_raw = cv2.inRange(hsv, (100, 100, 88), (138, 255, 250))
        r_raw = cv2.bitwise_or(
            cv2.inRange(hsv, (0, 108, 65), (12, 255, 255)),
            cv2.inRange(hsv, (164, 108, 65), (180, 255, 255)),
        )
        r_fg = cv2.bitwise_and(r_raw, fg_mask)
        b_fg = cv2.bitwise_and(b_raw, fg_mask)
        w_fg = cv2.bitwise_and(w_raw, fg_mask)

        if sb_box is not None:
            sx0, sy0, sx1, sy1 = sb_box
            if (sx1 - sx0) < w * 0.30 and sy1 <= int(h * 0.56):
                pad_px = max(10, int(round(w * 0.010)))
                mx0 = max(0, int(round((max(0, sx0 - pad_px) - x0) * (sw / float(max(1, rw))))))
                my0 = max(0, int(round((max(0, sy0 - pad_px) - y0) * (sh / float(max(1, rh))))))
                mx1 = min(sw, int(round((min(w, sx1 + pad_px) - x0) * (sw / float(max(1, rw))))))
                my1 = min(sh, int(round((min(h, sy1 + pad_px) - y0) * (sh / float(max(1, rh))))))
                if mx1 > mx0 and my1 > my0:
                    r_fg[my0:my1, mx0:mx1] = 0
                    b_fg[my0:my1, mx0:mx1] = 0
                    w_fg[my0:my1, mx0:mx1] = 0

        def _is_official_fg(lx: int, ty: int, bw: int, bh: int) -> bool:
            ly0 = min(sh - 1, ty + int(bh * 0.85))
            ly1 = min(sh, ty + int(bh * 2.30))
            lx0 = max(0, lx - int(bw * 0.25))
            lx1 = min(sw, lx + int(bw * 1.25))
            if ly1 <= ly0 + 2 or lx1 <= lx0 + 2:
                return False
            dr = float(np.mean(dark_mask[ly0:ly1, lx0:lx1]))
            wr_fg = float(np.mean(w_fg[ly0:ly1, lx0:lx1] > 0))
            dr_moving = float(np.mean(dark_mask[ly0:ly1, lx0:lx1] & (fg_mask[ly0:ly1, lx0:lx1] > 0)))
            if dr >= 0.24 and wr_fg < 0.14:
                if dr_moving >= 0.08 or float(np.mean(w_raw[ly0:ly1, lx0:lx1] > 0)) < 0.16:
                    return True
            return False

        def _extract_fg(pmask: Any) -> List[Dict[str, Any]]:
            kx = max(3, int(round(4 * s_scale)))
            ky = max(7, int(round(10 * s_scale)))
            m = cv2.morphologyEx(pmask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
            m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky)))
            nl, _, st_l, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
            cands: List[Dict[str, Any]] = []
            min_pix = max(10, int(round(10 * s_area)))
            min_wpix = max(12, int(round(14 * s_area)))
            for li in range(1, nl):
                lx = int(st_l[li, cv2.CC_STAT_LEFT])
                ty = int(st_l[li, cv2.CC_STAT_TOP])
                bw = int(st_l[li, cv2.CC_STAT_WIDTH])
                bh = int(st_l[li, cv2.CC_STAT_HEIGHT])
                if bw > int(sw * 0.18) or bh > int(sh * 0.52) or bh < int(6 * s_scale):
                    continue
                sub_m = pmask[ty : ty + bh, lx : lx + bw]
                pix = int(np.count_nonzero(sub_m))
                if pix < min_pix:
                    continue
                ys_p, xs_p = np.nonzero(sub_m)
                real_w = int(xs_p.max() - xs_p.min() + 1) if xs_p.size else 0
                real_h = int(ys_p.max() - ys_p.min() + 1) if ys_p.size else 0
                if real_w < int(4 * s_scale) or (real_w > real_h * 1.95 and real_h < int(13 * s_scale)):
                    continue
                if _is_official_fg(lx, ty, bw, bh):
                    continue
                wy0 = max(0, ty + int(bh * 0.15))
                wy1 = min(sh, ty + int(bh * 2.30))
                wx0 = max(0, lx - int(bw * 0.45))
                wx1 = min(sw, lx + int(bw * 1.45))
                wpix_fg = int(np.count_nonzero(w_fg[wy0:wy1, wx0:wx1]))
                if wpix_fg < min_wpix:
                    continue
                mat_mult = 1.0
                if has_floor_mat and main_mat is not None:
                    my_ft0 = min(sh - 1, ty + int(bh * 0.70))
                    my_ft1 = min(sh, ty + int(bh * 2.00))
                    mx_ft0 = max(0, lx - int(bw * 0.85))
                    mx_ft1 = min(sw, lx + int(bw * 1.85))
                    if my_ft1 > my_ft0 + 2 and mx_ft1 > mx_ft0 + 2:
                        on_mat_r = float(np.mean(main_mat[my_ft0:my_ft1, mx_ft0:mx_ft1] > 0))
                        if on_mat_r < 0.05:
                            continue
                        if on_mat_r < 0.15:
                            mat_mult = 0.45
                cx_n = (x0 + (lx + bw * 0.5) * (rw / float(sw))) / float(w)
                cy_n = (y0 + (ty + bh * 0.60) * (rh / float(sh))) / float(h)
                if cy_n < 0.28 or cy_n > 0.84 or cx_n < 0.04 or cx_n > 0.96:
                    continue
                head_y_n = (y0 + (ty + int(ys_p.min())) * (rh / float(sh))) / float(h) if ys_p.size else cy_n - 0.08
                bot_y_n = (y0 + (ty + int(ys_p.max())) * (rh / float(sh))) / float(h) if ys_p.size else cy_n + 0.06
                body_y_n = head_y_n * 0.35 + bot_y_n * 0.65
                prot_h_n = max(0.02, (real_h * (rh / float(sh))) / float(h))
                if has_floor_mat and cy_n >= 0.70 and (bot_y_n >= 0.79 or prot_h_n >= 0.23):
                    continue
                if has_floor_mat and cy_n >= 0.72:
                    mat_mult *= 0.15
                size_mult = min(1.8, max(0.45, prot_h_n / 0.10))
                cbias = max(0.45, 1.0 - abs(cx_n - 0.50) * 0.55)
                sc = (pix / s_area + 0.28 * min(wpix_fg / s_area, 300.0)) * cbias * mat_mult * size_mult
                cands.append({
                    "sc": float(sc),
                    "cx": float(cx_n),
                    "cy": float(cy_n),
                    "head_y": float(max(0.18, min(0.82, head_y_n))),
                    "body_y": float(max(0.22, min(0.86, body_y_n))),
                    "bot_y": float(max(0.26, min(0.90, bot_y_n))),
                    "prot_h": float(prot_h_n),
                    "fg": True,
                })
            cands.sort(key=lambda item: item["sc"], reverse=True)
            return cands[:6]

        fg_r = _extract_fg(r_fg)
        fg_b = _extract_fg(b_fg)

        def _merge(fg_list: List[Dict[str, Any]], base_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            out = list(fg_list)
            for bc in base_list:
                sx = max(0, min(sw - 1, int(round((bc["cx"] * w - x0) * sw / float(max(1, rw))))))
                sy = max(0, min(sh - 1, int(round((bc["cy"] * h - y0) * sh / float(max(1, rh))))))
                if has_floor_mat and main_mat is not None:
                    ph_px = max(6, int(float(bc.get("prot_h") or 0.12) * h * sh / float(max(1, rh))))
                    sy_ft0 = min(sh - 1, sy + int(ph_px * 0.30))
                    sy_ft1 = min(sh, sy_ft0 + max(14, int(ph_px * 1.10)))
                    if sy_ft1 > sy_ft0 + 2:
                        if float(np.mean(main_mat[sy_ft0:sy_ft1, max(0, sx - 14) : min(sw, sx + 14)] > 0)) < 0.05:
                            continue
                fg_ov = float(np.mean(fg_mask[max(0, sy - 14) : min(sh, sy + 14), max(0, sx - 12) : min(sw, sx + 12)] > 0))
                bc_copy = dict(bc)
                bc_copy["fg"] = False
                bc_copy["sc"] = float(bc["sc"]) * (0.05 if fg_ov < 0.08 else 0.35)
                if not any(abs(o["cx"] - bc_copy["cx"]) < 0.055 and abs(o["cy"] - bc_copy["cy"]) < 0.12 for o in out):
                    out.append(bc_copy)
            out.sort(key=lambda item: item["sc"], reverse=True)
            return out[:6]

        merged = dict(base_det)
        merged["red_cands"] = _merge(fg_r, base_det.get("red_cands") or [])
        merged["blue_cands"] = _merge(fg_b, base_det.get("blue_cands") or [])
        return merged
    except Exception:
        return base_det


def compute_dynamic_athlete_track(
    video_path: str,
    start_sec: float,
    duration: float,
    focus_athlete: str = "",
    anchor_hint: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    """Track competing Blue/Red athletes via court-anchored bidirectional gated tracking with gimbal smoothing."""
    default_out: Dict[str, Any] = {
        "track_points": [],
        "focus_x": 0.50,
        "focus_y": 0.54,
        "active_motion": 0.0,
        "min_pair_dist": 0.50,
        "median_prot_h": 0.15,
        "p90_pair_dx": 0.14,
    }
    if not video_path or not os.path.isfile(video_path) or duration <= 0.1:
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
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if w < 120 or h < 120:
                return default_out

            st_frame = max(0, int(round(max(0.0, float(start_sec)) * fps)))
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            total_dur_v = total_frames / fps if total_frames > 0 else 0.0
            y0_r, y1_r = int(h * 0.24), int(h * 0.88)
            x0_r, x1_r = int(w * 0.06), int(w * 0.94)
            rw_r, rh_r = x1_r - x0_r, y1_r - y0_r
            sw_r = min(640, max(320, rw_r))
            sh_r = max(80, int(round(sw_r * rh_r / float(max(1, rw_r)))))
            sw_h = max(160, sw_r // 2)
            sh_h = max(80, sh_r // 2)

            # Pre-sample background reference frames once per cut for homography-aligned Lab FG rescue
            bg_refs_half: List[Tuple[Any, Any]] = []
            if total_dur_v >= float(duration) + 2.5:
                mid_t = max(0.0, float(start_sec)) + float(duration) * 0.5
                max_t = max(0.0, (total_frames - 1) / max(1.0, fps))
                for off_bg in (-5.5, -4.0, -2.8, -1.8, -1.0, 1.0, 1.8, 2.8, 4.0, 5.5):
                    ts_bg = mid_t + off_bg
                    if 0.0 <= ts_bg <= max_t:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, int(round(ts_bg * fps)))
                        ok_bg, fr_bg = cap.read()
                        if ok_bg and fr_bg is not None:
                            sm_bg = cv2.resize(fr_bg[y0_r:y1_r, x0_r:x1_r], (sw_r, sh_r))
                            g_h_bg = cv2.resize(cv2.cvtColor(sm_bg, cv2.COLOR_BGR2GRAY), (sw_h, sh_h))
                            bg_refs_half.append((sm_bg, g_h_bg))

            cap.set(cv2.CAP_PROP_POS_FRAMES, st_frame)
            step_frames = max(1, int(round(fps * 0.25)))  # ~4 fps
            end_offset = max(step_frames, int(round(float(duration) * fps)))
            norm_focus = str(focus_athlete or "").strip().lower()

            frames_data: List[Tuple[float, Dict[str, Any]]] = []
            prev_gray = None
            motion_vals: List[float] = []
            sb_cached: Optional[Tuple[int, int, int, int]] = None
            sample_idx = 0

            f_idx = 0
            while f_idx <= end_offset:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if f_idx % step_frames == 0:
                    t_rel = round(f_idx / fps, 3)
                    g_small = cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY)
                    diff_map = cv2.absdiff(g_small, prev_gray) if prev_gray is not None else None
                    if diff_map is not None:
                        motion_vals.append(float(np.mean(diff_map > 20) * 100.0))
                    prev_gray = g_small

                    use_sb_cache = sb_cached if (sample_idx % 8 != 0) else None
                    det = _detect_athlete_candidates_in_frame(frame, sb_box_cached=use_sb_cache)
                    if len(bg_refs_half) >= 3:
                        cur_sm = cv2.resize(frame[y0_r:y1_r, x0_r:x1_r], (sw_r, sh_r))
                        fg_mask, has_fg = _compute_homography_shadow_free_fg(cur_sm, bg_refs_half)
                        if has_fg and fg_mask is not None:
                            det = _merge_fg_athlete_candidates(frame, det, fg_mask)
                    if det.get("sb_box") is not None:
                        sb_cached = det["sb_box"]
                    sb_y_bot_n = det.get("sb_y_bot_n")

                    for key in ("red_cands", "blue_cands"):
                        for c in det.get(key) or []:
                            mot = 0.0
                            if diff_map is not None:
                                gx = int(c["cx"] * 320)
                                gy = int(c["cy"] * 180)
                                patch = diff_map[max(0, gy - 12) : min(180, gy + 12), max(0, gx - 12) : min(320, gx + 12)]
                                if patch.size:
                                    mot = float(np.mean(patch > 18))
                            c["mot"] = mot
                            # Suppress stationary waiting athletes sitting behind a high wall-mounted scorer's table
                            if sb_y_bot_n is not None and sb_y_bot_n <= 0.40 and c["cy"] < sb_y_bot_n - 0.01 and mot < 0.025:
                                c["sc"] *= 0.35
                    frames_data.append((t_rel, det))
                    sample_idx += 1
                f_idx += 1

            if not frames_data:
                return default_out

            # Step 1: Collect best valid (red, blue) active pair per frame to find dominant main-court anchor
            all_pairs: List[Tuple[int, float, float, float, Dict[str, Any], Dict[str, Any]]] = []
            for fi, (_t_rel, det) in enumerate(frames_data):
                rc = det.get("red_cands") or []
                bc = det.get("blue_cands") or []
                has_fg_frame = any("fg" in c for c in rc[:4]) or any("fg" in c for c in bc[:4])
                best_p = None
                best_psc = -1.0
                for rd in rc[:4]:
                    for bd in bc[:4]:
                        dx = abs(rd["cx"] - bd["cx"])
                        dy = abs(rd["cy"] - bd["cy"])
                        if dx > 0.34 or dy > 0.12:
                            continue
                        # Reject pairing a fighting hero with a stationary adjacent-court table banner at frame edge
                        if dx > 0.22:
                            opp_c = bd if norm_focus == "red" else (rd if norm_focus == "blue" else None)
                            if opp_c is not None and (opp_c["cx"] < 0.14 or opp_c["cx"] > 0.86) and opp_c["cy"] < 0.48 and float(opp_c.get("mot") or 0.0) < 0.12:
                                continue
                        ph_r = max(0.02, float(rd.get("prot_h") or 0.10))
                        ph_b = max(0.02, float(bd.get("prot_h") or 0.10))
                        if max(ph_r, ph_b) > min(ph_r, ph_b) * 2.6:
                            continue
                        mx = (rd["cx"] + bd["cx"]) * 0.5
                        my = (rd["cy"] + bd["cy"]) * 0.5
                        if has_fg_frame:
                            fg_b = 2.2 if (rd.get("fg") and bd.get("fg")) else (1.1 if (rd.get("fg") or bd.get("fg")) else 0.25)
                        else:
                            fg_b = 1.0
                        prox_b = max(0.50, 1.35 - 1.45 * dx)
                        mot_b = 1.0 + 8.0 * min(0.35, float(rd.get("mot") or 0.0) + float(bd.get("mot") or 0.0))
                        cbias = max(0.45, 1.0 - abs(mx - 0.50) * 0.55)
                        psc = (rd["sc"] + bd["sc"]) * prox_b * fg_b * mot_b * cbias
                        if psc > best_psc:
                            best_psc = psc
                            best_p = (fi, mx, my, psc, rd, bd)
                if best_p is not None:
                    all_pairs.append(best_p)

            hint_xy: Optional[Tuple[float, float]] = (
                (float(anchor_hint[0]), float(anchor_hint[1]))
                if (
                    anchor_hint is not None
                    and len(anchor_hint) >= 2
                    and 0.10 <= float(anchor_hint[0]) <= 0.90
                    and 0.25 <= float(anchor_hint[1]) <= 0.80
                )
                else None
            )
            anchor_x, anchor_y = hint_xy if hint_xy is not None else (0.50, 0.52)
            seed_fi = 0
            if all_pairs:
                pool_pairs = all_pairs
                if hint_xy is not None:
                    near_hint = [p for p in all_pairs if abs(p[1] - hint_xy[0]) <= 0.26 and abs(p[2] - hint_xy[1]) <= 0.16]
                    if near_hint:
                        pool_pairs = [
                            (p[0], p[1], p[2], p[3] / (0.25 + abs(p[1] - hint_xy[0]) + abs(p[2] - hint_xy[1])), p[4], p[5])
                            for p in near_hint
                        ]
                best_w = -1.0
                best_cluster: List[Tuple[int, float, float, float, Dict[str, Any], Dict[str, Any]]] = []
                for p in pool_pairs:
                    cx0, cy0 = p[1], p[2]
                    near = [q for q in pool_pairs if abs(q[1] - cx0) <= 0.18 and abs(q[2] - cy0) <= 0.10]
                    cw = sum(q[3] for q in near)
                    if cw > best_w:
                        best_w = cw
                        best_cluster = near
                        anchor_x = sum(q[1] * q[3] for q in near) / cw
                        anchor_y = sum(q[2] * q[3] for q in near) / cw
                if best_cluster:
                    best_seed = max(
                        best_cluster,
                        key=lambda q: q[3] / (0.08 + abs(q[1] - anchor_x) + abs(q[2] - anchor_y)),
                    )
                    seed_fi = best_seed[0]
            else:
                # Single-athlete fallback cluster (e.g. wide separation or solo athlete visible)
                single_pts: List[Tuple[int, float, float, float]] = []
                for fi, (_t_rel, det) in enumerate(frames_data):
                    if norm_focus == "blue":
                        c_list = det.get("blue_cands") or []
                    elif norm_focus == "red":
                        c_list = det.get("red_cands") or []
                    else:
                        c_list = (det.get("blue_cands") or []) + (det.get("red_cands") or [])
                    if c_list:
                        top_c = c_list[0]
                        sc_s = top_c["sc"] * (1.0 + 4.0 * min(0.35, float(top_c.get("mot") or 0.0)))
                        single_pts.append((fi, top_c["cx"], top_c["cy"], sc_s))
                if not single_pts and norm_focus in ("blue", "red"):
                    opp_key = "red_cands" if norm_focus == "blue" else "blue_cands"
                    for fi, (_t_rel, det) in enumerate(frames_data):
                        c_list = det.get(opp_key) or []
                        if c_list:
                            top_c = c_list[0]
                            single_pts.append((fi, top_c["cx"], top_c["cy"], top_c["sc"]))
                if single_pts:
                    pool_s = single_pts
                    if hint_xy is not None:
                        near_s_hint = [p for p in single_pts if abs(p[1] - hint_xy[0]) <= 0.26 and abs(p[2] - hint_xy[1]) <= 0.16]
                        if near_s_hint:
                            pool_s = [
                                (p[0], p[1], p[2], p[3] / (0.25 + abs(p[1] - hint_xy[0]) + abs(p[2] - hint_xy[1])))
                                for p in near_s_hint
                            ]
                    best_w = -1.0
                    best_s_cluster: List[Tuple[int, float, float, float]] = []
                    for sp in pool_s:
                        near_s = [q for q in pool_s if abs(q[1] - sp[1]) <= 0.18 and abs(q[2] - sp[2]) <= 0.10]
                        cw = sum(q[3] for q in near_s)
                        if cw > best_w:
                            best_w = cw
                            best_s_cluster = near_s
                            anchor_x = sum(q[1] * q[3] for q in near_s) / cw
                            anchor_y = sum(q[2] * q[3] for q in near_s) / cw
                    if best_s_cluster:
                        best_seed_s = max(
                            best_s_cluster,
                            key=lambda q: q[3] / (0.08 + abs(q[1] - anchor_x) + abs(q[2] - anchor_y)),
                        )
                        seed_fi = best_seed_s[0]

            # Step 2: Bidirectional gated tracking from seed_fi
            n_f = len(frames_data)
            picked: List[Optional[Tuple[float, float]]] = [None] * n_f
            pair_dists: List[float] = []
            prot_hs: List[float] = []

            def _pick_at(fi: int, ref_x: float, ref_y: float, miss_streak: int, strict_init: bool = False) -> Optional[Tuple[float, float]]:
                det = frames_data[fi][1]
                rc_p = det.get("red_cands") or []
                bc_p = det.get("blue_cands") or []
                has_fg_frame = any("fg" in c for c in rc_p[:4]) or any("fg" in c for c in bc_p[:4])
                gate_x = 0.15 if strict_init else min(0.46, 0.17 + miss_streak * 0.065)
                gate_y = 0.12 if strict_init else min(0.24, 0.13 + miss_streak * 0.025)
                best_pair = None
                best_sc = -1.0
                for rd in rc_p[:4]:
                    for bd in bc_p[:4]:
                        dx = abs(rd["cx"] - bd["cx"])
                        dy = abs(rd["cy"] - bd["cy"])
                        if dx > 0.34 or dy > 0.12:
                            continue
                        if dx > 0.22:
                            opp_c = bd if norm_focus == "red" else (rd if norm_focus == "blue" else None)
                            if opp_c is not None and (opp_c["cx"] < 0.14 or opp_c["cx"] > 0.86) and opp_c["cy"] < 0.48 and float(opp_c.get("mot") or 0.0) < 0.12:
                                continue
                        mx = (rd["cx"] + bd["cx"]) * 0.5
                        my = (rd["cy"] + bd["cy"]) * 0.5
                        if abs(mx - ref_x) > gate_x or abs(my - ref_y) > gate_y:
                            continue
                        dist_ref = abs(mx - ref_x) + abs(my - ref_y)
                        if has_fg_frame:
                            fg_b = 2.2 if (rd.get("fg") and bd.get("fg")) else (1.1 if (rd.get("fg") or bd.get("fg")) else 0.25)
                        else:
                            fg_b = 1.0
                        prox_b = max(0.55, 1.35 - 1.45 * dx)
                        mot_b = 1.0 + 3.5 * min(0.35, float(rd.get("mot") or 0.0) + float(bd.get("mot") or 0.0))
                        sc = (rd["sc"] + bd["sc"]) * prox_b * fg_b * mot_b / (0.10 + dist_ref)
                        if sc > best_sc:
                            best_sc = sc
                            best_pair = (rd, bd)
                if best_pair is not None:
                    rd, bd = best_pair
                    dx = abs(rd["cx"] - bd["cx"])
                    pair_dists.append(dx)
                    prot_hs.append((float(rd.get("prot_h") or 0.12) + float(bd.get("prot_h") or 0.12)) * 0.5)
                    w_h = 0.56 if dx <= 0.165 else max(0.50, 0.56 - (dx - 0.165) * 0.60)
                    if norm_focus == "blue":
                        return (bd["cx"] * w_h + rd["cx"] * (1.0 - w_h), bd["cy"] * 0.54 + rd["cy"] * 0.46)
                    if norm_focus == "red":
                        return (rd["cx"] * w_h + bd["cx"] * (1.0 - w_h), rd["cy"] * 0.54 + bd["cy"] * 0.46)
                    return ((bd["cx"] + rd["cx"]) * 0.5, (bd["cy"] + rd["cy"]) * 0.5)
                if norm_focus == "blue":
                    hero_list = bc_p
                elif norm_focus == "red":
                    hero_list = rc_p
                else:
                    hero_list = bc_p + rc_p
                best_h = None
                best_hsc = -1.0
                for hc in hero_list:
                    dx_h = abs(hc["cx"] - ref_x)
                    dy_h = abs(hc["cy"] - ref_y)
                    mot_h = float(hc.get("mot") or 0.0)
                    # Allow fast-charging hero re-acquisition across court after >=2 missed frames
                    allow_reacq = (not strict_init and miss_streak >= 2 and mot_h >= 0.025 and dx_h <= 0.50 and dy_h <= 0.24)
                    if (dx_h <= gate_x and dy_h <= gate_y) or allow_reacq:
                        fg_mult = 2.0 if hc.get("fg") else (0.3 if has_fg_frame else 1.0)
                        sc = hc["sc"] * fg_mult * (1.0 + 4.5 * min(0.35, mot_h)) / (0.10 + dx_h)
                        if sc > best_hsc:
                            best_hsc = sc
                            best_h = hc
                if best_h is not None:
                    prot_hs.append(float(best_h.get("prot_h") or 0.12))
                    return (float(best_h["cx"]), float(best_h["cy"]))
                return None

            p0 = _pick_at(seed_fi, anchor_x, anchor_y, 0, strict_init=True)
            if p0 is None:
                p0 = _pick_at(seed_fi, anchor_x, anchor_y, 4, strict_init=False)
            if p0 is not None:
                picked[seed_fi] = p0

            lx, ly = picked[seed_fi] if picked[seed_fi] is not None else (anchor_x, anchor_y)
            ms = 0
            for fi in range(seed_fi + 1, n_f):
                p = _pick_at(fi, lx, ly, ms)
                if p is not None:
                    picked[fi] = p
                    lx, ly = p
                    ms = 0
                else:
                    ms += 1

            lx, ly = picked[seed_fi] if picked[seed_fi] is not None else (anchor_x, anchor_y)
            ms = 0
            for fi in range(seed_fi - 1, -1, -1):
                p = _pick_at(fi, lx, ly, ms)
                if p is not None:
                    picked[fi] = p
                    lx, ly = p
                    ms = 0
                else:
                    ms += 1

            valid_indices = [i for i, p in enumerate(picked) if p is not None]
            if not valid_indices:
                if hint_xy is not None:
                    hx_r, hy_r = round(hint_xy[0], 3), round(hint_xy[1], 3)
                    return {
                        "track_points": [[0.0, hx_r, hy_r], [round(max(0.2, float(duration)), 2), hx_r, hy_r]],
                        "focus_x": hx_r,
                        "focus_y": hy_r,
                        "active_motion": round(sum(motion_vals) / float(max(1, len(motion_vals))), 2) if motion_vals else 0.0,
                        "min_pair_dist": 0.50,
                        "median_prot_h": 0.15,
                        "p90_pair_dx": 0.14,
                    }
                # Only fall back to opponent-only detections if hero was NEVER seen across the whole cut
                if norm_focus in ("blue", "red"):
                    opp_key = "red_cands" if norm_focus == "blue" else "blue_cands"
                    for fi, (_t_rel, det) in enumerate(frames_data):
                        opp_list = det.get(opp_key) or []
                        if opp_list:
                            picked[fi] = (float(opp_list[0]["cx"]), float(opp_list[0]["cy"]))
                    valid_indices = [i for i, p in enumerate(picked) if p is not None]
                if not valid_indices:
                    return default_out

            # Step 3: Linear interpolation + 5-sample median + Gaussian smooth + deadzone gimbal clamp
            ts = [frames_data[i][0] for i in range(n_f)]
            xs: List[float] = []
            ys: List[float] = []
            for i in range(n_f):
                if picked[i] is not None:
                    xs.append(float(picked[i][0]))  # type: ignore[index]
                    ys.append(float(picked[i][1]))  # type: ignore[index]
                else:
                    left_i = max((vi for vi in valid_indices if vi < i), default=None)
                    right_i = min((vi for vi in valid_indices if vi > i), default=None)
                    if left_i is not None and right_i is not None:
                        frac = (i - left_i) / float(right_i - left_i)
                        xs.append(float(picked[left_i][0]) * (1.0 - frac) + float(picked[right_i][0]) * frac)  # type: ignore[index]
                        ys.append(float(picked[left_i][1]) * (1.0 - frac) + float(picked[right_i][1]) * frac)  # type: ignore[index]
                    elif left_i is not None:
                        xs.append(float(picked[left_i][0]))  # type: ignore[index]
                        ys.append(float(picked[left_i][1]))  # type: ignore[index]
                    else:
                        xs.append(float(picked[right_i][0]))  # type: ignore[index]
                        ys.append(float(picked[right_i][1]))  # type: ignore[index]

            n_s = len(xs)
            if n_s >= 3:
                med_x = [sorted(xs[max(0, i - 2) : min(n_s, i + 3)])[len(xs[max(0, i - 2) : min(n_s, i + 3)]) // 2] for i in range(n_s)]
                med_y = [sorted(ys[max(0, i - 2) : min(n_s, i + 3)])[len(ys[max(0, i - 2) : min(n_s, i + 3)]) // 2] for i in range(n_s)]
            else:
                med_x, med_y = xs, ys

            sm_x: List[float] = []
            sm_y: List[float] = []
            for i in range(n_s):
                wsum = xsum = ysum = 0.0
                for j in range(max(0, i - 2), min(n_s, i + 3)):
                    gw = float(np.exp(-0.5 * ((j - i) / 1.05) ** 2))
                    wsum += gw
                    xsum += med_x[j] * gw
                    ysum += med_y[j] * gw
                sm_x.append(xsum / wsum)
                sm_y.append(ysum / wsum)

            clamped_x = [max(0.10, min(0.90, sm_x[0]))]
            clamped_y = [max(0.30, min(0.72, sm_y[0]))]
            dead_x, dead_y = 0.015, 0.022
            max_dx_per_s, max_dy_per_s = 0.55, 0.14
            for i in range(1, n_s):
                dt = max(0.05, ts[i] - ts[i - 1])
                err_x = sm_x[i] - clamped_x[-1]
                err_y = sm_y[i] - clamped_y[-1]
                err_x = 0.0 if abs(err_x) <= dead_x else float(np.sign(err_x) * (abs(err_x) - dead_x))
                err_y = 0.0 if abs(err_y) <= dead_y else float(np.sign(err_y) * (abs(err_y) - dead_y))
                dx = max(-max_dx_per_s * dt, min(max_dx_per_s * dt, err_x))
                dy = max(-max_dy_per_s * dt, min(max_dy_per_s * dt, err_y))
                clamped_x.append(max(0.10, min(0.90, clamped_x[-1] + dx)))
                clamped_y.append(max(0.30, min(0.72, clamped_y[-1] + dy)))

            pts = [[round(ts[i], 2), round(clamped_x[i], 3), round(clamped_y[i], 3)] for i in range(n_s)]
            avg_x = round(sum(clamped_x) / float(len(clamped_x)), 3)
            avg_y = round(sum(clamped_y) / float(len(clamped_y)), 3)
            mot_avg = round(sum(motion_vals) / float(max(1, len(motion_vals))), 2) if motion_vals else 0.0
            min_dist = round(min(pair_dists), 3) if pair_dists else 0.50
            med_prot_h = round(float(np.median(prot_hs)), 3) if prot_hs else 0.15
            p90_pair_dx = round(float(np.percentile(pair_dists, 90)), 3) if pair_dists else 0.14
            return {
                "track_points": pts,
                "focus_x": avg_x,
                "focus_y": avg_y,
                "active_motion": mot_avg,
                "min_pair_dist": min_dist,
                "median_prot_h": med_prot_h,
                "p90_pair_dx": p90_pair_dx,
            }
        finally:
            cap.release()
    except Exception:
        return default_out


def _scan_match_activity_timeline(
    video_path: str,
    total_dur: float,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
) -> Dict[str, Any]:
    """Fast sequential FFmpeg pipe scan (2fps, 320x180) returning per-0.5s mat activity & clash peaks."""
    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, float(window_end))
    empty_res: Dict[str, Any] = {"timeline": [], "clash_peaks": [], "ceremony_peak": None}
    if not video_path or not os.path.isfile(video_path) or (w_en - w_st) < 4.0:
        return empty_res
    try:
        import cv2
        import numpy as np

        ffmpeg = find_ffmpeg()
        W, H = 320, 180
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
        if w_st > 0.05:
            cmd.extend(["-ss", f"{w_st:.2f}"])
        if w_en < total_dur - 0.25:
            cmd.extend(["-t", f"{w_en - w_st:.2f}"])
        cmd.extend([
            "-i", video_path,
            "-vf", f"fps=2,scale={W}:{H}",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
        ])
        proc = run_subprocess_safe(cmd, capture_output=True, text=False, timeout=45)
        raw = proc.stdout or b""
        frame_size = W * H * 3
        n_frames = len(raw) // frame_size
        if n_frames < 4:
            return empty_res

        frames = np.frombuffer(raw[: n_frames * frame_size], dtype=np.uint8).reshape((n_frames, H, W, 3))
        audio_rms = _sample_audio_rms_per_sec(video_path, max_scan_sec=min(total_dur, w_en + 1.0))
        a_norm_list = _normalize_series(audio_rms) if audio_rms else []

        prev_gray_mat = None
        prev_gray_full = None
        timeline: List[Dict[str, Any]] = []
        for i in range(n_frames):
            t_abs = round(w_st + i * 0.5, 2)
            # Inner mat ROI below white "대련경기1코트" banner (rows 58..158)
            mat = frames[i, 58:158, 30:290]
            gray_mat = cv2.cvtColor(mat, cv2.COLOR_BGR2GRAY)
            gray_full = cv2.cvtColor(frames[i], cv2.COLOR_BGR2GRAY)
            if prev_gray_mat is not None and prev_gray_full is not None:
                mat_mot = float(np.mean(cv2.absdiff(gray_mat, prev_gray_mat) > 22) * 100.0)
                diff_full = cv2.absdiff(gray_full, prev_gray_full)
                top_b = float(np.mean(diff_full[:25, :] > 22) * 100.0)
                left_b = float(np.mean(diff_full[:, :32] > 22) * 100.0)
                right_b = float(np.mean(diff_full[:, 288:] > 22) * 100.0)
                border_mot = (top_b + left_b + right_b) / 3.0
                eff_mot = max(0.0, mat_mot - 0.75 * max(0.0, border_mot - 8.0))
            else:
                mat_mot = 0.0
                border_mot = 0.0
                eff_mot = 0.0
            prev_gray_mat = gray_mat
            prev_gray_full = gray_full

            hsv = cv2.cvtColor(mat, cv2.COLOR_BGR2HSV)
            white_mask = (hsv[:, :, 1] < 58) & (hsv[:, :, 2] > 165)
            _, xs = np.where(white_mask)
            w_cnt = int(len(xs))
            span = float(np.percentile(xs, 90) - np.percentile(xs, 10)) / float(mat.shape[1]) if w_cnt > 40 else 1.0
            a_idx = min(len(a_norm_list) - 1, max(0, int(t_abs))) if a_norm_list else 0
            rms_norm = float(a_norm_list[a_idx]) if a_norm_list else 0.3
            is_valid_mat = (border_mot <= 28.0) and (eff_mot < 42.0) and (w_cnt >= 60)
            closeness = max(0.0, 1.0 - min(1.0, span / 0.85))
            clash_score = (0.50 * min(1.0, eff_mot / 22.0) + 0.30 * rms_norm + 0.20 * closeness) if is_valid_mat else 0.0
            timeline.append({
                "t": t_abs,
                "mot_pct": round(eff_mot, 2),
                "span": round(span, 3),
                "rms_norm": round(rms_norm, 3),
                "score": round(clash_score, 4),
            })

        act_start = w_st + (4.0 if (w_en - w_st) >= 30.0 else 1.0)
        action_bound = max(act_start + 2.0, w_en - 8.0)
        cands = [row for row in timeline if act_start <= row["t"] <= action_bound and row["score"] >= 0.38]
        # Stratify clash peaks evenly across early/mid/late thirds (up to 5 per third, max 16 total)
        third_span = max(1.0, (action_bound - act_start) / 3.0)
        peaks: List[float] = []
        for bi in range(3):
            b_lo = act_start + bi * third_span
            b_hi = action_bound + 0.1 if bi == 2 else (act_start + (bi + 1) * third_span)
            b_cands = [r for r in cands if b_lo <= r["t"] < b_hi]
            b_cands.sort(key=lambda r: r["score"], reverse=True)
            added_b = 0
            for c in b_cands:
                if added_b >= 5 or len(peaks) >= 16:
                    break
                if all(abs(c["t"] - pk) >= 5.0 for pk in peaks):
                    peaks.append(float(c["t"]))
                    added_b += 1
        if len(peaks) < 16:
            cands.sort(key=lambda r: r["score"], reverse=True)
            for c in cands:
                if len(peaks) >= 16:
                    break
                if all(abs(c["t"] - pk) >= 5.0 for pk in peaks):
                    peaks.append(float(c["t"]))
        peaks.sort()

        ceremony_peak: Optional[float] = None
        if (w_en - w_st) >= 30.0:
            # Prefer final mutual bow window (last ~6s) so we don't freeze on an opponent's arm-raise
            bow_rows = [row for row in timeline if max(w_st, w_en - 6.0) <= row["t"] <= w_en - 1.0]
            if bow_rows:
                ceremony_peak = float(round((max(w_st, w_en - 6.0) + (w_en - 1.0)) * 0.5, 2))
            else:
                end_rows = [row for row in timeline if max(w_st, w_en - 12.0) <= row["t"] <= w_en - 1.5]
                if end_rows:
                    ceremony_peak = float(max(end_rows, key=lambda r: r["rms_norm"])["t"])

        return {"timeline": timeline, "clash_peaks": peaks, "ceremony_peak": ceremony_peak}
    except Exception:
        return empty_res


def _detect_scoreboard_candidates_in_frame(frame: Any) -> List[Tuple[float, Tuple[int, int, int, int]]]:
    """Return scored digital scoreboard monitor candidates [(score, (x0, y0, x1, y1))] via integral-image Red-Blue seam + dark/navy bezel matching."""
    try:
        import cv2
        import numpy as np

        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        if fw < 160 or fh < 120:
            return []
        sw = 640
        sh = max(60, int(round(sw * fh / float(fw))))
        sm = cv2.resize(frame, (sw, sh))
        hsv = cv2.cvtColor(sm, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

        # Support BOTH dark LED scoreboards (V=40..200) and bright LCD/TV scoreboards (V=200..255, pink-red S>=52)
        r_px = (((H <= 15) | (H >= 155)) & (S >= 52) & (V >= 40))
        b_px = ((H >= 88) & (H <= 140) & (S >= 70) & (V >= 40))
        # Official Hapkido monitor header/footer bars are EITHER charcoal/black OR dark-navy (H=95..142, V<142)
        bezel_px = ((V < 115) & (S < 150)) | ((V < 142) & (H >= 95) & (H <= 142))
        # Bright floor-mat colors (prevents bright red/blue mats without dark bezel from matching)
        bright_mat_px = (
            (((H <= 15) | (H >= 155)) & (S >= 70) & (V >= 145))
            | ((H >= 92) & (H <= 122) & (S >= 80) & (V >= 155))
        )

        ii_r = cv2.integral(r_px.astype(np.uint8))
        ii_b = cv2.integral(b_px.astype(np.uint8))
        ii_d = cv2.integral(bezel_px.astype(np.uint8))
        ii_m = cv2.integral(bright_mat_px.astype(np.uint8))

        raw_cands: List[Tuple[float, Tuple[int, int, int, int]]] = []
        # Half-widths in 640px space: distant small TVs (~13px half = 26px wide) up to full zoom-in (~116px half = 232px wide)
        scales = (13, 18, 24, 32, 44, 60, 84, 116)
        sx = fw / float(sw)
        sy = fh / float(sh)

        for hw in scales:
            hh = max(4, int(round(hw * 0.28)))
            st_x = max(2, hw // 6)
            x_min = max(hw + 2, int(sw * 0.03))
            x_max = min(sw - hw - 2, int(sw * 0.97))
            if x_max <= x_min:
                continue
            xs = np.arange(x_min, x_max, st_x)
            if xs.size == 0:
                continue

            for aspect_h in (0.64, 0.88):
                ph = max(7, int(round(hw * aspect_h)))
                st_y = max(2, ph // 5)
                y_min = max(hh + 1, int(sh * 0.02))
                y_max = min(sh - ph - hh - 1, int(sh * (0.58 if hw <= 44 else 0.90)))
                if y_max <= y_min:
                    continue
                ys = np.arange(y_min, y_max, st_y)
                if ys.size == 0:
                    continue

                gx, gy = np.meshgrid(xs, ys)
                gap = max(1, int(round(hw * 0.07)))
                lx0, lx1 = gx - hw, gx - gap
                rx0, rx1 = gx + gap, gx + hw
                py0, py1 = gy, gy + ph
                l_area = float(max(1, (hw - gap) * ph))

                l_r = (ii_r[py1, lx1] - ii_r[py0, lx1] - ii_r[py1, lx0] + ii_r[py0, lx0]) / l_area
                r_b = (ii_b[py1, rx1] - ii_b[py0, rx1] - ii_b[py1, rx0] + ii_b[py0, rx0]) / l_area
                l_b = (ii_b[py1, lx1] - ii_b[py0, lx1] - ii_b[py1, lx0] + ii_b[py0, lx0]) / l_area
                r_r = (ii_r[py1, rx1] - ii_r[py0, rx1] - ii_r[py1, rx0] + ii_r[py0, rx0]) / l_area

                hy0, hy1 = gy - hh, gy
                fy0, fy1 = gy + ph, gy + ph + hh
                bf_area = float(max(1, (2 * hw) * hh))
                hdr_d = (ii_d[hy1, rx1] - ii_d[hy0, rx1] - ii_d[hy1, lx0] + ii_d[hy0, lx0]) / bf_area
                ftr_d = (ii_d[fy1, rx1] - ii_d[fy0, rx1] - ii_d[fy1, lx0] + ii_d[fy0, lx0]) / bf_area
                hdr_m = (ii_m[hy1, rx1] - ii_m[hy0, rx1] - ii_m[hy1, lx0] + ii_m[hy0, lx0]) / bf_area
                ftr_m = (ii_m[fy1, rx1] - ii_m[fy0, rx1] - ii_m[fy1, lx0] + ii_m[fy0, lx0]) / bf_area

                half_bf = float(max(1, hw * hh))
                hdr_dl = (ii_d[hy1, gx] - ii_d[hy0, gx] - ii_d[hy1, lx0] + ii_d[hy0, lx0]) / half_bf
                hdr_dr = (ii_d[hy1, rx1] - ii_d[hy0, rx1] - ii_d[hy1, gx] + ii_d[hy0, gx]) / half_bf
                ftr_dl = (ii_d[fy1, gx] - ii_d[fy0, gx] - ii_d[fy1, lx0] + ii_d[fy0, lx0]) / half_bf
                ftr_dr = (ii_d[fy1, rx1] - ii_d[fy0, rx1] - ii_d[fy1, gx] + ii_d[fy0, gx]) / half_bf

                valid = (
                    (l_r >= 0.38)
                    & (r_b >= 0.38)
                    & (l_b < l_r * 0.28)
                    & (r_r < r_b * 0.28)
                    & (hdr_d >= 0.28)
                    & (ftr_d >= 0.26)
                    & ((hdr_d + ftr_d) >= 0.68)
                    & (np.minimum(hdr_dl, hdr_dr) >= 0.18)
                    & (np.minimum(ftr_dl, ftr_dr) >= 0.15)
                    & (hdr_m < 0.42)
                    & (ftr_m < 0.42)
                )
                if not np.any(valid):
                    continue

                purity = np.sqrt(np.maximum(0.0, l_r * r_b))
                bezel_q = 0.50 + hdr_d + ftr_d - 0.65 * (hdr_m + ftr_m)
                ar_w = 1.06 if aspect_h < 0.75 else 0.96
                scores = np.where(valid, purity * np.maximum(0.1, bezel_q) * (hw ** 0.25) * ar_w, 0.0)
                flat_idx = int(np.argmax(scores))
                best_s = float(scores.flat[flat_idx])
                if best_s <= 0.0:
                    continue
                ri, ci = divmod(flat_idx, scores.shape[1])
                bx_c, by_c = int(gx[ri, ci]), int(gy[ri, ci])
                px0 = max(0, int(round((bx_c - hw * 1.15) * sx)))
                py0 = max(0, int(round((by_c - hh * 1.30) * sy)))
                px1 = min(fw, int(round((bx_c + hw * 1.15) * sx)))
                py1 = min(fh, int(round((by_c + ph + hh * 1.30) * sy)))
                if (px1 - px0) >= 20 and (py1 - py0) >= 14:
                    raw_cands.append((best_s, (px0, py0, px1, py1)))

        if not raw_cands:
            return []
        raw_cands.sort(key=lambda item: item[0], reverse=True)
        # Non-maximum suppression (IoU > 0.35 deduplication)
        kept: List[Tuple[float, Tuple[int, int, int, int]]] = []
        for sc_c, bb_c in raw_cands:
            cx0, cy0, cx1, cy1 = bb_c
            area_c = max(1, (cx1 - cx0) * (cy1 - cy0))
            dup = False
            for _sk, kb in kept:
                ix0, iy0 = max(cx0, kb[0]), max(cy0, kb[1])
                ix1, iy1 = min(cx1, kb[2]), min(cy1, kb[3])
                if ix1 > ix0 and iy1 > iy0:
                    inter = (ix1 - ix0) * (iy1 - iy0)
                    area_k = max(1, (kb[2] - kb[0]) * (kb[3] - kb[1]))
                    if inter / float(area_c + area_k - inter) > 0.35:
                        dup = True
                        break
            if not dup:
                kept.append((sc_c, bb_c))
            if len(kept) >= 5:
                break
        return kept
    except Exception:
        return []


def _detect_scoreboard_bbox_in_frame(frame: Any) -> Optional[Tuple[int, int, int, int]]:
    """Locate a digital tournament scoreboard monitor (dark LED or bright TV red+blue inside dark/navy bezel), immune to gym mats."""
    cands = _detect_scoreboard_candidates_in_frame(frame)
    return cands[0][1] if cands else None


def _build_candidate_verification_sheets(
    video_path: str,
    candidates: Sequence[Dict[str, Any]],
    cols: int = 5,
    max_rows_per_sheet: int = 5,
) -> List[bytes]:
    """Build wide 5-frame strips with a yellow-bordered zoomed scoreboard inset at top-right of each tile."""
    if not candidates or not os.path.isfile(video_path):
        return []
    try:
        fpath, fidx = resolve_korean_font(bold=True)
        badge_font = ImageFont.truetype(fpath, size=18, index=fidx)
    except Exception:
        badge_font = ImageFont.load_default()

    tile_w, tile_h = 280, 160
    offsets = [-1.0, -0.5, 0.0, 0.5, 1.0]
    sheets: List[bytes] = []

    # Primary fast path: single OpenCV VideoCapture handle with zoomed scoreboard inset
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        if cap.isOpened():
            try:
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
                if fps < 1.0 or fps > 240.0:
                    fps = 30.0
                last_sb_box: Optional[Tuple[int, int, int, int]] = None
                for s_off in range(0, len(candidates), max_rows_per_sheet):
                    batch = list(candidates[s_off : s_off + max_rows_per_sheet])
                    sheet = Image.new("RGB", (cols * tile_w, len(batch) * tile_h), (12, 16, 24))
                    draw = ImageDraw.Draw(sheet)
                    for r_i, cand in enumerate(batch):
                        row_num = s_off + r_i + 1
                        center_t = float(cand.get("center_sec") or 0.0)
                        total_d = float(cand.get("video_duration") or 0.0)
                        for c_i, off in enumerate(offsets[:cols]):
                            t_s = max(0.0, center_t + off)
                            if total_d > 0.5:
                                t_s = min(max(0.0, total_d - 0.15), t_s)
                            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(t_s * fps))))
                            ok, frame = cap.read()
                            x0 = c_i * tile_w
                            y0 = r_i * tile_h
                            if ok and frame is not None:
                                fh, fw = int(frame.shape[0]), int(frame.shape[1])
                                mat_cr = frame[int(fh * 0.18) : int(fh * 0.86), int(fw * 0.09) : int(fw * 0.91)]
                                im = Image.fromarray(cv2.cvtColor(mat_cr, cv2.COLOR_BGR2RGB)).resize(
                                    (tile_w, tile_h), Image.Resampling.LANCZOS
                                )
                                sb_box = _detect_scoreboard_bbox_in_frame(frame)
                                if sb_box is not None:
                                    last_sb_box = sb_box
                                else:
                                    sb_box = last_sb_box
                                if sb_box is not None:
                                    sx0, sy0, sx1, sy1 = sb_box
                                    sx0 = max(0, min(fw - 2, sx0))
                                    sy0 = max(0, min(fh - 2, sy0))
                                    sx1 = max(sx0 + 1, min(fw, sx1))
                                    sy1 = max(sy0 + 1, min(fh, sy1))
                                    sb_cr = frame[sy0:sy1, sx0:sx1]
                                    if sb_cr.size > 0:
                                        sb_im = Image.fromarray(cv2.cvtColor(sb_cr, cv2.COLOR_BGR2RGB)).resize(
                                            (104, 56), Image.Resampling.LANCZOS
                                        )
                                        im.paste(sb_im, (tile_w - 106, 2))
                                        idr = ImageDraw.Draw(im)
                                        idr.rectangle([(tile_w - 107, 1), (tile_w - 2, 58)], outline=(250, 204, 21), width=2)
                                sheet.paste(im, (x0, y0))
                            lbl = f"#{row_num} {t_s:.1f}s" if c_i == 0 else f"{t_s:.1f}s"
                            tb = draw.textbbox((0, 0), lbl, font=badge_font)
                            tw = tb[2] - tb[0] + 10
                            th = tb[3] - tb[1] + 6
                            bg_col = (220, 38, 38) if c_i == 0 else (250, 204, 21)
                            fg_col = (255, 255, 255) if c_i == 0 else (15, 23, 42)
                            draw.rectangle([(x0 + 2, y0 + 2), (x0 + 2 + tw, y0 + 2 + th)], fill=bg_col)
                            draw.text((x0 + 7 - tb[0], y0 + 5 - tb[1]), lbl, font=badge_font, fill=fg_col)
                            draw.rectangle([(x0, y0), (x0 + tile_w - 1, y0 + tile_h - 1)], outline=(51, 65, 85), width=1)
                    buf = io.BytesIO()
                    sheet.save(buf, format="JPEG", quality=88, optimize=True)
                    sheets.append(buf.getvalue())
                if sheets:
                    return sheets
            finally:
                cap.release()
    except Exception:
        pass

    # Fallback: FFmpeg frame extraction (no scoreboard inset)
    try:
        ffmpeg = find_ffmpeg()
    except Exception:
        return []
    tmp_dir = tempfile.mkdtemp(prefix="lion_reel_verify_")
    try:
        for s_off in range(0, len(candidates), max_rows_per_sheet):
            batch = list(candidates[s_off : s_off + max_rows_per_sheet])
            sheet = Image.new("RGB", (cols * tile_w, len(batch) * tile_h), (12, 16, 24))
            draw = ImageDraw.Draw(sheet)
            for r_i, cand in enumerate(batch):
                row_num = s_off + r_i + 1
                center_t = float(cand.get("center_sec") or 0.0)
                total_d = float(cand.get("video_duration") or 0.0)
                for c_i, off in enumerate(offsets[:cols]):
                    t_s = max(0.0, center_t + off)
                    if total_d > 0.5:
                        t_s = min(max(0.0, total_d - 0.15), t_s)
                    tmp_jpg = os.path.join(tmp_dir, f"r{row_num}_c{c_i}.jpg")
                    vf = (
                        f"crop=iw*0.82:ih*0.68:iw*0.09:ih*0.18,"
                        f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
                        f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2"
                    )
                    run_subprocess_safe(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t_s:.2f}", "-i", video_path, "-frames:v", "1", "-q:v", "3", "-vf", vf, tmp_jpg],
                        capture_output=True, text=True, timeout=10,
                    )
                    x0 = c_i * tile_w
                    y0 = r_i * tile_h
                    if os.path.isfile(tmp_jpg):
                        with Image.open(tmp_jpg) as im:
                            sheet.paste(im.convert("RGB"), (x0, y0))
                    lbl = f"#{row_num} {t_s:.1f}s" if c_i == 0 else f"{t_s:.1f}s"
                    tb = draw.textbbox((0, 0), lbl, font=badge_font)
                    tw = tb[2] - tb[0] + 10
                    th = tb[3] - tb[1] + 6
                    bg_col = (220, 38, 38) if c_i == 0 else (250, 204, 21)
                    fg_col = (255, 255, 255) if c_i == 0 else (15, 23, 42)
                    draw.rectangle([(x0 + 2, y0 + 2), (x0 + 2 + tw, y0 + 2 + th)], fill=bg_col)
                    draw.text((x0 + 7 - tb[0], y0 + 5 - tb[1]), lbl, font=badge_font, fill=fg_col)
                    draw.rectangle([(x0, y0), (x0 + tile_w - 1, y0 + tile_h - 1)], outline=(51, 65, 85), width=1)
            buf = io.BytesIO()
            sheet.save(buf, format="JPEG", quality=86, optimize=True)
            sheets.append(buf.getvalue())
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return sheets


def _enhance_scoreboard_tile(crop: Any, tw: int = 220, th: int = 124) -> Any:
    """Upscale a scoreboard crop cleanly and gently pull down highlights on overexposed bright TV displays so white digits pop."""
    import cv2
    import numpy as np

    tile = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_CUBIC)
    try:
        hsv = cv2.cvtColor(tile, cv2.COLOR_BGR2HSV)
        med_v = float(np.median(hsv[:, :, 2]))
        if med_v >= 175.0:
            # Bright/overexposed LED TV panel: apply mild gamma (>1 darkens pastel washout) + unsharp mask
            lut = np.array([min(255, int(round(((i / 255.0) ** 1.32) * 255.0))) for i in range(256)], dtype=np.uint8)
            tile = cv2.LUT(tile, lut)
        blur = cv2.GaussianBlur(tile, (0, 0), 1.0)
        tile = cv2.addWeighted(tile, 1.35, blur, -0.35, 0)
    except Exception:
        pass
    return tile


def _filter_scoreboard_timeline_events(cleaned_ev: Sequence[Tuple[float, int, int]]) -> List[Tuple[float, int, int]]:
    """Remove isolated single-tile Vision OCR spikes (e.g. 3:4 -> 8:4 -> 3:4) that would otherwise freeze monotonic tracking."""
    ev_list = sorted(cleaned_ev, key=lambda x: x[0])
    n = len(ev_list)
    if n < 3:
        return ev_list
    filtered: List[Tuple[float, int, int]] = []
    for i, (t_i, r_i, b_i) in enumerate(ev_list):
        if i > 0 and i < n - 1:
            prev_r, prev_b = (filtered[-1][1], filtered[-1][2]) if filtered else (ev_list[i - 1][1], ev_list[i - 1][2])
            # Look ahead at the next 1..2 readings to verify whether an upward jump persists
            lookahead = ev_list[i + 1 : min(n, i + 3)]
            r_spike = (r_i > prev_r) and all(nr <= prev_r for _, nr, _ in lookahead)
            b_spike = (b_i > prev_b) and all(nb <= prev_b for _, _, nb in lookahead)
            if r_spike or b_spike:
                continue
        filtered.append((t_i, r_i, b_i))
    return filtered


def _locate_scoreboard_anchor_with_vision(
    frame: Any,
    api_key: str,
    openai_key: str,
) -> Optional[Tuple[int, int, int, int]]:
    """Single low-cost Vision call to lock onto the main-court scoreboard monitor [x0, y0, x1, y1] when OpenCV is ambiguous."""
    if frame is None or not (openai_key or api_key):
        return None
    try:
        import cv2
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        if fw < 160 or fh < 120:
            return None
        sw = 960 if fw >= 960 else fw
        sh = max(90, int(round(sw * fh / float(fw))))
        vis = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_AREA)
        # Draw subtle 0..1000 coordinate grid lines to anchor exact bounding-box localization
        for frac in (0.2, 0.4, 0.6, 0.8):
            gx = int(round(sw * frac))
            gy = int(round(sh * frac))
            cv2.line(vis, (gx, 0), (gx, sh - 1), (0, 220, 220), 1)
            cv2.line(vis, (0, gy), (sw - 1, gy), (0, 220, 220), 1)
            cv2.putText(vis, str(int(frac * 1000)), (gx + 2, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)
            cv2.putText(vis, str(int(frac * 1000)), (4, gy - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)
        ok_enc, buf = cv2.imencode(".jpg", vis, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok_enc:
            return None
        b64_img = base64.b64encode(buf.tobytes()).decode("ascii")
        loc_prompt = (
            "Locate the MAIN-COURT digital Hapkido scoreboard TV/LED monitor (with LEFT red score and RIGHT blue score) "
            "serving the two athletes fighting on the main center mat. Ignore neighboring distant courts, banners, and athletes. "
            "Use the yellow 0..1000 grid coordinates. Return ONLY JSON: "
            "{\"found\": true, \"x0\": int, \"y0\": int, \"x1\": int, \"y1\": int} (all 0..1000, or found=false if absent)."
        )
        raw_j = ""
        used_loc_model = ""

        def _loc_gem() -> str:
            nonlocal used_loc_model
            m_id = Config.get_gemini_model_for_tier("main")
            res = Config.call_gemini_rest(
                api_key=api_key,
                model=m_id,
                user_parts=[
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                    {"text": loc_prompt},
                ],
                temperature=0.0,
                max_output_tokens=1024,
                thinking_level="low",
                response_mime_type="application/json",
                timeout=35,
            )
            used_loc_model = m_id
            return res

        def _loc_oai() -> str:
            nonlocal used_loc_model
            m_id = Config.get_openai_model("main")
            res = Config.call_openai_chat_rest(
                api_key=openai_key,
                model=m_id,
                messages=[
                    {"role": "system", "content": "Return ONLY valid JSON."},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}", "detail": "high"}},
                            {"type": "text", "text": loc_prompt},
                        ],
                    },
                ],
                max_tokens=200,
                temperature=0.0,
                reasoning_effort="low",
                response_format={"type": "json_object"},
                timeout=35,
            )
            used_loc_model = m_id
            return res

        if Config.prefer_gemini():
            if api_key:
                try:
                    raw_j = _loc_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [ReelEditor] 전광판 위치 탐색 Gemini 실패(OpenAI 폴백 확인): {gem_err}")
                    raw_j = ""
            if not raw_j and openai_key:
                try:
                    raw_j = _loc_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [ReelEditor] 전광판 위치 탐색 OpenAI 실패: {oai_err}")
                    raw_j = ""
        else:
            if openai_key:
                try:
                    raw_j = _loc_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [ReelEditor] 전광판 위치 탐색 OpenAI 실패(Gemini 폴백 확인): {oai_err}")
                    raw_j = ""
            if not raw_j and api_key:
                try:
                    raw_j = _loc_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [ReelEditor] 전광판 위치 탐색 Gemini 실패: {gem_err}")
                    raw_j = ""
        if not raw_j:
            return None
        print(f"[Step 2] [ReelEditor] 전광판 위치 탐색 응답 모델: {used_loc_model}")
        parsed = json.loads(_strip_json_fences(raw_j))
        if not isinstance(parsed, dict) or not bool(parsed.get("found")):
            return None
        x0 = max(0, min(fw - 20, int(round(float(parsed["x0"]) / 1000.0 * fw))))
        y0 = max(0, min(fh - 14, int(round(float(parsed["y0"]) / 1000.0 * fh))))
        x1 = max(x0 + 20, min(fw, int(round(float(parsed["x1"]) / 1000.0 * fw))))
        y1 = max(y0 + 14, min(fh, int(round(float(parsed["y1"]) / 1000.0 * fh))))
        bw, bh = x1 - x0, y1 - y0
        if bw > fw * 0.70 or bh > fh * 0.60 or bw < 20 or bh < 14:
            return None
        # Add mild padding so digits/bezel aren't clipped
        pad_x = max(6, int(round(bw * 0.12)))
        pad_y = max(4, int(round(bh * 0.12)))
        return (max(0, x0 - pad_x), max(0, y0 - pad_y), min(fw, x1 + pad_x), min(fh, y1 + pad_y))
    except Exception:
        return None


def _scan_scoreboard_timeline_with_vision(
    video_path: str,
    total_dur: float,
    focus_athlete: str,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    use_ai: bool = True,
    use_vision: bool = True,
) -> Dict[str, Any]:
    """Scoreboard timeline reader with temporal lock-on, zoom-in finale capture, spike rejection, and Vision anchor fallback."""
    empty_res: Dict[str, Any] = {
        "hero_score_jumps": [],
        "opponent_score_windows": [],
        "final_score": None,
        "hero_won": None,
        "final_scoreboard_clip": None,
    }
    norm_focus = str(focus_athlete or "").strip().lower()
    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, float(window_end))
    if norm_focus not in ("blue", "red") or (w_en - w_st) < 25.0 or not video_path or not os.path.isfile(video_path):
        return empty_res
    api_key, openai_key = _resolve_api_keys()
    if not (use_ai and use_vision and (openai_key or api_key)):
        return empty_res

    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return empty_res
        samples: List[Tuple[float, Tuple[int, int, int, int], Any, float]] = []
        final_sb_zoom_start: Optional[float] = None
        frame_wh: Tuple[int, int] = (1280, 720)
        mid_frame_sample: Optional[Any] = None
        try:
            step = max(2.0, (w_en - w_st) / 80.0)
            t_cur = w_st
            mid_t_target = 0.5 * (w_st + w_en)
            while t_cur <= w_en - 0.3:
                cap.set(cv2.CAP_PROP_POS_MSEC, t_cur * 1000.0)
                ok, fr = cap.read()
                eff_t = t_cur
                if ok and fr is not None:
                    frame_wh = (max(1, int(fr.shape[1])), max(1, int(fr.shape[0])))
                    if mid_frame_sample is None and eff_t >= mid_t_target - step:
                        mid_frame_sample = fr.copy()
                bb = _detect_scoreboard_bbox_in_frame(fr) if (ok and fr is not None) else None
                if bb is None and t_cur + 0.65 <= w_en - 0.3:
                    cap.set(cv2.CAP_PROP_POS_MSEC, (t_cur + 0.65) * 1000.0)
                    ok2, fr2 = cap.read()
                    if ok2 and fr2 is not None:
                        bb2 = _detect_scoreboard_bbox_in_frame(fr2)
                        if bb2 is not None:
                            ok, fr, bb, eff_t = True, fr2, bb2, t_cur + 0.65
                if ok and fr is not None and bb is not None:
                    fw = max(1, int(fr.shape[1]))
                    w_ratio = (bb[2] - bb[0]) / float(fw)
                    crop = fr[bb[1] : bb[3], bb[0] : bb[2]].copy()
                    samples.append((eff_t, bb, crop, w_ratio))
                    if eff_t >= w_en - 10.0 and w_ratio >= 0.28 and final_sb_zoom_start is None:
                        # Fine-scan around zoom-in transition so camera pan settles cleanly
                        probe_t = max(w_st, eff_t - 1.5)
                        found_z: Optional[float] = None
                        while probe_t <= w_en - 0.2:
                            cap.set(cv2.CAP_PROP_POS_MSEC, probe_t * 1000.0)
                            ok_p, fr_p = cap.read()
                            if ok_p and fr_p is not None:
                                bb_p = _detect_scoreboard_bbox_in_frame(fr_p)
                                if bb_p is not None and ((bb_p[2] - bb_p[0]) / float(max(1, int(fr_p.shape[1])))) >= 0.30:
                                    found_z = probe_t
                                    break
                            probe_t += 0.25
                        final_sb_zoom_start = round(min(w_en - 0.8, (found_z if found_z is not None else eff_t) + 0.35), 2)
                t_cur += step

            # Dedicated end-of-match zoom-in probe (last 10s at 0.8s steps) so a brief finale scoreboard close-up is never missed
            if (w_en - w_st) >= 40.0 and not any(s[0] >= w_en - 8.5 and s[3] >= 0.24 for s in samples):
                z_probe_t = max(w_st, w_en - 9.5)
                best_zoom_s: Optional[Tuple[float, Tuple[int, int, int, int], Any, float]] = None
                while z_probe_t <= w_en - 0.25:
                    cap.set(cv2.CAP_PROP_POS_MSEC, z_probe_t * 1000.0)
                    ok_z, fr_z = cap.read()
                    if ok_z and fr_z is not None:
                        bb_z = _detect_scoreboard_bbox_in_frame(fr_z)
                        if bb_z is not None:
                            wr_z = (bb_z[2] - bb_z[0]) / float(max(1, int(fr_z.shape[1])))
                            if wr_z >= 0.24 and (best_zoom_s is None or wr_z > best_zoom_s[3]):
                                best_zoom_s = (z_probe_t, bb_z, fr_z[bb_z[1] : bb_z[3], bb_z[0] : bb_z[2]].copy(), wr_z)
                    z_probe_t += 0.8
                if best_zoom_s is not None:
                    samples.append(best_zoom_s)
                    if final_sb_zoom_start is None and best_zoom_s[3] >= 0.28:
                        final_sb_zoom_start = round(min(w_en - 0.8, best_zoom_s[0] + 0.2), 2)

            # Temporal Consensus Filter: lock onto the dominant non-zoomed scoreboard cluster & drop isolated false positives
            fw_ref, fh_ref = frame_wh
            norm_samples = [s for s in samples if s[3] < 0.28]
            zoom_samples = [s for s in samples if s[3] >= 0.28]
            if len(norm_samples) >= 6:
                best_cl: List[Tuple[float, Tuple[int, int, int, int], Any, float]] = []
                for s_ref in norm_samples:
                    rcx = 0.5 * (s_ref[1][0] + s_ref[1][2])
                    rcy = 0.5 * (s_ref[1][1] + s_ref[1][3])
                    rw_r = max(1.0, float(s_ref[1][2] - s_ref[1][0]))
                    cl = [
                        q for q in norm_samples
                        if abs(0.5 * (q[1][0] + q[1][2]) - rcx) <= fw_ref * 0.20
                        and abs(0.5 * (q[1][1] + q[1][3]) - rcy) <= fh_ref * 0.16
                        and 0.45 <= (float(q[1][2] - q[1][0]) / rw_r) <= 2.2
                    ]
                    if len(cl) > len(best_cl):
                        best_cl = cl
                if len(best_cl) >= 6:
                    samples = sorted(best_cl + zoom_samples, key=lambda x: x[0])

            # Single-call Vision Anchor Fallback: if OpenCV yielded too few coherent samples, ask Vision ONCE for exact bbox & re-crop
            if len(samples) < 8 and mid_frame_sample is not None:
                ai_anchor = _locate_scoreboard_anchor_with_vision(mid_frame_sample, api_key=api_key, openai_key=openai_key)
                if ai_anchor is not None:
                    ax0, ay0, ax1, ay1 = ai_anchor
                    aw, ah = max(1, ax1 - ax0), max(1, ay1 - ay0)
                    tmpl = mid_frame_sample[ay0:ay1, ax0:ax1].copy()
                    tmpl_gray = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY) if tmpl.size else None
                    re_samples: List[Tuple[float, Tuple[int, int, int, int], Any, float]] = []
                    t_r = w_st
                    while t_r <= w_en - 0.3:
                        cap.set(cv2.CAP_PROP_POS_MSEC, t_r * 1000.0)
                        ok_r, fr_r = cap.read()
                        if ok_r and fr_r is not None:
                            fh_r, fw_r = int(fr_r.shape[0]), int(fr_r.shape[1])
                            bx0, by0, bx1, by1 = ax0, ay0, ax1, ay1
                            if tmpl_gray is not None and aw >= 16 and ah >= 12:
                                sx0 = max(0, ax0 - int(fw_r * 0.14))
                                sy0 = max(0, ay0 - int(fh_r * 0.12))
                                sx1 = min(fw_r, ax1 + int(fw_r * 0.14))
                                sy1 = min(fh_r, ay1 + int(fh_r * 0.12))
                                srch = fr_r[sy0:sy1, sx0:sx1]
                                if srch.shape[0] > ah + 2 and srch.shape[1] > aw + 2:
                                    res_m = cv2.matchTemplate(cv2.cvtColor(srch, cv2.COLOR_BGR2GRAY), tmpl_gray, cv2.TM_CCOEFF_NORMED)
                                    _, max_v, _, max_loc = cv2.minMaxLoc(res_m)
                                    if max_v >= 0.42:
                                        bx0, by0 = sx0 + max_loc[0], sy0 + max_loc[1]
                                        bx1, by1 = min(fw_r, bx0 + aw), min(fh_r, by0 + ah)
                            re_samples.append((t_r, (bx0, by0, bx1, by1), fr_r[by0:by1, bx0:bx1].copy(), (bx1 - bx0) / float(max(1, fw_r))))
                        t_r += step
                    if len(re_samples) >= 6:
                        samples = sorted(re_samples + zoom_samples, key=lambda x: x[0])
                        print(f"[Step 2] [ReelEditor] AI 1회 전광판 위치 앵커 확정 -> {len(samples)}타일 재스캔 완료 (상태: 성공)")
        finally:
            cap.release()

        if len(samples) < 6:
            return empty_res

        from concurrent.futures import ThreadPoolExecutor
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        sb_prompt = (
            "This grid shows cropped Korean Hapkido digital scoreboards. Each tile has a yellow timestamp (seconds) at top-left, "
            "LEFT red/pink number = red score (r), RIGHT blue/cyan number = blue score (b). "
            "Read EVERY tile left-to-right, top-to-bottom (do NOT skip tiles). "
            "If a digit is partially blocked by an athlete's head/body or too blurry to be certain, omit that tile rather than guessing. "
            "If the winner's number blinks as '승', use the integer score shown on adjacent tiles. "
            "Return ONLY JSON: {\"tiles\": [[t, r, b], ...], \"final_r\": int, \"final_b\": int}"
        )

        # Split into crisp <=24-tile sheets (6x4, 220x124 enhanced tiles) to eliminate row-alignment drift & overexposure washout
        sheet_chunks = [samples[i : i + 24] for i in range(0, len(samples), 24)]
        sheet_b64s: List[str] = []
        for ch_s in sheet_chunks:
            cols_s = 6
            rows_s = (len(ch_s) + cols_s - 1) // cols_s
            tw_s, th_s = 220, 124
            canvas_s = np.zeros((rows_s * th_s, cols_s * tw_s, 3), dtype=np.uint8)
            for idx_s, (t_s, _bb, crop, _wr) in enumerate(ch_s):
                tile = _enhance_scoreboard_tile(crop, tw=tw_s, th=th_s)
                cv2.rectangle(tile, (0, 0), (66, 26), (0, 0, 0), -1)
                cv2.putText(tile, f"{int(round(t_s)):02d}s", (4, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 255), 2)
                r_i, c_i = divmod(idx_s, cols_s)
                canvas_s[r_i * th_s : (r_i + 1) * th_s, c_i * tw_s : (c_i + 1) * tw_s] = tile
            ok_enc, jpg_buf = cv2.imencode(".jpg", canvas_s, [cv2.IMWRITE_JPEG_QUALITY, 92])
            if ok_enc:
                sheet_b64s.append(base64.b64encode(jpg_buf.tobytes()).decode("ascii"))
        if not sheet_b64s:
            return empty_res

        def _read_sb_sheet(b64_sh: str) -> Optional[Dict[str, Any]]:
            raw_j = ""
            used_sb_model = ""

            def _sb_gem() -> str:
                nonlocal used_sb_model
                m_id = Config.get_gemini_model_for_tier("main")
                res = Config.call_gemini_rest(
                    api_key=api_key,
                    model=m_id,
                    user_parts=[
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64_sh}},
                        {"text": sb_prompt},
                    ],
                    temperature=0.0,
                    max_output_tokens=2500,
                    thinking_level="low",
                    response_mime_type="application/json",
                    timeout=60,
                )
                used_sb_model = m_id
                return res

            def _sb_oai() -> str:
                nonlocal used_sb_model
                m_id = Config.get_openai_model("main")
                res = Config.call_openai_chat_rest(
                    api_key=openai_key,
                    model=m_id,
                    messages=[
                        {"role": "system", "content": "Return ONLY valid JSON."},
                        {
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_sh}", "detail": "high"}},
                                {"type": "text", "text": sb_prompt},
                            ],
                        },
                    ],
                    max_tokens=1500,
                    temperature=0.0,
                    reasoning_effort="low",
                    response_format={"type": "json_object"},
                    prompt_cache_key="lion_reel_sb_timeline",
                    timeout=60,
                )
                used_sb_model = m_id
                return res

            if Config.prefer_gemini():
                if api_key:
                    try:
                        raw_j = _sb_gem()
                    except Exception as gem_err:
                        print(f"[Step 2] [ReelEditor] 전광판 타임라인 Gemini 실패(OpenAI 폴백 확인): {gem_err}")
                if not raw_j and openai_key:
                    try:
                        raw_j = _sb_oai()
                    except Exception as oai_err:
                        print(f"[Step 2] [ReelEditor] 전광판 타임라인 OpenAI 실패: {oai_err}")
            else:
                if openai_key:
                    try:
                        raw_j = _sb_oai()
                    except Exception as oai_err:
                        print(f"[Step 2] [ReelEditor] 전광판 타임라인 OpenAI 실패(Gemini 폴백): {oai_err}")
                if not raw_j and api_key:
                    try:
                        raw_j = _sb_gem()
                    except Exception as gem_err:
                        print(f"[Step 2] [ReelEditor] 전광판 타임라인 Gemini 실패: {gem_err}")
            if used_sb_model:
                print(f"[Step 2] [ReelEditor] 전광판 타임라인 응답 모델: {used_sb_model}")
            if not raw_j:
                return None
            try:
                p_sh = json.loads(_strip_json_fences(raw_j))
                return p_sh if isinstance(p_sh, dict) else None
            except Exception:
                return None

        if len(sheet_b64s) == 1:
            parsed_sheets = [_read_sb_sheet(sheet_b64s[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(3, len(sheet_b64s))) as pool:
                parsed_sheets = list(pool.map(_read_sb_sheet, sheet_b64s))

        cleaned_ev: List[Tuple[float, int, int]] = []
        parsed: Dict[str, Any] = {}
        for p_sh in parsed_sheets:
            if not isinstance(p_sh, dict):
                continue
            parsed = p_sh  # last valid sheet carries final_r / final_b
            raw_tiles = p_sh.get("tiles")
            raw_events = p_sh.get("events")
            if isinstance(raw_tiles, list) and raw_tiles:
                for item_t in raw_tiles:
                    if isinstance(item_t, (list, tuple)) and len(item_t) >= 3:
                        try:
                            ev_t, ev_r, ev_b = float(item_t[0]), int(item_t[1]), int(item_t[2])
                        except (TypeError, ValueError):
                            continue
                    elif isinstance(item_t, dict):
                        try:
                            ev_t, ev_r, ev_b = float(item_t["t"]), int(item_t["r"]), int(item_t["b"])
                        except (KeyError, TypeError, ValueError):
                            continue
                    else:
                        continue
                    if ev_r < 0 or ev_b < 0 or ev_r > 40 or ev_b > 40:
                        continue
                    cleaned_ev.append((ev_t, ev_r, ev_b))
            elif isinstance(raw_events, list) and raw_events:
                for ev in raw_events:
                    if not isinstance(ev, dict):
                        continue
                    try:
                        ev_t, ev_r, ev_b = float(ev["t"]), int(ev["r"]), int(ev["b"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if ev_r < 0 or ev_b < 0 or ev_r > 40 or ev_b > 40:
                        continue
                    cleaned_ev.append((ev_t, ev_r, ev_b))
        if not cleaned_ev:
            return empty_res
        cleaned_ev = _filter_scoreboard_timeline_events(cleaned_ev)

        # Monotonic non-decreasing filter tracking prev_same_t = LATEST timestamp before score changed
        hero_score_jumps: List[Dict[str, Any]] = []
        opponent_score_windows: List[Tuple[float, float]] = []
        last_r: Optional[int] = None
        last_b: Optional[int] = None
        prev_same_t: float = cleaned_ev[0][0]
        for ev_t, ev_r, ev_b in cleaned_ev:
            if last_r is None or last_b is None:
                last_r, last_b, prev_same_t = ev_r, ev_b, ev_t
                continue
            if ev_r < last_r or ev_b < last_b:
                continue
            if ev_r == last_r and ev_b == last_b:
                prev_same_t = ev_t
                continue
            dr = ev_r - last_r
            db = ev_b - last_b
            dh = dr if norm_focus == "red" else db
            do = db if norm_focus == "red" else dr
            if 0 < dh <= 4:
                hero_score_jumps.append({
                    "prev_t": float(prev_same_t),
                    "jump_t": float(ev_t),
                    "points": min(2, dh),
                    "raw_delta": int(dh),
                    "score_before": f"{last_r}:{last_b}",
                    "score_after": f"{ev_r}:{ev_b}",
                })
            elif do > 0 and dh <= 0:
                opponent_score_windows.append((max(w_st, float(prev_same_t) - 1.5), min(w_en, float(ev_t) + 1.5)))
            last_r, last_b, prev_same_t = ev_r, ev_b, ev_t

        final_r: Optional[int] = None
        final_b: Optional[int] = None
        try:
            final_r = int(parsed.get("final_r")) if parsed.get("final_r") is not None else None
            final_b = int(parsed.get("final_b")) if parsed.get("final_b") is not None else None
        except (TypeError, ValueError):
            final_r = final_b = None
        if last_r is not None and last_b is not None:
            if final_r is None or final_b is None or final_r < last_r or final_b < last_b:
                final_r, final_b = last_r, last_b

        final_score: Optional[Tuple[int, int]] = (final_r, final_b) if (final_r is not None and final_b is not None) else None
        hero_won: Optional[bool] = None
        if final_score is not None and final_score[0] != final_score[1]:
            hero_won = (final_score[0] > final_score[1]) if norm_focus == "red" else (final_score[1] > final_score[0])

        final_scoreboard_clip: Optional[Dict[str, Any]] = None
        if final_sb_zoom_start is not None and final_score is not None:
            final_scoreboard_clip = {
                "start_sec": round(final_sb_zoom_start, 2),
                "end_sec": round(min(w_en, final_sb_zoom_start + 2.0), 2),
                "final_r": int(final_score[0]),
                "final_b": int(final_score[1]),
                "hero_won": hero_won,
            }

        print(
            f"[Step 2] [ReelEditor] 전광판 타임라인 1차 스캔 완료: "
            f"주인공 득점 {len(hero_score_jumps)}구간 · 상대 득점 제외 {len(opponent_score_windows)}구간 · "
            f"최종 {f'{final_r}:{final_b}' if final_score else '미확인'} (상태: 성공)"
        )
        return {
            "hero_score_jumps": hero_score_jumps,
            "opponent_score_windows": opponent_score_windows,
            "final_score": final_score,
            "hero_won": hero_won,
            "final_scoreboard_clip": final_scoreboard_clip,
        }
    except Exception as sb_err:
        print(f"[Step 2] [ReelEditor] 전광판 타임라인 스캔 건너뜀(기존 파이프라인 폴백): {sb_err}")
        return empty_res


def _parse_score_delta(before_str: str, after_str: str, focus_athlete: str) -> int:
    """Parse 'r1:b1' -> 'r2:b2' and return unclamped positive delta for focus_athlete."""
    norm_f = str(focus_athlete or "").strip().lower()
    if norm_f not in ("blue", "red"):
        return 0
    m1 = re.match(r"^\s*(\d+)\s*:\s*(\d+)\s*$", str(before_str or ""))
    m2 = re.match(r"^\s*(\d+)\s*:\s*(\d+)\s*$", str(after_str or ""))
    if not m1 or not m2:
        return 0
    idx = 0 if norm_f == "red" else 1
    return max(0, int(m2.groups()[idx]) - int(m1.groups()[idx]))


def _is_2pt_highlight_cut(c_item: Dict[str, Any]) -> bool:
    """Return True if a cut represents a decisive single +2pt Hapkido scoring technique."""
    if not isinstance(c_item, dict) or bool(c_item.get("is_ceremony")):
        return False
    c_strikes = [
        s for s in (c_item.get("verified_strikes") or [])
        if isinstance(s, dict) and int(s.get("points") or 0) in (1, 2)
    ]
    c_split = len(c_strikes) >= 2 and all(int(s.get("points") or 0) == 1 for s in c_strikes)
    c_max = int(
        c_item.get("max_single_strike_pts")
        or (max((int(s["points"]) for s in c_strikes), default=int(c_item.get("points") or 0)))
    )
    c_type = str(c_item.get("primary_strike_type") or c_item.get("action_tag") or "").strip().lower()
    return (
        c_max >= 2
        or c_type in ("head_kick", "throw_score", "crouch_spin_kick", "score_2pt")
        or (int(c_item.get("sb_confirmed_hero_pts") or 0) >= 2 and not c_split)
    )


def _refine_and_verify_match_highlights(
    video_path: str,
    raw_highlights: Sequence[Dict[str, Any]],
    total_dur: float,
    focus_athlete: str = "",
    use_ai: bool = True,
    use_vision: bool = True,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    max_keep: int = 8,
    athlete_name: str = "",
    pre_sb_scan: Optional[Dict[str, Any]] = None,
    faceoff_candidates: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """2-pass verifier: snap timestamps to scoreboard/OpenCV peaks, then verify via 2x zoomed 5-frame Vision strips."""
    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, float(window_end))
    norm_focus = str(focus_athlete or "").strip().lower()
    scan = _scan_match_activity_timeline(video_path, total_dur, window_start=w_st, window_end=w_en)
    timeline = scan.get("timeline") or []
    clash_peaks = list(scan.get("clash_peaks") or [])
    ceremony_peak = scan.get("ceremony_peak")

    sb_scan: Dict[str, Any] = {
        "hero_score_jumps": [],
        "opponent_score_windows": [],
        "final_score": None,
        "hero_won": None,
        "final_scoreboard_clip": None,
    }
    if norm_focus in ("blue", "red") and (w_en - w_st) >= 25.0:
        if isinstance(pre_sb_scan, dict):
            sb_scan = dict(pre_sb_scan)
        else:
            sb_scan = _scan_scoreboard_timeline_with_vision(
                video_path=video_path,
                total_dur=total_dur,
                focus_athlete=norm_focus,
                window_start=w_st,
                window_end=w_en,
                use_ai=use_ai,
                use_vision=use_vision,
            )
    hero_score_jumps = list(sb_scan.get("hero_score_jumps") or [])
    opponent_score_windows = list(sb_scan.get("opponent_score_windows") or [])
    sb_hero_won: Optional[bool] = sb_scan.get("hero_won")
    final_sb_clip: Optional[Dict[str, Any]] = sb_scan.get("final_scoreboard_clip")

    def _in_opp_window(t_val: float) -> bool:
        return any(lo <= t_val <= hi for lo, hi in opponent_score_windows)

    ceremony_end_bound = (float(final_sb_clip["start_sec"]) - 0.5) if final_sb_clip else (w_en - 0.8)
    is_strike_first = (
        norm_focus in ("blue", "red")
        and any(isinstance(h, dict) and bool(h.get("strike_first")) for h in (raw_highlights or []))
    )
    if is_strike_first:
        clean_ath_sf = str(athlete_name or "").strip()
        hero_label_sf = f"청 {clean_ath_sf}" if (norm_focus == "blue" and clean_ath_sf) else (
            f"홍 {clean_ath_sf}" if (norm_focus == "red" and clean_ath_sf) else ("청선수" if norm_focus == "blue" else "홍선수")
        )
        sf_actions: List[Dict[str, Any]] = []
        sf_ceremonies: List[Dict[str, Any]] = []
        sf_faceoff_pool: List[Dict[str, Any]] = []
        claimed_jump_indices: set = set()
        opp_attack_pairs_sf: List[Tuple[float, float]] = []
        cer_finish_from_meta: Optional[float] = None
        cer_winner_from_meta: str = ""
        for fo_raw in (faceoff_candidates or []):
            if not isinstance(fo_raw, dict):
                continue
            fo_item = dict(fo_raw)
            fo_item["media_path"] = video_path
            fo_item["media_type"] = "video"
            fo_item["video_duration"] = total_dur
            fo_item["is_faceoff_action"] = True
            fo_item["strike_first"] = True
            fo_item["points"] = 0
            fo_item["max_single_strike_pts"] = 0
            fo_item["needs_replay"] = False
            fo_item["scorer"] = norm_focus
            sf_faceoff_pool.append(fo_item)
        for h in (raw_highlights or []):
            if not isinstance(h, dict):
                continue
            if h.get("ceremony_finish_sec") is not None and cer_finish_from_meta is None:
                try:
                    cer_finish_from_meta = float(h["ceremony_finish_sec"])
                except (TypeError, ValueError):
                    pass
            if h.get("ceremony_winner") and not cer_winner_from_meta:
                cer_winner_from_meta = str(h.get("ceremony_winner") or "").strip().lower()
            raw_opp_p = h.get("opp_attack_pairs")
            if isinstance(raw_opp_p, list) and not opp_attack_pairs_sf:
                for p_it in raw_opp_p:
                    if isinstance(p_it, (list, tuple)) and len(p_it) >= 2:
                        try:
                            opp_attack_pairs_sf.append((float(p_it[0]), float(p_it[1])))
                        except (TypeError, ValueError):
                            pass
            elif isinstance(h.get("opp_attack_times"), list) and not opp_attack_pairs_sf:
                for t_it in h["opp_attack_times"]:
                    try:
                        tf = float(t_it)
                        opp_attack_pairs_sf.append((tf, tf))
                    except (TypeError, ValueError):
                        pass
            item = dict(h)
            item["media_path"] = video_path
            item["media_type"] = "video"
            item["video_duration"] = total_dur
            if item.get("is_faceoff_action"):
                item["strike_first"] = True
                item["points"] = 0
                item["max_single_strike_pts"] = 0
                item["needs_replay"] = False
                item["scorer"] = norm_focus
                sf_faceoff_pool.append(item)
                continue
            if item.get("is_ceremony"):
                sf_ceremonies.append(item)
            else:
                st_f = max(w_st, float(item.get("start_sec") or 0.0))
                en_f = min(ceremony_end_bound, max(st_f + 1.2, float(item.get("end_sec") or (st_f + 2.2))))
                if item.get("hard_end_sec") is not None:
                    try:
                        en_f = min(en_f, max(st_f + 0.9, float(item["hard_end_sec"])))
                    except (TypeError, ValueError):
                        pass
                item["start_sec"] = round(st_f, 2)
                item["end_sec"] = round(en_f, 2)
                item["duration"] = round(max(1.2, en_f - st_f), 2)
                item["scorer"] = norm_focus
                # Keep sb_confirmed_hero_pts=0 so microscope can always reject false throws / occlusions / blocked kicks
                item["sb_confirmed_hero_pts"] = 0
                imp_val_sf = float(item.get("impact_sec") if item.get("impact_sec") is not None else (st_f + en_f) * 0.5)
                item["impact_sec"] = round(imp_val_sf, 2)
                # Soft auxiliary scoreboard corroboration (tolerates ~3.2s scan step + ~2.4s scorekeeper click lag,
                # AND wide occlusion / post-buzzer scoreboard zoom gaps by anchoring around prev_t!)
                # Track claimed jump indices so a +1pt body_kick in a back-to-back burst (e.g. 5:7->6:7->8:7) never eats a +2pt jump!
                act_tag_sf = str(item.get("action_tag") or "").lower()
                act_pts_sf = int(item.get("points") or (2 if act_tag_sf in ("head_kick", "throw_score", "crouch_spin_kick") else 1))
                matched_j_idx: Optional[int] = None
                best_j_rank: Optional[Tuple[int, int, float]] = None
                for j_idx_m, j in enumerate(hero_score_jumps):
                    j_prev_m = float(j["prev_t"])
                    j_raw_t_m = float(j["jump_t"])
                    eff_jt_m = min(j_raw_t_m, ceremony_end_bound - 0.1) if j_raw_t_m >= ceremony_end_bound + 0.2 else j_raw_t_m
                    near_prev_m = (j_prev_m - 3.4) <= imp_val_sf <= min(eff_jt_m - 0.1, j_prev_m + 3.8)
                    near_jump_m = (j_prev_m - 3.4) <= imp_val_sf <= (eff_jt_m - 0.1) and (eff_jt_m - imp_val_sf) <= 6.2
                    if near_prev_m or near_jump_m:
                        j_pts_m = int(j["points"])
                        pts_mismatch = 0 if ((j_pts_m >= 2) == (act_pts_sf >= 2)) else 1
                        already_cl = 1 if j_idx_m in claimed_jump_indices else 0
                        dist_j = abs(j_prev_m - imp_val_sf)
                        rk = (already_cl, pts_mismatch, dist_j)
                        if best_j_rank is None or rk < best_j_rank:
                            best_j_rank = rk
                            matched_j_idx = j_idx_m
                if matched_j_idx is not None:
                    j_sel = hero_score_jumps[matched_j_idx]
                    j_sel_pts = int(j_sel["points"])
                    opp_d_sel = _parse_score_delta(
                        str(j_sel.get("score_before") or ""),
                        str(j_sel.get("score_after") or ""),
                        "blue" if norm_focus == "red" else "red",
                    )
                    item["sb_corroborated_pts"] = 1 if (j_sel_pts >= 2 and opp_d_sel > 0 and act_pts_sf < 2) else j_sel_pts
                    item["sb_jump_idx"] = matched_j_idx
                    item["sb_prev_t"] = float(j_sel["prev_t"])
                    item["sb_jump_t"] = float(j_sel["jump_t"])
                    item["sb_score_before"] = str(j_sel.get("score_before") or "")
                    item["sb_score_after"] = str(j_sel.get("score_after") or "")
                    item["sb_raw_delta"] = max(
                        j_sel_pts,
                        int(j_sel.get("raw_delta") or 0),
                        _parse_score_delta(item["sb_score_before"], item["sb_score_after"], norm_focus),
                    )
                    if j_sel_pts < 2 or act_pts_sf >= 2 or act_tag_sf in ("head_kick", "throw_score", "crouch_spin_kick"):
                        claimed_jump_indices.add(matched_j_idx)
                if (
                    not item.get("sb_corroborated_pts")
                    and _in_opp_window(imp_val_sf)
                ):
                    if act_pts_sf < 2 and act_tag_sf not in ("head_kick", "throw_score", "crouch_spin_kick"):
                        continue
                    if act_tag_sf == "throw_score":
                        item["needs_strict_throw_check"] = True
                sf_actions.append(item)

        # Pass B: Long referee-review / stop-play delay corroboration (up to 45s for +2pt, 18s for +1pt).
        # Handles matches where athletes kneel while the referee consults judges before updating the scoreboard.
        injected_sb_count = 0
        for j_idx_b, j_b in enumerate(hero_score_jumps):
            if j_idx_b in claimed_jump_indices:
                continue
            j_prev_b = float(j_b["prev_t"])
            j_raw_t_b = float(j_b["jump_t"])
            j_pts_b = int(j_b["points"])
            eff_jt_b = min(j_raw_t_b, ceremony_end_bound - 0.1) if j_raw_t_b >= ceremony_end_bound + 0.2 else j_raw_t_b
            max_lb_b = 45.0 if j_pts_b >= 2 else 18.0
            low_bound_b = max(w_st, eff_jt_b - max_lb_b)
            if j_idx_b > 0:
                prev_j_jump_t = float(hero_score_jumps[j_idx_b - 1]["jump_t"])
                low_bound_b = max(low_bound_b, prev_j_jump_t - 0.5)
            for opp_lo_b, opp_hi_b in opponent_score_windows:
                if opp_lo_b < eff_jt_b:
                    low_bound_b = max(low_bound_b, float(opp_hi_b) - 0.5)
            long_cands: List[Tuple[int, float, Dict[str, Any]]] = []
            for a_b in sf_actions:
                if a_b.get("sb_jump_idx") is not None:
                    continue
                imp_b = float(a_b.get("impact_sec") or a_b.get("start_sec") or 0.0)
                if _in_opp_window(imp_b):
                    continue
                if low_bound_b <= imp_b <= (eff_jt_b - 0.1):
                    tag_b = str(a_b.get("action_tag") or "").lower()
                    pts_b = int(a_b.get("points") or (2 if tag_b in ("head_kick", "throw_score", "crouch_spin_kick") else 1))
                    is_2pt_cls_b = (pts_b >= 2 or tag_b in ("head_kick", "throw_score", "crouch_spin_kick"))
                    if j_pts_b >= 2 and (not is_2pt_cls_b) and imp_b < (j_prev_b - 6.0):
                        # Never let an old +1pt body kick >6s earlier swallow a later +2pt official jump!
                        continue
                    cls_mismatch_b = 0 if (j_pts_b < 2 or is_2pt_cls_b) else 1
                    long_cands.append((cls_mismatch_b, -imp_b, a_b))
            if long_cands:
                long_cands.sort(key=lambda t: (t[0], t[1]))
                win_a = long_cands[0][2]
                win_a["sb_corroborated_pts"] = j_pts_b
                win_a["sb_jump_idx"] = j_idx_b
                win_a["sb_prev_t"] = j_prev_b
                win_a["sb_jump_t"] = j_raw_t_b
                win_a["sb_score_before"] = str(j_b.get("score_before") or "")
                win_a["sb_score_after"] = str(j_b.get("score_after") or "")
                win_a["sb_raw_delta"] = max(
                    j_pts_b,
                    int(j_b.get("raw_delta") or 0),
                    _parse_score_delta(win_a["sb_score_before"], win_a["sb_score_after"], norm_focus),
                )
                win_imp_b = float(win_a.get("impact_sec") or win_a.get("start_sec") or 0.0)
                has_near_sf = any(
                    (j_prev_b - 2.6) <= float(a_chk.get("impact_sec") or a_chk.get("start_sec") or 0.0) <= (eff_jt_b - 0.1)
                    for a_chk in sf_actions
                    if a_chk is not win_a
                )
                # Keep Hybrid Recall enabled when a distant +2pt match could mask a second back-to-back strike
                if j_pts_b < 2 or ((eff_jt_b - win_imp_b) <= 5.0 and (j_prev_b - win_imp_b) <= 2.2) or has_near_sf:
                    claimed_jump_indices.add(j_idx_b)
            elif j_pts_b >= 2 and j_idx_b > 0:
                prev_j_jump_t = float(hero_score_jumps[j_idx_b - 1]["jump_t"])
                if (eff_jt_b - prev_j_jump_t) >= 12.0:
                    # Find the pre-stoppage activity peak right after the previous scoreboard jump
                    # (handles multi-kick flurries where the final +2pt head kick triggers a long judges conference).
                    cp_after_list = [
                        float(cp) for cp in clash_peaks
                        if (prev_j_jump_t - 0.8) <= float(cp) <= min(eff_jt_b - 6.0, prev_j_jump_t + 3.5)
                    ]
                    cp_after: Optional[float] = min(cp_after_list) if cp_after_list else None
                    rev_hi = min(
                        ceremony_end_bound - 0.25,
                        (cp_after + 0.5) if cp_after is not None else min(eff_jt_b - 2.0, prev_j_jump_t + 2.2),
                    )
                    rev_lo = max(w_st, rev_hi - 3.6)
                    if rev_hi > rev_lo + 1.4:
                        late_cands: List[Tuple[int, float, Dict[str, Any]]] = []
                        for a_b in sf_actions:
                            imp_b = float(a_b.get("impact_sec") or a_b.get("start_sec") or 0.0)
                            if _in_opp_window(imp_b):
                                continue
                            if (prev_j_jump_t - 0.4) <= imp_b <= rev_hi:
                                is_unmatched_or_1pt = 0 if (a_b.get("sb_jump_idx") is None or int(a_b.get("points") or 1) < 2) else 1
                                late_cands.append((is_unmatched_or_1pt, -imp_b, a_b))
                        raw_d_rev = max(
                            j_pts_b,
                            int(j_b.get("raw_delta") or 0),
                            _parse_score_delta(str(j_b.get("score_before") or ""), str(j_b.get("score_after") or ""), norm_focus),
                        )
                        if late_cands:
                            late_cands.sort(key=lambda t: (t[0], t[1]))
                            win_a = late_cands[0][2]
                            win_a["sb_corroborated_pts"] = j_pts_b
                            win_a["sb_jump_idx"] = j_idx_b
                            win_a["sb_prev_t"] = j_prev_b
                            win_a["sb_jump_t"] = j_raw_t_b
                            win_a["sb_score_before"] = str(j_b.get("score_before") or "")
                            win_a["sb_score_after"] = str(j_b.get("score_after") or "")
                            win_a["sb_raw_delta"] = raw_d_rev
                            win_a["sb_delayed_2pt_review"] = True
                            win_a["start_sec"] = min(float(win_a.get("start_sec") or rev_lo), round(rev_lo, 2))
                            win_a["end_sec"] = max(float(win_a.get("end_sec") or rev_hi), round(rev_hi, 2))
                            win_a["duration"] = round(max(1.5, float(win_a["end_sec"]) - float(win_a["start_sec"])), 2)
                            claimed_jump_indices.add(j_idx_b)
                        else:
                            sf_actions.append({
                                "media_path": video_path,
                                "media_type": "video",
                                "video_duration": total_dur,
                                "start_sec": round(rev_lo, 2),
                                "end_sec": round(rev_hi, 2),
                                "duration": round(max(1.5, rev_hi - rev_lo), 2),
                                "impact_sec": round(rev_hi - 1.2, 2),
                                "action_tag": "head_kick",
                                "reason_ko": f"심판 합의 판독 +2점 구간({j_b.get('score_before','')}->{j_b.get('score_after','')})",
                                "impact_score": 10,
                                "caption_hint_ko": "",
                                "is_climax": False,
                                "scorer": norm_focus,
                                "points": j_pts_b,
                                "needs_replay": True,
                                "strike_first": True,
                                "sb_recall_candidate": True,
                                "sb_delayed_2pt_review": True,
                                "sb_confirmed_hero_pts": 0,
                                "sb_corroborated_pts": j_pts_b,
                                "sb_raw_delta": raw_d_rev,
                                "sb_jump_idx": j_idx_b,
                                "sb_prev_t": j_prev_b,
                                "sb_jump_t": j_raw_t_b,
                                "sb_score_before": str(j_b.get("score_before") or ""),
                                "sb_score_after": str(j_b.get("score_after") or ""),
                                "opp_attack_pairs": list(opp_attack_pairs_sf),
                                "opp_attack_times": [round(p[0], 2) for p in opp_attack_pairs_sf],
                            })
                            injected_sb_count += 1
                            claimed_jump_indices.add(j_idx_b)

        # Hybrid Recall Safety Net (0 extra API cost): inject any uncovered hero scoreboard jump
        # into the Strike-First candidate pool so the zoomed microscope visually verifies EVERY hero scoring moment
        # (including consecutive +1 -> +2 winning bursts like 5:7->6:7->8:7!).
        for j_idx, j in enumerate(hero_score_jumps):
            prev_t = float(j["prev_t"])
            jump_t = float(j["jump_t"])
            j_pts = int(j["points"])
            raw_delta = int(j.get("raw_delta") or j_pts)
            # Allow late-match winning scores whose confirmation appears on the post-match scoreboard zoom-in (jump_t > ceremony_end_bound while prev_t < ceremony_end_bound)
            if prev_t >= ceremony_end_bound - 0.5:
                continue
            eff_jump_t = min(jump_t, ceremony_end_bound - 0.35) if jump_t >= ceremony_end_bound + 0.2 else jump_t
            if j_idx in claimed_jump_indices:
                continue
            # For multi-point burst jumps, wide occlusion gaps, or post-buzzer zoom confirmations, anchor around prev_t where the actual strike occurs
            if jump_t >= ceremony_end_bound + 0.2:
                s_lo_rec = max(w_st, prev_t - 3.2)
                s_hi_rec = min(ceremony_end_bound - 0.4, max(s_lo_rec + 3.0, prev_t + 1.4))
            elif (eff_jump_t - prev_t) >= 4.8:
                # Scoreboard occluded for >4.8s between prev_t and jump_t: actual scoring strike usually happens near prev_t-1.8..prev_t+2.6
                s_lo_rec = max(w_st, prev_t - 1.8)
                s_hi_rec = min(ceremony_end_bound - 0.25, min(eff_jump_t - 0.5, s_lo_rec + 4.5))
            else:
                s_hi_rec = min(ceremony_end_bound - 0.25, max(w_st + 2.0, eff_jump_t - (0.25 if j_pts >= 2 else 0.55)))
                s_lo_rec = max(w_st, min(prev_t - 1.90, s_hi_rec - (5.2 if raw_delta >= 3 else 2.8)))
            max_span_rec = 5.4 if raw_delta >= 3 else 4.6
            if s_hi_rec - s_lo_rec > max_span_rec:
                s_lo_rec = max(w_st, s_hi_rec - max_span_rec)
            if s_hi_rec <= s_lo_rec + 1.0:
                continue
            sub_windows: List[Tuple[float, float]] = (
                [(s_lo_rec, round(0.5 * (s_lo_rec + s_hi_rec) + 0.2, 2)), (round(0.5 * (s_lo_rec + s_hi_rec) - 0.2, 2), s_hi_rec)]
                if (raw_delta >= 3 and (s_hi_rec - s_lo_rec) >= 3.8)
                else [(s_lo_rec, s_hi_rec)]
            )
            for w_lo_r, w_hi_r in sub_windows:
                mid_rec = round(0.5 * (w_lo_r + w_hi_r), 2)
                min_inj_gap = 1.0 if j_pts >= 2 else 1.6
                if any(
                    abs(mid_rec - float(a.get("impact_sec") or a.get("start_sec") or 0.0)) < min_inj_gap
                    and (j_pts < 2 or int(a.get("sb_corroborated_pts") or 0) >= 2 or int(a.get("points") or 1) >= 2)
                    for a in sf_actions
                ):
                    continue
                sf_actions.append({
                    "media_path": video_path,
                    "media_type": "video",
                    "video_duration": total_dur,
                    "start_sec": round(w_lo_r, 2),
                    "end_sec": round(w_hi_r, 2),
                    "duration": round(max(1.5, w_hi_r - w_lo_r), 2),
                    "impact_sec": mid_rec,
                    "action_tag": "head_kick" if j_pts >= 2 else "body_kick",
                    "reason_ko": f"득점 구간 정밀 확인({j.get('score_before','')}->{j.get('score_after','')})",
                    "impact_score": 10 if j_pts >= 2 else 9,
                    "caption_hint_ko": "",
                    "is_climax": False,
                    "scorer": norm_focus,
                    "points": j_pts,
                    "needs_replay": j_pts >= 2,
                    "strike_first": True,
                    "sb_recall_candidate": True,
                    "sb_confirmed_hero_pts": 0,
                    "sb_corroborated_pts": j_pts,
                    "sb_raw_delta": max(j_pts, raw_delta),
                    "sb_jump_idx": j_idx,
                    "sb_prev_t": prev_t if len(sub_windows) == 1 else w_lo_r,
                    "sb_jump_t": jump_t if len(sub_windows) == 1 else min(jump_t, w_hi_r + 0.65),
                    "sb_score_before": str(j.get("score_before") or ""),
                    "sb_score_after": str(j.get("score_after") or ""),
                    "opp_attack_pairs": list(opp_attack_pairs_sf),
                    "opp_attack_times": [round(p[0], 2) for p in opp_attack_pairs_sf],
                })
                injected_sb_count += 1

        if opp_attack_pairs_sf:
            for a_it in sf_actions:
                if not a_it.get("opp_attack_pairs"):
                    a_it["opp_attack_pairs"] = list(opp_attack_pairs_sf)

        if len(sf_actions) > 10:
            sf_actions.sort(
                key=lambda x: (
                    -(1 if int(x.get("sb_corroborated_pts") or 0) >= 2 else 0),
                    -(1 if int(x.get("sb_corroborated_pts") or 0) > 0 else 0),
                    -(1 if not x.get("sb_recall_candidate") else 0),
                    -int(x.get("points") or 1),
                    -int(x.get("impact_score") or 7),
                    float(x.get("impact_sec") or x.get("start_sec") or 0.0),
                )
            )
            sf_actions = sf_actions[:10]
        sf_actions.sort(key=lambda x: float(x.get("impact_sec") or x.get("start_sec") or 0.0))

        # Strike-First focused sparring skips the long bowing ceremony VIDEO cut (per user preference:
        # focus 20-30s runtime on pure scoring highlights + crisp ending snapshot PHOTO card only!).
        cer_finish_sec_sf: Optional[float] = cer_finish_from_meta
        c_winner_sf = cer_winner_from_meta
        if sf_ceremonies:
            c_src = sf_ceremonies[-1]
            c_st_sf = max(w_st, float(c_src.get("start_sec") or (ceremony_end_bound - 3.6)))
            c_en_sf = min(ceremony_end_bound, float(c_src.get("end_sec") or (c_st_sf + 3.0)))
            cer_finish_sec_sf = round(0.5 * (c_st_sf + c_en_sf), 2)
            if not c_winner_sf:
                c_winner_sf = str(c_src.get("ceremony_winner") or "").strip().lower()
        elif cer_finish_sec_sf is None and (w_en - w_st) >= 30.0:
            cer_finish_sec_sf = round(max(w_st + 2.0, ceremony_end_bound - 2.4), 2)

        hero_won_sf: Optional[bool] = sb_hero_won
        if hero_won_sf is None and c_winner_sf in ("blue", "red"):
            hero_won_sf = (c_winner_sf == norm_focus)
        fs_pair = sb_scan.get("final_score")

        if sf_actions and use_ai and use_vision:
            cer_guard_sf = (
                max(w_st + 5.0, float(cer_finish_sec_sf) - 2.2)
                if cer_finish_sec_sf is not None
                else (ceremony_end_bound - 0.5)
            )
            # Protect buzzer-beater winning scores right before arm-raise ceremony (e.g. 207..210.5s throw before 213s ceremony)
            if hero_score_jumps:
                late_prev_ts = [float(j["prev_t"]) for j in hero_score_jumps if float(j["prev_t"]) < ceremony_end_bound - 0.5]
                if late_prev_ts:
                    last_hero_prev = max(late_prev_ts)
                    cer_ceil = (
                        min(ceremony_end_bound - 0.25, float(cer_finish_sec_sf) - 0.8)
                        if cer_finish_sec_sf is not None
                        else (ceremony_end_bound - 0.25)
                    )
                    if last_hero_prev + 2.2 > cer_guard_sf and cer_ceil > cer_guard_sf:
                        cer_guard_sf = min(cer_ceil, last_hero_prev + 2.2)
            micro_rejected_sf: Dict[int, Dict[str, Any]] = {}
            act_upgraded_sf = _inspect_scoring_impacts_with_vision(
                video_path=video_path,
                action_cuts=sf_actions[:10],
                total_dur=total_dur,
                focus_athlete=norm_focus,
                athlete_name=clean_ath_sf,
                window_start=w_st,
                window_end=w_en,
                cer_guard=cer_guard_sf,
                use_ai=use_ai,
                use_vision=use_vision,
                rejected_meta_out=micro_rejected_sf,
            )
            rej_dead_indices_sf = {
                ri for ri, rmeta in micro_rejected_sf.items()
                if rmeta.get("is_foul") or rmeta.get("is_dead_air_or_opp") or rmeta.get("is_sb_recall")
            }
            if not act_upgraded_sf and sf_actions:
                fb_sb = [
                    x for idx_x, x in enumerate(sf_actions)
                    if idx_x not in rej_dead_indices_sf
                    and int(x.get("sb_corroborated_pts") or 0) > 0
                    and not _in_opp_window(float(x.get("impact_sec") or x.get("start_sec") or 0.0))
                ]
                fb_kicks = [
                    x for idx_x, x in enumerate(sf_actions)
                    if idx_x not in rej_dead_indices_sf
                    and str(x.get("action_tag") or "").lower() != "throw_score"
                    and not x.get("sb_recall_candidate")
                ]
                fb_non_dead = [
                    x for idx_x, x in enumerate(sf_actions)
                    if idx_x not in rej_dead_indices_sf
                ]
                fb_pool = fb_sb if fb_sb else (fb_kicks if fb_kicks else (fb_non_dead if fb_non_dead else list(sf_actions)))
                fb_pool.sort(
                    key=lambda x: (
                        -(1 if x.get("sb_corroborated_pts") else 0),
                        -int(x.get("points") or 1),
                        -int(x.get("impact_score") or 7),
                        float(x.get("impact_sec") or x.get("start_sec") or 0.0),
                    )
                )
                keep_fb_n = min(5, len(fb_pool)) if fb_sb else min(3, len(fb_pool))
                act_upgraded_sf = fb_pool[:keep_fb_n]
                print(
                    f"[Step 2] [ReelEditor] 타격 직접 판독 현미경 전체 제외 폴백 -> "
                    f"{'전광판 득점' if fb_sb else '1차 확정 킥'} 후보 {len(act_upgraded_sf)}건 보존"
                )
            elif len(act_upgraded_sf) <= 2 and len(hero_score_jumps) >= 3:
                # Scoreboard proved >=3 distinct hero scoring moments, yet microscope kept <=2 (risk of 12-14s stub):
                # safely top up from non-overlapping scoreboard-corroborated candidates that were NOT rejected as foul/dead-air/sb_recall!
                existing_ts = [float(x.get("impact_sec") or x.get("start_sec") or 0.0) for x in act_upgraded_sf]
                sb_extras = [
                    x for idx_x, x in enumerate(sf_actions)
                    if idx_x not in rej_dead_indices_sf
                    and int(x.get("sb_corroborated_pts") or 0) > 0
                    and not _in_opp_window(float(x.get("impact_sec") or x.get("start_sec") or 0.0))
                    and not any(abs(float(x.get("impact_sec") or x.get("start_sec") or 0.0) - et) < 2.2 for et in existing_ts)
                ]
                sb_extras.sort(key=lambda x: (-int(x.get("points") or 1), float(x.get("impact_sec") or x.get("start_sec") or 0.0)))
                added_n = 0
                for ex_c in sb_extras:
                    if len(act_upgraded_sf) >= 4:
                        break
                    ex_t = float(ex_c.get("impact_sec") or ex_c.get("start_sec") or 0.0)
                    if any(abs(ex_t - et) < 2.2 for et in existing_ts):
                        continue
                    act_upgraded_sf.append(ex_c)
                    existing_ts.append(ex_t)
                    added_n += 1
                if added_n > 0:
                    print(
                        f"[Step 2] [ReelEditor] 전광판 다득점({len(hero_score_jumps)}구간) 과소통과 보강 -> "
                        f"득점 컷 +{added_n}건 복구 (총 {len(act_upgraded_sf)}건)"
                    )
        else:
            act_upgraded_sf = list(sf_actions[:10])

        # Deduplicate duplicate detections of the same strike, while preserving distinct back-to-back scoring combos!
        act_upgraded_sf.sort(
            key=lambda x: (
                -(1 if int(x.get("max_single_strike_pts") or 0) >= 2 else 0),
                -(1 if int(x.get("sb_corroborated_pts") or 0) >= 2 else 0),
                -(1 if int(x.get("sb_corroborated_pts") or 0) > 0 else 0),
                -int(x.get("points") or 0),
                -int(x.get("impact_score") or 7),
                float(x.get("impact_sec") or x.get("start_sec") or 0.0),
            )
        )
        dedup_sf: List[Dict[str, Any]] = []
        for it_sf in act_upgraded_sf:
            t_sf = float(it_sf.get("impact_sec") if it_sf.get("impact_sec") is not None else it_sf.get("start_sec") or 0.0)
            j_id_cur = it_sf.get("sb_jump_idx")
            is_dup_sf = False
            for k in dedup_sf:
                tk = float(k.get("impact_sec") if k.get("impact_sec") is not None else k.get("start_sec") or 0.0)
                j_id_k = k.get("sb_jump_idx")
                distinct_jumps = (j_id_cur is not None and j_id_k is not None and j_id_cur != j_id_k)
                if distinct_jumps:
                    # Two separate official scoreboard jumps (e.g. 5:7->6:7 followed immediately by 6:7->8:7):
                    # NEVER discard either — let combo_merged_sf union them into one seamless climax cut!
                    continue
                if abs(t_sf - tk) < 1.8:
                    # Preserve wider verified end_sec / +2pt corroboration before deduplicating same-jump duplicates
                    if int(it_sf.get("sb_corroborated_pts") or 0) > int(k.get("sb_corroborated_pts") or 0):
                        k["sb_corroborated_pts"] = int(it_sf["sb_corroborated_pts"])
                    is_dup_sf = True
                    break
            if is_dup_sf:
                continue
            dedup_sf.append(it_sf)

        dedup_sf.sort(key=lambda x: float(x.get("start_sec") or 0.0))

        # Merge consecutive back-to-back hero scoring combos (e.g. +1pt body kick -> immediate +2pt winning throw)
        # into ONE seamless continuous highlight cut instead of chopping mid-exchange!
        combo_merged_sf: List[Dict[str, Any]] = []
        for cur_c in dedup_sf:
            if not combo_merged_sf:
                combo_merged_sf.append(cur_c)
                continue
            prev_c = combo_merged_sf[-1]
            p_st = float(prev_c.get("start_sec") or 0.0)
            p_en = float(prev_c.get("end_sec") or (p_st + float(prev_c.get("duration") or 2.0)))
            c_st = float(cur_c.get("start_sec") or 0.0)
            c_en = float(cur_c.get("end_sec") or (c_st + float(cur_c.get("duration") or 2.0)))
            combined_span = max(p_en, c_en) - min(p_st, c_st)
            if (
                c_st <= p_en + 0.65
                and combined_span <= 6.2
                and prev_c.get("hard_end_sec") is None
                and cur_c.get("hard_start_sec") is None
            ):
                new_st_m = round(min(p_st, c_st), 2)
                new_en_m = round(max(p_en, c_en), 2)
                if new_en_m - new_st_m > 5.6:
                    # Trim earliest lead-in slightly so merged combo stays punchy (<=5.6s) without clipping the finishing 2pt landing
                    first_imp_p = float(prev_c.get("impact_sec") or (p_st + 1.0))
                    new_st_m = round(min(first_imp_p - 0.75, new_en_m - 5.6), 2)
                    new_st_m = max(round(min(p_st, c_st), 2), new_st_m)
                prev_pts_m = max(int(prev_c.get("max_single_strike_pts") or 0), int(prev_c.get("points") or 1))
                cur_pts_m = max(int(cur_c.get("max_single_strike_pts") or 0), int(cur_c.get("points") or 1))
                dom_c = cur_c if (cur_pts_m, float(cur_c.get("impact_sec") or c_st)) >= (prev_pts_m, float(prev_c.get("impact_sec") or p_st)) else prev_c
                merged_c = dict(dom_c)
                merged_c["start_sec"] = new_st_m
                merged_c["end_sec"] = new_en_m
                merged_c["duration"] = round(max(1.4, new_en_m - new_st_m), 2)
                merged_c["is_combo_cut"] = True
                merged_c["hard_start_sec"] = prev_c.get("hard_start_sec")
                merged_c["hard_end_sec"] = cur_c.get("hard_end_sec")
                merged_c["points"] = max(int(prev_c.get("points") or 1), int(cur_c.get("points") or 1))
                merged_c["max_single_strike_pts"] = max(prev_pts_m, cur_pts_m)
                merged_c["sb_corroborated_pts"] = max(int(prev_c.get("sb_corroborated_pts") or 0), int(cur_c.get("sb_corroborated_pts") or 0))
                if (
                    prev_c.get("sb_jump_idx") is not None
                    and cur_c.get("sb_jump_idx") is not None
                    and prev_c.get("sb_jump_idx") != cur_c.get("sb_jump_idx")
                ):
                    merged_c["sb_raw_delta"] = int(prev_c.get("sb_raw_delta") or 0) + int(cur_c.get("sb_raw_delta") or 0)
                else:
                    merged_c["sb_raw_delta"] = max(int(prev_c.get("sb_raw_delta") or 0), int(cur_c.get("sb_raw_delta") or 0))
                merged_c["needs_replay"] = bool(prev_c.get("needs_replay")) or bool(cur_c.get("needs_replay")) or merged_c["max_single_strike_pts"] >= 2
                merged_c["impact_score"] = max(int(prev_c.get("impact_score") or 8), int(cur_c.get("impact_score") or 8))
                all_vs = list(prev_c.get("verified_strikes") or []) + list(cur_c.get("verified_strikes") or [])
                all_vs.sort(key=lambda s: float(s.get("impact_sec") or 0.0))
                dedup_vs: List[Dict[str, Any]] = []
                for vs_i in all_vs:
                    if dedup_vs and abs(float(vs_i.get("impact_sec") or 0.0) - float(dedup_vs[-1].get("impact_sec") or 0.0)) < 0.55:
                        if int(vs_i.get("points") or 0) > int(dedup_vs[-1].get("points") or 0):
                            dedup_vs[-1] = vs_i
                        continue
                    dedup_vs.append(vs_i)
                if dedup_vs:
                    merged_c["verified_strikes"] = dedup_vs[:4]
                combo_merged_sf[-1] = merged_c
                print(
                    f"[Step 2] [ReelEditor] 연속 득점 콤보 통합: [{p_st:.2f}..{p_en:.2f}s] + [{c_st:.2f}..{c_en:.2f}s] "
                    f"-> [{new_st_m:.2f}..{new_en_m:.2f}s] (최고 +{merged_c['max_single_strike_pts']}점)"
                )
            else:
                if c_en <= p_en + 0.35:
                    # cur_c is already fully contained inside prev_c: absorb metadata without creating a backwards time-jump duplicate!
                    prev_c["points"] = max(int(prev_c.get("points") or 1), int(cur_c.get("points") or 1))
                    prev_c["max_single_strike_pts"] = max(
                        int(prev_c.get("max_single_strike_pts") or 0),
                        int(cur_c.get("max_single_strike_pts") or 0),
                    )
                    prev_c["sb_corroborated_pts"] = max(
                        int(prev_c.get("sb_corroborated_pts") or 0),
                        int(cur_c.get("sb_corroborated_pts") or 0),
                    )
                    continue
                if c_st < p_en + 0.10:
                    if c_en > p_en + 0.95:
                        cur_c = dict(cur_c)
                        cur_c["start_sec"] = round(p_en + 0.10, 2)
                        cur_c["duration"] = round(max(0.85, c_en - cur_c["start_sec"]), 2)
                    else:
                        continue
                combo_merged_sf.append(cur_c)

        max_act_sf = max(1, min(10, max_keep))
        if len(combo_merged_sf) > max_act_sf:
            combo_merged_sf.sort(
                key=lambda x: (
                    -(1 if int(x.get("max_single_strike_pts") or 0) >= 2 else 0),
                    -(1 if int(x.get("sb_corroborated_pts") or 0) >= 2 else 0),
                    -(1 if int(x.get("sb_corroborated_pts") or 0) > 0 else 0),
                    -int(x.get("impact_score") or 7),
                    float(x.get("start_sec") or 0.0),
                )
            )
            combo_merged_sf = combo_merged_sf[:max_act_sf]
            combo_merged_sf.sort(key=lambda x: float(x.get("start_sec") or 0.0))
        res_sf = list(combo_merged_sf)
        # Rule B: For low-action / 0-or-1 +2pt matches, top up with active protagonist evasion & offense face-off moments
        n_2pt_sf = sum(1 for c in res_sf if _is_2pt_highlight_cut(c))
        est_sf_dur = sum(
            float(c.get("duration") or 2.4) + (4.6 if _is_2pt_highlight_cut(c) else 0.0)
            for c in res_sf
        )
        if n_2pt_sf <= 1 and (len(res_sf) < 4 or est_sf_dur < 17.5):
            added_fo = 0

            def _overlaps_existing_sf(st_c: float, en_c: float, min_gap_s: float = 2.0) -> bool:
                mid_c = 0.5 * (st_c + en_c)
                for ex_c in res_sf:
                    ex_st = float(ex_c.get("start_sec") or 0.0)
                    ex_en = float(ex_c.get("end_sec") or (ex_st + float(ex_c.get("duration") or 2.4)))
                    ex_mid = 0.5 * (ex_st + ex_en)
                    if not (en_c <= ex_st - 0.15 or st_c >= ex_en + 0.15) or abs(mid_c - ex_mid) < min_gap_s:
                        return True
                return False

            # Deduplicate and rank face-off candidates from 1st-pass (evasion_dodge & attack_pressure)
            dedup_fo_pool: List[Dict[str, Any]] = []
            seen_fo_ts: List[float] = []
            sorted_fo = sorted(
                sf_faceoff_pool,
                key=lambda x: (-int(x.get("impact_score") or 6), float(x.get("start_sec") or 0.0)),
            )
            for fo_c in sorted_fo:
                fo_st = max(w_st, float(fo_c.get("start_sec") or 0.0))
                fo_en = min(ceremony_end_bound - 0.5, float(fo_c.get("end_sec") or (fo_st + 2.6)))
                if fo_en - fo_st < 1.8:
                    fo_en = min(ceremony_end_bound - 0.5, fo_st + 2.5)
                if fo_en - fo_st < 1.8:
                    continue
                fo_mid = round(0.5 * (fo_st + fo_en), 2)
                fo_imp = float(fo_c.get("impact_sec") or fo_mid)
                if fo_mid >= ceremony_end_bound - 1.5 or _in_opp_window(fo_mid) or _in_opp_window(fo_imp):
                    continue
                if any(abs(fo_mid - st_prev) < 2.0 for st_prev in seen_fo_ts):
                    continue
                fo_norm = dict(fo_c)
                fo_norm["start_sec"] = round(fo_st, 2)
                fo_norm["end_sec"] = round(min(fo_st + 2.8, fo_en), 2)
                fo_norm["duration"] = round(max(2.0, min(2.8, fo_norm["end_sec"] - fo_norm["start_sec"])), 2)
                fo_norm["impact_sec"] = round(max(fo_norm["start_sec"], min(fo_norm["end_sec"], fo_imp)), 2)
                dedup_fo_pool.append(fo_norm)
                seen_fo_ts.append(fo_mid)

            # Alternate evasion_dodge & attack_pressure for visual variety
            ev_list = [f for f in dedup_fo_pool if str(f.get("action_tag") or "") == "evasion_dodge"]
            ap_list = [f for f in dedup_fo_pool if str(f.get("action_tag") or "") != "evasion_dodge"]
            interleaved_fo: List[Dict[str, Any]] = []
            for ii in range(max(len(ev_list), len(ap_list))):
                if ii < len(ev_list):
                    interleaved_fo.append(ev_list[ii])
                if ii < len(ap_list):
                    interleaved_fo.append(ap_list[ii])

            for fo_pick in interleaved_fo:
                if len(res_sf) >= 5 and est_sf_dur >= 20.0:
                    break
                if len(res_sf) >= 6:
                    break
                if _overlaps_existing_sf(float(fo_pick["start_sec"]), float(fo_pick["end_sec"]), min_gap_s=2.0):
                    continue
                res_sf.append(fo_pick)
                est_sf_dur += float(fo_pick["duration"])
                added_fo += 1

            # Fallback active clash peaks if still < 4 cuts and < 18.0s
            if len(res_sf) < 4 and est_sf_dur < 18.0:
                for pk in clash_peaks:
                    if len(res_sf) >= 5 or est_sf_dur >= 20.0:
                        break
                    pk_f = float(pk)
                    if pk_f >= ceremony_end_bound - 1.5 or _in_opp_window(pk_f):
                        continue
                    if any(abs(pk_f - float(o_p[0])) < 1.2 for o_p in opp_attack_pairs_sf):
                        continue
                    pk_st = round(max(w_st, pk_f - 1.2), 2)
                    pk_en = round(min(ceremony_end_bound - 0.5, pk_f + 1.4), 2)
                    if pk_en - pk_st < 1.8:
                        continue
                    if _overlaps_existing_sf(pk_st, pk_en, min_gap_s=2.5):
                        continue
                    res_sf.append({
                        "media_path": video_path,
                        "media_type": "video",
                        "video_duration": total_dur,
                        "start_sec": pk_st,
                        "end_sec": pk_en,
                        "duration": round(pk_en - pk_st, 2),
                        "impact_sec": round(pk_f, 2),
                        "action_tag": "attack_pressure",
                        "reason_ko": "주인공 대치 공격·압박 장면",
                        "impact_score": 6,
                        "caption_hint_ko": "",
                        "is_climax": False,
                        "scorer": norm_focus,
                        "points": 0,
                        "max_single_strike_pts": 0,
                        "needs_replay": False,
                        "strike_first": True,
                        "is_faceoff_action": True,
                    })
                    est_sf_dur += round(pk_en - pk_st, 2)
                    added_fo += 1

            if added_fo > 0:
                res_sf.sort(key=lambda x: float(x.get("start_sec") or 0.0))
                print(
                    f"[Step 2] [ReelEditor] 저득점/소강 구간 보강(+2점 {n_2pt_sf}건) -> "
                    f"주인공 회피·공격 대치 장면 +{added_fo}건 추가"
                )
        if res_sf:
            for it_r in res_sf:
                it_r["hero_won"] = hero_won_sf
                it_r["hero_label"] = hero_label_sf
            if isinstance(fs_pair, (tuple, list)) and len(fs_pair) == 2:
                res_sf[-1]["final_score"] = (int(fs_pair[0]), int(fs_pair[1]))
            if cer_finish_sec_sf is not None:
                res_sf[-1]["ceremony_finish_sec"] = cer_finish_sec_sf
            best_sf = max(
                res_sf,
                key=lambda x: (
                    int(x.get("max_single_strike_pts") or 0) >= 2,
                    str(x.get("primary_strike_type") or "") in ("head_kick", "throw_score", "crouch_spin_kick"),
                    int(x.get("points") or 0) >= 2,
                    int(x.get("sb_corroborated_pts") or 0) > 0,
                    int(x.get("impact_score") or 7),
                    float(x.get("start_sec") or 0.0),
                ),
            )
            best_sf["is_climax"] = True
        print(
            f"[Step 2] [ReelEditor] 타격 직접 판독 정밀 검증 완료: 후보 {len(sf_actions)}건"
            f"(득점보강 +{injected_sb_count}건) -> 검증 통과 {len(res_sf)}건 (인사영상 제외·엔딩사진 유지, 상태: 성공)"
        )
        return res_sf

    last_hero_jump_t = max((float(j["jump_t"]) for j in hero_score_jumps), default=0.0)
    if hero_score_jumps and (ceremony_end_bound - last_hero_jump_t) >= 8.0:
        # Match ended early inside the recording (e.g. 6:0 at 68s in an 84s clip) — anchor to arm-raise & bow!
        cer_lo = max(w_st + 2.0, last_hero_jump_t + 3.0)
        cer_hi = min(ceremony_end_bound - 1.0, last_hero_jump_t + 11.5)
        bow_cands = [r for r in timeline if cer_lo <= float(r["t"]) <= cer_hi and float(r.get("span") or 1.0) < 0.62]
        if bow_cands:
            target_bow = min(cer_hi, last_hero_jump_t + 7.2)
            ceremony_peak = float(min(bow_cands, key=lambda r: abs(float(r["t"]) - target_bow))["t"])
        else:
            ceremony_peak = round(min(cer_hi, max(cer_lo, last_hero_jump_t + 7.2)), 2)
    elif final_sb_clip and (w_en - w_st) >= 30.0:
        ceremony_peak = round(max(w_st + 2.0, ceremony_end_bound - 3.6), 2)

    merged: List[Dict[str, Any]] = []

    # Priority-1: seed mandatory scoreboard-confirmed hero scoring candidates FIRST
    for j in hero_score_jumps:
        prev_t = float(j["prev_t"])
        jump_t = float(j["jump_t"])
        j_pts = int(j["points"])
        min_act_floor = w_st + (3.5 if (w_en - w_st) >= 30.0 else 0.5)
        cer_guard = (float(ceremony_peak) - 2.5) if ceremony_peak is not None else (ceremony_end_bound - 1.5)
        lo_s = max(min_act_floor, min(prev_t - 1.6, jump_t - 3.8))
        lo_s = max(min_act_floor, max(lo_s, jump_t - 5.0))
        hi_s = max(lo_s + 0.6, min(cer_guard, jump_t - 0.3))
        j_rows = [r for r in timeline if lo_s <= float(r["t"]) <= hi_s]
        if j_rows:
            best_t = float(max(j_rows, key=lambda r: float(r["score"]))["t"])
        else:
            best_t = max(w_st + 1.4, min(w_en - 1.4, jump_t - 1.6))
        j_st = max(w_st, round(best_t - 1.5, 2))
        j_en = min(w_en, round(best_t + 1.6, 2))
        merged.append({
            "media_path": video_path,
            "media_type": "video",
            "start_sec": j_st,
            "end_sec": max(j_st + 1.8, j_en),
            "duration": round(max(1.8, min(3.6, j_en - j_st)), 2),
            "center_sec": round(best_t, 2),
            "score": 1.0 if j_pts >= 2 else 0.95,
            "points": j_pts,
            "sb_confirmed_hero_pts": j_pts,
            "sb_prev_t": prev_t,
            "sb_jump_t": jump_t,
            "sb_score_before": str(j.get("score_before") or ""),
            "sb_score_after": str(j.get("score_after") or ""),
            "action_tag": "body_kick" if j_pts == 1 else "head_kick",
            "reason_ko": f"전광판 득점 확인({j.get('score_before')}->{j.get('score_after')})",
            "impact_score": 10 if j_pts >= 2 else 9,
            "caption_hint_ko": "",
            "video_duration": total_dur,
        })

    sb_centers = [float(m["center_sec"]) for m in merged if int(m.get("sb_confirmed_hero_pts") or 0) > 0]

    def _snap_to_local_peak(st: float, en: float) -> Tuple[float, float, float]:
        if not timeline or st >= w_en - 12.0:
            return st, en, round((st + en) * 0.5, 2)
        win_rows = [r for r in timeline if (st - 4.0) <= r["t"] <= (en + 1.5)]
        if not win_rows:
            return st, en, round((st + en) * 0.5, 2)
        best = max(win_rows, key=lambda r: r["score"])
        cur_rows = [r for r in timeline if st <= r["t"] <= en]
        cur_best = max((r["score"] for r in cur_rows), default=0.0)
        if best["score"] > cur_best + 0.08:
            c_t = float(best["t"])
            return max(w_st, round(c_t - 1.3, 2)), min(w_en, round(c_t + 1.5, 2)), round(c_t, 2)
        return st, en, round((st + en) * 0.5, 2)

    for h in (raw_highlights or []):
        if not isinstance(h, dict):
            continue
        try:
            st = float(h.get("start_sec", 0.0))
            en = float(h.get("end_sec", st + 2.6))
        except (TypeError, ValueError):
            continue
        st_sn, en_sn, c_t = _snap_to_local_peak(st, en)
        if _in_opp_window(c_t) or c_t >= ceremony_end_bound - 1.5:
            continue
        if any(abs(c_t - sc_t) < 3.2 for sc_t in sb_centers):
            continue
        merged.append({
            **dict(h),
            "media_path": video_path,
            "media_type": "video",
            "start_sec": round(st_sn, 2),
            "end_sec": round(max(st_sn + 1.8, en_sn), 2),
            "duration": round(max(1.8, min(3.6, en_sn - st_sn)), 2),
            "center_sec": round(c_t, 2),
            "score": round(max(1, min(10, int(h.get("impact_score") or 7))) / 10.0, 4),
            "video_duration": total_dur,
        })

    for pk in clash_peaks:
        if _in_opp_window(pk) or pk >= ceremony_end_bound - 1.5:
            continue
        if any(abs(pk - sc_t) < 3.2 for sc_t in sb_centers):
            continue
        if any(abs(pk - float(m["center_sec"])) < 5.5 for m in merged):
            continue
        m_st = round(max(w_st, pk - 1.3), 2)
        m_en = round(min(w_en, pk + 1.5), 2)
        merged.append({
            "media_path": video_path,
            "media_type": "video",
            "start_sec": m_st,
            "end_sec": m_en,
            "duration": round(max(1.8, m_en - m_st), 2),
            "center_sec": round(pk, 2),
            "score": 0.7,
            "action_tag": "combo_exchange",
            "reason_ko": "",
            "impact_score": 7,
            "caption_hint_ko": "",
            "video_duration": total_dur,
        })

    if ceremony_peak is not None and not any(m.get("is_ceremony") for m in merged):
        c_st = round(max(w_st, ceremony_peak - 1.5), 2)
        c_en = round(min(ceremony_end_bound, ceremony_peak + 1.5), 2)
        if c_en < c_st + 1.8:
            c_en = round(min(w_en, c_st + 1.8), 2)
        merged.append({
            "media_path": video_path,
            "media_type": "video",
            "start_sec": c_st,
            "end_sec": c_en,
            "duration": round(max(1.8, c_en - c_st), 2),
            "center_sec": round(ceremony_peak, 2),
            "score": 0.85,
            "is_ceremony": True,
            "sb_confirmed_ceremony": bool(sb_hero_won is True),
            "action_tag": "victory_bow",
            "reason_ko": "경기 종료 선언 및 인사",
            "impact_score": 8,
            "caption_hint_ko": "승리의 순간 · 무도의 예의",
            "video_duration": total_dur,
        })

    merged.sort(key=lambda m: float(m["center_sec"]))
    if len(merged) > 15:
        sb_locked = [m for m in merged if int(m.get("sb_confirmed_hero_pts") or 0) > 0]
        ceremony_items = [m for m in merged if m.get("is_ceremony") or (not sb_locked and float(m["center_sec"]) >= w_en - 6.0)]
        action_items = [m for m in merged if m not in sb_locked and m not in ceremony_items]
        target_act = max(0, 15 - len(sb_locked) - min(1, len(ceremony_items)))
        kept_act: List[Dict[str, Any]] = []
        used_centers: set[float] = set()
        if target_act > 0 and action_items:
            span_act = max(1.0, (w_en - 12.0) - w_st)
            b_size = span_act / 3.0
            for bi in range(3):
                b_lo = w_st + bi * b_size
                b_hi = w_st + (bi + 1) * b_size + 0.1
                b_rows = [m for m in action_items if b_lo <= float(m["center_sec"]) < b_hi]
                b_rows.sort(key=lambda m: int(m.get("impact_score") or 7), reverse=True)
                for br in b_rows[:4]:
                    if len(kept_act) >= target_act:
                        break
                    c_val = float(br["center_sec"])
                    if c_val not in used_centers:
                        kept_act.append(br)
                        used_centers.add(c_val)
            rem_rows = [m for m in action_items if float(m["center_sec"]) not in used_centers]
            rem_rows.sort(key=lambda m: int(m.get("impact_score") or 7), reverse=True)
            for rr in rem_rows:
                if len(kept_act) >= target_act:
                    break
                kept_act.append(rr)
        merged = sorted(sb_locked + kept_act[:target_act] + ceremony_items[:1], key=lambda m: float(m["center_sec"]))

    if not merged:
        return []

    clean_ath = str(athlete_name or "").strip()
    api_key, openai_key = _resolve_api_keys()
    if not (use_ai and use_vision and (api_key or openai_key)):
        return merged[:max_keep]

    sheets = _build_candidate_verification_sheets(video_path, merged, cols=5, max_rows_per_sheet=5)
    if not sheets:
        return merged[:max_keep]

    hero_label = f"청 {clean_ath}" if (norm_focus == "blue" and clean_ath) else (
        f"홍 {clean_ath}" if (norm_focus == "red" and clean_ath) else ("청선수" if norm_focus == "blue" else "홍선수")
    )
    focus_rule = (
        f"Hero athlete is BLUE (파란 호구·헤드기어, scoreboard RIGHT blue side; '{hero_label}'). "
        "STRICT HERO-ONLY FILTER: Inspect BOTH the athletes' protector colors AND the top scoreboard (RED left : BLUE right). "
        "SET keep=false AND attacker='red' whenever RED (홍) kicks/throws BLUE, whenever BLUE falls/kneels/retreats from RED's attack, "
        "OR whenever RED's score on the left of the scoreboard increases! "
        "SET keep=true ONLY when BLUE visibly kicks, throws, presses forward, lands a strike, BLUE's score increases, or respectful ending mutual bow (attacker='ceremony'). "
        "For ending ceremony, inspect which arm the referee raises: set ceremony_winner='blue' or 'red' accurately."
        if norm_focus == "blue"
        else (
            f"Hero athlete is RED (빨간 호구·헤드기어, scoreboard LEFT red side; '{hero_label}'). "
            "STRICT HERO-ONLY FILTER: Inspect BOTH the athletes' protector colors AND the top scoreboard (RED left : BLUE right). "
            "SET keep=false AND attacker='blue' whenever BLUE (청) kicks/throws RED, whenever RED falls/kneels/retreats from BLUE's attack, "
            "OR whenever BLUE's score on the right of the scoreboard increases! "
            "SET keep=true ONLY when RED visibly kicks, throws, presses forward, lands a strike, RED's score increases, or respectful ending mutual bow (attacker='ceremony'). "
            "For ending ceremony, inspect which arm the referee raises: set ceremony_winner='blue' or 'red' accurately."
            if norm_focus == "red"
            else "Keep exciting mutual exchanges, kicks, throws, and ending ceremony."
        )
    )
    prompt = (
        f"You are a Korean Hapkido match highlight editor inspecting {len(merged)} numbered candidate rows (#1..#{len(merged)}).\n"
        "Each row shows 5 wide consecutive frames (offsets -1.2s, -0.6s, 0.0s, +0.6s, +1.4s) showing the top scoreboard AND both athletes.\n"
        f"{focus_rule}\n\n"
        "For EVERY row 1..N return a JSON object inside `reviews` array:\n"
        "- row: integer (1-based row number)\n"
        "- keep: boolean (FALSE for idle standing, waiting, walking, referee talking pause, OR ANY opponent attack/score; TRUE ONLY for hero's active kicks, throws, forward pressure, hero scoring, or ending bow)\n"
        "- attacker: 'blue' | 'red' | 'both' | 'ceremony' | 'idle'\n"
        "- hero_scored_points: integer (0, 1, or 2 — set to 2 when hero's score jumps by +2 on the scoreboard or a clear 2pt head kick/throw lands; 1 for clear body kick point; else 0)\n"
        "- ceremony_winner: 'blue' | 'red' | 'tie' | 'unknown' (only meaningful for attacker='ceremony')\n"
        "- refined_start_sec: number (exact start covering wind-up)\n"
        "- refined_end_sec: number (exact end covering impact/follow-through, 1.8 to 3.6s after start)\n"
        "- impact_sec: number (exact peak kick/throw contact timestamp)\n"
        "- impact_score: integer 1..10 (10=hero +2pt/head kick/decisive throw, 9=crisp hero kick hit, 8=strong hero pressure/clinch, <=5=skip)\n"
        "- is_climax_replay_worthy: boolean (TRUE when hero visibly lands a clean kick/throw or scores +2pt)\n"
        f"- caption_ko: 0..14 Korean chars written like a live Korean sports broadcast matching the ACTUAL visible frames. "
        f"FORBIDDEN words: '파란 선수', '빨간 선수', '발차기 시도', '학부모', '테이크다운', '태클', 'KO'. "
        f"You may use '{hero_label}' naturally (e.g. '{hero_label} +2점 득점', '날카로운 선제 발차기', '치열한 근접 공방'). "
        f"For ceremony: if hero won use '승리의 순간 · 무도의 예의', if opponent won NEVER write '승리' — use '끝까지 빛난 투혼 · 무도의 예의'.\n"
        "Return ONLY valid JSON: {\"reviews\": [...]}"
    )

    def _parse_score_pair(raw: Any) -> Optional[Tuple[int, int]]:
        m = re.match(r"^\s*(\d+)\s*[:\-]\s*(\d+)\s*$", str(raw or "").strip())
        if not m:
            return None
        try:
            return int(m.group(1)), int(m.group(2))
        except (TypeError, ValueError):
            return None

    try:
        from concurrent.futures import ThreadPoolExecutor
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        def _verify_single_sheet(
            sheet_idx: int,
            sheet_bytes: bytes,
            row_start_ovr: Optional[int] = None,
            row_end_ovr: Optional[int] = None,
        ) -> List[Dict[str, Any]]:
            r_start = row_start_ovr if row_start_ovr is not None else (sheet_idx * 5 + 1)
            r_end = row_end_ovr if row_end_ovr is not None else (min(len(merged), (sheet_idx + 1) * 5) if len(sheets) > 1 else len(merged))
            sheet_prompt = (
                f"You are a Korean Hapkido match highlight editor inspecting ONLY rows #{r_start}..#{r_end} on this image.\n"
                "Each row shows 5 wide consecutive frames (offsets -1.0s, -0.5s, 0.0s, +0.5s, +1.0s).\n"
                "Each tile has a YELLOW-BORDERED ZOOMED SCOREBOARD INSET at its top-right corner (LEFT red = 홍 score, RIGHT blue = 청 score).\n"
                f"{focus_rule}\n\n"
                f"For EVERY row {r_start}..{r_end} return a JSON object inside `reviews` array:\n"
                "- row: integer (exact red-badge row number shown on the left of each row)\n"
                "- score_start: 'R:B' string read from the zoomed scoreboard inset on the FIRST frame (or '' if occluded)\n"
                "- score_end: 'R:B' string read from the zoomed scoreboard inset on the LAST frame (or '' if occluded)\n"
                "- keep: boolean (FALSE for idle standing, waiting, walking, referee talking pause, OR ANY opponent attack/score; TRUE ONLY for hero's active kicks, throws, forward pressure, hero scoring, or ending bow)\n"
                "- attacker: 'blue' | 'red' | 'both' | 'ceremony' | 'idle'\n"
                "- hero_scored_points: integer (0, 1, or 2 — compare score_start vs score_end AND actual visible strike: body hogu kick=+1, headgear/face kick=+2, clean throw=+2; LOW kick below hogu or GRAB+kick = WARNING foul = 0 pts, keep=false)\n"
                "- ceremony_winner: 'blue' | 'red' | 'tie' | 'unknown' (only meaningful for attacker='ceremony'; compare final score R:B and referee raised arm)\n"
                "- refined_start_sec: number (exact start covering wind-up)\n"
                "- refined_end_sec: number (exact end covering impact/follow-through, 1.8 to 3.6s after start)\n"
                "- impact_sec: number (exact peak kick/throw contact timestamp)\n"
                "- impact_score: integer 1..10 (10=hero +2pt/head kick/decisive throw, 9=crisp hero kick hit, 8=strong hero pressure/clinch, <=5=skip)\n"
                "- is_climax_replay_worthy: boolean (TRUE when hero visibly lands a clean kick/throw or scores +2pt)\n"
                f"- caption_ko: 0..14 Korean chars written like a live Korean sports broadcast matching the ACTUAL visible frames. "
                f"FORBIDDEN words: '파란 선수', '빨간 선수', '발차기 시도', '학부모', '테이크다운', '태클', 'KO'. "
                f"You may use '{hero_label}' naturally (e.g. '{hero_label} +2점 득점', '날카로운 선제 발차기', '치열한 근접 공방'). "
                f"For ceremony: if hero won use '승리의 순간 · 무도의 예의', if opponent won NEVER write '승리' — use '끝까지 빛난 투혼 · 무도의 예의'.\n"
                "Return ONLY valid JSON: {\"reviews\": [...]}"
            )
            raw_json = ""
            def _ver_gem() -> str:
                g_parts: List[Dict[str, Any]] = [
                    {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(sheet_bytes).decode("ascii")}},
                    {"text": sheet_prompt},
                ]
                return Config.call_gemini_rest(
                    api_key=api_key,
                    model=Config.get_gemini_model_for_tier("main"),
                    user_parts=g_parts,
                    temperature=0.1,
                    max_output_tokens=2048,
                    thinking_level="low",
                    response_mime_type="application/json",
                    timeout=60,
                )

            def _ver_oai() -> str:
                content_parts: List[Dict[str, Any]] = [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{base64.b64encode(sheet_bytes).decode('ascii')}",
                            "detail": "high",
                        },
                    },
                    {"text": sheet_prompt},
                ]
                return Config.call_openai_chat_rest(
                    api_key=openai_key,
                    model=Config.get_openai_model("main"),
                    messages=[
                        {
                            "role": "system",
                            "content": "Return ONLY a valid JSON object with key 'reviews' (list of objects).",
                        },
                        {"role": "user", "content": content_parts},
                    ],
                    max_tokens=1500,
                    temperature=0.1,
                    reasoning_effort="low",
                    response_format={"type": "json_object"},
                    prompt_cache_key="lion_reel_verify",
                    timeout=60,
                )

            if Config.prefer_gemini():
                if api_key:
                    try:
                        raw_json = _ver_gem()
                    except Exception as gem_err:
                        print(f"[Step 2] [ReelEditor] 2차 Gemini 정밀 검수 시트 {sheet_idx + 1} 실패(OpenAI 폴백 확인): {gem_err}")
                if not raw_json and openai_key:
                    raw_json = _ver_oai()
            else:
                if openai_key:
                    try:
                        raw_json = _ver_oai()
                    except Exception as oai_err:
                        print(f"[Step 2] [ReelEditor] 2차 OpenAI 정밀 검수 시트 {sheet_idx + 1} 실패(Gemini 폴백): {oai_err}")
                if not raw_json and api_key:
                    raw_json = _ver_gem()
            if not raw_json:
                return []
            try:
                parsed_sh = json.loads(_strip_json_fences(raw_json))
                revs_sh = parsed_sh.get("reviews") if isinstance(parsed_sh, dict) else None
                return [x for x in revs_sh if isinstance(x, dict)] if isinstance(revs_sh, list) else []
            except Exception:
                return []

        reviews: List[Dict[str, Any]] = []
        if len(sheets) == 1:
            reviews = _verify_single_sheet(0, sheets[0])
        else:
            with ThreadPoolExecutor(max_workers=min(3, len(sheets))) as pool:
                for res_list in pool.map(lambda pair: _verify_single_sheet(pair[0], pair[1]), enumerate(sheets)):
                    reviews.extend(res_list)
        if not reviews:
            return merged[:max_keep]

        # Score-jump gap detector: if hero's score increased between two rows (e.g. 0:0 -> 0:2)
        # without a scoring row inside that gap, zoom into up to 2 gaps with 1 mini-sheet!
        if norm_focus in ("blue", "red"):
            scored_timeline: List[Tuple[float, Tuple[int, int], int]] = []
            already_captured_hero_pts: List[float] = []
            for rv in reviews:
                if not isinstance(rv, dict):
                    continue
                try:
                    ri = int(rv.get("row") or 0) - 1
                except (TypeError, ValueError):
                    continue
                if ri < 0 or ri >= len(merged):
                    continue
                c_sec = float(merged[ri]["center_sec"])
                sc0_p = _parse_score_pair(rv.get("score_start"))
                sc1_p = _parse_score_pair(rv.get("score_end"))
                h_pts_rv = 0
                try:
                    h_pts_rv = int(rv.get("hero_scored_points") or 0)
                except (TypeError, ValueError):
                    h_pts_rv = 0
                if h_pts_rv > 0 or (
                    sc0_p is not None
                    and sc1_p is not None
                    and ((sc1_p[1] > sc0_p[1]) if norm_focus == "blue" else (sc1_p[0] > sc0_p[0]))
                ):
                    already_captured_hero_pts.append(c_sec)
                eff_pair = sc1_p or sc0_p
                if eff_pair is not None:
                    h_val = eff_pair[1] if norm_focus == "blue" else eff_pair[0]
                    scored_timeline.append((c_sec, eff_pair, h_val))
            scored_timeline.sort(key=lambda x: x[0])

            gaps: List[Tuple[int, float, float, int]] = []
            for gi in range(len(scored_timeline) - 1):
                t0, (r0, b0), h0 = scored_timeline[gi]
                t1, (r1, b1), h1 = scored_timeline[gi + 1]
                dt = t1 - t0
                dh = h1 - h0
                do = (r1 - r0) if norm_focus == "blue" else (b1 - b0)
                if 3.0 <= dt <= 25.0 and dh > 0 and dh >= do:
                    if not any((t0 - 1.0) <= pt_t <= (t1 + 1.0) for pt_t in already_captured_hero_pts):
                        gaps.append((dh, t0, t1, h1 - h0))
            gaps.sort(key=lambda g: -g[0])

            zoom_cands: List[Dict[str, Any]] = []
            gap_pts_map: List[int] = []
            for _dh, gt0, gt1, g_delta in gaps[:2]:
                lo_g = gt0 + 1.5
                hi_g = gt1 - 1.5
                if hi_g <= lo_g:
                    mid_g = round((gt0 + gt1) * 0.5, 2)
                    g_times = [mid_g]
                else:
                    g_times = []
                    cur_g = lo_g
                    while cur_g <= hi_g + 0.05 and len(g_times) < 4:
                        g_times.append(round(cur_g, 2))
                        cur_g += max(2.0, (hi_g - lo_g) / 3.0)
                for gt in g_times:
                    if len(zoom_cands) >= 4:
                        break
                    zoom_cands.append({
                        "media_path": video_path,
                        "media_type": "video",
                        "start_sec": max(w_st, round(gt - 1.4, 2)),
                        "end_sec": min(w_en, round(gt + 1.6, 2)),
                        "duration": 3.0,
                        "center_sec": gt,
                        "score": 0.95,
                        "action_tag": "body_kick",
                        "reason_ko": f"전광판 점수 상승({g_delta}점) 자동 줌인 검수",
                        "impact_score": 9,
                        "caption_hint_ko": "",
                        "video_duration": total_dur,
                    })
                    gap_pts_map.append(min(3, g_delta))

            if zoom_cands:
                mini_sheets = _build_candidate_verification_sheets(video_path, zoom_cands, cols=5, max_rows_per_sheet=5)
                if mini_sheets:
                    z_revs = _verify_single_sheet(0, mini_sheets[0], row_start_ovr=1, row_end_ovr=len(zoom_cands))
                    base_offset = len(merged)
                    for zi, zc in enumerate(zoom_cands):
                        merged.append(zc)
                    for zrv in z_revs:
                        if not isinstance(zrv, dict):
                            continue
                        try:
                            zr_local = int(zrv.get("row") or 0) - 1
                        except (TypeError, ValueError):
                            continue
                        if 0 <= zr_local < len(zoom_cands):
                            zrv_copy = dict(zrv)
                            zrv_copy["row"] = base_offset + zr_local + 1
                            z_sc0 = _parse_score_pair(zrv_copy.get("score_start"))
                            z_sc1 = _parse_score_pair(zrv_copy.get("score_end"))
                            if (
                                z_sc0 is not None
                                and z_sc1 is not None
                                and ((z_sc1[1] > z_sc0[1]) if norm_focus == "blue" else (z_sc1[0] > z_sc0[0]))
                            ):
                                zrv_copy["hero_scored_points"] = max(
                                    int(zrv_copy.get("hero_scored_points") or 0),
                                    gap_pts_map[zr_local],
                                )
                            reviews.append(zrv_copy)

        verified: List[Dict[str, Any]] = []
        ceremony_kept: List[Dict[str, Any]] = []
        review_by_row: Dict[int, Dict[str, Any]] = {}
        for rv in reviews:
            if not isinstance(rv, dict):
                continue
            try:
                r_idx = int(rv.get("row") or 0) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= r_idx < len(merged):
                review_by_row[r_idx] = rv

        # Ensure every scoreboard-confirmed hero scoring row & hero-won ceremony row is evaluated
        for m_i, base_m in enumerate(merged):
            if m_i not in review_by_row and (
                int(base_m.get("sb_confirmed_hero_pts") or 0) > 0
                or bool(base_m.get("sb_confirmed_ceremony"))
            ):
                review_by_row[m_i] = {
                    "row": m_i + 1,
                    "keep": True,
                    "attacker": "ceremony" if base_m.get("is_ceremony") else (norm_focus or "both"),
                    "hero_scored_points": int(base_m.get("sb_confirmed_hero_pts") or 0),
                    "ceremony_winner": norm_focus if (base_m.get("is_ceremony") and sb_hero_won is True) else "unknown",
                    "refined_start_sec": base_m["start_sec"],
                    "refined_end_sec": base_m["end_sec"],
                    "impact_sec": base_m.get("center_sec", (float(base_m["start_sec"]) + float(base_m["end_sec"])) * 0.5),
                    "impact_score": int(base_m.get("impact_score") or 9),
                    "is_climax_replay_worthy": int(base_m.get("sb_confirmed_hero_pts") or 0) >= 2,
                    "caption_ko": str(base_m.get("caption_hint_ko") or ""),
                }

        for r_idx, rv in sorted(review_by_row.items(), key=lambda kv: kv[0]):
            base_c = merged[r_idx]
            sb_pts = int(base_c.get("sb_confirmed_hero_pts") or 0)
            is_sb_ceremony = bool(base_c.get("is_ceremony") and sb_hero_won is True)

            raw_att = str(rv.get("attacker") or "").strip().lower()
            if raw_att in ("blue", "red", "both", "ceremony", "idle"):
                attacker = raw_att
            elif "ceremony" in raw_att or "인사" in raw_att or "선언" in raw_att:
                attacker = "ceremony"
            elif "홍" in raw_att or "red" in raw_att:
                attacker = "red"
            elif "청" in raw_att or "blue" in raw_att:
                attacker = "blue"
            elif raw_att in ("none", ""):
                attacker = "idle"
            else:
                attacker = raw_att

            keep_val = bool(rv.get("keep", False))
            if sb_pts > 0:
                keep_val = True
                if norm_focus in ("blue", "red"):
                    attacker = norm_focus
            elif is_sb_ceremony:
                keep_val = True
                attacker = "ceremony"

            if not keep_val:
                continue
            if attacker == "idle":
                continue
            if sb_pts <= 0:
                if norm_focus == "blue" and attacker == "red":
                    continue
                if norm_focus == "red" and attacker == "blue":
                    continue

            sc0 = _parse_score_pair(rv.get("score_start"))
            sc1 = _parse_score_pair(rv.get("score_end"))
            if sb_pts <= 0 and sc0 is not None and sc1 is not None:
                r0, b0 = sc0
                r1, b1 = sc1
                # Hard Python scoreboard cross-check: reject opponent scoring unconditionally
                if norm_focus == "blue" and r1 > r0:
                    continue
                if norm_focus == "red" and b1 > b0:
                    continue

            raw_r_st = rv.get("refined_start_sec")
            raw_r_en = rv.get("refined_end_sec")
            try:
                r_st = float(base_c["start_sec"]) if raw_r_st is None else float(raw_r_st)
                r_en = float(base_c["end_sec"]) if raw_r_en is None else float(raw_r_en)
            except (TypeError, ValueError):
                r_st, r_en = float(base_c["start_sec"]), float(base_c["end_sec"])
            if sb_pts > 0 and (r_en - r_st < 1.2 or abs(r_st - float(base_c["start_sec"])) > 4.0):
                r_st, r_en = float(base_c["start_sec"]), float(base_c["end_sec"])
            r_st = max(w_st, min(w_en - 1.2, r_st))
            r_en = max(r_st + 1.8, min(w_en, min(r_st + 3.6, r_en)))
            raw_r_imp = rv.get("impact_sec")
            try:
                r_imp = (r_st + r_en) * 0.5 if raw_r_imp is None else float(raw_r_imp)
            except (TypeError, ValueError):
                r_imp = (r_st + r_en) * 0.5
            r_imp = max(r_st, min(r_en, r_imp))
            try:
                imp_sc = max(1, min(10, int(rv.get("impact_score") or 7)))
            except (TypeError, ValueError):
                imp_sc = 7
            cap_ko = sanitize_reel_copy(str(rv.get("caption_ko") or ""), strip_emoji=True, event_category="sparring_competition")[:16]
            if cap_ko:
                cap_ko = cap_ko.replace("파란 선수", hero_label).replace("빨간 선수", "상대" if norm_focus == "blue" else hero_label)
                cap_ko = cap_ko.replace("발차기 시도", "날카로운 발차기").strip()
            is_ceremony = (attacker == "ceremony")
            if sb_pts <= 0 and not is_ceremony and cap_ko and any(bad in cap_ko for bad in ("대기", "중단", "준비", "정리")):
                continue
            cer_winner = str(rv.get("ceremony_winner") or "").strip().lower()
            hero_won_flag: Optional[bool] = sb_hero_won if is_ceremony else None
            if is_ceremony:
                cer_floor = min(w_en - 20.0, last_hero_jump_t + 1.5) if last_hero_jump_t > 0.0 else (w_en - 20.0)
                if r_st < max(w_st, cer_floor):
                    continue
                if hero_won_flag is None:
                    if sc1 is not None and sc1[0] != sc1[1] and norm_focus in ("blue", "red"):
                        hero_won_flag = (sc1[1] > sc1[0]) if norm_focus == "blue" else (sc1[0] > sc1[1])
                    elif norm_focus in ("blue", "red") and cer_winner in ("blue", "red"):
                        hero_won_flag = (cer_winner == norm_focus)
                if hero_won_flag is False:
                    # Shift past opponent arm-raise straight to final mutual respectful bow
                    if r_st < w_en - 3.5:
                        r_st = max(w_st, round(w_en - 3.2, 2))
                        r_en = min(w_en, round(w_en - 0.8, 2))
                    cap_ko = "끝까지 빛난 투혼 · 무도의 예의"
                elif hero_won_flag is True and (
                    not cap_ko or any(bad in cap_ko for bad in ("총력전", "중단", "대기", "정리", "기다립", "준비", "잠시"))
                ):
                    cap_ko = f"예의로 마무리! {hero_label} 완승"
                elif cap_ko and any(bad in cap_ko for bad in ("총력전", "중단", "대기", "정리", "기다립", "준비", "잠시")):
                    cap_ko = "승리의 순간 · 무도의 예의"
            try:
                scored_pts = max(0, min(3, int(rv.get("hero_scored_points") or 0)))
            except (TypeError, ValueError):
                scored_pts = 0
            if sc0 is not None and sc1 is not None and not is_ceremony:
                if norm_focus == "blue" and sc1[1] > sc0[1]:
                    scored_pts = max(scored_pts, min(3, sc1[1] - sc0[1]))
                elif norm_focus == "red" and sc1[0] > sc0[0]:
                    scored_pts = max(scored_pts, min(3, sc1[0] - sc0[0]))
            eff_pts = max(int(base_c.get("points") or 0), sb_pts, scored_pts) if not is_ceremony else 0
            if not is_ceremony and sb_pts == 1:
                # Official scoreboard confirmed +1pt: never promote to +2pt from hallucinated caption text
                eff_pts = 1
                if cap_ko and ("+2점" in cap_ko or "2점" in cap_ko):
                    cap_ko = cap_ko.replace("+2점", "+1점").replace("2점", "1점")
            elif not is_ceremony and cap_ko:
                if "+2점" in cap_ko or "2점" in cap_ko:
                    eff_pts = max(eff_pts, 2)
                elif "+1점" in cap_ko or "1점" in cap_ko:
                    eff_pts = max(eff_pts, 1)
            if sb_pts > 0 and not is_ceremony:
                imp_sc = max(imp_sc, 10 if eff_pts >= 2 else 9)
                if not cap_ko or any(bad in cap_ko for bad in ("대치", "탐색", "공격을 시도", "대기", "중단", "기다립", "정리", "재개", "준비", "경기 장면", "불확실", "확인 불가", "확인불가", "넘어짐", "엉켜")):
                    cap_ko = f"{hero_label} +{min(2, eff_pts)}점 결정타!" if eff_pts >= 2 else f"{hero_label} 날카로운 득점!"
            eff_pts = min(2, eff_pts)
            if eff_pts >= 2 and not is_ceremony:
                imp_sc = max(imp_sc, 10)
            needs_rep_val = (bool(rv.get("is_climax_replay_worthy", False)) or eff_pts >= 2) and not is_ceremony
            item = {
                "media_path": video_path,
                "media_type": "video",
                "start_sec": round(r_st, 2),
                "end_sec": round(r_en, 2),
                "duration": round(max(1.8, r_en - r_st), 2),
                "score": round(imp_sc / 10.0, 4),
                "impact_score": imp_sc,
                "video_duration": total_dur,
                "speed_factor": 1.0 if is_ceremony else 1.10,
                "is_climax": False,
                "is_ceremony": is_ceremony,
                "action_tag": "victory_bow" if is_ceremony else str(base_c.get("action_tag") or "action"),
                "reason_ko": str(base_c.get("reason_ko") or ""),
                "caption_hint_ko": cap_ko,
                "caption_verified": bool(cap_ko),
                "scorer": attacker if attacker in ("blue", "red") else (norm_focus if norm_focus in ("blue", "red") else ""),
                "points": eff_pts,
                "impact_sec": round(r_imp, 2),
                "needs_replay": needs_rep_val,
                "hero_won": hero_won_flag,
                "sb_confirmed_hero_pts": sb_pts,
                "sb_prev_t": base_c.get("sb_prev_t"),
                "sb_jump_t": base_c.get("sb_jump_t"),
                "sb_score_before": str(base_c.get("sb_score_before") or ""),
                "sb_score_after": str(base_c.get("sb_score_after") or ""),
            }
            if is_ceremony:
                ceremony_kept.append(item)
            else:
                verified.append(item)

        verified.sort(key=lambda x: (-x["points"], -x["impact_score"], x["start_sec"]))
        dedup_act: List[Dict[str, Any]] = []
        for it in verified:
            cur_sb = int(it.get("sb_confirmed_hero_pts") or 0)
            near_idx = next(
                (
                    idx_k for idx_k, k in enumerate(dedup_act)
                    if abs(it["start_sec"] - k["start_sec"]) < (
                        3.5 if (cur_sb > 0 and int(k.get("sb_confirmed_hero_pts") or 0) > 0) else 2.0
                    )
                ),
                None,
            )
            if near_idx is not None:
                prev_k = dedup_act[near_idx]
                prev_sb = int(prev_k.get("sb_confirmed_hero_pts") or 0)
                # Merge consecutive +1/+1 scoring exchanges (including split clicks snapping to the same clash peak)
                distinct_sb_jump = (
                    it.get("sb_jump_t") != prev_k.get("sb_jump_t")
                    or (
                        bool(it.get("sb_score_after"))
                        and bool(prev_k.get("sb_score_after"))
                        and it.get("sb_score_after") != prev_k.get("sb_score_after")
                    )
                )
                if prev_sb > 0 and cur_sb > 0 and (distinct_sb_jump or abs(float(it["start_sec"]) - float(prev_k["start_sec"])) >= 1.2):
                    m_st = min(float(prev_k["start_sec"]), float(it["start_sec"]))
                    m_en = min(m_st + 4.6, max(float(prev_k["end_sec"]), float(it["end_sec"])))
                    prev_jt = float(prev_k.get("sb_jump_t") or 0.0)
                    it_jt = float(it.get("sb_jump_t") or 0.0)
                    if it_jt < prev_jt or (it_jt == prev_jt and float(it.get("sb_prev_t") or 0.0) < float(prev_k.get("sb_prev_t") or 0.0)):
                        earlier_j, later_j = it, prev_k
                    else:
                        earlier_j, later_j = prev_k, it
                    prev_k["start_sec"] = round(m_st, 2)
                    prev_k["end_sec"] = round(m_en, 2)
                    prev_k["duration"] = round(max(2.0, m_en - m_st), 2)
                    prev_k["points"] = min(2, int(prev_k.get("points") or 0) + int(it.get("points") or 0))
                    prev_k["sb_confirmed_hero_pts"] = min(2, prev_sb + cur_sb)
                    prev_k["impact_score"] = max(
                        int(prev_k.get("impact_score") or 9),
                        int(it.get("impact_score") or 9),
                        10 if prev_k["sb_confirmed_hero_pts"] >= 2 else 9,
                    )
                    prev_k["sb_prev_t"] = earlier_j.get("sb_prev_t")
                    prev_k["sb_score_before"] = str(earlier_j.get("sb_score_before") or "")
                    prev_k["sb_first_jump_t"] = earlier_j.get("sb_jump_t")
                    prev_k["sb_jump_t"] = later_j.get("sb_jump_t")
                    prev_k["sb_score_after"] = str(later_j.get("sb_score_after") or "")
                    prev_k["sb_split_jumps"] = True
                    prev_k["needs_replay"] = bool(prev_k.get("needs_replay")) or int(prev_k["sb_confirmed_hero_pts"]) >= 2
                continue
            dedup_act.append(it)
        dedup_act.sort(key=lambda x: x["start_sec"])

        if ceremony_kept:
            ceremony_kept.sort(key=lambda x: x["start_sec"], reverse=True)
            dedup_act = dedup_act[: max(1, max_keep - 1)] + [ceremony_kept[0]]
        else:
            dedup_act = dedup_act[:max_keep]

        # High-FPS zoomed impact microscope pass: exact physical hit timing, Hapkido rules, 1+1 split, warning removal
        if norm_focus in ("blue", "red") and use_ai and use_vision:
            act_only = [x for x in dedup_act if not x.get("is_ceremony")]
            cer_only = [x for x in dedup_act if x.get("is_ceremony")]
            if act_only:
                cer_guard_micro = (
                    (float(cer_only[0]["start_sec"]) - 0.5)
                    if cer_only
                    else (ceremony_end_bound - 0.5)
                )
                act_upgraded = _inspect_scoring_impacts_with_vision(
                    video_path=video_path,
                    action_cuts=act_only,
                    total_dur=total_dur,
                    focus_athlete=norm_focus,
                    athlete_name=clean_ath,
                    window_start=w_st,
                    window_end=w_en,
                    cer_guard=cer_guard_micro,
                    use_ai=use_ai,
                    use_vision=use_vision,
                )
                if act_upgraded:
                    dedup_act = act_upgraded + cer_only

        if final_sb_clip and dedup_act:
            dedup_act[-1]["final_scoreboard_clip"] = dict(final_sb_clip)

        replay_cands = [
            x for x in dedup_act
            if not x.get("is_ceremony") and (
                int(x.get("max_single_strike_pts") or 0) >= 2
                or str(x.get("primary_strike_type") or "") in ("head_kick", "throw_score")
                or x.get("needs_replay")
                or int(x.get("points") or 0) >= 2
            )
        ]
        if not replay_cands:
            replay_cands = [x for x in dedup_act if not x.get("is_ceremony")]
        if replay_cands:
            best_clx = max(
                replay_cands,
                key=lambda x: (
                    int(x.get("max_single_strike_pts") or 0) >= 2,
                    str(x.get("primary_strike_type") or "") in ("head_kick", "throw_score"),
                    int(x.get("points") or 0) >= 2,
                    bool(x.get("needs_replay")),
                    int(x["impact_score"]),
                    float(x["start_sec"]) >= total_dur * 0.28,
                    float(x["start_sec"]),
                ),
            )
            best_clx["is_climax"] = True

        print(
            f"[Step 2] [ReelEditor] 2차 정밀 검수 완료: 후보 {len(merged)}개 -> 검증 통과 {len(dedup_act)}개 "
            f"(상대 공격·대기·경고·오인식 컷 제거, 상태: 성공)"
        )
        return dedup_act if dedup_act else merged[:max_keep]
    except Exception as ex:
        print(f"[Step 2] [ReelEditor] 2차 정밀 검수 폴백(1차 스냅 유지): {ex}")
        return merged[:max_keep]


def _inspect_scoring_impacts_with_vision(
    video_path: str,
    action_cuts: Sequence[Dict[str, Any]],
    total_dur: float,
    focus_athlete: str,
    athlete_name: str = "",
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    cer_guard: Optional[float] = None,
    use_ai: bool = True,
    use_vision: bool = True,
    rejected_meta_out: Optional[Dict[int, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """High-FPS zoomed impact microscope: enforce official Hapkido scoring/warning rules & locate exact hit coords."""
    cuts_in = [dict(c) for c in (action_cuts or [])]
    norm_focus = str(focus_athlete or "").strip().lower()
    if not cuts_in or norm_focus not in ("blue", "red") or not os.path.isfile(video_path):
        return cuts_in
    api_key, openai_key = _resolve_api_keys()
    if not (use_ai and use_vision and (openai_key or api_key)):
        return cuts_in

    w_st = max(0.0, float(window_start or 0.0))
    w_en = total_dur if window_end is None else min(total_dur, float(window_end))
    eff_cer_guard = min(w_en - 0.3, float(cer_guard)) if cer_guard is not None else (w_en - 0.3)
    target_cuts = cuts_in[:10]
    extra_cuts = cuts_in[10:]
    any_strike_first = any(bool(c.get("strike_first")) for c in target_cuts)
    any_sb_confirmed = any(int(c.get("sb_confirmed_hero_pts") or 0) > 0 for c in target_cuts)

    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return cuts_in
        n_frames_per_cut, cols, sub_rows = 16, 4, 4
        tile_w, tile_h = (360, 270) if any_strike_first else (320, 240)
        cut_images_b64: List[str] = []
        scan_ranges: List[Tuple[float, float]] = []
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if fw < 120 or fh < 120:
                return cuts_in
            cw_z = max(120, int(round(fw * 0.58)))
            ch_z = max(90, int(round(fh * 0.62)))

            for r_i, cut in enumerate(target_cuts):
                sb_jump = cut.get("sb_jump_t")
                sb_prev = cut.get("sb_prev_t")
                is_sb_recall = bool(cut.get("sb_recall_candidate"))
                if bool(cut.get("sb_delayed_2pt_review")):
                    s_lo = max(w_st, float(cut.get("start_sec") or 0.0))
                    s_hi = min(eff_cer_guard, max(s_lo + 2.2, float(cut.get("end_sec") or (s_lo + 3.6))))
                    if s_hi - s_lo > 4.2:
                        s_lo = max(w_st, s_hi - 4.2)
                elif is_sb_recall and sb_jump is not None:
                    j_t = float(sb_jump)
                    p_t = float(sb_prev) if sb_prev is not None else (j_t - 3.3)
                    corr_pts_c = int(cut.get("sb_corroborated_pts") or 0)
                    if (j_t - p_t) >= 4.8 or j_t >= eff_cer_guard + 0.5:
                        # Wide scoreboard occlusion gap or post-buzzer zoom: trust the prev_t-anchored [start_sec, end_sec]
                        s_lo = max(w_st, float(cut.get("start_sec") or (p_t - 2.2)))
                        s_hi = min(eff_cer_guard, float(cut.get("end_sec") or (p_t + 2.2)))
                    else:
                        s_hi = min(eff_cer_guard, max(w_st + 1.8, j_t - (0.25 if corr_pts_c >= 2 else 0.65)))
                        s_lo = max(w_st, min(p_t - 1.90, s_hi - (3.2 if corr_pts_c >= 2 else 2.6)))
                    # Trim scan end before any known post-exchange opponent counter-throw on +1pt cuts (never clip official +2pt throw landing!)
                    opp_p_rec = cut.get("opp_attack_pairs")
                    if isinstance(opp_p_rec, list) and corr_pts_c < 2:
                        for op_it in opp_p_rec:
                            if isinstance(op_it, (list, tuple)) and len(op_it) >= 2:
                                try:
                                    o_imp_r, o_st_r = float(op_it[0]), float(op_it[1])
                                except (TypeError, ValueError):
                                    continue
                                if (p_t + 0.6) <= o_imp_r <= (j_t + 1.2):
                                    s_hi = min(s_hi, max(s_lo + 2.2, min(o_st_r, o_imp_r - 0.35) + 0.45))
                    if s_hi - s_lo > 4.6:
                        if (j_t - p_t) >= 4.8 or j_t >= eff_cer_guard + 0.5:
                            s_hi = min(eff_cer_guard, s_lo + 4.6)
                        else:
                            s_lo = max(w_st, s_hi - 4.6)
                    if s_hi < s_lo + 1.8:
                        s_lo = max(w_st, min(s_lo, float(cut.get("start_sec") or 0.0)))
                        s_hi = min(eff_cer_guard, max(s_lo + 2.0, float(cut.get("end_sec") or (s_lo + 2.4))))
                elif bool(cut.get("strike_first")) and cut.get("impact_sec") is not None:
                    imp_c = float(cut["impact_sec"])
                    is_throw_like_cand = str(cut.get("action_tag") or "").lower() in ("throw_score", "crouch_spin_kick")
                    is_2pt_cand = (
                        is_throw_like_cand
                        or int(cut.get("sb_corroborated_pts") or 0) >= 2
                        or bool(cut.get("sb_delayed_2pt_review"))
                    )
                    s_lo = max(w_st, imp_c - 1.25)
                    s_hi = min(eff_cer_guard, imp_c + (2.25 if is_throw_like_cand else (1.85 if is_2pt_cand else 1.35)))
                    if s_hi < s_lo + 1.6:
                        s_lo = max(w_st, min(s_lo, float(cut.get("start_sec") or 0.0)))
                        s_hi = min(eff_cer_guard, max(s_lo + 1.8, float(cut.get("end_sec") or (s_lo + 2.2))))
                elif sb_jump is not None:
                    j_t = float(sb_jump)
                    p_t = float(sb_prev) if sb_prev is not None else (j_t - 3.2)
                    if cut.get("sb_split_jumps") and cut.get("sb_first_jump_t") is not None:
                        fj_t = float(cut["sb_first_jump_t"])
                        s_hi = min(eff_cer_guard, fj_t - 0.15)
                        s_lo = max(w_st, min(p_t - 0.8, s_hi - 2.65))
                        if s_hi - s_lo > 3.1:
                            s_lo = max(w_st, s_hi - 3.1)
                    else:
                        s_hi = min(eff_cer_guard, j_t - 0.50)
                        s_lo = max(w_st, min(p_t - 2.6, s_hi - 3.6))
                        if s_hi - s_lo > 3.9:
                            s_lo = max(w_st, s_hi - 3.9)
                    if s_hi < s_lo + 2.0:
                        s_lo = max(w_st, min(s_lo, float(cut.get("start_sec") or 0.0)))
                        s_hi = min(eff_cer_guard, max(s_lo + 2.2, float(cut.get("end_sec") or (s_lo + 2.4))))
                else:
                    s_lo = max(w_st, float(cut.get("start_sec") or 0.0))
                    s_hi = min(eff_cer_guard, max(s_lo + 2.0, float(cut.get("end_sec") or (s_lo + 2.6))))
                scan_ranges.append((round(s_lo, 2), round(s_hi, 2)))
                force_20_grid = bool(cut.get("strike_first")) and (
                    int(cut.get("sb_corroborated_pts") or 0) >= 2 or bool(cut.get("sb_delayed_2pt_review"))
                )
                cur_cols = 5 if (force_20_grid or (s_hi - s_lo) > 3.1) else cols
                cur_rows = sub_rows
                cur_n_frames = cur_cols * cur_rows
                cur_tw, cur_th = (320, 240) if cur_cols == 5 else (tile_w, tile_h)
                step_t = (s_hi - s_lo) / float(max(1, cur_n_frames - 1))

                micro_trk = compute_dynamic_athlete_track(
                    video_path,
                    start_sec=s_lo,
                    duration=max(0.5, s_hi - s_lo),
                    focus_athlete=norm_focus,
                )
                micro_pts = list(micro_trk.get("track_points") or [])
                canvas = np.zeros((cur_rows * cur_th, cur_cols * cur_tw, 3), dtype=np.uint8)
                last_cx, last_cy = float(micro_trk.get("focus_x") or 0.50), float(micro_trk.get("focus_y") or 0.54)
                has_init_center = bool(micro_pts)
                for f_i in range(cur_n_frames):
                    t_s = max(0.0, min(max(0.0, total_dur - 0.08), s_lo + f_i * step_t))
                    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(t_s * fps))))
                    ok, fr = cap.read()
                    if not ok or fr is None:
                        continue
                    if micro_pts:
                        t_rel_m = max(0.0, t_s - s_lo)
                        if len(micro_pts) == 1:
                            last_cx, last_cy = float(micro_pts[0][1]), float(micro_pts[0][2])
                        else:
                            from modules.sns.shorts_maker import _eval_piecewise_linear

                            last_cx = _eval_piecewise_linear([(float(p[0]), float(p[1])) for p in micro_pts], t_rel_m, last_cx)
                            last_cy = _eval_piecewise_linear([(float(p[0]), float(p[2])) for p in micro_pts], t_rel_m, last_cy)
                        # Safety re-center if fast fighters move near/outside the tracked microscope window
                        if f_i % 2 == 0:
                            det_m = _detect_athletes_in_frame_detailed(fr)
                            rd_m, bd_m = det_m.get("red"), det_m.get("blue")
                            if rd_m and bd_m and abs(rd_m["cx"] - bd_m["cx"]) <= 0.42:
                                mid_mx = 0.5 * (rd_m["cx"] + bd_m["cx"])
                                mid_my = 0.5 * (rd_m["body_y"] + bd_m["body_y"])
                                if abs(mid_mx - last_cx) > 0.16:
                                    last_cx = 0.70 * mid_mx + 0.30 * last_cx
                                    last_cy = 0.60 * mid_my + 0.40 * last_cy
                            else:
                                hero_m = rd_m if norm_focus == "red" else bd_m
                                if hero_m and abs(float(hero_m["cx"]) - last_cx) > 0.22:
                                    last_cx = 0.75 * float(hero_m["cx"]) + 0.25 * last_cx
                                    last_cy = 0.60 * float(hero_m["body_y"]) + 0.40 * last_cy
                    else:
                        det = _detect_athletes_in_frame_detailed(fr)
                        rd, bd = det.get("red"), det.get("blue")
                        if rd and bd and abs(rd["cx"] - bd["cx"]) <= 0.38:
                            cand_cx = (rd["cx"] + bd["cx"]) * 0.5
                            cand_cy = (rd["body_y"] + bd["body_y"]) * 0.5
                            if has_init_center:
                                last_cx = 0.55 * cand_cx + 0.45 * last_cx
                                last_cy = 0.55 * cand_cy + 0.45 * last_cy
                            else:
                                last_cx, last_cy = cand_cx, cand_cy
                                has_init_center = True
                        elif rd or bd:
                            one = rd if rd else bd
                            cand_cx, cand_cy = float(one["cx"]), float(one["body_y"])
                            if (not has_init_center) or abs(cand_cx - last_cx) <= 0.16:
                                if has_init_center:
                                    last_cx = 0.50 * cand_cx + 0.50 * last_cx
                                    last_cy = 0.50 * cand_cy + 0.50 * last_cy
                                else:
                                    last_cx, last_cy = cand_cx, cand_cy
                                    has_init_center = True
                    x0 = max(0, min(fw - cw_z, int(round(last_cx * fw - cw_z * 0.5))))
                    y0 = max(0, min(fh - ch_z, int(round(last_cy * fh - ch_z * 0.54))))
                    crop = fr[y0 : y0 + ch_z, x0 : x0 + cw_z]
                    tile = cv2.resize(crop, (cur_tw, cur_th), interpolation=cv2.INTER_LINEAR)
                    # Timestamp & cut badge
                    sr_i, c_i = divmod(f_i, cur_cols)
                    cv2.rectangle(tile, (0, 0), (118 if f_i == 0 else 86, 28), (220, 38, 38) if f_i == 0 else (0, 0, 0), -1)
                    lbl = f"C{r_i + 1} {t_s:05.2f}s" if f_i == 0 else f"{t_s:05.2f}s"
                    cv2.putText(tile, lbl, (5, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.54, (255, 255, 255) if f_i == 0 else (0, 255, 255), 1, cv2.LINE_AA)
                    cv2.rectangle(tile, (0, 0), (cur_tw - 1, cur_th - 1), (60, 75, 95), 1)
                    canvas[sr_i * cur_th : (sr_i + 1) * cur_th, c_i * cur_tw : (c_i + 1) * cur_tw] = tile
                ok_enc, jpg_buf = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, 90])
                if not ok_enc:
                    return cuts_in
                cut_images_b64.append(base64.b64encode(jpg_buf.tobytes()).decode("ascii"))
        finally:
            cap.release()

        if not cut_images_b64:
            return cuts_in

        clean_ath = str(athlete_name or "").strip()
        hero_kor = (
            f"홍 {clean_ath}" if (norm_focus == "red" and clean_ath) else (
                f"청 {clean_ath}" if (norm_focus == "blue" and clean_ath) else ("홍선수" if norm_focus == "red" else "청선수")
            )
        )
        hero_desc = "RED (빨간 호구·헤드기어)" if norm_focus == "red" else "BLUE (파란 호구·헤드기어)"
        from concurrent.futures import ThreadPoolExecutor
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        jump_share_counts: Dict[int, int] = {}
        for _c_sh in target_cuts:
            _ji_sh = _c_sh.get("sb_jump_idx")
            if _ji_sh is not None:
                jump_share_counts[int(_ji_sh)] = jump_share_counts.get(int(_ji_sh), 0) + 1

        def _build_micro_prompt(batch_indices: Sequence[int]) -> str:
            cut_meta_lines = []
            for local_i, global_i in enumerate(batch_indices):
                cut = target_cuts[global_i]
                sb_pts_i = int(cut.get("sb_confirmed_hero_pts") or 0)
                raw_d_i = max(
                    int(cut.get("sb_raw_delta") or 0),
                    int(cut.get("sb_corroborated_pts") or 0),
                    sb_pts_i,
                    _parse_score_delta(str(cut.get("sb_score_before") or ""), str(cut.get("sb_score_after") or ""), norm_focus),
                )
                init_tag_i = str(cut.get("action_tag") or "action")
                opp_d_i = _parse_score_delta(
                    str(cut.get("sb_score_before") or ""),
                    str(cut.get("sb_score_after") or ""),
                    "blue" if norm_focus == "red" else "red",
                )
                is_excl_2pt_i = (raw_d_i == 2) and (opp_d_i == 0) and (
                    bool(cut.get("sb_delayed_2pt_review")) or bool(cut.get("sb_recall_candidate"))
                )
                burst_note_i = (
                    " MULTI-POINT BURST (+3pt/+4pt): at least ONE strike MUST be +2pt (e.g., downward axe kick 들어찍기 + body kick = 2+1=3) — inspect EVERY raised-leg apex frame carefully!"
                    if raw_d_i >= 3
                    else (
                        f" BOTH-SIDES MULTI-KICK EXCHANGE ({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')}): BOTH athletes scored inside this 2s scan window — almost certainly separate +1pt body kicks (1+1), NOT a single +2pt technique! Classify strictly by VISIBLE KICK HEIGHT: if HERO's kicking foot stays at waist/chest hogu level, you MUST classify as body_kick (+1pt, hit_zone='body'), NEVER head_kick!"
                        if (raw_d_i == 2 and opp_d_i > 0)
                        else (
                            f" DELAYED JUDGES-CONFERENCE +2pt AWARD ({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')}): Play stopped for a referee/judges review right after this exchange and HERO was awarded +2pt! Multi-kick flurries often start with 1-2 body kicks (몸통) and FINISH with a high head kick (상단 차기) or throw right before the referee steps in. Inspect EVERY kick in the 20-frame grid — especially the FINAL kick right before the referee stops play — report impact_sec on THAT exact +2pt strike (NEVER lazily pick an earlier body kick!), and keep clip_start_sec..clip_end_sec wide enough to show the combo build-up through the decisive +2pt impact!"
                            if bool(cut.get("sb_delayed_2pt_review"))
                            else (
                                f" OFFICIAL SINGLE +2pt JUMP ({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')}): In Hapkido, a single +2pt jump comes ONLY from head_kick (상단 차기), throw_score (넘기기), or crouch_spin_kick (앉아 뒤돌려차기) — NEVER a single body_kick! Check EVERY frame closely for HERO's foot reaching opponent's headgear/face (even for 1 frame, even if a white-shirt/green-jacket judge partially obscures the lower legs — also check opponent head snap-back or background arena screen!), a throw, or a crouch spin kick!"
                                if is_excl_2pt_i
                                else ""
                            )
                        )
                    )
                )
                if sb_pts_i > 0:
                    sb_note = f"scoreboard_delta=+{max(sb_pts_i, raw_d_i)} ({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')}){burst_note_i}"
                elif cut.get("sb_corroborated_pts") and not cut.get("sb_recall_candidate"):
                    if raw_d_i == 2 and opp_d_i > 0:
                        sb_note = (
                            f"[TIER-1 DUAL-CORROBORATED] initial_tag={init_tag_i}, scoreboard rose during a rapid both-sides exchange "
                            f"({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')}) — judge +1pt body_kick vs +2pt strictly by visible kick height!{burst_note_i}"
                        )
                    else:
                        sb_note = (
                            f"[TIER-1 DUAL-CORROBORATED] initial_tag={init_tag_i}, scoreboard ALSO rose +{raw_d_i} "
                            f"({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')})! HERO very likely scored here — locate exact peak frame & trim before any opponent counter!{burst_note_i}"
                        )
                elif cut.get("sb_corroborated_pts") and cut.get("sb_recall_candidate"):
                    sb_note = (
                        f"[TIER-2 SCOREBOARD-RECALLED] scoreboard rose +{raw_d_i} "
                        f"({cut.get('sb_score_before','')}->{cut.get('sb_score_after','')}) right after this window — locate HERO's fast kick/throw (reject ONLY if completely idle/paused, 100% hidden behind refs, or foul)!{burst_note_i}"
                    )
                elif cut.get("needs_strict_throw_check"):
                    sb_note = f"[TIER-3 UNCORROBORATED — STRICT THROW CHECK] initial_tag={init_tag_i}, verify athlete colors carefully — opponent may have scored!"
                else:
                    sb_note = f"[TIER-3 UNCORROBORATED — STRICT] initial_tag={init_tag_i}, scoreboard did NOT change — keep ONLY if unmistakable clean legal contact!"
                cut_meta_lines.append(f"  - C{global_i + 1} (Image {local_i + 1}, red badge C{global_i + 1}): scan=[{scan_ranges[global_i][0]:.2f}s..{scan_ranges[global_i][1]:.2f}s], {sb_note}")

            sb_critical_line = (
                "CRITICAL: When scoreboard_delta >= +1 is given, HERO DEFINITELY SCORED in that image — NEVER return is_valid_hero_action=false, NEVER return empty strikes=[], and NEVER write '확인 불가'! Always identify the best scoring frame and technique.\n\n"
                if any_sb_confirmed
                else (
                    "[3-TIER STRIKE-FIRST VERIFICATION RULES — REAL SCORING FOCUS]\n"
                    "- STEP 1 (MANDATORY ATTACKER-COLOR CHECK): Trace EVERY extended kicking leg UP to its TORSO HOGU & HEADGEAR color! Confirm which athlete is HERO vs OPPONENT!\n"
                    "- STEP 2 (SEPARATE 'KEEP' vs 'TECHNIQUE CLASSIFICATION'):\n"
                    "  * TIER-1 (DUAL-CORROBORATED) & TIER-2 (SCOREBOARD-RECALLED) CUTS — STRONG KEEP RULE:\n"
                    "    - Official scoreboard ROSE for HERO right after this window! Fast kicks peak for ONLY 1-2 frames (0.15-0.25s) and a green-jacket referee walking in front VERY OFTEN partially overlaps the fighters' legs/torso.\n"
                    "    - NEVER reject a Tier-1/Tier-2 cut just because a green referee partially overlaps the fighters or exact foot-to-target pixels are blurry! Whenever ANY live exchange with HERO kicking/attacking/countering is visible, you MUST KEEP it (is_valid_hero_action=true) and pick the best HERO strike frame!\n"
                    "    - OFFICIAL +2pt HIGHLIGHT MANDATE: When scoreboard jumped +2pt ONLY for HERO (single-side +2pt or delayed judges-conference award — NOT a both-sides 1:1->3:2 exchange), this is a DECISIVE 2-POINT HIGHLIGHT (head kick, throw/takedown, or crouch spin kick). NEVER reject it due to tangle/clinch fall, far-edge framing, partial referee overlap, or fast motion blur! Reject ONLY if EVERY frame is completely idle/paused with ZERO exchange OR clear warning foul!\n"
                    "    - Reject a Tier-1/Tier-2 cut ONLY if: (1) ALL frames are idle/paused/walking with ZERO exchange (pause-time score adjustment), (2) BOTH fighters are 100% hidden behind people in EVERY frame so zero exchange is visible, (3) OPPONENT is unmistakably the ONLY fighter attacking in the entire window, OR (4) clear warning foul.\n"
                    "    - Check [impact_sec+0.3..1.5s]: for KICKS, if opponent grabs/clinches/throws HERO AFTER HERO's strike at t2, set has_post_opponent_counter=true and clip_end_sec <= t2 - 0.25s! (Do NOT set has_post_opponent_counter=true during HERO's OWN throw_score landing!)\n"
                    "  * COUNTER-KICK & 1+1 BODY KICK RULE (CRITICAL FOR ACCURATE +1pt vs +2pt):\n"
                    "    - A +2 scoreboard jump over a 3-4s window (e.g. 0:0->0:2) can be EITHER one +2pt technique OR TWO separate +1pt body kicks (check the in-frame scoreboard if visible — e.g. 0:0->0:1 means +1pt!).\n"
                    "    - If OPPONENT throws a flashy high kick (and misses!) at t1 and HERO counters with a BODY kick to opponent's chest at t2: (a) KEEP the cut, (b) classify HERO's strike as body_kick (+1pt, hit_zone='body') — NEVER mistake OPPONENT's missed high kick for HERO's +2pt head_kick or score_2pt!, (c) set has_pre_opponent_attack=true, and (d) NEVER start clip_start_sec right ON opponent's missed high kick t1 — EITHER include HERO's earlier unobstructed body_kick before t1 if visible in the sheet, OR start clip_start_sec AFTER opponent's missed kick finishes (t1 + 0.25s, right as HERO steps in to counter)!\n"
                    "  * TIER-3 (UNCORROBORATED — scoreboard did NOT change) CUTS — ULTRA-STRICT:\n"
                    "    - KEEP (is_valid_hero_action=true, clean_contact_confirmed=true) ONLY when HERO visibly lands an UNMISTAKABLE clean scoring hit on opponent's chest hogu (+1) or headgear (+2) or opponent clearly falls/touches floor on crouch_spin_kick (+2)!\n"
                    "    - STRICTLY REJECT any Tier-3 cut where: (a) opponent is the primary attacker pushing HERO back, (b) kick is blocked/clinch without clean hit, (c) crouch_spin_kick without opponent falling/touching hand to floor, (d) warning foul, or (e) referee occlusion.\n"
                    "- FLYING / SPINNING KICK LANDING: If HERO lands a clean high spinning/jumping kick to opponent's headgear/body and then drops onto HERO's own hands/knees on landing while opponent stays standing, that is STILL HERO's VALID head_kick (+2pt) — classify as head_kick (NOT vague score_2pt) and never mistake HERO's landing for being thrown!\n\n"
                )
            )
            img_map_str = ", ".join(f"Image {li + 1} = C{gi + 1}" for li, gi in enumerate(batch_indices))
            first_cut_num = batch_indices[0] + 1
            return (
                f"You are an official Korean Hapkido (합기도) sparring referee & highlight editor inspecting {len(batch_indices)} separate high-res images ({img_map_str}).\n"
                f"HERO athlete is {hero_desc} ('{hero_kor}').\n"
                "Each image is a crisp 4x4 or 5x4 grid (16-20 frames, ~0.16-0.25s step, zoomed on the fighters) with exact yellow timestamps (seconds) and a red cut badge C# at top-left.\n"
                "Scoreboard updates are DELAYED 0.8-3.0 seconds AFTER physical contact — ALWAYS report the EXACT FIRST-CONTACT / INITIATION timestamp when HERO's foot strikes or initiates the throw/sweep!\n\n"
                "[OFFICIAL HAPKIDO SPARRING 6 SCORING & WARNING RULES]\n"
                "1. body_kick (+1 pt, hit_zone='body'): Standing kick landing cleanly on opponent's chest protector (호구) WITHOUT grabbing.\n"
                "2. head_kick (+2 pt, hit_zone='head'): STRICT HEIGHT CHECK: HERO's kicking foot MUST visibly rise ABOVE opponent's chest protector (호구) and shoulders to reach headgear/face height; any horizontal kick at waist/chest hogu level is ALWAYS body_kick (+1pt), NEVER head_kick (+2pt)! STANDING high kick where HERO stands on one leg and HERO's kicking foot reaches/hits/grazes opponent's headgear/face (헤드기어/얼굴 스침 포함), INCLUDING downward axe kicks / crescent kicks (들어찍기 / 내려찍기) where the kicking leg swings HIGH up to or above opponent's headgear/face for 1-2 frames (0.15-0.25s) and chops downward onto opponent's head/shoulder! Inspect the HIGHEST raised-foot apex frame carefully — NEVER downgrade a downward axe kick to body_kick just because the leg drops to chest height on the next frame! If a foreground corner judge partially overlaps the lower body while HERO's raised foot reaches headgear height (or opponent's head snaps back) during an official +2pt jump, it is STILL head_kick (+2pt) — do NOT downgrade to body_kick (+1pt)! Always write '상단 들어찍기!', '들어찍기 적중!', '상단 차기!', or '상단 차기 적중!' in caption_ko (NEVER write '상단 헤드기어'). NEVER classify a grapple/throw or low ground sweep as head_kick!\n"
                "3. throw_score (+2 pt, hit_zone='throw'): Standing leg-catch throw (방족술 넘기기) or clinch throw (넘기기/메치기) sending opponent down onto the mat (even if HERO follows/lands on top). Report impact_sec at the throw/lift initiation moment (just BEFORE opponent hits the mat), AND THROW COMPLETION RULE: MUST keep clip_end_sec open until AFTER the opponent visibly lands/hits the mat (typically impact_sec + 1.5s..2.2s — NEVER cut mid-throw before the opponent hits the mat!).\n"
                "4. crouch_spin_kick (+2 pt, hit_zone='throw'): Crouching/low spinning kick/sweep (앉아 뒤돌려차기) — STRICTLY ONLY +2pt IF opponent falls down OR loses balance and touches a hand to the floor (상대가 넘어지거나 바닥에 손을 짚었을 때)! If opponent stays upright without touching the floor, it is NO SCORE (reject!). Always name a valid one '앉아 뒤돌려차기!' in caption_ko (NEVER '걸기', '낮은 자세', or '상단 헤드기어')!\n"
                "5. score_2pt (+2 pt, hit_zone='body'): Neutral +2 pt score for a Tier-1/Tier-2 +2 scoreboard jump when a foreground referee partially overlaps HERO's exact foot height during HERO's attack (NEVER use score_2pt when HERO visibly only threw a body_kick or countered opponent's missed high kick with a body kick — use body_kick +1pt for those; and whenever HERO's high kick reaches head height, use head_kick!).\n"
                "6. MULTI-HIT 1+1 SPLIT RULE: Scorekeepers can enter either (a) two separate +1pt body kicks over 2-4s (0:0->0:1->0:2) OR (b) one +2pt head kick as two rapid +1 clicks. ALWAYS judge by the ACTUAL VISIBLE KICK HEIGHT: if HERO's kicks stay at chest/torso height (호구), classify each visible strike as body_kick (+1pt, hit_zone='body')! ONLY classify as head_kick (+2pt, hit_zone='head') when HERO's own kicking leg visibly reaches opponent's headgear/face height! EXCEPTION: (i) when a scoreboard burst jumped +3pt or +4pt in 2 strikes (e.g. 6:4->9:4), it CANNOT be 1+1 — at least ONE strike MUST be +2pt (2+1=3 or 2+2=4); (ii) when the scoreboard jumped +2pt in ONE exclusive jump (or after a referee conference like 3:2->5:2) with only ONE visible HERO strike in the window, it is a +2pt technique (head_kick, throw_score, or crouch_spin_kick), NOT a +1pt body_kick!\n"
                "7. WARNING FOULS (is_warning_foul=true, points=0, REJECT): foul_low_kick (kicking below the hip/buttocks/thigh/knee/shin, EXCEPT legal crouch_spin_kick), foul_grab_kick (holding/grabbing opponent while kicking).\n"
                "8. no_score (points=0, REJECT): Blocked/guard kick, short/whiffed kick, clinch waiting, or opponent's attack.\n\n"
                f"{sb_critical_line}"
                "Cut metadata:\n" + "\n".join(cut_meta_lines) + "\n\n"
                f"Return ONLY valid JSON (use the EXACT integer cut number from each red badge C#, e.g. \"cut\": {first_cut_num}):\n"
                f"{{\"cuts\": [{{\"cut\": {first_cut_num}, \"is_valid_hero_action\": true, \"clean_contact_confirmed\": true, \"is_warning_foul\": false, \"foul_reason\": \"\", "
                "\"has_pre_opponent_attack\": false, \"has_post_opponent_counter\": false, \"reject_reason\": \"\", "
                "\"strikes\": [{\"impact_sec\": 60.80, \"strike_type\": \"throw_score\", \"points\": 2, \"hit_zone\": \"throw\"}], "
                "\"clip_start_sec\": 59.95, \"clip_end_sec\": 62.20, \"caption_ko\": \"...\"}]}\n"
                f"caption_ko: 0..14 Korean chars matching ONLY what is VISIBLY happening (use '{hero_kor}' naturally; e.g. '방족술 넘기기!', '완벽한 넘기기!', '앉아 뒤돌려차기!', '상단 차기 적중!', '번개 상단 차기!', '날카로운 몸통 발차기!', '받아차기 몸통 득점!', '결정적 +2점!'). NEVER call a body kick '+2점' or '상단'! NEVER call a throw or low sweep '상단' or '헤드기어'! NEVER write '확인 불가', '낮은 자세', '되돌리기', '되감기', or '슬로우'."
            )

        def _call_micro_batch(batch_indices: Sequence[int]) -> Dict[int, Dict[str, Any]]:
            b_prompt = _build_micro_prompt(batch_indices)
            b_imgs = [cut_images_b64[gi] for gi in batch_indices]

            def _parse_micro_cuts(raw_txt: str, label: str) -> Optional[List[Any]]:
                if not raw_txt:
                    return None
                try:
                    parsed_b = json.loads(_strip_json_fences(raw_txt))
                except Exception as parse_err:
                    print(f"[Step 2] [ReelEditor] 임팩트 현미경({label}) JSON 파싱 실패: {parse_err}")
                    return None
                raw_cuts_b = parsed_b.get("cuts") if isinstance(parsed_b, dict) else None
                if not isinstance(raw_cuts_b, list):
                    print(f"[Step 2] [ReelEditor] 임팩트 현미경({label}) cuts 배열 누락")
                    return None
                return raw_cuts_b

            def _micro_gem() -> Tuple[Optional[List[Any]], str]:
                m_id = Config.get_gemini_model_for_tier("high")
                gem_parts: List[Dict[str, Any]] = [
                    {"inline_data": {"mime_type": "image/jpeg", "data": img_b64}}
                    for img_b64 in b_imgs
                ]
                gem_parts.append({"text": b_prompt})
                raw_g = Config.call_gemini_rest(
                    api_key=api_key,
                    model=m_id,
                    user_parts=gem_parts,
                    temperature=0.0,
                    max_output_tokens=4096,
                    thinking_level="low",
                    response_mime_type="application/json",
                    timeout=150,
                )
                return _parse_micro_cuts(raw_g, m_id), m_id

            def _micro_oai() -> Tuple[Optional[List[Any]], str]:
                m_id = Config.get_openai_model("high")
                user_content: List[Dict[str, Any]] = [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}", "detail": "high"}}
                    for img_b64 in b_imgs
                ]
                user_content.append({"type": "text", "text": b_prompt})
                raw_o = Config.call_openai_chat_rest(
                    api_key=openai_key,
                    model=m_id,
                    messages=[
                        {"role": "system", "content": "Return ONLY valid JSON with key 'cuts'."},
                        {"role": "user", "content": user_content},
                    ],
                    max_tokens=2000 if any_strike_first else 1600,
                    temperature=0.0,
                    reasoning_effort="medium" if any_strike_first else "low",
                    response_format={"type": "json_object"},
                    prompt_cache_key="lion_reel_impact_micro",
                    timeout=120,
                )
                return _parse_micro_cuts(raw_o, m_id), m_id

            raw_cuts_b: Optional[List[Any]] = None
            used_micro_model = ""
            if Config.prefer_gemini():
                if api_key:
                    try:
                        raw_cuts_b, used_micro_model = _micro_gem()
                    except Exception as gem_err:
                        print(f"[Step 2] [ReelEditor] 임팩트 현미경 Gemini 실패(OpenAI 폴백 확인): {gem_err}")
                if raw_cuts_b is None and openai_key:
                    try:
                        raw_cuts_b, used_micro_model = _micro_oai()
                    except Exception as oai_err:
                        print(f"[Step 2] [ReelEditor] 임팩트 현미경 OpenAI 실패: {oai_err}")
            else:
                if openai_key:
                    try:
                        raw_cuts_b, used_micro_model = _micro_oai()
                    except Exception as oai_err:
                        print(f"[Step 2] [ReelEditor] 임팩트 현미경 OpenAI 실패(Gemini 폴백): {oai_err}")
                if raw_cuts_b is None and api_key:
                    try:
                        raw_cuts_b, used_micro_model = _micro_gem()
                    except Exception as gem_err:
                        print(f"[Step 2] [ReelEditor] 임팩트 현미경 Gemini 실패: {gem_err}")
            if raw_cuts_b is None:
                return {}
            print(f"[Step 2] [ReelEditor] 임팩트 현미경 배치 응답 모델: {used_micro_model} ({len(batch_indices)}컷)")
            out_b: Dict[int, Dict[str, Any]] = {}
            batch_set = set(batch_indices)
            for rc in raw_cuts_b:
                if not isinstance(rc, dict):
                    continue
                try:
                    c_zero = int(rc.get("cut") or 0) - 1
                except (TypeError, ValueError):
                    continue
                if c_zero in batch_set:
                    out_b[c_zero] = rc
            if not out_b:
                for rc in raw_cuts_b:
                    if not isinstance(rc, dict):
                        continue
                    try:
                        li = int(rc.get("cut") or 0) - 1
                    except (TypeError, ValueError):
                        continue
                    if 0 <= li < len(batch_indices):
                        out_b[batch_indices[li]] = rc
            return out_b

        by_idx: Dict[int, Dict[str, Any]] = {}
        all_indices = list(range(len(target_cuts)))
        batch_sz = 3 if any_strike_first else 5
        if len(all_indices) <= batch_sz:
            by_idx.update(_call_micro_batch(all_indices))
        else:
            batches = [all_indices[i : i + batch_sz] for i in range(0, len(all_indices), batch_sz)]
            with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
                for res_b in pool.map(_call_micro_batch, batches):
                    by_idx.update(res_b)
        def _filter_unverified_strike_first(raw_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            if not any_strike_first:
                return raw_list
            return [
                c for c in raw_list
                if not c.get("sb_recall_candidate")
                and not c.get("needs_strict_throw_check")
                and str(c.get("action_tag") or "").lower() != "throw_score"
            ]

        if not by_idx:
            return _filter_unverified_strike_first(cuts_in)

        upgraded: List[Dict[str, Any]] = []
        for idx_c, base_cut in enumerate(target_cuts):
            rc = by_idx.get(idx_c)
            if not rc:
                if bool(base_cut.get("strike_first")) and (
                    base_cut.get("sb_recall_candidate")
                    or base_cut.get("needs_strict_throw_check")
                    or str(base_cut.get("action_tag") or "").lower() == "throw_score"
                ):
                    print(f"[Step 2] [ReelEditor] C{idx_c + 1} 현미경 응답 누락 -> 미검증 후보 제외 (상태: 제외)")
                    continue
                upgraded.append(base_cut)
                continue
            sb_pts = int(base_cut.get("sb_confirmed_hero_pts") or 0)
            is_foul = bool(rc.get("is_warning_foul", False))
            if is_foul and sb_pts <= 0:
                if rejected_meta_out is not None:
                    rejected_meta_out[idx_c] = {
                        "is_foul": True,
                        "is_dead_air_or_opp": False,
                        "is_sb_recall": bool(base_cut.get("sb_recall_candidate")),
                        "reason": str(rc.get("foul_reason") or "foul"),
                    }
                print(f"[Step 2] [ReelEditor] C{idx_c + 1} 경고/반칙 제외: {rc.get('foul_reason') or 'foul'}")
                continue
            is_valid_hero = bool(rc.get("is_valid_hero_action", True))
            clean_contact_ok = bool(rc.get("clean_contact_confirmed", True))
            corr_pts_cur = int(base_cut.get("sb_corroborated_pts") or 0)
            is_corroborated = corr_pts_cur > 0
            rej_rsn = str(rc.get("reject_reason") or "").strip()
            rej_low = rej_rsn.lower()
            _strict_idle_or_opp_kw = (
                "idle", "pause", "paused", "waiting", "standing still", "no exchange", "no contact",
                "no action", "walking", "break", "bowing", "opponent only", "opponent is the only",
                "opponent attack", "opponent's attack", "opponent scored", "opponent kick",
                "not visible", "no attack", "no throw", "no kick", "no strike", "no scoring",
                "already over", "already ended", "getting up", "kneeling", "standing", "referee",
                "after the action",
                "대기", "휴식", "정지", "중단", "접촉 없", "교전 없", "공방 없", "상대만", "상대 공격", "상대 득점",
                "보이지 않", "확인되지 않", "확인 불가", "공격 없", "동작이 없", "무릎", "일어나",
                "심판", "끝난", "종료", "이미 끝", "지나",
            )
            is_strict_idle_or_opp = any(kw in rej_low for kw in _strict_idle_or_opp_kw)
            _active_clash_occlusion_kw = (
                "tangle", "clinch", "fall", "occlud", "obstruct", "blur", "overlap", "edge",
                "가림", "가려", "엉킴", "엉켜", "겹침", "흐림", "가장자리",
            )
            sb_recall_occlusion_ok = (
                (not bool(base_cut.get("sb_recall_candidate")))
                or any(kw in rej_low for kw in _active_clash_occlusion_kw)
            )
            rescue_official_2pt = (
                bool(base_cut.get("strike_first"))
                and corr_pts_cur >= 2
                and sb_pts <= 0
                and (not is_foul)
                and (not is_strict_idle_or_opp)
                and sb_recall_occlusion_ok
            )
            if (not is_valid_hero or (bool(base_cut.get("strike_first")) and not is_corroborated and not clean_contact_ok)) and sb_pts <= 0:
                if rescue_official_2pt:
                    print(
                        f"[Step 2] [ReelEditor] C{idx_c + 1} 공식 +2점 득점 하이라이트 보존 "
                        f"({base_cut.get('sb_score_before','')}->{base_cut.get('sb_score_after','')}, 사유={rej_rsn or '부분가림/엉킴'})"
                    )
                else:
                    if rejected_meta_out is not None:
                        rejected_meta_out[idx_c] = {
                            "is_foul": False,
                            "is_dead_air_or_opp": bool(is_strict_idle_or_opp or (not is_valid_hero)),
                            "is_sb_recall": bool(base_cut.get("sb_recall_candidate")),
                            "reason": rej_rsn,
                        }
                    rej_sfx = f": {rej_rsn}" if rej_rsn else ""
                    print(f"[Step 2] [ReelEditor] C{idx_c + 1} 비유효/상대공격/가림 제외{rej_sfx} (상태: 제외)")
                    continue
            s_lo, s_hi = scan_ranges[idx_c]
            clean_strikes: List[Dict[str, Any]] = []
            for st in (rc.get("strikes") or []):
                if not isinstance(st, dict):
                    continue
                s_type = str(st.get("strike_type") or "no_score").strip().lower()
                if s_type in ("foul_low_kick", "foul_grab_kick", "no_score"):
                    continue
                try:
                    imp_t = float(st.get("impact_sec"))
                except (TypeError, ValueError):
                    continue
                if imp_t < max(w_st, s_lo - 0.5) or imp_t > min(eff_cer_guard, s_hi + 0.5):
                    continue
                if s_type == "head_kick":
                    s_pts, h_zone = 2, "head"
                elif s_type == "throw_score":
                    s_pts, h_zone = 2, "throw"
                elif s_type == "crouch_spin_kick":
                    s_pts, h_zone = 2, "throw"
                elif s_type == "score_2pt":
                    s_pts, h_zone = 2, "body"
                elif s_type == "body_kick":
                    s_pts, h_zone = 1, "body"
                else:
                    try:
                        raw_p = int(st.get("points") or 0)
                    except (TypeError, ValueError):
                        raw_p = 0
                    if raw_p <= 0:
                        continue
                    s_pts = 2 if raw_p >= 2 else 1
                    h_zone = str(st.get("hit_zone") or ("head" if s_pts >= 2 else "body")).strip().lower()
                    if h_zone not in ("head", "body", "throw"):
                        h_zone = "head" if s_pts >= 2 else "body"
                    s_type = "head_kick" if h_zone == "head" else ("throw_score" if h_zone == "throw" else "body_kick")

                # Official scoreboard +1pt cross-check: prevent over-scoring a confirmed 1pt strike
                if sb_pts == 1 and s_pts >= 2:
                    s_pts = 1
                    h_zone = "body"
                    s_type = "body_kick"
                # Strike-First guard: if Microscope labels the visible action as a body kick in caption_ko
                # while falling back to vague 'score_2pt', downgrade to body_kick (+1pt) so it never gets a fake +2pt replay!
                _cap_raw_chk = str(rc.get("caption_ko") or "")
                if (
                    bool(base_cut.get("strike_first"))
                    and sb_pts <= 0
                    and s_type == "score_2pt"
                    and ("몸통" in _cap_raw_chk)
                ):
                    s_pts = 1
                    h_zone = "body"
                    s_type = "body_kick"
                clean_strikes.append({
                    "impact_sec": round(imp_t, 2),
                    "strike_type": s_type,
                    "points": s_pts,
                    "hit_zone": h_zone,
                })

            clean_strikes.sort(key=lambda x: float(x["impact_sec"]))
            dedup_strikes: List[Dict[str, Any]] = []
            for st in clean_strikes:
                if dedup_strikes and abs(float(st["impact_sec"]) - float(dedup_strikes[-1]["impact_sec"])) < 0.55:
                    if int(st["points"]) > int(dedup_strikes[-1]["points"]):
                        dedup_strikes[-1] = st
                    continue
                dedup_strikes.append(st)
            dedup_strikes = dedup_strikes[:3]

            # If scoreboard confirmed a score (+1/+2) or official +2pt rescue triggered but Vision omitted strikes, keep neutral/inferred fallback point
            if not dedup_strikes and sb_pts > 0:
                fb_imp = max(s_lo + 0.4, min(s_hi - 0.3, float(base_cut.get("impact_sec") or (s_lo + s_hi) * 0.5)))
                fb_pts = 1 if sb_pts == 1 else 2
                dedup_strikes.append({
                    "impact_sec": round(fb_imp, 2),
                    "strike_type": "body_kick" if fb_pts == 1 else "score_2pt",
                    "points": fb_pts,
                    "hit_zone": "body",
                })
            elif not dedup_strikes and rescue_official_2pt:
                fb_imp = max(s_lo + 0.5, min(s_hi - 0.6, float(base_cut.get("impact_sec") or (s_lo + s_hi) * 0.48)))
                _hint_txt = f"{rej_low} {str(rc.get('caption_ko') or '').lower()} {str(base_cut.get('action_tag') or '').lower()}"
                if any(k in _hint_txt for k in ("throw", "fall", "fell", "mat", "clinch", "takedown", "넘", "메치", "쓰러")):
                    fb_type_2, fb_zone_2 = "throw_score", "throw"
                elif any(k in _hint_txt for k in ("head", "high", "상단", "안면")):
                    fb_type_2, fb_zone_2 = "head_kick", "head"
                else:
                    fb_type_2, fb_zone_2 = "score_2pt", "body"
                dedup_strikes.append({
                    "impact_sec": round(fb_imp, 2),
                    "strike_type": fb_type_2,
                    "points": 2,
                    "hit_zone": fb_zone_2,
                })
            elif not dedup_strikes and bool(base_cut.get("strike_first")) and sb_pts <= 0:
                if rejected_meta_out is not None:
                    rejected_meta_out[idx_c] = {
                        "is_foul": False,
                        "is_dead_air_or_opp": True,
                        "is_sb_recall": bool(base_cut.get("sb_recall_candidate")),
                        "reason": str(rc.get("reject_reason") or "no_strikes"),
                    }
                print(f"[Step 2] [ReelEditor] C{idx_c + 1} 유효 타격 미확인 제외 (상태: 제외)")
                continue

            for st in dedup_strikes:
                loc = _locate_strike_impact_point(video_path, float(st["impact_sec"]), norm_focus, hit_zone=str(st["hit_zone"]))
                st.update(loc)

            if dedup_strikes:
                eff_raw_delta = max(
                    int(base_cut.get("sb_raw_delta") or 0),
                    corr_pts_cur,
                    sb_pts,
                    _parse_score_delta(str(base_cut.get("sb_score_before") or ""), str(base_cut.get("sb_score_after") or ""), norm_focus),
                )
                _cap_low_2 = str(rc.get("caption_ko") or "").lower()
                # Safeguard A: arithmetic proof for +3pt/+4pt scoreboard bursts (e.g. 6:4->9:4):
                # 1 or 2 visible strikes CANNOT all be +1pt — promote the best match to +2pt,
                # using ONLY Microscope's own caption_ko (NEVER noisy 1st-pass action_tag!) to pick the technique.
                if (
                    eff_raw_delta >= 3
                    and 1 <= len(dedup_strikes) <= 2
                    and all(int(s.get("points") or 0) == 1 for s in dedup_strikes)
                    and not is_foul
                ):
                    prom_i = 0
                    dedup_strikes[prom_i]["points"] = 2
                    if any(k in _cap_low_2 for k in ("상단", "찍기", "내려", "머리", "head", "axe")):
                        dedup_strikes[prom_i]["strike_type"] = "head_kick"
                        dedup_strikes[prom_i]["hit_zone"] = "head"
                    elif any(k in _cap_low_2 for k in ("넘기", "메치", "방족", "throw")):
                        dedup_strikes[prom_i]["strike_type"] = "throw_score"
                        dedup_strikes[prom_i]["hit_zone"] = "throw"
                    elif any(k in _cap_low_2 for k in ("앉아", "뒤돌려", "crouch")):
                        dedup_strikes[prom_i]["strike_type"] = "crouch_spin_kick"
                        dedup_strikes[prom_i]["hit_zone"] = "throw"
                    else:
                        dedup_strikes[prom_i]["strike_type"] = "score_2pt"
                        dedup_strikes[prom_i]["hit_zone"] = "body"
                    base_cut["burst_promoted_2pt"] = True
                # Safeguard B: official exclusive single-strike +2pt scoreboard jump safety net
                # (ONLY when opponent did NOT also score in the same window; sb_delayed_2pt_review promotes
                #  the LATEST pre-stoppage strike even in a multi-kick flurry; sb_recall_candidate only fires on
                #  single-strike cuts — NEVER forces ordinary 1:1->3:2 body kicks into fake +2pt head kicks!).
                is_delayed_rev_b = bool(base_cut.get("sb_delayed_2pt_review"))
                opp_d_b = _parse_score_delta(
                    str(base_cut.get("sb_score_before") or ""),
                    str(base_cut.get("sb_score_after") or ""),
                    "blue" if norm_focus == "red" else "red",
                )
                if (
                    bool(base_cut.get("strike_first"))
                    and corr_pts_cur >= 2
                    and opp_d_b == 0
                    and not bool(rc.get("has_pre_opponent_attack", False))
                    and all(int(s.get("points") or 0) < 2 for s in dedup_strikes)
                    and not is_foul
                    and (
                        (is_delayed_rev_b and len(dedup_strikes) >= 1)
                        or (bool(base_cut.get("sb_recall_candidate")) and len(dedup_strikes) == 1)
                    )
                ):
                    _sb_b_txt = f"{_cap_low_2} {str(rc.get('reject_reason') or '').lower()}"
                    prom_b_idx = len(dedup_strikes) - 1 if is_delayed_rev_b else 0
                    dedup_strikes[prom_b_idx]["points"] = 2
                    if any(k in _sb_b_txt for k in ("넘기", "메치", "방족", "쓰러", "throw")):
                        dedup_strikes[prom_b_idx]["strike_type"] = "throw_score"
                        dedup_strikes[prom_b_idx]["hit_zone"] = "throw"
                    elif any(k in _sb_b_txt for k in ("앉아", "뒤돌려", "crouch")):
                        dedup_strikes[prom_b_idx]["strike_type"] = "crouch_spin_kick"
                        dedup_strikes[prom_b_idx]["hit_zone"] = "throw"
                    elif any(k in _sb_b_txt for k in ("상단", "안면", "머리", "찍기", "내려", "높", "head", "high")):
                        dedup_strikes[prom_b_idx]["strike_type"] = "head_kick"
                        dedup_strikes[prom_b_idx]["hit_zone"] = "head"
                    else:
                        dedup_strikes[prom_b_idx]["strike_type"] = "score_2pt"
                        dedup_strikes[prom_b_idx]["hit_zone"] = "body"
                first_imp = min(float(s["impact_sec"]) for s in dedup_strikes)
                last_imp = max(float(s["impact_sec"]) for s in dedup_strikes)
                max_single = max(int(s["points"]) for s in dedup_strikes)
                best_st = max(dedup_strikes, key=lambda s: (int(s["points"]), float(s["impact_sec"])))
                is_throw_like = str(best_st["strike_type"]) in ("throw_score", "crouch_spin_kick")
                is_big_2pt = (max_single >= 2 or str(best_st["strike_type"]) in ("head_kick", "throw_score", "crouch_spin_kick", "score_2pt"))
                pre_buf = 1.55 if is_throw_like else (1.35 if (bool(base_cut.get("strike_first")) and is_big_2pt) else (1.15 if bool(base_cut.get("strike_first")) else (1.35 if is_big_2pt else 1.00)))
                post_buf = (
                    2.15 if is_throw_like
                    else (1.75 if (bool(base_cut.get("strike_first")) and is_big_2pt) else (1.15 if bool(base_cut.get("strike_first")) else (1.45 if is_big_2pt else 1.25)))
                )
                hard_st_raw = base_cut.get("hard_start_sec")
                hard_en_raw = base_cut.get("hard_end_sec")
                rc_post_opp = bool(rc.get("has_post_opponent_counter", False))
                # During HERO's own throw_score / crouch_spin_kick (confirmed by Microscope or official +2pt scoreboard),
                # ignore noisy 1st-pass opponent tags within +1.95s so we NEVER cut mid-throw before the opponent hits the mat!
                if is_throw_like and (corr_pts_cur >= 2 or not rc_post_opp):
                    if hard_en_raw is not None:
                        try:
                            if float(hard_en_raw) < last_imp + 1.95:
                                hard_en_raw = None
                                base_cut.pop("hard_end_sec", None)
                        except (TypeError, ValueError):
                            pass
                # Also cross-check opponent attack boundaries around newly located impact_sec (protects sb_recall_candidate too!)
                opp_pairs_c = base_cut.get("opp_attack_pairs")
                if not isinstance(opp_pairs_c, list) and isinstance(base_cut.get("opp_attack_times"), list):
                    opp_pairs_c = [(t_o, t_o) for t_o in base_cut["opp_attack_times"]]
                if isinstance(opp_pairs_c, list):
                    for o_pair in opp_pairs_c:
                        if not isinstance(o_pair, (list, tuple)) or len(o_pair) < 2:
                            continue
                        try:
                            o_imp, o_st = float(o_pair[0]), float(o_pair[1])
                        except (TypeError, ValueError):
                            continue
                        if (first_imp - 2.3) <= o_imp <= (first_imp - 0.35):
                            cand_hs = round(min(first_imp - 0.45, o_imp + 0.35), 2)
                            hard_st_raw = cand_hs if hard_st_raw is None else max(float(hard_st_raw), cand_hs)
                        if (last_imp + 0.30) <= o_imp <= (last_imp + 2.3):
                            if is_throw_like and (corr_pts_cur >= 2 or not rc_post_opp) and o_imp <= last_imp + 1.95:
                                continue
                            cand_he = round(max(last_imp + 0.45, min(o_st, o_imp - 0.30) - 0.10), 2)
                            hard_en_raw = cand_he if hard_en_raw is None else min(float(hard_en_raw), cand_he)
                has_pre_opp = bool(rc.get("has_pre_opponent_attack", False)) or (hard_st_raw is not None)
                has_post_opp = rc_post_opp or (hard_en_raw is not None)
                min_dur = 1.60 if (has_post_opp or has_pre_opp) else (2.40 if is_throw_like else (2.25 if bool(base_cut.get("strike_first")) else (2.6 if is_big_2pt else 2.4)))
                new_st = max(w_st, round(first_imp - pre_buf, 2))
                new_en = min(eff_cer_guard, round(last_imp + post_buf, 2))
                rc_st_raw = rc.get("clip_start_sec")
                rc_en_raw = rc.get("clip_end_sec")
                rc_st_applied = False
                if bool(base_cut.get("strike_first")):
                    if rc_st_raw is not None:
                        try:
                            rc_st_f = float(rc_st_raw)
                            max_st_allow = first_imp - (0.15 if has_pre_opp else 0.35)
                            if (first_imp - pre_buf) <= rc_st_f <= max_st_allow:
                                new_st = max(w_st, round(rc_st_f, 2))
                                rc_st_applied = True
                        except (TypeError, ValueError):
                            pass
                    if has_post_opp and rc_en_raw is not None:
                        try:
                            rc_en_f = float(rc_en_raw)
                            if (last_imp + 0.35) <= rc_en_f <= (last_imp + post_buf):
                                new_en = min(eff_cer_guard, round(max(last_imp + 0.45, rc_en_f), 2))
                        except (TypeError, ValueError):
                            pass
                    elif not has_post_opp:
                        if not has_pre_opp:
                            new_st = min(new_st, max(w_st, round(first_imp - (1.25 if is_big_2pt else 1.05), 2)))
                        if (is_throw_like or is_big_2pt) and rc_en_raw is not None:
                            try:
                                rc_en_f = float(rc_en_raw)
                                if (last_imp + 1.05) <= rc_en_f <= (last_imp + 2.65):
                                    new_en = min(eff_cer_guard, max(new_en, round(rc_en_f, 2)))
                            except (TypeError, ValueError):
                                pass
                        new_en = max(new_en, min(eff_cer_guard, round(last_imp + (1.85 if is_throw_like else (1.55 if is_big_2pt else 1.05)), 2)))
                if hard_st_raw is not None:
                    try:
                        hs_f = float(hard_st_raw)
                        if hs_f <= first_imp - 0.20:
                            new_st = max(new_st, round(hs_f, 2))
                            base_cut["hard_start_sec"] = round(hs_f, 2)
                    except (TypeError, ValueError):
                        pass
                elif bool(base_cut.get("strike_first")) and has_pre_opp and rc_st_applied:
                    base_cut["hard_start_sec"] = new_st
                if hard_en_raw is not None:
                    try:
                        he_f = float(hard_en_raw)
                        if he_f >= last_imp + 0.40:
                            new_en = min(new_en, round(he_f, 2))
                            base_cut["hard_end_sec"] = round(he_f, 2)
                    except (TypeError, ValueError):
                        pass
                elif bool(base_cut.get("strike_first")) and has_post_opp:
                    base_cut["hard_end_sec"] = new_en
                if new_en - new_st < min_dur and hard_en_raw is None and not has_post_opp:
                    new_en = min(eff_cer_guard, round(new_st + min_dur, 2))
                max_cut_cap = 4.2 if is_throw_like else (3.6 if (bool(base_cut.get("strike_first")) and is_big_2pt) else (3.2 if bool(base_cut.get("strike_first")) else 4.2))
                if new_en - new_st > max_cut_cap:
                    new_en = round(max(last_imp + (1.60 if is_throw_like else (1.35 if is_big_2pt else 0.50)), new_st + max_cut_cap), 2)
                base_cut["start_sec"] = new_st
                base_cut["end_sec"] = new_en
                min_cut_d = 0.85 if base_cut.get("hard_end_sec") is not None else 1.2
                base_cut["duration"] = round(max(min_cut_d, new_en - new_st), 2)
                base_cut["impact_sec"] = float(best_st["impact_sec"])
                base_cut["impact_point_x"] = float(best_st.get("impact_x") or 0.5)
                base_cut["impact_point_y"] = float(best_st.get("impact_y") or 0.5)
                base_cut["verified_strikes"] = dedup_strikes
                sum_pts = sum(int(s["points"]) for s in dedup_strikes)
                base_cut["max_single_strike_pts"] = max_single
                base_cut["primary_strike_type"] = str(best_st["strike_type"])
                base_cut["action_tag"] = str(best_st["strike_type"])
                base_cut["points"] = 1 if sb_pts == 1 else min(2, max(max_single, min(2, sum_pts)))
                base_cut["needs_replay"] = max_single >= 2
                if max_single >= 2:
                    base_cut["impact_score"] = max(int(base_cut.get("impact_score") or 9), 10)
                _bad_score_caps = (
                    "넘어짐", "엉켜", "미끄러", "불확실", "확인 불가", "확인불가", "모호", "알 수 없",
                    "빗나", "실패", "무득점", "대기", "중단", "재개", "준비", "정리", "경기 장면",
                    "되돌리기", "되감기", "슬로우", "리플레이",
                )
                _bland_2pt_caps = ("낮은 자세", "숙인 자세", "자세를 낮", "근접 공방", "근접 대치", "움직임", "발차기 시도")
                _best_type = str(best_st["strike_type"])
                _upgraded_2pt_cap = (
                    f"{hero_kor} 앉아 뒤돌려차기!" if _best_type == "crouch_spin_kick"
                    else (
                        f"{hero_kor} 완벽한 넘기기!" if _best_type == "throw_score"
                        else (f"{hero_kor} 상단 차기 적중!" if _best_type == "head_kick" else f"{hero_kor} 결정적 +2점!")
                    )
                )
                cap_new = sanitize_reel_copy(str(rc.get("caption_ko") or ""), strip_emoji=True, event_category="sparring_competition")[:16]
                if cap_new:
                    if max_single < 2 and ("+2점" in cap_new or "2점" in cap_new):
                        if len(dedup_strikes) == 1:
                            cap_new = re.sub(r"\s{2,}", " ", cap_new.replace("+2점", "").replace("2점", "")).strip() or f"{hero_kor} 몸통 발차기!"
                        else:
                            cap_new = f"{hero_kor} 연속 몸통 득점!"
                    if _best_type == "body_kick" and ("상단" in cap_new or "헤드기어" in cap_new):
                        cap_new = f"{hero_kor} 몸통 발차기!"
                    if _best_type == "head_kick":
                        if "몸통" in cap_new:
                            cap_new = (
                                f"{hero_kor} 상단 들어찍기!"
                                if any(k in f"{str(rc.get('caption_ko') or '')} {str(base_cut.get('reason_ko') or '')}" for k in ("찍기", "내려", "axe"))
                                else cap_new.replace("연속 몸통", "상단 차기").replace("몸통", "상단")
                            )
                        if "헤드기어" in cap_new:
                            cap_new = cap_new.replace("상단 헤드기어", "상단 차기").replace("헤드기어", "상단 차기")
                    if _best_type == "throw_score" and ("헤드기어" in cap_new or "상단" in cap_new):
                        cap_new = f"{hero_kor} 완벽한 넘기기!"
                    if _best_type == "crouch_spin_kick" and ("헤드기어" in cap_new or "상단" in cap_new or "걸기" in cap_new):
                        cap_new = f"{hero_kor} 앉아 뒤돌려차기!"
                    if _best_type == "score_2pt" and "몸통" in cap_new:
                        cap_new = f"{hero_kor} 결정적 +2점!"
                    if (
                        base_cut.get("burst_promoted_2pt")
                        and ("몸통" in cap_new or "연속" in cap_new)
                        and _best_type in ("head_kick", "throw_score", "crouch_spin_kick", "score_2pt")
                    ):
                        cap_new = (
                            f"{hero_kor} 상단 들어찍기!"
                            if (
                                _best_type == "head_kick"
                                and any(k in f"{str(rc.get('caption_ko') or '')} {str(base_cut.get('reason_ko') or '')}" for k in ("찍기", "내려", "axe"))
                            )
                            else _upgraded_2pt_cap
                        )
                    if (sb_pts > 0 or corr_pts_cur > 0) and (
                        any(bad in cap_new for bad in _bad_score_caps)
                        or ((max_single >= 2 or sb_pts >= 2 or corr_pts_cur >= 2) and any(bl in cap_new for bl in _bland_2pt_caps))
                    ):
                        cap_new = _upgraded_2pt_cap if (max_single >= 2 or sb_pts >= 2 or corr_pts_cur >= 2) else f"{hero_kor} 날카로운 득점!"
                    base_cut["caption_hint_ko"] = cap_new
                    base_cut["caption_verified"] = True
                elif max_single < 2 and base_cut.get("caption_hint_ko"):
                    ch = str(base_cut["caption_hint_ko"])
                    if len(dedup_strikes) == 1 and ("+2점" in ch or "2점" in ch):
                        base_cut["caption_hint_ko"] = re.sub(r"\s{2,}", " ", ch.replace("+2점", "").replace("2점", "")).strip() or f"{hero_kor} 몸통 발차기!"
                elif (sb_pts > 0 or corr_pts_cur > 0) and base_cut.get("caption_hint_ko"):
                    ch = str(base_cut["caption_hint_ko"])
                    if _best_type == "head_kick":
                        if "몸통" in ch:
                            ch = ch.replace("몸통", "상단")
                        if "헤드기어" in ch:
                            ch = ch.replace("상단 헤드기어", "상단 차기").replace("헤드기어", "상단 차기")
                    if _best_type == "throw_score" and ("헤드기어" in ch or "상단" in ch):
                        ch = f"{hero_kor} 완벽한 넘기기!"
                    if any(bad in ch for bad in _bad_score_caps) or ((max_single >= 2 or sb_pts >= 2 or corr_pts_cur >= 2) and any(bl in ch for bl in _bland_2pt_caps)):
                        base_cut["caption_hint_ko"] = _upgraded_2pt_cap if (max_single >= 2 or sb_pts >= 2 or corr_pts_cur >= 2) else f"{hero_kor} 날카로운 득점!"
                    else:
                        base_cut["caption_hint_ko"] = ch
            upgraded.append(base_cut)

        print(
            f"[Step 2] [ReelEditor] 임팩트 현미경 판독 완료: {len(target_cuts)}컷 -> {len(upgraded)}컷 "
            f"(합기도 채점·경고 규칙 + 타격 좌표 측정, 상태: 성공)"
        )
        return upgraded + extra_cuts
    except Exception as mic_err:
        print(f"[Step 2] [ReelEditor] 임팩트 현미경 건너뜀(기존 검수 유지): {mic_err}")
        if any(bool(c.get("strike_first")) for c in cuts_in):
            return [
                c for c in cuts_in
                if not c.get("sb_recall_candidate")
                and not c.get("needs_strict_throw_check")
                and str(c.get("action_tag") or "").lower() != "throw_score"
            ]
        return cuts_in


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

            # Deep royal blue & pure vivid red protector masks (explicitly excluding blue/red mat backgrounds)
            min_mat_area = max(400, int((x1 - x0) * (y1 - y0) * 0.04))
            raw_b_mat = cv2.inRange(hsv, (100, 140, 175), (111, 255, 255))
            nbm, lbm, sbm, _ = cv2.connectedComponentsWithStats(raw_b_mat, connectivity=8)
            b_mat_bg = np.zeros_like(raw_b_mat)
            for mi in range(1, nbm):
                if int(sbm[mi, cv2.CC_STAT_AREA]) >= min_mat_area:
                    b_mat_bg[lbm == mi] = 255
            if np.any(b_mat_bg):
                b_mat_bg = cv2.dilate(b_mat_bg, np.ones((3, 3), np.uint8))

            raw_r_mat = cv2.bitwise_or(
                cv2.inRange(hsv, (0, 120, 120), (10, 255, 255)),
                cv2.inRange(hsv, (165, 120, 120), (180, 255, 255)),
            )
            nrm, lrm, srm, _ = cv2.connectedComponentsWithStats(raw_r_mat, connectivity=8)
            r_mat_bg = np.zeros_like(raw_r_mat)
            for mi in range(1, nrm):
                if int(srm[mi, cv2.CC_STAT_AREA]) >= min_mat_area:
                    r_mat_bg[lrm == mi] = 255
            if np.any(r_mat_bg):
                r_mat_bg = cv2.dilate(r_mat_bg, np.ones((3, 3), np.uint8))

            b_strict = cv2.bitwise_and(
                cv2.inRange(hsv, (110, 85, 25), (136, 255, 198)),
                cv2.bitwise_not(b_mat_bg),
            )
            r_strict = cv2.bitwise_and(
                cv2.bitwise_or(
                    cv2.inRange(hsv, (0, 130, 55), (8, 255, 255)),
                    cv2.inRange(hsv, (166, 130, 55), (180, 255, 255)),
                ),
                cv2.bitwise_not(r_mat_bg),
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
                dist_x = abs(b_pt[0] - r_pt[0])
                side_norm_c = str(focus_athlete or "blue").strip().lower()
                if side_norm_c == "blue":
                    hw = 0.65 if dist_x <= 0.18 else 0.58
                    mid_x = max(0.22, min(0.78, b_pt[0] * hw + r_pt[0] * (1.0 - hw)))
                    mid_y = max(0.42, min(0.68, b_pt[2] * 0.58 + r_pt[2] * 0.42))
                elif side_norm_c == "red":
                    hw = 0.65 if dist_x <= 0.18 else 0.58
                    mid_x = max(0.22, min(0.78, r_pt[0] * hw + b_pt[0] * (1.0 - hw)))
                    mid_y = max(0.42, min(0.68, r_pt[2] * 0.58 + b_pt[2] * 0.42))
                else:
                    mid_x = max(0.22, min(0.78, (b_pt[0] + r_pt[0]) * 0.5))
                    mid_y = max(0.42, min(0.68, (b_pt[2] + r_pt[2]) * 0.5))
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


def _estimate_sparring_court_roi(
    video_path: str,
    window_start: float = 0.0,
    window_end: Optional[float] = None,
) -> Tuple[float, float, float, float]:
    """Estimate normalized (x0, y0, x1, y1) ROI framing the active sparring mat while excluding bleachers."""
    fallback_roi = (0.14, 0.30, 0.96, 0.84)
    if not video_path or not os.path.isfile(video_path):
        return fallback_roi
    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return fallback_roi
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            total_frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
            total_dur = total_frames / fps if total_frames > 0 else 0.0
            fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if fw < 160 or fh < 120:
                return fallback_roi
            if fh >= fw:
                return (0.0, 0.0, 1.0, 1.0)
            w_st = max(0.0, float(window_start or 0.0))
            w_en = total_dur if window_end is None else (min(total_dur, float(window_end)) if total_dur > 0 else float(window_end))
            if w_en <= w_st + 0.5:
                return fallback_roi
            n_samples = 12
            step = (w_en - w_st) / float(n_samples + 1)
            xs: List[float] = []
            ys: List[float] = []
            sb_cached: Optional[Tuple[int, int, int, int]] = None
            for i in range(n_samples):
                t_s = w_st + step * (i + 1)
                cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(t_s * fps))))
                ok, fr = cap.read()
                if not ok or fr is None:
                    continue
                if i % 3 == 0 or sb_cached is None:
                    bb = _detect_scoreboard_bbox_in_frame(fr)
                    if bb is not None:
                        sb_cached = bb
                det = _detect_athlete_candidates_in_frame(fr, sb_box_cached=sb_cached)
                for side in ("red_cands", "blue_cands"):
                    for c in (det.get(side) or [])[:2]:
                        cx_v = float(c.get("cx") or 0.0)
                        by_v = float(c.get("body_y") or 0.0)
                        if 0.04 <= cx_v <= 0.96 and 0.24 <= by_v <= 0.88:
                            xs.append(cx_v)
                            ys.append(by_v)
            if len(xs) < 6:
                return fallback_roi
            x0 = max(0.06, min(0.28, float(np.percentile(xs, 5)) - 0.14))
            x1 = min(0.98, max(0.76, float(np.percentile(xs, 95)) + 0.14))
            y0 = max(0.18, min(0.36, float(np.percentile(ys, 5)) - 0.18))
            y1 = min(0.90, max(0.76, float(np.percentile(ys, 95)) + 0.22))
            if x1 - x0 < 0.58:
                mid_x = 0.5 * (x0 + x1)
                x0 = max(0.04, mid_x - 0.29)
                x1 = min(0.98, x0 + 0.58)
            if y1 - y0 < 0.44:
                mid_y = 0.5 * (y0 + y1)
                y0 = max(0.16, mid_y - 0.22)
                y1 = min(0.92, y0 + 0.44)
            return (round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3))
        finally:
            cap.release()
    except Exception:
        return fallback_roi


def _build_sparring_court_chunk_video(
    video_path: str,
    chunk_start: float,
    chunk_end: float,
    roi: Tuple[float, float, float, float],
    out_mp4: str,
    target_fps: float = 3.0,
) -> Tuple[str, float]:
    """Encode a court-cropped MP4 chunk with exact absolute timestamps burned top-left for Strike-First Vision."""
    span = max(0.0, float(chunk_end) - float(chunk_start))
    if span < 2.0 or not video_path or not os.path.isfile(video_path):
        return "", target_fps
    try:
        import cv2

        ffmpeg = find_ffmpeg()
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return "", target_fps
        tmp_raw = out_mp4 + ".raw.mp4"
        try:
            fps_src = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps_src < 1.0 or fps_src > 240.0:
                fps_src = 30.0
            fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if fw < 120 or fh < 120:
                return "", target_fps
            rx0, ry0, rx1, ry1 = roi
            x0 = max(0, min(fw - 64, int(round(rx0 * fw))))
            y0 = max(0, min(fh - 64, int(round(ry0 * fh))))
            x1 = max(x0 + 64, min(fw, int(round(rx1 * fw))))
            y1 = max(y0 + 64, min(fh, int(round(ry1 * fh))))
            W, H = (854, 480) if fw >= fh else (480, 854)
            n_frames = max(4, int(round(span * target_fps)))
            vw = cv2.VideoWriter(tmp_raw, cv2.VideoWriter_fourcc(*"mp4v"), float(target_fps), (W, H))
            if not vw.isOpened():
                return "", target_fps
            try:
                for i in range(n_frames):
                    ts = min(max(0.0, chunk_end - 0.05), chunk_start + i / float(target_fps))
                    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(round(ts * fps_src))))
                    ok, fr = cap.read()
                    if not ok or fr is None:
                        continue
                    tile = cv2.resize(fr[y0:y1, x0:x1], (W, H), interpolation=cv2.INTER_AREA)
                    cv2.rectangle(tile, (4, 4), (138, 36), (0, 0, 0), -1)
                    cv2.putText(
                        tile,
                        f"{ts:06.2f}s",
                        (8, 29),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.78,
                        (0, 255, 255),
                        2,
                        cv2.LINE_AA,
                    )
                    vw.write(tile)
            finally:
                vw.release()
        finally:
            cap.release()

        if not os.path.isfile(tmp_raw) or os.path.getsize(tmp_raw) < 1024:
            return "", target_fps
        proc = run_subprocess_safe(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", tmp_raw,
                "-c:v", "libx264", "-preset", "fast", "-crf", "24",
                "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart",
                out_mp4,
            ],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0 or not os.path.isfile(out_mp4):
            return "", target_fps
        max_raw_bytes = int(13.2 * 1024 * 1024)
        if os.path.getsize(out_mp4) > max_raw_bytes:
            tmp_sm = out_mp4 + ".sm.mp4"
            sw_f, sh_f = (640, 360) if W >= H else (360, 640)
            proc2 = run_subprocess_safe(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", out_mp4,
                    "-vf", f"scale={sw_f}:{sh_f}",
                    "-c:v", "libx264", "-preset", "fast", "-crf", "29",
                    "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart",
                    tmp_sm,
                ],
                capture_output=True, text=True, timeout=120,
            )
            if proc2.returncode == 0 and os.path.isfile(tmp_sm):
                os.replace(tmp_sm, out_mp4)
        try:
            if os.path.isfile(tmp_raw):
                os.remove(tmp_raw)
        except Exception:
            pass
        if os.path.getsize(out_mp4) > int(14.5 * 1024 * 1024):
            return "", target_fps
        return out_mp4, float(target_fps)
    except Exception:
        return "", target_fps


def direct_reel_video_with_gemini(
    video_path: str,
    memo: str = "",
    preset_override: str = "auto",
    window_start: float = 0.0,
    window_end: Optional[float] = None,
    max_picks: int = 16,
    use_ai: bool = True,
    focus_athlete: str = "",
    scoreboard_hint: Optional[Dict[str, Any]] = None,
    strike_first_model_mode: str = "auto",
    auto_scoreboard_prescan: bool = False,
) -> Optional[Dict[str, Any]]:
    """Use Gemini Native Video (Strike-First court-cropped 3fps for focused sparring; fast 1-call proxy otherwise)."""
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

    norm_focus = str(focus_athlete or "").strip().lower()
    sf_start = max(0.0, float(window_start or 0.0))
    sf_end = min(total_dur, sf_start + 1200.0) if window_end is None else min(total_dur, float(window_end))
    sf_span = max(0.0, sf_end - sf_start)
    is_focused_sparring = (norm_focus in ("blue", "red") and sf_span >= 25.0)

    tmp_dir = tempfile.mkdtemp(prefix="lion_reel_proxy_")
    try:
        if is_focused_sparring:
            from concurrent.futures import ThreadPoolExecutor
            from modules.sns.sns_copywriter import get_ai_model

            roi = _estimate_sparring_court_roi(video_path, sf_start, sf_end)
            if sf_span <= 75.0:
                eff_sf_end = sf_end
                chunks: List[Tuple[float, float]] = [(sf_start, sf_end)]
                chunk_fps = 3.0
            else:
                eff_sf_end = min(sf_end, sf_start + 600.0)
                eff_span = eff_sf_end - sf_start
                if eff_span <= 145.0:
                    n_chunks, chunk_fps = 2, 3.0
                elif eff_span <= 215.0:
                    n_chunks, chunk_fps = 3, 3.0
                elif eff_span <= 360.0:
                    n_chunks = 4
                    chunk_fps = 3.0 if eff_span <= 300.0 else 2.5
                elif eff_span <= 480.0:
                    n_chunks, chunk_fps = 5, 2.0
                else:
                    n_chunks, chunk_fps = 6, 2.0
                seg_w = eff_span / float(n_chunks)
                chunks = [
                    (
                        max(sf_start, sf_start + ci * seg_w - (1.5 if ci > 0 else 0.0)),
                        min(eff_sf_end, sf_start + (ci + 1) * seg_w + (1.5 if ci < n_chunks - 1 else 0.0)),
                    )
                    for ci in range(n_chunks)
                ]

            chunk_files: List[Tuple[int, float, float, str, float]] = []
            for ci, (cst, cen) in enumerate(chunks):
                out_c = os.path.join(tmp_dir, f"court_chunk_{ci}.mp4")
                built_c, eff_fps_c = _build_sparring_court_chunk_video(
                    video_path=video_path,
                    chunk_start=cst,
                    chunk_end=cen,
                    roi=roi,
                    out_mp4=out_c,
                    target_fps=chunk_fps,
                )
                if built_c and os.path.isfile(built_c):
                    chunk_files.append((ci, cst, cen, built_c, eff_fps_c))

            if chunk_files:
                pre_sb_data: Optional[Dict[str, Any]] = dict(scoreboard_hint) if isinstance(scoreboard_hint, dict) else None
                if pre_sb_data is None and auto_scoreboard_prescan:
                    pre_sb_data = _scan_scoreboard_timeline_with_vision(
                        video_path=video_path,
                        total_dur=total_dur,
                        focus_athlete=norm_focus,
                        window_start=sf_start,
                        window_end=sf_end,
                        use_ai=use_ai,
                        use_vision=True,
                    )
                sb_jumps_hint = list((pre_sb_data or {}).get("hero_score_jumps") or [])
                eff_sf_mode = str(strike_first_model_mode or "auto").strip().lower()
                use_lite_first = (eff_sf_mode == "lite")
                hero_desc = "BLUE (파란 호구·헤드기어)" if norm_focus == "blue" else "RED (빨간 호구·헤드기어)"
                opp_side = "red" if norm_focus == "blue" else "blue"
                opp_desc = "RED (빨간 호구·헤드기어)" if norm_focus == "blue" else "BLUE (파란 호구·헤드기어)"
                if use_lite_first:
                    sf_model_chain = [get_ai_model("video")]
                    fb_hi_m = get_ai_model("high_fallback")
                    if fb_hi_m and fb_hi_m not in sf_model_chain:
                        sf_model_chain.append(fb_hi_m)
                else:
                    sf_model_chain = [get_ai_model("high_fallback")]
                    fb_vid_m = get_ai_model("video")
                    if fb_vid_m and fb_vid_m not in sf_model_chain:
                        sf_model_chain.append(fb_vid_m)
                print(
                    f"[Step 2] [ReelEditor] 타격 1차 스캔 모델 선택: {sf_model_chain[0]} "
                    f"(모드={eff_sf_mode}, 전광판 주인공 득점 {len(sb_jumps_hint)}회)"
                )

                strike_schema = {
                    "type": "OBJECT",
                    "properties": {
                        "events": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "impact_sec": {"type": "NUMBER"},
                                    "attacker": {"type": "STRING", "enum": ["blue", "red"]},
                                    "technique": {
                                        "type": "STRING",
                                        "enum": ["head_kick", "body_kick", "throw_score", "crouch_spin_kick", "evasion_dodge", "attack_pressure", "miss"],
                                    },
                                    "landed": {"type": "BOOLEAN"},
                                    "cut_start_sec": {"type": "NUMBER"},
                                    "cut_end_sec": {"type": "NUMBER"},
                                    "impact_score": {"type": "INTEGER"},
                                    "caption_hint_ko": {"type": "STRING"},
                                    "reason_ko": {"type": "STRING"},
                                },
                                "required": [
                                    "impact_sec",
                                    "attacker",
                                    "technique",
                                    "landed",
                                    "cut_start_sec",
                                    "cut_end_sec",
                                    "impact_score",
                                    "caption_hint_ko",
                                    "reason_ko",
                                ],
                            },
                        },
                        "ceremony": {
                            "type": "OBJECT",
                            "properties": {
                                "present": {"type": "BOOLEAN"},
                                "start_sec": {"type": "NUMBER"},
                                "end_sec": {"type": "NUMBER"},
                                "winner": {"type": "STRING", "enum": ["blue", "red", "unknown"]},
                            },
                            "required": ["present", "start_sec", "end_sec", "winner"],
                        },
                        "scene_summary": {"type": "STRING"},
                    },
                    "required": ["events", "ceremony", "scene_summary"],
                }

                def _analyze_chunk(item_c: Tuple[int, float, float, str, float]) -> Tuple[Optional[Dict[str, Any]], str]:
                    _ci, cst, cen, cpath, cfps = item_c
                    with open(cpath, "rb") as f_c:
                        b64_chunk = base64.b64encode(f_c.read()).decode("ascii")
                    chunk_sb_notes = [
                        f"{float(j['prev_t']):.1f}..{float(j['jump_t']):.1f}s({j.get('score_before','')}->{j.get('score_after','')} +{int(j.get('raw_delta') or j.get('points') or 1)}pt)"
                        for j in sb_jumps_hint
                        if (cst - 2.5) <= float(j.get("prev_t") or 0.0) <= (cen + 32.0)
                        or (cst - 1.0) <= float(j.get("jump_t") or 0.0) <= (cen + 35.0)
                    ]
                    sb_hint_line = (
                        "AUXILIARY SCOREBOARD HINT (scoreboard updates can lag 0.5s to 35s AFTER the real physical strike/throw, especially after +2pt head kicks/throws when the referee pauses play and checks with judges while athletes kneel): "
                        f"HERO score rose around: {', '.join(chunk_sb_notes)}. ALWAYS report the exact yellow timestamp of the ACTUAL PHYSICAL KICK OR THROW — NEVER report kneeling pauses, post-whistle walking, referee arm-raises, or scoreboard updates!\n"
                        if chunk_sb_notes
                        else ""
                    )
                    strike_prompt = (
                        f"You are an expert Korean Hapkido (합기도) sparring referee analyzing a court-cropped match clip ({cst:.2f}s to {cen:.2f}s).\n"
                        f"HERO is {hero_desc}. Opponent is {opp_desc}.\n"
                        "Read the EXACT yellow timestamp at top-left (seconds, e.g. 112.75s).\n"
                        "JUDGE STRICTLY BY ACTUAL PHYSICAL SCORING STRIKES & THROWS ON SCREEN — IGNORE SCOREBOARD DELAYS OR REFEREE MISSES!\n"
                        f"{sb_hint_line}"
                        "Inspect EVERY rapid exchange carefully (including wide-angle fast kicks, short 0.25s counter-kicks right before/after an opponent attack/throw, and late-match bursts!). In rapid multi-kick combos (e.g., body kick -> body kick -> high head kick right before a referee stop/video review), report EVERY distinct kick separately — especially the 2nd/3rd kick if it reaches headgear height!\n"
                        "Prioritize HIGH RECALL on plausible legal HERO strikes/throws (a zoomed high-FPS microscope will verify each candidate next), while still returning `events: []` for truly idle/injury pauses and NEVER crediting opponent-only attacks to HERO.\n\n"
                        "[OFFICIAL HAPKIDO 6 SCORING & WARNING RULES]\n"
                        "1. `body_kick` (+1pt): Clean standing kick hitting opponent's chest protector (호구) — NOT blocked by arms/guard.\n"
                        "2. `head_kick` (+2pt): Standing high kick hitting or lightly grazing opponent's headgear/face (헤드기어·얼굴 스침 포함), INCLUDING downward axe kick / crescent kick (들어찍기 / 내려찍기) where the kicking leg swings HIGH up to or above opponent's headgear/face for 1-2 frames (0.15-0.25s) and chops downward onto opponent's head/shoulder — ALWAYS `head_kick` (+2pt), NEVER `body_kick` even if the follow-through finishes at chest height!\n"
                        "3. `throw_score` (+2pt): Clean throw/takedown sending opponent onto the mat (check carefully WHO lifts WHOM and WHO falls on their back — NEVER credit a throw to the athlete who gets thrown!).\n"
                        "4. `crouch_spin_kick` (+2pt): Low crouching spinning sweep kick (앉아 뒤돌려차기) — landed=TRUE ONLY IF opponent ACTUALLY FALLS OR TOUCHES A HAND TO THE FLOOR (상대가 넘어지거나 바닥에 손을 짚었을 때)! If opponent stays standing without touching the floor, set landed=false!\n"
                        "5. WARNING FOUL (NOT A SCORE — set landed=false): Kicking below the hip/buttocks/thigh/knee/shin (엉덩이 아래 차기, EXCEPT legal crouch_spin_kick).\n"
                        "6. WARNING FOUL (NOT A SCORE — set landed=false): Grabbing/holding opponent while kicking (상대를 잡고 차는 행위).\n"
                        "7. NON-SCORING ACTIVE FACE-OFF (ONLY when clean scoring hits are scarce in this clip): you may report up to 2 crisp HERO face-off moments with landed=false — 'evasion_dodge' (HERO cleanly evading/dodging opponent's incoming kick in active face-off without getting hit) or 'attack_pressure' (HERO launching a sharp proactive kick/pressure attack in active face-off; NEVER passive bouncing/idle standing).\n\n"
                        "Report EVERY real kick or throw by BOTH 'blue' and 'red' in `events` (so we know exact opponent attack/throw boundaries too!):\n"
                        "- `impact_sec`: exact yellow clock second when the foot strikes or throw/sweep initiates.\n"
                        "- `attacker`: 'blue' or 'red' — trace the kicking leg up to its torso hogu color! NEVER credit opponent's forward kick to HERO!\n"
                        "- `technique`: 'head_kick', 'body_kick', 'throw_score', 'crouch_spin_kick', or 'miss'.\n"
                        "- `landed`: TRUE only when a CLEAN LEGAL score under rules 1-4 visibly lands; FALSE for blocked/guard clashes, clinches, retreating defensive taps, fouls, or whiffed kicks.\n"
                        "- `cut_start_sec`, `cut_end_sec`: exact wind-up start and follow-through end. For `throw_score` / `crouch_spin_kick`, keep `cut_end_sec` open until AFTER the opponent visibly lands on the mat (do NOT cut mid-throw!). For HERO kicks, `cut_end_sec` MUST stop strictly BEFORE any subsequent opponent counter-kick or opponent throw!\n"
                        "- `impact_score`: 1..10 (10=clean 2pt head_kick/throw_score/crouch_spin_kick, 8-9=crisp 1pt body_kick, <=5=skip).\n"
                        "- `caption_hint_ko`: 0..14 Korean chars in Hapkido terminology ONLY (NO MMA words like 테이크다운/태클/KO, NO '파란 선수'/'빨간 선수').\n"
                        "- `reason_ko`: brief concrete Korean description of what physically happened.\n\n"
                        "- If the final mutual bow & referee arm-raise appears in this clip, set `ceremony.present=true` with exact `start_sec`, `end_sec`, and `winner` ('blue'|'red'|'unknown') (used ONLY for the ending winner photo card).\n"
                        "Return ONLY valid JSON."
                    )
                    for m_name in sf_model_chain:
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent"
                        for attempt in range(3):
                            try:
                                resp = requests.post(
                                    url,
                                    headers={"x-goog-api-key": api_key},
                                    json={
                                        "contents": [
                                            {
                                                "role": "user",
                                                "parts": [
                                                    {
                                                        "inline_data": {"mime_type": "video/mp4", "data": b64_chunk},
                                                        "video_metadata": {"fps": cfps},
                                                    },
                                                    {"text": strike_prompt},
                                                ],
                                            }
                                        ],
                                        "generationConfig": {
                                            "temperature": 0.0,
                                            "mediaResolution": "MEDIA_RESOLUTION_MEDIUM",
                                            "responseMimeType": "application/json",
                                            "responseSchema": strike_schema,
                                            "thinkingConfig": {"thinkingLevel": "low"},
                                        },
                                    },
                                    timeout=180,
                                )
                                if not resp.ok:
                                    print(f"[Step 2] [ReelEditor] 타격 직접 판독 {m_name} HTTP {resp.status_code}: {resp.text[:180]}")
                                    if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                                        time.sleep(1.5 * (attempt + 1))
                                        continue
                                    break
                                cands = resp.json().get("candidates") or []
                                if not cands:
                                    break
                                txt_parts = (cands[0].get("content") or {}).get("parts") or []
                                non_thought = [
                                    str(p.get("text") or "")
                                    for p in txt_parts
                                    if isinstance(p, dict) and not p.get("thought") and p.get("text")
                                ]
                                all_txt = [str(p.get("text") or "") for p in txt_parts if isinstance(p, dict) and p.get("text")]
                                raw_j = "\n".join(non_thought or all_txt).strip()
                                parsed_c = json.loads(_strip_json_fences(raw_j))
                                if isinstance(parsed_c, dict) and isinstance(parsed_c.get("events"), list):
                                    return parsed_c, m_name
                                break
                            except requests.RequestException as ex_req:
                                print(f"[Step 2] [ReelEditor] 타격 직접 판독 {m_name} 네트워크 오류({attempt + 1}/3): {ex_req}")
                                if attempt < 2:
                                    time.sleep(1.5 * (attempt + 1))
                                    continue
                                break
                            except Exception as ex_c:
                                print(f"[Step 2] [ReelEditor] 타격 직접 판독 {m_name} 청크 오류: {ex_c}")
                                break
                    return None, ""

                if len(chunk_files) == 1:
                    chunk_results = [_analyze_chunk(chunk_files[0])]
                else:
                    with ThreadPoolExecutor(max_workers=min(3, len(chunk_files))) as pool:
                        chunk_results = list(pool.map(_analyze_chunk, chunk_files))

                all_events: List[Dict[str, Any]] = []
                ceremonies_found: List[Dict[str, Any]] = []
                summaries: List[str] = []
                used_models: List[str] = []
                for parsed_c, m_used in chunk_results:
                    if not parsed_c:
                        continue
                    if m_used and m_used not in used_models:
                        used_models.append(m_used)
                    if parsed_c.get("scene_summary"):
                        summaries.append(str(parsed_c["scene_summary"]))
                    cer_obj = parsed_c.get("ceremony")
                    if isinstance(cer_obj, dict) and bool(cer_obj.get("present")):
                        try:
                            c_st_raw = float(cer_obj.get("start_sec"))
                            c_en_raw = float(cer_obj.get("end_sec"))
                            if sf_start - 0.5 <= c_st_raw <= sf_end and c_en_raw > c_st_raw + 0.5:
                                ceremonies_found.append({
                                    "start_sec": max(sf_start, min(sf_end - 1.0, c_st_raw)),
                                    "end_sec": min(sf_end, max(c_st_raw + 1.8, c_en_raw)),
                                    "winner": str(cer_obj.get("winner") or "unknown").strip().lower(),
                                })
                        except (TypeError, ValueError):
                            pass
                    for ev in (parsed_c.get("events") or []):
                        if not isinstance(ev, dict):
                            continue
                        try:
                            imp_ev = float(ev.get("impact_sec"))
                        except (TypeError, ValueError):
                            continue
                        if imp_ev < sf_start - 0.5 or imp_ev > sf_end + 0.5:
                            continue
                        all_events.append(ev)

                opp_attack_times: List[Tuple[float, float]] = []
                for ev in all_events:
                    att = str(ev.get("attacker") or "").strip().lower()
                    tech = str(ev.get("technique") or "miss").strip().lower()
                    if att == opp_side and (bool(ev.get("landed")) or tech in ("throw_score", "crouch_spin_kick")):
                        o_imp = float(ev["impact_sec"])
                        try:
                            o_st = float(ev.get("cut_start_sec")) if ev.get("cut_start_sec") is not None else o_imp
                        except (TypeError, ValueError):
                            o_st = o_imp
                        opp_attack_times.append((o_imp, o_st))
                opp_attack_times.sort(key=lambda x: x[0])

                hero_raw: List[Dict[str, Any]] = []
                hero_faceoff_raw: List[Dict[str, Any]] = []
                for ev in all_events:
                    att = str(ev.get("attacker") or "").strip().lower()
                    tech = str(ev.get("technique") or "miss").strip().lower()
                    imp_ev = float(ev["impact_sec"])
                    if att != norm_focus or imp_ev >= sf_end - 4.0:
                        continue
                    if bool(ev.get("landed")) and tech in ("head_kick", "body_kick", "throw_score", "crouch_spin_kick"):
                        hero_raw.append(ev)
                    elif tech in ("evasion_dodge", "attack_pressure") and int(ev.get("impact_score") or 0) >= 6:
                        hero_faceoff_raw.append(ev)

                # Deduplicate overlapping hero events (< 1.1s), prioritizing 2pt techniques & higher impact_score
                hero_raw.sort(
                    key=lambda x: (
                        -(1 if str(x.get("technique") or "") in ("head_kick", "throw_score", "crouch_spin_kick") else 0),
                        -int(x.get("impact_score") or 7),
                        float(x["impact_sec"]),
                    )
                )
                hero_dedup: List[Dict[str, Any]] = []
                for ev in hero_raw:
                    imp_ev = float(ev["impact_sec"])
                    ev_is_2pt = str(ev.get("technique") or "") in ("head_kick", "throw_score", "crouch_spin_kick")
                    if any(
                        abs(imp_ev - float(k["impact_sec"])) < (
                            0.65 if (ev_is_2pt != (str(k.get("technique") or "") in ("head_kick", "throw_score", "crouch_spin_kick"))) else 1.1
                        )
                        for k in hero_dedup
                    ):
                        continue
                    hero_dedup.append(ev)
                hero_dedup.sort(key=lambda x: float(x["impact_sec"]))

                hero_faceoff_raw.sort(key=lambda x: (-int(x.get("impact_score") or 6), float(x["impact_sec"])))
                hero_faceoff_dedup: List[Dict[str, Any]] = []
                for ev_fo in hero_faceoff_raw:
                    imp_fo = float(ev_fo["impact_sec"])
                    if any((opp_imp - 0.4) <= imp_fo <= (opp_imp + 0.9) for opp_imp, _ in opp_attack_times):
                        continue
                    if any(abs(imp_fo - float(k["impact_sec"])) < 2.0 for k in hero_faceoff_dedup):
                        continue
                    if any(abs(imp_fo - float(k["impact_sec"])) < 2.0 for k in hero_dedup):
                        continue
                    hero_faceoff_dedup.append(ev_fo)
                hero_faceoff_dedup.sort(key=lambda x: float(x["impact_sec"]))

                if hero_dedup or sb_jumps_hint or hero_faceoff_dedup:
                    cleaned_sf: List[Dict[str, Any]] = []
                    opp_ts_list = [round(x[0], 2) for x in opp_attack_times]
                    opp_pairs_list = [(round(x[0], 2), round(x[1], 2)) for x in opp_attack_times]
                    for ev in hero_dedup:
                        imp_t = float(ev["impact_sec"])
                        tech = str(ev.get("technique") or "body_kick").strip().lower()
                        try:
                            raw_st = float(ev.get("cut_start_sec")) if ev.get("cut_start_sec") is not None else (imp_t - 1.0)
                        except (TypeError, ValueError):
                            raw_st = imp_t - 1.0
                        try:
                            raw_en = float(ev.get("cut_end_sec")) if ev.get("cut_end_sec") is not None else (imp_t + (2.0 if tech in ("throw_score", "crouch_spin_kick") else 1.1))
                        except (TypeError, ValueError):
                            raw_en = imp_t + (2.0 if tech in ("throw_score", "crouch_spin_kick") else 1.1)
                        c_st = max(sf_start, min(imp_t - 0.45, max(imp_t - 1.6, raw_st)))
                        en_ceil_delta = 2.4 if tech in ("throw_score", "crouch_spin_kick") else 1.8
                        c_en = min(sf_end - 1.5, max(imp_t + 0.55, min(imp_t + en_ceil_delta, raw_en)))

                        hard_start: Optional[float] = None
                        for opp_imp, _opp_st in opp_attack_times:
                            if (imp_t - 2.4) <= opp_imp <= (imp_t - 0.35):
                                cand_hs = max(c_st, min(imp_t - 0.55, opp_imp + 0.35))
                                hard_start = cand_hs if hard_start is None else max(hard_start, cand_hs)
                        if hard_start is not None:
                            hard_start = round(hard_start, 2)
                            c_st = max(c_st, hard_start)

                        hard_end: Optional[float] = None
                        for opp_imp, opp_st in opp_attack_times:
                            if tech in ("throw_score", "crouch_spin_kick") and opp_imp <= imp_t + 1.8:
                                continue
                            if (imp_t + 0.30) <= opp_imp <= (c_en + 2.2):
                                opp_cut_ceil = min(opp_st, opp_imp - 0.30) - 0.10
                                cand_he = max(imp_t + 0.45, min(c_en, opp_cut_ceil))
                                hard_end = cand_he if hard_end is None else min(hard_end, cand_he)
                        if hard_end is not None:
                            hard_end = round(hard_end, 2)
                            c_en = min(c_en, hard_end)

                        pts_sf = 2 if tech in ("head_kick", "throw_score", "crouch_spin_kick") else 1
                        try:
                            imp_sc_sf = max(1, min(10, int(ev.get("impact_score") or (10 if pts_sf >= 2 else 8))))
                        except (TypeError, ValueError):
                            imp_sc_sf = 10 if pts_sf >= 2 else 8
                        cleaned_sf.append({
                            "start_sec": round(c_st, 2),
                            "end_sec": round(max(c_st + 0.9, c_en), 2),
                            "action_tag": tech,
                            "reason_ko": sanitize_reel_copy(str(ev.get("reason_ko") or ""), strip_emoji=True, event_category="sparring_competition")[:120],
                            "impact_score": imp_sc_sf,
                            "caption_hint_ko": sanitize_reel_copy(str(ev.get("caption_hint_ko") or ""), strip_emoji=True, event_category="sparring_competition")[:16],
                            "is_climax": False,
                            "scorer": norm_focus,
                            "points": pts_sf,
                            "impact_sec": round(imp_t, 2),
                            "needs_replay": pts_sf >= 2,
                            "strike_first": True,
                            "hard_start_sec": hard_start,
                            "hard_end_sec": hard_end,
                            "opp_attack_times": opp_ts_list,
                            "opp_attack_pairs": opp_pairs_list,
                        })

                    if not cleaned_sf and sb_jumps_hint:
                        for j_fb in sb_jumps_hint:
                            p_fb = float(j_fb.get("prev_t") or 0.0)
                            j_fb_t = float(j_fb.get("jump_t") or (p_fb + 2.5))
                            pts_fb = int(j_fb.get("points") or 1)
                            s_lo_fb = max(sf_start, p_fb - 1.8)
                            s_hi_fb = min(sf_end - 1.0, max(s_lo_fb + 2.2, min(j_fb_t - 0.3, p_fb + 2.2)))
                            cleaned_sf.append({
                                "start_sec": round(s_lo_fb, 2),
                                "end_sec": round(s_hi_fb, 2),
                                "action_tag": "head_kick" if pts_fb >= 2 else "body_kick",
                                "reason_ko": f"전광판 득점({j_fb.get('score_before','')}->{j_fb.get('score_after','')})",
                                "impact_score": 10 if pts_fb >= 2 else 9,
                                "caption_hint_ko": "",
                                "is_climax": False,
                                "scorer": norm_focus,
                                "points": pts_fb,
                                "impact_sec": round(0.5 * (s_lo_fb + s_hi_fb), 2),
                                "needs_replay": pts_fb >= 2,
                                "strike_first": True,
                                "sb_recall_candidate": True,
                                "sb_corroborated_pts": pts_fb,
                                "sb_prev_t": p_fb,
                                "sb_jump_t": j_fb_t,
                                "opp_attack_times": opp_ts_list,
                                "opp_attack_pairs": opp_pairs_list,
                            })

                    faceoff_cands_sf: List[Dict[str, Any]] = []
                    for ev_fo in hero_faceoff_dedup[:6]:
                        imp_fo = float(ev_fo["impact_sec"])
                        tech_fo = str(ev_fo.get("technique") or "attack_pressure").strip().lower()
                        try:
                            st_fo = float(ev_fo.get("cut_start_sec")) if ev_fo.get("cut_start_sec") is not None else (imp_fo - 1.1)
                        except (TypeError, ValueError):
                            st_fo = imp_fo - 1.1
                        try:
                            en_fo = float(ev_fo.get("cut_end_sec")) if ev_fo.get("cut_end_sec") is not None else (imp_fo + 1.3)
                        except (TypeError, ValueError):
                            en_fo = imp_fo + 1.3
                        c_st_fo = max(sf_start, min(imp_fo - 0.8, max(imp_fo - 1.5, st_fo)))
                        c_en_fo = min(sf_end - 1.5, max(c_st_fo + 2.4, min(c_st_fo + 2.8, en_fo)))
                        if c_en_fo - c_st_fo < 1.8:
                            continue
                        try:
                            imp_sc_fo = max(6, min(8, int(ev_fo.get("impact_score") or 6)))
                        except (TypeError, ValueError):
                            imp_sc_fo = 6
                        faceoff_cands_sf.append({
                            "start_sec": round(c_st_fo, 2),
                            "end_sec": round(c_en_fo, 2),
                            "duration": round(c_en_fo - c_st_fo, 2),
                            "action_tag": tech_fo,
                            "reason_ko": sanitize_reel_copy(str(ev_fo.get("reason_ko") or ""), strip_emoji=True, event_category="sparring_competition")[:120],
                            "impact_score": imp_sc_fo,
                            "caption_hint_ko": sanitize_reel_copy(str(ev_fo.get("caption_hint_ko") or ""), strip_emoji=True, event_category="sparring_competition")[:16],
                            "is_climax": False,
                            "scorer": norm_focus,
                            "points": 0,
                            "max_single_strike_pts": 0,
                            "impact_sec": round(imp_fo, 2),
                            "needs_replay": False,
                            "strike_first": True,
                            "is_faceoff_action": True,
                            "opp_attack_times": opp_ts_list,
                            "opp_attack_pairs": opp_pairs_list,
                        })

                    if not cleaned_sf and faceoff_cands_sf:
                        cleaned_sf = list(faceoff_cands_sf[:5])

                    best_clx_sf = max(
                        cleaned_sf,
                        key=lambda x: (int(x["points"]), int(x["impact_score"]), float(x["impact_sec"])),
                    )
                    best_clx_sf["is_climax"] = True
                    climax_time_sf = float(best_clx_sf["start_sec"])

                    cer_late = [c for c in ceremonies_found if float(c["start_sec"]) >= eff_sf_end - 18.0]
                    finish_time_sf: Optional[float] = None
                    cer_winner_sf = "unknown"
                    if cer_late:
                        best_cer = cer_late[-1]
                        finish_time_sf = round(0.5 * (float(best_cer["start_sec"]) + float(best_cer["end_sec"])), 2)
                        cer_winner_sf = str(best_cer.get("winner") or "unknown")
                        # Record ceremony metadata on last action cut ONLY for ending winner photo card (NO ceremony video cut!)
                        cleaned_sf[-1]["ceremony_finish_sec"] = finish_time_sf
                        cleaned_sf[-1]["ceremony_winner"] = cer_winner_sf

                    event_cat_sf = "sparring_competition"
                    final_preset_sf = preset_override if preset_override in REEL_PRESET_SPECS else str(REEL_EVENT_CATEGORIES[event_cat_sf]["preset"])
                    used_m_label = ",".join(used_models) or sf_model_chain[0]
                    print(
                        f"[Step 2] [ReelEditor] 타격 직접 판독 감독({used_m_label}, {chunk_fps:g}fps, {len(chunk_files)}청크) 완료: "
                        f"주인공 타격 {len(hero_dedup)}건 · 상대 공격 경계 {len(opp_attack_times)}건 감지 (상태: 성공)"
                    )
                    return {
                        "event_category": event_cat_sf,
                        "preset": final_preset_sf,
                        "highlights": cleaned_sf,
                        "faceoff_candidates": faceoff_cands_sf,
                        "action_times": [float(x["start_sec"]) for x in cleaned_sf if not x.get("is_ceremony")],
                        "climax_time": climax_time_sf,
                        "finish_time": finish_time_sf,
                        "scene_summary": sanitize_reel_copy(summaries[0] if summaries else "", strip_emoji=True, event_category=event_cat_sf),
                        "video_duration": total_dur,
                        "director_mode": "strike_first_video",
                        "sb_scan": pre_sb_data,
                        "strike_first_models_used": used_models or [sf_model_chain[0]],
                    }
        # Legacy single-video proxy fallback (non-sparring clips OR if Strike-First returned 0 hits)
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
                "- 우리 도장 주인공은 **청선수(파란 보호구, 전광판 오른쪽 파란색)**다. 청선수가 공격·압박하거나 득점(+1점, +2점)하는 장면만 선정하라.\n"
                "- **상대 홍선수(빨간 보호구, 전광판 왼쪽 빨간색)가 공격하거나 득점하는 장면은 절대 포함하지 마라 (2점 반격도 절대 제외).**\n"
                "- 경기 종료 시 심판이 홍선수 손을 들어주면 청선수가 패배한 경기이므로 종료 인사에 '승리'라는 단어를 절대 쓰지 마라.\n"
                "- 각 하이라이트에 scorer('blue'/'none'), points(0/1/2), impact_sec(발·기술이 실제 적중하는 정확한 시점 초), needs_replay(주인공 청선수의 +2점 득점·상단 발차기·결정적 공격 확대 슬로우+되돌리기 추천 여부 true/false)를 함께 기록하라.\n"
            )
        elif norm_focus == "red":
            focus_block = (
                "\n[주인공 선수 집중 지시 — 홍선수(빨간 호구·헤드기어)]\n"
                "- 우리 도장 주인공은 **홍선수(빨간 보호구, 전광판 왼쪽 빨간색)**다. 홍선수가 공격·압박하거나 득점(+1점, +2점)하는 장면만 선정하라.\n"
                "- **상대 청선수(파란 보호구, 전광판 오른쪽 파란색)가 공격하거나 득점하는 장면은 절대 포함하지 마라 (2점 반격도 절대 제외).**\n"
                "- 경기 종료 시 심판이 청선수 손을 들어주면 홍선수가 패배한 경기이므로 종료 인사에 '승리'라는 단어를 절대 쓰지 마라.\n"
                "- 각 하이라이트에 scorer('red'/'none'), points(0/1/2), impact_sec(발·기술이 실제 적중하는 정확한 시점 초), needs_replay(주인공 홍선수의 +2점 득점·상단 발차기·결정적 공격 확대 슬로우+되돌리기 추천 여부 true/false)를 함께 기록하라.\n"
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
            "  * 공식 채점·경고 규칙: 몸통 호구 발차기 = 1점(body_kick), 헤드기어·얼굴 상단 발차기 = 2점(head_kick), 완벽한 넘기기·방족술 = 2점(throw_score). **몸통 보호장비 아래 타격(허벅지·무릎·정강이)과 손으로 잡고 차기는 경고(반칙)이므로 절대 득점·하이라이트로 넣지 마라.**\n"
            "  * 전광판은 타격보다 0.8~3.0초 늦게 바뀌므로 **실제 타격·접촉 장면(영상 판독 기준)**을 최우선으로 판별하라. 상단 들어찍기·뒤돌려차기처럼 헤드기어에 닿은 명백한 2점 타격이나 몸통 연속 2연타(1점+1점)는 심판이 놓쳐 전광판에 반영되지 않았더라도 반드시 핵심 하이라이트로 선정하라.\n"
            "  * 호구 몸통 타격(1점, body_kick), 얼굴·머리 상단 발차기(뒤돌려차기·들어찍기·돌려차기 등 2점, head_kick), 방족술 넘기기(2점, throw), 청·홍 근접 공방(combo_exchange), 경기 종료 경례·승자 손들기(victory_bow)를 정확히 구분하고, **종료 인사/승자 선언은 절대 '총력전'이라 쓰지 마라.**\n"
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

        def _dir_gem() -> str:
            return Config.call_gemini_rest(
                api_key=api_key,
                model=Config.get_gemini_model_for_tier("main"),
                user_parts=parts,
                temperature=0.1,
                max_output_tokens=2048,
                thinking_level="minimal",
                response_mime_type="application/json",
                response_schema=response_schema,
                timeout=45,
            )

        def _dir_oai() -> str:
            content_parts: List[Dict[str, Any]] = [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(s).decode('ascii')}", "detail": "low"}}
                for s in sheets
            ]
            content_parts.append({"type": "text", "text": prompt})
            return Config.call_openai_chat_rest(
                api_key=openai_key,
                model=Config.get_openai_model("main"),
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

        if Config.prefer_gemini():
            if api_key:
                try:
                    raw_json = _dir_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [ReelEditor] Gemini 비전 타임라인 감독 실패(OpenAI 폴백 확인): {gem_err}")
            if not raw_json and openai_key:
                raw_json = _dir_oai()
        else:
            if openai_key:
                try:
                    raw_json = _dir_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [ReelEditor] OpenAI 비전 타임라인 감독 실패(Gemini 폴백): {oai_err}")
            if not raw_json and api_key:
                raw_json = _dir_gem()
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


def _load_recent_reel_hooks(limit: int = 8) -> List[str]:
    """Load recent field/drive reel hook_text & thumbnail_title lines from draft queue to prevent cliché repeats."""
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
        for key in ("hook_text", "thumbnail_title"):
            txt = str(sb.get(key) or "").replace("*", "").strip()
            nk = _norm_reel_ending_key(txt)
            if txt and nk and nk not in seen:
                seen.add(nk)
                out.append(txt)
                if len(out) >= limit:
                    return out
    return out


_STALE_HOOK_CLICHES = (
    "득점 흐름",
    "흐름을 잡다",
    "집중력이 만든 흐름",
    "흐름을 이어",
)

_SPOILER_THUMB_WORDS = (
    "완승",
    "승리",
    "역전승",
    "패배",
    "우승",
    "금메달",
    "은메달",
    "동메달",
    "승부 확정",
    "결승 결과",
    "이겼",
    "졌",
)

_DISRESPECT_WORDS = (
    "굴욕",
    "참교육",
    "발림",
    "털림",
    "바보",
    "허당",
    "멍때림",
    "당함",
    "울음",
    "멘붕",
    "박살",
    "초토화",
    "압살",
    "기절",
    "멍청",
    "비웃",
    "망신",
    "찍소리",
    "개박살",
)

_THUMB_CURIOSITY_POOLS: Dict[str, Tuple[str, ...]] = {
    "axe_kick": (
        "*상단 들어찍기* 과연?!",
        "발이 *머리 위로*... 들어갈까?!",
        "*하늘 찌른* 발차기, 성공할까?!",
        "이 높이 실화?! *결과는?*",
    ),
    "head_kick": (
        "*번개 상단 차기* 꽂힐까?!",
        "피할까? *맞을까?* 초긴장!",
        "*상단 노린* 한 방, 과연?!",
    ),
    "throw_score": (
        "*방족술* 걸렸다! 넘어갈까?!",
        "이거 *버틸까?* 넘어갈까?!",
    ),
    "crouch_spin_kick": (
        "갑자기 *앉더니?!* 반전 기술",
        "*앉아 뒤돌려차기* 통할까?!",
    ),
    "default": (
        "*이 타이밍에?!* 과연 득점은?",
        "눈 깜짝할 사이! *무슨 일이?*",
    ),
}

_THUMB_SUB_TEASER_POOL: Tuple[str, ...] = (
    "과연 이 기술, 들어갔을까?!",
    "피할까? 꽂힐까? 끝까지 확인!",
    "눈 깜짝하면 놓치는 반전 순간!",
    "숨 참게 만드는 결정적 1초!",
    "초등부 실전 대련, 결과는 끝까지!",
)


def _has_thumb_spoiler_or_disrespect(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    if re.search(r"\b\d+\s*:\s*\d+\b", t):
        return True
    if any(w in t for w in _SPOILER_THUMB_WORDS):
        return True
    if any(w in t for w in _DISRESPECT_WORDS):
        return True
    return False


def _sanitize_reel_thumbnail_copy(
    title: str,
    subtitle: str,
    best_tech: str,
    is_axe: bool,
    recent_hooks: Sequence[str] = (),
    memo: str = "",
) -> Tuple[str, str]:
    """Ensure sparring reel thumbnails stay spoiler-free, kid-friendly, playful, respectful, and curiosity-driven."""
    recent_keys = {_norm_reel_ending_key(r) for r in (recent_hooks or []) if r}
    clean_t = sanitize_reel_copy(str(title or "").strip(), strip_emoji=True, event_category="sparring_competition")
    t_plain = clean_t.replace("*", "").strip()
    t_bad = (
        not t_plain
        or _has_thumb_spoiler_or_disrespect(t_plain)
        or any(cl in t_plain for cl in _STALE_HOOK_CLICHES)
        or (_norm_reel_ending_key(t_plain) in recent_keys)
    )
    pool_key = "axe_kick" if (best_tech == "head_kick" and is_axe) else (best_tech if best_tech in _THUMB_CURIOSITY_POOLS else "default")
    t_pool = _THUMB_CURIOSITY_POOLS[pool_key]
    seed = sum(ord(ch) for ch in f"{memo}:{best_tech}:{int(is_axe)}:{len(recent_hooks)}")
    if t_bad:
        picked_t = ""
        for off in range(len(t_pool)):
            cand = t_pool[(seed + off) % len(t_pool)]
            if _norm_reel_ending_key(cand.replace("*", "")) not in recent_keys:
                picked_t = cand
                break
        clean_t = picked_t or t_pool[seed % len(t_pool)]

    clean_s = sanitize_reel_copy(str(subtitle or "").replace("*", "").strip(), strip_emoji=True, event_category="sparring_competition")
    if (not clean_s) or _has_thumb_spoiler_or_disrespect(clean_s) or len(clean_s) > 22:
        clean_s = _THUMB_SUB_TEASER_POOL[seed % len(_THUMB_SUB_TEASER_POOL)]
    return clean_t[:24], clean_s[:22]


def _pick_varied_reel_hook(
    candidate: str,
    recent_hooks: Sequence[str] = (),
    memo: str = "",
    event_category: str = "",
    final_score: Optional[Tuple[int, int]] = None,
    best_tech: str = "",
    hero_kor: str = "",
) -> str:
    """Reject stale '흐름' clichés and recent duplicates; return a punchy match-specific hook."""
    recent_keys = {_norm_reel_ending_key(r) for r in (recent_hooks or []) if r}
    clean_cand = sanitize_reel_copy(str(candidate or "").replace("*", ""), strip_emoji=True, event_category=event_category)
    is_cliche = any(cl in clean_cand for cl in _STALE_HOOK_CLICHES)
    if clean_cand and (not is_cliche) and (_norm_reel_ending_key(clean_cand) not in recent_keys):
        return clean_cand[:22]

    score_str = f"{int(final_score[0])}:{int(final_score[1])}" if (final_score and len(final_score) == 2 and (int(final_score[0]) + int(final_score[1])) > 0) else ""
    who = str(hero_kor or "").strip() or "주인공"
    bt = str(best_tech or "").strip().lower()
    pool: List[str] = []
    if bt == "head_kick":
        pool.extend([
            f"{who}, 상단 정타 작렬!" if not score_str else f"상단 정타로 {score_str} 승부",
            f"한 방으로 뒤집은 {who}",
            "머리 위 찍힌 결정타",
        ])
    elif bt == "throw_score":
        pool.extend([
            f"{who}, 깔끔한 넘기기!" if not score_str else f"넘기기 한 방, {score_str}",
            f"판 흔든 {who}의 넘기기",
        ])
    elif bt == "crouch_spin_kick":
        pool.extend([
            f"{who}, 앉아 뒤돌려차기!",
            "낮게 파고든 결정타",
        ])
    if score_str:
        pool.append(f"{score_str}, 끝까지 집중한 승부")
    pool.extend([
        f"승부 가른 {who}의 한 방",
        f"빈틈 찌른 {who}의 집중력",
        f"매트 위 {who}, 거침없는 공세",
        "눈 깜짝할 새 터진 결정타",
        "끝까지 물러서지 않은 한 판",
    ])
    seed = sum(ord(ch) for ch in f"{memo}:{event_category}:{bt}:{score_str}:{len(recent_hooks)}")
    for offset in range(len(pool)):
        pick = sanitize_reel_copy(pool[(seed + offset) % len(pool)], strip_emoji=True, event_category=event_category)
        if pick and _norm_reel_ending_key(pick) not in recent_keys:
            return pick[:22]
    return sanitize_reel_copy(pool[seed % len(pool)], strip_emoji=True, event_category=event_category)[:22]


    return sanitize_reel_copy(pool[seed % len(pool)], strip_emoji=True, event_category=event_category)[:22]


_SPARRING_ENGAGEMENT_POOLS: Dict[str, Tuple[str, ...]] = {
    "rules_3pt_counter": (
        "합기도 대련에서 한 번의 공격으로 3점이 나오는 순간, 언제일까요? (힌트: 카운터 충격 가산점!) 아시는 분 댓글로 나눠주세요.",
        "합기도 대련 규정에서 카운터로 큰 충격을 주면 기본 점수에 +1점이 더해지는 거 알고 계셨나요? 실제 경기에서 본 경험 있나요?",
        "상대를 잡고 차면 경고, 먼저 놓으면서 차면 인정! 대련 규정 중 가장 헷갈리는 판정 포인트는 무엇이라고 생각하시나요?",
    ),
    "axe_kick": (
        "들어찍기는 언제 차야 가드를 넘길 수 있을까요? 상대 스텝이 멈추는 찰나, 여러분만의 들어찍기 타이밍 노하우가 있나요?",
        "합기도 대련에서 상단 들어찍기를 성공시키려면 거리와 시선 중 무엇이 더 중요할까요? 지도자·선수분들 의견 들려주세요.",
    ),
    "head_kick": (
        "근접전에서 상단 차기(+2점) 각도를 만들 때 어떤 페이크 동작을 쓰시나요? 실전에서 통했던 연결 조합이 궁금합니다.",
        "합기도 대련에서 상단 차기(+2점)를 허용하지 않으려면 가드 높이와 백스텝 중 무엇이 먼저일까요?",
    ),
    "throw_score": (
        "방족술 넘기기(+2점)는 힘으로 드는 것보다 타이밍이 핵심이죠. 상대가 발을 뻗는 순간 어떤 포인트를 가장 먼저 보시나요?",
        "넘기기가 성공으로 인정되려면 착지까지 중심을 잡아야 합니다. 실전에서 가장 안정적인 마무리 자세는 어떤 걸까요?",
    ),
    "crouch_spin_kick": (
        "앉아 뒤돌려차기는 상대가 넘어지거나 손을 바닥에 짚어야 +2점으로 인정됩니다. 피할 때 어떤 대응이 가장 빠를까요?",
        "낮게 파고드는 앉아 뒤돌려차기 타이밍, 미리 읽는 노하우가 있다면 댓글로 공유해 주세요.",
    ),
    "evasion_body": (
        "점수가 팽팽할 때는 공격보다 스텝으로 거리를 지키는 운영이 승부를 가르기도 하죠. 실전에서 중요하게 보는 경기 운영 팁이 있나요?",
        "몸통 발차기 이후 상대의 2점 카운터를 막으려면 다음 동작을 어떻게 가져가는 게 좋을까요?",
    ),
}

_BANNED_ENGAGEMENT_PATTERNS: Tuple[str, ...] = (
    "이 발차기 몇 점",
    "몇 점일까요",
    "구독",
    "좋아요",
    "알림 설정",
    "학부모",
    "상담",
    "원생",
    "등록",
    "테이크다운",
    "태클",
    "암바",
    "초크",
    "KO",
)


def _load_recent_reel_comments(limit: int = 8) -> List[str]:
    """Read recent reel first_comment/engagement lines to avoid consecutive repetition."""
    out: List[str] = []
    cfg_dir = os.path.join(get_app_data_dir(), "config")
    for fn in ("sns_draft_queue.json", "sns_upload_history.json"):
        path = os.path.join(cfg_dir, fn)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            rows = data if isinstance(data, list) else (data.get("history") or data.get("drafts") or [])
            for row in rows[:20]:
                if not isinstance(row, dict):
                    continue
                sb_d = row.get("storyboard") if isinstance(row.get("storyboard"), dict) else {}
                fc = str(sb_d.get("first_comment") or row.get("first_comment") or "").strip()
                if fc and fc not in out:
                    out.append(fc)
                if len(out) >= limit:
                    return out
        except Exception:
            continue
    return out


def _pick_sparring_engagement_question(
    candidate: str = "",
    best_tech: str = "",
    is_axe: bool = False,
    recent_comments: Sequence[str] = (),
    memo: str = "",
) -> str:
    """Validate AI-written Hapkido rule/technique Q&A or rotate an authentic insider fallback."""
    recent_keys = {_norm_reel_ending_key(r) for r in (recent_comments or []) if r}
    clean_cand = sanitize_reel_copy(str(candidate or "").replace("*", ""), strip_emoji=True, event_category="sparring_competition")
    has_question = ("?" in clean_cand) or any(k in clean_cand for k in ("까요", "나요", "신가요", "어떨까요", "의견"))
    has_banned = any(b in clean_cand for b in _BANNED_ENGAGEMENT_PATTERNS)
    if (
        18 <= len(clean_cand) <= 105
        and has_question
        and (not has_banned)
        and (_norm_reel_ending_key(clean_cand) not in recent_keys)
    ):
        return clean_cand

    bt = str(best_tech or "").strip().lower()
    tech_key = "axe_kick" if (bt == "head_kick" and is_axe) else (bt if bt in _SPARRING_ENGAGEMENT_POOLS else "evasion_body")
    combined_pool = list(_SPARRING_ENGAGEMENT_POOLS["rules_3pt_counter"]) + list(_SPARRING_ENGAGEMENT_POOLS[tech_key])
    seed = sum(ord(ch) for ch in f"{memo}:{tech_key}:{len(recent_comments)}")
    for offset in range(len(combined_pool)):
        pick = combined_pool[(seed + offset) % len(combined_pool)]
        if _norm_reel_ending_key(pick) not in recent_keys:
            return pick
    return combined_pool[seed % len(combined_pool)]


def _extract_athlete_badge_from_title_override(title_override: str) -> str:
    """Extract compact '(홍 이서율)' style label from raw title_override like '홍(이서율) 하이라이트'."""
    raw = str(title_override or "").strip()
    if not raw:
        return ""
    raw = re.sub(r"하이라이트(?:동?영상|클립)?", "", raw).strip()
    raw = re.sub(r"(홍|청)\s*\(\s*([가-힣]{2,4})\s*\)", r"\1 \2", raw)
    raw = re.sub(r"\s{2,}", " ", raw).strip(" -_·()")
    if len(raw) > 18:
        m = re.search(r"(홍|청)\s+[가-힣]{2,4}", raw)
        if m:
            raw = m.group(0)
    return raw


def _compose_viral_sparring_title(
    ai_title: str,
    title_override: str,
    hook_text: str = "",
    best_tech: str = "",
    is_axe: bool = False,
    hero_lost: bool = False,
) -> str:
    """Build a click-worthy scene/curiosity SNS title with compact athlete tag at the end."""
    badge = _extract_athlete_badge_from_title_override(title_override)
    core_name = ""
    m_name = re.search(r"([가-힣]{2,4})$", badge)
    if m_name and m_name.group(1) not in ("홍선수", "청선수", "결승", "예선", "대회", "대련"):
        core_name = m_name.group(1)

    t_clean = sanitize_reel_copy(str(ai_title or "").replace("#Shorts", "").replace("*", ""), strip_emoji=True, event_category="sparring_competition")
    t_clean = re.sub(r"\b\d{1,2}\s*:\s*\d{1,2}\b", "", t_clean)
    t_clean = re.sub(r"(?:완승|역전승|콜드승|승리)\b", "명승부" if hero_lost else "", t_clean)
    t_clean = re.sub(r"하이라이트(?:동?영상|클립)?", "", t_clean)
    t_clean = re.sub(r"\s{2,}", " ", t_clean).strip(" -_·()")

    raw_ovr_low = re.sub(r"\s+", "", str(title_override or "").lower())
    t_low = re.sub(r"\s+", "", t_clean.lower())
    is_generic_or_raw = (
        len(t_clean) < 10
        or t_low == raw_ovr_low
        or t_clean.startswith("매트 위의 결정적 한 수")
        or any(bad in t_clean for bad in _BANNED_ENGAGEMENT_PATTERNS)
    )
    if is_generic_or_raw:
        bt = str(best_tech or "").strip().lower()
        if bt == "head_kick" and is_axe:
            t_clean = "머리 위로 찍힌 한 방, 합기도 상단 들어찍기"
        elif bt == "head_kick":
            t_clean = "빈틈 0.2초, 상단 차기로 뒤집은 합기도 대련"
        elif bt == "throw_score":
            t_clean = "중심을 무너뜨린 방족술 넘기기, 합기도 대련"
        elif bt == "crouch_spin_kick":
            t_clean = "낮게 파고든 앉아 뒤돌려차기, 합기도 대련"
        else:
            hk = sanitize_reel_copy(str(hook_text or "").replace("*", ""), strip_emoji=True, event_category="sparring_competition")
            t_clean = f"{hk}, 합기도 대련" if hk and len(hk) >= 6 else "눈 깜짝할 새 터진 합기도 실전 대련"

    if badge and ((not core_name) or (core_name not in t_clean)):
        suffix = f" ({badge})"
        max_head = max(12, 58 - len(suffix))
        if len(t_clean) > max_head:
            t_clean = t_clean[:max_head].rstrip(" ,·-")
        return f"{t_clean}{suffix}"
    return t_clean[:58]


_SCENE_CAPTION_ROTATION: Dict[str, Tuple[str, ...]] = {
    "body_kick": (
        "빈틈 찌른 몸통 정타!",
        "정확한 카운터 적중!",
        "빠른 몸통 발차기!",
        "기선 제압 선제타!",
        "흔들림 없는 연속 타격!",
    ),
    "head_kick": (
        "번개 상단 차기 적중!",
        "높이 올라간 결정타!",
        "상단 정타로 +2점!",
    ),
    "axe_kick": (
        "상단 들어찍기 적중!",
        "내려찍기 +2점 작렬!",
        "머리 위 찍힌 한 방!",
    ),
    "throw_score": (
        "완벽한 넘기기 적중!",
        "판 흔든 방족술 넘기기!",
        "끝까지 밀어붙인 넘기기!",
    ),
    "crouch_spin_kick": (
        "앉아 뒤돌려차기 적중!",
        "낮게 파고든 2점 한 방!",
    ),
    "score_2pt": (
        "승부 가른 결정적 +2점!",
        "흐름 바꾼 시원한 한 방!",
    ),
    "evasion_dodge": (
        "침착한 거리 회피!",
        "상대 공격을 읽은 스텝!",
        "흔들림 없는 방어 감각!",
        "완벽한 타이밍 회피!",
    ),
    "attack_pressure": (
        "과감한 선제 공격!",
        "거리를 좁히는 공세!",
        "기세를 잡는 공격 압박!",
        "매트 위 집중된 대치!",
    ),
}


def _resolve_safe_scene_caption(
    cut: Dict[str, Any],
    ai_cap: str,
    verified_cap: str,
    used_caps: set,
    allow_breathing_empty: bool,
    hero_kor: str = "",
) -> str:
    """Prefer lively fact-consistent AI captions over monotonous verified tags while blocking hallucinations & duplicates."""
    ovr = str(cut.get("caption_override") or "").strip()
    if ovr:
        used_caps.add(_norm_reel_ending_key(ovr))
        return ovr

    pts_v = int(cut.get("max_single_strike_pts") or cut.get("points") or 0)
    s_type = str(cut.get("primary_strike_type") or cut.get("action_tag") or "").strip().lower()
    is_cer = bool(cut.get("is_ceremony"))
    raw_hint = f"{str(cut.get('caption_hint_ko') or '')} {str(cut.get('reason_ko') or '')}"
    is_axe = (s_type == "head_kick") and any(k in raw_hint for k in ("들어찍", "내려찍", "찍기", "axe"))

    clean_ai = sanitize_reel_copy(str(ai_cap or "").strip(), strip_emoji=True, event_category="sparring_competition")
    if not clean_ai:
        if allow_breathing_empty and (not is_cer) and pts_v < 2 and ("" not in used_caps):
            used_caps.add("")
            return ""
        cand_fb = verified_cap
    else:
        bad_mismatch = False
        if s_type in ("evasion_dodge", "attack_pressure") and pts_v == 0:
            if any(k in clean_ai for k in ("+2점", "2점", "+1점", "1점", "득점", "적중", "상단", "넘기기", "뒤돌려")):
                bad_mismatch = True
        elif s_type == "body_kick" and pts_v < 2:
            if any(k in clean_ai for k in ("상단", "헤드기어", "2점", "+2", "+1점", "1점", "들어찍", "내려찍", "넘기", "뒤돌려")):
                bad_mismatch = True
        elif pts_v < 2 and ("+1점" in clean_ai or "1점" in clean_ai):
            bad_mismatch = True
        elif s_type == "head_kick":
            if any(k in clean_ai for k in ("몸통", "넘기", "메치", "헤드기어")):
                bad_mismatch = True
        elif s_type == "throw_score":
            if any(k in clean_ai for k in ("상단", "헤드기어", "발차기")):
                bad_mismatch = True
        elif s_type == "crouch_spin_kick":
            if any(k in clean_ai for k in ("헤드기어", "상단", "걸기", "낮은 자세")):
                bad_mismatch = True
        if any(k in clean_ai for k in ("되돌리기", "되감기", "슬로우", "다시보기", "리플레이", "확인 불가", "테이크다운", "태클", "KO")):
            bad_mismatch = True
        nk_ai = _norm_reel_ending_key(clean_ai)
        cand_fb = clean_ai if (not bad_mismatch and nk_ai and nk_ai not in used_caps) else verified_cap

    cand_clean = sanitize_reel_copy(str(cand_fb or "").strip(), strip_emoji=True, event_category="sparring_competition")
    if pts_v < 2 and ("+1점" in cand_clean or "1점" in cand_clean):
        cand_clean = re.sub(r"\s{2,}", " ", cand_clean.replace("+1점", "").replace("1점", "")).strip()
    nk_c = _norm_reel_ending_key(cand_clean)
    if cand_clean and nk_c not in used_caps:
        used_caps.add(nk_c)
        return cand_clean

    pool_key = "axe_kick" if is_axe else s_type
    rot_pool = _SCENE_CAPTION_ROTATION.get(pool_key)
    if rot_pool and not is_cer:
        for alt in rot_pool:
            nk_a = _norm_reel_ending_key(alt)
            if nk_a not in used_caps:
                used_caps.add(nk_a)
                return alt
    if cand_clean:
        used_caps.add(nk_c)
    return cand_clean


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
    hook_clean = sanitize_reel_copy(hook, strip_emoji=True)
    return {
        "preset": preset,
        "hook_text": hook_clean,
        "thumbnail_title": hook_clean,
        "thumbnail_subtitle": "과연 이 기술, 들어갔을까?!",
        "scene_captions": [sanitize_reel_copy(c, strip_emoji=True) for c in scene_caps],
        "ending_text": _pick_varied_reel_ending(
            spec=spec,
            memo=clean_memo,
            recent_endings=recent_endings,
            event_category=event_category,
        ),
        "engagement_comment": "",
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
    final_score_line = ""
    for ci, cut in enumerate(cut_plan):
        tag = str(cut.get("primary_strike_type") or cut.get("action_tag") or "").strip()
        pts_d = int(cut.get("max_single_strike_pts") or cut.get("points") or 0)
        reason = str(cut.get("reason_ko") or "").strip()
        hint = str(cut.get("caption_hint_ko") or "").strip()
        if not final_score_line and isinstance(cut.get("final_score"), (tuple, list)) and len(cut["final_score"]) == 2:
            fs0, fs1 = int(cut["final_score"][0]), int(cut["final_score"][1])
            if fs0 + fs1 > 0:
                w_lbl = "승리" if cut.get("hero_won") is True else ("투혼" if cut.get("hero_won") is False else "경기 종료")
                final_score_line = f"최종 점수: {fs0}:{fs1} ({w_lbl})\n"
        if tag or reason or hint:
            pts_tag = f" +{pts_d}pt" if pts_d > 0 else ""
            cut_detail_lines.append(
                f"  - 컷 {ci + 1}: [{tag or 'action'}{pts_tag}] {reason or ''} (검수힌트: {hint or '없음'})"
            )
    cut_details_block = (
        f"\n[컷별 실제 검증된 핵심 동작 (반드시 이 사실 범위 안에서만 자막·썸네일 작성)]\n{final_score_line}"
        + "\n".join(cut_detail_lines) + "\n"
        if (cut_detail_lines or final_score_line)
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
    recent_hooks = _load_recent_reel_hooks(limit=8)
    recent_hooks_note = (
        f" 최근 사용한 아래 상단 문구/썸네일 제목도 절대 재사용하지 마라: {', '.join(repr(x) for x in recent_hooks[:5])}."
        if recent_hooks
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
        "3. 자막 스타일 (판박이 반복 금지!):\n"
        f"   - thumbnail_title: 클릭을 부르는 궁금증 유발 릴스 커버 제목 1줄 (8~16자). 핵심 단어 1곳만 *별표*로 강조. 결과 스포일러 절대 금지('9:4', '완승', '승리', '역전승' 등 점수·승패는 엔딩에만 사용). 아이들이 보는 명랑·유쾌한 스포츠 만화 톤으로 작성(예: '*상단 들어찍기* 과연?!', '발이 *머리 위로*... 들어갈까?!', '이거 *버틸까?* 넘어갈까?!'). 단, 상대 선수를 비하하거나 조롱하는 표현(굴욕, 참교육, 발림, 털림, 바보, 허당, 멘붕, 박살 등) 절대 금지!{recent_hooks_note}\n"
        "   - thumbnail_subtitle: 썸네일 하단 보조 티저 1줄 (10~20자, 결과 스포일러·상대 비하 절대 금지. 예: '피할까? 꽂힐까? 끝까지 확인!', '눈 깜짝하면 놓치는 반전 순간!', '과연 이 기술, 들어갔을까?!').\n"
        f"   - hook_text: 영상 첫 2초 시선 고정 1줄 (8~16자, thumbnail_title 및 scene_captions[0]과 단어·표현이 겹치지 않게). '득점 흐름', '흐름을 잡다', '집중력이 만든' 같은 뻔한 클리셰 절대 금지.{recent_hooks_note}\n"
        "   - scene_captions: 정확히 컷 수와 같은 길이 배열. 각 0~14자. '홍 OOO 몸통 발차기!'처럼 선수명+기술명만 단순 반복하지 말고, 선취점/빈틈 공략/카운터/결정타/쐐기골처럼 경기 전개에 따라 리듬감 있고 다르게 작성해라. 1점 body_kick을 '상단'이나 '+2점'으로 부풀리지 말고, 몸통 차기 자막에는 '+1점'이나 '1점' 같은 점수 표기를 쓰지 마라(점수 표기는 결정적 +2점 하이라이트에만 사용). 확실히 검증된 기술명만 써라. 액션이 돋보여야 할 1컷은 빈 문자열 \"\"로 비워 화면이 숨 쉬게 해도 된다. '다시보기', '리플레이', '되돌리기', '되감기', '슬로우' 같은 재방송·편집 용어는 절대 쓰지 마라 (다시보기 자막은 시스템이 슬로우 리플레이 컷에만 자동 부착함).\n"
        f"   - ending_text: 마지막 1.5초 시그니처 1줄 (10~18자). 이번 영상의 실제 경기·수련 분위기를 담아 매번 새롭게 작성해라(똑같은 문구 반복 금지, 유치한 표현 금지).{recent_endings_note}\n"
        "   - title: 시청자가 클릭할 수밖에 없는 장면·호기심 중심 제목 1줄 (14~32자, #Shorts 붙이지 마라). '홍(이서율) 하이라이트' 같은 파일명 제목·점수 스포일러(9:4/완승/승리)·상대 비하·MMA 용어 절대 금지! (예: '머리 위로 찍힌 한 방, 합기도 상단 들어찍기', '중심을 무너뜨린 방족술 넘기기 순간')\n"
        "   - engagement_comment: 대련 규정·운영·기술 타이밍으로 진짜 소통을 부르는 질문 1~2문장 (20~85자). 예: '합기도 대련에서 한 번의 공격으로 3점이 나오는 순간(카운터 충격 +1점) 아시나요?', '들어찍기는 언제 차야 가드를 넘길 수 있을까요? 여러분만의 타이밍 노하우가 궁금합니다.' — '이 발차기 몇 점일까요?' 같은 단순/유치한 질문·구독/좋아요 구걸·학부모/홍보 멘트 절대 금지!\n"
        "   - caption: 인스타/페북 피드 본문 2~3줄 (지도자가 현장의 에너지와 결정적 순간을 담백하게 기록하는 톤)\n"
        "   - hashtags: 6~8개 한국어 태그 (# 제외, '학부모'·'테이크다운' 포함 금지)"
    )

    response_schema = {
        "type": "OBJECT",
        "properties": {
            "preset": {"type": "STRING", "enum": ["action_match", "kids_play", "growth_warm"]},
            "hook_text": {"type": "STRING"},
            "thumbnail_title": {"type": "STRING"},
            "thumbnail_subtitle": {"type": "STRING"},
            "scene_captions": {"type": "ARRAY", "items": {"type": "STRING"}},
            "ending_text": {"type": "STRING"},
            "title": {"type": "STRING"},
            "engagement_comment": {"type": "STRING"},
            "caption": {"type": "STRING"},
            "hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["preset", "hook_text", "thumbnail_title", "thumbnail_subtitle", "scene_captions", "ending_text", "title", "engagement_comment", "caption", "hashtags"],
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
        used_copy_model = ""

        def _copy_gem() -> str:
            nonlocal used_copy_model
            m_id = Config.get_gemini_model_for_tier("main")
            res = Config.call_gemini_rest(
                api_key=api_key,
                model=m_id,
                user_parts=parts,
                temperature=0.45,
                max_output_tokens=2048,
                thinking_level="minimal",
                response_mime_type="application/json",
                response_schema=response_schema,
                timeout=45,
            )
            used_copy_model = m_id
            return res

        def _copy_oai() -> str:
            nonlocal used_copy_model
            m_id = Config.get_openai_model("main")
            content_parts: List[Dict[str, Any]] = [
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(f).decode('ascii')}", "detail": "low"}}
                for f in frames
            ]
            content_parts.append({"type": "text", "text": prompt})
            res = Config.call_openai_chat_rest(
                api_key=openai_key,
                model=m_id,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Return ONLY a valid JSON object with exact keys: "
                            "preset ('action_match'|'kids_play'|'growth_warm'), "
                            "hook_text (string), thumbnail_title (string), thumbnail_subtitle (string), scene_captions (list of strings), "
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
                timeout=45,
            )
            used_copy_model = m_id
            return res

        if Config.prefer_gemini():
            if api_key:
                try:
                    raw_json = _copy_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [ReelEditor] Gemini 릴스 카피 실패(OpenAI 폴백 확인): {gem_err}")
            if not raw_json and openai_key:
                raw_json = _copy_oai()
        else:
            if openai_key:
                try:
                    raw_json = _copy_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [ReelEditor] OpenAI 릴스 카피 실패(Gemini 폴백): {oai_err}")
            if not raw_json and api_key:
                raw_json = _copy_gem()
        if not raw_json:
            return fallback
        if used_copy_model:
            print(f"[Step 2] [ReelEditor] 릴스 카피 응답 모델: {used_copy_model}")
        parsed = json.loads(_strip_json_fences(raw_json))
        if not isinstance(parsed, dict):
            return fallback

        det_preset = str(parsed.get("preset") or "").strip()
        final_preset = forced_preset or (det_preset if det_preset in REEL_PRESET_SPECS else fallback_preset)
        fb_for_preset = _fallback_reel_copy(n_cuts, final_preset, memo=memo, event_category=event_category)
        san_cat = "sparring_competition" if (eff_cat == "sparring_competition" or final_preset == "action_match") else ""

        hook = sanitize_reel_copy(str(parsed.get("hook_text") or ""), strip_emoji=True, event_category=san_cat) or fb_for_preset["hook_text"]
        thumb_title = sanitize_reel_copy(str(parsed.get("thumbnail_title") or ""), strip_emoji=True, event_category=san_cat) or hook
        thumb_subtitle = sanitize_reel_copy(str(parsed.get("thumbnail_subtitle") or "").replace("*", ""), strip_emoji=True, event_category=san_cat)
        spec_for_pick = REEL_EVENT_CATEGORIES.get(eff_cat) or REEL_PRESET_SPECS.get(final_preset)
        ending = _pick_varied_reel_ending(
            spec=spec_for_pick,
            memo=memo,
            recent_endings=recent_endings,
            candidate=str(parsed.get("ending_text") or ""),
            event_category=san_cat,
        )
        title = sanitize_reel_copy(str(parsed.get("title") or "").replace("#Shorts", ""), strip_emoji=True, event_category=san_cat) or fb_for_preset["title"]
        eng_cmt = sanitize_reel_copy(str(parsed.get("engagement_comment") or "").replace("*", ""), strip_emoji=True, event_category=san_cat)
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
            "thumbnail_title": thumb_title[:24],
            "thumbnail_subtitle": thumb_subtitle[:22],
            "scene_captions": caps,
            "ending_text": ending[:24],
            "engagement_comment": eng_cmt[:105],
            "title": title[:58],
            "caption": feed_cap,
            "hashtags": clean_tags[:8],
        }
    except Exception as ex:
        print(f"[Step 2] [ReelEditor] Gemini Vision 연출 폴백 사용: {ex}")
        return fallback


def pick_climax_thumbnail_frame_with_vision(
    video_path: str,
    impact_sec: float,
    focus_athlete: str = "blue",
    technique_hint: str = "",
    caption_hint: str = "",
    focus_x: float = 0.5,
    focus_y: float = 0.55,
    video_zoom: float = 1.45,
    track_points: Optional[Sequence[Sequence[float]]] = None,
    clip_start_sec: float = 0.0,
    use_ai: bool = True,
) -> Optional[float]:
    """Sample 12 high-FPS zoomed frames around impact_sec and ask Vision AI for the peak pre-impact cover frame."""
    if not use_ai or not video_path or not os.path.isfile(video_path):
        return None
    try:
        imp_t = float(impact_sec or 0.0)
    except (TypeError, ValueError):
        return None
    if imp_t <= 0.1:
        return None

    try:
        from config.config import Config

        api_key = Config.get_env_setting("GEMINI_API_KEY", "")
        openai_key = Config.get_env_setting("OPENAI_API_KEY", "")
        if not api_key and not openai_key:
            return None

        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return None
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            video_dur = (n_frames / fps) if n_frames > 0 else 0.0
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if w < 64 or h < 64:
                return None

            t_lo = max(0.0, imp_t - 0.44)
            t_hi = imp_t + 0.16
            if video_dur > 0.5:
                t_hi = min(video_dur - 0.05, t_hi)
            if t_hi <= t_lo + 0.04:
                t_lo = max(0.0, t_hi - 0.50)

            num_samples = 12
            sampled_times = [
                round(t_lo + (t_hi - t_lo) * (i / float(num_samples - 1)), 3)
                for i in range(num_samples)
            ]

            def _interp_track(t_abs: float) -> Tuple[float, float]:
                if not track_points:
                    return float(focus_x or 0.5), float(focus_y or 0.55)
                pts: List[Tuple[float, float, float]] = []
                for pt in track_points:
                    if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                        try:
                            pts.append((float(pt[0]), float(pt[1]), float(pt[2])))
                        except (TypeError, ValueError):
                            continue
                if not pts:
                    return float(focus_x or 0.5), float(focus_y or 0.55)
                pts.sort(key=lambda x: x[0])
                t_rel = max(0.0, float(t_abs) - float(clip_start_sec or 0.0))
                if t_rel <= pts[0][0]:
                    return pts[0][1], pts[0][2]
                if t_rel >= pts[-1][0]:
                    return pts[-1][1], pts[-1][2]
                for idx_p in range(len(pts) - 1):
                    t0, x0, y0 = pts[idx_p]
                    t1, x1, y1 = pts[idx_p + 1]
                    if t0 <= t_rel <= t1:
                        frac = (t_rel - t0) / max(1e-6, t1 - t0)
                        return x0 + (x1 - x0) * frac, y0 + (y1 - y0) * frac
                return float(focus_x or 0.5), float(focus_y or 0.55)

            eff_z = max(1.35, min(2.05, float(video_zoom or 1.45)))
            crop_h = min(h, max(120, int(round(h / eff_z))))
            crop_w = min(w, max(160, int(round(crop_h * 4.0 / 3.0))))
            if crop_w == w and crop_h > int(round(w * 3.0 / 4.0)):
                crop_h = max(90, int(round(w * 3.0 / 4.0)))

            cell_w, cell_h = 400, 300
            cols, rows = 4, 3
            grid = np.zeros((cell_h * rows, cell_w * cols, 3), dtype=np.uint8)

            for i, t_s in enumerate(sampled_times):
                f_idx = max(0, int(round(t_s * fps)))
                if n_frames > 0:
                    f_idx = min(n_frames - 1, f_idx)
                cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                fx_i, fy_i = _interp_track(t_s)
                cx_px = int(round(max(0.05, min(0.95, fx_i)) * w))
                cy_px = int(round(max(0.05, min(0.95, fy_i - 0.04)) * h))
                x0 = max(0, min(w - crop_w, cx_px - crop_w // 2))
                y0 = max(0, min(h - crop_h, cy_px - crop_h // 2))
                crop = frame[y0 : y0 + crop_h, x0 : x0 + crop_w]
                if crop.size == 0:
                    continue
                interp = cv2.INTER_AREA if (crop_w > cell_w or crop_h > cell_h) else cv2.INTER_CUBIC
                tile = cv2.resize(crop, (cell_w, cell_h), interpolation=interp)
                label = f"F{i + 1} {t_s:.2f}s"
                cv2.putText(tile, label, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (0, 0, 0), 5, cv2.LINE_AA)
                cv2.putText(tile, label, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (0, 235, 255), 2, cv2.LINE_AA)
                r_i = i // cols
                c_i = i % cols
                grid[r_i * cell_h : (r_i + 1) * cell_h, c_i * cell_w : (c_i + 1) * cell_w] = tile
        finally:
            cap.release()

        ok_enc, jpg_buf = cv2.imencode(".jpg", grid, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
        if not ok_enc:
            return None
        b64_grid = base64.b64encode(jpg_buf.tobytes()).decode("ascii")

        norm_focus = str(focus_athlete or "blue").strip().lower()
        hero_desc = "RED (빨간 호구·헤드기어)" if norm_focus == "red" else "BLUE (파란 호구·헤드기어)"
        prompt = (
            "You are a viral Korean Hapkido (합기도) Shorts/Reels thumbnail director inspecting a 4x3 grid of 12 zoomed consecutive frames "
            "(F1 to F12, ~0.05s apart) around a decisive scoring attack.\n"
            f"HERO athlete is {hero_desc}.\n"
            f"Technique hint: {technique_hint.strip() or 'auto'} / Caption hint: {caption_hint.strip() or 'none'}.\n\n"
            "Pick the SINGLE most viral, suspenseful cover frame (`best_frame_index` 1..12) showing PEAK HEIGHT / RIGHT BEFORE IMPACT (맞기 바로 직전):\n"
            "- For `head_kick` / `들어찍기` / `내려찍기` / `상단`: MUST pick the frame where HERO's kicking foot is RAISED HIGHEST IN THE AIR "
            "(near or above opponent's headgear) right BEFORE striking or chopping down! "
            "NEVER pick an early low knee-lift windup AND NEVER pick a late follow-through where the kicking leg has already dropped back down to chest/waist level!\n"
            "- For `throw_score` (`넘기기`): pick the frame where opponent is lifted/tilted highest mid-air right before landing on the mat.\n"
            "- For `crouch_spin_kick` (`앉아 뒤돌려차기`): pick peak spinning sweep extension right as opponent loses balance.\n"
            "- For `body_kick` (`몸통 차기`): pick full kicking-leg extension milliseconds before/at chest hogu contact.\n"
            "- Avoid frames where a referee blocks HERO or the kicking leg is invisible/blurred.\n\n"
            "Return ONLY valid JSON:\n"
            "{\"best_frame_index\": <int 1..12>, \"reason_ko\": \"<short Korean reason>\"}"
        )

        used_model = ""
        raw_txt = ""

        def _pick_gem() -> str:
            nonlocal used_model
            m_id = Config.get_gemini_model_for_tier("high")
            res = Config.call_gemini_rest(
                api_key=api_key,
                model=m_id,
                user_parts=[
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_grid}},
                    {"text": prompt},
                ],
                temperature=0.0,
                max_output_tokens=1536,
                thinking_level="low",
                response_mime_type="application/json",
                timeout=45,
            )
            used_model = m_id
            return res

        def _pick_oai() -> str:
            nonlocal used_model
            m_id = Config.get_openai_model("high")
            res = Config.call_openai_chat_rest(
                api_key=openai_key,
                model=m_id,
                messages=[
                    {"role": "system", "content": "Return ONLY valid JSON."},
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_grid}", "detail": "high"}},
                            {"type": "text", "text": prompt},
                        ],
                    },
                ],
                max_tokens=400,
                temperature=0.0,
                reasoning_effort="low",
                response_format={"type": "json_object"},
                prompt_cache_key="lion_reel_thumb_pick",
                timeout=45,
            )
            used_model = m_id
            return res

        if Config.prefer_gemini():
            if api_key:
                try:
                    raw_txt = _pick_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [ReelEditor] 썸네일 피크 프레임 Gemini 실패(OpenAI 폴백 확인): {gem_err}")
            if not raw_txt and openai_key:
                try:
                    raw_txt = _pick_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [ReelEditor] 썸네일 피크 프레임 OpenAI 실패: {oai_err}")
        else:
            if openai_key:
                try:
                    raw_txt = _pick_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [ReelEditor] 썸네일 피크 프레임 OpenAI 실패(Gemini 폴백 확인): {oai_err}")
            if not raw_txt and api_key:
                try:
                    raw_txt = _pick_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [ReelEditor] 썸네일 피크 프레임 Gemini 실패: {gem_err}")

        if not raw_txt:
            return None
        parsed = json.loads(_strip_json_fences(raw_txt))
        if not isinstance(parsed, dict):
            return None
        best_idx = int(parsed.get("best_frame_index") or 0)
        if not (1 <= best_idx <= len(sampled_times)):
            return None
        chosen_t = round(sampled_times[best_idx - 1], 3)
        reason_ko = str(parsed.get("reason_ko") or "").strip()
        print(
            f"[Step 2] [ReelEditor] 썸네일 피크 프레임 선정({used_model}): "
            f"F{best_idx} ({chosen_t:.3f}s) — {reason_ko}"
        )
        return chosen_t
    except Exception as ex:
        print(f"[Step 2] [ReelEditor] 썸네일 피크 프레임 선정 건너뜀: {ex}")
        return None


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
    enable_impact_zoom: Optional[bool] = None,
    auto_highlights_mode: bool = False,
    strike_first_model_mode: str = "auto",
) -> ShortsStoryboard:
    """Build a pro-grade Instagram/Facebook Field Reel storyboard with Native Video Director & finish snapshot."""
    eff_impact_zoom = bool(show_score_popups) if enable_impact_zoom is None else bool(enable_impact_zoom)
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
                    max_picks=14,
                    use_ai=use_ai,
                    focus_athlete=focus_athlete,
                    strike_first_model_mode=strike_first_model_mode,
                    auto_scoreboard_prescan=True,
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
                    is_match_nv = (detected_category == "sparring_competition" or initial_preset == "action_match")
                    if is_match_nv and v_dur >= 25.0:
                        from modules.sns.storage_cleanup import extract_athlete_name_for_archive

                        ath_name_hint = extract_athlete_name_for_archive(
                            title=title_override or memo,
                            source_files=vid_only,
                        )
                        vision_cuts = _refine_and_verify_match_highlights(
                            video_path=v_p,
                            raw_highlights=nv_dir["highlights"],
                            total_dur=v_dur,
                            focus_athlete=focus_athlete,
                            use_ai=use_ai,
                            use_vision=use_vision,
                            window_start=window_start,
                            window_end=window_end,
                            max_keep=8,
                            athlete_name=ath_name_hint,
                            pre_sb_scan=nv_dir.get("sb_scan"),
                            faceoff_candidates=nv_dir.get("faceoff_candidates"),
                        )
                    if not vision_cuts:
                        seg_d0 = round((min_d0 + max_d0) * 0.5, 2)
                        desired_n = max(4, min(7 if is_match_nv else 6, int(round(video_budget_sec / seg_d0))))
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
                        for c in vision_cuts:
                            cur_d = float(c.get("duration") or 2.6)
                            min_cap = 1.25 if c.get("hard_end_sec") is not None else 1.8
                            c_stype = str(c.get("primary_strike_type") or c.get("action_tag") or "").lower()
                            max_cap = 5.6 if c.get("is_combo_cut") else (4.2 if c_stype in ("throw_score", "crouch_spin_kick") else 3.6)
                            cap_d = round(max(min_cap, min(max_cap, cur_d)), 2)
                            if c.get("hard_end_sec") is not None:
                                try:
                                    he_lim = float(c["hard_end_sec"]) - float(c["start_sec"])
                                    if he_lim >= 0.85:
                                        cap_d = round(min(cap_d, he_lim), 2)
                                except (TypeError, ValueError):
                                    pass
                            vd = float(c.get("video_duration") or 0.0)
                            if vd > 0.5:
                                cap_d = round(min(cap_d, max(1.0, vd - float(c["start_sec"]))), 2)
                            c["duration"] = max(0.85 if c.get("hard_end_sec") is not None else 1.4, cap_d)
                            if is_match_nv and not c.get("is_ceremony"):
                                c["speed_factor"] = 1.0
                            elif c.get("is_ceremony"):
                                c["speed_factor"] = 1.0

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

    # Rule A: When >=2 +2pt highlights exist (with slow-mo replays), keep ALL +2pt highlights
    # and omit 1-2 lower-priority body-kick cuts so the final rendered MP4 (including cover pad + snapshot) stays <=25.0s.
    is_tournament_pre = (detected_category == "sparring_competition" or initial_preset == "action_match")
    norm_focus_pre = str(focus_athlete or "").strip().lower()
    is_auto_pre = (not bool(preselected_cuts)) or bool(auto_highlights_mode)
    if is_tournament_pre and is_auto_pre and norm_focus_pre in ("blue", "red") and cut_plan:
        def _estimate_sparring_final_dur(plan_list: Sequence[Dict[str, Any]]) -> float:
            est_s = 0.0
            rep_cnt = 0
            for c_e in plan_list:
                d_e = float(c_e.get("duration") or 2.4)
                st_e = float(c_e.get("start_sec") or 0.0)
                if _is_2pt_highlight_cut(c_e) and rep_cnt < 3:
                    rep_cnt += 1
                    t_e = str(c_e.get("primary_strike_type") or c_e.get("action_tag") or "").strip().lower()
                    if t_e == "head_kick":
                        imp_e = float(c_e.get("impact_sec") or (st_e + d_e * 0.5))
                        live_e = min(d_e, max(1.85, (imp_e - st_e) + 0.80))
                        est_s += live_e + 4.75
                    else:
                        est_s += d_e + 4.05
                else:
                    est_s += d_e
            if include_finish_snapshot:
                est_s += 2.20
            est_scenes_cnt = len(plan_list) + rep_cnt * 2 + (1 if include_finish_snapshot else 0)
            if est_scenes_cnt >= 2:
                est_s += 1.72
            return est_s

        two_pt_indices = [i for i, c in enumerate(cut_plan) if _is_2pt_highlight_cut(c)]
        if len(two_pt_indices) >= 2 and _estimate_sparring_final_dur(cut_plan) > 24.60:
            primary_vid_path = str(cut_plan[two_pt_indices[0]].get("media_path") or "")
            first_2pt_st = float(cut_plan[two_pt_indices[0]].get("start_sec") or 0.0)
            while _estimate_sparring_final_dur(cut_plan) > 24.60:
                prunable_indices = [
                    i for i, c in enumerate(cut_plan)
                    if (not _is_2pt_highlight_cut(c))
                    and (not bool(c.get("is_ceremony")))
                    and str(c.get("media_path") or "") == primary_vid_path
                ]
                if not prunable_indices:
                    break
                earliest_clean_before_2pt = min(
                    (
                        i for i in prunable_indices
                        if float(cut_plan[i].get("start_sec") or 0.0) < first_2pt_st
                        and cut_plan[i].get("hard_end_sec") is None
                    ),
                    key=lambda idx_b: float(cut_plan[idx_b].get("start_sec") or 0.0),
                    default=None,
                )

                def _keep_priority(idx_p: int) -> Tuple[int, int, int, int, float]:
                    c_p = cut_plan[idx_p]
                    sb_ok = 1 if int(c_p.get("sb_corroborated_pts") or 0) > 0 else 0
                    clean_tail = 1 if c_p.get("hard_end_sec") is None else 0
                    is_opener = 1 if idx_p == earliest_clean_before_2pt else 0
                    imp_s = int(c_p.get("impact_score") or 7)
                    dur_ok = round(min(2.8, float(c_p.get("duration") or 2.0)), 2)
                    return (sb_ok, clean_tail, is_opener, imp_s, dur_ok)

                drop_idx = min(prunable_indices, key=_keep_priority)
                dropped_c = cut_plan.pop(drop_idx)
                dropped_st = float(dropped_c.get("start_sec") or 0.0)
                print(
                    f"[Step 2] [ReelEditor] +2점 하이라이트 {len(two_pt_indices)}건 보존·25초 이내 유지 위해 "
                    f"일반/몸통 컷 1건 생략 ({dropped_st:.1f}s) -> 예상 {_estimate_sparring_final_dur(cut_plan):.1f}s"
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
    inserted_replay_count = 0
    is_auto_mode = (not bool(preselected_cuts)) or bool(auto_highlights_mode)
    est_base_total = sum(float(c.get("duration") or 2.4) for c in cut_plan) + (2.0 if include_finish_snapshot else 0.0)
    scene_hard_bounds: Dict[int, Tuple[Optional[float], Optional[float]]] = {}
    scene_protected_tail: set = set()
    used_scene_caps: set = set()
    allow_breathing_empty = any(bool(str(c_s or "").strip()) for c_s in caps)
    for idx, cut in enumerate(cut_plan):
        verified_cap = str(cut.get("caption_hint_ko") or "").strip() if cut.get("caption_verified") else ""
        ai_cap_cur = str(caps[idx]).strip() if idx < len(caps) else ""
        cap_txt = _resolve_safe_scene_caption(
            cut=cut,
            ai_cap=ai_cap_cur,
            verified_cap=verified_cap,
            used_caps=used_scene_caps,
            allow_breathing_empty=allow_breathing_empty,
            hero_kor=str(cut.get("hero_label") or ""),
        )
        if cut["media_type"] == "video":
            last_video_path = str(cut["media_path"])
            last_video_cut = cut

        v_zoom = float(cut.get("video_zoom") or 1.0)
        v_fx = float(cut.get("video_focus_x") or 0.5)
        v_fy = float(cut.get("video_focus_y") or 0.5)
        v_framing = str(cut.get("framing_mode") or "").strip().lower()
        v_track_pts: List[List[float]] = list(cut.get("track_points") or [])
        pop_txt = str(cut.get("score_popup_text") or "")
        pop_x = float(cut.get("score_popup_x") or 0.5)
        pop_y = float(cut.get("score_popup_y") or 0.42)
        pop_delay = float(cut.get("score_popup_delay") or 0.35)
        pop_side = str(cut.get("score_popup_side") or (norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue"))
        scene_score_popups: List[Dict[str, Any]] = []
        verified_strikes = [st for st in (cut.get("verified_strikes") or []) if isinstance(st, dict) and int(st.get("points") or 0) in (1, 2)]
        scorer_val = str(cut.get("scorer") or "").strip().lower()
        pts_val = int(cut.get("points") or 0)
        max_single_pts = int(cut.get("max_single_strike_pts") or (max((int(s["points"]) for s in verified_strikes), default=pts_val)))
        primary_s_type = str(cut.get("primary_strike_type") or cut.get("action_tag") or "").strip().lower()
        is_opponent_cut = bool(
            norm_focus_ath in ("blue", "red")
            and scorer_val in ("blue", "red")
            and scorer_val != norm_focus_ath
        )
        eff_speed = 1.0 if is_opponent_cut else float(cut.get("speed_factor") or 1.0)
        eff_reverse = False if is_opponent_cut else bool(cut.get("reverse", False))
        if is_opponent_cut and pts_val == 1 and pop_txt.strip() == "+1점":
            pop_txt = ""

        zoom_ovr = float(default_zoom_override or 0.0)
        is_landscape_vid = False
        src_w_cur, src_h_cur = 1920, 1080
        if cut["media_type"] == "video" and os.path.isfile(str(cut["media_path"])):
            try:
                p_cur = probe_media(str(cut["media_path"]))
                is_landscape_vid = not bool(p_cur.get("is_portrait"))
                src_w_cur = int(p_cur.get("width") or 1920)
                src_h_cur = int(p_cur.get("height") or 1080)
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
            if is_auto_mode and is_landscape_vid and not v_framing:
                trk = compute_dynamic_athlete_track(
                    str(cut["media_path"]),
                    start_sec=cut_st_f,
                    duration=cut_dur_f * eff_speed,
                    focus_athlete=eff_side,
                )
                v_framing = "fullscreen_track"
                v_track_pts = list(trk.get("track_points") or [])
                v_fx = float(trk.get("focus_x") or 0.5)
                v_fy = float(trk.get("focus_y") or 0.54)
                if zoom_ovr >= 1.02:
                    v_zoom = round(max(1.0, min(2.20, zoom_ovr)), 2)
                elif not eff_impact_zoom:
                    v_zoom = _compute_wide_angle_framing_zoom(
                        src_w_cur,
                        src_h_cur,
                        float(trk.get("median_prot_h") or 0.15),
                        float(trk.get("p90_pair_dx") or 0.14),
                        is_ceremony=bool(cut.get("is_ceremony")),
                    )
                else:
                    v_zoom = 1.08 if cut.get("is_ceremony") else 1.12
                allow_auto_popup = (
                    bool(show_score_popups)
                    and norm_focus_ath in ("blue", "red")
                    and (pts_val in (1, 2) or bool(verified_strikes))
                    and (not is_opponent_cut)
                    and (not bool(cut.get("is_ceremony")))
                )
                if not pop_txt and allow_auto_popup:
                    if verified_strikes:
                        for st_v in verified_strikes[:3]:
                            st_imp_t = float(st_v.get("impact_sec") or cut_st_f)
                            st_t_src = max(0.0, st_imp_t - cut_st_f)
                            st_delay = round(
                                max(0.15, min(max(0.25, cut_dur_f - 0.50), st_t_src / max(0.5, eff_speed))),
                                2,
                            )
                            st_ix = float(st_v.get("impact_x") or 0.0)
                            st_iy = float(st_v.get("impact_y") or 0.0)
                            if st_ix <= 0.01 or st_iy <= 0.01:
                                loc_fb = _locate_strike_impact_point(
                                    str(cut["media_path"]),
                                    st_imp_t,
                                    eff_side,
                                    hit_zone=str(st_v.get("hit_zone") or ("head" if int(st_v["points"]) >= 2 else "body")),
                                )
                                st_ix = loc_fb["impact_x"]
                                st_iy = loc_fb["impact_y"]
                            px_c, py_c = _project_point_to_fullscreen_canvas(
                                src_w_cur,
                                src_h_cur,
                                1080,
                                1920,
                                st_ix,
                                st_iy,
                                st_t_src,
                                v_track_pts,
                                v_fx,
                                v_fy,
                                v_zoom,
                            )
                            scene_score_popups.append({
                                "text": f"+{min(2, int(st_v['points']))}점",
                                "x": px_c,
                                "y": py_c,
                                "delay": st_delay,
                                "side": eff_side,
                            })
                        if scene_score_popups:
                            pop_txt = str(scene_score_popups[0]["text"])
                            pop_x = float(scene_score_popups[0]["x"])
                            pop_y = float(scene_score_popups[0]["y"])
                            pop_delay = float(scene_score_popups[0]["delay"])
                            pop_side = eff_side
                    else:
                        pop_txt = f"+{min(2, pts_val)}점"
                        pop_side = eff_side
                        raw_imp = cut.get("impact_sec")
                        imp_val_eff = cut_st_f + cut_dur_f * eff_speed * 0.45
                        if raw_imp is not None and raw_imp != "":
                            try:
                                cand_imp = float(raw_imp)
                                if cut_st_f <= cand_imp < cut_st_f + cut_dur_f * eff_speed - 0.15:
                                    imp_val_eff = cand_imp
                            except (TypeError, ValueError):
                                pass
                        st_t_src = max(0.0, imp_val_eff - cut_st_f)
                        pop_delay = round(
                            max(0.15, min(max(0.25, cut_dur_f - 0.50), st_t_src / max(0.5, eff_speed))),
                            2,
                        )
                        ip_x = float(cut.get("impact_point_x") or 0.0)
                        ip_y = float(cut.get("impact_point_y") or 0.0)
                        if ip_x <= 0.01 or ip_y <= 0.01:
                            loc_s = _locate_strike_impact_point(
                                str(cut["media_path"]),
                                imp_val_eff,
                                eff_side,
                                hit_zone="head" if (primary_s_type == "head_kick" or max_single_pts >= 2) else ("throw" if primary_s_type == "throw_score" else "body"),
                            )
                            ip_x, ip_y = loc_s["impact_x"], loc_s["impact_y"]
                        pop_x, pop_y = _project_point_to_fullscreen_canvas(
                            src_w_cur,
                            src_h_cur,
                            1080,
                            1920,
                            ip_x,
                            ip_y,
                            st_t_src,
                            v_track_pts,
                            v_fx,
                            v_fy,
                            v_zoom,
                        )
                        scene_score_popups.append({
                            "text": pop_txt,
                            "x": pop_x,
                            "y": pop_y,
                            "delay": pop_delay,
                            "side": eff_side,
                        })
            else:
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
                    pop_txt = f"+{min(2, pts_val)}점"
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

        cut_imp_sec = 0.0
        _raw_imp_sc = cut.get("impact_sec")
        if _raw_imp_sc is not None and _raw_imp_sc != "":
            try:
                cut_imp_sec = max(0.0, float(_raw_imp_sc))
            except (TypeError, ValueError):
                cut_imp_sec = 0.0
        norm_sc = SceneItem(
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
                score_popups=scene_score_popups,
                framing_mode=v_framing,
                track_points=v_track_pts,
                impact_sec=cut_imp_sec,
            )
        scenes.append(norm_sc)
        if (
            bool(cut.get("is_combo_cut"))
            or str(cut.get("primary_strike_type") or cut.get("action_tag") or "").lower() in ("throw_score", "crouch_spin_kick")
        ):
            scene_protected_tail.add(id(norm_sc))
        if cut.get("hard_start_sec") is not None or cut.get("hard_end_sec") is not None:
            scene_hard_bounds[id(norm_sc)] = (
                float(cut["hard_start_sec"]) if cut.get("hard_start_sec") is not None else None,
                float(cut["hard_end_sec"]) if cut.get("hard_end_sec") is not None else None,
            )

        is_hero_cut = not is_opponent_cut and not bool(cut.get("is_ceremony"))
        is_split_1plus1 = (
            len(verified_strikes) >= 2
            and all(int(s.get("points") or 0) == 1 for s in verified_strikes)
        )
        is_true_2pt_strike = (
            max_single_pts >= 2
            or primary_s_type in ("head_kick", "throw_score", "crouch_spin_kick", "score_2pt")
            or (int(cut.get("sb_confirmed_hero_pts") or 0) >= 2 and not is_split_1plus1)
        )

        any_2pt_in_plan = any(
            _is_2pt_highlight_cut(c_item)
            and float(c_item.get("duration") or 0.0) >= (0.85 if c_item.get("hard_end_sec") is not None else 1.45)
            for c_item in cut_plan
        )
        max_replays_allowed = 3 if (is_auto_mode and any_2pt_in_plan) else (1 if not is_auto_mode else 2)
        if any_2pt_in_plan:
            should_trigger_replay = is_true_2pt_strike
        else:
            has_designated_climax = is_auto_mode and any(bool(c.get("is_climax")) and not bool(c.get("is_ceremony")) for c in cut_plan)
            if has_designated_climax:
                should_trigger_replay = bool(cut.get("is_climax")) and inserted_replay_count == 0
            else:
                should_trigger_replay = (
                    bool(cut.get("needs_replay"))
                    or pts_val >= 2
                    or (str(cut.get("action_tag") or "") == "head_kick" and pts_val >= 2)
                    or (is_auto_mode and is_tournament_blur and bool(cut.get("is_climax")))
                )
        if (
            inserted_replay_count < max_replays_allowed
            and is_hero_cut
            and cut["media_type"] == "video"
            and is_tournament_blur
            and should_trigger_replay
            and not any(bool(c.get("reverse")) for c in cut_plan)
            and float(cut.get("duration") or 0.0) >= (0.85 if cut.get("hard_end_sec") is not None else 1.45)
        ):
            inserted_replay_count += 1
            cut_st_r = float(cut.get("start_sec") or 0.0)
            cut_dur_r = float(cut.get("duration") or 2.0)
            rep_strike: Optional[Dict[str, Any]] = None
            if verified_strikes:
                rep_strike = max(verified_strikes, key=lambda s: (int(s.get("points") or 0), float(s.get("impact_sec") or 0.0)))
            imp_r_val = cut_st_r + cut_dur_r * 0.48
            if rep_strike and rep_strike.get("impact_sec") is not None:
                imp_r_val = float(rep_strike["impact_sec"])
            else:
                raw_imp_r = cut.get("impact_sec")
                if raw_imp_r is not None and raw_imp_r != "":
                    try:
                        cand_r = float(raw_imp_r)
                        if cut_st_r <= cand_r <= cut_st_r + cut_dur_r * max(1.0, eff_speed):
                            imp_r_val = cand_r
                    except (TypeError, ValueError):
                        pass
            rep_start = round(max(cut_st_r, min(cut_st_r + max(0.0, cut_dur_r - 1.1), imp_r_val - 0.55)), 2)
            if is_auto_mode:
                vd_r = float(cut.get("video_duration") or 0.0)
                is_head_kick_rep = (primary_s_type == "head_kick")
                if is_head_kick_rep:
                    # Unhurried head-kick live tail + deeper rewind start (matching AI직접편집_비교 pacing)
                    raw_live_end = cut_st_r + cut_dur_r
                    hk_live_end = min(raw_live_end, imp_r_val + 0.80)
                    hk_he_cap: Optional[float] = None
                    if cut.get("hard_end_sec") is not None:
                        try:
                            hk_he_cap = float(cut["hard_end_sec"])
                            hk_live_end = min(hk_live_end, hk_he_cap)
                        except (TypeError, ValueError):
                            hk_he_cap = None
                    hk_floor = max(imp_r_val + 0.55, cut_st_r + 1.85)
                    if hk_he_cap is not None:
                        hk_floor = min(hk_floor, max(imp_r_val + 0.42, hk_he_cap))
                    hk_live_end = min(raw_live_end, max(hk_live_end, hk_floor))
                    if hk_live_end < raw_live_end - 0.05:
                        norm_sc.duration = round(max(1.20, (hk_live_end - cut_st_r) / max(0.5, eff_speed)), 2)
                        cut_dur_r = round(hk_live_end - cut_st_r, 2)
                    prev_hb_st, prev_hb_en = scene_hard_bounds.get(id(norm_sc), (None, None))
                    eff_hb_en = round(hk_live_end, 2) if prev_hb_en is None else min(float(prev_hb_en), round(hk_live_end, 2))
                    scene_hard_bounds[id(norm_sc)] = (prev_hb_st, eff_hb_en)

                    auto_rep_start = round(max(cut_st_r, imp_r_val - 1.05), 2)
                    rew_end_t = hk_live_end
                    rew_span = min(1.90, max(1.25, round(rew_end_t - auto_rep_start, 2)))
                    slow_span = min(rew_span, max(1.20, round(min(hk_live_end, imp_r_val + 0.65) - auto_rep_start, 2)))
                    rep_span = rew_span
                elif primary_s_type in ("throw_score", "crouch_spin_kick"):
                    auto_rep_start = round(max(cut_st_r, imp_r_val - 0.85), 2)
                    rep_span = min(2.35, max(1.65, (imp_r_val + 1.55) - auto_rep_start))
                    rew_span = rep_span
                    slow_span = rep_span
                else:
                    auto_rep_start = round(max(cut_st_r, imp_r_val - 1.15), 2)
                    rep_span = min(2.05, max(1.50, (imp_r_val + 0.85) - auto_rep_start))
                    rew_span = rep_span
                    slow_span = rep_span
                if vd_r > 0.5:
                    rep_span = min(rep_span, max(0.8, vd_r - auto_rep_start))
                    rew_span = min(rew_span, rep_span)
                    slow_span = min(slow_span, rep_span)
                h_st_cut = cut.get("hard_start_sec")
                h_en_cut = cut.get("hard_end_sec")
                if h_st_cut is not None:
                    try:
                        auto_rep_start = max(auto_rep_start, float(h_st_cut))
                    except (TypeError, ValueError):
                        pass
                rep_hard_end: Optional[float] = None
                if h_en_cut is not None:
                    try:
                        rep_hard_end = float(h_en_cut)
                        if auto_rep_start + rep_span > rep_hard_end:
                            rep_span = max(0.35, rep_hard_end - auto_rep_start)
                            rew_span = min(rew_span, rep_span)
                            slow_span = min(slow_span, rep_span)
                    except (TypeError, ValueError):
                        rep_hard_end = None
                rep_zone = str((rep_strike or {}).get("hit_zone") or ("head" if primary_s_type == "head_kick" else ("throw" if primary_s_type in ("throw_score", "crouch_spin_kick") else "body")))
                if rep_strike and rep_strike.get("impact_x") and rep_strike.get("impact_y"):
                    loc_rep = {
                        "impact_x": float(rep_strike["impact_x"]),
                        "impact_y": float(rep_strike["impact_y"]),
                        "zoom_x": float(rep_strike.get("zoom_x") or rep_strike["impact_x"]),
                        "zoom_y": float(rep_strike.get("zoom_y") or rep_strike["impact_y"]),
                        "pair_dx": float(rep_strike.get("pair_dx") or 0.14),
                    }
                else:
                    loc_rep = _locate_strike_impact_point(
                        str(cut["media_path"]),
                        imp_r_val,
                        norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue",
                        hit_zone=rep_zone,
                    )
                rep_anchor_hint: Optional[Tuple[float, float]] = None
                if v_track_pts:
                    from modules.sns.shorts_maker import _eval_piecewise_linear

                    t_rep_mid = max(0.0, auto_rep_start + rep_span * 0.5 - cut_st_r)
                    rep_anchor_hint = (
                        _eval_piecewise_linear([(float(p[0]), float(p[1])) for p in v_track_pts], t_rep_mid, v_fx),
                        _eval_piecewise_linear([(float(p[0]), float(p[2])) for p in v_track_pts], t_rep_mid, v_fy),
                    )
                rep_track = (
                    compute_dynamic_athlete_track(
                        str(cut["media_path"]),
                        start_sec=auto_rep_start,
                        duration=rep_span,
                        focus_athlete=norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue",
                        anchor_hint=rep_anchor_hint,
                    )
                    if is_landscape_vid
                    else {}
                )
                rep_pts = list(rep_track.get("track_points") or [])
                rep_fx = float(rep_track.get("focus_x") or v_fx)
                rep_fy = float(rep_track.get("focus_y") or v_fy)
                rep_fm = "fullscreen_track" if is_landscape_vid else ""
                if is_head_kick_rep:
                    rew_dur = round(max(0.85, min(1.12, rew_span / 1.70)), 2)
                    rew_spd = round(min(1.95, max(1.30, rew_span / rew_dur)), 2)
                    slow_spd = round(max(0.39, min(0.45, slow_span / 3.70)), 2)
                    slow_dur = round(min(3.90, max(3.05, slow_span / slow_spd)), 2)
                else:
                    rew_dur = 0.95
                    slow_dur = 3.10
                    rew_spd = round(min(2.10, max(1.25, rew_span / rew_dur)), 2)
                    slow_spd = round(max(0.48, min(0.65, slow_span / slow_dur)), 2)
                # Strictly guarantee rewind & slow-mo never overshoot their respective source spans / hard_end_sec
                if rew_dur * rew_spd > rew_span + 1e-6:
                    rew_dur = math.floor((rew_span / max(0.20, rew_spd)) * 100.0) / 100.0
                    if rew_dur < 0.55:
                        rew_dur = 0.55
                        rew_spd = max(0.20, math.floor((rew_span / rew_dur) * 100.0) / 100.0)
                if slow_dur * slow_spd > slow_span + 1e-6:
                    if is_head_kick_rep:
                        slow_dur = max(2.10, math.floor((slow_span / max(0.36, slow_spd)) * 100.0) / 100.0)
                        if slow_dur * slow_spd > slow_span + 1e-6:
                            slow_spd = max(0.32, math.floor((slow_span / slow_dur) * 100.0) / 100.0)
                    else:
                        min_slow_spd = 0.32
                        cand_spd = math.floor((slow_span / max(1.0, slow_dur)) * 100.0) / 100.0
                        if cand_spd >= min_slow_spd:
                            slow_spd = cand_spd
                        else:
                            slow_spd = min_slow_spd
                            slow_dur = max(1.0, math.floor((slow_span / slow_spd) * 100.0) / 100.0)
                            if slow_dur * slow_spd > slow_span + 1e-6:
                                slow_spd = max(0.20, math.floor((slow_span / slow_dur) * 100.0) / 100.0)
                p_dx = float(loc_rep.get("pair_dx") or 0.14)
                if eff_impact_zoom:
                    if src_h_cur >= 1000:
                        zoom_peak = 1.68 if p_dx > 0.16 else (1.85 if p_dx < 0.12 else 1.80)
                    elif src_h_cur >= 680:
                        zoom_peak = 1.58
                    else:
                        zoom_peak = 1.45
                    zoom_start = 1.12
                else:
                    rep_auto_z = _compute_wide_angle_framing_zoom(
                        src_w_cur,
                        src_h_cur,
                        float(rep_track.get("median_prot_h") or 0.15),
                        float(rep_track.get("p90_pair_dx") or 0.14),
                        is_ceremony=False,
                    )
                    rep_p90_dx = float(rep_track.get("p90_pair_dx") or 0.14)
                    max_rep_safe_z = (float(src_h_cur) * (9.0 / 16.0) / float(max(1, src_w_cur))) / max(0.24, rep_p90_dx + 0.09)
                    zoom_peak = round(max(1.00, min(v_zoom + 0.08, max(1.08, rep_auto_z), max_rep_safe_z)), 2)
                    zoom_start = 0.0
                imp_t_in_rep = max(0.0, imp_r_val - auto_rep_start)
                raw_imp_out = imp_t_in_rep / max(0.3, slow_spd)
                imp_zoom_at = round(max(0.35, min(slow_dur - 0.70, raw_imp_out - 0.12)), 2) if eff_impact_zoom else 0.0
                slow_pop_delay = round(max(0.30, min(slow_dur - 0.65, raw_imp_out - 0.08)), 2)
                z_tgt_x = float(loc_rep["zoom_x"])
                z_tgt_y = float(loc_rep["zoom_y"])
                rep_seed = sum(ord(c_ch) for c_ch in f"{eff_memo}:{title_override}:{len(cut_plan)}")
                rew_pool = (
                    "*득점 장면* 다시보기",
                    "*핵심 순간* 다시보기",
                    "*결정적 순간* 다시보기",
                    "*승부처* 다시보기",
                    "*임팩트 순간* 다시보기",
                    "*한 방의 순간* 다시보기",
                )
                rew_cap = rew_pool[(rep_seed + max(0, inserted_replay_count - 1)) % len(rew_pool)]
                _cut_txt_all = f"{str(cut.get('caption_hint_ko') or '')} {str(cut.get('reason_ko') or '')} {cap_txt}"
                if primary_s_type == "head_kick":
                    if any(k in _cut_txt_all for k in ("들어찍", "내려찍", "찍기", "axe")):
                        slow_cap = "*상단 들어찍기 +2점* 다시보기"
                    else:
                        hk_pool = ("*상단 차기 +2점* 다시보기", "*번개 상단 차기 +2점* 다시보기", "*결정적 상단 차기* 다시보기")
                        slow_cap = hk_pool[(rep_seed + max(0, inserted_replay_count - 1)) % len(hk_pool)]
                elif primary_s_type == "crouch_spin_kick":
                    slow_cap = (
                        "*앉아 뒤돌려차기 +2점* 다시보기"
                        if inserted_replay_count == 1
                        else "*결정적 앉아 뒤돌려차기* 다시보기"
                    )
                elif primary_s_type == "throw_score":
                    th_pool = ("*완벽한 넘기기 +2점* 다시보기", "*짜릿한 넘기기 +2점* 다시보기", "*승부를 가른 넘기기* 다시보기")
                    slow_cap = th_pool[(rep_seed + max(0, inserted_replay_count - 1)) % len(th_pool)]
                elif pts_val >= 2 or is_true_2pt_strike:
                    pt2_pool = ("*결정적 +2점* 다시보기", "*승부를 가른 +2점* 다시보기", "*완벽한 마무리 +2점* 다시보기", "*짜릿한 +2점* 다시보기")
                    slow_cap = pt2_pool[(rep_seed + max(0, inserted_replay_count - 1)) % len(pt2_pool)]
                else:
                    slow_cap = "*결정적 한 방* 다시보기"
                # 1) 되돌리기 (Crisp Rewind)
                scenes.append(
                    SceneItem(
                        media_path=str(cut["media_path"]),
                        media_type="video",
                        duration=rew_dur,
                        start_sec=auto_rep_start,
                        caption=rew_cap,
                        narration="",
                        motion="none",
                        keep_original_audio=False,
                        order=len(scenes),
                        speed_factor=rew_spd,
                        reverse=True,
                        video_zoom=1.05 if is_landscape_vid else round(min(2.45, max(1.12, v_zoom + 0.10)), 2),
                        video_focus_x=rep_fx,
                        video_focus_y=rep_fy,
                        replay_badge="",
                        framing_mode=rep_fm,
                        track_points=rep_pts,
                    )
                )
                # 2) 슬로우 다시보기 (wide tracking when enable_impact_zoom=False; punch-in zoom when enabled)
                slow_pop_txt = f"+{min(2, pts_val)}점" if (pts_val >= 2 and show_score_popups) else ""
                sp_x, sp_y = _project_point_to_fullscreen_canvas(
                    src_w_cur,
                    src_h_cur,
                    1080,
                    1920,
                    float(loc_rep["impact_x"]),
                    float(loc_rep["impact_y"]),
                    imp_t_in_rep,
                    rep_pts,
                    rep_fx,
                    rep_fy,
                    zoom_peak if is_landscape_vid else round(min(2.20, max(1.45, zoom_peak)), 2),
                    impact_zoom_start=zoom_start,
                    zoom_target_x=z_tgt_x,
                    zoom_target_y=z_tgt_y,
                )
                scenes.append(
                    SceneItem(
                        media_path=str(cut["media_path"]),
                        media_type="video",
                        duration=slow_dur,
                        start_sec=auto_rep_start,
                        caption=slow_cap,
                        narration="",
                        motion="none",
                        keep_original_audio=False,
                        order=len(scenes),
                        speed_factor=slow_spd,
                        reverse=False,
                        video_zoom=zoom_peak if is_landscape_vid else round(min(2.20, max(1.10, zoom_peak)), 2),
                        video_focus_x=rep_fx,
                        video_focus_y=rep_fy,
                        replay_badge="",
                        score_popup_text=slow_pop_txt,
                        score_popup_x=sp_x,
                        score_popup_y=sp_y,
                        score_popup_delay=slow_pop_delay,
                        score_popup_side=eff_side,
                        framing_mode=rep_fm,
                        track_points=rep_pts,
                        impact_zoom_start=zoom_start,
                        impact_zoom_at_sec=imp_zoom_at,
                        impact_point_x=z_tgt_x if eff_impact_zoom else 0.0,
                        impact_point_y=z_tgt_y if eff_impact_zoom else 0.0,
                        impact_sec=float(imp_r_val),
                    )
                )
            else:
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

    hero_lost = any(c.get("hero_won") is False for c in cut_plan)
    hero_won_any = any(c.get("hero_won") is True for c in cut_plan)
    is_strike_first_plan = any(bool(c.get("strike_first")) for c in cut_plan)
    is_final_ep = (int(episode_number or 1) >= int(total_episodes or 1))
    eff_ending_text = str(copy_info["ending_text"])
    if is_strike_first_plan:
        fs_meta = next((c.get("final_score") for c in reversed(cut_plan) if isinstance(c.get("final_score"), (tuple, list)) and len(c["final_score"]) == 2), None)
        hl_meta = next((str(c.get("hero_label") or "").strip() for c in reversed(cut_plan) if str(c.get("hero_label") or "").strip()), "")
        has_nonzero_score = bool(fs_meta and (int(fs_meta[0]) + int(fs_meta[1])) > 0)
        if hero_lost:
            eff_ending_text = "끝까지 빛난 투혼"
        elif is_final_ep and hero_won_any and has_nonzero_score and hl_meta:
            score_diff = abs(int(fs_meta[0]) - int(fs_meta[1]))
            win_word = "짜릿한 승리" if score_diff <= 2 else "완승"
            eff_ending_text = f"{int(fs_meta[0])}:{int(fs_meta[1])} {hl_meta} {win_word}"
        elif is_final_ep and hero_won_any and hl_meta:
            eff_ending_text = f"{hl_meta} 완승"
    if hero_lost and "승리" in eff_ending_text:
        eff_ending_text = eff_ending_text.replace("승리", "투혼")
    if resolved_finish_hint is None:
        cer_fin_meta = next((c.get("ceremony_finish_sec") for c in reversed(cut_plan) if c.get("ceremony_finish_sec") is not None), None)
        if cer_fin_meta is not None:
            try:
                resolved_finish_hint = float(cer_fin_meta)
            except (TypeError, ValueError):
                pass
    sb_end_clip: Optional[Dict[str, Any]] = None
    for c_item in reversed(cut_plan):
        if isinstance(c_item.get("final_scoreboard_clip"), dict):
            sb_end_clip = dict(c_item["final_scoreboard_clip"])
            break
    if sb_end_clip and last_video_path and not is_strike_first_plan:
        sb_st_e = max(0.0, float(sb_end_clip.get("start_sec") or 0.0))
        sb_en_e = max(sb_st_e + 1.8, float(sb_end_clip.get("end_sec") or (sb_st_e + 2.0)))
        sb_dur_e = round(max(1.8, min(2.2, sb_en_e - sb_st_e)), 2)
        sb_fr = int(sb_end_clip.get("final_r") or 0)
        sb_fb = int(sb_end_clip.get("final_b") or 0)
        sb_cap = (
            f"🏆 최종 스코어 *{sb_fr} : {sb_fb} 점수승!*"
            if sb_end_clip.get("hero_won") is True
            else f"🏆 최종 스코어 *{sb_fr} : {sb_fb}*"
        )
        eff_ending_text = sb_cap.replace("*", "")
        scenes.append(
            SceneItem(
                media_path=last_video_path,
                media_type="video",
                start_sec=sb_st_e,
                duration=sb_dur_e,
                speed_factor=1.0,
                video_zoom=1.0,
                framing_mode="",
                keep_original_audio=True,
                motion="none",
                caption=sb_cap,
                order=len(scenes),
            )
        )
    elif include_finish_snapshot and last_video_path:
        snap_w_st = window_start
        snap_w_en = window_end
        if hero_lost and is_final_ep and last_video_cut is not None:
            vd_end = float(last_video_cut.get("video_duration") or 0.0)
            if vd_end > 4.0:
                snap_w_st = max(0.0, vd_end - 3.2)
                snap_w_en = max(snap_w_st + 1.0, vd_end - 0.8)
        elif resolved_finish_hint is not None and resolved_finish_hint > 0.5:
            snap_w_st = max(0.0, resolved_finish_hint - 2.0)
            snap_w_en = resolved_finish_hint + 2.0
        elif last_video_cut is not None:
            # Anchor Part 1/2 Finish Snapshot to the last picked action cut (never an idle break at window_end)
            lc_st = max(0.0, float(last_video_cut.get("start_sec") or 0.0))
            lc_dur = max(1.0, float(last_video_cut.get("duration") or 2.2))
            snap_w_st = lc_st
            snap_w_en = lc_st + lc_dur
        snap_zoom = 1.0
        snap_fx = 0.5
        snap_fy = 0.5
        if resolved_finish_hint is not None and resolved_finish_hint > 0.5 and is_tournament_blur:
            try:
                fbox_sn = estimate_athlete_focus_box(
                    last_video_path,
                    float(resolved_finish_hint),
                    focus_athlete=norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue",
                )
                snap_zoom = round(max(1.05, min(1.55, float(fbox_sn.get("zoom") or 1.25))), 2)
                snap_fx = float(fbox_sn.get("focus_x") or 0.5)
                snap_fy = float(fbox_sn.get("focus_y") or 0.5)
            except Exception:
                snap_zoom, snap_fx, snap_fy = 1.0, 0.5, 0.5
        else:
            for prev_sc in reversed(scenes):
                if prev_sc.media_type == "video" and float(prev_sc.video_zoom or 1.0) > 1.05:
                    snap_zoom = min(1.85, float(prev_sc.video_zoom))
                    snap_fx = float(prev_sc.video_focus_x or 0.5)
                    snap_fy = float(prev_sc.video_focus_y or 0.5)
                    break
        snap_scene = _build_finish_snapshot_scene(
            source_video_path=last_video_path,
            closing_text=eff_ending_text,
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
            if last_video_cut is not None and bool(last_video_cut.get("is_ceremony")):
                snap_scene.duration = 1.8
            scenes.append(snap_scene)

    # Comfortable duration pacing guard:
    # - Focused sparring keeps final rendered MP4 (including +1.72s animated cover intro) <= 25.0s (storyboard <= 23.25s)
    # - Other auto reels stay strictly 20s..30s accounting for transitions
    trans_s = float(spec["transition_sec"])
    is_focused_sparring_cap = bool(is_tournament_blur and norm_focus_ath in ("blue", "red"))
    if is_auto_mode and is_tournament_blur and float(target_duration_sec or 0.0) >= 22.0 and len(scenes) >= 3:
        cur_total = sum(float(s.duration or 0.0) for s in scenes) - trans_s * max(0, len(scenes) - 1)
        vid_dur_cache: Dict[str, float] = {}
        expand_trigger = 20.5 if is_focused_sparring_cap else 22.5
        trim_trigger = 23.25 if is_focused_sparring_cap else 29.0
        trim_target = 23.05 if is_focused_sparring_cap else 28.2
        if cur_total < expand_trigger:
            goal = (
                min(22.6, max(21.2, float(target_duration_sec) - 5.2))
                if is_focused_sparring_cap
                else min(27.0, max(24.0, float(target_duration_sec) - 2.0))
            )
            expandable = [
                sc for sc in scenes
                if (
                    sc.media_type == "video"
                    and not sc.reverse
                    and float(sc.speed_factor or 1.0) >= 0.85
                    and float(getattr(sc, "impact_zoom_start", 0.0) or 0.0) <= 1.0
                )
            ]
            if expandable:
                deficit = goal - cur_total
                max_per_add = 1.25 if is_strike_first_plan else 2.20
                max_cut_dur_cap = 3.60 if is_strike_first_plan else 6.00
                per_add = min(max_per_add, deficit / float(len(expandable)))
                normal_starts = sorted(
                    float(sc.start_sec or 0.0)
                    for sc in expandable
                )
                for sc in expandable:
                    if deficit <= 0.05:
                        break
                    room_cap = max(0.0, max_cut_dur_cap - float(sc.duration or 0.0))
                    add_d = round(min(max_per_add, per_add, deficit, room_cap), 2)
                    if add_d <= 0.05:
                        continue
                    mp_s = str(sc.media_path or "")
                    if mp_s not in vid_dur_cache:
                        try:
                            vid_dur_cache[mp_s] = float(probe_media(mp_s).get("duration") or 0.0) if os.path.isfile(mp_s) else 0.0
                        except Exception:
                            vid_dur_cache[mp_s] = 0.0
                    vd_lim = vid_dur_cache[mp_s]
                    hb_st, hb_en = scene_hard_bounds.get(id(sc), (None, None))
                    spd_s = max(0.45, float(sc.speed_factor or 1.0))
                    same_media_prev_ends = [
                        float(other.start_sec or 0.0) + float(other.duration or 0.0) * max(0.45, float(other.speed_factor or 1.0))
                        for other in expandable
                        if other is not sc
                        and str(other.media_path or "") == mp_s
                        and float(other.start_sec or 0.0) < float(sc.start_sec or 0.0) - 0.05
                    ]
                    prev_end_lim = (max(same_media_prev_ends) + 0.10) if same_media_prev_ends else 0.0
                    if is_strike_first_plan:
                        # Strike-First guard: NEVER extend forward past Microscope's verified end_sec
                        # (avoids leaking into post-exchange opponent counters/throws!). Add lead-in BACKWARD only.
                        shift_back = round(min(1.10, max(0.0, float(sc.start_sec) - 0.35), add_d * spd_s), 2)
                        new_st = max(0.0, round(float(sc.start_sec) - shift_back, 2))
                        if hb_st is not None:
                            new_st = max(new_st, float(hb_st))
                        if prev_end_lim > 0.0:
                            new_st = max(new_st, round(min(float(sc.start_sec), prev_end_lim), 2))
                        actual_shift = max(0.0, float(sc.start_sec) - new_st)
                        new_d = round(float(sc.duration) + actual_shift / spd_s, 2)
                        eff_shift = actual_shift
                    else:
                        shift_back = round(min(0.65, max(0.0, float(sc.start_sec) - 0.35), add_d * 0.40), 2)
                        new_st = max(0.0, round(float(sc.start_sec) - shift_back, 2))
                        if hb_st is not None:
                            new_st = max(new_st, float(hb_st))
                        if prev_end_lim > 0.0:
                            new_st = max(new_st, round(min(float(sc.start_sec), prev_end_lim), 2))
                        next_st_lim = next((ns for ns in normal_starts if ns > float(sc.start_sec) + 0.5), vd_lim)
                        eff_end_lim = min(vd_lim - 0.1, next_st_lim - 0.1) if vd_lim > 1.0 else (float(sc.start_sec) + (float(sc.duration) + add_d) * spd_s)
                        if hb_en is not None:
                            eff_end_lim = min(eff_end_lim, float(hb_en))
                        max_dur_ok = max(float(sc.duration), (eff_end_lim - new_st) / spd_s)
                        new_d = round(min(max_dur_ok, float(sc.duration) + add_d), 2)
                        eff_shift = max(0.0, float(sc.start_sec) - new_st)
                    if new_d > float(sc.duration) + 0.05:
                        actual_gain = new_d - float(sc.duration)
                        sc.start_sec = new_st
                        sc.duration = new_d
                        deficit -= actual_gain
                        if eff_shift > 0.01:
                            dt_out = eff_shift / spd_s
                            if sc.score_popup_text:
                                sc.score_popup_delay = round(min(max(0.20, new_d - 0.45), float(sc.score_popup_delay or 0.35) + dt_out), 2)
                            if sc.score_popups:
                                for sp_item in sc.score_popups:
                                    sp_item["delay"] = round(min(max(0.20, new_d - 0.45), float(sp_item.get("delay", 0.35)) + dt_out), 2)
                        if norm_focus_ath in ("blue", "red") or sc.framing_mode == "fullscreen_track":
                            re_trk = compute_dynamic_athlete_track(
                                mp_s,
                                start_sec=new_st,
                                duration=new_d * spd_s,
                                focus_athlete=norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue",
                            )
                            if re_trk.get("track_points"):
                                sc.track_points = list(re_trk["track_points"])
                                sc.video_focus_x = float(re_trk.get("focus_x") or sc.video_focus_x)
                                sc.video_focus_y = float(re_trk.get("focus_y") or sc.video_focus_y)
            # If Strike-First video is still under 20.5s (e.g. 3 verified scoring cuts), top up safely
            # using ZERO extra raw frames (slightly slower replay on the same verified span + Polaroid hold).
            if is_strike_first_plan:
                cur_after = sum(float(s.duration or 0.0) for s in scenes) - trans_s * max(0, len(scenes) - 1)
                if cur_after < 20.8:
                    need_s = 21.0 - cur_after
                    slow_scs = [
                        sc for sc in scenes
                        if sc.media_type == "video" and not sc.reverse and float(sc.speed_factor or 1.0) < 0.80
                    ]
                    if slow_scs and need_s > 0.1:
                        add_each = min(1.05, need_s / float(len(slow_scs)))
                        for sc in slow_scs:
                            old_d = float(sc.duration or 3.1)
                            old_spd = float(sc.speed_factor or 0.50)
                            src_span = old_d * old_spd
                            max_d_for_span = math.floor((src_span / 0.32) * 100.0) / 100.0
                            tgt_d = round(min(4.25, old_d + add_each, max_d_for_span), 2)
                            if tgt_d > old_d + 0.05:
                                new_spd = max(0.32, math.floor((src_span / tgt_d) * 100.0) / 100.0)
                                if tgt_d * new_spd > src_span + 1e-6:
                                    tgt_d = math.floor((src_span / new_spd) * 100.0) / 100.0
                                if tgt_d > old_d + 0.05:
                                    sc.duration = tgt_d
                                    sc.speed_factor = new_spd
                                    scale_t = old_spd / max(0.20, new_spd)
                                    if sc.score_popup_text and float(sc.score_popup_delay or 0.0) > 0.0:
                                        sc.score_popup_delay = round(min(max(0.20, tgt_d - 0.45), float(sc.score_popup_delay) * scale_t), 2)
                                    if float(getattr(sc, "impact_zoom_at_sec", 0.0) or 0.0) > 0.0:
                                        sc.impact_zoom_at_sec = round(min(max(0.25, tgt_d - 0.50), float(sc.impact_zoom_at_sec) * scale_t), 2)
                                    need_s -= (tgt_d - old_d)
                    if need_s > 0.1 and scenes and scenes[-1].media_type == "image":
                        old_im_d = float(scenes[-1].duration or 2.2)
                        tgt_im_d = round(min(3.10, old_im_d + need_s), 2)
                        if tgt_im_d > old_im_d + 0.05:
                            scenes[-1].duration = tgt_im_d
        elif cur_total > trim_trigger:
            excess = cur_total - trim_target
            # Stage 1 (focused sparring): gently tighten finish snapshot card down to 1.80s first
            if is_focused_sparring_cap and scenes and scenes[-1].media_type == "image" and float(scenes[-1].duration or 0.0) > 1.80:
                can_snap_trim = float(scenes[-1].duration) - 1.80
                snap_cut = round(min(can_snap_trim, excess), 2)
                if snap_cut > 0.02:
                    scenes[-1].duration = round(float(scenes[-1].duration) - snap_cut, 2)
                    excess -= snap_cut
            # Stage 2: trim normal >=0.90x video cuts from lead-in (never chopping impact/mat landing)
            trimmable = [
                sc for sc in scenes
                if sc.media_type == "video" and not sc.reverse and float(sc.speed_factor or 1.0) >= 0.90
            ]
            for sc in trimmable:
                if excess <= 0.05:
                    break
                min_keep_d = 3.0 if (is_focused_sparring_cap and id(sc) in scene_protected_tail) else (3.2 if id(sc) in scene_protected_tail else (2.05 if is_focused_sparring_cap else 2.0))
                can_trim = max(0.0, float(sc.duration) - min_keep_d)
                cut_t = round(min(can_trim, excess / max(1, len(trimmable))), 2)
                if cut_t > 0.05:
                    if id(sc) in scene_protected_tail or is_strike_first_plan:
                        spd_t = max(0.45, float(sc.speed_factor or 1.0))
                        shift_in = round(cut_t * spd_t, 2)
                        sc.start_sec = round(float(sc.start_sec or 0.0) + shift_in, 2)
                        sc.duration = round(float(sc.duration) - cut_t, 2)
                        if sc.score_popup_text and float(sc.score_popup_delay or 0.0) > 0.0:
                            sc.score_popup_delay = round(max(0.15, float(sc.score_popup_delay) - cut_t), 2)
                        if sc.score_popups:
                            for sp_i in sc.score_popups:
                                sp_i["delay"] = round(max(0.15, float(sp_i.get("delay", 0.35)) - cut_t), 2)
                        if sc.track_points:
                            sc.track_points = [
                                (round(max(0.0, float(tp[0]) - shift_in), 3), float(tp[1]), float(tp[2]))
                                for tp in sc.track_points
                                if float(tp[0]) >= shift_in - 0.15
                            ]
                    else:
                        sc.duration = round(float(sc.duration) - cut_t, 2)
                    excess -= cut_t
            # Stage 3: gently speed-tighten slow-mo scenes WITHOUT chopping off the impact!
            if excess > 0.15:
                slow_trimmable = [
                    sc for sc in scenes
                    if sc.media_type == "video" and not sc.reverse and float(sc.speed_factor or 1.0) < 0.85
                ]
                for sc in slow_trimmable:
                    if excess <= 0.05:
                        break
                    old_d = float(sc.duration or 2.65)
                    old_spd = float(sc.speed_factor or 0.42)
                    src_span = old_d * old_spd
                    max_spd = 0.46 if old_spd <= 0.46 else 0.65
                    min_d_by_spd = max(2.65, math.ceil((src_span / max_spd) * 100.0) / 100.0)
                    can_trim = max(0.0, old_d - min_d_by_spd)
                    cut_t = round(min(can_trim, excess), 2)
                    if cut_t > 0.05:
                        new_d = round(old_d - cut_t, 2)
                        new_spd = round(min(max_spd, max(0.20, src_span / max(0.5, new_d))), 2)
                        if new_d * new_spd > src_span + 1e-6:
                            new_spd = max(0.20, math.floor((src_span / new_d) * 100.0) / 100.0)
                        sc.duration = new_d
                        sc.speed_factor = new_spd
                        scale_t = old_spd / max(0.20, new_spd)
                        if sc.score_popup_text and float(sc.score_popup_delay or 0.0) > 0.0:
                            sc.score_popup_delay = round(min(max(0.20, new_d - 0.45), float(sc.score_popup_delay) * scale_t), 2)
                        if float(getattr(sc, "impact_zoom_at_sec", 0.0) or 0.0) > 0.0:
                            sc.impact_zoom_at_sec = round(min(max(0.25, new_d - 0.50), float(sc.impact_zoom_at_sec) * scale_t), 2)
                        excess -= cut_t
            # Stage 4 (focused sparring): gently speed-tighten rewind scenes down to 0.80s preserving src_span
            if is_focused_sparring_cap and excess > 0.10:
                rew_trimmable = [
                    sc for sc in scenes
                    if sc.media_type == "video" and sc.reverse
                ]
                for sc in rew_trimmable:
                    if excess <= 0.05:
                        break
                    old_d = float(sc.duration or 0.90)
                    old_spd = float(sc.speed_factor or 1.70)
                    src_span = old_d * old_spd
                    max_r_spd = 2.15
                    min_r_d = max(0.80, math.ceil((src_span / max_r_spd) * 100.0) / 100.0)
                    can_trim = max(0.0, old_d - min_r_d)
                    cut_t = round(min(can_trim, excess), 2)
                    if cut_t > 0.04:
                        new_d = round(old_d - cut_t, 2)
                        new_spd = round(min(max_r_spd, max(1.0, src_span / max(0.4, new_d))), 2)
                        if new_d * new_spd > src_span + 1e-6:
                            new_spd = max(1.0, math.floor((src_span / new_d) * 100.0) / 100.0)
                        sc.duration = new_d
                        sc.speed_factor = new_spd
                        excess -= cut_t

    is_sparring_reel = bool(is_tournament_blur or norm_focus_ath in ("blue", "red"))
    raw_bgm_arg = str(bgm_path if bgm_path is not None else "auto").strip()
    raw_bgm_low = raw_bgm_arg.lower()
    if raw_bgm_low in ("", "none", "off"):
        resolved_bgm_path = ""
        resolved_bgm_volume = 0.0
    elif raw_bgm_low == "auto":
        if is_sparring_reel:
            resolved_bgm_path = ""
            resolved_bgm_volume = 0.0
        else:
            resolved_bgm_path = "auto"
            resolved_bgm_volume = float(spec["bgm_volume"])
    else:
        resolved_bgm_path = raw_bgm_arg
        resolved_bgm_volume = float(spec["bgm_volume"])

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
        bgm_ducking=bool(resolved_bgm_path),
        blur_referee_faces=is_tournament_blur,
    )

    clean_series = sanitize_reel_copy(series_name, strip_emoji=True)
    raw_title_ovr = str(title_override or "").strip()
    if raw_title_ovr:
        try:
            from modules.sns.reel_drive_watcher import strip_filename_timestamps

            raw_title_ovr = strip_filename_timestamps(raw_title_ovr)
        except Exception:
            pass
        raw_title_ovr = re.sub(r"하이라이트(?:동?영상|클립)", "하이라이트", raw_title_ovr)
        raw_title_ovr = re.sub(r"(?:하이라이트\s*){2,}", "하이라이트 ", raw_title_ovr).strip()
    clean_title_ovr = sanitize_reel_copy(raw_title_ovr, strip_emoji=True)

    raw_hook_val = str(copy_info.get("hook_text") or "")
    best_tech_for_hook = ""
    best_is_axe = False
    for c_h in cut_plan:
        t_h = str(c_h.get("primary_strike_type") or c_h.get("action_tag") or "").strip().lower()
        if t_h in ("head_kick", "throw_score", "crouch_spin_kick"):
            best_tech_for_hook = t_h
            hint_h = f"{str(c_h.get('caption_hint_ko') or '')} {str(c_h.get('reason_ko') or '')}"
            if t_h == "head_kick" and any(k in hint_h for k in ("들어찍", "내려찍", "찍기", "axe")):
                best_is_axe = True
                break
    fs_for_hook = next(
        (tuple(c_h["final_score"]) for c_h in reversed(cut_plan) if isinstance(c_h.get("final_score"), (tuple, list)) and len(c_h["final_score"]) == 2),
        None,
    )
    hl_for_hook = next((str(c_h.get("hero_label") or "").strip() for c_h in reversed(cut_plan) if str(c_h.get("hero_label") or "").strip()), "")
    recent_hooks_now = _load_recent_reel_hooks(limit=8)
    s0_cap_key = _norm_reel_ending_key(scenes[0].caption) if scenes else ""
    hk_key = _norm_reel_ending_key(raw_hook_val)
    s0_overlaps_hook = bool(
        s0_cap_key
        and hk_key
        and (s0_cap_key == hk_key or (len(min(s0_cap_key, hk_key, key=len)) >= 4 and (s0_cap_key in hk_key or hk_key in s0_cap_key)))
    )
    eff_hook_text = (
        _pick_varied_reel_hook(
            candidate="" if s0_overlaps_hook else raw_hook_val,
            recent_hooks=recent_hooks_now,
            memo=eff_memo,
            event_category=detected_category,
            final_score=fs_for_hook,
            best_tech=best_tech_for_hook,
            hero_kor=hl_for_hook,
        )
        if (any(cl in raw_hook_val for cl in _STALE_HOOK_CLICHES) or s0_overlaps_hook)
        else raw_hook_val
    )

    if use_ai and is_sparring_reel and is_auto_mode:
        base_title = _compose_viral_sparring_title(
            ai_title=str(copy_info.get("title") or ""),
            title_override=clean_title_ovr,
            hook_text=eff_hook_text,
            best_tech=best_tech_for_hook,
            is_axe=best_is_axe,
            hero_lost=hero_lost,
        )
    else:
        base_title = clean_title_ovr or str(copy_info["title"])
    if hero_lost and "승리" in base_title:
        base_title = base_title.replace("승리", "투혼")
    if total_episodes > 1 and episode_number > 0:
        eff_series = clean_series or base_title
        eff_title = f"{eff_series} {episode_number}부"
    else:
        eff_series = clean_series
        eff_title = base_title

    eff_first_comment = ""
    eff_description = str(copy_info.get("caption") or "").strip()
    if is_sparring_reel:
        eff_first_comment = _pick_sparring_engagement_question(
            candidate=str(copy_info.get("engagement_comment") or ""),
            best_tech=best_tech_for_hook,
            is_axe=best_is_axe,
            recent_comments=_load_recent_reel_comments(limit=8),
            memo=eff_memo,
        )
        if eff_first_comment and eff_first_comment not in eff_description:
            eff_description = f"{eff_description}\n\n💬 {eff_first_comment}".strip()
    raw_thumb_title = str(copy_info.get("thumbnail_title") or eff_hook_text).strip() or eff_hook_text
    raw_thumb_sub = str(copy_info.get("thumbnail_subtitle") or "").strip()
    if is_tournament_blur:
        eff_thumb_title, eff_thumb_sub = _sanitize_reel_thumbnail_copy(
            title=raw_thumb_title,
            subtitle=raw_thumb_sub,
            best_tech=best_tech_for_hook,
            is_axe=best_is_axe,
            recent_hooks=recent_hooks_now,
            memo=eff_memo,
        )
    else:
        eff_thumb_title = raw_thumb_title
        eff_thumb_sub = raw_thumb_sub

    if use_ai and use_vision and is_sparring_reel and scenes:
        best_th_sc: Optional[SceneItem] = None
        best_th_rank: Tuple[int, int, int, int] = (0, 0, 0, -1)
        for idx_th, sc_th in enumerate(scenes):
            if sc_th.media_type != "video" or bool(getattr(sc_th, "reverse", False)):
                continue
            cap_th = str(getattr(sc_th, "caption", "") or "")
            pop_th = str(getattr(sc_th, "score_popup_text", "") or "")
            is_slow_th = float(getattr(sc_th, "speed_factor", 1.0) or 1.0) < 0.85
            has_imp_th = 1 if float(getattr(sc_th, "impact_sec", 0.0) or 0.0) > 0.0 else 0
            is_2pt_th = any(
                k in cap_th or k in pop_th
                for k in ("+2점", "2점", "들어찍기", "내려찍기", "상단", "뒤돌려차기", "넘기기")
            )
            if any(k in cap_th for k in ("들어찍기", "내려찍기", "뒤돌려차기")):
                tech_prio_th = 4
            elif "상단" in cap_th:
                tech_prio_th = 3
            elif "넘기기" in cap_th:
                tech_prio_th = 2
            elif is_2pt_th:
                tech_prio_th = 1
            else:
                tech_prio_th = 0
            if is_slow_th and is_2pt_th:
                tier_th = 4
            elif has_imp_th and is_2pt_th:
                tier_th = 3
            elif is_slow_th:
                tier_th = 2
            elif has_imp_th:
                tier_th = 1
            else:
                tier_th = 0
            rk_th = (tier_th, tech_prio_th, has_imp_th, idx_th)
            if tier_th > 0 and rk_th > best_th_rank:
                best_th_rank = rk_th
                best_th_sc = sc_th
        if best_th_sc is not None:
            st_b = float(getattr(best_th_sc, "start_sec", 0.0) or 0.0)
            dur_b = float(getattr(best_th_sc, "duration", 2.0) or 2.0)
            spd_b = max(0.20, float(getattr(best_th_sc, "speed_factor", 1.0) or 1.0))
            anchor_imp = float(getattr(best_th_sc, "impact_sec", 0.0) or 0.0)
            if anchor_imp <= 0.1:
                anchor_imp = st_b + dur_b * spd_b * 0.45
            cap_b = str(getattr(best_th_sc, "caption", "") or "")
            tech_hint_b = (
                "들어찍기 (head_kick)"
                if (any(k in cap_b for k in ("들어찍기", "내려찍기")) or best_is_axe)
                else best_tech_for_hook
            )
            picked_th_sec = pick_climax_thumbnail_frame_with_vision(
                video_path=str(best_th_sc.media_path),
                impact_sec=anchor_imp,
                focus_athlete=norm_focus_ath if norm_focus_ath in ("blue", "red") else "blue",
                technique_hint=tech_hint_b,
                caption_hint=cap_b,
                focus_x=float(getattr(best_th_sc, "video_focus_x", 0.5) or 0.5),
                focus_y=float(getattr(best_th_sc, "video_focus_y", 0.55) or 0.55),
                video_zoom=float(getattr(best_th_sc, "video_zoom", 1.45) or 1.45),
                track_points=getattr(best_th_sc, "track_points", None),
                clip_start_sec=st_b,
                use_ai=use_ai,
            )
            if picked_th_sec is not None:
                mp_b = str(best_th_sc.media_path)
                for sc_apply in scenes:
                    if sc_apply.media_type != "video" or bool(getattr(sc_apply, "reverse", False)):
                        continue
                    if str(sc_apply.media_path) != mp_b:
                        continue
                    st_a = float(getattr(sc_apply, "start_sec", 0.0) or 0.0)
                    dur_a = float(getattr(sc_apply, "duration", 2.0) or 2.0)
                    spd_a = max(0.20, float(getattr(sc_apply, "speed_factor", 1.0) or 1.0))
                    if (st_a - 0.50) <= picked_th_sec <= (st_a + dur_a * spd_a + 0.30):
                        sc_apply.thumbnail_sec = picked_th_sec

    return ShortsStoryboard(
        mode="auto",
        theme="reel",
        voice_style="none",
        series_name=eff_series,
        episode_number=episode_number if total_episodes > 1 else 0,
        total_episodes=total_episodes if total_episodes > 1 else 0,
        episode_summary=f"{eff_series} {episode_number}/{total_episodes}부" if total_episodes > 1 else eff_title,
        hook_text=eff_hook_text,
        thumbnail_title=eff_thumb_title,
        thumbnail_subtitle=eff_thumb_sub,
        ending_cta=eff_ending_text,
        title=eff_title,
        description=eff_description,
        first_comment=eff_first_comment,
        hashtags=list(copy_info["hashtags"]),
        mood=str(spec["mood"]),
        bgm_path=resolved_bgm_path,
        bgm_volume=resolved_bgm_volume,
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
    enable_impact_zoom: Optional[bool] = None,
    strike_first_model_mode: str = "auto",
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
                enable_impact_zoom=enable_impact_zoom,
                strike_first_model_mode=strike_first_model_mode,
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
                strike_first_model_mode=strike_first_model_mode,
                auto_scoreboard_prescan=True,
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
            is_match_dom = (shared_category == "sparring_competition" or eff_preset_key == "action_match")
            if is_match_dom and v_dur >= 25.0:
                from modules.sns.storage_cleanup import extract_athlete_name_for_archive

                ath_name_dom = extract_athlete_name_for_archive(
                    title=title_override or memo,
                    source_files=[v_path],
                )
                chrono_hl = _refine_and_verify_match_highlights(
                    video_path=v_path,
                    raw_highlights=native_dir["highlights"],
                    total_dur=v_dur,
                    focus_athlete=focus_athlete,
                    use_ai=use_ai,
                    use_vision=use_vision,
                    max_keep=min(14, max(6, n_parts * 5)),
                    athlete_name=ath_name_dom,
                    pre_sb_scan=native_dir.get("sb_scan"),
                    faceoff_candidates=native_dir.get("faceoff_candidates"),
                )
            else:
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
                if is_match_dom and chunk_hl and "duration" in chunk_hl[0]:
                    cuts_p = [dict(ch) for ch in chunk_hl[:per_part_max]]
                else:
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
                        "hard_start_sec": round(b_st, 2),
                        "duration": round(b_dur, 2),
                        "score": 0.78,
                        "impact_score": 8,
                        "video_duration": bd,
                        "speed_factor": 1.0,
                    })
                if cuts_p:
                    for c in cuts_p:
                        cur_d = float(c.get("duration") or 2.6)
                        min_cap = 1.25 if c.get("hard_end_sec") is not None else 1.8
                        c_stype = str(c.get("primary_strike_type") or c.get("action_tag") or "").lower()
                        max_cap = 5.6 if c.get("is_combo_cut") else (4.2 if c_stype in ("throw_score", "crouch_spin_kick") else 3.6)
                        cap_d = round(max(min_cap, min(max_cap, cur_d)), 2)
                        if c.get("hard_end_sec") is not None:
                            try:
                                he_lim = float(c["hard_end_sec"]) - float(c["start_sec"])
                                if he_lim >= 0.85:
                                    cap_d = round(min(cap_d, he_lim), 2)
                            except (TypeError, ValueError):
                                pass
                        vd = float(c.get("video_duration") or 0.0)
                        if vd > 0.5:
                            cap_d = round(min(cap_d, max(1.0, vd - float(c["start_sec"]))), 2)
                        c["duration"] = max(0.85 if c.get("hard_end_sec") is not None else 1.4, cap_d)
                        if is_match_dom and not c.get("is_ceremony"):
                            c["speed_factor"] = 1.0
                        elif c.get("is_ceremony"):
                            c["speed_factor"] = 1.0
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
                        "hard_start_sec": round(b_st, 2),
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
                enable_impact_zoom=enable_impact_zoom,
                auto_highlights_mode=True,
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
                enable_impact_zoom=enable_impact_zoom,
                auto_highlights_mode=True,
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
