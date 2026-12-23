"""Public three-book digestion consumes a day's frozen evidence once."""
import asyncio
import json
from datetime import datetime
from . import books, brief, maintenance, digestion, digestion_materials, digestion_habits
from .digestion_prompt import BOOK_NAMES, VERSION, WRITING_TASK, identity, messages
from .daily_resume import lane_receipt
from . import habit_book_materials, habit_book_progress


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
        if integrated:
            if 'habit_context' not in state:
                state['habit_context'] = await asyncio.to_thread(habit_book_materials.prepare, source_date, session_id)
            habit_book_materials.counts(state)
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
                packets = [p for p in state.get('habit_context', {}).get('packets', []) if p['domain'] == domain]
                findings = []
                if not integrated:
                    from .habit_discovery import feedback
                    findings = feedback(source_date, session_id, domain)
                period_evidence = []
                if domain in {"self", "other"}:
                    from .period_growth import due_period_background
                    period_evidence = due_period_background(source_date, domain)
                evidence = digestion_materials.sources(context['evidence'],
                    *(f['evidence'] for f in findings), *(p['evidence'] for p in packets),
                    period_evidence)
                material = digestion_materials.prepare(domain, evidence, context['memory'], context['brief'],
                                                       source_date, findings)
                if integrated:
                    habit_book_materials.attach(material, packets)
                material['payload']['writing_task'] = ('写下这次要更新的《世界书》稳定事实、背景或约定词条；个人情感与单日经过留给其他书或记忆库。没有变化就返回 {"changes":[]}。'
                    if domain == 'world' else WRITING_TASK.format(book=BOOK_NAMES[domain]))
                material['messages'] = messages(context['persona'], material['payload'], integrated_habits=integrated)
                return material
            from llm_usage_scope import usage_scope
            with usage_scope('cognition_daily_' + domain):
                result = await digestion.run(domain, llm, daily_id=rid, source_date=source_date,
                                              session_id=session_id, prepare=prepare)
            state['lane_results'][domain] = lane_receipt(result)
            state['items'] = list(dict.fromkeys([*state['items'], *result['items']]))
            if integrated and not result.get('pending_changes'):
                for packet in state['habit_context']['packets']:
                    if packet['domain'] == domain:
                        packet.update(status='completed', digestion_run_id=result['id'])
                habit_book_materials.counts(state)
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
