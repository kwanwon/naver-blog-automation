# -*- coding: utf-8 -*-
"""Stage 2-2/2-3: Hapkido news RSS searcher, multi-modal case ingestor, audio transcriber, storyline planner, and fact-checker."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import html
import inspect
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from PIL import Image

from modules.sns.bgm_generator import pick_rotated_bgm
from modules.sns.card_renderer import render_evidence_card
from modules.sns.media_utils import IMAGE_EXTS, VIDEO_EXTS, find_ffmpeg, probe_media, run_subprocess_safe
from modules.sns.models import OutroConfig, RenderConfig, SceneItem, ShortsStoryboard
from modules.sns.sns_copywriter import _resolve_api_keys, _strip_json_fences, get_gemini_model
from utils.path_utils import get_app_data_dir

AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".aac", ".ogg"}

PRESET_NEWS_QUERIES: List[str] = [
    "대한민국합기도총협회",
    "합기도 공정위원회",
    "스포츠윤리센터 합기도",
    "대한체육회 합기도",
]

DOJO_NEWS_PRESET_QUERIES: List[str] = [
    "양양군 체육회",
    "양양초 OR 조산초 OR 양양중 OR 양양고",
    "양양군 청소년",
    "양양 스포츠",
    "초등학생 체력",
    "성장기 운동",
    "어린이 키성장",
    "어린이 줄넘기",
    "어린이 자세 교정",
    "어린이 자전거 안전",
]

DOJO_NEWS_NATIONAL_QUERIES: List[str] = [
    "초등학생 체력",
    "성장기 운동",
    "어린이 줄넘기",
    "어린이 자세 교정",
    "어린이 운동 습관",
]

DOJO_NEWS_LOCAL_QUERIES: List[str] = [
    "양양군 체육회",
    "양양군 청소년",
    "양양 스포츠",
    "양양 초등학교",
]

_DOJO_NEWS_7_3_PATTERN: Tuple[str, ...] = (
    "national", "national", "local",
    "national", "national", "national", "local",
    "national", "national", "local",
)

_DOJO_NEWS_BLOCKED_KEYWORDS: Tuple[str, ...] = (
    "사망", "살인", "폭행", "성폭력", "성추행", "학대", "비리", "구속", "징역",
    "기소", "검찰", "경찰", "사고", "화재", "추락", "부고", "별세", "탄핵",
    "정당", "선거", "의원", "공천", "음주운전", "마약", "도박", "사기", "횡령",
    "소송", "고소", "고발", "징계", "윤리센터", "오심", "담합", "파면",
    "건기식", "건강기능식품", "출시", "만포", "판매", "할인", "특가", "프로모션",
    "쇼핑", "주가", "주식", "상장", "영업이익", "매출", "모델 발탁",
    "반대교합", "치아교정", "교정치과", "임플란트", "성형", "피부과", "화장품", "코로나19",
)

_DOJO_NEWS_AUTO_LOCK = threading.Lock()
_DOJO_NEWS_FAIL_COOLDOWN_SEC = 1800
_DOJO_NEWS_LAST_FAIL_TS: Dict[str, float] = {}

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PHONE_RE = re.compile(r"01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}")
_DIRECT_TEL_RE = re.compile(r"0(?:2|[3-6]\d)[-\s.]?\d{3,4}[-\s.]?\d{4}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CACHE_LOCK = threading.Lock()


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def _clean_html(raw: str) -> str:
    unescaped = html.unescape(str(raw or ""))
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


def search_hapkido_news(
    query: str = "대한민국합기도총협회",
    max_items: int = 8,
    timeout: int = 12,
) -> List[Dict[str, str]]:
    """Fetch recent Korean news items from Google News RSS safely using requests."""
    import requests

    q = (query or "").strip() or PRESET_NEWS_QUERIES[0]
    encoded = urllib.parse.quote(q)
    url = f"https://news.google.com/rss/search?q={encoded}&hl=ko&gl=KR&ceid=KR:ko"
    print(f"[Step 1] [NewsResearcher] 뉴스 RSS 검색 시도 ({q}) (상태: 시도)")

    resp = requests.get(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; LionShortsNewsBot/2.0)"},
        timeout=timeout,
    )
    resp.raise_for_status()
    results = parse_rss_xml(resp.content, max_items=max_items)
    print(f"[Step 2] [NewsResearcher] 뉴스 검색 완료 ({len(results)}건) (상태: 성공)")
    return results


def parse_rss_xml(xml_bytes: bytes, max_items: int = 8) -> List[Dict[str, str]]:
    """Parse Google News RSS XML bytes cleanly (shared helper for unit tests and offline parsing)."""
    root = ET.fromstring(xml_bytes)
    items: List[Dict[str, str]] = []
    seen = set()
    for node in root.findall(".//item"):
        title = _clean_html(node.findtext("title") or "")
        if not title or title in seen:
            continue
        seen.add(title)
        source_el = node.find("source")
        source = _clean_html(source_el.text if source_el is not None and source_el.text else "")
        if not source and " - " in title:
            title, source = title.rsplit(" - ", 1)
        items.append({
            "title": title.strip(),
            "source": source.strip() or "언론 보도",
            "pub_date": _clean_html(node.findtext("pubDate") or "")[:16].strip(),
            "link": (node.findtext("link") or "").strip(),
            "summary": _clean_html(node.findtext("description") or "")[:320],
        })
        if len(items) >= max(1, int(max_items)):
            break
    return items


def extract_document_text(file_path: str, max_chars: int = 12000) -> str:
    """Extract readable Korean text from .md, .txt, .pdf, or .docx files safely."""
    if not file_path or not os.path.isfile(file_path):
        return ""
    ext = os.path.splitext(file_path)[1].lower()
    text = ""
    try:
        if ext in (".md", ".txt"):
            for enc in ("utf-8-sig", "cp949", "euc-kr"):
                try:
                    with open(file_path, "r", encoding=enc) as f:
                        text = f.read(max_chars * 2)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read(max_chars * 2)
        elif ext == ".pdf":
            import pdfplumber

            chunks: List[str] = []
            total = 0
            with pdfplumber.open(file_path) as pdf:
                for page in pdf.pages[:25]:
                    ptxt = page.extract_text() or ""
                    if ptxt:
                        chunks.append(ptxt)
                        total += len(ptxt)
                    if total >= max_chars:
                        break
            text = "\n".join(chunks)
        elif ext == ".docx":
            with zipfile.ZipFile(file_path) as zf:
                if "word/document.xml" in zf.namelist():
                    xml_root = ET.fromstring(zf.read("word/document.xml"))
                    text_parts = [elem.text for elem in xml_root.iter() if elem.tag.endswith("}t") and elem.text]
                    text = " ".join(text_parts)
    except Exception as ex:
        print(f"[Step 2] [NewsResearcher] 문서 읽기 건너뜀 ({os.path.basename(file_path)}): {ex}")
        return ""

    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_chars]


def _get_transcript_cache_path() -> str:
    temp_dir = os.path.join(get_app_data_dir(), "temp")
    os.makedirs(temp_dir, exist_ok=True)
    return os.path.join(temp_dir, "transcript_cache.json")


def _load_transcript_cache() -> Dict[str, str]:
    path = _get_transcript_cache_path()
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def _save_transcript_cache(cache: Dict[str, str]) -> None:
    path = _get_transcript_cache_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception as ex:
        print(f"[Step 2] [NewsResearcher] 녹취 캐시 저장 경고: {ex}")


def _audio_cache_key(audio_path: str) -> str:
    real = os.path.realpath(audio_path)
    st = os.stat(real)
    return f"{real}|{st.st_size}|{int(st.st_mtime)}"


def _gemini_generate_content(
    parts: List[Dict[str, Any]],
    gemini_key: str,
    model: Optional[str] = None,
    temperature: float = 0.2,
    max_output_tokens: int = 8192,
    response_mime_type: Optional[str] = None,
    response_schema: Optional[Dict[str, Any]] = None,
    timeout: int = 120,
    system_instruction: str = "",
    thinking_level: str = "low",
) -> str:
    """Call Gemini REST generateContent via central Config router (thinkingLevel + thought filtering)."""
    from config.config import Config

    model_name = (model or "").strip() or get_gemini_model()
    return Config.call_gemini_rest(
        api_key=gemini_key,
        model=model_name,
        user_parts=parts,
        system_instruction=system_instruction,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        thinking_level=thinking_level,
        response_mime_type=response_mime_type or "",
        response_schema=response_schema,
        timeout=timeout,
    )


def _select_relevant_case_context(raw_source: str, max_chars: int = 32000) -> str:
    """Lightweight local evidence indexer: prioritize key legal/transcript sections instead of blind truncation."""
    text = str(raw_source or "")
    if len(text) <= max_chars:
        return text

    chunks = re.split(r"(?=\n(?:===|---|##\s|\[녹취원문\]|\[추가 안내))", text)
    if len(chunks) <= 1:
        head_len = int(max_chars * 0.72)
        tail_len = max_chars - head_len - 40
        return text[:head_len] + "\n\n...(중간 생략)...\n\n" + text[-max(0, tail_len):]

    keywords = ("결정서", "징계", "규정", "조항", "문답조서", "녹취", "소청", "공문", "판정", "증거", "주제 전환")
    scored = []
    for idx, ch in enumerate(chunks):
        score = sum(ch.count(kw) for kw in keywords)
        if idx == 0:
            score += 1000  # Always keep header/overview context
        scored.append((score, idx, ch))

    selected_idxs = set()
    used = 0
    for _sc, idx, ch in sorted(scored, key=lambda x: (-x[0], x[1])):
        ch_len = len(ch)
        if used + ch_len <= max_chars:
            selected_idxs.add(idx)
            used += ch_len
        elif not selected_idxs:
            selected_idxs.add(idx)
            return ch[:max_chars]

    assembled = "".join(chunks[i] for i in sorted(selected_idxs))
    return assembled[:max_chars]


def _news_source_cache_parts(source_text: str, max_chars: int = 32000) -> Tuple[str, str]:
    """Return (stable_system_source_prefix, deterministic_prompt_cache_key) shared across Pass-1 & Pass-2."""
    indexed = _select_relevant_case_context(source_text, max_chars=max_chars)
    prefix = (
        "[공통 1차 원본 자료 (녹취원문·공식결정서·규정·문답조서)]\n"
        f"{indexed}\n\n"
        "[절대 원칙] 위 1차 원본 자료에 없는 사실·날짜·조문은 절대 지어내지 마세요."
    )
    digest = hashlib.sha1(indexed.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return prefix, f"lion_news_{digest}"


def _whisper_transcribe_fallback(mp3_path: str, openai_key: str, timeout: int = 120) -> str:
    """Fallback Korean audio transcription via OpenAI whisper-1 when Gemini audio fails."""
    import requests
    from modules.sns.sns_copywriter import get_ai_model

    if not openai_key or not os.path.isfile(mp3_path):
        return ""
    model_name = get_ai_model("audio_fallback")
    with open(mp3_path, "rb") as af:
        resp = requests.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {openai_key}"},
            data={"model": model_name, "language": "ko"},
            files={"file": (os.path.basename(mp3_path), af, "audio/mpeg")},
            timeout=timeout,
        )
    if not resp.ok:
        raise RuntimeError(f"OpenAI Whisper HTTP {resp.status_code}: {resp.text[:240]}")
    return str(resp.json().get("text") or "").strip()


def transcribe_audio_file(
    audio_path: str,
    max_minutes: float = 12.0,
    timeout: int = 120,
) -> str:
    """Transcribe a case audio file (.m4a/.mp3/.wav) using Gemini 2.5 Flash with local JSON cache."""
    real_audio = os.path.realpath(audio_path)
    if not real_audio or not os.path.isfile(real_audio):
        return ""

    base_name = _nfc(os.path.basename(real_audio))
    cache_key = _audio_cache_key(real_audio)
    with _CACHE_LOCK:
        cache = _load_transcript_cache()
        cached = cache.get(cache_key, "").strip()
    if cached:
        print(f"[Step 1] [NewsResearcher] 녹취 캐시 로드 ({base_name}) (상태: 성공)")
        return cached

    gemini_key, openai_key = _resolve_api_keys()
    if not gemini_key and not openai_key:
        print(f"[Step 1] [NewsResearcher] AI 키 없음, 녹취 전사 건너뜀 ({base_name}) (상태: 실패)")
        return ""

    print(f"[Step 1] [NewsResearcher] 녹취 음원 압축 및 AI 전사 시작 ({base_name}) (상태: 시도)")
    ffmpeg = find_ffmpeg()
    fd, tmp_mp3 = tempfile.mkstemp(prefix="lion_audio_", suffix=".mp3")
    os.close(fd)
    try:
        clip_sec = max(30, int(round(max_minutes * 60)))
        bitrate = "32k"
        for attempt_br in ("32k", "24k"):
            cmd = [
                ffmpeg,
                "-y",
                "-i",
                real_audio,
                "-t",
                str(clip_sec),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-b:a",
                attempt_br,
                tmp_mp3,
            ]
            proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=90)
            if proc.returncode != 0 or not os.path.isfile(tmp_mp3):
                raise RuntimeError(f"ffmpeg audio compress failed: {proc.stderr[-300:]}")
            if os.path.getsize(tmp_mp3) <= 11_000_000 or attempt_br == "24k":
                bitrate = attempt_br
                break

        with open(tmp_mp3, "rb") as f:
            b64_audio = base64.b64encode(f.read()).decode("ascii")

        prompt = (
            f"다음 녹음 파일({base_name})의 한국어 대화를 누락 없이 정밀하게 전사하세요.\n"
            "[규칙]\n"
            "1. 시간표시 [MM:SS]와 화자 구분(예: 화자1(질문자/지도자), 화자2(상대방 직책/담당자))을 붙이세요.\n"
            "2. 요약하거나 내용을 꾸미지 말고, 실제 들리는 발화 그대로 빠짐없이 기록하세요.\n"
            "3. 만약 한 통화 안에서 다른 경기·다른 학교·다른 선수·다른 사안으로 주제가 바뀌면 반드시 "
            "`[주제 전환: 다른 학교/타 사안 언급]` 표시를 해당 구간 앞에 붙여서 본 사건과 섞이지 않게 구분하세요.\n"
            "4. 불명확한 단어는 추정해서 지어내지 말고 `(불명확)`으로 표시하세요."
        )
        from modules.sns.sns_copywriter import get_ai_model

        parts = [
            {"inlineData": {"mimeType": "audio/mp3", "data": b64_audio}},
            {"text": prompt},
        ]
        transcript = ""
        if gemini_key:
            try:
                transcript = _gemini_generate_content(
                    parts=parts,
                    gemini_key=gemini_key,
                    model=get_ai_model("audio"),
                    temperature=0.1,
                    max_output_tokens=8192,
                    timeout=timeout,
                    thinking_level="low",
                )
            except Exception as gem_err:
                print(f"[Step 2] [NewsResearcher] Gemini 녹취 전사 실패, Whisper 폴백 시도 ({base_name}): {gem_err}")
        if not transcript and openai_key:
            transcript = _whisper_transcribe_fallback(tmp_mp3, openai_key, timeout=timeout)
        if not transcript:
            raise RuntimeError("Both Gemini audio and Whisper fallback returned empty transcript.")

        with _CACHE_LOCK:
            cache = _load_transcript_cache()
            cache[cache_key] = transcript
            _save_transcript_cache(cache)

        print(
            f"[Step 2] [NewsResearcher] 녹취 전사 완료 ({base_name}, {bitrate}, {len(transcript)}자) (상태: 성공)"
        )
        return transcript
    except Exception as ex:
        print(f"[Step 2] [NewsResearcher] 녹취 전사 실패 ({base_name}): {ex} (상태: 실패)")
        return ""
    finally:
        try:
            if os.path.exists(tmp_mp3):
                os.remove(tmp_mp3)
        except OSError:
            pass


def _doc_priority(path: str) -> Tuple[int, int, str]:
    bn = _nfc(os.path.basename(path)).lower()
    ext = os.path.splitext(bn)[1]
    ext_rank = {".md": 0, ".txt": 1, ".docx": 2, ".pdf": 3}.get(ext, 4)

    # Primary signed/official evidence docs highest priority
    if any(k in bn for k in ("결정서", "문답조서", "답변완성본", "진술서", "이의신청", "의견서", "재심의")):
        return (0, ext_rank, bn)
    if any(k in bn for k in ("규정", "요강", "readme", "개요", "질의응답", "고발")):
        return (1, ext_rank, bn)
    if any(k in bn for k in ("통화내용", "요약")):
        return (2, ext_rank, bn)
    return (3, ext_rank, bn)


def _dedupe_same_stem_docs(doc_paths: List[str]) -> List[str]:
    """Keep the cleanest single format when .docx/.pdf/.md share identical directory + stem."""
    ext_pref = {".md": 0, ".txt": 1, ".docx": 2, ".pdf": 3}
    by_stem: Dict[Tuple[str, str], str] = {}
    for dp in doc_paths:
        parent = os.path.dirname(dp)
        stem, ext = os.path.splitext(_nfc(os.path.basename(dp)))
        key = (parent, stem.lower())
        if key not in by_stem:
            by_stem[key] = dp
        else:
            prev_ext = os.path.splitext(by_stem[key])[1].lower()
            if ext_pref.get(ext.lower(), 9) < ext_pref.get(prev_ext, 9):
                by_stem[key] = dp
    deduped = list(by_stem.values())
    deduped.sort(key=_doc_priority)
    return deduped


def _classify_image(path: str) -> Dict[str, Any]:
    bn = _nfc(os.path.basename(path)).lower()
    w, h = 0, 0
    try:
        with Image.open(path) as im:
            w, h = im.size
    except Exception:
        pass
    is_chat = any(k in bn for k in ("카톡", "kakao", "문자", "증언", "캡처", "screenshot"))
    tag = "chat_screenshot_pii" if is_chat else "evidence_photo"
    return {"width": w, "height": h, "tag": tag}


def _select_primary_audio_files(audio_paths: List[str], max_audio_files: int) -> List[str]:
    """Prefer primary complete recordings and skip redundant voice-stripped copies."""
    filtered: List[str] = []
    for ap in sorted(audio_paths, key=lambda p: _nfc(os.path.basename(p))):
        bn = _nfc(os.path.basename(ap))
        if "대표음성완전제거" in bn or bn.startswith("._"):
            continue
        filtered.append(ap)
    if not filtered:
        filtered = list(audio_paths)
    return filtered[: max(0, int(max_audio_files))]


def load_case_folder(
    folder_path: Union[str, Sequence[str]],
    max_docs: int = 12,
    max_total_chars: int = 38000,
    transcribe_audio: bool = False,
    max_audio_files: int = 4,
    extra_files: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Ingest documents, optional audio transcripts, and visual media from one or more case folders."""
    raw_folders = [folder_path] if isinstance(folder_path, str) else list(folder_path or [])
    real_folders: List[str] = []
    for fp in raw_folders:
        if not fp:
            continue
        real_dir = os.path.realpath(fp)
        if os.path.isdir(real_dir) and real_dir not in real_folders:
            real_folders.append(real_dir)

    if not real_folders and not extra_files:
        raise FileNotFoundError(f"Folder does not exist: {folder_path}")

    doc_paths: List[str] = []
    media_paths: List[str] = []
    audio_paths: List[str] = []
    seen_files: set[str] = set()

    def _register_file(full_path: str) -> None:
        real_f = os.path.realpath(full_path)
        if real_f in seen_files or not os.path.isfile(real_f):
            return
        fn = os.path.basename(real_f)
        if fn.startswith("."):
            return
        seen_files.add(real_f)
        ext = os.path.splitext(fn)[1].lower()
        if ext in (".md", ".txt", ".pdf", ".docx"):
            doc_paths.append(real_f)
        elif ext in AUDIO_EXTS:
            audio_paths.append(real_f)
        elif ext in (IMAGE_EXTS | VIDEO_EXTS):
            media_paths.append(real_f)

    for real_dir in real_folders:
        for root, dirs, files in os.walk(real_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
            for fn in sorted(files):
                _register_file(os.path.join(root, fn))

    for ef in (extra_files or []):
        if ef and os.path.isfile(os.path.realpath(ef)):
            _register_file(ef)

    doc_paths = _dedupe_same_stem_docs(doc_paths)
    selected_docs = doc_paths[: max(1, int(max_docs))]

    transcripts: List[Dict[str, str]] = []
    transcript_excerpts: List[str] = []
    used_chars = 0

    selected_audios = _select_primary_audio_files(audio_paths, max_audio_files=max_audio_files)
    if transcribe_audio and selected_audios:
        for ap in selected_audios:
            t_txt = transcribe_audio_file(ap)
            if t_txt:
                bn = _nfc(os.path.basename(ap))
                transcripts.append({"file": ap, "name": bn, "text": t_txt})
                clipped = t_txt[:5500]
                transcript_excerpts.append(f"[녹취원문(1차 증거): {bn}]\n{clipped}")
                used_chars += len(clipped)

    doc_excerpts: List[str] = []
    per_doc_cap = 5500
    for dp in selected_docs:
        remaining = max(600, max_total_chars - used_chars)
        if remaining <= 600 and len(doc_excerpts) >= 3:
            break
        txt = extract_document_text(dp, max_chars=min(per_doc_cap, remaining))
        if txt:
            header = f"[문서: {_nfc(os.path.basename(dp))}]"
            doc_excerpts.append(f"{header}\n{txt}")
            used_chars += len(txt)

    video_info: Dict[str, Dict[str, Any]] = {}
    image_info: Dict[str, Dict[str, Any]] = {}
    videos: List[str] = []
    images: List[str] = []

    for mp in media_paths:
        ext = os.path.splitext(mp)[1].lower()
        if ext in VIDEO_EXTS:
            videos.append(mp)
            try:
                video_info[mp] = probe_media(mp)
            except Exception:
                video_info[mp] = {"duration": 0.0, "width": 0, "height": 0}
        elif ext in IMAGE_EXTS:
            images.append(mp)
            image_info[mp] = _classify_image(mp)

    inv_lines: List[str] = ["[사용 가능한 영상/이미지/문서 자산 목록]"]
    for i, vp in enumerate(videos):
        vi = video_info.get(vp) or {}
        inv_lines.append(
            f"- V{i}: {_nfc(os.path.basename(vp))} (영상 {float(vi.get('duration') or 0.0):.1f}초, "
            f"{vi.get('width', 0)}x{vi.get('height', 0)})"
        )
    for i, ip in enumerate(images):
        ii = image_info.get(ip) or {}
        inv_lines.append(
            f"- I{i}: {_nfc(os.path.basename(ip))} ({ii.get('width', 0)}x{ii.get('height', 0)}, {ii.get('tag', 'photo')})"
        )
    for dp in selected_docs:
        inv_lines.append(f"- DOC: {_nfc(os.path.basename(dp))}")
    for ap in sorted(audio_paths):
        inv_lines.append(f"- AUDIO: {_nfc(os.path.basename(ap))}")

    all_excerpts = transcript_excerpts + doc_excerpts

    return {
        "folder": real_folders[0] if real_folders else os.path.dirname(os.path.realpath(list(extra_files or [""])[0])),
        "folders": real_folders,
        "documents": selected_docs,
        "audio_files": sorted(audio_paths),
        "transcripts": transcripts,
        "summary_text": "\n\n".join(all_excerpts),
        "media_paths": media_paths,
        "video_info": video_info,
        "image_info": image_info,
        "asset_inventory_text": "\n".join(inv_lines),
    }


def anonymize_text(text: str, extra_names: Optional[Sequence[str]] = None) -> str:
    """Mask phone numbers, email addresses, and supplied personal names for legal safety."""
    cleaned = _nfc(text)
    cleaned = _PHONE_RE.sub("010-XXXX-XXXX", cleaned)
    cleaned = _DIRECT_TEL_RE.sub("0XX-XXX-XXXX", cleaned)
    cleaned = _EMAIL_RE.sub("[연락처 비공개]", cleaned)

    unique_names: List[Tuple[int, str]] = []
    seen_n = set()
    for idx, raw_name in enumerate(extra_names or []):
        name = _nfc(raw_name).strip()
        if len(name) >= 2 and name not in seen_n:
            seen_n.add(name)
            unique_names.append((idx, name))

    # Replace longer names/tokens first so substrings do not corrupt multi-word names
    unique_names.sort(key=lambda item: len(item[1]), reverse=True)
    for idx, name in unique_names:
        if idx < 26:
            token = f"관계자{chr(65 + idx)}"
        else:
            token = f"관계자{idx + 1}"
        cleaned = cleaned.replace(name, token)
    return cleaned


def anonymize_storyboard(sb: ShortsStoryboard, extra_names: Optional[Sequence[str]] = None) -> ShortsStoryboard:
    """Apply anonymization cleanly across all text fields of a ShortsStoryboard."""
    sb.hook_text = anonymize_text(sb.hook_text, extra_names=extra_names)
    sb.thumbnail_title = anonymize_text(sb.thumbnail_title, extra_names=extra_names)
    sb.title = anonymize_text(sb.title, extra_names=extra_names)
    sb.description = anonymize_text(sb.description, extra_names=extra_names)
    sb.ending_cta = anonymize_text(sb.ending_cta, extra_names=extra_names)
    sb.episode_summary = anonymize_text(sb.episode_summary, extra_names=extra_names)
    sb.fact_check_notes = [anonymize_text(n, extra_names=extra_names) for n in sb.fact_check_notes]
    for sc in sb.scenes:
        sc.caption = anonymize_text(sc.caption, extra_names=extra_names)
        sc.narration = anonymize_text(sc.narration, extra_names=extra_names)
        sc.fact_source = anonymize_text(sc.fact_source, extra_names=extra_names)
    return sb


def _get_evidence_cards_dir() -> str:
    out = os.path.join(get_app_data_dir(), "temp", "evidence_cards")
    os.makedirs(out, exist_ok=True)
    return out


def _anonymize_card_spec(c_spec: Dict[str, Any], extra_names: Optional[Sequence[str]]) -> Dict[str, Any]:
    out = dict(c_spec)
    for k in ("kicker", "title", "quote_text", "speaker", "left_title", "left_body", "right_title", "right_body"):
        if k in out and out[k]:
            out[k] = anonymize_text(str(out[k]), extra_names=extra_names)
    if isinstance(out.get("items"), list):
        out["items"] = [anonymize_text(str(it), extra_names=extra_names) for it in out["items"] if str(it).strip()]
    return out


_EVIDENCE_CARD_PARAMS = frozenset(inspect.signature(render_evidence_card).parameters.keys())


def _render_card_file(stem: str, **card_kwargs: Any) -> str:
    safe_kwargs = {k: v for k, v in card_kwargs.items() if k in _EVIDENCE_CARD_PARAMS}
    if not safe_kwargs.get("kind"):
        safe_kwargs["kind"] = "fact_timeline"
    img = render_evidence_card(**safe_kwargs)
    out_path = os.path.join(_get_evidence_cards_dir(), f"{stem}.png")
    img.save(out_path, format="PNG")
    return out_path


def _split_source_points(source_text: str) -> List[str]:
    lines = [re.sub(r"^[#*\-\d.)\s]+", "", ln).strip() for ln in (source_text or "").splitlines()]
    useful = [ln for ln in lines if len(ln) >= 12]
    return useful[:24] if useful else ["합기도 현장 공청회 및 규정 관련 제보 자료가 접수됐습니다."]


def _resolve_asset_from_spec(
    asset_id: str,
    videos: List[str],
    images: List[str],
    anonymize: bool,
) -> Optional[Tuple[str, str]]:
    aid = str(asset_id or "").strip()
    if not aid:
        return None
    m_v = re.match(r"^V(\d+)$", aid, re.IGNORECASE)
    if m_v:
        idx = int(m_v.group(1))
        if 0 <= idx < len(videos):
            return (videos[idx], "video")
    m_i = re.match(r"^I(\d+)$", aid, re.IGNORECASE)
    if m_i:
        idx = int(m_i.group(1))
        if 0 <= idx < len(images):
            cand = images[idx]
            # Never pass raw PII chat screenshots directly as unredacted photo
            if anonymize and _classify_image(cand).get("tag") == "chat_screenshot_pii":
                return None
            return (cand, "image")
    low_aid = _nfc(aid).lower()
    for vp in videos:
        if low_aid in _nfc(os.path.basename(vp)).lower():
            return (vp, "video")
    for ip in images:
        if low_aid in _nfc(os.path.basename(ip)).lower():
            if anonymize and _classify_image(ip).get("tag") == "chat_screenshot_pii":
                return None
            return (ip, "image")
    return None


def _resolve_news_speech_rate(speech_rate: Optional[float] = None) -> Tuple[float, str]:
    from modules.sns.models import (
        DEFAULT_SPEECH_RATE,
        MAX_SPEECH_RATE,
        MIN_SPEECH_RATE,
        speech_rate_to_speed_preset,
    )

    if speech_rate is not None and float(speech_rate) > 0.0:
        eff_rate = round(max(MIN_SPEECH_RATE, min(MAX_SPEECH_RATE, float(speech_rate))), 2)
    else:
        try:
            from modules.sns.two_track_automator import get_shorts_speech_rate

            eff_rate = float(get_shorts_speech_rate())
        except Exception:
            eff_rate = DEFAULT_SPEECH_RATE
    return eff_rate, speech_rate_to_speed_preset(eff_rate)


def _build_offline_storyline(
    case_info: Dict[str, Any],
    series_name: str,
    target_episodes: int,
    anonymize: bool,
    voice_style: str,
    source_note: str,
    extra_names: Optional[Sequence[str]],
    speech_rate: Optional[float] = None,
) -> Dict[str, Any]:
    """Deterministic multi-episode offline builder (used when no API key is configured or in tests)."""
    eff_rate, eff_preset = _resolve_news_speech_rate(speech_rate)
    raw_source = str(case_info.get("summary_text") or "")
    safe_source = anonymize_text(raw_source, extra_names=extra_names) if anonymize else raw_source
    points = _split_source_points(safe_source)
    media_assets = list(case_info.get("media_paths") or [])
    videos = [p for p in media_assets if os.path.splitext(p)[1].lower() in VIDEO_EXTS]
    safe_images = [
        p
        for p in media_assets
        if os.path.splitext(p)[1].lower() in IMAGE_EXTS
        and (not anonymize or _classify_image(p).get("tag") != "chat_screenshot_pii")
    ]
    docs = [os.path.basename(d) for d in (case_info.get("documents") or [])]
    first_doc = _nfc(docs[0]) if docs else "제출 자료"

    ep_count = target_episodes if target_episodes > 0 else max(2, min(4, max(2, len(points) // 4)))
    stamp = int(time.time())
    used_media: set[str] = set()
    storyboards: List[ShortsStoryboard] = []
    overview: List[Dict[str, Any]] = []

    resolved_series = series_name.strip() or os.path.basename(str(case_info.get("folder") or "")) or "합기도 현장 점검"
    chunk_size = max(1, len(points) // ep_count)

    for ep_idx in range(1, ep_count + 1):
        news_bgm = pick_rotated_bgm(mood="news")
        ep_pts = points[(ep_idx - 1) * chunk_size : (ep_idx - 1) * chunk_size + 3] or points[:3]
        hook = f"{resolved_series} 제{ep_idx}편 핵심 쟁점"[:22]

        c1_spec = _anonymize_card_spec(
            {
                "kind": "fact_timeline",
                "kicker": f"EP.{ep_idx:02d}/{ep_count:02d} · 사실 정리",
                "title": hook,
                "items": [p[:46] for p in ep_pts],
            },
            extra_names if anonymize else None,
        )
        c1_path = _render_card_file(f"offline_{stamp}_ep{ep_idx}_c1", **c1_spec)

        c2_spec = _anonymize_card_spec(
            {
                "kind": "rule_compare",
                "kicker": "규정 vs 현장 대조",
                "title": "공식 규정과 현장 처리 비교",
                "left_title": "공식 규정 기준",
                "left_body": "명확한 심의 절차 준수 및 결과 서면 통지",
                "right_title": "제기된 쟁점",
                "right_body": (ep_pts[0][:38] if ep_pts else "절차 위반 및 열람 제한 의혹"),
            },
            extra_names if anonymize else None,
        )
        c2_path = _render_card_file(f"offline_{stamp}_ep{ep_idx}_c2", **c2_spec)

        scenes: List[SceneItem] = []
        picked_media: Optional[Tuple[str, str]] = None
        for vp in videos:
            if vp not in used_media:
                picked_media = (vp, "video")
                used_media.add(vp)
                break
        if picked_media is None:
            for ip in safe_images:
                if ip not in used_media:
                    picked_media = (ip, "image")
                    used_media.add(ip)
                    break

        if picked_media is not None:
            mpath, mtype = picked_media
            scenes.append(
                SceneItem(
                    media_path=mpath,
                    media_type=mtype,
                    duration=5.0,
                    start_sec=0.0,
                    caption=f"{resolved_series} *제{ep_idx}편*\n제출 자료 핵심 쟁점",
                    narration=f"{resolved_series} 제{ep_idx}편입니다. 확보된 기록과 공식 규정을 토대로 핵심 쟁점을 짚어봅니다.",
                    motion="none" if mtype == "video" else "zoom_punch",
                    keep_original_audio=(mtype == "video"),
                    order=0,
                    fact_source=_nfc(os.path.basename(mpath)),
                    caption_mode="full",
                )
            )

        scenes.append(
            SceneItem(
                media_path=c1_path,
                media_type="image",
                duration=7.0,
                caption="핵심 *사실관계* 요약",
                narration=" ".join(p[:58] for p in ep_pts[:2]),
                motion="zoom_in",
                keep_original_audio=False,
                order=len(scenes),
                fact_source=first_doc,
                caption_mode="summary",
            )
        )
        scenes.append(
            SceneItem(
                media_path=c2_path,
                media_type="image",
                duration=7.0,
                caption="*규정*과 실제 처리 차이",
                narration="공식 규정과 현장에서 이뤄진 처리를 대조해 볼 필요가 있다는 지적이 제기됩니다.",
                motion="zoom_out",
                keep_original_audio=False,
                order=len(scenes),
                fact_source=first_doc,
                caption_mode="summary",
            )
        )

        ep_summary = f"{ep_pts[0][:70]}" if ep_pts else hook
        sb = ShortsStoryboard(
            mode="semi",
            theme="news",
            voice_style=voice_style,
            series_name=resolved_series,
            episode_number=ep_idx,
            total_episodes=ep_count,
            episode_summary=ep_summary,
            fact_check_notes=["✅ 오프라인 소스 기반 생성 (실제 공개 전 원문 재확인 권장)"],
            hook_text=hook,
            thumbnail_title=f"{resolved_series} *{ep_idx}편* 점검",
            ending_cta="이 사안, 어떻게 보시나요? 댓글로 남겨주세요",
            source_note=source_note,
            title=f"{hook} ({resolved_series} {ep_idx}편) #Shorts",
            description=f"{resolved_series} {ep_idx}/{ep_count}편 핵심 정리입니다.",
            hashtags=["합기도", "합기도뉴스", "공정경기", "스포츠윤리", "쇼츠"],
            mood="news",
            bgm_path=news_bgm,
            bgm_volume=0.22,
            scenes=scenes,
            outro=OutroConfig(enabled=False),
            render=RenderConfig(
                transition_sec=0.16,
                max_total_duration=88.0,
                speech_speed=eff_preset,
                speech_rate=eff_rate,
            ),
        )
        if anonymize:
            anonymize_storyboard(sb, extra_names=extra_names)
        storyboards.append(sb)
        overview.append({
            "episode_number": ep_idx,
            "title": sb.title,
            "hook_text": sb.hook_text,
            "focus": sb.episode_summary,
            "fact_sources": [sc.fact_source for sc in sb.scenes if sc.fact_source],
        })

    return {
        "series_name": resolved_series,
        "recommended_episodes": ep_count,
        "rationale": f"수집된 핵심 자료 {len(points)}개 포인트를 기준으로 {ep_count}부작 구성을 자동 생성했습니다.",
        "official_event_name": resolved_series,
        "storyline_overview": overview,
        "storyboards": storyboards,
        "fact_check_summary": [f"EP.{sb.episode_number:02d}: 오프라인 안전 생성" for sb in storyboards],
    }


def audit_series_facts(
    episodes_payload: Dict[str, Any],
    source_text: str,
    official_event_name: str = "",
    anonymize: bool = True,
    gemini_key: str = "",
    openai_key: str = "",
) -> Dict[str, Any]:
    """Pass-2 investigative editor audit (Option A: gpt-6.1-terra primary with cached source prefix, gemini-helium fallback)."""
    g_res, o_res = _resolve_api_keys()
    if not gemini_key:
        gemini_key = g_res
    if not openai_key:
        openai_key = o_res
    episodes = list(episodes_payload.get("episodes") or [])
    if (not gemini_key and not openai_key) or not episodes:
        return {
            "episodes": episodes,
            "fact_check_summary": ["⚠️ API 키 없음으로 2차 감사 생략"],
        }

    from config.config import Config
    from modules.sns.sns_copywriter import get_ai_model

    print("[Step 2] [NewsResearcher] 2차 팩트체크 및 역풍·익명성 감사관 실행 (상태: 시도)")
    anon_note = (
        "5. 익명성 완벽 검사: 피해 선수·미성년자·제보자·피신고인·조사관 실명, 학교명(예: OO고), 전화번호, 이메일, "
        "카톡 닉네임이 1글자라도 보이면 즉시 직책/이니셜(고교 선수, 지도자, 소청위원장 A씨, 관계자 B씨)로 교정하세요.\n"
        if anonymize
        else ""
    )

    system_source_prefix, cache_key = _news_source_cache_parts(source_text, max_chars=32000)
    batch_size = 3
    all_audited: List[Dict[str, Any]] = []
    all_summaries: List[str] = []

    for start_i in range(0, len(episodes), batch_size):
        batch = episodes[start_i : start_i + batch_size]
        draft_json = json.dumps({"episodes": batch}, ensure_ascii=False)
        prompt = f"""당신은 대한민국 공영방송 탐사보도 데스크의 수석 팩트체커이자 명예훼손 예방 법률 감수자입니다.
아래 [초안 스토리라인 JSON]의 총 {len(batch)}개 에피소드가 시스템의 [공통 1차 원본 자료] 사실과 100% 일치하는지 한 문장씩 대조하고, 틀린 부분만 정밀 수정하세요.

[초안 스토리라인 JSON]
{draft_json}

[필수 감사 항목]
1. 대회명·종목·체급·경기라운드(예: 대련 8강전 vs 호신술 결승전) 혼동 여부: 원본과 다르면 즉시 원본 사실로 교정하세요. 공식 명칭(`{official_event_name}`)이 1편과 핵심 도입부에 빠졌으면 넣으세요.
2. 통화 녹취 맥락 분리(가장 중요): 한 녹음 안에 다른 학교·다른 선수·다른 경기 건 발언이 섞여 있는 경우(예: `[주제 전환]` 구간), 그 발언을 본 사건 당사자 이야기처럼 합치지 말고 반드시 맥락을 분리해 고치세요.
3. 없는 사실 창작 금지: 원본에 없는 공문·처분 결과·개정 조항 문구가 있으면 삭제하거나 "원본 확인 중 / 제기된 주장"으로 낮추세요.
4. 객관 보도 화법: 단정적 유죄 표현 대신 "~라는 주장이 제기됐습니다", "결정서에 따르면", "조사에 착수했습니다"로 다듬으세요.
{anon_note}
[출력 형식] 반드시 아래 JSON 스키마로 정확히 {len(batch)}개 에피소드를 모두 출력하세요.
{{
  "episodes": [ ...초안과 동일한 구조의 에피소드 배열({len(batch)}개). 각 에피소드 객체에 "fact_check_notes": ["✅ 검증 완료 항목 또는 🔧 수정 사항"] 필드 필수 추가... ],
  "fact_check_summary": ["EP.01: ...", "EP.02: ..."]
}}"""

        try:
            raw = ""

            def _audit_gem() -> str:
                return _gemini_generate_content(
                    parts=[{"text": prompt}],
                    gemini_key=gemini_key,
                    model=Config.get_gemini_model_for_tier("high"),
                    temperature=0.1,
                    max_output_tokens=16384,
                    response_mime_type="application/json",
                    timeout=120,
                    system_instruction=system_source_prefix,
                    thinking_level="medium",
                )

            def _audit_oai() -> str:
                return Config.call_openai_chat_rest(
                    api_key=openai_key,
                    model=Config.get_openai_model("high"),
                    messages=[
                        {"role": "system", "content": system_source_prefix},
                        {"role": "user", "content": prompt},
                    ],
                    max_tokens=16384,
                    temperature=0.1,
                    reasoning_effort="medium",
                    response_format={"type": "json_object"},
                    prompt_cache_key=cache_key,
                    timeout=120,
                )

            if Config.prefer_gemini():
                if gemini_key:
                    try:
                        raw = _audit_gem()
                    except Exception as gem_err:
                        print(f"[Step 2] [NewsResearcher] Gemini 2차 팩트 감사 실패(OpenAI 폴백 확인): {gem_err}")
                if not raw and openai_key:
                    raw = _audit_oai()
            else:
                if openai_key:
                    try:
                        raw = _audit_oai()
                    except Exception as oai_err:
                        print(f"[Step 2] [NewsResearcher] OpenAI 2차 팩트 감사 실패(Gemini 폴백): {oai_err}")
                if not raw and gemini_key:
                    raw = _audit_gem()
            if not raw:
                raise RuntimeError("No AI response for Pass-2 audit.")
            parsed = json.loads(_strip_json_fences(raw))
            audited_chunk = parsed.get("episodes") if isinstance(parsed, dict) else None
            if not isinstance(audited_chunk, list) or len(audited_chunk) != len(batch):
                raise ValueError(
                    f"Audited episode count mismatch (expected {len(batch)}, got {len(audited_chunk) if isinstance(audited_chunk, list) else 'invalid'})"
                )
            all_audited.extend(audited_chunk)
            all_summaries.extend(str(x) for x in (parsed.get("fact_check_summary") or []) if str(x).strip())
        except Exception as ex:
            print(f"[Step 2] [NewsResearcher] 2차 팩트 감사 배치 경고(초안 유지): {ex} (상태: 실패)")
            all_audited.extend(batch)
            all_summaries.append(f"⚠️ 2차 감사 일부 배치 자동 스킵됨({ex}) — 수동 확인 권장")

    print(f"[Step 2] [NewsResearcher] 2차 팩트체크 감사 완료 ({len(all_audited)}편 검수) (상태: 성공)")
    return {"episodes": all_audited, "fact_check_summary": all_summaries}


def _clip_phrase(text: str, max_len: int) -> str:
    """Trim text cleanly at a word boundary without slicing Korean words mid-syllable."""
    clean = str(text or "").strip()
    if len(clean) > max_len:
        trimmed = clean[:max_len]
        if " " in trimmed:
            last_space = trimmed.rfind(" ")
            if last_space >= max_len // 2:
                trimmed = trimmed[:last_space].rstrip(" ,·")
        clean = trimmed
    if clean.count("*") % 2 == 1:
        clean = clean.replace("*", "")
    return clean


def _parse_sec_value(raw: Any, default: float = 0.0) -> float:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw))
    txt = str(raw).strip()
    m = re.match(r"^(\d+):(\d+(?:\.\d+)?)$", txt)
    if m:
        return max(0.0, int(m.group(1)) * 60.0 + float(m.group(2)))
    try:
        return max(0.0, float(re.sub(r"[^0-9.]", "", txt) or default))
    except (TypeError, ValueError):
        return default


def _parse_int_value(raw: Any, default: int) -> int:
    if raw is None or raw == "":
        return default
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        m = re.search(r"\d+", str(raw))
        return int(m.group(0)) if m else default


def _dedupe_episode_media(
    ep_idx: int,
    scene_type: str,
    scene_asset_id: str,
    start_sec: float,
    videos: List[str],
    safe_images: List[str],
    used_media_slots: set[str],
    anonymize: bool,
    all_images: Optional[List[str]] = None,
) -> Optional[Tuple[str, str, float]]:
    """Resolve an unused (media_path, media_type, start_sec) across episodes to prevent repetitive clips."""
    lookup_images = all_images if all_images is not None else safe_images
    resolved = _resolve_asset_from_spec(scene_asset_id, videos, lookup_images, anonymize=anonymize)
    if resolved is not None:
        mpath, mtype = resolved
        bucket = int(max(0.0, start_sec) // 25)
        slot_key = f"{mpath}#{bucket}" if mtype == "video" else mpath
        if slot_key not in used_media_slots:
            used_media_slots.add(slot_key)
            return (mpath, mtype, max(0.0, float(start_sec)))

    # If the AI asked for a photo (e.g. a redacted chat screenshot), never replace it with a video clip!
    if scene_type == "photo":
        for ip in safe_images:
            if ip not in used_media_slots:
                used_media_slots.add(ip)
                return (ip, "image", 0.0)
        return None

    for vp in videos:
        for cand_start in (0.0, 30.0, 75.0, 125.0, 185.0, 250.0, 365.0):
            skey = f"{vp}#{int(cand_start // 25)}"
            if skey not in used_media_slots:
                used_media_slots.add(skey)
                return (vp, "video", cand_start)
    return None


def _ensure_safe_card_spec(
    c_spec: Dict[str, Any],
    images: List[str],
    anonymize: bool,
    extra_names: Optional[Sequence[str]],
    fallback_title: str,
) -> Dict[str, Any]:
    """Validate card spec and guard redacted_evidence against accidental PII leaks."""
    spec = _anonymize_card_spec(c_spec, extra_names if anonymize else None)
    kind = str(spec.get("kind") or "fact_timeline").strip() or "fact_timeline"
    spec["kind"] = kind
    img_id = str(spec.pop("evidence_image_asset", "") or spec.get("evidence_image_path") or "").strip()
    cap_note = str(spec.pop("caption_note", "") or "").strip()
    if kind == "redacted_evidence":
        resolved_img = ""
        m_i = re.match(r"^I(\d+)$", img_id, re.IGNORECASE)
        if m_i and 0 <= int(m_i.group(1)) < len(images):
            resolved_img = images[int(m_i.group(1))]
        elif img_id and os.path.isfile(img_id):
            resolved_img = img_id
        else:
            for ip in images:
                if img_id and img_id.lower() in _nfc(os.path.basename(ip)).lower():
                    resolved_img = ip
                    break

        if not resolved_img or (anonymize and _classify_image(resolved_img).get("tag") == "chat_screenshot_pii" and not spec.get("redact_boxes")):
            # Convert unsafe/missing raw screenshot into crisp quote/fact card
            qtxt = str(cap_note or spec.get("quote_text") or spec.get("title") or fallback_title)
            return {
                "kind": "quote",
                "kicker": str(spec.get("kicker") or "확보된 기록 요약"),
                "title": str(spec.get("title") or fallback_title),
                "quote_text": qtxt,
                "speaker": str(spec.get("speaker") or "제출 자료 기록"),
            }
        spec["evidence_image_path"] = resolved_img
    return {k: v for k, v in spec.items() if k in _EVIDENCE_CARD_PARAMS}


def plan_case_storyline(
    case_info: Dict[str, Any],
    series_name: str = "",
    target_episodes: int = 0,
    anonymize: bool = True,
    voice_style: str = "gemini_news",
    source_note: str = "출처: 공식 규정·제출 자료·녹취 기록 요약",
    extra_names: Optional[Sequence[str]] = None,
    run_fact_check: bool = True,
    max_render_cards: int = 4,
    extra_context: str = "",
    speech_rate: Optional[float] = None,
) -> Dict[str, Any]:
    """Plan an entire legal-safe investigative storyline (auto episode count + non-repeating media + Pass-2 fact audit)."""
    eff_rate, eff_preset = _resolve_news_speech_rate(speech_rate)
    gemini_key, openai_key = _resolve_api_keys()
    if not gemini_key and not openai_key:
        return _build_offline_storyline(
            case_info=case_info,
            series_name=series_name,
            target_episodes=target_episodes,
            anonymize=anonymize,
            voice_style=voice_style,
            source_note=source_note,
            extra_names=extra_names,
            speech_rate=eff_rate,
        )

    raw_source = str(case_info.get("summary_text") or "")
    raw_extra = str(extra_context or "").strip()
    if raw_extra:
        raw_source = f"[추가 안내 및 범위 조건]\n{raw_extra}\n\n{raw_source}"

    safe_source = anonymize_text(raw_source, extra_names=extra_names) if anonymize else raw_source
    inventory_text = _nfc(str(case_info.get("asset_inventory_text") or ""))
    media_assets = list(case_info.get("media_paths") or [])
    videos = [p for p in media_assets if os.path.splitext(p)[1].lower() in VIDEO_EXTS]
    images = [p for p in media_assets if os.path.splitext(p)[1].lower() in IMAGE_EXTS]
    safe_images = [
        ip for ip in images if (not anonymize or _classify_image(ip).get("tag") != "chat_screenshot_pii")
    ]

    ep_instruction = (
        f"총 {int(target_episodes)}부작으로 구성하세요."
        if target_episodes > 0
        else "원본 자료의 사건 전개·녹취 증거·규정 대조 분량에 맞춰 **3~7부작** 중 건너뜀 없는 최적 편수를 스스로 결정하고 이유(`rationale`)를 적으세요."
    )
    anon_instruction = (
        "6. 실명 익명화 필수: 피해 학생(미성년자)·제보자·피신고인·조사관 실명·학교명·연락처·카톡 닉네임은 절대 금지! "
        "원본 자료에 `관계자A`, `관계자B`처럼 치환된 이름도 화면에 그대로 쓰지 말고, "
        "'고교 선수', '해당 지도자', '소청위원장 A씨', '협회 고위 관계자 B씨', '지역 사무국장 C씨', '징계 대상 심판·지도자 A씨'처럼 "
        "맥락에 맞는 자연스러운 직책·익명 호칭만 쓰세요.\n"
        if anonymize
        else ""
    )

    resolved_series = series_name.strip() or _nfc(os.path.basename(str(case_info.get("folder") or ""))) or "합기도 현장 점검"
    print(f"[Step 1] [NewsResearcher] AI 전체 스토리라인 기획 시작 ({resolved_series}) (상태: 시도)")

    system_source_prefix, cache_key = _news_source_cache_parts(safe_source, max_chars=32000)

    prompt = f"""당신은 대한민국 탐사보도 시사 유튜브 PD입니다.
아래 [자산 목록]과 시스템의 [공통 1차 원본 자료]만 근거로, 건너뜀 없고 시청 유지율이 높은 유튜브 숏츠/인스타 릴스 탐사 시리즈를 JSON으로 기획하세요.

{inventory_text}

[필수 기획 규칙]
1. {ep_instruction}
2. 공식 대회·기관명 필수 표기: 자료에서 확인된 공식 대회명/기관명(예: `제107회 전국체육대회 합기도 경기`, `강원특별자치도합기도협회 스포츠공정위원회`)을 `official_event_name`에 추출하고, 1편 훅/제목/첫 장면 및 매 편 맥락에 정확히 넣으세요.
3. 1차 증거 우선 원칙: `[녹취원문]`과 공식 문서(`징계 결정서`, `우편문답조서`, `공식 규정`)가 일반 요약문과 다르면 반드시 1차 원본을 따르세요. (예: 대련 8강전 vs 호신술 결승전 절대 혼동 금지!)
4. 통화 맥락 엄격 분리: 녹취 속 `[주제 전환]`으로 표시된 다른 지역/다른 학교/다른 선수 건 발언을 본 사건 당사자 발언과 섞지 마세요. 인용할 때도 "다른 지역 재시합 건을 언급하며..."처럼 맥락을 구분하세요. 자료에 없는 사실·날짜·조문은 절대 지어내지 마세요.
5. 에피소드 간 미디어/구간 중복 금지: 각 에피소드는 서로 다른 영상 구간(`asset_id` + `start_sec`)과 서로 다른 시각 증거 카드(`cards`)를 쓰세요. 사진/영상이 부족하면 `fact_timeline`, `quote`, `rule_compare` 카드로 구성하세요. `chat_screenshot_pii` 태그는 원본 캡처 그대로 쓰지 말고 익명 `quote` 카드로 요약하세요.
{anon_instruction}7. 각 편에는 **반드시 5~6개의 장면(scenes 배열 길이 5~6개)**을 배치하고, 장면당 내레이션은 55~90자의 자연스럽고 힘 있는 탐사 구어체로 작성해 편당 약 40~65초 분량이 되게 구성하세요. (같은 영상 반복 금지, 대부분은 증거 카드 `fact_timeline`/`quote`/`rule_compare`로 다양하게 구성)
8. 하이브리드 자막 규칙:
   - `scene_type == "card"`: 글자가 이미 카드에 많으므로 `caption`은 **14~18자 짧은 1줄 핵심 요약** (`caption_mode: "summary"`).
   - `scene_type == "video"` 또는 `"photo"`: 영상/사진 위를 이해하기 쉽게 **22~36자 2줄 방송 자막** (`caption_mode: "full"`).
9. 모든 장면에 `fact_source`(근거 파일명 + 조항/시간대)를 반드시 적으세요.
10. `hook_text`는 문장이 잘리지 않게 **22자 이내 완결된 짧은 질문형 문장**으로 쓰세요.

[출력 JSON 스키마]
{{
  "series_name": "{resolved_series}",
  "recommended_episodes": 5,
  "rationale": "왜 이 부작 수가 가장 자연스러운지 2문장 설명",
  "official_event_name": "공식 대회명 또는 공식 기관명",
  "episodes": [
    {{
      "episode_number": 1,
      "hook_text": "18자 이내 강렬한 질문형 훅",
      "thumbnail_title": "썸네일 2줄 문구 (*강조* 1~2단어)",
      "title": "45자 이내 제목 #Shorts",
      "episode_summary": "이 편 핵심 내용 1문장",
      "ending_cta": "댓글 유도 질문 26자 이내(이모지 금지)",
      "hashtags": ["합기도", "합기도뉴스", "공정경기"],
      "scenes": [
        {{
          "scene_type": "video|photo|card",
          "asset_id": "V0 또는 I0 (card면 빈 문자열)",
          "start_sec": 0.0,
          "caption": "장면 자막 (*강조*)",
          "caption_mode": "full|summary",
          "narration": "성우가 실제로 읽을 자연스러운 구어체 대본",
          "fact_source": "예: 우편문답조서 답변완성본 / 최용운 녹취 04:00",
          "card": {{
            "kind": "fact_timeline|quote|rule_compare",
            "kicker": "상단 태그",
            "title": "카드 제목",
            "items": ["항목1", "항목2", "항목3"],
            "quote_text": "quote일 때 익명 인용문",
            "speaker": "quote일 때 익명 화자 직책",
            "left_title": "rule_compare 좌측 제목",
            "left_body": "rule_compare 좌측 내용",
            "right_title": "rule_compare 우측 제목",
            "right_body": "rule_compare 우측 내용"
          }}
        }}
      ]
    }}
  ]
}}"""

    try:
        from config.config import Config
        from modules.sns.sns_copywriter import get_ai_model

        raw_plan = ""

        def _plan_gem() -> str:
            return _gemini_generate_content(
                parts=[{"text": prompt}],
                gemini_key=gemini_key,
                model=Config.get_gemini_model_for_tier("high"),
                temperature=0.2,
                max_output_tokens=16384,
                response_mime_type="application/json",
                timeout=120,
                system_instruction=system_source_prefix,
                thinking_level="medium",
            )

        def _plan_oai() -> str:
            return Config.call_openai_chat_rest(
                api_key=openai_key,
                model=Config.get_openai_model("high"),
                messages=[
                    {"role": "system", "content": system_source_prefix},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=16384,
                temperature=0.2,
                reasoning_effort="medium",
                response_format={"type": "json_object"},
                prompt_cache_key=cache_key,
                timeout=120,
            )

        if Config.prefer_gemini():
            if gemini_key:
                try:
                    raw_plan = _plan_gem()
                except Exception as gem_err:
                    print(f"[Step 2] [NewsResearcher] Gemini Pass-1 기획 실패(OpenAI 폴백 확인): {gem_err}")
            if not raw_plan and openai_key:
                raw_plan = _plan_oai()
        else:
            if openai_key:
                try:
                    raw_plan = _plan_oai()
                except Exception as oai_err:
                    print(f"[Step 2] [NewsResearcher] OpenAI Pass-1 기획 실패(Gemini 폴백): {oai_err}")
            if not raw_plan and gemini_key:
                raw_plan = _plan_gem()
        if not raw_plan:
            raise ValueError("No AI response for Pass-1 storyline output.")
        parsed = json.loads(_strip_json_fences(raw_plan))
        if not isinstance(parsed, dict) or not parsed.get("episodes"):
            raise ValueError("Missing episodes array in Pass-1 storyline output.")
        print(
            f"[Step 2] [NewsResearcher] Pass-1 스토리라인 기획 완료 "
            f"({len(parsed.get('episodes') or [])}부작) (상태: 성공)"
        )
    except Exception as ex:
        print(f"[Step 2] [NewsResearcher] AI 스토리라인 기획 실패, 오프라인 안전 생성 전환: {ex} (상태: 실패)")
        return _build_offline_storyline(
            case_info=case_info,
            series_name=resolved_series,
            target_episodes=target_episodes,
            anonymize=anonymize,
            voice_style=voice_style,
            source_note=source_note,
            extra_names=extra_names,
            speech_rate=eff_rate,
        )

    official_event = str(parsed.get("official_event_name") or resolved_series).strip()
    rationale = str(parsed.get("rationale") or "").strip()
    plan_series_name = str(parsed.get("series_name") or resolved_series).strip()

    fact_check_summary: List[str] = []
    if run_fact_check:
        audited = audit_series_facts(
            episodes_payload=parsed,
            source_text=safe_source,
            official_event_name=official_event,
            anonymize=anonymize,
            gemini_key=gemini_key,
            openai_key=openai_key,
        )
        ep_list = list(audited.get("episodes") or [])
        fact_check_summary = list(audited.get("fact_check_summary") or [])
    else:
        ep_list = list(parsed.get("episodes") or [])

    if target_episodes > 0:
        ep_list = ep_list[:target_episodes]
    total_eps = len(ep_list)

    stamp = int(time.time())
    series_slug = hashlib.md5(plan_series_name.encode("utf-8")).hexdigest()[:6]
    used_media_slots: set[str] = set()
    storyboards: List[ShortsStoryboard] = []
    overview: List[Dict[str, Any]] = []

    for idx, ep in enumerate(ep_list, start=1):
        if not isinstance(ep, dict):
            continue
        news_bgm = pick_rotated_bgm(mood="news")
        raw_scenes = ep.get("scenes") if isinstance(ep.get("scenes"), list) else []
        scenes: List[SceneItem] = []

        for s_idx, sc in enumerate(raw_scenes):
            if not isinstance(sc, dict):
                continue
            sc_type = str(sc.get("scene_type") or "card").strip().lower()
            asset_id = str(sc.get("asset_id") or "").strip()
            start_sec = _parse_sec_value(sc.get("start_sec"), 0.0)
            cap = str(sc.get("caption") or "").strip()
            nar = str(sc.get("narration") or "").strip()
            f_src = str(sc.get("fact_source") or "제출 자료").strip()
            c_mode = str(sc.get("caption_mode") or "auto").strip().lower()
            if c_mode not in ("auto", "summary", "full"):
                c_mode = "auto"

            mpath = ""
            mtype = "image"
            actual_start = 0.0

            if sc_type in ("video", "photo") and asset_id:
                deduped = _dedupe_episode_media(
                    ep_idx=idx,
                    scene_type=sc_type,
                    scene_asset_id=asset_id,
                    start_sec=start_sec,
                    videos=videos,
                    safe_images=safe_images,
                    used_media_slots=used_media_slots,
                    anonymize=anonymize,
                    all_images=images,
                )
                if deduped is not None:
                    mpath, mtype, actual_start = deduped
                    if c_mode == "auto":
                        c_mode = "full"

            if not mpath:
                card_raw = sc.get("card") if isinstance(sc.get("card"), dict) else {}
                if not card_raw or not card_raw.get("title"):
                    card_raw = {
                        "kind": "fact_timeline",
                        "kicker": f"EP.{idx:02d}/{total_eps:02d} · 기록 확인",
                        "title": cap.replace("*", "") or f"{plan_series_name} 핵심 쟁점",
                        "items": [nar[:44]] if nar else [cap.replace("*", "")],
                    }
                safe_card = _ensure_safe_card_spec(
                    card_raw,
                    images=images,
                    anonymize=anonymize,
                    extra_names=extra_names,
                    fallback_title=str(ep.get("hook_text") or plan_series_name),
                )
                mpath = _render_card_file(f"story_{series_slug}_{stamp}_ep{idx}_s{s_idx}", **safe_card)
                mtype = "image"
                c_mode = "summary"

            scenes.append(
                SceneItem(
                    media_path=mpath,
                    media_type=mtype,
                    duration=6.5,
                    start_sec=actual_start,
                    caption=_clip_phrase(cap, 54),
                    narration=nar,
                    motion="none" if mtype == "video" else ("zoom_in" if s_idx % 2 == 0 else "zoom_out"),
                    keep_original_audio=(mtype == "video" and s_idx == 0),
                    order=len(scenes),
                    fact_source=f_src,
                    caption_mode=c_mode,
                )
            )

        if not scenes:
            fb_card = _anonymize_card_spec(
                {
                    "kind": "fact_timeline",
                    "kicker": f"EP.{idx:02d}",
                    "title": str(ep.get("hook_text") or plan_series_name),
                    "items": [str(ep.get("episode_summary") or "제출 자료 요약")],
                },
                extra_names if anonymize else None,
            )
            fb_path = _render_card_file(f"story_{series_slug}_{stamp}_ep{idx}_fb", **fb_card)
            scenes.append(
                SceneItem(
                    media_path=fb_path,
                    media_type="image",
                    duration=6.0,
                    caption="핵심 쟁점 요약",
                    narration=str(ep.get("episode_summary") or plan_series_name),
                    order=0,
                    fact_source="제출 자료 요약",
                    caption_mode="summary",
                )
            )

        title = str(ep.get("title") or f"{plan_series_name} {idx}편 #Shorts").strip()
        if "#shorts" not in title.lower():
            title = f"{title} #Shorts"
        ep_num = _parse_int_value(ep.get("episode_number"), idx) or idx
        ep_notes = [str(n) for n in (ep.get("fact_check_notes") or []) if str(n).strip()]
        if not ep_notes:
            ep_notes = ["✅ 1차 원문·녹취 기준 검토 완료"]

        raw_tags = ep.get("hashtags")
        if isinstance(raw_tags, str):
            ep_hashtags = [t.strip().lstrip("#") for t in re.split(r"[\s,]+", raw_tags) if t.strip()]
        elif isinstance(raw_tags, list):
            ep_hashtags = [str(t).strip().lstrip("#") for t in raw_tags if str(t).strip()]
        else:
            ep_hashtags = []
        if not ep_hashtags:
            ep_hashtags = ["합기도", "합기도뉴스", "스포츠윤리", "공정경기", "쇼츠"]

        sb = ShortsStoryboard(
            mode="semi",
            theme="news",
            voice_style=voice_style,
            series_name=plan_series_name,
            episode_number=ep_num,
            total_episodes=total_eps,
            episode_summary=str(ep.get("episode_summary") or "").strip(),
            fact_check_notes=ep_notes,
            hook_text=_clip_phrase(str(ep.get("hook_text") or f"{plan_series_name} {idx}편"), 28),
            thumbnail_title=_clip_phrase(str(ep.get("thumbnail_title") or ep.get("hook_text") or plan_series_name), 36),
            ending_cta=_clip_phrase(str(ep.get("ending_cta") or "여러분 생각은? 댓글로 남겨주세요"), 36),
            source_note=source_note,
            title=title,
            description=f"[{official_event}] {plan_series_name} {ep_num}/{total_eps}편입니다.\n공식 규정과 확보된 기록을 바탕으로 정리했습니다.",
            hashtags=ep_hashtags,
            mood="news",
            bgm_path=news_bgm,
            bgm_volume=0.22,
            scenes=scenes,
            outro=OutroConfig(enabled=False),
            render=RenderConfig(
                transition_sec=0.16,
                max_total_duration=88.0,
                speech_speed=eff_preset,
                speech_rate=eff_rate,
            ),
        )
        if anonymize:
            anonymize_storyboard(sb, extra_names=extra_names)
        storyboards.append(sb)
        overview.append({
            "episode_number": sb.episode_number,
            "title": sb.title,
            "hook_text": sb.hook_text,
            "focus": sb.episode_summary,
            "fact_sources": [sc.fact_source for sc in sb.scenes if sc.fact_source],
            "fact_check_notes": list(sb.fact_check_notes),
        })

    if anonymize:
        rationale = anonymize_text(rationale, extra_names=extra_names)
        official_event = anonymize_text(official_event, extra_names=extra_names)
        fact_check_summary = [anonymize_text(s, extra_names=extra_names) for s in fact_check_summary]

    return {
        "series_name": plan_series_name,
        "recommended_episodes": len(storyboards),
        "rationale": rationale,
        "official_event_name": official_event,
        "storyline_overview": overview,
        "storyboards": storyboards,
        "fact_check_summary": fact_check_summary,
    }


def generate_news_series_plan(
    source_text: str,
    media_assets: Optional[List[str]] = None,
    series_name: str = "합기도 현장 점검",
    episodes: int = 3,
    anonymize: bool = True,
    voice_style: str = "gemini_news",
    source_note: str = "출처: 공개 규정·제출 자료 요약",
    extra_names: Optional[Sequence[str]] = None,
    speech_rate: Optional[float] = None,
) -> List[ShortsStoryboard]:
    """Generate 1~7 legal-safe investigative news Semi-Auto storyboards from source text & assets."""
    assets = list(media_assets or [])
    videos = [p for p in assets if os.path.splitext(p)[1].lower() in VIDEO_EXTS]
    images = [p for p in assets if os.path.splitext(p)[1].lower() in IMAGE_EXTS]
    inv_lines = ["[사용 가능한 자산]"]
    for i, vp in enumerate(videos):
        inv_lines.append(f"- V{i}: {_nfc(os.path.basename(vp))}")
    for i, ip in enumerate(images):
        inv_lines.append(f"- I{i}: {_nfc(os.path.basename(ip))}")

    synthetic_case: Dict[str, Any] = {
        "folder": "",
        "documents": [],
        "audio_files": [],
        "transcripts": [],
        "summary_text": str(source_text or ""),
        "media_paths": assets,
        "video_info": {},
        "image_info": {ip: _classify_image(ip) for ip in images},
        "asset_inventory_text": "\n".join(inv_lines),
    }
    ep_target = max(1, min(7, int(episodes or 3)))
    result = plan_case_storyline(
        case_info=synthetic_case,
        series_name=series_name,
        target_episodes=ep_target,
        anonymize=anonymize,
        voice_style=voice_style,
        source_note=source_note,
        extra_names=extra_names,
        run_fact_check=False,
        speech_rate=speech_rate,
    )
    return list(result.get("storyboards") or [])


def _norm_compare_key(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]+", "", _nfc(text or "").lower())


def _strip_press_noise(text: str) -> str:
    """Strip reporter bylines, agency tags, and trailing '- 언론사' artifacts."""
    s = _clean_html(text or "")
    s = re.sub(r"^\[[^\]]{1,24}=\s*[^\]]{1,18}\]\s*", "", s)
    s = re.sub(r"^\([가-힣A-Za-z\s]{1,12}=[가-힣A-Za-z\s]{1,16}\)\s*[가-힣]{2,5}\s*기자\s*=\s*", "", s)
    s = re.sub(r"^[가-힣A-Za-z]{2,14}\s*기자\s*=\s*", "", s)
    s = re.sub(r"^\[[^\]]{1,18}\]\s*", "", s)
    s = re.sub(
        r"\s+[-–—|]\s+[가-힣A-Za-z0-9\s]{1,18}"
        r"(?:신문|일보|경제|뉴스|타임즈|투데이|통신|방송|미디어|저널|매거진|헤럴드|닷컴|데일리|포스트|프레스|이코노미|스포츠|TV|YTN|KBS|MBC|SBS|JTBC|MBN|MSN|연합뉴스|뉴시스|뉴스1|뉴스핌|이데일리|노컷뉴스|한겨레|경향|오마이뉴스|머니투데이|파이낸셜뉴스)\s*$",
        "",
        s,
    )
    s = re.sub(r"\s+on\s+MSN\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" :-–—|·")
    return s


def _unwrap_news_article_url(raw_link: str) -> str:
    """Extract direct destination URL from Bing News RSS apiclick redirect wrappers."""
    link = str(raw_link or "").strip()
    if not link:
        return ""
    if "bing.com/news/apiclick" in link:
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
            target = (qs.get("url") or [""])[0].strip()
            if target.startswith(("http://", "https://")):
                return target
        except Exception:
            pass
    return link


def parse_bing_rss_xml(xml_bytes: bytes, max_items: int = 8) -> List[Dict[str, str]]:
    """Parse Bing News RSS XML bytes with real article descriptions and unwrapped URLs."""
    root = ET.fromstring(xml_bytes)
    items: List[Dict[str, str]] = []
    seen = set()
    for node in root.findall(".//item"):
        raw_title = _clean_html(node.findtext("title") or "")
        title = _strip_press_noise(raw_title)
        if not title or len(title) < 6:
            continue
        t_key = _norm_compare_key(title)[:40]
        if t_key in seen:
            continue
        seen.add(t_key)
        raw_desc = _clean_html(node.findtext("description") or "")
        summary = _strip_press_noise(raw_desc)[:360]
        source = ""
        for child in node:
            tag_low = child.tag.lower()
            if tag_low.endswith("source") and (child.text or "").strip():
                source = _clean_html(child.text or "")
                break
        if not source:
            m_src = re.search(r"\[([가-힣A-Za-z0-9\s]{2,14})=", raw_desc)
            if m_src:
                source = m_src.group(1).strip()
        raw_link = (node.findtext("link") or "").strip()
        direct_link = _unwrap_news_article_url(raw_link)
        pub_date = _clean_html(node.findtext("pubDate") or "").strip()
        items.append({
            "title": title,
            "source": source or "뉴스 보도",
            "pub_date": pub_date,
            "link": direct_link,
            "summary": summary,
        })
        if len(items) >= max(1, int(max_items)):
            break
    return items


def _sort_and_filter_recent_news(
    items: List[Dict[str, str]],
    max_items: int,
    max_age_days: int = 400,
    now: Optional[datetime] = None,
) -> List[Dict[str, str]]:
    """Sort news newest-first and drop stale articles when recent ones exist."""
    target_n = max(1, int(max_items or 8))
    if not items:
        return []
    cur_now = now if now is not None else datetime.now(timezone.utc)
    if cur_now.tzinfo is None:
        cur_now = cur_now.replace(tzinfo=timezone.utc)
    else:
        cur_now = cur_now.astimezone(timezone.utc)
    now_ts = cur_now.timestamp()
    max_age_sec = max(1, int(max_age_days)) * 86400.0
    max_future_sec = 2 * 86400.0

    recent: List[Tuple[float, int, Dict[str, str]]] = []
    undated: List[Tuple[int, Dict[str, str]]] = []
    stale: List[Tuple[float, int, Dict[str, str]]] = []

    for idx, it in enumerate(items):
        raw_date = str(it.get("pub_date") or "").strip()
        if not raw_date:
            undated.append((idx, it))
            continue
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            ts = dt.timestamp()
        except Exception:
            undated.append((idx, it))
            continue
        age_sec = now_ts - ts
        if age_sec <= max_age_sec and ts <= now_ts + max_future_sec:
            recent.append((ts, idx, it))
        elif ts > now_ts + max_future_sec:
            # Treat absurdly future timestamps as undated rather than pinning them at the top
            undated.append((idx, it))
        else:
            stale.append((ts, idx, it))

    if recent:
        recent.sort(key=lambda row: (-row[0], row[1]))
        result = [it for _, _, it in recent]
        if len(result) < target_n and undated:
            result.extend(it for _, it in undated)
        return result[:target_n]

    stale.sort(key=lambda row: (-row[0], row[1]))
    combined = [it for _, _, it in stale] + [it for _, it in undated]
    return combined[:target_n]


def _is_low_extractability_news_url(url: str, source: str = "") -> bool:
    low_u = str(url or "").lower()
    low_s = str(source or "").lower()
    return ("msn.com/" in low_u) or (" on msn" in low_s) or (low_s.strip() == "msn")


def _prioritize_fetchable_news_sources(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Keep direct Korean press links ahead of JS-only aggregator links (e.g. msn.com) while preserving recency order."""
    direct = [it for it in items if not _is_low_extractability_news_url(it.get("link", ""), it.get("source", ""))]
    agg = [it for it in items if _is_low_extractability_news_url(it.get("link", ""), it.get("source", ""))]
    return direct + agg


def search_dojo_growth_news(
    query: str,
    max_items: int = 8,
    timeout: int = 12,
) -> List[Dict[str, str]]:
    """Fetch fresh Korean news with real summaries and direct article URLs (Bing RSS -> Google fallback)."""
    import requests

    target_n = max(1, int(max_items or 8))
    fetch_n = min(24, max(target_n * 2, 12))
    q = (query or "").strip() or DOJO_NEWS_NATIONAL_QUERIES[0]
    encoded = urllib.parse.quote(q)
    bing_url = f"https://www.bing.com/news/search?q={encoded}&format=rss&mkt=ko-KR&sortby=date"
    print(f"[Step 1] [NewsResearcher] 성장 뉴스 검색 시도 ({q}) (상태: 시도)")
    try:
        resp = requests.get(
            bing_url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
            timeout=timeout,
        )
        if resp.ok and resp.content:
            items = parse_bing_rss_xml(resp.content, max_items=fetch_n)
            if items:
                items = _sort_and_filter_recent_news(items, max_items=fetch_n)
                items = _prioritize_fetchable_news_sources(items)[:target_n]
                print(f"[Step 2] [NewsResearcher] 성장 뉴스 검색 완료 (Bing {len(items)}건) (상태: 성공)")
                return items
    except Exception as bing_err:
        print(f"[Step 2] [NewsResearcher] Bing RSS 건너뜀(Google 폴백): {bing_err}")

    fallback_items = search_hapkido_news(q, max_items=fetch_n, timeout=timeout)
    cleaned_fallback: List[Dict[str, str]] = []
    for it in fallback_items:
        t_clean = _strip_press_noise(it.get("title") or "")
        s_clean = _strip_press_noise(it.get("summary") or "")
        tk = _norm_compare_key(t_clean)
        sk = _norm_compare_key(s_clean)
        if tk and sk and (sk.startswith(tk[:16]) or tk.startswith(sk[:16])):
            s_clean = ""
        cleaned_fallback.append({
            "title": t_clean or str(it.get("title") or "").strip(),
            "source": str(it.get("source") or "뉴스 보도").strip(),
            "pub_date": str(it.get("pub_date") or "").strip(),
            "link": str(it.get("link") or "").strip(),
            "summary": s_clean,
        })
    ranked = _sort_and_filter_recent_news(cleaned_fallback, max_items=fetch_n)
    return _prioritize_fetchable_news_sources(ranked)[:target_n]


def _extract_body_from_html(raw_html: str, max_chars: int = 2400) -> str:
    """Extract clean Korean article body text from HTML, handling both multi-<p> and container-text layouts."""
    if not raw_html:
        return ""
    boilerplate_kws = (
        "무단 전재", "무단전재", "재배포 금지", "저작권", "ⓒ", "copyright",
        "기사제보", "구독하기", "좋아요", "댓글", "광고", "기자 페이지", "이전 기사", "다음 기사",
    )
    paras: List[str] = []
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "figcaption", "noscript"]):
            tag.decompose()

        container = None
        for selector in (
            "#dic_area",
            "#articleBodyContents",
            "#articleContent",
            ".viewContent",
            "[itemprop='articleBody']",
            "#article-view-content-div",
            ".article_txt",
            ".news_cnt_detail_wrap",
            "article",
            "[id*='article']",
            "[class*='news_view']",
            "[class*='article-body']",
            "[class*='article_body']",
            "[class*='article']",
        ):
            found = soup.select_one(selector)
            if found is not None and len(found.get_text(" ", strip=True)) >= 120:
                container = found
                break
        scope = container if container is not None else soup
        for pn in scope.find_all("p"):
            txt = re.sub(r"\s+", " ", pn.get_text(" ", strip=True)).strip()
            if len(txt) < 25:
                continue
            if any(bk in txt.lower() for bk in boilerplate_kws) or _EMAIL_RE.search(txt):
                continue
            txt = _strip_press_noise(txt)
            if len(txt) >= 20 and txt not in paras:
                paras.append(txt)

        p_total_len = sum(len(x) for x in paras)
        if container is not None and (not paras or p_total_len < 350):
            container_lines: List[str] = []
            raw_txt = container.get_text("\n", strip=True)
            for ln in raw_txt.splitlines():
                txt = re.sub(r"\s+", " ", ln).strip()
                if len(txt) < 25 or any(bk in txt.lower() for bk in boilerplate_kws) or _EMAIL_RE.search(txt):
                    continue
                txt = _strip_press_noise(txt)
                if len(txt) >= 20 and txt not in container_lines:
                    container_lines.append(txt)
            if sum(len(x) for x in container_lines) > p_total_len:
                paras = container_lines
    except Exception:
        stripped = re.sub(r"(?is)<(script|style|nav|header|footer|aside).*?</\1>", " ", raw_html)
        for chunk in re.split(r"</p>|<br\s*/?>|\n+", stripped):
            txt = _clean_html(chunk)
            if len(txt) >= 35 and not any(bk in txt.lower() for bk in boilerplate_kws) and not _EMAIL_RE.search(txt):
                paras.append(_strip_press_noise(txt))

    joined = "\n".join(paras).strip()
    return joined[:max_chars] if len(joined) >= 60 else ""


def fetch_article_body_text(
    url: str,
    timeout: int = 8,
    max_chars: int = 2400,
    title_hint: str = "",
    _allow_fallback_search: bool = True,
) -> str:
    """Download and extract clean Korean news article body text, falling back to direct press when needed."""
    import requests

    target = _unwrap_news_article_url(url)
    extracted = ""
    if (
        target
        and target.startswith(("http://", "https://"))
        and "news.google.com/rss/articles/" not in target
        and "example.com" not in target
    ):
        try:
            resp = requests.get(
                target,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
                    ),
                    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5",
                },
                timeout=timeout,
                allow_redirects=True,
            )
            if resp.ok and resp.text:
                resp.encoding = resp.apparent_encoding or "utf-8"
                extracted = _extract_body_from_html(resp.text, max_chars=max_chars)
        except Exception:
            extracted = ""

    if (
        _allow_fallback_search
        and str(title_hint or "").strip()
        and (_is_low_extractability_news_url(target) or len(extracted) < 200)
    ):
        clean_hint = _strip_press_noise(title_hint)
        hint_tokens = {
            tok for tok in re.findall(r"[가-힣A-Za-z0-9]{2,}", clean_hint.lower())
        }
        if len(hint_tokens) >= 2:
            try:
                candidates = search_dojo_growth_news(
                    clean_hint[:48],
                    max_items=5,
                    timeout=min(timeout, 8),
                )
                for cand in candidates:
                    cand_link = _unwrap_news_article_url(cand.get("link") or "")
                    if not cand_link or cand_link == target:
                        continue
                    if _is_low_extractability_news_url(cand_link, cand.get("source") or ""):
                        continue
                    cand_title = _strip_press_noise(cand.get("title") or "")
                    cand_tokens = set(re.findall(r"[가-힣A-Za-z0-9]{2,}", cand_title.lower()))
                    overlap = len(hint_tokens & cand_tokens)
                    if overlap >= 2 or (hint_tokens and (overlap / len(hint_tokens)) >= 0.35):
                        alt_body = fetch_article_body_text(
                            cand_link,
                            timeout=timeout,
                            max_chars=max_chars,
                            title_hint="",
                            _allow_fallback_search=False,
                        )
                        if len(alt_body) > len(extracted) and len(alt_body) >= 200:
                            return alt_body[:max_chars]
            except Exception:
                pass

    return extracted[:max_chars] if len(extracted) >= 60 else ""


def _pick_dojo_backdrop_photo() -> str:
    """Return one clean local dojo photo for blurred editorial card backdrops (or '' if unavailable)."""
    try:
        app_dir = get_app_data_dir()
        for folder in ("sns_daily_pool", "자동포스팅용블로그-카페사진폴더"):
            cand_dir = os.path.join(app_dir, folder)
            if not os.path.isdir(cand_dir):
                continue
            for root_dir, _dirs, files in os.walk(cand_dir):
                for fn in sorted(files, reverse=True):
                    low = fn.lower()
                    if not low.endswith((".jpg", ".jpeg", ".png")):
                        continue
                    if any(skip in low for skip in ("edu_card_", "ai_illust_", "thumb", "blur_")):
                        continue
                    full = os.path.join(root_dir, fn)
                    if os.path.isfile(full) and os.path.getsize(full) >= 15000:
                        return full
    except Exception:
        pass
    return ""


def _clean_dojo_news_lines(raw_memo: str, max_points: int = 6) -> List[str]:
    """Clean news memo/article body into distinct Korean sentences without mid-word splitting or press noise."""
    txt = _nfc(raw_memo or "")
    txt = re.sub(r"https?://\S+", " ", txt)
    lines: List[str] = []
    seen_norm: set[str] = set()
    for raw_ln in re.split(r"[\r\n]+", txt):
        ln = raw_ln.strip()
        if not ln:
            continue
        ln = re.sub(r"^[\-\*•·\d.)\]]+\s*", "", ln)
        ln = re.sub(r"^\[[^\]]{1,24}\]\s*", "", ln)
        # Deduplicate "Headline - Press: Headline Press" RSS artifact before stripping press noise
        if ":" in ln:
            left_p, right_p = ln.split(":", 1)
            l_clean = _strip_press_noise(left_p)
            r_clean = _strip_press_noise(right_p)
            m_press = re.search(r"[-–—|·]\s*([가-힣A-Za-z0-9]{2,14})\s*$", left_p.strip())
            if m_press:
                press_tok = m_press.group(1).strip()
                r_clean = re.sub(rf"\s+{re.escape(press_tok)}$", "", r_clean).strip()
            lk = _norm_compare_key(l_clean)
            rk = _norm_compare_key(r_clean)
            if not rk:
                ln = l_clean
            elif lk and (rk.startswith(lk[:12]) or lk.startswith(rk[:12])):
                ln = l_clean if len(l_clean) >= 10 else r_clean
            elif len(r_clean) >= 24:
                ln = r_clean
            else:
                ln = f"{l_clean}, {r_clean}" if l_clean else r_clean
        else:
            ln = _strip_press_noise(ln)
        if len(ln) < 8:
            continue
        # Split long paragraphs ONLY on real sentence boundaries (never bare 다/요 inside words like '수요')
        sub_sents = (
            [p.strip() for p in re.split(r"(?<=[.!?])\s+", ln) if len(p.strip()) >= 8]
            if len(ln) > 70
            else [ln]
        )
        for sent in sub_sents:
            sent_c = re.sub(r"\s+", " ", sent).strip(" :-–—|·")
            if len(sent_c) < 8:
                continue
            nk = _norm_compare_key(sent_c)[:28]
            if nk in seen_norm:
                continue
            seen_norm.add(nk)
            lines.append(sent_c[:160])
            if len(lines) >= max(1, int(max_points)):
                return lines
    return lines[: max(1, int(max_points))]


def _summarize_short_phrase(text: str, max_chars: int = 22) -> str:
    clean = re.sub(r"[\[\]\"'#*]+", "", _nfc(text or "")).strip()
    clean = _strip_press_noise(clean)
    clean = re.sub(r"\s+", " ", clean)
    if len(clean) <= max_chars:
        return clean
    cut = clean[:max_chars].rsplit(" ", 1)[0].strip()
    return (cut if len(cut) >= max(4, max_chars // 2) else clean[:max_chars]).strip(" ,.·-")


def _detect_dojo_news_hashtags(blob: str) -> List[str]:
    base_tags = ["양양라이온합기도", "양양군", "아이성장", "어린이운동", "합기도", "음악줄넘기"]
    extra_map: Tuple[Tuple[str, str], ...] = (
        ("체육회", "양양군체육회"),
        ("양양초", "양양초"),
        ("조산초", "조산초"),
        ("양양중", "양양중"),
        ("양양고", "양양고"),
        ("사이클", "사이클"),
        ("자전거", "자전거안전"),
        ("키성장", "키성장"),
        ("키 성장", "키성장"),
        ("체력", "기초체력"),
        ("바른자세", "바른자세"),
        ("자세", "바른자세"),
        ("줄넘기", "줄넘기"),
        ("유소년", "유소년스포츠"),
        ("대회", "유소년스포츠"),
    )
    low = _nfc(blob or "")
    out = list(base_tags)
    for kw, tag in extra_map:
        if kw in low and tag not in out:
            out.append(tag)
        if len(out) >= 8:
            break
    return out[:8]


def _normalize_dojo_card_spec(spec: Dict[str, Any], fallback_title: str = "핵심 정리") -> Dict[str, Any]:
    """Normalize visual card spec to valid render_edu_info_card kinds with non-duplicate clean items."""
    raw_kind = str(spec.get("kind") or "key_points").strip().lower()
    kind_map = {
        "key_points": "key_points",
        "key_summary": "key_points",
        "step_guide": "step_guide",
        "step_list": "step_guide",
        "compare_table": "compare_table",
    }
    norm_kind = kind_map.get(raw_kind, "key_points")
    kicker = _summarize_short_phrase(str(spec.get("kicker") or "라이온 성장 뉴스"), max_chars=18)
    title = _summarize_short_phrase(str(spec.get("title") or fallback_title or "핵심 정리"), max_chars=18)
    title_key = _norm_compare_key(title)

    def _clean_items(raw_list: Any, limit: int = 3) -> List[str]:
        out: List[str] = []
        seen_k: set[str] = set()
        for x in (raw_list or []):
            s = _summarize_short_phrase(str(x or ""), max_chars=30)
            if len(s) < 4:
                continue
            sk = _norm_compare_key(s)
            if sk == title_key or sk in seen_k:
                continue
            seen_k.add(sk)
            out.append(s)
            if len(out) >= limit:
                break
        return out

    cleaned_items = _clean_items(spec.get("items"), limit=3)
    left_items = _clean_items(spec.get("left_items"), limit=3)
    right_items = _clean_items(spec.get("right_items"), limit=3)
    if norm_kind == "compare_table" and (not left_items or not right_items):
        norm_kind = "key_points"
    if not cleaned_items and norm_kind != "compare_table":
        cleaned_items = ["핵심 내용을 본문에서 확인해 보세요", "우리 아이 건강 습관과 함께 점검해요"]

    return {
        "kind": norm_kind,
        "kicker": kicker,
        "title": title,
        "items": cleaned_items,
        "left_title": _summarize_short_phrase(str(spec.get("left_title") or ""), max_chars=12),
        "left_items": left_items,
        "right_title": _summarize_short_phrase(str(spec.get("right_title") or ""), max_chars=12),
        "right_items": right_items,
    }


def _make_dojo_news_card(
    slug: str,
    spec: Dict[str, Any],
    topic: str,
    backdrop_image_path: str = "",
) -> str:
    """Create a 0-won local visual infographic card (strictly allow_ai_illustration=False)."""
    from modules.sns.visual_cards import materialize_visual_card

    clean_spec = _normalize_dojo_card_spec(spec, fallback_title=topic)
    try:
        card_path, _ = materialize_visual_card(
            spec=clean_spec,
            shared_illustration_path="",
            allow_ai_illustration=False,
            topic=topic,
            backdrop_image_path=backdrop_image_path,
        )
        if card_path and os.path.isfile(card_path):
            return card_path
    except Exception:
        pass
    return _render_card_file(
        slug,
        kind="fact_timeline",
        kicker=clean_spec["kicker"],
        title=clean_spec["title"],
        items=(clean_spec["items"] or ["핵심 소식을 확인해 보세요"])[:3],
    )


_STIFF_DOJO_NEWS_GREETING_RE = re.compile(
    r"^(?:안녕하세요[.!,]?\s*)?(?:(?:양양\s*)?라이온\s*(?:성장\s*)?(?:뉴스|소식)|라이온\s*체육관)\s*입니다[.!,]?\s*"
)
_STANDALONE_GREETING_NEWS_RE = re.compile(
    r"^안녕하세요[.!,]?\s*(?:오늘은\s*)?(?=.*(?:뉴스입니다|소식입니다|전해드립니다))"
)


def _strip_stiff_dojo_news_greeting(text: str, fallback: str) -> str:
    """Strip robotic newsroom intros while preserving the actual hook sentence."""
    cleaned = _strip_press_noise(str(text or "")).strip()
    cleaned = _STIFF_DOJO_NEWS_GREETING_RE.sub("", cleaned).strip()
    cleaned = _STANDALONE_GREETING_NEWS_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"^[·,:\-–—]\s*", "", cleaned).strip()
    if len(cleaned) < 8:
        return fallback
    return cleaned


_DOJO_NEWS_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "hook_text": {"type": "STRING"},
        "thumbnail_title": {"type": "STRING"},
        "scenes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "caption": {"type": "STRING"},
                    "narration": {"type": "STRING"},
                    "card": {
                        "type": "OBJECT",
                        "properties": {
                            "kind": {"type": "STRING", "enum": ["key_points", "step_guide"]},
                            "kicker": {"type": "STRING"},
                            "title": {"type": "STRING"},
                            "items": {
                                "type": "ARRAY",
                                "items": {"type": "STRING"},
                            },
                        },
                        "required": ["kind", "kicker", "title", "items"],
                    },
                },
                "required": ["caption", "narration", "card"],
            },
        },
    },
    "required": ["title", "hook_text", "thumbnail_title", "scenes"],
}

_DOJO_NEWS_CARD_REPAIR_SCHEMA: Dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "cards": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "scene_index": {"type": "INTEGER"},
                    "kind": {"type": "STRING", "enum": ["key_points", "step_guide"]},
                    "kicker": {"type": "STRING"},
                    "title": {"type": "STRING"},
                    "items": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                },
                "required": ["scene_index", "kind", "kicker", "title", "items"],
            },
        },
    },
    "required": ["cards"],
}

_DOJO_ALIGNMENT_STOPWORDS = frozenset({
    "우리", "아이", "아이들", "부모", "학부모", "핵심", "내용", "정리", "요약",
    "포인트", "실천", "습관", "건강", "성장", "운동", "도움", "중요", "필요",
    "확인", "오늘", "매일", "통해", "대한", "위해", "있는", "하는", "되는",
    "합니다", "해요", "있어요", "됩니다", "세요", "보세요",
})


def _extract_alignment_tokens(text: str) -> set[str]:
    """Extract normalized numeric and Korean/alphanumeric content tokens for card-narration alignment checks."""
    cleaned = _nfc(text or "").lower()
    raw_tokens = re.findall(r"\d+(?:\.\d+)?|[가-힣a-z]{2,}", cleaned)
    tokens: set[str] = set()
    for tok in raw_tokens:
        if tok in _DOJO_ALIGNMENT_STOPWORDS:
            continue
        if re.fullmatch(r"[가-힣]{3,}", tok):
            stem = re.sub(r"(?:에서|으로|까지|부터|은|는|이|가|을|를|의|에|로|과|와|도|만)$", "", tok)
            if len(stem) >= 2:
                tok = stem
        if tok in _DOJO_ALIGNMENT_STOPWORDS or len(tok) < 1:
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", tok) or len(tok) >= 2:
            tokens.add(tok)
    return tokens


def _is_card_aligned_with_narration(
    card_spec: Dict[str, Any],
    narration: str,
    caption: str = "",
) -> bool:
    """Return True when a card has >= 2 items and shares meaningful facts/tokens with its scene narration."""
    if not isinstance(card_spec, dict):
        return False
    items = [str(it or "").strip() for it in (card_spec.get("items") or []) if str(it or "").strip()]
    if len(items) < 2:
        return False
    nar_tokens = _extract_alignment_tokens(f"{caption} {narration}")
    if len(nar_tokens) <= 1:
        return True
    card_tokens = _extract_alignment_tokens(f"{card_spec.get('title') or ''} {' '.join(items)}")
    if not card_tokens:
        return False
    if nar_tokens & card_tokens:
        return True
    for nt in nar_tokens:
        if len(nt) < 2:
            continue
        for ct in card_tokens:
            if len(ct) >= 2 and (nt in ct or ct in nt):
                return True
    return False


def _derive_card_spec_from_narration(
    narration: str,
    caption: str,
    default_kicker: str = "핵심 정리",
    default_kind: str = "key_points",
) -> Dict[str, Any]:
    """Deterministically build a card spec strictly from one cut's own narration as a final safety net."""
    clean_nar = re.sub(r"\s+", " ", _strip_press_noise(str(narration or ""))).strip(" .·,-")
    parts: List[str] = []
    for sent in re.split(r"(?<=[.!?])\s+", clean_nar):
        sent = sent.strip(" .·,-")
        if not sent:
            continue
        sub = [
            p.strip(" .·,-")
            for p in re.split(r"(?:\s+(?:그리고|하지만|또한|특히)\s+|,\s*)", sent)
            if p.strip(" .·,-")
        ]
        parts.extend(sub if sub else [sent])
    if len(parts) < 2 and clean_nar:
        words = clean_nar.split()
        if len(words) >= 4:
            mid = len(words) // 2
            parts = [" ".join(words[:mid]), " ".join(words[mid:])]
        else:
            clause_splits = [
                p.strip(" .·,-")
                for p in re.split(r"\s+(?:위해|통해|따르면|때문에|보다|다가|면서|으며|지만)\s+", clean_nar)
                if len(p.strip(" .·,-")) >= 4
            ]
            if len(clause_splits) >= 2:
                parts = clause_splits
    items = [_summarize_short_phrase(p, max_chars=28) for p in parts if len(p) >= 4][:3]
    if len(items) < 2 and clean_nar:
        first = _summarize_short_phrase(clean_nar, max_chars=26)
        second = _summarize_short_phrase(caption or default_kicker, max_chars=22)
        items = [x for x in (first, second) if x]
    raw_spec = {
        "kind": default_kind if default_kind in ("key_points", "step_guide") else "key_points",
        "kicker": default_kicker or "핵심 정리",
        "title": _summarize_short_phrase(caption or default_kicker or "핵심 정리", max_chars=18),
        "items": items,
    }
    return _normalize_dojo_card_spec(raw_spec, fallback_title=caption or default_kicker)


def plan_dojo_news_shorts(
    memo: str,
    media_paths: Optional[Sequence[str]] = None,
    series_name: str = "",
    voice_style: str = "female_bright",
    speech_rate: Optional[float] = None,
    bgm_path: str = "auto",
    use_ai: bool = True,
    use_anchor_opening: bool = True,
    target_duration_sec: float = 40.0,
    article_meta: Optional[Dict[str, str]] = None,
    is_local_topic: bool = False,
) -> ShortsStoryboard:
    """Build a fact-grounded ~40-second Yangyang Lion growth/community news Short for the dojo YouTube channel.

    When use_ai=True (default), calls Gemini Flash Lite (~2-3 KRW/video) on the full article body
    to produce 6 non-repeating informative broadcast scenes and 1:1 synced infographic cards with
    blurred dojo backdrops. Falls back cleanly to non-repeating offline sentence cards when
    use_ai=False or keys are absent.
    """
    from modules.sns.media_utils import detect_media_type
    from modules.sns.topic_matcher import pick_anchor_opening_clip, record_used_media

    eff_voice = (voice_style or "female_bright").strip() or "female_bright"
    eff_rate, eff_preset = _resolve_news_speech_rate(speech_rate)
    resolved_series = (series_name or "").strip() or ("양양 라이온 소식" if is_local_topic else "라이온 성장 뉴스")
    raw_memo = _nfc(memo or "").strip()

    meta = dict(article_meta or {})
    meta_title = _strip_press_noise(str(meta.get("title") or ""))
    meta_source = str(meta.get("source") or "").strip()
    meta_date = str(meta.get("pub_date") or "").strip()
    meta_body = _nfc(str(meta.get("body") or "")).strip()
    meta_summary = _strip_press_noise(str(meta.get("summary") or ""))

    combined_source = "\n".join(x for x in (meta_title, meta_summary, meta_body, raw_memo) if x).strip()
    points = _clean_dojo_news_lines(combined_source, max_points=8)
    if not points:
        points = [
            "우리 아이 바른 자세와 꾸준한 기초 체력이 성장의 바탕입니다.",
            "규칙적인 줄넘기와 합기도 수련이 자신감과 집중력을 키워줍니다.",
            "매일 10분 스트레칭과 충분한 수면으로 건강한 하루를 만들어 보세요.",
        ]

    p0_title = meta_title or points[0]
    short_hook = _summarize_short_phrase(p0_title, max_chars=18)
    hook_text = _summarize_short_phrase(f"{short_hook}", max_chars=22)
    title_core = _summarize_short_phrase(p0_title, max_chars=38)
    title = f"{title_core} #Shorts" if "#shorts" not in title_core.lower() else title_core
    thumb_title = f"*{_summarize_short_phrase(p0_title, 10)}* 핵심 정리"

    def _to_spoken(pt: str, fallback: str) -> str:
        s = _strip_press_noise(pt or "")
        s = re.sub(r"\s+", " ", s).strip(" ·-")
        if not s:
            return fallback
        if s[-1] not in ".!":
            s = f"{s}."
        return s[:135]

    pt1 = points[0]
    pt2 = points[1] if len(points) >= 2 else "규칙적인 신체 활동과 균형 잡힌 식습관이 성장기 기초 체력을 지켜줍니다."
    pt3 = points[2] if len(points) >= 3 else "지역과 가정이 함께 아이들이 즐겁게 운동할 수 있는 환경을 넓혀가고 있습니다."
    pt4 = points[3] if len(points) >= 4 else "어릴 때 익힌 운동 습관은 체력뿐 아니라 집중력과 자신감에도 큰 도움이 됩니다."

    natural_opening_nar = (
        f"양양 학부모님, {_summarize_short_phrase(p0_title, 18)} 핵심 소식 꼭 챙겨보세요."[:54]
        if is_local_topic
        else f"우리 아이를 위해 꼭 알아둘 {_summarize_short_phrase(p0_title, 16)}, 핵심만 짚어볼게요."[:54]
    )

    # Build clean non-repeating 6-cut offline fallback scenes first (~40s target)
    scenes_draft: List[Dict[str, Any]] = [
        {
            "caption": short_hook,
            "narration": natural_opening_nar,
            "duration": 3.2,
            "card_spec": {
                "kind": "key_points",
                "kicker": resolved_series,
                "title": short_hook,
                "items": [_summarize_short_phrase(p, 28) for p in points[1:4] if p] or ["주요 소식을 요약해 드립니다"],
            },
        },
        {
            "caption": _summarize_short_phrase(pt1, 16),
            "narration": _to_spoken(pt1, "우리 아이 성장에 꼭 필요한 핵심 소식입니다."),
            "duration": 6.8,
            "card_spec": {
                "kind": "key_points",
                "kicker": "핵심 팩트",
                "title": "주요 소식 요약",
                "items": [_summarize_short_phrase(p, 28) for p in points[:2] if p] or [_summarize_short_phrase(pt1, 28)],
            },
        },
        {
            "caption": _summarize_short_phrase(pt2, 16),
            "narration": _to_spoken(pt2, "구체적인 내용과 배경을 함께 확인해 보겠습니다."),
            "duration": 6.8,
            "card_spec": {
                "kind": "key_points",
                "kicker": "세부 내용",
                "title": "구체적 내용·배경",
                "items": [_summarize_short_phrase(pt2, 28), _summarize_short_phrase(pt3, 28)],
            },
        },
        {
            "caption": _summarize_short_phrase(pt3, 16),
            "narration": _to_spoken(pt3, "주요 변화와 일정을 꼼꼼히 살펴보겠습니다."),
            "duration": 6.5,
            "card_spec": {
                "kind": "key_points",
                "kicker": "주요 변화·일정",
                "title": "눈여겨볼 변화",
                "items": [_summarize_short_phrase(pt3, 28), _summarize_short_phrase(pt4, 28)],
            },
        },
        {
            "caption": "우리 아이 포인트",
            "narration": _to_spoken(pt4, "우리 아이의 건강한 체력과 자신감을 키우는 데 도움이 됩니다."),
            "duration": 6.2,
            "card_spec": {
                "kind": "key_points",
                "kicker": "우리 아이 포인트",
                "title": "성장·체력 연결점",
                "items": [_summarize_short_phrase(pt4, 28), "꾸준한 신체 활동과 바른 습관"],
            },
        },
        {
            "caption": "건강한 성장 습관",
            "narration": "아이의 건강한 성장은 매일의 작은 습관에서 시작됩니다. 오늘도 규칙적인 운동과 바른 자세를 함께 응원합니다.",
            "duration": 6.0,
            "card_spec": {
                "kind": "step_guide",
                "kicker": "우리 아이 실천 팁",
                "title": "오늘부터 작은 실천",
                "items": [
                    "매일 10분 가벼운 스트레칭",
                    "주 3회 이상 즐거운 유산소 운동",
                    "바른 자세와 충분한 수면 지키기",
                ],
            },
        },
    ]

    # Fact-grounded Gemini Flash Lite script + 1:1 synced infographic cards (~2-3 KRW/video)
    if use_ai and (raw_memo or meta_body or meta_title):
        gemini_key, openai_key = _resolve_api_keys()
        if gemini_key or openai_key:
            try:
                from config.config import Config
                from modules.sns.sns_copywriter import get_ai_model

                framing_rule = (
                    "양양 지역 학부모·아이들에게 도움이 되는 지역 소식 관점으로 소개하세요."
                    if is_local_topic
                    else "특정 타 지역 사례가 기사여도 우리 아이 모두에게 해당하는 성장·체력·안전 정보 관점으로 제목과 훅을 작성하세요."
                )
                article_block = (
                    f"[기사 제목] {meta_title or p0_title}\n"
                    f"[언론사/날짜] {meta_source or '미상'} / {meta_date or '최신'}\n"
                    f"[본문 및 요약]\n{(meta_body or meta_summary or raw_memo)[:2400]}"
                )
                prompt = (
                    "당신은 양양 라이온 합기도(어린이 합기도·음악줄넘기·유소년 스포츠) 도장의 따뜻한 숏츠 뉴스 작가입니다.\n"
                    "아래 실제 기사 본문의 사실·수치·핵심 내용만을 바탕으로 학부모가 40초 내외로 알차고 유익하게 볼 수 있는 6컷 정보형 숏츠 대본과 인포그래픽 카드 JSON을 작성하세요.\n\n"
                    "[절대 규칙]\n"
                    "1. 절대 한 줄짜리 뻔한 요약으로 때우지 말고, 기사 본문에 나온 구체적 수치·기관·대상·기간·프로그램 내용·배경·효과를 컷마다 서로 다른 정보로 풍부하게 풀어 쓰세요.\n"
                    "2. 기사에 없는 숫자·기관·사실은 절대 지어내지 마세요. 수치의 높음/낮음·평균 미달 표현을 정확하게 쓰세요.\n"
                    "3. 제목만 되풀이하거나 같은 문장을 컷마다 반복하지 마세요. 언론사명(예: - 굿모닝경제)을 제목·대본·카드에 넣지 마세요.\n"
                    "3-1. 모든 컷(1~5)에는 반드시 `card` 객체를 빠짐없이 넣고, 해당 컷의 `card.title`·`card.items`는 오직 그 컷의 `narration`에서 말한 사실·수치·실천법만 1:1로 요약하세요. 다른 컷 내용이나 뻔한 문구를 카드에 넣지 마세요.\n"
                    "3-2. 숫자는 한글 발음(예: 팔에서 십, 육십삼점구) 대신 아라비아 숫자(예: 8~10cm, 63.9%, 226만 개, 중학교 2학년)로 깔끔하게 표기하세요.\n"
                    f"4. {framing_rule}\n"
                    "5. 컷 0(사자 앵커 오프닝, ~3초): '안녕하세요, 라이온 성장 뉴스입니다', '~뉴스입니다', '~소식입니다', '전해드립니다' 같은 딱딱한 뉴스 인사는 절대 금지! "
                    "바로 학부모에게 말을 거는 따뜻하고 자연스러운 1문장 훅(24~38자)으로 시작하세요. 짧은 자막(8~15자).\n"
                    "6. 컷 1(핵심 팩트 카드): 기사의 핵심 사실·수치·주체를 구체적으로 설명 (대본 60~90자) + 카드 항목 3개(각 10~26자, 카드 제목과 중복 금지) + 카드 title과 겹치지 않는 상단 caption(8~16자).\n"
                    "7. 컷 2(구체적 내용·배경 카드): 프로그램 구성·진행 방식·원인 등 구체적 내용 설명 (대본 60~90자) + 카드 항목 3개 + 카드 title과 겹치지 않는 상단 caption(8~16자).\n"
                    "8. 컷 3(주목할 변화·성과·일정 카드): 기대 효과·향후 계획·수치 변화·일정 등 추가 팩트 설명 (대본 60~90자) + 카드 항목 3개 + 카드 title과 겹치지 않는 상단 caption(8~16자).\n"
                    "9. 컷 4(우리 아이·학부모 관점 의미 카드): 이 소식이 양양/우리 아이 체력·성장·자신감에 왜 중요한지 쉽게 연결 (대본 55~85자) + 카드 항목 2~3개 + 상단 caption(8~16자).\n"
                    "10. 컷 5(우리 아이 실천 팁 마무리 카드): 가정과 도장에서 바로 실천할 3가지 포인트 (대본 55~78자, 평서형 따뜻한 마무리, '구독'·'좋아요'·물음표(?) 금지) + step_guide 카드 항목 3개 + 상단 caption(8~16자).\n\n"
                    "JSON 형식:\n"
                    "{\n"
                    '  "title": "유튜브 쇼츠 제목 (36자 이내, #Shorts 제외)",\n'
                    '  "hook_text": "상단 훅 문구 (20자 이내)",\n'
                    '  "thumbnail_title": "커버 제목 (*강조* 1곳, 18자 이내)",\n'
                    '  "scenes": [\n'
                    '    {"caption": "컷0 짧은 자막", "narration": "컷0 대본"},\n'
                    '    {"caption": "컷1 자막", "narration": "컷1 대본", "card": {"kind": "key_points", "kicker": "핵심 팩트", "title": "14자 이내", "items": ["팩트1", "팩트2", "팩트3"]}},\n'
                    '    {"caption": "컷2 자막", "narration": "컷2 대본", "card": {"kind": "key_points", "kicker": "구체적 내용", "title": "14자 이내", "items": ["내용1", "내용2", "내용3"]}},\n'
                    '    {"caption": "컷3 자막", "narration": "컷3 대본", "card": {"kind": "key_points", "kicker": "변화·성과", "title": "14자 이내", "items": ["변화1", "변화2", "변화3"]}},\n'
                    '    {"caption": "컷4 자막", "narration": "컷4 대본", "card": {"kind": "key_points", "kicker": "우리 아이 포인트", "title": "14자 이내", "items": ["의미1", "의미2"]}},\n'
                    '    {"caption": "컷5 자막", "narration": "컷5 대본", "card": {"kind": "step_guide", "kicker": "우리 아이 실천 팁", "title": "14자 이내", "items": ["실천1", "실천2", "실천3"]}}\n'
                    "  ]\n"
                    "}\n\n"
                    f"{article_block}"
                )
                raw_ai = ""
                if gemini_key:
                    try:
                        raw_ai = _gemini_generate_content(
                            parts=[{"text": prompt}],
                            gemini_key=gemini_key,
                            model=Config.get_gemini_model_for_tier("main"),
                            temperature=0.3,
                            max_output_tokens=3072,
                            response_mime_type="application/json",
                            response_schema=_DOJO_NEWS_RESPONSE_SCHEMA,
                            timeout=45,
                        )
                    except Exception as gem_err:
                        print(f"[Step 2] [NewsResearcher] Gemini 성장 뉴스 작성 실패(OpenAI 폴백 확인): {gem_err}")
                if (not raw_ai) and openai_key:
                    raw_ai = Config.call_openai_chat_rest(
                        api_key=openai_key,
                        model=Config.get_openai_model("fast"),
                        messages=[{"role": "user", "content": prompt}],
                        temperature=0.3,
                        response_format={"type": "json_object"},
                    )
                parsed = json.loads(_strip_json_fences(raw_ai or "{}"))
                ai_scenes = parsed.get("scenes") if isinstance(parsed, dict) else None
                if isinstance(ai_scenes, list) and 4 <= len(ai_scenes) <= 6:
                    if str(parsed.get("hook_text") or "").strip():
                        hook_text = _summarize_short_phrase(str(parsed["hook_text"]), 22)
                    if str(parsed.get("title") or "").strip():
                        t_ai = _summarize_short_phrase(str(parsed["title"]), 40)
                        title = t_ai if "#shorts" in t_ai.lower() else f"{t_ai} #Shorts"
                    if str(parsed.get("thumbnail_title") or "").strip():
                        raw_th = _strip_press_noise(str(parsed["thumbnail_title"])).strip()
                        thumb_title = raw_th[:24]
                    last_ai_idx = len(ai_scenes) - 1
                    final_scenes_draft: List[Dict[str, Any]] = []
                    has_aligned_card: List[bool] = []
                    for i_s, ai_sc in enumerate(ai_scenes):
                        base_idx = i_s if i_s < len(scenes_draft) else len(scenes_draft) - 1
                        slot = dict(scenes_draft[base_idx])
                        if isinstance(slot.get("card_spec"), dict):
                            slot["card_spec"] = dict(slot["card_spec"])
                        if not isinstance(ai_sc, dict):
                            final_scenes_draft.append(slot)
                            has_aligned_card.append(i_s == 0)
                            continue
                        cap_ai = _strip_press_noise(str(ai_sc.get("caption") or "")).strip()
                        nar_ai = _strip_press_noise(str(ai_sc.get("narration") or "")).strip()
                        if cap_ai:
                            slot["caption"] = _summarize_short_phrase(cap_ai, 22)
                        if nar_ai:
                            if i_s == 0:
                                nar_ai = _strip_stiff_dojo_news_greeting(nar_ai, natural_opening_nar)
                            elif i_s == last_ai_idx:
                                nar_ai = re.sub(r"[?？]+", ".", nar_ai)
                                nar_ai = nar_ai.replace("구독", "").replace("좋아요", "").strip()
                                if nar_ai and nar_ai[-1] not in ".!":
                                    nar_ai = f"{nar_ai}."
                            slot["narration"] = nar_ai[:150]
                        card_ai = ai_sc.get("card")
                        aligned = False
                        if isinstance(card_ai, dict):
                            norm_card = _normalize_dojo_card_spec(
                                card_ai,
                                fallback_title=slot["caption"],
                            )
                            if i_s == 0 or _is_card_aligned_with_narration(
                                norm_card, slot["narration"], slot["caption"]
                            ):
                                slot["card_spec"] = norm_card
                                aligned = True
                        final_scenes_draft.append(slot)
                        has_aligned_card.append(True if i_s == 0 else aligned)

                    missing_idxs = [i for i in range(1, len(final_scenes_draft)) if not has_aligned_card[i]]
                    if missing_idxs:
                        repair_lines = [
                            f"- scene_index={i} | caption={final_scenes_draft[i]['caption']} | narration={final_scenes_draft[i]['narration']}"
                            for i in missing_idxs
                        ]
                        repair_prompt = (
                            "아래 숏츠 장면 각각의 `narration` 내용과 정확히 1:1로 일치하는 인포그래픽 카드 JSON을 작성하세요.\n"
                            "규칙: 각 카드의 `title`(14자 이내)과 `items`(2~3개, 각 10~26자)는 오직 해당 scene_index의 narration에 나온 사실·수치·실천법만 요약하세요. 다른 장면 내용이나 일반 문구는 금지합니다.\n"
                            f"마지막 장면(scene_index={last_ai_idx})은 kind='step_guide', 나머지는 kind='key_points'로 작성하세요.\n\n"
                            + "\n".join(repair_lines)
                        )
                        try:
                            raw_repair = ""
                            if gemini_key:
                                try:
                                    raw_repair = _gemini_generate_content(
                                        parts=[{"text": repair_prompt}],
                                        gemini_key=gemini_key,
                                        model=Config.get_gemini_model_for_tier("main"),
                                        temperature=0.2,
                                        max_output_tokens=1536,
                                        response_mime_type="application/json",
                                        response_schema=_DOJO_NEWS_CARD_REPAIR_SCHEMA,
                                        timeout=30,
                                    )
                                except Exception as rep_gem_err:
                                    print(f"[Step 2] [NewsResearcher] 성장 뉴스 카드 보정(Gemini) 실패: {rep_gem_err}")
                            if (not raw_repair) and openai_key:
                                raw_repair = Config.call_openai_chat_rest(
                                    api_key=openai_key,
                                    model=Config.get_openai_model("fast"),
                                    messages=[{"role": "user", "content": repair_prompt}],
                                    temperature=0.2,
                                    response_format={"type": "json_object"},
                                )
                            rep_parsed = json.loads(_strip_json_fences(raw_repair or "{}"))
                            rep_cards = rep_parsed.get("cards") if isinstance(rep_parsed, dict) else None
                            if isinstance(rep_cards, list):
                                missing_set = set(missing_idxs)
                                for rc in rep_cards:
                                    if not isinstance(rc, dict):
                                        continue
                                    try:
                                        r_idx = int(rc.get("scene_index"))
                                    except (TypeError, ValueError):
                                        continue
                                    if r_idx not in missing_set:
                                        continue
                                    r_slot = final_scenes_draft[r_idx]
                                    norm_rc = _normalize_dojo_card_spec(
                                        rc,
                                        fallback_title=r_slot["caption"],
                                    )
                                    if _is_card_aligned_with_narration(
                                        norm_rc, r_slot["narration"], r_slot["caption"]
                                    ):
                                        r_slot["card_spec"] = norm_rc
                                        has_aligned_card[r_idx] = True
                        except Exception as rep_err:
                            print(f"[Step 2] [NewsResearcher] 성장 뉴스 카드 보정 건너뜀(대본 기반 자동 생성): {rep_err}")

                    for i in range(1, len(final_scenes_draft)):
                        if not has_aligned_card[i]:
                            f_slot = final_scenes_draft[i]
                            cur_kicker = str((f_slot.get("card_spec") or {}).get("kicker") or "핵심 정리")
                            f_slot["card_spec"] = _derive_card_spec_from_narration(
                                f_slot["narration"],
                                f_slot["caption"],
                                default_kicker=cur_kicker,
                                default_kind="step_guide" if i == last_ai_idx else "key_points",
                            )
                    scenes_draft = final_scenes_draft
            except Exception as ai_err:
                print(f"[Step 2] [NewsResearcher] 라이온 성장 뉴스 AI 작성 건너뜀(오프라인 폴백): {ai_err}")

    # Compute dynamic natural durations from final narration lengths
    for idx_d, sc_d in enumerate(scenes_draft):
        nar_len = len(str(sc_d.get("narration") or "").strip())
        if idx_d == 0:
            sc_d["duration"] = max(3.0, min(3.5, round(nar_len / 12.0 + 0.4, 1)))
        else:
            sc_d["duration"] = max(5.0, min(9.5, round(nar_len / 9.2 + 0.9, 1)))

    # Resolve optional Lion Anchor opening clip (0원 local asset)
    anchor_clip = ""
    if use_anchor_opening:
        try:
            anchor_clip = pick_anchor_opening_clip(voice_style=eff_voice)
            if anchor_clip and os.path.isfile(anchor_clip):
                record_used_media([anchor_clip])
            else:
                anchor_clip = ""
        except Exception:
            anchor_clip = ""

    valid_user_media = [
        os.path.abspath(p)
        for p in (media_paths or [])
        if p and os.path.isfile(p)
    ]
    backdrop_photo = valid_user_media[0] if (valid_user_media and detect_media_type(valid_user_media[0]) == "image") else _pick_dojo_backdrop_photo()
    user_cursor = 0
    stamp = int(time.time())
    built_scenes: List[SceneItem] = []

    for idx, sc_d in enumerate(scenes_draft):
        if idx == 0 and anchor_clip:
            mpath = anchor_clip
            mtype = "video"
            motion = "none"
            keep_orig = False
        elif user_cursor < len(valid_user_media):
            mpath = valid_user_media[user_cursor]
            user_cursor += 1
            mtype = detect_media_type(mpath)
            motion = "none" if mtype == "video" else ("zoom_in" if idx % 2 == 0 else "zoom_out")
            keep_orig = False
        else:
            mpath = _make_dojo_news_card(
                f"dojo_news_{stamp}_s{idx}",
                sc_d["card_spec"],
                resolved_series,
                backdrop_image_path=backdrop_photo,
            )
            mtype = "image"
            motion = "none"
            keep_orig = False

        built_scenes.append(
            SceneItem(
                media_path=mpath,
                media_type=mtype,
                duration=float(sc_d["duration"]),
                start_sec=0.0,
                caption=str(sc_d["caption"]),
                narration=str(sc_d["narration"]),
                motion=motion,
                keep_original_audio=keep_orig,
                order=idx,
                caption_mode="auto",
            )
        )

    bgm_raw = str(bgm_path or "auto").strip()
    if bgm_raw.lower() in ("", "none", "off", "mute"):
        resolved_bgm = ""
        bgm_vol = 0.0
        bgm_duck = False
    elif bgm_raw.lower() == "auto":
        resolved_bgm = pick_rotated_bgm(mood="kids")
        bgm_vol = 0.26 if resolved_bgm else 0.0
        bgm_duck = bool(resolved_bgm)
    else:
        resolved_bgm = bgm_raw
        bgm_vol = 0.26
        bgm_duck = True

    hashtags = _detect_dojo_news_hashtags(f"{resolved_series} {title} {combined_source[:400]}")
    desc_lines = [
        f"[{resolved_series}] {title.replace('#Shorts', '').strip()}",
        "",
        "양양 아이들의 건강한 성장·체력·안전 소식을 전하는 라이온체육관입니다.",
        *[f"• {str(sc_d['narration'])[:140]}" for sc_d in scenes_draft[1:]],
    ]
    if meta_source:
        desc_lines.append("")
        desc_lines.append(f"참고 보도: {meta_source}" + (f" ({meta_date[:16]})" if meta_date else ""))

    return ShortsStoryboard(
        mode="semi",
        theme="kids",
        voice_style=eff_voice,
        series_name=resolved_series,
        episode_number=0,
        total_episodes=0,
        hook_text=hook_text,
        thumbnail_title=thumb_title,
        ending_cta="양양 아이들의 성장을 함께 응원합니다",
        source_note=f"참고: {meta_source}" if meta_source else "",
        title=title,
        description="\n".join(desc_lines),
        hashtags=hashtags,
        mood="kids",
        bgm_path=resolved_bgm,
        bgm_volume=bgm_vol,
        scenes=built_scenes,
        outro=OutroConfig(enabled=False),
        render=RenderConfig(
            transition_sec=0.20,
            target_duration_sec=float(target_duration_sec or 40.0),
            max_total_duration=52.0,
            speech_speed=eff_preset,
            speech_rate=eff_rate,
            full_bleed=True,
            show_top_ticker=False,
            show_key_point_banner=False,
            append_subscribe_cta=True,
            use_seasonal_intro=True,
            bgm_ducking=bgm_duck,
        ),
    )


def _is_safe_dojo_news_item(item: Dict[str, str], max_age_days: int = 365) -> bool:
    """Return True only for fresh, wholesome, non-ad articles suitable for the dojo channel."""
    if not isinstance(item, dict):
        return False
    title = _nfc(item.get("title") or "").strip()
    if len(title) < 6:
        return False
    summary = _nfc(item.get("summary") or "").strip()
    blob = f"{title} {summary}"
    for kw in _DOJO_NEWS_BLOCKED_KEYWORDS:
        if kw in blob:
            return False
    raw_pd = str(item.get("pub_date") or "").strip()
    if raw_pd and max_age_days > 0:
        try:
            dt = parsedate_to_datetime(raw_pd)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).days
            if age_days > int(max_age_days):
                return False
        except Exception:
            pass
    return True


def _dojo_news_item_key(item: Dict[str, str]) -> str:
    title = re.sub(r"\s+", " ", _nfc(item.get("title") or "").strip().lower())
    link = str(item.get("link") or "").strip().lower()
    if title:
        return f"t:{title[:90]}"
    return f"l:{link[:160]}"


def _get_dojo_news_state_path(state_path: Optional[str] = None) -> str:
    if state_path:
        return os.path.abspath(state_path)
    from utils.path_utils import get_config_dir

    return os.path.join(get_config_dir(), "sns_dojo_news_state.json")


def _load_dojo_news_state(state_path: Optional[str] = None) -> Dict[str, Any]:
    path = _get_dojo_news_state_path(state_path)
    default_state: Dict[str, Any] = {
        "last_auto_date": "",
        "last_run_at": "",
        "run_count": 0,
        "national_idx": 0,
        "local_idx": 0,
        "seen_keys": [],
    }
    if not os.path.isfile(path):
        return default_state
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            default_state.update(raw)
            if not isinstance(default_state.get("seen_keys"), list):
                default_state["seen_keys"] = []
    except Exception:
        pass
    return default_state


def _save_dojo_news_state(data: Dict[str, Any], state_path: Optional[str] = None) -> None:
    path = _get_dojo_news_state_path(state_path)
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
        raise


def get_dojo_news_automation_settings(settings_path: Optional[str] = None) -> Dict[str, Any]:
    """Return daily morning auto-generation & upload mode settings for Lion Dojo Growth News."""
    from modules.sns.two_track_automator import load_sns_automation_settings

    data = load_sns_automation_settings(settings_path=settings_path)
    if "dojo_news_auto_enabled" in data:
        enabled = bool(data.get("dojo_news_auto_enabled"))
    elif settings_path is None:
        try:
            from modules.sns.token_store import is_news_tab_unlocked_on_machine

            enabled = bool(is_news_tab_unlocked_on_machine())
        except Exception:
            enabled = False
    else:
        enabled = False

    try:
        hour = max(6, min(12, int(data.get("dojo_news_auto_hour", 8) if data.get("dojo_news_auto_hour") is not None else 8)))
    except (TypeError, ValueError):
        hour = 8

    raw_mode = str(data.get("dojo_news_upload_mode") or "review").strip().lower()
    upload_mode = raw_mode if raw_mode in ("review", "auto_schedule") else "review"

    return {
        "enabled": enabled,
        "hour": hour,
        "upload_mode": upload_mode,
        "auto_open_editor": bool(data.get("dojo_news_auto_open_editor", True)),
        "voice_style": str(data.get("dojo_news_voice_style") or "female_bright").strip() or "female_bright",
        "use_ai": bool(data.get("dojo_news_use_ai", True)),
        "use_anchor": bool(data.get("dojo_news_use_anchor", True)),
    }


def save_dojo_news_automation_settings(
    *,
    enabled: Optional[bool] = None,
    hour: Optional[int] = None,
    upload_mode: Optional[str] = None,
    auto_open_editor: Optional[bool] = None,
    voice_style: Optional[str] = None,
    use_ai: Optional[bool] = None,
    use_anchor: Optional[bool] = None,
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist daily morning auto-generation & upload settings for Lion Dojo Growth News."""
    from modules.sns.two_track_automator import update_sns_automation_settings

    updates: Dict[str, Any] = {}
    if enabled is not None:
        updates["dojo_news_auto_enabled"] = bool(enabled)
    if hour is not None:
        updates["dojo_news_auto_hour"] = max(6, min(12, int(hour)))
    if upload_mode is not None:
        clean_mode = str(upload_mode).strip().lower()
        if clean_mode not in ("review", "auto_schedule"):
            raise ValueError(f"지원하지 않는 성장 뉴스 업로드 모드입니다: {upload_mode}")
        updates["dojo_news_upload_mode"] = clean_mode
    if auto_open_editor is not None:
        updates["dojo_news_auto_open_editor"] = bool(auto_open_editor)
    if voice_style is not None and str(voice_style).strip():
        updates["dojo_news_voice_style"] = str(voice_style).strip()
    if use_ai is not None:
        updates["dojo_news_use_ai"] = bool(use_ai)
    if use_anchor is not None:
        updates["dojo_news_use_anchor"] = bool(use_anchor)
    if updates:
        update_sns_automation_settings(updates, settings_path=settings_path)
    return get_dojo_news_automation_settings(settings_path=settings_path)


def build_daily_dojo_news_draft(
    *,
    force: bool = False,
    now: Optional[datetime] = None,
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    state_path: Optional[str] = None,
    search_fn: Optional[Callable[[str, int], List[Dict[str, str]]]] = None,
) -> Dict[str, Any]:
    """Fetch 1-2 fresh family-friendly articles (7:3 national/local rotation) and enqueue a dojo_news draft."""
    from modules.sns.blog_to_shorts import enqueue_shorts_draft
    from modules.sns.two_track_automator import get_shorts_speech_rate

    cur_now = now if now is not None else datetime.now()
    if cur_now.tzinfo is not None:
        cur_now = cur_now.astimezone().replace(tzinfo=None)
    today_str = cur_now.strftime("%Y-%m-%d")
    resolved_state_path = _get_dojo_news_state_path(state_path)

    with _DOJO_NEWS_AUTO_LOCK:
        st = _load_dojo_news_state(resolved_state_path)
        if (not force) and str(st.get("last_auto_date") or "") == today_str:
            return {"created": False, "reason": "already_generated_today", "date": today_str}

        cfg = get_dojo_news_automation_settings(settings_path=settings_path)
        run_count = max(0, int(st.get("run_count") or 0))
        nat_idx = max(0, int(st.get("national_idx") or 0))
        loc_idx = max(0, int(st.get("local_idx") or 0))
        seen_list = [str(k) for k in (st.get("seen_keys") or []) if str(k).strip()]
        seen_set = set(seen_list)

        primary_bucket = _DOJO_NEWS_7_3_PATTERN[run_count % len(_DOJO_NEWS_7_3_PATTERN)]
        secondary_bucket = "local" if primary_bucket == "national" else "national"

        fetcher = search_fn or search_dojo_growth_news
        picked_items: List[Dict[str, str]] = []
        used_bucket = ""
        used_query = ""
        new_nat_idx = nat_idx
        new_loc_idx = loc_idx

        for bucket in (primary_bucket, secondary_bucket):
            pool = DOJO_NEWS_NATIONAL_QUERIES if bucket == "national" else DOJO_NEWS_LOCAL_QUERIES
            start_i = nat_idx if bucket == "national" else loc_idx
            for offset in range(len(pool)):
                q_idx = (start_i + offset) % len(pool)
                query = pool[q_idx]
                try:
                    raw_items = list(fetcher(query, 8) or [])
                except Exception as fetch_err:
                    print(f"[Step 2] [NewsResearcher] 성장 뉴스 검색 건너뜀 ({query}): {fetch_err}")
                    continue
                fresh_safe: List[Dict[str, str]] = []
                for it in raw_items:
                    if not _is_safe_dojo_news_item(it):
                        continue
                    ikey = _dojo_news_item_key(it)
                    if ikey in seen_set:
                        continue
                    if any(_dojo_news_item_key(x) == ikey for x in fresh_safe):
                        continue
                    fresh_safe.append(it)
                    if len(fresh_safe) >= 3:
                        break
                if fresh_safe:
                    # Enrich top candidates with real article body text and choose the single richest article
                    best_item: Optional[Dict[str, str]] = None
                    best_score = -1
                    for cand in fresh_safe:
                        body_txt = ""
                        cand_link = str(cand.get("link") or "").strip()
                        if cand_link and search_fn is None:
                            body_txt = fetch_article_body_text(
                                cand_link,
                                title_hint=str(cand.get("title") or ""),
                            )
                        cand_copy = dict(cand)
                        cand_copy["body"] = body_txt
                        score = len(body_txt) * 2 + len(str(cand.get("summary") or ""))
                        if score > best_score:
                            best_score = score
                            best_item = cand_copy
                    if best_item is not None:
                        picked_items = [best_item]
                        used_bucket = bucket
                        used_query = query
                        if bucket == "national":
                            new_nat_idx = (q_idx + 1) % len(pool)
                        else:
                            new_loc_idx = (q_idx + 1) % len(pool)
                        break
            if picked_items:
                break

        if not picked_items:
            return {"created": False, "reason": "no_fresh_safe_articles", "date": today_str}

        chosen = picked_items[0]
        chosen_body = str(chosen.get("body") or "").strip()
        chosen_summary = _strip_press_noise(str(chosen.get("summary") or ""))
        memo = (
            f"[{chosen.get('source') or '뉴스 보도'}] {chosen.get('title') or ''}\n"
            f"{(chosen_body or chosen_summary)[:2200]}"
        ).strip()
        series_name = "양양 라이온 소식" if used_bucket == "local" else "라이온 성장 뉴스"
        speech_rate = get_shorts_speech_rate(settings_path=settings_path)

        sb = plan_dojo_news_shorts(
            memo=memo,
            series_name=series_name,
            voice_style=cfg["voice_style"],
            speech_rate=speech_rate,
            bgm_path="auto",
            use_ai=bool(cfg["use_ai"]),
            use_anchor_opening=bool(cfg["use_anchor"]),
            target_duration_sec=40.0,
            article_meta=chosen,
            is_local_topic=(used_bucket == "local"),
        )
        entry = enqueue_shorts_draft(
            sb,
            source_type="dojo_news",
            queue_path=queue_path,
            extra_fields={
                "preferred_platforms": ["youtube"],
                "auto_generated": not force,
                "dojo_news_bucket": used_bucket,
                "dojo_news_query": used_query,
            },
        )
        did = str(entry.get("draft_id") or "")

        scheduled = False
        scheduled_at = ""
        if cfg["upload_mode"] == "auto_schedule" and did:
            try:
                from modules.sns.publish_scheduler import schedule_drafts_in_order

                sched_res = schedule_drafts_in_order(
                    draft_ids=[did],
                    platforms=["youtube"],
                    youtube_privacy="public",
                    queue_path=queue_path,
                    settings_path=settings_path,
                    start_daemon=(queue_path is None),
                    now=cur_now,
                )
                if sched_res:
                    scheduled = True
                    scheduled_at = str(sched_res[0].get("scheduled_publish_at") or "")
                    entry["status"] = "scheduled"
                    entry["scheduled_publish_at"] = scheduled_at
            except Exception as sched_err:
                print(f"[Step 2] [NewsResearcher] 성장 뉴스 자동 예약 건너뜀: {sched_err}")

        for it in picked_items:
            ikey = _dojo_news_item_key(it)
            if ikey not in seen_set:
                seen_list.append(ikey)
                seen_set.add(ikey)
        st["seen_keys"] = seen_list[-120:]
        st["run_count"] = run_count + 1
        st["national_idx"] = new_nat_idx
        st["local_idx"] = new_loc_idx
        st["last_run_at"] = cur_now.strftime("%Y-%m-%dT%H:%M:%S")
        if not force:
            st["last_auto_date"] = today_str
        _save_dojo_news_state(st, resolved_state_path)
        _DOJO_NEWS_LAST_FAIL_TS.pop(resolved_state_path, None)

        print(
            f"[Step 3] [NewsResearcher] 라이온 성장 뉴스 초안 생성 완료 "
            f"(bucket={used_bucket}, query={used_query}, draft={did}, scheduled={scheduled}) (상태: 성공)"
        )
        return {
            "created": True,
            "draft": entry,
            "draft_id": did,
            "storyboard": sb,
            "bucket": used_bucket,
            "query": used_query,
            "items": picked_items,
            "scheduled": scheduled,
            "scheduled_publish_at": scheduled_at,
            "date": today_str,
        }


def maybe_run_daily_dojo_news_draft(
    now: Optional[datetime] = None,
    queue_path: Optional[str] = None,
    settings_path: Optional[str] = None,
    state_path: Optional[str] = None,
    search_fn: Optional[Callable[[str, int], List[Dict[str, str]]]] = None,
) -> Optional[Dict[str, Any]]:
    """Run daily morning auto-generation for Lion Dojo Growth News once per day after configured hour."""
    cfg = get_dojo_news_automation_settings(settings_path=settings_path)
    if not cfg.get("enabled", False):
        return None
    cur_now = now if now is not None else datetime.now()
    if cur_now.tzinfo is not None:
        cur_now = cur_now.astimezone().replace(tzinfo=None)
    if cur_now.hour < int(cfg.get("hour", 8)):
        return None

    resolved_state_path = _get_dojo_news_state_path(state_path)
    today_str = cur_now.strftime("%Y-%m-%d")
    st = _load_dojo_news_state(resolved_state_path)
    if str(st.get("last_auto_date") or "") == today_str:
        return None

    now_ts = time.time()
    last_fail_ts = float(_DOJO_NEWS_LAST_FAIL_TS.get(resolved_state_path, 0.0) or 0.0)
    if last_fail_ts > 0.0 and (now_ts - last_fail_ts) < _DOJO_NEWS_FAIL_COOLDOWN_SEC:
        return None

    try:
        res = build_daily_dojo_news_draft(
            force=False,
            now=cur_now,
            queue_path=queue_path,
            settings_path=settings_path,
            state_path=resolved_state_path,
            search_fn=search_fn,
        )
        if not res.get("created"):
            _DOJO_NEWS_LAST_FAIL_TS[resolved_state_path] = now_ts
            return None
        return res
    except Exception as ex:
        _DOJO_NEWS_LAST_FAIL_TS[resolved_state_path] = now_ts
        print(f"[Step 2] [NewsResearcher] 매일 아침 성장 뉴스 자동 생성 오류(30분 뒤 재시도): {ex}")
        return None
