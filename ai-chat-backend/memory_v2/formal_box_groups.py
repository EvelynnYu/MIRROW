"""First day-end step: assign complete raw records to concrete affairs."""
import json

from .encoding import EncodingContractError
from .formal_box_contract import local_time
from .formal_box_parts import parts
from .formal_box_allocations import collect as collect_allocations
from . import formal_box_occasions as occasions_api


GUIDANCE = '''把今天的原话按一件件实事分盒，标出每段原话属于哪件事。摘要和次数留到后续步骤。

一、事件边界与标题
- 一个盒对应一件具体发生的事（一次对话、见面、外出、游戏、亲密等），具有自然起止；同一段对话的往返来回归属同一盒，中途暂停后继续推进同一件事仍归原盒；话题实质切换或两次各自独立发生的事分别成盒。
- 标题点明具体事件本身（如“修理旧收音机”“陪人类伙伴挑生日裙子”），而非笼统时段或陪伴状态（如“早晨照看人类伙伴”）。一条消息涉及多件事时，各盒分别引用对应段落。

二、活动与阶段（activities）
- 仅当同一具体目标/对象经历多步实质推进（换做法、目标变化、中断续接、得出结果，如修东西、破解玩具、打完一局游戏、一次连续长谈）时建立活动（2–12 个阶段，通常 2–6 个；阶段标题写本步推进结果）。
- 反复发生的同类独立动作（多次查岗、多次闲聊、多次听歌、按时段陪伴守候）各自独立成盒，不归为活动。普通单事的 parent_id 留空字符串。

三、盒内更正（corrections，可选）
- 仅当同一盒内后文明确改写了前文的说法、数字或要求，且 earlier_part 与 later_part 均归属本盒时填写；跨盒澄清留待摘要体现，补充/强调不算更正，无更正或拿不准时填 []。每个盒都须有实际归属原话。

四、原话片段与真实记录
- 每条消息已切分为 p1、p2……；整条归属写 ["*"]，局部归属列具体编号（如 ["s1:p1"]）；支持多件事的段落可共用。无独立记忆价值的纯过渡语或 technical_status=true 可留 allocations=[]（原话仍完整保留）。
- speaker=event、听歌完成、工坊回执（含失败与中断）均属 AI 的真实经历，按发生情况正常成盒。

五、同次场合（occasions）与输出合同
- occasions 仅用于频次计数：同一次睡前连续聊天（即使跨多个话题）、同一顿饭或同一次洗澡被拆入 ≥2 个盒时共用同一 occasion_id（如 {"occasion_id": "occ_bedtime", "topic": "这次睡前讨论"}）；做完后再次发生或不同日期另编。多数盒无同次编号，occasion_id 留空字符串。
- activities 每项 {"parent_id": "...", "topic": "..."}，须被 ≥2 个盒引用且不与 affair_id 重名；affairs 每项含 affair_id、topic、parent_id、occasion_id、corrections；assignments 按原消息顺序覆盖每条消息恰好一次，allocations 为 {"affair_id": "...", "part_refs": [...]}。
- 根对象含 activities、affairs、assignments 及 occasions（无同次时 []）。只输出合法 JSON，不附解释。'''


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
              'corrections': {'type': 'array', 'maxItems': 8, 'items': {
                  'type': 'object', 'properties': correction,
                  'required': list(correction), 'additionalProperties': False}}}
    return {'type': 'object', 'properties': {
        'activities': {'type': 'array', 'items': {'type': 'object',
            'properties': activity, 'required': list(activity), 'additionalProperties': False}},
        'affairs': {'type': 'array', 'items': {'type':'object',
            'properties':{**affair, 'occasion_id': {'type': 'string'}},
            'required':[*affair, 'occasion_id'],'additionalProperties':False}},
        'occasions': {'type': 'array', 'items': {'type': 'object',
            'properties': occasion, 'required': list(occasion), 'additionalProperties': False}},
        'assignments': {'type': 'array', 'items': {'type': 'object', 'properties': fields,
                  'required': list(fields), 'additionalProperties': False}},
        }, 'required': ['activities', 'affairs', 'assignments'], 'additionalProperties': False}


