"""Order ordinary chat memories after local admission, before delivery."""
from dataclasses import replace
from math import isfinite
import os
from threading import local
from time import perf_counter

import requests

from .recall_context import RecallContextPolicy, build_recall_context


MODEL = 'Qwen/Qwen3-Reranker-4B'
_connections = local()
_INSTRUCTION = ('Rank past conversations by how directly they answer the recalled question or '
                'identify the same episode. Prefer matching actions, participants, time and final '
                'outcomes. Shared forms of address and unrelated remarks are weak clues.')


def siliconflow_order(query, texts):
    from context_inspection import redact
    key = os.getenv('SILICONFLOW_STRUCTURED_API_KEY')
    if not key:
        raise ValueError('missing key')
    if not hasattr(_connections, 'session'):
        _connections.session = requests.Session()
    response = _connections.session.post(
        'https://api.siliconflow.cn/v1/rerank',
        headers={'Authorization': 'Bearer ' + key},
        json={'model': MODEL, 'instruction': _INSTRUCTION, 'query': redact(query), 'documents': redact(texts),
              'return_documents': False}, timeout=(1.5, 2.0), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError('rerank unavailable')
    data = response.json()
    results = data['results']
    if not all(type(r['index']) is int and isfinite(r['relevance_score']) for r in results):
        raise ValueError('invalid result')
    usage = data.get('usage') or (data.get('meta') or {}).get('tokens') or {}
    return [r['index'] for r in sorted(results, key=lambda x: -x['relevance_score'])], usage.get('input_tokens')


def refine_events(execution, projection, rank=siliconflow_order):
    """Only reorder material already visible. Keep the local lead and explicit anchors."""
    query = execution.query
    if (execution.material_lanes != ('event',) or not query.private_dialogue or not query.automatic
            or query.date_from or query.date_to or query.located_box_id or query.exact_source_match
            or projection.routed_materials or projection.evidence_included or projection.truncated
            or projection.rendered_layers.count('event') <= 2):
        return projection, {}
    by_id = {(h.document.source_layer, h.document.document_id): h for h in execution.result.hits}
    visible = [by_id[key] for key in projection.rendered_documents if key in by_id]
    if len(visible) != projection.rendered_hit_count:
        return projection, {}
    hits = [h for h in visible if h.document.source_layer == 'event']
    # The network sees just the current query and the same event passages as K.
    from .recall_context import _summary_blocks
    policy = RecallContextPolicy(private_dialogue=True, inline_original_images=True)
    blocks, _, _ = _summary_blocks(tuple(enumerate(visible, 1)), policy, 'k_second_person', '')
    texts = [block for _, hit, block, _, _ in blocks if hit.document.source_layer == 'event']
    if len(texts) != len(hits) or any(not text or text not in projection.text for text in texts):
        return projection, {}
    started = perf_counter()
    info = {'model': MODEL, 'candidates': len(hits)}
    try:
        order, tokens = rank(query.text, texts)
        if sorted(order) != list(range(len(hits))):
            raise ValueError('incomplete order')
        info.update(input_tokens=tokens, order=order)
        keep = set(order[:2]) | {0}
        keep.update(i for i, hit in enumerate(hits) if hit.direct_match or hit.contextual_reason)
        ordered = iter(hits[i] for i in order if i in keep)
        chosen = tuple(h for h in (next(ordered, None) if hit.document.source_layer == 'event' else hit
                                   for hit in visible) if h is not None)
        refined = build_recall_context(replace(execution.result, hits=chosen), execution.evidence, policy=policy)
        if (refined.rendered_hit_count != len(chosen) or refined.truncated
                or not set(refined.rendered_source_message_ids).issubset(projection.rendered_source_message_ids)):
            raise ValueError('projection changed')
        info.update(status='ranked', kept=len(keep))
        return refined, info
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        info.update(status='local', reason=type(exc).__name__)
        return projection, info
    finally:
        info['duration_ms'] = round((perf_counter() - started) * 1000)
