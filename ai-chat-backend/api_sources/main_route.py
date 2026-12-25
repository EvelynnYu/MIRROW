"""Pin the selected main profile for one conversation turn and its tool continuations."""
from __future__ import annotations
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import uuid
from .message_sources import public_receipt

_LEASE = ContextVar("main_source_lease", default=None)
_ATTEMPT = ContextVar("model_attempt_identity", default=None)
_ATTEMPT_TIMEOUT = ContextVar("main_attempt_timeout", default=None)


@dataclass
class MainLease:
    source: dict
    timeout: int
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    supports_vision: bool = False
    receipt: dict | None = None
    message_sources: dict = field(default_factory=dict)
    adapter: object | None = None
    trusted_override_source: dict | None = None
    trusted_adapters: dict = field(default_factory=dict)


def attempt_identity():
    return _ATTEMPT.get()


def attempt_timeout_expired():
    deadline = _ATTEMPT_TIMEOUT.get()
    return bool(deadline is not None and deadline.expired())


def manual_selection_active():
    return _LEASE.get() is not None


def main_supports_vision(scheduler):
    lease = _LEASE.get()
    return lease.supports_vision if lease else scheduler.main_model_supports_vision


def manual_attempt_timeout(profile):
    if profile.group_id in {"gemini-4-argon", "gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon", "gemini-4-oxygen", "gemini-4-helium"}:
        return 180
    return None


def _manual_source(profile):
    source = {
        "station": {"id": profile.station_id or "main_" + profile.id,
                    "name": profile.station_name or profile.source_label or profile.label,
                    "base_url": profile.base_url, "protocol": profile.provider if profile.provider == "google-vertex" else "openai-chat", "enabled": True},
        "model": {"id": profile.id, "label": profile.label, "model": profile.model,
                  "profile": "deepseek" if profile.provider == "deepseek" else "gpt-reasoning" if profile.id == "openai-gpt-5.6-sol" else "gemini" if "gemini" in profile.id else "generic", "enabled": True},
        "api_key": profile.api_key, "ordinal": 1,
        "selection": {"managed": False, "manual": True},
    }
    if timeout := manual_attempt_timeout(profile):
        source["model"]["attempt_timeout_seconds"] = timeout
    return source


def current_source():
    lease = _LEASE.get()
    return dict(lease.receipt) if lease and lease.receipt else None


def message_source_snapshot():
    lease = _LEASE.get()
    return dict(lease.message_sources) if lease else {}


def bind_message_source(data: dict) -> None:
    lease = _LEASE.get()
    receipt = current_source()
    if receipt and lease:
        data["modelSource"] = receipt
        if data.get("message_id"):
            lease.message_sources[str(data["message_id"])] = receipt


def main_route_scope(function):
    from .scope import routing_scope
    @routing_scope
    @wraps(function)
    async def scoped(*args, **kwargs):
        from .scope import current_snapshot
        from main_model_profiles import get_main_model_profile
        scheduler = args[0] if args else kwargs["self"]
        selected = getattr(scheduler, "main_model_profile_id", None)
        lease = None
        if selected:
            config, env, _ = current_snapshot()
            profile = get_main_model_profile(selected, env)
            lease = MainLease(_manual_source(profile), config.timeout_seconds,
                              supports_vision=profile.supports_vision)
        token = _LEASE.set(lease)
        try:
            return await function(*args, **kwargs)
        finally:
            if lease:
                adapters_to_close = [lease.adapter, *lease.trusted_adapters.values()]
                for owned in adapters_to_close:
                    client = getattr(getattr(owned, "_wrapper", None), "_client", None) if owned else None
                    if client:
                        try:
                            await client.close()
                        except Exception:
                            pass
            _LEASE.reset(token)
    return scoped


def _source_signature(source: dict) -> tuple[str, str, str]:
    station = source.get("station") or {}
    model = source.get("model") or {}
    return (str(station.get("id") or ""), str(station.get("protocol") or ""), str(model.get("model") or ""))


