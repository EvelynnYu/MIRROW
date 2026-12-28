"""Same AI, source-backed rooms, bounded visits; creation runs asynchronously."""
from __future__ import annotations
import asyncio
import base64
import json
import mimetypes
from pathlib import Path
from .service import IMPORTANT, get_service
_visiting = False

def available():
    from .invitation import busy
    from .residency_store import records, ACTIVE
    service = get_service()
    return not _visiting and (not busy()) and service.store.settings()['enabled'] and (not any((row['state'] in ACTIVE for row in records(service))))

def facts(audience='k'):
    service = get_service()
    state = service.snapshot(audience=audience)
    from .cabinet import summary as cabinet_summary, recent_opens
    rows = [{key: row.get(key) for key in ('id', 'title', 'visibility', 'state', 'position', 'revision', 'plan_version', 'confirmed_version', 'tokens', 'token_cap', 'budget_summary', 'reason', 'waiting_reasons', 'quality_summary', 'review_ready', 'lightweight_ready', 'review_progress')} for row in state['jobs'][:20]]
    pending = []
    from .presentation import facts as delivery_facts
    for row in rows:
        if audience != 'public' or row.get('visibility') == 'public':
            row['actual_delivery'] = delivery_facts(service, row['id'])
    for item in service.store.pending_events(kinds=IMPORTANT):
        if item['kind'] in IMPORTANT:
            raw = item['body']
            if audience == 'public' and item['job_id']:
                from .privacy import public_card
                raw = public_card(service.store.job(item['job_id'], include_deleted=True), item)
            body = {key: value[:600] if isinstance(value, str) else value[:10] if isinstance(value, list) else value for key, value in raw.items()}
            pending.append({'receipt_id': item['id'], 'job_id': item['job_id'], 'kind': item['kind'], 'created_at': item['created_at'], 'fact_excerpt': body})
            if len(pending) == 20:
                break
    from .visit_observation import since_last_visit
    from .wander_entries import describe
    entries = describe(service, audience=audience)
    from .collection_inventory import inventory
    visible_ids = {row['id'] for row in rows}
    needs_k = [{key: row[key] for key in ('job_id', 'state', 'revision', 'pending_k_action')} for row in entries['ongoing_jobs'] if row['job_id'] in visible_ids and row['waiting_for'] == 'k']
    needs_k.extend(entries['pending_dispositions'])
    from .residency_store import status as collaboration_status
    return {'source': '工作坊本地工单记录与执行器最近一次额度回执', 'since_last_visit': since_last_visit(service), 'snapshot_scope': '当前未归档工单前20单、前20条未读重要回执；AI已验收的accepted工单已归档，完整作品与原房间可通过作品柜查询', 'lifecycle': {'accepted': 'AI已验收，已收进作品柜历史；不是仅接收需求或等待制作', 'archive_source': '当前工单state；归档不依赖人类伙伴参观，也不改变作品逐文件的验收与查看记录'}, 'wander_entries': entries, 'private_collections': inventory(service.store, audience=audience), 'collaboration': collaboration_status(service), 'creative_options': [{key: row[key] for key in ('id', 'title', 'description', 'output')} for row in state['creative_templates']], 'total_jobs': state['total_jobs'], 'jobs': rows, 'quota': state['quota'], 'current_job_id': state['current_job_id'], 'cabinet': {**cabinet_summary(service.store), 'archived_jobs_count': state['archived_jobs_count'], 'recent_opens': recent_opens(service.store, hours=48, limit=5)}, 'attention': {'scope': '上述前20单的当前状态，以及前20份已验收但尚未选择分享/收藏的作品；未读旧回执另列', 'needs_k': needs_k, 'awaiting_quality_job_ids': [row['id'] for row in rows if row['state'] == 'awaiting_review' and (row.get('review_progress') or {}).get('waiting_for') == 'codex'], 'quality_recovery_job_ids': [row['id'] for row in rows if row['state'] == 'awaiting_review' and (row.get('review_progress') or {}).get('phase') == 'blocked'], 'lightweight_delivery_job_ids': [row['id'] for row in rows if row.get('lightweight_ready')], 'completed_job_ids': [row['id'] for row in rows if row['state'] == 'accepted'], 'unfinished_job_ids': [row['id'] for row in rows if row['state'] not in ('accepted', 'canceled') and (not row.get('lightweight_ready'))]}, 'desktop_activity': state.get('desktop_activity'), 'execution_policy': {'review_enabled': state['settings']['review_enabled'], 'automatic_dispatch_enabled': state['settings']['enabled'], 'budget_limits_enabled': state['settings']['budget_limits_enabled'], 'desktop_idle_only': state['settings']['desktop_idle_only'], 'remaining_floor': state['settings']['remaining_floor'], 'confirmation_and_dispatch_are_separate': True}, 'pending_receipts_scope': '未读的历史通知；发生时间和当时版本保留，当前状态由 jobs 与 current_room.job 给出', 'pending_receipts': pending}

