"""Observed XHS inbox, original-comment binding and native reply execution."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta, time as day_time
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from xhs_publish.publisher import NativePublisher, nodes, labels, display_text, PublicationBlocked
from xhs_publish.store import ROOT, account_config, now
from .service import InteractionBlocked
from .store import digest
from .ui_selectors import (
    COMMENT_LAYOUT_SUFFIX,
    COMMENT_PLACEHOLDERS as _COMMENT_PLACEHOLDERS,
    CREATION_MARKERS as _CREATION_MARKERS,
    SEARCH_TABS as _SEARCH_TABS,
    XHS_PACKAGE,
)

CONFIG_PATH=ROOT/'events'/'xhs_interactions_config.json'
UI_CONTRACT='xhs-native-interactions-v1'
ZONE=ZoneInfo('Asia/Shanghai')
ACTIONS={'评论了你的笔记':'comment','在评论中@了你':'mention','回复了你的评论':'comment'}

def dm_editor_state(items, *, verified_chat=False):
    """Classify a native chat composer separately from buttons on message cards."""
    edits = [n for n in items if n.get('class') == 'android.widget.EditText']
    if len(edits) != 1 or edits[0].get('package') != 'com.xingin.xhs':
        return 'unknown'
    editor = edits[0]
    left, top, right, bottom = box(editor)
    if not verified_chat and (top <= 600 or not any(n.get('class') == 'androidx.recyclerview.widget.RecyclerView'
                             and 0 < box(n)[1] < 500 < box(n)[3] <= top for n in items)):
        return 'unknown'
    text = editor.get('text', '')
    if not text or editor.get('showing-hint') == 'true':
        return 'empty'
    if text.strip() in ('发消息…', '发消息...', '发消息') or text == editor.get('hint'):
        for n in items:
            if '发送' in (n.get('text'), n.get('content-desc')) and n.get('enabled') != 'false':
                x1, y1, _, y2 = box(n)
                if x1 >= right and y1 < bottom and y2 > top:
                    return 'draft'
        return 'empty'
    return 'draft'





def is_comment_layout_trigger(row, rows) -> bool:
    """Return True for XHS commentLayout's non-focusable bottom EditText trigger pill."""
    if (
        row.get('class') != 'android.widget.EditText'
        or row.get('package') not in {'', XHS_PACKAGE}
        or row.get('clickable') != 'true'
        or row.get('enabled') != 'true'
        or row.get('focused') == 'true'
        or row.get('focusable') == 'true'
    ):
        return False
    eb = row.get('box') or box(row)
    if not eb or eb[2] <= eb[0] or eb[3] <= eb[1]:
        return False
    for container in rows:
        if not (container.get('resource-id') or '').endswith(COMMENT_LAYOUT_SUFFIX):
            continue
        cb = container.get('box') or box(container)
        if cb and cb[2] > cb[0] and cb[3] > cb[1] and cb[0] <= eb[0] and cb[1] <= eb[1] and eb[2] <= cb[2] and eb[3] <= cb[3]:
            return True
    return False


def is_safe_back_editor(rows) -> bool:
    """Return True only when every EditText is a safe-to-dismiss search or empty comment bar."""
    if any(row.get(key) in _CREATION_MARKERS for row in rows for key in ('text', 'content-desc')):
        return False
    edits = [row for row in rows if row.get('class') == 'android.widget.EditText']
    if not edits:
        return True
    dm_state = dm_editor_state(rows)
    if dm_state == 'draft':
        return False
    if dm_state == 'empty':
        return True
    if len(edits) != 1:
        return False
    editor = edits[0]
    if editor.get('package') not in {'', 'com.xingin.xhs'}:
        return False
    ebox = editor.get('box') or box(editor)
    if not ebox or ebox[2] <= ebox[0] or ebox[3] <= ebox[1]:
        return False
    screen_height = max([1920, *[((r.get('box') or box(r))[3]) for r in rows]])
    all_labels = {
        row.get(k, '').strip()
        for row in rows
        for k in ('text', 'content-desc')
        if row.get(k, '').strip()
    }
    if ebox[1] < screen_height * 0.16 and ebox[3] < screen_height * 0.22:
        has_search_affordance = (
            bool(all_labels & _SEARCH_TABS)
            or any(lbl in {'搜索', '取消', '全部结果'} or '搜索' in lbl or '清除' in lbl for lbl in all_labels)
        )
        if has_search_affordance:
            return True
    etext = (editor.get('text') or '').strip()
    ehint = (editor.get('hint') or '').strip()
    is_empty_comment = (
        not etext
        or editor.get('showing-hint') == 'true'
        or etext == ehint
        or etext in _COMMENT_PLACEHOLDERS
        or bool(re.fullmatch(r'回复\s*@.+?[：:]', etext))
        or is_comment_layout_trigger(editor, rows)
    )
    if is_empty_comment:
        send_btns = [r for r in rows if r is not editor and (r.get('text') or '').strip() == '发送']
        if not send_btns or all(b.get('enabled') == 'false' for b in send_btns):
            return True
    return False


def _fallback_day_compatible(expected_day: str, candidate_day: str) -> bool:
    if candidate_day == 'unresolved_date' or not expected_day or expected_day == 'unresolved_date':
        return True
    try:
        from datetime import date
        return abs((date.fromisoformat(candidate_day) - date.fromisoformat(expected_day)).days) <= 1
    except ValueError:
        return False


def config():
    try:
        value=json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        if not isinstance(value,dict): return {}
        if value.get('account')!=account_config() or value.get('ui_contract')!=UI_CONTRACT:
            return {}
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError,TypeError):
        return {}

def available():
    return config().get('ready') is True

def box(node):
    values=list(map(int,re.findall(r'\d+',node.get('bounds',''))))
    return values if len(values)==4 else [0,0,0,0]

def as_row(node):
    value=dict(node.attrib);value['box']=box(node);return value

def text(node):
    return node.get('text','')

