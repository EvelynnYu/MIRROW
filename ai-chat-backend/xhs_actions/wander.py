"""Xiaohongshu node execution; Wander owns scheduling and AI's reviews."""
import inspect
from wander_manager.event_types import EventType
from wander_manager.node_execution_adapter import NodeExecutionResult, NodeExecutionStatus
from wander_manager.xhs_readable_post import post_content_keys

_XHS_SKIP_STATUSES = frozenset({
    "adb_unavailable",
    "adb_unauthorized",
    "ambiguous_devices",
    "device_disconnected",
    "battery_low",
    "battery_unavailable",
    "consent_required",
    "login_required",
    "verification_required",
    "risk_detected",
    "popup_detected",
    "vision_unavailable",
    "profile_end_observed",
    "profile_listing_stalled",
    "profile_listing_changed", "profile_listing_ambiguous", "profile_cursor_ambiguous",
    "profile_page_budget",
    # These are truthful exhaustion states on the dedicated phone.  There is
    # no new material to read, but the bounded browse node itself completed
    # naturally; recording them as FAILED caused the planner to hammer the
    # same empty feed again.
    "no_feed_cards",
    "no_new_feed_cards",
    "no_readable_image_posts",
    "no_public_cards",
})

async def read_node(store, activity, handler, seen_nodes, decision_context, *, node_id=''):
    activity_id = activity['activity_id']
    event_type = EventType.BROWSE_XIAOHONGSHU
    excluded = {
        item["source_payload"].get("source_id")
        for item in seen_nodes
        if item["source_payload"].get("source_id")
    }
    excluded_content = {
        key
        for item in seen_nodes
        for key in post_content_keys(item.get("source_payload"))
    }
    fetch_kwargs = {
        "exclude_ids": excluded,
        "activity_reason": str(activity.get("reason") or ""),
    }
    try:
        fetch_params = inspect.signature(handler.fetch_one_post).parameters
        if "exclude_content_keys" in fetch_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in fetch_params.values()
        ):
            fetch_kwargs["exclude_content_keys"] = excluded_content
    except (TypeError, ValueError):
        pass
    from wander_manager.xhs_request import compile_task, latest_cursor, resolve_profile_resume
    from wander_manager.runtime_models import WanderRun, RunState
    run_record = store.get_run(activity['run_id'])
    snapshot = dict(run_record.get('context_snapshot') or {})
    tasks = dict(snapshot.get('phone_tasks') or {})
    task_record = tasks.get(activity_id)
    if task_record is None:
        from wander_manager.xhs_request import TASK_ERRORS
        from wander_manager.context_projection import activity_history_scope
        try:
            from wander_manager.xhs_request import validate_task
            chosen = (snapshot.get('planned_xhs_tasks') or {}).get(activity_id)
            correction = ''
            if chosen is not None:
                try:
                    spec = validate_task(chosen)
                except ValueError as exc:
                    from wander_manager import node_retry
                    correction = TASK_ERRORS[str(exc)]
                    if not node_retry.take('选择小红书浏览目标', correction):
                        raise
            if chosen is None or correction:
                spec = await compile_task(str(activity.get('reason') or '浏览首页推荐'),
                    context=decision_context, history_scope=activity_history_scope(store, activity),
                    **({'correction': correction} if correction else {}),
                    route_inbox=bool(node_id and run_record.get('trigger_reason') != 'chat_tool'))
        except ValueError as exc:
            code = str(exc)
            if code not in TASK_ERRORS:
                raise
            return NodeExecutionResult(NodeExecutionStatus.FAILED, summary=TASK_ERRORS[code],
                error=code, payload={'status':code,'failure_stage':'task_compilation',
                                    'failure_reason':TASK_ERRORS[code]},
                audit_input={'event_type':event_type.value,'failure_stage':'task_compilation'},
                retry_safe=False)
        if spec['operation'] == 'received_interaction':
            if not store.route_xhs_inbox(activity_id, node_id):
                return NodeExecutionResult(NodeExecutionStatus.SKIPPED, summary='这次活动已经改变，未打开通知。',
                    error='activity_changed', retry_safe=False)
            return await social_node(EventType.CHECK_XIAOHONGSHU_INTERACTIONS, store,
                                     store.get_activity(activity_id), node_id, decision_context)
        initial_cursor, parent_run = {}, None
        if spec['operation'] == 'continue':
            try:
                parent_run, parent_activity, spec, initial_cursor = resolve_profile_resume(
                    store, run_record['session_id'], spec['task_id'])
                if parent_run['state'] not in {'completed', 'aborted', 'interrupted'}:
                    raise ValueError('task_in_progress')
            except ValueError as exc:
                return NodeExecutionResult(NodeExecutionStatus.SKIPPED,
                    summary=f'小红书续读未执行：{exc}', payload={'status': str(exc)}, error=str(exc))
        task_record = {'version': 1, 'spec': spec, 'initial_cursor': initial_cursor,
                       **({'resumed_from': parent_run['run_id']} if parent_run else {})}
        tasks[activity_id] = task_record
        snapshot['phone_tasks'] = tasks
        frozen_run = WanderRun(**{**run_record, 'state': RunState(run_record['state']),
                                  'context_snapshot': snapshot})
        store.save_run(frozen_run)
        if parent_run:
            parent_run['context_snapshot'].setdefault('phone_task_successors', {})[
                parent_activity['activity_id']] = activity_id
            store.save_run(WanderRun(**{**parent_run, 'state': RunState(parent_run['state'])}))
    fetch_kwargs['task'] = task_record['spec']
    fetch_kwargs['cursor'] = latest_cursor(seen_nodes, task_record.get('initial_cursor'))
    if ((task_record['spec']['scope'] == 'latest' or
         task_record.get('resumed_from') and task_record['spec']['scope'] == 'count') and
            fetch_kwargs['cursor'].get('read_count', 0) >= task_record['spec']['goal_count']):
        return NodeExecutionResult(NodeExecutionStatus.SKIPPED, summary='主页任务已达到累计目标',
            payload={'status': 'profile_goal_reached'}, error='profile_goal_reached')
    from xhs_interactions.unread import collect_on_visit, watch_visit
    pages = []
    with watch_visit() as visit:
        payload = await handler.fetch_one_post(**fetch_kwargs, frames_out=pages)
        if payload and payload.get('status') == 'success' and visit.get('notice'):
            # One check per reading activity. Never interrupt a post halfway through.
            earlier = next((n for n in seen_nodes if (n.get('source_payload') or {}).get('unread_checked')), None)
            if not earlier:
                payload['unread_notice'] = await collect_on_visit(run_record['session_id'], visit)
                payload['unread_checked'] = True
    status = str(payload.get("status") or "") if payload else ""
    audit = payload.pop("agent_audit", {}) if isinstance(payload, dict) else {}
    calls = (audit.get("calls") or []) if isinstance(audit, dict) else []
    from wander_manager.xhs_readable_post import OPEN_ERRORS
    if status in _XHS_SKIP_STATUSES:
        execution_mode = str((payload or {}).get("execution_mode") or "dedicated_device_direct")
        return NodeExecutionResult(
            NodeExecutionStatus.SKIPPED,
            summary=OPEN_ERRORS.get(status) or f"小红书真机节点跳过：{status or '能力不可用'}",
            payload=payload or {}, error=status, audit_model=(calls[-1].get("model") if calls else "adb"),
            audit_input={"activity_reason": activity.get("reason") or "",
                         "event_type": event_type.value,
                         "execution_mode": execution_mode},
            audit_raw_output=calls or [],
        )
    source_id = str(payload.get("source_id") or "") if payload else ""
    duplicate_content = bool(status == "success" and excluded_content and (post_content_keys(payload) & excluded_content))
    if status == "success" and ((source_id and source_id in excluded) or duplicate_content):
        # The handler is expected to honor the exclusion set. Keep the runtime
        # honest when the same content appears again with changed metrics/bounds:
        # for multi-post search/feed reads, emit a clean exhaustion skip instead
        # of recording duplicate posts or forwarding duplicate frames.
        err = "no_new_feed_cards" if (duplicate_content and not (source_id and source_id in excluded)) else "duplicate_source_id"
        return NodeExecutionResult(
            NodeExecutionStatus.SKIPPED if err == "no_new_feed_cards" else NodeExecutionStatus.FAILED,
            summary="列表页可见卡片均为本批已读帖子" if err == "no_new_feed_cards" else "小红书浏览命中了已读帖子",
            payload={**(payload or {}), "status": err} if err == "no_new_feed_cards" else (payload or {}),
            error=err,
            retry_safe=False,
            audit_model=(calls[-1].get("model") if calls else "adb"),
            audit_input={"activity_reason": activity.get("reason") or "",
                         "event_type": event_type.value},
            audit_raw_output=calls,
        )
    valid = bool(payload and status == "success" and payload.get("source_id")
                 and payload.get("content_summary"))
    title = payload.get("title") if payload else ""
    return NodeExecutionResult(
        NodeExecutionStatus.SUCCEEDED if valid else NodeExecutionStatus.FAILED,
        completion_signal="node_material_ready" if valid else "",
        summary=(f"浏览小红书内容「{title or payload.get('query', '未知')}」" + payload.get("unread_notice", "")
                 if valid else OPEN_ERRORS.get(status, "小红书浏览未取得可靠内容")),
        payload=payload or {}, error="" if valid else status or "missing_required_material",
        retry_safe=False,
        audit_model=(calls[-1].get("model") if calls else "adb"),
        audit_input={"activity_reason": activity.get("reason") or "",
                     "event_type": event_type.value,
                     "execution_mode": str(payload.get("execution_mode") or "dedicated_device_direct")},
        audit_raw_output=calls,
        audit_reasoning=[item.get("reasoning", "") for item in calls],
        audit_usage={"calls": [item.get("usage", {}) for item in calls]},
        gallery_pages=pages if valid else [],
    )



