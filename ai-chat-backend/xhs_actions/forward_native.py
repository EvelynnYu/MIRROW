"""Resolve the exact previously read post before opening the native share sheet."""
import asyncio
from types import SimpleNamespace
from urllib.parse import quote

from wander_manager.xiaohongshu_adb import _scaled_swipe
from wander_manager.xhs_profile_navigation import profile_cards, normalized, identity
from xhs_interactions.post_identity import card_matches_locator, matches_locator
from xhs_interactions.post_navigation import _screen_dims
from xhs_interactions.native import InteractionBlocked, NativeInbox, dm_editor_state
from .visit import is_verified_post_in_visit, remember_verified_post


class ForwardPhone(NativeInbox):
    def matching_rows(self, label):
        return [r for r in self.rows if label in (r.get('text'), r.get('content-desc'))]

    async def refresh_after_back(self):
        if not await self.device.back():
            raise InteractionBlocked('back_failed')
        await asyncio.sleep(.6)
        await self.observe()

    async def open_author(self, account, locator):
        await self.home(account)
        uri = 'xhsdiscover://search/result?keyword=' + quote(locator['profile_id'], safe='')
        if not await self.device.launch('com.xingin.xhs', uri=uri):
            raise InteractionBlocked('author_search_failed')
        await self.observe()
        await self.click('用户')
        _, h = _screen_dims(self.rows)
        authors = [row for row in self.rows if row['box'][1] > h * 0.16 and
                   normalized(row.get('text', '')) == normalized(locator['note_author'])]
        if len(authors) != 1:
            raise InteractionBlocked('post_author_ambiguous')
        await self.tap(authors[0])
        if identity(SimpleNamespace(text='\n'.join(row.get('text', '') for row in self.rows))) != locator['profile_id']:
            raise InteractionBlocked('post_author_changed')

    async def open_original(self, account, locator):
        account_id = account.get('account_id', '')
        if is_verified_post_in_visit(account_id, locator):
            try:
                await self.observe()
                if self.root is not None and matches_locator(self.note_material(), locator):
                    return
            except InteractionBlocked:
                pass
        await self.open_author(account, locator)
        inspected = 0
        for _ in range(12):
            w, h = _screen_dims(self.rows)
            bottom_cutoff = h - round(h * 0.06)
            def candidates():
                cards = profile_cards(SimpleNamespace(root=self.root, available=True), locator['note_author'])
                return [c['bounds'] for c in cards if card_matches_locator(c['title'], locator)
                        and (c['bounds'][1]+c['bounds'][3])//2 < bottom_cutoff]
            for bounds in candidates():
                if bounds not in candidates():
                    raise InteractionBlocked('profile_listing_changed')
                inspected += 1
                if inspected > 24:
                    raise InteractionBlocked('post_search_budget')
                await self.tap({'box': bounds})
                for step in range(5):
                    note = self.note_material()
                    if matches_locator(note, locator):
                        remember_verified_post(account_id, locator)
                        return
                    if note or step == 4:
                        break
                    swipe_cmd = _scaled_swipe(w, h, 540, 1800, 540, 1200, 700)
                    await self.device.swipe(*(int(v) for v in swipe_cmd[3:]))
                    await self.observe()
                await self.refresh_after_back()
            if any(self.matching_rows(x) for x in ('到底了','没有更多笔记','没有更多了')):
                break
            swipe_cmd = _scaled_swipe(w, h, 540, 1800, 540, 700, 500)
            await self.device.swipe(*(int(v) for v in swipe_cmd[3:7]))
            await self.observe()
        raise InteractionBlocked('original_post_not_verified')

    async def leave_verified_chat(self):
        # Only our verified recipient chat; leave a human's draft in place.
        edits = [r for r in self.rows if r.get('class') == 'android.widget.EditText']
        if edits:
            state = dm_editor_state(self.rows, verified_chat=True)
            if state != 'empty':
                raise InteractionBlocked('dm_existing_editor_requires_attention' if state == 'draft'
                                         else 'existing_editor_requires_attention')
        header = {r.get('text', '') for r in self.rows if r.get('text') and r['box'][1]<250}
        await self.refresh_after_back()
        if (header & {r.get('text', '') for r in self.rows if r.get('text') and r['box'][1]<250} and
                any(r.get('class')=='android.widget.EditText' and r['box'][1]>1400 for r in self.rows)):
            await self.refresh_after_back()

    async def recipient_chat(self, account, recipient):
        await self.observe()
        if (any(r.get('class') == 'android.widget.EditText' and r['box'][1] > 600 for r in self.rows)
                and any(normalized(r.get('text', '')) == normalized(recipient['note_author']) and
                        r['box'][1] < 250 for r in self.rows)):
            await self.leave_verified_chat()
        await self.open_author(account, recipient)
        await self.click('发私信')
        headers = [r for r in self.rows if r['box'][1] < 250 and
                   normalized(r.get('text', '')) == normalized(recipient['note_author'])]
        if len(headers) != 1:
            raise InteractionBlocked('recipient_chat_unverified')

    def shared_cards(self, title, body=''):
        if title:
            return sorted((r for r in self.rows if r.get('text')==title and r['box'][1]>240
                           and r.get('class')!='android.widget.EditText'), key=lambda r:r['box'][1])
        compact_body = ' '.join(str(body or '').split())
        if not compact_body:
            return []
        matches = []
        for r in self.rows:
            if r['box'][1] <= 240 or r.get('class') == 'android.widget.EditText':
                continue
            txt = ' '.join((r.get('text') or '').split()).rstrip('.…')
            if len(txt) >= 6 and compact_body.startswith(txt):
                matches.append(r)
        return sorted(matches, key=lambda r: r['box'][1])

    async def wait_for_shared_card(self, title, baseline, name, body=''):
        for attempt in range(4):
            headers = [r for r in self.rows if r['box'][1]<250 and normalized(r.get('text', ''))==normalized(name)]
            if len(headers)!=1:
                raise InteractionBlocked('recipient_chat_unverified')
            cards = self.shared_cards(title, body=body)
            if len(cards)==baseline+1 and (len(cards)==1 or cards[-2]['box'][3]<=cards[-1]['box'][1]):
                return cards[-1]
            if len(cards)>baseline+1 or attempt==3:
                break
            await asyncio.sleep(.4)
            await self.observe()
        raise ValueError('尚未在人类伙伴私信中唯一核验到新帖子，已保留发送记录')

    async def prepare_forward(self, account, recipient, locator):
        await self.open_original(account, locator)
        controls = [r for r in self.rows if r.get('resource-id', '').endswith('/moreOperateIV')]
        if len(controls) != 1:
            raise InteractionBlocked('share_control_unavailable')
        await self.tap(controls[0])
        await self.click('私信好友')
        if not self.matching_rows('分享至'):
            raise InteractionBlocked('recipient_picker_unverified')
        await self.tap(self.find('搜索'))
        edits = [r for r in self.rows if r.get('class') == 'android.widget.EditText']
        name = normalized(recipient['note_author'])
        if len(edits) != 1 or not await self.device.set_text(edits[0]['box'], name):
            raise InteractionBlocked('recipient_search_failed')
        await asyncio.sleep(.8)
        await self.observe()
        _, h = _screen_dims(self.rows)
        matches = [r for r in self.rows if r.get('class') == 'android.widget.TextView' and
                   normalized(r.get('text', '')) == name and r['box'][1] > h * 0.15]
        if len(matches) != 1 or not self.matching_rows('分享至'):
            raise InteractionBlocked('recipient_not_unique')
        return matches[0]

    async def send_selected(self, row):
        await self.tap(row)
        # Some app versions submit directly when a recipient is tapped.
        buttons = [r for r in self.rows if r.get('text') == '发送' and r.get('enabled') == 'true']
        if len(buttons) == 1 and self.matching_rows('分享至'):
            await self.tap(buttons[0])
