"""On-demand inbox activity and read-only recovery of historical runs."""
import asyncio
import json
import logging

logger = logging.getLogger(__name__)
TRIGGER = 'xhs_interactions_idle'


def available():
    try:
        from xhs_interactions import native
        return getattr(native, 'available', lambda: False)() is True
    except Exception:
        return False


def attention_snapshot(store, session_id, batch_id):
    """Read receipts only. Never resume a model call, prepare, or submit here."""
    from xhs_interactions.store import digest, reply_receipt
    with store.connect() as db:
        row = db.execute('SELECT record FROM attention WHERE batch_id=? AND session_id=?',
                         (batch_id, session_id)).fetchone()
    if not row:
        return {'status': 'interaction_interrupted', 'xhs_interactions': [], 'reflection': ''}
    data = json.loads(row[0])
    if data['state'] == 'completed':
        return data['result']
    results = list(data.get('action_results') or [])
    recorded = {row.get('interaction_id') for row in results}
    decision = data.get('decision') or {}
    for choice in decision.get('decisions') or []:
        identity = choice['interaction_id']
        if identity in recorded:
            continue
        if choice['action'] == 'later':
            results.append({'status':'deferred', 'interaction_id':identity, 'reason':choice.get('reason','')})
        elif choice['action'] == 'leave':
            results.append({'status': 'read_without_reply', 'interaction_id': identity,
                            'reason': choice.get('reason', '')})
        else:
            source_key = 'attention:' + batch_id + ':' + identity
            reply = store.reply(digest([session_id, identity, source_key]), session_id)
            if reply:
                results.append({'status': reply['state'], 'interaction_id': identity,
                                'xhs_reply': reply_receipt(reply), 'reason': choice.get('reason', '')})
            else:
                # A foreground reply may have won the canonical target claim
                # before this attempt returned. Its real receipt stays authoritative.
                incoming = store.get(identity, session_id)
                existing = (store.project(incoming).get('existing_reply') if incoming else None)
                if existing:
                    results.append({'status': existing['state'], 'interaction_id': identity,
                                    'xhs_reply': existing, 'reason': choice.get('reason', '')})
    return {'status': 'interaction_interrupted', 'batch_id': batch_id, 'attention_stage': data['state'],
            'materials': data.get('materials') or [], 'xhs_interactions': results,
            'k_received': data['state'] in {'model_returned', 'decided', 'executing', 'invalid_model_result'},
            'reflection': decision.get('reflection', '')}


def recover_node(runtime_store, node, *, store=None):
    from xhs_interactions.store import InteractionStore
    from xhs_interactions.context import brief as project
    if node.get('execution_status') == 'succeeded':
        return node.get('source_payload') or {}
    refs = node.get('side_effect_refs') or {}
    batch = refs.get('xhs_attention_batch_id')
    activity = runtime_store.get_activity(node['activity_id'])
    run = runtime_store.get_run(activity['run_id'])
    from xhs_interactions.autonomy import combined
    domain = store or InteractionStore()
    batches = refs.get('xhs_attention_batch_ids') or ([batch] if batch else [])
    payload = (combined([attention_snapshot(domain, run['session_id'], key) for key in batches]) if batches else
               {'status': 'interaction_interrupted', 'xhs_interactions': [], 'reflection': ''})
    payload = {**payload, 'interaction_version': 1}
    from .runtime_models import WanderNode, NodeState
    item = WanderNode(**{**node, 'state': NodeState(node['state'])})
    item.source_payload = payload
    item.source_summary = project(payload)
    item.execution_status = 'succeeded' if payload.get('status') == 'completed' else 'failed'
    item.completion_signal = payload.get('status', 'interaction_interrupted')
    item.execution_error = '' if item.execution_status == 'succeeded' else 'interaction_interrupted'
    item.retry_safe = False
    runtime_store.save_node(item)
    return payload


