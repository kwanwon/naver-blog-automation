# -*- coding: utf-8 -*-
"""Korean Neural TTS narrator (Gemini 2.5 Flash TTS + free edge-tts) with tight duration sync."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Dict, Optional, Tuple

from modules.sns.media_utils import find_ffmpeg, find_ffprobe, run_subprocess_safe
from modules.sns.models import DEFAULT_SPEECH_RATE, MAX_SPEECH_RATE, MIN_SPEECH_RATE, ShortsStoryboard

_EDGE_RATE_BASELINE = 1.2

VOICE_PROFILES: Dict[str, Dict[str, Any]] = {
    "gemini_story": {
        "engine": "gemini",
        "model": os.getenv("AI_MODEL_TTS_PRIMARY", "gemini-3.8-flash-lite-tts"),
        "fallback_models": [os.getenv("AI_MODEL_TTS_FALLBACK", "gemini-3.8-flash-tts")],
        "voice": "Puck",
        "tempo": 1.30,
        "speech_style": "energetic, warm trustworthy Korean instructor delivery with clear dynamic emphasis, brief natural pauses before key points, lively pitch variation, never flat or robotic",
        "fallback": "hyunsu_bright",
        "label": "⚡ 활기찬 남성 쇼츠 크리에이터 (Gemini 3.8 Lite · 기본 추천 · 1분 12~24원)",
    },
    "gemini_bright_f": {
        "engine": "gemini",
        "model": os.getenv("AI_MODEL_TTS_PRIMARY", "gemini-3.8-flash-lite-tts"),
        "fallback_models": [os.getenv("AI_MODEL_TTS_FALLBACK", "gemini-3.8-flash-tts")],
        "voice": "Kore",
        "tempo": 1.30,
        "speech_style": "bright, warm trustworthy Korean instructor delivery with clear dynamic emphasis, brief natural pauses before key points, crisp conversational rhythm, never flat or robotic",
        "fallback": "female_bright",
        "label": "✨ 밝고 통통 튀는 여성 초실사 성우 (Gemini 3.8 Lite · 1분 12~24원)",
    },
    "gemini_news": {
        "engine": "gemini",
        "model": os.getenv("AI_MODEL_TTS_PRIMARY", "gemini-3.8-flash-lite-tts"),
        "fallback_models": [os.getenv("AI_MODEL_TTS_FALLBACK", "gemini-3.8-flash-tts")],
        "voice": "Charon",
        "tempo": 1.30,
        "speech_style": "sharp, urgent, fast-paced investigative news YouTuber voice with crisp punchy emphasis",
        "fallback": "hyunsu_news",
        "label": "🔥 뉴스·탐사 남성 초실사 성우 (Gemini 3.8 Lite · 뉴스 기본 · 1분 12~24원)",
    },
    "female_bright": {
        "engine": "edge",
        "voice": "ko-KR-SunHiNeural",
        "rate": "+26%",
        "pitch": "+4Hz",
        "fallback": "",
        "label": "🎙️ 여성 밝고 빠른 쇼츠 톤 (무료 0원 · 절약형)",
    },
    "hyunsu_news": {
        "engine": "edge",
        "voice": "ko-KR-HyunsuMultilingualNeural",
        "rate": "+28%",
        "pitch": "+0Hz",
        "fallback": "male_calm",
        "label": "🎙️ 남성 초고속 뉴스·해설 (무료 0원 · 절약형)",
    },
    "hyunsu_bright": {
        "engine": "edge",
        "voice": "ko-KR-HyunsuMultilingualNeural",
        "rate": "+28%",
        "pitch": "+4Hz",
        "fallback": "male_calm",
        "label": "🎙️ 남성 활기차고 빠른 대화체 (무료 0원)",
    },
    "male_news": {
        "engine": "edge",
        "voice": "ko-KR-HyunsuMultilingualNeural",
        "rate": "+24%",
        "pitch": "+0Hz",
        "fallback": "male_calm",
        "label": "🎙️ 남성 파워/뉴스 (무료 0원)",
    },
    "male_calm": {
        "engine": "edge",
        "voice": "ko-KR-InJoonNeural",
        "rate": "+12%",
        "pitch": "-2Hz",
        "label": "🎙️ 남성 차분한 아나운서 (무료 0원)",
    },
    "openai_news": {
        "engine": "openai",
        "model": os.getenv("OPENAI_TTS_MODEL", ""),
        "voice": "onyx",
        "speed": 1.18,
        "instructions": (
            "Speak in Korean like an authoritative, fast-paced investigative news YouTuber. "
            "Deliver facts with crisp clarity, natural human breathing, serious conviction, "
            "and energetic forward momentum. Never sound robotic or slow."
        ),
        "fallback": "gemini_news",
        "label": "🎙️ 뉴스 성우 (자동 전환 → Gemini 3.8 Lite / 무료)",
    },
    "openai_story": {
        "engine": "openai",
        "model": os.getenv("OPENAI_TTS_MODEL", ""),
        "voice": "coral",
        "speed": 1.16,
        "instructions": (
            "Speak in Korean like a lively, friendly, fast-paced YouTube Shorts creator "
            "explaining exciting kids martial arts highlights. Natural conversational rhythm, "
            "upbeat energy, zero stiff announcer tone."
        ),
        "fallback": "gemini_bright_f",
        "label": "🎙️ 대화체 성우 (자동 전환 → Gemini 3.8 Lite / 무료)",
    },
    "none": {
        "engine": "none",
        "voice": "",
        "rate": "+0%",
        "pitch": "+0Hz",
        "label": "🔇 성우 목소리 끄기",
    },
}

_SSL_CA_LOADED = False
_THREAD_STATE = threading.local()


_CONNECTIVE_PAUSE_RE = re.compile(
    r"(당겨|굽혀|접어|세워|낮춰|펴서|들고|말고|잡고|놓고|보고|하고|되고|있고|없고|않고|"
    r"지만|는데|은데|는데도|면서|으며|다면|라면|으면|니까|어서|아서|해서|도록|려면|려고)$"
)
_AUX_NEXT_WORD_RE = re.compile(
    r"^(있|없|않|못|보|주|드리|두|놓|버리|지|되|계시|말|싶|같|나|오|가|내|대|쌓|먹|빠지|수|것|때|등|줄|뿐)"
)


def _add_natural_korean_pauses(text: str) -> str:
    """Insert subtle breathing commas at Korean clause boundaries so TTS doesn't run words together."""
    clean = re.sub(r"\s+", " ", str(text or "").replace("*", "")).strip()
    if not clean:
        return ""

    sentences = re.split(r"((?<=[.!?])\s+)", clean)
    rebuilt_sentences: list[str] = []

    for part in sentences:
        if not part or part.isspace():
            if part:
                rebuilt_sentences.append(part)
            continue

        # Only auto-pause sentences that have a long comma-free span >= 12 non-space chars
        words = part.split(" ")
        if len(words) < 3:
            rebuilt_sentences.append(part)
            continue

        out_words: list[str] = []
        chars_since_pause = 0

        for idx, word in enumerate(words):
            if "," in word:
                out_words.append(word)
                chars_since_pause = 0
                continue

            chars_since_pause += len(word)
            has_next = idx < len(words) - 1
            if has_next:
                next_word = words[idx + 1]
                remaining_chars = sum(len(w) for w in words[idx + 1 :])
                # Check comma-free window ahead & behind, plus clause ending and auxiliary guard
                if (
                    chars_since_pause >= 6
                    and remaining_chars >= 3
                    and not word.endswith((",", ".", "?", "!", ":", ";"))
                    and _CONNECTIVE_PAUSE_RE.search(word)
                    and not _AUX_NEXT_WORD_RE.match(next_word)
                ):
                    # Ensure span has >= 12 non-space chars around this potential break or no comma in sentence
                    total_no_comma = "," not in part or (chars_since_pause + remaining_chars >= 12)
                    if total_no_comma and len(part.replace(" ", "")) >= 12:
                        out_words.append(f"{word},")
                        chars_since_pause = 0
                        continue

            out_words.append(word)

        rebuilt_sentences.append(" ".join(out_words))

    return "".join(rebuilt_sentences).strip()


