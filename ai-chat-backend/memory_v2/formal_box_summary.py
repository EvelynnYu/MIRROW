"""Second step writes content inside the first step's fixed affair boundaries."""
from dataclasses import replace
import json
import re

QUOTED = re.compile(r'[“"]([^”"]{2,60})[”"]')
ARITHMETIC = re.compile(r'\d[ \t]*(?:[×*/+÷−-][ \t]*\d+(?:\.\d+)?[ \t]*)+[=＝≈][ \t]*\d')
SQUASH = re.compile(r'[\s，。、；：！？“”‘’（）()【】…—\-~·,.!?;:\'"]+')


def _squash(text):
    """Punctuation and spacing are address formatting, not content."""
    return SQUASH.sub('', text)


def _reflects(later, summary):
    """Loose overlap check: a paraphrase still shares a short run of characters.

    Four characters because the corrected fact is often short ("是这一个月"),
    and a miss here is only a review flag, never a rejection.
    """
    key, body = _squash(later), _squash(summary)
    if not key:
        return True
    if len(key) < 4:
        return key in body
    return any(key[index:index + 4] in body for index in range(len(key) - 3))

from . import formal_box_contract as contract
from . import formal_box_corrections as correction_api
from .encoding import EncodingContractError
from .formal_box_nodes import NODE_GUIDANCE, extract_box_nodes, node_schema
from .formal_box_parts import parts
from .formal_box_sanitize import decode_json_object


BASE_GUIDANCE = '''把本盒原话写成一段单独读得懂的回忆。旁边的语境只帮认清说的是谁、前后怎么接。小事一句，通常一至三句，转折多再展开。

一、摘要与事实保真
- 保留可辨识的细节（具体人/物、关键数字、身体部位、日期、工具回执实际进度、最终约定/改期/取消）；重复来回合并概括，回忆旧事交代原发生时间（重读旧日记/翻收藏须标明所翻旧事日期）。K 的感受只记原话明言的，不补猜测或“未说明”。
- 保持客观第三人称事实白描，少用空洞抽象套话（如“进行了坦诚对话/表达了依恋/分享了一个段子”）；遇到有辨识度的比喻、成语对仗、玩笑金句或核心措辞，在 summary 中直接保留关键原词或短句（例如保留“周末一定一起去散步”，不要只压成“泛谈出行”），并把这些关键原词写入 keywords。同盒内多次工具重试的车轱辘话提炼为真实意图与最终结果；无实质新发现的例行查看、空刷新或例行提醒只用极简一句话写清结果，不扩写细节。
- 严格区分现实状态：计划（“去/准备/打算/想/明天买”）≠ 已发生（“吃了/正在吃/买回来了”）；否定（“没去/没修好”）与模糊（“好像好点了”）按原样保留；时间取盒内 time_range 转为自然表述（如“早上八点”），不复制机器时间戳；区分说话人与实际行为者。
- 盒内含 corrections 时，摘要同时交代原先说法与后来更正。
- 引语（attributed_quotes）：仅逐字引用本盒原话时加引号，并记录说话人（human / k）；需在本盒原话中一字不差找到，不拼凑改写。

二、行为统计（behavior_evidence）
- 只记录改变现实、可重复发生的具体动作（如吃饭、喝水、睡觉、出门、购买、听歌、画图、打游戏、发纸条、写小红书、翻找东西、催睡、催吃饭、催洗澡、提醒、答应、道歉等）；纯寒暄、提问、感受、观点、犹豫留在摘要里。
- 命名统一用最普通的可复用动词短语（不带“又/再次/听完”或具体歌名/菜名/次数，细节放摘要和 keywords）；正在持续尝试同一件事照常记动作（如“修收音机”）；说即行动（催睡/提醒/答应/道歉）出言即发生（仅明确催睡觉算催睡，单说洗澡/洗漱/道晚安不算）。
- 状态配对固定：occurred+result（已发生/正在做/出言即发生）、planned+intent（计划/打算/准备）、recollection+statement（回忆/转述过往）；unknown 用于无法判断。
- subject_id 为实际执行者（human / k）；evidence_ref 选本盒直接证明该动作的段落编号；本盒内同一次行为的多次回应只记一条，无行为返 []。

三、其余字段与输出合同
- 每个 box_id 返回一次（topic 和 source_refs 由程序锁定，不输出）。
- category 与 event_type 取给定枚举；keywords 取完整名词/动作/情境短语；primary_subject_id 写主要行为者（human/k，资源回执用自身身份），participant_ids 写实际参与者。
- 只输出合法 JSON，不附解释。'''

