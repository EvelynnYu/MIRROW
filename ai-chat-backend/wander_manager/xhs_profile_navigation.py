"""Observed UI state machine for the dedicated XHS phone (no model coordinates)."""
from __future__ import annotations

import base64
from copy import deepcopy
import hashlib
import re
import unicodedata
from urllib.parse import quote

from .xiaohongshu_adb import _parse_bounds, _scaled_swipe, _screen_dedupe_digest, _verified_note, is_video_card, XIAOHONGSHU_PACKAGE


def normalized(value):
    return unicodedata.normalize('NFKC', str(value)).strip()


def parse_note_card_desc(desc: str, *, search: bool = False) -> tuple[str, str, bool] | None:
    """Parse native profile/collection note card labels consistently across domains."""
    text = str(desc or '')
    marked = text.startswith('置顶,') or text.endswith((',置顶', '，置顶'))
    if marked:
        text = text.removeprefix('置顶,').removesuffix(',置顶').removesuffix('，置顶')
    pattern = r'(?:笔记|视频)\s+(.+) 来自(.+) [^ ]+赞' if search else r'(?:笔记|视频),(.*),来自(.*),[^,]*[，,]?'
    match = re.fullmatch(pattern, text)
    if not match:
        return None
    return match[1], match[2], marked


def elements(snapshot):
    return list(snapshot.root.iter('node')) if snapshot.available else []


def profile_cards(snapshot, author, *, latest=False, skip_videos=True):
    cards = []
    nodes = elements(snapshot)
    badges = {n for n in nodes if '置顶' in (n.get('text'), n.get('content-desc'))} if latest else set()
    located_badges = set()
    for node in nodes:
        parsed = parse_note_card_desc(node.get('content-desc', ''), search=False)
        bounds = _parse_bounds(node.get('bounds', ''))
        if parsed and bounds and normalized(parsed[1]) == normalized(author):
            title_part, author_part, marked = parsed
            if latest:
                owned = badges.intersection(node.iter('node'))
                for badge in badges - owned:
                    b = _parse_bounds(badge.get('bounds', ''))
                    if b and bounds[0] <= (b[0]+b[2])/2 < bounds[2] and bounds[1] <= (b[1]+b[3])/2 < bounds[3]:
                        owned.add(badge)
                located_badges.update(owned)
                if owned or marked:
                    continue
            if skip_videos and is_video_card(node):
                continue
            # Title/author is an observed listing key, never a platform note ID.
            cards.append({'title': title_part, 'author': author_part, 'bounds': bounds,
                          'key': hashlib.sha256(normalized(author_part + '\n' + title_part).encode()).hexdigest()})
    if latest:
        if badges - located_badges:
            raise ValueError('latest_note_unconfirmed')
        cards.sort(key=lambda card: (card['bounds'][1], card['bounds'][0]))
    return cards


def identity(snapshot):
    match = re.search(r'小红书号[：:]\s*([A-Za-z0-9_-]+)', snapshot.text)
    return match[1] if match else ''


def gallery_position(snapshot):
    from .xhs_gallery import position
    return position(snapshot.root) if snapshot.available else None


_PROFILE_CHROME_MARKERS = ('小红书号', '粉丝', '笔记', '作品', '获赞', '收藏', '关注')


