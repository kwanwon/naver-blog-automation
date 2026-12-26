# -*- coding: utf-8 -*-
"""Copyright-free procedural BGM synthesizer and catalog manager for v2.0 Shorts."""

from __future__ import annotations

from datetime import datetime
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import unicodedata
import wave
from typing import Any, Dict, List, Optional, Sequence, Tuple

from modules.sns.media_utils import BGM_EXTS, find_ffmpeg, run_subprocess_safe
from utils.path_utils import get_app_data_dir, get_config_dir, get_resource_path

_BGM_IO_LOCK = threading.RLock()

SAMPLE_RATE = 44100
YOUTUBE_AUDIO_LIBRARY_URL = "https://studio.youtube.com"
MIXKIT_MUSIC_URL = "https://mixkit.co/free-stock-music/"

BGM_PRESETS: Dict[str, Dict[str, str]] = {
    "energetic": {
        "filename": "energetic_dojo.mp3",
        "label": "🔥 활기찬 수련 (업비트 · 저작권 무료)",
    },
    "warm": {
        "filename": "warm_growth.mp3",
        "label": "🌿 따뜻한 성장 (감성 · 저작권 무료)",
    },
    "epic": {
        "filename": "epic_challenge.mp3",
        "label": "🏆 힘찬 도전 (대회/심사 · 저작권 무료)",
    },
    "news": {
        "filename": "news_briefing.mp3",
        "label": "📰 합기도 뉴스 (긴장감 브리핑 · 저작권 무료)",
    },
    "jump": {
        "filename": "jump_rope_beat.mp3",
        "label": "⚡ 음악줄넘기 (빠른 132 BPM · 저작권 무료)",
    },
    "fun": {
        "filename": "recreation_fun.mp3",
        "label": "🎉 레크레이션 (밝고 경쾌한 리듬 · 저작권 무료)",
    },
}


def _midi_to_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def _place_mono(buf_l: Any, buf_r: Any, start_idx: int, mono: Any, pan: float = 0.0) -> None:
    """Mix a mono grain into stereo buffers with constant-power-style pan in [-1, 1]."""
    import numpy as np

    end_idx = min(len(buf_l), start_idx + len(mono))
    if start_idx >= len(buf_l) or end_idx <= 0:
        return
    src_start = max(0, -start_idx)
    dst_start = max(0, start_idx)
    seg = mono[src_start : src_start + (end_idx - dst_start)]
    pan_clamped = max(-1.0, min(1.0, pan))
    gain_l = float(np.sqrt(0.5 * (1.0 - pan_clamped)))
    gain_r = float(np.sqrt(0.5 * (1.0 + pan_clamped)))
    buf_l[dst_start:end_idx] += seg * gain_l
    buf_r[dst_start:end_idx] += seg * gain_r


def _synth_epiano_note(freq: float, dur_sec: float, decay_rate: float = 2.4, amp: float = 0.22) -> Any:
    """Warm electric-piano note with soft harmonics and smooth attack/decay."""
    import numpy as np

    n = max(1, int(round(dur_sec * SAMPLE_RATE)))
    t = np.arange(n, dtype=np.float32) / float(SAMPLE_RATE)
    attack = np.minimum(1.0, t / 0.015)
    release_len = min(n, int(0.045 * SAMPLE_RATE))
    env = attack * np.exp(-decay_rate * t)
    if release_len > 0:
        env[-release_len:] *= np.linspace(1.0, 0.0, release_len, dtype=np.float32)

    wave_sig = (
        1.00 * np.sin(2.0 * np.pi * freq * t)
        + 0.35 * np.sin(2.0 * np.pi * (2.0 * freq) * t) * np.exp(-1.5 * t)
        + 0.12 * np.sin(2.0 * np.pi * (3.0 * freq) * t) * np.exp(-3.0 * t)
    )
    return (wave_sig * env * amp).astype(np.float32)


def _synth_pad_note(freq: float, dur_sec: float, amp: float = 0.16) -> Any:
    """Soft slow-attack pad tone for warm/epic chord beds."""
    import numpy as np

    n = max(1, int(round(dur_sec * SAMPLE_RATE)))
    t = np.arange(n, dtype=np.float32) / float(SAMPLE_RATE)
    att = np.minimum(1.0, t / 0.28)
    rel_len = min(n, int(0.35 * SAMPLE_RATE))
    env = att.copy()
    if rel_len > 0:
        env[-rel_len:] *= np.linspace(1.0, 0.0, rel_len, dtype=np.float32)
    sig = (
        0.85 * np.sin(2.0 * np.pi * freq * t)
        + 0.28 * np.sin(2.0 * np.pi * (2.0 * freq) * t)
        + 0.10 * np.sin(2.0 * np.pi * (freq * 1.003) * t)
    )
    return (sig * env * amp).astype(np.float32)


def _synth_bass_note(freq: float, dur_sec: float, amp: float = 0.28) -> Any:
    """Warm sub-bass pulse without harsh harmonics."""
    import numpy as np

    n = max(1, int(round(dur_sec * SAMPLE_RATE)))
    t = np.arange(n, dtype=np.float32) / float(SAMPLE_RATE)
    attack = np.minimum(1.0, t / 0.012)
    env = attack * np.exp(-2.8 * t)
    rel_len = min(n, int(0.03 * SAMPLE_RATE))
    if rel_len > 0:
        env[-rel_len:] *= np.linspace(1.0, 0.0, rel_len, dtype=np.float32)
    sig = 0.90 * np.sin(2.0 * np.pi * freq * t) + 0.22 * np.sin(2.0 * np.pi * (2.0 * freq) * t)
    return (sig * env * amp).astype(np.float32)


def _synth_soft_kick(amp: float = 0.34) -> Any:
    """Soft low-passed thump kick drum."""
    import numpy as np

    dur = 0.20
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / float(SAMPLE_RATE)
    freq_sweep = 48.0 + 68.0 * np.exp(-26.0 * t)
    phase = 2.0 * np.pi * np.cumsum(freq_sweep) / float(SAMPLE_RATE)
    env = np.minimum(1.0, t / 0.004) * np.exp(-16.0 * t)
    return (np.sin(phase) * env * amp).astype(np.float32)


def _synth_soft_shaker(rng: Any, amp: float = 0.055) -> Any:
    """Gentle filtered shaker pulse for rhythmic groove."""
    import numpy as np
    from scipy.signal import butter, sosfilt

    dur = 0.055
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / float(SAMPLE_RATE)
    noise = rng.normal(0.0, 1.0, n).astype(np.float32)
    sos = butter(2, [2800.0, 6200.0], btype="bandpass", fs=SAMPLE_RATE, output="sos")
    filtered = sosfilt(sos, noise).astype(np.float32)
    env = np.minimum(1.0, t / 0.005) * np.exp(-55.0 * t)
    return (filtered * env * amp).astype(np.float32)


