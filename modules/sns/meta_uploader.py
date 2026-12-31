# -*- coding: utf-8 -*-
"""Meta Graph API uploader (direct binary rupload for Instagram Reels & Facebook Page Reels) and comments."""

from __future__ import annotations

import os
import tempfile
import time
from typing import Any, Dict, List, Optional

import requests

from modules.sns.media_utils import find_ffmpeg, run_subprocess_safe
from modules.sns.token_store import (
    get_meta_config,
    is_meta_token_expired,
    mark_meta_token_invalidated,
    save_meta_config,
)

GRAPH_API_VERSION = "v22.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
META_RECOMMENDED_SCOPES = (
    "pages_show_list",
    "business_management",
    "instagram_basic",
    "instagram_manage_comments",
    "instagram_manage_engagement",
    "instagram_content_publish",
    "pages_read_engagement",
    "pages_manage_posts",
    "pages_manage_engagement",
)


def _is_meta_permission_error(resp: requests.Response) -> tuple[bool, str]:
    """Detect Meta Graph API missing-permission errors (codes 10/200) without invalidating the token."""
    if getattr(resp, "ok", True):
        return False, ""
    status_code = getattr(resp, "status_code", 0)
    if status_code not in (400, 403):
        return False, ""
    try:
        payload = resp.json() or {}
        if isinstance(payload, dict):
            err = payload.get("error") or {}
            if isinstance(err, dict):
                code = err.get("code")
                msg = str(err.get("error_user_msg") or err.get("message") or "").strip()
                msg_l = msg.lower()
                if str(code) == "190":
                    return False, ""
                if code in (10, 200) or str(code) in ("10", "200") or any(
                    tok in msg_l
                    for tok in ("permission", "instagram_manage_engagement", "pages_manage_engagement")
                ):
                    return True, msg or f"HTTP {status_code} (code={code})"
    except Exception:
        pass
    return False, ""


def _sanitize_meta_text(raw: str, secrets: tuple[str, ...] = ()) -> str:
    txt = str(raw or "")
    for sec in secrets:
        s = str(sec or "").strip()
        if s:
            txt = txt.replace(s, "***")
    return txt


def _assert_meta_token_not_expired(meta: Dict[str, Any]) -> None:
    if is_meta_token_expired(meta):
        raise RuntimeError("Meta(인스타/페북) 액세스 토큰이 만료되었습니다. [계정 연결]에서 다시 연결해 주세요.")


def _raise_meta_http_error(
    resp: requests.Response,
    step_label: str,
    config_path: Optional[str] = None,
    mark_invalid_on_190: bool = True,
) -> None:
    """Raise a clear sanitized Korean RuntimeError parsed from Meta Graph API JSON when HTTP status fails."""
    if getattr(resp, "ok", True):
        return
    try:
        payload = resp.json() or {}
        if isinstance(payload, dict):
            err = payload.get("error") or {}
            if isinstance(err, dict) and (err.get("message") or err.get("code")):
                code = err.get("code", "")
                sub = err.get("error_subcode", "")
                msg = str(err.get("error_user_msg") or err.get("message") or getattr(resp, "reason", "") or "").strip()
                code_part = f"code={code}" + (f"/{sub}" if sub else "")
                if str(code) == "190":
                    if mark_invalid_on_190:
                        try:
                            mark_meta_token_invalidated(msg, config_path=config_path)
                        except Exception:
                            pass
                    raise RuntimeError(
                        f"{step_label} 실패: Meta(인스타·페북) 로그인 세션이 만료되었습니다. "
                        f"[④ SNS 계정 연결 → 인스타·페북 연동]에서 새 토큰을 다시 저장해주세요. "
                        f"(HTTP {resp.status_code}, {code_part}: {msg})"
                    )
                raise RuntimeError(f"{step_label} 실패 (HTTP {resp.status_code}, {code_part}): {msg}")
            dbg = payload.get("debug_info")
            if isinstance(dbg, dict) and (dbg.get("message") or dbg.get("type")):
                d_type = str(dbg.get("type") or "RuploadError").strip()
                d_msg = str(dbg.get("message") or getattr(resp, "reason", "") or "").strip()
                retriable = dbg.get("retriable")
                ret_part = f", retriable={retriable}" if retriable is not None else ""
                raise RuntimeError(f"{step_label} 실패 (HTTP {resp.status_code}, {d_type}{ret_part}): {d_msg}")
    except RuntimeError:
        raise
    except Exception:
        pass
    raw_body = ""
    try:
        raw_body = str(getattr(resp, "text", "") or "").strip().replace("\n", " ")[:220]
    except Exception:
        raw_body = ""
    reason_txt = str(getattr(resp, "reason", "") or "").strip()
    detail = f"{reason_txt} — {raw_body}" if (raw_body and raw_body != reason_txt) else (raw_body or reason_txt)
    raise RuntimeError(f"{step_label} 실패 (HTTP {getattr(resp, 'status_code', 'unknown')}): {detail}")