def _slim_quality(row):
    if not isinstance(row, dict):
        return row
    cleaned = {k: v for k, v in row.items() if k not in ('previous_review_id',)}
    body = cleaned.get('body')
    if isinstance(body, dict):
        cleaned['body'] = {
            k: v for k, v in body.items()
            if k not in ('coverage_note', 'basic_checks')
        }
    return cleaned


def _project_room_receipts(receipts, job):
    if not isinstance(receipts, list):
        return receipts
    skip_kinds = {
        'input_delivered', 'source_evidence', 'reply', 'K_received_visual',
        'delivered', 'ready', 'quality_skipped',
    }
    has_brief = bool(isinstance(job, dict) and job.get('brief'))
    has_plan = bool(isinstance(job, dict) and job.get('plan'))
    cur_rev = job.get('revision') if isinstance(job, dict) else None
    browser_indexes = [i for i, r in enumerate(receipts) if isinstance(r, dict) and r.get('kind') == 'browser_checked']
    last_browser = browser_indexes[-1] if browser_indexes else -1
    kept = []
    for i, item in enumerate(receipts):
        if not isinstance(item, dict):
            continue
        kind = item.get('kind')
        if kind in skip_kinds:
            continue
        if kind == 'accepted' and has_brief:
            continue
        if kind == 'plan' and has_plan and (cur_rev is None or (item.get('body') or {}).get('revision') in (None, cur_rev)):
            continue
        if kind == 'browser_checked':
            if i != last_browser:
                continue
            body = item.get('body')
            if isinstance(body, dict) and isinstance(body.get('text'), str) and len(body['text']) > 240:
                item = {**item, 'body': {**body, 'text': body['text'][:240].rstrip() + '…'}}
        kept.append(item)
    return kept[-12:]


def _project_material_for_llm(material):
    """Build a compact LLM view of workshop material without mutating the source snapshot."""
    from copy import deepcopy
    out = deepcopy(material)
    ws = out.get('current_workshop')
    room = out.get('current_room')
    room_job = room.get('job') if isinstance(room, dict) else None
    room_job_id = room_job.get('id') if isinstance(room_job, dict) else None

    if isinstance(ws, dict):
        for k in ('source', 'snapshot_scope', 'lifecycle', 'pending_receipts_scope'):
            ws.pop(k, None)
        for nested, drop_keys in (
            ('since_last_visit', ('source',)),
            ('attention', ('scope',)),
            ('private_collections', ('source', 'scope')),
            ('wander_entries', ('source', 'scope')),
        ):
            if isinstance(ws.get(nested), dict):
                for dk in drop_keys:
                    ws[nested].pop(dk, None)
        entries = ws.get('wander_entries')
        if isinstance(entries, dict) and isinstance(entries.get('private_collections'), dict):
            entries['private_collections'].pop('source', None)
            entries['private_collections'].pop('scope', None)
        if room_job_id and isinstance(ws.get('jobs'), list):
            for job in ws['jobs']:
                if isinstance(job, dict) and job.get('id') == room_job_id:
                    job.pop('actual_delivery', None)

    if isinstance(room, dict):
        room.pop('source', None)
        if 'receipts' in room:
            room['receipts'] = _project_room_receipts(room['receipts'], room_job)
        if isinstance(room.get('artifacts'), list):
            for art in room['artifacts']:
                if isinstance(art, dict) and 'quality' in art:
                    art['quality'] = _slim_quality(art['quality'])

    brief = out.get('delivery_brief')
    if isinstance(brief, dict):
        for k in ('source', 'preview_prepared_by', 'meaning'):
            brief.pop(k, None)
        if isinstance(brief.get('artifacts'), list):
            for art in brief['artifacts']:
                if isinstance(art, dict) and 'quality' in art:
                    art['quality'] = _slim_quality(art['quality'])
        if isinstance(room_job, dict) and room_job.get('revision') == brief.get('revision'):
            for k in ('brief', 'plan', 'artifacts'):
                brief.pop(k, None)

    receipt = out.get('last_action_receipt')
    if isinstance(receipt, dict):
        if brief is not None:
            receipt.pop('delivery_brief', None)
        if isinstance(room, dict) and isinstance(room.get('artifacts'), list) and isinstance(receipt.get('artifact'), dict):
            art_ids = {a.get('id') for a in room['artifacts'] if isinstance(a, dict)}
            if receipt['artifact'].get('id') in art_ids:
                receipt.pop('artifact', None)

    if isinstance(out.get('entry_context'), dict):
        out['entry_context'].pop('source', None)
    if isinstance(out.get('collaboration'), dict):
        out['collaboration'].pop('meaning', None)
    return out


