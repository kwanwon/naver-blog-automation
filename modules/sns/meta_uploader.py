# -*- coding: utf-8 -*-
"""Meta Graph API uploader (direct binary rupload for Instagram Reels & Facebook Page Reels) and comments."""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

import requests

from modules.sns.token_store import get_meta_config, is_meta_token_expired, save_meta_config

GRAPH_API_VERSION = "v22.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"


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


def _raise_meta_http_error(resp: requests.Response, step_label: str) -> None:
    """Raise a clear sanitized Korean RuntimeError parsed from Meta Graph API JSON when HTTP status fails."""
    if getattr(resp, "ok", True):
        return
    try:
        err = (resp.json() or {}).get("error") or {}
        if isinstance(err, dict) and (err.get("message") or err.get("code")):
            code = err.get("code", "")
            sub = err.get("error_subcode", "")
            msg = str(err.get("error_user_msg") or err.get("message") or getattr(resp, "reason", "") or "").strip()
            code_part = f"code={code}" + (f"/{sub}" if sub else "")
            raise RuntimeError(f"{step_label} 실패 (HTTP {resp.status_code}, {code_part}): {msg}")
    except RuntimeError:
        raise
    except Exception:
        pass
    raise RuntimeError(f"{step_label} 실패 (HTTP {getattr(resp, 'status_code', 'unknown')}): {getattr(resp, 'reason', '')}")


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
    _raise_meta_http_error(resp, "Meta 장기 액세스 토큰 교환")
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
    _raise_meta_http_error(resp, "페이스북 페이지·인스타 계정 조회")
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

    expires_at = ""
    long_lived_exchanged = False
    exchange_warning = ""
    if app_id.strip() and app_secret.strip():
        try:
            ex = exchange_long_lived_token(app_id, app_secret, token)
            if ex.get("access_token"):
                token = ex["access_token"]
                long_lived_exchanged = True
                if ex.get("expires_in"):
                    expires_at = time.strftime(
                        "%Y-%m-%d", time.localtime(time.time() + int(ex["expires_in"]))
                    )
        except Exception as ex_err:
            safe_err = _sanitize_meta_text(str(ex_err), secrets=(app_secret, token))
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
            "app_id": app_id.strip(),
            "app_secret": app_secret.strip(),
            "user_access_token": token,
            "page_id": chosen["page_id"],
            "page_name": chosen["page_name"],
            "page_access_token": chosen["page_access_token"] or token,
            "ig_user_id": chosen["ig_user_id"],
            "ig_username": chosen["ig_username"],
            "token_expires_at": expires_at,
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
    print(f"[Step 1] [MetaAPI] 인스타그램 릴스 업로드 세션 생성 ({os.path.basename(video_path)}) (상태: 시도)")
    init_resp = None
    for attempt in range(2):
        init_resp = requests.post(
            f"{GRAPH_BASE}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": str(caption or "").strip()[:2200],
                "share_to_feed": "true" if share_to_feed else "false",
                "access_token": token,
            },
            timeout=30,
        )
        sc = getattr(init_resp, "status_code", 200)
        if not isinstance(sc, int) or sc < 500 or attempt == 1:
            break
        time.sleep(1.5)
    assert init_resp is not None
    _raise_meta_http_error(init_resp, "인스타 릴스 세션 생성")
    init_data = init_resp.json()
    creation_id = str(init_data.get("id") or "").strip()
    upload_uri = str(init_data.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{GRAPH_API_VERSION}/{creation_id}").strip()
    if not creation_id:
        raise RuntimeError(f"인스타 미디어 컨테이너 ID 생성 실패: {init_data}")

    print("[Step 2] [MetaAPI] 인스타그램 릴스 바이너리 전송 시도 (상태: 시도)")
    with open(video_path, "rb") as vf:
        up_resp = requests.post(
            upload_uri,
            headers={
                "Authorization": f"OAuth {token}",
                "offset": "0",
                "file_size": str(file_size),
                "Content-Type": "application/octet-stream",
            },
            data=vf,
            timeout=180,
        )
    _raise_meta_http_error(up_resp, "인스타 릴스 바이너리 전송")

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
            _raise_meta_http_error(st_resp, "인스타 릴스 상태 확인")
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
    _raise_meta_http_error(pub_resp, "인스타 릴스 최종 게시")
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
    _raise_meta_http_error(start_resp, "페이스북 릴스 시작")
    start_data = start_resp.json()
    video_id = str(start_data.get("video_id") or "").strip()
    upload_url = str(start_data.get("upload_url") or "").strip()
    if not video_id or not upload_url:
        raise RuntimeError(f"페이스북 릴스 세션 생성 실패: {start_data}")

    print("[Step 2] [MetaAPI] 페이스북 릴스 바이너리 전송 시도 (상태: 시도)")
    with open(video_path, "rb") as vf:
        up_resp = requests.post(
            upload_url,
            headers={
                "Authorization": f"OAuth {token}",
                "offset": "0",
                "file_size": str(file_size),
                "Content-Type": "application/octet-stream",
            },
            data=vf,
            timeout=180,
        )
    _raise_meta_http_error(up_resp, "페이스북 릴스 바이너리 전송")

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
    _raise_meta_http_error(fin_resp, "페이스북 릴스 게시 완료")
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
    _raise_meta_http_error(media_resp, "인스타그램 댓글 조회")
    out: List[Dict[str, Any]] = []
    for m in (media_resp.json().get("data") or []):
        mid = str(m.get("id") or "")
        permalink = str(m.get("permalink") or "")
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
            out.append({
                "platform": "instagram",
                "comment_id": cid,
                "video_id": mid,
                "author": str(c.get("username") or "인스타 사용자"),
                "text": str(c.get("text") or "").strip(),
                "published_at": str(c.get("timestamp") or ""),
                "permalink": permalink,
            })
    print(f"[Step 2] [MetaAPI] 인스타그램 댓글 {len(out)}건 조회 완료 (상태: 성공)")
    return out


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
    _raise_meta_http_error(resp, "인스타그램 댓글 답글 등록")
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
        params={"fields": "id,permalink_url", "limit": limit_posts, "access_token": token},
        timeout=20,
    )
    _raise_meta_http_error(posts_resp, "페이스북 댓글 조회")
    out: List[Dict[str, Any]] = []
    for p in (posts_resp.json().get("data") or []):
        pid = str(p.get("id") or "")
        permalink = str(p.get("permalink_url") or "")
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
            author = str(((c.get("from") or {}).get("name")) or "페이스북 사용자")
            out.append({
                "platform": "facebook",
                "comment_id": cid,
                "video_id": pid,
                "author": author,
                "text": str(c.get("message") or "").strip(),
                "published_at": str(c.get("created_time") or ""),
                "permalink": permalink,
            })
    print(f"[Step 2] [MetaAPI] 페이스북 댓글 {len(out)}건 조회 완료 (상태: 성공)")
    return out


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
    _raise_meta_http_error(resp, "페이스북 댓글 답글 등록")
    return {"platform": "facebook", "reply_id": str((resp.json() or {}).get("id") or ""), "ok": True}
