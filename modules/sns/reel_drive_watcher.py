# -*- coding: utf-8 -*-
"""Google Drive dedicated Field Reel folder auto-watcher (multi-part 1~2부, 20m YT+IG+FB series schedule, auto-delete on completion)."""

from __future__ import annotations

from datetime import datetime
import glob
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence

from modules.sns.blog_to_shorts import enqueue_shorts_draft, load_draft_queue, update_draft_preview_info
from modules.sns.media_utils import VIDEO_EXTS, probe_media
from modules.sns.models import RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.publish_scheduler import schedule_drafts_in_order
from modules.sns.reel_editor import plan_field_reel_series
from modules.sns.shorts_pipeline import render_storyboard
from modules.sns.storage_cleanup import _is_path_inside_dir, build_readable_output_filename
from modules.sns.two_track_automator import (
    load_sns_automation_settings,
    update_sns_automation_settings,
)
from utils.path_utils import get_app_data_dir, get_config_dir

_WATCHER_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()
_DEFAULT_FOLDER_NAME = "릴스자동업로드"
_TEMP_FILE_SUFFIXES = (".tmp", ".part", ".crdownload", ".gdownload", ".download")
_NOISY_STEM_RE = re.compile(
    r"^(?:img|vid|mov|pxl|kakaotalk|video|clip|reel|screen|recording|20\d{6})[\s_\-\d]*$",
    re.IGNORECASE,
)


def _norm_nfc_path(path: str) -> str:
    if not path:
        return ""
    return os.path.normcase(unicodedata.normalize("NFC", os.path.abspath(str(path))))


def _get_state_path(state_path: Optional[str] = None) -> str:
    if state_path:
        return os.path.abspath(state_path)
    return os.path.join(get_config_dir(), "sns_reel_drive_state.json")


def _load_watcher_state(state_path: Optional[str] = None) -> Dict[str, Any]:
    path = _get_state_path(state_path)
    with _STATE_LOCK:
        if not os.path.isfile(path):
            return {"seen_stability": {}, "processed_signatures": {}}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {"seen_stability": {}, "processed_signatures": {}}
            data.setdefault("seen_stability", {})
            data.setdefault("processed_signatures", {})
            return data
        except Exception:
            return {"seen_stability": {}, "processed_signatures": {}}


