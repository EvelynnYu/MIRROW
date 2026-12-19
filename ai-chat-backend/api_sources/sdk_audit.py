"""Count SDK transport attempts explicitly, preserving one selected brain source."""
from __future__ import annotations

import asyncio
import uuid
from urllib.parse import urlsplit

from . import audit


class ProviderRefusal(RuntimeError):
    provider_refusal = True


async def call_sdk(client, request_params: dict, *, api_url: str, api_key: str, node: str = "main_chat"):
    # The wrapper owns message projection. Apply transport options to a copy
    # so retries use the same messages and the caller's request stays intact.
    request_params = dict(request_params)
    from openai import AsyncOpenAI, APIConnectionError
    # SDK internal retries hide failed attempts. Keep the same two attempts at
    # this boundary, always on the selected endpoint, so both are observable.
    from .main_route import attempt_identity
    identity = attempt_identity()
    options = {"max_retries": 0}
    route = (identity or {}).get('routing_source') or {}
    model = route.get('model', {})
    source_timeout = model.get('attempt_timeout_seconds')
    if source_timeout:
        import httpx
        options['timeout'] = httpx.Timeout(source_timeout, connect=10)
    actual = client.with_options(**options) if isinstance(client, AsyncOpenAI) else client
    source = identity["source"] if identity else await asyncio.to_thread(audit.identify_source, api_url, request_params["model"], api_key)
    from .google_official import GoogleCreditLimitReached, OFFICIAL_STATION_IDS, credit_blocked
    # A main-chat lease covers replies, attachments and tool continuations.
    # Keep the relay's exact model alias even when it advertises another effort.
    station = route.get('station', {})
    is_google_official = station.get('id') in OFFICIAL_STATION_IDS
    if (identity and identity['node'] == 'main_chat' and model.get('profile') == 'gemini'
            and ((station.get('protocol') == 'openai-chat'
                  and (is_google_official or not (urlsplit(api_url).hostname or '').endswith('.googleapis.com')))
                 or (is_google_official and station.get('protocol') == 'google-vertex'))):
        request_params['reasoning_effort'] = 'medium' if is_google_official else 'low'
    requested_effort = request_params.get('reasoning_effort')
    effort_metadata = {'thinking_control': requested_effort} if requested_effort else None
    task_id = identity["task_id"] if identity else uuid.uuid4().hex
    attempts = 1 if (identity and not identity.get("terminal", True)) else 2
    for ordinal in range(1, attempts + 1):
        handle = await asyncio.to_thread(audit.begin, task_id, "main", identity["node"] if identity else node, source, identity["ordinal"] if identity else ordinal)
        try:
            if credit_blocked((source or {}).get('station_id', ''), api_url=api_url):
                raise GoogleCreditLimitReached()
            response = await actual.chat.completions.create(**request_params)
            message = response.choices[0].message
            refusal = bool(getattr(message, "refusal", None)) or getattr(response.choices[0], "finish_reason", "") in {"content_filter", "refusal"}
            status = "refusal" if refusal else "ok" if message.content or getattr(message, "tool_calls", None) else "empty_content"
            if identity and identity.get('routing_source'):
                from .availability import record_outcome
                record_outcome(identity['routing_source'], status, http_status=200)
            usage = response.usage.model_dump() if getattr(response, "usage", None) and hasattr(response.usage, "model_dump") else {}
            await asyncio.to_thread(audit.finish, handle, status, http_status=200,
                                    trace_id=getattr(response, "_request_id", "") or "", usage=usage,
                                    response_metadata=effort_metadata)
            return response
        except GoogleCreditLimitReached:
            await asyncio.to_thread(audit.finish, handle, "configuration_error", error_code="google_credit_limit_reached")
            raise
        except asyncio.CancelledError:
            from .main_route import attempt_timeout_expired
            timed_out = attempt_timeout_expired()
            await asyncio.to_thread(audit.finish, handle, "timeout" if timed_out else "cancelled",
                                    error_code="request_timeout" if timed_out else "request_cancelled")
            raise
        except Exception as exc:
            code = getattr(exc, "status_code", 0) or 0
            body = getattr(exc, "body", None)
            error = body.get("error", body) if isinstance(body, dict) else {}
            if isinstance(error, dict) and error.get("code") in {"content_filter", "content_policy_violation", "safety_violation"}:
                await asyncio.to_thread(audit.finish, handle, "refusal", http_status=code, error_code="provider_refusal")
                raise ProviderRefusal("provider_refusal") from None
            if identity and identity.get('routing_source') and (code or isinstance(exc, APIConnectionError)):
                from .availability import record_outcome
                record_outcome(identity['routing_source'], 'http_error' if code else 'connection_error', http_status=code)
            from voice_manager.native_input import has_audio, unsupported_audio
            audio_rejected = has_audio(request_params.get('messages')) and unsupported_audio(exc)
            error_code = "audio_input_unsupported" if audio_rejected else "rate_limited" if code == 429 else "main_provider_error"
            await asyncio.to_thread(audit.finish, handle, "http_error" if code else "connection_error", http_status=code,
                                    error_code=error_code, response_metadata=effort_metadata)
            if ordinal == attempts or (code and code not in {408, 409, 429} and code < 500):
                raise
            await asyncio.sleep(0.5)
