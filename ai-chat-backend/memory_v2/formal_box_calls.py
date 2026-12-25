"""Reuse saved model returns for draft extraction and day-end box work."""
from pathlib import Path

from .day_settlement_checkpoint import CheckpointError, CheckpointedDayCall, _digest, atomic_write
from .formal_box_policy import DRAFT_VERSION


class BoxCheckpoint:
    def __init__(self, directory, *, kind, sources, messages, schema, max_tokens, model_id='direct_flash'):
        from .models import batch_source_payload
        self.identity = {'kind': kind, 'sources': [batch_source_payload(ref) for ref in sources],
                         'request_digest': _digest(messages), 'schema_digest': _digest(schema),
                         'max_tokens': max_tokens}
        self.identity['model_id'] = model_id
        self.path = Path(directory) / (_digest(self.identity) + '.json')

    def save_state(self, status, **fields):
        atomic_write(self.path, {'identity': self.identity, 'status': status, **fields})

    def save_returned(self, raw):
        self.save_state('returned', raw_output=raw, raw_digest=_digest(raw))

    def returned_output(self):
        import json
        try:
            value = json.loads(self.path.read_text('utf-8'))
        except FileNotFoundError:
            return None
        if value.get('identity') != self.identity:
            raise CheckpointError('formal_box_checkpoint_identity')
        if value.get('status') == 'not_dispatched':
            return None
        if value.get('status') != 'returned':
            raise CheckpointError('formal_box_output_unknown')
        if value.get('raw_digest') != _digest(value.get('raw_output')):
            raise CheckpointError('formal_box_output_changed')
        from .formal_box_recovery import output
        return {'raw_output': output(value), **({'operator_recovery': {
            'request_digest': value['operator_recovery']['checkpoint']['identity']['request_digest'],
            'operator_edited': value['operator_recovery']['operator_edited']}}
            if value.get('operator_recovery') else {})}


DEFAULT_FORMAL_BOX_MODEL = 'memory_encoding'
FORMAL_BOX_CHAINS = {
    'direct_flash': ('direct_flash',),
}


async def provider(**kwargs):
    from .experiment import _safe_usage
    from .source_notes_provider import call
    schema_name = kwargs.pop('schema_name', None)
    model_id = kwargs.pop('model_id', DEFAULT_FORMAL_BOX_MODEL)
    if model_id == DEFAULT_FORMAL_BOX_MODEL:
        chain = None
    else:
        chain = FORMAL_BOX_CHAINS.get(model_id)
        if chain is None:
            error = ValueError('unconfigured_formal_box_supplier')
            error.request_dispatched = False
            raise error
    result = await call(source_ids=chain, schema_name=schema_name, **kwargs)
    return {'status': result.status, 'raw_content': result.raw_content, 'model': result.model,
            'finish_reason': result.finish_reason, 'usage': _safe_usage(result.usage) or {},
            'error': result.error, 'duration_ms': result.duration_ms,
            'request_dispatched': getattr(result, 'request_dispatched', None)}


BOX_REPAIR_HINT = (
    '上次返回有几处不符合要求，列在最前面。只改这几处，其他保留。'
    'root/summary_root：根对象按 schema 保留必需数组（摘要用 boxes，草稿用 boxes 与 non_event_source_refs）。'
    'fields/summary_fields/text_required：每个盒填全必需字段，保持 summary、topic、primary_subject_id 非空，并保留原有 topic 与 source_refs。'
    'box_id/missing_box：摘要阶段每个给定 box_id 只返回一次，补齐遗漏的 box_id。'
    'source_refs/来源覆盖：来源编号填有效的 s1、s2……且不重复；每条消息须归入 boxes 或 non_event_source_refs。'
    '行为错误定位到盒序号与段落：speaker 表示这条消息不是该行为者自己的话，换一条属于他的原话；'
    'subject 表示这个人不在本盒的参与者里；evidence_ref 要指向本盒里直接说明这个动作的那一段。'
    'actor_source 表示本盒的主要主体缺少他自己的原话或执行回执，'
    '按实际材料改正主要主体或来源；资源回执用 receipt_subject。'
    '改完重新输出完整 JSON。')

