"""Unified persona expression routing policy and catalog projection."""
from __future__ import annotations

import copy
import json
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .policies import EXPRESSION_ROUTES

PRIMARY_EXPRESSION_ORDER = (
    "wander_message",
    "sentinel_push",
    "workshop_expression",
    "workshop_k_visit",
    "wander_xhs_publication",
    "wander_xhs_interactions",
) + tuple(sorted(EXPRESSION_ROUTES - {
    "wander_message",
    "sentinel_push",
    "workshop_expression",
    "workshop_k_visit",
    "wander_xhs_publication",
    "wander_xhs_interactions",
}))

PERSONA_INTERNAL_ORDER = (
    "wander_plan",
    "wander_node_review",
    "wander_power_schedule",
    "wander_self_reflection",
    "wander_settlement",
    "wander_timing_review",
    "music_song_selection",
    "wander_game_move",
    "sentinel_first_layer",
)

PRIMARY_EXPRESSION_ROUTES = frozenset(EXPRESSION_ROUTES)
PERSONA_INTERNAL_ROUTES = frozenset(PERSONA_INTERNAL_ORDER)
EXTRA_EXPRESSION_MODEL_IDS = frozenset({
    "direct_flash",
    "direct_pro",
})


class PersonaExpressionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["legacy", "unified", "separate"] = "legacy"
    secondary_source_id: str | None = None
    fallback_source_ids: list[str] = Field(default_factory=list, max_length=8)
    include_persona_internal: bool = True
    fallback_to_stable_flash: bool = False

    @field_validator("secondary_source_id", mode="before")
    @classmethod
    def _blank_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


def covered_routes(policy: PersonaExpressionPolicy) -> frozenset[str]:
    if policy.mode == "legacy":
        return frozenset()
    if policy.include_persona_internal:
        return PRIMARY_EXPRESSION_ROUTES | PERSONA_INTERNAL_ROUTES
    return PRIMARY_EXPRESSION_ROUTES


def is_covered(config, route: str) -> bool:
    policy = getattr(config, "persona_expression", None)
    overrides = getattr(config, "overrides", None) or {}
    if route in overrides and route in PERSONA_INTERNAL_ROUTES:
        return False
    return bool(policy and route in covered_routes(policy))


def _valid_ref(ref: str, known_model_ids: set[str], known_profiles: set[str]) -> bool:
    if not isinstance(ref, str) or not ref.strip():
        return False
    if ref.startswith("profile:"):
        return ref[8:] in known_profiles
    return ref in known_model_ids


def validate_persona_policy(config, known_model_ids: set[str]) -> None:
    from main_model_profiles import get_main_model_profiles
    from .config import ConfigError

    policy = config.persona_expression
    known_profiles = set(get_main_model_profiles({}).keys())
    if policy.mode == "separate" and not policy.secondary_source_id:
        raise ConfigError("分开设置模式下请先为次级表达选择一个底模")
    if policy.secondary_source_id is not None and not _valid_ref(
        policy.secondary_source_id, known_model_ids, known_profiles
    ):
        raise ConfigError("所选次级表达底模不存在")
    if len(set(policy.fallback_source_ids)) != len(policy.fallback_source_ids):
        raise ConfigError("次级表达备用顺位不能包含重复来源")
    if any(not _valid_ref(ref, known_model_ids, known_profiles) for ref in policy.fallback_source_ids):
        raise ConfigError("次级表达备用顺位包含不存在的来源")
    if policy.mode == "separate" and policy.secondary_source_id in policy.fallback_source_ids:
        raise ConfigError("次级表达备用顺位不能与首选底模重复")


def _effective_env(config, env: dict[str, str]) -> dict[str, str]:
    stations = [s.model_dump() for s in getattr(config, "stations", [])]
    return {**env, "MIRROW_API_ROUTING": json.dumps({"stations": stations}, ensure_ascii=False)}


def _profile_kind(profile) -> str:
    if profile.provider == "deepseek":
        return "deepseek"
    ident = f"{profile.id} {profile.model}".casefold()
    if "gemini" in ident or "hydrogen" in ident or "argon" in ident or "carbon" in ident or "neon" in ident or "oxygen" in ident or "helium" in ident:
        return "gemini"
    if "glm" in ident:
        return "glm"
    return "generic"


def _family_for(ident: str, model_name: str) -> str:
    text = f"{ident} {model_name}".casefold()
    if any(token in text for token in ("gemini", "hydrogen", "argon", "carbon", "neon", "oxygen", "helium")):
        return "Gemini"
    if any(token in text for token in ("gpt", "openai")):
        return "OpenAI"
    if "deepseek" in text:
        return "DeepSeek"
    if "glm" in text:
        return "GLM"
    return "其他"


