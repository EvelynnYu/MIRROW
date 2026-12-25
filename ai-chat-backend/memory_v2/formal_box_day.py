"""Build day-end formal boxes from current raw, independently of daytime drafts."""
import asyncio
from .encoding import ParsedEncoding
from .formal_box_calls import DEFAULT_FORMAL_BOX_MODEL, GROUPS_REPAIR_HINT, BoxCheckpoint, step
from .formal_box_batches import TARGET_BYTES, resume_batches, validate_return, whole_batch
from .day_settlement_checkpoint import CheckpointError
from .formal_box_contract import background_allowed
from .formal_box_groups import messages as group_messages, parse as group_parse, schema as group_schema
from .formal_box_tail import join_final_reply
from .formal_box_summary import parse, schema
from .formal_box_policy import FINAL_VERSION
from .formal_day_node_links import (
    commit_day_node_links,
    load_committed_day_nodes,
    load_day_nodes_pending_plan,
    load_or_freeze_day_nodes_snapshot,
    recover_pending_day_node_links,
    save_day_nodes_pending_plan,
)
from .formal_day_nodes import (
    DAY_NODES_DIRECT_PROMPT_VERSION,
    attach_day_nodes,
    build_day_box_entries,
    day_nodes_direct_links_enabled,
    day_nodes_messages,
    day_nodes_schema,
    day_nodes_step_enabled,
    day_nodes_v2_enabled,
    day_nodes_v2_messages,
    day_nodes_v2_schema,
    load_active_open_loops,
    load_recent_chain_tails,
    load_recent_chain_tails_v2,
    parse_day_nodes,
    parse_day_nodes_v2,
)

GROUPS_MAX_TOKENS = 65536


def _is_length_truncated_failure(checkpoint: BoxCheckpoint) -> bool:
    """Return True only when a saved checkpoint is a confirmed length truncation."""
    if not checkpoint.path.exists():
        return False
    try:
        import json
        state = json.loads(checkpoint.path.read_text('utf-8'))
    except (OSError, ValueError):
        return False
    raw_output = state.get('raw_output')
    return (
        state.get('status') == 'returned'
        and isinstance(raw_output, dict)
        and raw_output.get('status') != 'ok'
        and raw_output.get('finish_reason') == 'length'
    )


