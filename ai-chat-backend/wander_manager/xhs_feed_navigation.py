"""Verify an explicit destination before selecting any native XHS card."""
from .xhs_profile_navigation import ProfileNavigator, elements
from .xiaohongshu_adb import _parse_bounds, XIAOHONGSHU_PACKAGE
from xhs_interactions.native import as_row, dm_editor_state, is_safe_back_editor


def bottom_tab(snapshot, label):
    return [node for node in elements(snapshot)
            if node.get('content-desc') == label
            and (_parse_bounds(node.get('bounds', '')) or (0, 0, 0, 0))[1] > snapshot.height * .8]


def selected(node):
    return node.get('selected') == 'true' or node.get('checked') == 'true'


async def enter_tab(nav, snapshot, label):
    """Back out of retained detail/inbox/search pages, never dismiss a draft editor."""
    for step in range(6):
        nodes = elements(snapshot)
        if snapshot.packages != {XIAOHONGSHU_PACKAGE}:
            raise ValueError('xhs_window_unavailable')
        rows = [as_row(node) for node in nodes]
        has_editor = any(node.get('class') == 'android.widget.EditText' for node in nodes)
        editor_state = dm_editor_state(rows) if has_editor else None
        if editor_state == 'draft':
            raise ValueError('dm_existing_editor_requires_attention')
        if any(
                node.get(key) in {'预览', '下一步', '发笔记', '存草稿', '保存草稿', '放弃编辑',
                                  '放弃修改', '继续编辑', '正在发布', '发送中'}
                for node in nodes for key in ('text', 'content-desc')):
            raise ValueError('existing_editor_requires_attention')
        if has_editor:
            if not is_safe_back_editor(rows) or step >= 5:
                raise ValueError('existing_editor_requires_attention')
            await nav.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
            snapshot = await nav.snapshot()
            continue
        tabs = bottom_tab(snapshot, label)
        if len(tabs) == 1:
            if not selected(tabs[0]):
                await nav.tap(tabs[0])
                snapshot = await nav.snapshot()
            confirmed = bottom_tab(snapshot, label)
            if len(confirmed) != 1 or not selected(confirmed[0]):
                raise ValueError('navigation_target_unconfirmed')
            return snapshot
        if step < 5:
            await nav.command('shell', 'input', 'keyevent', 'KEYCODE_BACK')
            snapshot = await nav.snapshot()
    raise ValueError('navigation_target_unconfirmed')


async def enter_recommend(source, serial, snapshot):
    nav = ProfileNavigator(source, serial)
    snapshot = await enter_tab(nav, snapshot, '首页')
    discover = [node for node in elements(snapshot) if node.get('text') == '发现'
                and (_parse_bounds(node.get('bounds', '')) or (0, 0, 0, 0))[3] < snapshot.height * .15]
    if len(discover) != 1:
        raise ValueError('recommend_feed_unconfirmed')
    if not selected(discover[0]):
        await nav.tap(discover[0])
        snapshot = await nav.snapshot()
    discover = [node for node in elements(snapshot) if node.get('text') == '发现'
                and (_parse_bounds(node.get('bounds', '')) or (0, 0, 0, 0))[3] < snapshot.height * .15]
    home = bottom_tab(snapshot, '首页')
    if len(home) != 1 or not selected(home[0]) or len(discover) != 1 or not selected(discover[0]):
        raise ValueError('recommend_feed_unconfirmed')
    return snapshot