def _synth_soft_clap(rng: Any, amp: float = 0.085) -> Any:
    """Soft low-passed clap/snare accent for upbeat/epic rhythm."""
    import numpy as np
    from scipy.signal import butter, sosfilt

    dur = 0.11
    n = int(dur * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float32) / float(SAMPLE_RATE)
    noise = rng.normal(0.0, 1.0, n).astype(np.float32)
    sos = butter(2, [900.0, 3200.0], btype="bandpass", fs=SAMPLE_RATE, output="sos")
    filtered = sosfilt(sos, noise).astype(np.float32)
    env = np.minimum(1.0, t / 0.005) * np.exp(-28.0 * t)
    return (filtered * env * amp).astype(np.float32)


def _finalize_stereo_loop(
    buf_l: Any,
    buf_r: Any,
    cutoff_hz: float,
    crossfade_ms: float = 40.0,
) -> Tuple[Any, Any]:
    """Apply warm Butterworth low-pass filter, seamless loop wrap, and -3 dBFS normalization."""
    import numpy as np
    from scipy.signal import butter, sosfilt

    sos = butter(4, cutoff_hz, btype="low", fs=SAMPLE_RATE, output="sos")
    clean_l = sosfilt(sos, buf_l).astype(np.float32)
    clean_r = sosfilt(sos, buf_r).astype(np.float32)

    fade_samples = min(len(clean_l) // 8, int(round((crossfade_ms / 1000.0) * SAMPLE_RATE)))
    if fade_samples > 16:
        fade_in = np.linspace(0.0, 1.0, fade_samples, dtype=np.float32)
        fade_out = 1.0 - fade_in
        clean_l[:fade_samples] = clean_l[:fade_samples] * fade_in + clean_l[-fade_samples:] * fade_out
        clean_r[:fade_samples] = clean_r[:fade_samples] * fade_in + clean_r[-fade_samples:] * fade_out
        clean_l = clean_l[:-fade_samples]
        clean_r = clean_r[:-fade_samples]

    peak = max(float(np.max(np.abs(clean_l))), float(np.max(np.abs(clean_r))), 1e-6)
    target_peak = 0.70  # ~ -3.0 dBFS headroom
    scale = target_peak / peak
    return (clean_l * scale).astype(np.float32), (clean_r * scale).astype(np.float32)


def _render_progression_track(
    bpm: float,
    bars_total: int,
    chords: Sequence[Tuple[int, Sequence[int]]],
    melody_notes: Sequence[int],
    mode: str,
    cutoff_hz: float,
    seed: int,
) -> Tuple[Any, Any]:
    """Synthesize a multi-bar stereo instrumental loop for a given mood preset."""
    import numpy as np

    rng = np.random.default_rng(seed)
    beat_sec = 60.0 / bpm
    bar_sec = beat_sec * 4.0
    total_sec = bars_total * bar_sec + 0.04  # Extra tail wrapped seamlessly in _finalize_stereo_loop
    total_samples = int(round(total_sec * SAMPLE_RATE))

    buf_l = np.zeros(total_samples, dtype=np.float32)
    buf_r = np.zeros(total_samples, dtype=np.float32)

    kick = _synth_soft_kick(amp=0.34 if mode != "warm" else 0.22)
    shaker = _synth_soft_shaker(rng, amp=0.055 if mode == "energetic" else 0.04)
    clap = _synth_soft_clap(rng, amp=0.08 if mode == "epic" else 0.06)

    for bar_idx in range(bars_total):
        bass_midi, chord_midis = chords[bar_idx % len(chords)]
        bar_start_sec = bar_idx * bar_sec
        bar_start_idx = int(round(bar_start_sec * SAMPLE_RATE))

        # Chord bed / rhythmic stabs
        if mode in ("energetic", "jump"):
            for beat in range(4):
                pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                for m_i, midi in enumerate(chord_midis):
                    note = _synth_epiano_note(_midi_to_hz(midi), beat_sec * 1.05, decay_rate=3.4, amp=0.11)
                    _place_mono(buf_l, buf_r, pos, note, pan=-0.25 + 0.25 * (m_i % 3))
        elif mode == "fun":
            # Playful bouncy off-beat marimba-like stabs
            for step_i, beat in enumerate((0.0, 0.75, 1.5, 2.5, 3.25)):
                pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                midi = chord_midis[step_i % len(chord_midis)] + (12 if step_i % 2 else 0)
                note = _synth_epiano_note(_midi_to_hz(midi), beat_sec * 0.7, decay_rate=5.0, amp=0.14)
                _place_mono(buf_l, buf_r, pos, note, pan=-0.25 if step_i % 2 == 0 else 0.25)
        elif mode == "news":
            # Deep documentary tension bed: sustained dark minor pad + subtle double-pulse kick (zero toy ticks)
            for m_i, midi in enumerate(chord_midis):
                pad = _synth_pad_note(_midi_to_hz(midi - 12), bar_sec * 0.98, amp=0.14)
                _place_mono(buf_l, buf_r, bar_start_idx, pad, pan=-0.22 + 0.22 * (m_i % 3))
        elif mode == "warm":
            for m_i, midi in enumerate(chord_midis):
                pad = _synth_pad_note(_midi_to_hz(midi), bar_sec * 0.98, amp=0.11)
                _place_mono(buf_l, buf_r, bar_start_idx, pad, pan=-0.3 + 0.3 * (m_i % 3))
            # Gentle Rhodes arpeggio on beats 0 and 2
            for step_i, beat_offset in enumerate((0.0, 1.5, 2.5)):
                pos = bar_start_idx + int(round(beat_offset * beat_sec * SAMPLE_RATE))
                midi = chord_midis[step_i % len(chord_midis)] + 12
                plk = _synth_epiano_note(_midi_to_hz(midi), beat_sec * 1.6, decay_rate=2.0, amp=0.12)
                _place_mono(buf_l, buf_r, pos, plk, pan=0.22 if step_i % 2 == 0 else -0.22)
        else:  # epic
            for m_i, midi in enumerate(chord_midis):
                pad = _synth_pad_note(_midi_to_hz(midi), bar_sec * 0.98, amp=0.12)
                _place_mono(buf_l, buf_r, bar_start_idx, pad, pan=-0.35 + 0.35 * (m_i % 3))
            # Rising driving arpeggio across 8 eighth-notes
            for eighth in range(8):
                pos = bar_start_idx + int(round(eighth * 0.5 * beat_sec * SAMPLE_RATE))
                midi = chord_midis[eighth % len(chord_midis)] + (12 if eighth >= 4 else 0)
                arp = _synth_epiano_note(_midi_to_hz(midi), beat_sec * 0.75, decay_rate=3.8, amp=0.11)
                _place_mono(buf_l, buf_r, pos, arp, pan=-0.3 + 0.6 * (eighth / 7.0))

        # Bassline
        if mode in ("epic", "news", "jump"):
            for eighth in range(8):
                pos = bar_start_idx + int(round(eighth * 0.5 * beat_sec * SAMPLE_RATE))
                b_note = _synth_bass_note(_midi_to_hz(bass_midi), beat_sec * 0.48, amp=0.24)
                _place_mono(buf_l, buf_r, pos, b_note, pan=0.0)
        else:
            for beat in (0.0, 2.0):
                pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                b_note = _synth_bass_note(_midi_to_hz(bass_midi), beat_sec * 1.7, amp=0.24)
                _place_mono(buf_l, buf_r, pos, b_note, pan=0.0)

        # Percussion groove
        if mode in ("energetic", "epic", "jump", "fun"):
            for beat in (0.0, 2.0):
                k_pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                _place_mono(buf_l, buf_r, k_pos, kick, pan=0.0)
            for beat in (1.0, 3.0):
                c_pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                _place_mono(buf_l, buf_r, c_pos, clap, pan=0.05)
            for eighth in range(8):
                s_pos = bar_start_idx + int(round(eighth * 0.5 * beat_sec * SAMPLE_RATE))
                _place_mono(buf_l, buf_r, s_pos, shaker, pan=0.18 if eighth % 2 else -0.18)
        elif mode == "news":
            # Quiet documentary double-heartbeat low pulse
            for beat in (0.0, 0.75, 2.0):
                k_pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                _place_mono(buf_l, buf_r, k_pos, kick * 0.65, pan=0.0)
            for beat in (1.0, 3.0):
                s_pos = bar_start_idx + int(round(beat * beat_sec * SAMPLE_RATE))
                _place_mono(buf_l, buf_r, s_pos, shaker * 0.6, pan=0.08 if beat == 1.0 else -0.08)
        else:  # warm gentle pulse
            k_pos = bar_start_idx
            _place_mono(buf_l, buf_r, k_pos, kick, pan=0.0)

        # Melodic motif (subtle, non-intrusive)
        if melody_notes:
            for step in range(4):
                m_idx = (bar_idx * 4 + step) % len(melody_notes)
                midi = melody_notes[m_idx]
                if midi <= 0:
                    continue
                pos = bar_start_idx + int(round(step * beat_sec * SAMPLE_RATE))
                m_note = _synth_epiano_note(_midi_to_hz(midi), beat_sec * 1.1, decay_rate=2.6, amp=0.12)
                _place_mono(buf_l, buf_r, pos, m_note, pan=0.15 if step % 2 == 0 else -0.15)

    return _finalize_stereo_loop(buf_l, buf_r, cutoff_hz=cutoff_hz)


def _write_mp3_from_stereo(left: Any, right: Any, out_mp3_path: str) -> str:
    import numpy as np

    abs_out = os.path.abspath(out_mp3_path)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)

    interleaved = np.empty(len(left) * 2, dtype=np.float32)
    interleaved[0::2] = np.clip(left, -1.0, 1.0)
    interleaved[1::2] = np.clip(right, -1.0, 1.0)
    pcm16 = (interleaved * 32767.0).astype("<i2")

    fd, wav_path = tempfile.mkstemp(prefix="lion_bgm_", suffix=".wav")
    os.close(fd)
    try:
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm16.tobytes())

        ffmpeg = find_ffmpeg()
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            wav_path,
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            abs_out,
        ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0 or not os.path.isfile(abs_out):
            raise RuntimeError(f"Failed to encode BGM MP3: {proc.stderr[-300:]}")
        return abs_out
    finally:
        if os.path.isfile(wav_path):
            try:
                os.remove(wav_path)
            except OSError:
                pass


