"""Assemble the selected read models inside the one chat memory projection."""
from dataclasses import replace
from datetime import date, datetime, time, timedelta
import logging
import re
import sqlite3
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .material_readers import Material, read_day, read_diary, read_frequency, read_original, read_period
from .material_routing import (APPROXIMATE, CLOCK, LAST_DIALOGUE,
                               choose_materials, dated_comparison, match_day_period)
from .recall import RecallResult
from .process_reading import search_reading
from .recall_context import RecallContextPolicy, build_recall_context
from .recall_evidence import RecallEvidenceBundle, RecallEvidencePolicy
from .recall_routing import is_strict_time_query, route_recall_query
from .recall_service import ShadowRecallExecution, run_shadow_recall
from .source_time import instant

log = logging.getLogger(__name__)
_VERBATIM_REQUEST_RE = re.compile(
    r"原话|原文|逐字|原句|前半句|上半句|后半句|下半句|下一句|上一句|前面那句|后面那句|"
    r"接(?:什么|啥)|(?:前面|后面)(?:(?:接|说|写|是)了?)?(?:什么|啥|怎么说)|怎么说的|「[^」]{2,120}」|“[^”]{2,120}”"
)
_GENERIC_DATED_RE = re.compile(
    r"我们|咱们|你们|他们|到底|究竟|发生|聊了|聊聊|说了|做了|干了|干嘛|什么|啥|哪些事|事情|过吗|了吗|[吗呢呀啊吧的了\s\W_]+"
)


def _substantive_dated_content(text: str) -> bool:
    return len(_GENERIC_DATED_RE.sub("", str(text or ""))) >= 3


def _range_overlaps(start: str, end: str, q_from: str, q_to: str) -> bool:
    if not start and not end:
        return False
    return (not end or end >= q_from) and (not start or start <= q_to)


def _outside_date_window(doc, q_from: str, q_to: str) -> bool:
    if not (doc.active_date_from or doc.active_date_to or doc.date_from or doc.date_to):
        return False
    return not (
        _range_overlaps(doc.active_date_from, doc.active_date_to, q_from, q_to)
        or _range_overlaps(doc.date_from, doc.date_to, q_from, q_to)
    )


def _merge(projection, materials, *, max_hits: int | None = None):
    base_docs = list(projection.rendered_documents)
    base_layers = list(projection.rendered_layers)
    mids = list(projection.rendered_source_message_ids)
    anchors = list(projection.rendered_anchor_message_ids)
    events = list(projection.rendered_event_ids)
    lead_blocks = []
    lead_docs = []
    lead_layers = []
    tail_blocks = []
    tail_docs = []
    tail_layers = []
    visible = []
    visible_texts = []
    seen_docs = set(base_docs)
    base_chars = len(projection.text)
    added_chars = 0
    current_hits = projection.rendered_hit_count
    truncated = projection.truncated

    def _current_len(extra_len):
        parts = len(lead_blocks) + (1 if projection.text else 0) + len(tail_blocks)
        return base_chars + added_chars + extra_len + (2 * parts if parts else 0)

    for item in materials:
        if item.entries and set(item.event_ids).intersection(events):
            remaining = [entry for entry in item.entries if entry[0] not in events]
            if not remaining:
                continue
            item = replace(item, text=item.text.partition(' · ')[0] + ' · ' + ' / '.join(e[2] for e in remaining),
                           message_ids=tuple(dict.fromkeys(mid for e in remaining for mid in e[1])),
                           event_ids=tuple(e[0] for e in remaining))
        identity = item.layer, item.key
        if identity in seen_docs or (item.layer == 'original' and item.key in projection.rendered_anchor_message_ids):
            if item.layer == 'original' and item.key not in anchors:
                anchors.append(item.key)
            continue
        is_companion = (
            item.layer == 'original'
            and (
                bool(item.event_ids and set(item.event_ids).intersection(events))
                or bool(item.message_ids and set(item.message_ids).intersection(mids))
            )
        )
        if not is_companion and max_hits is not None and current_hits >= max_hits:
            truncated = True
            continue
        body = item.detail if item.detail and set(item.event_ids).intersection(events) else item.text
        if _current_len(len(body)) > projection.hard_char_limit:
            truncated = True
            continue
        seen_docs.add(identity)
        added_chars += len(body)
        if not is_companion:
            current_hits += 1
        if item.layer == 'episode_node':
            lead_blocks.append(body)
            lead_layers.append(item.layer)
            lead_docs.append(identity)
        else:
            tail_blocks.append(body)
            tail_layers.append(item.layer)
            tail_docs.append(identity)
        if item.layer == 'original':
            anchors.append(item.key)
        mids.extend(item.message_ids)
        events.extend(item.event_ids)
        visible.append((item.layer, item.key, item.message_ids, item.event_ids))
        visible_texts.append((item.layer, item.key, body))

    blocks = [*lead_blocks, *([projection.text] if projection.text else []), *tail_blocks]
    docs = [*lead_docs, *base_docs, *tail_docs]
    layers = [*lead_layers, *base_layers, *tail_layers]
    return replace(projection, text='\n\n'.join(blocks), rendered_documents=tuple(docs),
        rendered_layers=tuple(layers), rendered_hit_count=current_hits,
        rendered_source_message_ids=tuple(dict.fromkeys(mids)), rendered_event_ids=tuple(dict.fromkeys(events)),
        rendered_anchor_message_ids=tuple(dict.fromkeys(anchors)),
        routed_materials=projection.routed_materials + tuple(visible),
        routed_material_texts=projection.routed_material_texts + tuple(visible_texts),
        truncated=truncated)