async def compile_day(source, planner, day, store, *, completed_before, model_call=None, directory=None,
                      source_repair=False, day_model=DEFAULT_FORMAL_BOX_MODEL, group_model=None,
                      summary_batch_bytes=TARGET_BYTES, contract_repair=True, authority_day=None,
                      explicit_retry=False, extract_day_nodes: bool | None = None,
                      active_open_loops=None):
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
    authority_day_digest = day_authority_digest(authority_day)
    use_day_nodes = day_nodes_step_enabled() if extract_day_nodes is None else bool(extract_day_nodes)
    use_day_nodes_v2 = use_day_nodes and day_nodes_v2_enabled()
    reports = []
    if not source_repair:
        coverage = inspect_day_source_coverage(store.db_path, day, source_namespace=planner.config.source_namespace,
                                               authority_digest=authority_day_digest)
        if coverage.source_changed or coverage.repaired_complete:
            return {'status': 'source_changed' if coverage.source_changed else 'repaired_generation',
                    'request_count': 0, 'usage': {}, 'reports': []}
    ready = [store.load_completed_events(plan.batch, batch_sources=plan.batch_sources,
             batch_source_validator=source.validate_batch_sources) for plan in day.batches]
    if all(events is not None for events in ready):
        if use_day_nodes_v2 and not source_repair:
            recovered_links = await asyncio.to_thread(
                recover_pending_day_node_links,
                store,
                source=source,
                source_namespace=planner.config.source_namespace,
                active_date=day.active_date,
                day_authority_digest=authority_day_digest,
                directory=directory,
                enable_direct_links=day_nodes_direct_links_enabled(),
            )
            if recovered_links is not None:
                return {
                    'status': 'cached',
                    'request_count': 0,
                    'usage': {},
                    'reports': [recovered_links],
                    'event_count': sum(map(len, ready)),
                    'direct_links_recovered': True,
                }
        return {'status': 'cached', 'request_count': 0, 'usage': {}, 'reports': [],
                'event_count': sum(map(len, ready))}
    if not completed_before or day.active_date >= completed_before:
        return {'status': 'open_day', 'request_count': 0, 'usage': {}, 'reports': []}

    def result(status, **extra):
        return {'status': status, 'request_count': sum(r.get('request_count', 0) for r in reports),
                'usage': _combined_usage(*(r.get('usage', {}) for r in reports)), 'reports': reports, **extra}

    prepared = []
    v2_batches = []
    for batch_idx, (storage, prior) in enumerate(zip(day.batches, ready)):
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
        # an interrupted old request under its original duplicate-call guard;
        # only explicit operator retries upgrade confirmed length truncations.
        group_max_tokens = GROUPS_MAX_TOKENS
        for candidate_limit in (16384, 32768):
            previous = BoxCheckpoint(directory, kind=FINAL_VERSION + ':groups', sources=storage.batch_sources,
                messages=group_request, schema=group_contract, max_tokens=candidate_limit, model_id=group_model or day_model)
            if previous.path.exists() and (not explicit_retry or not _is_length_truncated_failure(previous)):
                group_max_tokens = candidate_limit
                break
        report, groups = await step(source, storage.batch_sources, directory=directory,
            kind=FINAL_VERSION + ':groups', messages=group_request, schema=group_contract,
            parse=lambda raw: group_parse(raw, rows, strict_occasions=False), model_call=model_call,
            max_tokens=group_max_tokens, timeout_seconds=300, model_id=group_model or day_model,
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
        include_nodes_in_summary = not use_day_nodes
        def summary_checkpoint(fixed_groups):
            return BoxCheckpoint(directory, kind=FINAL_VERSION + ':summaries',
                sources=storage.batch_sources,
                messages=whole_batch(rows, fixed_groups, include_nodes=include_nodes_in_summary).messages,
                schema=schema(include_nodes=include_nodes_in_summary), max_tokens=32768, model_id=day_model)

        prior_request = summary_checkpoint(groups)
        # A previous dispatch owns its exact sources and boundaries, including unknown returns.
        if not prior_request.path.exists() and not prior_request.path.with_suffix('.batches.json').exists():
            joined = join_final_reply(rows, groups)
            if joined is not groups:
                groups = joined
                prior_request = summary_checkpoint(groups)
        try:
            batches = resume_batches(rows, groups, checkpoint=prior_request, target_bytes=summary_batch_bytes,
                                     include_nodes=include_nodes_in_summary)
        except CheckpointError as exc:
            reports.append({'stage': FINAL_VERSION + ':summaries', 'status': 'checkpoint_error',
                            'error_code': str(exc), 'request_count': 0})
            return result('formal_checkpoint_error', error_code=str(exc))
        outputs = []
        summary_schema = schema(include_nodes=include_nodes_in_summary)
        for index, batch in enumerate(batches, 1):
            if planner.plan_active_date(day.active_date) != authority_day:
                return result('source_changed')
            report, returned = await step(source, storage.batch_sources, directory=directory,
                kind=FINAL_VERSION + ':summaries', messages=batch.messages, schema=summary_schema,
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
        if use_day_nodes and groups['boxes'] and parsed.events:
            if use_day_nodes_v2:
                v2_batches.append({
                    'batch_idx': batch_idx,
                    'storage': storage,
                    'batch_source_digest': storage.batch.source_digest,
                    'rows': rows,
                    'groups': groups,
                    'events': parsed.events,
                })
            else:
                if planner.plan_active_date(day.active_date) != authority_day:
                    return result('source_changed')
                loops = (
                    list(active_open_loops)
                    if active_open_loops is not None
                    else (load_active_open_loops() if model_call is None else [])
                )
                tails = load_recent_chain_tails(
                    store,
                    active_date=day.active_date,
                    source_namespace=planner.config.source_namespace,
                )
                node_msgs = day_nodes_messages(
                    rows,
                    groups,
                    parsed.events,
                    active_open_loops=loops,
                    recent_chain_tails=tails,
                )
                node_report, node_result = await step(
                    source,
                    storage.batch_sources,
                    directory=directory,
                    kind=FINAL_VERSION + ':day_nodes',
                    messages=node_msgs,
                    schema=day_nodes_schema(),
                    parse=lambda raw: parse_day_nodes(raw, rows, groups),
                    model_call=model_call,
                    max_tokens=16384,
                    timeout_seconds=240,
                    model_id=day_model,
                    allow_repair=contract_repair,
                )
                reports.append(node_report)
                if node_result is not None:
                    valid_nodes, dropped_nodes = node_result
                    parsed = attach_day_nodes(parsed, groups, valid_nodes, dropped_nodes)
                elif node_report.get('status') != 'contract_error':
                    return result('formal_' + node_report['status'])
        prepared.append(parsed)

    pending_v2_plan = None
    if use_day_nodes_v2 and v2_batches:
        if planner.plan_active_date(day.active_date) != authority_day:
            return result('source_changed')
        existing_pending = None
        if not source_repair:
            existing_pending = await asyncio.to_thread(
                load_day_nodes_pending_plan,
                directory,
                active_date=day.active_date,
                source_namespace=planner.config.source_namespace,
                day_authority_digest=authority_day_digest,
            )
        remaining_digests = [str(item['batch_source_digest']) for item in v2_batches]
        if existing_pending is not None:
            batch_node_plans = existing_pending.get('batch_node_plans')
            saved_digests = {str(d) for d in (existing_pending.get('batch_digests') or ())}
            if (
                isinstance(batch_node_plans, dict)
                and all(d in batch_node_plans for d in remaining_digests)
            ) or (
                bool(existing_pending.get('node_contract_error'))
                and all(d in saved_digests for d in remaining_digests)
            ):
                if not existing_pending.get('node_contract_error'):
                    for item in v2_batches:
                        bplan = batch_node_plans[str(item['batch_source_digest'])]
                        idx = item['batch_idx']
                        prepared[idx] = attach_day_nodes(
                            prepared[idx],
                            item['groups'],
                            bplan.get('valid_nodes') or {},
                            bplan.get('dropped_nodes') or {},
                        )
                pending_v2_plan = existing_pending
                reports.append({
                    'stage': FINAL_VERSION + ':day_nodes:v2',
                    'status': 'cached_pending_plan',
                    'request_count': 0,
                    'usage': {},
                })
            elif any(p is not None for p in ready):
                reports.append({
                    'stage': FINAL_VERSION + ':day_nodes:v2',
                    'status': 'checkpoint_error',
                    'error_code': 'incomplete_day_nodes_pending_plan',
                    'request_count': 0,
                })
                return result('formal_checkpoint_error', error_code='incomplete_day_nodes_pending_plan')
        if pending_v2_plan is None:
            day_boxes = build_day_box_entries(v2_batches, total_batch_count=len(day.batches))
            seen_mids: set[str] = set()
            combined_refs = tuple(
                ref
                for item in v2_batches
                for ref in item['storage'].batch_sources
                if ref.message_id not in seen_mids and not seen_mids.add(ref.message_id)
            )
            day_texts = [getattr(item['event'], 'summary', '') for item in day_boxes]

            def _load_snapshot_payload():
                loops = (
                    list(active_open_loops)
                    if active_open_loops is not None
                    else (load_active_open_loops() if model_call is None else [])
                )
                tails = load_recent_chain_tails_v2(
                    store,
                    active_date=day.active_date,
                    source=source,
                    source_namespace=planner.config.source_namespace,
                    day_texts=day_texts,
                )
                prior_nodes = (
                    load_committed_day_nodes(
                        store.db_path,
                        source_namespace=planner.config.source_namespace,
                        active_date=day.active_date,
                    )
                    if any(p is not None for p in ready)
                    else []
                )
                return {
                    'active_open_loops': loops,
                    'recent_chain_tails': tails,
                    'prior_day_nodes': prior_nodes,
                }

            snapshot_path, snapshot = await asyncio.to_thread(
                load_or_freeze_day_nodes_snapshot,
                directory,
                active_date=day.active_date,
                source_namespace=planner.config.source_namespace,
                day_authority_digest=authority_day_digest,
                loader=_load_snapshot_payload,
            )
            node_msgs = day_nodes_v2_messages(
                day_boxes,
                active_open_loops=snapshot['active_open_loops'],
                recent_chain_tails=snapshot['recent_chain_tails'],
                prior_day_nodes=snapshot.get('prior_day_nodes') or (),
            )
            node_report, node_result = await step(
                source,
                combined_refs,
                directory=directory,
                kind=FINAL_VERSION + ':day_nodes:v2',
                messages=node_msgs,
                schema=day_nodes_v2_schema(),
                parse=lambda raw: parse_day_nodes_v2(
                    raw,
                    day_boxes,
                    recent_chain_tails=snapshot['recent_chain_tails'],
                    prior_day_nodes=snapshot.get('prior_day_nodes') or (),
                ),
                model_call=model_call,
                max_tokens=16384,
                timeout_seconds=240,
                model_id=day_model,
                allow_repair=contract_repair,
            )
            reports.append(node_report)
            if node_result is not None:
                valid_by_batch, dropped_by_batch, link_proposals, uncertain_nodes, dropped_links = node_result
                for item in v2_batches:
                    idx = item['batch_idx']
                    prepared[idx] = attach_day_nodes(
                        prepared[idx],
                        item['groups'],
                        valid_by_batch.get(idx, {}),
                        dropped_by_batch.get(idx, {}),
                    )
                pending_v2_plan = {
                    'prompt_version': DAY_NODES_DIRECT_PROMPT_VERSION,
                    'batch_digests': remaining_digests,
                    'batch_node_plans': {
                        str(item['batch_source_digest']): {
                            'valid_nodes': valid_by_batch.get(item['batch_idx'], {}),
                            'dropped_nodes': dropped_by_batch.get(item['batch_idx'], {}),
                        }
                        for item in v2_batches
                    },
                    'proposals': link_proposals,
                    'uncertain_nodes': uncertain_nodes,
                    'dropped_links': dropped_links,
                    'node_contract_error': '',
                }
                if not source_repair:
                    await asyncio.to_thread(
                        save_day_nodes_pending_plan,
                        snapshot_path,
                        active_date=day.active_date,
                        source_namespace=planner.config.source_namespace,
                        day_authority_digest=authority_day_digest,
                        pending_plan=pending_v2_plan,
                    )
            elif node_report.get('status') != 'contract_error':
                return result('formal_' + node_report['status'])
            else:
                pending_v2_plan = {
                    'prompt_version': DAY_NODES_DIRECT_PROMPT_VERSION,
                    'batch_digests': remaining_digests,
                    'batch_node_plans': {},
                    'proposals': [],
                    'uncertain_nodes': [],
                    'dropped_links': [],
                    'node_contract_error': str(node_report.get('error_code') or 'contract_error'),
                }
                if not source_repair:
                    await asyncio.to_thread(
                        save_day_nodes_pending_plan,
                        snapshot_path,
                        active_date=day.active_date,
                        source_namespace=planner.config.source_namespace,
                        day_authority_digest=authority_day_digest,
                        pending_plan=pending_v2_plan,
                    )

    # Include late messages and edits in the same source-authority check.
    if planner.plan_active_date(day.active_date) != authority_day:
        return result('source_changed')
    for plan, parsed, prior in zip(day.batches, prepared, ready):
        if prior is None:
            _commit_encoding(store, source, plan, parsed)
    direct_links_report = None
    if use_day_nodes_v2 and not source_repair and pending_v2_plan is not None:
        direct_links_report = await asyncio.to_thread(
            commit_day_node_links,
            store,
            source=source,
            source_namespace=planner.config.source_namespace,
            active_date=day.active_date,
            day_authority_digest=authority_day_digest,
            pending_plan=pending_v2_plan,
            enable_direct_links=day_nodes_direct_links_enabled(),
        )
    return result(
        'complete',
        event_count=sum(len(parsed.events) for parsed in prepared),
        **({'direct_links_report': direct_links_report} if direct_links_report is not None else {}),
    )
