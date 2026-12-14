# -*- coding: utf-8 -*-
"""FFmpeg-based 9:16 Shorts/Reels rendering engine for photos, videos, and mixed media."""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Callable, List, Optional, Tuple

from modules.sns.card_renderer import (
    TOP_TICKER_HEIGHT,
    TOP_TICKER_Y,
    prepare_photo_canvas,
    render_caption_overlay,
    render_outro_card,
    render_thumbnail_card,
    render_top_ticker_strip,
)
from modules.sns.media_utils import find_ffmpeg, probe_media, run_subprocess_safe
from modules.sns.models import RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.tts_narrator import compute_scene_voice_padding, synthesize_storyboard_voices

ProgressCallback = Optional[Callable[[int, int, str], None]]

_THEME_TRANSITIONS = {
    "action": ("wipeleft", "slideright", "smoothleft", "fade"),
    "news": ("wipeleft", "fade", "smoothleft"),
    "kids": ("circleopen", "slideup", "smoothleft", "fade"),
    "series": ("smoothleft", "fade", "wipeleft"),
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

    def _normalize_durations(
        self,
        scenes: List[SceneItem],
        storyboard: ShortsStoryboard,
    ) -> Tuple[List[SceneItem], float]:
        """Scale scene durations if total length would exceed platform 60s Shorts/Reels limit."""
        cfg = storyboard.render
        outro_dur = storyboard.outro.duration if storyboard.outro.enabled else 0.0
        n_clips = len(scenes) + (1 if storyboard.outro.enabled else 0)
        overlap_total = max(0, n_clips - 1) * cfg.transition_sec
        raw_scene_sum = sum(s.duration for s in scenes)
        est_total = raw_scene_sum + outro_dur - overlap_total

        if est_total <= cfg.max_total_duration or raw_scene_sum <= 0:
            return [SceneItem.from_dict(s.to_dict()) for s in scenes], outro_dur

        available_for_scenes = max(len(scenes) * 1.5, cfg.max_total_duration - outro_dur + overlap_total)
        ratio = available_for_scenes / raw_scene_sum
        adjusted: List[SceneItem] = []
        for scene in scenes:
            copy_item = SceneItem.from_dict(scene.to_dict())
            copy_item.duration = round(max(1.5, scene.duration * ratio), 2)
            adjusted.append(copy_item)
        return adjusted, outro_dur

    def _zoompan_expr(self, motion: str, frames: int) -> str:
        denom = max(1, frames - 1)
        if motion == "zoom_out":
            return f"z='max(1.0,1.13-0.13*on/{denom})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        if motion == "zoom_punch":
            return f"z='min(1.17,1.0+0.17*on/{denom})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        if motion == "pan_left":
            return f"z='1.10':x='(iw-iw/zoom)*(1-on/{denom})':y='ih/2-(ih/zoom/2)'"
        if motion == "pan_right":
            return f"z='1.10':x='(iw-iw/zoom)*(on/{denom})':y='ih/2-(ih/zoom/2)'"
        if motion == "none":
            return "z='1.0':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        # Default: smooth zoom_in
        return f"z='min(1.13,1.0+0.13*on/{denom})':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"

    def _hook_for_scene(self, storyboard: ShortsStoryboard, idx: int) -> str:
        return storyboard.hook_text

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
    ) -> List[Tuple[float, float, str, bool]]:
        """Build time-synced subtitle segments across a scene duration."""
        if sync_narration_subtitles and not is_text_card and scene.narration.strip():
            chunks = ShortsMaker._split_narration_chunks(scene.narration, max_chars=26)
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
    ) -> Tuple[List[str], List[Tuple[float, float]]]:
        """Render one transparent PNG overlay per timed subtitle segment in the scene."""
        cfg = storyboard.render
        is_text_card = self._is_text_evidence_scene(scene)
        timeline = self._build_scene_caption_timeline(
            scene,
            storyboard.theme,
            is_text_card,
            dur,
            cfg.sync_narration_subtitles,
            voice_lead_sec=voice_lead_sec,
            voice_tail_sec=voice_tail_sec,
        )
        overlay_paths: List[str] = []
        time_windows: List[Tuple[float, float]] = []
        last_seg = len(timeline) - 1
        for seg_i, (t0, t1, cap_text, is_narr) in enumerate(timeline):
            overlay_img = render_caption_overlay(
                width=cfg.width,
                height=cfg.height,
                caption=cap_text,
                hook_text=self._hook_for_scene(storyboard, idx),
                scene_index=idx,
                total_scenes=total_scenes,
                font_path=cfg.font_path,
                theme=storyboard.theme,
                series_name=storyboard.series_name,
                episode_number=storyboard.episode_number,
                ending_cta=storyboard.ending_cta,
                source_note=storyboard.source_note,
                is_last_scene=(idx == total_scenes - 1 and seg_i == last_seg),
                is_text_card=is_text_card,
                total_episodes=storyboard.total_episodes,
                show_progress_bar=cfg.show_progress_bar,
                is_narration_sub=is_narr,
                bottom_tag=scene.caption or storyboard.series_name,
                show_top_ticker=cfg.show_top_ticker,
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

    def _render_photo_scene(
        self,
        scene: SceneItem,
        idx: int,
        total_scenes: int,
        storyboard: ShortsStoryboard,
        work_dir: str,
        out_path: str,
    ) -> bool:
        cfg = storyboard.render
        canvas_img = prepare_photo_canvas(
            scene.media_path,
            width=cfg.width,
            height=cfg.height,
            scale_factor=1.12,
        )
        canvas_path = os.path.join(work_dir, f"scene_{idx:02d}_canvas.png")
        canvas_img.save(canvas_path, format="PNG")

        dur = scene.duration
        has_voice = bool(scene.voice_path and os.path.isfile(scene.voice_path))
        if has_voice:
            lead_pad, tail_pad = compute_scene_voice_padding(idx, total_scenes, cfg.transition_sec)
            if lead_pad + tail_pad >= dur * 0.5:
                lead_pad = round(min(lead_pad, dur * 0.18), 3)
                tail_pad = round(min(tail_pad, dur * 0.18), 3)
        else:
            lead_pad, tail_pad = 0.0, 0.0

        overlay_paths, time_windows = self._render_scene_overlays(
            scene,
            idx,
            total_scenes,
            dur,
            storyboard,
            work_dir,
            voice_lead_sec=lead_pad,
            voice_tail_sec=tail_pad,
        )
        overlay_inputs, overlay_chain = self._build_overlay_input_and_filter(
            overlay_paths, time_windows, dur, cfg.fps, work_dir, idx
        )

        frames = max(1, int(round(dur * cfg.fps)))
        zp_args = self._zoompan_expr(scene.motion, frames)

        if has_voice:
            delay_ms = max(0, int(round(lead_pad * 1000)))
            delay_expr = f"adelay={delay_ms}|{delay_ms}," if delay_ms > 0 else ""
            audio_input = ["-i", scene.voice_path]
            audio_filter = (
                f";[2:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.04,{delay_expr}"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[aout]"
            )
            audio_map = "[aout]"
        else:
            audio_input = ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            audio_filter = ""
            audio_map = "2:a"

        filter_complex = (
            f"[0:v]zoompan={zp_args}:d={frames}:s={cfg.width}x{cfg.height}:fps={cfg.fps},"
            f"setsar=1,format=rgba[bg];"
            f"{overlay_chain}"
            f"{audio_filter}"
        )

        # Do NOT pass -loop 1 to input 0; zoompan generates all frames from the single still frame.
        base_cmd = [
            "-i",
            canvas_path,
            *overlay_inputs,
            *audio_input,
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
        return has_voice

    def _render_video_scene(
        self,
        scene: SceneItem,
        idx: int,
        total_scenes: int,
        storyboard: ShortsStoryboard,
        work_dir: str,
        out_path: str,
    ) -> bool:
        cfg = storyboard.render
        info = probe_media(scene.media_path)
        vid_dur = float(info.get("duration") or 0.0)
        has_audio = bool(info.get("has_audio"))
        is_portrait = bool(info.get("is_portrait"))

        dur = scene.duration
        start_sec = scene.start_sec
        has_voice = bool(scene.voice_path and os.path.isfile(scene.voice_path))
        pad_tail_sec = 0.0
        if vid_dur > 0:
            if not has_voice:
                dur = max(1.0, min(dur, vid_dur))
                max_start = max(0.0, vid_dur - dur)
                start_sec = max(0.0, min(start_sec, max_start))
            else:
                start_sec = max(0.0, min(start_sec, max(0.0, vid_dur - 1.5)))
                avail_vid = max(0.5, vid_dur - start_sec)
                if dur > avail_vid:
                    pad_tail_sec = (dur - avail_vid) + 0.25

        if has_voice:
            lead_pad, tail_pad = compute_scene_voice_padding(idx, total_scenes, cfg.transition_sec)
            if lead_pad + tail_pad >= dur * 0.5:
                lead_pad = round(min(lead_pad, dur * 0.18), 3)
                tail_pad = round(min(tail_pad, dur * 0.18), 3)
        else:
            lead_pad, tail_pad = 0.0, 0.0

        overlay_paths, time_windows = self._render_scene_overlays(
            scene,
            idx,
            total_scenes,
            dur,
            storyboard,
            work_dir,
            voice_lead_sec=lead_pad,
            voice_tail_sec=tail_pad,
        )
        overlay_inputs, overlay_chain = self._build_overlay_input_and_filter(
            overlay_paths, time_windows, dur, cfg.fps, work_dir, idx
        )

        tpad_expr = f",tpad=stop_mode=clone:stop_duration={pad_tail_sec:.3f}" if pad_tail_sec > 0.02 else ""
        if is_portrait:
            base_v = (
                f"[0:v]scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                f"crop={cfg.width}:{cfg.height}{tpad_expr},fps={cfg.fps},setsar=1,format=rgba[bg]"
            )
        else:
            base_v = (
                f"[0:v]split[bg_raw][fg_raw];"
                f"[bg_raw]scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase,"
                f"crop={cfg.width}:{cfg.height},boxblur=24:4,eq=brightness=-0.18[bg2];"
                f"[fg_raw]scale={int(cfg.width * 0.94)}:{int(cfg.height * 0.48)}:force_original_aspect_ratio=decrease[fg2];"
                f"[bg2][fg2]overlay=(W-w)/2:'max(H*0.21,H*0.42-h/2)'{tpad_expr},fps={cfg.fps},setsar=1,format=rgba[bg]"
            )

        use_orig_audio = has_audio and scene.keep_original_audio
        delay_ms = max(0, int(round(lead_pad * 1000)))
        delay_expr = f"adelay={delay_ms}|{delay_ms}," if delay_ms > 0 else ""

        if has_voice and use_orig_audio:
            fade_out_st = max(0.0, dur - 0.15)
            audio_inputs = ["-i", scene.voice_path]
            audio_filter = (
                f";[0:a]aresample=48000,aformat=channel_layouts=stereo,volume=0.22,"
                f"afade=t=in:st=0:d=0.15,afade=t=out:st={fade_out_st:.3f}:d=0.15,"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[orig_a];"
                f"[2:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.04,{delay_expr}"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[tts_a];"
                f"[orig_a][tts_a]amix=inputs=2:duration=first:normalize=0[aout]"
            )
            audio_map = "[aout]"
        elif has_voice:
            audio_inputs = ["-i", scene.voice_path]
            audio_filter = (
                f";[2:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.04,{delay_expr}"
                f"apad=whole_dur={dur:.3f},atrim=duration={dur:.3f}[aout]"
            )
            audio_map = "[aout]"
        elif use_orig_audio:
            fade_out_st = max(0.0, dur - 0.15)
            audio_filter = (
                f";[0:a]aresample=48000,aformat=channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.15,afade=t=out:st={fade_out_st:.3f}:d=0.15[aout]"
            )
            audio_inputs = []
            audio_map = "[aout]"
        else:
            audio_filter = ""
            audio_inputs = ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
            audio_map = "2:a"

        filter_complex = (
            f"{base_v};"
            f"{overlay_chain}"
            f"{audio_filter}"
        )

        base_cmd = [
            "-ss",
            f"{start_sec:.3f}",
            "-t",
            f"{dur:.3f}",
            "-i",
            scene.media_path,
            *overlay_inputs,
            *audio_inputs,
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
        return bool(use_orig_audio or has_voice)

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
        if proc.returncode != 0 or not os.path.isfile(assembled_path):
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
        running_dur = clip_durs[0]
        prev_v = "0:v"
        prev_a = "0:a"

        for i in range(1, len(clips)):
            offset = max(0.1, running_dur - t_sec)
            out_v = f"xv{i}"
            out_a = f"xa{i}"
            trans_name = self._get_transition_for_index(theme, i - 1)
            v_filters.append(
                f"[{prev_v}][{i}:v]xfade=transition={trans_name}:duration={t_sec:.3f}:offset={offset:.3f}[{out_v}]"
            )
            a_filters.append(
                f"[{prev_a}][{i}:a]acrossfade=d={t_sec:.3f}:c1=tri:c2=tri[{out_a}]"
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

    def _mix_bgm(
        self,
        assembled_path: str,
        bgm_path: str,
        bgm_volume: float,
        has_voice_audio: bool,
        cfg: RenderConfig,
        final_path: str,
        theme: str = "action",
    ) -> None:
        total_dur = max(1.0, self._probe_clip_duration(assembled_path))
        if has_voice_audio:
            eff_vol = min(bgm_volume, 0.09 if theme == "news" else 0.13)
        else:
            eff_vol = bgm_volume
        fade_out_st = max(0.0, total_dur - 2.0)

        filter_complex = (
            f"[1:a]aresample=48000,aformat=channel_layouts=stereo,"
            f"atrim=duration={total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={eff_vol:.3f},"
            f"afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out_st:.3f}:d=2.0[bgm];"
            f"[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        )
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
        if proc.returncode != 0 or not os.path.isfile(final_path):
            raise RuntimeError(f"FFmpeg BGM mix failed: {proc.stderr[-500:]}")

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

    def _export_thumbnail(self, storyboard: ShortsStoryboard, first_scene: SceneItem, work_dir: str, abs_out: str) -> None:
        """Best-effort export of a matching vertical cover thumbnail (<stem>_thumb.jpg)."""
        try:
            thumb_src = first_scene.media_path
            if first_scene.media_type == "video":
                frame_png = os.path.join(work_dir, "thumb_src_frame.png")
                run_subprocess_safe(
                    [
                        self.ffmpeg,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{first_scene.start_sec:.2f}",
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

            title_txt = storyboard.hook_text or storyboard.thumbnail_title or storyboard.title.replace("#Shorts", "").strip()
            badge = "합기도 뉴스" if storyboard.theme == "news" else ""
            sub_txt = (
                storyboard.thumbnail_title
                if (storyboard.thumbnail_title and storyboard.thumbnail_title != title_txt)
                else (storyboard.ending_cta or first_scene.caption or "")
            )
            footer_txt = (storyboard.outro.dojang_name or "라이온 체육관") if storyboard.theme != "news" else ""

            thumb_img = render_thumbnail_card(
                image_path=thumb_src,
                title_text=title_txt,
                theme=storyboard.theme,
                badge_text=badge,
                width=storyboard.render.width,
                height=storyboard.render.height,
                font_path=storyboard.render.font_path,
                subtitle_text=sub_txt,
                footer_text=footer_txt,
            )
            thumb_path = f"{os.path.splitext(abs_out)[0]}_thumb.jpg"
            thumb_img.save(thumb_path, format="JPEG", quality=92)
        except Exception as ex:
            print(f"[Step 3] [ShortsMaker] 썸네일 저장 건너뜀: {ex}")

    def render(
        self,
        storyboard: ShortsStoryboard,
        output_path: str,
        on_progress: ProgressCallback = None,
    ) -> str:
        """Render the complete ShortsStoryboard into output_path and return the path."""
        ordered_scenes = storyboard.ordered_scenes()
        if not ordered_scenes:
            raise ValueError("Storyboard has no scenes to render.")

        abs_out = os.path.abspath(output_path)
        out_dir = os.path.dirname(abs_out)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        print(f"[Step 1] [ShortsMaker] 9:16 숏츠 렌더링 시작 (장면 {len(ordered_scenes)}개, 테마 {storyboard.theme}) (상태: 시도)")

        work_dir = tempfile.mkdtemp(prefix="lion_shorts_")
        try:
            has_any_voice_audio = False
            if storyboard.voice_style != "none":
                self._emit_progress(on_progress, 1, len(ordered_scenes) + 2, "AI 성우 음성 생성 중...")
                has_any_voice_audio = synthesize_storyboard_voices(storyboard, work_dir)

            norm_scenes, outro_dur = self._normalize_durations(ordered_scenes, storyboard)
            total_steps = len(norm_scenes) + (1 if storyboard.outro.enabled else 0) + 1
            clip_paths: List[str] = []

            for idx, scene in enumerate(norm_scenes):
                step_num = idx + 1
                self._emit_progress(
                    on_progress,
                    step_num,
                    total_steps,
                    f"장면 {step_num}/{len(norm_scenes)} 렌더링 중...",
                )
                clip_out = os.path.join(work_dir, f"clip_{idx:02d}.mp4")
                if scene.media_type == "video":
                    used_audio = self._render_video_scene(
                        scene, idx, len(norm_scenes), storyboard, work_dir, clip_out
                    )
                    has_any_voice_audio = has_any_voice_audio or used_audio
                else:
                    used_tts = self._render_photo_scene(
                        scene, idx, len(norm_scenes), storyboard, work_dir, clip_out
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

            if len(clip_paths) == 1:
                shutil.copy2(clip_paths[0], assembled_path)
            else:
                clip_durs = [self._probe_clip_duration(p) for p in clip_paths]
                use_xfade = cfg.transition_sec > 0 and all(d > cfg.transition_sec * 2.2 for d in clip_durs)
                if use_xfade:
                    try:
                        self._concat_clips_xfade(
                            clip_paths, clip_durs, cfg, assembled_path, theme=storyboard.theme
                        )
                    except Exception as xfade_err:
                        print(f"[Step 2] [ShortsMaker] xfade 실패, concat 폴백 전환: {xfade_err}")
                        self._concat_clips_demuxer(clip_paths, cfg, work_dir, assembled_path)
                else:
                    self._concat_clips_demuxer(clip_paths, cfg, work_dir, assembled_path)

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

            if storyboard.bgm_path and os.path.isfile(storyboard.bgm_path):
                self._mix_bgm(
                    assembled_path=assembled_path,
                    bgm_path=storyboard.bgm_path,
                    bgm_volume=storyboard.bgm_volume,
                    has_voice_audio=has_any_voice_audio,
                    cfg=cfg,
                    final_path=abs_out,
                    theme=storyboard.theme,
                )
            else:
                self._finalize_no_bgm(assembled_path, abs_out)

            self._export_thumbnail(storyboard, norm_scenes[0], work_dir, abs_out)
            if os.path.basename(os.path.dirname(abs_out)) == "sns_outputs":
                try:
                    from modules.sns.storage_cleanup import cleanup_sns_storage

                    cleanup_sns_storage(aggressive=False)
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
