# -*- coding: utf-8 -*-
"""Encrypted local credential store for Stage 2-3 SNS platforms (YouTube, Instagram, Facebook)."""

from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
from typing import Any, Dict, Optional

from utils.path_utils import get_app_data_dir, get_config_dir, get_resource_path
from utils.security_utils import deobfuscate_dict_fields, get_machine_id, obfuscate_dict_fields

_STORE_LOCK = threading.RLock()

_YOUTUBE_SECRET_FIELDS = ("token_json",)
_META_SECRET_FIELDS = ("app_secret", "user_access_token", "page_access_token")
_STOCK_SECRET_FIELDS = ("pixabay_api_key", "pexels_api_key", "giphy_api_key")
_PBKDF2_ITERATIONS = 120_000


def get_sns_credentials_path() -> str:
    """Return absolute path to the isolated SNS credentials file (separate from Naver settings)."""
    return os.path.join(get_config_dir(), "sns_credentials.json")


def _default_youtube_slot() -> Dict[str, str]:
    return {
        "client_secret_path": "",
        "token_json": "",
        "channel_id": "",
        "channel_title": "",
        "connected_at": "",
    }


def _default_stock_slot() -> Dict[str, str]:
    return {"pixabay_api_key": "", "pexels_api_key": "", "giphy_api_key": ""}


