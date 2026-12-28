"""Order ordinary chat memories after local admission, before delivery."""
from dataclasses import replace
from datetime import date
from math import isfinite
import os
from threading import local
from time import perf_counter

import requests

from .recall import _normalized, _term_matches, _word_query_terms
from .recall_context import RecallContextPolicy, _render_process_body, build_recall_context
from .state_changes import search_text as progress_text


MODEL = 'Qwen/Qwen3-Reranker-4B'
DEFAULT_MIN_RERANK_SCORE = 0.25
SOFT_EVIDENCE_MIN_SCORE = 0.18
STRONG_RERANK_SCORE = 0.55
MAX_MODERATE_RERANK_EVENTS = 6
MAX_STRONG_RERANK_EVENTS = 12
MAX_SOFT_RESCUE_EVENTS = 2
MAX_SUB_BOXES_PER_THREAD = 3
MAX_SUB_BOXES_TOTAL = 6
_PROTECTED_CONTEXT_REASONS = frozenset({
    'matching_original_exchange',
    'dated_spoken_source',
    'shared_statement',
})
_connections = local()
_INSTRUCTION = ('Rank past conversations by how directly they answer the recalled question or '
                'identify the same episode. Prefer matching actions, participants, time and final '
                'outcomes. Shared forms of address and unrelated remarks are weak clues.')


def _min_rerank_score() -> float:
    raw = os.getenv('MIRROW_EVENT_RERANK_MIN_SCORE', '').strip()
    if not raw:
        return DEFAULT_MIN_RERANK_SCORE
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_MIN_RERANK_SCORE
    if not isfinite(value):
        return DEFAULT_MIN_RERANK_SCORE
    return max(0.0, min(1.0, value))


def _unpack_rank_result(ranked):
    if isinstance(ranked, tuple) and len(ranked) == 3:
        order, scores, tokens = ranked
        return order, scores, tokens
    if isinstance(ranked, tuple) and len(ranked) == 2:
        order, tokens = ranked
        return order, None, tokens
    raise ValueError('invalid rank result')


def siliconflow_order(query, texts):
    from context_inspection import redact
    key = os.getenv('SILICONFLOW_STRUCTURED_API_KEY')
    if not key:
        raise ValueError('missing_key')
    if not hasattr(_connections, 'session'):
        _connections.session = requests.Session()
    response = _connections.session.post(
        'https://api.siliconflow.cn/v1/rerank',
        headers={'Authorization': 'Bearer ' + key},
        json={'model': MODEL, 'instruction': _INSTRUCTION, 'query': redact(query), 'documents': redact(texts),
              'return_documents': False}, timeout=(2.0, 4.5), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f'http_{response.status_code}')
    data = response.json()
    results = data['results']
    if not all(type(r['index']) is int and isfinite(r['relevance_score']) for r in results):
        raise ValueError('invalid result')
    usage = data.get('usage') or (data.get('meta') or {}).get('tokens') or {}
    sorted_results = sorted(results, key=lambda x: -x['relevance_score'])
    scores = {r['index']: float(r['relevance_score']) for r in results}
    return [r['index'] for r in sorted_results], scores, usage.get('input_tokens')


def _select_thread_sub_boxes(hit, points, rendered_source_ids, rendered_event_ids, query_text, max_count):
    """Select bounded, verified sub-box reading points from a visible historical thread."""
    if not hit.document.document_id.startswith('thread:') or max_count <= 0:
        return ()
    member_points = [
        p for p in points
        if p.relation != 'candidate'
        and p.document.document_id == hit.document.document_id
        and str(p.node.summary or '').strip()
        and p.node.event_id in rendered_event_ids
        and p.node.source_message_ids
        and set(p.node.source_message_ids).issubset(rendered_source_ids)
    ]
    if len(member_points) <= 1:
        return ()
    limit = min(MAX_SUB_BOXES_PER_THREAD, max_count)
    if len(member_points) <= limit:
        return tuple(member_points), tuple(member_points)
    matched_eids = set(hit.document.matched_event_ids)
    terms = tuple(dict.fromkeys(t for t in (*hit.matched_terms, *_word_query_terms(query_text)) if t))
    ranked = sorted(
        enumerate(member_points),
        key=lambda item: (
            item[1].node.event_id in matched_eids or item[1].label == '命中记录',
            sum(
                1 for t in terms
                if _term_matches(t, progress_text(item[1].node.summary, item[1].node.state_changes))
            ),
            bool(item[1].node.state_changes) or item[1].label == '最近明确进展',
            item[0],
        ),
        reverse=True,
    )
    chosen_indexes = sorted(idx for idx, _ in ranked[:limit])
    return tuple(member_points[idx] for idx in chosen_indexes), tuple(member_points)


