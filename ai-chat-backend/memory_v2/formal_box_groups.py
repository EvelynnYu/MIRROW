"""First day-end step: assign complete raw records to concrete affairs."""
import json

from .encoding import EncodingContractError
from .formal_box_contract import local_time
from .formal_box_parts import canonical_part, parts
from .formal_box_allocations import collect as collect_allocations
from .formal_box_sanitize import decode_json_object, extract_object, optional_list
from . import formal_box_corrections as correction_api
from . import formal_box_occasions as occasions_api


GUIDANCE = '''把今天的原话按一件件实事分盒，标出每段原话属于哪件事。摘要和次数留到后续步骤。

一、事件边界与标题
- 每条原话已按 15 分钟静默间隔预标粗时段 segment_id（不限数量，随当天聊多少自然增减）；同一 segment_id 内的连续一问一答默认归为同一盒，不要把连续往返对话逐条拆成单句盒；仅在同一 segment_id 内确实切换了独立话题时拆盒，或跨过 15 分钟暂停但明显续聊同一件事时跨 segment_id 合并。
- 一个盒对应一件具体发生的事（一次对话、见面、外出、游戏、日常交流等），具有自然起止；同一段对话的往返来回归属同一盒，中途暂停后继续推进同一件事仍归原盒；话题实质切换或两次各自独立发生的事分别成盒。
- 标题点明具体事件本身（如“修理旧收音机”“陪人类伙伴挑生日裙子”），而非笼统时段或陪伴状态（如“早晨照看人类伙伴”）。一条消息涉及多件事时，各盒分别引用对应段落。

二、活动与阶段（activities）
- 仅当同一具体目标/对象经历多步实质推进（换做法、目标变化、中断续接、得出结果，如修东西、调试程序、打完一局游戏、一次连续长谈）时建立活动（2–12 个阶段，通常 2–6 个；阶段标题写本步推进结果）。
- 反复发生的同类独立动作（多次例行查看、多次闲聊、多次听歌、按时段陪伴守候）各自独立成盒，不归为活动。普通单事的 parent_id 留空字符串。

三、盒内更正（corrections，可选）
- 仅当同一盒内后文明确改写了前文的说法、数字或要求，且 earlier_part 与 later_part 均归属本盒时填写；跨盒澄清留待摘要体现，补充/强调不算更正，无更正或拿不准时填 []。每个盒都须有实际归属原话。

四、原话片段与真实记录
- 每条消息已切分为 p1、p2……；整条归属写 ["*"]，局部归属列具体编号（如 ["s1:p1"]）；支持多件事的段落可共用。无独立记忆价值的纯过渡语、technical_status=true，或纯程序执行日志（如裸记忆抓取计数/中断回执、工具参数报错提示、模型切换、无实质推进的工坊 blocked/空动作单、纯休息计时结束、无正文的设备状态确认），可留 allocations=[]（原话仍完整保留）。
- speaker=event、设备状态观察、听歌感悟、平台交流、有实际推进的工坊创作与自省均属 K 的真实经历，按发生情况正常成盒；同日针对同一目标的多次重复机械检查或卡点重试合并入同一盒，不再拆成多个内容雷同的重复盒。

五、同次场合（occasions）与输出合同
- occasion_id 为可选字段：仅当同一次睡前连续聊天、同一顿饭或同一次洗澡被拆入 ≥2 个盒时，在这些盒上写同一 occasion_id（如 "这次睡前讨论"）；独立单盒无需填写（或留空字符串）。
- activities 每项 {"parent_id": "...", "topic": "..."}，须被 ≥2 个盒引用且不与 affair_id 重名；affairs 每项含 affair_id、topic（可选 parent_id、occasion_id、corrections）；assignments 按原消息顺序为需要成盒的消息分配 {"affair_id": "...", "part_refs": [...]}，纯寒暄/过渡消息可省略或留 allocations=[]。
- 根对象含 affairs、assignments（及可选 activities、occasions）。只输出合法 JSON，不附解释。'''


