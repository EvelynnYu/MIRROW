"""Keep completed steps and the verified boundary of an unfinished action."""

_INCOMPLETE = '小红书行动未全部完成。'
_PENDING = '小红书发布：已尝试提交，平台结果尚未核验'
_REASONS = {
    'read_original_comment_first': '回复前还需要读原评论',
    'interaction_not_found': '未找到指定互动',
    'interaction_unavailable': '无法读取本次互动',
}


def history_fact(summary, result, error, *, status, publication=None):
    summary = str(summary or '')
    if summary and not summary.endswith(_INCOMPLETE):
        return summary
    completed = summary.removesuffix(_INCOMPLETE).rstrip('；')
    if (publication or {}).get('status') in {'submitted_unverified', 'submitting'} or any(
            line.startswith(_PENDING) for line in str(result or '').splitlines()):
        last = '小红书发布已进入提交流程，平台结果待核验。'
    elif isinstance(error, str) and error in _REASONS:
        last = '小红书行动未完成：' + _REASONS[error] + '。'
    elif status == '未执行':
        last = '小红书工具请求未执行。'
    elif status == '成功':
        last = '小红书行动已完成。'
    else:
        last = _INCOMPLETE
    return '；'.join(filter(None, (completed, last)))
