# -*- coding: utf-8 -*-
"""Copyright-free procedural BGM synthesizer and catalog manager for v2.0 Shorts."""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import wave
from typing import Any, Dict, List, Sequence, Tuple

from modules.sns.media_utils import BGM_EXTS, find_ffmpeg, run_subprocess_safe
from utils.path_utils import get_app_data_dir, get_config_dir, get_resource_path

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


def list_bgm_catalog() -> List[Dict[str, str]]:
    """Return ordered list of built-in and user-added BGM tracks for UI selection."""
    defaults = ensure_default_bgms()
    catalog: List[Dict[str, str]] = []
    seen_paths = set()

    for mood in ("energetic", "warm", "epic", "news", "jump", "fun"):
        path = defaults.get(mood, "")
        if path and os.path.isfile(path):
            seen_paths.add(os.path.abspath(path))
            catalog.append({
                "id": f"builtin:{mood}",
                "label": BGM_PRESETS[mood]["label"],
                "path": path,
                "source": "builtin",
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
                catalog.append({
                    "id": f"user:{fn}",
                    "label": f"📂 내 BGM · {os.path.splitext(fn)[0]}",
                    "path": full,
                    "source": "user",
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
    os.makedirs(os.path.dirname(hist_path), exist_ok=True)
    history = _load_bgm_history()
    abs_chosen = os.path.abspath(chosen_path)
    history = [p for p in history if p != abs_chosen]
    history.append(abs_chosen)
    history = history[-12:]
    try:
        with open(hist_path, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def pick_rotated_bgm(mood: str = "energetic", prefer_user_bgm: bool = True) -> str:
    """Pick a BGM file avoiding recently used tracks to keep videos fresh."""
    catalog = list_bgm_catalog()
    if not catalog:
        return get_bgm_for_mood(mood)

    recent = _load_bgm_history()
    recent_window = set(recent[-4:])

    user_tracks = [item["path"] for item in catalog if item["source"] == "user"]
    if prefer_user_bgm and user_tracks:
        fresh_user = [p for p in user_tracks if os.path.abspath(p) not in recent_window]
        pool = fresh_user or user_tracks
        chosen = random.choice(pool)
        _record_bgm_history(chosen)
        return chosen

    mood_path = os.path.abspath(get_bgm_for_mood(mood))
    last_used = recent[-1] if recent else ""
    if mood_path != last_used and os.path.isfile(mood_path):
        _record_bgm_history(mood_path)
        return mood_path

    all_paths = [os.path.abspath(item["path"]) for item in catalog if os.path.isfile(item["path"])]
    fresh_all = [p for p in all_paths if p not in recent_window]
    pool = fresh_all or [p for p in all_paths if p != last_used] or all_paths
    chosen = random.choice(pool)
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
