"""One claim per verified source and recipient. Notices only follow verified DMs."""
import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from xhs_interactions.native import config
from xhs_interactions.post_comments import source_locator
from xhs_interactions.post_identity import display_title, matches_locator, source_ref
from xhs_interactions.store import digest
from xhs_publish.store import account_config
from wander_manager.xhs_accounts import user_account_name
from .forward_native import ForwardPhone

DB = Path(__file__).resolve().parents[1] / 'events' / 'xhs_forwards.db'
sender = None
_notice_lock = asyncio.Lock()


def connect():
    db = sqlite3.connect(DB, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE IF NOT EXISTS forwards (id TEXT PRIMARY KEY, session TEXT NOT NULL, '
               'title TEXT NOT NULL, baseline INTEGER NOT NULL, verified INTEGER DEFAULT 0, notified INTEGER DEFAULT 0)')
    return db


async def deliver_notices():
    if sender is None or not DB.exists():
        return
    async with _notice_lock:
        await _deliver_pending()


async def _deliver_pending():
    with closing(connect()) as db:
        for row in db.execute('SELECT * FROM forwards WHERE verified=1 AND notified=0').fetchall():
            try:
                result = await sender(row['session'], row['id'], event_type='xhs_forward',
                                      content=f"🍠 AI 已把《{row['title']}》转发到你的小红书私信。")
            except Exception as exc:
                logging.getLogger(__name__).warning('XHS reminder pending (%s)', type(exc).__name__)
                continue
            if result and (result.get('mutated') or result.get('reason') == 'already_persisted'):
                with db:
                    db.execute('UPDATE forwards SET notified=1 WHERE id=?', (row['id'],))


async def forward(session_id, node_id, *, path=None):
    locator = source_locator(node_id, session_id, path=path)
    return await _forward_locator(session_id, locator)


async def forward_interaction(session_id, interaction_id, store):
    from xhs_interactions.service import same_target
    from wander_manager.xhs_profile_navigation import normalized
    from types import SimpleNamespace
    from wander_manager.xhs_profile_navigation import identity
    item = store.get(interaction_id, session_id)
    account = account_config()
    if not item or item.get('account') != account or not item.get('target'):
        raise ValueError('interaction_requires_read')
    phone = ForwardPhone()
    phone.bind_inbox(store, session_id, account)
    with await phone.device.lease_async('xhs_forward_source', timeout=12):
        actual = await phone.open(item)
        if not same_target(actual, item['target']):
            raise ValueError('read_target_changed')
        authors = [row for row in phone.rows if row.get('text') == actual['note_author']
                   and 100 <= row['box'][1] < 250 and 200 <= row['box'][0] < 650]
        if len(authors) != 1:
            raise ValueError('post_author_ambiguous')
        await phone.tap(authors[0])
        names = [row.get('text','') for row in phone.rows]
        author_id = identity(SimpleNamespace(text='\n'.join(names)))
        if not author_id or normalized(actual['note_author']) not in {normalized(n) for n in names}:
            raise ValueError('post_author_changed')
    return await _forward_locator(session_id, dict(actual, profile_id=author_id), expected_account=account)


async def _forward_locator(session_id, locator, *, expected_account=None):
    account = account_config()
    if expected_account is not None and account != expected_account:
        raise ValueError('bound_account_changed')
    recipient = {'profile_id': config().get('human_account_id'), 'note_author': user_account_name()}
    if not recipient['profile_id']:
        raise ValueError('尚未绑定人类伙伴的小红书号')
    from .direct_messages import DirectMessageStore
    contacts = DirectMessageStore(DB.with_name('xhs_direct_messages.db'))
    if contacts.is_blocked(recipient['profile_id']):
        raise ValueError('此账号已在 MIRROW 拉黑')
    key = digest([session_id, account['account_id'], recipient['profile_id'], source_ref(locator)])
    card_title = locator['note_title']
    card_body = locator.get('note_body', '')
    shown_title = display_title(locator)
    phone = ForwardPhone()
    with closing(connect()) as db:
        def previous():
            return db.execute('SELECT * FROM forwards WHERE id=?', (key,)).fetchone()
        row = previous()
        if not row or not row['verified']:
            with await phone.device.lease_async('xhs_forward', timeout=12):
                row = previous()
                if not row:
                    await phone.recipient_chat(account, recipient)
                    baseline = len(phone.shared_cards(card_title, body=card_body))
                    await phone.leave_verified_chat()
                    selected = await phone.prepare_forward(account, recipient, locator)
                    if contacts.is_blocked(recipient['profile_id']):
                        raise ValueError('此账号已在 MIRROW 拉黑')
                    with db:
                        db.execute('INSERT INTO forwards(id,session,title,baseline) VALUES(?,?,?,?)',
                                   (key, session_id, shown_title, baseline))
                    await phone.send_selected(selected)
                    row = previous()
                if not row['verified']:
                    await phone.recipient_chat(account, recipient)
                    card = await phone.wait_for_shared_card(card_title, row['baseline'], recipient['note_author'], body=card_body)
                    await phone.tap(card)
                    for attempt in range(6):
                        if matches_locator(phone.note_material(), locator):
                            break
                        if attempt==5:
                            raise ValueError('私信中的笔记正文尚未核验')
                        await phone.device.swipe(540,1800,540,1200,700)
                        await phone.observe()
                    with db:
                        db.execute('UPDATE forwards SET verified=1 WHERE id=?', (key,))
    await deliver_notices()
    return f'已转发《{shown_title}》到人类伙伴的小红书私信。'
