"""Source-grounded prose boxes; counts, identity, clocks and Affect are backend data."""
from dataclasses import asdict, replace
import json

from . import behavior_evidence
from .encoding import (ParsedEncoding, EncodingContractError, _EVENT_TYPES,
                       _canonical_person_id, _is_human_action_source, _is_k_action_source)
from .formal_box_sanitize import decode_json_object, optional_list
from .models import EventDraft
from .formal_box_policy import VERSION


def local_time(timestamp):
    from time_utils import parse_ts, TIMEZONE
    from zoneinfo import ZoneInfo
    return parse_ts(timestamp).astimezone(ZoneInfo(TIMEZONE)).isoformat()


def background_allowed(row):
    """Keep machine background in the manifest; real dialogue/actions form boxes."""
    return row.technical_status or (row.role == 'event' and not row.resource_subject
        and not _is_human_action_source(row) and not _is_k_action_source(row))

GUIDANCE = '''你是 MIRROW 的记忆编码节点：将这段对话按“具体发生的事”整理为可独立回溯的记忆盒。

一、分盒与摘要
- 每个盒围绕一件具体事情或明确主题（同一次事情的回应、补充、情绪变化与结果归同一盒；各自独立的两次发生分开；中间穿插的听歌、查岗等另成盒；一条消息可由多盒分别引用）。
- 摘要写成连贯回忆：起因、关键转折、结果与可辨识的具体细节（人/物/身体部位），重复往返合并归纳。严格保留计划（“去/准备/打算/明天买”）、否定与模糊原意，不把打算写成已发生；AI 的感受只记原话明言的；相对时间按发生日转为自然表述（如“早上八点”），不复制机器时间戳。

二、字段与主体归属
- topic 写具体主题；category 取给定枚举；keywords 取完整名词/动作/情境短语。
- primary_subject_id（human/k，资源回执用自身身份）与 participant_ids 按实际行动者判定，区分说话人与行动者、第一人称与对方称呼。

三、行为统计（behavior_evidence）
- 仅记录改变现实、可重复的具体动作（吃、喝、睡、出门、买、玩、听歌、画图、写小红书、用玩具、查岗、发纸条、翻找、催睡、催吃饭、催洗澡、提醒、答应、道歉等）；寒暄、提问、感受、观点留在摘要。
- 命名统一用普通可复用动词短语（不带“又/再次/听完”或歌名/菜名/次数），正在持续尝试照常记；说即行动（催睡/提醒/答应/道歉）出言即发生（仅明确催睡觉算催睡）。
- 固定配对：occurred+result、planned+intent、recollection+statement；unknown 用于说不清。同一场合内反复催促/提醒只记首次，确已完成后再次发生另记；同次行为多次回应只记一条，无行为返 []。
- subject_id 为实际执行者；evidence_ref 选直接证明该动作的段落编号；actor_refs 标明可用来源，资源回执按自身主体。

四、来源覆盖与输出合同
- 所有当前来源须归入 boxes 或 non_event_source_refs（无独立内容的流程提示/空接话入后者，原话仍保留）；AI 的主动通信与回执按原意记录；preceding_context 仅助理解指代，不作为本盒来源。
- 只输出合法 JSON，不附解释。'''


def schema():
    text = {'type': 'string', 'minLength': 1}
    refs = {'type': 'array', 'minItems': 1, 'items': text, 'uniqueItems': True}
    behavior = {'subject_id': {'type': 'string', 'enum': ['human', 'k']}, 'behavior': text,
                'event_type': {'type': 'string', 'enum': sorted(_EVENT_TYPES)},
                'temporal_status': {'type': 'string', 'enum': list(behavior_evidence.STATUSES)},
                'state_basis': {'type': 'string', 'enum': list(behavior_evidence.BASES)},
                'evidence_ref': text}
    fields = {'topic': text, 'category': {'type': 'string', 'enum': sorted(_EVENT_TYPES)},
              'summary': text, 'source_refs': refs,
              'keywords': {'type': 'array', 'items': text, 'uniqueItems': True},
              'primary_subject_id': text, 'participant_ids': refs,
              'behavior_evidence': {'type': 'array', 'maxItems': 32, 'items': {
                  'type': 'object', 'properties': behavior, 'required': list(behavior), 'additionalProperties': False}}}
    root = {'boxes': {'type': 'array', 'items': {'type': 'object', 'properties': fields,
                    'required': list(fields), 'additionalProperties': False}},
            'non_event_source_refs': {'type': 'array', 'items': text, 'uniqueItems': True}}
    return {'type': 'object', 'properties': root, 'required': list(root), 'additionalProperties': False}