def _build_source_adapter(scheduler, source: dict, default_timeout: int):
    station, model = source["station"], source["model"]
    protocol = station.get("protocol")
    source_timeout = model.get("attempt_timeout_seconds") or default_timeout
    adapter = scheduler.build_main_model_adapter(
        protocol if protocol == "google-vertex" else "openai-compatible",
        source.get("api_key", ""),
        station["base_url"],
        model["model"],
    )
    adapter._wrapper._routing_materials = True
    adapter._wrapper._routing_profile = model.get("profile", "generic")
    adapter._wrapper._billing_provider = {
        "google-vertex": "google_official",
    }.get(protocol, {
        "deepseek_main": "deepseek",
        "deepseek_direct": "deepseek",
        "deepseek_expression": "deepseek",
        "siliconflow": "siliconflow",
        "openai_official": "openai",
        "google_aistudio_official": "google_official",
        "google_vertex_official": "google_official",
    }.get(station["id"], "unknown"))
    adapter._wrapper._routing_timeout = source_timeout
    return adapter, source_timeout


async def _run_leased_source(scheduler, lease: MainLease, source: dict, request: dict, *, cache_on_lease: bool = False) -> tuple[dict, bool, str]:
    from .availability import readiness, record_outcome

    available = readiness(source, terminal=True)
    if not available["eligible"]:
        return {"content": "", "error": available["reason"], "routing_failed": True}, False, str(available["reason"])

    station, model = source["station"], source["model"]
    sig = _source_signature(source)
    adapter = lease.adapter if cache_on_lease else lease.trusted_adapters.get(sig)
    source_timeout = model.get("attempt_timeout_seconds") or lease.timeout
    if adapter is None:
        adapter, source_timeout = _build_source_adapter(scheduler, source, lease.timeout)
        if cache_on_lease:
            lease.adapter = adapter
        else:
            lease.trusted_adapters[sig] = adapter

    identity = {
        "task_id": lease.task_id,
        "node": "main_chat",
        "routing_source": source,
        "ordinal": source.get("ordinal", 1),
        "terminal": True,
        "source": {
            "station_id": station["id"],
            "station_name": station["name"],
            "source_id": model["id"],
            "model": model["model"],
        },
    }
    token = _ATTEMPT.set(identity)
    deadline = asyncio.timeout(source_timeout)
    timeout_token = _ATTEMPT_TIMEOUT.set(deadline)
    try:
        try:
            async with deadline:
                last = await adapter.execute(**request)
        except TimeoutError:
            record_outcome(source, "timeout")
            last = {"content": "", "error": "request_timeout"}
    finally:
        _ATTEMPT_TIMEOUT.reset(timeout_token)
        _ATTEMPT.reset(token)

    valid = any(str(last.get(key) or "").strip() for key in ("content", "natural_language")) or any(
        last.get(key) for key in ("tool_call", "tool_calls", "action_directives")
    )
    if valid and not last.get("refusal") and not last.get("error"):
        lease.receipt = public_receipt({
            "station_id": station["id"],
            "station_name": station["name"],
            "model": model["model"],
            "model_label": model["label"],
            "source_id": model["id"],
            "ordinal": source.get("ordinal", 1),
        })
        last["model_source"] = current_source()
        return last, True, ""
    return last, False, str(last.get("error") or ("model_refusal" if last.get("refusal") else "empty_response"))


def _lease_handles_trusted_media(lease: MainLease, kind: str, config) -> bool:
    from .trusted_media import is_station_trusted
    from voice_manager.native_input import model_accepts_audio

    station = lease.source.get("station") or {}
    model = lease.source.get("model") or {}
    station_id = str(station.get("id") or "")
    if not is_station_trusted(station_id, config):
        return False
    if kind in {"visual", "both"} and not lease.supports_vision:
        return False
    if kind in {"audio", "both"} and not model_accepts_audio(str(model.get("model") or ""), str(station.get("base_url") or "")):
        return False
    return True