def source_day(label,observed):
    """Only assign a calendar identity when the native display proves its day."""
    label=label.strip()
    if label=='刚刚':
        lower,upper=observed-timedelta(minutes=1),observed
    elif m:=re.fullmatch(r'(\d+)(分钟|小时|秒)前',label):
        step={'分钟':timedelta(minutes=1),'小时':timedelta(hours=1),'秒':timedelta(seconds=1)}[m[2]]
        lower,upper=observed-step*(int(m[1])+1),observed-step*int(m[1])
    elif m:=re.fullmatch(r'(今天|昨天|前天)(?:\s*(\d{1,2}):(\d{2}))?',label):
        day=observed.date()-timedelta(days={'今天':0,'昨天':1,'前天':2}[m[1]])
        lower=datetime.combine(day,day_time(int(m[2] or 0),int(m[3] or 0)),ZONE)
        upper=lower if m[2] else datetime.combine(day,day_time.max,ZONE)
    elif m:=re.fullmatch(r'(\d+)天前',label):
        days=int(m[1])
        if days<=0: return None
        day=observed.date()-timedelta(days=days)
        lower=datetime.combine(day,day_time.min,ZONE)
        upper=datetime.combine(day,day_time.max,ZONE)
    elif m:=re.fullmatch(r'(\d{1,2}):(\d{2})',label):
        lower=upper=datetime.combine(observed.date(),day_time(int(m[1]),int(m[2])),ZONE)
    elif m:=re.fullmatch(r'(\d{2})-(\d{2})(?:\s+(\d{1,2}):(\d{2}))?',label):
        year=observed.year
        day=datetime(year,int(m[1]),int(m[2]),tzinfo=ZONE).date()
        if day>observed.date(): day=day.replace(year=year-1)
        lower=datetime.combine(day,day_time(int(m[3] or 0),int(m[4] or 0)),ZONE)
        upper=lower if m[3] else datetime.combine(day,day_time.max,ZONE)
    else:
        return None
    if lower.date()!=upper.date(): return None
    return lower.date().isoformat(),lower,upper

def inbox_rows(root,observed):
    parents={c:p for p in root.iter() for c in p}
    result=[]
    for action in root.iter('node'):
        if text(action) not in ACTIONS: continue
        row=action
        while row in parents and row.get('clickable')!='true': row=parents[row]
        if row.get('class')!='android.widget.LinearLayout': continue
        children=[n for n in row.iter('node') if text(n)]
        clicked=[n for n in children if n.get('clickable')=='true' and n.get('class')=='android.widget.TextView']
        author=next((text(n).strip() for n in clicked if box(n)[1]<box(action)[1]),'')
        line=parents.get(action)
        time_nodes=[n for n in line.iter('node') if n is not action and text(n)] if line is not None else []
        stamp=next((source_day(text(n),observed) for n in time_nodes if source_day(text(n),observed)),None)
        body_nodes=[n for n in children if box(n)[1]>=box(action)[3]
                    and box(n)[0]==box(action)[0]]
        body=next((text(n).strip() for n in body_nodes if text(n).strip()),'')
        kind=ACTIONS[text(action)]
        day=stamp[0] if stamp else 'unresolved_date'
        supported=bool(author and stamp and body and not body.endswith(('…','...')))
        ref=digest(['xhs-ui-notification-v1',author,text(action),body,day])
        result.append({'source_ref':ref,'kind':kind,'actor_name':author,'notification_text':body,
                       'native_action':text(action),'source_day':day,'source_time':stamp[1].isoformat() if stamp else '','native_time_label':text(time_nodes[0]) if time_nodes else '',
                       'observed_at':observed.isoformat(),'identity_basis':'visible_notification_fields_and_day',
                       '_node':row,'_body':next((n for n in body_nodes if text(n).strip()==body),None),
                       '_lower':stamp[1] if stamp else None,'_upper':stamp[2] if stamp else None,
                       '_supported':supported})
    counts=Counter(x['source_ref'] for x in result)
    return result,{key for key,count in counts.items() if count>1}

_REPLY_ACTION_RE = re.compile(r'(?:^|\s)回复(?:\s+翻译)?$')


def _is_reply_action_label(value: str) -> bool:
    return bool(_REPLY_ACTION_RE.search(value.strip()))