def _clean_tts_text(raw: str) -> str:
    """Strip visual emphasis markers and add natural breath commas so TTS reads natural Korean."""
    text = str(raw or "").replace("*", "").strip()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"([.!?])\s*[,;:·]+", r"\1", text)
    text = re.sub(r"[,;:·]+$", ".", text)
    return _add_natural_korean_pauses(text)


def _adjust_edge_rate(base_rate: str, speech_speed: str) -> str:
    """Shift edge-tts percentage rate string by speech_speed preset ('slow'|'normal'|'fast')."""
    m = re.search(r"([+-]?\d+)", str(base_rate or "0"))
    base_pct = int(m.group(1)) if m else 0
    sp = str(speech_speed or "normal").strip().lower()
    delta = 10 if sp == "fast" else (-8 if sp == "slow" else 0)
    clamped = max(0, min(45, base_pct + delta))
    return f"+{clamped}%"


def _speed_multiplier(speech_speed: str) -> float:
    sp = str(speech_speed or "normal").strip().lower()
    if sp == "fast":
        return 1.09
    if sp == "slow":
        return 0.93
    return 1.0


def resolve_effective_speech_rate(
    speech_speed: str = "normal",
    speech_rate: float = 0.0,
    default_rate: Optional[float] = None,
) -> float:
    """Resolve effective numeric speech rate multiplier (defaults to persisted setting or 1.2x)."""
    try:
        explicit = float(speech_rate or 0.0)
    except (TypeError, ValueError):
        explicit = 0.0
    if explicit > 0.0:
        return round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, explicit)), 2)

    if default_rate is not None:
        base = float(default_rate)
    else:
        try:
            from modules.sns.two_track_automator import get_shorts_speech_rate

            base = float(get_shorts_speech_rate())
        except Exception:
            base = DEFAULT_SPEECH_RATE
    sp = str(speech_speed or "normal").strip().lower()
    if sp == "fast":
        return round(min(MAX_SPEECH_RATE, base + 0.10), 2)
    if sp == "slow":
        return round(max(MIN_SPEECH_RATE, base - 0.15), 2)
    return round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, base)), 2)