def _generate_preset_track(mood: str, out_mp3_path: str) -> str:
    if mood == "warm":
        # Fmaj7 -> G6 -> Em7 -> Am7 at 92 BPM (12 bars = ~31.3s)
        chords = [
            (41, (53, 57, 60, 64)),
            (43, (55, 59, 62, 64)),
            (40, (52, 55, 59, 62)),
            (45, (57, 60, 64, 67)),
        ]
        melody = [69, 0, 72, 71, 67, 0, 71, 69, 64, 0, 67, 69, 72, 0, 71, 67]
        left, right = _render_progression_track(
            bpm=92.0,
            bars_total=12,
            chords=chords,
            melody_notes=melody,
            mode="warm",
            cutoff_hz=3500.0,
            seed=20261,
        )
    elif mood == "epic":
        # Am -> F -> C -> G at 126 BPM (16 bars = ~30.5s)
        chords = [
            (45, (57, 60, 64)),
            (41, (53, 57, 60)),
            (48, (60, 64, 67)),
            (43, (55, 59, 62)),
        ]
        melody = [69, 72, 76, 72, 69, 72, 77, 76, 72, 76, 79, 76, 74, 71, 74, 79]
        left, right = _render_progression_track(
            bpm=126.0,
            bars_total=16,
            chords=chords,
            melody_notes=melody,
            mode="epic",
            cutoff_hz=3000.0,
            seed=20262,
        )
    elif mood == "news":
        # Serious documentary Dm -> Bb -> C -> A at 100 BPM (no arcade/toy melody)
        chords = [
            (38, (50, 53, 57)),
            (46, (58, 62, 65)),
            (48, (60, 64, 67)),
            (45, (57, 61, 64)),
        ]
        melody: List[int] = []
        left, right = _render_progression_track(
            bpm=100.0,
            bars_total=14,
            chords=chords,
            melody_notes=melody,
            mode="news",
            cutoff_hz=1500.0,
            seed=20263,
        )
    elif mood == "jump":
        # G -> D -> Em -> C at 132 BPM (18 bars = ~32.7s)
        chords = [
            (43, (55, 59, 62)),
            (38, (50, 54, 57)),
            (40, (52, 55, 59)),
            (48, (60, 64, 67)),
        ]
        melody = [71, 74, 79, 74, 78, 74, 71, 74, 76, 79, 83, 79, 76, 74, 72, 71]
        left, right = _render_progression_track(
            bpm=132.0,
            bars_total=18,
            chords=chords,
            melody_notes=melody,
            mode="jump",
            cutoff_hz=4800.0,
            seed=20264,
        )
    elif mood == "fun":
        # F -> C -> Dm -> Bb at 116 BPM (16 bars = ~33.1s)
        chords = [
            (41, (53, 57, 60)),
            (48, (60, 64, 67)),
            (38, (50, 53, 57)),
            (46, (58, 62, 65)),
        ]
        melody = [77, 76, 74, 72, 76, 74, 72, 69, 74, 72, 69, 67, 70, 72, 74, 77]
        left, right = _render_progression_track(
            bpm=116.0,
            bars_total=16,
            chords=chords,
            melody_notes=melody,
            mode="fun",
            cutoff_hz=4500.0,
            seed=20265,
        )
    else:
        # Clean modern groove C -> G -> Am -> F at 118 BPM (subtle rhythm bed, no shrill lead)
        chords = [
            (48, (48, 55, 60)),
            (43, (43, 50, 59)),
            (45, (45, 52, 60)),
            (41, (41, 48, 57)),
        ]
        melody = []
        left, right = _render_progression_track(
            bpm=118.0,
            bars_total=16,
            chords=chords,
            melody_notes=melody,
            mode="energetic",
            cutoff_hz=2600.0,
            seed=20260,
        )

    return _write_mp3_from_stereo(left, right, out_mp3_path)