def profile_to_source(profile, config, env: dict[str, str], *, ordinal: int, now=None) -> dict | None:
    from .config import ModelSource
    from .google_official import OFFICIAL_STATION_IDS
    from .main_route import manual_attempt_timeout

    if (
        not profile
        or not profile.available
        or getattr(profile, "station_id", "") in OFFICIAL_STATION_IDS
        or getattr(profile, "provider", "") == "google-vertex"
    ):
        return None
    expected_protocol = "openai-chat"
    timeout_cap = manual_attempt_timeout(profile)
    selection_extra = {}

    for station in config.stations:
        if not station.enabled or station.protocol != expected_protocol:
            continue
        if profile.station_id and station.id != profile.station_id:
            continue
        station_key = str(env.get(station.key_env, "") or "").strip()
        if True:
            if station.base_url.rstrip("/") != profile.base_url.rstrip("/"):
                continue
            is_local_station = (urlsplit(station.base_url).hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
            key_matches = (station_key == profile.api_key) or (
                is_local_station and not station_key and profile.api_key == "local"
            )
            if not key_matches:
                continue
        matched = next(
            (m for m in station.models if m.enabled and m.model == profile.model and m.id == profile.id),
            None,
        ) or next((m for m in station.models if m.enabled and m.model == profile.model), None)
        if matched is not None:
            model_dict = copy.deepcopy(matched.model_dump())
            if timeout_cap and (not model_dict.get("attempt_timeout_seconds") or model_dict["attempt_timeout_seconds"] < timeout_cap):
                model_dict["attempt_timeout_seconds"] = timeout_cap
            return {
                "station": copy.deepcopy(station.model_dump()),
                "model": model_dict,
                "api_key": station_key or profile.api_key,
                "ordinal": ordinal,
                "selection": selection_extra,
                "availability_managed": True,
                "stable": matched.id == "direct_flash",
            }

    kind = _profile_kind(profile)
    safe_model_id = re.sub(r"[^a-zA-Z0-9_-]", "_", profile.id)[:80] or "main_profile"
    station_dict = {
        "id": profile.station_id or f"main_{safe_model_id}",
        "name": profile.station_name or profile.source_label or profile.label,
        "base_url": profile.base_url,
        "protocol": expected_protocol,
        "key_env": "MIRROW_RELAY_KEY_UNSET",
        "enabled": True,
        "models": [],
    }
    model_dict = ModelSource(
        id=safe_model_id,
        label=profile.label,
        model=profile.model,
        profile=kind,
        json_mode="prompt",
        thinking="default",
        system_role="developer" if kind == "gpt-reasoning" else "system",
        sampling=kind not in {"gemini", "gpt-reasoning"},
        enabled=True,
        attempt_timeout_seconds=timeout_cap,
    ).model_dump()
    return {
        "station": station_dict,
        "model": model_dict,
        "api_key": profile.api_key,
        "ordinal": ordinal,
        "selection": selection_extra,
        "availability_managed": True,
        "stable": False,
    }


def ref_to_source(ref: str, config, env: dict[str, str], indexed: dict, *, ordinal: int, now=None, profiles=None, route: str | None = None) -> dict | None:
    from .credentials import credential_state

    if ref.startswith("profile:"):
        if profiles is None:
            from main_model_profiles import get_main_model_profiles
            profiles = get_main_model_profiles(_effective_env(config, env))
        profile = profiles.get(ref[8:])
        return profile_to_source(profile, config, env, ordinal=ordinal, now=now)

    pair = indexed.get(ref)
    if pair is None:
        return None
    station, model = pair
    if route and model.allowed_nodes and route not in model.allowed_nodes:
        return None
    if not station.enabled or not model.enabled:
        return None
    station_dict = copy.deepcopy(station.model_dump())
    if not credential_state(station_dict, env)["credential_ready"]:
        return None
    selection_extra = {}
    return {
        "station": station_dict,
        "model": copy.deepcopy(model.model_dump()),
        "api_key": env.get(station.key_env, ""),
        "ordinal": ordinal,
        "selection": selection_extra,
        "availability_managed": True,
        "stable": model.id == "direct_flash",
    }


def resolve_persona_chain(
    route: str,
    config,
    env: dict[str, str],
    revision: str,
    *,
    now=None,
    preferred_source: str | None = None,
    profiles=None,
) -> tuple[list[dict], int]:
    from main_model_profiles import get_main_model_profiles, resolve_startup_profile

    policy = config.persona_expression
    indexed = {model.id: (station, model) for station in config.stations for model in station.models}
    effective_env = _effective_env(config, env)
    if profiles is None:
        profiles = get_main_model_profiles(effective_env)
    known_profiles = set(profiles.keys())

    refs: list[str] = []
    if preferred_source and _valid_ref(preferred_source, set(indexed.keys()), known_profiles):
        refs.append(preferred_source)

    if policy.mode == "unified":
        active = resolve_startup_profile(effective_env, profiles=profiles)
        if active is not None:
            refs.append(f"profile:{active.id}")
    elif policy.mode == "separate" and policy.secondary_source_id:
        refs.append(policy.secondary_source_id)

    refs.extend(policy.fallback_source_ids)
    if policy.fallback_to_stable_flash:
        refs.append("direct_flash")

    result: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for ref in refs:
        source = ref_to_source(ref, config, env, indexed, ordinal=len(result) + 1, now=now, profiles=profiles, route=route)
        if source is None:
            continue
        signature = (source["station"]["id"], source["station"]["protocol"], source["model"]["model"])
        if signature in seen:
            continue
        seen.add(signature)
        source["ordinal"] = len(result) + 1
        source["selection"] = {
            **source.get("selection", {}),
            "category": "persona_expression",
            "period": policy.mode,
            "inherited": True,
            "managed": True,
            "persona_unified": True,
            "revision": revision,
        }
        source["stable"] = source["model"]["id"] == "direct_flash"
        result.append(source)

    return result, config.timeout_seconds


def public_catalog(config, env: dict[str, str], revision: str, *, profiles=None) -> dict:
    from main_model_profiles import get_main_model_profiles, resolve_startup_profile
    from .catalog import NODE_DETAILS, NODE_LABELS
    from .config import _resolve_loaded_chain
    from .credentials import credential_state
    from .google_official import OFFICIAL_STATION_IDS

    effective_env = _effective_env(config, env)
    if profiles is None:
        profiles = get_main_model_profiles(effective_env)
    active = resolve_startup_profile(effective_env, profiles=profiles)
    selected_refs = {
        ref for ref in (config.persona_expression.secondary_source_id, *config.persona_expression.fallback_source_ids)
        if ref
    }

    choices: list[dict] = []
    profile_sigs: set[tuple[str, str]] = set()
    profile_base_sigs: set[tuple[str, str]] = set()
    for profile in profiles.values():
        if profile.retired or getattr(profile, "station_id", "") in OFFICIAL_STATION_IDS or getattr(profile, "provider", "") == "google-vertex":
            continue
        if profile.station_id:
            profile_sigs.add((profile.station_id, profile.model))
        elif profile.base_url:
            profile_base_sigs.add((profile.base_url.rstrip("/"), profile.model))
        choices.append({
            "id": f"profile:{profile.id}",
            "kind": "profile",
            "label": profile.label,
            "group_id": profile.group_id or profile.id,
            "group_label": profile.group_label or profile.label,
            "source_label": profile.source_label or profile.station_name,
            "billing_label": profile.billing_label,
            "model": profile.model,
            "family": _family_for(profile.id, profile.model),
            "available": bool(profile.available),
        })

    for station in config.stations:
        station_dict = station.model_dump()
        ready = credential_state(station_dict, env)["credential_ready"]
        station_blocked = False
        station_base = station.base_url.rstrip("/")
        for model in station.models:
            is_selected = model.id in selected_refs
            is_candidate = "expression" in model.roles or model.id in EXTRA_EXPRESSION_MODEL_IDS
            if not is_selected:
                if not is_candidate:
                    continue
                if (station.id, model.model) in profile_sigs or (station_base, model.model) in profile_base_sigs:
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
            })

    def node_rows(routes: tuple[str, ...]) -> list[dict]:
        rows: list[dict] = []
        for route in routes:
            sources, _ = _resolve_loaded_chain(route, config, env, revision, now=None, profiles=profiles)
            first = next(iter(sources), None)
            rows.append({
                "id": route,
                "label": NODE_LABELS.get(route, route),
                "description": NODE_DETAILS.get(route, ("", ""))[1],
                "source_id": first["model"]["id"] if first else None,
                "model": first["model"]["model"] if first else None,
                "model_label": first["model"]["label"] if first else None,
                "source_name": first["station"]["name"] if first else None,
                "managed_by_persona": is_covered(config, route),
            })
        return rows

    return {
        "active_main_profile": active.public_dict() if active else None,
        "choices": choices,
        "primary_nodes": node_rows(PRIMARY_EXPRESSION_ORDER),
        "internal_nodes": node_rows(PERSONA_INTERNAL_ORDER),
    }