def messages(rows):
    # Stable addresses are shared by both steps; raw text is never rewritten.
    sources = [{'ref': f's{i}', 'recorded_at': local_time(row.timestamp),
                'speaker': row.role, 'source_kind': row.source_kind,
                'event_type': row.event_type, 'receipt_subject': row.resource_subject,
                'technical_status': row.technical_status,
                'paragraphs': {p['ref']: p['text'] for p in parts(f's{i}', row.content)}}
               for i, row in enumerate(rows, 1)]
    return [{'role': 'system', 'content': GUIDANCE}, {'role': 'user', 'content': json.dumps({
        'conversation_participants': {'user': '人类伙伴', 'assistant': 'AI'},
        'sources': sources, 'output_schema': schema()}, ensure_ascii=False, separators=(',', ':'))}]


def parse(raw, rows, *, strict_occasions=False):
    # Old saved returns keep their optional-field contract. New requests
    # explicitly select strict parsing with the required-field schema.
    value = json.loads(raw) if isinstance(raw, str) else raw
    required = {'activities', 'affairs', 'assignments'}
    if (not isinstance(value, dict) or not required <= set(value) or set(value) - required - {'occasions'}
            or not isinstance(value['activities'], list) or not isinstance(value['affairs'], list)
            or not isinstance(value['assignments'], list)):
        raise EncodingContractError('formal_groups_root')
    activities = {}
    for item in value['activities']:
        if not isinstance(item, dict) or set(item) != {'parent_id', 'topic'}:
            raise EncodingContractError('formal_groups_activity')
        key, topic = item['parent_id'], item['topic']
        if (not isinstance(key, str) or not key.strip() or key == 'context' or key in activities
                or not isinstance(topic, str) or not topic.strip()):
            raise EncodingContractError('formal_groups_activity')
        activities[key] = topic.strip()
    boxes = {}
    for item in value['affairs']:
        required_box = {'affair_id','topic','parent_id','corrections'}
        if (not isinstance(item,dict) or not required_box <= set(item)
                or set(item) - required_box - {'occasion_id'}):
            raise EncodingContractError('formal_groups_box')
        key,topic,parent=item['affair_id'],item['topic'],item['parent_id']
        if not isinstance(topic, str) or not topic.strip() or not isinstance(key,str) or not key.strip():
            raise EncodingContractError('formal_groups_box')
        if not isinstance(parent, str) or (parent and parent not in activities):
            raise EncodingContractError('formal_groups_activity_ref:' + str(parent))
        if key in boxes or key == 'context':
            raise EncodingContractError('formal_groups_duplicate_affair_id')
        corrections = item['corrections']
        if (not isinstance(corrections, list) or len(corrections) > 8
                or any(not isinstance(c, dict) or set(c) != {'later_part', 'earlier_part'}
                       or not all(isinstance(v, str) and v for v in c.values())
                       for c in corrections)):
            raise EncodingContractError('formal_groups_corrections')
        boxes[key] = {'topic': topic.strip(), 'source_refs': [], 'owned_part_refs': [],
                      'parent_id': parent, 'corrections': corrections}
        if 'occasion_id' in item:
            identity = item['occasion_id']
            boxes[key]['occasion_id'] = identity.strip() if isinstance(identity, str) else identity
    occasions = occasions_api.catalog(value.get('occasions', []), {*activities, *boxes})
    # Check declarations before empty/technical/duplicate boxes normalize away.
    errors = occasions_api.reference_errors(boxes, occasions, strict=strict_occasions)
    ignored, unallocated, allocation_errors = collect_allocations(value['assignments'], rows, boxes)
    errors.extend(allocation_errors)
    # A catalog entry nobody allocated is noise, not a broken day. Its material
    # (if any) still shows up in unallocated_part_refs above.
    empty_affairs = [key for key, box in boxes.items() if not box['source_refs']]
    for key in empty_affairs:
        boxes.pop(key)
    for key, box in boxes.items():
        owned = set(box['owned_part_refs'])
        for correction in box['corrections']:
            if correction['later_part'] not in owned or correction['earlier_part'] not in owned:
                errors.append(f'formal_groups_correction_ref:{key}')
                break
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
    # Phase count guides the model's organization, not source validity. Keep
    # every valid phase; retrieval decides how much of a long activity to show.
    if errors:
        # These independent checks share one existing correction turn. Report
        # all of them before spending that turn, without accepting any bad box.
        raise EncodingContractError(';'.join(dict.fromkeys(errors)))
    for box in normalized:
        if box['parent_id'] and counts[box['parent_id']] < 2:
            box['parent_id'] = ''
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