def schema():
    text = {'type': 'string', 'minLength': 1}
    refs = {'type': 'array', 'items': text, 'uniqueItems': True}
    allocation = {'affair_id': text, 'part_refs': {**refs, 'minItems': 1}}
    fields = {'source_ref': text,
              'allocations': {'type': 'array', 'items': {'type': 'object',
                  'properties': allocation, 'required': list(allocation), 'additionalProperties': False}}}
    activity = {'parent_id': text, 'topic': text}
    occasion = {'occasion_id': text, 'topic': text}
    correction = {'later_part': text, 'earlier_part': text}
    affair = {'affair_id': text, 'topic': text, 'parent_id': {'type': 'string'},
              'occasion_id': {'type': 'string'},
              'corrections': {'type': 'array', 'maxItems': 8, 'items': {
                  'type': 'object', 'properties': correction,
                  'required': list(correction), 'additionalProperties': False}}}
    return {'type': 'object', 'properties': {
        'activities': {'type': 'array', 'items': {'type': 'object',
            'properties': activity, 'required': list(activity), 'additionalProperties': False}},
        'affairs': {'type': 'array', 'items': {'type':'object',
            'properties': affair,
            'required': ['affair_id', 'topic'], 'additionalProperties': False}},
        'occasions': {'type': 'array', 'items': {'type': 'object',
            'properties': occasion, 'required': list(occasion), 'additionalProperties': False}},
        'assignments': {'type': 'array', 'items': {'type': 'object', 'properties': fields,
                  'required': list(fields), 'additionalProperties': False}},
        }, 'required': ['affairs', 'assignments'], 'additionalProperties': False}


def _is_ordinary_chat(row) -> bool:
    return (
        getattr(row, 'source_kind', 'chat') == 'chat'
        and getattr(row, 'role', '') in ('user', 'assistant')
        and not getattr(row, 'event_type', '')
        and not getattr(row, 'technical_status', False)
    )


def _safe_instant(ts: str):
    from .source_time import instant
    try:
        return instant(ts)
    except Exception:
        return None


def _assign_segments(rows, *, gap_minutes: int = 15) -> list[str]:
    """Pre-group continuous ordinary chat turns by quiet gaps without capping segment count."""
    segments: list[str] = []
    next_idx = 0
    last_chat_ts = None
    last_chat_session = None
    last_chat_seg = ''
    for row in rows:
        session = getattr(row, 'session_id', '')
        if _is_ordinary_chat(row):
            ts = _safe_instant(getattr(row, 'timestamp', ''))
            if (
                last_chat_seg
                and ts is not None
                and last_chat_ts is not None
                and session == last_chat_session
                and 0 <= (ts - last_chat_ts).total_seconds() <= gap_minutes * 60
            ):
                seg = last_chat_seg
            else:
                next_idx += 1
                seg = f'seg{next_idx}'
            last_chat_ts = ts
            last_chat_session = session
            last_chat_seg = seg
        else:
            next_idx += 1
            seg = f'seg{next_idx}'
        segments.append(seg)
    return segments


def _check_chat_fragmentation(normalized_boxes, rows) -> tuple[int, int]:
    """Count adjacent <=5-min alternating Q&A chat pairs split into 1-source boxes."""
    owning: dict[str, list[dict]] = {}
    for box in normalized_boxes:
        for ref in box['source_refs']:
            owning.setdefault(ref, []).append(box)
    adj_pairs = 0
    both_1src_split = 0
    last_chat = None
    for idx, row in enumerate(rows, 1):
        if not _is_ordinary_chat(row):
            continue
        ref = f's{idx}'
        ts = _safe_instant(getattr(row, 'timestamp', ''))
        cur = (ref, row, ts, getattr(row, 'session_id', ''))
        if last_chat is not None:
            prev_ref, prev_row, prev_ts, prev_session = last_chat
            if (
                cur[3] == prev_session
                and row.role != prev_row.role
                and ts is not None
                and prev_ts is not None
                and 0 <= (ts - prev_ts).total_seconds() <= 300
            ):
                prev_boxes = owning.get(prev_ref)
                cur_boxes = owning.get(ref)
                if prev_boxes and cur_boxes:
                    if not (
                        any(b.get('parent_id') for b in prev_boxes)
                        or any(b.get('parent_id') for b in cur_boxes)
                    ):
                        adj_pairs += 1
                        prev_ids = {id(b) for b in prev_boxes}
                        if (
                            not prev_ids.intersection(id(b) for b in cur_boxes)
                            and all(len(b['source_refs']) == 1 for b in prev_boxes)
                            and all(len(b['source_refs']) == 1 for b in cur_boxes)
                        ):
                            both_1src_split += 1
        last_chat = cur
    return adj_pairs, both_1src_split


def messages(rows):
    # Stable addresses are shared by both steps; raw text is never rewritten.
    segments = _assign_segments(rows)
    sources = [{'ref': f's{i}', 'recorded_at': local_time(row.timestamp),
                'segment_id': seg_id,
                'speaker': row.role, 'source_kind': row.source_kind,
                'event_type': row.event_type, 'receipt_subject': row.resource_subject,
                'technical_status': row.technical_status,
                'paragraphs': {p['ref']: p['text'] for p in parts(f's{i}', row.content)}}
               for i, (row, seg_id) in enumerate(zip(rows, segments), 1)]
    return [{'role': 'system', 'content': GUIDANCE}, {'role': 'user', 'content': json.dumps({
        'conversation_participants': {'user': '人类伙伴', 'assistant': 'K'},
        'sources': sources, 'output_schema': schema()}, ensure_ascii=False, separators=(',', ':'))}]


