# -*- coding: utf-8 -*-
"""FFmpeg-based 9:16 Shorts/Reels rendering engine for photos, videos, and mixed media."""

from __future__ import annotations

import datetime
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from typing import Callable, List, Optional, Tuple

from modules.sns.bgm_generator import build_scene_score_sfx_track, build_transition_sfx_track
from modules.sns.card_renderer import (
    TOP_TICKER_HEIGHT,
    TOP_TICKER_Y,
    build_thumbnail_series_texts,
    prepare_photo_canvas,
    render_caption_overlay,
    render_edu_info_card,
    render_outro_card,
    render_score_popup_badge,
    render_thumbnail_card,
    render_top_ticker_strip,
)
from modules.sns.media_utils import find_ffmpeg, find_ffprobe, is_animated_media, probe_media, run_subprocess_safe
from modules.sns.models import RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.privacy_blur import (
    blur_image_referee_faces_tight,
    blur_video_clip_referee_faces,
    is_visual_card_path,
    prepare_safe_thumbnail_source,
)
from modules.sns.tts_narrator import compute_scene_voice_padding, probe_audio_duration, synthesize_storyboard_voices
from modules.sns.visual_cards import get_visual_card_spec_path

_VARIETY_MOTION_CYCLE = ("zoom_punch", "pan_diag_tl_br", "zoom_out", "pan_diag_tr_bl", "zoom_in")

SEASONAL_INTRO_WINDOWS: Tuple[Tuple[str, str], ...] = (
    ("2027-01-01", "2027-01-07"),
    ("2027-02-05", "2027-02-10"),
)
SEASONAL_INTRO_FILENAME = "new_year_2027_intro.mp4"


def parse_iso_date(raw_value: Any) -> Optional[datetime.date]:
    """Parse a YYYY-MM-DD / ISO-8601 datetime string or date object into a datetime.date, or None."""
    if isinstance(raw_value, datetime.datetime):
        return raw_value.date()
    if isinstance(raw_value, datetime.date):
        return raw_value
    text = str(raw_value or "").strip()
    if len(text) < 10:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        return None


def resolve_active_seasonal_intro_path(
    today: Optional[datetime.date] = None,
    settings_path: Optional[str] = None,
) -> str:
    """Return active seasonal dojo intro MP4 path when enabled and inside a configured holiday window."""
    data: dict = {}
    try:
        from modules.sns.publish_scheduler import load_sns_automation_settings

        loaded = load_sns_automation_settings(settings_path=settings_path)
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        data = {}

    if data.get("seasonal_intro_enabled") is False:
        return ""

    cur_date = today if isinstance(today, datetime.date) else datetime.date.today()
    d_str = cur_date.isoformat()
    if not any(start <= d_str <= end for start, end in SEASONAL_INTRO_WINDOWS):
        return ""

    candidates: List[str] = []
    custom_path = str(data.get("seasonal_intro_path") or "").strip()
    if custom_path:
        candidates.append(custom_path)

    try:
        from utils.path_utils import get_app_data_dir, get_resource_path

        candidates.append(os.path.join(get_app_data_dir(), "sns_intros", SEASONAL_INTRO_FILENAME))
        candidates.append(get_resource_path(os.path.join("assets", "sns", "intros", SEASONAL_INTRO_FILENAME)))
    except Exception:
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidates.append(os.path.join(base_dir, "assets", "sns", "intros", SEASONAL_INTRO_FILENAME))

    for cand in candidates:
        if cand and os.path.isfile(cand):
            try:
                if os.path.getsize(cand) > 1024:
                    return cand
            except OSError:
                continue
    return ""


def _build_piecewise_linear_expr(points: List[Tuple[float, float]], default_val: float) -> str:
    """Build a safe FFmpeg piecewise linear expression across sorted (t_sec, px_val) keyframes."""
    cleaned: List[Tuple[float, float]] = []
    for t_raw, v_raw in sorted(points, key=lambda item: float(item[0])):
        t_val = max(0.0, float(t_raw))
        v_val = float(v_raw)
        if not cleaned or (t_val - cleaned[-1][0]) >= 0.05:
            cleaned.append((t_val, v_val))
        else:
            cleaned[-1] = (cleaned[-1][0], v_val)
    if len(cleaned) < 2:
        val = cleaned[0][1] if cleaned else float(default_val)
        return str(int(round(val)))
    expr = f"{cleaned[-1][1]:.1f}"
    for i in range(len(cleaned) - 2, -1, -1):
        t0, v0 = cleaned[i]
        t1, v1 = cleaned[i + 1]
        dt = max(0.05, t1 - t0)
        slope = (v1 - v0) / dt
        if abs(slope) < 0.01:
            seg = f"{v0:.1f}"
        else:
            seg = f"({v0:.1f}+({slope:.3f})*(t-{t0:.3f}))"
        expr = f"if(lt(t,{t1:.3f}),{seg},{expr})"
    return expr


def _eval_piecewise_linear(points: List[Tuple[float, float]], t_sec: float, default_val: float) -> float:
    """Evaluate the exact same piecewise-linear curve used by _build_piecewise_linear_expr()."""
    cleaned: List[Tuple[float, float]] = []
    for t_raw, v_raw in sorted(points, key=lambda item: float(item[0])):
        t_val = max(0.0, float(t_raw))
        v_val = float(v_raw)
        if not cleaned or (t_val - cleaned[-1][0]) >= 0.05:
            cleaned.append((t_val, v_val))
        else:
            cleaned[-1] = (cleaned[-1][0], v_val)
    if not cleaned:
        return float(default_val)
    if len(cleaned) == 1 or t_sec <= cleaned[0][0]:
        return float(cleaned[0][1])
    if t_sec >= cleaned[-1][0]:
        return float(cleaned[-1][1])
    for i in range(len(cleaned) - 1):
        t0, v0 = cleaned[i]
        t1, v1 = cleaned[i + 1]
        if t0 <= t_sec <= t1:
            dt = max(0.05, t1 - t0)
            frac = max(0.0, min(1.0, (t_sec - t0) / dt))
            return float(v0 + (v1 - v0) * frac)
    return float(cleaned[-1][1])


def _auto_track_landscape_video(
    video_path: str,
    start_sec: float,
    duration: float,
) -> Tuple[List[List[float]], float, float]:
    """Track athletes or primary moving subject inside a landscape video for 9:16 full-bleed cropping."""
    if not video_path or not os.path.isfile(video_path) or duration <= 0.1:
        return [], 0.50, 0.50

    # Pass 1: Reuse sparring Blue/Red athlete tracker from reel_editor (zero modification to reel_editor.py)
    try:
        from modules.sns.reel_editor import compute_dynamic_athlete_track

        res = compute_dynamic_athlete_track(video_path, start_sec, duration)
        pts = list(res.get("track_points") or []) if isinstance(res, dict) else []
        active_mot = float(res.get("active_motion") or 0.0) if isinstance(res, dict) else 0.0
        if len(pts) >= 2 and (any(abs(float(p[1]) - 0.50) > 0.03 for p in pts if len(p) >= 2) or active_mot > 0.5):
            fx = max(0.10, min(0.90, float(res.get("focus_x") or 0.50)))
            fy = max(0.15, min(0.85, float(res.get("focus_y") or 0.54)))
            return pts, fx, fy
    except Exception:
        pass

    # Pass 2: General landscape motion + Sobel saliency centroid tracker (~4 fps)
    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return [], 0.50, 0.50
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            if fps < 1.0 or fps > 240.0:
                fps = 30.0
            st_frame = max(0, int(round(max(0.0, float(start_sec)) * fps)))
            cap.set(cv2.CAP_PROP_POS_FRAMES, st_frame)
            step_frames = max(1, int(round(fps * 0.25)))
            end_offset = max(step_frames, int(round(float(duration) * fps)))

            tw, th = 320, 180
            xs = np.linspace(0.0, 1.0, tw, dtype=np.float32)
            prev_gray = None
            raw_pts: List[Tuple[float, float]] = []
            f_idx = 0
            while f_idx <= end_offset:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if f_idx % step_frames == 0:
                    t_rel = round(f_idx / fps, 3)
                    small = cv2.resize(frame, (tw, th))
                    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
                    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
                    edges = np.hypot(gx, gy)
                    e_max = float(np.max(edges)) if edges.size else 0.0
                    edges_n = edges / max(1e-4, e_max)

                    if prev_gray is not None:
                        diff = cv2.absdiff(gray, prev_gray)
                        mot_n = (diff > 18).astype(np.float32)
                        energy = 0.70 * mot_n + 0.30 * edges_n
                    else:
                        energy = edges_n
                    prev_gray = gray

                    y0, y1 = int(th * 0.10), int(th * 0.90)
                    prof = np.mean(energy[y0:y1, :], axis=0)
                    w_sum = float(np.sum(prof))
                    cx = float(np.sum(prof * xs) / w_sum) if w_sum > 1e-4 else 0.50
                    raw_pts.append((t_rel, max(0.16, min(0.84, cx))))
                f_idx += 1
        finally:
            cap.release()

        if len(raw_pts) < 2:
            if raw_pts:
                c0 = raw_pts[0][1]
                return [[0.0, round(c0, 4), 0.50]], round(c0, 4), 0.50
            return [], 0.50, 0.50

        # 3-point moving average + velocity clamp (max |dx/dt| <= 0.28/s)
        cxs = [p[1] for p in raw_pts]
        smooth_cxs: List[float] = []
        for i in range(len(cxs)):
            lo = max(0, i - 1)
            hi = min(len(cxs), i + 2)
            smooth_cxs.append(sum(cxs[lo:hi]) / float(hi - lo))
        clamped: List[List[float]] = [[raw_pts[0][0], round(smooth_cxs[0], 4), 0.50]]
        for i in range(1, len(raw_pts)):
            t_cur = raw_pts[i][0]
            t_prev, prev_cx, _ = clamped[-1]
            dt = max(0.05, t_cur - t_prev)
            max_step = 0.28 * dt
            cx_cur = max(prev_cx - max_step, min(prev_cx + max_step, smooth_cxs[i]))
            cx_cur = max(0.16, min(0.84, cx_cur))
            clamped.append([t_cur, round(cx_cur, 4), 0.50])

        span_x = max(p[1] for p in clamped) - min(p[1] for p in clamped)
        if span_x < 0.06:
            mid = sum(p[1] for p in clamped) / float(len(clamped))
            x_a = max(0.18, min(0.82, mid - 0.07))
            x_b = max(0.18, min(0.82, mid + 0.07))
            clamped = [
                [0.0, round(x_a, 4), 0.50],
                [round(max(0.5, float(duration)), 3), round(x_b, 4), 0.50],
            ]
        fx_out = round(sum(p[1] for p in clamped) / float(len(clamped)), 4)
        return clamped, fx_out, 0.50
    except Exception:
        return [], 0.50, 0.50


def _analyze_landscape_photo_camera_path(
    image_path: str,
    target_ar: float = 1080.0 / 1920.0,
) -> dict:
    """Plan a smooth horizontal camera pan across wide illustrations/photos instead of dead center-cropping."""
    fallback = {"use_wide_pan": False, "x_start": 0.5, "x_end": 0.5, "focus_x": 0.5, "aspect": 0.5625}
    if not image_path or not os.path.isfile(image_path):
        return fallback
    try:
        import cv2
        import numpy as np
        from PIL import Image as _PilImg, ImageOps as _PilOps

        with _PilImg.open(image_path) as raw:
            im = _PilOps.exif_transpose(raw).convert("RGB")
        src_w, src_h = im.size
        aspect = src_w / float(max(1, src_h))
        if aspect <= 0.90:
            return {"use_wide_pan": False, "x_start": 0.5, "x_end": 0.5, "focus_x": 0.5, "aspect": aspect}

        tw = 320
        th = max(64, int(round(tw / max(0.2, aspect))))
        rgb = np.array(im.resize((tw, th), _PilImg.Resampling.BILINEAR), dtype=np.float32)

        # Outer 6px border median color cleanly separates characters in white/cream illustrations
        border_px = np.concatenate(
            [
                rgb[:6, :, :].reshape(-1, 3),
                rgb[-6:, :, :].reshape(-1, 3),
                rgb[:, :6, :].reshape(-1, 3),
                rgb[:, -6:, :].reshape(-1, 3),
            ],
            axis=0,
        )
        bg_col = np.median(border_px, axis=0)
        bg_diff = np.mean(np.abs(rgb - bg_col), axis=2)
        bg_diff_n = bg_diff / max(1.0, float(np.max(bg_diff)))

        u8_rgb = rgb.astype(np.uint8)
        gray = cv2.cvtColor(u8_rgb, cv2.COLOR_RGB2GRAY)
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        sobel = np.hypot(gx, gy)
        sobel_n = sobel / max(1.0, float(np.max(sobel)))

        hsv = cv2.cvtColor(u8_rgb, cv2.COLOR_RGB2HSV)
        sat_n = hsv[:, :, 1].astype(np.float32) / 255.0

        sal = 0.50 * bg_diff_n + 0.35 * sobel_n + 0.15 * sat_n
        # Zero out top/bottom 6% strips and bottom-right corner watermark region
        sal[: max(1, int(th * 0.06)), :] = 0.0
        sal[min(th - 1, int(th * 0.94)) :, :] = 0.0
        sal[int(th * 0.84) :, int(tw * 0.76) :] = 0.0

        # Boost detected faces strongly so kids'/coaches' faces always command camera focus
        try:
            cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            if os.path.isfile(cascade_path):
                fc = cv2.CascadeClassifier(cascade_path)
                faces = fc.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=4, minSize=(18, 18))
                if len(faces) > 0:
                    yy, xx = np.mgrid[0:th, 0:tw]
                    for fx, fy, fw, fh in faces[:8]:
                        cx_f = fx + fw * 0.5
                        cy_f = fy + fh * 0.5
                        sx = max(8.0, fw * 0.65)
                        sy = max(8.0, fh * 0.65)
                        gauss = np.exp(-0.5 * (((xx - cx_f) / sx) ** 2 + ((yy - cy_f) / sy) ** 2))
                        sal += (2.5 * gauss).astype(np.float32)
        except Exception:
            pass

        prof = np.mean(sal, axis=0).astype(np.float32)
        kernel = np.ones(15, dtype=np.float32) / 15.0
        prof = np.convolve(prof, kernel, mode="same")
        total_e = float(np.sum(prof))
        if total_e <= 1e-5:
            return {"use_wide_pan": True, "x_start": 0.35, "x_end": 0.65, "focus_x": 0.5, "aspect": aspect}

        cdf = np.cumsum(prof) / total_e
        p15 = float(np.searchsorted(cdf, 0.15)) / float(tw)
        p50 = float(np.searchsorted(cdf, 0.50)) / float(tw)
        p85 = float(np.searchsorted(cdf, 0.85)) / float(tw)

        left_e = float(np.sum(prof[:145])) / total_e
        right_e = float(np.sum(prof[175:])) / total_e
        lp = (float(np.argmax(prof[:145])) / float(tw)) if left_e >= 0.26 else None
        rp = (float(175 + np.argmax(prof[175:])) / float(tw)) if right_e >= 0.26 else None

        win_w_norm = min(1.0, float(target_ar) / max(0.2, aspect))
        min_cx = win_w_norm * 0.5
        max_cx = 1.0 - min_cx
        _clamp_cx = lambda v: max(min_cx, min(max_cx, float(v)))

        if (p85 - p15) >= 0.40 or (lp is not None and rp is not None and (rp - lp) >= 0.36):
            x_start = _clamp_cx(lp if lp is not None else p15 + 0.08)
            x_end = _clamp_cx(rp if rp is not None else p85 - 0.08)
            if x_end < x_start:
                x_start, x_end = x_end, x_start
            focus_x = x_start
        else:
            cx = _clamp_cx(p50)
            x_start = _clamp_cx(cx - 0.07)
            x_end = _clamp_cx(cx + 0.07)
            focus_x = cx

        return {
            "use_wide_pan": (max_cx - min_cx) >= 0.04,
            "x_start": round(x_start, 4),
            "x_end": round(x_end, 4),
            "focus_x": round(focus_x, 4),
            "aspect": aspect,
        }
    except Exception:
        return fallback

ProgressCallback = Optional[Callable[[int, int, str], None]]

_THEME_TRANSITIONS = {
    "action": ("wipeleft", "slideright", "smoothleft", "fade"),
    "news": ("wipeleft", "fade", "smoothleft"),
    "kids": ("circleopen", "slideup", "smoothleft", "fade"),
    "series": ("smoothleft", "fade", "smoothright"),
    "reel": ("fade", "dissolve"),
}

_COLOR_GRADE_FILTERS = {
    "cinema_punch": "eq=contrast=1.08:saturation=1.14:brightness=0.01,unsharp=5:5:0.45:3:3:0.0",
    "warm_bright": "eq=contrast=1.05:saturation=1.16:brightness=0.03,unsharp=5:5:0.35:3:3:0.0",
    "clean_film": "eq=contrast=1.05:saturation=1.10:brightness=0.02,unsharp=5:5:0.35:3:3:0.0",
}


