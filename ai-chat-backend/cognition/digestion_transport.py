"""Use the selected cognition family and retain its final raw response for review."""
import asyncio
import json
from .books import BookError


def complete_object(content):
    """Accept a complete object followed by stray prose, retaining the raw return."""
    from structured_json_text import extract_json_object
    parsed = extract_json_object(content, allow_leading_prose=False, reject_trailing_json_chars=False)
    return json.dumps(parsed, ensure_ascii=False)


async def call(prompt):
    from api_sources.config import BOOK_WRITING_SOURCE, resolve_chain
    from api_sources.runner import run_structured_once
    from llm_usage_scope import usage_metadata_scope
    from .diagnostics import identifiers
    from .digestion_prompt import DigestionPrompt
    route = 'cognition_brief_review' if prompt.stage == 'brief_review' else 'cognition_maintenance'
    if isinstance(prompt, DigestionPrompt):
        sources, _ = await asyncio.to_thread(resolve_chain, route, preferred_source=BOOK_WRITING_SOURCE)
    else:
        sources, _ = await asyncio.to_thread(resolve_chain, route)
    if not sources:
        raise BookError('认知消化来源未就绪')
    with usage_metadata_scope(**identifiers(prompt.source_date, prompt.run_id), **prompt.transport_metadata()):
        result = await run_structured_once(prompt.wire()[1], temperature=1.0, max_tokens=32768,
            route=route, enable_thinking=getattr(prompt, 'preferred_thinking', None), request_timeout=600,
            sources=sources, timeout_seconds=600, json_mode=True,
            stop_on_output_error=True, retry_on_refusal=False)
    response = {'content': result.raw_content or '', 'task_id': result.task_id,
                'usage': result.usage, 'finish_reason': result.finish_reason}
    if (prompt.stage == 'brief_projection' and result.raw_content and
            result.status == 'json_parse_error' and result.finish_reason in (None, '', 'stop')):
        # The compiler owns this contract. Checkpoint the exact paid response
        # before interpreting its envelope or considering a repair request.
        return response
    if (prompt.stage == 'brief_projection' and result.status == 'validation_error' and
            result.error == 'output_incomplete'):
        from .provider_contract import IncompleteOutputError
        error = IncompleteOutputError('认知简版返回被截断')
        error.response = response
        raise error
    if result.status == 'json_parse_error' and result.finish_reason in (None, 'stop'):
        try:
            content = complete_object(response['content'])
        except (ValueError, TypeError):
            pass
        else:
            return {**response, 'content': content, 'raw_content': response['content'],
                    'syntax_normalization': 'complete_object_with_trailing_text'}
    if result.status != 'ok':
        error = BookError('认知消化调用未完成；原返回已保留，等待核查')
        error.response = response
        error.code = result.status
        error.request_dispatched = getattr(result, 'request_dispatched', None)
        raise error
    return response