def _get_bundled_bgm_dir() -> str:
    return get_resource_path(os.path.join("assets", "sns", "bgm"))


def get_user_bgm_dir(create: bool = True) -> str:
    """Return user custom BGM folder path under app data directory."""
    user_dir = os.path.join(get_app_data_dir(), "sns_bgm")
    if create:
        os.makedirs(user_dir, exist_ok=True)
    return user_dir


def ensure_default_bgms(force_regenerate: bool = False) -> Dict[str, str]:
    """Return mood->path map from bundled BGM dir, generating into writable user dir only when needed."""
    bundled_dir = _get_bundled_bgm_dir()
    writable_fallback_dir = os.path.join(get_user_bgm_dir(create=True), "_defaults")
    is_frozen = bool(getattr(sys, "frozen", False))
    result: Dict[str, str] = {}

    for mood, meta in BGM_PRESETS.items():
        fname = meta["filename"]
        bundled_path = os.path.join(bundled_dir, fname)
        if not force_regenerate and os.path.isfile(bundled_path) and os.path.getsize(bundled_path) >= 10240:
            result[mood] = bundled_path
            continue

        # In dev mode, try bundled_dir if writable; in frozen bundles or read-only dirs, use writable fallback
        target_dir = writable_fallback_dir if is_frozen else bundled_dir
        target_path = os.path.join(target_dir, fname)
        if not force_regenerate and os.path.isfile(target_path) and os.path.getsize(target_path) >= 10240:
            result[mood] = target_path
            continue

        try:
            os.makedirs(target_dir, exist_ok=True)
            print(f"[Step 1] [BGMGenerator] 저작권 무료 기본 BGM 생성 중 ({mood}) (상태: 시도)")
            _generate_preset_track(mood, target_path)
            print(f"[Step 2] [BGMGenerator] 기본 BGM 생성 완료 -> {target_path} (상태: 성공)")
            result[mood] = target_path
        except Exception as gen_err:
            if target_dir != writable_fallback_dir:
                fb_path = os.path.join(writable_fallback_dir, fname)
                try:
                    os.makedirs(writable_fallback_dir, exist_ok=True)
                    _generate_preset_track(mood, fb_path)
                    result[mood] = fb_path
                    continue
                except Exception:
                    pass
            print(f"[Step 2] [BGMGenerator] 기본 BGM 준비 건너뜀 ({mood}): {gen_err}")
    return result


def get_bgm_for_mood(mood: str) -> str:
    """Return built-in copyright-free BGM path matching the storyboard mood (or empty string if unavailable)."""
    paths = ensure_default_bgms()
    if not paths:
        return ""
    normalized = (mood or "").strip().lower()
    return paths.get(normalized) or paths.get("energetic") or next(iter(paths.values()), "")


_BGM_MOOD_KO_LABELS: Dict[str, str] = {
    "warm": "따뜻",
    "energetic": "활기",
    "epic": "파워",
    "fun": "경쾌",
    "jump": "비트",
    "news": "뉴스",
}

_USER_BGM_MOOD_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "warm": (
        "warm", "serene", "garden", "calm", "peace", "soft", "piano", "acoustic",
        "swan", "lullaby", "gentle", "chill", "lofi", "lo-fi", "ambient", "healing",
        "tender", "dream", "memory", "blue skies", "따뜻", "감성", "잔잔", "힐링",
        "피아노", "성장", "교육", "설명",
    ),
    "epic": (
        "epic", "ambition", "driving", "built to last", "no turning back", "turning back",
        "statement", "manifest", "hero", "cinematic", "victory", "power", "warrior",
        "battle", "fight", "triumph", "neffex", "도전", "대회", "심사", "웅장", "결전",
        "파워", "승부",
    ),
    "energetic": (
        "energetic", "upbeat", "workout", "fitness", "gym", "sport", "driving",
        "ambition", "manifest", "built to last", "statement", "no turning back",
        "cat walk", "island", "groove", "pop", "funk", "active", "neffex",
        "활기", "수련", "신나", "운동", "액션",
    ),
    "fun": (
        "fun", "happy", "playful", "kids", "blue skies", "island", "cat walk",
        "christmas", "xmas", "party", "cheerful", "sunny", "bright", "smile",
        "cant get you", "off my mind", "레크", "놀이", "키즈", "신나는", "귀여운",
        "밝은", "캐롤", "크리스마스",
    ),
    "jump": (
        "jump", "fast", "beat", "dance", "edm", "electro", "turbo", "run",
        "island beat", "cat walk", "manifest", "driving", "줄넘기", "빠른", "비트", "댄스",
    ),
    "news": (
        "news", "dark", "outer space", "space", "dirty thinkin", "thinkin",
        "mystery", "tense", "documentary", "investigat", "serious", "deep",
        "briefing", "noir", "suspense", "뉴스", "긴장", "이슈", "다큐", "진지", "속보",
    ),
}

_CHRISTMAS_KEYWORDS: Tuple[str, ...] = ("christmas", "xmas", "carol", "jingle", "크리스마스", "캐롤")
_HALLOWEEN_KEYWORDS: Tuple[str, ...] = ("halloween", "spooky", "할로윈")

_MOOD_COMPAT: Dict[str, Tuple[str, ...]] = {
    "warm": ("fun", "energetic"),
    "epic": ("energetic", "jump"),
    "energetic": ("epic", "fun", "jump"),
    "fun": ("warm", "energetic"),
    "jump": ("energetic", "fun", "epic"),
    "news": ("warm",),
}


def _get_bgm_mood_cache_path() -> str:
    return os.path.join(get_config_dir(), "sns_bgm_mood_cache.json")


def _load_bgm_mood_cache() -> Dict[str, List[str]]:
    path = _get_bgm_mood_cache_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                str(k): [str(m) for m in v if isinstance(m, str)]
                for k, v in data.items()
                if isinstance(v, list)
            }
    except Exception:
        pass
    return {}


