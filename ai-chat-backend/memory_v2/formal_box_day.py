"""Build day-end formal boxes from current raw, independently of daytime drafts."""
from .encoding import ParsedEncoding
from .formal_box_calls import GROUPS_REPAIR_HINT, BoxCheckpoint, step
from .formal_box_batches import TARGET_BYTES, resume_batches, validate_return, whole_batch
from .day_settlement_checkpoint import CheckpointError
from .formal_box_contract import background_allowed
from .formal_box_groups import messages as group_messages, parse as group_parse, schema as group_schema
from .formal_box_tail import join_final_reply
from .formal_box_summary import parse, schema
from .formal_box_policy import FINAL_VERSION


async def compile_day(source, planner, day, store, *, completed_before, model_call=None, directory=None,
                      source_repair=False, day_model='direct_flash', group_model=None,
                      summary_batch_bytes=TARGET_BYTES, contract_repair=True, authority_day=None):
    """Prepare every session before committing; saved model returns remain reusable.

    A returned contract failure uses the existing single correction checkpoint.
    Re-entry reuses both returns; transport failures and unknown sends stay held.
    Explicit read/recovery callers may disable correction with contract_repair=False.
    """
    from .experiment import _combined_usage, _commit_encoding
    from .day_source_coverage import inspect_day_source_coverage
    from .day_repair import day_authority_digest
    directory = directory or source.db_path.parent / '.formal-box-outputs'
    authority_day = authority_day or day
    if authority_day != day and (not source_repair or authority_day.active_date != day.active_date
                                 or any(batch not in authority_day.batches for batch in day.batches)):
        raise ValueError('invalid_repair_day_subset')
    reports = []
    if not source_repair:
        coverage = inspect_day_source_coverage(store.db_path, day, source_namespace=planner.config.source_namespace,
                                               authority_digest=day_authority_digest(day))
        if coverage.source_changed or coverage.repaired_complete:
            return {'status': 'source_changed' if coverage.source_changed else 'repaired_generation',
                    'request_count': 0, 'usage': {}, 'reports': []}
    ready = [store.load_completed_events(plan.batch, batch_sources=plan.batch_sources,
             batch_source_validator=source.validate_batch_sources) for plan in day.batches]
    if all(events is not None for events in ready):
        return {'status': 'cached', 'request_count': 0, 'usage': {}, 'reports': [],
                'event_count': sum(map(len, ready))}
    if not completed_before or day.active_date >= completed_before:
        return {'status': 'open_day', 'request_count': 0, 'usage': {}, 'reports': []}

    def result(status, **extra):
        return {'status': status, 'request_count': sum(r.get('request_count', 0) for r in reports),
                'usage': _combined_usage(*(r.get('usage', {}) for r in reports)), 'reports': reports, **extra}

    prepared = []
    for storage, prior in zip(day.batches, ready):
        if prior is not None:
            prepared.append(ParsedEncoding(events=prior))
            continue
        rows = source.read_batch(storage.batch_sources)
        # Background-only sessions still save their full manifest without a model.
        if all(background_allowed(row) for row in rows):
            prepared.append(ParsedEncoding(events=()))
            continue
        group_request = group_messages(rows)
        group_contract = group_schema()
        # The output limit is part of the saved request identity. Resume even
        # an interrupted old request under its original duplicate-call guard.
        previous = BoxCheckpoint(directory, kind=FINAL_VERSION + ':groups', sources=storage.batch_sources,
            messages=group_request, schema=group_contract, max_tokens=16384, model_id=group_model or day_model)
        report, groups = await step(source, storage.batch_sources, directory=directory,
            kind=FINAL_VERSION + ':groups', messages=group_request, schema=group_contract,
            parse=lambda raw: group_parse(raw, rows, strict_occasions=False), model_call=model_call,
            max_tokens=16384 if previous.path.exists() else 32768, timeout_seconds=300, model_id=group_model or day_model,
            allow_repair=contract_repair, repair_hint=GROUPS_REPAIR_HINT)
        reports.append(report)
        if groups is None:
            return result('formal_' + report['status'])
        # A new message is not in the old manifest. Check the entire day before
        # paying for summaries, as well as at the existing commit boundary.
        if planner.plan_active_date(day.active_date) != authority_day:
            return result('source_changed')
        if not groups['boxes']:
            prepared.append(ParsedEncoding(events=(), non_event_source_refs=tuple(groups['non_event_source_refs'])))
            continue
        def summary_checkpoint(fixed_groups):
            return BoxCheckpoint(directory, kind=FINAL_VERSION + ':summaries',
                sources=storage.batch_sources, messages=whole_batch(rows, fixed_groups).messages,
                schema=schema(), max_tokens=32768, model_id=day_model)

        prior_request = summary_checkpoint(groups)
        # A previous dispatch owns its exact sources and boundaries, including unknown returns.
        if not prior_request.path.exists() and not prior_request.path.with_suffix('.batches.json').exists():
            joined = join_final_reply(rows, groups)
            if joined is not groups:
                groups = joined
                prior_request = summary_checkpoint(groups)
        try:
            batches = resume_batches(rows, groups, checkpoint=prior_request, target_bytes=summary_batch_bytes)
        except CheckpointError as exc:
            reports.append({'stage': FINAL_VERSION + ':summaries', 'status': 'checkpoint_error',
                            'error_code': str(exc), 'request_count': 0})
            return result('formal_checkpoint_error', error_code=str(exc))
        outputs = []
        for index, batch in enumerate(batches, 1):
            if planner.plan_active_date(day.active_date) != authority_day:
                return result('source_changed')
            report, returned = await step(source, storage.batch_sources, directory=directory,
                kind=FINAL_VERSION + ':summaries', messages=batch.messages, schema=schema(),
                parse=lambda raw: validate_return(raw, storage, rows, batch.groups, parser=parse),
                model_call=model_call, max_tokens=32768, timeout_seconds=300,
                model_id=day_model, allow_repair=contract_repair)
            report.update(summary_batch_index=index, summary_batch_count=len(batches),
                          box_ids=[box['box_id'] for box in batch.groups['boxes']],
                          payload_bytes=batch.payload_bytes)
            reports.append(report)
            if returned is None:
                return result('formal_' + report['status'])
            outputs.extend(returned['boxes'])
        # Reparse all returns against the original complete manifest. Ordinals,
        # source IDs, deduplication and final storage identity stay day-wide.
        from .encoding import EncodingContractError
        try:
            parsed = parse({'boxes': outputs}, storage, rows, groups)
        except EncodingContractError as exc:
            reports.append({'stage': FINAL_VERSION + ':summaries', 'status': 'contract_error',
                            'error_code': str(exc), 'request_count': 0})
            return result('formal_contract_error', error_code=str(exc))
        prepared.append(parsed)

    # Include late messages and edits in the same source-authority check.
    if planner.plan_active_date(day.active_date) != authority_day:
        return result('source_changed')
    for plan, parsed, prior in zip(day.batches, prepared, ready):
        if prior is None:
            _commit_encoding(store, source, plan, parsed)
    return result('complete', event_count=sum(len(parsed.events) for parsed in prepared))
