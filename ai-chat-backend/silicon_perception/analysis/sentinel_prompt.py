"""Lossless history-first Sentinel request, with a legacy string view."""
from copy import deepcopy
import json


class SentinelPrompt(str):
    def __new__(cls, text, messages):
        obj = super().__new__(cls, text)
        obj._messages_json = json.dumps(messages, ensure_ascii=False)
        return obj

    @classmethod
    def build(cls, template, **values):
        rules, separator, _ = template.partition('{current_time}')
        if not separator:
            raise ValueError('sentinel_template_missing_dynamic_boundary')
        history_keys = ('conversation_context', 'events_line', 'baseline_context')
        history = {key: values[key] for key in history_keys}
        current = {key: value for key, value in values.items() if key not in history_keys}
        boundary = (
            """
接下来的两份 JSON 来自本机。第一份是近期私聊、今日事件和个人基线；第二份是这次观察、近期趋势、唤醒原因、现在的时间、距人类伙伴上条消息多久、互动阶段、状态变化和我的心绪。旧事有旧事的时间，这次能确认什么看 fact_contract。"""
        )
        return cls(template.format(**values), [
            {'role': 'system', 'content': rules.format() + boundary},
            {'role': 'user', 'content': json.dumps(history, ensure_ascii=False)},
            {'role': 'user', 'content': json.dumps(current, ensure_ascii=False)},
        ])

    def wire(self):
        return json.loads(self._messages_json)

    def with_repair(self, instruction):
        messages = self.wire()
        messages.append({'role': 'user', 'content': instruction})
        return type(self)(str(self) + '\n\n' + instruction, messages)


def sentinel_messages(prompt):
    if isinstance(prompt, SentinelPrompt):
        return prompt.wire()
    if isinstance(prompt, list):
        return deepcopy(prompt)
    if isinstance(prompt, str):
        return [{'role': 'user', 'content': prompt}]
    raise TypeError('sentinel_prompt_requires_text_or_messages')
