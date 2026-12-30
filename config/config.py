import os
import time
from dotenv import load_dotenv, dotenv_values
import sys
import datetime
from datetime import date

# 실행 파일 또는 스크립트 기준 경로 설정
if getattr(sys, 'frozen', False):
    # 실행 파일로 실행된 경우 (PyInstaller 등으로 빌드된 경우)
    base_dir = os.path.dirname(sys.executable)
    # 상위 디렉토리 확인 (배포 구조에 따라 조정)
    if not os.path.exists(os.path.join(base_dir, '.env')):
        parent_dir = os.path.dirname(base_dir)
        if os.path.exists(os.path.join(parent_dir, '.env')):
            base_dir = parent_dir
else:
    # 스크립트로 실행된 경우
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# .env 파일 경로 (프로젝트/실행폴더 및 Windows/Mac 공통 데이터 폴더 모두 지원)
env_path = os.path.join(base_dir, '.env')
user_data_env_path = os.path.join(os.path.expanduser('~'), 'Documents', '블로그자동화_데이터', '.env')

if os.path.exists(user_data_env_path):
    load_dotenv(dotenv_path=user_data_env_path)
if os.path.exists(env_path):
    load_dotenv(dotenv_path=env_path, override=True)
print(f"ENV 파일 경로: {env_path if os.path.exists(env_path) else user_data_env_path}")

