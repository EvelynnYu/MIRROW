"""Main-chat model profiles and safe ``.env`` selection persistence.

Provider credentials remain backend-only.  The frontend receives stable profile
ids, labels and capability/availability flags, never keys or provider URLs.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Mapping
from voice_manager.native_input import model_accepts_audio


DEFAULT_PROFILE_ID = "deepseek-pro"
ACTIVE_PROFILE_ENV = "MAIN_CHAT_MODEL_PROFILE"
_ENV_PATH = Path(__file__).with_name(".env")
_ENV_LOCK = threading.RLock()


@dataclass(frozen=True)
class MainModelProfile:
    id: str
    label: str
    provider: str
    model: str
    api_key: str
    base_url: str
    supports_vision: bool
    missing_env: tuple[str, ...] = ()
    station_id: str = ""
    station_name: str = ""
    group_id: str = ""
    group_label: str = ""
    source_label: str = ""
    billing_label: str = ""
    supports_audio: bool = False
    retired: bool = False

    @property
    def available(self) -> bool:
        if self.retired:
            return False
        if self.provider == "google-vertex":
            return bool(self.base_url and self.model and not self.missing_env)
        return bool(self.api_key and self.base_url and self.model)

    def public_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "model": self.model,
            "supports_vision": self.supports_vision,
            "supports_audio": self.supports_audio,
            "available": self.available,
            "retired": self.retired,
            "missing_env": list(self.missing_env) if not self.available else [],
            "group_id": self.group_id or self.id,
            "group_label": self.group_label or self.label,
            "source_label": self.source_label,
            "billing_label": self.billing_label,
        }


def normalize_openai_base_url(url: str) -> str:
    """Convert a configured endpoint into the base URL expected by AsyncOpenAI."""
    value = str(url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if value.endswith(suffix):
            return value[: -len(suffix)]
    return value


def _missing(env: Mapping[str, str], *names: str) -> tuple[str, ...]:
    return tuple(name for name in names if not str(env.get(name) or "").strip())


def _google_aistudio_profile(
    env: Mapping[str, str],
    *,
    profile_id: str,
    model: str,
    group_id: str,
    group_label: str,
    price_detail: str,
) -> MainModelProfile:
    from api_sources.google_official import AISTUDIO_BASE_URL, AISTUDIO_KEY_ENV, AISTUDIO_STATION_ID

    key = str(env.get(AISTUDIO_KEY_ENV) or "").strip()
    audio_enabled = model_accepts_audio(model, AISTUDIO_BASE_URL)
    return MainModelProfile(
        id=profile_id,
        label=f"Google 官方 · AI Studio（赠金） · {group_label}",
        provider="openai-compatible",
        model=model,
        api_key=key,
        base_url=AISTUDIO_BASE_URL,
        supports_vision=True,
        supports_audio=audio_enabled,
        missing_env=() if key else (AISTUDIO_KEY_ENV,),
        station_id=AISTUDIO_STATION_ID,
        station_name="Google 官方 · AI Studio（赠金）",
        group_id=group_id,
        group_label=group_label,
        source_label="Google 官方 · AI Studio（赠金）",
        billing_label=" · ".join(
            part
            for part in (
                "按量 · 赠金",
                price_detail,
                "主聊天请求 medium",
                "语音直传已开启" if audio_enabled else "",
            )
            if part
        ),
    )


def _google_vertex_profile(
    env: Mapping[str, str],
    *,
    profile_id: str,
    model: str,
    group_id: str,
    group_label: str,
    price_detail: str,
) -> MainModelProfile:
    from api_sources.google_official import (
        VERTEX_STATION_ID,
        vertex_credential_state,
        vertex_openai_base_url,
    )

    state = vertex_credential_state(env)
    base_url = vertex_openai_base_url(env) if state["ready"] else ""
    audio_enabled = model_accepts_audio(model, base_url or "https://aiplatform.googleapis.com")
    return MainModelProfile(
        id=profile_id,
        label=f"Google 官方 · Vertex AI（赠金） · {group_label}",
        provider="google-vertex",
        model=model,
        api_key="",
        base_url=base_url,
        supports_vision=True,
        supports_audio=audio_enabled,
        missing_env=state["missing"],
        station_id=VERTEX_STATION_ID,
        station_name="Google 官方 · Vertex AI（赠金）",
        group_id=group_id,
        group_label=group_label,
        source_label="Google 官方 · Vertex AI（赠金）",
        billing_label=" · ".join(
            part
            for part in (
                "按量 · 赠金",
                price_detail,
                "主聊天请求 medium",
                "语音直传已开启" if audio_enabled else "",
            )
            if part
        ),
    )


def get_main_model_profiles(env: Mapping[str, str] | None = None) -> dict[str, MainModelProfile]:
    source = os.environ if env is None else env
    deepseek_url = str(source.get("DEEPSEEK_API_URL") or "https://api.deepseek.com/v1/chat/completions")
    flash_url = str(source.get("DEEPSEEK_FLASH_API_URL") or deepseek_url)
    flash_model = str(source.get("DEEPSEEK_FLASH_MODEL") or "deepseek-v4-flash-vision-exp")
    flash_key_env = "DEEPSEEK_FLASH_API_KEY" if str(source.get("DEEPSEEK_FLASH_API_KEY") or "").strip() else "DEEPSEEK_API_KEY"
    crazyrouter_url = str(source.get("CRAZYROUTER_API_URL") or "https://api.openai.com/v1/chat/completions")
    glm_url = str(source.get("GLM_API_URL") or "https://open.bigmodel.cn/api/paas/v4/chat/completions")
    gemini_model = str(source.get("CRAZYROUTER_GEMINI_MODEL") or "gemini-3.8-flash")

    return {
        "deepseek-pro": MainModelProfile(
            id="deepseek-pro",
            label="DS Pro",
            provider="deepseek",
            model=str(source.get("DEEPSEEK_MODEL") or "deepseek-v4-pro"),
            api_key=str(source.get("DEEPSEEK_API_KEY") or ""),
            base_url=normalize_openai_base_url(deepseek_url),
            supports_vision=False,
            missing_env=_missing(source, "DEEPSEEK_API_KEY"),
            station_id="deepseek_main",
            station_name="DeepSeek 配置线路",
            source_label="DeepSeek 配置线路",
        ),
        "deepseek-flash": MainModelProfile(
            id="deepseek-flash",
            label="DS 官方 Flash",
            provider="deepseek",
            model=flash_model,
            api_key=str(source.get(flash_key_env) or ""),
            base_url=normalize_openai_base_url(flash_url),
            supports_vision="vision" in flash_model.lower(),
            missing_env=_missing(source, flash_key_env),
            station_id="deepseek_direct",
            station_name="DeepSeek 官方",
            source_label="DeepSeek 官方",
            billing_label="按量",
        ),
        "gemini-3.8-flash": MainModelProfile(
            id="gemini-3.8-flash",
            label="Gemini 3.8 Flash",
            provider="openai-compatible",
            model=gemini_model,
            api_key=str(source.get("CRAZYROUTER_API_KEY") or ""),
            base_url=normalize_openai_base_url(crazyrouter_url),
            supports_vision=True,
            missing_env=_missing(source, "CRAZYROUTER_API_KEY"),
            source_label="OpenAI 兼容渠道",
            billing_label="按量 · 主聊天请求 low",
            supports_audio=model_accepts_audio(gemini_model, crazyrouter_url),
        ),
        "glm-5.3-flash": MainModelProfile(
            id="glm-5.3-flash",
            label="GLM 5.3 Flash",
            provider="openai-compatible",
            model=str(source.get("GLM_CHAT_MODEL") or "glm-5.3-flash"),
            api_key=str(source.get("GLM_API_KEY") or ""),
            base_url=normalize_openai_base_url(glm_url),
            supports_vision=True,
            missing_env=_missing(source, "GLM_API_KEY"),
            source_label="智谱配置线路",
        ),
        "google-aistudio-gemini-4-carbon": _google_aistudio_profile(
            source,
            profile_id="google-aistudio-gemini-4-carbon",
            model="gemini-4-carbon",
            group_id="gemini-4-carbon",
            group_label="Gemini 4 Carbon",
            price_detail="输入$4 / 输出$20 / 缓存读$0.20 / 百万 token",
        ),
        "google-aistudio-gemini-4-helium": _google_aistudio_profile(
            source,
            profile_id="google-aistudio-gemini-4-helium",
            model="gemini-helium",
            group_id="gemini-4-helium",
            group_label="Gemini Helium",
            price_detail="输入$1.50 / 输出$7.50 / 缓存读$0.075 / 百万 token",
        ),
        "google-vertex-gemini-4-carbon": _google_vertex_profile(
            source,
            profile_id="google-vertex-gemini-4-carbon",
            model="google/gemini-4-carbon",
            group_id="gemini-4-carbon",
            group_label="Gemini 4 Carbon",
            price_detail="输入$4 / 输出$20 / 缓存读$0.20 / 百万 token",
        ),
        "google-vertex-gemini-4-helium": _google_vertex_profile(
            source,
            profile_id="google-vertex-gemini-4-helium",
            model="google/gemini-helium",
            group_id="gemini-4-helium",
            group_label="Gemini Helium",
            price_detail="输入$1.50 / 输出$7.50 / 缓存读$0.075 / 百万 token",
        ),
    }


def get_main_model_profile(profile_id: str, env: Mapping[str, str] | None = None) -> MainModelProfile:
    profiles = get_main_model_profiles(env)
    try:
        return profiles[profile_id]
    except KeyError as exc:
        raise ValueError(f"未知主聊天模型配置: {profile_id}") from exc


def resolve_startup_profile(
    env: Mapping[str, str] | None = None,
    *,
    profiles: Mapping[str, MainModelProfile] | None = None,
) -> MainModelProfile | None:
    """Honor a saved choice. Only an unconfigured installation uses catalog order."""
    source = os.environ if env is None else env
    profiles = get_main_model_profiles(source) if profiles is None else profiles
    requested = str(source.get(ACTIVE_PROFILE_ENV) or "").strip()
    if requested:
        return profiles.get(requested) or profiles.get(DEFAULT_PROFILE_ID)
    return next((p for p in profiles.values() if not p.retired and p.available), None) or profiles[DEFAULT_PROFILE_ID]


def get_configured_profile_id(env: Mapping[str, str] | None = None) -> str:
    profile = resolve_startup_profile(env)
    return profile.id if profile else DEFAULT_PROFILE_ID


def persist_main_model_profile(profile_id: str, env_path: Path | str = _ENV_PATH) -> None:
    """Persist only the non-secret active profile id, preserving all other env lines."""
    get_main_model_profile(profile_id)
    target = Path(env_path)
    with _ENV_LOCK:
        original = target.read_text(encoding="utf-8") if target.exists() else ""
        newline = "\r\n" if "\r\n" in original else "\n"
        lines = original.splitlines()
        replacement = f"{ACTIVE_PROFILE_ENV}={profile_id}"
        updated: list[str] = []
        replaced = False
        for line in lines:
            if line.lstrip().startswith(f"{ACTIVE_PROFILE_ENV}="):
                if not replaced:
                    updated.append(replacement)
                    replaced = True
                continue
            updated.append(line)
        if not replaced:
            if updated and updated[-1].strip():
                updated.append("")
            updated.append(replacement)
        rendered = newline.join(updated) + newline

        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        os.environ[ACTIVE_PROFILE_ENV] = profile_id


def public_main_model_state(active_profile_id: str | None = None) -> dict:
    profiles = get_main_model_profiles()
    active = active_profile_id or get_configured_profile_id()
    if active not in profiles:
        active = DEFAULT_PROFILE_ID
    return {
        "active_profile_id": active,
        "profiles": [profile.public_dict() for profile in profiles.values() if not profile.retired or profile.id == active],
    }


__all__ = [
    "ACTIVE_PROFILE_ENV",
    "DEFAULT_PROFILE_ID",
    "MainModelProfile",
    "get_configured_profile_id",
    "get_main_model_profile",
    "get_main_model_profiles",
    "normalize_openai_base_url",
    "persist_main_model_profile",
    "public_main_model_state",
    "resolve_startup_profile",
]