def _adjust_edge_rate_by_multiplier(base_rate: str, eff_rate: float) -> str:
    """Shift edge-tts percentage rate relative to 1.2x baseline (1.2x keeps +26%/+28%)."""
    m = re.search(r"([+-]?\d+)", str(base_rate or "0"))
    base_pct = int(m.group(1)) if m else 0
    delta = int(round((float(eff_rate) - _EDGE_RATE_BASELINE) * 100.0))
    clamped = max(-15, min(45, base_pct + delta))
    return f"{clamped:+d}%" if clamped != 0 else "+0%"


def compute_scene_voice_padding(
    scene_index: int,
    total_scenes: int,
    transition_sec: float = 0.22,
    tight: bool = False,
) -> Tuple[float, float]:
    """Compute (lead_sec, tail_sec) silence padding around a scene voiceover for natural transition breathing."""
    t_sec = max(0.0, float(transition_sec or 0.0))
    is_last = scene_index >= max(1, int(total_scenes)) - 1
    if tight:
        lead_sec = 0.05 if scene_index <= 0 else round(t_sec + 0.12, 2)
        tail_sec = 0.42 if is_last else round(t_sec + 0.16, 2)
        return lead_sec, tail_sec
    lead_sec = 0.06 if scene_index <= 0 else round(t_sec + 0.12, 2)
    tail_sec = 0.42 if is_last else 0.34
    return lead_sec, tail_sec


