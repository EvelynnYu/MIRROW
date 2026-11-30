"""Single validated supplier for the frozen source-notes encoding contract."""
import asyncio
import json


def selected_source(model_id=None):
    from api_sources.config import resolve_chain
    sources, timeout = resolve_chain('memory_encoding')
    for value in sources:
        if model_id is None or value['model']['id'] == model_id:
            return value, timeout
    error = ValueError('unconfigured_memory_encoding_source')
    error.request_dispatched = False
    raise error


async def call(messages, *, schema, max_tokens, audit_path=None, task_id=None, timeout_seconds=None, model_id=None):
    from api_sources.runner import run_structured_once
    source, timeout = await asyncio.to_thread(selected_source, model_id)
    sources = [source]
    # Preserve configured chat transport. Native JSON-schema routing would
    # switch this source to Responses, unlike the accepted request.
    prompt = [dict(m) for m in messages]
    contract = json.dumps(schema, ensure_ascii=False, separators=(',', ':'))
    if not any(contract in m.get('content', '') for m in prompt):
        prompt[-1]['content'] += '\nAuthoritative output schema:\n' + contract
    return await run_structured_once(prompt, temperature=0.0, max_tokens=max_tokens,
        route='memory_encoding', enable_thinking=False, sources=sources,
        timeout_seconds=timeout if timeout_seconds is None else timeout_seconds,
        response_format=None, stop_on_output_error=True,
        audit_path=audit_path, task_id=task_id)
