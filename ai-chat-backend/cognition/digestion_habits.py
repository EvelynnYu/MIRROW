"""Habit checks keep their own receipts and no longer wait for a world-book draft."""
import json
from . import books, maintenance, habit_review
from .habit_diagnostics import public_fields


async def run(daily, checkpoint):
    if 'habit_run_id' not in daily:
        from .habit_local_contract import SPAN_VERSION, MESSAGE_EVIDENCE
        from .habit_natural_policy import GROUPED_POLICY
        prepared = habit_review.prepare(daily['source_date'], daily['session_id'], context_sources=True, bound_only=True)
        requests = [dict(r, output_contract=SPAN_VERSION, evidence_selection_contract=MESSAGE_EVIDENCE)
                    for r in prepared['requests']]
        rid = maintenance.digest({'habit_daily': daily['id'], 'requests': requests})
        state = {'id': rid, 'source_date': daily['source_date'], 'session_id': daily['session_id'],
            'status': 'habit_only', 'items': [], 'habit_review': {'completed': 0, 'pending': len(requests)},
            'extraction_material': {'review_requests': requests, 'space': prepared['evidence'],
                                   'habit_mode': GROUPED_POLICY['mode'], 'habit_cycle_policy': GROUPED_POLICY}}
        path = maintenance.folder() / 'runs' / (rid + '.json')
        if not path.exists():
            books.atomic_text(path, json.dumps(state, ensure_ascii=False))
        daily['habit_run_id'] = rid
        checkpoint()
    path = maintenance.folder() / 'runs' / (daily['habit_run_id'] + '.json')
    state = json.loads(path.read_text('utf-8'))
    if (state['source_date'], state['session_id']) != (daily['source_date'], daily['session_id']):
        raise books.BookError('习惯检查点日期或会话不匹配')
    def save():
        books.atomic_text(path, json.dumps(state, ensure_ascii=False))
        daily.update(public_fields(state))
        daily['habit_pending_scopes'] = state.get('habit_pending_scopes', [])
        checkpoint()
    frozen = state['extraction_material']
    if state.get('habit_review', {}).get('pending', len(frozen['review_requests'])):
        await maintenance._finish_habits(state, frozen['review_requests'], frozen['space'], save)
    save()
    return public_fields(state)