def _save_watcher_state(state: Dict[str, Any], state_path: Optional[str] = None) -> None:
    path = _get_state_path(state_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with _STATE_LOCK:
        tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def discover_default_reel_drive_folder() -> str:
    """Discover default '<Google Drive Root>/릴스자동업로드' next to existing Blog/Band/Cafe Drive folders."""
    app_cfg_path = os.path.join(get_config_dir(), "app_settings.json")
    if os.path.isfile(app_cfg_path):
        try:
            with open(app_cfg_path, "r", encoding="utf-8") as f:
                app_cfg = json.load(f)
            if isinstance(app_cfg, dict):
                for key in ("blog_drive_folder", "drive_parent_folder", "cafe_drive_folder"):
                    raw = str(app_cfg.get(key) or "").strip()
                    if not raw:
                        continue
                    parent = os.path.dirname(raw.rstrip("/\\"))
                    if parent and os.path.isdir(parent):
                        return os.path.join(parent, _DEFAULT_FOLDER_NAME)
        except Exception:
            pass

    home = os.path.expanduser("~")
    candidates: List[str] = []
    if sys.platform == "darwin":
        for pat in (
            os.path.join(home, "내 드라이브*"),
            os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*", "내 드라이브"),
            os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*", "My Drive"),
            os.path.join(home, "Google Drive*"),
            os.path.join(home, "GoogleDrive*"),
        ):
            candidates.extend(glob.glob(pat))
        candidates.sort(key=lambda p: ("@" in p), reverse=True)
    elif sys.platform == "win32":
        user_prof = os.environ.get("USERPROFILE", home)
        candidates.extend([
            r"G:\내 드라이브",
            r"G:\My Drive",
            os.path.join(user_prof, "Google Drive", "내 드라이브"),
            os.path.join(user_prof, "Google Drive"),
            os.path.join(user_prof, "GoogleDrive"),
        ])

    for root in candidates:
        if root and os.path.isdir(root):
            return os.path.join(root, _DEFAULT_FOLDER_NAME)
    return ""


_VALID_REEL_PLATFORMS = ("youtube", "instagram", "facebook")


def _normalize_reel_platforms(raw_plats: Any) -> List[str]:
    if not isinstance(raw_plats, (list, tuple, set)):
        return list(_VALID_REEL_PLATFORMS)
    cleaned: List[str] = []
    for p in raw_plats:
        v = str(p or "").strip().lower()
        if v in _VALID_REEL_PLATFORMS and v not in cleaned:
            cleaned.append(v)
    return cleaned or list(_VALID_REEL_PLATFORMS)


def get_reel_drive_settings(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """Return persisted Google Drive dedicated Reel watcher settings with smart defaults."""
    data = load_sns_automation_settings(settings_path=settings_path)
    folder = str(data.get("reel_drive_folder") or "").strip()
    if not folder:
        folder = discover_default_reel_drive_folder()
    parent_exists = bool(folder and os.path.isdir(os.path.dirname(folder.rstrip("/\\"))))
    default_enabled = bool(folder and (os.path.isdir(folder) or parent_exists))
    raw_pols = data.get("track_publish_policies") if isinstance(data.get("track_publish_policies"), dict) else {}
    reel_pol = raw_pols.get("reel") if isinstance(raw_pols.get("reel"), dict) else {}
    if "reel_drive_auto_schedule" in data:
        eff_auto_sched = bool(data.get("reel_drive_auto_schedule", False))
    else:
        eff_auto_sched = str(reel_pol.get("upload_mode") or "").strip().lower() == "auto_schedule"
    return {
        "folder": folder,
        "enabled": bool(data.get("reel_drive_watch_enabled", default_enabled)),
        "auto_delete": bool(data.get("reel_drive_auto_delete", False)),
        "auto_schedule": eff_auto_sched,
        "max_parts": max(1, min(3, int(data.get("reel_drive_max_parts", 1) or 1))),
        "stability_sec": max(0, min(300, int(data.get("reel_drive_stability_sec", 25) or 25))),
        "platforms": _normalize_reel_platforms(data.get("reel_drive_platforms")),
    }


def save_reel_drive_settings(
    *,
    folder: Optional[str] = None,
    enabled: Optional[bool] = None,
    auto_delete: Optional[bool] = None,
    auto_schedule: Optional[bool] = None,
    max_parts: Optional[int] = None,
    stability_sec: Optional[int] = None,
    platforms: Optional[Sequence[str]] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist Google Drive Reel watcher settings atomically into sns_automation_settings.json."""
    updates: Dict[str, Any] = {}
    if folder is not None:
        updates["reel_drive_folder"] = str(folder).strip()
    if enabled is not None:
        updates["reel_drive_watch_enabled"] = bool(enabled)
    if auto_delete is not None:
        updates["reel_drive_auto_delete"] = bool(auto_delete)
    if auto_schedule is not None:
        updates["reel_drive_auto_schedule"] = bool(auto_schedule)
        cur_data = load_sns_automation_settings(settings_path=settings_path)
        cur_pols = dict(cur_data.get("track_publish_policies") or {}) if isinstance(cur_data.get("track_publish_policies"), dict) else {}
        cur_reel = dict(cur_pols.get("reel") or {}) if isinstance(cur_pols.get("reel"), dict) else {}
        cur_reel["upload_mode"] = "auto_schedule" if bool(auto_schedule) else "review"
        cur_reel.setdefault("auto_open_editor", True)
        cur_pols["reel"] = cur_reel
        updates["track_publish_policies"] = cur_pols
    if max_parts is not None:
        updates["reel_drive_max_parts"] = max(1, min(3, int(max_parts)))
    if stability_sec is not None:
        updates["reel_drive_stability_sec"] = max(0, min(300, int(stability_sec)))
    if platforms is not None:
        updates["reel_drive_platforms"] = _normalize_reel_platforms(list(platforms))
    if updates:
        update_sns_automation_settings(updates, settings_path=settings_path)
    return get_reel_drive_settings(settings_path=settings_path)


def ensure_reel_drive_folder(
    folder_path: str = "",
    settings_path: Optional[str] = None,
) -> str:
    """Create the dedicated '릴스자동업로드' folder if its parent Drive root exists and return its path."""
    target = str(folder_path or "").strip() or get_reel_drive_settings(settings_path=settings_path).get("folder", "")
    if not target:
        return ""
    if os.path.isdir(target):
        return target
    parent = os.path.dirname(target.rstrip("/\\"))
    if parent and os.path.isdir(parent):
        os.makedirs(target, exist_ok=True)
        return target
    return ""


_WEIGHT_TYPO_FIXES: tuple[tuple[str, str], ...] = (
    ("밴텀금", "밴텀급"),
    ("페더금", "페더급"),
    ("플라이금", "플라이급"),
    ("라이트금", "라이트급"),
    ("웰터금", "웰터급"),
    ("미들금", "미들급"),
    ("헤비금", "헤비급"),
    ("핀금", "핀급"),
    ("미들헤비금", "미들헤비급"),
    ("하아라이트", "하이라이트"),
    ("하일라이트", "하이라이트"),
)

_NON_ATHLETE_SIDE_WORDS: tuple[str, ...] = (
    "청양", "충청", "청소년", "청주", "시청", "신청", "청소", "청년", "청룡",
    "홍보", "홍천", "홍성", "홍대", "홍길동",
)

_MATCH_FILENAME_KEYWORDS: tuple[str, ...] = (
    "대회", "결승", "준결승", "예선", "대련", "겨루기", "체전", "시합", "경기",
    "하이라이트", "밴텀급", "페더급", "플라이급", "라이트급", "웰터급", "미들급", "헤비급", "핀급",
    "대학일반부", "여자대학일반부", "남자대학일반부", "일반부", "고등부", "중등부", "초등부", "국무총리",
)

_DOJO_NON_MATCH_KEYWORDS: tuple[str, ...] = (
    "수련", "유치부", "놀이", "캠프", "시범", "격파", "심사", "승급", "승단",
    "낙법", "호신술", "발차기", "미트", "줄넘기", "피구", "행사", "합숙", "도장", "품새", "체력",
)

_NOT_PERSON_NAMES: set[str] = {
    "하이라이트", "결승", "결승전", "준결승", "예선", "대련", "겨루기", "시합", "경기",
    "영상", "실전", "선수", "코너", "부작", "시리즈", "합기도", "라이온", "대회",
    "남자", "여자", "일반부", "고등부", "중등부", "초등부", "유치부",
    "밴텀급", "페더급", "플라이급", "라이트급", "웰터급", "미들급", "헤비급", "핀급",
}

_TS_MULTI_DATE_TIME_RE = re.compile(
    r"(?<!\d)(?:19|20)?\d{2}[\s._\-/](?:0?[1-9]|1[0-2])[\s._\-/](?:0?[1-9]|[12]\d|3[01])"
    r"(?:[\s._\-T]+(?:[01]?\d|2[0-3])[\s._\-:][0-5]\d(?:[\s._\-:][0-5]\d)?)?(?!\d)"
)
_TS_COMPACT_8_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    r"(?:[\s._\-T]?(?:[01]\d|2[0-3])[0-5]\d[0-5]\d)?(?!\d)"
)
_TS_COMPACT_6_RE = re.compile(
    r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])"
    r"(?:[\s._\-T]+(?:[01]\d|2[0-3])[\s._\-:]?[0-5]\d(?:[\s._\-:]?[0-5]\d)?)?(?!\d)"
)
_TS_TIME_ONLY_RE = re.compile(
    r"(?<!\d)(?:[01]?\d|2[0-3])[\s._\-:][0-5]\d[\s._\-:][0-5]\d(?!\d)"
)
_TS_LEADING_PREFIX_RE = re.compile(r"^\s*\d{2}[\s_\-]+")
_TS_TRAILING_PAREN_COPY_RE = re.compile(r"\s*\(\s*\d{1,2}\s*\)\s*$")
_TS_GLUED_COPY_DIGIT_RE = re.compile(r"(하이라이트|영상|동영상|클립)\d{1,2}(?=$|\s)")
_TS_TRAILING_BARE_NUM_RE = re.compile(r"(?<=\s)\d{1,2}\s*$")
_VIDEO_ARTIFACT_TOKENS: set[str] = {
    "하이라이트영상", "하이라이트동영상", "하이라이트클립", "동영상", "클립", "비디오", "편집본", "완성본", "최종본", "최종",
}


def strip_filename_timestamps(text: str) -> str:
    """Remove camera/recorder date-time stamps and trailing copy numbers while preserving scores/editions."""
    s = unicodedata.normalize("NFC", str(text or "")).strip()
    if not s:
        return ""
    s = _TS_MULTI_DATE_TIME_RE.sub(" ", s)
    s = _TS_COMPACT_8_RE.sub(" ", s)
    s = _TS_COMPACT_6_RE.sub(" ", s)
    s = _TS_TIME_ONLY_RE.sub(" ", s)
    s = _TS_LEADING_PREFIX_RE.sub("", s)
    s = _TS_TRAILING_PAREN_COPY_RE.sub("", s)
    s = _TS_GLUED_COPY_DIGIT_RE.sub(r"\1", s)
    s = re.sub(r"\s+", " ", s).strip(" -_./·")
    s = _TS_TRAILING_BARE_NUM_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" -_./·")
    return s


def _infer_memo_from_filenames(paths: Sequence[str]) -> str:
    """Extract a clean Korean memo hint from meaningful filenames (ignoring generic camera names)."""
    hints: List[str] = []
    for p in paths:
        stem = unicodedata.normalize("NFC", os.path.splitext(os.path.basename(p))[0]).strip()
        if not stem or _NOISY_STEM_RE.match(stem):
            continue
        clean = re.sub(r"[_\-]+", " ", stem).strip()
        for bad, good in _WEIGHT_TYPO_FIXES:
            clean = clean.replace(bad, good)
        clean = strip_filename_timestamps(clean)
        if len(clean) >= 2 and clean not in hints:
            hints.append(clean)
    return " / ".join(hints[:2])[:80]


def parse_reel_filename_metadata(paths: Sequence[str]) -> Dict[str, Any]:
    """Parse smart custom Reel directives from Google Drive video filenames (NFC-safe, typo-tolerant)."""
    raw_hint = _infer_memo_from_filenames(paths)
    if not raw_hint:
        return {
            "has_custom_metadata": False,
            "needs_custom_setup": True,
            "focus_athlete": "",
            "athlete_name": "",
            "division": "",
            "title_hint": "",
            "memo": "",
            "preset": "auto",
            "explicit_max_parts": None,
            "raw_hint": "",
        }

    # Normalize separators while keeping parentheses intact for 청(이서율) / 홍(이예린)
    text = re.sub(r"[_\-]+", " ", raw_hint)
    text = strip_filename_timestamps(text)
    text = re.sub(r"(청|홍)\s*\(\s*(?:선수|코너|측)\s*\)", r"\1선수", text)
    text = re.sub(r"\s+", " ", text).strip()

    # 1) Explicit episode count directive (2부작 / 1~2부 / 시리즈 -> 2, 3부작 -> 3)
    explicit_max_parts: Optional[int] = None
    if re.search(r"(?:3부작|1[~,\-·]3부)", text):
        explicit_max_parts = 3
    elif re.search(r"(?:2부작|1[~,\-·]2부|1부\s*2부|시리즈)", text):
        explicit_max_parts = 2
    elif re.search(r"(?:1부작|단편)", text):
        explicit_max_parts = 1

    # 2) Extract focus side (청/홍) and athlete name without matching place names like 청양/홍보
    focus_athlete = ""
    athlete_name = ""

    # Pattern A: 청(이서율), 홍(이예린), or typo-tolerant 홍선수(이예린 (with optional closing paren)
    m_paren = re.search(
        r"(?:^|\s|\[)(청|홍)(?:선수|코너|측)?\s*\(\s*([가-힣]{2,4})\s*(?:선수)?\s*(?:\)|(?=\s|$))",
        text,
    )
    if m_paren:
        focus_athlete = "blue" if m_paren.group(1) == "청" else "red"
        cand_name = m_paren.group(2).strip()
        if cand_name not in _NOT_PERSON_NAMES:
            athlete_name = cand_name

    # Pattern B: standalone token 청 / 청선수 / 홍 / 홍선수 optionally followed by name
    tokens = [t for t in re.split(r"[\s\[\]]+", text) if t]
    if not focus_athlete:
        for idx, tok in enumerate(tokens):
            if any(bad in tok for bad in _NON_ATHLETE_SIDE_WORDS):
                continue
            side_hit = ""
            inline_name = ""
            if tok in ("청", "청선수", "청코너", "청측"):
                side_hit = "blue"
            elif tok in ("홍", "홍선수", "홍코너", "홍측"):
                side_hit = "red"
            else:
                m_inline = re.match(r"^(청|홍)([가-힣]{2,4}?)(?:선수)?$", tok)
                if m_inline and tok not in _NON_ATHLETE_SIDE_WORDS:
                    cand_in = m_inline.group(2)
                    if cand_in not in _NOT_PERSON_NAMES and len(cand_in) >= 2:
                        side_hit = "blue" if m_inline.group(1) == "청" else "red"
                        inline_name = cand_in
            if side_hit:
                focus_athlete = side_hit
                if inline_name:
                    athlete_name = inline_name
                elif idx + 1 < len(tokens):
                    nxt_clean = re.sub(r"선수$", "", tokens[idx + 1]).strip("()")
                    if re.fullmatch(r"[가-힣]{2,4}", nxt_clean) and nxt_clean not in _NOT_PERSON_NAMES:
                        athlete_name = nxt_clean
                break

    # Pattern C: standalone '<이름>선수' if athlete_name still empty
    if not athlete_name:
        m_player = re.search(r"([가-힣]{2,4})\s*선수", text)
        if m_player:
            cand_p = m_player.group(1).strip()
            if cand_p not in _NOT_PERSON_NAMES and cand_p not in ("청", "홍"):
                athlete_name = cand_p

    # 3) Classify whether this filename is a match/sparring drop or a non-match dojo activity
    is_match_file = any(kw in text for kw in _MATCH_FILENAME_KEYWORDS)
    is_dojo_activity = any(kw in text for kw in _DOJO_NON_MATCH_KEYWORDS)

    # Extract clean division/context prefix (strip episode tags, side/name tokens, and '하이라이트')
    div_tokens: List[str] = []
    for tok in tokens:
        if tok in ("청", "청선수", "청코너", "청측", "홍", "홍선수", "홍코너", "홍측", "하이라이트", "영상", "단편", "시리즈"):
            continue
        if tok in _VIDEO_ARTIFACT_TOKENS:
            continue
        if re.fullmatch(r"하이라이트(?:영상|동영상|클립|본)?\d*", tok):
            continue
        if re.fullmatch(r"(?:영상|동영상|클립)\d*", tok):
            continue
        if re.fullmatch(r"\d{1,6}", tok):
            continue
        if re.fullmatch(r"[1-3]부작|1[~,\-·][23]부|1부2부", tok):
            continue
        if re.fullmatch(r"(?:청|홍)(?:선수|코너|측)?\([가-힣]{2,4}(?:선수)?\)?", tok):
            continue
        if athlete_name and tok in (athlete_name, f"{athlete_name}선수", f"청{athlete_name}", f"홍{athlete_name}", f"청{athlete_name}선수", f"홍{athlete_name}선수"):
            continue
        div_tokens.append(tok)
    division = " ".join(div_tokens).strip()

    if is_match_file:
        if focus_athlete:
            side_ko = "청" if focus_athlete == "blue" else "홍"
            who_tag = f"{side_ko}({athlete_name})" if athlete_name else f"{side_ko}선수"
            has_hl = "하이라이트" in text
            already_has_hl = "하이라이트" in division or "하이라이트" in who_tag
            parts_title = [p for p in (division, who_tag, "하이라이트" if (has_hl and not already_has_hl) else "") if p]
            title_hint = " ".join(parts_title).strip()[:48]
            memo = f"{title_hint} (주인공: {side_ko}선수 {athlete_name})".strip()
            return {
                "has_custom_metadata": True,
                "needs_custom_setup": False,
                "focus_athlete": focus_athlete,
                "athlete_name": athlete_name,
                "division": division,
                "title_hint": title_hint,
                "memo": memo,
                "preset": "action_match",
                "explicit_max_parts": explicit_max_parts,
                "raw_hint": text,
            }
        # Tournament/match video WITHOUT 청/홍 focus -> ask user in editor so bot never picks opponent!
        return {
            "has_custom_metadata": False,
            "needs_custom_setup": True,
            "focus_athlete": "",
            "athlete_name": athlete_name,
            "division": division,
            "title_hint": text[:48],
            "memo": text,
            "preset": "action_match",
            "explicit_max_parts": explicit_max_parts,
            "raw_hint": text,
        }

    if is_dojo_activity:
        if any(k in text for k in ("유치부", "놀이", "캠프", "피구", "줄넘기", "행사", "합숙")):
            preset_val = "kids_play"
        elif any(k in text for k in ("시범", "격파")):
            preset_val = "action_match"
        else:
            preset_val = "growth_warm"
        clean_title = re.sub(r"\s*(?:[1-3]부작|1[~,\-·][23]부|1부2부|단편|시리즈)\s*", " ", text).strip()[:48]
        return {
            "has_custom_metadata": True,
            "needs_custom_setup": False,
            "focus_athlete": focus_athlete,
            "athlete_name": athlete_name,
            "division": division,
            "title_hint": clean_title,
            "memo": clean_title,
            "preset": preset_val,
            "explicit_max_parts": explicit_max_parts,
            "raw_hint": text,
        }

    # Unrecognized / vague filename -> open custom setup editor
    return {
        "has_custom_metadata": False,
        "needs_custom_setup": True,
        "focus_athlete": focus_athlete,
        "athlete_name": athlete_name,
        "division": division,
        "title_hint": text[:48],
        "memo": text,
        "preset": "auto",
        "explicit_max_parts": explicit_max_parts,
        "raw_hint": text,
    }


def _list_candidate_videos(folder: str) -> List[str]:
    """List top-level video files inside the dedicated Drive reel folder, skipping temp/hidden files."""
    if not folder or not os.path.isdir(folder):
        return []
    found: List[str] = []
    try:
        for name in sorted(os.listdir(folder)):
            if not name or name.startswith(".") or name.startswith("~$") or name.startswith("._"):
                continue
            low = name.lower()
            if any(low.endswith(suf) for suf in _TEMP_FILE_SUFFIXES):
                continue
            ext = os.path.splitext(low)[1]
            if ext not in VIDEO_EXTS:
                continue
            full = os.path.join(folder, name)
            if os.path.isfile(full):
                found.append(full)
    except OSError:
        return []
    return found


def maybe_process_reel_drive_folder(
    settings_path: Optional[str] = None,
    queue_path: Optional[str] = None,
    state_path: Optional[str] = None,
    stability_sec_override: Optional[int] = None,
    use_ai: bool = True,
    use_vision: bool = True,
    now: Optional[datetime] = None,
    start_daemon: bool = True,
    output_dir: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Poll the dedicated Google Drive reel folder; auto-split 1~2부 Reels and schedule 20m apart on YT+IG+FB."""
    if not _WATCHER_LOCK.acquire(blocking=False):
        return None
    try:
        cfg = get_reel_drive_settings(settings_path=settings_path)
        if not cfg.get("enabled", False):
            return None
        folder = str(cfg.get("folder") or "").strip()
        if not folder or not os.path.isdir(folder):
            return None

        stab_sec = (
            max(0, int(stability_sec_override))
            if stability_sec_override is not None
            else int(cfg.get("stability_sec", 25))
        )
        candidates = _list_candidate_videos(folder)
        if not candidates:
            return None

        state = _load_watcher_state(state_path=state_path)
        seen_stab: Dict[str, Dict[str, Any]] = dict(state.get("seen_stability") or {})
        processed: Dict[str, Any] = dict(state.get("processed_signatures") or {})
        now_ts = time.time()
        ready_paths: List[str] = []
        ready_sigs: Dict[str, str] = {}
        state_dirty = False

        for vpath in candidates:
            try:
                st = os.stat(vpath)
            except OSError:
                continue
            if st.st_size < 1024:
                continue
            nkey = _norm_nfc_path(vpath)
            sig = f"{nkey}|{st.st_size}|{st.st_mtime_ns}"
            if sig in processed:
                continue

            prev = seen_stab.get(nkey)
            if (
                isinstance(prev, dict)
                and int(prev.get("size") or 0) == st.st_size
                and int(prev.get("mtime_ns") or 0) == st.st_mtime_ns
            ):
                first_ts = float(prev.get("first_stable_ts") or now_ts)
            else:
                first_ts = now_ts
                seen_stab[nkey] = {
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "first_stable_ts": now_ts,
                }
                state_dirty = True

            if (now_ts - first_ts) < stab_sec:
                continue

            # Validate video stream integrity before ingesting
            try:
                vinfo = probe_media(vpath)
                if float(vinfo.get("duration") or 0.0) < 1.5 or int(vinfo.get("width") or 0) <= 0:
                    continue
            except Exception:
                continue

            ready_paths.append(vpath)
            ready_sigs[vpath] = sig

        if state_dirty and not ready_paths:
            state["seen_stability"] = seen_stab
            _save_watcher_state(state, state_path=state_path)
            return None

        if not ready_paths:
            return None

        # Copy ready Drive videos to a local staging directory so 2h-later Part 2/3 never fail if Drive hiccups
        stage_root = os.path.join(get_app_data_dir(), "sns_daily_pool")
        stage_dir = os.path.join(stage_root, f"drive_reel_{int(now_ts)}_{secrets.token_hex(3)}")
        os.makedirs(stage_dir, exist_ok=True)
        staged_videos: List[str] = []
        for idx, src in enumerate(ready_paths):
            ext = os.path.splitext(src)[1].lower()
            dest = os.path.join(stage_dir, f"{idx:02d}_{os.path.basename(src)}")
            shutil.copy2(src, dest)
            staged_videos.append(dest)

        parsed_meta = parse_reel_filename_metadata(ready_paths)
        drive_plats = _normalize_reel_platforms(cfg.get("platforms"))

        # Case A: Filename lacks custom metadata (e.g. generic camera name or match without 청/홍)
        # -> Hold as status="needs_setup" so user configures athlete/zoom/title in Reel Editor before building!
        if parsed_meta.get("needs_custom_setup"):
            first_vid = staged_videos[0]
            try:
                f_info = probe_media(first_vid)
                f_dur = max(2.0, min(10.0, float(f_info.get("duration") or 6.0)))
                f_is_portrait = bool(f_info.get("is_portrait"))
            except Exception:
                f_dur = 6.0
                f_is_portrait = False
            raw_title = str(parsed_meta.get("title_hint") or parsed_meta.get("raw_hint") or "").strip()
            setup_title = raw_title or f"새 현장 릴스 ({os.path.splitext(os.path.basename(ready_paths[0]))[0]})"
            is_sparring_setup = (
                parsed_meta.get("preset") == "action_match"
                or str(parsed_meta.get("focus_athlete") or "").strip().lower() in ("blue", "red")
            )
            setup_sb = ShortsStoryboard(
                mode="semi",
                theme="reel",
                voice_style="none",
                hook_text=raw_title[:20] if raw_title else "현장 릴스 커스텀 설정",
                title=setup_title[:48],
                description="",
                hashtags=["합기도", "라이온합기도", "현장릴스"],
                mood="epic" if parsed_meta.get("preset") == "action_match" else "energetic",
                bgm_path="" if is_sparring_setup else "auto",
                bgm_volume=0.0 if is_sparring_setup else 0.34,
                scenes=[
                    SceneItem(
                        media_path=first_vid,
                        media_type="video",
                        duration=round(f_dur, 2),
                        start_sec=0.0,
                        caption="",
                        narration="",
                        motion="none",
                        keep_original_audio=True,
                        order=0,
                        video_zoom=1.0 if f_is_portrait else 1.75,
                    )
                ],
                render=RenderConfig(
                    transition_sec=0.0,
                    show_progress_bar=False,
                    sync_narration_subtitles=False,
                    show_top_ticker=False,
                    target_duration_sec=28.0,
                    dynamic_cut_split=False,
                    reel_preset=str(parsed_meta.get("preset") or "auto"),
                    color_grade="cinema_punch",
                    bgm_ducking=not is_sparring_setup,
                    blur_referee_faces=(parsed_meta.get("preset") == "action_match"),
                ),
            )
            setup_entry = enqueue_shorts_draft(
                setup_sb,
                source_type="drive_reel",
                status="needs_setup",
                queue_path=queue_path,
                extra_fields={
                    "needs_custom_setup": True,
                    "source_drive_files": list(ready_paths),
                    "source_media_paths": list(staged_videos),
                    "staged_source_dir": stage_dir,
                    "preferred_platforms": list(drive_plats),
                    "parsed_filename_meta": dict(parsed_meta),
                },
            )
            for vp, sig in ready_sigs.items():
                processed[sig] = {
                    "path": vp,
                    "draft_ids": [setup_entry["draft_id"]],
                    "ingested_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "needs_custom_setup": True,
                }
                seen_stab.pop(_norm_nfc_path(vp), None)
            state["seen_stability"] = seen_stab
            state["processed_signatures"] = processed
            _save_watcher_state(state, state_path=state_path)
            print(
                f"[Step 2] [ReelDrive] 파일명에 커스텀 정보 부족 -> 커스텀 편집 대기(needs_setup) 등록: "
                f"{os.path.basename(ready_paths[0])} (draft={setup_entry['draft_id']}) (상태: 대기)"
            )
            return {
                "source_files": list(ready_paths),
                "drafts": [setup_entry],
                "scheduled": [],
                "parts_count": 0,
                "needs_setup_draft_ids": [setup_entry["draft_id"]],
                "parsed_meta": parsed_meta,
            }

        # Case B: Rich custom metadata parsed from filename -> auto-build with exact focus/title/parts!
        inferred_memo = str(parsed_meta.get("memo") or "").strip()
        eff_max_parts = int(parsed_meta.get("explicit_max_parts") or cfg.get("max_parts", 1) or 1)
        eff_focus = str(parsed_meta.get("focus_athlete") or "").strip().lower()
        eff_preset = str(parsed_meta.get("preset") or "auto").strip() or "auto"
        eff_title_ovr = str(parsed_meta.get("title_hint") or "").strip()
        print(
            f"[Step 1] [ReelDrive] 구글 드라이브 릴스 영상 {len(ready_paths)}개 스마트 감지 -> "
            f"최대 {eff_max_parts}편 자동 편집 시작 (메모: '{inferred_memo}', 포커스: '{eff_focus or '자동'}') (상태: 시도)"
        )
        storyboards = plan_field_reel_series(
            media_paths=staged_videos,
            memo=inferred_memo,
            preset=eff_preset,
            target_duration_sec=28.0,
            bgm_path="" if (eff_preset == "action_match" or eff_focus in ("blue", "red")) else "auto",
            use_ai=use_ai,
            use_vision=use_vision,
            max_parts=eff_max_parts,
            include_finish_snapshot=True,
            focus_athlete=eff_focus,
            show_score_popups=False,
            enable_impact_zoom=False,
            title_override=eff_title_ovr,
        )

        created_drafts: List[Dict[str, Any]] = []
        scheduled_res: List[Dict[str, Any]] = []
        extra_base = {
            "source_drive_files": list(ready_paths),
            "source_media_paths": list(staged_videos),
            "staged_source_dir": stage_dir,
            "preferred_platforms": list(drive_plats),
            "parsed_filename_meta": dict(parsed_meta),
            "custom_focus_athlete": eff_focus,
        }

        if cfg.get("auto_schedule", False):
            for sb in storyboards:
                entry = enqueue_shorts_draft(
                    sb,
                    source_type="drive_reel",
                    queue_path=queue_path,
                    extra_fields=extra_base,
                )
                created_drafts.append(entry)
        else:
            # Manual review mode: render preview MP4 + thumbnail BEFORE enqueueing so UI never double-renders
            eff_out_dir = (
                os.path.abspath(output_dir)
                if output_dir
                else os.path.join(get_app_data_dir(), "sns_outputs")
            )
            os.makedirs(eff_out_dir, exist_ok=True)
            for sb in storyboards:
                rendered_mp4 = ""
                thumb_path = ""
                try:
                    pre_tag = f"draft_{int(time.time())}_{secrets.token_hex(3)}"
                    out_mp4 = os.path.join(eff_out_dir, build_readable_output_filename(sb, draft_id=pre_tag))
                    rendered_mp4 = render_storyboard(sb, out_mp4)
                    thumb_cand = f"{os.path.splitext(rendered_mp4)[0]}_thumb.jpg"
                    thumb_path = thumb_cand if os.path.isfile(thumb_cand) else ""
                except Exception as ren_err:
                    print(f"[Step 3] [ReelDrive] 미리보기 렌더링 건너뜀: {ren_err}")
                entry = enqueue_shorts_draft(
                    sb,
                    source_type="drive_reel",
                    output_mp4=rendered_mp4,
                    thumbnail_path=thumb_path,
                    queue_path=queue_path,
                    extra_fields=extra_base,
                )
                created_drafts.append(entry)

        # Persist processed signatures so we never re-ingest while parts wait 2h apart
        for vp, sig in ready_sigs.items():
            processed[sig] = {
                "path": vp,
                "draft_ids": [d["draft_id"] for d in created_drafts],
                "ingested_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            seen_stab.pop(_norm_nfc_path(vp), None)
        state["seen_stability"] = seen_stab
        state["processed_signatures"] = processed
        _save_watcher_state(state, state_path=state_path)

        if cfg.get("auto_schedule", False) and created_drafts:
            scheduled_res = schedule_drafts_in_order(
                draft_ids=[d["draft_id"] for d in created_drafts],
                platforms=None,
                youtube_privacy="public",
                queue_path=queue_path,
                settings_path=settings_path,
                now=now,
                start_daemon=start_daemon,
                auto_route_by_source=True,
                first_slot_immediate=True,
            )
            print(
                f"[Step 3] [ReelDrive] 구글 드라이브 릴스 {len(created_drafts)}부작 생성 완료 "
                f"(유튜브·인스타·페북 시리즈 20분 간격 예약 {len(scheduled_res)}건) (상태: 성공)"
            )
        elif created_drafts:
            print(
                f"[Step 3] [ReelDrive] 구글 드라이브 릴스 {len(created_drafts)}부작 편집·미리보기 저장 완료 "
                f"(자동 업로드 OFF — 대기함에서 직접 재생·확인 후 수동 업로드) (상태: 성공)"
            )
        return {
            "source_files": list(ready_paths),
            "drafts": created_drafts,
            "scheduled": scheduled_res,
            "parts_count": len(created_drafts),
            "needs_setup_draft_ids": [],
            "parsed_meta": parsed_meta,
        }
    except Exception as ex:
        print(f"[Step 3] [ReelDrive] 구글 드라이브 릴스 감시 오류: {ex} (상태: 실패)")
        return None
    finally:
        _WATCHER_LOCK.release()


def cleanup_completed_drive_reel_sources(
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    state_path: Optional[str] = None,
) -> List[str]:
    """Delete Google Drive original video(s) ONLY when ALL parts (1~3부) referencing them are published."""
    cfg = get_reel_drive_settings(settings_path=settings_path)
    if not cfg.get("auto_delete", True):
        return []
    reel_folder = str(cfg.get("folder") or "").strip()
    if not reel_folder or not os.path.isdir(reel_folder):
        return []

    items = load_draft_queue(queue_path=queue_path)
    active_statuses = {"needs_setup", "pending_approval", "scheduled", "publishing", "partial_failed", "failed"}

    # Map normalized drive file -> {orig_path, published_count, active_count, staged_dirs}
    tracker: Dict[str, Dict[str, Any]] = {}
    for it in items:
        src_list = it.get("source_drive_files") or []
        if not isinstance(src_list, list) or not src_list:
            continue
        st = str(it.get("status") or "")
        sdir = str(it.get("staged_source_dir") or "").strip()
        for raw_p in src_list:
            p = str(raw_p or "").strip()
            if not p:
                continue
            nk = _norm_nfc_path(p)
            rec = tracker.setdefault(
                nk,
                {"path": p, "published_cnt": 0, "active_cnt": 0, "staged_dirs": set()},
            )
            if st == "published":
                rec["published_cnt"] += 1
            elif st in active_statuses:
                rec["active_cnt"] += 1
            if sdir:
                rec["staged_dirs"].add(sdir)

    deleted_paths: List[str] = []
    state = _load_watcher_state(state_path=state_path)
    processed: Dict[str, Any] = dict(state.get("processed_signatures") or {})
    state_changed = False

    for nk, rec in tracker.items():
        if rec["published_cnt"] <= 0 or rec["active_cnt"] > 0:
            continue
        target_p = rec["path"]
        # Safety gate: strictly delete ONLY files inside the configured dedicated Drive reel folder
        if not _is_path_inside_dir(target_p, reel_folder):
            continue
        if os.path.isfile(target_p):
            try:
                os.remove(target_p)
                deleted_paths.append(target_p)
                print(
                    f"[Step 3] [ReelDrive] 전체 파트 업로드 완료 -> 구글 드라이브 원본 자동 삭제: "
                    f"{os.path.basename(target_p)} (상태: 성공)"
                )
            except OSError as rm_err:
                print(f"[Step 3] [ReelDrive] 드라이브 원본 삭제 실패: {os.path.basename(target_p)} - {rm_err}")
                continue
        for sdir in rec["staged_dirs"]:
            if sdir and os.path.isdir(sdir) and "drive_reel_" in os.path.basename(sdir):
                shutil.rmtree(sdir, ignore_errors=True)
        for sig_k in list(processed.keys()):
            if sig_k.startswith(nk + "|"):
                processed.pop(sig_k, None)
                state_changed = True

    if state_changed:
        state["processed_signatures"] = processed
        _save_watcher_state(state, state_path=state_path)

    return deleted_paths