def _render_sub_box_text(hit, point) -> str:
    bare_hit = replace(hit, document=replace(hit.document, display_text=''))
    body, _, _ = _render_process_body(
        bare_hit,
        (point,),
        len(str(point.node.summary or '')) + 4_000,
        'k_second_person',
    )
    if not body:
        return ''
    prefix = '- 你记得的经过：\n'
    if hit.document.confidence < 0.65:
        prefix += '（这段来源的把握较低）\n'
    return prefix + body


def _narrow_thread_hit(hit, member_points, winning_subs):
    """Narrow a winning sub-box rescue to traceable sub-box node(s) with local continuity."""
    member_pos = {pt.node.event_id: idx for idx, pt in enumerate(member_points)}
    picked = sorted(
        winning_subs,
        key=lambda item: (-item[2], member_pos[item[1].node.event_id]),
    )[:2]
    selected_eids = {pt.node.event_id for _, pt, _ in picked}
    selected_activities = {pt.node.activity_id for _, pt, _ in picked if pt.node.activity_id}
    if selected_activities:
        for pt in member_points:
            if pt.node.activity_id and pt.node.activity_id in selected_activities:
                selected_eids.add(pt.node.event_id)
    if any(pt.node.state_changes for pt in member_points if pt.node.event_id in selected_eids):
        earliest_idx = min(member_pos[eid] for eid in selected_eids)
        for pt in member_points:
            if member_pos[pt.node.event_id] > earliest_idx and pt.node.state_changes:
                selected_eids.add(pt.node.event_id)
    selected_nodes = tuple(pt.node for pt in member_points if pt.node.event_id in selected_eids)
    selected_mids = tuple(dict.fromkeys(mid for node in selected_nodes for mid in node.source_message_ids))
    selected_mid_set = set(selected_mids)
    selected_anchors = tuple(a for a in hit.document.source_anchors if a.message_id in selected_mid_set)
    node_dates = []
    for node in selected_nodes:
        for raw in (node.occurred_at[:10], node.reported_at[:10]):
            if raw:
                try:
                    date.fromisoformat(raw)
                    node_dates.append(raw)
                except ValueError:
                    pass
    doc_kwargs = {
        'event_nodes': selected_nodes,
        'event_ids': tuple(node.event_id for node in selected_nodes),
        'matched_event_ids': (),
        'source_message_ids': selected_mids,
        'source_anchors': selected_anchors,
        'summaries': tuple(node.summary for node in selected_nodes),
        'display_text': '',
        'recollections': (),
        'reading_companions': (),
    }
    if node_dates:
        doc_kwargs['date_from'] = min(node_dates)
        doc_kwargs['date_to'] = max(node_dates)
    return replace(hit, document=replace(hit.document, **doc_kwargs))


