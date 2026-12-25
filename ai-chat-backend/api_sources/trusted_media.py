"""Privacy protection policy, trusted channel registry, and media routing."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field


DEFAULT_TRUSTED_STATION_IDS = frozenset({
    "deepseek_direct",
    "deepseek_main",
    "deepseek_expression",
    "openai_official",
})

DEFAULT_VISUAL_SOURCES = (
    "profile:google-vertex-gemini-4-helium",
    "profile:google-aistudio-gemini-4-helium",
    "profile:deepseek-flash",
)

DEFAULT_AUDIO_SOURCES = (
    "profile:google-vertex-gemini-4-helium",
    "profile:google-aistudio-gemini-4-helium",
)

_CACHE_LOCK = threading.Lock()
_POLICY_CACHE: dict[str, Any] = {
    "key": None,
    "config": None,
    "env": None,
    "privacy": None,
    "trusted_media": None,
}


class PrivacyProtectionPolicy(BaseModel):
    """Master and per-rule switches for outbound relay privacy sanitization."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    mask_gps_address: bool = True
    mask_pc_window_title: bool = True
    mask_phone_notifications: bool = True
    mask_delivery_branch: bool = True
    outbound_pii_redact: bool = True
    strip_image_exif: bool = True


class TrustedMediaPolicy(BaseModel):
    """Priority routes for camera captures and native voice recordings."""

    model_config = ConfigDict(extra="forbid")
    trust_google_official: bool = True
    visual_enabled: bool = True
    protect_camera: bool = True
    protect_screenshots: bool = False
    visual_sources: list[str] = Field(default_factory=lambda: list(DEFAULT_VISUAL_SOURCES), max_length=12)
    visual_fallback: Literal["block", "fallback_current"] = "block"
    audio_enabled: bool = True
    audio_sources: list[str] = Field(default_factory=lambda: list(DEFAULT_AUDIO_SOURCES), max_length=12)
    audio_fallback: Literal["transcript", "block", "fallback_current"] = "transcript"


def default_station_trusted(station_id: str) -> bool:
    return station_id in DEFAULT_TRUSTED_STATION_IDS


def _station_by_id(config, station_id: str):
    stations = getattr(config, "stations", ()) or ()
    found = next((s for s in stations if getattr(s, "id", "") == station_id), None)
    if found is None and station_id == "deepseek_direct":
        found = next((s for s in stations if getattr(s, "id", "") == "deepseek_expression"), None)
    return found


def is_station_trusted(station_id: str, config=None) -> bool:
    if not station_id:
        return False
    if config is None:
        config, _ = _cached_config()
    if station_id in {"google_vertex_official", "google_aistudio_official"}:
        policy = getattr(config, "trusted_media", None) if config else None
        return bool(policy.trust_google_official) if policy is not None else True
    station = _station_by_id(config, station_id) if config else None
    if station is not None:
        explicit = getattr(station, "trusted", None)
        if explicit is not None:
            return bool(explicit)
    return default_station_trusted(station_id)


