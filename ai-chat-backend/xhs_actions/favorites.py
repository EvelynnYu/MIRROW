"""Account-backed collection actions. Old MIRROW shelf records keep their local meaning."""
import asyncio
import re
import json
import sqlite3
import base64
import hashlib
from io import BytesIO
from pathlib import Path
from contextlib import closing

from xhs_interactions.native import InteractionBlocked, as_row
from xhs_interactions.post_comments import source_locator
from xhs_interactions.post_identity import display_title, matches_locator
from xhs_interactions.store import digest
from xhs_publish.store import account_config
from xhs_posts.store import DEFAULT_DB
from .forward_native import ForwardPhone


_keyboard_key = {}


def known_search_key(pixels):
    """Match the Search key including both glyphs across orange and themed keyboards."""
    from PIL import Image, ImageChops, ImageStat
    crop=Image.open(BytesIO(pixels)).convert('RGB')
    red,green,blue=crop.split()
    mask=ImageChops.darker(red.point(lambda v:255 if v>230 else 0),green.point(lambda v:255 if 60<v<170 else 0))
    mask=ImageChops.darker(mask,blue.point(lambda v:255 if v<90 else 0))
    bounds=mask.getbbox()
    if not bounds:
        high = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        low = ImageChops.darker(ImageChops.darker(red, green), blue)
        chroma = ImageChops.difference(high, low)
        bounds = ImageChops.darker(
            chroma.point(lambda v: 255 if v >= 48 else 0),
            high.point(lambda v: 255 if v >= 110 else 0),
        ).getbbox()
    if not bounds:
        return None
    with Image.open(Path(__file__).with_name('ime_search.png')) as reference:
        button=crop.crop(bounds)
        aspect = (button.width/button.height)/(reference.width/reference.height)
        if not .92 <= aspect <= 1.08:
            return None
        button=button.resize(reference.size,Image.Resampling.LANCZOS)
        # Compare the light glyphs in the middle of the key independently
        # of its color and rounded border. Other themes use the visual fallback.
        w,h=reference.size
        inner=(w//8,h//5,w-w//8,h-h//5)
        def glyphs(img):
            r,g,b=img.convert('RGB').crop(inner).split()
            return ImageChops.darker(ImageChops.darker(r,g),b).point(lambda v:255 if v>194 else 0)
        actual, expected = glyphs(button), glyphs(reference)
        difference=ImageStat.Stat(ImageChops.difference(actual,expected)).sum[0]
        if not expected.getbbox() or difference > .20*ImageStat.Stat(expected).sum[0]:
            return None
    x,y,right,bottom=bounds
    return ((x+right)*500//crop.width,(y+bottom)*500//crop.height)


async def press_search_key(phone, query):
    """Some keyboards accept IME_ENTER but submit only their visible Search key."""
    from PIL import Image
    from llm_client import call_vision_api, official_flash_vision_ready
    def editor():
        return [r for r in phone.rows if r.get('package')=='com.xingin.xhs'
                and r['class']=='android.widget.EditText' and r['text']==query and r.get('focused')=='true']
    def owns_editor():
        return (phone.owns_favorite_search==query and len(editor())==1
                and (phone.matching_rows('取消') or favorite_result_scope(phone.rows)))
    if not owns_editor():
        return False
    if not await phone.device.xhs_keyboard_visible():
        await phone.tap(editor()[0])
        if not await phone.device.xhs_keyboard_visible():
            return False
    async def crop():
        data = await phone.device.screenshot()
        image = Image.open(BytesIO(data)).convert('RGB')
        w,h=image.size
        region=(int(w*.79),int(h*.87),w,h)
        output=BytesIO()
        image.crop(region).save(output,format='PNG')
        return output.getvalue(), region
    pixels, region = await crop()
    key=hashlib.sha256(pixels).digest()
    point=known_search_key(pixels) or _keyboard_key.get(key)
    if point is None:
        official_flash_vision_ready()
        result=await call_vision_api(base64.b64encode(pixels).decode(),
            '截图仅含安卓输入法右下角。在确实看见文字为“搜索”的键时，返回它中心在这张裁剪图内的千分比坐标 JSON {"label":"搜索","x":500,"y":500}。其他键或不确定时返回 {}。',
            model='flash-vision',mime_type='image/png',max_tokens=1500,official_only=True)
        raw=str(result.get('content','')).strip().removeprefix('```json').removesuffix('```').strip()
        try:
            obj=json.loads(raw)
        except (ValueError,TypeError):
            return False
        if not isinstance(obj,dict) or obj.get('label')!='搜索':
            return False
        point=(obj.get('x'),obj.get('y'))
        if not all(type(v) is int and 0<v<1000 for v in point):
            return False
        _keyboard_key.clear()
        _keyboard_key[key]=point
    await phone.observe()
    if not owns_editor() or not await phone.device.xhs_keyboard_visible():
        return False
    live, actual=await crop()
    if actual!=region:
        return False
    if live != pixels:
        from PIL import ImageChops, ImageStat

        try:
            with Image.open(BytesIO(pixels)) as img_a, Image.open(BytesIO(live)) as img_b:
                same_view = img_a.size == img_b.size and max(
                    ImageStat.Stat(ImageChops.difference(img_a.convert('RGB'), img_b.convert('RGB'))).mean
                ) <= 8.0
        except Exception:
            same_view = False
        if not same_view:
            point = known_search_key(live) or _keyboard_key.get(hashlib.sha256(live).digest())
            if point is None:
                return False
    left,top,right,bottom=region
    return await phone.device.tap(left+(right-left)*point[0]//1000, top+(bottom-top)*point[1]//1000)


def favorite_button(rows):
    matches = []
    for row in rows:
        desc = row.get('content-desc', '').strip()
        match = re.fullmatch(r'(已收藏|收藏|未收藏)(?:[，,\s]*[\d.万千wW+]+)?', desc)
        if match and row.get('class') == 'android.widget.Button' and row.get('enabled') == 'true':
            matches.append((row, match[1] == '已收藏'))
    if len(matches) != 1:
        raise InteractionBlocked('favorite_state_unverified')
    return matches[0]


async def set_favorite(session, node, desired, *, request_id, path=DEFAULT_DB, phone=None):
    locator = source_locator(node, session, path=path)
    phone = phone or ForwardPhone()
    account = account_config()
    if not request_id:
        raise ValueError('favorite_action_identity_required')
    key = digest([session,account['account_id'],request_id,node,desired])
    with closing(sqlite3.connect(path.with_name('xhs_favorites.db'))) as db, await phone.device.lease_async('xhs_favorite', timeout=12):
        db.execute('CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, result TEXT)')
        prior = db.execute('SELECT result FROM actions WHERE id=?',(key,)).fetchone()
        if prior and prior[0]:
            return json.loads(prior[0])
        await phone.open_original(account, locator)
        button, current = favorite_button(phone.rows)
        if current != desired:
            if prior:
                raise InteractionBlocked('favorite_change_unverified')
            with db:
                db.execute('INSERT INTO actions VALUES(?,NULL)',(key,))
            await phone.tap(button)
            for attempt in range(4):
                try:
                    observed = favorite_button(phone.rows)[1]
                except InteractionBlocked:
                    observed = None
                if observed == desired:
                    break
                if attempt==3:
                    raise InteractionBlocked('favorite_change_unverified')
                await asyncio.sleep(.4)
                await phone.observe()
            if not matches_locator(phone.note_material(), locator):
                raise InteractionBlocked('favorite_note_unverified')
        shown_title = display_title(locator)
        result = {'title': shown_title, 'saved': desired, 'changed': current != desired or bool(prior),
                'status': 'verified', 'fact': ('已在小红书收藏《' if desired else '已取消小红书收藏《') +
                                             shown_title + '》'}
        with db:
            db.execute('INSERT OR REPLACE INTO actions VALUES(?,?)',(key,json.dumps(result,ensure_ascii=False)))
        return result


def _is_scoped_favorite_video(node, search: bool) -> bool:
    from wander_manager.xiaohongshu_adb import is_video_card
    from wander_manager.xhs_profile_navigation import parse_note_card_desc

    desc = node.get('content-desc', '')
    if parse_note_card_desc(desc, search=search):
        return is_video_card(node)
    if is_video_card(node):
        stripped = desc.removeprefix('置顶,').removeprefix('置顶 ')
        for prefix in ('视频,', '视频，', '视频 ', '直播,', '直播，', '直播 '):
            if stripped.startswith(prefix):
                candidate = ('笔记,' if prefix.endswith((',', '，')) else '笔记 ') + stripped[len(prefix):].lstrip()
                return bool(parse_note_card_desc(candidate, search=search))
    return False


def saved_cards(root, search=False, *, skip_videos: bool = True):
    from wander_manager.xiaohongshu_adb import is_video_card
    from wander_manager.xhs_profile_navigation import parse_note_card_desc

    result = []
    for node in root.iter('node'):
        parsed = parse_note_card_desc(node.get('content-desc', ''), search=search)
        if parsed:
            if skip_videos and is_video_card(node):
                continue
            row = as_row(node)
            if row['box'][3] > row['box'][1]:
                result.append({'title': parsed[0].strip(), 'author': parsed[1].strip(), 'box': row['box']})
    return result


async def open_collection(phone, query):
    await phone.home(account_config())
    tabs = [r for r in phone.rows if r.get('content-desc') in ('收藏','已选定收藏')
            or (r.get('text')=='收藏' and 'selected' in r)]
    if len(tabs) != 1:
        raise InteractionBlocked('favorite_tab_missing')
    if not selected_collection(tabs[0]):
        await phone.tap(tabs[0])
    if not any(selected_collection(r) for r in phone.rows):
        raise InteractionBlocked('favorite_tab_unverified')
    if not query:
        return
    await phone.click('搜索', desc=True)
    def editors():
        return [r for r in phone.rows if r.get('package')=='com.xingin.xhs'
                and r.get('class')=='android.widget.EditText' and r.get('enabled')=='true']
    edits = editors()
    if len(edits)!=1 or not (phone.matching_rows('取消') or favorite_result_scope(phone.rows)):
        raise InteractionBlocked('favorite_search_scope_unknown')
    await phone.tap(edits[0])
    edits = editors()
    if len(edits)!=1 or edits[0].get('focused')!='true' or not await phone.device.search_favorites(edits[0]['box'], query):
        raise InteractionBlocked('favorite_search_not_submitted')
    phone.owns_favorite_search = query
    for attempt in range(4):
        await phone.observe()
        if (any(r['class']=='android.widget.EditText' and r['text']==query for r in phone.rows)
                and favorite_result_scope(phone.rows)):
            return
        if attempt==1 and not await press_search_key(phone,query):
            break
        await asyncio.sleep(.4)
    raise InteractionBlocked('favorite_results_unverified')


def selected_collection(row):
    return (row.get('content-desc')=='已选定收藏' or (row.get('selected')=='true' and
            '收藏' in (row.get('text'),row.get('content-desc'))))


def favorite_result_scope(rows):
    # The background profile and the foreground search both expose tab strips.
    history = [r for r in rows if '浏览记录' in (r.get('content-desc'),r.get('text'))]
    selected = [r for r in rows if selected_collection(r)]
    for h in history:
        for s in selected:
            top,bottom=h['box'][1::2]
            tab_top,tab_bottom=s['box'][1::2]
            overlap=min(bottom,tab_bottom)-max(top,tab_top)
            if overlap>0 and 2*overlap>=min(bottom-top,tab_bottom-tab_top):
                return True
    return False

async def search_favorites(query='', *, phone=None):
    phone = phone or ForwardPhone()
    with await phone.device.lease_async('xhs_favorite_search', timeout=12):
        try:
            await open_collection(phone, query.strip())
            cards = saved_cards(phone.root, bool(query.strip()))
            return [{'title':c['title'],'author':c['author']} for c in cards]
        finally:
            # A scoped profile search is our own read-only editor. Leave the device usable.
            await leave_search(phone)


async def leave_search(phone):
    query = getattr(phone,'owns_favorite_search',False)
    if (query and phone.matching_rows('取消') and any(r['class']=='android.widget.EditText'
            and r.get('package')=='com.xingin.xhs' and r.get('text')==query for r in phone.rows)):
        await phone.click('取消')
        phone.owns_favorite_search = False

async def fetch_saved_post(source, query, excluded):
    """Pass a real saved note through the usual browsing and image-reading pipeline."""
    from wander_manager.xhs_profile_navigation import ProfileNavigator
    phone = ForwardPhone()
    with await phone.device.lease_async('xhs_read_favorites', timeout=12):
        serial, status = await source._select_device()
        if not serial:
            return {'status':status}
        try:
            await open_collection(phone, query)
            last = None
            skipped_videos = set()
            pre_skipped_videos = set()
            for _ in range(5):
                cards = saved_cards(phone.root, bool(query))
                page_videos = []
                for node in phone.root.iter('node'):
                    if _is_scoped_favorite_video(node, bool(query)):
                        vid_key = digest(['favorite-video', node.get('content-desc', ''), node.get('bounds', '')])
                        pre_skipped_videos.add(vid_key)
                        page_videos.append(vid_key)
                keys = [digest(['favorite-card',c['title'],c['author']]) for c in cards]
                page_sig = keys if keys else sorted(set(page_videos))
                if not page_sig or page_sig == last:
                    break
                last = page_sig
                for card, key in zip(cards, keys):
                    if key in excluded or key in skipped_videos or keys.count(key) != 1:
                        continue
                    await phone.tap(card)
                    result = await ProfileNavigator(source, serial).read_article(card)
                    if result.get('status') == 'skipped_video':
                        skipped_videos.add(key)
                        try:
                            await phone.observe()
                        except InteractionBlocked:
                            phone.owns_favorite_search = False
                            return {'status': 'video_return_failed', 'skipped_video_count': len(skipped_videos)}
                        if len(skipped_videos) >= 3:
                            return {'status': 'no_readable_image_posts', 'skipped_video_count': len(skipped_videos)}
                        continue
                    if result.get('status') == 'success':
                        result.update(source_id=key, query=query, source_identity_kind='favorite_card_title_author')
                        # The navigator returns to the collection after a verified read.
                        # Refresh the actual UI before deciding whether to close the search.
                        try:
                            await phone.observe()
                        except InteractionBlocked:
                            # A new foreground window cannot invalidate material already read.
                            phone.owns_favorite_search = False
                    return result
                await phone.device.swipe(540,1770,540,920,450)
                await phone.observe()
            if skipped_videos or pre_skipped_videos:
                return {'status': 'no_readable_image_posts',
                        'skipped_video_count': len(skipped_videos) + len(pre_skipped_videos)}
            return {'status':'no_new_feed_cards'}
        finally:
            await leave_search(phone)