def _save_bgm_mood_cache(cache: Dict[str, List[str]]) -> None:
    path = _get_bgm_mood_cache_path()
    with _BGM_IO_LOCK:
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def _analyze_bgm_audio_moods(file_path: str) -> List[str]:
    """Lightweight cached acoustic fallback for untagged custom BGM files."""
    try:
        st = os.stat(file_path)
        cache_key = f"{os.path.basename(file_path)}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        return ["energetic", "warm"]

    cache = _load_bgm_mood_cache()
    cached = cache.get(cache_key)
    if cached:
        return list(cached)

    moods: List[str] = ["energetic", "warm"]
    analyzed_ok = False
    try:
        import numpy as np

        ffmpeg = find_ffmpeg()
        pcm_bytes = b""
        for ss_args in (["-ss", "8"], []):
            cmd = [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                *ss_args,
                "-t",
                "12",
                "-i",
                file_path,
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "f32le",
                "pipe:1",
            ]
            proc = run_subprocess_safe(cmd, capture_output=True, text=False, timeout=15)
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) >= 16000:
                pcm_bytes = proc.stdout
                break
        if len(pcm_bytes) >= 16000:
            samples = np.frombuffer(pcm_bytes, dtype=np.float32)
            win = 800  # 50ms at 16kHz
            n_frames = len(samples) // win
            if n_frames >= 4:
                trimmed = samples[: n_frames * win].reshape(n_frames, win)
                rms = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
                rms_cv = float(np.std(rms) / (float(np.mean(rms)) + 1e-6))

                fft_len = min(len(samples), 65536)
                spec = np.abs(np.fft.rfft(samples[:fft_len]))
                freqs = np.fft.rfftfreq(fft_len, d=1.0 / 16000.0)
                centroid = float(np.sum(freqs * spec) / (float(np.sum(spec)) + 1e-9))

                if rms_cv >= 0.48 and centroid >= 1650.0:
                    moods = ["energetic", "jump", "fun"]
                elif rms_cv >= 0.45:
                    moods = ["epic", "energetic"]
                elif centroid < 1250.0:
                    moods = ["news", "warm"]
                else:
                    moods = ["warm", "fun"]
                analyzed_ok = True
    except Exception:
        pass

    if analyzed_ok:
        cache[cache_key] = moods
        _save_bgm_mood_cache(cache)
    return moods


def classify_bgm_moods(
    file_path: str,
    now: Optional[datetime] = None,
    allow_audio_probe: bool = True,
) -> List[str]:
    """Classify a user BGM file into matching Shorts moods using filename keywords + cached acoustic fallback."""
    stem = os.path.splitext(os.path.basename(str(file_path or "")))[0]
    norm_raw = unicodedata.normalize("NFC", stem).lower()
    norm_spaced = re.sub(r"[-_]+", " ", norm_raw)
    search_blob = f"{norm_raw} {norm_spaced}"

    cur_month = (now or datetime.now()).month
    if any(kw in search_blob for kw in _CHRISTMAS_KEYWORDS):
        return ["fun"] if cur_month == 12 else ["seasonal"]
    if any(kw in search_blob for kw in _HALLOWEEN_KEYWORDS):
        return ["news", "fun"] if cur_month == 10 else ["seasonal"]

    matched: List[str] = []
    for mood in ("warm", "epic", "energetic", "fun", "jump", "news"):
        if any(kw in search_blob for kw in _USER_BGM_MOOD_KEYWORDS[mood]):
            matched.append(mood)
    if matched:
        return matched

    if allow_audio_probe and file_path and os.path.isfile(file_path):
        return _analyze_bgm_audio_moods(file_path)
    return ["energetic", "warm"]


def _get_bgm_whitelist_path() -> str:
    return os.path.join(get_config_dir(), "sns_bgm_whitelist.json")


def _norm_bgm_key(path: str) -> str:
    return os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(str(path or ""))))