def _focus_stage(material):
    room = material.get('current_room') if isinstance(material, dict) else None
    if not isinstance(room, dict) or not isinstance(room.get('job'), dict):
        return 'browse'
    job = room['job']
    if room.get('pending_decisions'):
        return 'decision'
    if job.get('state') == 'recovery_required':
        return 'recovery'
    if (job.get('state') != 'accepted' and job.get('plan')
            and job.get('confirmed_version') != job.get('plan_version')):
        return 'confirm'
    if job.get('state') == 'awaiting_review' or room.get('disposition_pending'):
        return 'review'
    if job.get('state') in ('queued', 'discussing', 'executing', 'stopping', 'account_paused', 'paused', 'budget_paused'):
        return 'working'
    return 'browse'


def _stage_contract(stage):
    common_vis = '可见性规则：新建默认/保密填 visibility=private；公开填 public。用 finish(disposition=share) 或 share 赠送保密作品时，将一并公开原工单且不可撤回；仅公开不赠言用 publish。'
    common_tail = '通用查询与结束：list / works / room / none（不操作时须输出 {"action":"none"}）。输出严格 JSON：{"action":{...},"visit_control":"continue|end","reply_timing":"wait|later"}，按所选动作只填必要字段；以 current_room.job、current_workshop.jobs 和 last_action_receipt 为准。'
    if stage == 'decision':
        body = (
            '【当前阶段：待答问题（可用动作：answer / message / pause / cancel / list / room / none）】\n'
            '当前房间有工具手提问（pending_decisions），先用 answer 逐题提交：'
            '{"action":"answer","job_id":"当前工单ID","revision":当前版本,"decision_id":"问题组ID","answers":["逐题答复"]}；'
            '如需补充或调整需求用 message，暂停/取消用 pause/cancel，暂不处理选 none。'
        )
        return '\n'.join((body, common_vis, common_tail))
    if stage == 'confirm':
        body = (
            '【当前阶段：方案待确认（可用动作：confirm / message / edit / pause / cancel / list / room / none）】\n'
            '当前房间已有待确认方案（current_room.job.plan），认可即提交：'
            '{"action":"confirm","job_id":"当前工单ID","revision":当前版本,"plan_version":方案版本}；'
            '需调整或补充用 message/edit，暂停/取消用 pause/cancel，暂不处理选 none。'
        )
        return '\n'.join((body, common_vis, common_tail))
    if stage == 'review':
        body = (
            '【当前阶段：成品查看与验收（可用动作：inspect / review / finish / message / craft / publish / list / room / works / none）】\n'
            '当前房间已有交付成品，以 current_room.actual_delivery 与 review_progress 为准：\n'
            '① 查看成品用 inspect：{"action":"inspect","job_id":"当前工单ID","revision":当前版本}（当前版本只有唯一成品时可省略 artifact_id；省略 browser_actions 直接看静态首屏截图，或附最多 16 步对象数组，字段仅限 action、selector、value：click 只填 action 与 selector；fill/expect_text 附字符串 value；press 的 value 取 Enter|Tab|Escape|Space；mood 固定 selector="body" 并将 value 设为虚构心情测试词，非人类伙伴真实心情）。交互复杂需要帮手测试时可主动调用 review。\n'
            '② 看过成品并认可后用 finish：{"action":"finish","job_id":"当前工单ID","revision":当前版本,"disposition":"share|keep","text":"送出时的赠言"}（唯一成品时同样可省略 artifact_id；disposition=share 公开分享到主聊天并附赠言，disposition=keep 保密收藏并移出待办）。需要修改可用 message 或 craft（传 job_id 与 revision）。'
        )
        return '\n'.join((body, common_vis, common_tail))
    if stage == 'recovery':
        body = (
            '【当前阶段：线程现场核对（可用动作：reconcile / pause / cancel / list / room / none）】\n'
            '当前工单处于 recovery_required 现场核对态。仅确认原线程已结束需恢复状态时调用：'
            '{"action":"reconcile","job_id":"当前工单ID","revision":当前版本}；'
            '若原方案已确认，reconcile 后工单会停在 paused (reason=reconciled)，准备继续时下一轮可直接调用 resume 恢复执行；无新操作选 {"action":"none"} 保留现场。'
        )
        return '\n'.join((body, common_vis, common_tail))
    if stage == 'working':
        body = (
            '【当前阶段：排队或制作中（可用动作：message / pause / resume / cancel / publish / craft / create / list / room / works / none）】\n'
            '当前工单正在排队、制作或因条件暂停。当 current_room.job.state 为 paused 且 reason 为 reconciled 或 interrupted（技术核对或中断暂停，非额度/桌面暂停）且准备继续时，调用 {"action":"resume","job_id":"当前工单ID","revision":当前版本} 恢复执行，或用 cancel 取消；额度/桌面暂停仍须等待条件满足或人类伙伴批准，无需重复 resume。有新补充用 message，主动暂停用 pause，也可以新建 craft/create，或不操作并严格输出 {"action":"none"}（不要输出空 action 对象）。'
        )
        return '\n'.join((body, common_vis, common_tail))
    from .requirements import K_BRIEF
    from .creative_templates import guidance
    body = (
        '【工作坊行动指南（可用动作：craft / create / list / room / works / message / none）】\n'
        '两种创作方式：① 简单单文件小作品（HTML 贺卡、票根、小摆件、小工具、小玩具或文字小笺）用 craft 由你亲自提交完整源码（无需排队、不占 Codex 额度）：'
        '{"action":"craft","title":"标题","visibility":"private|public","filename":"index.html","content":"完整单文件源码","summary":"简介","text":"说明"}；'
        '② 复杂多轮工程用 create 交给 Codex：{"action":"create","title":"标题","text":"需求与验收清单","visibility":"private|public"}。\n'
        '旧作升级先用 works 找 job_id、room 读版本，再用 message 或 craft（传 job_id 与当前 revision）推进。'
    )
    return '\n'.join((body, common_vis, common_tail, K_BRIEF, guidance()))