def paragraphs(ref, content):
    return [{'ref': f'{ref}:p{i}', 'text': text}
            for i, text in enumerate(content.splitlines(keepends=True) or [''], 1)]


def messages(rows, *, preceding_context=None, whole_day=False):
    from .source_bound_contract import actor_refs
    sources = [{'ref': f's{i}', 'recorded_at': local_time(row.timestamp), 'speaker': row.role,
                'source_kind': row.source_kind, 'event_type': row.event_type,
                'receipt_subject': row.resource_subject, 'technical_status': row.technical_status,
                'paragraphs': paragraphs(f's{i}', row.content)}
               for i, row in enumerate(rows, 1)]
    payload = {'conversation_participants': {'user': '人类伙伴', 'assistant': 'K'},
               'sources': sources, 'actor_refs': actor_refs(rows),
               'preceding_context': preceding_context or {}, 'output_schema': schema()}
    instruction = GUIDANCE
    if whole_day:
        instruction += '\n本次整理整日记录：同一次事情被其他话题隔开的补充和结果归入同一个盒；每盒只写它负责的那件事，不同事情可以引用同一条消息，但同一经过不在多个盒里重复叙述。'
    return [{'role': 'system', 'content': instruction},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}]


def _text(value, *, detail='必需文本字段不能为空'):
    if not isinstance(value, str) or not value.strip():
        raise EncodingContractError('formal_box_text_required', repair_details=(detail,))
    return value.strip()


def _refs(value, by_ref, *, empty=False, detail=None):
    if (not isinstance(value, list) or (not value and not empty)
            or any(not isinstance(ref, str) or ref not in by_ref for ref in value)
            or len(set(value)) != len(value)):
        raise EncodingContractError(
            'formal_box_source_refs',
            repair_details=(detail or 'source_refs 引用无效、为空或存在重复',),
        )
    return value


def deduplicate_boxes(events):
    """Collapse exact repeated output, preserving distinct affairs sharing sources."""
    result, seen = [], set()
    for event in events:
        content = asdict(replace(event, ordinal=0, event_id=''))
        # Cached JSON lists and freshly parsed tuples represent the same content.
        key = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        if key not in seen:
            seen.add(key)
            result.append(event)
    return tuple(result)


