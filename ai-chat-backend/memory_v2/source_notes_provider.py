"""Single validated supplier and formal-box source resolver for memory encoding."""
import asyncio
import json


def _resolve_ordered_sources(source_ids, *, route='memory_encoding'):
    from api_sources.config import load_config
    from api_sources.policies import route_role, supported_roles

    config, env, revision = load_config()
    indexed = {model.id: (station, model) for station in config.stations for model in station.models}
    expected_role = route_role(route)
    sources = []
    for source_id in source_ids:
        pair = indexed.get(source_id)
        if pair is None:
            continue
        station, model = pair
        if not station.enabled or not model.enabled:
            continue
        model_dump = model.model_dump()
        if expected_role not in supported_roles(model_dump):
            continue
        if model.allowed_nodes and route not in model.allowed_nodes:
            continue
        sources.append({
            'station': station.model_dump(),
            'model': model_dump,
            'api_key': env.get(station.key_env, ''),
            'ordinal': len(sources) + 1,
            'selection': {'revision': revision, 'period': 'override', 'inherited': False, 'managed': False},
            'availability_managed': True,
            'stable': source_id == 'direct_flash',
        })
    return sources, config.timeout_seconds


async def call(messages, *, schema, max_tokens, audit_path=None, task_id=None, timeout_seconds=None,
               source_ids=None, schema_name=None):
    from api_sources.config import resolve_chain
    from api_sources.runner import run_structured_once
    if source_ids is None:
        sources, timeout = await asyncio.to_thread(resolve_chain, 'memory_encoding')
        sources = [s for s in sources if s['model']['id'] == 'direct_flash']
        response_format = None
    else:
        sources, timeout = await asyncio.to_thread(_resolve_ordered_sources, tuple(source_ids), route='memory_encoding')
        response_format = (
            {'type': 'json_schema', 'json_schema': {'name': schema_name, 'schema': schema}}
            if schema_name else None
        )
    # Preserve configured chat transport when no structured schema name is requested.
    # For named schemas, build_request() sends native json_schema on Gemini/relay sources
    # and degrades direct_flash to json_object + prompt schema on chat completions.
    prompt = [dict(m) for m in messages]
    if response_format is None:
        contract = json.dumps(schema, ensure_ascii=False, separators=(',', ':'))
        if not any(contract in m.get('content', '') for m in prompt):
            prompt[-1]['content'] += '\nAuthoritative output schema:\n' + contract
    return await run_structured_once(prompt, temperature=0.0, max_tokens=max_tokens,
        route='memory_encoding', enable_thinking=False, sources=sources,
        timeout_seconds=timeout if timeout_seconds is None else timeout_seconds,
        response_format=response_format, stop_on_output_error=True,
        audit_path=audit_path, task_id=task_id)
