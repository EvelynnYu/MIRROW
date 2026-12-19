"""Offline acceptance of published event boxes, frequency and date reads."""


import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch
from memory_v2.conversation_source import ConversationSource
from memory_v2.formal_box_day import compile_day
from memory_v2.scene_planner import SceneReplayPlanner
from memory_v2.store import MemoryV2Store


def _create_authority(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            """
            CREATE TABLE conversation_messages (
                id INTEGER PRIMARY KEY,
                active_date TEXT NOT NULL,
                calendar_date TEXT NOT NULL,
                session_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                message_id TEXT,
                is_wander INTEGER NOT NULL DEFAULT 0,
                is_sentinel INTEGER NOT NULL DEFAULT 0,
                is_reminder INTEGER NOT NULL DEFAULT 0,
                event_type TEXT NOT NULL DEFAULT ''
            )
            """
        )



class PublishedBoxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.raw = self.root / 'raw.db'
        _create_authority(self.raw)
        self.day = '2030-04-01'
        self.cutoff = '2030-04-02'
        self.env = patch.dict('os.environ', {'MIRROW_MEMORY_V2_FORMAL_BOX_START_DATE': self.day,
                                           'MIRROW_MEMORY_V2_SCENE_START_DATE': self.day})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.add('a', '10:00', '报名参加周末跑步。')
        self.add('b', '13:00', '中午吃了面。')
        self.add('c', '20:00', '比赛改期到下周。')
        self.source = ConversationSource(self.raw, canonical_sessions_only=True)
        self.planner = SceneReplayPlanner(self.source)
        self.store = MemoryV2Store(self.root / 'memory.db')
        self.calls = []

    def add(self, mid, clock, content, *, session='session_1234567890123_deadbeef', role='user'):
        with closing(sqlite3.connect(self.raw)) as db, db:
            db.execute('INSERT INTO conversation_messages(active_date,calendar_date,session_id,timestamp,role,content,message_id) VALUES(?,?,?,?,?,?,?)',
                       (self.day, self.day, session, f'{self.day}T{clock}:00+08:00', role, content, mid))

    def events(self):
        day = self.planner.plan_active_date(self.day)
        return self.store.load_completed_events(day.batches[0].batch, batch_sources=day.batches[0].batch_sources,
                                                batch_source_validator=self.source.validate_batch_sources)

    async def compile(self, call=None):
        return await compile_day(self.source, self.planner, self.planner.plan_active_date(self.day), self.store,
                                 completed_before=self.cutoff, model_call=call or self.provider)

    async def provider(self, **request):
        self.calls.append(request)
        if 'affairs' in request['schema']['properties']:
            value = {
                'activities': [],
                'affairs': [
                    {'affair_id': key, 'topic': title, 'parent_id': '', 'occasion_id': '', 'corrections': []}
                    for key, title in [('race', '比赛'), ('lunch', '午餐')]
                ],
                'assignments': [
                    {'source_ref': ref, 'allocations': [{'affair_id': key, 'part_refs': ['*']}]}
                    for ref, key in [('s1', 'race'), ('s2', 'lunch'), ('s3', 'race')]
                ],
            }
        else:
            value = {'boxes': [
                {'box_id': box_id, 'summary': summary, 'category': category,
                 'keywords': [], 'primary_subject_id': 'human', 'participant_ids': ['human'],
                 'behavior_evidence': [], 'attributed_quotes': []}
                for box_id, summary, category in [
                    ('b1', '报名后，比赛改期到下周。', 'activity'), ('b2', '中午吃了面。', 'meal')]
            ]}
        return {'status': 'ok', 'model': 'offline', 'usage': {}, 'finish_reason': 'stop',
                'raw_content': json.dumps(value, ensure_ascii=False)}

    async def test_nonadjacent_same_occurrence_is_one_committed_event(self):
        result = await self.compile()
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['request_count'], 2)
        self.assertEqual([c['max_tokens'] for c in self.calls], [65536, 32768])
        self.assertEqual(self.calls[0]['timeout_seconds'], 300)
        events = self.events()
        self.assertEqual(len(events), 2)
        race = next(event for event in events if event.event_type == 'activity')
        self.assertEqual([ref.message_id for ref in race.sources], ['a', 'c'])
        self.assertIn('比赛改期', race.summary)
        from memory_v2.day_boxes import load_day_boxes
        daily = load_day_boxes(self.day, authority_source=self.source, memory_paths=(self.store.db_path,))
        self.assertEqual({row['event_ids'][0] for row in daily['items']}, {e.event_id for e in events})
        self.assertEqual(race.attributes['recorded_start_at'], '2030-04-01T10:00:00+08:00')
        again = await self.compile(AsyncMock(side_effect=AssertionError('paid replay')))
        self.assertEqual(again['status'], 'cached')
        self.assertEqual(again['request_count'], 0)
        self.assertEqual([event.event_id for event in self.events()], [event.event_id for event in events])

    async def test_summary_unknown_never_regenerates_groups_or_sends_another_summary(self):
        attempted=[]
        async def unknown(**kwargs):
            attempted.append(kwargs['schema'])
            if len(attempted)==2:raise TimeoutError('summary outcome unknown')
            return await self.provider(**kwargs)
        first=await self.compile(unknown)
        second=await self.compile(unknown)
        self.assertEqual(first['request_count'],2)
        self.assertEqual(second['request_count'],0)
        self.assertEqual(len(attempted),2)
        self.assertIsNone(self.events())



def test_diary_is_read_by_record_date_and_only_after_it_was_written(tmp_path):
    import sqlite3
    from datetime import datetime
    from contextlib import closing
    from types import SimpleNamespace
    from memory_v2.material_readers import read_diary
    path = tmp_path / 'diary.db'
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE diary_entries(id TEXT, date TEXT, content TEXT, generated_at TEXT)')
        db.execute("INSERT INTO diary_entries VALUES('page','2026-11-24','下午一起读了短篇。','2026-11-25T00:12:00+08:00')")
    def connect():
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        return closing(db)
    source = SimpleNamespace(_connect=connect)
    assert not read_diary(source, '2026-11-24', datetime.fromisoformat('2026-11-25T00:11:00+08:00'))
    item, = read_diary(source, '2026-11-24', datetime.fromisoformat('2026-11-25T00:13:00+08:00'))
    assert (item.key, item.text) == ('page', '2026-11-24 · 你当天写下的日记\n下午一起读了短篇。')



def test_repeat_mentions_and_plans_do_not_add_walks():
    from habit_radar.frequency import FrequencyEvidence, count_frequencies
    def entry(day, key, state, message):
        return FrequencyEvidence('human', '散步', key, message, message, day, state)
    rows = [entry('2030-04-01', 'walk-1', 'occurred', 'first'),
            entry('2030-04-02', 'walk-1', 'recollection', 'again'),
            entry('2030-04-05', 'walk-1', 'recollection', 'again-2'),
            entry('2030-04-06', '', 'planned', 'perhaps')]
    walk, = count_frequencies(rows, active_day_frequency=True)
    assert (walk['recorded_days'], walk['recorded_occurrences']) == (1, 1)


def test_fresh_install_creates_the_event_directory(tmp_path):
    path = tmp_path / 'events' / 'memory_v2.db'
    MemoryV2Store(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        assert db.execute('SELECT 1 FROM memory_schema').fetchone()[0] == 1