def automatic_projection(
    service,
    query,
    envelope,
    reference_date,
    anchor,
    limit,
    policy,
    force_detail,
    recent,
    *,
    relax_required_hours: bool = False,
    _allow_multi_split: bool = True,
    _allow_present_passage_recall: bool = False,
):
    private_dialogue = bool(policy and policy.private_dialogue)
    last_day = (service.source.chat.previous_dialogue_day(anchor.session_id, anchor.active_date)
                if private_dialogue and anchor and LAST_DIALOGUE.search(query.text) else '')
    plan = choose_materials(query.text, reference_date, service.semantic_index, support=envelope.support_text,
                            last_dialogue_day=last_day, private_dialogue=private_dialogue,
                            anchor_day=anchor.active_date if anchor else '')
    lanes = plan.lanes
    if _allow_present_passage_recall and lanes == ("present",):
        lanes = ("event",)
        plan = replace(plan, lanes=("event",), ambiguous=True)
    if (
        _allow_multi_split
        and not plan.second_event
        and not getattr(envelope, "referent_resolved_query", "")
        and not getattr(envelope, "is_turn_correction", False)
        and lanes not in (("closing",), ("address",))
    ):
        from .multi_question_recall import build_recall_query_views, run_multi_view_automatic_projection

        views, coverage_ratio = build_recall_query_views(
            query.text,
            has_second_event=bool(plan.second_event),
        )
        if len(views) >= 2:
            return run_multi_view_automatic_projection(
                service,
                query,
                envelope,
                reference_date,
                anchor,
                limit,
                policy,
                force_detail,
                recent,
                views=views,
                coverage_ratio=coverage_ratio,
                relax_required_hours=relax_required_hours,
            )
    address = None
    exact_scene = False
    if plan.past_clause and lanes == ('event',) and not plan.second_event:
        query = replace(query, text=plan.past_clause, variants=(query.text,))
    if private_dialogue and anchor and not plan.date_from:
        from .conversational_cues import familiar_address, locate_episode, related_scene_boxes
        try:
            address = familiar_address(service.source.chat, anchor, query.text, recent)
            if address:
                lanes = ('address',)
            elif lanes == ('event',) and (clues := plan.scene_clues):
                source_match = locate_episode(service, query, clues, anchor)
                if source_match:
                    matches, exact_scene = (source_match,), True
                else:
                    matches, exact_scene = related_scene_boxes(service, query, clues, anchor)
                query = replace(query, source_match_box_ids=matches, exact_source_match=exact_scene)
        except (OSError, sqlite3.Error, ValueError) as exc:
            log.info('Conversational cue unavailable (%s)', type(exc).__name__)
    focus = plan.focus
    quote = None
    implicit_feeling = not address and plan.natural_feeling and lanes in (('event',), ('present',))
    if implicit_feeling:
        lanes += ('affect',)
    before = instant(anchor.timestamp) if anchor else datetime.combine(reference_date, time.max, ZoneInfo(TIMEZONE))
    today = anchor.active_date if anchor else reference_date.isoformat()
    excluded = set(query.exclude_message_ids)
    if focus and focus.term:
        from .dated_dialogue import spoken_source
        try:
            found = spoken_source(service, query, focus, before, anchor.session_id)
        except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
            log.info("Dated dialogue source unavailable (%s)", type(exc).__name__)
            found = None
        if found:
            box_id, quote = found
            query = replace(query, located_box_id=box_id, located_box_reason='dated_spoken_source')
    if plan.reported:
        from .reported_exchange import locate_reported_box
        try:
            located = locate_reported_box(service, query, plan.reported, plan.date_to, before, anchor.session_id)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Reported exchange unavailable (%s)", type(exc).__name__)
            located = None
        if located:
            lanes = ('event',)
            query = replace(query, located_box_id=located)
    material = []
    period_match = match_day_period(focus.clause if focus else query.text)
    from .frequency_ordinal import ordinal_followup, ordinal_request, read_ordinal
    request = ordinal_request(query.text)
    if request and limit > 0:
        try:
            item = read_ordinal(service, query, request, recent, reference_date, anchor, today, before)
        except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
            log.info("Recorded occurrence day unavailable (%s)", type(exc).__name__)
            item = None
        if item:
            material.append(item)
            lanes = ('occurrence_day',) if len(lanes) == 1 else tuple(dict.fromkeys(
                'occurrence_day' if lane == 'frequency' else lane for lane in (*lanes, 'occurrence_day')))
        elif ordinal_followup(query.text):
            lanes = ('occurrence_day',)
        elif lanes == ('frequency',):
            # A rolling total cannot answer which occasion the speaker means.
            lanes = ('event',)
    fallback = set()
    for lane in lanes:
        try:
            if lane == 'address':
                from .conversational_cues import address_memories
                items = [] if anchor is None else address_memories(service.source.chat, anchor, address, excluded, min(limit, policy.max_hits))
            elif lane == 'closing':
                from .conversational_cues import closing_memories
                items = [] if anchor is None else closing_memories(service.source.chat, anchor, query.text, excluded, min(limit, policy.max_hits))
            elif lane in ('original', 'photo'):
                items = read_original(service, (plan.day_original or query.text) if lane == 'original' else query.text,
                                      anchor, plan, excluded, images_only=lane == 'photo',
                                      inline_images=bool(policy and policy.inline_original_images))
            elif lane in ('day', 'diary'):
                days = ([plan.date_from] if plan.date_from == plan.date_to else
                        [d for d in service.source.chat.list_active_dates() if plan.date_from <= d <= plan.date_to])
                items = []
                for d in days:
                    if not d or d >= today:
                        continue
                    page = read_diary(service.source.chat, d, before) if lane == 'diary' and private_dialogue else []
                    if page:
                        items.extend(page)
                        continue
                    boxes = read_day(service.source.chat, service.memory_paths, d, before=before,
                                     excluded_ids=excluded, question=plan.day_detail or query.text,
                                     scorer=service.semantic_index,
                                     period=period_match[1] if (period_match and plan.date_from == plan.date_to) else ())
                    items.extend(boxes)
                    if lane == 'day' and not boxes and private_dialogue:
                        for entry in read_diary(service.source.chat, d, before):
                            items.append(replace(entry, text='当天完整的盒时间线暂不可读。\n' + entry.text))
            elif lane == 'frequency':
                items = read_frequency(service, query.text, plan.date_from, plan.date_to, today)
            elif lane == 'period':
                items = read_period(
                    service.memory_paths,
                    plan.date_from,
                    plan.date_to,
                    today=today,
                    query_text=query.text,
                    reference_date=reference_date,
                    time_expressions=plan.routing.time_expressions if plan.routing else (),
                    scorer=service.semantic_index,
                )
            elif lane == 'affect':
                from .affect_retrieval import routed_affect
                items = [Material('affect', row['event_id'], row['text'], tuple(row['message_ids']),
                                  (row['event_id'],), row['detail'])
                         for row in routed_affect(service, query.text, before_date=today, date_from=plan.date_from,
                                                  date_to=plan.date_to, excluded_ids=excluded, before=before,
                                                  implicit=implicit_feeling)]
                if not items and private_dialogue and not implicit_feeling and plan.date_from and plan.date_from == plan.date_to:
                    items = read_diary(service.source.chat, plan.date_from, before)
            else:
                continue
            if not items:
                fallback.add(lane)
            material.extend(items)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Memory material %s unavailable (%s)", lane, type(exc).__name__)
            fallback.add(lane)
    event_fallback = fallback.intersection({'diary', 'original', 'period'})
    if 'frequency' in fallback and plan.date_from and plan.date_from == plan.date_to:
        event_fallback.add('frequency')
    search = set(lanes).intersection({'event', 'episode_count', 'outcome', 'dated_event', 'detail', 'cognition'}) or event_fallback
    if plan.day_detail and any(m.layer == 'day' for m in material):
        search = search.difference({'event', 'dated_event', 'detail'})
    ambiguous_support = None
    full_policy = policy or RecallContextPolicy()
    episode_policy = full_policy
    if search:
        past_question = bool(plan.date_to and plan.date_to < today and plan.asks_detail)
        past_single_day = (
            bool(plan.date_from)
            and plan.date_from == plan.date_to
            and plan.date_to < today
            and not re.search(r"今天|今日|今晚|今早|刚才|刚刚|现在|目前|明天|明早|明晚", query.text)
        )
        past_dated_event = past_question or past_single_day
        if plan.date_from and (set(lanes).intersection({'dated_event', 'detail', 'outcome', 'episode_count'})
                or event_fallback or ('event' in lanes and (past_dated_event or query.reply_reference or last_day))):
            comparison, named = dated_comparison(focus.clause if focus else query.text, reference_date,
                                                 time_expressions=plan.routing.time_expressions if plan.routing else None)
            query = replace(query, date_from=plan.date_from, date_to=plan.date_to, date_basis='active_date',
                            comparison_text=comparison, speaker_comparison_text=named)
            if private_dialogue:
                is_night_period = bool(period_match and period_match[0] == 'night')
                by_dialogue = bool(
                    last_day or is_night_period
                    or re.search(r'(?:那|昨|前)(?:晚|夜|天(?:晚上)?)(?:我们|咱们)?聊', query.text)
                )
                query = replace(query, date_basis='active_date' if by_dialogue else 'calendar_date',
                                use_event_dates=not by_dialogue and not re.search(r'说过|提到|说的|聊过', query.text))
                if (query.located_box_id or (focus and focus.term)) and not is_night_period:
                    query = replace(query, date_basis='calendar_date', use_event_dates=False)
                if plan.date_from == plan.date_to and not relax_required_hours:
                    period_hours = (focus.hours if (focus and focus.hours)
                                    else (period_match[1] if period_match else ()))
                    if period_hours:
                        query = replace(query, requested_hours=period_hours)
                        if not query.located_box_id and not APPROXIMATE.search(query.text):
                            query = replace(query, required_report_hours=period_hours)
                    if (lanes == ('dated_event',) and period_hours and not query.located_box_id
                            and not APPROXIMATE.search(query.text) and plan.date_to < today):
                        from .day_boxes import focused_day_box
                        located = focused_day_box(service.source.chat, service.memory_paths, plan.date_from,
                                                  before, excluded, comparison, service.semantic_index,
                                                  period=period_hours, active_date_only=by_dialogue)
                        if located:
                            query = replace(query, located_box_id=located, located_box_reason='dated_box_focus')
                if plan.date_from == plan.date_to and APPROXIMATE.search(query.text):
                    target = date.fromisoformat(plan.date_from)
                    query = replace(query, date_from=(target-timedelta(days=2)).isoformat(),
                                    date_to=(target+timedelta(days=2)).isoformat(), proximity_date=plan.date_from)
        elif private_dialogue and not plan.date_from and not query.proximity_date:
            query = replace(query, proximity_date=reference_date.isoformat())
        if (private_dialogue and lanes in (('event',), ('dated_event',)) and
                (past_question or (not plan.date_from and plan.asks_detail))):
            skip_passage_ids = frozenset()
            from .episode_node_reading import episode_node_recall_enabled, load_episode_node_read_model
            if episode_node_recall_enabled():
                node_model = load_episode_node_read_model(service)
                if node_model.has_nodes and node_model.nodes_by_box:
                    skip_passage_ids = frozenset(node_model.nodes_by_box)
            query = replace(query, compare_box_passages=True, skip_passage_event_ids=skip_passage_ids)
        wants_verbatim = bool(
            (plan.routing and plan.routing.needs_source_detail and _VERBATIM_REQUEST_RE.search(query.text))
            or _VERBATIM_REQUEST_RE.search(query.text)
        )
        detail = (
            force_detail
            if force_detail is not None
            else ('original' in fallback or 'detail' in lanes or wants_verbatim)
        )
        evidence_policy = (
            RecallEvidencePolicy(
                max_hits=2 if wants_verbatim else 1,
                max_anchors_per_hit=2,
                before=2,
                after=2,
                max_message_chars=600 if wants_verbatim else 500,
                max_block_chars=2400,
                paired_speakers=True,
            )
            if ('detail' in lanes or 'original' in fallback or wants_verbatim)
            else None
        )
        execution = run_shadow_recall(service.index, service.source, query, reference_date=reference_date,
            limit=limit, force_source_detail=(detail if (service.semantic_index or wants_verbatim) else force_detail),
            evidence_policy=evidence_policy, query_envelope=envelope, routing=plan.routing,
            single_occasion=plan.single_occasion and (exact_scene or bool(plan.second_event))
                            and lanes == ('event',), second_event=plan.second_event)
        result = execution.result
        if focus and focus.literal and not quote:
            from .recall import _term_matches
            # A dated address or quotation names the wording being recalled.
            # If no verified original survived, show only boxes that retain it.
            result = replace(result, hits=tuple(h for h in result.hits
                             if _term_matches(focus.term, h.document.semantic_text)))
        corr_old = getattr(envelope, "corrected_old_entity", "")
        corr_new = getattr(envelope, "corrected_new_entity", "")
        if corr_old and corr_new and any(corr_new in h.document.search_text for h in result.hits):
            result = replace(
                result,
                hits=tuple(
                    h for h in result.hits
                    if corr_new in h.document.search_text or corr_old not in h.document.search_text
                ),
            )
        raw_original = str(getattr(envelope, "original_text", "") or "").strip()
        if (
            private_dialogue
            and not getattr(envelope, "topic_reset_query", "")
            and not corr_old
            and raw_original
            and raw_original != query.text
            and getattr(envelope, "referent_resolved_query", "")
        ):
            from .recall_admission import has_recall_support
            from .recall_query import raw_followup_modifier_chars

            mod_chars = raw_followup_modifier_chars(raw_original)
            raw_substantive = len(re.sub(r"[\s\W_]+", "", raw_original))
            if mod_chars or (not result.hits and raw_substantive >= 4):
                raw_query = replace(
                    query,
                    text=raw_original,
                    variants=(),
                    context_text="",
                    support_text="",
                    reply_reference=False,
                    comparison_text="",
                    speaker_comparison_text="",
                )
                try:
                    raw_exec = run_shadow_recall(
                        service.index,
                        service.source,
                        raw_query,
                        reference_date=reference_date,
                        limit=min(int(limit), 3),
                        force_source_detail=False,
                        evidence_policy=None,
                        query_envelope=envelope,
                        routing=plan.routing,
                    )
                    raw_hits = [
                        h for h in raw_exec.result.hits
                        if has_recall_support(h)
                        and (mod_chars and mod_chars in h.document.search_text or h.direct_match or (h.semantic_score or 0.0) >= 0.55)
                    ]
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    log.info("Raw followup companion search unavailable (%s)", type(exc).__name__)
                    raw_hits = []
                if raw_hits:
                    mod_novel = bool(mod_chars and mod_chars not in str(getattr(envelope, "inherited_referent", "") or ""))
                    seen_ids = {(h.document.source_layer, h.document.document_id) for h in result.hits}
                    seen_eids = {eid for h in result.hits for eid in h.document.event_ids}
                    novel_raw = [
                        h for h in raw_hits
                        if (h.document.source_layer, h.document.document_id) not in seen_ids
                        and not (h.document.event_ids and seen_eids.intersection(h.document.event_ids))
                    ]
                    if novel_raw:
                        prioritized_raw = [
                            h for h in novel_raw
                            if mod_novel and mod_chars in h.document.search_text
                        ]
                        other_raw = [h for h in novel_raw if h not in prioritized_raw]
                        merged_hits = tuple(prioritized_raw + list(result.hits) + other_raw)[:int(limit)]
                        result = replace(result, hits=merged_hits)
                        execution = replace(execution, result=result)
        if (
            private_dialogue
            and not relax_required_hours
            and service.semantic_index is not None
            and query.date_from
            and lanes in (("event",), ("dated_event",), ("detail",))
            and not last_day
            and (not query.located_box_id or query.located_box_reason == "dated_box_focus")
            and not (focus and focus.literal)
            and not is_strict_time_query(query.text, plan.routing)
        ):
            comparison_clause = query.comparison_text or dated_comparison(
                query.text,
                reference_date,
                time_expressions=plan.routing.time_expressions if plan.routing else None,
            )[0]
            if _substantive_dated_content(comparison_clause):
                from .recall_admission import has_recall_support

                q_from = query.date_from
                q_to = query.date_to or query.date_from
                seen_doc_ids = {h.document.document_id for h in result.hits}
                seen_event_ids = {eid for h in result.hits for eid in h.document.event_ids}
                excluded_dates = list(query.exclude_active_dates)
                try:
                    win_from = date.fromisoformat(q_from)
                    win_to = date.fromisoformat(q_to)
                except ValueError:
                    win_from = win_to = None
                if win_from is not None and win_to is not None and 0 <= (win_to - win_from).days <= 35:
                    existing_dates = set(excluded_dates)
                    for offset in range((win_to - win_from).days + 1):
                        day_str = (win_from + timedelta(days=offset)).isoformat()
                        if day_str not in existing_dates:
                            excluded_dates.append(day_str)
                            existing_dates.add(day_str)
                excluded_docs = tuple(dict.fromkeys((*query.exclude_document_ids, *seen_doc_ids)))
                relaxed_query = replace(
                    query,
                    text=comparison_clause,
                    variants=(),
                    date_from="",
                    date_to="",
                    proximity_date="",
                    requested_hours=(),
                    required_report_hours=(),
                    use_event_dates=False,
                    exclude_document_ids=excluded_docs,
                    exclude_active_dates=tuple(excluded_dates),
                    comparison_text="",
                    speaker_comparison_text="",
                    located_box_id="",
                    located_box_reason="",
                )
                try:
                    relaxed_result = search_reading(
                        service.index,
                        relaxed_query,
                        limit=max(limit, 24),
                        source=service.source,
                    )
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    log.info("Dual-track recall unavailable (%s)", type(exc).__name__)
                    relaxed_result = None
                if relaxed_result and relaxed_result.hits:
                    track_b_hits = []
                    for hit in relaxed_result.hits:
                        doc = hit.document
                        if doc.source_layer != "event" or doc.document_id in seen_doc_ids:
                            continue
                        if seen_event_ids.intersection(doc.event_ids):
                            continue
                        if not _outside_date_window(doc, q_from, q_to):
                            continue
                        if not has_recall_support(hit):
                            continue
                        seen_doc_ids.add(doc.document_id)
                        seen_event_ids.update(doc.event_ids)
                        track_b_hits.append(
                            replace(
                                hit,
                                contextual_reason=hit.contextual_reason or "date_mismatch_candidate",
                            )
                        )
                        if len(track_b_hits) >= 3:
                            break
                    if track_b_hits:
                        merge_cap = min(limit, (policy or RecallContextPolicy()).max_hits)
                        non_event_hits = [h for h in result.hits if h.document.source_layer != "event"]
                        event_hits = [h for h in result.hits if h.document.source_layer == "event"]
                        event_cap = max(len(track_b_hits), merge_cap - len(non_event_hits))
                        kept_track_a = (
                            event_hits[: max(0, event_cap - len(track_b_hits))]
                            if len(event_hits) + len(track_b_hits) > event_cap
                            else event_hits
                        )
                        ranked_events = sorted(
                            [
                                *((0, idx, h) for idx, h in enumerate(kept_track_a)),
                                *((1, idx, h) for idx, h in enumerate(track_b_hits)),
                            ],
                            key=lambda item: (-item[2].score, item[0], item[1]),
                        )
                        merged_events = tuple(item[2] for item in ranked_events)
                        result = replace(result, hits=(*merged_events, *non_event_hits))
                        execution = replace(execution, result=result)
        from .clock_reading import CLOCK_QUESTION, read_clock_answer
        clock_only = not material and len(lanes) == 1 and lanes[0] in ('original', 'event', 'detail', 'dated_event')
        if ((clock_only or (plan.day_original and 'original' in fallback)) and result.semantic_available
                and CLOCK_QUESTION.search(plan.day_original or query.text)):
            try:
                clock_execution = (replace(execution, query=replace(execution.query, text=plan.day_original))
                                   if plan.day_original else execution)
                answer = read_clock_answer(service, clock_execution, before)
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                log.info("Spoken clock unavailable (%s)", type(exc).__name__)
                answer = None
            if answer:
                empty = build_recall_context(replace(result, hits=()), execution.evidence, policy=policy)
                cap = min(int(limit), (policy or RecallContextPolicy()).max_hits)
                return replace(execution, material_lanes=lanes if plan.day_original else ('original',)), _merge(empty, [*material, answer], max_hits=cap)
        if (plan.lanes == ('event',) and plan.ambiguous and not query.date_from and recent
                and not getattr(envelope, "referent_resolved_query", "")
                and not plan.past_clause and not plan.scene_clues and result.semantic_available):
            from behavior_scheduler.bookshelf_search import sanitize_archive_text
            current = [sanitize_archive_text(row.content, limit=650) for row in recent
                       if row.role in ('user', 'assistant') and row.source_kind == 'chat'][-4:]
            if current:
                support = max(service.semantic_index.score_dialogue(query.text, current))
                ambiguous_support = support
                # An ordinary reply already has this recent dialogue. Add older
                # records only when they supply a stronger, independent cue or
                # clearly cross the semantic threshold so rerank can judge them.
                hits = tuple(
                    h for h in result.hits
                    if h.direct_match
                    or h.contextual_reason
                    or (h.semantic_score or 0) >= support + 0.025
                    or (h.semantic_score or 0) >= 0.60
                    or (
                        (h.semantic_score or 0) >= 0.53
                        and h.lexical_score >= 0.10
                        and bool(h.matched_terms)
                    )
                )
                result = replace(result, hits=hits)
                execution = replace(execution, result=result)
        if lanes == ('cognition',):
            # Prefer current understanding, with at most one concrete illustration.
            knowledge = [hit for hit in result.hits if hit.document.source_layer == 'cognition']
            examples = [hit for hit in result.hits if hit.document.source_layer == 'event']
            result = replace(result, hits=tuple(knowledge + examples[:1]))
        full_policy = policy or RecallContextPolicy()
        reserved = min(sum(len(item.text) + 2 for item in material), full_policy.max_total_chars // 2)
        episode_cap = max(600, full_policy.max_total_chars - reserved)
        episode_policy = replace(full_policy, max_total_chars=episode_cap,
                                 max_summary_chars=min(episode_cap, full_policy.max_summary_chars))
        if lanes == ('episode_count',) and plan.asks_detail:
            episode_policy = replace(episode_policy, max_hits=1)
        if (private_dialogue and anchor and lanes == ('event',) and plan.past_clause
                and not query.source_match_box_ids and not query.located_box_id and not plan.second_event
                and result.semantic_available and not execution.evidence.expanded):
            from .conversational_cues import recalled_original
            try:
                original = recalled_original(service, query, anchor, result.hits)
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                log.info("Original dialogue unavailable (%s)", type(exc).__name__)
                original = None
            if original:
                item, shared = original
                material.append(item)
                result = replace(result, hits=tuple(h for h in result.hits if h.direct_match
                                 or h.contextual_reason or any(t in h.document.semantic_text.casefold()
                                                               for t in shared)))
                episode_policy = replace(episode_policy, max_hits=1)
        projection = build_recall_context(result, execution.evidence, policy=episode_policy,
                                          sources_only=lanes == ('original',) and 'original' in fallback)
        projection = replace(projection, hard_char_limit=full_policy.max_total_chars)
        if quote and set(quote.event_ids).intersection(projection.rendered_event_ids):
            material.append(quote)
        if ('outcome' in lanes and service.semantic_index is not None
                and projection.rendered_hit_count < min(limit, full_policy.max_hits)):
            from .outcome_reading import following_box
            try:
                candidate, base = execution, projection
                if (not projection.text and lanes == ('outcome',) and query.date_from
                        and query.date_from == query.date_to):
                    cue, named = dated_comparison(query.text, reference_date, outcome=True)
                    if cue != query.comparison_text:
                        candidate = run_shadow_recall(service.index, service.source,
                            replace(query, comparison_text=cue, speaker_comparison_text=named),
                            reference_date=reference_date, limit=limit, force_source_detail=False,
                            query_envelope=envelope, routing=plan.routing)
                        base = build_recall_context(candidate.result, candidate.evidence, policy=episode_policy)
                # A narrower clue may identify a plan. Only present that fallback
                # when the same exchange supplies an independently supported follow-up.
                extra = (following_box(service, candidate.query, candidate.result.hits[0], base, before)
                         if candidate.result.hits and base.rendered_hit_count < min(limit, full_policy.max_hits) else None)
                if extra is not None and len(base.text) + 2 + len(extra.text) <= full_policy.max_total_chars:
                    execution, projection = candidate, replace(base, hard_char_limit=full_policy.max_total_chars)
                    material.append(extra)
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                log.info("Following box unavailable (%s)", type(exc).__name__)
    else:
        result = RecallResult((), 0, service.semantic_index is not None, 'routed')
        evidence = RecallEvidenceBundle(False, 'selected_materials')
        execution = ShadowRecallExecution(query, plan.routing or route_recall_query(query.text, reference_date=reference_date),
                                          result, evidence, envelope)
        projection = build_recall_context(result, evidence, policy=policy)
    if (anchor and service.semantic_index and not query.located_box_id and lanes in (('original',), ('event',))
            and plan.date_from and plan.date_from == plan.date_to and plan.date_to < today
            and plan.date_from not in query.exclude_active_dates
            and projection.rendered_hit_count + len(material) < min(limit, (policy or RecallContextPolicy()).max_hits)):
        from .dated_evidence import dated_evidence
        try:
            item = dated_evidence(service, query, plan.date_from, lanes[0], projection, material,
                                  before, anchor.session_id, parts=plan.dated_parts)
            if item:
                material.append(item)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Dated source evidence unavailable (%s)", type(exc).__name__)
    # An answer about an episode can live in a box body even when the router
    # chose a directory, a diary, or a source reader that returned nothing.
    if (private_dialogue and anchor and service.semantic_index and not focus and not query.located_box_id
            and plan.date_from and plan.date_from == plan.date_to and plan.date_to < today
            and not last_day and not APPROXIMATE.search(query.text) and not projection.rendered_hit_count
            and len(lanes) == 1 and plan.date_to not in query.exclude_active_dates
            and plan.asks_detail
            and (lanes[0] in ('event', 'dated_event', 'day', 'detail', 'episode_count')
                 or (lanes[0] in ('original', 'photo') and not material)
                 or (lanes[0] == 'diary' and CLOCK.search(query.text) and '日记' not in query.text))):
        from .dated_box_detail import read_dated_details
        try:
            details = read_dated_details(service, query, plan.date_from, before, reference_date,
                                         min(limit, (policy or RecallContextPolicy()).max_hits),
                                         lane=lanes[0], session_id=anchor.session_id,
                                         required_parts=plan.scene_and_detail,
                                         allow_scene_originals=query.private_dialogue and not material
                                         and not projection.text and lanes[0] in ('detail', 'dated_event', 'event'))
            if details:
                material = details
                lanes = tuple(dict.fromkeys(item.layer for item in details))
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Dated box details unavailable (%s)", type(exc).__name__)
    if (
        plan.date_from
        and plan.date_from == plan.date_to
        and plan.date_to < today
        and plan.date_from not in query.exclude_active_dates
        and plan.asks_detail
        and not APPROXIMATE.search(query.text)
        and not (plan.routing and plan.routing.time_precision == "fuzzy")
        and not (focus and focus.present)
        and not query.located_box_id
        and not set(lanes).issubset({"closing", "address", "diary", "photo"})
        and (
            lanes != ("present",)
            or (plan.routing and plan.routing.time_precision == "explicit")
        )
    ):
        from .dated_day_fallback import read_dated_day_fallback
        from .material_routing import matches_active_period

        period_hours = tuple(getattr(query, "requested_hours", ()) or (period_match[1] if period_match else ()))
        is_night_period = bool(period_match and period_match[0] == "night")
        by_dialogue = bool(
            last_day
            or is_night_period
            or re.search(r"(?:那|昨|前)(?:晚|夜|天(?:晚上)?)(?:我们|咱们)?聊", query.text)
        )
        zone = ZoneInfo(TIMEZONE)

        def _hit_covers_query(hit) -> bool:
            if hit.contextual_reason == "date_mismatch_candidate":
                return False
            doc = hit.document
            doc_from = doc.active_date_from if by_dialogue else doc.date_from
            doc_to = doc.active_date_to if by_dialogue else doc.date_to
            if (doc_from and doc_from > plan.date_from) or (doc_to and doc_to < plan.date_from):
                return False
            strong = hit.direct_match or hit.lexical_score >= 0.25 or (hit.semantic_score or 0.0) >= 0.55
            if not strong:
                return False
            if not period_hours:
                return True
            ts_list = [
                ts
                for node in hit.document.event_nodes
                for ts in (node.occurred_at, node.reported_at)
                if ts
            ]
            if not ts_list and hit.document.source_message_ids:
                ts_list = [r.timestamp for r in service.source.read_message_ids(hit.document.source_message_ids) if r.timestamp]
            if by_dialogue:
                return any(matches_active_period(ts, plan.date_from, period_hours) for ts in ts_list)
            for ts in ts_list:
                try:
                    local = instant(ts).astimezone(zone)
                except (TypeError, ValueError):
                    continue
                if local.date().isoformat() == plan.date_from and local.hour in period_hours:
                    return True
            return False

        already_covered = any(m.layer in ("original", "event", "day") for m in material) or (
            projection.rendered_hit_count > 0
            and any(
                _hit_covers_query(h)
                for h in execution.result.hits
                if (h.document.source_layer, h.document.document_id) in projection.rendered_documents
            )
        )
        existing_eids = (*projection.rendered_event_ids, *(eid for m in material for eid in m.event_ids))
        existing_mids = (*projection.rendered_source_message_ids, *(mid for m in material for mid in m.message_ids))
        day_items: list[Material] = []
        if not already_covered:
            fallback_budget = min(3, max(1, min(limit, full_policy.max_hits) - projection.rendered_hit_count - len(material)))
            try:
                day_items = read_dated_day_fallback(
                    service,
                    query,
                    day=plan.date_from,
                    before=before,
                    reference_date=reference_date,
                    anchor=anchor,
                    period_hours=period_hours,
                    by_dialogue=by_dialogue,
                    existing_event_ids=existing_eids,
                    existing_message_ids=existing_mids,
                    limit=fallback_budget,
                )
                if day_items:
                    material.extend(day_items)
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                log.info("Dated day fallback unavailable (%s)", type(exc).__name__)
        if (
            not material
            and not day_items
            and projection.rendered_hit_count == 1
            and projection.rendered_event_documents
        ):
            from .continuation_content import content_terms

            q_c_terms = [
                t
                for t in content_terms(query.comparison_text or query.text)
                if len(t) >= 2 and t not in {
                    "什么", "哪些", "时候", "哪里", "怎么", "后来", "最后",
                    "还有", "以及", "另外", "顺便",
                    "早上", "上午", "中午", "下午", "晚上", "夜里", "昨晚", "白天",
                }
            ]
            rendered_text = "\n".join(d.search_text for d in projection.rendered_event_documents).casefold()
            uncovered_day_terms = tuple(t for t in q_c_terms if t.casefold() not in rendered_text)
            if uncovered_day_terms:
                try:
                    extra_day_items = read_dated_day_fallback(
                        service,
                        query,
                        day=plan.date_from,
                        before=before,
                        reference_date=reference_date,
                        anchor=anchor,
                        period_hours=(),
                        by_dialogue=by_dialogue,
                        existing_event_ids=existing_eids,
                        existing_message_ids=existing_mids,
                        limit=1,
                    )
                    matched_items = [
                        item for item in extra_day_items
                        if any(t.casefold() in item.text.casefold() for t in uncovered_day_terms)
                    ]
                    if matched_items:
                        material.extend(matched_items)
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    log.info("Uncovered day fallback unavailable (%s)", type(exc).__name__)
    if _VERBATIM_REQUEST_RE.search(query.text):
        try:
            existing_mids = (
                *projection.rendered_anchor_message_ids,
                *(mid for m in material if m.layer == "original" for mid in m.message_ids),
            )
            frag_items = quote_fragment_materials(
                service,
                query.text,
                anchor,
                excluded,
                min(limit, full_policy.max_hits),
                before=before,
                date_from=plan.date_from if not (plan.routing and plan.routing.time_precision == "fuzzy") else "",
                date_to=plan.date_to if not (plan.routing and plan.routing.time_precision == "fuzzy") else "",
                existing_mids=existing_mids,
                recent=recent,
            )
            if frag_items:
                material.extend(frag_items)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Quote fragment recall unavailable (%s)", type(exc).__name__)
    from .habit_evolution import is_habit_evolution_query, read_habit_evolution_materials
    if (
        is_habit_evolution_query(query.text)
        and projection.rendered_hit_count + len(material) < min(limit, full_policy.max_hits)
    ):
        try:
            habit_budget = min(3, max(1, min(limit, full_policy.max_hits) - projection.rendered_hit_count - len(material)))
            existing_eids = (*projection.rendered_event_ids, *(eid for m in material for eid in m.event_ids))
            existing_text = "\n".join(part for part in (projection.text, *(m.text for m in material)) if part)
            habit_items = read_habit_evolution_materials(
                service,
                query,
                before=before,
                anchor=anchor,
                existing_event_ids=existing_eids,
                existing_doc_ids=projection.rendered_documents,
                existing_text=existing_text,
                limit=habit_budget,
            )
            if habit_items:
                material.extend(habit_items)
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Habit evolution recall unavailable (%s)", type(exc).__name__)
    # Open Loop already contributes the current concerns in the chat recipe.
    if service.semantic_index is not None:
        from .episode_node_reading import apply_episode_node_overlay
        try:
            projection, material, lanes = apply_episode_node_overlay(
                service,
                query,
                execution,
                projection,
                anchor=anchor,
                reference_date=reference_date,
                full_policy=full_policy,
                episode_policy=episode_policy,
                lanes=lanes,
                materials=material,
                before=before,
                today=today,
                excluded=excluded,
                event_fallback=event_fallback,
                ambiguous_support=ambiguous_support,
                limit=limit,
                automatic=True,
            )
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            log.info("Episode node recall unavailable (%s)", type(exc).__name__)
    return replace(execution, material_lanes=lanes), _merge(projection, material, max_hits=min(int(limit), full_policy.max_hits))


def quote_fragment_materials(
    service,
    query_text: str,
    anchor,
    excluded,
    limit: int,
    *,
    before=None,
    date_from: str = "",
    date_to: str = "",
    existing_mids=(),
    recent=(),
):
    """Locate verified unedited original chat turns for verbatim fragment requests."""
    from .conversational_cues import quote_fragment_memories

    chat = getattr(getattr(service, "source", None), "chat", None)
    if chat is None or not _VERBATIM_REQUEST_RE.search(str(query_text or "")):
        return []
    skip = set(excluded) | set(existing_mids)
    items = quote_fragment_memories(
        chat,
        anchor,
        query_text,
        skip,
        min(limit, 3),
        before=before,
        date_from=date_from,
        date_to=date_to,
        service=service,
        recent=recent,
    )
    if not items:
        return []
    by_mid = getattr(getattr(service, "index", None), "_event_docs_by_mid", None)
    if by_mid:
        enriched = []
        for item in items:
            eids = tuple(
                dict.fromkeys(
                    eid
                    for mid in item.message_ids
                    for doc in by_mid.get(mid, ())
                    for eid in doc.event_ids
                )
            )
            enriched.append(replace(item, event_ids=eids) if eids else item)
        return enriched
    return items
