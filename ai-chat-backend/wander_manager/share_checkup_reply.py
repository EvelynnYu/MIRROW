"""Finish a Wander share with the model-facing result of its immediate checkup."""

from visible_reply import clean_visible_reply


def requests_observation(request):
    if not request:
        return False
    return any(action.get('action') == 'now' for action in request.get('actions', [request]))


def continuation(messages, first_response, receipts, already_sent):
    results = []
    for receipt in receipts:
        results.append(f"{receipt.get('description') or receipt['tool']}（{receipt['status']}）：{receipt.get('result') or '没有取得结果'}")
        checkup = (receipt.get('extra_data') or {}).get('checkup') or {}
        for item in checkup.get('items') or []:
            results.append(f"{item.get('description') or item.get('tool')}（{item.get('status')}）："
                           f"{item.get('result') or item.get('error') or '无观察内容'}")
    state = '刚才那条分享已发给人类伙伴。' if already_sent else '刚才只调用了工具。'
    return [*messages,
            {'role': 'assistant', 'content': first_response},
            {'role': 'user', 'content': '【系统工具回执】\n' + '\n'.join(results)},
            {'role': 'user', 'content': '【漫想分享收尾】' + state + '看完回执，想说什么就写一条正文。'
                                        '想安静收尾就只写【不发】。'}]


def reply_text(raw):
    text = clean_visible_reply(str(raw or ''))
    if not text:
        raise ValueError('empty_checkup_reply')
    return '' if text == '【不发】' else text