GROUPS_REPAIR_HINT = (
    '上次返回有几处不符合要求，列在最前面。只改这几处，其他保留。'
    'root：根对象必须包含 affairs 和 assignments 两个数组（activities 与 occasions 为数组）。'
    'activity/box/duplicate_affair_id：activities 每项填非空 parent_id 与 topic；affairs 每项填唯一且非空的 affair_id 与 topic（均不可为 context）。'
    'assignment/part_assignments/sources：assignments 每项含有效且不重复的 source_ref 与 allocations 数组；allocations 每项含已定义的 affair_id 与非空 part_refs。'
    'coverage：有消息没有出现在 assignments 里，把遗漏的每条消息都列上；不需要成盒的写 "allocations": []。'
    'part_coverage：这条消息有片段没分给任何事情，把它分给对应的事，或标成 context。'
    'part_refs：用了不属于这条消息的编号，改成这条消息自己的 p1、p2……，或整条用 ["*"]。'
    'correction_ref：这条更正的两段没有都归给这个盒。先看它们是不是同一件事：'
    '是，就把两段都分给这个盒；不是，就删掉这条更正。'
    'occasion_missing：这个盒漏了 occasion_id；属于列出的同次经过就填它的编号，独立的盒填空字符串。'
    'occasion_unreferenced：这个同次编号没有任何盒引用；按完整原话把属于它的盒挂上，'
    '没有跨盒同次经过就删掉这条目录。occasion_ref：盒内引用的编号没有列在目录中；'
    '若这些盒的完整原话确实支持同一次经过，把该编号及具体标题补进 occasions（occasion_id、topic）；'
    '若已有对应目录就改用已有编号，独立的盒填空字符串。'
    'activity_too_long：这个活动的阶段太多，说明它其实是几件独立的事，或者你在按时段切。'
    '把活动标题改成一件具体的事，阶段压到两到六个；确实不同的几件事分别成盒。'
    '改完重新输出完整 JSON。')


