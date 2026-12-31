# -*- coding: utf-8 -*-
"""YouTube Data API v3 Shorts uploader, OAuth desktop connector, and comment manager."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional

from modules.sns.token_store import get_youtube_config, save_youtube_config

YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


def _ensure_shorts_tag(title: str, description: str) -> tuple[str, str]:
    t = str(title or "").strip()[:100]
    d = str(description or "").strip()
    if "#shorts" not in t.lower() and "#shorts" not in d.lower():
        if len(t) + 8 <= 100:
            t = f"{t} #Shorts".strip()
        else:
            d = f"{d}\n#Shorts".strip()
    return t, d


def _resolve_ca_certs() -> Optional[str]:
    """Resolve CA bundle honoring SSL_CERT_FILE / REQUESTS_CA_BUNDLE with certifi fallback."""
    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        candidate = str(os.environ.get(env_key) or "").strip()
        if candidate and os.path.isfile(candidate):
            return candidate
    try:
        import certifi

        path = certifi.where()
        if path and os.path.isfile(path):
            return path
    except Exception:
        pass
    return None


def _build_youtube_client(creds: Any) -> Any:
    """Build YouTube Data API v3 client using an httplib2 transport with valid CA certs."""
    import httplib2
    import google_auth_httplib2
    from googleapiclient.discovery import build

    ca_certs = _resolve_ca_certs()
    raw_http = httplib2.Http(timeout=60, ca_certs=ca_certs) if ca_certs else httplib2.Http(timeout=60)
    if hasattr(raw_http, "redirect_codes"):
        raw_http.redirect_codes = set(raw_http.redirect_codes) - {308}
    authed_http = google_auth_httplib2.AuthorizedHttp(creds, http=raw_http)
    try:
        return build("youtube", "v3", http=authed_http)
    except Exception:
        return build("youtube", "v3", http=authed_http, static_discovery=False, cache_discovery=False)


def connect_youtube_account(
    client_secret_path: str,
    config_path: Optional[str] = None,
    account: str = "dojang",
) -> Dict[str, Any]:
    """Run local browser OAuth flow with client_secret.json and store YouTube credentials securely."""
    secret_abs = os.path.abspath(str(client_secret_path or "").strip())
    if not secret_abs or not os.path.isfile(secret_abs):
        raise FileNotFoundError(f"client_secret.json 파일을 찾을 수 없습니다: {client_secret_path}")

    is_news = str(account or "").strip().lower() == "news"
    slot_lbl = "뉴스 전용 유튜브" if is_news else "도장 유튜브"
    print(f"[Step 1] [YouTubeAPI] {slot_lbl} 구글 OAuth 로그인 인증 시작 (상태: 시도)")
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(secret_abs, YOUTUBE_SCOPES)
    ca_certs = _resolve_ca_certs()
    prev_req_ca = os.environ.get("REQUESTS_CA_BUNDLE")
    if ca_certs and not prev_req_ca:
        os.environ["REQUESTS_CA_BUNDLE"] = ca_certs
    try:
        oauth_prompt = "select_account consent"
        creds = flow.run_local_server(port=0, prompt=oauth_prompt, timeout_seconds=180)
    finally:
        if ca_certs and prev_req_ca is None:
            os.environ.pop("REQUESTS_CA_BUNDLE", None)
    if creds is None:
        raise RuntimeError("유튜브 로그인 인증이 시간 초과 또는 취소되었습니다. 다시 시도해 주세요.")
    service = _build_youtube_client(creds)

    ch_id = ""
    ch_title = ""
    ch_handle = ""
    try:
        ch_resp = service.channels().list(part="snippet", mine=True).execute()
        items = ch_resp.get("items") or []
        if items:
            ch_id = str(items[0].get("id") or "")
            snip = items[0].get("snippet") or {}
            ch_title = str(snip.get("title") or "")
            ch_handle = str(snip.get("customUrl") or "").strip()
    except Exception as ex:
        print(f"[Step 2] [YouTubeAPI] 채널명 조회 건너뜀: {ex}")

    if is_news:
        dojang_cfg = get_youtube_config(config_path=config_path, account="dojang")
        dojang_ch_id = str(dojang_cfg.get("channel_id") or "").strip()
        if ch_id and dojang_ch_id and ch_id == dojang_ch_id:
            raise RuntimeError(
                "선택한 채널이 도장 채널과 같습니다! 뉴스 전용 별도 유튜브 채널 계정으로 로그인해 주세요."
            )

    save_payload = {
        "client_secret_path": secret_abs,
        "token_json": creds.to_json(),
        "channel_id": ch_id,
        "channel_title": ch_title,
        "connected_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if ch_handle:
        save_payload["channel_handle"] = ch_handle
    save_youtube_config(
        save_payload,
        config_path=config_path,
        account=account,
    )
    print(f"[Step 2] [YouTubeAPI] {slot_lbl} 채널 연결 완료 ({ch_title or ch_id or '기본 채널'}) (상태: 성공)")
    return {"channel_id": ch_id, "channel_title": ch_title, "account": "news" if is_news else "dojang"}


def _build_youtube_service(config_path: Optional[str] = None, account: str = "dojang") -> Any:
    yt_cfg = get_youtube_config(config_path=config_path, account=account)
    raw_token = str(yt_cfg.get("token_json") or "").strip()
    if not raw_token:
        slot_lbl = "뉴스 전용 유튜브" if str(account or "").strip().lower() == "news" else "유튜브"
        raise RuntimeError(f"{slot_lbl} 계정이 아직 연결되지 않았습니다. 먼저 client_secret.json으로 연결해주세요.")

    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    import requests

    info = json.loads(raw_token)
    creds = Credentials.from_authorized_user_info(info, scopes=YOUTUBE_SCOPES)
    if creds.expired and not creds.refresh_token:
        raise RuntimeError("유튜브 인증 토큰이 만료되었고 갱신 토큰이 없습니다. 유튜브 계정을 다시 연결해 주세요.")
    if (creds.expired or not creds.valid) and creds.refresh_token:
        print("[Step 1] [YouTubeAPI] 만료된 액세스 토큰 갱신 시도 (상태: 시도)")
        sess = requests.Session()
        ca_certs = _resolve_ca_certs()
        if ca_certs:
            sess.verify = ca_certs
        try:
            creds.refresh(Request(session=sess))
        except RefreshError as ref_err:
            raise RuntimeError(
                f"유튜브 토큰 갱신에 실패했습니다(재연결 필요): {ref_err}"
            ) from ref_err
        save_youtube_config({"token_json": creds.to_json()}, config_path=config_path, account=account)
        print("[Step 2] [YouTubeAPI] 토큰 갱신 완료 (상태: 성공)")

    return _build_youtube_client(creds)


def refresh_youtube_channel_info(config_path: Optional[str] = None, account: str = "dojang") -> Dict[str, str]:
    """Fetch and persist the authorized YouTube channel id and title."""
    service = _build_youtube_service(config_path=config_path, account=account)
    ch_resp = service.channels().list(part="snippet", mine=True).execute()
    items = ch_resp.get("items") or []
    ch_id = str(items[0].get("id") or "") if items else ""
    snip = (items[0].get("snippet") or {}) if items else {}
    ch_title = str(snip.get("title") or "")
    ch_handle = str(snip.get("customUrl") or "").strip()
    if ch_id or ch_title or ch_handle:
        payload: Dict[str, str] = {"channel_id": ch_id, "channel_title": ch_title}
        if ch_handle:
            payload["channel_handle"] = ch_handle
        save_youtube_config(
            payload,
            config_path=config_path,
            account=account,
        )
    out = {"channel_id": ch_id, "channel_title": ch_title}
    if ch_handle:
        out["channel_handle"] = ch_handle
    return out


def upload_youtube_short(
    video_path: str,
    title: str,
    description: str = "",
    tags: Optional[List[str]] = None,
    privacy_status: str = "unlisted",
    thumbnail_path: str = "",
    category_id: str = "17",
    config_path: Optional[str] = None,
    service: Any = None,
    account: str = "dojang",
    first_comment: str = "",
) -> Dict[str, Any]:
    """Upload a 9:16 MP4 video as a YouTube Short with optional custom thumbnail."""
    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"업로드할 영상 파일을 찾을 수 없습니다: {video_path}")

    norm_privacy = privacy_status if privacy_status in ("private", "unlisted", "public") else "unlisted"
    clean_title, clean_desc = _ensure_shorts_tag(title or "합기도 숏츠", description)
    clean_tags = [str(t).strip().lstrip("#") for t in (tags or []) if str(t).strip()][:15]
    if "Shorts" not in clean_tags and "shorts" not in [t.lower() for t in clean_tags]:
        clean_tags.append("Shorts")

    yt = service if service is not None else _build_youtube_service(config_path=config_path, account=account)

    from googleapiclient.http import MediaFileUpload

    body = {
        "snippet": {
            "title": clean_title,
            "description": clean_desc,
            "tags": clean_tags,
            "categoryId": str(category_id or "17"),
            "defaultLanguage": "ko",
        },
        "status": {
            "privacyStatus": norm_privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    print(f"[Step 1] [YouTubeAPI] 숏츠 업로드 시작 ({os.path.basename(video_path)}, {norm_privacy}) (상태: 시도)")
    media = MediaFileUpload(video_path, mimetype="video/mp4", chunksize=4 * 1024 * 1024, resumable=True)
    response = None
    try:
        request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
        while response is None:
            _, response = request.next_chunk(num_retries=3)
    finally:
        stream = media.stream() if hasattr(media, "stream") else getattr(media, "_fd", None)
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass

    video_id = str((response or {}).get("id") or "").strip()
    if not video_id:
        raise RuntimeError(f"유튜브 업로드 응답에 video_id가 없습니다: {response}")

    if thumbnail_path and os.path.isfile(thumbnail_path):
        thumb_ext = os.path.splitext(thumbnail_path)[1].lower()
        thumb_mime = "image/png" if thumb_ext == ".png" else "image/jpeg"
        thumb_media = None
        try:
            thumb_media = MediaFileUpload(thumbnail_path, mimetype=thumb_mime)
            yt.thumbnails().set(videoId=video_id, media_body=thumb_media).execute()
            print(f"[Step 2] [YouTubeAPI] 커스텀 썸네일 적용 완료 ({video_id}) (상태: 성공)")
        except Exception as thumb_ex:
            print(f"[Step 2] [YouTubeAPI] 썸네일 업로드 건너뜀(채널 인증 필요 가능): {thumb_ex}")
        finally:
            if thumb_media is not None:
                t_stream = thumb_media.stream() if hasattr(thumb_media, "stream") else getattr(thumb_media, "_fd", None)
                if t_stream is not None:
                    try:
                        t_stream.close()
                    except Exception:
                        pass

    fc_txt = str(first_comment or "").strip()
    fc_posted: Optional[bool] = None
    if fc_txt and str(account or "dojang").strip().lower() != "news":
        try:
            post_youtube_top_comment(video_id, fc_txt, service=yt, account=account)
            fc_posted = True
        except Exception as cmt_ex:
            fc_posted = False
            print(f"[Step 2] [YouTubeAPI] 첫 댓글 등록 건너뜀: {cmt_ex}")

    short_url = f"https://www.youtube.com/shorts/{video_id}"
    print(f"[Step 3] [YouTubeAPI] 유튜브 숏츠 업로드 완료 -> {short_url} (상태: 성공)")
    out_res: Dict[str, Any] = {
        "platform": "youtube",
        "video_id": video_id,
        "url": short_url,
        "privacy_status": norm_privacy,
    }
    if fc_posted is not None:
        out_res["first_comment_posted"] = fc_posted
    return out_res


def fetch_youtube_comments(
    video_id: str = "",
    max_results: int = 25,
    config_path: Optional[str] = None,
    service: Any = None,
    account: str = "dojang",
) -> List[Dict[str, Any]]:
    """Fetch recent top-level comments on a specific video or across the connected channel."""
    yt = service if service is not None else _build_youtube_service(config_path=config_path, account=account)
    yt_cfg = get_youtube_config(config_path=config_path, account=account)
    own_ch_id = str(yt_cfg.get("channel_id") or "").strip()
    own_ch_title = str(yt_cfg.get("channel_title") or "").strip().lower()
    own_ch_handle = str(yt_cfg.get("channel_handle") or "").strip().lstrip("@").lower()
    params: Dict[str, Any] = {
        "part": "snippet,replies",
        "maxResults": max(1, min(50, int(max_results or 25))),
        "textFormat": "plainText",
    }
    if video_id:
        params["videoId"] = video_id
    else:
        ch_id = own_ch_id
        if not ch_id:
            ch_resp = yt.channels().list(part="id", mine=True).execute()
            items = ch_resp.get("items") or []
            if items:
                ch_id = str(items[0].get("id") or "")
                own_ch_id = ch_id
        if not ch_id:
            return []
        params["allThreadsRelatedToChannelId"] = ch_id

    print("[Step 1] [YouTubeAPI] 댓글 목록 조회 시도 (상태: 시도)")
    resp = yt.commentThreads().list(**params).execute()
    results: List[Dict[str, Any]] = []
    for thread in (resp.get("items") or []):
        t_snip = thread.get("snippet") or {}
        top = t_snip.get("topLevelComment") or {}
        c_snip = top.get("snippet") or {}
        cid = str(top.get("id") or thread.get("id") or "")
        vid = str(t_snip.get("videoId") or c_snip.get("videoId") or "")
        if not cid:
            continue
        thread_ch_id = str(t_snip.get("channelId") or c_snip.get("channelId") or "").strip()
        author_ch_id = str((c_snip.get("authorChannelId") or {}).get("value") or "").strip()
        author_display = str(c_snip.get("authorDisplayName") or "시청자")
        author_norm = author_display.strip().lstrip("@").lower()
        is_own_top = bool(
            (author_ch_id and ((own_ch_id and author_ch_id == own_ch_id) or (thread_ch_id and author_ch_id == thread_ch_id)))
            or (own_ch_title and author_norm and author_norm == own_ch_title.lstrip("@"))
            or (own_ch_handle and author_norm and author_norm == own_ch_handle)
        )
        if is_own_top:
            continue
        total_replies = int(t_snip.get("totalReplyCount", 0) or 0)
        inline_replies = ((thread.get("replies") or {}).get("comments") or [])
        has_owner_reply: Optional[bool] = False if total_replies == 0 else None
        owner_reply_text = ""
        for rep in inline_replies:
            r_snip = rep.get("snippet") or {}
            r_ch_id = str((r_snip.get("authorChannelId") or {}).get("value") or "").strip()
            r_author = str(r_snip.get("authorDisplayName") or "").strip().lower()
            r_author_norm = r_author.lstrip("@")
            if (
                (r_ch_id and ((own_ch_id and r_ch_id == own_ch_id) or (thread_ch_id and r_ch_id == thread_ch_id)))
                or (own_ch_title and r_author_norm and r_author_norm == own_ch_title.lstrip("@"))
                or (own_ch_handle and r_author_norm and r_author_norm == own_ch_handle)
            ):
                has_owner_reply = True
                owner_reply_text = str(r_snip.get("textDisplay") or r_snip.get("textOriginal") or "").strip()
        if has_owner_reply is None and total_replies > 0 and inline_replies and len(inline_replies) >= total_replies:
            has_owner_reply = False
        results.append({
            "platform": "youtube",
            "comment_id": cid,
            "video_id": vid,
            "video_title": "",
            "author": author_display,
            "author_channel_id": author_ch_id,
            "is_own_comment": False,
            "text": str(c_snip.get("textDisplay") or c_snip.get("textOriginal") or "").strip(),
            "published_at": str(c_snip.get("publishedAt") or ""),
            "permalink": f"https://www.youtube.com/watch?v={vid}&lc={cid}" if vid else "",
            "reply_count": total_replies,
            "has_owner_reply": has_owner_reply,
            "owner_reply_text": owner_reply_text,
        })

    # Batch-resolve video titles for context-aware AI replies (non-fatal if unavailable)
    unique_vids = list(dict.fromkeys(r["video_id"] for r in results if r.get("video_id")))[:50]
    if unique_vids:
        try:
            v_resp = yt.videos().list(part="snippet", id=",".join(unique_vids)).execute()
            title_map = {
                str(v.get("id") or ""): str(((v.get("snippet") or {}).get("title")) or "").strip()
                for v in (v_resp.get("items") or [])
                if v.get("id")
            }
            for r in results:
                r["video_title"] = title_map.get(r["video_id"], "")
        except Exception:
            pass

    print(f"[Step 2] [YouTubeAPI] 댓글 {len(results)}건 조회 완료 (상태: 성공)")
    return results


def post_youtube_top_comment(
    video_id: str,
    comment_text: str,
    config_path: Optional[str] = None,
    service: Any = None,
    account: str = "dojang",
) -> Dict[str, Any]:
    """Post a top-level comment on a YouTube video (used for engagement Q&A hooks on dojo Shorts)."""
    vid = str(video_id or "").strip()
    txt = str(comment_text or "").strip()
    if not vid or not txt:
        raise ValueError("영상 ID와 댓글 내용이 필요합니다.")
    if str(account or "dojang").strip().lower() == "news":
        raise ValueError("뉴스 채널에는 자동 첫 댓글을 등록하지 않습니다.")
    yt = service if service is not None else _build_youtube_service(config_path=config_path, account=account)
    print(f"[Step 1] [YouTubeAPI] 첫 댓글 등록 시도 ({vid}) (상태: 시도)")
    resp = (
        yt.commentThreads()
        .insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": vid,
                    "topLevelComment": {
                        "snippet": {
                            "textOriginal": txt,
                        }
                    },
                }
            },
        )
        .execute()
    )
    print(f"[Step 2] [YouTubeAPI] 첫 댓글 등록 완료 ({vid}) (상태: 성공)")
    return {"platform": "youtube", "comment_id": str((resp or {}).get("id") or ""), "ok": True}


def reply_youtube_comment(
    parent_comment_id: str,
    reply_text: str,
    config_path: Optional[str] = None,
    service: Any = None,
    account: str = "dojang",
) -> Dict[str, Any]:
    """Post an official channel reply to a YouTube comment."""
    if not parent_comment_id or not reply_text.strip():
        raise ValueError("댓글 ID와 답글 내용이 필요합니다.")
    yt = service if service is not None else _build_youtube_service(config_path=config_path, account=account)
    print(f"[Step 1] [YouTubeAPI] 댓글 답글 등록 시도 ({parent_comment_id}) (상태: 시도)")
    resp = (
        yt.comments()
        .insert(
            part="snippet",
            body={
                "snippet": {
                    "parentId": parent_comment_id,
                    "textOriginal": reply_text.strip(),
                }
            },
        )
        .execute()
    )
    print(f"[Step 2] [YouTubeAPI] 댓글 답글 등록 완료 ({parent_comment_id}) (상태: 성공)")
    return {"platform": "youtube", "reply_id": str((resp or {}).get("id") or ""), "ok": True}


def delete_youtube_comment(
    comment_id: str,
    config_path: Optional[str] = None,
    service: Any = None,
    account: str = "dojang",
) -> Dict[str, Any]:
    """Delete a YouTube comment or reply owned by the connected channel."""
    cid = str(comment_id or "").strip()
    if not cid:
        raise ValueError("삭제할 댓글 ID가 필요합니다.")
    yt = service if service is not None else _build_youtube_service(config_path=config_path, account=account)
    print(f"[Step 1] [YouTubeAPI] 댓글 삭제 시도 ({cid}) (상태: 시도)")
    yt.comments().delete(id=cid).execute()
    print(f"[Step 2] [YouTubeAPI] 댓글 삭제 완료 ({cid}) (상태: 성공)")
    return {"platform": "youtube", "comment_id": cid, "deleted": True, "ok": True}