def _transcode_instagram_safe_mp4(src_path: str) -> Optional[str]:
    """Transcode an MP4 into an Instagram Reels-optimal lightweight H.264/AAC faststart copy."""
    if not src_path or not os.path.isfile(src_path):
        return None
    try:
        ffmpeg_bin = find_ffmpeg()
    except Exception:
        return None
    fd, tmp_out = tempfile.mkstemp(prefix="ig_safe_", suffix=".mp4")
    os.close(fd)
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        src_path,
        "-vf",
        "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-profile:v",
        "main",
        "-level",
        "3.1",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "30",
        "-g",
        "30",
        "-bf",
        "0",
        "-crf",
        "24",
        "-maxrate",
        "2500k",
        "-bufsize",
        "5000k",
        "-c:a",
        "aac",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        tmp_out,
    ]
    try:
        proc = run_subprocess_safe(cmd, capture_output=True, text=True, timeout=240)
        if proc.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 1024:
            print(
                f"[Step 2] [MetaAPI] 인스타 호환 경량 재인코딩 완료 "
                f"({os.path.getsize(src_path) // 1024}KB -> {os.path.getsize(tmp_out) // 1024}KB) (상태: 성공)"
            )
            return tmp_out
    except Exception as ex:
        print(f"[Step 2] [MetaAPI] 인스타 경량 재인코딩 건너뜀: {ex} (상태: 실패)")
    try:
        if os.path.isfile(tmp_out):
            os.remove(tmp_out)
    except OSError:
        pass
    return None


def exchange_long_lived_token(
    app_id: str,
    app_secret: str,
    short_lived_token: str,
    timeout: int = 20,
) -> Dict[str, Any]:
    """Exchange a short-lived Meta user token for a 60-day long-lived user access token."""
    print("[Step 1] [MetaAPI] 장기 액세스 토큰 교환 시도 (상태: 시도)")
    resp = requests.get(
        f"{GRAPH_BASE}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id.strip(),
            "client_secret": app_secret.strip(),
            "fb_exchange_token": short_lived_token.strip(),
        },
        timeout=timeout,
    )
    _raise_meta_http_error(resp, "Meta 장기 액세스 토큰 교환", mark_invalid_on_190=False)
    data = resp.json()
    print("[Step 2] [MetaAPI] 장기 액세스 토큰 교환 완료 (상태: 성공)")
    return {
        "access_token": str(data.get("access_token") or ""),
        "expires_in": int(data.get("expires_in", 0) or 0),
    }


def discover_meta_pages_and_ig(user_access_token: str, timeout: int = 20) -> List[Dict[str, Any]]:
    """Query Facebook Pages managed by this user and their linked Instagram Business accounts."""
    resp = requests.get(
        f"{GRAPH_BASE}/me/accounts",
        params={
            "fields": "id,name,access_token,instagram_business_account{id,username}",
            "access_token": user_access_token.strip(),
        },
        timeout=timeout,
    )
    _raise_meta_http_error(resp, "페이스북 페이지·인스타 계정 조회", mark_invalid_on_190=False)
    data = resp.json()
    pages: List[Dict[str, Any]] = []
    for item in (data.get("data") or []):
        ig_obj = item.get("instagram_business_account") or {}
        pages.append({
            "page_id": str(item.get("id") or ""),
            "page_name": str(item.get("name") or ""),
            "page_access_token": str(item.get("access_token") or ""),
            "ig_user_id": str(ig_obj.get("id") or ""),
            "ig_username": str(ig_obj.get("username") or ""),
        })
    return pages