def parse(raw, plan, rows, *, source_parts=False, owned_part_refs=None):
    notes = []
    value = decode_json_object(
        raw,
        root_error='formal_box_root',
        required=('boxes',),
        optional=('non_event_source_refs',),
        notes=notes,
    )
    if not isinstance(value['boxes'], list):
        raise EncodingContractError(
            'formal_box_root',
            repair_details=(f'root.boxes 必须是数组，实际类型：{type(value["boxes"]).__name__}',),
        )
    non_event_refs = optional_list(
        value,
        'non_event_source_refs',
        error_code='formal_box_root',
        path='root',
        notes=notes,
    )
    by_ref = {f's{i}': row for i, row in enumerate(rows, 1)}
    from .formal_box_parts import parts, locations, owns_record, VERSION as PARTS_VERSION
    locate = parts if source_parts else paragraphs
    evidence_by_ref = {part['ref']: (ref, part['text']) for ref, row in by_ref.items()
                       for part in locate(ref, row.content)}
    spans = {ref: location for source_ref, row in by_ref.items()
             for ref, location in locations(source_ref, row.content).items()} if source_parts else {}
    expected = tuple(row.as_batch_source_ref() for row in rows)
    if expected != plan.batch_sources:
        raise EncodingContractError('formal_box_source_manifest')
    ignored = set(_refs(non_event_refs, by_ref, empty=True, detail='non_event_source_refs 存在无效或重复来源编号'))
    events, behavior_errors, repair_details = [], [], []
    if source_parts and (owned_part_refs is None or len(owned_part_refs) != len(value['boxes'])):
        raise EncodingContractError('formal_box_owned_parts_required')
    for box_index, item in enumerate(value['boxes']):
        if not isinstance(item, dict):
            raise EncodingContractError(
                'formal_box_fields',
                repair_details=(f'boxes[{box_index}] 必须是 JSON 对象，实际类型：{type(item).__name__}',),
            )
        missing_core = [k for k in ('topic', 'summary', 'source_refs', 'primary_subject_id') if k not in item]
        if missing_core:
            raise EncodingContractError(
                'formal_box_fields',
                repair_details=(f'boxes[{box_index}] 缺少必需字段：{", ".join(missing_core)}',),
            )
        refs = _refs(
            item['source_refs'],
            by_ref,
            detail=f'boxes[{box_index}].source_refs 存在无效、空或重复来源编号',
        )
        raw_evidence = item.get('behavior_evidence', [])
        evidence_fields = {'subject_id', 'behavior', 'event_type', 'temporal_status',
                           'state_basis', 'evidence_ref'}
        selected_evidence, valid_evidence, dropped_unbound = [], [], []
        if isinstance(raw_evidence, list):
            for entry in raw_evidence:
                if (not isinstance(entry, dict) or not evidence_fields <= set(entry)
                        or any(not isinstance(entry[k], str) for k in evidence_fields)):
                    dropped_unbound.append({'behavior': str(entry.get('behavior', '')) if isinstance(entry, dict) else '',
                                            'evidence_ref': str(entry.get('evidence_ref', '')) if isinstance(entry, dict) else '',
                                            'reason': 'behavior_evidence_fields'})
                    continue
                evidence_ref = entry['evidence_ref']
                if evidence_ref not in evidence_by_ref:
                    dropped_unbound.append({'behavior': entry['behavior'],
                                            'evidence_ref': evidence_ref,
                                            'reason': 'behavior_evidence_ref'})
                    continue
                parent, quote = evidence_by_ref[evidence_ref]
                # Selecting a behavior paragraph also selects that message as a box source.
                if parent not in refs:
                    refs = [*refs, parent]
                valid_evidence.append(entry)
                selected_evidence.append({k: entry[k] for k in evidence_fields if k != 'evidence_ref'} |
                                         {'source_ref': parent, 'quote': quote})
        selected = [row for ref, row in by_ref.items() if ref in refs]
        subject = _canonical_person_id(
            _text(item['primary_subject_id'], detail=f'boxes[{box_index}].primary_subject_id 必须是非空字符串')
        )
        raw_participants = item.get('participant_ids')
        if isinstance(raw_participants, list):
            participants = tuple(dict.fromkeys(
                _canonical_person_id(p.strip()) for p in raw_participants if isinstance(p, str) and p.strip()
            ))
        else:
            participants = ()
        if subject not in participants:
            # The explicit focal subject is necessarily a participant. This
            # repairs a redundant list field; actor/source checks still apply.
            participants = (subject, *participants)
        if all(row.technical_status for row in selected):
            ignored.update(refs)
            continue
        if subject.startswith('workshop_job:') and not any(row.resource_subject == subject for row in selected):
            raise EncodingContractError(
                'formal_box_receipt_subject',
                repair_details=(f'boxes[{box_index}].primary_subject_id 指向的工坊主体未出现在所选来源中',),
            )
        eligible = {'human': _is_human_action_source, 'k': _is_k_action_source}.get(subject)
        actor_missing = bool(eligible) and not any(eligible(row) for row in selected)
        category = item.get('category', 'other')
        if not isinstance(category, str) or category not in _EVENT_TYPES:
            category = 'other'
        summary = _text(item['summary'], detail=f'boxes[{box_index}].summary 必须是非空字符串')
        topic = _text(item['topic'], detail=f'boxes[{box_index}].topic 必须是非空字符串')
        raw_keywords = item.get('keywords', [])
        keywords = (list(dict.fromkeys(word.strip() for word in raw_keywords if isinstance(word, str) and word.strip()))
                    if isinstance(raw_keywords, list) else [])
        owned = owned_part_refs[box_index] if source_parts else []
        raw_keyword_texts = [evidence_by_ref[ref][1] for ref in owned] if source_parts else [row.content for row in selected]
        text = '\n'.join([summary, *raw_keyword_texts]).casefold()
        # Engineering hints do not invalidate an otherwise usable summary.
        # Keep only literal, source-backed terms; the raw return remains saved.
        keywords = [word for word in keywords if word.casefold() in text]
        evidence, unbound = [], list(dropped_unbound)
        for supplied, selected_entry in zip(valid_evidence, selected_evidence):
            try:
                records = behavior_evidence.parse([selected_entry], by_ref, refs, participants, _EVENT_TYPES, formal=True)
                records = [dict(record, source_paragraph=int(supplied['evidence_ref'].rsplit(':p', 1)[1]))
                           for record in records]
                if source_parts:
                    records = [dict(record, source_parts_version=PARTS_VERSION,
                                    **spans[supplied['evidence_ref']]) for record in records]
                evidence.extend(record for record in records if record not in evidence)
            except ValueError as exc:
                # Any malformed or unbound behavior sub-item is dropped and recorded
                # instead of invalidating the entire day's formal boxes.
                unbound.append({'behavior': supplied['behavior'],
                                'evidence_ref': supplied['evidence_ref'],
                                'reason': str(exc)})
        # Size is recorded, never enforced: retrieval is where an oversized
        # box actually hurts, so the decision waits for real hit data.
        size = {'messages': len(selected)}
        if source_parts:
            size['parts'] = len(owned)
        attributes = {'formal_box_version': VERSION, 'topic': topic, 'keywords': keywords,
                      'formal_box_size': size,
                      'recorded_start_at': selected[0].timestamp, 'recorded_end_at': selected[-1].timestamp,
                      'source_scope_ids': sorted({s for row in selected for s in row.source_scope_ids}),
                      'behavior_evidence_version': behavior_evidence.FORMAL_VERSION, 'behavior_evidence': evidence}
        if unbound:
            attributes['formal_evidence_unbound'] = unbound
        if actor_missing:
            # The box summary still stands; per-item evidence keeps its own
            # actor check. Recording it beats failing the whole day.
            attributes['formal_actor_source_missing'] = True
        if source_parts:
            attributes.update(source_parts_version=PARTS_VERSION,
                owned_source_parts=[{'source_message_id': by_ref[evidence_by_ref[ref][0]].message_id,
                    'source_part': int(ref.rsplit(':p', 1)[1]), **spans[ref]} for ref in owned])
        music = [{**record, 'source_message_id': row.message_id, 'source_date': row.calendar_date,
                  'discussion_key': row.active_date} for row in selected for record in row.recorded_music
                 if not source_parts or owns_record(row.content,
                    [part for part in attributes['owned_source_parts'] if part['source_message_id'] == row.message_id], record)]
        if music and subject == 'k' and category == 'media':
            attributes['recorded_music'] = music
        latest = selected[-1]
        events.append(EventDraft(ordinal=len(events), subject_id=subject, event_type=category,
            summary=summary, reported_at=latest.timestamp, active_date=plan.batch.active_date,
            calendar_date=latest.calendar_date, sources=tuple(row.as_source_ref() for row in selected),
            participant_ids=participants, attributes=attributes, occurred_at='',
            epistemic_status='direct_observation' if subject == 'k' and all(_is_k_action_source(row) for row in selected)
                             else 'explicit_report'))
    # Shared source messages are allowed across boxes, but not silently lost.
    owned = {ref.message_id for event in events for ref in event.sources}
    ignored = {ref for ref in ignored if by_ref[ref].message_id not in owned}
    if owned | {by_ref[ref].message_id for ref in ignored} != {row.message_id for row in rows}:
        missing = [ref for ref, row in by_ref.items() if row.message_id not in owned and ref not in ignored]
        behavior_errors.append('formal_box_source_coverage:' + ','.join(missing))
        sample = ', '.join(missing[:10]) + ('...' if len(missing) > 10 else '')
        repair_details.append(f'以下来源既未归入 boxes 也未写入 non_event_source_refs：{sample}')
    if behavior_errors:
        raise EncodingContractError(';'.join(behavior_errors), repair_details=repair_details)
    ordered = sorted(deduplicate_boxes(events), key=lambda event: min(next(i for i, row in enumerate(rows)
                                                     if row.message_id == ref.message_id) for ref in event.sources))
    return ParsedEncoding(events=tuple(replace(event, ordinal=i) for i, event in enumerate(ordered)),
                          non_event_source_refs=tuple(ref for ref in by_ref if ref in ignored))