def probe_audio_duration(audio_path: str) -> float:
    """Measure exact duration in seconds of an audio file using ffprobe (or ffmpeg fallback)."""
    if not audio_path or not os.path.isfile(audio_path):
        return 0.0
    try:
        ffprobe = find_ffprobe()
    except FileNotFoundError:
        try:
            ffmpeg = find_ffmpeg()
            proc = run_subprocess_safe(
                [ffmpeg, "-hide_banner", "-i", audio_path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
            if m:
                return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            pass
        return 0.0
    try:
        proc = run_subprocess_safe(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                audio_path,
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode != 0:
            return 0.0
        info = json.loads(proc.stdout or "{}")
    except Exception:
        return 0.0
    fmt_dur = (info.get("format") or {}).get("duration")
    if fmt_dur is not None:
        try:
            val = float(fmt_dur)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    for stream in info.get("streams") or []:
        if stream.get("duration") is not None:
            try:
                val = float(stream["duration"])
                if val > 0:
                    return val
            except (TypeError, ValueError):
                pass
    return 0.0


def _ensure_edge_ca_bundle() -> None:
    """Load corporate/proxy CA certificate bundle into edge_tts SSL context if provided."""
    global _SSL_CA_LOADED
    if _SSL_CA_LOADED:
        return
    env_ca = os.getenv("SSL_CERT_FILE") or os.getenv("REQUESTS_CA_BUNDLE") or ""
    if env_ca and os.path.isfile(env_ca):
        try:
            import edge_tts.network as edge_net

            edge_net.SSL_CTX.load_verify_locations(cafile=env_ca)
        except Exception:
            pass
    _SSL_CA_LOADED = True


async def _edge_tts_save_async(
    text: str,
    out_mp3: str,
    voice: str,
    rate: str,
    pitch: str,
    attempt_timeout_sec: float = 16.0,
    max_attempts: int = 4,
) -> None:
    import edge_tts

    _ensure_edge_ca_bundle()
    # Do NOT pass proxy=... explicitly; Bing WSS returns 403 when forced through local HTTP proxy
    retry_delays = (0.7, 1.4, 2.2)
    for attempt in range(max(1, int(max_attempts))):
        eff_pitch = pitch
        try:
            communicator = edge_tts.Communicate(
                text=text,
                voice=voice,
                rate=rate,
                pitch=eff_pitch,
                connect_timeout=8,
                receive_timeout=14,
            )
            await asyncio.wait_for(communicator.save(out_mp3), timeout=attempt_timeout_sec)
            if os.path.isfile(out_mp3) and os.path.getsize(out_mp3) >= 256:
                return
            raise RuntimeError("Edge TTS produced empty MP3 output")
        except Exception:
            if attempt >= max_attempts - 1:
                raise
            delay = retry_delays[min(attempt, len(retry_delays) - 1)]
            await asyncio.sleep(delay)


def _run_coro_safely(coro, timeout_sec: float) -> None:
    """Run an asyncio coroutine whether or not the current thread already runs an event loop."""
    try:
        asyncio.get_running_loop()
        has_loop = True
    except RuntimeError:
        has_loop = False

    if not has_loop:
        asyncio.run(asyncio.wait_for(coro, timeout=timeout_sec))
        return

    errors: list[BaseException] = []

    def _runner() -> None:
        try:
            asyncio.run(asyncio.wait_for(coro, timeout=timeout_sec))
        except BaseException as exc:  # pragma: no cover - defensive thread bridge
            errors.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join(timeout=timeout_sec + 2.0)
    if thread.is_alive():
        raise TimeoutError(f"Edge TTS timed out after {timeout_sec:.1f}s")
    if errors:
        raise errors[0]


def _gemini_tts_save(text: str, out_mp3: str, profile: Dict[str, Any]) -> None:
    """Generate expressive Korean TTS via Gemini 3.8/3.1 Flash TTS REST API."""
    import requests

    from modules.sns.sns_copywriter import _resolve_api_keys

    gemini_key, _ = _resolve_api_keys()
    if not gemini_key:
        raise RuntimeError("Gemini API key is not configured.")

    primary_model = str(profile.get("model") or os.getenv("AI_MODEL_TTS_PRIMARY", "gemini-3.8-flash-lite-tts"))
    candidate_models = [primary_model]
    for fb_m in profile.get("fallback_models") or []:
        m_str = str(fb_m or "").strip()
        if m_str and m_str not in candidate_models:
            candidate_models.append(m_str)

    locked_model = str(getattr(_THREAD_STATE, "locked_gemini_model", "") or "").strip()
    if locked_model and locked_model in candidate_models:
        candidate_models = [locked_model]

    voice_name = str(profile.get("voice") or "Puck")
    speech_style = str(profile.get("speech_style") or "").strip()

    last_err: Exception | None = None
    raw_audio = b""
    mime_type = "audio/L16;codec=pcm;rate=24000"
    used_model = ""

    for model_name in candidate_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        use_speech_meta = bool(speech_style and "3.8" in model_name)
        for attempt in range(3):
            part: Dict[str, Any] = {"text": text}
            if use_speech_meta:
                part["speechMetadata"] = {"style": speech_style}
            payload = {
                "contents": [{"role": "user", "parts": [part]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": voice_name},
                        }
                    },
                },
            }
            try:
                resp = requests.post(
                    url,
                    headers={"x-goog-api-key": gemini_key},
                    json=payload,
                    timeout=18,
                )
                if resp.status_code in (429, 503) and attempt < 2:
                    wait_sec = 2.0 * (attempt + 1)
                    print(
                        f"[Step 2] [TTSNarrator] Gemini TTS({model_name}) 일시 대기({resp.status_code}), "
                        f"{wait_sec:.0f}초 후 재시도 (상태: 시도)"
                    )
                    time.sleep(wait_sec)
                    continue
                if resp.status_code == 400:
                    low_err = resp.text.lower()
                    if use_speech_meta and ("speech metadata" in low_err or "speechmetadata" in low_err):
                        use_speech_meta = False
                        continue
                    if "should only be used for tts" in low_err and attempt < 2:
                        continue
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                resp_data = resp.json()
                candidates = resp_data.get("candidates") or []
                parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
                inline = next(
                    (
                        p.get("inlineData")
                        for p in parts
                        if isinstance(p, dict)
                        and isinstance(p.get("inlineData"), dict)
                        and p["inlineData"].get("data")
                    ),
                    {},
                )
                b64_data = str(inline.get("data") or "")
                cand_mime = str(inline.get("mimeType") or "audio/L16;codec=pcm;rate=24000")
                if not b64_data:
                    raise RuntimeError("Gemini TTS returned empty inlineData audio.")
                cand_raw = base64.b64decode(b64_data)
                if len(cand_raw) < 512:
                    raise RuntimeError("Gemini TTS decoded audio is too short.")
                raw_audio = cand_raw
                mime_type = cand_mime
                used_model = model_name
                break
            except Exception as exc:
                last_err = exc
                if attempt < 2 and ("429" in str(exc) or "only be used for TTS" in str(exc)):
                    time.sleep(1.2)
                    continue
                break
        if len(raw_audio) >= 512:
            if used_model and getattr(_THREAD_STATE, "lock_gemini_model", False):
                _THREAD_STATE.locked_gemini_model = used_model
            break
    if len(raw_audio) < 512:
        if last_err:
            raise last_err
        raise RuntimeError("Gemini TTS returned no valid audio data.")

    is_wav = raw_audio[:4] == b"RIFF" or "wav" in mime_type.lower()
    rate_match = re.search(r"rate=(\d+)", mime_type)
    sample_rate = int(rate_match.group(1)) if rate_match else 24000

    suffix = ".wav" if is_wav else ".pcm"
    fd, raw_tmp = tempfile.mkstemp(prefix="lion_gem_tts_", suffix=suffix, dir=os.path.dirname(out_mp3) or None)
    os.close(fd)
    try:
        with open(raw_tmp, "wb") as f:
            f.write(raw_audio)
        ffmpeg = find_ffmpeg()
        if is_wav:
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                raw_tmp,
                "-c:a",
                "libmp3lame",
                "-b:a",
                "128k",
                out_mp3,
            ]
        else:
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "s16le",
                "-ar",
                str(sample_rate),
                "-ac",
                "1",
                "-i",
                raw_tmp,
                "-c:a",
                "libmp3lame",
                "-b:a",
                "128k",
                out_mp3,
            ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=20)
        if proc.returncode != 0 or not os.path.isfile(out_mp3):
            raise RuntimeError(f"FFmpeg audio->MP3 convert failed: {proc.stderr[-300:]}")
    finally:
        if os.path.isfile(raw_tmp):
            try:
                os.remove(raw_tmp)
            except OSError:
                pass