def connect_meta_account(
    user_access_token: str,
    app_id: str = "",
    app_secret: str = "",
    page_id: str = "",
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Connect Facebook Page and linked Instagram Professional account and save encrypted tokens."""
    token = str(user_access_token or "").strip()
    if not token:
        raise ValueError("Meta 액세스 토큰을 입력해주세요.")

    eff_app_id = str(app_id or "").strip()
    eff_app_secret = str(app_secret or "").strip()
    if not eff_app_id or not eff_app_secret:
        try:
            saved_meta = get_meta_config(config_path=config_path)
            if not eff_app_id:
                eff_app_id = str(saved_meta.get("app_id") or "").strip()
            if not eff_app_secret:
                eff_app_secret = str(saved_meta.get("app_secret") or "").strip()
        except Exception:
            pass

    expires_at = ""
    long_lived_exchanged = False
    exchange_warning = ""
    if eff_app_id and eff_app_secret:
        try:
            ex = exchange_long_lived_token(eff_app_id, eff_app_secret, token)
            if ex.get("access_token"):
                token = ex["access_token"]
                long_lived_exchanged = True
                if ex.get("expires_in"):
                    expires_at = time.strftime(
                        "%Y-%m-%d", time.localtime(time.time() + int(ex["expires_in"]))
                    )
        except Exception as ex_err:
            safe_err = _sanitize_meta_text(str(ex_err), secrets=(eff_app_secret, token))
            exchange_warning = f"장기 토큰 교환 실패로 1시간 단기 토큰으로 연결되었습니다: {safe_err[:120]}"
            print(f"[Step 1] [MetaAPI] 장기 토큰 교환 건너뜀(기존 토큰 사용): {safe_err}")

    print("[Step 1] [MetaAPI] 연결된 페이스북 페이지 및 인스타그램 계정 조회 (상태: 시도)")
    pages = discover_meta_pages_and_ig(token)
    if not pages:
        raise RuntimeError(
            "관리 중인 페이스북 페이지를 찾을 수 없습니다. 페이지 권한(pages_show_list 등)을 확인해주세요."
        )

    chosen = pages[0]
    if page_id.strip():
        for p in pages:
            if p["page_id"] == page_id.strip():
                chosen = p
                break
    else:
        for p in pages:
            if p.get("ig_user_id"):
                chosen = p
                break

    save_meta_config(
        {
            "app_id": eff_app_id,
            "app_secret": eff_app_secret,
            "user_access_token": token,
            "page_id": chosen["page_id"],
            "page_name": chosen["page_name"],
            "page_access_token": chosen["page_access_token"] or token,
            "ig_user_id": chosen["ig_user_id"],
            "ig_username": chosen["ig_username"],
            "token_expires_at": expires_at,
            "token_invalidated": "",
            "token_invalid_reason": "",
            "connected_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        },
        config_path=config_path,
    )
    print(
        f"[Step 2] [MetaAPI] Meta 연결 완료 (페북: {chosen['page_name']}, 인스타: {chosen['ig_username'] or '미연결'}) (상태: 성공)"
    )
    chosen["long_lived_exchanged"] = long_lived_exchanged
    if exchange_warning:
        chosen["warning"] = exchange_warning
    return chosen


def upload_instagram_reel(
    video_path: str,
    caption: str = "",
    share_to_feed: bool = True,
    poll_interval: float = 3.0,
    max_polls: int = 30,
    config_path: Optional[str] = None,
    thumb_offset_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Upload a local 9:16 MP4 directly to Instagram Reels via Graph API resumable rupload."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"업로드할 영상 파일을 찾을 수 없습니다: {video_path}")

    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    ig_user_id = str(meta.get("ig_user_id") or "").strip()
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not ig_user_id or not token:
        raise RuntimeError("인스타그램 프로페셔널 계정이 연결되지 않았습니다.")

    file_size = os.path.getsize(video_path)
    if file_size <= 0:
        raise ValueError(f"업로드할 영상 파일이 비어 있습니다(0바이트): {video_path}")

    creation_id = ""
    transcoded_tmp: Optional[str] = None
    active_video_path = video_path
    last_rupload_err: Optional[Exception] = None
    need_transcode = False
    try:
        for cycle in range(3):
            if (need_transcode or cycle == 2) and not transcoded_tmp:
                transcoded_tmp = _transcode_instagram_safe_mp4(video_path)
                if not transcoded_tmp:
                    if last_rupload_err is not None:
                        raise last_rupload_err
                    break
                active_video_path = transcoded_tmp

            cur_size = os.path.getsize(active_video_path)
            cycle_tag = "" if cycle == 0 else f" [재시도 {cycle + 1}/3]"
            print(f"[Step 1] [MetaAPI] 인스타그램 릴스 업로드 세션 생성 ({os.path.basename(video_path)}){cycle_tag} (상태: 시도)")
            init_payload: Dict[str, str] = {
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": str(caption or "").strip()[:2200],
                "share_to_feed": "true" if share_to_feed else "false",
                "access_token": token,
            }
            eff_thumb_offset = 0
            if thumb_offset_ms is not None:
                try:
                    eff_thumb_offset = max(0, int(thumb_offset_ms))
                except (TypeError, ValueError):
                    eff_thumb_offset = 0
            if eff_thumb_offset > 0:
                init_payload["thumb_offset"] = str(eff_thumb_offset)
            init_resp = None
            for attempt in range(2):
                init_resp = requests.post(
                    f"{GRAPH_BASE}/{ig_user_id}/media",
                    data=init_payload,
                    timeout=30,
                )
                sc = getattr(init_resp, "status_code", 200)
                if sc == 400 and "thumb_offset" in init_payload:
                    err_body_low = str(getattr(init_resp, "text", "") or "").lower()
                    if "thumb_offset" in err_body_low or "invalid" in err_body_low or "parameter" in err_body_low:
                        print("[Step 1] [MetaAPI] 인스타 thumb_offset 미지원 응답 -> 기본 커버로 자동 재시도 (상태: 경고)")
                        init_payload.pop("thumb_offset", None)
                        continue
                if not isinstance(sc, int) or sc < 500 or attempt == 1:
                    break
                time.sleep(1.5)
            assert init_resp is not None
            _raise_meta_http_error(init_resp, "인스타 릴스 세션 생성", config_path=config_path)
            init_data = init_resp.json()
            creation_id = str(init_data.get("id") or "").strip()
            upload_uri = str(init_data.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{GRAPH_API_VERSION}/{creation_id}").strip()
            if not creation_id:
                raise RuntimeError(f"인스타 미디어 컨테이너 ID 생성 실패: {init_data}")

            print(f"[Step 2] [MetaAPI] 인스타그램 릴스 바이너리 전송 시도 ({cur_size // 1024}KB){cycle_tag} (상태: 시도)")
            try:
                with open(active_video_path, "rb") as vf:
                    up_resp = requests.post(
                        upload_uri,
                        headers={
                            "Authorization": f"OAuth {token}",
                            "offset": "0",
                            "file_size": str(cur_size),
                            "Content-Length": str(cur_size),
                            "Content-Type": "application/octet-stream",
                        },
                        data=vf,
                        timeout=180,
                    )
                _raise_meta_http_error(up_resp, "인스타 릴스 바이너리 전송", config_path=config_path)
                last_rupload_err = None
                break
            except Exception as up_ex:
                err_txt = _sanitize_meta_text(str(up_ex), (token,))
                if "로그인 세션이 만료되었습니다" in err_txt or "code=190" in err_txt:
                    raise
                last_rupload_err = up_ex
                print(f"[Step 2] [MetaAPI] 인스타 바이너리 전송 {cycle + 1}차 실패: {err_txt} (상태: 실패)")
                if "ProcessingFailedError" in err_txt and "retriable=False" in err_txt and not transcoded_tmp:
                    need_transcode = True
                if cycle < 2:
                    time.sleep(1.5)
                    continue
                raise
    finally:
        if transcoded_tmp and os.path.isfile(transcoded_tmp):
            try:
                os.remove(transcoded_tmp)
            except OSError:
                pass

    status_code = ""
    transient_errs = 0
    for _ in range(max(1, int(max_polls))):
        try:
            st_resp = requests.get(
                f"{GRAPH_BASE}/{creation_id}",
                params={"fields": "status_code,status", "access_token": token},
                timeout=20,
            )
            sc = getattr(st_resp, "status_code", 200)
            if isinstance(sc, int) and sc >= 500:
                raise RuntimeError(f"HTTP {sc}")
            _raise_meta_http_error(st_resp, "인스타 릴스 상태 확인", config_path=config_path)
            transient_errs = 0
        except requests.RequestException as net_err:
            transient_errs += 1
            if transient_errs >= 3:
                raise RuntimeError(f"인스타 릴스 상태 확인 네트워크 오류: {_sanitize_meta_text(str(net_err), (token,))}") from net_err
            if poll_interval > 0:
                time.sleep(poll_interval)
            continue
        except RuntimeError as rt_err:
            if "HTTP 5" in str(rt_err) and transient_errs < 2:
                transient_errs += 1
                if poll_interval > 0:
                    time.sleep(poll_interval)
                continue
            raise
        st_data = st_resp.json()
        status_code = str(st_data.get("status_code") or "").upper()
        if status_code == "FINISHED":
            break
        if status_code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"인스타 릴스 인코딩 실패: {st_data}")
        if poll_interval > 0:
            time.sleep(poll_interval)
    else:
        raise TimeoutError(f"인스타 릴스 처리 대기 시간 초과 (마지막 상태: {status_code})")

    pub_resp = requests.post(
        f"{GRAPH_BASE}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": token},
        timeout=30,
    )
    _raise_meta_http_error(pub_resp, "인스타 릴스 최종 게시", config_path=config_path)
    pub_id = str((pub_resp.json() or {}).get("id") or creation_id)

    permalink = "https://www.instagram.com/"
    try:
        link_resp = requests.get(
            f"{GRAPH_BASE}/{pub_id}",
            params={"fields": "permalink", "access_token": token},
            timeout=15,
        )
        if link_resp.ok:
            permalink = str((link_resp.json() or {}).get("permalink") or permalink)
    except Exception:
        pass

    print(f"[Step 3] [MetaAPI] 인스타그램 릴스 게시 완료 -> {permalink} (상태: 성공)")
    return {"platform": "instagram", "media_id": pub_id, "url": permalink}


def upload_facebook_reel(
    video_path: str,
    description: str = "",
    config_path: Optional[str] = None,
    thumbnail_path: str = "",
) -> Dict[str, Any]:
    """Upload a local 9:16 MP4 directly to a Facebook Page via the 3-phase video_reels API."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"업로드할 영상 파일을 찾을 수 없습니다: {video_path}")

    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    page_id = str(meta.get("page_id") or "").strip()
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not page_id or not token:
        raise RuntimeError("페이스북 페이지가 연결되지 않았습니다.")

    file_size = os.path.getsize(video_path)
    if file_size <= 0:
        raise ValueError(f"업로드할 영상 파일이 비어 있습니다(0바이트): {video_path}")
    print(f"[Step 1] [MetaAPI] 페이스북 릴스 시작 단계 ({os.path.basename(video_path)}) (상태: 시도)")
    start_resp = requests.post(
        f"{GRAPH_BASE}/{page_id}/video_reels",
        data={"upload_phase": "start", "access_token": token},
        timeout=30,
    )
    _raise_meta_http_error(start_resp, "페이스북 릴스 시작", config_path=config_path)
    start_data = start_resp.json()
    video_id = str(start_data.get("video_id") or "").strip()
    upload_url = str(start_data.get("upload_url") or "").strip()
    if not video_id or not upload_url:
        raise RuntimeError(f"페이스북 릴스 세션 생성 실패: {start_data}")

    print("[Step 2] [MetaAPI] 페이스북 릴스 바이너리 전송 시도 (상태: 시도)")
    up_resp = None
    for fb_attempt in range(2):
        try:
            with open(video_path, "rb") as vf:
                up_resp = requests.post(
                    upload_url,
                    headers={
                        "Authorization": f"OAuth {token}",
                        "offset": "0",
                        "file_size": str(file_size),
                        "Content-Length": str(file_size),
                        "Content-Type": "application/octet-stream",
                    },
                    data=vf,
                    timeout=180,
                )
            sc = getattr(up_resp, "status_code", 200)
            if not isinstance(sc, int) or sc < 500 or fb_attempt == 1:
                break
        except requests.RequestException:
            if fb_attempt == 1:
                raise
        time.sleep(1.5)
    assert up_resp is not None
    _raise_meta_http_error(up_resp, "페이스북 릴스 바이너리 전송", config_path=config_path)

    fin_resp = requests.post(
        f"{GRAPH_BASE}/{page_id}/video_reels",
        data={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": str(description or "").strip()[:2200],
            "access_token": token,
        },
        timeout=30,
    )
    _raise_meta_http_error(fin_resp, "페이스북 릴스 게시 완료", config_path=config_path)
    try:
        fin_data = fin_resp.json()
    except Exception:
        fin_data = {}
    if isinstance(fin_data, dict) and fin_data.get("success") is False:
        raise RuntimeError(f"페이스북 릴스 최종 게시 실패: {fin_data}")

    try:
        st_resp = requests.get(
            f"{GRAPH_BASE}/{video_id}",
            params={"fields": "status", "access_token": token},
            timeout=15,
        )
        if getattr(st_resp, "ok", False):
            st_json = st_resp.json()
            st_obj = st_json.get("status") if isinstance(st_json, dict) else None
            if isinstance(st_obj, dict) and str(st_obj.get("video_status") or "").lower() == "error":
                raise RuntimeError(f"페이스북 릴스 영상 처리 실패: {st_obj}")
    except RuntimeError:
        raise
    except Exception:
        pass
    if thumbnail_path and os.path.isfile(thumbnail_path):
        try:
            t_ext = os.path.splitext(thumbnail_path)[1].lower()
            t_mime = "image/png" if t_ext == ".png" else "image/jpeg"
            with open(thumbnail_path, "rb") as tf:
                th_resp = requests.post(
                    f"{GRAPH_BASE}/{video_id}/thumbnails",
                    data={"is_preferred": "true", "access_token": token},
                    files={"source": (os.path.basename(thumbnail_path), tf, t_mime)},
                    timeout=30,
                )
            if getattr(th_resp, "ok", False):
                print(f"[Step 2] [MetaAPI] 페이스북 릴스 커스텀 커버 적용 완료 ({video_id}) (상태: 성공)")
            else:
                print(f"[Step 2] [MetaAPI] 페이스북 릴스 커버 적용 건너뜀(HTTP {getattr(th_resp, 'status_code', '?')})")
        except Exception as th_ex:
            print(f"[Step 2] [MetaAPI] 페이스북 릴스 커버 적용 건너뜀: {_sanitize_meta_text(str(th_ex), (token,))}")

    reel_url = f"https://www.facebook.com/reel/{video_id}"
    print(f"[Step 3] [MetaAPI] 페이스북 릴스 게시 완료 -> {reel_url} (상태: 성공)")
    return {"platform": "facebook", "video_id": video_id, "url": reel_url}


def fetch_instagram_comments(
    limit_media: int = 5,
    limit_comments: int = 20,
    config_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Fetch recent comments from the latest Instagram Reels/media posts."""
    meta = get_meta_config(config_path=config_path)
    ig_user_id = str(meta.get("ig_user_id") or "").strip()
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not ig_user_id or not token:
        return []

    print("[Step 1] [MetaAPI] 인스타그램 댓글 조회 시도 (상태: 시도)")
    media_resp = requests.get(
        f"{GRAPH_BASE}/{ig_user_id}/media",
        params={"fields": "id,permalink,caption", "limit": limit_media, "access_token": token},
        timeout=20,
    )
    _raise_meta_http_error(media_resp, "인스타그램 댓글 조회", config_path=config_path)
    out: List[Dict[str, Any]] = []
    own_ig = str(meta.get("ig_username") or "").strip().lstrip("@").lower()
    own_ig_id = str(meta.get("ig_user_id") or "").strip()
    for m in (media_resp.json().get("data") or []):
        mid = str(m.get("id") or "")
        permalink = str(m.get("permalink") or "")
        raw_cap = str(m.get("caption") or "").strip()
        video_title = next((ln.strip() for ln in raw_cap.splitlines() if ln.strip()), "")[:120]
        c_resp = requests.get(
            f"{GRAPH_BASE}/{mid}/comments",
            params={"fields": "id,text,username,timestamp,replies{id,text,username,timestamp}", "limit": limit_comments, "access_token": token},
            timeout=20,
        )
        if not c_resp.ok:
            c_resp = requests.get(
                f"{GRAPH_BASE}/{mid}/comments",
                params={"fields": "id,text,username,timestamp", "limit": limit_comments, "access_token": token},
                timeout=20,
            )
        if not c_resp.ok:
            continue
        for c in (c_resp.json().get("data") or []):
            cid = str(c.get("id") or "")
            if not cid:
                continue
            c_user = str(c.get("username") or "").strip().lstrip("@").lower()
            c_from_id = str(((c.get("from") or {}).get("id")) or "").strip()
            if (own_ig and c_user == own_ig) or (own_ig_id and c_from_id and c_from_id == own_ig_id):
                continue
            reps_obj = c.get("replies")
            has_owner_reply: Optional[bool] = None
            owner_reply_text = ""
            reply_count = 0
            if isinstance(reps_obj, dict):
                reps_list = [r for r in (reps_obj.get("data") or []) if isinstance(r, dict)]
                reply_count = len(reps_list)
                has_owner_reply = False
                for r in reps_list:
                    r_user = str(r.get("username") or "").strip().lstrip("@").lower()
                    if own_ig and r_user == own_ig:
                        has_owner_reply = True
                        owner_reply_text = str(r.get("text") or "").strip()
                        break
            out.append({
                "platform": "instagram",
                "comment_id": cid,
                "video_id": mid,
                "video_title": video_title,
                "author": str(c.get("username") or "인스타 사용자"),
                "author_id": c_from_id,
                "is_own_comment": False,
                "text": str(c.get("text") or "").strip(),
                "published_at": str(c.get("timestamp") or ""),
                "permalink": permalink,
                "reply_count": reply_count,
                "has_owner_reply": has_owner_reply,
                "owner_reply_text": owner_reply_text,
            })
    print(f"[Step 2] [MetaAPI] 인스타그램 댓글 {len(out)}건 조회 완료 (상태: 성공)")
    return out


def delete_instagram_comment(
    comment_id: str,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Delete an Instagram comment or reply owned by the connected account."""
    cid = str(comment_id or "").strip()
    if not cid:
        raise ValueError("삭제할 댓글 ID가 필요합니다.")
    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not token:
        raise RuntimeError("인스타그램 토큰이 없습니다.")
    resp = requests.delete(
        f"{GRAPH_BASE}/{cid}",
        params={"access_token": token},
        timeout=20,
    )
    _raise_meta_http_error(resp, "인스타그램 댓글 삭제", config_path=config_path)
    return {"platform": "instagram", "comment_id": cid, "deleted": True, "ok": True}


def like_instagram_comment(
    comment_id: str,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Like an Instagram comment via POST /{ig_user_id}/likes (requires instagram_manage_engagement)."""
    cid = str(comment_id or "").strip()
    if not cid:
        raise ValueError("좋아요할 댓글 ID가 필요합니다.")
    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    ig_user_id = str(meta.get("ig_user_id") or "").strip()
    token = str(meta.get("user_access_token") or meta.get("page_access_token") or "").strip()
    if not ig_user_id or not token:
        raise RuntimeError("인스타그램 계정 또는 토큰이 없습니다.")
    resp = requests.post(
        f"{GRAPH_BASE}/{ig_user_id}/likes",
        data={"comment_id": cid, "access_token": token},
        timeout=20,
    )
    is_perm, perm_msg = _is_meta_permission_error(resp)
    if is_perm:
        return {
            "platform": "instagram",
            "comment_id": cid,
            "ok": False,
            "permission_missing": True,
            "error": perm_msg,
        }
    _raise_meta_http_error(resp, "인스타그램 댓글 좋아요", config_path=config_path)
    return {"platform": "instagram", "comment_id": cid, "ok": True, "liked": True}


def reply_instagram_comment(
    comment_id: str,
    reply_text: str,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    if not str(comment_id or "").strip() or not str(reply_text or "").strip():
        raise ValueError("댓글 ID와 답글 내용이 필요합니다.")
    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not token:
        raise RuntimeError("인스타그램 토큰이 없습니다.")
    resp = requests.post(
        f"{GRAPH_BASE}/{comment_id}/replies",
        data={"message": reply_text.strip(), "access_token": token},
        timeout=20,
    )
    _raise_meta_http_error(resp, "인스타그램 댓글 답글 등록", config_path=config_path)
    return {"platform": "instagram", "reply_id": str((resp.json() or {}).get("id") or ""), "ok": True}


def fetch_facebook_comments(
    limit_posts: int = 5,
    limit_comments: int = 20,
    config_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Fetch recent comments from the latest Facebook Page posts/reels."""
    meta = get_meta_config(config_path=config_path)
    page_id = str(meta.get("page_id") or "").strip()
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not page_id or not token:
        return []

    print("[Step 1] [MetaAPI] 페이스북 댓글 조회 시도 (상태: 시도)")
    posts_resp = requests.get(
        f"{GRAPH_BASE}/{page_id}/posts",
        params={"fields": "id,permalink_url,message", "limit": limit_posts, "access_token": token},
        timeout=20,
    )
    _raise_meta_http_error(posts_resp, "페이스북 댓글 조회", config_path=config_path)
    out: List[Dict[str, Any]] = []
    own_page_name = str(meta.get("page_name") or "").strip().lower()
    for p in (posts_resp.json().get("data") or []):
        pid = str(p.get("id") or "")
        permalink = str(p.get("permalink_url") or "")
        raw_msg = str(p.get("message") or "").strip()
        video_title = next((ln.strip() for ln in raw_msg.splitlines() if ln.strip()), "")[:120]
        c_resp = requests.get(
            f"{GRAPH_BASE}/{pid}/comments",
            params={"fields": "id,message,from,created_time", "limit": limit_comments, "access_token": token},
            timeout=20,
        )
        if not c_resp.ok:
            continue
        for c in (c_resp.json().get("data") or []):
            cid = str(c.get("id") or "")
            if not cid:
                continue
            from_obj = c.get("from") or {}
            from_id = str(from_obj.get("id") or "").strip()
            author = str(from_obj.get("name") or "페이스북 사용자")
            if (page_id and from_id and from_id == page_id) or (
                own_page_name and author.strip().lower() == own_page_name
            ):
                continue
            out.append({
                "platform": "facebook",
                "comment_id": cid,
                "video_id": pid,
                "video_title": video_title,
                "author": author,
                "author_id": from_id,
                "is_own_comment": False,
                "text": str(c.get("message") or "").strip(),
                "published_at": str(c.get("created_time") or ""),
                "permalink": permalink,
            })
    print(f"[Step 2] [MetaAPI] 페이스북 댓글 {len(out)}건 조회 완료 (상태: 성공)")
    return out


def like_facebook_comment(
    comment_id: str,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Like a Facebook Page comment via POST /{comment_id}/likes (requires pages_manage_engagement)."""
    cid = str(comment_id or "").strip()
    if not cid:
        raise ValueError("좋아요할 댓글 ID가 필요합니다.")
    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not token:
        raise RuntimeError("페이스북 페이지 토큰이 없습니다.")
    resp = requests.post(
        f"{GRAPH_BASE}/{cid}/likes",
        data={"access_token": token},
        timeout=20,
    )
    is_perm, perm_msg = _is_meta_permission_error(resp)
    if is_perm:
        return {
            "platform": "facebook",
            "comment_id": cid,
            "ok": False,
            "permission_missing": True,
            "error": perm_msg,
        }
    _raise_meta_http_error(resp, "페이스북 댓글 좋아요", config_path=config_path)
    return {"platform": "facebook", "comment_id": cid, "ok": True, "liked": True}


def reply_facebook_comment(
    comment_id: str,
    reply_text: str,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    if not str(comment_id or "").strip() or not str(reply_text or "").strip():
        raise ValueError("댓글 ID와 답글 내용이 필요합니다.")
    meta = get_meta_config(config_path=config_path)
    _assert_meta_token_not_expired(meta)
    token = str(meta.get("page_access_token") or meta.get("user_access_token") or "").strip()
    if not token:
        raise RuntimeError("페이스북 페이지 토큰이 없습니다.")
    resp = requests.post(
        f"{GRAPH_BASE}/{comment_id}/comments",
        data={"message": reply_text.strip(), "access_token": token},
        timeout=20,
    )
    _raise_meta_http_error(resp, "페이스북 댓글 답글 등록", config_path=config_path)
    return {"platform": "facebook", "reply_id": str((resp.json() or {}).get("id") or ""), "ok": True}
