# -*- coding: utf-8 -*-
"""Encrypted local credential store for Stage 2-3 SNS platforms (YouTube, Instagram, Facebook)."""

from __future__ import annotations

from datetime import datetime
import json
import os
import sys
import threading
from typing import Any, Dict, Optional

from utils.path_utils import get_config_dir
from utils.security_utils import deobfuscate_dict_fields, obfuscate_dict_fields

_STORE_LOCK = threading.RLock()

_YOUTUBE_SECRET_FIELDS = ("token_json",)
_META_SECRET_FIELDS = ("app_secret", "user_access_token", "page_access_token")


def get_sns_credentials_path() -> str:
    """Return absolute path to the isolated SNS credentials file (separate from Naver settings)."""
    return os.path.join(get_config_dir(), "sns_credentials.json")


def _default_payload() -> Dict[str, Any]:
    return {
        "youtube": {
            "client_secret_path": "",
            "token_json": "",
            "channel_id": "",
            "channel_title": "",
            "connected_at": "",
        },
        "meta": {
            "app_id": "",
            "app_secret": "",
            "user_access_token": "",
            "page_id": "",
            "page_name": "",
            "page_access_token": "",
            "ig_user_id": "",
            "ig_username": "",
            "token_expires_at": "",
            "token_invalidated": "",
            "token_invalid_reason": "",
            "connected_at": "",
        },
    }


