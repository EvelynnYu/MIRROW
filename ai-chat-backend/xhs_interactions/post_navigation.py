"""Native identity and navigation shared by browsing and top-level comments."""
import asyncio
import hashlib
import re
from urllib.parse import quote

from .service import InteractionBlocked
from .post_identity import matches_locator, target_identity


def _screen_dims(rows) -> tuple[int, int]:
    w = max([1080, *((r.get('box') or [0, 0, 0, 0])[2] for r in rows)])
    h = max([2290, *((r.get('box') or [0, 0, 0, 0])[3] for r in rows)])
    return w, h


def _titleless_gallery_note(root, rows):
    """Read native caption under a verified gallery when the note renders no title."""
    from .native import box
    from wander_manager.xhs_gallery import position

    w, _ = _screen_dims(rows)
    authors = [
        node.get('text', '').strip()
        for node in root.iter('node')
        if node.get('resource-id') == 'com.xingin.xhs:id/nickNameTV' and node.get('text', '').strip()
    ]
    if len(authors) != 1:
        return None
    captions = []
    for container in root.iter('node'):
        if len(container) != 2:
            continue
        media, caption = container
        while media.get('resource-id') != 'com.xingin.xhs:id/noteContentLayout' and len(media) == 1:
            media = media[0]
        if media.get('resource-id') != 'com.xingin.xhs:id/noteContentLayout' or not position(media):
            continue
        # The caption is the gallery's sibling, behind single-child layout
        # wrappers. A comments list or toolbar elsewhere is not caption text.
        while len(caption) == 1 and caption.get('clickable') != 'true':
            caption = caption[0]
        if len(caption) > 1 and caption.get('class') == 'android.widget.LinearLayout':
            section = caption[0]
            while (
                section.get('class') in {
                    'android.widget.LinearLayout', 'android.widget.FrameLayout',
                    'android.widget.RelativeLayout', 'android.view.ViewGroup',
                }
                and len(section) == 1 and section.get('clickable') != 'true'
            ):
                section = section[0]
            if section.get('class') == 'android.widget.TextView' and not len(section):
                bounds = box(section)
                media_bounds = box(media)
                if (
                    bounds[2] > bounds[0] and bounds[3] > bounds[1]
                    and media_bounds[2] > media_bounds[0] and media_bounds[3] > media_bounds[1]
                    and bounds[1] >= media_bounds[3]
                    and bounds[2] - bounds[0] >= w * 0.8
                    and section.get('clickable') != 'true'
                ):
                    caption = section
        if (
            not len(caption)
            and caption.get('class') == 'android.widget.TextView'
            and caption.get('clickable') != 'true'
            and caption.get('text', '').strip()
        ):
            captions.append(caption.get('text').strip())
    if len(captions) != 1:
        return None
    images = next((int(m[1]) for a in rows if (m := re.search(r'^图片,第\d+张,共(\d+)张', a.get('content-desc', '')))), 0)
    return {
        'note_title': '',
        'note_body': captions[0],
        'note_author': authors[0],
        'note_body_scope': 'native_accessibility_text_only;image_contents_not_read',
        'image_count': images,
    }


