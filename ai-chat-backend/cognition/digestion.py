"""Freeze each book once, retain one raw response, publish only selected themes."""
import asyncio
import json
from datetime import datetime
from . import books, maintenance, raw_output, digestion_review, digestion_writer
from .digestion_prompt import DigestionPrompt, VERSION

_lock = asyncio.Lock()


def failure_code(exc, state):
    if getattr(exc, 'code', '') == 'book_no_changes_object':
        return exc.code
    output = state.get('output', {})
    provider = output.get('error_code') or getattr(exc, 'code', None)
    if provider:
        return {'connection_error': 'request_connection_failed', 'timeout': 'request_timeout',
                'json_parse_error': 'invalid_json'}.get(provider, 'call_failed')
    if isinstance(exc, asyncio.CancelledError):
        return 'interrupted'
    if isinstance(exc, books.RevisionConflict):
        return 'revision_conflict'
    if isinstance(exc, PermissionError):
        return 'local_storage_permission'
    if isinstance(exc, json.JSONDecodeError):
        return 'invalid_json'
    if output.get('status') == 'returned' and isinstance(exc, books.BookError):
        return 'validation_rejected'
    return 'call_failed'


async def run(domain, llm, *, daily_id, source_date, session_id, prepare, run_key=None):
    async with _lock:
        rid_payload = {'daily': daily_id, 'book': domain, 'contract': VERSION}
        if run_key is not None:
            rid_payload['run_key'] = run_key
        rid = maintenance.digest(rid_payload)
        path = maintenance.folder() / 'digestion_runs' / (rid + '.json')
        state = json.loads(path.read_text('utf-8')) if path.exists() else {
            'id': rid, 'daily_id': daily_id, 'domain': domain, 'source_date': source_date,
            'session_id': session_id, 'contract': VERSION, 'material': prepare(), 'items': [],
            'started_at': datetime.now().astimezone().isoformat(),
            **({'run_key': run_key} if run_key is not None else {})}
        def save():
            books.atomic_text(path, json.dumps(state, ensure_ascii=False))
        if state.get('status') in ('completed', 'completed_with_rejections'):
            return state
        try:
            if 'material' not in state:
                state['material'] = prepare()
                save()
            material = state['material']
            prompt = DigestionPrompt(material['messages'], source_date=source_date, run_id=rid, domain=domain)
            raw = await raw_output.capture(state, 'output', prompt, llm, save, review_book_output=True)
            if 'plans' not in state:
                plans, notes, pending, accepted = digestion_review.review(raw, domain, material)
                state['plans'] = plans
                if pending:
                    state.update(pending_changes=pending, accepted_change_count=accepted)
                for note in notes:
                    state.setdefault('first_page_skipped', []).append(note)
                save()
            for plan in state['plans']:
                iid = digestion_writer.commit(plan, rid=rid, source_date=source_date,
                                              source_ids=[s['id'] for s in material['source_map']])
                if iid not in state['items']:
                    state['items'].append(iid)
                save()
            status = 'completed_with_rejections' if state.get('pending_changes') else 'completed'
            state.update(status=status, completed_at=datetime.now().astimezone().isoformat())
            state.pop('error_type', None)
            state.pop('error_code', None)
            save()
            return state
        except BaseException as exc:
            code = failure_code(exc, state)
            state.update(status='interrupted' if isinstance(exc, asyncio.CancelledError) else 'error',
                         error_type=type(exc).__name__, error_code=code)
            exc.code = code
            save()
            raise
