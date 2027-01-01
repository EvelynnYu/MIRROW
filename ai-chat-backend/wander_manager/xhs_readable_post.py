"""Select readable cards from a verified feed and account for skipped details."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

OPEN_ERRORS = {
    'latest_note_unconfirmed': '主页上未能确定最新笔记，这次没有打开其他帖子。',
    'existing_editor_requires_attention': '手机停在尚未识别的编辑页，已保留现场。',
    'dm_existing_editor_requires_attention': '私信输入框里有草稿，已保留。',
    'gallery_capture_failed': '打开了图集，但没能核对一张属于原帖的图片。',
    'gallery_read_failed': '已取得原帖图片，这次没有收到完整的逐页读图结果。',
    'post_open_unconfirmed': '尝试点开帖子，但没能确认进入正文，这篇没算读完。',
    'video_read_failed': '打开了视频帖，但本次未能提取到有效的视频画面或摘要。',
    'no_readable_image_posts': '这次遇到的视频帖已跳过，有限查找内没有找到可读取的图文，未计入已读。',
    'video_return_failed': '跳过视频时未能返回原列表，本次浏览停下了。',
    'unreadable_posts': '这次翻过的候选里没有找到能核对正文的图文。',
    'detail_return_failed': '这篇正文没能识别，返回刚才的列表也没有成功。',
    'feed_return_unconfirmed': '尚未确认回到刚才的列表，本次浏览停下了。',
}


def _norm_identity_text(value: Any) -> str:
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', str(value or ''))).strip()


def post_content_keys(payload: dict | None) -> set[str]:
    """Return stable content-identity keys so search/feed dedupes the same post across like/bound changes."""
    if not isinstance(payload, dict):
        return set()
    keys: set[str] = set()
    video_reading = payload.get('video_reading')
    if isinstance(video_reading, dict) and video_reading.get('video_identity'):
        keys.add('video:' + str(video_reading['video_identity']).strip())
    locator = payload.get('comment_locator')
    if isinstance(locator, dict) and locator.get('profile_id') and (locator.get('note_body') or '').strip():
        from xhs_interactions.post_identity import source_ref
        keys.add('locator:' + source_ref(locator))
    author = _norm_identity_text(
        payload.get('note_author')
        or (locator.get('note_author') if isinstance(locator, dict) else '')
    )
    body = _norm_identity_text(
        payload.get('article_text')
        or (locator.get('note_body') if isinstance(locator, dict) else '')
        or payload.get('title')
    )
    if author and body:
        keys.add('note:' + hashlib.sha256(f'{author}\n{body[:300]}'.encode('utf-8', 'ignore')).hexdigest())
    return keys


def _detail_content_keys(detail, *, is_video: bool, fallback_title: str = '') -> set[str]:
    if is_video:
        from xhs_video.reader import extract_video_metadata
        from xhs_video.store import XhsVideoStore
        meta = extract_video_metadata(detail, fallback_title=fallback_title)
        author = meta.get('note_author', '')
        body = meta.get('note_body', '')
        title = meta.get('note_title', '') or fallback_title or '未显示独立标题的视频'
        keys: set[str] = set()
        if author and (body or title):
            keys.add('video:' + XhsVideoStore.make_video_identity(author, title, body, meta.get('duration_seconds')))
            keys.add('note:' + hashlib.sha256(
                f'{_norm_identity_text(author)}\n{_norm_identity_text(body or title)[:300]}'.encode('utf-8', 'ignore')
            ).hexdigest())
        return keys
    note = readable_note(detail)
    if note and note.get('note_author') and (note.get('note_body') or note.get('note_title')):
        author = _norm_identity_text(note['note_author'])
        body = _norm_identity_text(note.get('note_body') or note.get('note_title'))
        return {'note:' + hashlib.sha256(f'{author}\n{body[:300]}'.encode('utf-8', 'ignore')).hexdigest()}
    return set()


def video_detail(snapshot):
    """Observed native player + visible author/caption, not words in a post."""
    from .xiaohongshu_adb import _parse_bounds
    from xhs_interactions.ui_selectors import (
        MATRIX_NICKNAME_RES_ID,
        NOTE_CONTENT_TEXT_RES_ID,
        VIDEO_PLAYER_DESCS,
    )
    if not snapshot.available:
        return False
    nodes = list(snapshot.root.iter('node'))
    def visible(node):
        b = _parse_bounds(node.get('bounds', ''))
        return b and b[2] > b[0] and b[3] > b[1]
    ids = {node.get('resource-id') for node in nodes if visible(node)}
    return (MATRIX_NICKNAME_RES_ID in ids
            and NOTE_CONTENT_TEXT_RES_ID in ids
            and any(node.get('class') == 'android.view.ViewGroup'
                    and node.get('content-desc') in VIDEO_PLAYER_DESCS
                    and visible(node) and _parse_bounds(node.get('bounds'))[3] > snapshot.height * .8
                    for node in nodes))


def readable_note(snapshot):
    """Read the native gallery caption even when the app renders no separate title."""
    from .xiaohongshu_adb import _verified_note
    from xhs_interactions.native import as_row
    from xhs_interactions.post_navigation import _titleless_gallery_note
    note = _verified_note(snapshot)
    if note or not snapshot.available:
        return note
    found = _titleless_gallery_note(snapshot.root, [as_row(n) for n in snapshot.root.iter('node')])
    if found:
        return {'note_author': found['note_author'], 'note_title': '', 'note_body': found['note_body']}
    return None


async def open_readable_post(
    source,
    serial,
    feed,
    excluded,
    *,
    retry_recommend=False,
    allow_videos=False,
    exclude_content_keys=None,
):
    """Try a bounded number of cards from this list under the caller's device lease."""
    from .xiaohongshu_adb import visible_cards, _looks_like_detail
    skipped = {'skipped_video_count': 0, 'unrecognized_detail_count': 0}
    attempted = set(excluded)
    attempted_labels = set()
    excluded_content = {str(k) for k in (exclude_content_keys or ()) if k}
    origin = {card.text for card in visible_cards(feed, skip_videos=not allow_videos)}
    current = feed
    retry_card = None
    retapped = set()
    max_attempts = 6 if excluded_content else 3
    for attempt in range(max_attempts):
        feed_cards = visible_cards(current, skip_videos=not allow_videos)
        cards = [card for card in feed_cards if card.text == retry_card] if retry_card else [
            card for card in feed_cards if card.fingerprint not in attempted and card.text not in attempted_labels]
        if not cards:
            break
        card = source._random.choice(cards)
        retry_card = None
        attempted.add(card.fingerprint)
        attempted_labels.add(card.text)
        tapped = await source._run_device(serial, 'shell', 'input', 'tap', *map(str, card.center))
        if tapped is None or tapped.returncode:
            return card, current, skipped, 'post_open_failed'
        await source._sleeper(source.post_wait_seconds)
        detail = await source._dump_ui(serial)
        for _ in range(2):
            if source._guard_snapshot(detail) or readable_note(detail) or video_detail(detail):
                break
            await source._sleeper(source.post_wait_seconds)
            detail = await source._dump_ui(serial)
        if source._guard_snapshot(detail):
            return card, detail, skipped, ''
        is_video = video_detail(detail)
        if retry_recommend and detail.available and not is_video and not _looks_like_detail(detail) and not readable_note(detail):
            # Re-identify the intended card in the still-selected feed. Its coordinates
            # may have moved while thumbnails loaded. Never tap through an unknown page.
            from .xhs_feed_navigation import bottom_tab, selected
            live = visible_cards(detail, skip_videos=not allow_videos)
            home = bottom_tab(detail, '首页')
            discover = [n for n in detail.root.iter('node') if n.get('text')=='发现' and selected(n)]
            matches = [c for c in live if c.text == card.text]
            if len(home)==1 and selected(home[0]) and len(discover)==1 and len(matches)==1 and attempt < 2:
                if card.text not in retapped:
                    retry_card = card.text
                    retapped.add(card.text)
                elif not any(c.text not in attempted_labels for c in live):
                    return card, detail, skipped, ''
                current = detail
                continue
        if (is_video and allow_videos) or (not is_video and readable_note(detail)):
            if excluded_content and (_detail_content_keys(detail, is_video=is_video, fallback_title=card.text) & excluded_content):
                if await source._return_to_feed(serial, detail, force=True) != 'detail_back':
                    return None, detail, skipped, 'video_return_failed' if is_video else 'detail_return_failed'
                current = await source._dump_ui(serial)
                guard = source._guard_snapshot(current)
                if guard:
                    return None, current, skipped, guard
                continue
            return card, detail, skipped, ''
        if not is_video and not _looks_like_detail(detail):
            live_cards = visible_cards(detail, skip_videos=not allow_videos)
            still_on_feed = bool(origin.intersection(c.text for c in live_cards))
            if still_on_feed:
                remaining_cards = [
                    c for c in live_cards
                    if c.fingerprint not in attempted and c.text not in attempted_labels
                ]
                if remaining_cards and attempt < 2:
                    current = detail
                    continue
                return card, detail, skipped, ''
        skipped['skipped_video_count' if is_video else 'unrecognized_detail_count'] += 1
        if await source._return_to_feed(serial, detail, force=(is_video or not _looks_like_detail(detail))) != 'detail_back':
            return None, detail, skipped, 'video_return_failed' if is_video else 'detail_return_failed'
        current = await source._dump_ui(serial)
        guard = source._guard_snapshot(current)
        if guard:
            return None, current, skipped, guard
        # Re-observe rather than reuse stale bounds or wander to another entry.
        if not origin.intersection(card.text for card in visible_cards(current, skip_videos=not allow_videos)):
            return None, current, skipped, 'feed_return_unconfirmed'
    error = 'unreadable_posts' if skipped['unrecognized_detail_count'] else (
        'no_readable_image_posts' if skipped['skipped_video_count'] else 'no_new_feed_cards')
    return None, current, skipped, error