class Config:
    """애플리케이션 설정"""
    
    # 플래그: True로 설정하면 자동 로그인 사용
    AUTO_LOGIN = True
    
    # 네이버 로그인 정보 (환경 변수에서 가져옴)
    NAVER_ID = os.getenv('NAVER_ID', '')
    NAVER_PW = os.getenv('NAVER_PW', '')
    
    # GPT API 키 (환경 변수에서 가져옴)
    GPT_API_KEY = os.getenv('OPENAI_API_KEY', '')  # 환경 변수에서 API 키 가져오기
    
    # 기본 이미지 폴더
    DEFAULT_IMAGES_FOLDER = "default_images"
    
    # 로깅 설정
    LOG_LEVEL = "INFO"
    LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    
    # 현재 날짜 기준 폴더 생성
    @staticmethod
    def get_date_folder():
        """현재 날짜 기준 폴더 경로 반환"""
        today = date.today()
        return f"{today.year}-{today.month:02d}-{today.day:02d}"
    
    # 시스템 경로 관련 설정
    @staticmethod
    def get_abs_path(rel_path):
        """상대 경로를 절대 경로로 변환"""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_dir, rel_path)

    # Core-Top-Tier Gemini-first central AI model routing (all IDs configurable via .env)
    _TIER_ENV_DEFAULTS = {
        "fast": ("AI_MODEL_FAST", "gemini-3.5-flash-lite"),
        "main": ("AI_MODEL_MAIN", "gemini-4-helium"),
        "high": ("AI_MODEL_HIGH", "gemini-4-carbon"),
        "fallback_gemini": ("AI_MODEL_FALLBACK_GEMINI", "gemini-3.5-flash-lite"),
        "high_fallback": ("AI_MODEL_HIGH_FALLBACK", "gemini-4-carbon"),
        "video": ("AI_MODEL_VIDEO", "gemini-4-helium"),
        "audio": ("AI_MODEL_AUDIO", "gemini-3.5-flash-lite"),
        "audio_fallback": ("AI_MODEL_AUDIO_FALLBACK", "whisper-1"),
        "image": ("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-lite-image"),
        "tts_primary": ("AI_MODEL_TTS_PRIMARY", "gemini-3.8-flash-lite-tts"),
        "tts_fallback": ("AI_MODEL_TTS_FALLBACK", "gemini-3.8-flash-tts"),
        "openai_fast": ("AI_MODEL_OPENAI_FAST", "gpt-6-luna"),
        "openai_main": ("AI_MODEL_OPENAI_MAIN", "gpt-6-luna"),
        "openai_high": ("AI_MODEL_OPENAI_HIGH", "gpt-6.1-terra"),
    }

    _NO_MINIMAL_THINKING_TOKENS = (
        "gemini-4-carbon",
        "gemini-4-neon",
        "gemini-3.1-pro",
        "gemini-3.8-flash",
        "gemini-3-pro",
    )

    _LEGACY_GEMINI_TO_FALLBACK = {
        "gemini-1.5-flash",
        "models/gemini-1.5-flash",
        "gemini-1.5-pro",
        "models/gemini-1.5-pro",
        "gemini-2.0-flash",
        "gemini-2.0-flash-lite",
        "models/gemini-2.0-flash",
        "models/gemini-2.0-flash-lite",
        "gemini-2.5-flash",
        "models/gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "models/gemini-2.5-flash-lite",
        "gemini-2.5-pro",
        "models/gemini-2.5-pro",
        "gemini-3.1-flash-lite",
        "models/gemini-3.1-flash-lite",
        "gemini-3.1-flash-lite-preview",
        "models/gemini-3.1-flash-lite-preview",
    }

    _LEGACY_OPENAI_TO_MAIN = {
        "gpt-3.5-turbo",
        "gpt-4o-mini",
        "gpt-4.1-mini",
        "gpt-4.1-nano",
        "gpt-5-mini",
        "gpt-5-nano",
        "gpt-5.4-nano",
    }

    _LEGACY_OPENAI_TO_HIGH = {
        "gpt-4o",
        "gpt-4.1",
        "gpt-5",
        "gpt-5.4",
    }

    @staticmethod
    def _read_dotenv_map() -> dict:
        values = {}
        for cand in (user_data_env_path, env_path):
            if cand and os.path.isfile(cand):
                try:
                    loaded = dotenv_values(cand)
                    for k, v in loaded.items():
                        if v is not None and str(v).strip():
                            values[k] = str(v).strip()
                except Exception:
                    pass
        return values

    @staticmethod
    def get_env_setting(key: str, default: str = "") -> str:
        val = os.getenv(key)
        if val is not None and str(val).strip():
            return str(val).strip()
        dotenv_map = Config._read_dotenv_map()
        dv = dotenv_map.get(key)
        if dv is not None and str(dv).strip():
            return str(dv).strip()
        return default

    @staticmethod
    def is_gemini_model(model_name: str) -> bool:
        return "gemini" in str(model_name or "").strip().lower()

    @staticmethod
    def get_provider_priority() -> str:
        raw = Config.get_env_setting("AI_PROVIDER_PRIORITY", "gemini").strip().lower()
        return "openai" if raw == "openai" else "gemini"

    @staticmethod
    def prefer_gemini() -> bool:
        return Config.get_provider_priority() != "openai"

    @staticmethod
    def get_model(tier: str) -> str:
        """Resolve active model ID for a logical tier from env/.env with legacy migration."""
        norm_tier = str(tier or "main").strip().lower()
        env_key, default_model = Config._TIER_ENV_DEFAULTS.get(norm_tier, ("AI_MODEL_MAIN", "gemini-4-helium"))
        raw = Config.get_env_setting(env_key, default_model)
        if norm_tier == "fallback_gemini" and raw == default_model:
            gm = Config.get_env_setting("GEMINI_MODEL", "")
            if gm:
                raw = gm
        if not raw:
            raw = default_model
        return Config.migrate_legacy_model(raw, preserve_tier=norm_tier)

    @staticmethod
    def get_gemini_model_for_tier(tier: str = "main") -> str:
        """Resolve a guaranteed Gemini model ID for the requested logical tier."""
        norm_tier = str(tier or "main").strip().lower()
        m = Config.get_model(norm_tier)
        if Config.is_gemini_model(m):
            return m
        if norm_tier == "high":
            fb = Config.get_model("high_fallback")
            return fb if Config.is_gemini_model(fb) else "gemini-4-carbon"
        if norm_tier == "video":
            fb = Config.get_model("video")
            return fb if Config.is_gemini_model(fb) else "gemini-4-helium"
        if norm_tier == "audio":
            fb = Config.get_model("audio")
            return fb if Config.is_gemini_model(fb) else "gemini-3.5-flash-lite"
        fb = Config.get_model("fallback_gemini")
        return fb if Config.is_gemini_model(fb) else "gemini-3.5-flash-lite"

    @staticmethod
    def get_openai_model(tier: str = "main") -> str:
        """Resolve a guaranteed OpenAI model ID for the requested logical tier (never returns gemini-*)."""
        norm_tier = str(tier or "main").strip().lower()
        m = Config.get_model(norm_tier)
        if m and not Config.is_gemini_model(m):
            return m
        if norm_tier == "high":
            return Config.get_model("openai_high")
        if norm_tier == "fast":
            return Config.get_model("openai_fast")
        return Config.get_model("openai_main")

    @staticmethod
    def migrate_legacy_model(model_name: str, preserve_tier: str = "") -> str:
        """Auto-migrate retired or shutting-down model IDs to active targets."""
        raw = str(model_name or "").strip()
        if not raw:
            return Config._TIER_ENV_DEFAULTS.get(preserve_tier or "main", ("", "gemini-4-helium"))[1]
        low = raw.lower()
        if low in Config._LEGACY_GEMINI_TO_FALLBACK:
            return Config.get_env_setting("AI_MODEL_FALLBACK_GEMINI", "gemini-3.5-flash-lite")
        if low in ("gemini-2.5-flash-image", "models/gemini-2.5-flash-image"):
            return Config.get_env_setting("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-lite-image")
        if low in ("gemini-3.1-flash-tts-preview", "models/gemini-3.1-flash-tts-preview"):
            return Config.get_env_setting("AI_MODEL_TTS_PRIMARY", "gemini-3.8-flash-lite-tts")
        if low in ("gemini-4-hydrogen", "models/gemini-4-hydrogen"):
            cand = Config.get_env_setting("AI_MODEL_MAIN", "gemini-4-helium")
            return cand if Config.is_gemini_model(cand) else "gemini-4-helium"
        if low in Config._LEGACY_OPENAI_TO_MAIN:
            return Config.get_env_setting("AI_MODEL_OPENAI_MAIN", "gpt-6-luna")
        if low in Config._LEGACY_OPENAI_TO_HIGH:
            return Config.get_env_setting("AI_MODEL_OPENAI_HIGH", "gpt-6.1-terra")
        return raw

    @staticmethod
    def resolve_selected_models(raw_models=None, has_openai: bool = True, has_gemini: bool = True) -> list:
        """Normalize, migrate, deduplicate, and order selected models respecting AI_PROVIDER_PRIORITY."""
        migrated = []
        for m in (raw_models or []):
            m_clean = Config.migrate_legacy_model(m)
            if m_clean and m_clean not in migrated:
                migrated.append(m_clean)

        gemini_main = Config.get_gemini_model_for_tier("main")
        gemini_fb = Config.get_model("fallback_gemini")
        openai_main = Config.get_openai_model("main")

        gemini_list = [m for m in migrated if Config.is_gemini_model(m)]
        openai_list = [m for m in migrated if not Config.is_gemini_model(m)]
        had_openai_in_raw = bool(openai_list)

        if has_gemini:
            if not gemini_list:
                gemini_list = [gemini_main]
                if gemini_fb and gemini_fb not in gemini_list:
                    gemini_list.append(gemini_fb)
            elif (
                Config.prefer_gemini()
                and had_openai_in_raw
                and gemini_list == [gemini_fb]
                and gemini_main != gemini_fb
            ):
                gemini_list = [gemini_main, gemini_fb]

        if not openai_list and has_openai:
            openai_list = [openai_main]

        if Config.prefer_gemini():
            if has_gemini:
                ordered = gemini_list + openai_list
            elif has_openai:
                ordered = openai_list + gemini_list
            else:
                ordered = gemini_list + openai_list
        else:
            if has_openai:
                ordered = openai_list + gemini_list
            else:
                ordered = gemini_list + openai_list

        deduped = []
        for m in ordered:
            if m and m not in deduped:
                deduped.append(m)
        return deduped or [gemini_main, gemini_fb]

    @staticmethod
    def is_openai_reasoning_model(model_name: str) -> bool:
        low = str(model_name or "").strip().lower()
        return low.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))

    @staticmethod
    def _cap_text_content(messages: list, max_chars: int) -> list:
        """Prevent accidental long-context surcharge (>272K tokens) by capping overly huge text payloads."""
        if not max_chars or max_chars <= 0:
            return messages
        total = 0
        out = []
        for msg in messages:
            if not isinstance(msg, dict):
                out.append(msg)
                continue
            content = msg.get("content")
            if isinstance(content, str):
                remaining = max(0, max_chars - total)
                if len(content) > remaining:
                    content = content[:remaining]
                total += len(content)
                new_msg = dict(msg)
                new_msg["content"] = content
                out.append(new_msg)
            elif isinstance(content, list):
                new_parts = []
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text":
                        txt = str(part.get("text") or "")
                        remaining = max(0, max_chars - total)
                        if len(txt) > remaining:
                            txt = txt[:remaining]
                        total += len(txt)
                        np_d = dict(part)
                        np_d["text"] = txt
                        new_parts.append(np_d)
                    else:
                        new_parts.append(part)
                new_msg = dict(msg)
                new_msg["content"] = new_parts
                out.append(new_msg)
            else:
                out.append(msg)
        return out

    @staticmethod
    def build_openai_chat_kwargs(
        model: str,
        messages: list,
        max_tokens: int = 2000,
        temperature: float = 0.7,
        reasoning_effort: str = "low",
        response_format=None,
        prompt_cache_key: str = "",
    ) -> dict:
        """Build OpenAI Chat Completions kwargs compatible with GPT-6/5 reasoning and legacy models."""
        eff_model = Config.migrate_legacy_model(model)
        safe_max_chars = int(Config.get_env_setting("AI_MAX_INPUT_CHARS", "180000") or "180000")
        capped_messages = Config._cap_text_content(messages, safe_max_chars)
        kwargs = {
            "model": eff_model,
            "messages": capped_messages,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format

        if Config.is_openai_reasoning_model(eff_model):
            effort = str(reasoning_effort or "low").strip().lower()
            if effort not in ("none", "low", "medium", "high", "xhigh", "max"):
                effort = "low"
            kwargs["reasoning_effort"] = effort
            # Live-probed rule: GPT-6 models reject custom temperature when reasoning_effort != "none"
            if effort == "none" and temperature is not None:
                kwargs["temperature"] = temperature
            # Add safe reasoning token headroom so visible output/JSON is never clipped
            if effort == "none":
                headroom_tokens = max(64, int(max_tokens))
            elif effort == "low":
                headroom_tokens = max(int(max_tokens) + 512, 2048)
            else:
                headroom_tokens = max(int(max_tokens) + 2048, 6000)
            kwargs["max_completion_tokens"] = headroom_tokens
            if prompt_cache_key:
                kwargs["prompt_cache_key"] = str(prompt_cache_key)[:64]
        else:
            kwargs["max_tokens"] = int(max_tokens)
            if temperature is not None:
                kwargs["temperature"] = temperature
        return kwargs

    @staticmethod
    def call_openai_chat_sdk(
        client,
        model: str,
        messages: list,
        max_tokens: int = 2000,
        temperature: float = 0.7,
        reasoning_effort: str = "low",
        response_format=None,
        prompt_cache_key: str = "",
    ) -> str:
        """Invoke OpenAI SDK chat.completions.create with safe parameter fallback on 400 mismatch."""
        kwargs = Config.build_openai_chat_kwargs(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            response_format=response_format,
            prompt_cache_key=prompt_cache_key,
        )
        try:
            resp = client.chat.completions.create(**kwargs)
        except Exception as exc:
            msg = str(exc).lower()
            if "400" in msg or "unsupported" in msg or "unknown parameter" in msg:
                retry_kw = dict(kwargs)
                changed = False
                for opt_k in ("prompt_cache_key", "temperature"):
                    if opt_k in retry_kw and (opt_k in msg or "temperature" in opt_k):
                        retry_kw.pop(opt_k, None)
                        changed = True
                if "reasoning_effort" in msg and "reasoning_effort" in retry_kw:
                    retry_kw.pop("reasoning_effort", None)
                    changed = True
                if changed:
                    resp = client.chat.completions.create(**retry_kw)
                else:
                    raise
            else:
                raise
        choices = getattr(resp, "choices", None) or []
        if not choices or not getattr(choices[0], "message", None):
            return ""
        return str(choices[0].message.content or "").strip()

    @staticmethod
    def call_openai_chat_rest(
        api_key: str,
        model: str,
        messages: list,
        max_tokens: int = 2000,
        temperature: float = 0.7,
        reasoning_effort: str = "low",
        response_format=None,
        prompt_cache_key: str = "",
        timeout: int = 60,
    ) -> str:
        """Invoke OpenAI REST /v1/chat/completions with safe parameter fallback."""
        import requests

        payload = Config.build_openai_chat_kwargs(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            response_format=response_format,
            prompt_cache_key=prompt_cache_key,
        )
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        url = "https://api.openai.com/v1/chat/completions"
        last_err = None
        for attempt in range(3):
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                last_err = RuntimeError(f"OpenAI HTTP {resp.status_code}: {resp.text[:240]}")
                continue
            if resp.status_code == 400 and attempt == 0:
                low = resp.text.lower()
                retry_payload = dict(payload)
                changed = False
                for opt_k in ("prompt_cache_key", "temperature", "reasoning_effort"):
                    if opt_k in retry_payload and opt_k in low:
                        retry_payload.pop(opt_k, None)
                        changed = True
                if changed:
                    payload = retry_payload
                    continue
            if not resp.ok:
                raise RuntimeError(f"OpenAI HTTP {resp.status_code}: {resp.text[:240]}")
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                return ""
            return str(((choices[0].get("message") or {}).get("content")) or "").strip()
        if last_err:
            raise last_err
        return ""

    @staticmethod
    def call_gemini_rest(
        api_key: str,
        model: str,
        user_parts: list,
        system_instruction: str = "",
        temperature: float = 0.7,
        max_output_tokens: int = 4096,
        thinking_level: str = "minimal",
        response_mime_type: str = "",
        response_schema=None,
        media_resolution: str = "",
        timeout: int = 60,
    ) -> str:
        """Invoke Gemini v1beta REST generateContent with thinkingLevel and thought-part filtering."""
        import requests

        eff_model = Config.migrate_legacy_model(model)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{eff_model}:generateContent"
        headers = {"x-goog-api-key": api_key}

        gen_cfg = {
            "maxOutputTokens": int(max_output_tokens),
        }
        if temperature is not None:
            gen_cfg["temperature"] = temperature
        if response_mime_type:
            gen_cfg["responseMimeType"] = response_mime_type
        if response_schema is not None:
            gen_cfg["responseSchema"] = response_schema
        if media_resolution:
            gen_cfg["mediaResolution"] = media_resolution

        eff_think = str(thinking_level or "").strip().lower()
        low_model = eff_model.lower()
        is_heavy_thinker = any(tok in low_model for tok in Config._NO_MINIMAL_THINKING_TOKENS)
        if eff_think in ("minimal", "low", "medium", "high", "xhigh") and any(
            tok in low_model for tok in ("gemini-3", "gemini-4", "gemini-helium")
        ):
            if eff_think == "minimal" and is_heavy_thinker:
                eff_think = "low"
            gen_cfg["thinkingConfig"] = {"thinkingLevel": eff_think}
            orig_max_out = int(max_output_tokens)
            if eff_think == "minimal":
                eff_max_out = max(orig_max_out, 512) if response_mime_type == "application/json" else orig_max_out
            elif eff_think == "low":
                eff_max_out = max(orig_max_out + (512 if is_heavy_thinker else 0), 1024)
            else:
                eff_max_out = max(orig_max_out + 1024, 3072)
            if eff_max_out > 32768 and orig_max_out <= 32768:
                eff_max_out = 32768
            gen_cfg["maxOutputTokens"] = eff_max_out

        payload = {
            "contents": [{"role": "user", "parts": user_parts}],
            "generationConfig": gen_cfg,
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": str(system_instruction)}]}

        last_err = None
        for attempt in range(3):
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
                if resp.status_code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    last_err = RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:240]}")
                    continue
                if resp.status_code == 400 and "thinkingConfig" in gen_cfg and attempt < 2:
                    low_err = resp.text.lower()
                    if "thinking" in low_err:
                        cur_lvl = (gen_cfg.get("thinkingConfig") or {}).get("thinkingLevel")
                        if cur_lvl == "minimal":
                            gen_cfg["thinkingConfig"] = {"thinkingLevel": "low"}
                            gen_cfg["maxOutputTokens"] = max(int(gen_cfg.get("maxOutputTokens") or 0), 1024)
                        else:
                            gen_cfg.pop("thinkingConfig", None)
                        continue
                if not resp.ok:
                    raise ValueError(f"Gemini HTTP {resp.status_code}: {resp.text[:240]}")
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise ValueError(f"Gemini empty candidates: {str(data)[:240]}")
                res_parts = ((candidates[0].get("content") or {}).get("parts")) or []
                non_thought = [
                    str(p.get("text") or "")
                    for p in res_parts
                    if isinstance(p, dict) and not p.get("thought") and p.get("text")
                ]
                all_txt = [
                    str(p.get("text") or "")
                    for p in res_parts
                    if isinstance(p, dict) and p.get("text")
                ]
                joined = "\n".join(non_thought or all_txt).strip()
                if not joined:
                    raise RuntimeError("Gemini returned empty text part.")
                return joined
            except ValueError:
                raise
            except Exception as ex:
                last_err = ex
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Gemini REST call failed: {last_err}")

    # GPT / Gemini API 설정 (하위 호환 상수 · Core-Top-Tier Gemini-first)
    AI_PROVIDER_PRIORITY = get_env_setting.__func__('AI_PROVIDER_PRIORITY', 'gemini')
    AI_MODEL_FAST = get_env_setting.__func__('AI_MODEL_FAST', 'gemini-3.5-flash-lite')
    AI_MODEL_MAIN = get_env_setting.__func__('AI_MODEL_MAIN', 'gemini-4-helium')
    AI_MODEL_HIGH = get_env_setting.__func__('AI_MODEL_HIGH', 'gemini-4-carbon')
    AI_MODEL_FALLBACK_GEMINI = get_env_setting.__func__('AI_MODEL_FALLBACK_GEMINI', 'gemini-3.5-flash-lite')
    AI_MODEL_HIGH_FALLBACK = get_env_setting.__func__('AI_MODEL_HIGH_FALLBACK', 'gemini-4-carbon')
    AI_MODEL_VIDEO = get_env_setting.__func__('AI_MODEL_VIDEO', 'gemini-4-helium')
    AI_MODEL_AUDIO = get_env_setting.__func__('AI_MODEL_AUDIO', 'gemini-3.5-flash-lite')
    AI_MODEL_AUDIO_FALLBACK = get_env_setting.__func__('AI_MODEL_AUDIO_FALLBACK', 'whisper-1')
    GEMINI_IMAGE_MODEL = get_env_setting.__func__('GEMINI_IMAGE_MODEL', 'gemini-3.1-flash-lite-image')
    AI_MODEL_TTS_PRIMARY = get_env_setting.__func__('AI_MODEL_TTS_PRIMARY', 'gemini-3.8-flash-lite-tts')
    AI_MODEL_TTS_FALLBACK = get_env_setting.__func__('AI_MODEL_TTS_FALLBACK', 'gemini-3.8-flash-tts')
    AI_MODEL_OPENAI_FAST = get_env_setting.__func__('AI_MODEL_OPENAI_FAST', 'gpt-6-luna')
    AI_MODEL_OPENAI_MAIN = get_env_setting.__func__('AI_MODEL_OPENAI_MAIN', 'gpt-6-luna')
    AI_MODEL_OPENAI_HIGH = get_env_setting.__func__('AI_MODEL_OPENAI_HIGH', 'gpt-6.1-terra')
    AI_MAX_INPUT_CHARS = int(get_env_setting.__func__('AI_MAX_INPUT_CHARS', '180000') or '180000')

    GPT_MODEL = AI_MODEL_OPENAI_MAIN
    GPT_MAX_TOKENS = 4000
    GPT_TEMPERATURE = 0.8

    # Gemini API 키 (환경 변수에서 가져옴)
    GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '')
    GEMINI_MODEL = get_env_setting.__func__('GEMINI_MODEL', AI_MODEL_FALLBACK_GEMINI)

    # AI 모델 정보 (Core-Top-Tier Gemini-first · 환율 1,400원 기준)
    AI_MODELS = {
        "gemini-4-helium": {
            "provider": "gemini",
            "name": "Gemini 4 Helium (주력·글쓰기/숏츠)",
            "context": "1M",
            "free": False,
            "input_cost_per_1k_krw": 2.10,
            "output_cost_per_1k_krw": 10.50,
            "daily_limit": 1500,
        },
        "gemini-4-carbon": {
            "provider": "gemini",
            "name": "Gemini 4 Carbon (최상급·대련/뉴스/계획)",
            "context": "1M",
            "free": False,
            "input_cost_per_1k_krw": 5.60,
            "output_cost_per_1k_krw": 28.00,
            "daily_limit": 1000,
        },
        "gemini-3.5-flash-lite": {
            "provider": "gemini",
            "name": "Gemini 3.5 Flash-Lite (초고속·단순/폴백)",
            "context": "1M",
            "free": False,
            "input_cost_per_1k_krw": 0.42,
            "output_cost_per_1k_krw": 3.50,
            "daily_limit": 1500,
        },
        "gpt-6-luna": {
            "provider": "openai",
            "name": "GPT-6 Luna (OpenAI 백업·가성비)",
            "context": "1M",
            "free": False,
            "input_cost_per_1k_krw": 0.14,
            "output_cost_per_1k_krw": 0.70,
        },
        "gpt-6.1-terra": {
            "provider": "openai",
            "name": "GPT-6.1 Terra (OpenAI 백업·고난도)",
            "context": "1M",
            "free": False,
            "input_cost_per_1k_krw": 1.40,
            "output_cost_per_1k_krw": 7.00,
        },
    }
    
    @staticmethod
    def calculate_monthly_cost(model_name, posts_per_day=10):
        """월간 비용 계산 (단순 추정, 무료 모델은 0)"""
        if model_name not in Config.AI_MODELS:
            return (0, 0)
        model = Config.AI_MODELS[model_name]
        if model.get("free"):
            return (0, 0)
        # 기본 단가(USD/1M) 추정치
        input_cost = model.get("input_cost", 0.001)
        output_cost = model.get("output_cost", 0.002)
        monthly_posts = posts_per_day * 30
        input_tokens = monthly_posts * 1000 / 1000
        output_tokens = monthly_posts * 2000 / 1000
        usd = input_tokens * input_cost + output_tokens * output_cost
        krw = usd * 1330
        return (usd, krw)
    
    # 블로그 관련 설정
    BLOG_STICKER_PATH = "assets/stickers"
    POST_SAVE_PATH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    # 폴더 정리 설정
    RETENTION_DAYS = 2  # 보관할 날짜 수


Config.GEMINI_MODEL = Config.migrate_legacy_model(Config.GEMINI_MODEL)