"""Durable, content-free day-end failures and verified acknowledgement."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
import threading
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCK = threading.RLock()
INSTANCE = uuid.uuid4().hex
LABELS = {'self': '自我书', 'interest': '兴趣爱好', 'world': '世界书', 'other': '他者书',
          'brief': '认知摘要', 'source_preparation': '认知原料准备', 'memory_v2': 'Memory V2',
          'diary_generation': '日记生成', 'diary_backfill': '日记补全',
          'daily_aggregation': '身体聚合', 'social_feed_summary': '朋友圈收尾',
          'unified_analysis': '认知整理', 'habit': '习惯复核'}
REASONS = {'invalid_references': '候选的来源引用缺失或无法定位；需要复核引用。',
           'output_truncated': '模型输出达到长度上限，结构化结果未完成。',
           'invalid_json': '模型返回无法解析成 JSON。', 'request_timeout': '模型请求超时。',
           'source_preparation_failed': '原料准备失败，整理尚未开始。',
           'call_failed': '整理调用未完成，保留原料与回执等待恢复。',
           'request_connection_failed': '模型线路连接中断，未取得完整返回；原任务保留待恢复。',
           'local_storage_permission': '本地文件操作被拒绝；已保存的模型返回保留，恢复时优先复用。',
           'brief_refresh_failed': '认知摘要刷新未完成；已完成的各路整理保留，重试可复用。',
           'revision_conflict': '整理期间词条版本变化，等待按最新版本重试。',
           'interrupted': '整理时进程退出或任务被终止。',
           'task_failed': '任务未完成，需要核查日结回执。',
           'candidate_review': '有效候选已处理，仍有候选引用复核未通过。',
           'habit_review_pending': '本日习惯复核仍有待处理项；已完成的认知整理保留。',
           'topic_annotation_review': '正文已完成；附加主题分类未通过校验，已隔离，等待复核。',
           'validation_rejected': '模型候选未通过来源或结构校验，等待复核。',
           'automatic_retry_exhausted': '该日自动重试次数已用尽，保留回执等待恢复。',
           'staging_error': '原有记忆结果保留；历史来源更正尚未同步完成，等待恢复受影响的部分。'}
REASONS.update({
    'book_no_changes_object': '模型返回了普通文字，未交可写入的词条。',
    'book_changes_pending': '本次认知书有词条待核对。',
    'brief_themes_pending': '认知简版还有主题待处理。',
    'memory_encoding_failed': '当日记忆编码尚未完成；已成功批次保留，等待从失败处恢复。',
    'memory_continuation_pending': '当天日结已完成；跨日事件关联尚待处理，不重新生成当天记忆。',
    'memory_scene_pending': '事件日结已完成；派生场景整理尚待恢复。',
    'memory_maintenance_failed': '记忆维护尚未完成，需按具体失败回执核查。',
    'legacy_source_material_unresolved': '旧材料与已完成来源清单不一致；已暂停自动重建，等待人工核验。',
})
STAGES = {'encode': '批次编码', 'commit': '事件写入', 'projection': '线程投影',
          'promotion': '正式提交', 'manifest': '修复清单复核', 'replacement': '事件替代',
          'copy': '临时副本准备', 'replan': '来源重新核验'}
REASONS.update({
    'proposal_container_invalid': '认知提取返回的 proposals 列表缺失或结构无效。',
    'world_review_structure': '事实审核返回的 reviews 列表结构无效。',
    'brief_projection_structure': '认知简版候选的身份或领域结构无效。',
    'brief_projection_no_valid_points': '认知简版候选均未通过来源或时间校验，保留仍有效的旧版。',
    'review_structure': '认知简版审核结果结构无效。',
    'review_rejection_structure': '认知简版拒绝项缺少有效说明。',
    'review_coverage': '认知简版审核遗漏或重复了候选编号。',
    'selection_check_coverage': '认知简版逐项核验未完整覆盖观点候选。',
    'review_check_fields': '认知简版逐项核验缺少明确判断。',
    'review_resident_kind': '认知简版审核未判断观点是否适合常驻。',
    'review_context_receipt': '认知简版上下文疑点缺少依据。',
    'review_context_kind': '认知简版上下文疑点分类无效。',
    'review_context_quote': '认知简版疑点引用无法在自身原文中定位。',
    'review_missing_qualifier': '认知简版声称遗漏的限定已经在选段内。',
    'review_fragment_quote': '认知简版断裂或指代疑点未绑定选段原文。',
    'review_rejection_reason': '认知简版上下文疑点缺少对应拒绝说明。',
    'output_result_unknown': '上次调用中断，尚未取得可恢复的输出，需核查结果。',
    'output_retry_exhausted': '本阶段调用预算已用尽，已保留检查点。',
})
ACTOR_REASONS = {'k_actor_evidence_missing': '候选归属于 AI，但所引来源未通过 AI 行动证据校验。',
                 'human_actor_evidence_missing': '候选归属于人类伙伴，但所引来源未通过人类伙伴行动证据校验。'}


def path():
    return ROOT / 'data' / 'day_end_issues.json'


def read():
    if not path().exists():
        return {'tasks': {}, 'issues': {}}
    return json.loads(path().read_text('utf-8'))


def write(state):
    from cognition.books import atomic_text
    atomic_text(path(), json.dumps(state, ensure_ascii=False, indent=2))


def key(date, lane):
    return hashlib.sha256((date + ':' + lane).encode()).hexdigest()[:24]


def record_task(date, lane, status, message='', failure_stage=''):
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date or '') or lane not in LABELS:
        return
    with LOCK:
        state = read()
        code = 'interrupted' if '终止' in message else 'task_failed'
        state['tasks'][key(date, lane)] = {'date': date, 'lane': lane,
            'status': status, 'code': code, 'instance': INSTANCE,
            'failure_stage': failure_stage if failure_stage in {'cognition', 'auxiliary'} else '',
            'updated_at': datetime.now().astimezone().isoformat()}
        write(state)


def observed_tasks(state):
    observed = {}
    for item in state['tasks'].values():
        if item['status'] == 'error':
            observed[key(item['date'], item['lane'])] = item
        elif item['status'] == 'running':
            if item.get('instance') != INSTANCE:
                observed[key(item['date'], item['lane'])] = {**item, 'code': 'interrupted'}
            else:
                old = state['issues'].get(key(item['date'], item['lane']))
                if old and not old.get('resolved'):
                    observed[key(item['date'], item['lane'])] = {k: old[k] for k in ('date', 'lane', 'code', 'updated_at')}
    from day_end_issue_evidence import social_completion
    for iid, item in list(observed.items()):
        if item['lane'] == 'social_feed_summary':
            completion = social_completion(ROOT, item['date'])
            if completion:
                # Keep the failed task receipt; completion is a separate durable fact.
                old = state['issues'].get(iid)
                if old is None:
                    revision = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()[:24]
                    old = state['issues'][iid] = {**item, 'id': iid, 'revision': revision,
                                                  'resolved': True, 'acknowledged': False}
                old['resolved_by'] = completion
                observed.pop(iid)
    # Latest root receipt for each date is authoritative over earlier attempts.
    roots = {}
    roots_by_id = {}
    for p in (ROOT / 'data/cognition_maintenance/daily_runs').glob('*.json'):
        d = json.loads(p.read_text('utf-8'))
        date = d.get('source_date', '')
        root_id = d.get('id') or p.stem
        roots_by_id[root_id] = d
        if date not in roots or p.stat().st_mtime_ns > roots[date][0]:
            roots[date] = (p.stat().st_mtime_ns, d, root_id)
    latest_brief_date = max((date for date, (_, d, _) in roots.items() if d.get('brief', {}).get('source_revision')), default='')
    for date, (_, d, root_id) in roots.items():
        from day_end_issue_evidence import habit_observation
        habit_key = key(date, 'habit')
        prior_habit = state['issues'].get(habit_key)
        habit_root, habit_root_id = d, root_id
        if prior_habit and not prior_habit.get('resolved') and prior_habit.get('root_id'):
            habit_root_id = prior_habit['root_id']
            habit_root = roots_by_id.get(habit_root_id, {})
            if habit_root.get('source_date') != date:
                habit_root = {}
        habit_item = habit_observation(date, habit_root, habit_root_id, prior_habit)
        if habit_item:
            observed[habit_key] = habit_item
        tracked = state['tasks'].get(key(date, 'unified_analysis'), {})
        if tracked.get('failure_stage') == 'cognition':
            observed.pop(key(date, 'unified_analysis'), None)
        from cognition import maintenance
        interrupted = d.get('status') == 'running' and d.get('instance') != maintenance._instance
        for lane, status in d.get('lanes', {}).items():
            if lane not in LABELS:
                continue
            observed.pop(key(date, lane), None)
            if status in {'error', 'interrupted'}:
                code = d.get('lane_errors', {}).get(lane, {}).get('code', 'task_failed')
                if code not in REASONS:
                    code = 'validation_rejected'
                candidate = {'date': date, 'lane': lane, 'code': code,
                             'updated_at': d.get('completed_at') or d.get('started_at', '')}
                if d.get('book_contract') in {'three-book-digestion-v1', 'four-book-digestion-v1'} and lane in {'self', 'interest'}:
                    candidate['shared_book_root'] = d['id']
                iid = key(date, lane)
                old = state['issues'].get(iid)
                revision = hashlib.sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest()[:24]
                if old and old.get('acknowledged') is True:
                    if old.get('resolved') is True and old.get('updated_at') == candidate['updated_at']:
                        continue
                    if old.get('resolved') is False and old.get('revision') == revision:
                        observed[iid] = candidate
                        continue
                from cognition.completion_evidence import find_completion
                try:
                    completion = find_completion(d, lane, ROOT)
                except (OSError, ValueError, KeyError, TypeError):
                    # Unreadable authority is not proof of recovery. Keep the
                    # existing error visible while other lanes remain usable.
                    completion = None
                if completion:
                    if old:
                        old['resolved_by'] = completion
                    continue
                observed[iid] = candidate
            elif status == 'completed_with_rejections' and lane == 'brief' and date == latest_brief_date:
                from day_end_issue_evidence import pending_brief_count
                count = pending_brief_count(ROOT, d['brief'])
                if count:
                    observed[key(date, lane)] = {'date': date, 'lane': lane, 'code': 'brief_themes_pending',
                        'updated_at': d.get('completed_at', ''), 'detail_reason': f'认知简版还有 {count} 个主题待处理。'}
            elif status == 'completed_with_rejections' and d.get('lane_results', {}).get(lane, {}).get('pending_changes'):
                receipt = d['lane_results'][lane]
                details = [f"第 {x['index']} 条：{x['reason']}" if 'index' in x else x['reason']
                           for x in receipt['pending_changes']]
                item = {'date': date, 'lane': lane, 'code': 'book_changes_pending',
                        'updated_at': d.get('completed_at', ''),
                        'detail_reason': f"已采用 {receipt['accepted_change_count']} 条。待处理：" + '；'.join(details)}
                if lane in {'self', 'interest'}:
                    item['shared_book_root'] = root_id
                observed[key(date, lane)] = item
            elif status == 'completed_with_rejections' and lane in {'self', 'interest'}:
                detail = d.get('lane_reference_diagnostics', {}).get(lane, [])
                locations = [{'index': x['index'], 'source_count': x['source_count']}
                             for x in detail if isinstance(x, dict)
                             and type(x.get('index')) is int and type(x.get('source_count')) is int]
                rejection = d.get('lane_rejections', {}).get(lane, {})
                topic_only = (rejection.get('topic_annotation_count', 0) > 0
                              and rejection.get('proposal_count', 0) == 0
                              and rejection.get('review_count', 0) == 0 and not detail)
                observed[key(date, lane)] = {'date': date, 'lane': lane,
                                           'code': 'topic_annotation_review' if topic_only else 'candidate_review',
                                           'locations': locations,
                                           'updated_at': d.get('completed_at', '')}
            elif status in {'pending', 'running', 'not_started'}:
                old = state['issues'].get(key(date, lane))
                if interrupted and status in {'pending', 'running'}:
                    observed[key(date, lane)] = {'date': date, 'lane': lane, 'code': 'interrupted',
                                                'updated_at': d.get('started_at', '')}
                elif old and not old.get('resolved'):
                    observed[key(date, lane)] = {k: old[k] for k in ('date', 'lane', 'code', 'updated_at')}
        if d.get('failure_stage') == 'source_preparation':
            observed[key(date, 'source_preparation')] = {'date': date, 'lane': 'source_preparation',
                'code': 'source_preparation_failed', 'updated_at': d.get('completed_at', '')}
    for iid, old in state['issues'].items():
        if old['lane'] == 'habit' and not old.get('resolved') and old['date'] not in roots:
            observed[iid] = {k: v for k, v in old.items()
                             if k not in {'id', 'revision', 'resolved', 'acknowledged', 'resolved_by'}}
    from memory_v2.online_ingest import configuration_from_environment
    from memory_v2.online_recovery import OnlineRetryReceipts, MAX_AUTOMATIC_ATTEMPTS
    config = configuration_from_environment()
    if config:
        receipts = OnlineRetryReceipts(config.memory_db_path)._read()
        for date, d in receipts.items():
            recovery = d.get('operator_recovery', {})
            if d.get('status') == 'deferred' and recovery.get('resolved_failure') is True:
                # Explicit recovery closed the failed stage; ordinary queued
                # candidates remain paused and are not a failed day summary.
                iid = key(date, 'memory_v2')
                observed.pop(iid, None)
                if iid in state['issues']:
                    state['issues'][iid]['resolved_by'] = {
                        'source': 'memory_explicit_stage_recovery', 'source_date': date,
                        'receipt': recovery.get('receipt'), 'remaining_work': 'continuation_queue'}
                continue
            if d.get('status') == 'attempting':
                old = state['issues'].get(key(date, 'memory_v2'))
                if old and not old.get('resolved'):
                    observed[key(date, 'memory_v2')] = {
                        k: old[k] for k in ('date', 'lane', 'code', 'updated_at')}
                continue
            if d.get('status') != 'error':
                continue
            failure = str(d.get('source_error') or d.get('error_code', ''))
            code = ('memory_encoding_failed' if failure.startswith(('batch_encoding_error', 'formal_box_')) else
                    'memory_continuation_pending' if failure.startswith('continuation_') else
                    'memory_scene_pending' if failure.startswith('scene_reconstruction_') else
                    'staging_error' if failure.startswith('staging_error') else
                    'legacy_source_material_unresolved' if failure == 'legacy_source_material_unresolved' else
                    'memory_maintenance_failed')
            observed[key(date, 'memory_v2')] = {'date': date, 'lane': 'memory_v2', 'code': code,
                'updated_at': datetime.fromtimestamp(d.get('last_attempt_at', 0)).astimezone().isoformat()}
            item = observed[key(date, 'memory_v2')]
            if str(d.get('error_code', '')).startswith('continuation_'):
                item['detail_reason'] = '正式日结已完成，历史事件续接分页尚未完成；此任务不重新生成当天日结。'
                if d.get('continuation_diagnostics', {}).get('status') == 'contract_error':
                    item['detail_reason'] += ' 续接判断的输出合同未通过，请核对分页合同回执。'
            if str(d.get('error_code', '')).startswith('scene_reconstruction_'):
                item['detail_reason'] = '事件日结已完成，派生场景整理尚未完成，需要恢复场景复核。'
                scene_code = d.get('scene_diagnostics', {}).get('error_code')
                from memory_v2.scene_regrouping_output import FORMAT_CODES
                if scene_code in FORMAT_CODES:
                    item['detail_reason'] += (' 场景摘要超过约定字符预算。' if scene_code == 'scene_regroup_summary_budget'
                                             else ' 场景重组的片段覆盖或输出结构未通过校验。')
            phase = d.get('repair_diagnostics', {}).get('failure_phase')
            if phase in STAGES:
                item['detail_reason'] = '失败阶段：' + STAGES[phase] + '。'
            diagnostics = d.get('encoding_diagnostics') or []
            if diagnostics:
                last = diagnostics[-1]
                number, actor = last.get('batch_number'), last.get('error_code')
                if last.get('kind') == 'formal_box':
                    from memory_v2.formal_box_diagnostics import failure_description
                    item['detail_reason'] = failure_description(last)
                elif type(number) is int and number > 0 and actor in ACTOR_REASONS:
                    item['detail_reason'] = f'第 {number} 批：' + ACTOR_REASONS[actor]
                elif type(number) is int and number > 0 and last.get('contract_check') == 'aspect_types':
                    item['detail_reason'] = f'第 {number} 批：事件的次要分类无效或重复，需要复核分类及其来源。'
                elif type(number) is int and number > 0 and last.get('contract_check') == 'episode_fields':
                    item['detail_reason'] = f'第 {number} 批：模型输出缺少事件必填字段，严格校验未通过。'
                elif type(number) is int and number > 0 and last.get('contract_check') == 'behavior_source_role':
                    item['detail_reason'] = f'第 {number} 批：行为统计引用了不符合说话人或来源范围的材料。'
                elif type(number) is int and number > 0:
                    item['detail_reason'] = f'第 {number} 批：编码输出未通过校验，具体原因以原回执为准。'
            if d.get('attempt_count', 0) >= MAX_AUTOMATIC_ATTEMPTS:
                item['detail_reason'] = (item.get('detail_reason', '') + ' 该任务自动重试次数已用尽。').strip()
        # Absence of a retry file is not a completion receipt. Verify coverage
        # before retiring a previously observed memory failure.
        from memory_v2.conversation_source import ConversationSource
        from memory_v2.scene_planner import planner_for_ingest
        from memory_v2.day_source_coverage import inspect_day_source_coverage
        from memory_v2.day_repair import day_authority_digest
        source = ConversationSource(config.authority_db_path, canonical_sessions_only=True)
        planner = planner_for_ingest(source, memory_db_path=config.memory_db_path)
        for iid, old in state['issues'].items():
            if old['lane'] != 'memory_v2' or old.get('resolved') or iid in observed:
                continue
            day = planner.plan_active_date(old['date'])
            coverage = inspect_day_source_coverage(config.memory_db_path, day,
                source_namespace=planner.config.source_namespace, authority_digest=day_authority_digest(day))
            with closing(sqlite3.connect(Path(config.memory_db_path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
                settled = db.execute('SELECT 1 FROM day_settlements WHERE active_date=? AND source_namespace=? LIMIT 1',
                                     (old['date'], planner.config.source_namespace)).fetchone() is not None
            if coverage.source_changed or not (coverage.zero_event_complete or coverage.repaired_complete or settled):
                observed[iid] = {k: old[k] for k in ('date', 'lane', 'code', 'updated_at')}
    return observed


def listing():
    with LOCK:
        state = read()
        before = json.dumps(state['issues'], sort_keys=True)
        observed = observed_tasks(state)
        for iid, item in observed.items():
            old = state['issues'].get(iid, {})
            revision = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()[:24]
            state['issues'][iid] = {**item, 'id': iid, 'revision': revision,
                'resolved': False, 'acknowledged': old.get('acknowledged', False) if old.get('revision') == revision else False}
        for iid, item in state['issues'].items():
            if iid not in observed:
                item['resolved'] = True
        if json.dumps(state['issues'], sort_keys=True) != before:
            write(state)
        items = []
        for item in state['issues'].values():
            if item.get('acknowledged'):
                continue
            lane, code = item['lane'], item['code']
            items.append({**item, 'label': LABELS.get(lane, '日总结'),
                          'reason': REASONS.get(code, REASONS['task_failed'])})
        from day_end_issue_groups import group_habit_reminders, group_book_failures
        from day_end_issue_retry import retry_policy
        items = group_book_failures(group_habit_reminders(items))
        items = [{**item, **retry_policy(item)} for item in items]
        return {'issues': sorted(items, key=lambda i: (i['date'], i['label']), reverse=True),
                'unresolved_count': sum(not i['resolved'] for i in items)}


def acknowledge(iid, revision):
    with LOCK:
        listing()  # Recheck live authority before removing any reminder.
        state = read()
        item = state['issues'].get(iid)
        if not item or not item['resolved'] or item['revision'] != revision:
            return False
        item['acknowledged'] = True
        write(state)
        return True
