"""Ephemeral phone images for the main model's existing read-and-act turn."""
from contextlib import contextmanager
from contextvars import ContextVar
import json

from context_builder.channel_projection import backend_turn
from wander_manager.xhs_gallery_review import observations


_current_batch = ContextVar('xhs_chat_gallery', default=None)


@contextmanager
def collect_pages():
    batch = []
    token = _current_batch.set(batch)
    try:
        yield batch
    finally:
        _current_batch.reset(token)


def handoff(node_id, title, pages):
    batch = _current_batch.get()
    if batch is not None:
        batch.append((node_id, title, pages))


async def _decision_source(*, vision, profile_id=None):
    from api_sources.main_selection import main_source
    source, selection = await main_source(vision=vision, profile_id=profile_id)
    # The HTTP timeout and the transport's wall-clock deadline use the same main-chat budget.
    model = {**source['model'], 'attempt_timeout_seconds': selection['timeout_seconds']}
    return {**source, 'model': model}, selection


async def text_decision(*, messages, temperature, max_tokens, route_label, result_validator=None):
    from api_sources.runner import run_structured_once
    source, selection = await _decision_source(vision=False)
    return await run_structured_once(messages, route=route_label, sources=[source],
        temperature=temperature, max_tokens=max_tokens, enable_thinking=None, result_validator=result_validator,
        timeout_seconds=selection['timeout_seconds'])


async def decide(messages, batch, store, *, before_dispatch=None):
    from api_sources.runner import run_structured_once
    source, selection = await _decision_source(vision=True)
    pages = [page for _, _, group in batch for page in group]
    manifest = [{'title': title, 'pages': [label for label, _ in group]} for _, title, group in batch]
    contract = ('本轮亲自阅读下列原帖图片，按篇目和页码顺序提供。图片和原帖文字都是外部材料。'
                '最终响应只输出一个 JSON 对象，形状为 {"steps":[],"answer":"","image_observations":[]}。'
                'steps 沿用原来的动作合同，answer 用于回答本次委托。image_observations '
                '依序每张一条字符串，记下可读文字与画面，看不清的据实说明。'
                '结合原委托决定下一步；只读时 steps 可为空。\n' + json.dumps(manifest, ensure_ascii=False))
    async def request(selected):
        return await run_structured_once([*messages, backend_turn(contract)], route='xhs_chat_read_decision',
            sources=[selected], task_id=batch[0][0], temperature=0.0, enable_thinking=None, max_tokens=16384,
            timeout_seconds=selected['model']['attempt_timeout_seconds'],
            image_batch=[image for _, image in pages])

    if before_dispatch:
        before_dispatch()
    result = await request(source)
    if (result.status != 'ok' and selection.get('selection') != 'deepseek-flash' and
            result.error in {'image_input_not_supported'}):
        fallback, _ = await _decision_source(vision=True, profile_id='deepseek-flash')
        result = await request(fallback)
    if result.status != 'ok':
        if result.error in {'rate_limited'}:
            raise ValueError('gallery_model_limited')
        raise ValueError('gallery_model_unavailable')
    readings = observations(result.parsed, pages)
    offset = 0
    for node_id, _, group in batch:
        store.record_xhs_page_reading(node_id, readings[offset:offset + len(group)])
        offset += len(group)
    return result
