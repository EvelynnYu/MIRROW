"""Visible card fields belonging to AI's delivered message, independent of tool execution."""
from collections.abc import Mapping

from .text_utils import _NON_CONTEXT_TOOLS, _tool_fact_status
from .tool_event_projection import _safe_text


def _text(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ''
    return '\n'.join(_safe_text(line) for line in str(value).splitlines()).strip()


def _music(call, extra):
    status = _tool_fact_status(call)
    card = extra.get('music_card')
    if status not in ('成功', '结果未确认') or (
        status == '结果未确认' and extra.get('attachment_kind') == 'music'
    ):
        return '音乐卡片状态：' + status + '。'
    if not isinstance(card, Mapping):
        return ''
    playlist = card.get('kind') == 'playlist' or bool(card.get('playlist_id'))
    kind = '歌单' if playlist else '歌曲'
    params = call.get('parameters')
    action = params.get('action') if isinstance(params, Mapping) else None
    shared = extra.get('attachment_status') == 'ready' or (
        status == '成功' and action in ('share', 'playlist_share', 'recommend_by_style'))
    title = _text(card.get('name') or card.get('title'))
    subject = 'K 分享给人类伙伴的' if shared else 'K 消息附带的'
    lines = [subject + kind + '卡片' + (f'《{title}》' if title else '') + '。播放状态以设备回执为准。']
    fields = [('网易云' + kind + ' ID', card.get('playlist_id') or card.get('song_id') or card.get('id'))]
    if playlist:
        fields.extend([('曲数', card.get('track_count')), ('曲目预览', card.get('track_preview'))])
        mode = {'list': '顺序播放', 'loop': '列表循环', 'one': '单曲循环'}.get(str(card.get('play_mode')))
        fields.append(('建议播放方式', mode))
    else:
        fields.extend([('歌手', card.get('artist')), ('歌词节选', card.get('lyrics_excerpt')),
                       ('旋律分析', card.get('melody_summary'))])
    lines.extend(label + '：' + text for label, value in fields if (text := _text(value)))
    return '\n'.join(lines)


def shared_card_history(calls):
    facts = []
    for call in calls:
        if str(call.get('tool') or call.get('name') or '').strip() in _NON_CONTEXT_TOOLS:
            continue
        extra = call.get('extra_data')
        if not isinstance(extra, Mapping):
            continue
        if extra.get('attachment_kind') == 'music' or extra.get('music_card'):
            music = _music(call, extra)
            if music:
                facts.append(music)
        post = extra.get('xhs_post_card')
        if isinstance(post, Mapping) or extra.get('xhs_comment') is True:
            post = post if isinstance(post, Mapping) else {}
            title = _text(post.get('title'))
            facts.append('K 消息附带的小红书卡片' + (f'《{title}》' if title else '') + '。')
            if note := _text(post.get('body')):
                facts.append('卡片附言：' + note)
            if draft := _text(post.get('comment_draft') or extra.get('comment_draft')):
                facts.append('K 拟给人类伙伴手动发送的评论草稿（发表情况另据回执）：' + draft)
    return '\n'.join(facts)
