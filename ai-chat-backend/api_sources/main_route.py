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
            if lease and lease.adapter:
                client = getattr(lease.adapter._wrapper, "_client", None)
                if client:
                    try:
                        await client.close()
                    except Exception:
                        pass
            _LEASE.reset(token)
    return scoped


async def execute_main(scheduler, original_adapter, *, vision: bool = False, **request):
    lease = _LEASE.get()
    # All images use the same capability selection, regardless of their source.
    # A manual text-only profile still delegates pixels to its visual adapter.
    if lease is None or (vision and not lease.supports_vision):
        if lease:
            lease.receipt = None
        return await original_adapter.execute(**request)
    from .availability import readiness
    source = lease.source
    lease.receipt = None
    available = readiness(source, terminal=True)
    if not available['eligible']:
        if available['reason'] == 'google_credit_limit_reached':
            from .google_official import LIMIT_MESSAGE
            return {"content": "", "error": LIMIT_MESSAGE, "routing_failed": True}
        return {"content": "", "error": available["reason"], "routing_failed": True}
    station, model = source["station"], source["model"]
    source_timeout = model.get("attempt_timeout_seconds") or lease.timeout
    adapter = lease.adapter
    if adapter is None:
        adapter = scheduler.build_main_model_adapter(station["protocol"] if station.get("protocol") == "google-vertex" else "openai-compatible",
                                                     source["api_key"], station["base_url"], model["model"])
        adapter._wrapper._routing_materials = True
        adapter._wrapper._routing_profile = model["profile"]
        adapter._wrapper._billing_provider = {
            "google-vertex": "google_official",
        }.get(station.get("protocol"), {
            "deepseek_main": "deepseek", "deepseek_direct": "deepseek",
            "siliconflow": "siliconflow", "openai_official": "openai",
            "google_aistudio_official": "google_official",
            "google_vertex_official": "google_official",
        }.get(station["id"], "unknown"))
        adapter._wrapper._routing_timeout = source_timeout
        lease.adapter = adapter
    identity = {"task_id": lease.task_id, "node": "main_chat", "routing_source": source, "ordinal": source["ordinal"], "terminal": True, "source": {
        "station_id": station["id"], "station_name": station["name"], "source_id": model["id"], "model": model["model"]}}
    token = _ATTEMPT.set(identity)
    deadline = asyncio.timeout(source_timeout)
    timeout_token = _ATTEMPT_TIMEOUT.set(deadline)
    try:
        try:
            async with deadline:
                last = await adapter.execute(**request)
        except TimeoutError:
            from .availability import record_outcome
            record_outcome(source, 'timeout')
            last = {"content": "", "error": "request_timeout"}
    finally:
        _ATTEMPT_TIMEOUT.reset(timeout_token)
        _ATTEMPT.reset(token)
    valid = any(str(last.get(key) or "").strip() for key in ("content", "natural_language")) or any(
        last.get(key) for key in ("tool_call", "tool_calls", "action_directives"))
    if valid and not last.get("refusal") and not last.get("error"):
        lease.receipt = public_receipt({"station_id": station["id"], "station_name": station["name"], "model": model["model"],
                                        "model_label": model["label"], "source_id": model["id"], "ordinal": 1})
        last["model_source"] = current_source()
    return last