def _reply_word_subbox(lbl: str, bounds: list[int]) -> list[int] | None:
    x1, y1, x2, y2 = bounds
    if x2 <= x1 or y2 <= y1:
        return None
    if lbl == '回复':
        return [x1, y1, x2, y2]
    if lbl.endswith('回复'):
        rx1 = max(x1, x2 - min(110, max(44, (x2 - x1) // 3)))
        return [rx1, y1, x2, y2] if x2 > rx1 else None
    match = re.search(r'(?:^|\s)(回复)(?:\s+翻译)?$', lbl)
    if not match:
        return None

    def _w(s: str) -> int:
        return sum(2 if ord(ch) > 127 else 1 for ch in s)

    total = _w(lbl)
    if total <= 0:
        return None
    start_w = _w(lbl[:match.start(1)])
    end_w = _w(lbl[:match.end(1)])
    width = x2 - x1
    rx1 = x1 + round(width * start_w / total)
    rx2 = x1 + round(width * end_w / total)
    return [rx1, y1, rx2, y2] if rx2 > rx1 else None


def comment_rows(root):
    parents={c:p for p in root.iter() for c in p}
    found={}
    for body in root.iter('node'):
        if body.get('class')!='android.widget.TextView' or body.get('long-clickable')!='true' or not text(body).strip():continue
        row=body
        while row in parents and row.get('clickable')!='true': row=parents[row]
        if row.get('class')!='android.widget.LinearLayout': continue
        times=[n for n in row.iter('node') if _is_reply_action_label(text(n)) and n is not body]
        authors=[n for n in row.iter('node') if n.get('class')=='android.widget.TextView'
                 and n.get('clickable')=='true' and text(n).strip() and box(n)[1]<=box(body)[1]]
        if not times or not authors:continue
        author=next((n for n in authors if box(n)[0]==box(body)[0]),authors[0])
        key=tuple(box(row))
        found[key]={'actor_name':text(author).strip(),'text':text(body),'node':body,'row':row}
    return list(found.values())

def _norm_hspaces(value: str) -> str:
    return re.sub(r'[ \t\u00a0]+', ' ', value.strip())


def matches_notification_comment(body, incoming, account_name):
    actual = body.strip()
    expected = incoming['notification_text'].strip()
    if actual == expected or _norm_hspaces(actual) == _norm_hspaces(expected):
        return True
    if incoming.get('kind') == 'comment' and account_name:
        prefix = re.match(rf'^回复\s*@?{re.escape(account_name)}\s*[：:]\s*', actual)
        if prefix:
            tail = actual[prefix.end():]
            if tail == expected or _norm_hspaces(tail) == _norm_hspaces(expected):
                return True
    return False


def reply_text_matches(actual, expected, *, reply_to=''):
    # Observed native comment TextViews append one presentation separator and
    # may insert extra whitespace between rendered spans (for example an
    # entity/topic-looking phrase).  Compare the authored characters with
    # whitespace ignored entirely; non-whitespace characters must still match
    # in order and in full.
    def core_matches(candidate):
        if candidate == expected or candidate == expected + ' ':
            return True
        if candidate.endswith(' '):
            candidate = candidate[:-1]
        if not candidate or not expected or candidate[-1].isspace() != expected[-1].isspace():
            return False
        # Preserve authored line breaks. Native styled spans may add horizontal
        # spacing inside a line, but two presentation suffixes are ambiguous.
        return [line.replace(' ', '') for line in candidate.split('\n')] == [
            line.replace(' ', '') for line in expected.split('\n')]

    if core_matches(actual):
        return True
    if reply_to:
        prefix = re.match(rf'^回复\s*@?{re.escape(reply_to)}\s*[：:][ \t]*', actual)
        if prefix:
            return core_matches(actual[prefix.end():])
    return False


def in_reply_thread(root, parent, child):
    if child['row'] in list(parent['row'].iter()):
        return child['row'] is not parent['row']
    # This XHS build renders indented replies as adjacent RecyclerView items,
    # rather than descendants of the clickable parent-comment item.
    parents={c:p for p in root.iter() for c in p}
    container=parents.get(parent['row'])
    if (container is None or parents.get(child['row']) is not container
            or container.get('class')!='androidx.recyclerview.widget.RecyclerView'):
        return False
    siblings=list(container);start=siblings.index(parent['row']);end=siblings.index(child['row'])
    if end<=start:return False
    known={r['row']:r for r in comment_rows(root)}
    original=box(parent['row']);body=box(parent['node']);previous=original[3]
    parent_indented = original[0] > box(container)[0] + 16
    for row in siblings[start+1:end+1]:
        candidate=known.get(row)
        if candidate is None:return False
        bounds=box(row)
        if parent_indented:
            if (bounds[0]<original[0] or bounds[2]!=original[2] or bounds[1]<previous
                    or box(candidate['node'])[0]<body[0]):return False
        elif (bounds[0]<=original[0] or bounds[2]!=original[2] or bounds[1]<previous
                or box(candidate['node'])[0]<=body[0]):return False
        previous=bounds[3]
    return True

class NativeInbox(NativePublisher):
    def __init__(self,device=None,*,since=None):
        super().__init__(device)
        self.root=None
        self.since_override=since
        self.last_target=None
        self.window = None
        self.badge_report = None
        self.visible_dm_unread = 0
        self.dm_candidates_observed = False
    async def observe(self):
        raw=await self.device.ui_dump()
        try:self.root=ET.fromstring(raw)
        except (ET.ParseError,TypeError):raise InteractionBlocked('ui_unavailable') from None
        self.rows=nodes(raw)
        from .unread import observe_labels
        observe_labels(row.get('content-desc', '') for row in self.rows)
        if not self.rows or not any(n.get('package')=='com.xingin.xhs' for n in self.root.iter('node')):
            raise InteractionBlocked('xhs_window_unavailable')
        if any(x in labels(self.rows) for x in ('拖动滑块完成拼图','请完成安全验证','请输入验证码','手机号登录')):
            raise InteractionBlocked('authentication_or_verification_required')
        return self.rows
    async def home(self,account):
        if await self.device.get_state()!='device':raise InteractionBlocked('device_disconnected')
        battery=await self.device.battery()
        if battery.get('level') is None or (battery['level']<20 and not battery.get('charging')):
            raise InteractionBlocked('battery_unavailable_or_low')
        if not await self.device.wake():
            raise InteractionBlocked('device_unlock_failed')
        await self.device.launch('com.xingin.xhs',component='.index.v2.IndexActivityV2')
        # The app restores its last screen.  Leave a settle window, then return
        # to the main tabs; a back press without waiting dumps the old screen
        # and makes every retry observe the same non-home page.
        await asyncio.sleep(1.0)
        await self.observe()
        for _ in range(24):
            edits=[a for a in self.rows if a.get('class')=='android.widget.EditText']
            editor_state = dm_editor_state(self.rows) if edits else 'unknown'
            if editor_state == 'draft':
                raise InteractionBlocked('dm_existing_editor_requires_attention')
            if edits:
                if not is_safe_back_editor(self.rows):
                    raise InteractionBlocked('existing_editor_requires_attention')
                await self.device.back()
                await asyncio.sleep(.45)
                await self.observe()
                continue
            if any(a.get('content-desc')=='我' and a['box'][1] > max(r['box'][3] for r in self.rows)*.8 for a in self.rows):
                break
            if any(x in labels(self.rows) for x in ('预览','下一步','发笔记','存草稿')):
                raise InteractionBlocked('existing_editor_requires_attention')
            await self.device.back()
            await asyncio.sleep(.7)
            await self.observe()
        else:
            raise InteractionBlocked('home_navigation_failed')
        try:
            await self.click('我',desc=True)
        except PublicationBlocked as exc:
            raise InteractionBlocked('home_navigation_failed') from exc
        if (not any('小红书号' in label for label in labels(self.rows)) and
                any(row['content-desc']=='我' and row.get('selected')=='true' for row in self.rows)):
            from .post_navigation import scaled_swipe
            await scaled_swipe(self, 520, 590, 520, 1850, 500)
            await asyncio.sleep(.4)
            await self.observe()
        if account['account_name'] not in labels(self.rows) or not any(
            re.sub(r'\s','',x)=='小红书号：'+account['account_id'] for x in labels(self.rows)):
            raise InteractionBlocked('interaction_account_mismatch')
    def bind_inbox(self, store, session, account):
        from .unread import InboxWindow
        self.window = InboxWindow(store, session, account)

    async def inbox(self,account,*,history=False):
        await self.home(account)
        bottom=max(a['box'][3] for a in self.rows)
        buttons=[a for a in self.rows if re.fullmatch(r'消息(?:[，,](?:\d+\+?条)?未读)?',a.get('content-desc',''))
                 and a['box'][1]>bottom*.8]
        if len(buttons)!=1:raise InteractionBlocked('message_entry_ambiguous')
        await self.tap(buttons[0])
        if self.window is not None:
            from .unread import comment_badge
            badge = comment_badge(self.root)
            from xhs_actions.direct_messages import DirectMessageStore, record_visible_unread
            dm_store = DirectMessageStore()
            self.dm_candidates_observed = bool(record_visible_unread(self.root, self.window.session, account, store=dm_store))
            self.visible_dm_unread = len(dm_store.interactive_pending(self.window.session))
            window = self.window.before_entry(badge)
            if not history and not window:
                self.badge_report = ('badge_clear' if badge is not None else 'badge_unavailable', [])
                return
            if badge is None and not window:
                raise InteractionBlocked('comment_badge_unavailable')
        await self.click('评论和@')
        if '收到的评论和@' not in labels(self.rows):raise InteractionBlocked('interaction_inbox_unrecognized')
        if self.window is not None and window:
            self.window.entered(window)
            self.badge_report = await self.collect_window(window)
            if history:
                # A collection pass may have scrolled. Re-enter at the top before locating.
                await self.device.back()
                await asyncio.sleep(.4)
                await self.observe()
                next_window = self.window.before_entry(comment_badge(self.root))
                await self.click('评论和@')
                if next_window:
                    self.window.entered(next_window)
                if '收到的评论和@' not in labels(self.rows):
                    raise InteractionBlocked('interaction_inbox_unrecognized')
        if history and '查看历史消息' in labels(self.rows):await self.click('查看历史消息')

    async def collect_window(self, window):
        stored = self.window.store.known_sources(self.window.session, self.window.account['account_id'])
        frontier = stored - set(window['refs'])
        collected = []
        previous = None
        # Once the app clears a badge, some builds place the captured rows behind
        # “查看历史消息”. Only extend a resumed window through a saved overlap.
        resume_refs = set(window['refs'])
        history_opened = False
        need_anchor = False
        cutoff = datetime.fromisoformat(self.since_override or config()['since'])
        any_uncertain = False
        hit_clean_boundary = False
        parsed = []
        # On the next visit, cross already recorded pages to reach new material.
        for page in range(1, window['pages'] + 7):
            parsed, ambiguous = inbox_rows(self.root, datetime.now(ZONE))
            page_key = tuple(item['source_ref'] for item in parsed)
            history_edge = '查看历史消息' in labels(self.rows)
            if not parsed and history_edge and resume_refs and not history_opened:
                await self.click('查看历史消息')
                history_opened = need_anchor = True
                continue
            if not parsed or page_key == previous:
                break
            previous = page_key
            saved = set(window['refs'])
            found = []
            boundary = False
            uncertain = False
            for item in parsed:
                ref = item['source_ref']
                if need_anchor:
                    if ref not in resume_refs:
                        continue
                    need_anchor = False
                if not item['_supported'] or ref in ambiguous:
                    uncertain = True
                    break
                if ref in frontier or item['_lower'] < cutoff:
                    boundary = True
                    break
                if ref in saved:
                    continue
                if len(saved) >= window['expected'] and not window['lower_bound']:
                    break
                found.append({k:v for k,v in item.items() if not k.startswith('_')})
                saved.add(ref)
            self.window.record_page(window, found, page)
            collected.extend(found)
            at_end = any(label in labels(self.rows) for label in
                         ('查看历史消息', '没有更多了', '没有更多消息了', '- 到底了 -'))
            any_uncertain = any_uncertain or uncertain
            if not uncertain and (boundary or at_end):
                hit_clean_boundary = True
            if (not uncertain and len(saved) >= window['expected'] and
                    (not window['lower_bound'] or boundary or at_end)):
                self.window.finish()
                return 'new_notifications', collected
            if not uncertain and not boundary and history_edge and resume_refs and not history_opened:
                await self.click('查看历史消息')
                history_opened = need_anchor = True
                previous = None
                continue
            if uncertain or boundary or at_end:
                break
            from .post_navigation import scaled_swipe
            await scaled_swipe(self, 540, 1800, 540, 650)
            await self.observe()
        if not any_uncertain and not collected and (hit_clean_boundary or not parsed):
            if self.window.record_empty_boundary(window):
                return 'new_notifications', collected
        return 'unread_gap', collected
    async def scan(self,account,*,known_sources=(),scope='new'):
        value=self.since_override or config().get('since')
        if not value:raise InteractionBlocked('inbox_device_validation_required')
        cutoff=datetime.fromisoformat(value)
        if cutoff.tzinfo is None:raise InteractionBlocked('interaction_cutoff_unavailable')
        if scope not in {'new','history'}:raise InteractionBlocked('invalid_inbox_scope')
        await self.inbox(account,history=scope=='history')
        if scope == 'new' and self.badge_report is not None:
            coverage, items = self.badge_report
            return {'account':account, 'account_verified':True, 'observed_at':now(),
                    'coverage':coverage, 'visible_dm_unread': self.visible_dm_unread, 'items':items}
        known=set(known_sources)
        items={};unresolved=set();coverage='bounded_recent_window'
        for page in range(5):
            parsed,ambiguous=inbox_rows(self.root,datetime.now(ZONE));unresolved.update(ambiguous)
            older=False
            for item in parsed:
                if item['_upper'] is not None and item['_upper']<cutoff:older=True;continue
                if not item['_supported']:
                    unresolved.add(item['source_ref']);continue
                if item['_lower']<cutoff<=item['_upper'] and item['_lower'].date()==cutoff.date():
                    unresolved.add(item['source_ref']);continue
                if item['source_ref'] not in ambiguous and (scope=='history' or item['source_ref'] not in known):
                    items[item['source_ref']]={k:v for k,v in item.items() if not k.startswith('_')}
            # Stop at the app's explicit old-message boundary, or a complete
            # already-observed page. A mixed/new or ambiguous page is not a frontier.
            if scope=='new' and ('查看历史消息' in labels(self.rows) or
                    (parsed and all(x['_supported'] and x['source_ref'] in known for x in parsed))):
                coverage='new_notifications' if not unresolved else 'partial_identity'
                break
            if older or any(x in labels(self.rows) for x in ('没有更多了','没有更多消息了','- 到底了 -')):
                coverage='since_cutoff' if not unresolved else 'partial_identity';break
            if not parsed:
                if any(x in labels(self.rows) for x in ('暂时没有评论和@','暂时没有收到评论和@','还没有消息')):
                    coverage='since_cutoff'
                break
            from .post_navigation import scaled_swipe
            await scaled_swipe(self, 540, 1800, 540, 650);await self.observe()
        return {'account':account,'account_verified':True,'observed_at':now(),'coverage':coverage,
                'unresolved_count':len(unresolved),'items':[x for key,x in items.items() if key not in unresolved]}
    async def admitted_dm_count(self, session, account):
        """Resolve fresh badges privately, after releasing the comment inbox lease."""
        if self.dm_candidates_observed:
            from xhs_actions.direct_messages import DirectMessagesPhone, DirectMessageStore, resolve_pending_identities
            store = DirectMessageStore()
            phone = DirectMessagesPhone(self.device)
            with await self.device.lease_async('xhs_dm_identity'):
                await resolve_pending_identities(session, phone=phone, account=account, store=store)
            self.visible_dm_unread = len(store.interactive_pending(session))
        return self.visible_dm_unread

    async def locate(self,item):
        await self.inbox(item['account'],history=True)
        visited = set()
        history_clicked = False
        incoming = item.get('incoming') or {}
        actor_name = str(incoming.get('actor_name') or '').strip()
        expected_body = str(incoming.get('notification_text') or '').strip()
        expected_action = str(incoming.get('native_action') or '').strip()
        expected_day = str(incoming.get('source_day') or '').strip()
        fallback_refs = set()
        fallback_ambiguous = False
        for _ in range(12):
            parsed,ambiguous=inbox_rows(self.root,datetime.now(ZONE))
            found=[x for x in parsed if x['source_ref']==item['source_ref']]
            if item['source_ref'] in ambiguous:raise InteractionBlocked('notification_identity_ambiguous')
            if len(found)==1:
                await self.tap(as_row(found[0]['_body']))
                return
            if actor_name and expected_body:
                screen_fb = [
                    x for x in parsed
                    if x['actor_name'] == actor_name
                    and x['notification_text'] == expected_body
                    and (not expected_action or x['native_action'] == expected_action)
                    and _fallback_day_compatible(expected_day, x['source_day'])
                ]
                if len(screen_fb) > 1:
                    fallback_ambiguous = True
                elif len(screen_fb) == 1:
                    fallback_refs.add((screen_fb[0]['source_ref'], screen_fb[0]['native_time_label']))
            if '查看历史消息' in labels(self.rows) and not history_clicked:
                await self.click('查看历史消息')
                history_clicked = True
                continue
            current = tuple(row['source_ref'] for row in parsed)
            if not current or current in visited or any(label in labels(self.rows) for label in ('- 到底了 -','没有更多了','没有更多消息了')):
                break
            visited.add(current)
            from .post_navigation import scaled_swipe
            await scaled_swipe(self, 540, 1800, 540, 650);await self.observe()
        if not fallback_ambiguous and len(fallback_refs) == 1:
            target_ref, _ = next(iter(fallback_refs))
            parsed_now, _ = inbox_rows(self.root, datetime.now(ZONE))
            on_screen = [x for x in parsed_now if x['source_ref'] == target_ref]
            if len(on_screen) == 1:
                await self.tap(as_row(on_screen[0]['_body']))
                return
            await self.inbox(item['account'], history=True)
            visited2 = set()
            history_clicked2 = False
            for _ in range(12):
                parsed2, _ = inbox_rows(self.root, datetime.now(ZONE))
                on_screen2 = [x for x in parsed2 if x['source_ref'] == target_ref]
                if len(on_screen2) == 1:
                    await self.tap(as_row(on_screen2[0]['_body']))
                    return
                if '查看历史消息' in labels(self.rows) and not history_clicked2:
                    await self.click('查看历史消息')
                    history_clicked2 = True
                    continue
                current2 = tuple(row['source_ref'] for row in parsed2)
                if not current2 or current2 in visited2 or any(label in labels(self.rows) for label in ('- 到底了 -','没有更多了','没有更多消息了')):
                    break
                visited2.add(current2)
                from .post_navigation import scaled_swipe
                await scaled_swipe(self, 540, 1800, 540, 650);await self.observe()
        raise InteractionBlocked('notification_source_not_visible')
    def note_material(self):
        from .post_navigation import note_material
        return note_material(self.root,self.rows)
    async def _find_comment_matches(self, match_fn, *, allow_comment_tab=False):
        """Locate one unique visible comment via bounded expand/scroll steps."""
        snapshot_comments = comment_rows(self.root)
        found = match_fn(snapshot_comments)
        if len(found) > 1:
            raise InteractionBlocked('original_comment_not_unique')
        if len(found) == 1:
            return snapshot_comments, found[0]
        if allow_comment_tab:
            tabs = [a for a in self.rows if re.fullmatch(r'评论 \d+', a.get('content-desc', ''))]
            if len(tabs) == 1:
                await self.tap(tabs[0])
                snapshot_comments = comment_rows(self.root)
                found = match_fn(snapshot_comments)
                if len(found) > 1:
                    raise InteractionBlocked('original_comment_not_unique')
                if len(found) == 1:
                    return snapshot_comments, found[0]
        from .post_navigation import _screen_dims
        w, h = _screen_dims(self.rows)
        expand_pattern = re.compile(r'展开\s*(?:\d+\s*条|更多|全部)?\s*回复')
        end_labels = {'- 到底了 -', '没有更多评论', '没有更多了'}
        seen_expands = set()
        seen_screens = set()
        expand_count = 0
        max_expands = 10
        max_steps = 16
        for _ in range(max_steps):
            parents = {c: p for p in self.root.iter() for c in p}
            expand_targets = []
            seen_targets = set()
            for node in self.root.iter('node'):
                label = (node.get('text') or node.get('content-desc') or '').strip()
                if not expand_pattern.fullmatch(label):
                    continue
                target = node
                while target in parents and target.get('clickable') != 'true':
                    target = parents[target]
                if target.get('clickable') != 'true':
                    continue
                coords = tuple(box(target))
                if coords[2] <= coords[0] or coords[3] <= coords[1]:
                    continue
                key = (label, coords)
                if key in seen_expands or key in seen_targets:
                    continue
                seen_targets.add(key)
                expand_targets.append((key, target, coords[1]))
            expand_targets.sort(key=lambda item: item[2])
            if expand_targets and expand_count < max_expands:
                key, target, _ = expand_targets[0]
                seen_expands.add(key)
                expand_count += 1
                await self.tap(as_row(target))
            else:
                screen_sig = (
                    tuple((r['actor_name'], r['text'], tuple(box(r['row']))) for r in snapshot_comments),
                    tuple(sorted(set(labels(self.rows)))),
                )
                if screen_sig in seen_screens or any(label in labels(self.rows) for label in end_labels):
                    break
                seen_screens.add(screen_sig)
                await self.device.swipe(round(w * 0.5), round(h * 0.78), round(w * 0.5), round(h * 0.30))
                await self.observe()
            snapshot_comments = comment_rows(self.root)
            found = match_fn(snapshot_comments)
            if len(found) > 1:
                raise InteractionBlocked('original_comment_not_unique')
            if len(found) == 1:
                return snapshot_comments, found[0]
        raise InteractionBlocked('original_comment_not_visible')

    async def open(self,item):
        if item['incoming'].get('kind')=='post':
            from .post_navigation import open_post
            return await open_post(self,item)
        await self.locate(item)
        frozen = item.get('frozen_comment')
        def match_comments(rows):
            return [x for x in rows if x['actor_name']==item['incoming']['actor_name']
                    and (display_text(x['text']) == display_text(frozen) if frozen is not None else
                         matches_notification_comment(x['text'], item['incoming'], item['account']['account_name']))]
        snapshot_comments=comment_rows(self.root)
        found=match_comments(snapshot_comments)
        for _ in range(2):
            if found:
                break
            await asyncio.sleep(0.5)
            await self.observe()
            snapshot_comments=comment_rows(self.root)
            found=match_comments(snapshot_comments)
        snapshot_comments, matched = await self._find_comment_matches(match_comments)
        comment=frozen if frozen is not None else matched['text']
        from .thread_reader import collect_comment_thread, is_indented_comment
        matched_is_reply = is_indented_comment(self.root, matched)
        author_nodes=[n for n in matched['row'].iter('node') if n.get('class')=='android.widget.TextView'
                      and n.get('clickable')=='true' and text(n).strip()==item['incoming']['actor_name']
                      and box(n)[1]<box(matched['node'])[1]]
        if len(author_nodes)!=1:raise InteractionBlocked('comment_author_control_ambiguous')
        await self.tap(as_row(author_nodes[0]))
        ids=[m[1] for value in labels(self.rows) if (m:=re.fullmatch(r'小红书号[：:]\s*([A-Za-z0-9_-]+)',value))]
        if len(set(ids))!=1 or item['incoming']['actor_name'] not in labels(self.rows):
            raise InteractionBlocked('comment_author_account_unverified')
        actor_account_id=ids[0]
        await self.device.back();await self.observe()
        if frozen is None:
            thread, comment_scope = await collect_comment_thread(
                self, item['incoming']['actor_name'], comment, matched_is_reply=matched_is_reply)
        else:
            thread = [{'actor_name': r['actor_name'], 'text': r['text']} for r in snapshot_comments]
            comment_scope = 'native_visible_comments_only'
        from .post_navigation import seek_note_material
        note=await seek_note_material(self)
        target={**note,'source_ref':item['source_ref'],'source_verified':True,
                'identity_basis':'visible_note_and_exact_comment','actor_name':item['incoming']['actor_name'],
                'comment_text':comment,'thread':thread,'comment_scope':comment_scope,
                'actor_account_id':actor_account_id,'actor_identity_basis':'native_profile_account_id',
                'actor_relationship':'human_verified' if config().get('human_account_id')==actor_account_id else 'external_account'}
        target['identity']=digest(['xhs-native-comment-v1',item['account']['account_id'],item['source_ref'],
                                   note['note_author'],note['note_title'],actor_account_id,target['actor_name'],comment])
        self.last_target=target
        return target

    async def capture_images(self, target):
        """Called only by an explicit material read, never reply preparation."""
        from wander_manager.xhs_gallery import collect, position
        from .post_navigation import _screen_dims
        frames=[]
        w, h = _screen_dims(self.rows)
        # Returning from a comment can leave the image partly scrolled away.
        # A fixed downward scroll brings the original gallery back into view.
        for _ in range(3):
            galleries=[n for n in self.root.iter('node') if re.search(
                r'图片,第\d+张,共\d+张', n.get('content-desc',''))]
            if len(galleries)==1 and box(galleries[0])[1]>=round(h*0.11):break
            await self.device.swipe(round(w*.5),round(h*0.305),round(w*.5),round(h*0.786));await self.observe()
        pos=position(self.root)
        if not pos or pos[1]!=target.get('image_count'):
            return {'status':'gallery_unavailable','frames':[], 'capture_complete':False}
        # XHS can remember the last viewed page when reopening the same note.
        for _ in range(min(pos[0]-1,12)):
            if not await self.device.swipe(round(w*0.166),round(h*0.393),round(w*0.833),round(h*0.393)):break
            await asyncio.sleep(.35);await self.observe()
            previous=position(self.root)
            if previous!=(pos[0]-1,pos[1]):break
            pos=previous

        async def refresh():
            await self.observe()
            return self.root

        async def advance():
            if not await self.device.swipe(round(w*0.833),round(h*0.393),round(w*0.166),round(h*0.393)):
                raise InteractionBlocked('gallery_swipe_failed')
            await asyncio.sleep(.35)

        async def capture(root,label):
            current=position(root)
            if not current:return
            cur_w, cur_h = _screen_dims(self.rows)
            # Header author stays visible even when a tall image hides the title.
            names=[a.get('text') for a in self.rows if a.get('class')=='android.widget.TextView'
                   and cur_h*0.04<=a['box'][1]<cur_h*0.12 and cur_w*0.18<=a['box'][0]<cur_w*0.62 and a.get('text')]
            if names!=[target['note_author']]:
                raise InteractionBlocked('gallery_author_changed')
            visible_note=self.note_material()
            if visible_note and any(visible_note[k]!=target[k] for k in ('note_title','note_body','note_author')):
                raise InteractionBlocked('gallery_note_changed')
            gallery=[n for n in root.iter('node') if re.search(r'图片,第\d+张,共\d+张',n.get('content-desc',''))]
            if len(gallery)!=1:raise InteractionBlocked('gallery_ambiguous')
            bounds=box(gallery[0])
            pixels=await self.device.screenshot()
            if not pixels:raise InteractionBlocked('gallery_screenshot_failed')
            # Send only the visible gallery, improving small text resolution and
            # keeping unrelated status/notification chrome out of the request.
            from io import BytesIO
            from PIL import Image
            try:
                source=Image.open(BytesIO(pixels))
                top_bar = 250 if source.height <= 2300 else round(source.height * 0.11)
                bot_bar = 130 if source.height <= 2300 else round(source.height * 0.057)
                crop=(max(0,bounds[0]),max(top_bar,bounds[1]),
                      min(source.width,bounds[2]),min(source.height-bot_bar,bounds[3]))
                if crop[2]<=crop[0] or crop[3]<=crop[1]:raise ValueError()
                buffer=BytesIO();source.crop(crop).save(buffer,format='PNG')
                pixels=buffer.getvalue()
            except Exception:
                raise InteractionBlocked('gallery_crop_failed') from None
            frames.append({'page':current[0],'total':current[1],'pixels':pixels,
                'captured_at':now(),'visible_bounds':list(crop),
                'screen_scope':'visible_gallery_crop;gallery_may_be_clipped;no_zoom_or_vertical_image_pan'})

        _,complete=await collect(self.root,get_position=position,capture=capture,
                                 advance=advance,refresh=refresh)
        return {'status':'captured','frames':frames,'capture_complete':complete}

    async def target_comment(self, item):
        open_item = {
            'account': item['account'],
            'source_ref': item['target']['source_ref'],
            'frozen_comment': item['target']['comment_text'],
            'incoming': {
                'actor_name': item['target']['actor_name'],
                'notification_text': item['target']['comment_text'],
            },
        }
        target = await self.open(open_item)
        from .service import same_target
        if not same_target(target, item['target']):
            raise InteractionBlocked('reply_target_changed')
        def match_target(rows):
            return [r for r in rows if r['actor_name'] == target['actor_name']
                    and display_text(r['text']) == display_text(target['comment_text'])]
        found = match_target(comment_rows(self.root))
        if len(found) > 1:
            raise InteractionBlocked('original_comment_not_unique')
        if len(found) == 1:
            return target, found[0]
        await self.locate(open_item)
        for _ in range(2):
            found = match_target(comment_rows(self.root))
            if found:
                break
            await asyncio.sleep(0.5)
            await self.observe()
        _, matched = await self._find_comment_matches(match_target, allow_comment_tab=True)
        return target, matched
    @staticmethod
    def _reply_trigger_candidates(comment):
        body_node = comment['node']
        body_row = as_row(body_node)
        row_node = comment.get('row')
        if row_node is None:
            return [body_row]
        reply_nodes = [
            n for n in row_node.iter('node')
            if _is_reply_action_label(text(n)) and n is not body_node
        ]
        reply_btn = None
        for prefer_exact in (True, False):
            for n in reply_nodes:
                lbl = text(n).strip()
                if prefer_exact and lbl != '回复':
                    continue
                subbox = _reply_word_subbox(lbl, box(n))
                if subbox is not None:
                    reply_btn = {**as_row(n), 'box': subbox}
                    break
            if reply_btn is not None:
                break
        body_text = text(body_node)
        safe_body = None
        if '@' in body_text:
            bx1, by1, bx2, by2 = box(body_node)
            if bx2 - bx1 >= 120 and by2 > by1:
                stripped = body_text.strip()
                if stripped.find('@') >= len(stripped) // 2:
                    safe_body = {**body_row, 'box': [bx1, by1, bx1 + (bx2 - bx1) // 3, by2]}
                else:
                    safe_body = {**body_row, 'box': [bx2 - (bx2 - bx1) // 3, by1, bx2, by2]}
        ordered = [reply_btn, safe_body, body_row] if '@' in body_text else [body_row, reply_btn]
        candidates = []
        seen_boxes = set()
        for cand in ordered:
            if cand is None:
                continue
            key = tuple(cand['box'])
            if key in seen_boxes:
                continue
            seen_boxes.add(key)
            candidates.append(cand)
        return candidates or [body_row]

    async def prepare_reply(self,item):
        if item['target'].get('target_kind')=='post':
            from .post_navigation import prepare_post
            return await prepare_post(self,item)
        target,comment=await self.target_comment(item)
        if any(r['actor_name']==item['account']['account_name']
               and reply_text_matches(r['text'],item['text'],reply_to=item['target']['actor_name'])
               for r in comment_rows(self.root)):
            raise InteractionBlocked('matching_reply_already_visible')
        if comment.get('row') is not None and self.rows:
            from .post_navigation import _screen_dims
            w, h = _screen_dims(self.rows)
            b = box(comment['node'])
            if b[3] > b[1] and (b[3] - b[1]) < h * 0.6:
                cy = (b[1] + b[3]) // 2
                if cy < h * 0.13 or cy > h * 0.87:
                    if cy < h * 0.13:
                        await self.device.swipe(round(w * 0.5), round(h * 0.30), round(w * 0.5), round(h * 0.65))
                    else:
                        await self.device.swipe(round(w * 0.5), round(h * 0.72), round(w * 0.5), round(h * 0.35))
                    await self.observe()
                    refreshed = [
                        r for r in comment_rows(self.root)
                        if r['actor_name'] == target['actor_name']
                        and display_text(r['text']) == display_text(target['comment_text'])
                    ]
                    if len(refreshed) == 1:
                        comment = refreshed[0]
        from .post_navigation import comment_controls
        editor = None
        candidates = self._reply_trigger_candidates(comment)
        for idx, candidate in enumerate(candidates):
            await self.tap(candidate)
            last_exc = None
            for attempt in range(4):
                try:
                    editor, _ = comment_controls(self.rows, ready=False, allow_hidden_send=True)
                    break
                except InteractionBlocked as exc:
                    if str(exc) != 'post_comment_editor_unavailable':
                        raise
                    last_exc = exc
                    if attempt < 3:
                        await asyncio.sleep(0.35)
                        await self.observe()
            if editor is not None:
                break
            if idx == len(candidates) - 1:
                raise last_exc
            if any(re.fullmatch(r'小红书号[：:]\s*[A-Za-z0-9_-]+', lbl) for lbl in labels(self.rows)):
                await self.device.back()
                await asyncio.sleep(0.45)
                await self.observe()
        recipient = re.fullmatch(r'回复\s*@(.+?)\s*[：:]\s*', editor.get('text','') or editor.get('hint',''))
        if not recipient or recipient[1].strip() != target['actor_name']:
            raise InteractionBlocked('reply_recipient_unverified')
        for attempt in range(3):
            if await self.device.compose_message(editor['box'],item['text']):
                break
            if attempt == 2:
                raise InteractionBlocked('reply_input_unconfirmed')
            await asyncio.sleep(.45)
            await self.observe()
            editor, _ = comment_controls(self.rows, ready=False, allow_hidden_send=True)
            recipient = re.fullmatch(r'回复\s*@(.+?)\s*[：:]\s*', editor.get('text','') or editor.get('hint',''))
            if not recipient or recipient[1].strip() != target['actor_name']:
                raise InteractionBlocked('reply_recipient_unverified')
        await self.observe()
        for attempt in range(3):
            try:
                comment_controls(self.rows, ready=True)
                break
            except InteractionBlocked as exc:
                if str(exc) != 'post_comment_send_not_ready' or attempt == 2:
                    raise
                await asyncio.sleep(0.35)
                await self.observe()
        return {'target':target,'account':item['account'],'send_ready':True,
                'text_sha256':hashlib.sha256(item['text'].encode()).hexdigest(),'existing_reply':False}
    async def leave_reply_preview(self,item):
        from .post_navigation import comment_controls
        editor, _ = comment_controls(self.rows, ready=True)
        if not await self.device.clear_text(editor['box']):raise InteractionBlocked('reply_preview_clear_failed')
        for _ in range(3):
            await self.device.back();await self.observe()
            if not any(a.get('class')=='android.widget.EditText' for a in self.rows):return
        raise InteractionBlocked('reply_preview_cleanup_incomplete')
    async def submit_reply(self,item):
        from .post_navigation import comment_controls
        _, send = comment_controls(self.rows, ready=True)
        await self.tap(send)
    async def verify_reply(self,item):
        if item['target'].get('target_kind')=='post':
            from .post_navigation import verify_post
            return await verify_post(self,item)
        await self.observe()
        for _ in range(3):
            if not any(a.get('class')=='android.widget.EditText' for a in self.rows):
                break
            await asyncio.sleep(0.5)
            await self.observe()
        if any(a.get('class')=='android.widget.EditText' for a in self.rows):return None
        _,parent=await self.target_comment(item)
        from .post_navigation import _screen_dims
        from .thread_reader import _floor_expand_targets, _ordered_screen_rows, is_indented_comment
        parent_box = tuple(box(parent['row']))
        parent_node_box = tuple(box(parent['node']))
        parent_indented = is_indented_comment(self.root, parent)
        target_actor = item['target']['actor_name']
        target_text = display_text(item['target']['comment_text'])
        account_name = item['account']['account_name']
        seen_expands = set()
        seen_screens = set()
        matched_row = None
        for _ in range(24):
            rows = comment_rows(self.root)
            ord_rows = _ordered_screen_rows(self.root)
            fresh_parents = [
                r for r in rows
                if r['actor_name'] == target_actor and display_text(r['text']) == target_text
            ]
            if len(fresh_parents) > 1:
                return None
            if len(fresh_parents) == 1:
                cur_parent = fresh_parents[0]
                min_y = box(cur_parent['row'])[1]
                next_root_y = min(
                    (r['bounds'][1] for r in ord_rows if not r['is_reply'] and r['bounds'][1] > min_y),
                    default=None,
                )
                matches = [
                    r for r in rows
                    if r['actor_name'] == account_name
                    and reply_text_matches(r['text'], item['text'], reply_to=target_actor)
                    and in_reply_thread(self.root, cur_parent, r)
                ]
            else:
                if ord_rows and not ord_rows[0]['is_reply']:
                    return None
                next_root_y = None
                leading_indented = []
                for r in ord_rows:
                    if not r['is_reply']:
                        next_root_y = r['bounds'][1]
                        break
                    leading_indented.append(r['raw'])
                min_y = 0
                matches = []
                for cand in leading_indented:
                    if cand['actor_name'] != account_name:
                        continue
                    if not reply_text_matches(cand['text'], item['text'], reply_to=target_actor):
                        continue
                    cbox = tuple(box(cand['row']))
                    cnbox = tuple(box(cand['node']))
                    if cbox[2] != parent_box[2]:
                        continue
                    if parent_indented:
                        if cbox[0] < parent_box[0] or cnbox[0] < parent_node_box[0]:
                            continue
                    elif cbox[0] <= parent_box[0] or cnbox[0] <= parent_node_box[0]:
                        continue
                    matches.append(cand)
            if len(matches) == 1:
                matched_row = matches[0]
                break
            if len(matches) > 1:
                return None
            expand_targets = _floor_expand_targets(
                self.root, min_y=min_y, max_y=next_root_y, seen_expands=seen_expands
            )
            if expand_targets:
                seen_expands.add(expand_targets[0][0])
                await self.tap(as_row(expand_targets[0][1]))
                continue
            if next_root_y is not None or any(
                label in labels(self.rows) for label in ('- 到底了 -', '没有更多评论', '没有更多了')
            ):
                return None
            screen_sig = (
                tuple((r['actor_name'], r['text'], r['bounds']) for r in ord_rows),
                tuple(sorted(set(labels(self.rows)))),
            )
            if screen_sig in seen_screens:
                return None
            seen_screens.add(screen_sig)
            w, h = _screen_dims(self.rows)
            if not await self.device.swipe(round(w * 0.5), round(h * 0.72), round(w * 0.5), round(h * 0.42)):
                return None
            await self.observe()
        if matched_row is None:
            return None
        author_nodes=[n for n in matched_row['row'].iter('node') if n.get('class')=='android.widget.TextView'
                      and n.get('clickable')=='true' and text(n).strip()==account_name
                      and box(n)[1]<box(matched_row['node'])[1]]
        if len(author_nodes)!=1:return None
        await self.tap(as_row(author_nodes[0]))
        expected_id='小红书号：'+item['account']['account_id']
        verified=expected_id in [re.sub(r'\s','',x) for x in labels(self.rows)]
        await self.device.back();await self.observe()
        if not verified:return None
        return {'verified':True,'account_id':item['account']['account_id'],
                'target_identity':item['target']['identity'],'text_sha256':hashlib.sha256(item['text'].encode()).hexdigest(),
                'basis':'native_original_comment_thread_exact_reply_and_author_profile'}
