"""Onboarding and module readiness endpoints for new and existing MIRROW setups."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from setup_wizard import (
    STARTER_PROFILE_ID,
    apply_quick_station_to_routing,
    build_module_readiness,
    default_autonomous_enabled,
    is_fresh_deployment,
)

router = APIRouter(prefix="/api/setup", tags=["setup"])


class QuickSetupRequest(BaseModel):
    user_name: str = Field(default="", max_length=60)
    ai_name: str = Field(default="", max_length=60)
    ai_prompt: str = Field(default="", max_length=4000)
    provider_preset: Literal["deepseek", "openai_compat", "glm", "ollama"] = "openai_compat"
    station_name: str = Field(default="", max_length=100)
    base_url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=1024, repr=False)
    model_name: str = Field(default="", max_length=200)
    follow_main_background: bool = True
    wander_enabled: bool | None = None
    sentinel_enabled: bool | None = None


class SemanticMemorySetupRequest(BaseModel):
    mirror: Literal["auto", "hf-mirror", "official"] = "auto"


def _is_localhost_url(raw_url: str) -> bool:
    try:
        host = (urlsplit(raw_url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in {"localhost", "127.0.0.1", "::1"}


def _build_status_payload(env_path: Path | None = None, repo_root: Path | None = None) -> dict:
    from api_sources.config import ENV_PATH, ConfigError, load_config
    from api_sources.persona_expression import _effective_env
    from main_model_profiles import get_main_model_profiles, resolve_startup_profile
    from settings_manager import get_settings

    settings = get_settings()
    target_env_path = env_path or ENV_PATH
    try:
        config, env, _ = load_config(target_env_path)
        effective_env = _effective_env(config, env)
    except ConfigError:
        from dotenv import dotenv_values
        import os

        env = {**os.environ, **{k: v for k, v in dotenv_values(target_env_path).items() if v is not None}}
        effective_env = env

    profiles = get_main_model_profiles(effective_env)
    active = resolve_startup_profile(effective_env, profiles=profiles)
    available_profiles = [p for p in profiles.values() if not p.retired and p.available]
    selected = active if (active and active.available) else (available_profiles[0] if available_profiles else None)
    has_main_model = selected is not None
    active_label = (selected.group_label or selected.label) if selected else ""

    wander_raw = settings.get("wander_enabled")
    wander_enabled = (
        default_autonomous_enabled(settings, has_main_model)
        if wander_raw is None
        else bool(wander_raw)
    )

    sentinel_cfg = settings.get("silicon_perception") or {}
    sentinel_raw = sentinel_cfg.get("enabled") if isinstance(sentinel_cfg, dict) else None
    sentinel_enabled = (
        default_autonomous_enabled(settings, has_main_model)
        if sentinel_raw is None
        else bool(sentinel_raw)
    )
    try:
        from silicon_perception.sentinel import get_sentinel

        sentinel = get_sentinel()
        if sentinel is not None:
            sentinel_enabled = bool(sentinel.enabled)
    except Exception:
        pass

    onboarding_completed = bool(settings.get("onboarding_completed") is True)
    fresh = is_fresh_deployment(settings, has_main_model)
    try:
        from semantic_memory_setup import get_semantic_memory_status

        semantic_status = get_semantic_memory_status(env_path=target_env_path)
    except Exception:
        semantic_status = {
            "packages_installed": False,
            "faiss_available": False,
            "model_name": "BAAI/bge-small-zh-v1.5",
            "model_downloaded": False,
            "snapshot_path": "",
            "memory_v2_enabled": False,
            "semantic_recall_enabled": False,
            "ready": False,
            "state": "error",
            "progress_message": "",
            "last_error": "",
            "mirror": "auto",
            "dimension": None,
        }

    return {
        "needs_onboarding": fresh,
        "onboarding_completed": onboarding_completed,
        "has_main_model": has_main_model,
        "active_main_model_label": active_label,
        "wander_enabled": wander_enabled,
        "sentinel_enabled": sentinel_enabled,
        "semantic_memory": semantic_status,
        "modules": build_module_readiness(
            settings,
            effective_env,
            has_main_model=has_main_model,
            active_main_label=active_label,
            wander_enabled=wander_enabled,
            sentinel_enabled=sentinel_enabled,
            semantic_status=semantic_status,
        ),
    }


@router.get("/status")
async def get_setup_status():
    """Return onboarding status and metadata-only module readiness summary."""
    return await asyncio.to_thread(_build_status_payload)


@router.get("/semantic-memory/status")
async def get_semantic_memory_setup_status():
    """Return current download, verification, and activation status for local semantic memory."""
    from api_sources.config import ENV_PATH
    from semantic_memory_setup import get_semantic_memory_status

    return await asyncio.to_thread(get_semantic_memory_status, env_path=ENV_PATH)


@router.post("/semantic-memory/setup")
async def trigger_semantic_memory_setup(request: SemanticMemorySetupRequest | None = None):
    """Start or retry local semantic model download, offline verification, and activation."""
    from api_sources.config import ENV_PATH
    from semantic_memory_setup import start_semantic_memory_setup

    mirror = request.mirror if request is not None else "auto"
    return await asyncio.to_thread(start_semantic_memory_setup, mirror, env_path=ENV_PATH)


@router.post("/dismiss")
async def dismiss_setup_wizard():
    """Mark initial onboarding wizard dismissed without altering existing settings."""
    from settings_manager import set_setting

    set_setting("onboarding_completed", True)
    return {"status": "ok", "onboarding_completed": True}


@router.post("/quick-apply")
async def apply_quick_setup(request: QuickSetupRequest):
    """Persist quick onboarding identity, optional starter API station, and autonomous switches."""
    from api_sources.config import ENV_PATH, ConfigConflict, ConfigError, load_config, save_config
    from api_sources.router import _try_hot_activate_main_model
    from main_model_profiles import get_main_model_profile, persist_main_model_profile
    from settings_manager import get_setting, set_setting
    from shared_state import set_latest_persona_prompt

    if request.user_name.strip():
        set_setting("userDisplayName", request.user_name.strip())

    if request.ai_name.strip() or request.ai_prompt.strip():
        existing_persona = get_setting("aiPersona")
        merged = dict(existing_persona) if isinstance(existing_persona, dict) else {}
        if request.ai_name.strip():
            merged["name"] = request.ai_name.strip()
        if request.ai_prompt.strip():
            merged["systemPrompt"] = request.ai_prompt.strip()
        if not merged.get("avatar"):
            merged["avatar"] = "✨"
        set_setting("aiPersona", merged)
        prompt = str(merged.get("systemPrompt") or "").strip()
        if prompt:
            set_latest_persona_prompt(prompt)

    wants_model = bool(request.model_name.strip() or request.api_key.strip())
    if wants_model:
        needs_key = request.provider_preset != "ollama" and not _is_localhost_url(request.base_url)
        if needs_key and not request.api_key.strip():
            raise HTTPException(status_code=422, detail="请填写该站点的 API Key（本地模型可选择 Ollama 预设留空）")
        try:
            config, _, revision = await asyncio.to_thread(load_config, ENV_PATH)
            updated = apply_quick_station_to_routing(
                config,
                preset=request.provider_preset,
                station_name=request.station_name,
                base_url=request.base_url,
                api_key=request.api_key,
                model_name=request.model_name,
                follow_main_background=request.follow_main_background,
            )
            await asyncio.to_thread(save_config, updated, revision, ENV_PATH)
        except ConfigConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

        try:
            persist_main_model_profile(STARTER_PROFILE_ID, ENV_PATH)
        except ValueError:
            pass

        try:
            from behavior_scheduler import get_global_scheduler
            from api_sources.model_switch import activate_with_event

            scheduler = await get_global_scheduler()
            if getattr(scheduler, "pro_adapter", None) is None:
                await _try_hot_activate_main_model()
            else:
                profile = get_main_model_profile(STARTER_PROFILE_ID)
                if profile.available:
                    replacement = scheduler.build_main_model_adapter(
                        provider=profile.provider,
                        api_key=profile.api_key,
                        base_url=profile.base_url,
                        model=profile.model,
                    )
                    activate_with_event(scheduler, replacement, profile, lambda pid: persist_main_model_profile(pid, ENV_PATH))
        except Exception:
            await _try_hot_activate_main_model()

    if request.wander_enabled is not None:
        set_setting("wander_enabled", bool(request.wander_enabled))
        try:
            from shared_state import get_wander_manager

            wander_manager = get_wander_manager()
            if wander_manager is not None:
                if request.wander_enabled:
                    if not getattr(wander_manager, "_running", False):
                        await wander_manager.start()
                    await wander_manager.activate_wander_mode()
                else:
                    await wander_manager.deactivate_wander_mode()
        except Exception:
            pass

    if request.sentinel_enabled is not None:
        sentinel_cfg = dict(get_setting("silicon_perception") or {})
        sentinel_cfg["enabled"] = bool(request.sentinel_enabled)
        set_setting("silicon_perception", sentinel_cfg)
        try:
            from silicon_perception.sentinel import get_sentinel

            sentinel = get_sentinel()
            if sentinel is not None:
                sentinel.enabled = bool(request.sentinel_enabled)
                sentinel._persist_toggles()
        except Exception:
            pass

    set_setting("onboarding_completed", True)
    return await asyncio.to_thread(_build_status_payload)
