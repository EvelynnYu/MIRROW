"""Human-facing projections; authoritative AI/runner records remain private."""
import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3

PRIVATE_ACTIVITY_SUMMARY = 'AI 在工作坊处理保密工单；内容与感受暂未公开。'
_HEX32_RE = re.compile(r'(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])', re.I)
_BOOK_TITLE_RE = re.compile(r'《([^《》\r\n]{2,60})》')
_WORKSHOP_ACT_TYPES = {'visit_workshop', 'workshop_create', 'workshop_continue', 'workshop_history'}
_WORKSHOP_TEXT_RE = re.compile(r'工作坊|workshop', re.I)
_PRIVATE_JSON_MARKER_RE = re.compile(
    r'"(?:private|private_room_present)"\s*:\s*true|"visibility"\s*:\s*"private"',
    re.I,
)


def private(job):
    return job.get('visibility', 'public') == 'private'


def require_public(job):
    if private(job):
        raise KeyError('work_order_not_available')


def public_job(job):
    if not private(job):
        return {key: value for key, value in job.items() if key not in ('pending_text', 'thread_id', 'turn_id')}
    result = {key: job[key] for key in ('id', 'state', 'position', 'revision', 'model', 'tokens',
              'token_cap', 'usage_known', 'created_at', 'updated_at', 'budget_summary', 'review_progress') if key in job}
    # Older clients use quality_summary for labels. Only generic statuses leave
    # this boundary, never artifact IDs, report text or private error details.
    progress = job.get('review_progress') or {}
    result['quality_summary'] = [{'status':row['status'],
        'reason':progress.get('label','') if progress.get('phase') in ('blocked','resource_paused') else ''}
        for row in job.get('quality_summary', [])]
    return {**result, 'visibility': 'private', 'title': 'AI 的保密工单', 'brief': '', 'plan': '',
            'reason': '内容由 AI 保密；公开后可查看与补充。', 'waiting_reasons': []}


def public_card(job, receipt):
    if private(job):
        return {'receipt_id': receipt['id'], 'job_id': job['id'], 'kind': receipt['kind'],
                'title': 'AI 的保密工单', 'visibility': 'private', 'timestamp': receipt['created_at'],
                'summary': 'AI 的保密工单有进展；正文、讨论与作品暂未公开。',
                'tokens': job['tokens'], 'token_cap': job['token_cap']}
    return {'receipt_id': receipt['id'], 'job_id': job['id'], 'title': job['title'],
            'kind': receipt['kind'], 'timestamp': receipt['created_at'], 'visibility': 'public', **receipt['body']}