def _openai_tts_save(text: str, out_mp3: str, profile: Dict[str, Any]) -> None:
    """Optional OpenAI TTS save; auto-falls back when OPENAI_TTS_MODEL is unset or retired (2027-01-06)."""
    from openai import OpenAI

    from modules.sns.sns_copywriter import _resolve_api_keys

    model = str(os.getenv("OPENAI_TTS_MODEL") or profile.get("model") or "").strip()
    retired_tts = {"", "tts-1", "tts-1-hd", "gpt-4o-mini-tts", "gpt-4o-mini-tts-2025-12-15"}
    if model.lower() in retired_tts:
        raise RuntimeError("OpenAI legacy TTS endpoints (tts-1 / gpt-4o-mini-tts) are deprecated; falling back.")

    _, openai_key = _resolve_api_keys()
    if not openai_key:
        raise RuntimeError("OpenAI API key is not configured.")

    client = OpenAI(api_key=openai_key, timeout=30.0)
    voice = str(profile.get("voice") or "onyx")
    speed = float(profile.get("speed") or 1.15)
    instructions = str(profile.get("instructions") or "").strip()

    kwargs: Dict[str, Any] = {
        "model": model,
        "voice": voice,
        "input": text,
        "speed": speed,
        "response_format": "mp3",
    }
    if instructions and model not in ("tts-1", "tts-1-hd"):
        kwargs["instructions"] = instructions

    resp = client.audio.speech.create(**kwargs)
    audio_bytes = getattr(resp, "content", None)
    if audio_bytes is None and hasattr(resp, "read"):
        audio_bytes = resp.read()
    if not audio_bytes or len(audio_bytes) < 256:
        raise RuntimeError("OpenAI TTS returned empty audio payload.")

    with open(out_mp3, "wb") as f:
        f.write(audio_bytes)


def _trim_and_normalize_voice(raw_mp3: str, out_mp3: str, tempo: float = 1.0) -> None:
    """Conservatively strip dead silence while preserving natural trailing syllable decay, apply tempo, and normalize."""
    ffmpeg = find_ffmpeg()
    parts = [
        "silenceremove=start_periods=1:start_duration=0.01:start_threshold=-55dB:start_silence=0.03,"
        "areverse,silenceremove=start_periods=1:start_duration=0.01:start_threshold=-55dB:start_silence=0.10,areverse"
    ]
    if 0.75 <= tempo < 0.99 or 1.01 < tempo <= 1.6:
        parts.append(f"atempo={tempo:.2f}")
    parts.append("aresample=48000,dynaudnorm=f=150:g=15:m=5")
    filter_expr = ",".join(parts)

    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        raw_mp3,
        "-af",
        filter_expr,
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        out_mp3,
    ]
    proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=20)
    if proc.returncode == 0 and os.path.isfile(out_mp3) and os.path.getsize(out_mp3) >= 512:
        dur = probe_audio_duration(out_mp3)
        if dur >= 0.35:
            return
    shutil.copy2(raw_mp3, out_mp3)