async def _execute_standard_lease(scheduler, original_adapter, lease: MainLease | None, *, vision: bool, request: dict) -> dict:
    if lease is None or (vision and not lease.supports_vision):
        if lease:
            lease.receipt = None
        return await original_adapter.execute(**request)
    lease.receipt = None
    last, ok, reason = await _run_leased_source(scheduler, lease, lease.source, request, cache_on_lease=True)
    if not ok and last.get("routing_failed"):
        if reason == "google_credit_limit_reached":
            from .google_official import LIMIT_MESSAGE
            return {"content": "", "error": LIMIT_MESSAGE, "routing_failed": True}
    return last


async def execute_main(scheduler, original_adapter, *, vision: bool = False, trusted_media_kind: str | None = None, **request):
    lease = _LEASE.get()
    if lease is None:
        return await original_adapter.execute(**request)

    active_kind = trusted_media_kind
    if active_kind or lease.trusted_override_source is not None:
        from .scope import current_snapshot
        from .trusted_media import get_trusted_media_policy, resolve_trusted_chain

        snap = current_snapshot()
        config = snap[0] if snap else None
        env = snap[1] if snap else None
        policy = config.trusted_media if config is not None else get_trusted_media_policy()

        if active_kind and _lease_handles_trusted_media(lease, active_kind, config):
            return await _execute_standard_lease(scheduler, original_adapter, lease, vision=vision, request=request)

        candidates = (
            resolve_trusted_chain(active_kind, config, env)
            if active_kind
            else [lease.trusted_override_source]
        )
        for source in candidates:
            if source is None:
                continue
            try:
                last, ok, _ = await _run_leased_source(scheduler, lease, source, request, cache_on_lease=False)
            except Exception:
                continue
            if ok:
                lease.trusted_override_source = source
                return last

        if active_kind is None:
            return await _execute_standard_lease(scheduler, original_adapter, lease, vision=vision, request=request)

        if active_kind in {"audio", "both"}:
            if policy.audio_fallback == "transcript":
                from voice_manager.native_input import has_audio, record_mode, transcript_fallback

                if has_audio([request.get("user_input"), request.get("conversation_history")]):
                    try:
                        fb_input, fb_history = await transcript_fallback(
                            request.get("user_input"), request.get("conversation_history")
                        )
                    except Exception:
                        return {"content": "", "error": "原音频未被信任线路接收，且自动转写未成功，请重试", "routing_failed": True}
                    record_mode(profile_id=str(lease.source["model"]["model"]), mode="transcript", reason="trusted_audio_fallback")
                    degraded_request = {**request, "user_input": fb_input, "conversation_history": fb_history}
                    if active_kind == "both":
                        for vsource in resolve_trusted_chain("visual", config, env):
                            try:
                                vlast, vok, _ = await _run_leased_source(scheduler, lease, vsource, degraded_request, cache_on_lease=False)
                            except Exception:
                                continue
                            if vok:
                                lease.trusted_override_source = vsource
                                vlast["audio_degraded"] = True
                                return vlast
                        if policy.visual_fallback == "block":
                            return {
                                "content": "",
                                "error": "信任视觉渠道均不可用，已拦截实拍画面以防经普通中转站发送",
                                "routing_failed": True,
                                "trusted_visual_blocked": True,
                                "audio_degraded": True,
                            }
                    fallback_res = await _execute_standard_lease(scheduler, original_adapter, lease, vision=vision, request=degraded_request)
                    fallback_res["audio_degraded"] = True
                    return fallback_res
            elif policy.audio_fallback == "block":
                return {"content": "", "error": "信任原声渠道均不可用，已按隐私策略拦截原声外发", "routing_failed": True}

        if active_kind in {"visual", "both"} and policy.visual_fallback == "block":
            return {
                "content": "",
                "error": "信任视觉渠道均不可用，已拦截实拍画面以防经普通中转站发送",
                "routing_failed": True,
                "trusted_visual_blocked": True,
            }

        return await _execute_standard_lease(scheduler, original_adapter, lease, vision=vision, request=request)

    return await _execute_standard_lease(scheduler, original_adapter, lease, vision=vision, request=request)