def parse(raw, rows, *, strict_occasions=False, strict_coverage=False, strict_fragmentation=True):
    # Old saved returns keep their optional-field contract. New requests
    # explicitly select strict parsing only when requested by tests.
    notes, repair_details = [], []
    value = decode_json_object(
        raw,
        root_error='formal_groups_root',
        required=('affairs', 'assignments'),
        optional=('activities', 'occasions'),
        notes=notes,
    )
    raw_activities = optional_list(value, 'activities', error_code='formal_groups_root', path='root', notes=notes)
    if not isinstance(value['affairs'], list):
        raise EncodingContractError(
            'formal_groups_root',
            repair_details=(f'root.affairs 必须是数组，实际类型：{type(value["affairs"]).__name__}',),
        )
    if not isinstance(value['assignments'], list):
        raise EncodingContractError(
            'formal_groups_root',
            repair_details=(f'root.assignments 必须是数组，实际类型：{type(value["assignments"]).__name__}',),
        )
    activities = {}
    for idx, item in enumerate(raw_activities):
        cleaned = extract_object(
            item,
            error_code='formal_groups_activity',
            path=f'activities[{idx}]',
            required=('parent_id', 'topic'),
            notes=notes,
        )
        key, topic = cleaned['parent_id'], cleaned['topic']
        if not isinstance(key, str) or not key.strip():
            raise EncodingContractError(
                'formal_groups_activity',
                repair_details=(f'activities[{idx}].parent_id 必须是非空字符串',),
            )
        if key == 'context' or key in activities:
            raise EncodingContractError(
                'formal_groups_activity',
                repair_details=(f'activities[{idx}].parent_id ({key}) 不可为保留字 context 或重复',),
            )
        if not isinstance(topic, str) or not topic.strip():
            raise EncodingContractError(
                'formal_groups_activity',
                repair_details=(f'activities[{idx}].topic 必须是非空字符串',),
            )
        activities[key] = topic.strip()
    boxes = {}
    for idx, item in enumerate(value['affairs']):
        cleaned = extract_object(
            item,
            error_code='formal_groups_box',
            path=f'affairs[{idx}]',
            required=('affair_id', 'topic'),
            optional=('parent_id', 'corrections', 'occasion_id'),
            notes=notes,
        )
        key, topic = cleaned['affair_id'], cleaned['topic']
        if not isinstance(key, str) or not key.strip():
            raise EncodingContractError(
                'formal_groups_box',
                repair_details=(f'affairs[{idx}].affair_id 必须是非空字符串',),
            )
        if not isinstance(topic, str) or not topic.strip():
            raise EncodingContractError(
                'formal_groups_box',
                repair_details=(f'affairs[{idx}].topic 必须是非空字符串',),
            )
        parent = cleaned.get('parent_id', '')
        if not isinstance(parent, str) or (parent and parent not in activities):
            parent = ''
        if key in boxes or key == 'context':
            raise EncodingContractError(
                'formal_groups_duplicate_affair_id',
                repair_details=(f'affairs[{idx}].affair_id ({key}) 重复或为保留字 context',),
            )
        raw_corrections = cleaned.get('corrections', [])
        if raw_corrections is None:
            notes.append(f'affairs[{idx}].corrections:null_to_list')
            raw_corrections = []
        corrections = []
        if isinstance(raw_corrections, list):
            for c in raw_corrections[:8]:
                if (isinstance(c, dict) and {'later_part', 'earlier_part'} <= set(c)
                        and all(isinstance(c[field], str) and c[field] for field in ('later_part', 'earlier_part'))):
                    corrections.append({field: canonical_part(c[field]) for field in ('later_part', 'earlier_part')})
        boxes[key] = {'topic': topic.strip(), 'source_refs': [], 'owned_part_refs': [],
                      'parent_id': parent, 'corrections': corrections}
        if 'occasion_id' in cleaned:
            identity = cleaned['occasion_id']
            boxes[key]['occasion_id'] = identity.strip() if isinstance(identity, str) else identity
    occasions = occasions_api.catalog(
        value.get('occasions', []), {*activities, *boxes}, strict=strict_occasions, notes=notes,
    )
    # Check declarations before empty/technical/duplicate boxes normalize away.
    errors = occasions_api.reference_errors(boxes, occasions, strict=strict_occasions, details=repair_details)
    ignored, unallocated, allocation_errors = collect_allocations(
        value['assignments'], rows, boxes, strict_coverage=strict_coverage,
        details=repair_details, notes=notes,
    )
    errors.extend(allocation_errors)
    # A catalog entry nobody allocated is noise, not a broken day. Its material
    # (if any) still shows up in unallocated_part_refs above.
    empty_affairs = [key for key, box in boxes.items() if not box['source_refs']]
    for key in empty_affairs:
        boxes.pop(key)
    day_parts = {p for box in boxes.values() for p in box['owned_part_refs']}
    for key, box in boxes.items():
        owned = set(box['owned_part_refs'])
        local = []
        for correction in box['corrections']:
            earlier, later = correction['earlier_part'], correction['later_part']
            if later not in owned or earlier not in day_parts:
                if strict_occasions:
                    errors.append(f'formal_groups_correction_ref:{key}')
                    repair_details.append(f'affairs[{key}].corrections 中的 {earlier} -> {later} 未同时归属本盒')
                    break
                continue
            if earlier in owned:
                local.append(correction)
            elif correction_api.position(earlier) < correction_api.position(later):
                box.setdefault('cross_box_corrections', []).append(correction_api.source_pair(rows, earlier, later))
            elif strict_occasions:
                errors.append(f'formal_groups_correction_ref:{key}')
                repair_details.append(f'affairs[{key}].corrections 中的 {earlier} -> {later} 顺序倒置或未归属本盒')
                break
        box['corrections'] = local
    for box in boxes.values():
        box['source_refs'].sort(key=lambda ref: int(ref[1:]))
        box['owned_part_refs'].sort(key=lambda ref: tuple(int(v) for v in ref[1:].split(':p')))
    # Normalize before freezing IDs: the summary parser must not silently drop
    # a technical-only box or merge exact duplicate groups after step two.
    normalized, seen = [], set()
    by_ref = {f's{i}': row for i, row in enumerate(rows, 1)}
    for box in boxes.values():
        if all(by_ref[ref].technical_status for ref in box['source_refs']):
            ignored.extend(box['source_refs'])
            continue
        key = (box['topic'], tuple(box['source_refs']), tuple(box['owned_part_refs']))
        if key not in seen:
            seen.add(key)
            normalized.append(box)
    normalized.sort(key=lambda box: int(box['source_refs'][0][1:]))
    # A parent with fewer than two surviving phases describes no progression;
    # it keeps its single box and loses only the empty grouping.
    counts = {}
    for box in normalized:
        if box['parent_id']:
            counts[box['parent_id']] = counts.get(box['parent_id'], 0) + 1
    for box in normalized:
        if box['parent_id'] and counts[box['parent_id']] < 2:
            box['parent_id'] = ''
    if strict_fragmentation and 'formal_groups_coverage' not in ','.join(errors):
        adj_pairs, both_1src_split = _check_chat_fragmentation(normalized, rows)
        if adj_pairs >= 10 and (both_1src_split / adj_pairs) >= 0.40:
            errors.append('formal_groups_fragmented')
            repair_details.append(
                f'连续一问一答被大面积拆成单句孤立盒（5 分钟内相邻对话共 {adj_pairs} 对，其中 {both_1src_split} 对被拆成各自 1 条 1 盒）；请默认将同一 segment_id 内的连续往返对话合并进同一盒，仅在话题实质切换时拆分'
            )
    # Phase count guides the model's organization, not source validity. Keep
    # every valid phase; retrieval decides how much of a long activity to show.
    if errors:
        # These independent checks share one existing correction turn. Report
        # all of them before spending that turn, without accepting any bad box.
        raise EncodingContractError(';'.join(dict.fromkeys(errors)), repair_details=repair_details)
    counted = {}
    for box in normalized:
        parent = box['parent_id']
        if not parent:
            continue
        counted[parent] = counted.get(parent, 0) + 1
        box['activity_id'], box['activity_topic'] = parent, activities[parent]
        box['phase_index'], box['phase_total'] = counted[parent], counts[parent]
    occasions_api.normalize(normalized, occasions)
    owned = {ref for box in normalized for ref in box['source_refs']}
    return {'boxes': [dict(box_id=f'b{i}', **{k: v for k, v in box.items()
                                              if k != 'parent_id' and (k != 'corrections' or v)})
                      for i, box in enumerate(normalized, 1)],
            'non_event_source_refs': sorted(set(ignored) - owned, key=lambda ref: int(ref[1:])),
            'unallocated_part_refs': unallocated,
            'empty_affair_ids': empty_affairs}