def load_sns_credentials(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Load and decrypt SNS credentials from disk."""
    path = os.path.abspath(config_path) if config_path else get_sns_credentials_path()
    base = _default_payload()
    with _STORE_LOCK:
        if not os.path.isfile(path):
            return base
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return base
            yt_raw = raw.get("youtube") if isinstance(raw.get("youtube"), dict) else {}
            meta_raw = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}

            yt_dec = deobfuscate_dict_fields(yt_raw)
            meta_dec = deobfuscate_dict_fields(meta_raw)

            base["youtube"].update({k: str(v or "") for k, v in yt_dec.items() if k in base["youtube"]})
            base["meta"].update({k: str(v or "") for k, v in meta_dec.items() if k in base["meta"]})
        except Exception as ex:
            print(f"[Step 1] [SNSTokenStore] 자격증명 로드 경고: {ex} (상태: 실패)")
    return base


def save_sns_credentials(data: Dict[str, Any], config_path: Optional[str] = None) -> str:
    """Encrypt secret fields (`OBF:` prefix) and persist SNS credentials atomically."""
    path = os.path.abspath(config_path) if config_path else get_sns_credentials_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)

    base = _default_payload()
    yt_in = data.get("youtube") if isinstance(data.get("youtube"), dict) else {}
    meta_in = data.get("meta") if isinstance(data.get("meta"), dict) else {}

    base["youtube"].update({k: str(v or "") for k, v in yt_in.items() if k in base["youtube"]})
    base["meta"].update({k: str(v or "") for k, v in meta_in.items() if k in base["meta"]})

    secured_payload = {
        "youtube": obfuscate_dict_fields(base["youtube"], list(_YOUTUBE_SECRET_FIELDS)),
        "meta": obfuscate_dict_fields(base["meta"], list(_META_SECRET_FIELDS)),
    }

    with _STORE_LOCK:
        tmp_path = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(secured_payload, f, ensure_ascii=False, indent=2)
        if sys.platform != "win32":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, path)
    return path


def get_youtube_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    return dict(load_sns_credentials(config_path=config_path).get("youtube") or {})


def save_youtube_config(yt_cfg: Dict[str, Any], config_path: Optional[str] = None) -> None:
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        cur = dict(data.get("youtube") or {})
        cur.update({k: str(v or "") for k, v in yt_cfg.items() if k in cur})
        data["youtube"] = cur
        save_sns_credentials(data, config_path=config_path)


def get_meta_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    return dict(load_sns_credentials(config_path=config_path).get("meta") or {})


def save_meta_config(meta_cfg: Dict[str, Any], config_path: Optional[str] = None) -> None:
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        cur = dict(data.get("meta") or {})
        cur.update({k: str(v or "") for k, v in meta_cfg.items() if k in cur})
        has_new_token = bool(
            str(meta_cfg.get("user_access_token") or "").strip()
            or str(meta_cfg.get("page_access_token") or "").strip()
        )
        if has_new_token and "token_invalidated" not in meta_cfg:
            cur["token_invalidated"] = ""
            cur["token_invalid_reason"] = ""
        data["meta"] = cur
        save_sns_credentials(data, config_path=config_path)


def mark_meta_token_invalidated(reason: str = "", config_path: Optional[str] = None) -> None:
    """Persistently flag stored Meta tokens as invalidated (e.g., Graph API error code 190)."""
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        cur = dict(data.get("meta") or {})
        cur["token_invalidated"] = "1"
        cur["token_invalid_reason"] = str(reason or "").strip()[:240]
        data["meta"] = cur
        save_sns_credentials(data, config_path=config_path)


def clear_platform_credentials(platform: str, config_path: Optional[str] = None) -> None:
    """Clear stored credentials for 'youtube', 'meta', 'instagram', or 'facebook'."""
    plat = (platform or "").strip().lower()
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        defaults = _default_payload()
        if plat == "youtube":
            data["youtube"] = defaults["youtube"]
        elif plat == "instagram":
            meta = dict(data.get("meta") or defaults["meta"])
            meta["ig_user_id"] = ""
            meta["ig_username"] = ""
            if not str(meta.get("page_id") or "").strip():
                meta = defaults["meta"]
            data["meta"] = meta
        elif plat == "facebook":
            meta = dict(data.get("meta") or defaults["meta"])
            meta["page_id"] = ""
            meta["page_name"] = ""
            if not str(meta.get("ig_user_id") or "").strip():
                meta = defaults["meta"]
            data["meta"] = meta
        elif plat == "meta":
            data["meta"] = defaults["meta"]
        save_sns_credentials(data, config_path=config_path)


def is_meta_token_expired(meta: Dict[str, Any], today_str: Optional[str] = None) -> bool:
    """Return True when Meta token is invalidated or meta['token_expires_at'] (YYYY-MM-DD) is strictly before today."""
    if str((meta or {}).get("token_invalidated") or "").strip().lower() in ("1", "true", "yes"):
        return True
    exp = str((meta or {}).get("token_expires_at") or "").strip()
    if not exp or len(exp) < 10:
        return False
    exp_date = exp[:10]
    try:
        datetime.strptime(exp_date, "%Y-%m-%d")
    except ValueError:
        return False
    today = today_str or datetime.now().strftime("%Y-%m-%d")
    return exp_date < today


def get_connection_status(config_path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Return UI-safe connection status summary without exposing any secrets."""
    creds = load_sns_credentials(config_path=config_path)
    yt = creds.get("youtube") or {}
    meta = creds.get("meta") or {}

    yt_ok = bool(yt.get("token_json"))
    yt_title = str(yt.get("channel_title") or yt.get("channel_id") or "").strip()

    meta_invalidated = str(meta.get("token_invalidated") or "").strip().lower() in ("1", "true", "yes")
    meta_expired = is_meta_token_expired(meta)
    expired_label = "세션 만료 (재연결 필요)" if meta_invalidated else "만료됨 (재연결 필요)"

    fb_has_creds = bool(meta.get("page_id") and meta.get("page_access_token"))
    fb_ok = fb_has_creds and not meta_expired
    fb_name = str(meta.get("page_name") or meta.get("page_id") or "").strip()

    ig_has_creds = bool(meta.get("ig_user_id") and meta.get("page_access_token"))
    ig_ok = ig_has_creds and not meta_expired
    ig_name = str(meta.get("ig_username") or meta.get("ig_user_id") or "").strip()

    return {
        "youtube": {
            "connected": yt_ok,
            "expired": False,
            "label": f"연결됨 ({yt_title})" if yt_ok and yt_title else ("연결됨" if yt_ok else "미연결"),
        },
        "instagram": {
            "connected": ig_ok,
            "expired": ig_has_creds and meta_expired,
            "label": (
                expired_label
                if (ig_has_creds and meta_expired)
                else (f"연결됨 (@{ig_name.lstrip('@')})" if ig_ok and ig_name else ("연결됨" if ig_ok else "미연결"))
            ),
        },
        "facebook": {
            "connected": fb_ok,
            "expired": fb_has_creds and meta_expired,
            "label": (
                expired_label
                if (fb_has_creds and meta_expired)
                else (f"연결됨 ({fb_name})" if fb_ok and fb_name else ("연결됨" if fb_ok else "미연결"))
            ),
        },
    }
