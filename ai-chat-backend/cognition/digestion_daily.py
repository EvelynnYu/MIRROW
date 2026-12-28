"""Public three-book digestion consumes a day's frozen evidence once."""
import asyncio
import json
from datetime import datetime
from . import books, brief, maintenance, digestion, digestion_materials, digestion_habits
from .digestion_prompt import BOOK_NAMES, VERSION, WRITING_TASK, habit_writing_task, identity, messages
from .daily_resume import lane_receipt
from . import habit_book_materials, habit_book_progress


def _habit_partition_reserved_chars(domain, context, packet, source_date):
    if habit_book_materials.HABIT_BATCH_CHAR_BUDGET < 10_000:
        return 0
    base = digestion_materials.prepare(domain, [], [], context['brief'], source_date)
    withdrawn_chars = len(json.dumps(packet.get('withdrawn_observations', []), ensure_ascii=False))
    fixed_chars = (
        len(json.dumps(base['payload'], ensure_ascii=False))
        + withdrawn_chars
        + len(habit_writing_task(domain))
        + 1024
    )
    return min(fixed_chars, habit_book_materials.HABIT_BATCH_CHAR_BUDGET // 3)


async def run(rows, *, path, rid, source_date, session_id, evidence, other_evidence,
              interest_evidence, source_errors=(), status_cb=None, progress_cb=None,
              llm=None):
    from .digestion_transport import call
    llm = llm or call
    state = json.loads(path.read_text('utf-8')) if path.exists() else {
        'id': rid, 'source_date': source_date, 'session_id': session_id,
        'book_contract': VERSION, 'started_at': datetime.now().astimezone().isoformat(),
        'habit_contract': habit_book_progress.MODE,
        'lanes': {}, 'lane_results': {}, 'items': []}
    integrated = state.get('habit_contract') == habit_book_progress.MODE
    def save():
        books.atomic_text(path, json.dumps(state, ensure_ascii=False))
    def report(name, status):
        state['lanes'][name] = status
        save()
        if status_cb:
            status_cb(name, status)
    state.update(status='running', instance=maintenance._instance)
    save()
    try:
        if source_errors:
            raise books.BookError('日结经历读取未完成，原任务保留')
        if 'digestion_context' not in state:
            from .daily_memory import recall
            all_sources = digestion_materials.daily_sources(rows, other_evidence, interest_evidence)
            recalled = await recall(evidence)
            state['digestion_context'] = {'persona': identity(), 'evidence': all_sources, 'memory': recalled,
                'brief': digestion_materials.current_brief()}
            save()
        report('preparation', 'completed')
    except BaseException as exc:
        state.update(status='interrupted' if isinstance(exc, asyncio.CancelledError) else 'error',
                     failure_stage='source_preparation',
                     lane_errors={'source_preparation': {'type': type(exc).__name__,
                         'code': 'source_preparation_failed', 'message': '认知原料准备失败'}})
        report('preparation', state['status'])
        raise
    context = state['digestion_context']
    errors = {}
    if not integrated:
        # Frozen legacy receipts retain their original owner; do not silently
        # substitute a new habit contract during recovery.
        try:
            await digestion_habits.run(state, save)
        except asyncio.CancelledError:
            state.update(status='interrupted'); save(); raise
        except Exception as exc:
            errors['habit'] = {'type': type(exc).__name__, 'code': 'habit_review_failed', 'message': '习惯复核未完成'}
    for domain in ('world', 'self', 'other'):
        report(domain, 'running')
        try:
            def prepare():
                findings = []
                if not integrated:
                    from .habit_discovery import feedback
                    findings = feedback(source_date, session_id, domain)
                period_evidence = []
                if domain in {"self", "other"}:
                    from .period_growth import due_period_background
                    period_evidence = due_period_background(source_date, domain)
                evidence = digestion_materials.sources(context['evidence'],
                    *(f['evidence'] for f in findings),
                    period_evidence)
                material = digestion_materials.prepare(domain, evidence, context['memory'], context['brief'],
                                                       source_date, findings)
                material['payload']['writing_task'] = ('写下这次要更新的《世界书》稳定事实、背景或约定词条；个人情感与单日经过留给其他书或记忆库。没有变化就返回 {"changes":[]}。'
                    if domain == 'world' else WRITING_TASK.format(book=BOOK_NAMES[domain]))
                material['messages'] = messages(context['persona'], material['payload'], integrated_habits=False)
                return material
            from llm_usage_scope import usage_scope
            with usage_scope('cognition_daily_' + domain):
                result = await digestion.run(domain, llm, daily_id=rid, source_date=source_date,
                                              session_id=session_id, prepare=prepare)
            state['lane_results'][domain] = lane_receipt(result)
            state['items'] = list(dict.fromkeys([*state['items'], *result['items']]))
            if domain == 'self':
                state['lane_results']['interest'] = lane_receipt(result)
                report('interest', result['status'])
            report(domain, result['status'])
        except asyncio.CancelledError:
            state.update(status='interrupted'); report(domain, 'interrupted'); raise
        except Exception as exc:
            errors[domain] = {'type': type(exc).__name__, 'code': getattr(exc, 'code', 'call_failed'),
                              'message': '单次消化未完成；原返回保留待核查'}
            report(domain, 'error')
            if domain == 'self':
                errors['interest'] = errors[domain]; report('interest', 'error')
        if progress_cb:
            progress_cb()
    if integrated:
        habit_prep_failed = False
        if 'habit_context' not in state:
            report('habit', 'running')
            try:
                state['habit_context'] = await asyncio.to_thread(habit_book_materials.prepare, source_date, session_id)
                habit_book_materials.counts(state)
                save()
            except asyncio.CancelledError:
                state.update(status='interrupted'); report('habit', 'interrupted'); raise
            except Exception as exc:
                code = getattr(exc, 'code', 'habit_preparation_failed')
                errors['habit'] = {
                    'type': type(exc).__name__,
                    'code': code,
                    'message': '跨日习惯原料准备失败；当日三书已保留，可单独重试习惯通道',
                }
                state['lane_results']['habit'] = {
                    'status': 'error',
                    'items': [],
                    'stage': 'habit_preparation',
                    'error_code': code,
                }
                report('habit', 'error')
                habit_prep_failed = True
        else:
            habit_book_materials.counts(state)
            save()
        packets = state.get('habit_context', {}).get('packets', []) if not habit_prep_failed else []
        if habit_prep_failed:
            pass
        elif not packets:
            report('habit', 'not_triggered')
        else:
            report('habit', 'running')
            habit_items, habit_errors, habit_pending, habit_accepted = [], [], [], 0
            for packet in packets:
                if packet.get('status') == 'completed':
                    for b in packet.get('batches', []):
                        for iid in b.get('items', []):
                            if iid not in habit_items:
                                habit_items.append(iid)
                    continue
                if 'batches' not in packet:
                    reserved = _habit_partition_reserved_chars(packet['domain'], context, packet, source_date)
                    packet['batches'] = habit_book_materials.partition_packet(packet, reserved_chars=reserved)
                    save()
                domain = packet['domain']
                if domain not in books.DOMAINS:
                    continue
                for batch in packet['batches']:
                    if batch.get('status') == 'completed':
                        for iid in batch.get('items', []):
                            if iid not in habit_items:
                                habit_items.append(iid)
                        continue
                    def prepare_batch(domain=domain, pkt=packet, b=batch):
                        material = digestion_materials.prepare(domain, b['evidence'], [], context['brief'], source_date)
                        batch_view = {
                            **{k: pkt[k] for k in ('subject_id', 'dimension', 'first_material_date',
                                                   'due_date', 'checkpoint_day', 'previous_checkpoint_day')},
                            **b,
                        }
                        habit_book_materials.attach(material, [batch_view])
                        material['payload']['writing_task'] = habit_writing_task(domain)
                        material['messages'] = messages(context['persona'], material['payload'], integrated_habits=True)
                        return material
                    try:
                        from llm_usage_scope import usage_scope
                        with usage_scope('cognition_habit_' + domain):
                            result = await digestion.run(
                                domain, llm, daily_id=rid, source_date=source_date, session_id=session_id,
                                prepare=prepare_batch,
                                run_key={
                                    'kind': 'habit_batch',
                                    'subject_id': packet['subject_id'],
                                    'dimension': packet['dimension'],
                                    'checkpoint_day': packet['checkpoint_day'],
                                    'batch_index': batch['batch_index'],
                                    'batch_count': batch['batch_count'],
                                    'batch_dates': batch['batch_dates'],
                                },
                            )
                        for iid in result['items']:
                            if iid not in state['items']:
                                state['items'].append(iid)
                            if iid not in habit_items:
                                habit_items.append(iid)
                        if result.get('pending_changes'):
                            batch.update(
                                status='completed_with_rejections',
                                digestion_run_id=result['id'],
                                items=result['items'],
                                pending_changes=result['pending_changes'],
                            )
                            habit_pending.extend(result['pending_changes'])
                            habit_accepted += result.get('accepted_change_count', 0)
                            save()
                            break
                        batch.update(status='completed', digestion_run_id=result['id'], items=result['items'])
                        batch.pop('error_code', None)
                        batch.pop('pending_changes', None)
                        save()
                    except asyncio.CancelledError:
                        state.update(status='interrupted')
                        report('habit', 'interrupted')
                        raise
                    except Exception as exc:
                        code = getattr(exc, 'code', 'call_failed')
                        batch.update(status='error', error_code=code)
                        habit_errors.append({
                            'domain': domain,
                            'dimension': packet['dimension'],
                            'batch_index': batch['batch_index'],
                            'type': type(exc).__name__,
                            'code': code,
                        })
                        save()
                        break
                if packet['batches'] and all(b.get('status') == 'completed' for b in packet['batches']):
                    packet.update(
                        status='completed',
                        digestion_run_ids=[b['digestion_run_id'] for b in packet['batches']],
                        digestion_run_id=packet['batches'][-1]['digestion_run_id'],
                    )
                    habit_book_materials.counts(state)
                    save()
            habit_book_materials.counts(state)
            if habit_errors:
                errors['habit'] = {
                    'type': habit_errors[0]['type'],
                    'code': habit_errors[0]['code'],
                    'message': '跨日习惯分批消化未全部完成；已完成批次与原返回保留待核查',
                }
                state['lane_results']['habit'] = {
                    'status': 'error',
                    'items': habit_items,
                    'batch_errors': habit_errors,
                }
                report('habit', 'error')
            elif habit_pending:
                state['lane_results']['habit'] = {
                    'status': 'completed_with_rejections',
                    'items': habit_items,
                    'pending_changes': habit_pending,
                    'accepted_change_count': habit_accepted,
                }
                report('habit', 'completed_with_rejections')
            else:
                state['lane_results']['habit'] = {
                    'status': 'completed',
                    'items': habit_items,
                }
                report('habit', 'completed')
            if progress_cb:
                progress_cb()
    report('brief', 'running')
    try:
        state['brief'] = await brief.refresh(llm, source_date=source_date)
        report('brief', state['brief']['status'])
    except asyncio.CancelledError:
        state.update(status='interrupted'); report('brief', 'interrupted'); raise
    except Exception as exc:
        errors['brief'] = {'type': type(exc).__name__, 'code': 'brief_refresh_failed', 'message': '简版刷新未完成'}
        state['brief'] = {'status': 'error'}; report('brief', 'error')
    state.pop('failure_stage', None)
    state.update(status='error' if errors else 'completed_with_rejections' if
                 'completed_with_rejections' in state['lanes'].values() else 'completed', lane_errors=errors,
                 completed_at=datetime.now().astimezone().isoformat())
    save()
    if errors:
        raise books.BookError('部分认知整理未完成，查看原返回与检查点')
    return state
