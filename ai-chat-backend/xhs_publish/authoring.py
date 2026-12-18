"""Shared, source-preserving draft authoring for chat and Wander.

It never sends a note.  It only lets AI read the ordinary bookshelf/recall
tools, then returns the exact draft AI wrote for the caller to freeze.
"""
import json
from behavior_scheduler.execution_context import set_request_identity, reset_request_identity
from context_builder.channel_projection import backend_turn
from .composition import COMPOSITION_GUIDANCE, draft_diagnostic
from .store import FIELDS, field_error, validate_draft


async def read_material(action, params, *, bookshelf, deep_recall, session_id, source_key):
    """Run one existing read tool under the caller's stable identity."""
    reader = deep_recall if action == 'deep_recall' else bookshelf
    token = set_request_identity(session_id, '', source_key)
    try:
        result = await reader.execute(**params)
    finally:
        reset_request_identity(token)
    return {'kind': action + '_result', 'request': params, 'content': result.content,
            'error': result.error, 'status': result.status.value}


async def decide(*, messages, llm, actions, max_tokens=16384):
    """One AI authoring decision, shared by chat and the durable Wander loop."""
    def validate(result):
        raw = result.parsed
        if (isinstance(raw, dict) and raw.get('action') in actions
                and isinstance(raw.get('parameters', {}), dict)
                and isinstance(raw.get('reflection', ''), str)):
            return ''
        return 'publication_authoring_invalid_action'
    result = await llm(messages=messages, temperature=0, max_tokens=max_tokens,
                       route_label='wander_xhs_publication', result_validator=validate)
    raw = result.parsed if getattr(result, 'status', 'ok') == 'ok' else None
    if not isinstance(raw, dict) or raw.get('action') not in actions:
        raise ValueError('publication_authoring_invalid_action')
    if not isinstance(raw.get('parameters', {}), dict):
        raise ValueError('publication_authoring_invalid_action')
    return raw


async def complete_draft(draft, *, messages, llm):
    if not isinstance(draft, dict) or set(draft) - set(FIELDS):
        raise ValueError('invalid_draft_fields')
    errors = {k: draft_diagnostic(e) for k in FIELDS if (e := field_error(k, draft.get(k, '')))}
    if not errors:
        return validate_draft(draft)
    request = {'当前稿': draft, '需要修订的字段': errors}
    prompt = backend_turn('只补齐或修改列出的字段，保持原稿口吻。返回 {"action":"repair","parameters":{字段:原文}}。\n'
                          + json.dumps(request, ensure_ascii=False))
    result = await decide(messages=[*messages, prompt], llm=llm, actions={'repair'}, max_tokens=4096)
    fields = result.get('parameters', {})
    # Keep the original valid fields even if the author echoed or revised them.
    return validate_draft({**draft, **{key: fields[key] for key in errors if key in fields}})


async def write_draft(*, messages, instruction, llm, bookshelf, deep_recall, session_id, source_key):
    """Create a new draft from actual context, with at most two source reads."""
    turns = []
    contract = (COMPOSITION_GUIDANCE +
        '只输出 JSON：{"action":"bookshelf|deep_recall|draft|finish","parameters":{}}。'
        'draft 的 parameters 为 title、body、cover_text。资料读取参数：' +
        json.dumps({'bookshelf':bookshelf.parameters_schema,'deep_recall':deep_recall.parameters_schema},ensure_ascii=False))
    for _ in range(3):
        prompt = list(messages) + [backend_turn('[本次小红书创作委托]\n' + instruction +
            '\n已读参考材料：' + json.dumps(turns, ensure_ascii=False) + '\n' + contract)]
        raw = await decide(messages=prompt, llm=llm,
                           actions={'bookshelf', 'deep_recall', 'draft', 'finish'}, max_tokens=4096)
        action, params = raw.get('action'), raw.get('parameters') or {}
        if action == 'draft':
            return await complete_draft(params, messages=prompt, llm=llm)
        if action in {'bookshelf', 'deep_recall'} and isinstance(params, dict):
            turns.append(await read_material(action, params, bookshelf=bookshelf, deep_recall=deep_recall,
                session_id=session_id, source_key=source_key))
            continue
        if action == 'finish':
            raise ValueError('publication_draft_not_written')
        raise ValueError('publication_authoring_invalid_action')
    raise ValueError('publication_authoring_material_limit')
