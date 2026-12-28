"""Settings and bounded metadata-only diagnostics for the local MIRROW app."""
from __future__ import annotations

import asyncio
from datetime import date as CalendarDate
from datetime import datetime, timedelta, timezone
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel

from . import audit
from .config import ConfigConflict, ConfigError, RoutingConfig, public_config, save_config

class SafeConfigRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError:
                raise HTTPException(422, detail="配置字段不正确，请检查站点地址、模型名、适配选项和密钥长度") from None
        return handler


router = APIRouter(prefix="/api/api-sources", tags=["api-sources"], route_class=SafeConfigRoute)
logger = logging.getLogger(__name__)


async def _try_hot_activate_main_model() -> str | None:
    """When booting without a main chat brain, hot-activate the first valid saved key."""
    from behavior_scheduler import get_global_scheduler
    from main_model_profiles import get_main_model_profiles, persist_main_model_profile, resolve_startup_profile
    from .model_switch import activate_with_event

    try:
        scheduler = await get_global_scheduler()
    except RuntimeError:
        return None
    if getattr(scheduler, "pro_adapter", None) is not None:
        return None

    replacement = None
    try:
        profile = resolve_startup_profile()
        if not profile or not profile.available:
            profile = next(
                (p for p in get_main_model_profiles().values() if not p.retired and p.available),
                None,
            )
        if not profile or not profile.available:
            return None
        replacement = scheduler.build_main_model_adapter(
            provider=profile.provider,
            api_key=profile.api_key,
            base_url=profile.base_url,
            model=profile.model,
        )
        activate_with_event(scheduler, replacement, profile, persist_main_model_profile)
        replacement = None
        return profile.id
    except Exception:
        logger.warning("冷启动后热激活主聊天大脑失败", exc_info=True)
        if replacement is not None:
            try:
                await replacement.aclose()
            except Exception:
                pass
        return None


class SaveRequest(RoutingConfig):
    revision: str


class GoogleCreditUpdateRequest(BaseModel):
    actual_balance_usd: float | None = None
    reserve_usd: float | None = None
    hard_stop_enabled: bool | None = None
    note: str | None = None
    recalibrate: bool = False


@router.get("/config")
async def get_config():
    try:
        return await asyncio.to_thread(public_config)
    except ConfigError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@router.put("/config")
async def put_config(request: SaveRequest):
    try:
        config = RoutingConfig.model_validate(request.model_dump(exclude={"revision"}))
        if (
            "persona_expression" not in request.model_fields_set
            or "privacy_protection" not in request.model_fields_set
            or "trusted_media" not in request.model_fields_set
        ):
            from .config import load_config
            existing, _, _ = await asyncio.to_thread(load_config)
            if "persona_expression" not in request.model_fields_set:
                config.persona_expression = existing.persona_expression
            if "privacy_protection" not in request.model_fields_set:
                config.privacy_protection = existing.privacy_protection
            if "trusted_media" not in request.model_fields_set:
                config.trusted_media = existing.trusted_media
        # model_dump intentionally excludes write-only keys; keep them only for
        # this backend-local persistence operation.
        for station, original in zip(config.stations, request.stations):
            station.api_key = original.api_key
        saved = await asyncio.to_thread(save_config, config, request.revision)
        await _try_hot_activate_main_model()
        return saved
    except ConfigConflict as exc:
        raise HTTPException(409, detail=str(exc)) from None
    except ConfigError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@router.post("/test/{source_id}")
async def test_source(source_id: str):
    # Test only a saved source, with a synthetic instruction, never chat context.
    from .config import load_config
    from .runner import run_structured
    try:
        config, env, _ = await asyncio.to_thread(load_config)
    except ConfigError as exc:
        raise HTTPException(422, detail=str(exc)) from None
    for station in config.stations:
        for model in station.models:
            if model.id == source_id:
                from .credentials import credential_state
                if not station.enabled or not model.enabled or not credential_state(station.model_dump(), env)['credential_ready']:
                    raise HTTPException(400, detail="来源已停用或未配置密钥")
                source = {"station": station.model_dump(), "model": model.model_dump(), "api_key": env.get(station.key_env, ''), "ordinal": 1, "availability_managed": True}
                from urllib.parse import urlsplit
                if station.id == 'openai_official' and urlsplit(station.base_url).hostname == 'api.openai.com':
                    from .official_openai import check_model
                    return await check_model(source)
                # An explicit paid test may verify recovery before cooldown ends.
                source['stable'] = True
                result = await run_structured([{"role": "system", "content": "你是接口连通性测试助手。"}, {"role": "user", "content": '仅返回 {"ok":true}。'}],
                                              temperature=0, max_tokens=1024, route="connection_test", enable_thinking=None,
                                              sources=[source], timeout_seconds=30,
                                              result_validator=lambda item: None if item.parsed == {"ok": True} else "test_contract_failed")
                return {"status": result.status, "error_code": result.error, "http_status": result.http_status,
                        "duration_ms": result.duration_ms, "task_id": result.task_id}
    raise HTTPException(404, detail="来源不存在")


@router.get("/calls")
async def get_calls(days: int = Query(1, ge=1, le=365), date: str = "", category: str = "", node: str = "", status: str = "", station_id: str = "", page: int = Query(0, ge=0, le=10000)):
    since = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=days)).isoformat()
    until = ""
    if date:
        try:
            start = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone(timedelta(hours=8)))
            since, until = start.isoformat(), (start+timedelta(days=1)).isoformat()
        except ValueError:
            raise HTTPException(422, detail="日期需为 YYYY-MM-DD") from None
    return await asyncio.to_thread(audit.snapshot, since=since, until=until, category=category, node=node, status=status, station_id=station_id, page=page)


@router.get("/calls/modules")
async def get_module_usage(date: CalendarDate | None = None, module: Literal["main", "wander", "sentinel"] | None = None,
                           before: str = Query("", max_length=64)):
    from .module_usage import BEIJING, snapshot
    return await asyncio.to_thread(snapshot, date or datetime.now(BEIJING).date(), module, before)


@router.get("/google-credit")
async def get_google_credit(refresh: bool = False):
    from .google_official import credit_snapshot

    return await asyncio.to_thread(credit_snapshot)


@router.put("/google-credit")
async def put_google_credit(request: GoogleCreditUpdateRequest):
    from .google_official import update_ledger

    kwargs: dict = {}
    if "actual_balance_usd" in request.model_fields_set:
        kwargs["actual_balance_usd"] = request.actual_balance_usd
    if "reserve_usd" in request.model_fields_set:
        if request.reserve_usd is None:
            raise HTTPException(422, detail="保护下限不能为空")
        kwargs["reserve_usd"] = request.reserve_usd
    if "hard_stop_enabled" in request.model_fields_set:
        if request.hard_stop_enabled is None:
            raise HTTPException(422, detail="自动停用开关不能为空")
        kwargs["hard_stop_enabled"] = request.hard_stop_enabled
    if "note" in request.model_fields_set:
        kwargs["note"] = request.note or ""
    if request.recalibrate:
        kwargs["recalibrate"] = True
    try:
        return await asyncio.to_thread(update_ledger, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@router.get("/health")
async def get_health():
    from .config import load_config
    from .health import snapshot
    try:
        config, environment, _ = await asyncio.to_thread(load_config)
        return await asyncio.to_thread(snapshot, config, environment)
    except ConfigError as exc:
        raise HTTPException(422, detail=str(exc)) from None