def _synthesize_with_profile(
    clean: str,
    raw_mp3: str,
    profile: Dict[str, Any],
    timeout_sec: float,
    speech_speed: str = "normal",
    speech_rate: float = 0.0,
) -> float:
    """Synthesize to raw_mp3 and return post-process tempo factor."""
    engine = str(profile.get("engine") or "edge")
    eff_rate = resolve_effective_speech_rate(speech_speed=speech_speed, speech_rate=speech_rate)
    if engine == "gemini":
        eff_profile = dict(profile)
        if eff_rate >= 1.30:
            base_style = str(eff_profile.get("speech_style") or "").strip()
            eff_profile["speech_style"] = (
                f"{base_style}, brisk energetic punchy YouTube Shorts delivery with zero sluggishness"
                if base_style
                else "brisk energetic punchy YouTube Shorts delivery with zero sluggishness"
            )
        _gemini_tts_save(clean, raw_mp3, eff_profile)
        return round(min(1.50, max(0.80, eff_rate)), 3)
    if engine == "openai":
        eff_profile = dict(profile)
        eff_profile["speed"] = round(min(1.50, max(0.80, eff_rate)), 2)
        _openai_tts_save(clean, raw_mp3, eff_profile)
        return 1.0
    if engine == "edge":
        explicit_rate = float(speech_rate or 0.0)
        if explicit_rate > 0.0 or (
            str(speech_speed or "normal").strip().lower() == "normal"
            and abs(eff_rate - _EDGE_RATE_BASELINE) > 0.01
        ):
            rate_str = _adjust_edge_rate_by_multiplier(str(profile["rate"]), eff_rate)
        else:
            rate_str = _adjust_edge_rate(str(profile["rate"]), speech_speed)
        _run_coro_safely(
            _edge_tts_save_async(
                text=clean,
                out_mp3=raw_mp3,
                voice=str(profile["voice"]),
                rate=rate_str,
                pitch=str(profile["pitch"]),
            ),
            timeout_sec=timeout_sec,
        )
        return 1.0
    raise ValueError(f"Unsupported TTS engine: {engine}")


def synthesize_text(
    text: str,
    out_mp3: str,
    voice_style: str = "gemini_story",
    timeout_sec: float = 65.0,
    speech_speed: str = "normal",
    speech_rate: float = 0.0,
    allow_fallback: bool = True,
) -> Tuple[str, float]:
    """Synthesize spoken Korean MP3 and return (file_path, exact_duration_sec)."""
    profile = VOICE_PROFILES.get(voice_style) or VOICE_PROFILES["gemini_story"]
    engine = str(profile.get("engine") or "edge")
    clean = _clean_tts_text(text)
    if engine == "none" or not clean:
        return "", 0.0

    abs_out = os.path.abspath(out_mp3)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)

    can_fallback = bool(allow_fallback) and not bool(getattr(_THREAD_STATE, "disable_per_scene_fallback", False))

    fd, raw_tmp = tempfile.mkstemp(prefix="lion_tts_raw_", suffix=".mp3", dir=parent or None)
    os.close(fd)
    try:
        tempo = 1.0
        active_key = voice_style if voice_style in VOICE_PROFILES else "gemini_bright_f"
        tried_keys: set[str] = set()
        while True:
            tried_keys.add(active_key)
            active_profile = VOICE_PROFILES[active_key]
            try:
                if float(speech_rate or 0.0) > 0.0:
                    tempo = _synthesize_with_profile(
                        clean,
                        raw_tmp,
                        active_profile,
                        timeout_sec=timeout_sec,
                        speech_speed=speech_speed,
                        speech_rate=float(speech_rate),
                    )
                elif str(speech_speed or "normal").strip().lower() != "normal":
                    tempo = _synthesize_with_profile(
                        clean, raw_tmp, active_profile, timeout_sec=timeout_sec, speech_speed=speech_speed
                    )
                else:
                    tempo = _synthesize_with_profile(clean, raw_tmp, active_profile, timeout_sec=timeout_sec)
                break
            except Exception as err:
                fb_key = str(active_profile.get("fallback") or "")
                if can_fallback and fb_key and fb_key in VOICE_PROFILES and fb_key not in tried_keys:
                    print(
                        f"[Step 2] [TTSNarrator] 성우({active_key}) 실패({err}) -> "
                        f"폴백({fb_key}) 전환 (상태: 시도)"
                    )
                    active_key = fb_key
                    continue
                raise

        if not os.path.isfile(raw_tmp) or os.path.getsize(raw_tmp) < 256:
            raise RuntimeError(f"Empty TTS output generated for: {clean[:20]}")

        _trim_and_normalize_voice(raw_tmp, abs_out, tempo=tempo)
        if not os.path.isfile(abs_out) or os.path.getsize(abs_out) < 256:
            raise RuntimeError(f"Empty normalized TTS output generated for: {clean[:20]}")

        dur = probe_audio_duration(abs_out)
        return abs_out, dur
    finally:
        if os.path.isfile(raw_tmp):
            try:
                os.remove(raw_tmp)
            except OSError:
                pass


