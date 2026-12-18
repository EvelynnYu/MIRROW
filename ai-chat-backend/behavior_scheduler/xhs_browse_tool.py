"""Main-chat access to the same dedicated-device XHS runtime as Wander."""

from __future__ import annotations

import inspect
from .social_receipts import browse as render_browse
from typing import Any, Awaitable, Callable, Mapping, Optional

from .base_tool import BaseTool, ToolResult, ToolStatus
from .execution_context import get_request_identity


class XhsBrowseTool(BaseTool):
    name = "browse_xiaohongshu"
    description = '按小红书包已确定的阅读目标取得原帖与本批进度。'
    flash_description = description
    pro_guide = description
    parameters_schema = {'type': 'object', 'properties': {
        'task': {'type': 'object', 'description': '已决定的阅读目标',
                 'properties': {'operation': {'enum': ['recommend','search','favorites','profile','continue']},
                                'query': {'type':'string'}, 'profile_target': {'enum':['self','human','user']},
                                'scope': {'enum':['latest','count','all']}, 'count': {'type':'integer'},
                                'range_quote': {'type':'string'},
                                'goal_count': {'type':'integer'}, 'task_id': {'type':'string'}},
                 'required': ['operation']}},
        'required': ['task'], 'additionalProperties': False}
    single_use = False

    def __init__(self, *, runner: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None):
        self.runner = runner or _run_v3_chat_event

    def get_user_facing_description(self, **kwargs) -> str:
        return "正在用专用手机浏览小红书"

    async def execute(self, instruction: str = '', *, task=None, **kwargs) -> ToolResult:
        session_id, _, turn_id = get_request_identity()
        if not session_id:
            return ToolResult(ToolStatus.FAILED, '本次浏览缺少会话身份，未执行。', error='session_id_required')
        if kwargs or not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 2000:
            return ToolResult(ToolStatus.FAILED, '需要具体的只读行动目标。', error='invalid_request')
        try:
            result = self.runner(session_id=session_id, instruction=instruction, source_turn_id=turn_id, source="chat_tool",
                                 **({'task': task} if task is not None else {}))
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            return ToolResult(ToolStatus.ERROR, "只读设备能力执行异常。", error=type(exc).__name__)
        payload = result if isinstance(result, Mapping) else {"status": "invalid_result"}
        content = _compact_result(payload)
        from wander_manager.xhs_browse_context import capture
        extra = {'xhs_browse': capture(payload)}
        if payload.get("status") == "success" or (payload.get('status') == 'partial_success' and payload.get('can_continue_now')):
            return ToolResult(ToolStatus.SUCCESS, content, extra_data=extra)
        return ToolResult(ToolStatus.FAILED, content, extra_data=extra, error=str(payload.get("error") or payload.get("status") or "failed"))


def _safe_material(value):
    from wander_manager.xhs_request import material_for_k
    return material_for_k(value)


def _compact_result(payload: Mapping[str, Any]) -> str:
    """Return bounded evidence without raw screenshots or device data.

    The runner's aggregate is already evidence-only, but this boundary also
    sanitizes injected/test results so a future handler cannot accidentally
    put raw ADB/UI payloads or model audit text into AI's follow-up prompt.
    """

    def _source(value: Any, *, fallback_id: str = "") -> dict[str, str]:
        if not isinstance(value, Mapping):
            value = {}
        provider = str(value.get("provider") or value.get("source_provider") or "")[:120]
        url = str(value.get("url") or value.get("source_url") or "")[:500]
        source_id = str(value.get("source_id") or fallback_id or "")[:200]
        return {"provider": provider, "url": url, "source_id": source_id}

    def _post(value: Any, index: int = 0) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            return {}
        source_id = str(value.get("source_id") or "")[:200]
        reliable = _source(value.get("reliable_source") or value.get("source"), fallback_id=source_id)
        if not reliable.get("provider") and not reliable.get("url"):
            reliable = _source(value, fallback_id=source_id)
        result: dict[str, Any] = {
            "index": int(value.get("index") or index or 1),
            "node_id": str(value.get("node_id") or "")[:80],
            "source_id": source_id,
            "title": str(value.get("title") or "未命名帖子").strip()[:240],
            "summary": str(value.get("summary") or value.get("content_summary") or "未取得文字摘要").strip()[:900],
            "evidence_excerpt": str(value.get("evidence_excerpt") or "").strip()[:500],
            "reliable_source": reliable,
            **({'material': _safe_material(value['material'])} if isinstance(value.get('material'), Mapping) else {}),
        }
        return result

    aggregate = payload.get("aggregate")
    if not isinstance(aggregate, Mapping):
        aggregate = {}
    raw_posts = payload.get("posts")
    if not isinstance(raw_posts, list):
        raw_posts = aggregate.get("posts") if isinstance(aggregate.get("posts"), list) else []
    posts = [_post(item, index) for index, item in enumerate(raw_posts, 1)]
    posts = [item for item in posts if item]
    target_count = payload.get("target_count", aggregate.get("target_count"))
    success_count = payload.get("success_count", aggregate.get("success_count"))
    safe: dict[str, Any] = {}
    for key in (
        "status", "barrier", "error", "source_url",
        "title", "content_summary", "evidence_excerpt", "limitations",
        "task_id", "progress", "coverage", "resumable", "can_continue_now",
    ):
        value = payload.get(key)
        if key in {"source_url"}:
            value = str(value or "")[:500]
        elif key in {"content_summary", "limitations"}:
            value = str(value or "")[:1200]
        elif key in {"evidence_excerpt"}:
            value = str(value or "")[:500]
        if value not in (None, "", [], {}):
            safe[key] = value

    if posts:
        safe["posts"] = posts
    elif isinstance(aggregate.get("summary"), str) and aggregate.get("summary"):
        safe["aggregate_summary"] = str(aggregate["summary"])[:2000]

    status = str(payload.get("status") or "")
    barrier = str(payload.get("barrier") or payload.get("error") or "")
    try:
        target_number = int(target_count or 0)
        success_number = int(success_count or 0)
    except (TypeError, ValueError):
        target_number = success_number = 0
    if barrier == "no_feed_cards":
        safe["feedback"] = "页面没有识别到可读帖子，暂时没有完成本轮浏览。"
    elif barrier == 'profile_listing_stalled':
        safe['feedback'] = '主页列表停滞，尚未观察到明确末尾；已经读取的材料已保存。'
    elif barrier == "no_new_feed_cards":
        safe["feedback"] = "页面上的可读帖子都已经读过，本轮没有取得新的帖子。"
    elif status == "partial_success" or (target_number and 0 < success_number < target_number):
        safe["feedback"] = f"本轮取得{success_number}/{target_number}篇；未取得的部分不作推断。"
    elif status and status not in {"success"} and not posts:
        safe["feedback"] = "本轮只读浏览未完成；未取得可核实的帖子材料。"

    return render_browse(safe)


async def _run_v3_chat_event(**kwargs) -> dict[str, Any]:
    """Resolve the already-initialized Wander manager without creating one."""

    try:
        from shared_state import get_wander_manager
        manager = get_wander_manager()
    except Exception:
        manager = None
    if manager is None or not hasattr(manager, "browse_xhs_from_chat"):
        return {"status": "awaiting_runtime", "barrier": "wander_runtime_unavailable"}
    return await manager.browse_xhs_from_chat(**kwargs)