async def build_messages(session_id, material):
    from context_builder import ContextBuilder
    from context_builder.assembly import assemble_messages, context_result_zones
    from shared_state import get_latest_persona_prompt
    from .context_query import query
    persona = get_latest_persona_prompt() or ''
    if not persona.strip() or not session_id:
        raise RuntimeError('K_persona_or_session_unavailable')
    result = await ContextBuilder.build('WORKSHOP_K', persona=persona, session_id=session_id, wander_runtime_text=json.dumps(_project_material_for_llm(material), ensure_ascii=False), user_message='工作坊的当前工单与作品', memory_query=query(material), context_query=query(material), interlocutor_ids=[], _scenario='漫想·小机工作坊')
    messages = []
    for zone, rows in context_result_zones(result).items():
        for row in assemble_messages(**{zone: rows}):
            row['_workshop_zone'] = zone
            messages.append(row)
    if messages:
        messages[-1]['_workshop_stage'] = _focus_stage(material)
    return messages

async def decide(messages, visual_attachment=None, *, execution_contract='', continuous=False):
    from wander_manager.flash_structured import call_flash_json_detailed
    from llm_client import DEEPSEEK_FLASH_API_KEY, DEEPSEEK_API_KEY, DEEPSEEK_FLASH_API_URL, DEEPSEEK_API_URL, DEEPSEEK_FLASH_MODEL
    stage = next((row.get('_workshop_stage') for row in reversed(messages) if isinstance(row, dict) and row.get('_workshop_stage')), 'browse')
    contract = _stage_contract(stage)
    if continuous:
        contract += '\n【持续合作模式】你正在同一轮持续合作中（无需设 reply_timing=wait 占聊天等待，visit_control=end 仅结束当前短段）。新方案返回后确认，review_ready 后亲自查看并由 finish（share 或 keep）做最终处置；若暂遇额度或通路暂停，当前工单与现场保留待续。'
    else:
        contract += '\n提交需求时可选 reply_timing=wait 且 visit_control=continue 短等最多 45 秒；超时则保存进度离开。'
    from open_loops.sidecar import WANDER_OPEN_LOOP_INSTRUCTION
    contract += '\n' + WANDER_OPEN_LOOP_INSTRUCTION
    if execution_contract:
        contract += '\n' + execution_contract
    images = None
    if visual_attachment:
        path = Path(visual_attachment)
        mime = mimetypes.guess_type(path.name)[0]
        images = ['data:' + mime + ';base64,' + base64.b64encode(path.read_bytes()).decode()]
    from wander_manager.request_projection import prepare
    history_end = next((index for index, row in enumerate(messages) if row.get('_workshop_zone') in ('context', 'turn')), len(messages))
    provider_messages, projection = prepare(messages + [{'role': 'user', 'content': contract}], model=DEEPSEEK_FLASH_MODEL, base_url=DEEPSEEK_FLASH_API_URL or DEEPSEEK_API_URL, history_end=max(1, history_end), context_end=len(messages))
    result = await call_flash_json_detailed(provider_messages, image_inputs=images, max_tokens=8192, temperature=0.7, enable_thinking=False, route_label='workshop_k_visit', api_key=DEEPSEEK_FLASH_API_KEY or DEEPSEEK_API_KEY, api_url=DEEPSEEK_FLASH_API_URL or DEEPSEEK_API_URL, model_name=DEEPSEEK_FLASH_MODEL)
    if result.status != 'ok' or not isinstance(result.parsed, dict):
        raise RuntimeError('workshop_K_decision_unavailable')
    return result.parsed