class ShortsMaker:
    """Renders a ShortsStoryboard into a platform-compliant 1080x1920 H.264/AAC MP4."""

    def __init__(self) -> None:
        self.ffmpeg = find_ffmpeg()

    def _emit_progress(self, cb: ProgressCallback, step: int, total: int, msg: str) -> None:
        if cb:
            try:
                cb(step, total, msg)
            except Exception:
                pass

    def _get_video_encoder_args(self, cfg: RenderConfig, use_hw: bool = True) -> List[str]:
        if use_hw and sys.platform == "darwin":
            return [
                "-c:v",
                "h264_videotoolbox",
                "-b:v",
                cfg.video_bitrate,
                "-pix_fmt",
                "yuv420p",
            ]
        return [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
        ]

    def _run_ffmpeg_with_fallback(self, base_cmd: List[str], cfg: RenderConfig, out_path: str) -> None:
        """Run FFmpeg with OS-optimal encoder and automatic libx264 fallback on HW failure."""
        use_hw = sys.platform == "darwin"
        cmd_hw = [self.ffmpeg, "-y", *base_cmd, *self._get_video_encoder_args(cfg, use_hw=use_hw), out_path]
        err_tail = ""
        try:
            proc = run_subprocess_safe(cmd_hw, capture_output=True, text=True, timeout=90 if use_hw else 180)
            if proc.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                return
            err_tail = proc.stderr[-600:]
        except subprocess.TimeoutExpired:
            err_tail = "FFmpeg HW encode timed out"

        if use_hw:
            print("[Step 2] [ShortsMaker] VideoToolbox 인코딩 실패, libx264 폴백 시도 (상태: 시도)")
            cmd_sw = [self.ffmpeg, "-y", *base_cmd, *self._get_video_encoder_args(cfg, use_hw=False), out_path]
            proc_sw = run_subprocess_safe(cmd_sw, capture_output=True, text=True, timeout=240)
            if proc_sw.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                return
            raise RuntimeError(f"FFmpeg libx264 failed: {proc_sw.stderr[-600:]}")

        raise RuntimeError(f"FFmpeg failed: {err_tail}")

    @staticmethod
    def _ensure_varied_motions(scenes: List[SceneItem]) -> List[SceneItem]:
        """Avoid consecutive identical Ken Burns motions across image scenes."""
        prev_motion = ""
        cycle_idx = 0
        for sc in scenes:
            if sc.media_type != "image" or sc.motion == "none" or is_visual_card_path(sc.media_path):
                continue
            cur = str(sc.motion or "zoom_in")
            if cur == prev_motion:
                for offset in range(len(_VARIETY_MOTION_CYCLE)):
                    cand = _VARIETY_MOTION_CYCLE[(cycle_idx + offset) % len(_VARIETY_MOTION_CYCLE)]
                    if cand != prev_motion:
                        cur = cand
                        cycle_idx = (cycle_idx + offset + 1) % len(_VARIETY_MOTION_CYCLE)
                        break
                sc.motion = cur
            prev_motion = cur
        return scenes

    def _normalize_durations(
        self,
        scenes: List[SceneItem],
        storyboard: ShortsStoryboard,
    ) -> Tuple[List[SceneItem], float]:
        """Scale scene durations if total length would exceed target/platform duration cap."""
        cfg = storyboard.render
        outro_dur = storyboard.outro.duration if storyboard.outro.enabled else 0.0
        n_clips = len(scenes) + (1 if storyboard.outro.enabled else 0)
        overlap_total = max(0, n_clips - 1) * cfg.transition_sec
        copied = self._ensure_varied_motions([SceneItem.from_dict(s.to_dict()) for s in scenes])
        raw_scene_sum = sum(s.duration for s in copied)
        est_total = raw_scene_sum + outro_dur - overlap_total

        t_cap = float(getattr(cfg, "target_duration_sec", 0.0) or 0.0)
        eff_cap = min(t_cap, cfg.max_total_duration) if t_cap > 0.0 else cfg.max_total_duration

        if est_total <= eff_cap or raw_scene_sum <= 0:
            return copied, outro_dur

        available_for_scenes = max(len(copied) * 1.5, eff_cap - outro_dur + overlap_total)
        ratio = available_for_scenes / raw_scene_sum
        tight_pad = (
            str(getattr(cfg, "speech_speed", "normal") or "normal").strip().lower() == "fast"
            or float(getattr(cfg, "speech_rate", 0.0) or 0.0) >= 1.25
            or (0.0 < t_cap <= 45.0)
        )
        adjusted: List[SceneItem] = []
        for idx, scene in enumerate(copied):
            is_rev = bool(getattr(scene, "reverse", False))
            min_floor = 0.55 if is_rev else 1.5
            if scene.voice_path and os.path.isfile(scene.voice_path):
                vdur = probe_audio_duration(scene.voice_path)
                if vdur > 0.2:
                    lead_pad, tail_pad = (
                        compute_scene_voice_padding(idx, len(copied), cfg.transition_sec, tight=True)
                        if tight_pad
                        else compute_scene_voice_padding(idx, len(copied), cfg.transition_sec)
                    )
                    if (
                        idx == len(copied) - 1
                        and not storyboard.outro.enabled
                        and storyboard.theme not in ("news", "reel")
                    ):
                        tail_pad = round(max(tail_pad, 0.85), 3)
                    min_floor = max(min_floor, round(vdur + lead_pad + tail_pad, 2))
            if is_rev:
                scene.duration = round(max(min_floor, min(scene.duration, scene.duration * ratio)), 2)
            else:
                scene.duration = round(max(min_floor, scene.duration * ratio), 2)
            adjusted.append(scene)
        return adjusted, outro_dur

    @staticmethod
    def _smoothstep_expr(denom: int) -> str:
        """Cubic smoothstep easing expression t*t*(3-2*t) for silky FFmpeg zoompan motion."""
        d = max(1, int(denom))
        return f"(on/{d})*(on/{d})*(3-2*(on/{d}))"

    def _zoompan_expr(self, motion: str, frames: int) -> str:
        denom = max(1, frames - 1)
        s = self._smoothstep_expr(denom)
        if motion == "zoom_out":
            return f"z='max(1.0,1.13-0.13*{s})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        if motion == "zoom_punch":
            # Fast quadratic ease-out punch-in during the first ~38% of the cut, followed by gentle drift
            p_frames = max(1, int(round(denom * 0.38)))
            return (
                f"z='min(1.14,1.0+0.11*(1-(1-min(1,on/{p_frames}))*(1-min(1,on/{p_frames})))+0.03*on/{denom})'"
                f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            )
        if motion == "pan_diag_tl_br":
            return f"z='1.12':x='(iw-iw/zoom)*{s}':y='(ih-ih/zoom)*{s}'"
        if motion == "pan_diag_tr_bl":
            return f"z='1.12':x='(iw-iw/zoom)*(1-{s})':y='(ih-ih/zoom)*{s}'"
        if motion == "pan_left":
            return f"z='1.11':x='(iw-iw/zoom)*(1-{s})':y='ih/2-(ih/zoom/2)'"
        if motion == "pan_right":
            return f"z='1.11':x='(iw-iw/zoom)*{s}':y='ih/2-(ih/zoom/2)'"
        if motion == "none":
            return "z='1.0':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        # Default: zoom_in
        return f"z='min(1.13,1.0+0.13*{s})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"

    @staticmethod
    def _continuous_reversal_zoompan_expr(motion: str, frames: int) -> str:
        """Build a single C1-continuous smoothstep ping-pong reversal zoompan expression (zoom in->out, left->right)."""
        h1 = max(1, frames // 2)
        h2 = max(1, frames - 1 - h1)
        u1 = f"min(1,on/{h1})"
        u2 = f"max(0,(on-{h1})/{h2})"
        s1 = f"({u1}*{u1}*(3-2*{u1}))"
        s2 = f"({u2}*{u2}*(3-2*{u2}))"
        pp_z = f"({s1}-0.85*{s2})"
        pp_p = f"({s1}-0.88*{s2})"

        if motion == "zoom_out":
            return f"z='max(1.0,1.13-0.13*{pp_z})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        if motion == "pan_right":
            return f"z='1.11':x='(iw-iw/zoom)*(0.05+0.90*{pp_p})':y='ih/2-(ih/zoom/2)'"
        if motion == "pan_left":
            return f"z='1.11':x='(iw-iw/zoom)*(0.95-0.90*{pp_p})':y='ih/2-(ih/zoom/2)'"
        if motion == "pan_diag_tl_br":
            return (
                f"z='1.12':x='(iw-iw/zoom)*(0.06+0.88*{pp_p})'"
                f":y='(ih-ih/zoom)*(0.14+0.68*{pp_p})'"
            )
        if motion == "pan_diag_tr_bl":
            return (
                f"z='1.12':x='(iw-iw/zoom)*(0.94-0.88*{pp_p})'"
                f":y='(ih-ih/zoom)*(0.14+0.68*{pp_p})'"
            )
        # Default (zoom_punch, zoom_in, etc.): smooth zoom-in -> seamlessly zoom-out from exact peak
        return f"z='min(1.13,1.0+0.13*{pp_z})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"

    @staticmethod
    def _normalize_top_headline_key(text: str) -> str:
        clean = str(text or "").replace("*", "").strip().lower()
        return re.sub(r"[\s.,!?:;·\-—~()\[\]\"']+", "", clean)

    @staticmethod
    def _read_visual_card_title(media_path: str) -> str:
        if not media_path or not is_visual_card_path(media_path):
            return ""
        try:
            spec_path = get_visual_card_spec_path(media_path)
            if not spec_path or not os.path.isfile(spec_path):
                return ""
            with open(spec_path, "r", encoding="utf-8") as sf:
                spec = json.load(sf)
            if isinstance(spec, dict):
                return str(spec.get("title") or "").strip()
        except Exception:
            return ""
        return ""

    def _hook_for_scene(
        self,
        storyboard: ShortsStoryboard,
        idx: int,
        scene: Optional[SceneItem] = None,
        is_subscribe_closing: bool = False,
        will_use_narration_sub: bool = True,
    ) -> str:
        if storyboard.theme == "news":
            return storyboard.hook_text
        if storyboard.theme == "reel":
            return storyboard.hook_text if idx == 0 else ""
        if is_subscribe_closing:
            return ""
        if idx == 0:
            return storyboard.hook_text
        if bool(getattr(storyboard.render, "show_key_point_banner", False)):
            return ""
        if not will_use_narration_sub:
            return ""
        ordered = storyboard.ordered_scenes()
        cur_scene = scene or (ordered[idx] if 0 <= idx < len(ordered) else None)
        cand = str(getattr(cur_scene, "caption", "") or "").strip() if cur_scene is not None else ""
        if not cand or len(cand.replace("*", "").strip()) > 24:
            return ""
        cand_key = self._normalize_top_headline_key(cand)
        hook_key = self._normalize_top_headline_key(storyboard.hook_text)
        if not cand_key or cand_key == hook_key:
            return ""
        if idx >= 2 and idx - 1 < len(ordered):
            prev_key = self._normalize_top_headline_key(getattr(ordered[idx - 1], "caption", ""))
            if prev_key and cand_key == prev_key:
                return ""
        if cur_scene is not None and is_visual_card_path(cur_scene.media_path):
            card_title_key = self._normalize_top_headline_key(self._read_visual_card_title(cur_scene.media_path))
            if card_title_key and (
                cand_key == card_title_key
                or (len(cand_key) >= 4 and cand_key in card_title_key)
                or (len(card_title_key) >= 4 and card_title_key in cand_key)
            ):
                return ""
        return cand

    @staticmethod
    def _is_text_evidence_scene(scene: SceneItem) -> bool:
        if scene.caption_mode == "summary":
            return True
        if scene.caption_mode == "full":
            return False
        return scene.media_type == "image" and "evidence_cards" in scene.media_path.replace("\\", "/")

    @staticmethod
    def _effective_scene_caption(scene: SceneItem, theme: str, is_text_card: bool) -> str:
        if scene.caption:
            return scene.caption
        if theme == "news" and not is_text_card and scene.narration:
            return scene.narration[:36].strip()
        return scene.caption

    @staticmethod
    def _split_tokens_balanced(tokens: List[str], max_chars: int) -> List[str]:
        """Split a token list into balanced chunks avoiding single-word trailing orphans."""
        if not tokens:
            return []
        joined = " ".join(tokens)
        if len(joined) <= max_chars or len(tokens) == 1:
            return [joined]

        n_parts = max(2, math.ceil(len(joined) / float(max(8, max_chars))))
        n_parts = min(n_parts, len(tokens))
        m = len(tokens)
        target = len(joined) / float(n_parts)

        # Prefix lengths for O(1) substring length calculation
        pref = [0] * (m + 1)
        for idx, tok in enumerate(tokens):
            pref[idx + 1] = pref[idx] + len(tok)

        def seg_len(a: int, b: int) -> int:
            return (pref[b] - pref[a]) + max(0, b - a - 1)

        inf = 10**12
        dp = [[inf] * (m + 1) for _ in range(n_parts + 1)]
        parent = [[-1] * (m + 1) for _ in range(n_parts + 1)]
        dp[0][0] = 0.0

        for k in range(1, n_parts + 1):
            for i in range(k, m - (n_parts - k) + 1):
                for j in range(k - 1, i):
                    if dp[k - 1][j] >= inf:
                        continue
                    slen = seg_len(j, i)
                    cost = (slen - target) ** 2
                    if slen > max_chars and (i - j) > 1:
                        cost += 500.0 + (slen - max_chars) * 20.0
                    if slen < 9 or (i - j) == 1:
                        cost += 250.0
                    total_cost = dp[k - 1][j] + cost
                    if total_cost < dp[k][i]:
                        dp[k][i] = total_cost
                        parent[k][i] = j

        # Backtrack best partition
        bounds: List[Tuple[int, int]] = []
        cur_i = m
        for k in range(n_parts, 0, -1):
            prev_j = parent[k][cur_i]
            if prev_j < 0:
                bounds = []
                break
            bounds.append((prev_j, cur_i))
            cur_i = prev_j

        if bounds:
            bounds.reverse()
            return [" ".join(tokens[a:b]) for a, b in bounds]

        # Fallback greedy split if DP could not find bounds
        out: List[str] = []
        buf = ""
        for tok in tokens:
            cand = f"{buf} {tok}".strip() if buf else tok
            if len(cand) <= max_chars:
                buf = cand
            else:
                if buf:
                    out.append(buf)
                buf = tok
        if buf:
            out.append(buf)
        return out

    @staticmethod
    def _split_narration_chunks(text: str, max_chars: int = 26) -> List[str]:
        """Split Korean narration into balanced subtitle chunks without mid-word breaks or orphans."""
        clean = " ".join((text or "").strip().split())
        if not clean:
            return []

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
        raw_tagged: List[Tuple[int, str]] = []

        for sent_idx, sent in enumerate(sentences):
            if len(sent) <= max_chars:
                raw_tagged.append((sent_idx, sent))
                continue
            clauses = [c.strip() for c in re.split(r"(?<=,)\s+", sent) if c.strip()]
            sent_chunks: List[str] = []
            for clause in clauses:
                if len(clause) <= max_chars:
                    sent_chunks.append(clause)
                else:
                    sent_chunks.extend(ShortsMaker._split_tokens_balanced(clause.split(), max_chars))

            # Merge or rebalance short/1-token trailing chunks inside the same sentence
            balanced_sent: List[str] = []
            for chunk in sent_chunks:
                if not balanced_sent:
                    balanced_sent.append(chunk)
                    continue
                is_short_or_orphan = len(chunk.split()) == 1 or len(chunk) < 9
                if is_short_or_orphan:
                    prev = balanced_sent[-1]
                    if len(prev) + 1 + len(chunk) <= max_chars + 10 and (
                        not prev.endswith((".", "!", "?")) or len(chunk) < 8
                    ):
                        balanced_sent[-1] = f"{prev} {chunk}"
                        continue
                    combined_tokens = prev.split() + chunk.split()
                    if len(combined_tokens) >= 4:
                        rebalanced = ShortsMaker._split_tokens_balanced(combined_tokens, max(max_chars, len(" ".join(combined_tokens)) // 2 + 4))
                        if len(rebalanced) == 2:
                            balanced_sent[-1] = rebalanced[0]
                            balanced_sent.append(rebalanced[1])
                            continue
                balanced_sent.append(chunk)

            for ch in balanced_sent:
                raw_tagged.append((sent_idx, ch))

        merged: List[str] = []
        for idx, (s_id, chunk) in enumerate(raw_tagged):
            if (
                merged
                and (len(chunk) < 7 or len(chunk.split()) == 1)
                and len(merged[-1]) + 1 + len(chunk) <= max_chars + 10
                and (idx > 0 and (raw_tagged[idx - 1][0] == s_id or len(chunk) < 8))
            ):
                merged[-1] = f"{merged[-1]} {chunk}"
            else:
                merged.append(chunk)
        return merged

    @staticmethod
    def _build_scene_caption_timeline(
        scene: SceneItem,
        theme: str,
        is_text_card: bool,
        dur: float,
        sync_narration_subtitles: bool,
        voice_lead_sec: float = 0.0,
        voice_tail_sec: float = 0.0,
        max_chars: int = 26,
    ) -> List[Tuple[float, float, str, bool]]:
        """Build time-synced subtitle segments across a scene duration."""
        if sync_narration_subtitles and not is_text_card and scene.narration.strip():
            chunks = ShortsMaker._split_narration_chunks(scene.narration, max_chars=max(10, int(max_chars or 16)))
            if chunks:
                lead = max(0.0, float(voice_lead_sec or 0.0))
                tail = max(0.0, float(voice_tail_sec or 0.0))
                speech_span = max(0.4, dur - lead - tail)
                weights = [max(4, len(c.replace(" ", ""))) for c in chunks]
                total_w = float(sum(weights))
                if len(chunks) == 1:
                    return [(0.0, dur, chunks[0], True)]
                timeline: List[Tuple[float, float, str, bool]] = []
                cur_t = 0.0
                for i, (chunk, w) in enumerate(zip(chunks, weights)):
                    if i == 0:
                        end_t = round(lead + speech_span * (w / total_w), 3)
                    elif i == len(chunks) - 1:
                        end_t = dur
                    else:
                        end_t = round(cur_t + speech_span * (w / total_w), 3)
                    end_t = min(dur, max(cur_t + 0.05, end_t)) if i < len(chunks) - 1 else dur
                    timeline.append((cur_t, max(cur_t + 0.05, end_t), chunk, True))
                    cur_t = end_t
                return timeline
        return [(0.0, dur, ShortsMaker._effective_scene_caption(scene, theme, is_text_card), False)]

    def _render_scene_overlays(
        self,
        scene: SceneItem,
        idx: int,
        total_scenes: int,
        dur: float,
        storyboard: ShortsStoryboard,
        work_dir: str,
        voice_lead_sec: float = 0.0,
        voice_tail_sec: float = 0.0,
        is_subscribe_closing: bool = False,
    ) -> Tuple[List[str], List[Tuple[float, float]]]:
        """Render one transparent PNG overlay per timed subtitle segment in the scene."""
        cfg = storyboard.render
        if str(getattr(scene, "caption_mode", "") or "") == "snapshot":
            from PIL import Image as _PilImage

            blank_ov = _PilImage.new("RGBA", (cfg.width, cfg.height), (0, 0, 0, 0))
            ov_path = os.path.join(work_dir, f"scene_{idx:02d}_ov_00.png")
            blank_ov.save(ov_path, format="PNG")
            return [ov_path], [(0.0, dur)]
        is_text_card = self._is_text_evidence_scene(scene)
        sub_max = max(10, min(32, int(getattr(cfg, "subtitle_max_chars", 16) or 16)))
        timeline = self._build_scene_caption_timeline(
            scene,
            storyboard.theme,
            is_text_card,
            dur,
            cfg.sync_narration_subtitles,
            voice_lead_sec=voice_lead_sec,
            voice_tail_sec=voice_tail_sec,
            max_chars=sub_max,
        )
        overlay_paths: List[str] = []
        time_windows: List[Tuple[float, float]] = []
        last_seg = len(timeline) - 1
        if is_subscribe_closing:
            cta_start_seg = 0
        else:
            cta_start_seg = max(0, len(timeline) - 2) if storyboard.theme != "reel" else last_seg
        will_use_narration_sub = bool(timeline and timeline[0][3])
        scene_top_hook = self._hook_for_scene(
            storyboard,
            idx,
            scene=scene,
            is_subscribe_closing=is_subscribe_closing,
            will_use_narration_sub=will_use_narration_sub,
        )
        for seg_i, (t0, t1, cap_text, is_narr) in enumerate(timeline):
            overlay_img = render_caption_overlay(
                width=cfg.width,
                height=cfg.height,
                caption=cap_text,
                hook_text=scene_top_hook,
                scene_index=idx,
                total_scenes=total_scenes,
                font_path=cfg.font_path,
                theme=storyboard.theme,
                series_name=storyboard.series_name,
                episode_number=storyboard.episode_number,
                ending_cta=storyboard.ending_cta,
                source_note=storyboard.source_note,
                is_last_scene=(idx == total_scenes - 1 and seg_i >= cta_start_seg),
                is_text_card=is_text_card,
                total_episodes=storyboard.total_episodes,
                show_progress_bar=cfg.show_progress_bar,
                is_narration_sub=is_narr,
                bottom_tag=scene.caption or storyboard.series_name,
                show_top_ticker=cfg.show_top_ticker,
                replay_badge=str(getattr(scene, "replay_badge", "") or ""),
                coach_note=str(getattr(scene, "coach_note", "") or ""),
                show_key_point_banner=bool(getattr(cfg, "show_key_point_banner", True)),
            )
            ov_path = os.path.join(work_dir, f"scene_{idx:02d}_ov_{seg_i:02d}.png")
            overlay_img.save(ov_path, format="PNG")
            overlay_paths.append(ov_path)
            time_windows.append((t0, t1))
        return overlay_paths, time_windows

    @staticmethod
    def _build_overlay_input_and_filter(
        overlay_paths: List[str],
        time_windows: List[Tuple[float, float]],
        dur: float,
        fps: int,
        work_dir: str,
        idx: int,
    ) -> Tuple[List[str], str]:
        """Build single FFmpeg overlay input stream (ffconcat when segmented) and filter string."""
        if len(overlay_paths) <= 1:
            ov_input = ["-loop", "1", "-t", f"{dur:.3f}", "-i", overlay_paths[0]]
            ov_filter = "[bg][1:v]overlay=0:0:eof_action=repeat:shortest=1,format=yuv420p[vout]"
            return ov_input, ov_filter

        seq_path = os.path.join(work_dir, f"scene_{idx:02d}_overlays.txt")
        lines: List[str] = ["ffconcat version 1.0"]
        last_i = len(overlay_paths) - 1
        for seg_i, (ov_p, (t0, t1)) in enumerate(zip(overlay_paths, time_windows)):
            escaped = os.path.abspath(ov_p).replace("\\", "/").replace("'", "'\\''")
            seg_dur = max(0.100, float(t1) - float(t0))
            if seg_i == last_i:
                seg_dur += 0.500
            lines.append(f"file '{escaped}'")
            lines.append(f"duration {seg_dur:.3f}")
        last_escaped = os.path.abspath(overlay_paths[-1]).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{last_escaped}'")
        with open(seq_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        ov_input = ["-f", "concat", "-safe", "0", "-i", seq_path]
        ov_filter = f"[1:v]fps={fps},format=rgba[ov];[bg][ov]overlay=0:0:eof_action=repeat:shortest=1,format=yuv420p[vout]"
        return ov_input, ov_filter

    def _render_motion_edu_card_scene(
        self,
        scene: SceneItem,
        idx: int,
        total_scenes: int,
        storyboard: ShortsStoryboard,
        work_dir: str,
        out_path: str,
        clip_dur: float,
        has_voice: bool,
        lead_pad: float,
        tail_pad: float,
    ) -> bool:
        """Render an animated multi-step reveal motion infographic card (0-won FFmpeg xfade)."""
        if clip_dur < 1.8:
            return False
        spec_path = get_visual_card_spec_path(scene.media_path)
        if not spec_path or not os.path.isfile(spec_path):
            return False
        try:
            with open(spec_path, "r", encoding="utf-8") as sf:
                spec = json.load(sf)
            if not isinstance(spec, dict):
                return False
        except Exception:
            return False

        cfg = storyboard.render
        kind = str(spec.get("kind") or "step_guide").strip().lower()

        try:
            card_kw = dict(
                kind=kind,
                title=str(spec.get("title") or ""),
                kicker=str(spec.get("kicker") or ""),
                items=list(spec.get("items") or []),
                left_title=str(spec.get("left_title") or ""),
                left_items=list(spec.get("left_items") or []),
                right_title=str(spec.get("right_title") or ""),
                right_items=list(spec.get("right_items") or []),
                illustration_path=str(spec.get("illustration_path") or ""),
                backdrop_image_path=str(spec.get("backdrop_image_path") or ""),
                width=1080,
                height=1920,
                font_path=cfg.font_path,
            )
            layout: dict = {}
            full_img = render_edu_info_card(
                **card_kw, reveal_step=None, progress_ratio=1.0, include_vs=False, out_layout=layout
            )
            empty_img = render_edu_info_card(**card_kw, reveal_step=0, progress_ratio=0.10, include_vs=False)
            vs_full_img = (
                render_edu_info_card(**card_kw, reveal_step=None, progress_ratio=1.0, include_vs=True)
                if kind == "compare_table"
                else None
            )
            item_rects = [tuple(int(v) for v in r) for r in (layout.get("item_rects") or [])]
            progress_rect = layout.get("progress_rect")
            vs_rect = layout.get("vs_rect") if kind == "compare_table" else None
            if not item_rects:
                return False

            # --- Pick animation style (never the same style twice in a row) ---
            style_pool = ("slide_right_in", "wipe_text", "fade_pop", "mixed_random")
            style = str(spec.get("anim_style") or "").strip().lower()
            if style not in style_pool:
                last_style = getattr(self, "_last_card_anim_style", "")
                cands = [s for s in style_pool if s != last_style] or list(style_pool)
                style = random.choice(cands)
            self._last_card_anim_style = style
            per_item_pool = ("slideleft", "wiperight", "fade", "slideright")
            style_map = {"slide_right_in": "slideleft", "wipe_text": "wiperight", "fade_pop": "fade"}
            n_items = len(item_rects)
            item_trans = [
                random.choice(per_item_pool) if style == "mixed_random" else style_map[style]
                for _ in range(n_items)
            ]

            # --- Timing ---
            tr_dur = round(max(0.16, min(0.34, clip_dur * 0.12)), 3)
            t0 = 0.28
            t_end_reveal = max(t0 + 0.5, clip_dur * 0.68)
            if n_items > 1:
                gap = max(tr_dur * 0.9, (t_end_reveal - t0 - tr_dur) / float(n_items - 1))
            else:
                gap = 0.0
            t_starts = [round(min(max(0.1, clip_dur - tr_dur - 0.12), t0 + i * gap), 3) for i in range(n_items)]

            def _save_patch(img, rect, name: str) -> str:
                p = os.path.join(work_dir, f"scene_{idx:02d}_{name}.png")
                img.crop(rect).convert("RGB").save(p, format="PNG")
                return p

            base_path = os.path.join(work_dir, f"scene_{idx:02d}_cardbase.png")
            empty_img.convert("RGB").save(base_path, format="PNG")

            fps = cfg.fps
            std = f"fps={fps},setsar=1,format=yuv420p"
            inputs: List[str] = ["-loop", "1", "-t", f"{clip_dur:.3f}", "-i", base_path]
            parts: List[str] = [f"[0:v]{std}[b0]"]
            cur = "b0"
            in_n = 1

            def _add_xfade(rect, e_img, f_img, name: str, trans: str, off: float, dur: float, gate: bool = False) -> None:
                nonlocal cur, in_n, inputs
                pe = _save_patch(e_img, rect, f"{name}_e")
                pf = _save_patch(f_img, rect, f"{name}_f")
                t_a = off + dur + 0.15
                t_b = max(0.5, clip_dur - off + 0.35)
                inputs += ["-loop", "1", "-t", f"{t_a:.3f}", "-i", pe]
                inputs += ["-loop", "1", "-t", f"{t_b:.3f}", "-i", pf]
                ia, ib = in_n, in_n + 1
                in_n += 2
                parts.append(f"[{ia}:v]{std}[{name}a]")
                parts.append(f"[{ib}:v]{std}[{name}b]")
                parts.append(f"[{name}a][{name}b]xfade=transition={trans}:duration={dur:.3f}:offset={off:.3f}[{name}x]")
                nxt = f"{name}o"
                gate_expr = f":enable='gte(t,{max(0.0, off - 0.02):.3f})'" if gate else ""
                parts.append(
                    f"[{cur}][{name}x]overlay=x={rect[0]}:y={rect[1]}{gate_expr}:eof_action=pass[{nxt}]"
                )
                cur = nxt

            if progress_rect:
                _add_xfade(tuple(progress_rect), empty_img, full_img, "pbar", "wiperight", 0.20, 0.50)
            for k, rect in enumerate(item_rects):
                _add_xfade(rect, empty_img, full_img, f"it{k}", item_trans[k], t_starts[k], tr_dur)
            if vs_rect and vs_full_img is not None:
                t_vs = round(min(max(0.2, clip_dur - 0.45), t_starts[-1] + tr_dur * 0.7), 3)
                _add_xfade(tuple(vs_rect), full_img, vs_full_img, "vs", "fade", t_vs, 0.24, gate=True)

            overlay_paths, time_windows = self._render_scene_overlays(
                scene,
                idx,
                total_scenes,
                clip_dur,
                storyboard,
                work_dir,
                voice_lead_sec=lead_pad,
                voice_tail_sec=tail_pad,
            )
            overlay_inputs, overlay_chain = self._build_overlay_input_and_filter(
                overlay_paths, time_windows, clip_dur, cfg.fps, work_dir, idx
            )
            ov_in_idx = in_n
            aud_in_idx = in_n + 1
            overlay_chain = overlay_chain.replace("[1:v]", f"[{ov_in_idx}:v]")

            if has_voice:
                delay_ms = max(0, int(round(lead_pad * 1000)))
                delay_expr = f"adelay={delay_ms}|{delay_ms}," if delay_ms > 0 else ""
                audio_input = ["-i", scene.voice_path]
                audio_filter = (
                    f";[{aud_in_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                    f"afade=t=in:st=0:d=0.04,{delay_expr}"
                    f"apad=whole_dur={clip_dur:.3f},atrim=duration={clip_dur:.3f}[aout]"
                )
                audio_map = "[aout]"
            else:
                audio_input = ["-f", "lavfi", "-t", f"{clip_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
                audio_filter = ""
                audio_map = f"{aud_in_idx}:a"

            if (int(cfg.width), int(cfg.height)) != (1080, 1920):
                tail_fmt = f";[{cur}]scale={cfg.width}:{cfg.height}:flags=lanczos,setsar=1,format=rgba[bg];"
            else:
                tail_fmt = f";[{cur}]format=rgba[bg];"
            bg_chain = ";".join(parts) + tail_fmt
            filter_complex = f"{bg_chain}{overlay_chain}{audio_filter}"

            base_cmd = [
                *inputs,
                *overlay_inputs,
                *audio_input,
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-map",
                audio_map,
                "-t",
                f"{clip_dur:.3f}",
                "-r",
                str(cfg.fps),
                "-c:a",
                "aac",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-b:a",
                cfg.audio_bitrate,
            ]
            self._run_ffmpeg_with_fallback(base_cmd, cfg, out_path)
            return os.path.isfile(out_path) and os.path.getsize(out_path) > 1024
        except Exception as motion_err:
            print(f"[Step 2] [ShortsMaker] 모션 인포카드 폴백(정지 카드 전환): {motion_err}")
            return False

    @staticmethod
    def _sticker_overlay_parts(
        sticker_path: str,
        sticker_pos: str,
        clip_dur: float,
        fps: int,
        in_idx: int,
        bg_in: str,
        bg_out: str,
        width: int = 1080,
        height: int = 1920,
    ) -> Tuple[List[str], str]:
        """Build (input args, filter chunk) for a small animated reaction sticker overlay.

        Placed inside the safe zone (below the hook, above the subtitles). Never uses shortest=1,
        so scene duration is never truncated by a short GIF.
        """
        ext = os.path.splitext(sticker_path)[1].lower()
        if ext == ".gif":
            in_args = ["-ignore_loop", "0", "-t", f"{clip_dur + 0.3:.3f}", "-i", sticker_path]
        else:
            in_args = ["-loop", "1", "-t", f"{clip_dur + 0.3:.3f}", "-i", sticker_path]
        mx = max(14, int(round(width * (36.0 / 1080.0))))
        stk_w = max(64, int(round(width * (176.0 / 1080.0))) & ~1)
        ty = int(round(height * (432.0 / 1920.0)))
        my = int(round(height * (710.0 / 1920.0)))
        by = int(round(height * (1040.0 / 1920.0)))
        coords = {
            "top_right": (f"W-w-{mx}", str(ty)),
            "top_left": (str(mx), str(ty)),
            "mid_right": (f"W-w-{mx}", str(my)),
            "bottom_right": (f"W-w-{mx}", str(by)),
        }
        sx, sy = coords.get(sticker_pos, coords["top_right"])
        flt = (
            f"[{in_idx}:v]fps={fps},format=rgba,scale={stk_w}:{stk_w}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"fade=t=in:st=0.28:d=0.22:alpha=1[stk];"
            f"[{bg_in}][stk]overlay=x={sx}:y={sy}:enable='gte(t,0.25)':eof_action=repeat,format=rgba[{bg_out}]"
        )
        return in_args, flt

    def _render_photo_scene(
        self,
        scene: SceneItem,
        idx: int,
        total_scenes: int,
        storyboard: ShortsStoryboard,
        work_dir: str,
        out_path: str,
        is_subscribe_closing: bool = False,
    ) -> bool:
        cfg = storyboard.render
        dur = scene.duration
        has_voice = bool(scene.voice_path and os.path.isfile(scene.voice_path))
        tight_pad = (
            str(getattr(cfg, "speech_speed", "normal") or "normal") == "fast"
            or float(getattr(cfg, "speech_rate", 0.0) or 0.0) >= 1.25
            or (0.0 < float(getattr(cfg, "target_duration_sec", 0.0) or 0.0) <= 45.0)
        )
        if has_voice:
            lead_pad, tail_pad = (
                compute_scene_voice_padding(idx, total_scenes, cfg.transition_sec, tight=True)
                if tight_pad
                else compute_scene_voice_padding(idx, total_scenes, cfg.transition_sec)
            )
            min_tail = round(max(tail_pad, cfg.transition_sec + 0.16), 3)
            if (
                idx == total_scenes - 1
                and not storyboard.outro.enabled
                and storyboard.theme not in ("news", "reel")
            ):
                min_tail = round(max(min_tail, 0.85), 3)
            tail_pad = min_tail
            actual_voice_dur = probe_audio_duration(scene.voice_path)
            if actual_voice_dur > 0.2:
                dur = max(dur, round(actual_voice_dur + lead_pad + tail_pad, 3))
        else:
            lead_pad, tail_pad = 0.0, 0.0

        frames = max(1, int(math.ceil(dur * cfg.fps)))
        clip_dur = frames / float(cfg.fps)

        if (
            str(getattr(scene, "caption_mode", "") or "") != "snapshot"
            and is_visual_card_path(scene.media_path)
            and os.path.isfile(get_visual_card_spec_path(scene.media_path))
        ):
            if self._render_motion_edu_card_scene(
                scene=scene,
                idx=idx,
                total_scenes=total_scenes,
                storyboard=storyboard,
                work_dir=work_dir,
                out_path=out_path,
                clip_dur=clip_dur,
                has_voice=has_voice,
                lead_pad=lead_pad,
                tail_pad=tail_pad,
            ):
                return has_voice

        use_wide_pan_cam = False
        wide_pan_meta: dict = {}
        if str(getattr(scene, "caption_mode", "") or "") == "snapshot":
            from PIL import Image as _PilImage, ImageOps as _PilImageOps

            with _PilImage.open(scene.media_path) as _snap_raw:
                snap_rgb = _PilImageOps.exif_transpose(_snap_raw).convert("RGB")
            sw = int(round(cfg.width * 1.06))
            sh = int(round(cfg.height * 1.06))
            sw += sw % 2
            sh += sh % 2
            canvas_img = snap_rgb.resize((sw, sh), _PilImage.Resampling.LANCZOS)
            canvas_path = os.path.join(work_dir, f"scene_{idx:02d}_canvas.png")
            canvas_img.save(canvas_path, format="PNG")
        else:
            use_full_bleed = (
                bool(getattr(cfg, "full_bleed", False))
                and storyboard.theme != "news"
                and not is_visual_card_path(scene.media_path)
                and not self._is_text_evidence_scene(scene)
            )
            if use_full_bleed and scene.motion != "none":
                cam = _analyze_landscape_photo_camera_path(
                    scene.media_path,
                    target_ar=cfg.width / float(max(1, cfg.height)),
                )
                if cam.get("use_wide_pan"):
                    from PIL import Image as _PilImage, ImageOps as _PilImageOps

                    with _PilImage.open(scene.media_path) as _w_raw:
                        w_rgb = _PilImageOps.exif_transpose(_w_raw).convert("RGB")
                    asp = float(cam["aspect"])
                    ch = int(round(cfg.height * 1.06))
                    ch -= ch % 2
                    cw = max(cfg.width + 4, int(round(ch * asp)))
                    cw -= cw % 2
                    if cw > 4096:
                        cw = 4096
                        ch = max(cfg.height, int(round(cw / max(0.2, asp))))
                        ch -= ch % 2
                    canvas_img = w_rgb.resize((cw, ch), _PilImage.Resampling.LANCZOS)
                    canvas_path = os.path.join(work_dir, f"scene_{idx:02d}_canvas_wide.png")
                    canvas_img.save(canvas_path, format="PNG")
                    use_wide_pan_cam = True
                    wide_pan_meta = {"cw": cw, "ch": ch, "x_start": cam["x_start"], "x_end": cam["x_end"]}
            if not use_wide_pan_cam:
                canvas_img = prepare_photo_canvas(
                    scene.media_path,
                    width=cfg.width,
                    height=cfg.height,
                    scale_factor=1.12,
                    fill_fullscreen=use_full_bleed,
                )
                canvas_path = os.path.join(work_dir, f"scene_{idx:02d}_canvas.png")
                canvas_img.save(canvas_path, format="PNG")

        overlay_paths, time_windows = self._render_scene_overlays(
            scene,
            idx,
            total_scenes,
            clip_dur,
            storyboard,
            work_dir,
            voice_lead_sec=lead_pad,
            voice_tail_sec=tail_pad,
            is_subscribe_closing=is_subscribe_closing,
        )
        overlay_inputs, overlay_chain = self._build_overlay_input_and_filter(
            overlay_paths, time_windows, clip_dur, cfg.fps, work_dir, idx
        )

        is_text_card = self._is_text_evidence_scene(scene)
        use_split_cut = (
            bool(getattr(cfg, "dynamic_cut_split", True))
            and not is_text_card
            and not is_visual_card_path(scene.media_path)
            and scene.motion != "none"
            and clip_dur >= 4.2
            and frames >= 48
        )

        if has_voice:
            delay_ms = max(0, int(round(lead_pad * 1000)))
            delay_expr = f"adelay={delay_ms}|{delay_ms}," if delay_ms > 0 else ""
            audio_input = ["-i", scene.voice_path]
            audio_filter = (
                f";[2:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.04,{delay_expr}"
                f"apad=whole_dur={clip_dur:.3f},atrim=duration={clip_dur:.3f}[aout]"
            )
            audio_map = "[aout]"
        else:
            audio_input = ["-f", "lavfi", "-t", f"{clip_dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            audio_filter = ""
            audio_map = "2:a"

        if use_wide_pan_cam:
            cw = int(wide_pan_meta["cw"])
            ch = int(wide_pan_meta["ch"])
            target_ar = cfg.width / float(max(1, cfg.height))
            crop_h = min(ch, cfg.height)
            crop_h -= crop_h % 2
            crop_w = min(cw, int(round(crop_h * target_ar)))
            crop_w -= crop_w % 2
            max_x = max(0, cw - crop_w)
            y_px = max(0, min(ch - crop_h, int(round((ch - crop_h) * 0.36))))
            x0 = max(0.0, min(float(max_x), float(wide_pan_meta["x_start"]) * cw - crop_w * 0.5))
            x1 = max(0.0, min(float(max_x), float(wide_pan_meta["x_end"]) * cw - crop_w * 0.5))
            hold = min(0.28, clip_dur * 0.10)
            move_d = max(0.35, clip_dur - 2.0 * hold)
            u_expr = f"min(1,max(0,(t-{hold:.3f})/{move_d:.3f}))"
            s_expr = f"({u_expr}*{u_expr}*(3-2*{u_expr}))"
            x_expr = f"{x0:.1f}+({x1 - x0:.1f})*{s_expr}"
            print(
                f"[Step 2] [ShortsMaker] 장면 {idx + 1} 와이드 카메라 팬 적용 "
                f"(x={wide_pan_meta['x_start']:.2f}→{wide_pan_meta['x_end']:.2f}, 캔버스 {cw}x{ch})"
            )
            bg_chain = (
                f"[0:v]fps={cfg.fps},crop={crop_w}:{crop_h}:'{x_expr}':{y_px},"
                f"scale={cfg.width}:{cfg.height}:flags=lanczos,setsar=1,format=rgba[bg];"
            )
        elif use_split_cut:
            zp_args = self._continuous_reversal_zoompan_expr(scene.motion, frames)
            bg_chain = (
                f"[0:v]zoompan={zp_args}:d={frames}:s={cfg.width}x{cfg.height}:fps={cfg.fps},"
                f"setsar=1,format=rgba[bg];"
            )
        else:
            zp_args = self._zoompan_expr(scene.motion, frames)
            bg_chain = (
                f"[0:v]zoompan={zp_args}:d={frames}:s={cfg.width}x{cfg.height}:fps={cfg.fps},"
                f"setsar=1,format=rgba[bg];"
            )

        sticker_inputs: List[str] = []
        stk_path = str(getattr(scene, "sticker_path", "") or "")
        if (
            stk_path
            and os.path.isfile(stk_path)
            and not is_visual_card_path(scene.media_path)
            and str(getattr(scene, "caption_mode", "") or "") != "snapshot"
            and bg_chain.endswith("[bg];")
        ):
            sticker_inputs, stk_filter = self._sticker_overlay_parts(
                stk_path, str(getattr(scene, "sticker_pos", "top_right") or "top_right"),
                clip_dur, cfg.fps, 3, "bg_pre", "bg", cfg.width, cfg.height,
            )
            bg_chain = bg_chain[: -len("[bg];")] + "[bg_pre];" + stk_filter + ";"

        filter_complex = (
            f"{bg_chain}"
            f"{overlay_chain}"
            f"{audio_filter}"
        )

        # Use -loop 1 for wide panning crop; zoompan generates all frames from a single still.
        in0_args = ["-loop", "1", "-t", f"{clip_dur:.3f}", "-i", canvas_path] if use_wide_pan_cam else ["-i", canvas_path]
        base_cmd = [
            *in0_args,
            *overlay_inputs,
            *audio_input,
            *sticker_inputs,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            audio_map,
            "-t",
            f"{clip_dur:.3f}",
            "-r",
            str(cfg.fps),
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            cfg.audio_bitrate,
        ]
        self._run_ffmpeg_with_fallback(base_cmd, cfg, out_path)
        return has_voice

    def _render_video_scene(
        self,
        scene: SceneItem,
        idx: int,
        total_scenes: int,
        storyboard: ShortsStoryboard,
        work_dir: str,
        out_path: str,
        is_subscribe_closing: bool = False,
    ) -> bool:
        cfg = storyboard.render
        info = probe_media(scene.media_path)
        vid_dur = float(info.get("duration") or 0.0)
        has_audio = bool(info.get("has_audio"))
        is_portrait = bool(info.get("is_portrait"))
        src_w = int(info.get("width") or 0)
        src_h = int(info.get("height") or 0)

        is_gif = bool(info.get("is_gif") or is_animated_media(scene.media_path))
        ext_low = os.path.splitext(scene.media_path)[1].lower()
        dur = scene.duration
        start_sec = 0.0 if is_gif else scene.start_sec
        is_reverse = bool(getattr(scene, "reverse", False))
        speed = max(0.20, min(2.20, float(getattr(scene, "speed_factor", 1.0) or 1.0)))
        has_speed_change = abs(speed - 1.0) > 0.03
        has_voice = bool(scene.voice_path and os.path.isfile(scene.voice_path))
        pad_tail_sec = 0.0
        src_span = dur * speed
        min_dur_floor = 0.55 if is_reverse else 1.0
        if vid_dur > 0 and not is_gif:
            if not has_voice:
                if has_speed_change or is_reverse:
                    max_start = max(0.0, vid_dur - src_span)
                    start_sec = max(0.0, min(start_sec, max_start))
                    avail_src = max(0.35, vid_dur - start_sec)
                    if src_span > avail_src and not is_reverse:
                        pad_tail_sec = (src_span - avail_src) / speed + 0.25
                elif storyboard.theme != "reel" and not scene.keep_original_audio and vid_dur < dur - 0.15:
                    # Short ambient motion clip in Shorts: keep full scene duration via seamless loop
                    start_sec = 0.0
                else:
                    dur = max(min_dur_floor, min(dur, vid_dur))
                    src_span = dur
                    max_start = max(0.0, vid_dur - dur)
                    start_sec = max(0.0, min(start_sec, max_start))
            else:
                start_sec = max(0.0, min(start_sec, max(0.0, vid_dur - 1.5)))
                avail_vid = max(0.5, vid_dur - start_sec)
                if src_span > avail_vid:
                    pad_tail_sec = (src_span - avail_vid) / speed + 0.25

        tight_pad_v = (
            str(getattr(cfg, "speech_speed", "normal") or "normal") == "fast"
            or float(getattr(cfg, "speech_rate", 0.0) or 0.0) >= 1.25
            or (0.0 < float(getattr(cfg, "target_duration_sec", 0.0) or 0.0) <= 45.0)
        )
        if has_voice:
            lead_pad, tail_pad = (
                compute_scene_voice_padding(idx, total_scenes, cfg.transition_sec, tight=True)
                if tight_pad_v
                else compute_scene_voice_padding(idx, total_scenes, cfg.transition_sec)
            )
            tail_pad = round(max(tail_pad, cfg.transition_sec + 0.16), 3)
            if (
                idx == total_scenes - 1
                and not storyboard.outro.enabled
                and storyboard.theme not in ("news", "reel")
            ):
                tail_pad = round(max(tail_pad, 0.85), 3)
            actual_voice_dur = probe_audio_duration(scene.voice_path)
            if actual_voice_dur > 0.2:
                dur = max(dur, round(actual_voice_dur + lead_pad + tail_pad, 3))
            src_span = dur * speed
            if vid_dur > 0 and not is_gif:
                avail_vid = max(0.5, vid_dur - start_sec)
                if src_span > avail_vid:
                    pad_tail_sec = (src_span - avail_vid) / speed + 0.25
        else:
            lead_pad, tail_pad = 0.0, 0.0

        _nfc_media_bn = unicodedata.normalize("NFC", os.path.basename(str(scene.media_path or "")))
        _is_combined_motion = "합본" in _nfc_media_bn
        _is_short_ambient_motion = (
            (not is_reverse)
            and (not has_speed_change)
            and (storyboard.theme != "reel")
            and (not scene.keep_original_audio)
            and (vid_dur > 0.1)
            and (vid_dur < dur - 0.15)
        )
        play_once_fit = _is_short_ambient_motion and (
            _is_combined_motion or ((not is_gif) and vid_dur >= 2.2)
        )
        if play_once_fit:
            should_loop_motion = False
            start_sec = 0.0
            speed = round(max(0.45, min(0.98, vid_dur / max(0.5, dur))), 4)
            has_speed_change = True
            src_span = vid_dur
            stretched_dur = vid_dur / speed
            pad_tail_sec = (dur - stretched_dur + 0.25) if (dur > stretched_dur + 0.04) else 0.0
            print(
                f"[Step 2] [ShortsMaker] 장면 {idx + 1} 모션 클립 단일재생 시간맞춤 "
                f"({vid_dur:.2f}s -> {dur:.2f}s, 속도 {speed:.2f}x · 반복 차단)"
            )
        else:
            should_loop_motion = (
                (not is_reverse)
                and (storyboard.theme != "reel")
                and (
                    (is_gif and not _is_combined_motion)
                    or (vid_dur > 0.1 and vid_dur < (dur * speed) - 0.15 and not scene.keep_original_audio)
                )
            )
            if should_loop_motion:
                pad_tail_sec = 0.0
                start_sec = 0.0

        overlay_paths, time_windows = self._render_scene_overlays(
            scene,
            idx,
            total_scenes,
            dur,
            storyboard,
            work_dir,
            voice_lead_sec=lead_pad,
            voice_tail_sec=tail_pad,
            is_subscribe_closing=is_subscribe_closing,
        )
        overlay_inputs, overlay_chain = self._build_overlay_input_and_filter(
            overlay_paths, time_windows, dur, cfg.fps, work_dir, idx
        )

        # Optional animated rising score popups (+1점 / +2점, up to 3 per scene) + synced chime SFX
        raw_popups = list(getattr(scene, "score_popups", None) or [])
        popups_list: List[dict] = []
        for item in raw_popups[:3]:
            if isinstance(item, dict) and str(item.get("text") or "").strip():
                popups_list.append(
                    {
                        "text": str(item.get("text") or "").strip(),
                        "x": max(0.10, min(0.90, float(item.get("x", 0.5) or 0.5))),
                        "y": max(0.18, min(0.72, float(item.get("y", 0.42) or 0.42))),
                        "delay": float(item.get("delay", 0.35) or 0.35),
                        "side": str(item.get("side") or "blue").strip().lower(),
                    }
                )
        if not popups_list:
            legacy_pop_txt = str(getattr(scene, "score_popup_text", "") or "").strip()
            if legacy_pop_txt:
                popups_list.append(
                    {
                        "text": legacy_pop_txt,
                        "x": max(0.10, min(0.90, float(getattr(scene, "score_popup_x", 0.5) or 0.5))),
                        "y": max(0.18, min(0.72, float(getattr(scene, "score_popup_y", 0.42) or 0.42))),
                        "delay": float(getattr(scene, "score_popup_delay", 0.35) or 0.35),
                        "side": str(getattr(scene, "score_popup_side", "blue") or "blue").strip().lower(),
                    }
                )

        popup_inputs: List[str] = []
        popup_filter = ""
        sfx_events: List[dict] = []
        if popups_list:
            overlay_chain = overlay_chain.replace(",format=yuv420p[vout]", ",format=rgba[v_pre]")
            popup_filter_parts: List[str] = []
            for p_i, pop in enumerate(popups_list):
                pop_img = render_score_popup_badge(
                    pop["text"],
                    side=pop["side"],
                    font_path=cfg.font_path,
                )
                pop_png = os.path.join(work_dir, f"scene_{idx:02d}_score_pop_{p_i}.png")
                pop_img.save(pop_png, format="PNG")
                bw, bh = pop_img.size
                pop_delay = max(0.05, min(max(0.10, dur - 0.55), float(pop["delay"])))
                pop_dur = min(1.50, max(0.75, dur - pop_delay))
                pop_end = min(dur, pop_delay + pop_dur)
                fade_out_d = min(0.42, pop_dur * 0.35)
                fade_out_st = max(pop_delay + 0.18, pop_end - fade_out_d)
                px = max(24, min(cfg.width - bw - 24, int(round(pop["x"] * cfg.width - bw * 0.5))))
                py0 = max(220, min(cfg.height - bh - 360, int(round(pop["y"] * cfg.height - bh * 0.5))))
                rise_px = 140
                pop_in_idx = 2 + p_i
                popup_inputs.extend(["-loop", "1", "-t", f"{dur:.3f}", "-i", pop_png])
                prev_tag = "v_pre" if p_i == 0 else f"v_p{p_i - 1}"
                is_last_pop = p_i == len(popups_list) - 1
                out_fmt = ",format=yuv420p[vout]" if is_last_pop else f",format=rgba[v_p{p_i}]"
                popup_filter_parts.append(
                    f";[{pop_in_idx}:v]fps={cfg.fps},format=rgba,"
                    f"fade=t=in:st={pop_delay:.3f}:d=0.06:alpha=1,"
                    f"fade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.3f}:alpha=1[spop{p_i}];"
                    f"[{prev_tag}][spop{p_i}]overlay=x={px}:"
                    f"y='{py0}-{rise_px}*min(1,max(0,(t-{pop_delay:.3f})/{pop_dur:.3f}))':"
                    f"enable='between(t,{pop_delay:.3f},{pop_end:.3f})':"
                    f"eof_action=repeat:shortest=1{out_fmt}"
                )
                sfx_events.append({"text": pop["text"], "delay": pop_delay, "side": pop["side"]})
            popup_filter = "".join(popup_filter_parts)

        if is_reverse:
            time_expr = f",reverse,setpts=(PTS-STARTPTS)/{speed:.4f}"
        elif has_speed_change:
            time_expr = f",setpts=(PTS-STARTPTS)/{speed:.4f}"
        else:
            time_expr = ""

        grade_key = str(getattr(cfg, "color_grade", "") or "").strip().lower()
        grade_expr = f",{_COLOR_GRADE_FILTERS[grade_key]}" if grade_key in _COLOR_GRADE_FILTERS else ""
        tpad_expr = f",tpad=stop_mode=clone:stop_duration={pad_tail_sec:.3f}" if (pad_tail_sec > 0.02 and not is_reverse) else ""

        v_zoom = max(1.0, min(4.50, float(getattr(scene, "video_zoom", 1.0) or 1.0)))
        v_fx = max(0.05, min(0.95, float(getattr(scene, "video_focus_x", 0.5) or 0.5)))
        v_fy = max(0.05, min(0.95, float(getattr(scene, "video_focus_y", 0.5) or 0.5)))
        impact_z0 = float(getattr(scene, "impact_zoom_start", 0.0) or 0.0)
        impact_at = float(getattr(scene, "impact_zoom_at_sec", 0.0) or 0.0)
        imp_px = float(getattr(scene, "impact_point_x", 0.0) or 0.0)
        imp_py = float(getattr(scene, "impact_point_y", 0.0) or 0.0)

        gif_pre = "format=rgba," if is_gif else ""
        if is_subscribe_closing and src_w >= 120 and src_h >= 120 and (src_w / float(max(1, src_h))) > 0.85:
            fg_w = int(round(cfg.width * 0.92)) & ~1
            fg_h = int(round(cfg.height * 0.56)) & ~1
            y_shift = int(round(cfg.height * 0.055))
            base_v = (
                f"[0:v]{gif_pre}split[bg_raw][fg_raw];"
                f"[bg_raw]scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                f"crop={cfg.width}:{cfg.height},boxblur=28:4[bg2];"
                f"[fg_raw]scale={fg_w}:{fg_h}:force_original_aspect_ratio=decrease:flags=lanczos[fg2];"
                f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2-{y_shift}{time_expr}{tpad_expr},"
                f"fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
            )
        elif is_portrait:
            use_impact_punch_p = (not is_reverse) and impact_z0 >= 1.0 and v_zoom >= impact_z0 + 0.10
            if use_impact_punch_p:
                eff_zp = max(1.0, min(2.20, v_zoom))
                fx_imp_p = imp_px if imp_px > 0.01 else v_fx
                fy_imp_p = imp_py if imp_py > 0.01 else v_fy
                peak_f_p = max(4, int(round((impact_at if impact_at > 0.10 else dur * 0.42) * cfg.fps)))
                u_p = f"min(1,on/{peak_f_p})"
                z_expr_p = f"{impact_z0:.3f}+{eff_zp - impact_z0:.4f}*{u_p}*{u_p}*(3-2*{u_p})"
                zp_x_p = f"max(0,min(iw-iw/zoom,iw*{fx_imp_p:.4f}-(iw/zoom/2)))"
                zp_y_p = f"max(0,min(ih-ih/zoom,ih*{fy_imp_p:.4f}-(ih/zoom/2)))"
                base_v = (
                    f"[0:v]{gif_pre}scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={cfg.width}:{cfg.height}{time_expr}{tpad_expr},fps={cfg.fps},"
                    f"zoompan=z='{z_expr_p}':x='{zp_x_p}':y='{zp_y_p}':d=1:s={cfg.width}x{cfg.height}:fps={cfg.fps},"
                    f"unsharp=5:5:0.45:3:3:0.0,setsar=1{grade_expr},format=rgba[bg]"
                )
            elif v_zoom > 1.02 and src_w >= 120 and src_h >= 120:
                cw = max(64, int(round(src_w / v_zoom)))
                ch = max(64, int(round(src_h / v_zoom)))
                cw -= cw % 2
                ch -= ch % 2
                cx = max(0, min(src_w - cw, int(round(v_fx * src_w - cw * 0.5))))
                cy = max(0, min(src_h - ch, int(round(v_fy * src_h - ch * 0.5))))
                zoom_crop_p = f"crop={cw}:{ch}:{cx}:{cy},"
                sharp_p = ",unsharp=5:5:0.42:3:3:0.0" if v_zoom >= 1.35 else ""
                scale_flags_p = ":flags=lanczos"
                base_v = (
                    f"[0:v]{gif_pre}{zoom_crop_p}scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase{scale_flags_p},"
                    f"crop={cfg.width}:{cfg.height}{sharp_p}{time_expr}{tpad_expr},fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                )
            else:
                base_v = (
                    f"[0:v]{gif_pre}scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                    f"crop={cfg.width}:{cfg.height}{time_expr}{tpad_expr},fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                )
        elif storyboard.theme == "reel":
            f_mode = str(getattr(scene, "framing_mode", "") or "").strip().lower()
            if f_mode in ("fullscreen_track", "group_pan") and src_w >= 120 and src_h >= 120:
                eff_zoom = max(1.0, min(2.20, v_zoom))
                target_ar = cfg.width / float(max(1, cfg.height))
                use_impact_punch = (not is_reverse) and f_mode == "fullscreen_track" and impact_z0 >= 1.0 and eff_zoom >= impact_z0 + 0.10
                if use_impact_punch:
                    base_h = max(64, int(src_h) - (int(src_h) % 2))
                    base_w = max(64, min(src_w, int(round(base_h * target_ar))))
                    base_w -= base_w % 2
                    base_h = max(64, min(src_h, int(round(base_w / target_ar))))
                    base_h -= base_h % 2
                    b_max_x = max(0, src_w - base_w)
                    b_max_y = max(0, src_h - base_h)
                    b_def_x = max(0.0, min(float(b_max_x), v_fx * src_w - base_w * 0.5))
                    b_def_y = max(0.0, min(float(b_max_y), v_fy * src_h - base_h * 0.5))
                    tp_raw = list(getattr(scene, "track_points", None) or [])
                    bx_pts: List[Tuple[float, float]] = []
                    by_pts: List[Tuple[float, float]] = []
                    for pt in tp_raw:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                            t_r = max(0.0, float(pt[0]))
                            bx_px = max(0.0, min(float(b_max_x), float(pt[1]) * src_w - base_w * 0.5))
                            by_px = max(0.0, min(float(b_max_y), float(pt[2]) * src_h - base_h * 0.5))
                            bx_pts.append((t_r, bx_px))
                            by_pts.append((t_r, by_px))
                    if len(bx_pts) >= 2:
                        bx_expr = _build_piecewise_linear_expr(bx_pts, b_def_x)
                        by_expr = _build_piecewise_linear_expr(by_pts, b_def_y)
                    else:
                        bx_expr = str(int(round(b_def_x)))
                        by_expr = str(int(round(b_def_y)))
                    t_src_imp = max(0.0, (impact_at if impact_at > 0.05 else dur * 0.42) * speed)
                    bx_at_imp = _eval_piecewise_linear(bx_pts, t_src_imp, b_def_x)
                    by_at_imp = _eval_piecewise_linear(by_pts, t_src_imp, b_def_y)
                    fx_imp = imp_px if imp_px > 0.01 else v_fx
                    fy_imp = imp_py if imp_py > 0.01 else v_fy
                    rx = max(0.14, min(0.86, (fx_imp * src_w - bx_at_imp) / float(max(1, base_w))))
                    ry = max(0.14, min(0.86, (fy_imp * src_h - by_at_imp) / float(max(1, base_h))))
                    peak_f = max(4, int(round((impact_at if impact_at > 0.10 else dur * 0.42) * cfg.fps)))
                    u_expr = f"min(1,on/{peak_f})"
                    z_expr = f"{impact_z0:.3f}+{eff_zoom - impact_z0:.4f}*{u_expr}*{u_expr}*(3-2*{u_expr})"
                    zp_x = f"max(0,min(iw-iw/zoom,iw*{rx:.4f}-(iw/zoom/2)))"
                    zp_y = f"max(0,min(ih-ih/zoom,ih*{ry:.4f}-(ih/zoom/2)))"
                    base_v = (
                        f"[0:v]{gif_pre}crop={base_w}:{base_h}:'{bx_expr}':'{by_expr}'{time_expr}{tpad_expr},"
                        f"fps={cfg.fps},zoompan=z='{z_expr}':x='{zp_x}':y='{zp_y}':d=1:s={cfg.width}x{cfg.height}:fps={cfg.fps},"
                        f"unsharp=5:5:0.45:3:3:0.0,setsar=1{grade_expr},format=rgba[bg]"
                    )
                else:
                    crop_h = max(64, int(round(src_h / eff_zoom)))
                    crop_h -= crop_h % 2
                    crop_w = max(64, min(src_w, int(round(crop_h * target_ar))))
                    crop_w -= crop_w % 2
                    crop_h = max(64, min(src_h, int(round(crop_w / target_ar))))
                    crop_h -= crop_h % 2
                    max_x = max(0, src_w - crop_w)
                    max_y = max(0, src_h - crop_h)
                    def_x = max(0.0, min(float(max_x), v_fx * src_w - crop_w * 0.5))
                    def_y = max(0.0, min(float(max_y), v_fy * src_h - crop_h * 0.5))
                    tp_raw = list(getattr(scene, "track_points", None) or [])
                    if f_mode == "fullscreen_track" and len(tp_raw) >= 2:
                        x_pts: List[Tuple[float, float]] = []
                        y_pts: List[Tuple[float, float]] = []
                        for pt in tp_raw:
                            if isinstance(pt, (list, tuple)) and len(pt) >= 3:
                                t_r = max(0.0, float(pt[0]))
                                cx_px = max(0.0, min(float(max_x), float(pt[1]) * src_w - crop_w * 0.5))
                                cy_px = max(0.0, min(float(max_y), float(pt[2]) * src_h - crop_h * 0.5))
                                x_pts.append((t_r, cx_px))
                                y_pts.append((t_r, cy_px))
                        x_expr = _build_piecewise_linear_expr(x_pts, def_x)
                        y_expr = _build_piecewise_linear_expr(y_pts, def_y)
                    elif f_mode == "group_pan":
                        pan_lo = float(max_x) * 0.175
                        pan_hi = float(max_x) * 0.825
                        pan_dur = max(0.5, float(src_span))
                        x_expr = _build_piecewise_linear_expr([(0.0, pan_lo), (pan_dur, pan_hi)], def_x)
                        y_expr = str(int(round(def_y)))
                    else:
                        x_expr = str(int(round(def_x)))
                        y_expr = str(int(round(def_y)))
                    # Place dynamic crop BEFORE time_expr so `t` tracks source timestamps accurately
                    base_v = (
                        f"[0:v]{gif_pre}crop={crop_w}:{crop_h}:'{x_expr}':'{y_expr}',"
                        f"scale={cfg.width}:{cfg.height}:flags=lanczos,"
                        f"unsharp=5:5:0.45:3:3:0.0{time_expr}{tpad_expr},"
                        f"fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                    )
            elif v_zoom > 1.02 and src_w >= 120 and src_h >= 120:
                crop_h = max(64, int(round(src_h / v_zoom)))
                crop_h -= crop_h % 2
                if v_zoom >= 2.20:
                    target_ar = 0.92
                    fg_max_h = int(cfg.height * 0.65)
                elif v_zoom >= 1.60:
                    target_ar = 1.02
                    fg_max_h = int(cfg.height * 0.62)
                else:
                    target_ar = 1.16
                    fg_max_h = int(cfg.height * 0.62)
                crop_w = max(64, min(src_w, int(round(crop_h * target_ar))))
                crop_w -= crop_w % 2
                crop_x = max(0, min(src_w - crop_w, int(round(v_fx * src_w - crop_w * 0.5))))
                crop_y = max(0, min(src_h - crop_h, int(round(v_fy * src_h - crop_h * 0.5))))
                sharp_expr = ",unsharp=5:5:0.42:3:3:0.0" if v_zoom >= 1.35 else ""
                base_v = (
                    f"[0:v]split[bg_raw][fg_raw];"
                    f"[bg_raw]scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                    f"crop={cfg.width}:{cfg.height},boxblur=24:4,eq=brightness=-0.18[bg2];"
                    f"[fg_raw]crop={crop_w}:{crop_h}:{crop_x}:{crop_y},"
                    f"scale={cfg.width}:{fg_max_h}:force_original_aspect_ratio=decrease:flags=lanczos{sharp_expr}[fg2];"
                    f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2-40{time_expr}{tpad_expr},fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                )
            else:
                base_v = (
                    f"[0:v]split[bg_raw][fg_raw];"
                    f"[bg_raw]scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                    f"crop={cfg.width}:{cfg.height},boxblur=24:4,eq=brightness=-0.16[bg2];"
                    f"[fg_raw]scale={int(cfg.width * 0.98)}:{int(cfg.height * 0.56)}:force_original_aspect_ratio=decrease[fg2];"
                    f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2{time_expr}{tpad_expr},fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                )
        elif bool(getattr(cfg, "full_bleed", False)) and storyboard.theme != "news":
            if src_w >= 120 and src_h >= 120:
                target_ar = cfg.width / float(max(1, cfg.height))
                crop_h = max(64, int(src_h) - (int(src_h) % 2))
                crop_w = max(64, min(src_w, int(round(crop_h * target_ar)))) & ~1
                crop_h = max(64, min(src_h, int(round(crop_w / target_ar)))) & ~1
                max_x = max(0, src_w - crop_w)
                max_y = max(0, src_h - crop_h)
                tp_raw = list(getattr(scene, "track_points", None) or [])
                if len(tp_raw) >= 2:
                    tp_auto = tp_raw
                    fx_auto = v_fx
                    fy_auto = v_fy
                else:
                    tp_auto, fx_auto, fy_auto = _auto_track_landscape_video(scene.media_path, start_sec, src_span)
                def_x = max(0.0, min(float(max_x), fx_auto * src_w - crop_w * 0.5))
                def_y = max(0.0, min(float(max_y), fy_auto * src_h - crop_h * 0.5))
                if len(tp_auto) >= 2:
                    x_pts: List[Tuple[float, float]] = []
                    for pt in tp_auto:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            t_r = max(0.0, float(pt[0]))
                            cx_px = max(0.0, min(float(max_x), float(pt[1]) * src_w - crop_w * 0.5))
                            x_pts.append((t_r, cx_px))
                    x_expr = _build_piecewise_linear_expr(x_pts, def_x) if len(x_pts) >= 2 else str(int(round(def_x)))
                else:
                    x_expr = str(int(round(def_x)))
                y_expr = str(int(round(def_y)))
                print(
                    f"[Step 2] [ShortsMaker] 장면 {idx + 1} 가로 영상 자동 피사체 추적 "
                    f"(포커스 x={fx_auto:.2f}, 키프레임 {len(tp_auto)}개)"
                )
                base_v = (
                    f"[0:v]{gif_pre}crop={crop_w}:{crop_h}:'{x_expr}':'{y_expr}',"
                    f"scale={cfg.width}:{cfg.height}:flags=lanczos,"
                    f"unsharp=5:5:0.40:3:3:0.0{time_expr}{tpad_expr},"
                    f"fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                )
            else:
                base_v = (
                    f"[0:v]{gif_pre}scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                    f"crop={cfg.width}:{cfg.height}{time_expr}{tpad_expr},fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
                )
        else:
            base_v = (
                f"[0:v]{gif_pre}split[bg_raw][fg_raw];"
                f"[bg_raw]scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                f"crop={cfg.width}:{cfg.height},boxblur=24:4,eq=brightness=-0.18[bg2];"
                f"[fg_raw]scale={int(cfg.width * 0.94)}:{int(cfg.height * 0.48)}:force_original_aspect_ratio=decrease[fg2];"
                f"[bg2][fg2]overlay=(W-w)/2:'max(H*0.21,H*0.42-h/2)'{time_expr}{tpad_expr},fps={cfg.fps},setsar=1{grade_expr},format=rgba[bg]"
            )

        use_orig_audio = has_audio and scene.keep_original_audio and (not is_reverse)
        delay_ms = max(0, int(round(lead_pad * 1000)))
        delay_expr = f"adelay={delay_ms}|{delay_ms}," if delay_ms > 0 else ""
        next_in_idx = 2 + len(popups_list)

        sfx_wav = ""
        has_score_sfx = False
        if sfx_events:
            try:
                cand_sfx = os.path.join(work_dir, f"scene_{idx:02d}_score_sfx.wav")
                build_scene_score_sfx_track(cand_sfx, dur, sfx_events)
                if os.path.isfile(cand_sfx) and os.path.getsize(cand_sfx) > 100:
                    sfx_wav = cand_sfx
                    has_score_sfx = True
            except Exception as sfx_err:
                print(f"[Step 2] [ShortsMaker] 장면 {idx + 1} 득점 신호음 생성 건너뜀: {sfx_err}")

        base_a_tag = "[base_a]" if has_score_sfx else "[aout]"
        audio_inputs: List[str] = []
        audio_filter = ""
        audio_map = "[aout]"

        if has_voice and use_orig_audio:
            fade_out_st = max(0.0, dur - 0.15)
            v_idx = next_in_idx
            next_in_idx += 1
            audio_inputs.extend(["-i", scene.voice_path])
            audio_filter = (
                f";[0:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.22,"
                f"afade=t=in:st=0:d=0.15,afade=t=out:st={fade_out_st:.3f}:d=0.15,"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[orig_a];"
                f"[{v_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.04,{delay_expr}"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[tts_a];"
                f"[orig_a][tts_a]amix=inputs=2:duration=first:normalize=0{base_a_tag}"
            )
        elif has_voice:
            v_idx = next_in_idx
            next_in_idx += 1
            audio_inputs.extend(["-i", scene.voice_path])
            audio_filter = (
                f";[{v_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.04,{delay_expr}"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}{base_a_tag}"
            )
        elif use_orig_audio:
            if storyboard.theme == "reel":
                if has_speed_change and speed < 0.95:
                    # Smoothly fade out original clip audio over 0.25s to silence on slow-mo so BGM swells cleanly
                    audio_filter = (
                        f";[0:a]aresample=48000,aformat=channel_layouts=stereo,"
                        f"highpass=f=80,volume=0.40,atrim=0:0.25,afade=t=out:st=0:d=0.25,"
                        f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}{base_a_tag}"
                    )
                else:
                    fade_in_d = 0.18
                    fade_out_d = 0.14
                    fade_out_st = max(0.0, dur - fade_out_d)
                    tempo_expr = f",atempo={min(2.0, speed):.4f}" if (has_speed_change and speed >= 1.02) else ""
                    audio_filter = (
                        f";[0:a]aresample=48000,aformat=channel_layouts=stereo{tempo_expr},"
                        f"highpass=f=80,dynaudnorm=f=150:g=11:m=6.0:s=8.0,"
                        f"afade=t=in:st=0:d={fade_in_d:.2f},afade=t=out:st={fade_out_st:.3f}:d={fade_out_d:.2f},"
                        f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}{base_a_tag}"
                    )
            else:
                fade_out_st = max(0.0, dur - 0.15)
                tempo_expr = f",atempo={max(0.5, min(2.0, speed)):.4f}" if has_speed_change else ""
                audio_filter = (
                    f";[0:a]aresample=48000,aformat=channel_layouts=stereo{tempo_expr},"
                    f"afade=t=in:st=0:d=0.15,afade=t=out:st={fade_out_st:.3f}:d=0.15,"
                    f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}{base_a_tag}"
                )
        else:
            if has_score_sfx:
                sfx_idx = next_in_idx
                next_in_idx += 1
                audio_inputs.extend(["-i", sfx_wav])
                audio_filter = (
                    f";[{sfx_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                    f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[aout]"
                )
                audio_map = "[aout]"
            else:
                null_idx = next_in_idx
                next_in_idx += 1
                audio_inputs.extend(["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
                audio_map = f"{null_idx}:a"

        if has_score_sfx and (has_voice or use_orig_audio):
            sfx_idx = next_in_idx
            next_in_idx += 1
            audio_inputs.extend(["-i", sfx_wav])
            audio_filter += (
                f";[{sfx_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[sfx_a];"
                f"[base_a][sfx_a]amix=inputs=2:duration=first:normalize=0,"
                f"alimiter=limit=0.95:level=false[aout]"
            )
            audio_map = "[aout]"

        sticker_inputs_v: List[str] = []
        stk_path_v = str(getattr(scene, "sticker_path", "") or "")
        if stk_path_v and os.path.isfile(stk_path_v) and storyboard.theme != "reel" and base_v.endswith("[bg]"):
            sticker_inputs_v, stk_filter_v = self._sticker_overlay_parts(
                stk_path_v, str(getattr(scene, "sticker_pos", "top_right") or "top_right"),
                dur, cfg.fps, next_in_idx, "bg_pre", "bg", cfg.width, cfg.height,
            )
            base_v = base_v[: -len("[bg]")] + "[bg_pre];" + stk_filter_v
            next_in_idx += 1

        filter_complex = (
            f"{base_v};"
            f"{overlay_chain}"
            f"{popup_filter}"
            f"{audio_filter}"
        )

        if is_reverse:
            input_read_dur = min(src_span, max(0.35, vid_dur - start_sec)) if vid_dur > 0 else src_span
        else:
            input_read_dur = (src_span + 0.35) if has_speed_change else dur
        eff_media_path = scene.media_path
        eff_start_sec = start_sec
        if storyboard.theme == "reel" and bool(getattr(cfg, "blur_referee_faces", False)):
            blurred_clip_path = os.path.join(work_dir, f"refblur_scene_{idx:02d}.mp4")
            try:
                blur_video_clip_referee_faces(
                    video_path=scene.media_path,
                    output_path=blurred_clip_path,
                    start_sec=start_sec,
                    duration=input_read_dur,
                )
                if os.path.isfile(blurred_clip_path) and os.path.getsize(blurred_clip_path) > 1024:
                    eff_media_path = blurred_clip_path
                    eff_start_sec = 0.0
                    print(
                        f"[Step 2] [ShortsMaker] 장면 {idx + 1} 심판 얼굴 소형 블러 적용 완료 (상태: 성공)"
                    )
            except Exception as blur_err:
                print(
                    f"[Step 2] [ShortsMaker] 장면 {idx + 1} 심판 얼굴 블러 폴백(원본 유지): {blur_err} (상태: 실패)"
                )

        if should_loop_motion and ext_low == ".gif":
            media_input_args = [
                "-ignore_loop",
                "0",
                "-t",
                f"{input_read_dur:.3f}",
                "-i",
                eff_media_path,
            ]
        elif should_loop_motion:
            media_input_args = [
                "-stream_loop",
                "-1",
                "-t",
                f"{input_read_dur:.3f}",
                "-i",
                eff_media_path,
            ]
        else:
            media_input_args = [
                "-ss",
                f"{eff_start_sec:.3f}",
                "-t",
                f"{input_read_dur:.3f}",
                "-i",
                eff_media_path,
            ]

        base_cmd = [
            *media_input_args,
            *overlay_inputs,
            *popup_inputs,
            *audio_inputs,
            *sticker_inputs_v,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            audio_map,
            "-t",
            f"{dur:.3f}",
            "-r",
            str(cfg.fps),
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            cfg.audio_bitrate,
        ]
        self._run_ffmpeg_with_fallback(base_cmd, cfg, out_path)
        return bool(use_orig_audio or has_voice or has_score_sfx)

    def _render_outro_scene(
        self,
        storyboard: ShortsStoryboard,
        dur: float,
        work_dir: str,
        out_path: str,
    ) -> None:
        cfg = storyboard.render
        outro_img = render_outro_card(
            storyboard.outro,
            width=cfg.width,
            height=cfg.height,
            font_path=cfg.font_path,
        )
        outro_png = os.path.join(work_dir, "outro_card.png")
        outro_img.save(outro_png, format="PNG")

        fade_out_st = max(0.0, dur - 0.4)
        filter_complex = (
            f"[0:v]fps={cfg.fps},fade=t=in:st=0:d=0.3,"
            f"fade=t=out:st={fade_out_st:.3f}:d=0.4,format=yuv420p[vout]"
        )
        base_cmd = [
            "-loop",
            "1",
            "-t",
            f"{dur:.3f}",
            "-i",
            outro_png,
            "-f",
            "lavfi",
            "-t",
            f"{dur:.3f}",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "1:a",
            "-t",
            f"{dur:.3f}",
            "-r",
            str(cfg.fps),
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            cfg.audio_bitrate,
        ]
        self._run_ffmpeg_with_fallback(base_cmd, cfg, out_path)

    def _probe_clip_duration(self, clip_path: str) -> float:
        info = probe_media(clip_path)
        return float(info.get("duration") or 0.0)

    def _probe_video_duration(self, clip_path: str) -> float:
        """Measure exact video stream duration so xfade and acrossfade stay locked without AAC priming drift."""
        try:
            ffprobe = find_ffprobe()
            proc = run_subprocess_safe(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=duration",
                    "-print_format",
                    "json",
                    clip_path,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                streams = (json.loads(proc.stdout or "{}") or {}).get("streams") or []
                if streams and streams[0].get("duration") is not None:
                    val = float(streams[0]["duration"])
                    if val > 0:
                        return val
        except Exception:
            pass
        return self._probe_clip_duration(clip_path)

    def _concat_clips_demuxer(
        self,
        clips: List[str],
        cfg: RenderConfig,
        work_dir: str,
        assembled_path: str,
    ) -> None:
        list_path = os.path.join(work_dir, "concat_list.txt")
        with open(list_path, "w", encoding="utf-8") as f:
            for clip in clips:
                escaped = os.path.abspath(clip).replace("\\", "/").replace("'", "'\\''")
                f.write(f"file '{escaped}'\n")
        cmd = [
            self.ffmpeg,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            list_path,
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            assembled_path,
        ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode == 0 and os.path.isfile(assembled_path) and os.path.getsize(assembled_path) > 1024:
            return
        # Fallback to re-encode concat when mixed phone clips have incompatible codec timebases
        re_inputs: List[str] = []
        concat_streams: List[str] = []
        for idx, clip in enumerate(clips):
            re_inputs.extend(["-i", clip])
            concat_streams.append(f"[{idx}:v][{idx}:a]")
        re_filter = f"{''.join(concat_streams)}concat=n={len(clips)}:v=1:a=1[vfinal][afinal]"
        re_base = [
            *re_inputs,
            "-filter_complex",
            re_filter,
            "-map",
            "[vfinal]",
            "-map",
            "[afinal]",
            "-r",
            str(cfg.fps),
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            cfg.audio_bitrate,
            "-movflags",
            "+faststart",
        ]
        self._run_ffmpeg_with_fallback(re_base, cfg, assembled_path)
        if not os.path.isfile(assembled_path):
            raise RuntimeError(f"FFmpeg concat demuxer failed: {proc.stderr[-500:]}")

    def _get_transition_for_index(self, theme: str, idx: int) -> str:
        pool = _THEME_TRANSITIONS.get(theme) or _THEME_TRANSITIONS["action"]
        return pool[idx % len(pool)]

    def _concat_clips_xfade(
        self,
        clips: List[str],
        clip_durs: List[float],
        cfg: RenderConfig,
        assembled_path: str,
        theme: str = "action",
    ) -> None:
        t_sec = cfg.transition_sec
        inputs: List[str] = []
        for clip in clips:
            inputs.extend(["-i", clip])

        v_filters: List[str] = []
        a_filters: List[str] = []
        for i, c_dur in enumerate(clip_durs):
            a_filters.append(
                f"[{i}:a]apad=whole_dur={max(0.1, c_dur):.4f},atrim=duration={max(0.1, c_dur):.4f},asetpts=PTS-STARTPTS[at{i}]"
            )
        running_dur = clip_durs[0]
        prev_v = "0:v"
        prev_a = "at0"

        for i in range(1, len(clips)):
            offset = max(0.1, running_dur - t_sec)
            out_v = f"xv{i}"
            out_a = f"xa{i}"
            trans_name = self._get_transition_for_index(theme, i - 1)
            v_filters.append(
                f"[{prev_v}][{i}:v]xfade=transition={trans_name}:duration={t_sec:.3f}:offset={offset:.3f}[{out_v}]"
            )
            a_filters.append(
                f"[{prev_a}][at{i}]acrossfade=d={t_sec:.3f}:c1=tri:c2=tri[{out_a}]"
            )
            prev_v = out_v
            prev_a = out_a
            running_dur = offset + clip_durs[i]

        filter_complex = ";".join(v_filters + a_filters) + f";[{prev_v}]format=yuv420p[vfinal]"
        base_cmd = [
            *inputs,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vfinal]",
            "-map",
            f"[{prev_a}]",
            "-r",
            str(cfg.fps),
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            cfg.audio_bitrate,
            "-movflags",
            "+faststart",
        ]
        self._run_ffmpeg_with_fallback(base_cmd, cfg, assembled_path)

    def _probe_bgm_loudness(self, bgm_path: str) -> Tuple[float, float]:
        """Measure BGM loudness (dB) and skip dead-silent/ultra-quiet intros on longer tracks."""
        song_dur = 0.0
        try:
            song_dur = float(probe_audio_duration(bgm_path) or 0.0)
        except Exception:
            song_dur = 0.0

        def _detect_mean_db(seek_sec: float) -> Optional[float]:
            cmd = [
                self.ffmpeg,
                "-hide_banner",
                "-ss",
                f"{max(0.0, float(seek_sec)):.1f}",
                "-t",
                "15",
                "-i",
                bgm_path,
                "-af",
                "volumedetect",
                "-f",
                "null",
                "-",
            ]
            try:
                proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=10)
                m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", str(proc.stderr or ""))
                if m:
                    return float(m.group(1))
            except Exception:
                pass
            return None

        best_seek = 0.0
        best_db = _detect_mean_db(0.0)
        if best_db is None:
            return 0.0, -17.0

        if best_db < -34.0 and song_dur >= 30.0:
            offsets = [15.0] if song_dur < 45.0 else [15.0, 30.0]
            base_db = best_db
            for off in offsets:
                cand_db = _detect_mean_db(off)
                if cand_db is not None and cand_db > best_db and cand_db >= base_db + 3.0:
                    best_db = cand_db
                    best_seek = off

        return best_seek, max(-42.0, min(-2.0, best_db))

    def _mix_bgm(
        self,
        assembled_path: str,
        bgm_path: str,
        bgm_volume: float,
        has_voice_audio: bool,
        cfg: RenderConfig,
        final_path: str,
        theme: str = "action",
        use_ducking: bool = False,
    ) -> None:
        if bgm_volume is not None and float(bgm_volume) <= 0.0:
            self._finalize_no_bgm(assembled_path, final_path)
            return
        total_dur = max(1.0, self._probe_clip_duration(assembled_path))
        seek_sec, raw_mean_db = self._probe_bgm_loudness(bgm_path)
        eff_bgm_vol = float(0.24 if bgm_volume is None else bgm_volume)
        vol_ratio = max(0.25, min(2.0, eff_bgm_vol / 0.24))
        vol_offset_db = 20.0 * math.log10(vol_ratio)
        if use_ducking and has_voice_audio:
            target_db = -17.5 + vol_offset_db
            eff_vol = max(0.12, min(1.35, 10.0 ** ((target_db - raw_mean_db) / 20.0)))
        elif has_voice_audio:
            base_target_db = -30.5 if theme == "news" else -25.5
            target_db = base_target_db + vol_offset_db
            eff_vol = max(0.06, min(1.25, 10.0 ** ((target_db - raw_mean_db) / 20.0)))
        else:
            target_db = -16.5 + vol_offset_db
            eff_vol = max(0.15, min(1.35, 10.0 ** ((target_db - raw_mean_db) / 20.0)))

        fade_out_st = max(0.0, total_dur - 2.0)
        end_trim = seek_sec + total_dur
        print(
            f"[Step 2] [ShortsMaker] BGM 자동 음량 보정 적용 "
            f"(원본 {raw_mean_db:.1f}dB, 시작 +{seek_sec:.0f}s, 배율 {eff_vol:.2f}x"
            f"{', 오토덕킹 ON' if (use_ducking and has_voice_audio) else ''})"
        )

        plain_filter = (
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim=start={seek_sec:.3f}:end={end_trim:.3f},asetpts=PTS-STARTPTS,"
            f"volume={eff_vol:.3f},alimiter=limit=0.88:level=false,"
            f"afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out_st:.3f}:d=2.0[bgm];"
            f"[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
        duck_filter = (
            f"[0:a]asplit=2[orig_mix][orig_sc];"
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim=start={seek_sec:.3f}:end={end_trim:.3f},asetpts=PTS-STARTPTS,"
            f"volume={eff_vol:.3f},afade=t=in:st=0:d=0.4,afade=t=out:st={fade_out_st:.3f}:d=1.6[bgm_raw];"
            f"[bgm_raw][orig_sc]sidechaincompress=threshold=0.04:ratio=4.5:attack=25:release=320:makeup=1[bgm_duck];"
            f"[orig_mix][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            f"alimiter=limit=0.92:level=false[aout]"
        )

        filters_to_try = [duck_filter, plain_filter] if (use_ducking and has_voice_audio) else [plain_filter]
        last_err = ""
        for f_idx, filter_complex in enumerate(filters_to_try):
            cmd = [
                self.ffmpeg,
                "-y",
                "-i",
                assembled_path,
                "-stream_loop",
                "-1",
                "-i",
                bgm_path,
                "-filter_complex",
                filter_complex,
                "-map",
                "0:v",
                "-map",
                "[aout]",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-b:a",
                cfg.audio_bitrate,
                "-movflags",
                "+faststart",
                final_path,
            ]
            proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=180)
            if proc.returncode == 0 and os.path.isfile(final_path):
                return
            last_err = proc.stderr[-500:]
            if f_idx == 0 and len(filters_to_try) > 1:
                print(f"[Step 2] [ShortsMaker] sidechaincompress 폴백 -> 일반 믹싱 전환: {last_err[:120]}")
        raise RuntimeError(f"FFmpeg BGM mix failed: {last_err}")

    def _finalize_no_bgm(self, assembled_path: str, final_path: str) -> None:
        cmd = [
            self.ffmpeg,
            "-y",
            "-i",
            assembled_path,
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            final_path,
        ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not os.path.isfile(final_path):
            shutil.copy2(assembled_path, final_path)

    @staticmethod
    def _resolve_reel_thumbnail_extract_sec(scene: SceneItem, pre_impact: bool = False) -> float:
        """Pick the exact impact peak frame (default) or pre-impact frame inside a sparring reel scene."""
        st = max(0.0, float(getattr(scene, "start_sec", 0.0) or 0.0))
        dur = max(0.5, float(getattr(scene, "duration", 2.0) or 2.0))
        spd = max(0.20, float(getattr(scene, "speed_factor", 1.0) or 1.0))
        src_end = st + dur * spd
        th_s = float(getattr(scene, "thumbnail_sec", 0.0) or 0.0)
        if not pre_impact and th_s > 0.0 and (st - 0.50) <= th_s <= (src_end + 0.30):
            return round(max(0.0, th_s), 3)
        lead = 0.22 if pre_impact else 0.0
        imp = float(getattr(scene, "impact_sec", 0.0) or 0.0)
        if st <= imp <= src_end + 0.10:
            return round(max(st + 0.04, min(src_end, imp - lead)), 3)
        pop_txt = str(getattr(scene, "score_popup_text", "") or "").strip()
        pop_delay = float(getattr(scene, "score_popup_delay", 0.0) or 0.0)
        if pop_txt and pop_delay > 0.0:
            cand_p = st + pop_delay * spd
            if st <= cand_p <= src_end + 0.10:
                return round(max(st + 0.04, min(src_end, cand_p - lead)), 3)
        return round(st + dur * spd * (0.38 if pre_impact else 0.45), 3)

    def _select_thumbnail_scene(
        self,
        storyboard: ShortsStoryboard,
        norm_scenes: Sequence[SceneItem],
        sub_scene: Optional[SceneItem] = None,
    ) -> SceneItem:
        """Select thumbnail scene: climax +2pt impact for reels, scene 0 for news, 2:1:1 rotation for dojo shorts."""
        if storyboard.theme == "news":
            return norm_scenes[0]
        if storyboard.theme == "reel":
            best_sc: Optional[SceneItem] = None
            best_rank: Tuple[int, int, int, int] = (0, 0, 0, -1)
            for idx, sc in enumerate(norm_scenes):
                if sc.media_type != "video" or bool(getattr(sc, "reverse", False)):
                    continue
                cap = str(getattr(sc, "caption", "") or "")
                pop = str(getattr(sc, "score_popup_text", "") or "")
                is_slow = float(getattr(sc, "speed_factor", 1.0) or 1.0) < 0.85
                has_imp = 1 if float(getattr(sc, "impact_sec", 0.0) or 0.0) > 0.0 else 0
                is_2pt_txt = any(
                    k in cap or k in pop
                    for k in ("+2점", "2점", "들어찍기", "내려찍기", "상단", "뒤돌려차기", "넘기기")
                )
                if any(k in cap for k in ("들어찍기", "내려찍기", "뒤돌려차기")):
                    tech_prio = 4
                elif "상단" in cap:
                    tech_prio = 3
                elif "넘기기" in cap:
                    tech_prio = 2
                elif is_2pt_txt:
                    tech_prio = 1
                else:
                    tech_prio = 0
                if is_slow and is_2pt_txt:
                    tier = 4
                elif has_imp and is_2pt_txt:
                    tier = 3
                elif is_slow:
                    tier = 2
                elif has_imp:
                    tier = 1
                else:
                    tier = 0
                rk = (tier, tech_prio, has_imp, idx)
                if tier > 0 and rk > best_rank:
                    best_rank = rk
                    best_sc = sc
            return best_sc if best_sc is not None else norm_scenes[0]
        from modules.sns.topic_matcher import (
            is_anchor_clip_path,
            is_baby_lion_clip_path,
            next_thumbnail_role,
        )

        anchor_sc: Optional[SceneItem] = None
        baby_sc: Optional[SceneItem] = None
        photo_sc: Optional[SceneItem] = None
        fallback_sc: Optional[SceneItem] = None

        for sc in norm_scenes:
            mp = str(sc.media_path or "")
            if not mp or not os.path.isfile(mp):
                continue
            if is_anchor_clip_path(mp):
                if anchor_sc is None:
                    anchor_sc = sc
                continue
            if is_baby_lion_clip_path(mp):
                if baby_sc is None:
                    baby_sc = sc
                continue
            if photo_sc is None and sc.media_type == "image" and not is_visual_card_path(mp):
                photo_sc = sc
            elif fallback_sc is None:
                fallback_sc = sc

        if sub_scene is not None:
            sub_mp = str(sub_scene.media_path or "")
            if sub_mp and is_baby_lion_clip_path(sub_mp) and os.path.isfile(sub_mp):
                baby_sc = sub_scene

        if photo_sc is None:
            photo_sc = fallback_sc

        if anchor_sc is None and baby_sc is None:
            return norm_scenes[0]

        role_map: Dict[str, SceneItem] = {}
        if photo_sc is not None:
            role_map["photo"] = photo_sc
        if anchor_sc is not None:
            role_map["anchor"] = anchor_sc
        if baby_sc is not None:
            role_map["baby_lion"] = baby_sc
        if not role_map:
            return norm_scenes[0]

        chosen_role = next_thumbnail_role(list(role_map.keys()))
        return role_map.get(chosen_role, norm_scenes[0])

    def _export_thumbnail(self, storyboard: ShortsStoryboard, first_scene: SceneItem, work_dir: str, abs_out: str) -> None:
        """Best-effort export of a matching vertical cover thumbnail (<stem>_thumb.jpg)."""
        try:
            from modules.sns.topic_matcher import is_anchor_clip_path, is_baby_lion_clip_path

            is_anchor_thumb = is_anchor_clip_path(first_scene.media_path)
            is_baby_thumb = is_baby_lion_clip_path(first_scene.media_path)
            thumb_src = first_scene.media_path
            if first_scene.media_type == "video":
                frame_png = os.path.join(work_dir, "thumb_src_frame.png")
                extract_ss = (
                    first_scene.start_sec + min(1.0, max(0.35, float(first_scene.duration or 3.0) * 0.35))
                    if (is_anchor_thumb or is_baby_thumb)
                    else (
                        self._resolve_reel_thumbnail_extract_sec(first_scene, pre_impact=False)
                        if storyboard.theme == "reel"
                        else first_scene.start_sec
                    )
                )
                run_subprocess_safe(
                    [
                        self.ffmpeg,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{extract_ss:.3f}",
                        "-i",
                        first_scene.media_path,
                        "-frames:v",
                        "1",
                        frame_png,
                    ],
                    capture_output=True,
                    text=False,
                    timeout=10,
                )
                if not os.path.isfile(frame_png) and extract_ss > 0.0:
                    run_subprocess_safe(
                        [
                            self.ffmpeg,
                            "-y",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-ss",
                            "0.00",
                            "-i",
                            first_scene.media_path,
                            "-frames:v",
                            "1",
                            frame_png,
                        ],
                        capture_output=True,
                        text=False,
                        timeout=10,
                    )
                if os.path.isfile(frame_png):
                    thumb_src = frame_png

            if not thumb_src or not os.path.isfile(thumb_src):
                return
            if storyboard.theme != "reel" and first_scene.media_type == "image":
                thumb_src = prepare_safe_thumbnail_source(thumb_src)
            elif storyboard.theme == "reel" and bool(getattr(storyboard.render, "blur_referee_faces", False)):
                try:
                    ref_thumb_out = os.path.join(work_dir, "thumb_ref_blurred.jpg")
                    blur_image_referee_faces_tight(thumb_src, ref_thumb_out)
                    if os.path.isfile(ref_thumb_out) and os.path.getsize(ref_thumb_out) > 1024:
                        thumb_src = ref_thumb_out
                except Exception as ref_thumb_err:
                    print(f"[Step 2] [ShortsMaker] 릴스 썸네일 심판 블러 건너뜀: {ref_thumb_err}")

            # Apply zoom/fullscreen focus crop to video-frame Reel thumbnails when first_scene zooms onto athletes
            t_zoom = float(getattr(first_scene, "video_zoom", 1.0) or 1.0)
            t_fmode = str(getattr(first_scene, "framing_mode", "") or "").strip().lower()
            if storyboard.theme == "reel" and first_scene.media_type == "video" and (t_zoom > 1.02 or t_fmode == "fullscreen_track"):
                try:
                    from PIL import Image as _PilImage, ImageOps as _PilImageOps

                    with _PilImage.open(thumb_src) as _th_raw:
                        _th_im = _PilImageOps.exif_transpose(_th_raw).convert("RGB")
                    tw_src, th_src = _th_im.size
                    if tw_src >= 120 and th_src >= 120:
                        t_fx = max(0.05, min(0.95, float(getattr(first_scene, "video_focus_x", 0.5) or 0.5)))
                        t_fy = max(0.05, min(0.95, float(getattr(first_scene, "video_focus_y", 0.5) or 0.5)))
                        if storyboard.theme == "reel" and getattr(first_scene, "track_points", None):
                            t_rel_th = max(0.0, float(extract_ss) - float(getattr(first_scene, "start_sec", 0.0) or 0.0))
                            t_fx = max(0.05, min(0.95, _eval_piecewise_linear([(float(p[0]), float(p[1])) for p in first_scene.track_points], t_rel_th, t_fx)))
                            t_fy = max(0.05, min(0.95, _eval_piecewise_linear([(float(p[0]), float(p[2])) for p in first_scene.track_points], t_rel_th, t_fy)))
                        if t_fmode == "fullscreen_track":
                            eff_z = max(1.0, min(2.20, t_zoom))
                            t_ar = storyboard.render.width / float(max(1, storyboard.render.height))
                            ch = max(64, int(round(th_src / eff_z)))
                            cw = max(64, min(tw_src, int(round(ch * t_ar))))
                            ch = max(64, min(th_src, int(round(cw / t_ar))))
                        else:
                            ch = max(64, int(round(th_src / t_zoom)))
                            cw = max(64, min(tw_src, int(round(ch * 1.12))))
                        cx0 = max(0, min(tw_src - cw, int(round(t_fx * tw_src - cw * 0.5))))
                        cy0 = max(0, min(th_src - ch, int(round(t_fy * th_src - ch * 0.5))))
                        zoomed_th = os.path.join(work_dir, "thumb_zoomed.jpg")
                        _th_im.crop((cx0, cy0, cx0 + cw, cy0 + ch)).save(zoomed_th, format="JPEG", quality=93)
                        thumb_src = zoomed_th
                except Exception as zoom_th_err:
                    print(f"[Step 2] [ShortsMaker] 릴스 썸네일 줌 크롭 건너뜀: {zoom_th_err}")

            first_cap_for_thumb = (
                (storyboard.ordered_scenes()[0].caption or "")
                if (is_baby_thumb and storyboard.ordered_scenes())
                else (first_scene.caption or "")
            )
            t_texts = build_thumbnail_series_texts(storyboard, first_caption=first_cap_for_thumb)
            use_fb_thumb = bool(getattr(storyboard.render, "full_bleed", False)) and storyboard.theme != "news"
            thumb_x_bias = 0.5
            if is_baby_thumb:
                use_fb_thumb = False
                thumb_x_bias = 0.5
            elif is_anchor_thumb:
                thumb_x_bias = 0.5
            elif use_fb_thumb:
                try:
                    if first_scene.media_type == "video":
                        _, fx_th, _ = _auto_track_landscape_video(
                            first_scene.media_path,
                            first_scene.start_sec,
                            min(2.0, float(first_scene.duration or 2.0)),
                        )
                        thumb_x_bias = fx_th
                    elif first_scene.media_type == "image" and not is_visual_card_path(first_scene.media_path):
                        cam_th = _analyze_landscape_photo_camera_path(
                            thumb_src,
                            target_ar=storyboard.render.width / float(max(1, storyboard.render.height)),
                        )
                        thumb_x_bias = float(cam_th.get("focus_x") or 0.5)
                except Exception:
                    thumb_x_bias = 0.5

            thumb_kwargs: Dict[str, Any] = {
                "image_path": thumb_src,
                "title_text": t_texts["title_text"],
                "theme": storyboard.theme,
                "badge_text": t_texts["badge_text"],
                "width": storyboard.render.width,
                "height": storyboard.render.height,
                "font_path": storyboard.render.font_path,
                "subtitle_text": t_texts["subtitle_text"],
                "footer_text": t_texts["footer_text"],
                "series_name": storyboard.series_name,
                "episode_number": storyboard.episode_number,
                "total_episodes": storyboard.total_episodes,
                "show_top_ticker": bool(getattr(storyboard.render, "show_top_ticker", True)),
                "fill_fullscreen": use_fb_thumb,
                "x_bias": thumb_x_bias,
            }
            if is_baby_thumb:
                thumb_kwargs["preserve_square"] = True
            thumb_img = render_thumbnail_card(**thumb_kwargs)
            thumb_path = f"{os.path.splitext(abs_out)[0]}_thumb.jpg"
            thumb_img.save(thumb_path, format="JPEG", quality=92)
        except Exception as ex:
            print(f"[Step 3] [ShortsMaker] 썸네일 저장 건너뜀: {ex}")

    def _prepend_animated_cover_intro(
        self,
        assembled_path: str,
        thumb_path: str,
        cfg: RenderConfig,
        work_dir: str,
        hold_sec: float = 1.00,
        fade_sec: float = 1.80,
    ) -> bool:
        """Hold the pre-impact curiosity cover card briefly, then zoom-lift-fade it smoothly into Scene 0."""
        if not thumb_path or not os.path.isfile(thumb_path) or not assembled_path or not os.path.isfile(assembled_path):
            return False
        fps = max(24, int(cfg.fps or 30))
        W, H = int(cfg.width), int(cfg.height)
        actual_hold = max(0.15, float(hold_sec))
        pad_frames = max(1, int(round((actual_hold + max(0.0, float(fade_sec)) * 0.40) * fps)))
        pad_ms = int(round((pad_frames / float(fps)) * 1000.0))
        intro_total = round(actual_hold + max(0.10, float(fade_sec)), 3)
        has_audio = bool(probe_media(assembled_path).get("has_audio"))
        out_intro = os.path.join(work_dir, "assembled_cover_intro.mp4")

        p_expr = f"max(0,min(1,(t-{actual_hold:.3f})/{fade_sec:.3f}))"
        ease_expr = f"pow({p_expr},2)*(3-2*{p_expr})"
        v_zoom_fade = (
            f"[0:v]tpad=start={pad_frames}:start_mode=clone,setpts=PTS-STARTPTS[base_v];"
            f"[1:v]scale={W}:{H},setsar=1,format=rgba,"
            f"scale=w='trunc(iw*(1+0.18*{ease_expr})/2)*2':"
            f"h='trunc(ih*(1+0.18*{ease_expr})/2)*2':eval=frame,"
            f"crop={W}:{H}:'(iw-{W})/2':'(ih-{H})/2',"
            f"fade=t=out:st={actual_hold:.3f}:d={fade_sec:.3f}:alpha=1[cov_v];"
            f"[base_v][cov_v]overlay=x=0:y='-90*{ease_expr}':eof_action=pass:shortest=0,format=yuv420p[vout]"
        )
        v_plain_fade = (
            f"[0:v]tpad=start={pad_frames}:start_mode=clone,setpts=PTS-STARTPTS[base_v];"
            f"[1:v]scale={W}:{H},setsar=1,format=rgba,"
            f"fade=t=out:st={actual_hold:.3f}:d={fade_sec:.3f}:alpha=1[cov_v];"
            f"[base_v][cov_v]overlay=x=0:y=0:eof_action=pass:shortest=0,format=yuv420p[vout]"
        )
        a_expr = f";[0:a]adelay={pad_ms}|{pad_ms}[aout]" if has_audio else ""
        a_maps = ["-map", "[aout]", "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", cfg.audio_bitrate] if has_audio else ["-an"]

        for label, v_expr in (("zoom-fade", v_zoom_fade), ("fade", v_plain_fade)):
            try:
                cmd = [
                    "-i", assembled_path,
                    "-loop", "1", "-framerate", str(fps), "-t", f"{intro_total:.3f}", "-i", thumb_path,
                    "-filter_complex", v_expr + a_expr,
                    "-map", "[vout]",
                    *a_maps,
                ]
                self._run_ffmpeg_with_fallback(cmd, cfg, out_intro)
                if os.path.isfile(out_intro) and os.path.getsize(out_intro) > 1024:
                    shutil.move(out_intro, assembled_path)
                    print(f"[Step 2] [ShortsMaker] 오프닝 커버 애니메이션 합성 완료 ({label}, 유지 {actual_hold:.2f}s + 사라짐 {fade_sec:.2f}s)")
                    return True
            except Exception as cov_err:
                print(f"[Step 2] [ShortsMaker] 오프닝 커버({label}) 합성 건너뜀: {cov_err}")
                if os.path.isfile(out_intro):
                    try:
                        os.remove(out_intro)
                    except OSError:
                        pass
        return False

    def _prepend_seasonal_intro_clip(
        self,
        assembled_path: str,
        intro_path: str,
        cfg: RenderConfig,
        work_dir: str,
    ) -> float:
        """Prepend a seasonal greeting intro MP4 before Scene 0 with a smooth 0.30s fade transition.

        Returns the content-start shift in seconds (0.0 if skipped or failed).
        """
        if not intro_path or not os.path.isfile(intro_path) or not assembled_path or not os.path.isfile(assembled_path):
            return 0.0
        W, H = int(cfg.width), int(cfg.height)
        fps = max(24, int(cfg.fps or 30))
        intro_dur = float(self._probe_video_duration(intro_path) or 0.0)
        main_dur = float(self._probe_video_duration(assembled_path) or 0.0)
        if intro_dur < 0.5 or main_dur < 0.4:
            return 0.0
        fade_d = min(0.30, intro_dur * 0.25, main_dur * 0.25)
        offset = max(0.10, intro_dur - fade_d)
        intro_has_audio = bool(probe_media(intro_path).get("has_audio"))
        main_has_audio = bool(probe_media(assembled_path).get("has_audio"))
        out_path = os.path.join(work_dir, "assembled_seasonal_intro.mp4")

        v_norm = (
            f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},setsar=1,fps={fps},format=yuv420p[v0];"
            f"[1:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},setsar=1,fps={fps},format=yuv420p[v1];"
        )
        if intro_has_audio:
            a0_src = "[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS[a0];"
        else:
            a0_src = f"anullsrc=r=48000:cl=stereo,atrim=0:{intro_dur:.3f},asetpts=PTS-STARTPTS[a0];"
        if main_has_audio:
            a1_src = "[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS[a1];"
        else:
            a1_src = f"anullsrc=r=48000:cl=stereo,atrim=0:{main_dur:.3f},asetpts=PTS-STARTPTS[a1];"

        fc_xfade = (
            f"{v_norm}[v0][v1]xfade=transition=fade:duration={fade_d:.3f}:offset={offset:.3f},format=yuv420p[vout];"
            f"{a0_src}{a1_src}[a0][a1]acrossfade=d={min(0.25, fade_d):.3f}:c1=tri:c2=tri[aout]"
        )
        fc_concat = (
            f"{v_norm}{a0_src}{a1_src}[v0][a0][v1][a1]concat=n=2:v=1:a=1[vout][aout]"
        )

        for label, fc in (("xfade", fc_xfade), ("concat", fc_concat)):
            try:
                cmd = [
                    "-i", intro_path,
                    "-i", assembled_path,
                    "-filter_complex", fc,
                    "-map", "[vout]",
                    "-map", "[aout]",
                    "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", cfg.audio_bitrate,
                    "-movflags", "+faststart",
                ]
                self._run_ffmpeg_with_fallback(cmd, cfg, out_path)
                if os.path.isfile(out_path) and os.path.getsize(out_path) > 1024:
                    try:
                        os.replace(out_path, assembled_path)
                    except OSError:
                        shutil.copy2(out_path, assembled_path)
                        try:
                            os.remove(out_path)
                        except OSError:
                            pass
                    print(
                        f"[Step 2] [ShortsMaker] 시즌 인사 인트로 합성 완료 "
                        f"({os.path.basename(intro_path)}, {intro_dur:.2f}s, {label})"
                    )
                    return float(offset) if label == "xfade" else float(intro_dur)
            except Exception as ex:
                print(f"[Step 2] [ShortsMaker] 시즌 인사 인트로({label}) 합성 건너뜀: {ex}")
                if os.path.isfile(out_path):
                    try:
                        os.remove(out_path)
                    except OSError:
                        pass
        return 0.0

    def _pick_subscribe_cta_backdrop(
        self,
        ordered_scenes: List[SceneItem],
        work_dir: str,
    ) -> Tuple[str, str]:
        """Choose a clean non-card photo (or final video frame) as backdrop for the appended subscribe/like clip."""
        last_sc = ordered_scenes[-1]
        if last_sc.media_type == "image" and not is_visual_card_path(last_sc.media_path) and os.path.isfile(last_sc.media_path):
            return last_sc.media_path, ("zoom_in" if last_sc.motion == "zoom_out" else "zoom_out")
        for sc in reversed(ordered_scenes):
            if sc.media_type == "image" and not is_visual_card_path(sc.media_path) and os.path.isfile(sc.media_path):
                return sc.media_path, "zoom_out"
        if last_sc.media_type == "video" and os.path.isfile(last_sc.media_path):
            frame_png = os.path.join(work_dir, "sub_cta_bg.png")
            try:
                run_subprocess_safe(
                    [
                        self.ffmpeg,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-sseof",
                        "-0.25",
                        "-i",
                        last_sc.media_path,
                        "-frames:v",
                        "1",
                        frame_png,
                    ],
                    capture_output=True,
                    text=False,
                    timeout=10,
                )
                if os.path.isfile(frame_png) and os.path.getsize(frame_png) > 512:
                    return frame_png, "zoom_out"
            except Exception:
                pass
        return last_sc.media_path, "none"

    def render(
        self,
        storyboard: ShortsStoryboard,
        output_path: str,
        on_progress: ProgressCallback = None,
        target_date: Optional[datetime.date] = None,
    ) -> str:
        """Render the complete ShortsStoryboard into output_path and return the path."""
        ordered_scenes = storyboard.ordered_scenes()
        if not ordered_scenes:
            raise ValueError("Storyboard has no scenes to render.")
        if storyboard.theme not in ("news", "reel"):
            try:
                from modules.sns.topic_matcher import sync_storyboard_anchor_clip_for_voice

                sync_storyboard_anchor_clip_for_voice(storyboard, record_usage=False)
            except Exception:
                pass

        abs_out = os.path.abspath(output_path)
        out_dir = os.path.dirname(abs_out)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        print(f"[Step 1] [ShortsMaker] 9:16 숏츠 렌더링 시작 (장면 {len(ordered_scenes)}개, 테마 {storyboard.theme}) (상태: 시도)")

        work_dir = tempfile.mkdtemp(prefix="lion_shorts_")
        sub_scene: Optional[SceneItem] = None
        try:
            last_narr_raw = str(ordered_scenes[-1].narration or "")
            already_has_sub = ("구독" in last_narr_raw and "좋아요" in last_narr_raw)
            should_append_sub = (
                bool(getattr(storyboard.render, "append_subscribe_cta", False))
                and storyboard.theme not in ("news", "reel")
                and storyboard.voice_style != "none"
                and not already_has_sub
            )
            if should_append_sub:
                from modules.sns.shorts_pipeline import build_subscribe_cta_narration

                sub_vid = ""
                try:
                    from modules.sns.topic_matcher import pick_subscribe_closing_clip, record_used_media

                    sub_vid = pick_subscribe_closing_clip()
                    if sub_vid and os.path.isfile(sub_vid):
                        record_used_media([sub_vid])
                except Exception:
                    sub_vid = ""

                if sub_vid and os.path.isfile(sub_vid):
                    sub_scene = SceneItem(
                        media_path=sub_vid,
                        media_type="video",
                        start_sec=0.0,
                        duration=3.8,
                        caption="구독 · 좋아요",
                        narration=build_subscribe_cta_narration(storyboard),
                        motion="none",
                        keep_original_audio=False,
                        order=len(ordered_scenes),
                    )
                else:
                    bg_path, bg_motion = self._pick_subscribe_cta_backdrop(ordered_scenes, work_dir)
                    sub_scene = SceneItem(
                        media_path=bg_path,
                        media_type="image",
                        duration=3.8,
                        caption="구독 · 좋아요",
                        narration=build_subscribe_cta_narration(storyboard),
                        motion=bg_motion,
                        keep_original_audio=False,
                        order=len(ordered_scenes),
                    )

            has_any_voice_audio = False
            if storyboard.voice_style != "none":
                self._emit_progress(on_progress, 1, len(ordered_scenes) + 2, "AI 성우 음성 생성 중...")
                if sub_scene is not None:
                    has_any_voice_audio = synthesize_storyboard_voices(
                        storyboard, work_dir, extra_tail_scene=sub_scene
                    )
                else:
                    has_any_voice_audio = synthesize_storyboard_voices(storyboard, work_dir)

            # Normalize durations ONLY across the main content scenes so the appended CTA never steals content time
            norm_scenes, outro_dur = self._normalize_durations(ordered_scenes, storyboard)
            has_appended_sub = bool(
                sub_scene is not None and sub_scene.voice_path and os.path.isfile(sub_scene.voice_path)
            )
            render_scenes: List[SceneItem] = [*norm_scenes, sub_scene] if has_appended_sub else list(norm_scenes)
            total_steps = len(render_scenes) + (1 if storyboard.outro.enabled else 0) + 1
            clip_paths: List[str] = []

            for idx, scene in enumerate(render_scenes):
                step_num = idx + 1
                is_sub_closing = has_appended_sub and (idx == len(render_scenes) - 1)
                self._emit_progress(
                    on_progress,
                    step_num,
                    total_steps,
                    "구독·좋아요 마무리 생성 중..." if is_sub_closing else f"장면 {step_num}/{len(norm_scenes)} 렌더링 중...",
                )
                clip_out = os.path.join(work_dir, f"clip_{idx:02d}.mp4")
                if scene.media_type == "video":
                    used_audio = self._render_video_scene(
                        scene,
                        idx,
                        len(render_scenes),
                        storyboard,
                        work_dir,
                        clip_out,
                        is_subscribe_closing=is_sub_closing,
                    )
                    has_any_voice_audio = has_any_voice_audio or used_audio
                else:
                    used_tts = self._render_photo_scene(
                        scene,
                        idx,
                        len(render_scenes),
                        storyboard,
                        work_dir,
                        clip_out,
                        is_subscribe_closing=is_sub_closing,
                    )
                    has_any_voice_audio = has_any_voice_audio or used_tts
                clip_paths.append(clip_out)

            if storyboard.outro.enabled:
                outro_step = len(norm_scenes) + 1
                self._emit_progress(on_progress, outro_step, total_steps, "도장 아웃트로 생성 중...")
                outro_clip = os.path.join(work_dir, "clip_outro.mp4")
                self._render_outro_scene(storyboard, outro_dur, work_dir, outro_clip)
                clip_paths.append(outro_clip)

            self._emit_progress(on_progress, total_steps, total_steps, "최종 영상 합성 및 오디오 믹싱 중...")
            assembled_path = os.path.join(work_dir, "assembled.mp4")
            cfg = storyboard.render

            clip_durs: List[float] = []
            used_xfade = False
            if len(clip_paths) == 1:
                shutil.copy2(clip_paths[0], assembled_path)
            else:
                clip_durs = [self._probe_video_duration(p) for p in clip_paths]
                use_xfade = cfg.transition_sec > 0 and all(d > cfg.transition_sec * 2.2 for d in clip_durs)
                if use_xfade:
                    try:
                        self._concat_clips_xfade(
                            clip_paths, clip_durs, cfg, assembled_path, theme=storyboard.theme
                        )
                        used_xfade = True
                    except Exception as xfade_err:
                        print(f"[Step 2] [ShortsMaker] xfade 실패, concat 폴백 전환: {xfade_err}")
                        self._concat_clips_demuxer(clip_paths, cfg, work_dir, assembled_path)
                else:
                    self._concat_clips_demuxer(clip_paths, cfg, work_dir, assembled_path)

            if bool(getattr(cfg, "transition_sfx", False)) and storyboard.theme != "news":
                try:
                    cue_times: List[float] = []
                    if len(clip_durs) > 1:
                        running = clip_durs[0]
                        for d_val in clip_durs[1:]:
                            offset = max(0.1, running - (cfg.transition_sec if used_xfade else 0.0))
                            cue_times.append(offset)
                            running = offset + d_val
                    total_sfx_dur = max(1.0, self._probe_clip_duration(assembled_path))
                    sfx_path = os.path.join(work_dir, "transition_sfx.wav")
                    build_transition_sfx_track(sfx_path, total_sfx_dur, cue_times)
                    if os.path.isfile(sfx_path) and os.path.getsize(sfx_path) > 100:
                        sfx_out = os.path.join(work_dir, "assembled_sfx.mp4")
                        sfx_cmd = [
                            self.ffmpeg,
                            "-y",
                            "-i",
                            assembled_path,
                            "-i",
                            sfx_path,
                            "-filter_complex",
                            "[0:a][1:a]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:level=false[aout]",
                            "-map",
                            "0:v",
                            "-map",
                            "[aout]",
                            "-c:v",
                            "copy",
                            "-c:a",
                            "aac",
                            "-ar",
                            "48000",
                            "-ac",
                            "2",
                            "-b:a",
                            cfg.audio_bitrate,
                            "-movflags",
                            "+faststart",
                            sfx_out,
                        ]
                        proc_sfx = run_subprocess_safe(sfx_cmd, capture_output=True, text=True, timeout=120)
                        if proc_sfx.returncode == 0 and os.path.isfile(sfx_out) and os.path.getsize(sfx_out) > 1024:
                            shutil.move(sfx_out, assembled_path)
                            print(f"[Step 2] [ShortsMaker] 전환·후킹 효과음 믹싱 완료 (큐 {len(cue_times)}개)")
                except Exception as sfx_err:
                    print(f"[Step 2] [ShortsMaker] 전환 효과음 믹싱 건너뜀: {sfx_err}")

            if cfg.show_top_ticker:
                try:
                    dojo = (storyboard.outro.dojang_name or "라이온 체육관").strip()
                    headline = (storyboard.hook_text or storyboard.title.replace("#Shorts", "")).strip()
                    ticker_txt = (cfg.top_ticker_text or f"{dojo} · {headline}").strip()
                    strip_img, loop_w = render_top_ticker_strip(
                        ticker_txt,
                        width=cfg.width,
                        bar_height=TOP_TICKER_HEIGHT,
                        theme=storyboard.theme,
                        font_path=cfg.font_path,
                    )
                    strip_path = os.path.join(work_dir, "top_ticker_strip.png")
                    strip_img.save(strip_path, format="PNG")
                    ticker_out = os.path.join(work_dir, "assembled_ticker.mp4")
                    base_cmd = [
                        "-i",
                        assembled_path,
                        "-loop",
                        "1",
                        "-i",
                        strip_path,
                        "-filter_complex",
                        f"[0:v][1:v]overlay=x='-mod(t*155,{loop_w})':y={TOP_TICKER_Y}:shortest=1,format=yuv420p[vout]",
                        "-map",
                        "[vout]",
                        "-map",
                        "0:a?",
                        "-c:a",
                        "copy",
                    ]
                    self._run_ffmpeg_with_fallback(base_cmd, cfg, ticker_out)
                    if os.path.isfile(ticker_out) and os.path.getsize(ticker_out) > 1024:
                        shutil.move(ticker_out, assembled_path)
                except Exception as ticker_err:
                    print(f"[Step 2] [ShortsMaker] 상단 흐르는 띠 합성 건너뜀: {ticker_err}")

            thumb_scene = self._select_thumbnail_scene(
                storyboard,
                norm_scenes,
                sub_scene=(sub_scene if has_appended_sub else None),
            )
            self._export_thumbnail(storyboard, thumb_scene, work_dir, abs_out)
            thumb_path_out = f"{os.path.splitext(abs_out)[0]}_thumb.jpg"
            intro_baked = False
            if (
                storyboard.theme == "reel"
                and len(norm_scenes) >= 2
                and bool(str(storyboard.thumbnail_title or storyboard.hook_text or "").strip())
                and os.path.isfile(thumb_path_out)
            ):
                intro_baked = self._prepend_animated_cover_intro(
                    assembled_path=assembled_path,
                    thumb_path=thumb_path_out,
                    cfg=cfg,
                    work_dir=work_dir,
                    hold_sec=1.00,
                    fade_sec=1.80,
                )
            if intro_baked:
                storyboard.thumbnail_offset_ms = 100
            elif storyboard.theme == "reel" and thumb_scene.media_type == "video":
                try:
                    eff_durs = (
                        list(clip_durs)
                        if len(clip_durs) >= len(norm_scenes)
                        else [self._probe_video_duration(assembled_path)]
                        if len(norm_scenes) == 1
                        else [float(s.duration or 0.0) for s in norm_scenes]
                    )
                    thumb_idx = next((i for i, s in enumerate(norm_scenes) if s is thumb_scene), 0)
                    xf_overlap = float(cfg.transition_sec) if used_xfade else 0.0
                    starts_out: List[float] = []
                    run_t = 0.0
                    for i_d, d_v in enumerate(eff_durs):
                        starts_out.append(run_t)
                        run_t += max(0.0, float(d_v)) - (xf_overlap if i_d < len(eff_durs) - 1 else 0.0)
                    total_out_dur = max(0.3, float(self._probe_video_duration(assembled_path) or run_t))
                    src_imp_t = self._resolve_reel_thumbnail_extract_sec(thumb_scene, pre_impact=False)
                    spd_th = max(0.20, float(getattr(thumb_scene, "speed_factor", 1.0) or 1.0))
                    clip_d_th = max(0.2, float(eff_durs[thumb_idx]) if thumb_idx < len(eff_durs) else float(thumb_scene.duration or 1.0))
                    local_sec = max(0.0, min(clip_d_th - 0.15, (src_imp_t - float(thumb_scene.start_sec or 0.0)) / spd_th))
                    sc_start_out = starts_out[thumb_idx] if thumb_idx < len(starts_out) else 0.0
                    max_ms = max(0, int((total_out_dur - 0.3) * 1000))
                    storyboard.thumbnail_offset_ms = max(0, min(max_ms, int(round((sc_start_out + local_sec) * 1000))))
                except Exception as off_err:
                    print(f"[Step 2] [ShortsMaker] 릴스 썸네일 타임스탬프 계산 건너뜀: {off_err}")

            raw_bgm = str(storyboard.bgm_path or "").strip()
            if raw_bgm.lower() == "auto":
                try:
                    from modules.sns.bgm_generator import pick_rotated_bgm

                    raw_bgm = pick_rotated_bgm(mood=storyboard.mood)
                    storyboard.bgm_path = raw_bgm
                except Exception as bgm_res_err:
                    print(f"[Step 2] [ShortsMaker] 자동 BGM 선택 건너뜀: {bgm_res_err}")
                    raw_bgm = ""

            eff_bgm_vol = float(0.24 if storyboard.bgm_volume is None else storyboard.bgm_volume)
            if raw_bgm and os.path.isfile(raw_bgm) and eff_bgm_vol > 0.0:
                self._mix_bgm(
                    assembled_path=assembled_path,
                    bgm_path=raw_bgm,
                    bgm_volume=eff_bgm_vol,
                    has_voice_audio=has_any_voice_audio,
                    cfg=cfg,
                    final_path=abs_out,
                    theme=storyboard.theme,
                    use_ducking=bool(getattr(cfg, "bgm_ducking", False)),
                )
            else:
                self._finalize_no_bgm(assembled_path, abs_out)
            setattr(storyboard, "_last_render_seasonal_intro", False)
            if storyboard.theme != "reel":
                storyboard.thumbnail_offset_ms = 0
            if (
                bool(getattr(cfg, "use_seasonal_intro", False))
                and storyboard.theme not in ("news", "reel")
            ):
                eff_target_date = parse_iso_date(target_date)
                seasonal_intro_path = resolve_active_seasonal_intro_path(today=eff_target_date)
                if seasonal_intro_path:
                    intro_shift_sec = float(
                        self._prepend_seasonal_intro_clip(
                            assembled_path=abs_out,
                            intro_path=seasonal_intro_path,
                            cfg=cfg,
                            work_dir=work_dir,
                        )
                        or 0.0
                    )
                    if intro_shift_sec > 0.0:
                        setattr(storyboard, "_last_render_seasonal_intro", True)
                        out_dur_after = float(self._probe_video_duration(abs_out) or 0.0)
                        base_off_ms = int(getattr(storyboard, "thumbnail_offset_ms", 0) or 0)
                        if base_off_ms > 0:
                            new_off_ms = base_off_ms + int(round(intro_shift_sec * 1000.0))
                        else:
                            # 0.50s after xfade start (~0.20s after 0.30s fade finishes) so Scene 0 is crisp for IG cover
                            new_off_ms = int(round((intro_shift_sec + 0.50) * 1000.0))
                        if out_dur_after > 0.6:
                            max_off_ms = max(0, int(round((out_dur_after - 0.30) * 1000.0)))
                            new_off_ms = min(new_off_ms, max_off_ms)
                        storyboard.thumbnail_offset_ms = max(0, new_off_ms)
            if os.path.basename(os.path.dirname(abs_out)) == "sns_outputs":
                try:
                    from modules.sns.storage_cleanup import cleanup_sns_storage

                    out_stem = os.path.splitext(abs_out)[0]
                    cleanup_sns_storage(
                        aggressive=False,
                        keep_paths=[abs_out, f"{out_stem}_thumb.jpg", f"{out_stem}_plan.json"],
                    )
                except Exception:
                    pass
            print(f"[Step 3] [ShortsMaker] 9:16 숏츠 렌더링 완료 -> {abs_out} (상태: 성공)")
            return abs_out
        except Exception as ex:
            print(f"[Step 3] [ShortsMaker] 9:16 숏츠 렌더링 실패: {ex} (상태: 실패)")
            raise
        finally:
            abs_work = os.path.abspath(work_dir)
            for sc in storyboard.scenes:
                if sc.voice_path and os.path.abspath(sc.voice_path).startswith(abs_work):
                    sc.voice_path = ""
            shutil.rmtree(work_dir, ignore_errors=True)
