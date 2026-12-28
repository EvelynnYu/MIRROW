import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from behavior_scheduler.deep_recall_tool import DeepRecallTool


@pytest.fixture
def archive(tmp_path, monkeypatch):
    chat = tmp_path / 'chat.db'
    traces = tmp_path / 'turns.db'
    with closing(sqlite3.connect(chat)) as db, db:
        db.execute("""CREATE TABLE conversation_messages
                      (message_id TEXT, session_id TEXT, timestamp TEXT, role TEXT, content TEXT,
                       images TEXT, tool_calls TEXT DEFAULT '[]')""")
        rows = [
            ('parent', 'home', '11:00', 'user', '看看里边的花期', True),
            ('neighbor', 'home', '11:01', 'user', '我刚看到的蛋糕', True),
            ('answer', 'home', '11:02', 'assistant', '丁香下周会开。', False),
            ('partial', 'home', '11:03', 'user', '那棵丁香又开了', False),
            ('anchor', 'home', '11:04', 'user', '想起丁香和花期', False),
            ('future', 'home', '11:05', 'user', '丁香和花期', True),
            ('elsewhere', 'another', '11:03', 'user', '丁香和花期', True),
        ]
        db.executemany("INSERT INTO conversation_messages VALUES (?,?,?,?,?,?,'[]')",
                       [(mid, session, '2026-11-19T'+time+':00', role, body,
                         json.dumps([{'url': '/static/chat_images/'+mid+'.png'}] if image else []))
                        for mid, session, time, role, body, image in rows])
    with closing(sqlite3.connect(traces)) as db, db:
        db.execute("CREATE TABLE memory_recall_traces (trace_id,session_id,user_message_id,assistant_message_id)")
        db.execute("CREATE TABLE memory_recall_message_bindings (trace_id,message_id)")
        db.execute("INSERT INTO memory_recall_traces VALUES ('t','home','parent','final')")
        db.execute("INSERT INTO memory_recall_message_bindings VALUES ('t','answer')")
    monkeypatch.setenv('MIRROW_MEMORY_V2_TRACE_DB', str(traces))
    monkeypatch.setattr('event_chronicle.get_global_chronicle', lambda: SimpleNamespace(db_path=chat))
    monkeypatch.setattr('behavior_scheduler.execution_context.get_request_identity', lambda: ('home', 'anchor', 'turn'))
    monkeypatch.setattr('behavior_scheduler.execution_context.has_request_visual_transport', lambda: True)
    return chat, traces


def search(text, limit=1):
    tool = DeepRecallTool()
    result = asyncio.run(tool.execute(**tool.compile_action_text('查原话 '+text), limit=limit))
    assert result.error is None
    return result


def test_split_clues_find_the_bound_exchange_without_borrowing_neighbor_images(archive):
    result = search('“丁香” “花期”')
    assert result.extra_data['memory_v2_search']['selected_source_message_ids'] == ['answer', 'parent']
    assert '（#parent）〔有附图〕' in result.content
    assert 'neighbor' not in result.content and 'images' not in result.extra_data
    assert result.extra_data['memory_v2_search']['image_source_message_ids'] == []
    assert search('人类伙伴：“丁香” “花期”').extra_data['memory_v2_search']['selected_source_message_ids'] == ['partial']


def test_missing_binding_or_conflicting_origins_return_only_the_actual_words(archive, monkeypatch):
    _, traces = archive
    with closing(sqlite3.connect(traces)) as db, db:
        db.execute("INSERT INTO memory_recall_traces VALUES ('other','home','neighbor','answer')")
    for path in (traces, traces.with_name('missing.db')):
        monkeypatch.setenv('MIRROW_MEMORY_V2_TRACE_DB', str(path))
        result = search('AI：「丁香」「花期」')
        assert result.extra_data['memory_v2_search']['selected_source_message_ids'] == ['answer']
        assert '〔有附图〕' not in result.content
    assert not traces.with_name('missing.db').exists()


def test_distant_clues_stay_visible_and_generated_image_description_is_not_a_quote(archive):
    chat, _ = archive
    with closing(sqlite3.connect(chat)) as db, db:
        db.execute("UPDATE conversation_messages SET content=? WHERE message_id='partial'",
                   ('丁香' + '。' * 1400 + '花期',))
        db.execute("UPDATE conversation_messages SET content=? WHERE message_id='neighbor'",
                   ('[图片消息]（丁香和花期）\n给你看',))
    result = search('“丁香” “花期”')
    assert result.extra_data['memory_v2_search']['selected_source_message_ids'] == ['partial']
    assert '丁香' in result.content and '花期' in result.content
    assert len(result.content) < 600


def test_turn_links_survive_trace_pruning_for_original_exchange_pairing(archive, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from memory_v2.trace_store import MemoryRecallTraceStore

    _, fixture_traces = archive
    traces_path = fixture_traces.parent / 'upgraded_traces.db'
    store = MemoryRecallTraceStore(traces_path)
    tid = store.create_trace(
        query_text='看看里边的花期',
        status='observed',
        session_id='home',
        user_message_id='parent',
    )
    assert store.bind_assistant_message(tid, 'answer')
    old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec='milliseconds')
    with closing(sqlite3.connect(traces_path)) as db, db:
        db.execute("UPDATE memory_recall_traces SET created_at = ? WHERE trace_id = ?", (old_ts, tid))

    assert store.prune_old_traces(keep_days=7, vacuum=True) == 1
    assert store.get_by_trace_id(tid) is None

    monkeypatch.setenv('MIRROW_MEMORY_V2_TRACE_DB', str(traces_path))
    result = search('“丁香” “花期”')
    assert result.extra_data['memory_v2_search']['selected_source_message_ids'] == ['answer', 'parent']
    assert '（#parent）〔有附图〕' in result.content