def note_material(root, rows, *, allow_titleless: bool = True):
    from .native import box, text
    w, h = _screen_dims(rows)
    candidates = []
    fallback_candidates = []
    for n in root.iter('node'):
        if n.get('class') != 'android.widget.LinearLayout' or len(n) < 2:
            continue
        children = list(n)
        if len(children) == 2:
            a, b = children
            ba, bb = box(a), box(b)
            if (a.get('class') == b.get('class') == 'android.widget.TextView'
                    and text(a).strip() and text(b).strip()
                    and ba[0] == bb[0] and ba[2] == bb[2]
                    and ba[0] < w * 0.10 and ba[2] > w * 0.83 and ba[1] > h * 0.10):
                candidates.append((text(a), text(b)))
        else:
            tvs = [
                c for c in children
                if c.get('class') == 'android.widget.TextView'
                and c.get('clickable') != 'true' and text(c).strip()
            ]
            if len(tvs) >= 2:
                a, b = tvs[0], tvs[1]
                ba, bb = box(a), box(b)
                if (ba[0] == bb[0] and ba[2] == bb[2]
                        and ba[0] < w * 0.10 and ba[2] > w * 0.83 and ba[1] > h * 0.10):
                    fallback_candidates.append((text(a), text(b)))
    chosen = candidates if candidates else fallback_candidates
    names = [
        a.get('text') for a in rows
        if a.get('class') == 'android.widget.TextView'
        and h * 0.04 <= a['box'][1] < h * 0.12 and w * 0.18 <= a['box'][0] < w * 0.62
        and a.get('text')
    ]
    if len(chosen) != 1 or len(names) != 1:
        return _titleless_gallery_note(root, rows) if allow_titleless else None
    images = next((int(m[1]) for a in rows if (m := re.search(r'^图片,第\d+张,共(\d+)张', a.get('content-desc', '')))), 0)
    return {'note_title': chosen[0][0], 'note_body': chosen[0][1], 'note_author': names[0],
            'note_body_scope': 'native_accessibility_text_only;image_contents_not_read', 'image_count': images}


async def seek_note_material(native):
    """Return from a comment to the note header, including long expanded posts.

    A clipped body can expose all its text with identical bounds across several
    screens. Repeated XML therefore does not prove scrolling has stopped.
    Keep the read bounded, and require the existing title/body/author evidence.
    """
    for attempt in range(21):
        note = native.note_material()
        if note:
            return note
        if attempt == 20:
            break
        if not await native.device.swipe(540,700,540,1800):
            raise InteractionBlocked('note_navigation_failed')
        await native.observe()
    raise InteractionBlocked('original_note_material_unavailable')