GUIDANCE = BASE_GUIDANCE + NODE_GUIDANCE


def schema(*, include_nodes: bool = True):
    fields = contract.schema()['properties']['boxes']['items']['properties']
    fields = {'box_id': {'type': 'string', 'minLength': 1},
              **{key: value for key, value in fields.items() if key not in {'topic', 'source_refs'}}}
    behavior_fields = fields['behavior_evidence']['items']['properties']
    # The base schema reuses its ordinary-text definition in several fields.
    # Replace this leaf; mutating it would constrain summaries and names too.
    behavior_fields['evidence_ref'] = {**behavior_fields['evidence_ref'],
        'pattern': r'^s[1-9]\d*:p[1-9]\d*$'}
    quote = {'quote': {'type': 'string', 'minLength': 2},
             'speaker': {'type': 'string', 'enum': ['human', 'k']}}
    fields['attributed_quotes'] = {'type': 'array', 'maxItems': 24, 'items': {
        'type': 'object', 'properties': quote, 'required': list(quote), 'additionalProperties': False}}
    if include_nodes:
        fields['nodes'] = node_schema()
    return {'type': 'object', 'properties': {'boxes': {'type': 'array', 'items': {
        'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}}},
        'required': ['boxes'], 'additionalProperties': False}


PERIODS = ((0, 6, '凌晨'), (6, 9, '早上'), (9, 11, '上午'), (11, 13, '中午'),
           (13, 17, '下午'), (17, 19, '傍晚'), (19, 23, '晚上'), (23, 24, '深夜'))
WEEKDAYS = '一二三四五六日'


def span_label(stamps):
    """The box's own clock is computed here, never by the model."""
    from time_utils import parse_ts, TIMEZONE
    from zoneinfo import ZoneInfo
    zone = ZoneInfo(TIMEZONE)
    # Activity receipts and sentinel pushes may store naive local timestamps;
    # parse_ts() puts every row on one clock before sorting.
    parsed = sorted(parse_ts(value).astimezone(zone) for value in stamps)
    start, end = parsed[0], parsed[-1]
    hour = start.hour
    period = next(name for low, high, name in PERIODS if low <= hour < high)
    window = (f'{start:%H:%M}–{end:%H:%M}' if start.date() == end.date()
              else f'{start:%m-%d %H:%M}–{end:%m-%d %H:%M}')
    return f'{start:%Y-%m-%d} {window}（周{WEEKDAYS[start.weekday()]}·{period}）'


def include_owned_schedules(summary, by_ref, group):
    """Keep the scheduler's exact decision when one box owns the whole receipt."""
    owned = set(group['owned_part_refs'])
    facts = []
    only_receipts = True
    for ref in group['source_refs']:
        row = by_ref[ref]
        fact = getattr(row, 'committed_schedule', '')
        if not fact or not all(part['ref'] in owned for part in parts(ref, row.content)):
            only_receipts = False
            continue
        if fact not in facts:
            facts.append(fact)
    if only_receipts and facts:
        return ''.join(facts)
    missing = [fact for fact in facts if fact not in summary]
    if not missing:
        return summary
    separator = '' if summary.endswith(('。', '！', '？', '.', '!', '?')) else '。'
    return summary + separator + ''.join(missing)


def summary_paragraphs(ref, row):
    """Hide nested transcripts at their original offsets, across box boundaries."""
    passages = parts(ref, row.content)
    ranges = row.archived_reading_ranges
    if not ranges:
        return {part['ref']: part['text'] for part in passages}
    result, offset = {}, 0
    for part in passages:
        end = offset + len(part['text'])
        cursor = offset
        visible = []
        for start, stop in ranges:
            if start >= end:
                break
            if stop <= cursor:
                continue
            visible.append(row.content[cursor:min(start, end)])
            cursor = min(stop, end)
        visible.append(row.content[cursor:end])
        result[part['ref']] = ''.join(visible)
        offset = end
    return result


def messages(rows, groups, *, include_nodes: bool = True):
    # Reuse the full paragraph/actor material, not first-step prose or drafts.
    payload = json.loads(contract.messages(rows)[1]['content'])
    payload.pop('preceding_context')
    by_ref = {f's{i}': row for i, row in enumerate(rows, 1)}
    defaults = {'source_kind': 'chat', 'event_type': '', 'receipt_subject': '', 'technical_status': False}
    sources = {item['ref']: {
        **{key: value for key, value in item.items()
           if key != 'paragraphs' and (key not in defaults or value != defaults[key])},
        **({'summary_focus': '写下K重读时想到的事。'} if by_ref[item['ref']].archived_reading_ranges else {}),
        'paragraphs': summary_paragraphs(item['ref'], by_ref[item['ref']]),
    } for item in payload.pop('sources')}
    actors = payload.pop('actor_refs')
    by_id = ({row.message_id: (i, row) for i, row in enumerate(rows, 1)}
             if any(box.get('cross_box_corrections') for box in groups['boxes']) else {})
    def scoped_source(ref, owned):
        source = sources[ref]
        return {**source, 'paragraphs': {part: ['本盒' if part in owned else '语境', text]
            for part, text in source['paragraphs'].items()}}
    # Local diagnostics stay out of the request the model reads.
    from .formal_box_occasions import summary_projection
    fixed = summary_projection(groups)
    payload.update(source_defaults=defaults, fixed_groups=fixed, output_schema=schema(include_nodes=include_nodes), box_materials=[{
        'box_id': box['box_id'], 'topic': box['topic'], 'owned_part_refs': box['owned_part_refs'],
        'time_range': span_label([by_ref[ref].timestamp for ref in box['source_refs']]),
        'corrections': box.get('corrections', []),
        **({'cross_box_corrections': [correction_api.material(pair, by_id) for pair in box['cross_box_corrections']]}
           if box.get('cross_box_corrections') else {}),
        'sources': [scoped_source(ref, set(box['owned_part_refs'])) for ref in box['source_refs']],
        'actor_refs': {actor: [ref for ref in refs if ref in box['source_refs']]
                       for actor, refs in actors.items()},
    } for box in groups['boxes']], non_event_material=[
        sources[ref] for ref in groups['non_event_source_refs']])
    for box in payload['box_materials']:
        if any(ARITHMETIC.search(''.join(text for basis, text in source['paragraphs'].values() if basis == '本盒'))
               for source in box['sources']):
            box['summary_focus'] = '这段有实际算式。把双方最后采用的条件、换算和结果连起来写清；举例的数值按举例来写。'
    return [{'role': 'system', 'content': GUIDANCE if include_nodes else BASE_GUIDANCE},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}]


def parse(raw, plan, rows, groups):
    notes = []
    value = decode_json_object(raw, root_error='formal_summary_root', required=('boxes',), notes=notes)
    if not isinstance(value['boxes'], list):
        raise EncodingContractError(
            'formal_summary_root',
            repair_details=(f'root.boxes 必须是数组，实际类型：{type(value["boxes"]).__name__}',),
        )
    expected = {box['box_id']: box for box in groups['boxes']}
    fields = set(schema()['properties']['boxes']['items']['properties'])
    from .formal_box_parts import parts
    part_at = {part['ref']: (part['text'], 'human' if row.role == 'user' else 'k', row.message_id)
               for index, row in enumerate(rows, 1) for part in parts(f's{index}', row.content)}
    returned, dropped, kept_quotes, lost_quotes = {}, {}, {}, {}
    unverified_quotes, outside_quotes, corrections_unreflected = {}, {}, {}
    quote_sources = {}
    by_ref = {f's{i}': row for i, row in enumerate(rows, 1)}
    core_fields = {'box_id', 'summary', 'primary_subject_id'}
    passthrough = {'summary', 'category', 'keywords', 'primary_subject_id', 'participant_ids', 'behavior_evidence'}
    for idx, item in enumerate(value['boxes']):
        if not isinstance(item, dict):
            raise EncodingContractError(
                'formal_summary_fields',
                repair_details=(f'boxes[{idx}] 必须是 JSON 对象，实际类型：{type(item).__name__}',),
            )
        missing_core = [k for k in ('box_id', 'summary', 'primary_subject_id') if k not in item]
        if missing_core:
            label = item.get('box_id') if isinstance(item.get('box_id'), str) else f'boxes[{idx}]'
            raise EncodingContractError(
                'formal_summary_fields',
                repair_details=(f'{label} 缺少必需字段：{", ".join(missing_core)}',),
            )
        box_id = item['box_id']
        if not isinstance(box_id, str) or box_id not in expected or box_id in returned:
            reason = ('必须是非空字符串' if not isinstance(box_id, str)
                      else '重复出现' if box_id in returned
                      else '不在分盒目录 box_id 列表中')
            raise EncodingContractError(
                'formal_summary_box_id',
                repair_details=(f'boxes[{idx}].box_id ({box_id!r}) {reason}',),
            )
        if (('topic' in item and item['topic'] != expected[box_id]['topic'])
                or ('source_refs' in item and item['source_refs'] != expected[box_id]['source_refs'])):
            raise EncodingContractError(
                'formal_summary_fields',
                repair_details=(f'{box_id} 不可修改锁定的 topic 或 source_refs（建议省略这两个字段）',),
            )
        raw_evidence = item.get('behavior_evidence', [])
        if not isinstance(raw_evidence, list):
            raw_evidence = []
        kept, outside = [], []
        for entry in raw_evidence:
            ref = entry.get('evidence_ref') if isinstance(entry, dict) else None
            if not isinstance(ref, str):
                outside.append('')
                continue
            # A behavior can only bind inside the parts this box owns. One
            # misplaced citation must not throw away the whole day's work, so
            # it is dropped and recorded; it is never counted elsewhere.
            (kept if ref in expected[box_id]['owned_part_refs'] else outside).append(entry)
        item = {
            **item,
            'category': item['category'] if isinstance(item.get('category'), str) and item['category'] else 'other',
            'keywords': item['keywords'] if isinstance(item.get('keywords'), list) else [],
            'participant_ids': (item['participant_ids'] if isinstance(item.get('participant_ids'), list)
                                else [item['primary_subject_id']]),
            'behavior_evidence': kept,
        }
        if any(not isinstance(e, str) for e in outside) or outside:
            dropped[box_id] = [entry['evidence_ref'] if isinstance(entry, dict) else entry for entry in outside]
        # Quoted speech is only attributable when it is verbatim from this box
        # and its speaker matches the row it came from. Anything else is
        # recorded and dropped rather than rewritten into a plausible line.
        quotes = item.get('attributed_quotes', [])
        if not isinstance(quotes, list):
            quotes = []
        text, segments, cursor = '', [], 0
        for ref in expected[box_id]['owned_part_refs']:
            piece = part_at.get(ref)
            if piece is None:
                continue
            text += piece[0]
            segments.append((ref, cursor, cursor + len(piece[0]), piece[1], piece[2]))
            cursor += len(piece[0])
        # The model does not reliably list every quote it writes, so the prose
        # itself is scanned: a quoted line that is not in this box's own parts
        # is recorded whether or not it was declared.
        unverified, outside = [], []
        verified, lost = [], []
        if 'attributed_quotes' not in item:
            from .formal_quote_sources import recover
            if not isinstance(item['summary'], str):
                raise EncodingContractError(
                    'formal_box_text_required',
                    repair_details=(f'{box_id}.summary 必须是非空字符串',),
                )
            verified, source_only, missing = recover(item['summary'], expected[box_id], by_ref)
            if source_only:
                quote_sources[box_id] = source_only
            for q in missing:
                (outside if any(q in row.content for row in rows) else unverified).append(q)
        else:
            squashed_text = _squash(text)
            for raw in QUOTED.findall(item['summary']):
                key = _squash(raw)
                if key and key not in squashed_text:
                    elsewhere = any(key in _squash(row.content) for row in rows)
                    (outside if elsewhere else unverified).append(raw)
        for entry in quotes:
            if (not isinstance(entry, dict) or not {'quote', 'speaker'} <= set(entry)
                    or not isinstance(entry['quote'], str) or not isinstance(entry['speaker'], str)
                    or len(entry['quote']) < 2):
                lost.append({'quote': str(entry.get('quote', '')) if isinstance(entry, dict) else '',
                             'speaker': str(entry.get('speaker', '')) if isinstance(entry, dict) else '',
                             'reason': 'invalid_quote_shape'})
                continue
            start = text.find(entry['quote'])
            hits = [s for s in segments if s[1] < start + len(entry['quote']) and s[2] > start] if start >= 0 else []
            speakers = {hit[3] for hit in hits}
            if start < 0 or len(speakers) != 1 or next(iter(speakers)) != entry['speaker']:
                lost.append({'quote': entry['quote'], 'speaker': entry['speaker'],
                             'reason': 'not_verbatim' if start < 0 else 'speaker_differs_from_source'})
                continue
            verified.append({'quote': entry['quote'], 'speaker': entry['speaker'],
                             'source_message_id': hits[0][4], 'part_ref': hits[0][0]})
        missed = [correction for correction in (expected[box_id].get('corrections') or ())
                  if not _reflects(part_at.get(correction['later_part'], ('',))[0],
                                   item['summary'])]
        if missed:
            corrections_unreflected[box_id] = [correction['later_part'] for correction in missed]
        item = {**item, 'attributed_quotes': verified}
        if unverified:
            unverified_quotes[box_id] = unverified
        if outside:
            outside_quotes[box_id] = outside
        if verified:
            kept_quotes[box_id] = verified
        if lost:
            lost_quotes[box_id] = lost
        returned[box_id] = item
    if returned.keys() != expected.keys():
        missing_boxes = [bid for bid in expected if bid not in returned]
        raise EncodingContractError(
            'formal_summary_missing_box',
            repair_details=(f'缺少以下盒子的摘要：{", ".join(missing_boxes)}',),
        )
    boxes = [{**{k: v for k, v in returned[box_id].items() if k in passthrough},
              'topic': group['topic'], 'source_refs': group['source_refs']}
             for box_id, group in expected.items()]
    parsed = contract.parse({'boxes': boxes, 'non_event_source_refs': groups['non_event_source_refs']}, plan, rows,
                            source_parts=True, owned_part_refs=[g['owned_part_refs'] for g in expected.values()])
    if len(parsed.events) != len(expected):
        raise EncodingContractError('formal_summary_group_changed')
    for event, group in zip(parsed.events, expected.values()):
        refs = tuple(by_ref[ref].as_source_ref() for ref in group['source_refs'])
        if event.sources != refs or event.attributes['topic'] != group['topic']:
            raise EncodingContractError('formal_summary_group_changed')
    valid_nodes, dropped_nodes = extract_box_nodes(returned, rows, groups)
    from .formal_box_occasions import attributes as occasion_attributes
    return replace(parsed, events=tuple(replace(event,
        summary=include_owned_schedules(event.summary, by_ref, group), attributes={
        **event.attributes, 'formal_box_group_id': group['box_id'],
        **({'formal_cross_box_corrections': group['cross_box_corrections']}
           if group.get('cross_box_corrections') else {}),
        **occasion_attributes(plan, rows, group),
        # Same-day phases are a structural fact from step one, not a second
        # semantic judgement: the parent and its order are already fixed.
        **({'formal_activity_id': group['activity_id'],
            'formal_activity_topic': group['activity_topic'],
            'formal_phase_index': group['phase_index'],
            'formal_phase_total': group['phase_total']} if group.get('activity_id') else {}),
        **({'formal_evidence_dropped': dropped[group['box_id']]}
           if group['box_id'] in dropped else {}),
        **({'formal_attributed_quotes': kept_quotes[group['box_id']]}
           if group['box_id'] in kept_quotes else {}),
        **({'formal_quote_source_matches': quote_sources[group['box_id']]}
           if group['box_id'] in quote_sources else {}),
        **({'formal_quotes_dropped': lost_quotes[group['box_id']]}
           if group['box_id'] in lost_quotes else {}),
        **({'formal_quotes_unverified': unverified_quotes[group['box_id']]}
           if group['box_id'] in unverified_quotes else {}),
        **({'formal_quotes_outside_box': outside_quotes[group['box_id']]}
           if group['box_id'] in outside_quotes else {}),
        **({'formal_corrections_unreflected': corrections_unreflected[group['box_id']]}
           if group['box_id'] in corrections_unreflected else {}),
        **({'formal_episode_nodes': valid_nodes[group['box_id']]}
           if group['box_id'] in valid_nodes else {}),
        **({'formal_nodes_dropped': dropped_nodes[group['box_id']]}
           if group['box_id'] in dropped_nodes else {})})
        for event, group in zip(parsed.events, expected.values())))
