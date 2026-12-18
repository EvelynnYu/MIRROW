"""Stable tool contracts before the changing action batch and clock."""
import json


def action_compiler_prompt(contracts, actions, now):
    return f"""把已提交的动作填成参数，工具名、数量、顺序照原样。
工具合同：{json.dumps(contracts, ensure_ascii=False, sort_keys=True)}
只取动作原话；按 schema 补能从动作和当前时间确定的必填值，可选信息不明留空。保留布尔、数组、对象、枚举的类型。相对时间换算成 ISO datetime，“明早”是次日早晨，“今晚”是当日晚间。只输出 JSON：{{"tool_calls":[{{"tool":"...","parameters":{{}}}}]}}。
当前时间：{now}
动作：{json.dumps(actions, ensure_ascii=False)}"""
