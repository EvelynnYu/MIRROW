"""K's local post shelf actions over verified Wander read nodes only."""
from __future__ import annotations

from uuid import uuid4

from .base_tool import BaseTool, ToolResult, ToolStatus


class XhsPostsTool(BaseTool):
    name = "xhs_posts"
    description = "查看已读记录、搜索账号收藏、收藏或取消收藏已读原帖、转发私信或生成评论邀请。"
    ui_only_actions = frozenset({"share", "invite"})
    parameters_schema = {
        "type": "object", "properties": {
            "action": {"type": "string", "enum": ["recent", "list", "save", "unsave", "share", "invite"]},
            "node_id": {"type": "string"}, "query": {"type": "string"},
            "reason": {"type": "string", "maxLength": 300},
            "comment_draft": {"type": "string", "maxLength": 1000},
        }, "required": ["action"],
    }

    def get_result_delivery(self, **kwargs) -> str:
        result = kwargs.get("_result")
        if kwargs.get("_execution_failed") or (result is not None and result.status != ToolStatus.SUCCESS):
            return "model"
        return super().get_result_delivery(**kwargs)

    async def execute(self, action: str, node_id: str = "", query: str = "",
                      reason: str = "", comment_draft: str = "", **kwargs) -> ToolResult:
        from xhs_posts.store import XhsPostStore
        store = XhsPostStore()
        try:
            if action == "recent":
                from experience_recall.service import records
                items = [item for item in records({"xiaohongshu"}) if item.id.startswith("xhs-node:")]
                items = [item for item in items if not query.strip() or query.strip() in (item.title + item.fact + item.feeling)][:15]
                content = "\n".join(f"node_id={item.id.removeprefix('xhs-node:')} · {item.title} · {item.happened_at[:16]}" for item in items)
                return ToolResult(ToolStatus.SUCCESS, content or "没有匹配的真实读帖记录")
            if action == "list":
                from xhs_actions.favorites import search_favorites
                items = await search_favorites(query)
                content = "在小红书账号收藏里看到" + "、".join(f"《{i['title']}》（{i['author']}）" for i in items)
                return ToolResult(ToolStatus.SUCCESS, content if items else "当前收藏页没有可核实的匹配笔记。")
            if action in {"save", "unsave"}:
                from .execution_context import get_request_identity
                from xhs_actions.favorites import set_favorite
                sid, message, turn = get_request_identity()
                result = await set_favorite(sid, node_id, action == "save", path=store.db_path,
                                            request_id=kwargs.get('_message_id') or message or turn)
                return ToolResult(ToolStatus.SUCCESS, result['fact'])
            if action == "share":
                from .execution_context import get_request_identity
                from xhs_actions.forward import forward
                session, _, _ = get_request_identity()
                receipt = await forward(session, node_id, path=store.db_path)
                return ToolResult(ToolStatus.SUCCESS, receipt, delivery="ui_only")
            if action == "invite":
                # The action ledger is not advanced here: a share only exists
                # after the owning assistant message/tool attachment persists.
                if not comment_draft.strip():
                    return ToolResult(ToolStatus.ERROR, "", error="评论邀请需要 AI 写的评论草稿")
                from xhs_posts.cards import k_card_from_node
                card = k_card_from_node(store, node_id, note=reason,
                                        comment_draft=comment_draft)
                content = "已附上评论邀请，人类伙伴可以自己决定是否发表。"
                return ToolResult(ToolStatus.SUCCESS, content, extra_data={"xhs_post_card": card}, delivery="ui_only")
            return ToolResult(ToolStatus.ERROR, "", error="不支持的小红书留帖动作")
        except ValueError as exc:
            return ToolResult(ToolStatus.ERROR, "", error=str(exc))
        except Exception as exc:
            return ToolResult(ToolStatus.ERROR, "", error=f"留帖操作未完成：{type(exc).__name__}")