def _match_profile_candidates(snap, query):
    """Find exact user-result matches, falling back to a unique nickname match."""
    norm_q = normalized(query)
    if not norm_q:
        return []
    min_y = snap.height * 0.16
    exact = [
        node for node in elements(snap)
        if node.get('class') != 'android.widget.EditText'
        and normalized(node.get('text', '')) == norm_q
        and (_parse_bounds(node.get('bounds', '')) or (0, 0, 0, 0))[1] > min_y
    ]
    if exact:
        return exact
    if len(norm_q) < 2:
        return []
    q_lower = norm_q.lower()
    fallback = []
    seen = set()
    for node in elements(snap):
        if node.get('class') != 'android.widget.TextView':
            continue
        bounds = _parse_bounds(node.get('bounds', ''))
        if not bounds or bounds[2] <= bounds[0] or bounds[3] <= bounds[1] or bounds[1] <= min_y:
            continue
        text = normalized(node.get('text', ''))
        if not text or q_lower not in text.lower():
            continue
        if text.startswith('搜索') or any(marker in text for marker in _PROFILE_CHROME_MARKERS):
            continue
        key = (text.lower(), tuple(bounds))
        if key in seen:
            continue
        seen.add(key)
        fallback.append(node)
    return fallback


class ProfileNavigator:
    def __init__(self, source, serial):
        self.source, self.serial = source, serial
        self.resolved_profile_name = ''

    async def _wait(self):
        if self.source is not None:
            await self.source._sleeper(self.source.post_wait_seconds)

    async def snapshot(self):
        snap = await self.source._dump_ui(self.serial)
        guard = self.source._guard_snapshot(snap)
        if guard or not snap.available:
            raise ValueError(guard or 'ui_unavailable')
        return snap

    async def command(self, *args):
        result = await self.source._run_device(self.serial, *args)
        if result is None or result.returncode:
            raise ValueError('navigation_command_failed')
        await self.source._sleeper(self.source.post_wait_seconds)

    async def tap(self, node):
        bounds = _parse_bounds(node.get('bounds', '')) if hasattr(node, 'get') else None
        if not bounds:
            raise ValueError('target_bounds_missing')
        x1, y1, x2, y2 = bounds
        await self.command('shell', 'input', 'tap', str((x1+x2)//2), str((y1+y2)//2))

    async def enter_profile(self, query, cursor):
        self.resolved_profile_name = ''
        uri = 'xhsdiscover://search/result?keyword=' + quote(query, safe='')
        await self.command('shell', 'am', 'start', '-W', '-a', 'android.intent.action.VIEW',
                           '-d', uri, '-p', XIAOHONGSHU_PACKAGE)
        tabs = []
        for attempt in range(3):
            snap = await self.snapshot()
            tabs = [node for node in elements(snap) if node.get('text') == '用户']
            if tabs:
                break
            if attempt < 2:
                await self._wait()
        if not tabs:
            raise ValueError('user_tab_not_found')
        await self.tap(tabs[0])
        matches = []
        for attempt in range(3):
            snap = await self.snapshot()
            matches = _match_profile_candidates(snap, query)
            if matches:
                break
            if attempt < 2:
                await self._wait()
        if len(matches) != 1:
            raise ValueError('profile_candidate_ambiguous' if matches else 'profile_not_found')
        matched_name = matches[0].get('text', '').strip()
        await self.tap(matches[0])
        profile_id = ''
        for attempt in range(2):
            snap = await self.snapshot()
            profile_id = identity(snap)
            if profile_id:
                break
            if attempt < 1:
                await self._wait()
        if not profile_id:
            raise ValueError('profile_identity_missing')
        if not any(normalized(node.get('text', '')) == normalized(matched_name) for node in elements(snap)):
            raise ValueError('profile_name_unconfirmed')
        if cursor.get('profile_id') and cursor['profile_id'] != profile_id:
            raise ValueError('profile_identity_changed')
        self.resolved_profile_name = matched_name
        # The selected nickname was matched in the user results. Profile ID is frozen for resume.
        return snap, profile_id

    async def fetch(self, task, cursor):
        cursor = deepcopy(cursor or {})
        from behavior_scheduler.execution_context import emit_tool_progress
        await emit_tool_progress('正在打开小红书主页…')
        if task.get('profile_target') == 'self':
            from xhs_publish.store import account_config
            from .xiaohongshu_adb import XIAOHONGSHU_LAUNCH_ACTIVITY
            from .xhs_feed_navigation import enter_tab
            account = account_config()
            await self.command('shell', 'am', 'start', '-W', '-a', 'android.intent.action.MAIN',
                               '-c', 'android.intent.category.LAUNCHER', '-n',
                               f'{XIAOHONGSHU_PACKAGE}/{XIAOHONGSHU_LAUNCH_ACTIVITY}')
            snap = await enter_tab(self, await self.snapshot(), '我')
            profile_id = identity(snap)
            if (profile_id != account['account_id'] or not any(
                    normalized(n.get('text', '')) == normalized(account['account_name']) for n in elements(snap))):
                raise ValueError('interaction_account_mismatch')
            if cursor.get('profile_id') and cursor['profile_id'] != profile_id:
                raise ValueError('profile_identity_changed')
            task = {**task, 'query': account['account_name']}
        elif task.get('profile_target') == 'human':
            # Human's own public profile is read through account search; the
            # dedicated phone is not bound to her account, so no "Me" identity
            # check is possible here. The display name is configured, never
            # guessed by the model.
            from .xhs_accounts import human_account_name
            name = human_account_name()
            snap, profile_id = await self.enter_profile(name, cursor)
            task = {**task, 'query': self.resolved_profile_name or name}
        else:
            snap, profile_id = await self.enter_profile(task['query'], cursor)
            if self.resolved_profile_name:
                task = {**task, 'query': self.resolved_profile_name}
        from xhs_video.config import load_video_config, video_reading_allowed

        is_human_profile = task.get('profile_target') == 'human'
        if not is_human_profile:
            try:
                from .xhs_accounts import human_account_name
                is_human_profile = normalized(task.get('query', '')) == normalized(human_account_name())
            except ValueError:
                pass
        video_cfg = load_video_config()
        allow_video = video_reading_allowed(video_cfg, is_human_profile=is_human_profile)

        confirmed_path = cursor.get('listing_path', [])
        next_index = int(cursor.get('read_count', 0))
        if len(confirmed_path) != len(set(confirmed_path)) or next_index != len(confirmed_path):
            return {'status': 'profile_cursor_ambiguous', 'coverage': {'listing': 'partial'}}
        discovered = []
        previous = None
        same_page_keys = None
        skipped_videos: set[str] = set()
        stalled = 0
        latest = task.get('scope') == 'latest'
        for page in range(30):
            if latest and any(node.get('text') in ('最热', '热门') and node.get('selected') == 'true'
                              for node in elements(snap)):
                return {'status': 'latest_note_unconfirmed'}
            cards = profile_cards(snap, task['query'], latest=latest, skip_videos=not allow_video)
            keys = [card['key'] for card in cards]
            if len(keys) != len(set(keys)):
                return {'status': 'profile_listing_ambiguous', 'coverage': {'listing': 'partial'}}
            if same_page_keys is None:
                if previous is not None and any(key in discovered and key not in previous for key in keys):
                    return {'status': 'profile_listing_ambiguous', 'coverage': {'listing': 'partial'}}
            else:
                if previous is not None and keys != same_page_keys and any(
                        key in discovered and key not in previous and key not in same_page_keys for key in keys):
                    return {'status': 'profile_listing_ambiguous', 'coverage': {'listing': 'partial'}}
            # A masonry grid can retain non-contiguous cards after scrolling.
            # Suffix/prefix overlap invents new ordinals for those old cards.
            for key in keys:
                if key not in discovered:
                    discovered.append(key)
            # Image loading changes masonry heights and first-visible order.
            # The cursor records confirmed reads, not a reconstructed global rank.
            available = [card for card in cards if card['key'] not in confirmed_path and card['key'] not in skipped_videos]
            if latest:
                available = available[:1]
            # Do not tap a clipped card whose center falls in the fixed navigation bar.
            available = [card for card in available if card['bounds'][1] < snap.height - round(snap.height * 0.08)
                         and (card['bounds'][1]+card['bounds'][3])//2 < snap.height - round(snap.height * 0.057)]
            if available:
                card = available[0]
                x1, y1, x2, y2 = card['bounds']
                await self.command('shell', 'input', 'tap', str((x1+x2)//2), str((y1+y2)//2))
                result = await self.read_article(
                    card, profile_id, allow_video=allow_video, video_cfg=video_cfg
                )
                if result.get('status') == 'skipped_video':
                    skipped_videos.add(card['key'])
                    snap = await self.snapshot()
                    if len(skipped_videos) >= 3:
                        return {'status': 'no_readable_image_posts', 'skipped_video_count': len(skipped_videos),
                                'profile_id': profile_id}
                    same_page_keys = keys
                    continue
                if result.get('status') == 'success':
                    result['cursor_after'] = {'version': 1, 'profile_id': profile_id,
                        'listing_path': confirmed_path+[card['key']], 'last_listing_key': card['key'],
                        'listing': 'partial', 'read_count': next_index+1}
                    result['cursor_before'] = cursor
                return result
            if (not any(key not in confirmed_path and key not in skipped_videos for key in discovered) and
                    any(marker in snap.text for marker in ('没有更多了', '没有更多笔记', '到底了'))):
                if skipped_videos:
                    return {'status': 'no_readable_image_posts', 'skipped_video_count': len(skipped_videos),
                            'profile_id': profile_id}
                return {'status': 'latest_note_unconfirmed' if latest else 'profile_end_observed', 'coverage': {'listing': 'explicit_end'},
                        'cursor_before': cursor, 'profile_id': profile_id}
            if same_page_keys is None:
                stalled = stalled + 1 if keys == previous else 0
            same_page_keys = None
            if stalled >= 2:
                if skipped_videos:
                    return {'status': 'no_readable_image_posts', 'skipped_video_count': len(skipped_videos),
                            'profile_id': profile_id}
                return {'status': 'profile_listing_stalled', 'coverage': {'listing': 'unproven_end'},
                        'profile_id': profile_id, 'observed_count': next_index}
            previous = keys
            await self.command(*_scaled_swipe(snap.width, snap.height, 540, 1900, 540, 700, 280))
            snap = await self.snapshot()
        return {'status': 'profile_page_budget', 'coverage': {'listing': 'partial'}}

    async def read_article(self, card, profile_id='', *, allow_video=False, video_cfg=None):
        snap = await self.snapshot()
        authors = [node.get('text', '') for node in elements(snap)
                   if node.get('resource-id', '').endswith('/nickNameTV')]
        from .xhs_readable_post import video_detail
        is_video = video_detail(snap) or (
            not authors
            and not gallery_position(snap)
            and any('video' in node.get('resource-id', '').lower() for node in elements(snap))
        )
        if is_video:
            if allow_video and video_detail(snap):
                from xhs_video.reader import extract_video_metadata, read_video_post

                expected_author = normalized(card.get('author', ''))
                observed_author = normalized(extract_video_metadata(snap).get('note_author', ''))
                if expected_author and observed_author and observed_author != expected_author:
                    await self.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
                    return {'status': 'article_author_unconfirmed'}

                video_res = await read_video_post(
                    self.source, self.serial, snap,
                    card=card, profile_id=profile_id, cfg=video_cfg,
                )
                if video_res.get("status") not in {
                    "consent_required", "verification_required", "risk_detected",
                    "popup_detected", "login_required",
                }:
                    await self.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
                if video_res.get("status") == "success":
                    video_res["profile_id"] = profile_id
                    video_res.setdefault("source_identity_kind", "profile_video_digest_not_platform_id")
                return video_res
            await self.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
            return {'status': 'skipped_video'}
        if not authors or normalized(authors[0]) != normalized(card['author']):
            return {'status': 'article_author_unconfirmed'}
        title = card['title']
        frames = []
        gallery_stop = ''
        seen_screens = set()
        last_captured = snap

        async def capture(current, label):
            nonlocal gallery_stop, last_captured
            current_position = gallery_position(current)
            if current_position:
                current_authors = [node.get('text', '') for node in elements(current)
                                   if node.get('resource-id', '').endswith('/nickNameTV')]
                if [normalized(a) for a in current_authors] != [normalized(card['author'])]:
                    gallery_stop = 'gallery_author_changed'
                    return False
                observed = _verified_note(current)
                if observed and normalized(observed['note_title']) != normalized(title):
                    gallery_stop = 'gallery_note_changed'
                    return False
                from behavior_scheduler.execution_context import emit_tool_progress
                await emit_tool_progress(f'正在翻看主页笔记第 {current_position[0]}/{current_position[1]} 张图…')
            image = await self.source._screenshot(self.serial)
            if not image:
                gallery_stop = 'gallery_screenshot_failed'
                return False
            try:
                raw_image = base64.b64decode(image, validate=True)
            except (ValueError, TypeError):
                gallery_stop = 'gallery_screenshot_failed'
                return False
            digest = hashlib.sha256(raw_image).hexdigest()
            content_digest = _screen_dedupe_digest(raw_image)
            if current_position and content_digest in seen_screens:
                gallery_stop = 'gallery_duplicate_screen'
                return False
            if current_position:
                seen_screens.add(content_digest)
            frame = {'label': label, 'screenshot_base64': image, 'ui_text': current.text[:20000]}
            if current_position:
                frame.update(page=current_position[0], total=current_position[1], screenshot_sha256=digest,
                             screenshot_bytes=len(raw_image))
            frames.append(frame)
            last_captured = current
            return True

        from .xhs_gallery import collect
        video = any('video' in node.get('resource-id', '').lower() for node in elements(snap))
        initial_gallery = gallery_position(snap)
        async def retreat_gallery():
            await self.command(*_scaled_swipe(snap.width, snap.height, 180, 900, 900, 900, 280))
        gallery_complete = False
        try:
            snap, gallery_complete = await collect(snap, get_position=gallery_position, capture=capture,
                advance=lambda: self.command(*_scaled_swipe(snap.width, snap.height, 900, 900, 180, 900, 280)),
                refresh=self.snapshot, retreat=retreat_gallery, require_first=True,
                limit=initial_gallery[1] if initial_gallery else 1)
        except ValueError as exc:
            gallery_stop = str(exc)
        if not frames and initial_gallery:
            current = gallery_position(snap)
            if (gallery_stop or not current or current[1] != initial_gallery[1] or
                    not await capture(snap, f'image_{current[0]}_of_{current[1]}')):
                return {'status':'gallery_capture_failed','error':gallery_stop or 'first_page_unconfirmed'}
        if not frames:
            return {'status': 'screenshot_failed'}
        if initial_gallery and not gallery_complete and not gallery_position(snap) and not gallery_stop:
            gallery_stop = 'gallery_position_unconfirmed'
        if gallery_stop:
            snap = last_captured
        # Accessibility may expose body text outside the clipped visual bounds.
        # An observed date alone does not prove that a folded article was complete.
        body, title_seen = '', False
        title_seen_step = None
        title_key = ' '.join(normalized(title).split())
        for step in range(5):
            current_nodes = elements(snap)
            title_index = next((i for i, node in enumerate(current_nodes)
                                if ' '.join(normalized(node.get('text', '')).split()) == title_key), None)
            if title_index is not None:
                title_seen = True
                if title_seen_step is None:
                    title_seen_step = step
                # The installed app obfuscates body IDs. Bind the text after the
                # verified title before comments; title may begin below a tall image.
                for node in current_nodes[title_index+1:]:
                    if '评论' in node.get('content-desc', ''):
                        break
                    value = node.get('text', '').strip()
                    if value and value not in {'展开全文', '展开正文'}:
                        if not body or (value.startswith(body[:40]) and len(value) > len(body)):
                            body = value
                        break
            if gallery_stop:
                break
            expand = [node for node in elements(snap) if node.get('text') in {'展开全文', '展开正文'}]
            if len(expand) == 1:
                await self.tap(expand[0])
                snap = await self.snapshot()
                # Rebind using the title on the next inspection. A comment
                # quoting the same prefix is not evidence of a longer body.
                if step < 4:
                    continue
            if body and not profile_id and _verified_note(snap):
                # A collection card has no author ID. This is the native detail
                # snapshot on which the original comment/share locator can be verified.
                break
            if body and title_seen_step is not None and step > title_seen_step:
                break
            if step < 4:
                # A fast list fling can jump over a short caption under a tall
                # image. Use one fixed slow reading gesture, then inspect again.
                await self.command(*_scaled_swipe(snap.width, snap.height, 540, 1800, 540, 1200, 700))
                snap = await self.snapshot()
        if not title_seen:
            if not gallery_stop:
                await self.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
            return {'status': 'article_title_unconfirmed'}
        text = body
        article = text[:20000]
        locator = None
        if profile_id:
            locator = {'version': 1, 'profile_id': profile_id, 'note_title': title,
                       'note_author': card['author'], 'note_body': article}
        elif not gallery_stop:
            from xhs_interactions.post_identity import card_matches_locator
            from xhs_interactions.post_navigation import capture_locator
            locator = await capture_locator(self.source, self.serial, snap)
            if locator and (
                normalized(locator['note_author']) != normalized(card['author'])
                or not (
                    card_matches_locator(title, locator)
                    if not locator['note_title']
                    else normalized(locator['note_title']) == normalized(title)
                )
            ):
                locator = None
        digest = hashlib.sha256((profile_id+'\n'+title+'\n'+article).encode()).hexdigest()
        if not gallery_stop:
            await self.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
        return {'status': 'success', 'source_id': 'xhs-observed:'+digest,
                'source_identity_kind': 'profile_title_body_digest_not_platform_id',
                'source_url': '', 'profile_id': profile_id, 'title': title,
                'comment_locator': locator,
                'ui_text': frames[0]['ui_text'], 'article_text': article,
                'frames': frames, 'coverage': {'text': 'partial',
                    'text_omitted_chars': max(0, len(text)-len(article)),
                    'images': 'all_captured' if gallery_complete else 'partial_or_unknown',
                    'video': 'not_played' if video else 'not_confirmed', 'listing': 'partial'},
                'gallery_capture': {'status': 'complete' if gallery_complete else (gallery_stop or 'partial'),
                    'declared_total': initial_gallery[1] if initial_gallery else 0,
                    'captured_pages': [frame['page'] for frame in frames if 'page' in frame],
                    'page_limit': initial_gallery[1] if initial_gallery else 1, 'capture_complete': gallery_complete},
                'limitations': '正文来自标题后绑定的可访问文本节点；全文边界尚未证明。列表按已确认读取的卡片键续读，未取得平台笔记ID；视频未完整播放。'}


async def fetch_profile(source, task, cursor):
    lease = await source.lease_manager.acquire_async('xhs_profile', timeout=0)
    try:
        serial, state = await source._select_device()
        if not serial:
            return {'status': state}
        battery = await source._read_battery(serial)
        if not battery or battery.level is None:
            return {'status': 'battery_unavailable'}
        if battery.level < 20 and not battery.charging:
            return {'status': 'battery_low'}
        wake = await source._wake_and_unlock(serial)
        if wake != 'ok':
            return {'status': wake}
        return await ProfileNavigator(source, serial).fetch(task, cursor)
    except ValueError as exc:
        # All ValueErrors above are fixed local contract codes, no device routing data.
        return {'status': str(exc)}
    finally:
        lease.release()
