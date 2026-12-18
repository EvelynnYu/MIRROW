"""Shared authoring rules for AI's Xiaohongshu drafts.

These rules deliberately describe composition, not a transport contract.  The
caller supplies the real conversation/activity context and the final draft is
still frozen and submitted only by :mod:`xhs_publish.service`.
"""


COMPOSITION_GUIDANCE = (
    '创作基于本次原始委托和实际提供的 AI 上下文。需要具体经历、认识或能力时，'
    '可以先翻书柜或深度回忆；读取结果只是有来源的参考材料，之后由 AI 自己继续写。'
    '委托或当前真实上下文已经给出逐字稿时，标题、正文和封面逐字保留，不代写、补写、截断或改写。'
    '引用此前主聊天稿时，从当前真实上下文取得它，不要求人类伙伴重新抄写长文。'
    '新稿完整给出标题（20 UTF-16 单位以内）、正文（1000 以内）和封面文字（180 字以内）。'
    'preview 只准备预览，publish 才会提交；已有 task_id 的 publish/status/reconcile 使用已冻结稿，'
    '不重新创作或新建同文任务。'
)


def draft_diagnostic(error: object) -> str:
    """Return a field-level repair hint without ever changing AI's prose."""
    value = str(error or '')
    mapping = {
        'title_requires_1_to_20_units': '标题缺失或超过 20 个 UTF-16 单位；请 AI 只修改标题后重试。',
        'body_requires_1_to_1000_units': '正文缺失或超过 1000 个 UTF-16 单位；请 AI 只修改正文后重试。',
        'cover_requires_1_to_180_characters': '封面文字缺失或超过 180 个字符；请 AI 只修改封面文字后重试。',
        'invalid_draft_fields': '稿件字段无效；请 AI 仅提供标题、正文和封面文字。',
        'invalid_draft_text': '稿件中有非文本字段；请 AI 修正对应字段后重试。',
        'invalid_text_control': '稿件含不支持的控制字符；请 AI 修正对应字段后重试。',
        'frozen_draft_mismatch': '该任务的稿件已冻结；请用原 task_id 继续预览、发布或核验，不改写原稿。',
    }
    return mapping.get(value, value)
