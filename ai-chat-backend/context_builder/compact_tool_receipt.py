"""Deterministic provider-history wording; original receipts remain authoritative.

This is not a tool-result serializer or a Memory V2 source formatter. Retrieval
material belongs to the executing turn; subsequent history keeps the action.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .text_utils import _TOOL_LABELS, _tool_fact_status

LABELS = {
    **_TOOL_LABELS, 'keep_in_mind': '整理挂念', 'band_touch': '发送手环提醒',
    'take_screenshot': '查看电脑屏幕',
    'capture_camera': '查看摄像头画面', 'manage_social_feed': '查看或更新朋友圈',
    'xhs_posts': '查看小红书帖子',
}
READ_ACTIONS = {
    'manage_ledger': {'list', 'detail', 'stats'},
    'manage_calendar': {'list'}, 'manage_scheduled_task': {'list'},
    'cloud_music': {'playlist_tracks', 'playlists', 'list_playlists', 'search'},
    'manage_social_feed': {'list', 'read', 'get', 'search'},
    'xhs_posts': None,
}
READ_LABELS = {
    'manage_ledger': '查看账本', 'manage_calendar': '查看纪念日',
    'manage_scheduled_task': '查看当前排期', 'cloud_music': '查找歌曲或歌单',
    'manage_social_feed': '翻看朋友圈', 'xhs_posts': '查看小红书帖子',
}


def band_fact(receipt, safe_text) -> str:
    params = receipt.get('parameters') or {}
    params = params if isinstance(params, Mapping) else {}
    note = params.get('note')
    action = '发送手环纸条' if isinstance(note, str) and note.strip() else '请求手环震动'
    status = _tool_fact_status(dict(receipt))
    outcome = '手环写入已确认' if status == '成功' else status
    content = f'「{safe_text(note)}」' if isinstance(note, str) and note.strip() else ''
    error = readable_result(receipt.get('error'), safe_text)
    return f'K{action}{content}，{outcome}' + (f'；{error}' if error else '') + '。'


def readable_result(value, safe_text) -> str:
    """Only prose fields from old structured receipts, never a JSON dump."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return safe_text(value).strip(' ✅✓')
        if isinstance(parsed, (dict, list)):
            value = parsed
        else:
            return safe_text(value).strip(' ✅✓')
    if isinstance(value, Mapping):
        for key in ('content', 'message', 'summary', 'text'):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                return safe_text(text)
        return ''
    return ''


def clean_metadata(text: str, name: str) -> str:
    # Strip only generated metadata outside quoted titles/content. A literal
    # identifier inside a quotation is part of that quotation, not metadata.
    parts = re.split(r'(「[^」]*」|“[^”]*”)', text)
    for index in range(0, len(parts), 2):
        part = re.sub(r'[（(](?:任务编号|ID|id)\s*[:：]\s*[^()（）]+[）)]', '', parts[index])
        if name == 'manage_scheduled_task':
            part = part.replace('已触发的本次提醒或执行记录保留。', '')
        if name == 'manage_ledger':
            part = part.replace('，历史已保留', '')
        parts[index] = part
    return ''.join(parts).strip()


