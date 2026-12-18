"""Compact evidence for the tool-intent extractor, read only when it is called."""
import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from task_scheduler.schedule_context import current_schedule_context

log = logging.getLogger(__name__)

_SCHEDULE_TOOLS = {'create_scheduled_task', 'manage_scheduled_task', 'schedule_self_task', 'schedule_checkup'}


class RecoveredToolCall(dict):
    """Keep extractor provenance and schedule comparisons outside public tool parameters."""

    def __init__(self, call):
        super().__init__(call)
        ids = self.pop('separate_from', None)
        self.separate_from = tuple(i for i in ids if isinstance(i, str)) if isinstance(ids, list) else ()


def recent_action_receipts(db_path, session_id):
    from context_builder.tool_event_projection import project_tool_event

    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        rows = conn.execute("""
            SELECT timestamp, tool_calls FROM (
                SELECT id, timestamp, role, tool_calls FROM conversation_messages
                WHERE session_id=? ORDER BY timestamp DESC, id DESC LIMIT 80
            ) WHERE role IN ('event', 'assistant') AND (
                instr(tool_calls, 'schedul') > 0 OR instr(tool_calls, 'manage_social_feed') > 0)
            ORDER BY timestamp, id
        """, (session_id,))
        facts = []
        seen = set()
        for timestamp, raw in rows:
            try:
                calls = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(calls, list):
                continue
            for call in calls:
                if not isinstance(call, dict):
                    continue
                tool = call.get('tool')
                if tool not in _SCHEDULE_TOOLS and tool != 'manage_social_feed':
                    continue
                event_id = call.get('event_id')
                if event_id and event_id in seen:
                    continue
                fact = project_tool_event(call)
                if fact:
                    # Retain the last outcome even when a multi-step summary is long.
                    if len(fact) > 450:
                        fact = fact[:280] + '…' + fact[-160:]
                    facts.append((tool, f'{timestamp} {fact}'))
                    if event_id:
                        seen.add(event_id)
        # A run of social visits should not evict the previous reminder, or vice versa.
        keep = {}
        latest = []
        for tool, line in reversed(facts):
            group = 'reminders' if tool in _SCHEDULE_TOOLS else tool
            limit = 6 if group == 'reminders' else 2
            if keep.get(group, 0) < limit:
                latest.append(line)
                keep[group] = keep.get(group, 0) + 1
        return list(reversed(latest))


def intent_evidence(session_id):
    lines = [current_schedule_context()]
    if session_id:
        from event_chronicle import get_global_chronicle
        try:
            facts = recent_action_receipts(get_global_chronicle().db_path, session_id)
            if facts:
                lines.extend(['[本会话近期工具回执｜历史事实]', *facts])
        except sqlite3.Error as exc:
            log.warning('近期工具回执读取失败：%s', type(exc).__name__)
            lines.append('[本会话近期工具回执] 暂时无法读取')
    return '\n'.join(lines)
