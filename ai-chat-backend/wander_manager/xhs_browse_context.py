"""Small persisted reading facts; full evidence belongs to the current tool turn."""
import json
import re
from collections.abc import Mapping
from context_builder.text_utils import _redact_tool_fact
from material_time import local_source_clock


def capture(value):
    if not isinstance(value, Mapping):
        value = {}
    posts = value.get('posts')
    if not isinstance(posts, list):
        aggregate = value.get('aggregate') or {}
        posts = aggregate.get('posts', []) if isinstance(aggregate, Mapping) else []
    titles = [_redact_tool_fact(p.get('title') or '')[:240] for p in posts if isinstance(p, Mapping)]
    count = value.get('success_count', value.get('successful_count'))
    if type(count) is not int or count < 0:
        count = len(posts)
    from .xhs_readable_post import OPEN_ERRORS
    return {'context_version': 1, 'status': str(value.get('status') or 'unknown'),
            **({'stop_reason':OPEN_ERRORS[value['barrier']]} if value.get('barrier') in OPEN_ERRORS else {}),
            'read_count': count, 'titles': list(dict.fromkeys(t for t in titles if t))[:5],
            'incomplete': bool(value.get('barrier') or value.get('error') or value.get('resumable')),
            'refs': {'domain': 'wander', 'activity_id': str(value.get('activity_id') or '')}}


def brief(receipt):
    extra = receipt.get('extra_data') or {}
    view = extra.get('xhs_browse')
    if not isinstance(view, Mapping) or view.get('context_version') != 1:
        raw = receipt.get('result') or '{}'
        try:
            view = capture(json.loads(raw) if isinstance(raw, str) else raw)
        except (TypeError, ValueError):
            view = capture({})
    count = view.get('read_count', 0)
    fact = f'小红书浏览：已读{count}篇。' if count else '小红书浏览：本次没有取得可核实的帖子。'
    titles = view.get('titles') or []
    if titles:
        fact += '读过' + '、'.join('《' + t + '》' for t in titles) + '。'
    if view.get('incomplete'):
        fact += ('本轮未全部完成。接下来的一篇：' + view['stop_reason'] if count and view.get('stop_reason')
                 else view.get('stop_reason') or '本轮阅读未全部完成。')
    date = local_source_clock(receipt.get('completed_at'))[:10]
    fact += '原文见' + (date if re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) else '当次') + '小红书浏览记录。'
    return fact