def synthesize_storyboard_voices(
    storyboard: ShortsStoryboard,
    work_dir: str,
    allow_silent_fallback: bool = False,
    extra_tail_scene: Optional[Any] = None,
) -> bool:
    """Generate per-scene TTS voiceovers with single-voice lock, Pass-2 recovery, and mute/half-mute protection."""
    if storyboard.voice_style == "none":
        return False

    ordered = storyboard.ordered_scenes()
    if extra_tail_scene is not None:
        ordered = [*ordered, extra_tail_scene]
    total_scenes = len(ordered)
    t_sec = float(getattr(storyboard.render, "transition_sec", 0.22) or 0.0)
    speech_speed = str(getattr(storyboard.render, "speech_speed", "normal") or "normal").strip().lower()
    explicit_rate = float(getattr(storyboard.render, "speech_rate", 0.0) or 0.0)
    eff_rate = resolve_effective_speech_rate(speech_speed=speech_speed, speech_rate=explicit_rate)
    target_dur = float(getattr(storyboard.render, "target_duration_sec", 0.0) or 0.0)
    tight_pad = (speech_speed == "fast") or (eff_rate >= 1.25) or (0.0 < target_dur <= 45.0)

    # Build whole-storyboard single-voice fallback chain so a video NEVER mixes two different narrators
    start_key = storyboard.voice_style if storyboard.voice_style in VOICE_PROFILES else "gemini_story"
    voice_chain: list[str] = []
    cur_key = start_key
    while cur_key and cur_key in VOICE_PROFILES and cur_key not in voice_chain:
        voice_chain.append(cur_key)
        cur_key = str(VOICE_PROFILES[cur_key].get("fallback") or "").strip()

    prev_disable_fb = getattr(_THREAD_STATE, "disable_per_scene_fallback", False)
    prev_lock_gem = getattr(_THREAD_STATE, "lock_gemini_model", False)
    prev_locked_model = getattr(_THREAD_STATE, "locked_gemini_model", "")

    last_succeeded_count = 0
    last_remaining_failures: list[Tuple[int, Any, str, str]] = []

    try:
        _THREAD_STATE.disable_per_scene_fallback = True
        _THREAD_STATE.lock_gemini_model = True

        for chain_idx, candidate_voice in enumerate(voice_chain):
            _THREAD_STATE.locked_gemini_model = ""
            engine = str((VOICE_PROFILES.get(candidate_voice) or {}).get("engine") or "edge")
            for sc in ordered:
                sc.voice_path = ""

            succeeded_count = 0
            failed_scenes: list[Tuple[int, Any, str, str]] = []

            for idx, scene in enumerate(ordered):
                spoken = _clean_tts_text(scene.narration or scene.caption)
                if not spoken:
                    continue
                out_mp3 = os.path.join(work_dir, f"voice_{idx:02d}.mp3")
                try:
                    if idx > 0:
                        if engine == "gemini":
                            time.sleep(0.6)
                        elif engine == "edge":
                            time.sleep(0.4)
                    if explicit_rate > 0.0:
                        path, voice_dur = synthesize_text(
                            spoken,
                            out_mp3,
                            voice_style=candidate_voice,
                            speech_speed=speech_speed,
                            speech_rate=explicit_rate,
                        )
                    elif speech_speed != "normal":
                        path, voice_dur = synthesize_text(
                            spoken,
                            out_mp3,
                            voice_style=candidate_voice,
                            speech_speed=speech_speed,
                        )
                    else:
                        path, voice_dur = synthesize_text(spoken, out_mp3, voice_style=candidate_voice)
                    if path and voice_dur > 0.2:
                        lead_pad, tail_pad = (
                            compute_scene_voice_padding(idx, total_scenes, t_sec, tight=True)
                            if tight_pad
                            else compute_scene_voice_padding(idx, total_scenes, t_sec)
                        )
                        scene.voice_path = path
                        scene.duration = round(max(1.8, voice_dur + lead_pad + tail_pad), 2)
                        succeeded_count += 1
                    else:
                        scene.voice_path = ""
                        failed_scenes.append((idx, scene, spoken, out_mp3))
                except Exception as ex:
                    print(f"[Step 2] [TTSNarrator] 장면 {idx + 1} 1차 음성 생성 실패(재시도 예약): {ex}")
                    scene.voice_path = ""
                    failed_scenes.append((idx, scene, spoken, out_mp3))
                    low_ex = str(ex).lower()
                    if (
                        idx == 0
                        and chain_idx + 1 < len(voice_chain)
                        and any(tok in low_ex for tok in ("api key is not configured", "http 401", "http 403"))
                    ):
                        break

            remaining_failures: list[Tuple[int, Any, str, str]] = []
            if failed_scenes and not (succeeded_count == 0 and chain_idx + 1 < len(voice_chain)):
                print(
                    f"[Step 2] [TTSNarrator] 누락 장면 {len(failed_scenes)}건 2차 복구 시도 "
                    f"(장면 {[i + 1 for i, *_ in failed_scenes]}, 성우={candidate_voice}) (상태: 시도)"
                )
                time.sleep(2.0)
                for idx, scene, spoken, out_mp3 in failed_scenes:
                    try:
                        if explicit_rate > 0.0:
                            path, voice_dur = synthesize_text(
                                spoken,
                                out_mp3,
                                voice_style=candidate_voice,
                                speech_speed=speech_speed,
                                speech_rate=explicit_rate,
                            )
                        elif speech_speed != "normal":
                            path, voice_dur = synthesize_text(
                                spoken,
                                out_mp3,
                                voice_style=candidate_voice,
                                speech_speed=speech_speed,
                            )
                        else:
                            path, voice_dur = synthesize_text(spoken, out_mp3, voice_style=candidate_voice)
                        if path and voice_dur > 0.2:
                            lead_pad, tail_pad = (
                                compute_scene_voice_padding(idx, total_scenes, t_sec, tight=True)
                                if tight_pad
                                else compute_scene_voice_padding(idx, total_scenes, t_sec)
                            )
                            scene.voice_path = path
                            scene.duration = round(max(1.8, voice_dur + lead_pad + tail_pad), 2)
                            succeeded_count += 1
                            print(f"[Step 2] [TTSNarrator] 장면 {idx + 1} 2차 음성 복구 완료 (상태: 성공)")
                            continue
                    except Exception as ex2:
                        print(f"[Step 2] [TTSNarrator] 장면 {idx + 1} 2차 음성 복구 실패: {ex2}")
                    scene.voice_path = ""
                    remaining_failures.append((idx, scene, spoken, out_mp3))
            elif failed_scenes:
                remaining_failures = list(failed_scenes)

            last_succeeded_count = succeeded_count
            last_remaining_failures = remaining_failures

            if not remaining_failures:
                return succeeded_count > 0

            if chain_idx + 1 < len(voice_chain):
                next_voice = voice_chain[chain_idx + 1]
                print(
                    f"[Step 2] [TTSNarrator] 성우({candidate_voice}) 일부 장면 실패 -> "
                    f"전체 장면을 동일 성우({next_voice})로 통일 재생성 (상태: 시도)"
                )
    finally:
        _THREAD_STATE.disable_per_scene_fallback = prev_disable_fb
        _THREAD_STATE.lock_gemini_model = prev_lock_gem
        _THREAD_STATE.locked_gemini_model = prev_locked_model

    if last_remaining_failures and last_succeeded_count > 0:
        failed_nums = ", ".join(str(idx + 1) for idx, *_ in last_remaining_failures)
        raise RuntimeError(
            f"장면 {failed_nums} AI 성우 음성 생성에 실패했습니다(서버 응답 지연). "
            "중간 무음 영상을 막기 위해 중단했으니 잠시 후 다시 시도해 주세요."
        )
    if last_remaining_failures and last_succeeded_count == 0 and not allow_silent_fallback:
        raise RuntimeError(
            "모든 장면의 AI 성우 음성 생성에 실패했습니다. 네트워크·API 상태를 확인하거나 성우를 '없음'으로 선택해 주세요."
        )

    return last_succeeded_count > 0