async def visit(activity_id, invocation=None):
    global _visiting
    service = get_service()
    key = 'visit:' + activity_id
    with service.store.db() as db:
        saved = db.execute('SELECT result FROM commands WHERE key=?', (key,)).fetchone()
    if saved:
        return json.loads(saved[0])
    if _visiting:
        return {'status': 'unavailable', 'message': 'AI 的工作坊访问正在进行'}
    _visiting = True
    try:
        from session_manager import get_global_session_manager
        session_id = (invocation or {}).get('session_id') or await get_global_session_manager().get_current_session_id()
        from .visit_material import material as visit_material
        material = visit_material(service, invocation, focus_job_id=(invocation or {}).get('focus_job_id'), room=None)
        prepared = (invocation or {}).get('_initial_preview') or {}
        if prepared:
            material['last_action_receipt'] = prepared
            material['delivery_brief'] = prepared.get('delivery_brief')
        refs = []
        failures = []
        focused_job_id = (invocation or {}).get('focus_job_id')
        from .experience import received, action_result
        experience = {'version': 2, 'received': [], 'actions': []}
        visual = prepared.get('visual_attachment')
        visual_ref = prepared.get('artifact') if visual else None
        for index in range(service.store.settings()['visit_rounds']):
            material['remaining_actions'] = service.store.settings()['visit_rounds'] - index
            if (invocation or {}).get('residency'):
                material['collaboration'] = {'mode': 'continuous', 'focus_job_id': focused_job_id, 'meaning': '本次合作持续到交付处置或明确卡点；本轮只是短回应段，等待时可以聊天'}
            messages = await build_messages(session_id, material)
            from functools import partial
            decider = partial(decide, continuous=True) if (invocation or {}).get('residency') else decide
            if index == 0:
                from .invited_request import decide_first
                choice = await decide_first(decider, messages, visual, invocation)
            else:
                choice = await decider(messages, visual)
            experience['received'].append(received(material))
            if visual_ref:
                service.store.event(visual_ref['job_id'], 'K_received_visual', {'artifact_id': visual_ref['id'], 'revision': visual_ref['revision'], 'source': '本次实际模型图片输入'})
            visual = visual_ref = None
            service.store.acknowledge([row['receipt_id'] for row in material['current_workshop'].get('pending_receipts', [])])
            if choice.get('visit_control') not in ('continue', 'end') or not isinstance(choice.get('action'), dict):
                raise RuntimeError('workshop_K_action_contract_invalid')
            if choice.get('open_loop_updates'):
                try:
                    from open_loops.sidecar import apply_open_loop_updates
                    apply_open_loop_updates(choice.get('open_loop_updates'), source='workshop_k_visit')
                except Exception:
                    pass
            action = choice['action']
            action_name = str(action.get('action') or '').strip()
            if action_name == 'none' or (not action_name and choice['visit_control'] == 'end'):
                break
            action = {**action, 'action': action_name}
            if action_name in ('create', 'craft'):
                action.setdefault('visibility', 'private')
            action['request_id'] = key + ':' + str(index)
            from .action_feedback import execute as execute_action
            outcome = await execute_action(service, action)
            feedback = outcome.get('action_feedback')
            if feedback:
                failure = {'action': action_name, 'status': feedback['status'], 'reason': feedback['reason']}
                failure.update({key: feedback[key] for key in ('job_state', 'message') if key in feedback})
                failures.append(failure)
                # This is an attempt, not a successful inspection or AI decision.
                experience['actions'].append({'action': action_name, 'execution_status': feedback['status'], **{key: feedback[key] for key in ('reason', 'job_state', 'message') if key in feedback}})
                focused_job_id = feedback.get('artifact_job_id') or action.get('job_id') or focused_job_id
                material = visit_material(service, invocation, focus_job_id=focused_job_id, last_action_receipt=outcome)
                if choice['visit_control'] == 'end':
                    break
                continue
            acted_job_id = action.get('job_id') or outcome.get('accepted', {}).get('id')
            visibility = service.store.job(acted_job_id, include_deleted=True)['visibility'] if acted_job_id else 'private'
            experience['actions'].append(action_result(action, outcome, visibility=visibility))
            visual = outcome.pop('visual_attachment', None)
            if visual:
                visual_ref = outcome['artifact']
            if isinstance(outcome.get('browser_material'), dict):
                outcome['browser_material'].pop('screenshot', None)
            refs.append({'action': action_name, 'job_id': action.get('job_id') or outcome.get('accepted', {}).get('id'), 'revision': action.get('revision')})
            if outcome.get('completion'):
                refs[-1]['disposition'] = outcome['completion']['disposition']
                break
            if outcome.get('confirmation'):
                refs[-1]['confirmation_status'] = outcome['confirmation']['status']
            duplicate_answer = outcome.get('decision_submission', {}).get('status') == 'already_answered'
            if outcome.get('decision_submission'):
                refs[-1]['decision_status'] = outcome['decision_submission']['status']
            timing = choice.get('reply_timing', 'later')
            if timing not in ('wait', 'later'):
                timing = 'later'
            refs[-1]['reply_timing'] = timing
            can_wait = (timing == 'wait' and choice['visit_control'] == 'continue'
                        and not (invocation or {}).get('residency')
                        and action_name in ('create', 'message')
                        and index + 1 < service.store.settings()['visit_rounds'])
            if can_wait:
                from .waiting import reply
                wait = await reply(service, refs[-1]['job_id'])
                refs[-1]['wait_status'] = wait['status']
                outcome = {**outcome, 'reply_wait': wait}
            focused_job_id = acted_job_id or focused_job_id
            material = visit_material(service, invocation, focus_job_id=focused_job_id, last_action_receipt=outcome)
            if action_name == 'answer' and not duplicate_answer and not (material.get('current_room') or {}).get('pending_decisions'):
                break
            if (choice['visit_control'] == 'end' and not visual and not duplicate_answer) or action_name == 'confirm':
                break
            if action_name in ('create', 'message') and (not can_wait or refs[-1].get('wait_status') != 'ready'):
                break
        from .visit_observation import capture
        result = {'status': 'success', 'message': 'AI 完成一次工作坊访问；实际动作：' + '、'.join((row['action'] for row in refs)) if refs else 'AI 本次只读取工作坊当前状态后离开；没有发送需求、打开或运行作品，也没有新增验收。', 'actions': refs, 'job_id': focused_job_id or (refs[-1]['job_id'] if refs else ''), 'action_failures': failures, 'evidence': {'action_count': len(refs), 'inspected_job_ids': [row['job_id'] for row in refs if row['action'] == 'inspect'], 'new_plan_confirmation_job_ids': [row['job_id'] for row in refs if row['action'] == 'confirm' and row.get('confirmation_status') not in ('already_confirmed', 'answer_required')], 'new_acceptance_job_ids': [row['job_id'] for row in refs if row['action'] == 'accept'], 'inspection_note': 'inspect 的具体测试结果以原始浏览器回执为准；其他动作不代表打开或运行作品'}, 'observation': capture(service), 'experience': experience}
        if failures:
            if not refs:
                result['message'] = 'AI 本次读取工作坊状态并尝试工具动作，尚未取得成功动作回执。'
            result['message'] += ' 本次未完成的工具动作：' + '、'.join((row['action'] + '（' + row['reason'] + '）' for row in failures)) + '；这些不是成功交付或验收。'
        with service.store.db() as db:
            db.execute('INSERT OR IGNORE INTO commands VALUES(?,?)', (key, json.dumps(result, ensure_ascii=False)))
        return result
    finally:
        _visiting = False