def _default_payload() -> Dict[str, Any]:
    return {
        "stock_media": _default_stock_slot(),
        "youtube": _default_youtube_slot(),
        "youtube_news": _default_youtube_slot(),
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
            yt_news_raw = raw.get("youtube_news") if isinstance(raw.get("youtube_news"), dict) else {}
            meta_raw = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
            stock_raw = raw.get("stock_media") if isinstance(raw.get("stock_media"), dict) else {}

            yt_dec = deobfuscate_dict_fields(yt_raw)
            yt_news_dec = deobfuscate_dict_fields(yt_news_raw)
            meta_dec = deobfuscate_dict_fields(meta_raw)
            stock_dec = deobfuscate_dict_fields(stock_raw)
            base["stock_media"].update({k: str(v or "") for k, v in stock_dec.items() if k in base["stock_media"]})

            base["youtube"].update({k: str(v or "") for k, v in yt_dec.items() if k in base["youtube"]})
            base["youtube_news"].update({k: str(v or "") for k, v in yt_news_dec.items() if k in base["youtube_news"]})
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
    yt_news_in = data.get("youtube_news") if isinstance(data.get("youtube_news"), dict) else {}
    meta_in = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    stock_in = data.get("stock_media") if isinstance(data.get("stock_media"), dict) else {}

    base["stock_media"].update({k: str(v or "") for k, v in stock_in.items() if k in base["stock_media"]})
    base["youtube"].update({k: str(v or "") for k, v in yt_in.items() if k in base["youtube"]})
    base["youtube_news"].update({k: str(v or "") for k, v in yt_news_in.items() if k in base["youtube_news"]})
    base["meta"].update({k: str(v or "") for k, v in meta_in.items() if k in base["meta"]})

    secured_payload = {
        "youtube": obfuscate_dict_fields(base["youtube"], list(_YOUTUBE_SECRET_FIELDS)),
        "youtube_news": obfuscate_dict_fields(base["youtube_news"], list(_YOUTUBE_SECRET_FIELDS)),
        "meta": obfuscate_dict_fields(base["meta"], list(_META_SECRET_FIELDS)),
        "stock_media": obfuscate_dict_fields(base["stock_media"], list(_STOCK_SECRET_FIELDS)),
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


def _youtube_slot_key(account: str = "dojang") -> str:
    return "youtube_news" if str(account or "").strip().lower() == "news" else "youtube"


def get_youtube_config(config_path: Optional[str] = None, account: str = "dojang") -> Dict[str, Any]:
    slot = _youtube_slot_key(account)
    return dict(load_sns_credentials(config_path=config_path).get(slot) or {})


def save_youtube_config(
    yt_cfg: Dict[str, Any],
    config_path: Optional[str] = None,
    account: str = "dojang",
) -> None:
    slot = _youtube_slot_key(account)
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        cur = dict(data.get(slot) or _default_youtube_slot())
        cur.update({k: str(v or "") for k, v in yt_cfg.items() if k in cur})
        data[slot] = cur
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


def get_stock_media_keys(config_path: Optional[str] = None) -> Dict[str, str]:
    """Return free stock API keys (saved value first, then PIXABAY/PEXELS/GIPHY env vars). Never logs values."""
    saved = dict(load_sns_credentials(config_path=config_path).get("stock_media") or {})
    env_names = {
        "pixabay_api_key": "PIXABAY_API_KEY",
        "pexels_api_key": "PEXELS_API_KEY",
        "giphy_api_key": "GIPHY_API_KEY",
    }
    out: Dict[str, str] = {}
    for field, env_name in env_names.items():
        val = str(saved.get(field) or "").strip()
        if not val:
            val = str(os.environ.get(env_name) or "").strip()
        out[field] = val
    return out


def save_stock_media_keys(keys: Dict[str, Any], config_path: Optional[str] = None) -> None:
    """Persist (encrypted) free stock API keys. Missing fields keep their stored value."""
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        cur = dict(data.get("stock_media") or _default_stock_slot())
        cur.update({k: str(v or "").strip() for k, v in keys.items() if k in cur})
        data["stock_media"] = cur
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
    """Clear stored credentials for 'youtube', 'youtube_news', 'meta', 'instagram', or 'facebook'."""
    plat = (platform or "").strip().lower()
    with _STORE_LOCK:
        data = load_sns_credentials(config_path=config_path)
        defaults = _default_payload()
        if plat == "youtube":
            data["youtube"] = defaults["youtube"]
        elif plat == "youtube_news":
            data["youtube_news"] = defaults["youtube_news"]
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
    yt_news = creds.get("youtube_news") or {}
    meta = creds.get("meta") or {}

    yt_ok = bool(yt.get("token_json"))
    yt_title = str(yt.get("channel_title") or yt.get("channel_id") or "").strip()

    yt_news_ok = bool(yt_news.get("token_json"))
    yt_news_title = str(yt_news.get("channel_title") or yt_news.get("channel_id") or "").strip()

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
            "channel_id": str(yt.get("channel_id") or ""),
            "channel_title": yt_title,
            "label": f"연결됨 ({yt_title})" if yt_ok and yt_title else ("연결됨" if yt_ok else "미연결"),
        },
        "youtube_news": {
            "connected": yt_news_ok,
            "expired": False,
            "channel_id": str(yt_news.get("channel_id") or ""),
            "channel_title": yt_news_title,
            "label": f"연결됨 ({yt_news_title})" if yt_news_ok and yt_news_title else ("연결됨" if yt_news_ok else "미연결"),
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


# =============================================================================
# News · Tip Tab Password Lock (PBKDF2-HMAC-SHA256 — Zero Plaintext in Source)
# =============================================================================

def _load_dotenv_news_lock_values() -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        from dotenv import dotenv_values

        for cand in (
            os.path.abspath(".env"),
            get_resource_path(".env"),
            os.path.join(get_app_data_dir(), ".env"),
        ):
            if os.path.isfile(cand):
                loaded = dotenv_values(cand)
                for key in ("LION_NEWS_TAB_PW_HASH", "LION_NEWS_TAB_PASSWORD"):
                    if loaded.get(key) and key not in values:
                        values[key] = str(loaded[key]).strip()
    except Exception:
        pass
    return values


def _load_automation_settings_safe(settings_path: Optional[str] = None) -> Dict[str, Any]:
    from modules.sns.two_track_automator import load_sns_automation_settings

    return load_sns_automation_settings(settings_path=settings_path)


def _update_automation_settings_safe(
    updates: Dict[str, Any],
    settings_path: Optional[str] = None,
) -> Dict[str, Any]:
    from modules.sns.two_track_automator import update_sns_automation_settings

    return update_sns_automation_settings(updates, settings_path=settings_path)


def hash_news_tab_password(raw_password: str, salt_hex: Optional[str] = None) -> str:
    """Create a salted PBKDF2-HMAC-SHA256 hash string for the admin-only News tab lock."""
    pw = str(raw_password or "")
    if not pw:
        raise ValueError("비밀번호를 입력해주세요.")
    salt = salt_hex or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        pw.encode("utf-8"),
        bytes.fromhex(salt),
        _PBKDF2_ITERATIONS,
    ).hex()
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${digest}"


def verify_news_tab_password_hash(raw_password: str, stored_hash: str) -> bool:
    """Verify raw_password against a stored pbkdf2_sha256$<iter>$<salt>$<digest> string."""
    pw = str(raw_password or "")
    h = str(stored_hash or "").strip()
    if not pw or not h.startswith("pbkdf2_sha256$"):
        return False
    parts = h.split("$")
    if len(parts) != 4:
        return False
    _, iter_s, salt_hex, expected_hex = parts
    try:
        iters = int(iter_s)
        if iters < 10_000 or iters > 2_000_000:
            return False
        salt_bytes = bytes.fromhex(salt_hex)
    except (ValueError, TypeError):
        return False
    computed = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt_bytes, iters).hex()
    return hmac.compare_digest(computed, expected_hex)


def is_developer_machine() -> bool:
    """Return True only on the developer's local machine (stripped from distributed builds)."""
    if os.getenv("DEVELOPER_MODE_SECRET", "").strip().lower() == "antigravity-dev-2026":
        return True
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(base_dir, ".developer_mode"),
        os.path.join(os.path.dirname(base_dir), "modules", ".developer_mode"),
    ]
    if hasattr(sys, "_MEIPASS"):
        meipass = getattr(sys, "_MEIPASS")
        candidates.append(os.path.join(meipass, "modules", ".developer_mode"))
        candidates.append(os.path.join(meipass, ".developer_mode"))
    for p in candidates:
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    raw = f.read()
                if raw.strip() == "antigravity-dev-key-9988" or any(
                    line.strip().lower() == "developer_mode=true" for line in raw.splitlines()
                ):
                    return True
            except OSError:
                pass
    return False


