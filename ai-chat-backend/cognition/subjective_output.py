"""Keep a subjective extraction's original materials and unvalidated return."""
from .prompt_request import CognitionPrompt
from .raw_output import capture


async def extract(state, *, snapshot, space, payload, contract, stage,
                  source_date, run_id, llm, checkpoint):
    if 'extraction_material' not in state:
        state['extraction_material'] = {
            'snapshot': snapshot, 'space': space, 'payload': payload, 'contract': contract,
        }
        checkpoint()
    frozen = state['extraction_material']
    prompt = CognitionPrompt(frozen['contract'], frozen['payload'], stage=stage,
        source_date=source_date, run_id=run_id, shared_material_keys=('messages', 'memory'))
    raw = await capture(state, 'extraction_output', prompt, llm, checkpoint)
    return raw, frozen['snapshot'], frozen['space'], frozen['payload']


def retain_conflicted_extraction(state, reason='revision_conflict'):
    """A fresh-book replan is new work; retain its superseded paid response."""
    material = state.pop('extraction_material', None)
    output = state.pop('extraction_output', None)
    reference = state.pop('reference_output', None)
    if material is not None or output is not None or reference is not None:
        state.setdefault('extraction_history', []).append({
            'reason': reason, 'material': material, 'output': output, 'reference_output': reference,
        })


def prepare_retry(state):
    """Explicitly replace a rejected return, never an unknown in-flight call."""
    from .books import BookError
    previous = state.get('extraction_output')
    if state.get('status') != 'error' or 'output' in state or state.get('items'):
        raise BookError('仅可显式重试未提交的提取失败')
    if state.get('reference_output', {}).get('status') not in (None, 'returned', 'not_dispatched'):
        raise BookError('引用复核调用未保存返回，不能重复付费')
    if previous is not None:
        if previous.get('status') != 'returned':
            raise BookError('已有调用未保存返回，不能重复付费')
        retain_conflicted_extraction(state, 'explicit_rejected_return_retry')
    elif state.get('error_code') == 'invalid_body':
        state.setdefault('extraction_history', []).append({
            'reason': 'explicit_legacy_retry', 'previous_error': 'invalid_body',
            'previous_return': 'not_saved',
        })
    else:
        raise BookError('旧提取失败的发送状态未知，保留原件等待核查')