async def step(source, refs, *, directory, kind, messages, schema, parse, model_call=None, max_tokens=8192,
               allow_repair=True, model_id='direct_flash', timeout_seconds=None, repair_hint=None):
    report = {'stage': kind, 'request_count': 0, 'usage': {}, 'status': 'not_started'}
    if not source.validate_batch_sources(refs):
        return dict(report, status='source_changed'), None
    from .source_materials import freeze_active_date
    for day in sorted({ref.active_date for ref in refs}):
        selected = tuple(ref for ref in refs if ref.active_date == day)
        freeze_active_date(source, day, expected_refs=selected, message_ids={ref.message_id for ref in selected},
                           checkpoint_dirs=(directory,))
    if not source.validate_batch_sources(refs):
        return dict(report, status='source_changed'), None
    checkpoint = BoxCheckpoint(directory, kind=kind, sources=refs, messages=messages,
                               schema=schema, max_tokens=max_tokens, model_id=model_id)
    report['checkpoint'] = str(checkpoint.path)
    phase = 'checkpoint'
    try:
        call = CheckpointedDayCall(checkpoint, model_call or provider)
        phase = 'provider'
        result = await call(messages=messages, schema=schema, schema_name='memory_v2_formal_box',
                            max_tokens=max_tokens, model_id=model_id,
                            **({'timeout_seconds': timeout_seconds} if timeout_seconds is not None else {}))
        report.update(request_count=call.calls, model=result.get('model', ''),
                      finish_reason=result.get('finish_reason', ''),
                      usage=result.get('usage', {}) if call.calls else {},
                      saved_usage=result.get('usage', {}))
        if call.returned and call.returned.get('operator_recovery'):
            report['operator_recovery'] = call.returned['operator_recovery']
        if result.get('status') != 'ok':
            if result.get('request_dispatched') is False:
                checkpoint.save_state('not_dispatched', error='formal_box_provider_not_dispatched')
            error_code = ('formal_box_output_truncated' if result.get('finish_reason') == 'length'
                          else 'formal_box_provider_failed')
            return dict(report, status='provider_error', error_code=error_code,
                        retry_requires_operator=result.get('request_dispatched') is not False), None
        phase = 'parse'
        raw_content = result['raw_content']
        if isinstance(raw_content, str):
            import json as _json
            try:
                _json.loads(raw_content)
            except _json.JSONDecodeError:
                from structured_json_text import extract_json_object
                try:
                    raw_content = extract_json_object(raw_content)
                except _json.JSONDecodeError:
                    pass
        parsed = parse(raw_content)
        if not source.validate_batch_sources(refs):
            return dict(report, status='source_changed'), None
        return dict(report, status='ok' if call.calls else 'cached'), parsed
    except Exception as exc:
        # Public diagnostics contain contract codes only, never model/source text.
        from .encoding import EncodingContractError
        if 'call' in locals():
            report['request_count'] = call.calls
        code = str(exc) if isinstance(exc, (EncodingContractError, CheckpointError)) else type(exc).__name__
        import json
        if phase == 'parse' and allow_repair and isinstance(exc, (EncodingContractError, json.JSONDecodeError)):
            # One existing-output correction slot. Unknown dispatches and
            # provider failures never enter it; both returns remain checkpointed.
            details = (list(dict.fromkeys(exc.repair_details))[:12]
                       if isinstance(exc, EncodingContractError) else [])
            detail_block = ('\n具体定位：\n' + '\n'.join(f'- {d}' for d in details) + '\n'
                            if details else '')
            correction = [*messages, {'role': 'assistant', 'content': result['raw_content']},
                {'role': 'user', 'content': '原返回有以下错误：' + code + '。' + detail_block +
                 '请对照完整原话修正，已经正确的部分保留。修改后返回完整 JSON。'
                 + (repair_hint or BOX_REPAIR_HINT)}]
            repaired, parsed = await step(source, refs, directory=directory, kind=kind + ':repair',
                messages=correction, schema=schema, parse=parse, model_call=model_call,
                max_tokens=max_tokens, allow_repair=False, model_id=model_id, timeout_seconds=timeout_seconds,
                repair_hint=repair_hint)
            from .experiment import _combined_usage
            return {**repaired, 'request_count': report['request_count'] + repaired['request_count'],
                    'usage': _combined_usage(report.get('usage', {}), repaired.get('usage', {})),
                    'original_checkpoint': report['checkpoint'], 'original_error': code,
                    'original_usage': report.get('saved_usage', {}), 'repair_used': True}, parsed
        # A saved-but-unparseable return is never silently re-dispatched, so a
        # plain retry would re-read the same bytes forever. Name the one legal
        # way out so the caller can surface it instead of retrying blind.
        stuck = (phase == 'parse' and not allow_repair
                 and isinstance(exc, (EncodingContractError, json.JSONDecodeError)))
        return dict(report, status='checkpoint_error' if isinstance(exc, CheckpointError) else
                    'provider_error' if phase == 'provider' else 'contract_error',
                    error_code=code,
                    **({'recovery': 'contract_repair_exhausted' if kind.endswith(':repair')
                        else 'bounded_contract_repair'} if stuck else {})), None


async def encode_draft(source, plan, base, *, preceding_context=None, model_call=None, directory=None):
    from .formal_box_contract import messages, parse, schema
    if plan.batch.prompt_version != DRAFT_VERSION:
        raise ValueError('formal_day_requires_box_assembly')
    rows = source.read_batch(plan.batch_sources)
    # Raw preceding context is already bounded by the shared digestion worker.
    request = messages(rows, preceding_context=preceding_context)
    report, parsed = await step(source, plan.batch_sources,
        directory=directory or source.db_path.parent / '.formal-box-outputs', kind=DRAFT_VERSION,
        messages=request, schema=schema(), parse=lambda raw: parse(raw, plan, rows), model_call=model_call)
    return {**base, **report, 'contract_version': DRAFT_VERSION,
            'event_count': len(parsed.events) if parsed else 0}, parsed
