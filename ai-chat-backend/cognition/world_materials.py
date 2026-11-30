"""Wire-only short references; canonical records retain real IDs and full sources."""
from copy import deepcopy
import json

REFERENCE_CONTRACT = (
    '\n材料引用的 n 对应 messages 的连续短序号；source_text_n 表示该引用的完整原文'
    '存放在对应 messages 条目的 text 中，请读取全文及其来源、时间和 source_complete，'
    '再核对 quote 与候选。真实消息 ID 由后端映射，不需要模型输出。'
)

BUNDLE_REFERENCE_CONTRACT = (
    '\n历史观察的 evidence_bundle 指向 historical_evidence_bundles 中同 id 的完整引用列表。'
    '多项观察可以共用同一来源包；这只表示原始材料范围，不表示候选已经得到证明。'
    'quote_n 表示 quote 与对应 messages 条目的完整 text 完全相同。'
)


def observation_material(records, n_of, source_texts):
    """Share identical fallback bundles without dropping sources or candidates."""
    projected = numbered_references(records, n_of, source_texts)
    bundles, by_content = [], {}
    texts = {n: source_texts[mid] for mid, n in n_of.items()}
    for record in projected:
        if not record.get('source_bundle'):
            continue
        refs = record.pop('evidence')
        for ref in refs:
            if ref.get('source_text_n') == ref['n'] and ref.get('quote') == texts[ref['n']]:
                ref.pop('quote')
                ref['quote_n'] = ref['n']
        key = json.dumps(refs, ensure_ascii=False, sort_keys=True)
        if key not in by_content:
            bundle_id = len(bundles) + 1
            by_content[key] = bundle_id
            bundles.append({'id': bundle_id, 'evidence': refs})
        record['evidence_bundle'] = by_content[key]
    return projected, bundles


def numbered_references(records, n_of, source_texts=None):
    result = deepcopy(records)
    for record in result:
        for ref in record.get('evidence', []):
            mid = ref.pop('message_id')
            if mid not in n_of:
                raise ValueError('world_material_reference_missing')
            ref['n'] = n_of[mid]
            # Store each full source once. Only replace an exact copy, so a
            # historical excerpt or differing source can never disappear.
            if (source_texts is not None and 'source_text' in ref
                    and ref['source_text'] == source_texts[mid]):
                ref.pop('source_text')
                ref['source_text_n'] = n_of[mid]
    return result


def factual_messages(space, factual_evidence, observations, *, factual, habit_mode):
    """Send full daily/observation sources; retain habit-only history locally.

    Numbers still address the complete frozen space used by commit and habit
    review. Existing frozen payloads never pass through this projection.
    """
    from . import books
    from .maintenance_sources import model_materials
    from .habit_review_cycle import MODES
    if not factual or habit_mode not in MODES:
        raise books.BookError('事实与习惯分源仅适用于独立习惯模式')
    known = {row['id']: row for row in space}
    if any(known.get(row['id']) != row for row in factual_evidence):
        raise books.BookError('事实原料必须完整存在于冻结来源')
    ids = {row['id'] for row in factual_evidence}
    ids.update(ref['message_id'] for item in observations for ref in item.get('evidence', []))
    if not ids <= known.keys():
        raise books.BookError('历史事实来源缺失')
    return [row for source, row in zip(space, model_materials(space)) if source['id'] in ids]
