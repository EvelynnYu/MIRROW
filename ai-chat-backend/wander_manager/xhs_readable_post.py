"""Select readable cards from a verified feed and account for skipped details."""

OPEN_ERRORS = {
    'latest_note_unconfirmed': '主页上未能确定最新笔记，这次没有打开其他帖子。',
    'existing_editor_requires_attention': '手机停在尚未识别的编辑页，已保留现场。',
    'dm_existing_editor_requires_attention': '私信输入框里有草稿，已保留。',
    'gallery_capture_failed': '打开了图集，但没能核对一张属于原帖的图片。',
    'gallery_read_failed': '已取得原帖图片，这次没有收到完整的逐页读图结果。',
    'post_open_unconfirmed': '尝试点开帖子，但没能确认进入正文，这篇没算读完。',
    'no_readable_image_posts': '这次遇到的视频帖已跳过，有限查找内没有找到可读取的图文，未计入已读。',
    'video_return_failed': '跳过视频时未能返回原列表，本次浏览停下了。',
    'unreadable_posts': '这次翻过的候选里没有找到能核对正文的图文。',
    'detail_return_failed': '这篇正文没能识别，返回刚才的列表也没有成功。',
    'feed_return_unconfirmed': '尚未确认回到刚才的列表，本次浏览停下了。',
}


def video_detail(snapshot):
    """Observed native player + visible author/caption, not words in a post."""
    from .xiaohongshu_adb import _parse_bounds, XIAOHONGSHU_PACKAGE
    if not snapshot.available:
        return False
    nodes = list(snapshot.root.iter('node'))
    def visible(node):
        b = _parse_bounds(node.get('bounds', ''))
        return b and b[2] > b[0] and b[3] > b[1]
    ids = {node.get('resource-id') for node in nodes if visible(node)}
    return (all(XIAOHONGSHU_PACKAGE + ':id/' + name in ids
                for name in ('matrixNickNameView', 'noteContentText'))
            and any(node.get('class') == 'android.view.ViewGroup'
                    and node.get('content-desc') in {'暂停', '播放'}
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


async def open_readable_post(source, serial, feed, excluded, *, retry_recommend=False):
    """Try at most three cards from this list under the caller's device lease."""
    from .xiaohongshu_adb import visible_cards, _looks_like_detail
    skipped = {'skipped_video_count': 0, 'unrecognized_detail_count': 0}
    attempted = set(excluded)
    attempted_labels = set()
    origin = {card.text for card in visible_cards(feed)}
    current = feed
    retry_card = None
    retapped = set()
    for attempt in range(3):
        cards = [card for card in visible_cards(current) if card.text == retry_card] if retry_card else [
            card for card in visible_cards(current) if card.fingerprint not in attempted and card.text not in attempted_labels]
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
            live = visible_cards(detail)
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
        if not is_video and readable_note(detail):
            return card, detail, skipped, ''
        if not is_video and not _looks_like_detail(detail):
            live_cards = visible_cards(detail)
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
        if not origin.intersection(card.text for card in visible_cards(current)):
            return None, current, skipped, 'feed_return_unconfirmed'
    error = 'unreadable_posts' if skipped['unrecognized_detail_count'] else (
        'no_readable_image_posts' if skipped['skipped_video_count'] else 'no_new_feed_cards')
    return None, current, skipped, error