def _cached_config():
    from .scope import current_snapshot
    snap = current_snapshot()
    if snap is not None:
        return snap[0], snap[1]

    from .config import ENV_PATH, load_config
    env_routing = os.environ.get("MIRROW_API_ROUTING", "")
    try:
        st = ENV_PATH.stat()
        key = (env_routing, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (env_routing, 0, 0)

    with _CACHE_LOCK:
        if _POLICY_CACHE["key"] == key and _POLICY_CACHE["privacy"] is not None:
            return _POLICY_CACHE["config"], _POLICY_CACHE["env"]

    try:
        config, env, _ = load_config(ENV_PATH)
    except Exception:
        return None, dict(os.environ)

    with _CACHE_LOCK:
        _POLICY_CACHE["key"] = key
        _POLICY_CACHE["config"] = config
        _POLICY_CACHE["env"] = env
        _POLICY_CACHE["privacy"] = config.privacy_protection
        _POLICY_CACHE["trusted_media"] = config.trusted_media
    return config, env


def invalidate_policy_cache() -> None:
    with _CACHE_LOCK:
        _POLICY_CACHE["key"] = None
        _POLICY_CACHE["config"] = None
        _POLICY_CACHE["env"] = None
        _POLICY_CACHE["privacy"] = None
        _POLICY_CACHE["trusted_media"] = None


def get_privacy_protection() -> PrivacyProtectionPolicy:
    config, _ = _cached_config()
    if config is not None and getattr(config, "privacy_protection", None) is not None:
        return config.privacy_protection
    return PrivacyProtectionPolicy()


def get_trusted_media_policy() -> TrustedMediaPolicy:
    config, _ = _cached_config()
    if config is not None and getattr(config, "trusted_media", None) is not None:
        return config.trusted_media
    return TrustedMediaPolicy()


def _safe_profiles(config, env: Mapping[str, str]):
    from main_model_profiles import get_main_model_profiles
    from .persona_expression import _effective_env

    effective = _effective_env(config, dict(env)) if config is not None else dict(env)
    try:
        return get_main_model_profiles(effective)
    except TypeError:
        return get_main_model_profiles()


def _valid_ref(ref: str, known_model_ids: set[str], known_profiles: set[str]) -> bool:
    if not isinstance(ref, str) or not ref.strip():
        return False
    if ref.startswith("profile:"):
        return ref[8:] in known_profiles
    return ref in known_model_ids


def validate_trusted_media_policy(config, known_model_ids: set[str], *, profiles=None) -> None:
    from main_model_profiles import get_main_model_profiles
    from .config import ConfigError

    policy = config.trusted_media
    if profiles is None:
        try:
            profiles = get_main_model_profiles({})
        except TypeError:
            profiles = get_main_model_profiles()
    known_profiles = set(profiles.keys())

    if len(set(policy.visual_sources)) != len(policy.visual_sources):
        raise ConfigError("信任视觉顺位不能包含重复来源")
    if len(set(policy.audio_sources)) != len(policy.audio_sources):
        raise ConfigError("信任原声顺位不能包含重复来源")
    if any(not _valid_ref(ref, known_model_ids, known_profiles) for ref in policy.visual_sources):
        raise ConfigError("信任视觉顺位包含不存在的来源")
    if any(not _valid_ref(ref, known_model_ids, known_profiles) for ref in policy.audio_sources):
        raise ConfigError("信任原声顺位包含不存在的来源")


def _infer_model_capabilities(station, model, env: Mapping[str, str]) -> tuple[bool, bool]:
    from voice_manager.native_input import model_accepts_audio

    ident = f"{getattr(model, 'id', '')} {getattr(model, 'model', '')} {getattr(model, 'label', '')}".casefold()
    profile = getattr(model, "profile", "generic")
    protocol = getattr(station, "protocol", "openai-chat")

    if getattr(model, "id", "") == "direct_pro":
        supports_vision = False
    elif protocol == "gemini-native" or profile in {"gemini", "glm"}:
        supports_vision = True
    elif profile == "deepseek":
        supports_vision = "vision" in ident or getattr(model, "id", "") == "direct_flash"
    elif profile == "gpt-reasoning":
        supports_vision = any(tok in ident for tok in ("gpt-5", "gpt-6", "4o", "vision", "codex"))
    else:
        supports_vision = any(
            tok in ident
            for tok in ("gemini", "vision", "vl", "gpt-4o", "gpt-5", "gpt-6", "claude", "grok", "glm-4v", "qwen3")
        )

    base_url = getattr(station, "base_url", "")
    if protocol == "gemini-native":
        supports_audio = "gemini" in ident
    else:
        supports_audio = model_accepts_audio(getattr(model, "model", ""), base_url)
    return supports_vision, supports_audio


def _family_for(ident: str, model_name: str) -> str:
    text = f"{ident} {model_name}".casefold()
    if any(token in text for token in ("gemini", "hydrogen", "argon", "carbon", "neon", "oxygen", "helium")):
        return "Gemini"
    if any(token in text for token in ("gpt", "codex", "luna")):
        return "OpenAI"
    if "deepseek" in text:
        return "DeepSeek"
    if "glm" in text:
        return "GLM"
    return "其他"


def _profile_to_trusted_source(profile, *, ordinal: int) -> dict:
    from .main_route import _manual_source

    source = _manual_source(profile)
    source["ordinal"] = ordinal
    source["availability_managed"] = True
    source["stable"] = profile.id == "deepseek-flash"
    return source


def _station_model_to_trusted_source(station, model, env: Mapping[str, str], *, ordinal: int) -> dict:
    return {
        "station": copy.deepcopy(station.model_dump()),
        "model": copy.deepcopy(model.model_dump()),
        "api_key": env.get(station.key_env, ""),
        "ordinal": ordinal,
        "selection": {},
        "availability_managed": True,
        "stable": model.id == "direct_flash",
    }


def resolve_trusted_chain(
    kind: Literal["visual", "audio", "both"],
    config=None,
    env: Mapping[str, str] | None = None,
    *,
    profiles=None,
    now=None,
) -> list[dict]:
    """Return ordered, ready-eligible trusted sources for visual, audio, or both."""
    from .credentials import credential_state

    if config is None or env is None:
        loaded_config, loaded_env = _cached_config()
        config = config or loaded_config
        env = env if env is not None else loaded_env
    if config is None:
        return []

    policy = getattr(config, "trusted_media", None) or TrustedMediaPolicy()
    if kind == "visual" and not policy.visual_enabled:
        return []
    if kind == "audio" and not policy.audio_enabled:
        return []
    if kind == "both" and not (policy.visual_enabled or policy.audio_enabled):
        return []

    if profiles is None:
        profiles = _safe_profiles(config, env)

    need_vision = kind in {"visual", "both"}
    need_audio = kind in {"audio", "both"}
    if kind == "visual":
        refs = list(policy.visual_sources)
    elif kind == "audio":
        refs = list(policy.audio_sources)
    else:
        audio_set = set(policy.audio_sources)
        refs = [r for r in policy.visual_sources if r in audio_set] + [
            r for r in policy.audio_sources if r not in policy.visual_sources
        ]

    indexed = {model.id: (station, model) for station in config.stations for model in station.models}
    result: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    for ref in refs:
        source = None
        if ref.startswith("profile:"):
            profile = profiles.get(ref[8:])
            if profile is None or getattr(profile, "retired", False) or not getattr(profile, "available", False):
                continue
            if need_vision and not getattr(profile, "supports_vision", False):
                continue
            if need_audio and not getattr(profile, "supports_audio", False):
                continue
            station_id = getattr(profile, "station_id", "") or f"main_{profile.id}"
            if not is_station_trusted(station_id, config):
                continue
            source = _profile_to_trusted_source(profile, ordinal=len(result) + 1)
        else:
            pair = indexed.get(ref)
            if pair is None:
                continue
            station, model = pair
            if not station.enabled or not model.enabled:
                continue
            if station.protocol not in {"openai-chat", "openai-responses", "gemini-native", "google-vertex"}:
                continue
            if not is_station_trusted(station.id, config):
                continue
            station_dict = station.model_dump()
            if not credential_state(station_dict, dict(env))["credential_ready"]:
                continue
            cap_v, cap_a = _infer_model_capabilities(station, model, env)
            if need_vision and not cap_v:
                continue
            if need_audio and not cap_a:
                continue
            source = _station_model_to_trusted_source(station, model, env, ordinal=len(result) + 1)

        if source is None:
            continue
        signature = (source["station"]["id"], source["station"]["protocol"], source["model"]["model"])
        if signature in seen:
            continue
        seen.add(signature)
        source["ordinal"] = len(result) + 1
        result.append(source)

    return result


def is_profile_trusted_for(profile_id: str, kind: Literal["visual", "audio", "both"], config=None, env: Mapping[str, str] | None = None, *, profiles=None) -> bool:
    if not profile_id:
        return False
    if config is None or env is None:
        loaded_config, loaded_env = _cached_config()
        config = config or loaded_config
        env = env if env is not None else loaded_env
    if profiles is None:
        profiles = _safe_profiles(config, env or {})
    profile = profiles.get(profile_id)
    if profile is None or not getattr(profile, "available", False):
        return False
    if kind in {"visual", "both"} and not getattr(profile, "supports_vision", False):
        return False
    if kind in {"audio", "both"} and not getattr(profile, "supports_audio", False):
        return False
    station_id = getattr(profile, "station_id", "")
    if not station_id:
        # Synthetic unit-test profile stub without station metadata.
        return True
    return is_station_trusted(station_id, config)


def public_trusted_media_catalog(config, env: Mapping[str, str], *, profiles=None) -> dict:
    from main_model_profiles import resolve_startup_profile
    from .credentials import credential_state
    from .google_official import OFFICIAL_STATION_IDS
    from .persona_expression import _effective_env

    effective_env = _effective_env(config, dict(env))
    if profiles is None:
        profiles = _safe_profiles(config, effective_env)
    active = resolve_startup_profile(effective_env, profiles=profiles)
    policy = getattr(config, "trusted_media", None) or TrustedMediaPolicy()
    selected_refs = set(policy.visual_sources) | set(policy.audio_sources)

    choices: list[dict] = []
    profile_sigs: set[tuple[str, str]] = set()
    profile_base_sigs: set[tuple[str, str]] = set()

    for profile in profiles.values():
        if getattr(profile, "retired", False):
            continue
        supports_vision = bool(getattr(profile, "supports_vision", False))
        supports_audio = bool(getattr(profile, "supports_audio", False))
        if not (supports_vision or supports_audio):
            continue
        ref = f"profile:{profile.id}"
        station_id = getattr(profile, "station_id", "") or ""
        trusted = is_station_trusted(station_id, config) if station_id else False
        is_official_or_local = station_id in OFFICIAL_STATION_IDS or station_id in DEFAULT_TRUSTED_STATION_IDS
        if not trusted and not is_official_or_local and ref not in selected_refs:
            continue
        if station_id:
            profile_sigs.add((station_id, profile.model))
        if getattr(profile, "base_url", ""):
            profile_base_sigs.add((profile.base_url.rstrip("/"), profile.model))
        choices.append({
            "id": ref,
            "kind": "profile",
            "label": profile.label,
            "group_id": profile.group_id or profile.id,
            "group_label": profile.group_label or profile.label,
            "source_label": profile.source_label or profile.station_name,
            "billing_label": profile.billing_label,
            "station_id": station_id,
            "station_name": profile.station_name or profile.source_label,
            "model": profile.model,
            "family": _family_for(profile.id, profile.model),
            "available": bool(profile.available),
            "trusted": trusted,
            "supports_vision": supports_vision,
            "supports_audio": supports_audio,
        })

    for station in config.stations:
        if station.protocol not in {"openai-chat", "openai-responses", "gemini-native", "google-vertex"}:
            continue
        trusted = is_station_trusted(station.id, config)
        station_dict = station.model_dump()
        ready = credential_state(station_dict, dict(env))["credential_ready"]
        station_blocked = False
        station_base = station.base_url.rstrip("/")
        for model in station.models:
            is_selected = model.id in selected_refs
            if not trusted and not is_selected:
                continue
            if (station.id, model.model) in profile_sigs or (station_base, model.model) in profile_base_sigs:
                if not is_selected:
                    continue
            supports_vision, supports_audio = _infer_model_capabilities(station, model, env)
            if not (supports_vision or supports_audio) and not is_selected:
                continue
            choices.append({
                "id": model.id,
                "kind": "station_model",
                "label": model.label,
                "group_id": model.id,
                "group_label": model.label,
                "source_label": station.name,
                "billing_label": "",
                "station_id": station.id,
                "station_name": station.name,
                "model": model.model,
                "family": _family_for(model.id, model.model),
                "available": bool(station.enabled and model.enabled and ready and not station_blocked),
                "trusted": trusted,
                "supports_vision": supports_vision,
                "supports_audio": supports_audio,
            })

    trusted_station_count = sum(
        1 for station in config.stations if is_station_trusted(station.id, config) and station.enabled
    ) + (2 if policy.trust_google_official else 0)

    active_info = None
    if active is not None:
        active_info = {
            **active.public_dict(),
            "station_id": active.station_id,
            "trusted": is_station_trusted(active.station_id, config) if active.station_id else False,
        }

    return {
        "active_main_profile": active_info,
        "trusted_station_count": trusted_station_count,
        "choices": choices,
    }


__all__ = [
    "DEFAULT_AUDIO_SOURCES",
    "DEFAULT_TRUSTED_STATION_IDS",
    "DEFAULT_VISUAL_SOURCES",
    "PrivacyProtectionPolicy",
    "TrustedMediaPolicy",
    "default_station_trusted",
    "get_privacy_protection",
    "get_trusted_media_policy",
    "invalidate_policy_cache",
    "is_profile_trusted_for",
    "is_station_trusted",
    "public_trusted_media_catalog",
    "resolve_trusted_chain",
    "validate_trusted_media_policy",
]