def schedule_fact(receipt, safe_text) -> str:
    extra = receipt.get('extra_data') or {}
    data = extra.get('schedule_receipt') if isinstance(extra, Mapping) else None
    if not isinstance(data, Mapping):
        return ''
    title = safe_text(data.get('title'))
    action = data.get('action')
    if action == 'cancelled':
        return f'K已取消未来排期「{title}」。'
    if action == 'existing':
        return f'已有同时间日程「{title}」，未重复创建或修改。'
    if action != 'created':
        return ''
    from task_scheduler.reminder_presentation import local_datetime, schedule_label
    config = data.get('trigger_config') or {}
    target = local_datetime(config.get('datetime')) if isinstance(config, Mapping) else None
    created = local_datetime(data.get('created_at') or receipt.get('completed_at'))
    when = schedule_label(dict(data))
    if data.get('trigger_type') == 'datetime' and target:
        clock = target.strftime('%H:%M' if created and target.date() == created.date() else '%Y-%m-%d %H:%M')
        when = clock
        if created:
            # Stored creation time only. Never recalculate old delays from now.
            seconds = (target.replace(tzinfo=None) - created.replace(tzinfo=None)).total_seconds()
            minutes = round(seconds / 60)
            if minutes > 0 and abs(seconds - minutes * 60) < 5:
                when = f'{minutes}分钟后（{clock}）'
    alarm = '，手机闹钟已开启' if data.get('alarm_enabled') else ''
    return f'K安排了{safe_text(when)}的「{title}」{alarm}。' if when else f'K安排了「{title}」{alarm}。'


def compact_fact(receipt, safe_text) -> str:
    name = str(receipt.get('tool') or receipt.get('name') or '')
    status = _tool_fact_status(dict(receipt))
    label = LABELS.get(name, '执行操作')
    params = receipt.get('parameters') or {}
    params = params if isinstance(params, Mapping) else {}
    result = clean_metadata(readable_result(receipt.get('result'), safe_text), name)
    error = clean_metadata(readable_result(receipt.get('error'), safe_text), name)
    if status != '成功':
        detail = error or result
        # Descriptions are submitted intentions, never confirmation of success.
        requested = safe_text(receipt.get('description'))
        target = f'（{requested}）' if requested else ''
        return f'K{label}{target}：{status}' + (f'，{detail}' if detail else '') + '。'
    if error:
        # A success flag does not erase a producer's warning/partial detail.
        return f'K{label}：' + (result.rstrip('。') + '；' if result else '') + error.rstrip('。') + '。'
    scheduled = schedule_fact(receipt, safe_text)
    if scheduled:
        return scheduled
    if name in READ_ACTIONS and (READ_ACTIONS[name] is None or params.get('action') in READ_ACTIONS[name]):
        subject = next((safe_text(params[key]) for key in ('query', 'keyword', 'title', 'name', 'playlist_name')
                        if isinstance(params.get(key), str) and params[key]), '')
        # An empty search is a useful outcome, not an implicit successful hit.
        empty = result if result.startswith(('当前没有', '日历上还没有', '未找到', '没搜到')) else ''
        return f'K{READ_LABELS[name]}' + (f'「{subject}」' if subject else '') + (f'；{empty}' if empty else '') + '。'
    if name == 'keep_in_mind':
        extra = receipt.get('extra_data') or {}
        item = extra.get('open_loop_receipt') if isinstance(extra, Mapping) else None
        if isinstance(item, Mapping):
            verb = {'hold': '记下挂念', 'revise': '修改挂念', 'reinforce': '继续挂念',
                    'release': '结束挂念', 'snooze': '暂放挂念'}.get(item.get('action'), '整理挂念')
            until = f'，至{safe_text(item.get("wake_at"))}' if item.get('action') == 'snooze' else ''
            return f'K{verb}「{safe_text(item.get("content"))}」{until}。'
        # Exact legacy producer prefix, not a blanket removal of UUIDs in prose.
        result = re.sub(r'开放线索 [A-Za-z0-9_-]+(?=:| 已)', '挂念', result)
    if result:
        if name in {'band', 'get_weather', 'cloud_music', 'manage_ledger'}:
            return f'K{label}：{result.rstrip("。") }。'
        return ('K' if result.startswith(('已', '未')) else '') + result.rstrip('。') + '。'
    description = safe_text(receipt.get('description'))
    if description:
        if description.startswith(('已', '安排了', '生成了')):
            return 'K' + description.rstrip('。') + '。'
        return f'K{label}，已完成（当时请求：{description}）。'
    # Unknown structured legacy material stays in the receipt, not in history.
    return f'K{label}，已完成。'
