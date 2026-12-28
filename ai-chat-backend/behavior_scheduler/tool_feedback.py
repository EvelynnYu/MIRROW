"""Shared model-facing execution facts and a separate continuation contract.

This module neither chooses tools nor grants execution permissions. Existing
deduplication, single-use limits, channel allowlists and round budgets still
belong to the executors. Raw attachment/extra_data is never serialized here.
"""
from collections.abc import Iterable, Mapping

from time_utils import now_iso


CONTINUATION_RULE = (
    "根据当前问题与实际回执决定直接回复还是继续行动。"
    "查询、展开、翻页或执行后续动作可以使用同一工具的新目标或新参数；"
    "这不等于重复已经执行的同一请求。继续行动仍受本入口可用工具、单次限制与剩余轮次约束。"
    "已经执行的相同请求复用原回执；已提交但结果未知的操作先沿原任务核验，不重新提交。"
    "失败或材料不足时，依据实际原因决定是否有可行的补救。"
)

_RESULT_GUIDANCE = {
    "xiaohongshu": "回执描述真实取得的结果，已核验的转发会另有一张私信提醒。",
    "browse_xiaohongshu": (
        "浏览回执中的已取得数、目标数、覆盖范围和障碍分别描述本次进度；"
        "can_continue_now 为 true 时，task_id 标识可继续读取的原任务。"
        "多篇总结只使用实际读到的帖子材料。"
    ),
    "publish_xiaohongshu": (
        "published 表示已在平台核验发布，previewed 只是预览；"
        "submitted_unverified/submitting 表示提交结果未知，核验沿原 task_id。"
    ),
    "xiaohongshu_interactions": (
        "scan 是通知发现，read 才包含实际原帖评论；previewed 只预览，"
        "published 才表示平台核验回复，提交未知沿原 reply_id 核验。"
    ),
    "craft_html": (
        "互动 HTML 作品已保存进工作坊作品柜并附在本条消息下方；"
        "依据回执中的标题、沙箱检查与存档支持状态自然向人类伙伴介绍，不复述源码。"
    ),
}

_BOOK_GUIDANCE = (
    "抽卡已完成，卡片可作为创作素材。按人类伙伴明确提出的用途使用结果；"
    "若约定盲抽后写文，就保留惊喜，让她从文里看出来，把卡片元素写进情节。"
    "注意写文时需要按卡片组合元素设立合理的情节，她偏好直白的器官描写和刺激，写文时回复长度可以加长。"
    "接着完成她要的回复。"
)


def execution_status(result: Mapping) -> str:
    raw = str(result.get("status") or "").strip().lower()
    if raw in {"partial", "partial_success"}:
        return "partial"
    if raw in {"rejected", "skipped", "pending", "unknown", "submitted_unverified", "submitting"}:
        return raw
    if raw in {"failure", "failed", "error", "need_user_input"}:
        return "failure"
    if result.get("success") is True:
        return "success"
    if "success" not in result and raw in {"success", "completed", "ready"}:
        return "success"
    return "failure"


def build_tool_execution_record(tool_name: str, result: Mapping) -> str:
    """Render an execution/receipt without guessing a business outcome."""
    material = result.get("content") or result.get("result") or ""
    error = result.get("error") or ""
    lines = [
        "【工具执行记录】",
        f"工具：{tool_name}",
        f"状态：{execution_status(result)}",
        f"执行时间：{result.get('completed_at') or now_iso()}",
        f"返回材料或错误：{material or error or '未返回材料'}",
    ]
    if error and material and str(error) != str(material):
        lines.append(f"错误：{error}")
    lines.append("本记录只证明上述执行状态；返回内容可能不完整或已经不足以支持当前结论。")
    return "\n".join(lines)


def continuation_instruction(records: Iterable[Mapping]) -> str:
    """One contract per batch; tool-specific status meanings are not success claims."""
    records = list(records)
    parts = [
        CONTINUATION_RULE,
        (
            "自然接着对话，查询或感知材料用于回答当前问题；"
            "有依据时给出相关的具体判断，证据不足或失败时明确保留不确定，不逐字段播报或照抄原始数据。"
        ),
    ]
    if book_success:
        parts.append(_BOOK_GUIDANCE)
    parts.extend(_RESULT_GUIDANCE[name] for name in sorted(names) if name in _RESULT_GUIDANCE)
    return "\n".join(parts)


def tool_feedback_messages(records: Iterable[Mapping]) -> list[dict]:
    """Keep facts and instructions distinct at the existing provider projection boundary."""
    records = list(records)
    if not records:
        return []
    receipt = {
        "role": "system", "_material_kind": "tool_receipt",
        "content": "\n---\n".join(
            build_tool_execution_record(str(record.get("tool") or "unknown_tool"), record)
            for record in records
        ),
    }
    event_ids = [record["event_id"] for record in records if record.get("event_id")]
    if event_ids:
        receipt["_receipt_event_ids"] = event_ids
    return [receipt, {
        "role": "system", "_material_kind": "tool_contract",
        "content": continuation_instruction(records),
    }]