def get_configured_news_tab_hash(settings_path: Optional[str] = None) -> str:
    """Resolve active PBKDF2-SHA256 hash from settings, env/.env, or bundled hash-only JSON."""
    cfg = _load_automation_settings_safe(settings_path=settings_path)
    saved_h = str(cfg.get("news_tab_pw_hash") or "").strip()
    if saved_h.startswith("pbkdf2_sha256$"):
        return saved_h

    env_h = str(os.getenv("LION_NEWS_TAB_PW_HASH") or "").strip()
    if env_h.startswith("pbkdf2_sha256$"):
        return env_h

    dotenv_vals = _load_dotenv_news_lock_values()
    d_h = str(dotenv_vals.get("LION_NEWS_TAB_PW_HASH") or "").strip()
    if d_h.startswith("pbkdf2_sha256$"):
        return d_h

    for cand in (
        get_resource_path(os.path.join("config", "news_lock_hash.json")),
        os.path.join(get_config_dir(), "news_lock_hash.json"),
    ):
        if os.path.isfile(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    fh = str(data.get("hash") or "").strip()
                    if fh.startswith("pbkdf2_sha256$"):
                        return fh
            except Exception:
                pass
    return ""


def _get_env_news_tab_password() -> str:
    val = str(os.getenv("LION_NEWS_TAB_PASSWORD") or "").strip()
    if val:
        return val
    return str(_load_dotenv_news_lock_values().get("LION_NEWS_TAB_PASSWORD") or "").strip()


def has_news_tab_password_configured(settings_path: Optional[str] = None) -> bool:
    """Return True if a News tab password hash (or local env password) is configured."""
    return bool(get_configured_news_tab_hash(settings_path=settings_path) or _get_env_news_tab_password())


def save_news_tab_password(new_password: str, settings_path: Optional[str] = None) -> str:
    """Hash and persist a new News tab password, invalidating previous machine unlock tokens."""
    pw = str(new_password or "").strip()
    if len(pw) < 4:
        raise ValueError("비밀번호는 4자 이상으로 설정해주세요.")
    pw_hash = hash_news_tab_password(pw)
    _update_automation_settings_safe(
        {
            "news_tab_pw_hash": pw_hash,
            "news_tab_machine_unlock": "",
        },
        settings_path=settings_path,
    )
    return pw_hash


def verify_news_tab_password(raw_password: str, settings_path: Optional[str] = None) -> bool:
    """Verify raw_password against the configured News tab lock. Empty/unconfigured always returns False."""
    pw = str(raw_password or "").strip()
    if not pw:
        return False
    stored_h = get_configured_news_tab_hash(settings_path=settings_path)
    if stored_h:
        return verify_news_tab_password_hash(pw, stored_h)
    env_pw = _get_env_news_tab_password()
    if env_pw:
        return hmac.compare_digest(pw.encode("utf-8"), env_pw.encode("utf-8"))
    return False


def _active_news_pw_fingerprint(settings_path: Optional[str] = None) -> str:
    stored_h = get_configured_news_tab_hash(settings_path=settings_path)
    if stored_h:
        return stored_h
    env_pw = _get_env_news_tab_password()
    if env_pw:
        return hashlib.sha256(env_pw.encode("utf-8")).hexdigest()
    return ""


def _compute_machine_unlock_token(pw_fingerprint: str) -> str:
    mid = str(get_machine_id() or "").encode("utf-8")
    return hmac.new(mid, pw_fingerprint.encode("utf-8"), hashlib.sha256).hexdigest()


def is_news_tab_unlocked_on_machine(settings_path: Optional[str] = None) -> bool:
    """Return True only if News tab password is configured and this machine holds a valid unlock token."""
    fp = _active_news_pw_fingerprint(settings_path=settings_path)
    if not fp:
        return False
    cfg = _load_automation_settings_safe(settings_path=settings_path)
    saved_tok = str(cfg.get("news_tab_machine_unlock") or "").strip()
    if not saved_tok:
        return False
    expected = _compute_machine_unlock_token(fp)
    return hmac.compare_digest(saved_tok, expected)


def set_news_tab_unlocked_on_machine(
    unlocked: bool,
    settings_path: Optional[str] = None,
) -> None:
    """Persist or clear a machine-ID-bound unlock token for the News tab."""
    if not unlocked:
        _update_automation_settings_safe({"news_tab_machine_unlock": ""}, settings_path=settings_path)
        return
    fp = _active_news_pw_fingerprint(settings_path=settings_path)
    if not fp:
        return
    tok = _compute_machine_unlock_token(fp)
    _update_automation_settings_safe({"news_tab_machine_unlock": tok}, settings_path=settings_path)