async def social_node(event_type, store, activity, node_id, decision_context):
    if event_type == EventType.XHS_DIRECT_MESSAGES:
        from .dm_tool import attend, ReplyStopped
        from xhs_interactions.blocked import BLOCKED_REASONS
        from xhs_interactions.service import InteractionBlocked
        try:
            report = await attend(decision_context)
        except ReplyStopped as exc:
            return NodeExecutionResult(NodeExecutionStatus.FAILED, summary=str(exc), error=exc.code,
                                       payload={'summary':str(exc), 'failure_reason':str(exc)}, retry_safe=False)
        except (InteractionBlocked, ValueError) as exc:
            if str(exc) not in BLOCKED_REASONS:
                raise
            reason = BLOCKED_REASONS[str(exc)]
            return NodeExecutionResult(NodeExecutionStatus.FAILED, summary=reason, error=str(exc),
                                       payload={'summary':reason, 'failure_reason':reason}, retry_safe=False)
        return NodeExecutionResult(NodeExecutionStatus.SUCCEEDED, summary=report,
                                   payload={'summary':report}, retry_safe=False,
                                   completion_signal='dm_checked')
    if event_type == EventType.CHECK_XIAOHONGSHU_INTERACTIONS:
        from wander_manager.xhs_interaction_runtime import execute_node
        return await execute_node(store, activity, node_id, decision_context)
    from xhs_publish.autonomy import compose
    from xhs_publish.service import experience
    payload = await compose(store, activity, decision_context, node_id=node_id)
    publication = payload.get('xhs_publication') or {}
    good = publication.get('status') in {'published', 'previewed'} or payload.get('status') == 'composition_finished'
    result = NodeExecutionResult(
        NodeExecutionStatus.SUCCEEDED if good else NodeExecutionStatus.FAILED,
        completion_signal=publication.get('status') or payload.get('status', 'publication_incomplete'),
        summary=experience(publication) or '本次小红书创作结束，未发布。',
        payload=payload, retry_safe=False,
        side_effect_refs={'publication_task_id': publication.get('task_id','')},
        error='' if good else publication.get('error') or payload.get('status','publication_incomplete'),
        audit_model='xhs_publication',
    )
    return result
