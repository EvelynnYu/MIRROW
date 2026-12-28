"""Synthetic SQLite only: no session files, production services or models."""
import ast
import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from message_search import MessageSearchType, search_messages


class MessageSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / 'search.db')
        self.conn = sqlite3.connect(self.path)
        self.addCleanup(self.conn.close)
        self.conn.executescript('''CREATE TABLE conversation_messages (
            id INTEGER PRIMARY KEY, message_id TEXT, session_id TEXT,
            timestamp TEXT, role TEXT, content TEXT, event_type TEXT,
            images TEXT, voice_attachment TEXT, long_text_card TEXT, tool_calls TEXT);
            CREATE INDEX idx_session ON conversation_messages(session_id,timestamp);''')

    def row(self, message_id, **values):
        data = dict(message_id=message_id, session_id='main', timestamp='2026-10-24T12:00:00',
                    role='user', content='')
        data.update(values)
        data = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in data.items()}
        self.conn.execute(f"INSERT INTO conversation_messages ({','.join(data)}) VALUES ({','.join('?' for _ in data)})", tuple(data.values()))
        self.conn.commit()

    def search(self, q='', kind='all', **kwargs):
        return search_messages(self.path, 'main', q, message_type=kind, **kwargs)

    def ids(self, q='', kind='all', **kwargs):
        return {hit['id'] for hit in self.search(q, kind, **kwargs)['items']}

    def test_empty_keyword_voice_without_transcript_and_pending_voice(self):
        self.row('voice', voice_attachment={'path': '/audio/test.wav'})
        self.row('pending', role='assistant', tool_calls=[{'tool': 'send_voice', 'extra_data': {'voice_text': '月光你好'}}])
        self.row('text', content='月光你好')
        self.assertEqual({'voice', 'pending'}, self.ids(kind='voice'))
        self.assertEqual({'pending'}, self.ids('月光', 'voice'))
        self.assertEqual({'text'}, self.ids(kind='text'))

    def test_card_body_and_keyword_type_intersection(self):
        self.row('card', long_text_card={'title': '小书', 'body': '前文' * 300 + '深处的月光'})
        self.row('music', role='assistant', tool_calls=[{'tool': 'music', 'extra_data': {'music_card': {'name': '月光', 'artist': '演唱者'}}}])
        self.row('xhs', role='assistant', tool_calls=[{'tool': 'xhs', 'extra_data': {'xhs_post_card': {'title': '花园', 'body': '园丁'}}}])
        self.row('plain', content='月光')
        self.assertEqual({'card', 'music'}, self.ids('月光', 'card'))
        self.assertEqual({'xhs'}, self.ids('园丁', 'card'))
        hit = self.search('深处', 'card')['items'][0]
        self.assertIn('深处', hit['snippet'])
        self.assertLess(len(hit['snippet']), 150)

    def test_images_and_malformed_legacy_metadata(self):
        self.row('image', images=[{'filename': '旅行.png', 'url': 'SECRET_URL'}])
        self.row('broken', content='正常原文', images='not json', tool_calls='[{', voice_attachment='[]')
        self.assertEqual({'image'}, self.ids(kind='image'))
        self.assertEqual({'image'}, self.ids('旅行', 'image'))
        self.assertEqual(set(), self.ids('SECRET_URL'))
        self.assertEqual({'broken'}, self.ids('正常'))

    def test_event_payload_keys_and_visible_source_fields(self):
        self.row('workshop', role='event', tool_calls=[{'tool': 'event', 'extra_data': {'workshop': {'title': '手工作品', 'summary': '作品简介', 'job_id': 'NOT_SEARCHABLE'}}}])
        self.assertEqual({'workshop'}, self.ids(kind='event'))
        self.assertEqual({'workshop'}, self.ids('手工作品', 'event'))
        self.assertEqual({'workshop'}, self.ids('作品简介', 'event'))
        self.assertFalse(self.ids('NOT_SEARCHABLE'))

    def test_tools_and_hidden_specialized_results(self):
        self.row('tool', role='assistant', tool_calls=[{'tool': 'timer', 'description': '计时器', 'result': '提醒设置成功', 'parameters': {'secret': 'NOT_SEARCHABLE'}}])
        self.row('social', role='assistant', tool_calls=[{'tool': 'manage_social_feed', 'result': 'NOT_SEARCHABLE', 'description': 'NOT_SEARCHABLE'}])
        self.assertEqual({'tool', 'social'}, self.ids(kind='tool'))
        self.assertEqual({'tool'}, self.ids('提醒设置', 'tool'))
        self.assertEqual({'social'}, self.ids('打开了共域'))
        self.assertFalse(self.ids('NOT_SEARCHABLE'))

    def test_independent_tool_event_and_mixed_attachments(self):
        self.row('tool-event', role='event', event_type='tool_event', tool_calls=[{'tool': 'timer', 'description': '定时通知'}])
        self.row('mixed', content='图片附言', images=[{'filename': '图.png'}], long_text_card={'title': '分享卡'})
        self.assertEqual({'tool-event'}, self.ids('定时通知', 'tool'))
        self.assertEqual({'mixed'}, self.ids('图片附言', 'card'))
        self.assertEqual({'mixed'}, self.ids('图片附言', 'image'))
        self.assertFalse(self.ids(kind='text'))  # The UI explicitly calls this pure text.

    def test_card_subtypes_cover_both_speakers_and_all_public_cards(self):
        for kind, subtype in [('xhs', 'post'), ('music', 'music'), ('', 'long_text'), ('future', 'other')]:
            self.row('user-' + subtype, long_text_card={'kind': kind, 'title': '月光分享', 'body': '卡片正文'})
        for name, extra in [
            ('post', {'xhs_post_card': {'title': '月光帖子', 'comment_draft': '评论草稿文字'}}),
            ('music', {'music_card': {'name': '月光歌曲', 'artist': '演唱者'}}),
            ('pending-music', {'attachment_kind': 'music', 'attachment_status': 'pending'}),
        ]:
            self.row('ai-' + name, role='assistant', tool_calls=[{'tool': 'share', 'extra_data': extra}])
        self.assertEqual(7, len(self.ids(kind='card')))
        self.assertEqual({'user-post', 'ai-post'}, self.ids(kind='card_post'))
        self.assertEqual({'user-music', 'ai-music', 'ai-pending-music'}, self.ids(kind='card_music'))
        self.assertEqual({'user-long_text'}, self.ids(kind='card_long_text'))
        self.assertEqual({'user-other'}, self.ids(kind='card_other'))
        self.assertEqual({'ai-post'}, self.ids('评论草稿', 'card_post'))

    def test_subtype_pagination_over_100_and_keyword_intersection(self):
        for index in range(125):
            self.row(f'post-{index}', long_text_card={'kind': 'xhs', 'title': '月光', 'body': '帖子'})
            self.row(f'music-{index}', long_text_card={'kind': 'music', 'title': '月光', 'body': '歌曲'})
        found = []
        cursor = {}
        while True:
            page = self.search('月光', 'card_post', **cursor)
            found.extend(hit['id'] for hit in page['items'])
            if not page['has_more']:
                break
            cursor = {'before_ts': page['next_cursor']['timestamp'], 'before_row_id': page['next_cursor']['row_id']}
        self.assertEqual(125, len(set(found)))
        self.assertTrue(all(item.startswith('post-') for item in found))

    def test_paging_over_100_equal_timestamps_delete_cursor_insert_new(self):
        for index in range(135):
            self.row(f'voice-{index}', voice_attachment={'path': 'audio'})
        self.row('other-session', session_id='other', voice_attachment={'path': 'audio'})
        page = self.search(kind='voice')
        found = [item['id'] for item in page['items']]
        self.assertEqual(50, len(found))
        self.conn.execute('DELETE FROM conversation_messages WHERE message_id=?', (found[-1],))
        self.conn.commit()
        self.row('new-voice', voice_attachment={'path': 'audio'})
        while page['has_more']:
            cursor = page['next_cursor']
            page = self.search(kind='voice', before_ts=cursor['timestamp'], before_row_id=cursor['row_id'])
            found += [item['id'] for item in page['items']]
        self.assertEqual(135, len(found))
        self.assertEqual(135, len(set(found)))
        self.assertNotIn('new-voice', found)
        self.assertNotIn('other-session', found)

    def test_literal_query_and_validation(self):
        self.row('literal', content='100%_done')
        self.row('ordinary', content='anything')
        self.assertEqual({'literal'}, self.ids('%_'))
        for kwargs in ({}, {'message_type': 'unsupported'}, {'date_from': 'bad'}, {'date_to': '2026-02-30'}, {'date_from': '2026-05-10', 'date_to': '2026-05-09'}):
            with self.assertRaises(ValueError):
                search_messages(self.path, 'main', **kwargs)

    def test_date_range_timezone_and_pagination(self):
        self.row('may09-utc', timestamp='2026-05-09T15:59:59Z', content='五月九号')
        self.row('may10-utc-offset', timestamp='2026-05-09T16:06:00+00:00', content='五月十号凌晨零点')
        self.row('may10-z', timestamp='2026-05-09T16:06:44Z', role='assistant', content='凌晨回复')
        self.row('may10-naive', timestamp='2026-05-10T00:05:00', content='无时区凌晨')
        self.row('may10-local', timestamp='2026-05-10T23:59:59+08:00', role='assistant', content='月光晚安',
                 voice_attachment={'path': 'audio/night.wav'})
        self.row('may11-local', timestamp='2026-05-11T00:00:00+08:00', content='五月十一号')

        self.assertEqual({'may09-utc'}, self.ids(date_from='2026-05-09', date_to='2026-05-09'))
        self.assertEqual(
            {'may10-utc-offset', 'may10-z', 'may10-naive', 'may10-local'},
            self.ids(date_from='2026-05-10', date_to='2026-05-10'),
        )
        self.assertEqual(
            {'may09-utc', 'may10-utc-offset', 'may10-z', 'may10-naive', 'may10-local'},
            self.ids(date_to='2026-05-10'),
        )
        self.assertEqual({'may11-local'}, self.ids(date_from='2026-05-11'))
        self.assertEqual({'may10-local'}, self.ids('月光', date_from='2026-05-10', date_to='2026-05-10'))
        self.assertEqual({'may10-local'}, self.ids(kind='voice', date_from='2026-05-10', date_to='2026-05-10'))

        for index in range(60):
            self.row(f'apr27-{index}', timestamp=f'2026-04-27T12:{index:02d}:00+08:00', content=f'记录 {index}')
        found = []
        cursor = {}
        while True:
            page = self.search(date_from='2026-04-27', date_to='2026-04-27', **cursor)
            found.extend(hit['id'] for hit in page['items'])
            if not page['has_more']:
                break
            cursor = {'before_ts': page['next_cursor']['timestamp'], 'before_row_id': page['next_cursor']['row_id']}
        self.assertEqual(60, len(set(found)))
        self.assertTrue(all(item.startswith('apr27-') for item in found))

    def test_actual_route_validation_and_forwarding_without_app_startup(self):
        from fastapi import FastAPI, APIRouter, Query, HTTPException
        from fastapi.testclient import TestClient
        source = Path(__file__).parents[1] / 'routers' / 'session_router.py'
        function = next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
                        if isinstance(n, ast.AsyncFunctionDef) and n.name == 'search_session_messages')
        router = APIRouter()
        async def metadata(session_id):
            return {} if session_id == 'missing' else {'id': session_id}
        manager = SimpleNamespace(get_session_metadata=metadata)
        chronicle = SimpleNamespace(search_session_messages=lambda *args: search_messages(self.path, *args))
        namespace = dict(router=router, Query=Query, HTTPException=HTTPException, asyncio=asyncio,
                         MessageSearchType=MessageSearchType, get_global_session_manager=lambda: manager)
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
        app = FastAPI()
        app.include_router(router)
        self.row('voice', voice_attachment={'path': 'audio'})
        self.row('april', timestamp='2026-04-27T11:10:52+00:00', content='四月聊天')
        with patch.dict('sys.modules', {'event_chronicle': SimpleNamespace(get_global_chronicle=lambda: chronicle)}), TestClient(app) as client:
            url = '/main/messages/search'
            self.assertEqual(400, client.get(url).status_code)
            self.assertEqual(400, client.get(url, params={'date_from': 'bad'}).status_code)
            self.assertEqual(400, client.get(url, params={'date_from': '2026-04-28', 'date_to': '2026-04-27'}).status_code)
            self.assertEqual(422, client.get(url, params={'message_type': 'bad'}).status_code)
            self.assertEqual(404, client.get('/missing/messages/search', params={'message_type': 'voice'}).status_code)
            result = client.get(url, params={'message_type': 'voice'})
            self.assertEqual(200, result.status_code)
            self.assertEqual('voice', result.json()['items'][0]['id'])
            by_date = client.get(url, params={'date_from': '2026-04-27', 'date_to': '2026-04-27'})
            self.assertEqual(200, by_date.status_code)
            self.assertEqual(['april'], [item['id'] for item in by_date.json()['items']])


if __name__ == '__main__':
    unittest.main()
