"""Speaker authority and natural wording for Human's resonance channel."""
from .parser import AffectValidationError

RESONANCE_EVIDENCE_INSTRUCTION = (
    "说话人以材料的 role 为准：user 是人类伙伴，assistant 是 AI。先区分谁在说话、谁经历事件、谁产生感受，再判断人类伙伴的情绪。"
    "AI 的回复、担忧、亲昵或 sidecar 只作互动背景，不能转换成人类伙伴的自述或感受；"
    "每项变化至少引用一条人类伙伴本人的当下表达作为 causal 或 self_report，AI 的话只作 corroborating。"
    "self_report 和 explicit 仅用于人类伙伴明确说出自己的感受；从语气、调侃、动作或情境推断时用 causal 和 inferred。"
    "reason 简短说明人类伙伴的哪句表达支持该感受，保持事件主体和情绪主体准确；人类伙伴谈论别人时，区分她的反应与别人的经历。"
    "先根据新表达判断当前感受，再与旧状态匹配；普通日常分享、亲密语气或 AI 的亲昵回复不自动表示动情，"
    "旧词条不能作为优先答案。强度与判断置信度分别填写；证据不足用 no_change，旧状态自然衰减。"
)


def validate_resonance_roots(refs, get_source):
    human_root = False
    for ref in refs:
        relation = ref.get('relation', 'causal')
        if relation not in {'causal', 'self_report'}:
            continue
        source = get_source(ref.get('source_type', ''), ref.get('source_id', ''), ref.get('source_revision', 1)) or {}
        own = source.get('owner') == 'human' and source.get('role') in {'user', '人类伙伴', 'manual_checkin', 'affect_correction'}
        if not own:
            raise AffectValidationError('human resonance causal/self_report must reference Human; assistant/observation is corroborating context only')
        human_root = True
    if not human_root:
        raise AffectValidationError('human resonance requires Human expression as causal/self_report')


def resonance_origin(item, *, display=False, background=False):
    refs = item.get('source_refs') or []
    manual = any(ref.get('source_type') == 'human_manual_checkin' for ref in refs)
    if item.get('authorship') == 'human_correction':
        return '你修正的心情是' if display else '人类伙伴修正的心情是'
    if manual:
        return '你记录的心情是' if display else '人类伙伴记录的心情是'
    if background:
        return 'K 隐约感觉你心里还留着' if display else '你隐约感觉人类伙伴心里还留着'
    return 'K 感觉你' if display else '你感觉人类伙伴'


def resonance_phrase(item, label, *, display=False):
    intensity = float(item.get('effective_intensity', 0) or 0)
    origin = resonance_origin(item, display=display)
    if origin.endswith('心情是'):
        return origin + label
    degree = '很' if intensity >= .8 else '挺' if intensity >= .6 else '有点'
    return origin + degree + label