async def execute_node(runtime_store, activity, node_id, context):
    from .node_execution_adapter import NodeExecutionResult, NodeExecutionStatus
    from xhs_interactions.context import brief as project
    if not available():
        return NodeExecutionResult(NodeExecutionStatus.SKIPPED, summary='小红书互动执行器尚未通过真机验收。',
                                   error='interaction_device_validation_required', retry_safe=False)
    from xhs_interactions.autonomy import attend
    from xhs_interactions.store import InteractionStore
    from xhs_publish.store import account_config
    store = InteractionStore()
    current = runtime_store.get_node(node_id) or {}
    ids = (current.get('source_payload') or {}).get('xhs_interaction_ids')
    try:
        payload = await attend(runtime_store, activity, context, interaction_ids=ids, node_id=node_id, store=store)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # Preserve any durably returned AI decision/reply even when orchestration failed.
        node = runtime_store.get_node(node_id) or current
        batch = (node.get('side_effect_refs') or {}).get('xhs_attention_batch_id')
        from xhs_interactions.autonomy import combined
        refs = node.get('side_effect_refs') or {}
        batches = refs.get('xhs_attention_batch_ids') or ([batch] if batch else [])
        payload = combined([attention_snapshot(store, context.session_id, key) for key in batches]) if batches else {
            'status': 'interaction_unavailable', 'xhs_interactions': [], 'reflection': ''}
        from xhs_interactions.service import InteractionBlocked
        from xhs_interactions.blocked import BLOCKED_REASONS
        from xhs_publish.publisher import PublicationBlocked
        reasons = BLOCKED_REASONS
        code = str(exc) if isinstance(exc, (InteractionBlocked, PublicationBlocked)) else ''
        code = code if code in reasons else 'interaction_execution_error'
        payload = {**payload, 'status':'interaction_interrupted', 'failure_code': code,
                   'failure_reason': reasons.get(code, '本次互动处理失败，尚未确认完成。')}
        logger.warning('XHS interaction node stopped: %s; domain receipts retained', code)
    latest = runtime_store.get_node(node_id) or {}
    payload = {**payload, 'interaction_version': 1}
    refs = dict(latest.get('side_effect_refs') or {})
    if payload.get('batch_id'):
        refs['xhs_attention_batch_id'] = payload['batch_id']
    good = payload.get('status') == 'completed'
    skipped = payload.get('status') in {'no_pending_interactions', 'interaction_decision_unknown', 'already_running'}
    return NodeExecutionResult(NodeExecutionStatus.SUCCEEDED if good else
                               NodeExecutionStatus.SKIPPED if skipped else NodeExecutionStatus.FAILED,
                               completion_signal=payload.get('status', 'interaction_incomplete'),
                               summary=project(payload), payload=payload, side_effect_refs=refs,
                               error='' if good or payload.get('status') == 'no_pending_interactions'
                               else payload.get('failure_code') or payload.get('status', 'interaction_incomplete'),
                               retry_safe=False, audit_model='xhs_interaction_domain')


def summary(nodes):
    from xhs_interactions.context import brief
    return '\n'.join(brief(row.get('source_payload') or {}, include_feeling=False, reference=False)
                     for row in nodes) or '没有新互动材料或回复。'


def recover_idle_run(runner, run):
    """Close only the runtime attempt; resumable domain stages stay discoverable."""
    from .runtime_models import SettlementReason
    for activity in runner.store.list_activities(run['run_id']):
        if activity['state'] in {'completed', 'interrupted', 'aborted'}:
            continue
        for node in runner.store.list_nodes(activity['activity_id']):
            if node['state'] not in {'completed', 'aborted', 'failed'}:
                payload = recover_node(runner.store, node)
                runner.controller.complete_node_review(node['node_id'], reflection=payload.get('reflection', ''),
                    continue_activity=False, abort_reason='process_exit',
                    execution_failed=payload.get('status') != 'completed')
        if runner.share_adapter:
            runner.share_adapter.prepare_activity_event(activity['activity_id'])
        runner.controller.settle_activity(activity['activity_id'], SettlementReason.USER_INTERRUPT,
            summary=summary(runner.store.list_nodes(activity['activity_id'])), share_decision=False)