async def capture_locator(source, serial, snapshot):
    """Read author profile while the browsing lease still owns this exact note."""
    from .native import as_row, box
    from wander_manager.xhs_profile_navigation import identity
    if not snapshot.available:return None
    rows = [as_row(n) for n in snapshot.root.iter('node')]
    note=note_material(snapshot.root,rows)
    if not note:return None
    w, h = _screen_dims(rows)
    authors=[
        n for n in snapshot.root.iter('node')
        if n.get('resource-id')=='com.xingin.xhs:id/nickNameTV' and n.get('text')==note['note_author']
        and box(n)[2]>box(n)[0] and box(n)[3]>box(n)[1]
    ]
    if len(authors)!=1:
        authors=[n for n in snapshot.root.iter('node') if n.get('text')==note['note_author']
                 and h*0.04<=box(n)[1]<h*0.12 and w*0.18<=box(n)[0]<w*0.62]
    if len(authors)!=1:return None
    x1,y1,x2,y2=box(authors[0])
    result=await source._run_device(serial,'shell','input','tap',str((x1+x2)//2),str((y1+y2)//2))
    if result is None or result.returncode:return None
    profile_id=''
    try:
        await source._sleeper(source.post_wait_seconds)
        profile=await source._dump_ui(serial)
        if profile.available and not source._guard_snapshot(profile):
            profile_id=identity(profile)
    finally:
        await source._run_device(serial,'shell','input','keyevent','KEYCODE_BACK')
        await source._sleeper(source.post_wait_seconds)
    after=await source._dump_ui(serial)
    current = note_material(after.root,[as_row(n) for n in after.root.iter('node')]) if after.available and not source._guard_snapshot(after) else None
    if not matches_locator(current, note):
        await source._sleeper(source.post_wait_seconds)
        after=await source._dump_ui(serial)
        if not after.available or source._guard_snapshot(after):return None
        current=note_material(after.root,[as_row(n) for n in after.root.iter('node')])
    if not profile_id or not matches_locator(current, note):return None
    return {'version':1,'profile_id':profile_id,**note}


async def open_post(native, item):
    from .native import as_row, box, labels
    from .store import digest
    from wander_manager.xhs_profile_navigation import normalized
    locator=item['incoming']['post_locator']
    await native.home(item['account'])
    uri='xhsdiscover://search/result?keyword='+quote(locator['note_author'],safe='')
    if not await native.device.launch('com.xingin.xhs',uri=uri):raise InteractionBlocked('post_search_unavailable')
    await native.observe();await native.click('用户')
    _, h = _screen_dims(native.rows)
    authors=[n for n in native.root.iter('node') if normalized(n.get('text',''))==normalized(locator['note_author']) and box(n)[1]>h*0.16]
    if len(authors)!=1:raise InteractionBlocked('post_author_ambiguous')
    await native.tap(as_row(authors[0]))
    ids=[m[1] for t in labels(native.rows) if (m:=re.fullmatch(r'小红书号[：:]\s*([A-Za-z0-9_-]+)',t))]
    if ids!=[locator['profile_id']]:raise InteractionBlocked('post_author_changed')
    from wander_manager.xhs_profile_navigation import profile_cards
    from .post_identity import card_matches_locator
    from types import SimpleNamespace
    if locator['note_title']:
        for _ in range(30):
            cards=profile_cards(SimpleNamespace(root=native.root,available=True),locator['note_author'])
            matches=[c for c in cards if c['title']==locator['note_title']]
            if len(matches)>1:raise InteractionBlocked('post_title_ambiguous')
            if matches:
                await native.tap({'box':matches[0]['bounds']});break
            if any(x in labels(native.rows) for x in ('没有更多了','没有更多笔记','到底了')):
                raise InteractionBlocked('post_not_visible')
            await native.device.swipe(540,1800,540,650);await native.observe()
        else:raise InteractionBlocked('post_navigation_budget')
        note=native.note_material()
        for _ in range(5):
            if note:break
            await native.device.swipe(540,1800,540,1200,700);await native.observe();note=native.note_material()
    else:
        inspected=0
        note=None
        for _ in range(30):
            _,h=_screen_dims(native.rows)
            bottom_cutoff=h-round(h*0.06)
            cards=profile_cards(SimpleNamespace(root=native.root,available=True),locator['note_author'])
            candidates=[
                c for c in cards
                if card_matches_locator(c['title'],locator)
                and (c['bounds'][1]+c['bounds'][3])//2<bottom_cutoff
            ]
            for card in candidates:
                inspected+=1
                if inspected>12:
                    raise InteractionBlocked('post_navigation_budget')
                await native.tap({'box':card['bounds']})
                candidate_note=native.note_material()
                for _ in range(5):
                    if candidate_note:break
                    await native.device.swipe(540,1800,540,1200,700);await native.observe();candidate_note=native.note_material()
                if matches_locator(candidate_note,locator):
                    note=candidate_note
                    break
                if not await native.device.back():
                    raise InteractionBlocked('note_navigation_failed')
                await asyncio.sleep(0.6)
                await native.observe()
            if note:
                break
            if any(x in labels(native.rows) for x in ('没有更多了','没有更多笔记','到底了')):
                raise InteractionBlocked('post_not_visible')
            await native.device.swipe(540,1800,540,650);await native.observe()
        else:
            raise InteractionBlocked('post_navigation_budget')
    if not matches_locator(note,locator):
        raise InteractionBlocked('post_material_changed')
    target={**note,'target_kind':'post','profile_id':locator['profile_id'],
            'source_ref':item['source_ref'],'source_verified':True,
            'identity_basis':'verified_profile_title_body','actor_name':note['note_author'],
            'comment_text':'','thread':[]}
    target['identity']=target_identity({**note,'profile_id':locator['profile_id']})
    return target


def post_item(item):
    return {'account':item['account'],'source_ref':item['target']['source_ref'],
            'incoming':{'kind':'post','post_locator':item['target']}}


def comment_controls(rows, *, ready, allow_hidden_send=False):
    xhs = [row for row in rows if row.get('package') == 'com.xingin.xhs']
    editors = [row for row in xhs if row.get('class') == 'android.widget.EditText']
    if len(editors) != 1 or editors[0].get('focused') != 'true' or editors[0].get('enabled') != 'true':
        raise InteractionBlocked('post_comment_editor_unavailable')
    editor = editors[0]
    buttons = [row for row in xhs if row is not editor and row.get('text') == '发送']
    if not buttons and not ready and allow_hidden_send:
        return editor, None
    if len(buttons) != 1:
        raise InteractionBlocked('reply_submit_control_ambiguous')
    button = buttons[0]
    if ready:
        if button.get('enabled') != 'true' or button.get('clickable') != 'true':
            raise InteractionBlocked('post_comment_send_not_ready')
    elif button.get('enabled') != 'false':
        raise InteractionBlocked('post_comment_editor_not_empty')
    return editor, button


async def prepare_post(native,item):
    from .native import comment_rows, reply_text_matches
    target=await open_post(native,post_item(item))
    if any(r['actor_name']==item['account']['account_name'] and reply_text_matches(r['text'],item['text'])
           for r in comment_rows(native.root)):
        raise InteractionBlocked('matching_comment_already_visible')
    entries=[a for a in native.rows if a.get('text') in {'说点什么...','说点什么…','说点什么吧...','说点什么吧…'}
             or a.get('content-desc')=='评论框']
    if len(entries)!=1:raise InteractionBlocked('post_comment_entry_ambiguous')
    await native.tap(entries[0])
    editor = None
    for attempt in range(4):
        try:
            editor, _ = comment_controls(native.rows, ready=False)
            break
        except InteractionBlocked as exc:
            if str(exc) != 'post_comment_editor_unavailable' or attempt == 3:
                raise
            await asyncio.sleep(0.35)
            await native.observe()
    for attempt in range(3):
        if await native.device.compose_message(editor['box'], item['text']):
            break
        if attempt == 2:
            raise InteractionBlocked('post_empty_editor_or_input_unverified')
        await asyncio.sleep(0.45)
        await native.observe()
        editor, _ = comment_controls(native.rows, ready=False)
    await native.observe()
    for attempt in range(3):
        try:
            comment_controls(native.rows, ready=True)
            break
        except InteractionBlocked as exc:
            if str(exc) != 'post_comment_send_not_ready' or attempt == 2:
                raise
            await asyncio.sleep(0.35)
            await native.observe()
    return {'target':target,'account':item['account'],'send_ready':True,'existing_reply':False,
            'text_sha256':hashlib.sha256(item['text'].encode()).hexdigest()}


async def verify_post(native,item):
    from .native import comment_rows,reply_text_matches,box,as_row,labels
    from .service import same_target
    await native.observe()
    if any(a.get('class')=='android.widget.EditText' for a in native.rows):return None
    target=await open_post(native,post_item(item))
    if not same_target(target,item['target']):return None
    for _ in range(5):
        rows=comment_rows(native.root)
        matches=[r for r in rows if r['actor_name']==item['account']['account_name']
                 and reply_text_matches(r['text'],item['text']) and box(r['row'])[0]==0]
        if len(matches)>1:return None
        if matches:
            authors=[n for n in matches[0]['row'].iter('node') if n.get('text')==item['account']['account_name']
                     and n.get('clickable')=='true' and box(n)[1]<box(matches[0]['node'])[1]]
            if len(authors)!=1:return None
            await native.tap(as_row(authors[0]))
            verified='小红书号：'+item['account']['account_id'] in [re.sub(r'\s','',t) for t in labels(native.rows)]
            await native.device.back();await native.observe()
            if verified:return {'verified':True,'account_id':item['account']['account_id'],
                'target_identity':target['identity'],'text_sha256':hashlib.sha256(item['text'].encode()).hexdigest(),
                'basis':'native_verified_note_top_level_comment_and_author_profile'}
            return None
        await native.device.swipe(540,1800,540,650);await native.observe()
    return None