def load_bgm_whitelist(whitelist_path: Optional[str] = None) -> Dict[str, Any]:
    """Load persisted verified/flagged BGM copyright-safety records."""
    path = os.path.abspath(whitelist_path) if whitelist_path else _get_bgm_whitelist_path()
    with _BGM_IO_LOCK:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def _save_bgm_whitelist(data: Dict[str, Any], whitelist_path: Optional[str] = None) -> None:
    path = os.path.abspath(whitelist_path) if whitelist_path else _get_bgm_whitelist_path()
    with _BGM_IO_LOCK:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def record_bgm_publish_outcome(
    bgm_path: str,
    succeeded_platforms: Sequence[str],
    flagged_reason: str = "",
    whitelist_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Record BGM copyright-safety outcome after SNS upload (verifies clean tracks, flags copyright errors)."""
    clean_path = str(bgm_path or "").strip()
    if not clean_path or clean_path.lower() in ("auto", "none"):
        return {}
    key = _norm_bgm_key(clean_path)
    with _BGM_IO_LOCK:
        wl = load_bgm_whitelist(whitelist_path=whitelist_path)
        raw_entry = wl.get(key)
        entry = dict(raw_entry) if isinstance(raw_entry, dict) else {}
        existing_plats = {str(p).strip().lower() for p in (entry.get("verified_platforms") or []) if str(p).strip()}
        clean_reason = str(flagged_reason or "").strip()

        if clean_reason:
            entry["flagged"] = True
            entry["flag_reason"] = clean_reason[:240]
        else:
            for plat in (succeeded_platforms or []):
                p_low = str(plat or "").strip().lower()
                if p_low:
                    existing_plats.add(p_low)
            entry.setdefault("flagged", False)
            entry.setdefault("flag_reason", "")
            if succeeded_platforms:
                entry["success_count"] = int(entry.get("success_count") or 0) + 1

        entry["filename"] = os.path.basename(clean_path)
        entry["verified_platforms"] = sorted(existing_plats)
        entry["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        wl[key] = entry
        _save_bgm_whitelist(wl, whitelist_path=whitelist_path)
        return entry


def _bgm_verification_tier(bgm_path: str, whitelist: Optional[Dict[str, Any]] = None) -> int:
    """Return -1 if copyright-flagged, 2 if verified on YouTube+Meta, 1 if verified on >=1 platform, else 0."""
    if not bgm_path:
        return 0
    wl = whitelist if whitelist is not None else load_bgm_whitelist()
    entry = wl.get(_norm_bgm_key(bgm_path))
    if not isinstance(entry, dict):
        return 0
    if bool(entry.get("flagged")):
        return -1
    plats = {str(p).strip().lower() for p in (entry.get("verified_platforms") or [])}
    if "youtube" in plats and ("instagram" in plats or "facebook" in plats):
        return 2
    if plats:
        return 1
    return 0


def is_bgm_verified_safe(bgm_path: str, whitelist: Optional[Dict[str, Any]] = None) -> bool:
    """Return True when bgm_path has succeeded on at least one SNS platform without copyright flags."""
    return _bgm_verification_tier(bgm_path, whitelist=whitelist) >= 1


def list_bgm_catalog() -> List[Dict[str, Any]]:
    """Return ordered list of built-in and user-added BGM tracks for UI selection."""
    defaults = ensure_default_bgms()
    whitelist = load_bgm_whitelist()
    catalog: List[Dict[str, Any]] = []
    seen_paths = set()

    for mood in ("energetic", "warm", "epic", "news", "jump", "fun"):
        path = defaults.get(mood, "")
        if path and os.path.isfile(path):
            seen_paths.add(os.path.abspath(path))
            tier = _bgm_verification_tier(path, whitelist=whitelist)
            catalog.append({
                "id": f"builtin:{mood}",
                "label": BGM_PRESETS[mood]["label"],
                "path": path,
                "source": "builtin",
                "moods": [mood],
                "verified": tier >= 1,
                "flagged": tier < 0,
            })

    user_dir = get_user_bgm_dir(create=True)
    if os.path.isdir(user_dir):
        for fn in sorted(os.listdir(user_dir)):
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext not in BGM_EXTS:
                continue
            full = os.path.abspath(os.path.join(user_dir, fn))
            if full not in seen_paths and os.path.isfile(full):
                seen_paths.add(full)
                moods = classify_bgm_moods(full)
                tier = _bgm_verification_tier(full, whitelist=whitelist)
                if moods == ["seasonal"]:
                    tag_str = "시즌"
                else:
                    tag_str = "/".join(_BGM_MOOD_KO_LABELS[m] for m in moods[:2] if m in _BGM_MOOD_KO_LABELS)
                suffix = f" [{tag_str}]" if tag_str else ""
                if tier < 0:
                    suffix += " ⚠️주의"
                elif tier >= 1:
                    suffix += " ✓검증"
                catalog.append({
                    "id": f"user:{fn}",
                    "label": f"📂 내 BGM · {os.path.splitext(fn)[0]}{suffix}",
                    "path": full,
                    "source": "user",
                    "moods": moods,
                    "verified": tier >= 1,
                    "flagged": tier < 0,
                })

    return catalog


def _get_bgm_history_path() -> str:
    return os.path.join(get_config_dir(), "sns_bgm_history.json")


def _load_bgm_history() -> List[str]:
    hist_path = _get_bgm_history_path()
    if os.path.isfile(hist_path):
        try:
            with open(hist_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [os.path.abspath(str(p)) for p in data if p]
        except Exception:
            pass
    return []


def _record_bgm_history(chosen_path: str) -> None:
    if not chosen_path:
        return
    hist_path = _get_bgm_history_path()
    with _BGM_IO_LOCK:
        os.makedirs(os.path.dirname(hist_path), exist_ok=True)
        history = _load_bgm_history()
        abs_chosen = os.path.abspath(chosen_path)
        history = [p for p in history if p != abs_chosen]
        history.append(abs_chosen)
        history = history[-12:]
        tmp = f"{hist_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(history, f, ensure_ascii=False, indent=2)
            os.replace(tmp, hist_path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def pick_rotated_bgm(
    mood: str = "energetic",
    prefer_user_bgm: bool = True,
    record_history: bool = True,
) -> str:
    """Pick a mood-matched BGM file avoiding recently used tracks to keep videos fresh."""
    norm_mood = (mood or "energetic").strip().lower()
    catalog = list_bgm_catalog()
    if not catalog:
        return get_bgm_for_mood(norm_mood)

    recent = _load_bgm_history()
    recent_window = set(recent[-4:])
    last_used = recent[-1] if recent else ""

    whitelist = load_bgm_whitelist()
    user_items = [item for item in catalog if item.get("source") == "user" and os.path.isfile(str(item.get("path") or ""))]
    safe_user_items = [it for it in user_items if not bool(it.get("flagged"))]
    if prefer_user_bgm and safe_user_items:
        active_user_items = safe_user_items
        matched_paths = [
            str(it["path"])
            for it in active_user_items
            if norm_mood in (it.get("moods") or [])
        ]
        if not matched_paths:
            for compat_m in _MOOD_COMPAT.get(norm_mood, ()):
                compat_paths = [
                    str(it["path"])
                    for it in active_user_items
                    if compat_m in (it.get("moods") or [])
                ]
                if compat_paths:
                    matched_paths = compat_paths
                    break
        if not matched_paths:
            non_seasonal = [
                str(it["path"])
                for it in active_user_items
                if (it.get("moods") or []) != ["seasonal"]
            ]
            matched_paths = non_seasonal or [str(it["path"]) for it in active_user_items]

        fresh_user = [p for p in matched_paths if os.path.abspath(p) not in recent_window]
        non_repeat = [p for p in matched_paths if os.path.abspath(p) != last_used]
        pool = fresh_user or non_repeat or matched_paths
        verified_dual = [p for p in pool if _bgm_verification_tier(p, whitelist=whitelist) >= 2]
        verified_any = [p for p in pool if _bgm_verification_tier(p, whitelist=whitelist) >= 1]
        if len(verified_dual) >= 2:
            pool = verified_dual
        elif len(verified_any) >= 2 and random.random() < 0.80:
            pool = verified_any
        chosen = random.choice(pool)
        if record_history:
            _record_bgm_history(chosen)
        return chosen

    raw_mood_path = get_bgm_for_mood(norm_mood)
    mood_path = os.path.abspath(raw_mood_path) if raw_mood_path else ""
    if mood_path and mood_path != last_used and os.path.isfile(mood_path):
        if record_history:
            _record_bgm_history(mood_path)
        return mood_path

    all_paths = [
        os.path.abspath(str(item["path"]))
        for item in catalog
        if os.path.isfile(str(item.get("path") or ""))
        and not bool(item.get("flagged"))
        and (item.get("moods") or []) != ["seasonal"]
        and (prefer_user_bgm or item.get("source") == "builtin")
    ]
    fresh_all = [p for p in all_paths if p not in recent_window]
    pool = fresh_all or [p for p in all_paths if p != last_used] or all_paths
    if not pool:
        return mood_path if (mood_path and os.path.isfile(mood_path)) else ""
    chosen = random.choice(pool)
    if record_history:
        _record_bgm_history(chosen)
    return chosen


def import_bgm_from_downloads(max_files: int = 20) -> List[str]:
    """Copy audio files from ~/Downloads into sns_bgm folder (skipping duplicates & >30MB files)."""
    downloads_dir = os.path.expanduser("~/Downloads")
    if not os.path.isdir(downloads_dir):
        return []

    target_dir = get_user_bgm_dir(create=True)
    candidates: List[Tuple[float, str]] = []
    for fn in os.listdir(downloads_dir):
        if fn.startswith(".") or fn.startswith("~"):
            continue
        ext = os.path.splitext(fn)[1].lower()
        if ext not in BGM_EXTS:
            continue
        src = os.path.join(downloads_dir, fn)
        if not os.path.isfile(src):
            continue
        try:
            size = os.path.getsize(src)
            if size <= 1024 or size > 30 * 1024 * 1024:
                continue
            candidates.append((os.path.getmtime(src), src))
        except OSError:
            continue

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    imported: List[str] = []
    for _, src in candidates[:max_files]:
        fn = os.path.basename(src)
        dest = os.path.join(target_dir, fn)
        if os.path.exists(dest):
            continue
        try:
            shutil.copy2(src, dest)
            imported.append(fn)
        except OSError:
            continue
    return imported


def _synth_score_chime_stereo(
    points: int = 1,
    side: str = "blue",
    sample_rate: int = 48000,
) -> Tuple[Any, Any]:
    """Synthesize a crisp, broadcast-grade sports scoreboard chime (+1점 single ping / +2점 rising two-tone)."""
    import numpy as np

    sr = max(16000, int(sample_rate or 48000))
    norm_side = str(side or "blue").strip().lower()
    pts = 2 if int(points or 1) >= 2 else 1

    if pts == 1:
        dur = 0.36
        n = max(1, int(round(dur * sr)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        att = np.minimum(1.0, t / 0.004)
        rel = np.linspace(1.0, 0.0, min(n, int(0.03 * sr)), dtype=np.float32)
        if norm_side == "red":
            f0, f2, f3 = 880.0, 1760.0, 1318.5
            env = att * np.exp(-10.5 * t)
            amp = 0.78
        else:
            f0, f2, f3 = 1046.5, 2093.0, 1568.0
            env = att * np.exp(-10.0 * t)
            amp = 0.82
        if len(rel) > 0:
            env[-len(rel) :] *= rel
        sig_l = (
            1.00 * np.sin(2.0 * np.pi * f0 * t)
            + 0.40 * np.sin(2.0 * np.pi * f2 * t) * np.exp(-4.0 * t)
            + 0.20 * np.sin(2.0 * np.pi * f3 * t) * np.exp(-6.0 * t)
        ) * env * amp
        sig_r = (
            1.00 * np.sin(2.0 * np.pi * (f0 * 1.0018) * t)
            + 0.40 * np.sin(2.0 * np.pi * f2 * t) * np.exp(-4.0 * t)
            + 0.22 * np.sin(2.0 * np.pi * (f3 * 0.9985) * t) * np.exp(-6.0 * t)
        ) * env * amp
        peak = float(max(np.max(np.abs(sig_l)), np.max(np.abs(sig_r)), 1e-6))
        if peak > amp:
            scale = amp / peak
            sig_l *= scale
            sig_r *= scale
        return sig_l.astype(np.float32), sig_r.astype(np.float32)

    # +2점: punchy rising two-tone broadcast fanfare (딩-동!)
    dur = 0.52
    n = max(1, int(round(dur * sr)))
    buf_l = np.zeros(n, dtype=np.float32)
    buf_r = np.zeros(n, dtype=np.float32)

    if norm_side == "red":
        # Opponent +2pt (방족술): authoritative rising G5 -> D6
        notes = [
            (0.000, 0.15, 784.0, 1568.0, 0.0, 13.0, 0.62),
            (0.090, 0.41, 1174.7, 2349.3, 1760.0, 7.5, 0.84),
        ]
        target_peak = 0.84
    else:
        # Blue / Gold VAR +2pt: bright broadcast C6 -> G6+C7 sparkle
        notes = [
            (0.000, 0.14, 1046.5, 2093.0, 0.0, 13.5, 0.65),
            (0.085, 0.42, 1568.0, 2093.0, 3136.0, 7.0, 0.88),
        ]
        target_peak = 0.88

    for st_s, ndur, f0, f2, f3, dec, amp in notes:
        st_i = int(round(st_s * sr))
        nn = min(n - st_i, max(1, int(round(ndur * sr))))
        if nn <= 0:
            continue
        t = np.arange(nn, dtype=np.float32) / float(sr)
        att = np.minimum(1.0, t / 0.004)
        env = att * np.exp(-dec * t)
        rel_n = min(nn, int(0.035 * sr))
        if rel_n > 0:
            env[-rel_n:] *= np.linspace(1.0, 0.0, rel_n, dtype=np.float32)
        wave_l = np.sin(2.0 * np.pi * f0 * t) + 0.42 * np.sin(2.0 * np.pi * f2 * t) * np.exp(-3.5 * t)
        wave_r = np.sin(2.0 * np.pi * (f0 * 1.0016) * t) + 0.42 * np.sin(2.0 * np.pi * f2 * t) * np.exp(-3.5 * t)
        if f3 > 0.0:
            shimmer = 0.22 * np.sin(2.0 * np.pi * f3 * t) * np.exp(-5.5 * t)
            wave_l += shimmer
            wave_r += shimmer * 1.05
        buf_l[st_i : st_i + nn] += (wave_l * env * amp).astype(np.float32)
        buf_r[st_i : st_i + nn] += (wave_r * env * amp).astype(np.float32)

    peak = float(max(np.max(np.abs(buf_l)), np.max(np.abs(buf_r)), 1e-6))
    if peak > target_peak:
        scale = target_peak / peak
        buf_l *= scale
        buf_r *= scale
    return buf_l.astype(np.float32), buf_r.astype(np.float32)


def _write_stereo_wav_atomic(output_path: str, buf_l: Any, buf_r: Any, sample_rate: int = 48000) -> str:
    """Write float32 stereo buffers in [-1, 1] atomically to a 16-bit PCM WAV file."""
    import numpy as np

    abs_out = os.path.abspath(output_path)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)
    clamped_l = np.clip(buf_l, -0.95, 0.95)
    clamped_r = np.clip(buf_r, -0.95, 0.95)
    interleaved = np.empty(len(clamped_l) * 2, dtype=np.int16)
    interleaved[0::2] = np.round(clamped_l * 32767.0).astype(np.int16)
    interleaved[1::2] = np.round(clamped_r * 32767.0).astype(np.int16)

    tmp_path = f"{abs_out}.tmp_{os.getpid()}.wav"
    try:
        with wave.open(tmp_path, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(int(sample_rate))
            wf.writeframes(interleaved.tobytes())
        os.replace(tmp_path, abs_out)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return abs_out


def generate_score_sfx_wav(
    output_path: str,
    points: int = 1,
    side: str = "blue",
    sample_rate: int = 48000,
) -> str:
    """Generate a single copyright-free 48kHz stereo scoreboard chime WAV (+1점 / +2점)."""
    import numpy as np

    sig_l, sig_r = _synth_score_chime_stereo(points=points, side=side, sample_rate=sample_rate)
    sig_l = np.tanh(sig_l * 1.10) / np.tanh(1.10)
    sig_r = np.tanh(sig_r * 1.10) / np.tanh(1.10)
    return _write_stereo_wav_atomic(output_path, sig_l, sig_r, sample_rate=sample_rate)


def build_scene_score_sfx_track(
    output_path: str,
    duration_sec: float,
    events: Sequence[Dict[str, Any]],
    sample_rate: int = 48000,
) -> str:
    """Build a scene-length 48kHz stereo WAV with all score chimes placed at exact delay offsets."""
    import numpy as np

    sr = max(16000, int(sample_rate or 48000))
    total_n = max(1, int(round(max(0.1, float(duration_sec or 1.0)) * sr)))
    mix_l = np.zeros(total_n, dtype=np.float32)
    mix_r = np.zeros(total_n, dtype=np.float32)

    for ev in list(events or []):
        if not isinstance(ev, dict):
            continue
        txt = str(ev.get("text") or "").strip()
        if not txt:
            continue
        side = str(ev.get("side") or "blue").strip().lower()
        delay = max(0.0, float(ev.get("delay") or 0.0))
        pts = 2 if any(tok in txt for tok in ("+2", "2점", "+3", "3점")) else 1
        ch_l, ch_r = _synth_score_chime_stereo(points=pts, side=side, sample_rate=sr)
        st_idx = int(round(delay * sr))
        if st_idx >= total_n:
            continue
        end_idx = min(total_n, st_idx + len(ch_l))
        seg_n = end_idx - st_idx
        if seg_n > 0:
            mix_l[st_idx:end_idx] += ch_l[:seg_n]
            mix_r[st_idx:end_idx] += ch_r[:seg_n]

    peak = float(max(np.max(np.abs(mix_l)), np.max(np.abs(mix_r)), 0.0))
    if peak > 0.90:
        mix_l = np.tanh(mix_l * 1.15) / np.tanh(1.15)
        mix_r = np.tanh(mix_r * 1.15) / np.tanh(1.15)
    return _write_stereo_wav_atomic(output_path, mix_l, mix_r, sample_rate=sr)


def build_transition_sfx_track(
    output_path: str,
    total_dur: float,
    cue_times: Sequence[float],
    sample_rate: int = 48000,
) -> str:
    """Build a 48kHz stereo WAV with an opening pop-chime and subtle air-whoosh+pop cues at cut transitions."""
    import math
    import numpy as np

    sr = max(16000, int(sample_rate or 48000))
    dur_sec = max(1.0, float(total_dur or 1.0))
    total_n = max(sr, int(math.ceil(dur_sec * sr)))
    buf_l = np.zeros(total_n, dtype=np.float32)
    buf_r = np.zeros(total_n, dtype=np.float32)

    # Opening pop-chime at t=0.05s (~0.14s, 540Hz -> 920Hz upward sweep)
    op_start = int(round(0.05 * sr))
    op_n = min(total_n - op_start, max(1, int(round(0.14 * sr))))
    if op_n > 0:
        t = np.arange(op_n, dtype=np.float32) / float(sr)
        u = t / max(1e-4, float(t[-1]))
        phase_l = 2.0 * np.pi * (540.0 * t + 0.5 * (920.0 - 540.0) * (t * u))
        phase_r = 2.0 * np.pi * (544.0 * t + 0.5 * (926.0 - 544.0) * (t * u))
        env = np.minimum(1.0, t / 0.004) * np.exp(-16.0 * t)
        rel_n = min(op_n, int(0.025 * sr))
        if rel_n > 0:
            env[-rel_n:] *= np.linspace(1.0, 0.0, rel_n, dtype=np.float32)
        buf_l[op_start : op_start + op_n] += (np.sin(phase_l) * env * 0.26).astype(np.float32)
        buf_r[op_start : op_start + op_n] += (np.sin(phase_r) * env * 0.26).astype(np.float32)

    # Transition air-whoosh + soft pop at each cut boundary
    wh_dur = 0.18
    wh_n = max(8, int(round(wh_dur * sr)))
    pop_n = max(4, int(round(0.06 * sr)))
    win = max(5, int(round(sr * 0.0007))) | 1
    kernel = np.hanning(win).astype(np.float32)
    kernel /= float(np.sum(kernel))

    for idx, raw_t in enumerate(cue_times or []):
        try:
            cue_t = float(raw_t)
        except (TypeError, ValueError):
            continue
        if cue_t < 0.2 or cue_t > dur_sec - 0.2:
            continue
        # Center whoosh slightly before the cut boundary
        st_i = max(0, min(total_n - 1, int(round((cue_t - wh_dur * 0.55) * sr))))
        seg_n = min(wh_n, total_n - st_i)
        if seg_n > 8:
            rng = np.random.default_rng(42 + idx)
            noise_l = rng.standard_normal(seg_n).astype(np.float32)
            noise_r = rng.standard_normal(seg_n).astype(np.float32)
            sm_l = np.convolve(noise_l, kernel, mode="same")
            sm_r = np.convolve(noise_r, kernel, mode="same")
            sm_l /= max(1e-4, float(np.max(np.abs(sm_l))))
            sm_r /= max(1e-4, float(np.max(np.abs(sm_r))))
            u = np.linspace(0.0, 1.0, seg_n, dtype=np.float32)
            swell = (np.sin(np.pi * u) ** 2) * 0.16
            buf_l[st_i : st_i + seg_n] += (sm_l * swell).astype(np.float32)
            buf_r[st_i : st_i + seg_n] += (sm_r * swell).astype(np.float32)

        # Soft 320 -> 520Hz pop right at the cut
        p_st = max(0, min(total_n - 1, int(round(cue_t * sr))))
        p_len = min(pop_n, total_n - p_st)
        if p_len > 4:
            tp = np.arange(p_len, dtype=np.float32) / float(sr)
            up = tp / max(1e-4, float(tp[-1]))
            ph = 2.0 * np.pi * (320.0 * tp + 0.5 * (520.0 - 320.0) * (tp * up))
            penv = np.minimum(1.0, tp / 0.003) * np.exp(-32.0 * tp)
            buf_l[p_st : p_st + p_len] += (np.sin(ph) * penv * 0.18).astype(np.float32)
            buf_r[p_st : p_st + p_len] += (np.sin(ph * 1.003) * penv * 0.18).astype(np.float32)

    peak = float(max(np.max(np.abs(buf_l)), np.max(np.abs(buf_r)), 0.0))
    if peak > 0.90:
        buf_l = np.tanh(buf_l * 1.12) / np.tanh(1.12)
        buf_r = np.tanh(buf_r * 1.12) / np.tanh(1.12)
    return _write_stereo_wav_atomic(output_path, buf_l, buf_r, sample_rate=sr)
