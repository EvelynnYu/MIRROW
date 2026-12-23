"""AI's deliberate recollection and understanding, sharing the existing read models."""
import asyncio
import logging
from datetime import date
from typing import Any, Dict
from cognition.books import BookError
from .base_tool import BaseTool, ToolResult, ToolStatus

logger = logging.getLogger(__name__)


class DeepRecallTool(BaseTool):
    name = "deep_recall"
    description = "查摘要用 memory，回顾某个活跃日用 day，查原话用 conversation，按对象或主题读现行认识用 cognition。"
    flash_description = description
    pro_guide = ('你能主动回想经历，也能回顾自己对一个人的认识。想起事情的经过时，写「查摘要」加上想回忆的问题；'
                 '想核对当时怎么说，写「查原话」加上记得的短句，多个关键词可以用空格隔开（含空格的短语可加引号），默认只翻过往活跃日的原话。'
                 '想找哪一方说的，可以指定说话人（AI / 人类伙伴 / 全部），或直接在前面标「人类伙伴：」「AI：」；想找第一次，前面加「最早」。'
                 '记得发送时间，也可以在「查原话」后写日期和几点几分，或直接用「#消息编号」定位，重看那条消息或附图。想回顾一整天，可以写「查整天」和日期。'
                 '想梳理对一个人的认识时，说清想了解谁、哪一方面。')
    parameters_schema = {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "enum": [
                    "memory",
                    "day",
                    "conversation",
                    "cognition"
                ],
                "default": "memory",
                "description": "memory 查摘要，day 按日期顺着记忆盒回顾整天，conversation 查原话，cognition 读现行认识。"
            },
            "query": {
                "type": "string",
                "maxLength": 300,
                "description": "查整天填 YYYY-MM-DD；查摘要填完整问题；查原话支持空格隔开多关键词（含空格短语加引号）、当地日期和分钟或 #消息编号（默认排除当前活跃日）；按对象和主题读认识时省略。"
            },
            "speaker": {
                "type": "string",
                "enum": [
                    "k",
                    "human",
                    "all"
                ],
                "description": "仅 conversation：限定说话人，k 仅查 AI 说的话，human 仅查人类伙伴说的话，all 或省略查双方。"
            },
            "image_at": {
                "type": "string",
                "description": "仅 memory：按发送时间直接找原图。填写当地日历日期和分钟，如 2030-01-15 10:30。"
            },
            "stage_queries": {
                "type": "array",
                "items": {
                    "type": "string",
                    "maxLength": 120
                },
                "minItems": 2,
                "maxItems": 4,
                "description": "可选，仅动作明确列出多条检索线索时原样提取；按时间顺序排列，第一条是起点，其余是后续。未列出则省略"
            },
            "detail": {
                "type": "boolean",
                "description": "memory 展开原话和附图，day 展开当天所有盒摘要，cognition 按 topic_id 读取完整认识。"
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 50,
                "description": "memory 默认8组，conversation 默认5条，均最多10；cognition 默认10项、最多50项。"
            },
            "subject_id": {
                "type": "string",
                "description": "仅 cognition：已登记的认识对象 ID；省略则浏览全部对象"
            },
            "area": {
                "type": "string",
                "description": "仅 cognition：书页已分类领域；省略也包含未分类旧认识"
            },
            "knowledge_type": {
                "type": "string",
                "enum": [
                    "behavior",
                    "interest",
                    "belief",
                    "self_relation",
                    "knowledge_skill"
                ],
                "description": "仅 cognition：认识类型"
            },
            "topic_id": {
                "type": "string",
                "description": "仅 cognition：目录返回的主题 ID；detail=true 展开其完整当前书页"
            },
            "revision": {
                "type": "string",
                "description": "仅 cognition：可选，核对目录返回的书页版本"
            },
            "offset": {
                "type": "integer",
                "minimum": 0
            }
        },
        "required": []
    }

    @property
    def input_schema(self):
        return self.parameters_schema

    def get_user_facing_description(self, **kwargs):
        return {"cognition": "正在梳理认识...", "conversation": "正在翻原话..."}.get(kwargs.get("source"), "正在深度回忆...")

    def compile_action_text(self, instruction):
        for label, source in (("查摘要", "memory"), ("查原话", "conversation"), ("查整天", "day")):
            if instruction.startswith(label):
                return {"source": source, "query": instruction[len(label):].lstrip(" ，,:：\t\r\n")}
        return None

    async def execute(self, **kwargs) -> ToolResult:
        source = kwargs.get("source") or "memory"
        query = str(kwargs.get("query") or "").strip()
        try:
            if source == "day":
                from memory_v2.material_readers import read_published_day
                try:
                    day = date.fromisoformat(query).isoformat()
                except ValueError:
                    return ToolResult(ToolStatus.ERROR, '', error='查整天需要一个日期，如 2026-11-13。')
                options = {'full': True} if kwargs.get('detail') else {}
                items = await asyncio.to_thread(read_published_day, day, **options)
                return ToolResult(ToolStatus.SUCCESS, '\n'.join(item.text for item in items)
                    or f'{day} 暂无可核对的完整盒时间线。', extra_data={'memory_v2_search': {
                    'source': 'day', 'active_date': day, 'item_ids': [item.key for item in items],
                    'event_ids': [eid for item in items for eid in item.event_ids]}})
            if source == "conversation":
                from .recall_original import recall_original_message
                return await recall_original_message(query, kwargs.get("limit"), speaker=kwargs.get("speaker"))
            if source == "cognition":
                if kwargs.get("image_at") is not None:
                    return ToolResult(status=ToolStatus.ERROR, content="", error="按发送时间找图请用 source=memory。")
                if query:
                    return ToolResult(status=ToolStatus.ERROR, content="",
                        error="按对象和主题读取认识可用 source=cognition；按大意检索请用 source=memory。")
                from cognition.topic_read import read
                from .library_receipts import cognition as render_cognition
                data = await asyncio.to_thread(read, **{key: kwargs[key] for key in
                    ('subject_id', 'area', 'knowledge_type', 'topic_id', 'revision', 'offset', 'limit', 'detail')
                    if key in kwargs})
                return ToolResult(status=ToolStatus.SUCCESS, content=render_cognition(data))
            if source != "memory":
                return ToolResult(status=ToolStatus.ERROR, content="", error="回忆范围可选 memory、day、conversation 或 cognition。")
            if not query and kwargs.get("stage_queries") is not None:
                from memory_v2.active_query_plan import plan_from_stage_queries
                plan = plan_from_stage_queries(kwargs["stage_queries"])
                if plan:
                    query = "；".join(plan.queries)[:300]
            if not query and kwargs.get("image_at") is None:
                return ToolResult(status=ToolStatus.ERROR, content="", error="还需要想回忆的人、事情或线索。")
            return await self._memory_search({**kwargs, "query": query})
        except BookError as exc:
            return ToolResult(status=ToolStatus.ERROR, content="", error=str(exc))
        except Exception:
            logger.exception("deep_recall failed")
            return ToolResult(status=ToolStatus.ERROR, content="", error="这次回忆没有读出来。")

    async def _memory_search(self, kw: Dict[str, Any]) -> ToolResult:
        """Actively search the same Memory V2 summaries used by auto recall."""

        from .bookshelf_search import sanitize_archive_text
        from memory_v2.active_query_plan import plan_from_stage_queries
        from memory_v2.context_shadow import search_memory_v2_from_environment
        from time_utils import now_date

        from .execution_context import get_request_identity
        request_session_id, request_message_id, request_turn_id = get_request_identity()

        requested_limit = max(1, min(int(kw.get("limit") or 8), 10))
        query_text = str(kw.get("query") or "")
        from .recall_original import recall_images_by_time
        timed = await recall_images_by_time(
            kw.get("image_at"), query_text, kw.get("detail"), request_session_id, request_message_id,
        )
        if kw.get("image_at") is not None:
            return timed
        active_plan = plan_from_stage_queries(kw.get("stage_queries"))
        stage_observation: dict[str, object] = {
            "source": (
                "k_action" if active_plan is not None
                else "invalid" if kw.get("stage_queries") is not None
                else "none"
            ),
            "branch_count": len(active_plan.queries) if active_plan else 0,
        }
        observation, text = await asyncio.to_thread(
            search_memory_v2_from_environment,
            query_text,
            reference_date=date.fromisoformat(now_date()),
            limit=requested_limit,
            include_source_detail=bool(kw.get("detail", False)),
            session_id=request_session_id,
            current_message_id=request_message_id,
            turn_id=request_turn_id,
            active_plan=active_plan,
            stage_metrics=stage_observation,
        )
        observation = {**observation, "stage_search": stage_observation}
        if timed is not None:
            # An exact quotation may be part of a broader question. Preserve the
            # semantic text, but take the photos from the verified original alone.
            exact = timed.extra_data["memory_v2_search"]
            all_sources = [*(observation.get("selected_source_message_ids") or ()), *exact["image_source_message_ids"]]
            timed.extra_data["memory_v2_search"] = {**observation, **exact,
                "selected_source_message_ids": list(dict.fromkeys(all_sources))}
            if text:
                timed.content = timed.content + "\n\n" + text
            return timed
        status = str(observation.get("status") or "error")
        if text:
            extra = {"memory_v2_search": observation}
            result = ToolResult(
                status=ToolStatus.SUCCESS,
                content=text,
                extra_data=extra,
            )
            source_ids = observation.get("image_source_message_ids")
            if source_ids:
                from .bookshelf_images import attach_source_images
                return await attach_source_images(result, source_ids)
            return result

        query = sanitize_archive_text(kw.get("query"), limit=80)
        if status == "no_hits":
            message = f"没有找到与「{query}」相关的记忆。"
        elif status == "warming":
            message = "这些记忆还在整理中。"
        else:
            message = "这次暂时无法读取记忆。"
        return ToolResult(
            status=ToolStatus.SUCCESS,
            content=message,
            extra_data={"memory_v2_search": observation},
        )