@contextlib.contextmanager
def _readonly_workshop_db(store=None):
    if store is not None:
        with store.db() as db:
            yield db
        return
    from . import service as service_module
    svc = getattr(service_module, '_service', None)
    if svc is not None:
        with svc.store.db() as db:
            yield db
        return
    db_path = (Path(os.getenv('MIRROW_WORKSHOP_HOME') or Path.home() / '.mirrow-workshop').resolve() / 'workshop.sqlite3')
    if not db_path.is_file():
        yield None
        return
    conn = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _parse_json_list(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except (ValueError, TypeError, RecursionError):
            return []
    return []


def _extract_command_activity_id(key: str) -> str:
    if key.startswith('residency:'):
        return key[len('residency:'):].strip()
    if key.startswith('invitation:cooperation:'):
        return key[len('invitation:cooperation:'):].strip()
    if key.startswith('visit:'):
        return key[len('visit:'):].split(':segment:', 1)[0].strip()
    return ''


def _extract_focus_job_ids(raw_result: str, known_ids: set[str]) -> set[str]:
    found: set[str] = set()
    try:
        data = json.loads(raw_result)
    except (ValueError, TypeError, RecursionError):
        data = None
    if isinstance(data, dict):
        candidates = [
            data.get('job_id'),
            data.get('invocation', {}).get('focus_job_id') if isinstance(data.get('invocation'), dict) else None,
            data.get('invocation', {}).get('activity_purpose') if isinstance(data.get('invocation'), dict) else None,
            data.get('summary'),
            data.get('message'),
        ]
        for action in data.get('actions') or []:
            if isinstance(action, dict):
                candidates.append(action.get('job_id'))
        for text in candidates:
            if isinstance(text, str) and text:
                for m in _HEX32_RE.finditer(text):
                    jid = m.group(0).lower()
                    if jid in known_ids:
                        found.add(jid)
    return found


def private_workshop_index(store=None) -> dict:
    """Build a read-only lookup index of private workshop jobs and activities."""
    index = {
        'private_ids': set(),
        'public_ids': set(),
        'private_titles': set(),
        'private_activity_ids': set(),
        'public_activity_ids': set(),
    }
    try:
        with _readonly_workshop_db(store) as db:
            if db is None:
                return index
            job_rows = db.execute('SELECT id, title, plan, visibility FROM jobs').fetchall()
            cmd_rows = db.execute(
                "SELECT key, result FROM commands WHERE key LIKE 'residency:%' OR key LIKE 'visit:%' OR key LIKE 'invitation:cooperation:%'"
            ).fetchall()
    except Exception:
        return index

    private_ids = index['private_ids']
    public_ids = index['public_ids']
    private_titles = index['private_titles']
    for row in job_rows:
        jid = str(row['id'] or '').strip().lower()
        if not jid:
            continue
        vis = str(row['visibility'] or 'public')
        title = str(row['title'] or '').strip()
        if vis == 'private':
            private_ids.add(jid)
            if len(title) >= 2 and title not in ('AI 的保密工单', 'K 的保密工单'):
                private_titles.add(title)
            plan = str(row['plan'] or '')
            for match in _BOOK_TITLE_RE.finditer(plan):
                plan_title = match.group(1).strip()
                if len(plan_title) >= 2 and plan_title not in ('AI 的保密工单', 'K 的保密工单'):
                    private_titles.add(plan_title)
        else:
            public_ids.add(jid)

    known_ids = private_ids | public_ids
    grouped: dict[str, list[str]] = {}
    for row in cmd_rows:
        aid = _extract_command_activity_id(str(row['key'] or ''))
        if aid:
            grouped.setdefault(aid, []).append(str(row['result'] or ''))

    for aid, results in grouped.items():
        all_matched: set[str] = set()
        focus_ids: set[str] = set()
        title_hit = False
        marker_hit = False
        for raw_result in results:
            for match in _HEX32_RE.finditer(raw_result):
                jid = match.group(0).lower()
                if jid in known_ids:
                    all_matched.add(jid)
            focus_ids.update(_extract_focus_job_ids(raw_result, known_ids))
            if private_titles and any(t in raw_result for t in private_titles):
                title_hit = True
            if _PRIVATE_JSON_MARKER_RE.search(raw_result):
                marker_hit = True
        resolved_ids = focus_ids or all_matched
        if (all_matched & private_ids) or title_hit:
            index['private_activity_ids'].add(aid)
        elif resolved_ids and resolved_ids.issubset(public_ids):
            index['public_activity_ids'].add(aid)
        elif marker_hit:
            index['private_activity_ids'].add(aid)
    return index


def is_workshop_wander_activity(row_or_fields) -> bool:
    if isinstance(row_or_fields, dict):
        event_type = row_or_fields.get('event_type') or row_or_fields.get('eventType')
        raw_calls = row_or_fields.get('tool_calls') if 'tool_calls' in row_or_fields else row_or_fields.get('toolCalls')
    else:
        event_type, raw_calls = row_or_fields
    if str(event_type or '') != 'wander_activity':
        return False
    for call in _parse_json_list(raw_calls):
        if not isinstance(call, dict):
            continue
        extra = call.get('extra_data') if isinstance(call.get('extra_data'), dict) else {}
        mem = extra.get('memory_experience') if isinstance(extra.get('memory_experience'), dict) else {}
        if str(mem.get('activity_type') or '') in _WORKSHOP_ACT_TYPES:
            return True
        label = f"{call.get('tool') or ''} {call.get('description') or ''}"
        if _WORKSHOP_TEXT_RE.search(label):
            return True
    return False


def is_private_workshop_activity(message_id, content, event_type, tool_calls, index=None) -> bool:
    if not is_workshop_wander_activity((event_type, tool_calls)):
        return False
    index = index or {}
    private_ids = index.get('private_ids') or set()
    public_ids = index.get('public_ids') or set()
    private_titles = index.get('private_titles') or set()
    private_activity_ids = index.get('private_activity_ids') or set()
    public_activity_ids = index.get('public_activity_ids') or set()

    mid = str(message_id or '')
    activity_id = mid[len('activity_event_'):] if mid.startswith('activity_event_') else ''
    content_str = str(content or '')
    if isinstance(tool_calls, str):
        calls_str = tool_calls
    else:
        try:
            calls_str = json.dumps(tool_calls or [], ensure_ascii=False)
        except (TypeError, ValueError):
            calls_str = ''
    haystack = f"{content_str}\n{calls_str}"
    known_ids = private_ids | public_ids
    matched_ids = {m.group(0).lower() for m in _HEX32_RE.finditer(haystack)} & known_ids

    if matched_ids & private_ids:
        return True
    if activity_id and activity_id in private_activity_ids:
        return True
    if private_titles and any(title in haystack for title in private_titles):
        return True

    all_known_public = (
        (bool(matched_ids) and matched_ids.issubset(public_ids))
        or (bool(activity_id) and activity_id in public_activity_ids and not matched_ids)
    )
    has_private_marker = (
        '保密工单' in content_str
        or bool(_PRIVATE_JSON_MARKER_RE.search(calls_str))
    )
    return bool(has_private_marker and not all_known_public)


def redact_private_workshop_tool_calls(tool_calls):
    was_str = isinstance(tool_calls, str)
    calls = _parse_json_list(tool_calls)
    sanitized = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        cleaned = {
            k: call[k]
            for k in ('tool', 'description', 'status')
            if k in call
        }
        cleaned['result'] = PRIVATE_ACTIVITY_SUMMARY
        cleaned['extra_data'] = {
            'retained_experience': {'impression': '', 'source_node_ids': []},
            'workshop_private_redacted': True,
        }
        sanitized.append(cleaned)
    return json.dumps(sanitized, ensure_ascii=False) if was_str else sanitized


def redact_frontend_activity_rows(rows: list[dict], store=None) -> list[dict]:
    if not rows or not any(str((r.get('event_type') or r.get('eventType') or '')) == 'wander_activity' for r in rows):
        return rows
    index = private_workshop_index(store)
    out = []
    for row in rows:
        event_type = row.get('event_type') or row.get('eventType')
        tool_calls = row['tool_calls'] if 'tool_calls' in row else row.get('toolCalls')
        content = row.get('content')
        mid = row.get('message_id') or row.get('id')
        if is_private_workshop_activity(mid, content, event_type, tool_calls, index):
            updated = dict(row)
            updated['content'] = PRIVATE_ACTIVITY_SUMMARY
            redacted_calls = redact_private_workshop_tool_calls(tool_calls)
            if 'tool_calls' in updated or 'toolCalls' not in updated:
                updated['tool_calls'] = redacted_calls
            if 'toolCalls' in updated:
                updated['toolCalls'] = redacted_calls if isinstance(redacted_calls, list) else _parse_json_list(redacted_calls)
            out.append(updated)
        else:
            out.append(row)
    return out


def redact_search_fields(message_id, role, content, event_type, tool_calls, index):
    if is_private_workshop_activity(message_id, content, event_type, tool_calls, index):
        return PRIVATE_ACTIVITY_SUMMARY, redact_private_workshop_tool_calls(tool_calls)
    return content, tool_calls
