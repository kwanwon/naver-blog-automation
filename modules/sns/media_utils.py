# -*- coding: utf-8 -*-
"""Cross-platform media probing, highlight detection, font/BGM, and dojo defaults."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageOps

from modules.sns.models import OutroConfig
from utils.path_utils import get_app_data_dir, get_resource_path, get_user_settings_path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv"}
MOTION_EXTS = {".gif"}
BGM_EXTS = {".mp3", ".wav", ".m4a", ".aac"}

_RMS_LEVEL_RE = re.compile(r"RMS level dB:\s*([-+]?\d+(?:\.\d+)?|-inf)")
_FFMPEG_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_FFMPEG_DIM_RE = re.compile(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})\b")
_FFMPEG_ROT_RE = re.compile(r"rotate\s*:\s*(-?\d+)")


def run_subprocess_safe(
    cmd: List[str],
    *,
    timeout: Optional[float] = None,
    text: bool = True,
    **kwargs: Any,
) -> subprocess.CompletedProcess:
    """Run subprocess safely across macOS & Korean Windows (UTF-8 pipes + CREATE_NO_WINDOW)."""
    run_kw: Dict[str, Any] = dict(kwargs)
    if sys.platform == "win32":
        run_kw.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    if text:
        run_kw.setdefault("encoding", "utf-8")
        run_kw.setdefault("errors", "replace")
    return subprocess.run(cmd, timeout=timeout, text=text, **run_kw)


def _find_binary(name: str) -> str:
    """Locate FFmpeg/FFprobe across bundled bin/, PATH, imageio-ffmpeg, and OS install paths."""
    exe_name = f"{name}.exe" if sys.platform == "win32" else name
    candidates: List[str] = [
        get_resource_path(os.path.join("bin", exe_name)),
        get_resource_path(exe_name),
    ]
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.extend([
            os.path.join(exe_dir, "bin", exe_name),
            os.path.join(exe_dir, exe_name),
        ])
        if sys.platform == "darwin" and "Contents/MacOS" in exe_dir:
            res_dir = os.path.join(os.path.dirname(exe_dir), "Resources")
            candidates.extend([
                os.path.join(res_dir, "bin", exe_name),
                os.path.join(res_dir, exe_name),
            ])

    which_hit = shutil.which(name)
    if which_hit:
        candidates.append(which_hit)

    if sys.platform == "darwin":
        candidates.extend([
            f"/opt/homebrew/bin/{name}",
            f"/usr/local/bin/{name}",
        ])
    elif sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        pf86 = os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")
        candidates.extend([
            os.path.join("C:\\", "ffmpeg", "bin", exe_name),
            os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"), "ffmpeg", "bin", exe_name),
            os.path.join(pf86, "ffmpeg", "bin", exe_name),
        ])
        if local_app:
            candidates.append(os.path.join(local_app, "Microsoft", "WinGet", "Links", exe_name))

    for path in candidates:
        if path and os.path.isfile(path):
            return path

    if name == "ffmpeg":
        try:
            import imageio_ffmpeg

            bundled_ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            if bundled_ffmpeg and os.path.isfile(bundled_ffmpeg):
                return bundled_ffmpeg
        except Exception:
            pass

    raise FileNotFoundError(
        f"{name} binary was not found. Install FFmpeg or place {exe_name} inside bin/."
    )


def find_ffmpeg() -> str:
    """Return path to the FFmpeg executable."""
    return _find_binary("ffmpeg")


def find_ffprobe() -> str:
    """Return path to the FFprobe executable."""
    return _find_binary("ffprobe")


def is_animated_media(path: str) -> bool:
    """Return True if path is a GIF or a multi-frame animated WebP image."""
    if not path:
        return False
    ext = os.path.splitext(str(path))[1].lower()
    if ext in MOTION_EXTS:
        return True
    if ext == ".webp" and os.path.isfile(path):
        try:
            with Image.open(path) as img:
                return bool(getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) > 1)
        except Exception:
            return False
    return False


def detect_media_type(path: str) -> str:
    """Classify a file path as 'image' or 'video' by extension (GIF/animated WebP -> 'video')."""
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXTS or ext in MOTION_EXTS:
        return "video"
    if ext == ".webp" and is_animated_media(path):
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    raise ValueError(f"Unsupported media extension: {ext or '(none)'} ({path})")


def _parse_stream_rotation(stream: Dict[str, Any]) -> int:
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"]))
        except (TypeError, ValueError):
            pass
    for side_data in stream.get("side_data_list") or []:
        if "rotation" in side_data:
            try:
                return int(float(side_data["rotation"]))
            except (TypeError, ValueError):
                pass
    return 0


def _probe_video_via_ffmpeg(path: str) -> Dict[str, Any]:
    """Fallback video metadata probe using ffmpeg -i when ffprobe is absent (e.g., imageio-ffmpeg)."""
    ffmpeg = find_ffmpeg()
    proc = run_subprocess_safe(
        [ffmpeg, "-hide_banner", "-i", path],
        capture_output=True,
        text=True,
        timeout=15,
    )
    stderr = proc.stderr or ""
    dim_m = _FFMPEG_DIM_RE.search(stderr)
    if not dim_m:
        raise RuntimeError(f"No video stream found in {path}")
    w, h = int(dim_m.group(1)), int(dim_m.group(2))
    rot_m = _FFMPEG_ROT_RE.search(stderr)
    if rot_m:
        try:
            rotation = abs(int(rot_m.group(1))) % 360
            if rotation in (90, 270):
                w, h = h, w
        except ValueError:
            pass
    dur = 0.0
    dur_m = _FFMPEG_DUR_RE.search(stderr)
    if dur_m:
        dur = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3))
    has_audio = "Audio:" in stderr
    return {
        "media_type": "video",
        "width": w,
        "height": h,
        "duration": dur,
        "has_audio": has_audio,
        "is_portrait": h >= w,
    }


def probe_media(path: str) -> Dict[str, Any]:
    """Probe dimensions, orientation, duration, and audio presence for an image or video."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Media file not found: {path}")

    media_type = detect_media_type(path)
    if media_type == "image":
        with Image.open(path) as img:
            transposed = ImageOps.exif_transpose(img)
            w, h = transposed.size
        return {
            "media_type": "image",
            "width": int(w),
            "height": int(h),
            "duration": 0.0,
            "has_audio": False,
            "is_portrait": h >= w,
        }

    if is_animated_media(path):
        try:
            with Image.open(path) as img:
                w, h = img.size
                n_frames = max(1, int(getattr(img, "n_frames", 1) or 1))
                total_ms = 0
                for fi in range(n_frames):
                    try:
                        img.seek(fi)
                        d_ms = int(img.info.get("duration") or 100)
                        total_ms += max(20, d_ms)
                    except EOFError:
                        break
                    except Exception:
                        total_ms += 100
                dur_sec = max(0.5, round(total_ms / 1000.0, 3))
            return {
                "media_type": "video",
                "width": int(w),
                "height": int(h),
                "duration": dur_sec,
                "has_audio": False,
                "is_portrait": h >= w,
                "is_gif": True,
            }
        except Exception:
            pass

    try:
        ffprobe = find_ffprobe()
    except FileNotFoundError:
        return _probe_video_via_ffmpeg(path)

    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        path,
    ]
    proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}: {proc.stderr.strip()}")

    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams") or []
    fmt = info.get("format") or {}

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video_stream:
        raise RuntimeError(f"No video stream found in {path}")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    w = int(video_stream.get("width") or 0)
    h = int(video_stream.get("height") or 0)
    rotation = abs(_parse_stream_rotation(video_stream)) % 360
    if rotation in (90, 270):
        w, h = h, w

    duration = 0.0
    for raw_dur in (video_stream.get("duration"), fmt.get("duration")):
        if raw_dur is not None:
            try:
                val = float(raw_dur)
                if val > 0:
                    duration = val
                    break
            except (TypeError, ValueError):
                pass

    return {
        "media_type": "video",
        "width": w,
        "height": h,
        "duration": duration,
        "has_audio": has_audio,
        "is_portrait": h >= w,
    }