def refine_events(execution, projection, rank=None, *, relaxed_fallback: bool = False):
    """Order and filter recalled event boxes and episode nodes before delivery, keeping explicit anchors."""
    if rank is None:
        rank = siliconflow_order
    query = execution.query
    node_routed = tuple(item for item in projection.routed_materials if item[0] == 'episode_node')
    non_node_routed = tuple(item for item in projection.routed_materials if item[0] != 'episode_node')
    query_text = str(getattr(query, 'text', '') or '')
    short_query = bool(query_text) and len(_normalized(query_text)) < 4
    event_count = projection.rendered_layers.count('event')
    if (execution.material_lanes not in (('event',), ('dated_event',), ('outcome',)) or not query.private_dialogue or not query.automatic
            or query.located_box_id or query.exact_source_match
            or non_node_routed or projection.evidence_included or projection.truncated
            or event_count + len(node_routed) < 1):
        return projection, {}
    result = getattr(execution, 'result', None)
    if result is None:
        return projection, {}
    by_id = {(h.document.source_layer, h.document.document_id): h for h in result.hits}
    visible = [by_id[key] for key in projection.rendered_documents if key in by_id]
    from .recall_admission import recall_support_level
    rare_keyword_present = any(
        getattr(h, 'contextual_reason', '') == 'rare_stored_keyword'
        for h in visible if h.document.source_layer == 'event'
    )
    secondary_present = any(
        recall_support_level(h) == 'secondary'
        for h in visible if h.document.source_layer == 'event'
    )
    if (event_count < 2 and not short_query and not node_routed
            and not rare_keyword_present and not secondary_present and not relaxed_fallback):
        return projection, {}
    if len(visible) + len(node_routed) != projection.rendered_hit_count:
        return projection, {}
    from .material_readers import Material
    from .material_recall import _merge
    text_by_key = {
        (layer, key): text
        for layer, key, text in getattr(projection, 'routed_material_texts', ())
    }
    node_materials = [
        Material(layer=layer, key=key, text=text_by_key[(layer, key)], message_ids=mids, event_ids=eids)
        for layer, key, mids, eids in node_routed
        if (layer, key) in text_by_key and text_by_key[(layer, key)]
    ]
    if len(node_materials) != len(node_routed):
        return projection, {}
    hits = [h for h in visible if h.document.source_layer == 'event']
    # The network sees just the current query and the same passages as AI.
    from .recall_context import _summary_blocks
    policy = RecallContextPolicy(private_dialogue=True, inline_original_images=True)
    blocks, _, _ = _summary_blocks(tuple(enumerate(visible, 1)), policy, 'k_second_person', '')
    event_blocks = [(hit, block, points) for _, hit, block, _, points in blocks if hit.document.source_layer == 'event']
    event_texts = [block for _, block, _ in event_blocks]
    if len(event_texts) != len(hits) or any(not text or text not in projection.text for text in event_texts):
        return projection, {}
    node_texts = [item.text for item in node_materials]
    if any(text not in projection.text for text in node_texts):
        return projection, {}
    rendered_source_ids = set(projection.rendered_source_message_ids)
    rendered_event_ids = set(projection.rendered_event_ids)
    sub_box_entries = []
    member_points_by_event = {}
    for event_idx, (hit, _block, points) in enumerate(event_blocks):
        remaining_budget = MAX_SUB_BOXES_TOTAL - len(sub_box_entries)
        if remaining_budget <= 0:
            break
        selected_subs = _select_thread_sub_boxes(
            hit, points, rendered_source_ids, rendered_event_ids, query_text, remaining_budget
        )
        if not selected_subs:
            continue
        chosen_pts, member_pts = selected_subs
        rendered_subs = []
        for point in chosen_pts:
            sub_text = _render_sub_box_text(hit, point)
            if sub_text:
                rendered_subs.append((point, sub_text))
        if len(rendered_subs) > 1:
            member_points_by_event[event_idx] = member_pts
            for point, sub_text in rendered_subs:
                sub_box_entries.append((event_idx, point, sub_text))
    sub_box_texts = [text for _, _, text in sub_box_entries]
    combined_texts = [*event_texts, *node_texts, *sub_box_texts]
    if not combined_texts:
        return projection, {}
    started = perf_counter()
    query_ctx = str(getattr(query, 'context_text', '') or '')
    rerank_query = (
        f"{query_text}\n（当前对话上文：{query_ctx[-220:]}）"
        if short_query and query_ctx
        else query_text
    )
    info = {'model': MODEL, 'candidates': len(hits) + len(node_materials)}
    if sub_box_entries:
        info['sub_box_candidates'] = len(sub_box_entries)
    if node_materials:
        info.update(event_candidates=len(hits), node_candidates=len(node_materials))
    try:
        order, scores, tokens = _unpack_rank_result(rank(rerank_query, combined_texts))
        if sorted(order) != list(range(len(combined_texts))):
            raise ValueError('incomplete order')
        info.update(input_tokens=tokens, order=order)
        event_count_n = len(hits)
        node_end = event_count_n + len(node_materials)
        event_order = [i for i in order if i < event_count_n]
        node_order = [i - event_count_n for i in order if event_count_n <= i < node_end]
        sub_box_rescued = []
        is_weak_hit = lambda hit: getattr(hit, 'contextual_reason', '') == 'weak_evidence_fallback'
        if scores is None:
            protected_non_weak = {
                j for j, hit in enumerate(hits)
                if not is_weak_hit(hit) and (hit.direct_match or hit.contextual_reason)
            }
            lead_non_weak = next((j for j, hit in enumerate(hits) if not is_weak_hit(hit)), 0 if hits else None)
            keep = set(event_order[:2]) | ({lead_non_weak} if lead_non_weak is not None else set()) | protected_non_weak
            weak_kept_count = 0
            kept_event_hits = []
            for i in event_order:
                if i not in keep:
                    continue
                if is_weak_hit(hits[i]):
                    if weak_kept_count >= 2:
                        keep.discard(i)
                        continue
                    weak_kept_count += 1
                kept_event_hits.append(hits[i])
            kept_node_materials = [node_materials[idx] for idx in node_order]
        else:
            if any(not isfinite(float(val)) for val in scores.values()):
                raise ValueError('non_finite_score')
            min_score = _min_rerank_score()
            effective_min = min_score
            is_dated = bool(getattr(query, 'date_from', '') or getattr(query, 'date_to', ''))
            query_norm_len = len(_normalized(query_text))
            direct_match_indices = (
                set() if relaxed_fallback else {
                    i for i, hit in enumerate(hits)
                    if hit.direct_match
                    and not is_weak_hit(hit)
                    and not short_query
                    and getattr(hit, 'contextual_reason', '') != 'verbatim_source_match'
                }
            )
            allow_undated_direct = query_norm_len >= 8 and len(direct_match_indices) <= 2
            protected = {
                i
                for i, hit in enumerate(hits)
                if (
                    not is_weak_hit(hit)
                    and getattr(hit, 'contextual_reason', '') in _PROTECTED_CONTEXT_REASONS
                )
                or (
                    i in direct_match_indices
                    and (is_dated or (allow_undated_direct and float(scores.get(i, 0.0)) >= 0.15))
                )
            }
            sub_scores_by_event = {}
            for offset, (event_idx, point, _) in enumerate(sub_box_entries):
                sub_idx = node_end + offset
                sub_scores_by_event.setdefault(event_idx, []).append(
                    (sub_idx, point, float(scores.get(sub_idx, 0.0)))
                )
            event_pos = {i: pos for pos, i in enumerate(event_order)}
            passing_modes = {}
            for i in event_order:
                whole_score = float(scores.get(i, 0.0))
                if whole_score >= effective_min:
                    passing_modes[i] = ('whole', whole_score, ())
                elif i not in protected and not is_weak_hit(hits[i]) and i in sub_scores_by_event:
                    winning_subs = [item for item in sub_scores_by_event[i] if item[2] >= effective_min]
                    if winning_subs:
                        passing_modes[i] = ('sub_box', max(item[2] for item in winning_subs), winning_subs)
            prox = getattr(query, 'proximity_date', '')

            def _rerank_recency_bonus(hit) -> float:
                doc_date = hit.document.date_to
                if is_dated or not prox or not doc_date:
                    return 0.0
                try:
                    days = abs((date.fromisoformat(prox) - date.fromisoformat(doc_date)).days)
                except ValueError:
                    return 0.0
                return 0.03 / (1.0 + days / 7.0)

            ranked_non_weak = sorted(
                (i for i in passing_modes if not is_weak_hit(hits[i])),
                key=lambda i: (-(passing_modes[i][1] + _rerank_recency_bonus(hits[i])), event_pos[i]),
            )
            ranked_weak = sorted(
                (i for i in passing_modes if is_weak_hit(hits[i])),
                key=lambda i: (-(passing_modes[i][1] + _rerank_recency_bonus(hits[i])), event_pos[i]),
            )
            # Phase 1: determine non-weak passing, protected, and soft-rescued events
            # independently so weak_evidence_fallback hits can never displace them.
            non_weak_passing = []
            for i in ranked_non_weak:
                raw_score = passing_modes[i][1]
                if raw_score >= STRONG_RERANK_SCORE:
                    if len(non_weak_passing) < MAX_STRONG_RERANK_EVENTS:
                        non_weak_passing.append(i)
                elif len(non_weak_passing) < MAX_MODERATE_RERANK_EVENTS:
                    non_weak_passing.append(i)
            non_weak_passing_set = set(non_weak_passing)
            non_weak_base_keep = non_weak_passing_set | {
                i for i in event_order if i in protected and i not in non_weak_passing_set
            }
            soft_rescued_indices = []
            if not short_query and not relaxed_fallback:
                def _has_strong_local_evidence(hit) -> bool:
                    if is_weak_hit(hit):
                        return False
                    return (
                        getattr(hit, 'contextual_reason', '') in {
                            'rare_stored_keyword',
                            'specific_topic_term',
                            'all_age_semantic_rescue',
                            'exact_rare_lexical',
                        }
                        or (
                            hit.direct_match
                            and query_norm_len >= 6
                            and getattr(hit, 'contextual_reason', '') != 'verbatim_source_match'
                            and (is_dated or len(direct_match_indices) <= 2)
                        )
                        or (hit.semantic_score is not None and hit.semantic_score >= 0.64)
                    )

                for i in event_order:
                    if i in non_weak_base_keep:
                        continue
                    if (
                        len(soft_rescued_indices) >= MAX_SOFT_RESCUE_EVENTS
                        or len(non_weak_base_keep) + len(soft_rescued_indices) >= MAX_STRONG_RERANK_EVENTS
                    ):
                        break
                    if not _has_strong_local_evidence(hits[i]):
                        continue
                    whole_score = float(scores.get(i, 0.0))
                    best_sub = max(
                        sub_scores_by_event.get(i, ()),
                        key=lambda item: item[2],
                        default=None,
                    )
                    best_score = max(whole_score, best_sub[2] if best_sub is not None else 0.0)
                    if SOFT_EVIDENCE_MIN_SCORE <= best_score < effective_min:
                        soft_rescued_indices.append(i)
                        if best_sub is not None and best_sub[2] > whole_score:
                            passing_modes[i] = ('sub_box', best_sub[2], [best_sub])
            soft_rescued_set = set(soft_rescued_indices)
            non_weak_kept_indices = [
                *non_weak_passing,
                *soft_rescued_indices,
                *(i for i in event_order if i in protected and i not in non_weak_passing_set and i not in soft_rescued_set),
            ]
            # Phase 2: fill remaining seats (up to 2 weak items) without displacing non-weak hits.
            weak_kept_indices = []
            for i in ranked_weak:
                if len(weak_kept_indices) >= 2:
                    break
                raw_score = passing_modes[i][1]
                cap = MAX_STRONG_RERANK_EVENTS if raw_score >= STRONG_RERANK_SCORE else MAX_MODERATE_RERANK_EVENTS
                if len(non_weak_kept_indices) + len(weak_kept_indices) < cap:
                    weak_kept_indices.append(i)

            kept_indices = [*non_weak_kept_indices, *weak_kept_indices]
            keep = set(kept_indices)
            kept_event_hits = []
            for i in kept_indices:
                mode_info = passing_modes.get(i)
                if mode_info is not None and mode_info[0] == 'sub_box':
                    narrowed = _narrow_thread_hit(hits[i], member_points_by_event[i], mode_info[2])
                    kept_event_hits.append(narrowed)
                    sub_box_rescued.append({
                        'document_id': hits[i].document.document_id,
                        'event_ids': list(narrowed.document.event_ids),
                        'whole_score': round(float(scores.get(i, 0.0)), 4),
                        'sub_box_score': round(mode_info[1], 4),
                    })
                else:
                    kept_event_hits.append(hits[i])
            kept_node_materials = [
                node_materials[i - event_count_n]
                for i in order
                if event_count_n <= i < node_end and float(scores.get(i, 0.0)) >= effective_min
            ]
            info.update(
                min_score=min_score,
                top_scores=[round(float(scores.get(i, 0.0)), 4) for i in order[:3]],
            )
            if sub_box_rescued:
                info['sub_box_rescued'] = sub_box_rescued
            if soft_rescued_indices:
                info['soft_rescued'] = len(soft_rescued_indices)
            if node_materials:
                info.update(
                    kept_nodes=len(kept_node_materials),
                    dropped_nodes=len(node_materials) - len(kept_node_materials),
                )
            if effective_min != min_score:
                info['effective_min'] = effective_min
        # Phase 3: budget-safe projection & node merge; shed trailing weak hits before failing.
        non_weak_event_hits = [h for h in kept_event_hits if not is_weak_hit(h)]
        weak_event_hits = [h for h in kept_event_hits if is_weak_hit(h)]
        hard_limit = projection.hard_char_limit or policy.max_total_chars
        render_policy = replace(
            policy,
            max_summary_chars=min(policy.max_summary_chars, max(400, hard_limit)),
            max_total_chars=max(600, min(policy.max_total_chars, hard_limit)),
        )
        refined = None
        kept_weak_count = 0
        last_exc: ValueError | None = None
        for weak_count in range(len(weak_event_hits), -1, -1):
            trial_events = [*non_weak_event_hits, *weak_event_hits[:weak_count]]
            ordered = iter(trial_events)
            chosen = tuple(
                h for h in (
                    next(ordered, None) if hit.document.source_layer == 'event' else hit
                    for hit in visible
                )
                if h is not None
            )
            trial = build_recall_context(replace(execution.result, hits=chosen), execution.evidence, policy=render_policy)
            if trial.rendered_hit_count != len(chosen) or trial.truncated:
                last_exc = ValueError('projection changed')
                continue
            if kept_node_materials:
                trial = _merge(replace(trial, hard_char_limit=hard_limit), kept_node_materials)
                if trial.truncated or len(trial.routed_materials) != len(kept_node_materials):
                    last_exc = ValueError('projection changed')
                    continue
            else:
                trial = replace(trial, hard_char_limit=hard_limit)
                if len(trial.text) > hard_limit:
                    last_exc = ValueError('projection changed')
                    continue
            if (
                not set(trial.rendered_source_message_ids).issubset(rendered_source_ids)
                or not set(trial.rendered_event_ids).issubset(rendered_event_ids)
            ):
                last_exc = ValueError('projection changed')
                continue
            refined = trial
            kept_weak_count = weak_count
            break
        if refined is None:
            raise last_exc or ValueError('projection changed')
        total_kept = len(non_weak_event_hits) + kept_weak_count + len(kept_node_materials)
        if scores is None:
            info['kept'] = total_kept
        else:
            info.update(
                kept=total_kept,
                dropped=(len(hits) + len(node_materials)) - total_kept,
            )
        info['status'] = 'ranked'
        return refined, info
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
        detail = str(exc).strip() if isinstance(exc, ValueError) else ""
        reason = f"{type(exc).__name__}:{detail}" if detail and len(detail) <= 40 and "\n" not in detail else type(exc).__name__
        info.update(status='local', reason=reason)
        return projection, info
    finally:
        info['duration_ms'] = round((perf_counter() - started) * 1000)