def detect_video_highlight_start(video_path: str, clip_duration: float = 3.5) -> float:
    """Estimate the best highlight start offset (seconds) for a video clip."""
    info = probe_media(video_path)
    total_dur = float(info.get("duration") or 0.0)
    if total_dur <= clip_duration + 0.5:
        return 0.0

    max_start = max(0.0, total_dur - clip_duration)
    fallback_start = min(max_start, max(0.0, round(total_dur * 0.2, 2)))
    if not info.get("has_audio"):
        return fallback_start

    try:
        ffmpeg = find_ffmpeg()
        # Sample up to 45s to keep audio energy scanning fast on 8GB RAM laptops
        scan_dur = min(total_dur, 45.0)
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-t",
            f"{scan_dur:.2f}",
            "-i",
            video_path,
            "-vn",
            "-af",
            "asetnsamples=n=44100:p=0,astats=metadata=1:reset=1",
            "-f",
            "null",
            "-",
        ]
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=8)
        rms_values: List[float] = []
        for match in _RMS_LEVEL_RE.finditer(proc.stderr or ""):
            raw = match.group(1)
            rms_values.append(-120.0 if raw == "-inf" else float(raw))

        if len(rms_values) >= 2:
            # Find the 1-second window with peak energy, biased slightly before the peak
            best_idx = max(range(len(rms_values)), key=lambda idx: rms_values[idx])
            if rms_values[best_idx] > -70.0:
                candidate = max(0.0, float(best_idx) - 0.5)
                return round(min(max_start, candidate), 2)
    except Exception:
        pass

    return fallback_start


def _encode_pil_thumbnail(img: Image.Image, max_dim: int) -> bytes:
    rgb = img.convert("RGB")
    rgb.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=70, optimize=True)
    return buf.getvalue()


def extract_preview_frames(
    media_paths: List[str],
    max_images: int = 6,
    max_dim: int = 512,
) -> List[bytes]:
    """Extract lightweight JPEG thumbnails from photos and video midpoints for low-cost AI vision."""
    valid_paths = [p for p in media_paths if p and os.path.isfile(p)]
    if not valid_paths or max_images <= 0:
        return []

    if len(valid_paths) > max_images:
        step = (len(valid_paths) - 1) / float(max_images - 1) if max_images > 1 else 0.0
        sampled = [valid_paths[round(i * step)] for i in range(max_images)]
    else:
        sampled = valid_paths

    frames: List[bytes] = []
    for path in sampled:
        try:
            mtype = detect_media_type(path)
            if mtype == "image":
                with Image.open(path) as img:
                    transposed = ImageOps.exif_transpose(img)
                    frames.append(_encode_pil_thumbnail(transposed, max_dim))
            else:
                info = probe_media(path)
                mid_sec = max(0.0, float(info.get("duration") or 0.0) * 0.45)
                ffmpeg = find_ffmpeg()
                cmd = [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{mid_sec:.2f}",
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
                proc = run_subprocess_safe(cmd, capture_output=True, text=False, timeout=10)
                if proc.returncode == 0 and proc.stdout:
                    with Image.open(io.BytesIO(proc.stdout)) as frame_img:
                        frames.append(_encode_pil_thumbnail(frame_img, max_dim))
        except Exception as ex:
            print(f"[Step 1] [MediaUtils] 썸네일 추출 건너뜀 ({os.path.basename(path)}): {ex}")
    return frames


def resolve_korean_font(bold: bool = True, preferred_path: str = "") -> Tuple[str, int]:
    """Resolve an available Korean font path and TTC face index for Pillow rendering."""
    if preferred_path and os.path.isfile(preferred_path):
        return preferred_path, 0

    bundled_dir = get_resource_path(os.path.join("assets", "sns", "fonts"))
    if os.path.isdir(bundled_dir):
        font_files = sorted(
            os.path.join(bundled_dir, fn)
            for fn in os.listdir(bundled_dir)
            if os.path.splitext(fn)[1].lower() in {".ttf", ".otf", ".ttc"} and not fn.startswith(".")
        )
        if font_files:
            if bold:
                bold_match = next((p for p in font_files if "bold" in os.path.basename(p).lower()), None)
                if bold_match:
                    return bold_match, 0
            return font_files[0], 0

    if sys.platform == "darwin":
        apple_sd = "/System/Library/Fonts/AppleSDGothicNeo.ttc"
        if os.path.isfile(apple_sd):
            # Verified indices: 6=Bold, 4=SemiBold, 0=Regular
            return apple_sd, (6 if bold else 4)
        apple_gothic = "/System/Library/Fonts/Supplemental/AppleGothic.ttf"
        if os.path.isfile(apple_gothic):
            return apple_gothic, 0
    elif sys.platform == "win32":
        win_fonts = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
        local_fonts = os.path.join(
            os.environ.get("LOCALAPPDATA", ""),
            "Microsoft",
            "Windows",
            "Fonts",
        ) if os.environ.get("LOCALAPPDATA") else ""
        font_names = (
            ["malgunbd.ttf", "malgun.ttf", "NanumGothicBold.ttf", "NanumGothic.ttf", "NotoSansKR-Bold.otf", "gulim.ttc", "batang.ttc"]
            if bold
            else ["malgun.ttf", "malgunbd.ttf", "NanumGothic.ttf", "NanumGothicBold.ttf", "NotoSansKR-Regular.otf", "gulim.ttc", "batang.ttc"]
        )
        for base_dir in (win_fonts, local_fonts):
            if not base_dir or not os.path.isdir(base_dir):
                continue
            for fname in font_names:
                cand = os.path.join(base_dir, fname)
                if os.path.isfile(cand):
                    return cand, 0
    else:
        linux_candidates = [
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
            "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
            "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        ]
        for cand in linux_candidates:
            if os.path.isfile(cand):
                return cand, 0

    raise FileNotFoundError("No Korean TrueType/OpenType font found on this system.")


def load_default_outro_config() -> OutroConfig:
    """Read dojo branding fields safely from user_settings.txt without mutating anything."""
    dojang_name = "한체대 라이온 합기도"
    subtitle = ""
    phone = ""

    for cand in (
        get_user_settings_path(),
        get_resource_path(os.path.join("config", "user_settings.txt")),
    ):
        if os.path.isfile(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    dojang_name = str(data.get("dojang_name") or dojang_name).strip()
                    subtitle = str(data.get("address") or subtitle).strip()
                    phone = str(data.get("phone") or phone).strip()
                    break
            except Exception:
                pass

    logo_path = ""
    for logo_cand in (
        os.path.join(get_app_data_dir(), "default_images", "logo.png"),
        get_resource_path(os.path.join("assets", "sns", "branding", "lion_logo_1_navy_gold.png")),
        get_resource_path(os.path.join("assets", "sns", "branding", "lion_logo_2_dynamic_orange.png")),
        get_resource_path(os.path.join("assets", "sns", "logo.png")),
    ):
        if os.path.isfile(logo_cand):
            logo_path = logo_cand
            break

    return OutroConfig(
        enabled=True,
        duration=2.8,
        dojang_name=dojang_name,
        subtitle=subtitle,
        phone=phone,
        cta_text="체험 수업 · 상담 문의",
        logo_path=logo_path,
    )


def list_available_bgm() -> List[str]:
    """Return sorted list of royalty-free BGM files from bundled and user data folders."""
    bgm_dirs = [
        get_resource_path(os.path.join("assets", "sns", "bgm")),
        os.path.join(get_app_data_dir(), "sns_bgm"),
    ]
    results: List[str] = []
    seen = set()
    for folder in bgm_dirs:
        if not os.path.isdir(folder):
            continue
        for fn in sorted(os.listdir(folder)):
            if fn.startswith("."):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext in BGM_EXTS:
                full_path = os.path.join(folder, fn)
                if full_path not in seen and os.path.isfile(full_path):
                    seen.add(full_path)
                    results.append(full_path)
    return results


def expand_media_inputs(paths: List[str]) -> List[str]:
    """Expand files/directories into sorted list of supported image, GIF, and video file paths."""
    collected: List[str] = []
    seen = set()
    supported = IMAGE_EXTS | VIDEO_EXTS | MOTION_EXTS
    for item in paths:
        if not item:
            continue
        abs_item = os.path.abspath(item)
        if os.path.isdir(abs_item):
            for fn in sorted(os.listdir(abs_item)):
                if fn.startswith("."):
                    continue
                full = os.path.join(abs_item, fn)
                if os.path.isfile(full) and os.path.splitext(fn)[1].lower() in supported and full not in seen:
                    seen.add(full)
                    collected.append(full)
        elif os.path.isfile(abs_item):
            if os.path.splitext(abs_item)[1].lower() in supported and abs_item not in seen:
                seen.add(abs_item)
                collected.append(abs_item)
    return collected


def _build_macos_applescript_types(allowed_extensions: Optional[Sequence[str]]) -> List[str]:
    """Build deduplicated AppleScript `of type` list combining extensions and standard macOS UTIs."""
    if not allowed_extensions:
        return []
    clean_exts: List[str] = []
    for raw in allowed_extensions:
        ext = str(raw or "").strip().lstrip(".").lower()
        if ext and ext not in clean_exts:
            clean_exts.append(ext)
    if not clean_exts:
        return []

    ext_set = set(clean_exts)
    video_ext_names = {e.lstrip(".").lower() for e in VIDEO_EXTS}
    image_ext_names = {e.lstrip(".").lower() for e in (IMAGE_EXTS | MOTION_EXTS)} | {"heic", "heif"}

    types: List[str] = []
    if ext_set & video_ext_names:
        for uti in ("public.movie", "public.mpeg-4", "com.apple.quicktime-movie"):
            if uti not in types:
                types.append(uti)
    if ext_set & image_ext_names:
        if "public.image" not in types:
            types.append("public.image")
    if "gif" in ext_set:
        if "com.compuserve.gif" not in types:
            types.append("com.compuserve.gif")
    if "json" in ext_set:
        if "public.json" not in types:
            types.append("public.json")
    for ext in clean_exts:
        if ext not in types:
            types.append(ext)
    return types


def pick_files_cross_platform(
    picker: Any,
    on_paths: Callable[[List[str]], None],
    *,
    prompt: str = "파일을 선택하세요",
    allowed_extensions: Optional[Sequence[str]] = None,
    allow_multiple: bool = True,
    callback_slot: Optional[Dict[str, Any]] = None,
    on_error: Optional[Callable[[str], None]] = None,
) -> None:
    """Open a native file picker on macOS via osascript, or delegate to Flet FilePicker on Windows/Linux."""
    clean_exts = [
        str(ext or "").strip().lstrip(".").lower()
        for ext in (allowed_extensions or ())
        if str(ext or "").strip().lstrip(".")
    ]
    if sys.platform == "darwin":
        safe_prompt = str(prompt or "파일을 선택하세요").replace("\\", "\\\\").replace('"', '\\"')
        as_types = _build_macos_applescript_types(clean_exts)
        type_clause = (
            " of type {" + ", ".join(f'"{t}"' for t in as_types) + "}"
            if as_types
            else ""
        )
        if allow_multiple:
            script = (
                f'set pickedItems to choose file with prompt "{safe_prompt}"'
                f"{type_clause} with multiple selections allowed\n"
                "set outLines to {}\n"
                "repeat with f in pickedItems\n"
                "    set end of outLines to POSIX path of f\n"
                "end repeat\n"
                "set AppleScript's text item delimiters to linefeed\n"
                "return outLines as text"
            )
        else:
            script = (
                f'return POSIX path of (choose file with prompt "{safe_prompt}"{type_clause})'
            )

        def _mac_pick() -> None:
            try:
                res = subprocess.run(
                    ["osascript", "-e", script],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if res.returncode == 0 and (res.stdout or "").strip():
                    paths = [
                        ln.strip()
                        for ln in res.stdout.splitlines()
                        if ln.strip() and os.path.isfile(ln.strip())
                    ]
                    if paths:
                        on_paths(paths if allow_multiple else paths[:1])
                elif res.returncode != 0:
                    err_txt = (res.stderr or "").strip()
                    if "-128" not in err_txt:
                        msg = f"macOS 파일 선택 창 오류: {err_txt or f'exit {res.returncode}'}"
                        print(f"[Step 2] [MediaUtils] {msg}")
                        if callable(on_error):
                            on_error(msg)
            except Exception as ex:
                msg = f"macOS 파일 선택 창 오류: {ex}"
                print(f"[Step 2] [MediaUtils] {msg}")
                if callable(on_error):
                    on_error(msg)

        threading.Thread(target=_mac_pick, daemon=True).start()
        return

    import flet as ft

    def _win_cb(ev: Any) -> None:
        files = getattr(ev, "files", None) or []
        if not files:
            return
        paths = [
            f.path
            for f in files
            if getattr(f, "path", None) and os.path.isfile(f.path)
        ]
        if paths:
            on_paths(paths if allow_multiple else paths[:1])

    if callback_slot is not None:
        callback_slot["fn"] = _win_cb
    try:
        picker.pick_files(
            dialog_title=prompt,
            allow_multiple=allow_multiple,
            file_type=ft.FilePickerFileType.CUSTOM if clean_exts else ft.FilePickerFileType.ANY,
            allowed_extensions=clean_exts or None,
        )
    except Exception as ex:
        msg = f"파일 선택 창 오류: {ex}"
        print(f"[Step 2] [MediaUtils] {msg}")
        if callable(on_error):
            on_error(msg)


def pick_folder_cross_platform(
    picker: Any,
    on_folder: Callable[[str], None],
    *,
    prompt: str = "폴더를 선택하세요",
    callback_slot: Optional[Dict[str, Any]] = None,
    on_error: Optional[Callable[[str], None]] = None,
) -> None:
    """Open a native folder picker on macOS via osascript, or delegate to Flet FilePicker on Windows/Linux."""
    if sys.platform == "darwin":
        safe_prompt = str(prompt or "폴더를 선택하세요").replace("\\", "\\\\").replace('"', '\\"')
        script = f'POSIX path of (choose folder with prompt "{safe_prompt}")'

        def _mac_folder() -> None:
            try:
                res = subprocess.run(
                    ["osascript", "-e", script],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                raw_out = (res.stdout or "").strip()
                folder_p = raw_out if raw_out == "/" else raw_out.rstrip("/")
                if res.returncode == 0 and folder_p and os.path.isdir(folder_p):
                    on_folder(folder_p)
                elif res.returncode != 0:
                    err_txt = (res.stderr or "").strip()
                    if "-128" not in err_txt:
                        msg = f"macOS 폴더 선택 창 오류: {err_txt or f'exit {res.returncode}'}"
                        print(f"[Step 2] [MediaUtils] {msg}")
                        if callable(on_error):
                            on_error(msg)
            except Exception as ex:
                msg = f"macOS 폴더 선택 창 오류: {ex}"
                print(f"[Step 2] [MediaUtils] {msg}")
                if callable(on_error):
                    on_error(msg)

        threading.Thread(target=_mac_folder, daemon=True).start()
        return

    def _win_cb(ev: Any) -> None:
        folder_p = getattr(ev, "path", None) or ""
        if folder_p and os.path.isdir(folder_p):
            on_folder(folder_p)

    if callback_slot is not None:
        callback_slot["fn"] = _win_cb
    try:
        picker.get_directory_path(dialog_title=prompt)
    except Exception as ex:
        msg = f"폴더 선택 창 오류: {ex}"
        print(f"[Step 2] [MediaUtils] {msg}")
        if callable(on_error):
            on_error(msg)
