# 行为调度器主逻辑
#
# 架构层级：
# ┌─────────────────────────────────────────────────────────┐
# │                 Pre-tool 前置拦截层 (无 LLM)              │
# │   关键词直接匹配 _DIRECT_INTENT_PATTERNS → 先执行工具     │
# │                  结果注入 messages 再给 Pro               │
# └─────────────────────────────────────────────────────────┘
#                           ↓
# ┌─────────────────────────────────────────────────────────┐
# │                    决策层 (Pro LLM)                      │
# │       生成自然语言回复（可附闭合自然语言动作行）           │
# └─────────────────────────────────────────────────────────┘
#                           ↓
# ┌─────────────────────────────────────────────────────────┐
# │                 意图提取层 (Flash LLM)                   │
# │  动作行编译参数；未输出动作时 Flash 可从 NL 补漏          │
# └─────────────────────────────────────────────────────────┘
#                           ↓
# ┌─────────────────────────────────────────────────────────┐
# │                    标准化层 (ToolStandardizer)           │
# │       规范化 JSON → 填充默认值 → 校验 schema             │
# └─────────────────────────────────────────────────────────┘
#                           ↓
# ┌─────────────────────────────────────────────────────────┐
# │                    执行层 (Tools)                        │
# │              具体工具的实现与执行                         │
# └─────────────────────────────────────────────────────────┘
#
# 三通道设计：
# - Pre-tool 前置路径：关键词匹配 → 先执行 → 真结果注入（覆盖 9 个工具，无 LLM）
# - Pro 动作路径：Pro 输出 @工具名 自然语言动作@ → 编译后执行
# - Legacy TOOL_CALL：仅保留历史/旧链路输入兼容
# - Flash 提取路径：Pro 未输出 → 关键词预筛 → Flash 提取参数 → 执行
# 三条路径归一为同一标准化→执行流程。

from typing import Dict, List, Optional, Callable, Any
from dataclasses import dataclass, field
from enum import Enum
import asyncio
import json
import logging
import os
import re
import uuid as _uuid
from .affect_capture import (
    _AFFECT_SIDECAR_CONTEXT, _AFFECT_PROVIDER_ATTEMPT, _AFFECT_PROVIDER_OK,
    _capture_affect_sidecar, _sanitize_provider_result, _strip_affect_sidecar_text,
    _mark_latest_affect_visible_text, begin_provider_attempt, finalize_affect_sidecars,
    _OPEN_LOOP_SIDECAR_CONTEXT, _capture_open_loop_sidecar, _strip_open_loop_sidecar_text,
    _mark_latest_open_loop_visible_text, finalize_open_loop_sidecars,
)
from affect.self_contract import SELF_SIDECAR_INSTRUCTION as _AFFECT_SELF_SIDECAR_INSTRUCTION
from open_loops.sidecar import OPEN_LOOP_SIDECAR_INSTRUCTION as _OPEN_LOOP_SIDECAR_INSTRUCTION
from api_sources.main_route import main_route_scope, execute_main, current_source, message_source_snapshot, bind_message_source, main_supports_vision, manual_selection_active
from datetime import datetime, timedelta

from .base_tool import BaseTool, ToolResult, ToolStatus
from .message_clock import message_clock, message_time_snapshot, stamp_reply
from .tools import register_all_tools, get_ledger_type_options
from .command_layer import (
    CommandParser, CommandParseResult,
    CommandExecutor,
    CommandStatus,
    Command
)
from .agent_tools_adapter import AgentToolsAdapter
from .llm_wrapper import build_request_user_content
from .tool_feedback import build_tool_execution_record, execution_status, tool_feedback_messages
from .vision_envelope import (
    VISION_RESPONSE_FORMAT,
    build_vision_contract,
    parse_vision_envelope,
    visual_receipt_message,
    storage_description,
    vision_image_parts as _vision_parts,
    reserve_vision_source_key,
)
from .tool_standardizer import ToolCallStandardizer
from .intent_parser import TOOL_KEYWORD_MAP, _REMOTE_FALLBACK_KEYWORDS
from .intent_recovery import RECOVERABLE_TOOLS, can_recover
from api_sources.trusted_media import get_trusted_media_policy
from .intent_recovery import can_recover
from .action_candidate_gate import detect_action_candidate

from context_scheduler_log import write_log as _log_context_scheduler

from time_utils import now_iso
from truncation_config import get_truncation_limit

# ── 截断参数快捷取值 ──
def _cap(key: str, fallback: int) -> int:
    """取截断上限，0=无限制 → 返回极大哨兵值使切片不截断"""
    v = get_truncation_limit(key)
    if v == 0:
        return 10**9  # 无限制：极大值，str[:10**9] = 完整字符串
    return v if v > 0 else fallback


def _append_tool_receipt(tool_calls: List[Dict[str, Any]], record: Dict[str, Any]) -> Dict[str, Any]:
    """Give each real execution/failed attempt one stable event identity at occurrence."""
    record.setdefault("event_id", f"tool_event:{_uuid.uuid4().hex}")
    record.setdefault("completed_at", now_iso())
    tool_calls.append(record)
    return record


def _xhs_failure_fallback(tool_calls: Any) -> str:
    """Produce an honest visible fallback when a failed XHS round is empty."""

    if not isinstance(tool_calls, list):
        return ""
    for record in reversed(tool_calls):
        if not isinstance(record, dict) or record.get("tool") not in {"browse_xiaohongshu", "xiaohongshu"}:
            continue
        if record.get("success"):
            continue
        if record.get("tool") == "xiaohongshu":
            return (record.get("extra_data") or {}).get("xhs_summary") or "这次小红书行动没有全部完成。"
        raw = record.get("result")
        data: dict[str, Any] = {}
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    data = parsed
            except (TypeError, ValueError, json.JSONDecodeError):
                data = {}
        barrier = str(data.get("barrier") or data.get("error") or record.get("error") or "")
        if barrier == "no_feed_cards":
            return "页面没有识别到可读帖子，暂时没有完成本轮浏览。"
        if barrier == "no_new_feed_cards":
            return "页面上的可读帖子都已经读过，本轮没有取得新的帖子。"
        try:
            target = int(data.get("target_count") or 0)
            success = int(data.get("success_count") or 0)
        except (TypeError, ValueError):
            target = success = 0
        if data.get("status") == "partial_success" or (target and success < target):
            return f"本轮取得{success}/{target}篇，未取得的部分我不作推断。"
        return "本轮只读浏览没有取得可核实的帖子材料。"
    return ""


def _xhs_visible_fallback(current: Any, tool_calls: Any) -> str:
    """Avoid reducing a concrete XHS failure to the generic ``嗯。`` reply."""

    text = str(current or "").strip()
    fallback = _xhs_failure_fallback(tool_calls)
    if fallback and text in {"", "嗯", "嗯。", "嗯！", "嗯~", "嗯～"}:
        return fallback
    return text or fallback


def _silent_xhs_completed(tool_calls: Any) -> bool:
    """A successful unified XHS transaction may finish without spoken text."""
    records = [row for row in (tool_calls or []) if isinstance(row, dict)]
    return bool(records) and all(
        row.get("tool") == "xiaohongshu" and row.get("success") is True
        for row in records
    )


def _silent_xhs_started(tool_calls: Any) -> bool:
    """An XHS package owns the rest of this turn's visible-message boundary.

    Only a package which was the first actual tool request gets this treatment:
    an explicitly mixed first batch remains conversational as authored.
    """
    records = [row for row in (tool_calls or []) if isinstance(row, dict)]
    return bool(records) and records[0].get("tool") == "xiaohongshu"


logger = logging.getLogger(__name__)




def build_visual_fallback_messages(
    system_prompt: str,
    llm_history: List[Dict[str, Any]],
    user_input: Any,
    *, adapter=None, tools=None,
) -> List[Dict[str, Any]]:
    """Give the visual fallback the same normalized task/history envelope."""

    from context_builder.assembly import assemble_provider_messages

    if adapter is not None:
        system_prompt = "\n\n".join(filter(None, (system_prompt, adapter.get_system_prompt())))
    turn = []
    turn.append({"role": "user", "content": user_input})
    return assemble_provider_messages(
        system_content=system_prompt,
        history=llm_history,
        turn=turn,
    )

_DURATION_CN_NUM = {"半": 0.5, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
                    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


class SchedulerState(Enum):
    IDLE = "idle"
    THINKING = "thinking"
    TOOL_EXECUTING = "tool_executing"
    WAITING_USER = "waiting_user"
    COMPLETE = "complete"


@dataclass
class SchedulerResult:
    """调度器返回结果"""
    final_response: str
    tool_calls: List[Dict[str, Any]]
    state: SchedulerState
    need_user_input: bool
    thinking_chain: List[Dict[str, str]]
    pending_intent_check: bool = False
    # Machine receipt only; technical failures never become AI's chat text.
    failure_reason: str = ""
    # 每轮的 NL+thinking 对，用于前端按消息粒度展示思考过程
    intermediate_messages: List[Dict[str, str]] = field(default_factory=list)
    # 主动传图由同一次视觉响应生成的客观存储描述；空值表示没有可用描述。
    image_description: Optional[str] = None
    # Safe, validated metadata only.  Never contains the sidecar block/raw
    # provider output; binding to real message IDs happens after persistence.
    affect_sidecars: List[Dict[str, Any]] = field(default_factory=list)
    open_loop_sidecars: List[Dict[str, Any]] = field(default_factory=list)
    model_source: Optional[Dict[str, Any]] = field(default_factory=current_source)
    message_sources: Dict[str, Any] = field(default_factory=message_source_snapshot)
    message_timestamps: Dict[str, str] = field(default_factory=message_time_snapshot)

    def __post_init__(self):
        for message in self.intermediate_messages:
            if message.get("id") in self.message_timestamps:
                message["timestamp"] = self.message_timestamps[message["id"]]
        self.final_response, self.open_loop_sidecars = finalize_open_loop_sidecars(
            self.final_response, self.intermediate_messages, self.open_loop_sidecars,
            failed=bool(getattr(self, "failure_reason", "")),
        )
        self.final_response, self.affect_sidecars = finalize_affect_sidecars(
            self.final_response, self.intermediate_messages, self.affect_sidecars,
            failed=bool(getattr(self, "failure_reason", "")),
        )
        for item in self.thinking_chain or []:
            if isinstance(item, dict) and item.get("content"):
                item["content"] = _strip_affect_sidecar_text(_strip_open_loop_sidecar_text(item["content"]))






# 模块级提取函数（供 _DIRECT_INTENT_PATTERNS lambda 使用，避免 Python 类作用域闭包缺陷）

def _extract_search_query(msg: str) -> str:
    """从用户消息中提取搜索关键词。"""
    for prefix in ["帮我搜一下", "帮我搜", "搜一下", "搜索一下", "帮我查一下", "上网查一下",
                      "帮我查查", "帮我搜搜", "搜一搜", "查一查", "搜搜看", "查查看"]:
        if prefix in msg:
            rest = msg.split(prefix, 1)[1].strip()
            return re.sub(r'[？?！!。，,、\s]+$', '', rest)[:50] if rest else ""
    # 无前缀匹配时：去尾部标点 + 去常见语气前缀，保留完整搜索意图
    cleaned = re.sub(r'[？?！!。，,、\s]+$', '', msg)
    cleaned = re.sub(r'^(那个|帮我|我想|给我|你帮我|那你帮我|那帮我)\s*', '', cleaned)
    return cleaned[:50] if cleaned else msg[:50]


def _extract_ledger_keyword(msg: str) -> str:
    """从删除请求中提取关键词。'划掉零点前睡觉那一笔'→'零点前睡觉'"""
    for prefix in ["划掉", "划账", "删掉", "删除", "销账", "删账", "划",
                      "消账", "清账", "消了", "销了"]:
        if prefix in msg:
            rest = msg.split(prefix, 1)[1].strip()
            rest = re.sub(r'(那.?笔|那.?条|这.?笔|这.?条|那个|这个).*$', '', rest)
            rest = rest.strip('，。；！？、\n\r ')
            return rest[:15] if rest else ""
    return ""




def _extract_voice_text(msg: str) -> str:
    """从用户消息中提取要用语音说的内容。"""
    for prefix in ["我想用语音说", "让我用语音说", "说句话", "念出来",
                   "念给我听", "说给你听", "听我说"]:
        if prefix in msg:
            rest = msg.split(prefix, 1)[1].strip()
            if rest:
                rest = re.sub(r'^[：:，。；！？、\s]+', '', rest)
                return rest[:60] if rest else ""
    return ""


def _tool_call_signature(tool_name, parameters):
    key = {"tool": tool_name, "parameters": parameters}
    if False:
        # Identical reply text can address different explicitly selected notes.
        key["selected_note"] = board_selection.get()
    return json.dumps(key, ensure_ascii=False, sort_keys=True)


class BehaviorScheduler:
    """
    行为调度器 - 协调决策层、命令层和执行层

    架构说明：
    1. 决策层：Pro LLM 生成自然语言回复（可附闭合自然语言动作行）
    2. 参数/意图层：编译显式动作；未输出动作时 Flash 可从 NL 补漏
    3. 标准化层：规范化 JSON → 填充默认值 → 校验 schema
    4. 执行层：具体工具的实现

    双路径设计：
    - 快速路径：Pro 输出闭合动作行 → 转为内部合同后执行
    - Flash 路径：Pro 未输出 → 关键词预筛 → Flash 提取参数 → 执行
    """

    MAX_ROUNDS = 5

    def __init__(
        self,
        call_llm_func: Callable,
        glm_api_key: str = "",
        glm_api_url: str = "",
        glm_model: str = "glm-4v-flash",
        chrome_user_data: str = None,
        use_agent_tools: bool = True,
        llm_provider: str = "deepseek",
        llm_api_key: str = None,
        llm_base_url: str = None,
        llm_model: str = None,
        camera_device_name: str = "TIGA Device",
        final_reply_caller: Callable = None,  # 保留兼容，新流程不再使用
        # 主模型用于聊天及工具续轮
        pro_api_key: str = None,
        pro_model: str = None,
        pro_base_url: str = None,
        pro_provider: str = None,
        pro_profile_id: str = "",
        pro_profile_label: str = "",
        pro_supports_vision: bool = False,
    ):
        # 决策层组件
        self.call_llm = call_llm_func

        # 执行层组件（视觉工具现用 call_vision_api 统一入口，不再传 API key）
        self.tools = register_all_tools(
            glm_api_key=glm_api_key,
            glm_api_url=glm_api_url,
            glm_model=glm_model,
            chrome_user_data=chrome_user_data,
            camera_device_name=camera_device_name
        )

        # ── 手机端工具中继 ──
        self._pending_mobile_requests: Dict[str, asyncio.Future] = {}
        self._mobile_sender: Optional[Callable] = None  # 由 main.py WS handler 注入
        from .tools import set_mobile_relay_callback as _set_relay
        from shared_state import dispatch_mobile_tool, get_mobile_relay_callback

        async def _relay_to_phone(request_id: str, tool_name: str, params: dict) -> dict:
            """向手机发送工具执行请求，等待结果返回"""
            sender = self._mobile_sender
            if sender is None:
                _log_context_scheduler(f"MOBILE_RELAY ❌ _mobile_sender is None")
                raise RuntimeError("手机 WebSocket 未连接")
            _log_context_scheduler(f"MOBILE_RELAY → 发送: tool={tool_name} request_id={request_id[:8]}... pending={len(self._pending_mobile_requests)}")
            loop = asyncio.get_event_loop()
            future = loop.create_future()
            self._pending_mobile_requests[request_id] = future
            try:
                dispatched = await sender({
                    "type": "mobile_tool_request",
                    "request_id": request_id,
                    "tool": tool_name,
                    "params": params,
                })
                # Modern RelayHub owns the request future itself and returns a
                # result.  Legacy WebSocket senders only return None and use
                # handle_mobile_tool_result below, so keep both contracts.
                if isinstance(dispatched, dict) and ("success" in dispatched or "error" in dispatched):
                    return dispatched
                _log_context_scheduler(f"MOBILE_RELAY → 已发送到前端，等待回传...")
                result = await asyncio.wait_for(future, timeout=30.0)
                _log_context_scheduler(f"MOBILE_RELAY ✅ 收到回传: tool={tool_name} content={str(result.get('content', ''))[:80]}")
                return result
            except asyncio.TimeoutError:
                _log_context_scheduler(f"MOBILE_RELAY ⏰ 超时(30s): tool={tool_name}")
                raise
            except Exception as e:
                _log_context_scheduler(f"MOBILE_RELAY ❌ 异常: tool={tool_name} error={e}")
                # sender 可能指向已关闭的 WebSocket（被 wander WS 覆盖后断开）
                # 清除它，让下次连接能设新的 sender
                if self._mobile_sender is sender and (
                    "close message" in str(e).lower() or "closed" in str(e).lower()
                ):
                    self._mobile_sender = None
                    _log_context_scheduler(f"MOBILE_RELAY ⚠️ 已清除失效的 _mobile_sender（WebSocket已关闭）")
                raise
            finally:
                self._pending_mobile_requests.pop(request_id, None)

        if get_mobile_relay_callback() is None:
            _set_relay(_relay_to_phone)
        self._relay_to_phone = _relay_to_phone  # 暴露给 main.py 用于 phone_browser

        # 👁️ Eyes 感官工具依赖注入
        from .tools import inject_eyes_dependencies as _inject_eyes
        _inject_eyes(
            self.tools,
            flash_llm_func=self._call_flash_for_fusion,
            mobile_relay=dispatch_mobile_tool,
        )

        # 命令层组件（传递LLM函数用于意图识别）
        self.command_parser = CommandParser(self.tools, call_llm_func=call_llm_func)
        self.command_executor = CommandExecutor(self.tools)

        # 工具调用标准化层（在 agent_tools 流程中校验并补齐参数）
        self.tool_standardizer = ToolCallStandardizer(self.tools)

        # LLM 适配器（Pro 用于对话+工具决策，Flash 用于意图提取）
        self.use_agent_tools = use_agent_tools
        self.agent_tools_adapter = None  # 辅助模型及纯文本主模型的视觉委派
        self.pro_adapter = None           # 当前选定的主模型
        self.main_model_profile_id = pro_profile_id
        self.main_model_label = pro_profile_label
        self.main_model_supports_vision = pro_supports_vision

        if use_agent_tools:
            # Flash 适配器（便宜快速，工具多轮调用）
            self._init_agent_tools_adapter(
                provider=llm_provider,
                api_key=llm_api_key,
                base_url=llm_base_url,
                model=llm_model
            )
            # 当前主模型适配器
            if (pro_api_key or pro_provider in {"google-vertex"}) and pro_base_url and pro_model:
                self.pro_adapter = self.build_main_model_adapter(
                    provider=pro_provider or llm_provider,
                    api_key=pro_api_key,
                    base_url=pro_base_url,
                    model=pro_model
                )

        # 状态管理
        self._state = SchedulerState.IDLE
        self._status_callback: Optional[Callable] = None
        self._pushed_preview_nl = ''  # 已推送的预览 NL，用于 follow-up 去重
        self._pushed_preview_msg_id = ''  # 预览推送用的 message_id，与 _pushed_preview_nl 同生共死（B1 落盘 ID 复用）

        # Pro 模型最终回复调用器（新流程首轮 Pro 已出 NL，不再需要）
        self.final_reply_caller = final_reply_caller

    def _init_agent_tools_adapter(
        self,
        provider: str = "deepseek",
        api_key: str = None,
        base_url: str = None,
        model: str = None
    ):
        """初始化 agent_tools 适配器"""
        try:
            logger.info(f"Initializing agent_tools adapter: provider={provider}, model={model}")
            if provider == "deepseek":
                actual_model = model or os.getenv("DEEPSEEK_FLASH_MODEL") or "deepseek-v4-flash-vision-exp"
                logger.info(f"Creating DeepSeek wrapper with model: {actual_model}")
                self.agent_tools_adapter = AgentToolsAdapter.for_deepseek(
                    api_key=api_key,
                    model=actual_model,
                    base_url=base_url,
                )
            elif provider == "glm":
                self.agent_tools_adapter = AgentToolsAdapter.for_glm(
                    api_key=api_key,
                    model=model or "glm-4"
                )
            elif provider == "ollama":
                self.agent_tools_adapter = AgentToolsAdapter.for_ollama(
                    model=model or "llama3.1",
                    base_url=base_url or "http://localhost:11434/v1"
                )
            else:
                # 通用OpenAI兼容
                self.agent_tools_adapter = AgentToolsAdapter.for_openai_compatible(
                    api_key=api_key,
                    base_url=base_url,
                    model=model
                )

            # 注册所有工具
            self.agent_tools_adapter.register_tools(list(self.tools.values()))
            logger.info(f"agent_tools adapter initialized with provider: {provider}")

        except Exception as e:
            logger.warning(f"Failed to init auxiliary adapter: {e}")
            self.agent_tools_adapter = None

    def build_main_model_adapter(
        self,
        provider: str,
        api_key: str,
        base_url: str,
        model: str,
    ) -> AgentToolsAdapter:
        """Build and validate a replacement main adapter without changing live routing."""
        if (not api_key and provider not in {"google-vertex"}) or not base_url or not model:
            raise ValueError("主聊天模型的 key、base_url 或模型名未配置完整")
        if provider == "deepseek":
            adapter = AgentToolsAdapter.for_deepseek(api_key=api_key, model=model, base_url=base_url)
        else:
            adapter = AgentToolsAdapter.for_openai_compatible(
                api_key=api_key,
                base_url=base_url,
                model=model,
                compact_flash_responses=False,
                auth_mode="google-vertex" if provider == "google-vertex" else "",
            )
        adapter.register_tools(list(self.tools.values()))
        return adapter

    def activate_main_model_adapter(
        self,
        adapter: AgentToolsAdapter,
        *,
        profile_id: str,
        label: str,
        supports_vision: bool,
    ) -> Optional[AgentToolsAdapter]:
        """Atomically swap the adapter used by subsequent provider calls."""
        previous = self.pro_adapter
        self.pro_adapter = adapter
        self.main_model_profile_id = profile_id
        self.main_model_label = label
        self.main_model_supports_vision = supports_vision
        logger.info(
            "Main chat profile activated: id=%s model=%s vision=%s",
            profile_id,
            getattr(getattr(adapter, "_wrapper", None), "model", ""),
            supports_vision,
        )
        return previous

    def _select_chat_adapter(self, vision_required: bool):
        """Select an endpoint-owning adapter; never mix a key/model with another base URL."""
        if self.pro_adapter and vision_required and not main_supports_vision(self):
            return self.agent_tools_adapter, "FlashVision"
        if self.pro_adapter:
            return self.pro_adapter, self.main_model_label or "Main"
        return None, self.main_model_label or "Main"

    async def _call_flash_for_fusion(self, prompt: str) -> str:
        """用 Flash 模型（温度=0）处理单条文本融合任务，返回纯文本。供 Eyes 等感官工具调用。"""
        adapter = self.agent_tools_adapter
        if not adapter:
            raise RuntimeError("Flash adapter 未初始化")
        result = await adapter.execute(
            user_input=prompt,
            conversation_history=[],
            system_prompt="你是数据分析模块，请直接输出分析结果，不要使用工具调用格式。"
        )
        return result.get("natural_language") or result.get("content", "")

    def set_status_callback(self, callback: Callable):
        self._status_callback = callback

    def clear_status_callback_if(self, expected: Callable):
        """A closing connection must not clear a newer turn's status sink."""
        if self._status_callback is expected:
            self._status_callback = None

    def set_image_model(self, model: str):
        """切换所有视觉工具的图像分析模型"""
        for tool in self.tools.values():
            if hasattr(tool, 'set_image_model'):
                tool.set_image_model(model)

    async def _notify_status(self, status: str, data: Dict = None):
        if status == "llm_reply" and data and data.get("content"):
            # This is the single shared NL exit for HTTP/WS scheduler paths.
            # Strip before the callback and before mobile notification so no
            # intermediate bubble can expose or persist the control block.
            data = dict(data)
            stamp_reply(data)
            bind_message_source(data)
            data["content"] = _capture_open_loop_sidecar(
                data.get("content"), origin="stream", message_id=str(data.get("message_id") or "")
            )
            data["content"] = _capture_affect_sidecar(
                data.get("content"), origin="stream", message_id=str(data.get("message_id") or "")
            )
            from visible_reply import clean_visible_reply
            data["content"] = clean_visible_reply(data["content"])
            if data.get("reasoning"):
                data["reasoning"] = _strip_affect_sidecar_text(_strip_open_loop_sidecar_text(data["reasoning"]))
            data["affect_sidecar_metadata"] = [
                {
                    "valid": bool(item.get("valid")),
                    "diagnostics": list(item.get("diagnostics") or []),
                    "origin": item.get("origin", "stream"),
                    "message_id": item.get("message_id", ""),
                }
                for item in (_AFFECT_SIDECAR_CONTEXT.get() or [])
                if item.get("message_id") == str(data.get("message_id") or "")
            ]
        if self._status_callback:
            try:
                await self._status_callback(status, data or {})
            except Exception:
                pass  # 客户端已断开，静默忽略，不中断 LLM 处理管道

        # 自动推送 AI 的回复到手机通知栏（在 WS 仍活跃时发送）
        if status == "llm_reply" and data and data.get("content"):
            content = data["content"].strip()
            if content and len(content) > 2:  # 过滤极短回复
                try:
                    from .tools import push_mobile_notification as _pmn
                    import asyncio as _asyncio_pmn
                    _asyncio_pmn.ensure_future(_pmn("AI", content, assistant_body=True))
                except Exception:
                    pass

    async def _execute_command(self, command: Command) -> Dict[str, Any]:
        """Run one tool command with live UI-only progress emission and idle refresh."""
        from .execution_context import reset_tool_progress_emitter, set_tool_progress_emitter

        async def _emit(step_text: str) -> None:
            try:
                from wander_manager.mode_switch import get_mode_switch
                get_mode_switch().touch_foreground_activity()
            except Exception:
                pass
            await self._notify_status(
                "tool_progress",
                {"tool": command.tool, "description": step_text},
            )

        token = set_tool_progress_emitter(_emit)
        try:
            return await self.command_executor.execute(command)
        finally:
            reset_tool_progress_emitter(token)

    async def _push_llm_reply(self, content: str, reasoning: str = None):
        """推送 llm_reply 到前端（内容推送的唯一通道）。"""
        if not content or not content.strip():
            return
        sid = getattr(self, '_current_session_id', '')
        msg_id = f"msg_{sid}_{now_iso()}" if sid else f"msg_{now_iso()}"
        self._last_push_message_id = msg_id  # 供 _persist_chat_result 取用，确保推送与落盘 ID 一致
        data = {
            "content": content.strip(),
            "message_id": msg_id
        }
        if reasoning:
            data["reasoning"] = reasoning
        await self._notify_status("llm_reply", data)


    @classmethod
    def _safe_nl(cls, natural_language: str, assistant_content: str) -> str:
        """获取清洗后的自然语言：优先用 NL，为空时从 raw content 提取并清洗语音标记"""
        nl = cls._clean_frontend_content(natural_language)
        if nl:
            return nl
        return cls._clean_frontend_content(assistant_content)


    @staticmethod
    def _build_tool_narrative(tools_label: str, multi: bool = False) -> str:
        """工具轮情境锚定（单/多工具路径共用，trap 47 同步保障）

        续写模式：Pro 最擅长续写，引导"接着往下说"比"收尾/补充"更自然。
        配合 COMPLETE 路径段落级 fuzzy 去重砍掉重叠段落。
        """
        _tools = tools_label
        _results_loc = "各工具结果在下一条工具执行回执里" if multi else "结果在下一条工具执行回执里"
        return (
            f"你刚刚已经回复了人类伙伴——她都看到了。"
            f"本轮涉及 {_tools}，{_results_loc}，各项是否执行及是否成功以回执为准。"
            "接着已经显示的话往下说；动作格式沿本入口的输出合同。"
        )

    @staticmethod
    def _clean_rejected_tool_nl(content: str) -> str:
        """Drop protocol-loop placeholders that must never become chat history."""
        cleaned = str(content or "").strip()
        return "" if cleaned in {"嗯", "嗯。"} else cleaned

    @staticmethod
    def _is_hanging_tool_preview(content: str) -> bool:
        """Whether a would-be final reply still promises an already-finished action."""
        text = str(content or "").strip()
        return any(marker in text for marker in (
            "我先查", "我再查", "我查下", "我查一下",
            "我先看看", "我再看看", "让我再看看", "我去查",
        ))

    @staticmethod
    def _grounded_result_fallback(tool_calls: List[Dict[str, Any]]) -> str:
        """Do not turn raw tool payloads into AI's dialogue on finalization failure."""
        from .result_notice import result_notice
        return result_notice(tool_calls)

    @classmethod
    def _recover_unverified_result_reply(cls, content: str, *, has_prior_reply: bool) -> str:
        """Keep AI's natural reply when only the hidden result footer is missing.

        The result-consumption footer is a diagnostic contract, not user-facing
        dialogue.  A missing footer must not replace an otherwise natural model
        response with an internal receipt.  If the response is only a protocol
        placeholder or a stale pre-tool promise, suppress it when an earlier
        visible reply can carry the tool attachment.
        """
        text = str(content or "").strip()
        if has_prior_reply and (text in {"嗯", "嗯。"} or cls._is_hanging_tool_preview(text)):
            return ""
        return text

    @staticmethod
    def _split_result_refs(content: str) -> tuple[str, set[str]]:
        """Remove the hidden result-consumption footer and return declared tool names."""
        text = str(content or "")
        pattern = re.compile(r"(?:^|\n)RESULTS_USED\s*[:：]\s*(\[[^\n]*\])\s*$", re.IGNORECASE)
        match = pattern.search(text.strip())
        if not match:
            return text.strip(), set()
        refs: set[str] = set()
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, list):
                refs = {str(item).strip() for item in parsed if str(item).strip()}
        except (TypeError, ValueError, json.JSONDecodeError):
            refs = set()
        cleaned = pattern.sub("", text.strip()).strip()
        return cleaned, refs

    @staticmethod
    def _required_model_result_tools(tool_calls: List[Dict[str, Any]]) -> set[str]:
        return {
            str(record.get("tool") or "").strip()
            for record in (tool_calls or [])
            if isinstance(record, dict)
            and record.get("delivery", "model") != "ui_only"
           
            and record.get("tool") != "xiaohongshu"
            and str(record.get("tool") or "").strip()
        }

    @staticmethod
    def _tool_limit_count(tool_calls: List[Dict[str, Any]], tool_name: str, tool_instance: Any) -> int:
        success_only = bool(getattr(tool_instance, "single_use_success_only", False))
        return sum(
            1 for record in tool_calls
            if isinstance(record, dict)
            and record.get("tool") == tool_name
            and record.get("status") not in {"skipped", "rejected"}
            and (not success_only or record.get("success") is True)
        )

    @staticmethod
    def _is_retryable_failed_signature(
        tool_instance: Any,
        signature: str,
        tool_call_results: Dict[str, Dict[str, Any]],
        tool_call_attempts: Dict[str, int],
    ) -> bool:
        """Allow at most one bounded retry on the same signature when single_use_success_only is enabled."""
        previous = tool_call_results.get(signature)
        return (
            bool(getattr(tool_instance, "single_use_success_only", False))
            and previous is not None
            and not previous.get("success")
            and tool_call_attempts.get(signature, 0) < 2
        )

    @staticmethod
    def _dedup_paragraphs(text: str, messages: list, threshold: float = 0.92) -> str:
        """Only trim leading near-identical paragraphs already said in this user turn.

        Older assistant turns are not a deletion pool: a story may deliberately
        revisit a motif.  Never keep a duplicate last paragraph as a fallback.
        """
        if not text or not messages:
            return text
        import difflib as _difflib
        latest_user = max((index for index, item in enumerate(messages)
                           if item.get("role") == "user"), default=-1)
        _pool = []
        for _m in messages[latest_user + 1:]:
            if _m.get("role") == "assistant":
                _mc = (_m.get("content") or "").strip()
                if _mc and len(_mc) >= 20:
                    _pool.extend(p.strip() for p in _mc.split("\n\n") if p.strip())
        if not _pool:
            return text
        _paras = [p.strip() for p in text.split("\n\n") if p.strip()]
        if not _paras:
            return text
        first_new = 0
        for _fp in _paras:
            _best = max((_difflib.SequenceMatcher(None, _fp, _ip).ratio()
                         for _ip in _pool), default=0)
            if _best < threshold:
                break
            first_new += 1
        return "\n\n".join(_paras[first_new:])

    def _build_system_prompt(self) -> str:
        """构建决策层系统提示词"""
        from .tool_guidance import build_stable_tool_guidance
        from tool_action_protocol import ACTION_FORMAT
        return f"""{build_stable_tool_guidance(self.tools)}

{ACTION_FORMAT}

边界说明：
- 明确要看摄像头、拍照或自拍时使用 eyes；泛问人类伙伴在做什么时结合新鲜事实与工具能力自行选择感官。
- 工具返回真实回执后，再决定继续调用或直接回应人类伙伴；无需工具时直接对话。"""


    def _extract_camera_prompt(self, user_message: str) -> Optional[str]:
        """从用户消息中识别明确的摄像头查看意图。"""
        text = (user_message or "").strip()
        lowered = text.lower()

        has_camera_word = any(word in lowered for word in [
            "摄像头", "camera", "webcam", "镜头"
        ])
        has_view_intent = any(word in lowered for word in [
            "看", "看看", "打开", "开一下", "试试", "试试看", "拍", "捕获",
            "scan", "capture", "open"
        ])
        implicit_view = any(phrase in lowered for phrase in [
            "看看我", "看一下我", "看看桌面", "看看房间", "看看环境",
            "看到空的桌面", "能看到"
        ])

        if not ((has_camera_word and has_view_intent) or implicit_view):
            return None

        if any(word in lowered for word in ["桌面", "desk", "table"]):
            return "请通过摄像头观察画面，重点描述桌面上有什么、是否有人在画面中。"
        if any(word in lowered for word in ["我", "脸", "表情", "本人"]):
            return "请通过摄像头观察用户是否在画面中，并描述可见的人物、表情和环境。"
        return "请描述摄像头画面中的内容，包括人物、环境、物品等。"

    # ── 手机工具中继接口 ──

    def set_mobile_sender(self, sender: Optional[Callable]):
        """Refresh the legacy sender; sensory tools read the current shared relay."""
        self._mobile_sender = sender
        from shared_state import dispatch_mobile_tool
        from .tools import inject_eyes_dependencies
        inject_eyes_dependencies(
            self.tools,
            flash_llm_func=self._call_flash_for_fusion,
            mobile_relay=dispatch_mobile_tool,
        )

    def handle_mobile_tool_result(self, request_id: str, success: bool, result: dict, error: str):
        """处理手机回传的工具执行结果"""
        rid = request_id[:8] if request_id else "?"
        _log_context_scheduler(
            f"MOBILE_RELAY ← 收到回传: request_id={rid} success={success} "
            f"content={str(result.get('content', ''))[:80] if result else 'N/A'} "
            f"pending_count={len(self._pending_mobile_requests)}"
        )
        future = self._pending_mobile_requests.get(request_id)
        if future and not future.done():
            if success:
                _log_context_scheduler(f"MOBILE_RELAY ← future.set_result (success)")
                future.set_result(result)
            else:
                # 把 result.content 也带进异常，防止诊断信息丢失（手机端失败时 diagnostic 在 content 里）
                extra = result.get("content", "") if result else ""
                detail = error or extra or "未知错误"
                _log_context_scheduler(f"MOBILE_RELAY ← future.set_exception: {detail[:200]}")
                future.set_exception(RuntimeError(detail))
        elif future:
            _log_context_scheduler(f"MOBILE_RELAY ← future already done, ignoring")
        else:
            _log_context_scheduler(f"MOBILE_RELAY ← no matching future for {rid} (可能已超时清理)")

    @main_route_scope
    async def process_message(
        self,
        user_message: str,
        conversation_history: List[Dict] = None,
        system_prompt: str = None,
        platform: str = "pc",
        session_id: str = "",
        images: Optional[List[str]] = None,
        message_id: str = "",
        turn_id: str = "",
        raw_user_message: Optional[str] = None,
        inspection_call_id: str = "",
        audio_input: Optional[Dict] = None,
        retained_images: Optional[List[Dict]] = None,
        chat_upload_count: int = 0,
        delivery_persona: str = "",
    ) -> SchedulerResult:
        """
        处理用户消息，Pro 生成 NL → 关键词预筛 → Flash 提取意图+参数 → 执行。

        Args:
            user_message: 用户消息
            conversation_history: 对话历史
            system_prompt: 自定义系统提示词
            platform: "pc" | "mobile" — 手机端排除 PC 专属工具
            images: 用户直接发图的 base64/dataURL 列表。非空时本轮切 flash-vision 看图（可调工具）。
            message_id: 当前用户消息的稳定身份，用于请求与回执定位
            turn_id: 当前轮次身份；为空时复用 message_id
            raw_user_message: 未附加视觉/语音系统说明的原始人类消息，供工具执行边界读取

        Returns:
            SchedulerResult: 调度结果
        """
        from .execution_context import (
            reset_request_identity, reset_request_platform, reset_request_user_message,
            set_request_identity, set_request_platform, set_request_user_message,
            set_request_protected_texts, reset_request_protected_texts,
            set_request_visual_transport, reset_request_visual_transport,
        )

        platform_token = set_request_platform(platform)
        user_message_token = set_request_user_message(
            user_message if raw_user_message is None else raw_user_message
        )
        request_identity_tokens = set_request_identity(
            session_id, message_id, turn_id or message_id
        )
        from .execution_context import chat_upload_source
        from voice_manager.native_input import transcription_scope
        transcription_token = transcription_scope.set((audio_input or {}).get('transcription_id', ''))
        protected_texts_token = set_request_protected_texts([
            system_prompt or '',
            *(item.get('content') for item in (conversation_history or [])
              if isinstance(item, dict) and (item.get('role') == 'system'
                  or item.get('name') in {'mirrow_inner_record', 'mirrow_inner_snapshot'})),
        ])
        from context_inspection import bind_build, reset_build
        inspection_token = bind_build(inspection_call_id)
        affect_sidecar_token = _AFFECT_SIDECAR_CONTEXT.set([])
        open_loop_sidecar_token = _OPEN_LOOP_SIDECAR_CONTEXT.set([])
        message_clock_token = message_clock.set({})
        affect_attempt_token = _AFFECT_PROVIDER_ATTEMPT.set(0)
        affect_provider_ok_token = _AFFECT_PROVIDER_OK.set(False)
        visual_transport_token = set_request_visual_transport(
            self.use_agent_tools and bool(self.pro_adapter or self.agent_tools_adapter))
        upload_token = chat_upload_source.set(
            (session_id, message_id, chat_upload_count) if chat_upload_count and session_id and message_id else None
        )
        try:
            # 纪念日自动检测：在用户消息上并行检测，不阻塞正常回复（决策 F）
            self._maybe_detect_memorial(user_message)

            # 存 session_id 供 _push_llm_reply 生成与 _persist_chat_result 一致的 im_ ID
            self._current_session_id = session_id
            self._current_user_message_id = str(message_id or "")
            # Never let a previous HTTP/WS turn's pushed ID become the final
            # assistant identity when this turn takes a no-push/error branch.
            self._last_push_message_id = ""

            if self.use_agent_tools:
                return await self._process_with_agent_tools(
                    user_message, conversation_history, system_prompt,
                    platform, session_id, images, message_id=message_id,
                    audio_input=audio_input,
                    retained_images=retained_images,
                )
            return await self._process_legacy(
                user_message, conversation_history, system_prompt, images=images, retained_images=retained_images
            )
        finally:
            chat_upload_source.reset(upload_token)
            message_clock.reset(message_clock_token)
            transcription_scope.reset(transcription_token)
            reset_request_visual_transport(visual_transport_token)
            _AFFECT_PROVIDER_OK.reset(affect_provider_ok_token)
            _AFFECT_PROVIDER_ATTEMPT.reset(affect_attempt_token)
            _AFFECT_SIDECAR_CONTEXT.reset(affect_sidecar_token)
            _OPEN_LOOP_SIDECAR_CONTEXT.reset(open_loop_sidecar_token)
            reset_build(inspection_token)
            reset_request_identity(request_identity_tokens)
            reset_request_protected_texts(protected_texts_token)
            reset_request_user_message(user_message_token)
            reset_request_platform(platform_token)

    def _maybe_detect_memorial(self, user_message: str):
        """
        纪念日自动检测（决策 F）：在用户原始消息上检测纪念日意图。
        与 LLM 正常回复并行执行，不阻塞用户看到回复。

        检测流程：关键词预筛 → LLM Flash 意图确认 → 创建待确认日历事件 → WS 推送
        """
        from .intent_parser import has_memorial_signal

        if not has_memorial_signal(user_message):
            return

        # 生成去重 key
        today_mm_dd = datetime.now().strftime("%m-%d")
        title_prefix = user_message[:20].strip()
        dedup_key = f"{today_mm_dd}_{title_prefix}"

        # 检查内存去重
        try:
            from calendar_manager.manager import get_global_calendar_manager
            cal_mgr = get_global_calendar_manager()
            if cal_mgr.is_duplicate_suggestion(today_mm_dd, title_prefix):
                return
            cal_mgr.mark_suggestion_seen(today_mm_dd, title_prefix)
        except Exception:
            pass  # 日历管理器可能未初始化

        # 后台任务：LLM 意图确认 + 内容填写 + 创建事件 + WS 推送
        async def _background_detection():
            try:
                # 1. LLM Flash 意图确认
                confirm_prompt = f"""判断以下用户消息是否表达了"想把今天作为一个纪念日，以后每年都要记下来"的意图。

用户消息："{user_message[:300]}"

请只回复 JSON（不要 markdown）：
- 如果是纪念日意图：{{"intent":"memorial","title":"纪念日标题（简短）","description":"备注描述（1句话）","emotion":"情绪（开心/感动/怀念/珍惜等）"}}
- 如果不是：{{"intent":"not_memorial"}}

注意：
- 仅当用户明确表达"今天很重要/要记住/每年都要/第一次/纪念"等纪念含义时才判定 memorial
- 普通聊天、日常对话判定为 not_memorial
- title 要简短（不超过15字），description 要自然"""

                result = await self._call_flash_for_memorial(confirm_prompt)
                if not result or result.get("intent") != "memorial":
                    return

                title = result.get("title", "纪念日")[:30]
                description = result.get("description", "")[:100]
                emotion = result.get("emotion", "")

                # 2. 创建待确认的纪念日日历事件（is_active=False，决策 G）
                from calendar_manager.manager import get_global_calendar_manager
                from calendar_manager.models import CalendarEventCreateRequest

                cal_mgr = get_global_calendar_manager()
                req = CalendarEventCreateRequest(
                    title=title,
                    description=description,
                    event_type="memorial",
                    date_string=f"{datetime.now().year:04d}-{today_mm_dd}",
                    creator="AI",
                    emotion=emotion,
                    is_active=False,  # 待用户确认
                )
                event = cal_mgr.create_event(req)

                # 3. 通过 WebSocket 推送到前端确认
                await cal_mgr.broadcast_memorial_suggestion(event)

            except Exception as e:
                import logging
                logging.getLogger(__name__).warning(f"纪念日后台检测失败: {e}")

        import asyncio as _asyncio
        try:
            _asyncio.create_task(_background_detection())
        except Exception:
            pass

    async def _call_flash_for_memorial(self, prompt: str) -> dict | None:
        from context_builder.channel_projection import backend_turn
        from wander_manager.flash_structured import call_flash_json_detailed

        result = await call_flash_json_detailed(
            [backend_turn(prompt)], route_label="memorial_detect", temperature=0,
            max_tokens=256, enable_thinking=False,
        )
        return result.parsed if result.status == "ok" else None

    def _call_in_turn_scope(self, call) -> bool:
        if not isinstance(call, dict):
            return True
        from tool_action_protocol import resolve_tool_name
        name = call.get('tool') or call.get('name') or call.get('function') or call.get('tool_name') or ''
        tools = getattr(self, "tools", {})
        tool = tools.get(resolve_tool_name(str(name), tools))
        return not getattr(tool, 'turn_scoped', False) or tool.visible_to_pro

    def _build_flash_extraction_tools_desc(self, platform: str = "pc") -> str:
        """构建 Flash 提取用的精简工具描述。≤3000 字符。"""
        lines = []
        for name, tool in self.tools.items():
            if not can_recover(name, self.tools):
                continue
            schema = getattr(tool, 'parameters_schema', None) or {}
            if not schema.get("properties"):
                schema = getattr(tool, 'input_schema', None) or {}
            props = schema.get("properties", {})
            required = schema.get("required", [])
            # The fallback extractor gets a compact catalogue rather than the
            # full per-tool schema.  Never let that compression hide required
            # fields: scheduled tools place trigger_type/trigger_config after
            # several descriptive optionals, which previously made valid
            # fallback calls impossible to construct.
            param_names = [pname for pname in required if pname in props]
            for pname in props:
                if pname not in param_names and len(param_names) < 3:
                    param_names.append(pname)
            param_parts = []
            for pname in param_names:
                pdef = props[pname]
                req = "" if pname in required else "?"
                desc_cap = 72 if pname in required else 12
                desc = pdef.get("description", "")[:desc_cap]
                if "enum" in pdef:
                    desc = "/".join(str(v) for v in pdef["enum"])
                param_parts.append(f"{req}{pname}:{desc}")
            param_str = " ".join(param_parts) if param_parts else ""
            fd = (getattr(tool, 'flash_description', '') or '').strip()
            desc = (fd or tool.description)[:40].replace("\n", " ")
            lines.append(f"{name}: {desc} | {param_str}")
        result = "\n".join(lines)
        _tool_cap = _cap("flash_tools_cap", 3000)
        if len(result) > _tool_cap:
            logger.warning(f"Flash 工具描述超过 {_tool_cap} 字符 ({len(result)})，已截断，末尾工具可能不可见")
            return result[:_tool_cap]
        return result

    # ── 时间表达推断（纯规则，零 LLM）──────────────────
    _CN_NUM = _DURATION_CN_NUM
    _TIME_PATTERNS = [
        (re.compile(r'(\d+)\s*小时后'), lambda m: timedelta(hours=int(m.group(1)))),
        (re.compile(r'(\d+)\s*分钟后'), lambda m: timedelta(minutes=int(m.group(1)))),
        (re.compile(r'半个小时后|半小时后'), lambda m: timedelta(minutes=30)),
        (re.compile(r'([一两二三四五六七八九十])\s*分钟后'),
         lambda m: timedelta(minutes=_DURATION_CN_NUM.get(m.group(1), 1))),
        (re.compile(r'([半一两二三四五六七八九十]+)\s*小时后'),
         lambda m: timedelta(hours=_DURATION_CN_NUM.get(m.group(1), 1))),
        (re.compile(r'等会儿|过会儿|过一阵|一会后|待会儿|待会'), lambda m: timedelta(minutes=5)),
        (re.compile(r'晚点'), lambda m: timedelta(minutes=30)),
    ]

    @classmethod
    def _infer_future_time(cls, text: str) -> Optional[str]:
        """从自然语言文本推断未来时间，返回 ISO 8601 datetime 字符串或 None。"""
        if not text:
            return None
        for pattern, delta_fn in cls._TIME_PATTERNS:
            m = pattern.search(text)
            if m:
                try:
                    return (datetime.now() + delta_fn(m)).isoformat(timespec='seconds')
                except Exception:
                    continue
        return None

    def _normalize_tool_params(self, tool_name: str, params: dict) -> None:
        """标准化前归一化工具参数，修复 Flash 提取的常见格式偏差。"""
        if tool_name in ("create_scheduled_task", "schedule_self_task"):
            tc = params.get("trigger_config")
            if isinstance(tc, str) and tc.strip():
                today = datetime.now().strftime("%Y-%m-%d")
                match = re.search(r'(\d{1,2}):?(\d{2})?', tc.strip())
                if match:
                    h, m = int(match.group(1)), int(match.group(2) or 0)
                    params["trigger_config"] = {"datetime": f"{today}T{h:02d}:{m:02d}:00"}
                    if "trigger_type" not in params:
                        params["trigger_type"] = "datetime"
            elif isinstance(tc, dict) and "trigger_type" not in params:
                if tc.get("datetime"):
                    params["trigger_type"] = "datetime"
                elif tc.get("cron"):
                    params["trigger_type"] = "cron"
        if tool_name == "schedule_self_task":
            tc = params.get("trigger_config")
            if not isinstance(tc, dict) or not (tc.get("datetime") or tc.get("cron")):
                text = params.get("execution_prompt", "") or params.get("title", "")
                dt = self._infer_future_time(text)
                if dt:
                    params["trigger_config"] = {"datetime": dt}
                    params.setdefault("trigger_type", "datetime")
    def _execution_tool_params(self, tool_name: str, params: dict, raw_call=None) -> dict:
        """Add trusted runtime-only fields after public contract validation."""
        execution_params = dict(params or {})
        from .intent_evidence import RecoveredToolCall
        if tool_name in {"schedule_self_task", "schedule_checkup"} and isinstance(raw_call, RecoveredToolCall):
            execution_params['_separate_from'] = raw_call.separate_from
        if tool_name in ("capture_camera", "take_screenshot"):
            execution_params["capture_only"] = True
        if tool_name in ("manage_ledger", "send_voice"):
            sid = getattr(self, '_current_session_id', '')
            if sid:
                # Runtime authority always wins; a provider can neither supply
                # nor redirect an internal conversation binding.
                execution_params["_session_id"] = sid
        return execution_params

    # 工具执行后的反馈话术（按工具名匹配，让 Pro 知道自己完成了什么）
    # 2026-07-16 瘦身：移除"请描述/请告知/请引用"的命令式措辞——这是多轮工具链
    # Pro 重复叙述数据的首要驱动力（API测试验证：砍掉命令式后 fuzzy ratio 0.30→0.18）。
    # 保留"结果在上方工具返回材料中"做 grounding 防幻觉，保留个性语气指引保人设。

    @classmethod
    def _clean_voice_markers(cls, text: str) -> str:
        """解析动作前仅剥语音控制标记，完整正文清洗由输出边界负责。"""
        if not text:
            return ""
        from visible_reply import strip_voice_markers
        return strip_voice_markers(text)

    @classmethod
    def _clean_frontend_content(cls, text: str) -> str:
        """清洗推送到前端的内容：去除所有内部格式标记"""
        if not text:
            return ""
        before_ol_count = len(_OPEN_LOOP_SIDECAR_CONTEXT.get() or [])
        text = _capture_open_loop_sidecar(text, origin="content", message_id="")
        captured_ol = len(_OPEN_LOOP_SIDECAR_CONTEXT.get() or []) > before_ol_count
        before_capture_count = len(_AFFECT_SIDECAR_CONTEXT.get() or [])
        text = _capture_affect_sidecar(text, origin="content", message_id="")
        captured_affect = len(_AFFECT_SIDECAR_CONTEXT.get() or []) > before_capture_count
        from visible_reply import clean_visible_reply
        text = clean_visible_reply(text)
        if captured_affect or any(
            item.get("origin") == "provider" and not item.get("visible_hash")
            for item in (_AFFECT_SIDECAR_CONTEXT.get() or [])
        ):
            _mark_latest_affect_visible_text(text)
        if captured_ol or any(
            item.get("origin") == "provider" and not item.get("visible_hash")
            for item in (_OPEN_LOOP_SIDECAR_CONTEXT.get() or [])
        ):
            _mark_latest_open_loop_visible_text(text)
        return text


    # Pro NL 中表示"已执行"的编造信号词（用于反幻觉检测）
    # 注意：不含 "让我看看"/"我看一下"——角色对话中太常见（"手伸过来让我看看"），
    #   不含单字 "显示"——太宽泛（"屏幕显示""表情显示"等日常表达）
    _RESULT_SIGNAL_WORDS = {
        # ── 账本写入/消账信号 ──
        "已经记", "记了一", "记了笔", "我给你记", "记你一笔",
        "账本上写", "账本记", "账本里有", "账上记",
        "账消了", "账清了", "账删了", "划掉了", "把账消掉", "已消了", "消掉了",
        # ── 排期/提醒/日历写入或删除信号 ──
        "重新设", "重设", "设了新的", "设了个", "设好了",
        "定好了提醒", "定好了闹钟", "定了提醒", "定了闹钟",
        "已经删", "已删了", "删掉了",
    }

    # 信号词 → 工具映射（告诉 Flash 每个信号对应什么工具）
    _SIGNAL_TOOL_MAP = {
        "删掉了": "manage_scheduled_task(delete)/manage_ledger(delete)",
        "已经删": "manage_scheduled_task(delete)/manage_ledger(delete)",
        "已删了": "manage_scheduled_task(delete)/manage_ledger(delete)",
        "已消了": "manage_ledger(delete)", "消掉了": "manage_ledger(delete)",
        "账消了": "manage_ledger(delete)", "账清了": "manage_ledger(delete)",
        "账删了": "manage_ledger(delete)", "划掉了": "manage_ledger(delete)",
        "把账消掉": "manage_ledger(delete)",
        "重新设": "create_scheduled_task", "重设": "create_scheduled_task",
        "设了新的": "create_scheduled_task", "设了个": "create_scheduled_task",
        "设好了": "create_scheduled_task",
        "定好了提醒": "create_scheduled_task", "定好了闹钟": "create_scheduled_task",
        "定了提醒": "create_scheduled_task", "定了闹钟": "create_scheduled_task",
        "已经记": "manage_ledger(add)/manage_calendar(add_memorial)",
        "记了一": "manage_ledger(add)", "记了笔": "manage_ledger(add)",
        "我给你记": "manage_ledger(add)", "记你一笔": "manage_ledger(add)",
        "账本上写": "manage_ledger", "账本记": "manage_ledger",
        "账本里有": "manage_ledger", "账上记": "manage_ledger",
    }

    _RECOVERABLE_WRITE_CUE_RE = re.compile(
        r"(?:账本|记账|记一笔|欠账|记仇|销账|划账|删账|清账|划掉|旧账|"
        r"提醒|闹钟|日程|排期|纪念日|日历|定时|延时查岗|过会儿?查岗|"
        r"分钟后|小时后|明早|明晚|今晚)",
        re.IGNORECASE,
    )
    _RECOVERY_CANDIDATE_REASONS = frozenset({
        "explicit_delegation", "future_action", "assistant_commitment",
    })

    @classmethod
    def _has_recoverable_write_cue(cls, *texts: str) -> bool:
        return any(cls._RECOVERABLE_WRITE_CUE_RE.search(str(t or "")) for t in texts if t)

    # Thinking 动作词：检测 Pro 脑内计划中的工具意图
    # 2026-08-17 加工具名：Pro 思考直接提到工具名（如"用 schedule_self_task 设查岗"）
    # 但没输出 TOOL_CALL 时，只靠动作词（"设置/调用"）检测不到 → 工具漏调用。
    # 2026-08-18 收窄：工具名全部移除——CoT 提到工具名常是探索性思考（如"要不要用 band 查心率"），
    # 触发 Flash 补调用会造成误调用/级联多轮（降本更新后"多轮消息生成"根因）。
    # 工具名由 Pro 的显式调用或 Flash 语义层判定，不扫描思考文本直接执行。
    _THINKING_ACTION_KEYWORDS = {
        "删除", "删了", "删掉", "删一下", "创建", "新建", "添加", "加上",
        "列出", "查看", "查询", "搜索", "修改", "更改", "编辑", "更新",
        "取消", "撤销", "移除", "执行", "调用", "触发", "运行",
        "获取", "读取", "检查", "检测", "打开", "关闭", "停止", "启动",
        "切换", "调整", "设置", "delete", "create", "list", "add", "edit",
    }

    @classmethod
    def _build_flash_context(cls, user_message: str, pro_nl: str, reasoning: str,
                             pro_tool_call: Optional[Dict] = None,
                             executed_tools: Optional[List[Dict]] = None,
                             signal_hits: Optional[List[str]] = None,
                             signal_tools: Optional[set] = None,
                             think_hits: Optional[List[str]] = None,
                             candidate_reasons: Optional[List[str]] = None) -> str:
        """构建 Flash 的结构化输入：包含工具调用状态 + 已执行历史 + 分层检测结果。"""
        parts = []

        # 本轮 Pro 的工具调用状态
        if pro_tool_call:
            tc_list = pro_tool_call if isinstance(pro_tool_call, list) else [pro_tool_call]
            tools_used = ",".join(tc.get("tool", "?") for tc in tc_list)
            parts.append(f"[状态] Pro本轮调用: {tools_used}")
        else:
            risk = "高" if (signal_hits and signal_tools) else "无"
            parts.append(f"[状态] Pro本轮未调用工具（编造风险: {risk}）")

        # 本轮之前已执行的工具及结果
        if executed_tools:
            prev = [(t.get("tool","?"), t.get("parameters",{}), t.get("result","")) for t in executed_tools]
            prev_str = "; ".join(f"{t}({p.get('action','?')})" for t, p, _ in prev[-3:])
            parts.append(f"[状态] 本轮已执行: {prev_str}")
            if prev:
                last_result = prev[-1][2]
                if last_result:
                    parts.append(f"[状态] 上一步结果: {last_result[:150]}")

        # 编造信号（AI 假称已执行）— 最高优先级，带工具映射
        if signal_hits and signal_tools:
            parts.append("[候选线索] 回复中出现以下动作词，含义取决于完整语句")
            for w in signal_hits[:6]:
                tool_hint = cls._SIGNAL_TOOL_MAP.get(w, "")
                parts.append(f"  · \"{w}\" → {tool_hint}" if tool_hint else f"  · \"{w}\"")
        elif signal_hits:
            parts.append(f"[编造信号] {','.join(signal_hits[:5])} (无对应工具映射)")

        if candidate_reasons:
            parts.append(
                "[行动候选] 确定性预筛发现可能存在真实行动，但尚未选择任何工具: "
                + ",".join(candidate_reasons)
            )

        # 用户关键词
        user_kw = [kw for kw in _REMOTE_FALLBACK_KEYWORDS if kw in (user_message or "").lower()]
        if user_kw:
            parts.append(f"[用户意图] 关键词: {','.join(sorted(set(user_kw))[:8])}")
        else:
            parts.append(
                "[关键词预筛] 未命中预设关键词；这只表示确定性规则未发现候选，"
                "不能单独证明用户没有提出相关请求。"
            )

        # Thinking 动作词
        if think_hits:
            parts.append(f"[思考动作] {','.join(think_hits[:5])}")

        # 对话内容
        _fuc = _cap("flash_user_cap", 300)
        _fac = _cap("flash_ai_cap", 400)
        _frc = _cap("flash_reasoning_cap", 200)
        parts.append(f"[对话]\n用户: {user_message[:_fuc]}\nAI回复: {pro_nl[:_fac]}")
        if reasoning:
            parts.append(f"AI思考: {reasoning[:_frc]}")

        return "\n".join(parts)

    async def _compile_tool_actions_with_flash(self, directives, platform="pc"):
        from .action_compiler import compile_action_batch
        return await compile_action_batch(
            directives, self.tools, extract=lambda batch: self._compile_action_parameters_with_flash(batch, platform),
        )

    async def _compile_action_parameters_with_flash(self, actions, platform="pc"):
        from .action_compiler import extract_action_parameters
        return await extract_action_parameters(actions, self.tools)

    async def _extract_intent_with_flash(self, nl: str, platform: str = "pc") -> Dict[str, Any]:
        """用 Flash（温度=0）从 Pro 的自然语言中提取工具意图和参数。"""
        import os
        api_key = os.getenv("DEEPSEEK_FLASH_API_KEY") or os.getenv("DEEPSEEK_API_KEY", "")
        raw_url = os.getenv("DEEPSEEK_FLASH_API_URL") or os.getenv("DEEPSEEK_API_URL") or "https://api.deepseek.com/v1"
        # OpenAI client appends /chat/completions, so base_url must be the API root
        api_url = re.sub(r'/(chat/completions|v1/chat/completions)$', '', raw_url.rstrip("/"))
        if not api_url.endswith("/v1"):
            api_url += "/v1"
        model = os.getenv("DEEPSEEK_FLASH_MODEL", "deepseek-v4-flash")
        print(f"[FLASH_EXTRACT] api_url={api_url} model={model} key_len={len(api_key)}")

        tools_desc = self._build_flash_extraction_tools_desc(platform)
        from datetime import datetime
        now_str = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

        ledger_types = get_ledger_type_options()
        from .execution_context import get_request_identity
        from .intent_evidence import intent_evidence
        recent_facts = await asyncio.to_thread(intent_evidence, get_request_identity()[0])
        prompt = f"""你是 MIRROW 的工具意图补漏提取器。阅读下方上下文与 AI 的自然语言回复，判断是否存在“语义上已承诺或假定执行、但尚未实际提交 TOOL_CALL”的持久化写入意图。

判断原则：
1. 语义期待判断：若 AI 的回复明确承诺了记账、定提醒/日程、安排定时查岗/自任务或记录纪念日，或描述了已写入但未调工具的结果，此时按顺序补齐 tool_calls；无工具意图则返回 tool_calls: null。
2. 防重复边界（先核对 [状态] 本轮已执行 与 上一步结果）：
   - 操作类工具同一 action 已成功完成则不重复，两步依赖操作允许按序推进（如先 list 取得 entry_id 再 delete/edit，先删旧再建新）。
3. 逐项以本轮最终正文中的决定为准。AI 表示放弃、谢绝或以后再做时，该项留空；邀请、讨论、历史回执和思考中的备选都可以只是背景。

各工具语义与动作合同（仅限以下可补漏的持久化写入工具，按语义匹配）：
- 延时查岗 → schedule_checkup（delay_minutes + reason）；周期或指定时间自任务用 schedule_self_task（inconsistency 仅用于系统连续确认的矛盾复核）。
- 提醒/日程管理 → 创建用 create_scheduled_task（task_type="reminder", title, reason, trigger_type="datetime"/"cron"）；彻底取消/删除用 manage_scheduled_task（action="delete", task_title）；只想这次不提醒、任务保留照常轮转时用 action="skip_once"（周期任务）——不要为了跳过一晚而删除长期提醒。
- 补建提醒、延时查岗或自我任务前，核对当前排期的北京时间、目标和已有回执。按分钟核对时间，结合上下文判断是否同一件事。换句话重申已有安排时，该项留空，其他动作照常补齐。
- 同一分钟确有另一件独立的自我任务时，为新事项单独建排期，并在该工具项的 parameters 外用 separate_from 列出已核对的同一时段自主任务编号。有效排期以任务库为准。
- 记账本（manage_ledger）→ 查列表 action=list；新增 action=add（debt_type 优先从 {ledger_types} 选择，无法归类再拟 2-4 字）；统计汇总 action=query；查某笔前因后果或核对质疑 action=detail（keyword 或 entry_id）；销账/改账先 list 取精确 entry_id 再 delete/edit，删刚新增的一笔可直接 action=delete + delete_last=true。
- 纪念日（manage_calendar）→ 新增 action=add_memorial（title/date_string/description/emotion）；查看 action=list。
只补上述持久化记录、排期、账本与日历写入工具；其余感官、设备、搜索、社交、音乐、语音等工具一律不补，直接返回 tool_calls: null。

{tools_desc}

只输出合法 JSON（无 Markdown 围栏）：
- 无工具：{{"natural_language":"","tool_calls":null}}
- 有工具：{{"natural_language":"","tool_calls":[{{"tool":"工具名","parameters":{{...}}}}]}}
时间换算（trigger_config 为对象）：今晚→trigger_type=datetime, trigger_config={{"datetime":"今天日期T22:00:00"}}；明早→trigger_config={{"datetime":"明天日期T08:00:00"}}；明晚→trigger_config={{"datetime":"明天日期T22:00:00"}}

当前时间: {now_str}
{recent_facts}
[本轮已有上下文与待提取表达]
{nl}"""

        try:
            from neuron_registry import neuron_trace
            from llm_client import call_llm_api_flash
            with neuron_trace("flash_intent_extractor", model="Flash") as trace:
                trace.set_input(prompt)
                response = await call_llm_api_flash(
                    [{"role": "user", "content": prompt}], temperature=0.0,
                    max_tokens=2048, enable_thinking=False, json_mode=True,
                    request_timeout=25.0, max_attempts=1, usage_tag="intent_extract")
                content = response.get("content", "")
                reasoning = response.get("reasoning")
                trace.set_output(content[:300] if content else "")
                if reasoning:
                    trace.set_thinking(reasoning[:300])
            if not content:
                finish = response.get("finish_reason", "?")
                usage_info = ""
                reason_tail = f" reasoning={reasoning[-100:]}".replace("\n"," ") if reasoning else ""
                print(f"[FLASH_EXTRACT] empty response | finish={finish}{usage_info}{reason_tail} | NL: {nl[:80]}")
                return {"natural_language": nl, "tool_calls": None}
            start, end = content.find("{"), content.rfind("}")
            if start != -1 and end > start:
                result = json.loads(content[start:end + 1])
                tcs = result.get("tool_calls") or result.get("tool_call")
                if isinstance(tcs, dict):
                    tcs = [tcs]
                from tool_action_protocol import resolve_tool_name
                from .intent_evidence import RecoveredToolCall
                registry = getattr(self, "tools", {})
                recovered = []
                for raw in tcs if isinstance(tcs, list) else ():
                    if not isinstance(raw, dict):
                        continue
                    call = ToolCallStandardizer.normalize_keys(raw)
                    name = resolve_tool_name(call.get("tool"), registry)
                    if can_recover(name, registry, call.get("parameters")):
                        call["tool"] = name
                        recovered.append(RecoveredToolCall(call))
                result.pop("tool_call", None)
                tcs = recovered
                result["tool_calls"] = recovered or None
                tools_str = ",".join(tc.get("tool","?") for tc in tcs) if tcs else "None"
                print(f"[FLASH_EXTRACT] tools=[{tools_str}] | raw={content[:150]}")
                return result
            print(f"[FLASH_EXTRACT] JSON parse failed | raw: {content[:200]}")
            return {"natural_language": nl, "tool_calls": None}
        except Exception as e:
            print(f"[FLASH_EXTRACT] {type(e).__name__}: {e} | NL: {nl[:80]}")
            return {"natural_language": nl, "tool_calls": None}

    def _has_tool_keywords(self, text: str) -> bool:
        """关键词预筛：无匹配词时跳过 Flash 调用。

        Args:
            text: 要检测的文本
        """
        if not text:
            return False
        text_lower = text.lower()
        for kw in _REMOTE_FALLBACK_KEYWORDS:
            if kw in text_lower:
                return True
        return False

    @staticmethod
    def _explicit_tool_categories(text: str) -> set[str]:
        """Return distinct explicit tool families present in the raw user turn."""
        lowered = str(text or "").lower()
        categories = set()
        for tool_name, keywords in TOOL_KEYWORD_MAP.items():
            if tool_name.startswith("_"):
                continue
            if any(str(keyword).lower() in lowered for keyword in keywords):
                categories.add(tool_name)
        return categories

    @staticmethod
    def _tool_plan_family(tool_name: str) -> str:
        """Collapse aliases that represent one physical action family during completion."""
        return str(tool_name or "")

    # 用户消息 → 工具直接映射（高置信模式，不走 Flash）
    _DIRECT_INTENT_PATTERNS = [
        # (关键词列表, 工具名, 参数构造器)
        # 日历 — add_memorial 不放 Pre-tool（title/date 需从对话上下文提取，只有 Pro 有完整上下文）
        (["看看纪念日", "有哪些纪念日", "日历上有什么", "查日历", "翻日历"],
         "manage_calendar", lambda msg: {"action": "list"}),
        # 记账 add 不走 Pre-tool（需要内容，交由 Flash 从上下文提取）
        (["查一下账本", "看看账本", "翻翻账本", "账本上记了", "账本记了",
          "有哪些账", "看看有什么账", "查查账本", "翻一下账本"],
         "manage_ledger", lambda msg: {"action": "list"}),
        # 删/划账本 → list + keyword 搜索
        (["划账", "划掉", "销账", "删账", "把账", "清账",
          "消账", "把账消了", "把账销了", "消了账", "销了账",
          "删了账", "清了账", "清一下账", "消一下账"],
         "manage_ledger", lambda msg: {"action": "list", "keyword": _extract_ledger_keyword(msg)}),
        # delete_last — 删最新一笔账
        (["删刚刚新加", "删刚加", "删新加", "删最新", "删最后一笔", "删刚才那笔",
          "删刚记", "删刚刚记", "删最后一条", "删最新那条",
          "划刚刚新加", "划刚加", "消刚刚新加",
          "把刚刚那笔记的删了", "把新加的删了"],
         "manage_ledger", lambda msg: {"action": "delete", "delete_last": True}),
        # query — 查总账/统计
        (["查总账", "统计一下账", "多少次了", "哪种最多", "哪类最多"],
         "manage_ledger", lambda msg: {"action": "query"}),
        # detail — 查详细条目/质疑记录真实性（高置信词，防日常误触）
        (["查详细", "看看这条", "这条怎么回事", "为什么记这笔",
          "这笔怎么回事", "详细账目", "前因后果", "当时怎么回事",
          "查一下这条账", "这笔记的是什么",
          "乱记账", "假账", "错账", "瞎记账"],
         "manage_ledger", lambda msg: {"action": "detail", "keyword": _extract_ledger_keyword(msg)}),
        (["帮我搜一下", "帮我搜", "搜一下", "搜索一下", "帮我查一下", "上网查一下",
          "帮我查查", "帮我搜搜", "搜一搜", "查一查", "搜搜看", "查查看"],
         "web_search", lambda msg: {"query": _extract_search_query(msg)}),
        # 感官选择留给 Pro/Flash：看人、看手机屏幕与看电脑屏幕不能靠短语预执行。
        # 网易云音乐控制
        (["下一首", "切歌", "跳过", "换首歌", "不听这首"], "cloud_music",
         lambda msg: {"action": "next"}),
        (["暂停音乐", "暂停播放", "别放了", "停一下音乐"], "cloud_music",
         lambda msg: {"action": "pause"}),
        (["继续放当前歌曲", "继续播放当前歌曲"], "cloud_music",
         lambda msg: {"action": "resume"}),
        (["现在在放什么歌", "这是什么歌", "在听什么"], "cloud_music",
         lambda msg: {"action": "now_playing"}),
        (["安静陪听"], "cloud_music", lambda msg: {"action": "quiet", "quiet": True}),
        (["结束共同播放", "结束一起听"], "cloud_music", lambda msg: {"action": "end"}),
        # "推歌"交给 Pro 自己选歌 → share，不自动外放
        (["收藏这首歌", "喜欢这首歌", "点个红心"], "cloud_music",
         lambda msg: {"action": "like"}),
        (["我想用语音说", "让我用语音说", "说句话", "念出来",
          "念给我听", "说给你听"], "send_voice",
         lambda msg: {"text": _extract_voice_text(msg)}),
        # "发语音"/"用语音"/"语音说"/"语音回"/"发条语音"/"用声音回"/"语音消息"
        # → 无 text 可提取，删除 Pre-tool，交由 Flash 语义提取（防误触发不想要的语音）
        # 手环心率
        (["测心率", "看看心率", "测一下心率", "看一下心率", "心率多少",
          "我的心率", "检查心率", "查心率"], "band",
         lambda msg: {"action": "heart_rate"}),
        (["监测心率", "连续心率", "持续测心率"], "band",
         lambda msg: {"action": "heart_rate_continuous", "duration": 15}),
        # 云桥接
        (["今天走了多少", "看看步数", "看步数", "今日步数", "走了几步", "查步数"], "band",
         lambda msg: {"action": "steps"}),
        (["睡眠数据", "昨晚睡", "昨晚睡眠", "看看睡眠", "查睡眠", "睡得好吗", "睡眠怎么样"], "band",
         lambda msg: {"action": "sleep"}),
        (["测血氧", "看看血氧", "血氧多少", "查血氧"], "band",
         lambda msg: {"action": "spo2"}),
        (["全部健康", "健康数据", "健康汇总", "看看健康", "查健康"], "band",
         lambda msg: {"action": "all_health"}),
    ]

    @classmethod
    def _detect_direct_intents(cls, user_message: str) -> List[Dict[str, Any]]:
        """检测全部互不重叠的高置信工具意图，保留原文中的先后顺序。"""
        if not user_message:
            return []
        msg = user_message.strip()
        candidates = []
        for keywords, tool_name, params_fn in cls._DIRECT_INTENT_PATTERNS:
            for kw in keywords:
                start = msg.find(kw)
                if start >= 0:
                    candidates.append((start, start + len(kw), -len(kw), tool_name, params_fn))

        # Longer phrases win when aliases overlap (e.g. 持续测心率 vs 测心率).
        chosen = []
        occupied: List[tuple[int, int]] = []
        for start, end, neg_len, tool_name, params_fn in sorted(candidates, key=lambda item: (item[2], item[0])):
            if any(start < used_end and end > used_start for used_start, used_end in occupied):
                continue
            occupied.append((start, end))
            chosen.append((start, tool_name, params_fn))

        intents: List[Dict[str, Any]] = []
        signatures = set()
        for start, tool_name, params_fn in sorted(chosen, key=lambda item: item[0]):
            try:
                parameters = params_fn(msg)
            except Exception:
                parameters = {}
            intent = {"tool": tool_name, "parameters": parameters}
            signature = json.dumps(intent, ensure_ascii=False, sort_keys=True)
            if signature in signatures:
                continue
            signatures.add(signature)
            intents.append(intent)
        return intents

    @classmethod
    def _detect_direct_intent(cls, user_message: str) -> Optional[Dict[str, Any]]:
        """兼容旧调用方：返回第一个高置信工具意图。"""
        intents = cls._detect_direct_intents(user_message)
        return intents[0] if intents else None

    async def _process_with_agent_tools(
        self,
        user_message: str,
        conversation_history: List[Dict] = None,
        system_prompt: str = None,
        platform: str = "pc",
        session_id: str = "",
        images: Optional[List[str]] = None,
        message_id: str = "",
        audio_input: Optional[Dict] = None,
        retained_images: Optional[List[Dict]] = None,
    ) -> SchedulerResult:
        """
        处理用户消息，Pro 生成 NL → Flash 提取意图 → 执行工具。

        - Pro 生成自然语言回复（可能附带 TOOL_CALL 快速路径）
        - Pro 未输出 TOOL_CALL 时，Flash 从 NL 提取意图+参数
        - NL 立即推送到前端，工具执行不阻塞回复
        - platform: "pc" | "mobile" — 手机端排除 PC 专属工具
        - session_id: 用于预生成 im_ 消息 ID，使实时推送和 session 持久化共享同一 ID
        - images: 用户直接发图列表。非空时本轮/后续轮切 flash-vision 看图生成（图片进上下文多模态）
        """
        _log_context_scheduler(f"开始处理消息 | 平台: {platform} | 用户消息: {user_message[:100]}... | 对话历史: {len(conversation_history or [])} 条")

        self._state = SchedulerState.THINKING
        tool_calls = []
        messages = list(conversation_history or [])
        tool_call_attempts: Dict[str, int] = {}
        tool_call_results: Dict[str, Dict[str, Any]] = {}
        thinking_chain: List[Dict[str, str]] = []
        intermediate_messages: List[Dict[str, str]] = []  # 每轮 NL+thinking 对
        last_round_reasoning: Optional[str] = None  # 当前轮次的推理内容
        image_description: Optional[str] = None

        # ── 视觉感知（2026-08-22）：本轮涉及图片 → 切 flash-vision 看图（可调工具）──
        # 触发源：①用户直接发图（images 参数）②工具执行后产出图片（extra_data.image_base64）
        # 图片进上下文多模态 content，flash-vision 一轮"识图+生成"，替代 GLM 文本摘要+Pro 两步。
        # ── 视觉感知：图片必须进 user 消息（DeepSeek flash-vision 不支持 system 消息里的图）──
        # 所有图片（用户发图 + 工具产图）累积到 _vision_image_parts，每轮以多模态 user_input 传给模型
        _vision_active = bool(images or retained_images)
        _vision_image_parts: List[Dict] = []
        _vision_sources: List[Dict[str, str]] = []

        def _tool_media_kind(tname: str, skey: str) -> str:
            if tname in {"eyes", "capture_camera"} or skey in {"pc_camera", "mobile_front", "mobile_back"} or skey.startswith(("camera", "home_cam")):
                return "camera"
            if tname in {"take_screenshot", "check_phone"} or skey in {"pc_screen", "phone_screen"}:
                return "screenshot"
            return "tool_image"

        batch_size = len(images or []) + len(retained_images or [])
        for previous in retained_images or []:
            key, label = previous["source_key"], previous["label"]
            _vision_sources.append({"key": key, "label": label, "media_kind": str(previous.get("media_kind") or "user_upload")})
            _vision_image_parts.extend(_vision_parts(previous["image_url"], key, label, batch_size=batch_size))
        if images:
            for _idx, _img in enumerate(images, 1):
                _img_url = _img if (isinstance(_img, str) and _img.startswith("data:")) else f"data:image/jpeg;base64,{_img}"
                _key = f"user_image_{_idx}"
                _label = f"人类伙伴发送的图片{_idx}"
                _vision_sources.append({"key": _key, "label": _label, "media_kind": "user_upload"})
                _vision_image_parts.extend(_vision_parts(_img_url, _key, _label, batch_size=batch_size))

        # 工具产出图片的来源标签（注入上下文让 flash-vision 区分画面来源）
        _TOOL_IMAGE_LABELS = {
            "capture_camera": "电脑摄像头",
            "take_screenshot": "PC截屏",
            "mobile_camera": "手机摄像头",
            "mobile_screenshot": "手机截屏",
        }

        async def _record_nonexecution(
            tool_name: str,
            parameters: Optional[Dict[str, Any]],
            reason: str,
            *,
            status: str = "failure",
            delivery: str = "model",
        ) -> Dict[str, Any]:
            """Persist and surface a receipt for every planned item that did not execute."""
            safe_name = str(tool_name or "invalid_tool_call").strip() or "invalid_tool_call"
            record = {
                "tool": safe_name,
                "parameters": parameters if isinstance(parameters, dict) else {},
                "description": f"{safe_name} 未执行",
                "result": reason,
                "success": False,
                "status": status,
                "delivery": delivery,
                "error": reason,
            }
            _append_tool_receipt(tool_calls, record)
            await self._notify_status("tool_complete", record)
            _log_context_scheduler(
                f"工具计划回执 | tool: {safe_name} | status: {status} | reason: {reason[:160]}"
            )
            return record


        # 🆕 天气不再走 Pre-tool 直接路径——Sentinel WeatherSource 已将天气注入上下文
        # Pre-tool: 用户显式请求 → 先执行工具，再让 Pro 基于真实结果回复
        pre_tool_executed = False  # 2026-08-23：Pre-tool 已执行 → 首轮 instruction 改为"直接基于结果回复"，修"只有预告没分析"
        pre_feedback_records = []
        direct_intents = self._detect_direct_intents(user_message)
        _turn_user_committed = False
        _has_model_pretool = any(
            self.tools.get(intent.get("tool")) is not None
            and self.tools[intent["tool"]].get_result_delivery(**(intent.get("parameters") or {})) != "ui_only"
            for intent in direct_intents
        )
        if _has_model_pretool and not _vision_active:
            # Pre-tool results must follow the current user turn at the provider
            # boundary. Otherwise the first Pro request sees result -> user and
            # naturally focuses on the request while underweighting the result.
            from voice_manager.native_input import attach_audio
            messages.append({
                "role": "user",
                "content": build_request_user_content(attach_audio(user_message, audio_input)),
            })
            _turn_user_committed = True
        for direct_intent in direct_intents:
            direct_intent = dict(direct_intent)
            t_name = direct_intent["tool"]
            t_params = direct_intent["parameters"]
            # UI-only 需要首轮 Pro 同时生成完整 NL；不能在 Pro 之前被 Pre-tool 截走。
            _direct_tool = self.tools.get(t_name)
            if (
                _direct_tool is not None
                and hasattr(_direct_tool, "get_result_delivery")
                and _direct_tool.get_result_delivery(**t_params) == "ui_only"
            ):
                continue
            if t_name in self.tools:
                _log_context_scheduler(f"Pre-tool 直接执行 | tool: {t_name}")
                direct_params = direct_intent.get("parameters")
                if isinstance(direct_params, dict):
                    self._normalize_tool_params(t_name, direct_params)
                std = self.tool_standardizer.standardize(direct_intent)
                if std.is_valid:
                    tool_inst = self.tools.get(t_name)
                    desc = tool_inst.get_user_facing_description(**std.parameters) if tool_inst else f"正在使用{t_name}"
                    # 推送 tool_executing 给前端（与其他工具路径保持一致）
                    await self._notify_status("tool_executing", {
                        "tool": std.tool_name, "parameters": std.parameters, "description": desc
                    })
                    command = Command(
                        tool=std.tool_name,
                        parameters=self._execution_tool_params(std.tool_name, std.parameters),
                    )
                    tool_signature = _tool_call_signature(std.tool_name, std.parameters)
                    exec_result = await self._execute_command(command)
                    result_content = (exec_result.get("content") or exec_result.get("error") or "")
                    if t_name == "eyes":
                        _err = exec_result.get("error")
                        _log_context_scheduler(
                            f"Pre-tool eyes 完成 | 成功: {exec_result.get('success')} | "
                            f"内容长度: {len(result_content) if result_content else 0} | "
                            f"错误: {(_err or '')[:100]}"
                        )
                    tool_call_record = {
                        "tool": std.tool_name, "parameters": std.parameters,
                        "description": desc,
                        "result": result_content,
                        "success": exec_result.get("success", False),
                        "status": execution_status(exec_result),
                        "delivery": exec_result.get("delivery", "model"),
                        **({"extra_data": exec_result.get("extra_data")} if exec_result.get("extra_data") else {}),
                    }
                    if exec_result.get("error"):
                        tool_call_record["error"] = exec_result["error"]
                    _append_tool_receipt(tool_calls, tool_call_record)
                    pre_feedback_records.append(tool_call_record)
                    # Pre-tool Eyes captures before the first model round.  Bind
                    # every physical source to its image so that one Flash
                    # Vision response can both speak and populate the receipt.
                    _pre_images = (exec_result.get("extra_data") or {}).get("images") or []
                    if exec_result.get("success") and isinstance(_pre_images, list):
                        for _im in _pre_images:
                            if not isinstance(_im, dict) or not _im.get("image_url"):
                                continue
                            _key = reserve_vision_source_key(_im, [s["key"] for s in _vision_sources], f"{std.tool_name}_{len(_vision_sources) + 1}")
                            _label = str(_im.get("label") or _key)
                            _bound = source_binding(_key, _label, _im)
                            _bound["media_kind"] = str(_im.get("media_kind") or _tool_media_kind(std.tool_name, _key))
                            _vision_sources.append(_bound)
                            _vision_image_parts.extend(_vision_parts(
                                _im["image_url"], _key, _label,
                                batch_size=len(_pre_images),
                            ))
                        if _pre_images:
                            _vision_active = True
                    _pre_extra = exec_result.get("extra_data") or {}
                    _pre_single = _pre_extra.get("image_base64")
                    if (
                        exec_result.get("success")
                        and _pre_single
                        and not _pre_images
                        and not _pre_extra.get("vision_analyzed", False)
                    ):
                        _url = _pre_single if str(_pre_single).startswith("data:") else f"data:image/jpeg;base64,{_pre_single}"
                        _key = f"{std.tool_name}_{len(_vision_sources) + 1}"
                        _label = _TOOL_IMAGE_LABELS.get(std.tool_name, std.tool_name)
                        _vision_sources.append({"key": _key, "label": _label, "media_kind": _tool_media_kind(std.tool_name, _key)})
                        _vision_image_parts.extend(_vision_parts(_url, _key, _label))
                        _vision_active = True
                    # Eyes 还只有采集结果；等统一视觉信封完成后再落一次终态工具条。
                    if not _pre_images:
                        await self._notify_status("tool_complete", tool_call_record)
                    # 写入去重字典，防止后续 Pro TOOL_CALL 重复执行同一工具
                    tool_call_attempts[tool_signature] = tool_call_attempts.get(tool_signature, 0) + 1
                    tool_call_results[tool_signature] = exec_result
                    pre_tool_executed = True
                    print(f"[SCHEDULER] Pre-tool 执行完成 | result_len={len(result_content)}")
                else:
                    reason = f"工具请求无效，未执行：{std.error_message}"
                    rejected = await _record_nonexecution(
                        std.tool_name or t_name, std.parameters or t_params, reason, status="rejected"
                    )
                    pre_feedback_records.append(rejected)
                    pre_tool_executed = True
            else:
                reason = f"工具未注册，未执行：{t_name}"
                rejected = await _record_nonexecution(t_name, t_params, reason, status="rejected")
                pre_feedback_records.append(rejected)
                pre_tool_executed = True

        messages.extend(tool_feedback_messages(pre_feedback_records))
        round_count = 0
        _std_fail_tool = None
        _std_fail_count = 0
        self._pushed_preview_nl = ''  # 重置跨消息去重标记，防止上一条消息的预告 NL 污染当前消息
        self._pushed_preview_msg_id = ''  # 与 _pushed_preview_nl 同步重置
        _im_content_seen = set()  # 追踪已添加到 intermediate_messages 的 NL 内容，防止多轮重复累积
        _mk_im_id = lambda ts: f"msg_{session_id}_{ts}" if session_id else ""  # 预生成 msg_ ID，供前端去重
        _pending_im_ts = ""  # 单工具预览推送时预生成的时间戳，供后续 intermediate_messages 复用
        # Wrapper 首轮会把带时间的当前 user 放在请求尾部。首轮返回后把同一条
        # 固定进本轮消息链；后续工具轮不得再把原始 user 追加到工具结果之后。
        # A repeated signature means execution is already complete. The next
        # model turn is a finalizer, not another tool-decision round.
        _result_finalization_only = False

        async def publish_rejected_round_text(content, reasoning):
            if not content or content in _im_content_seen:
                return
            timestamp = now_iso()
            reply_id = _mk_im_id(timestamp)
            _im_content_seen.add(content)
            intermediate_messages.append({
                "content": content, "thinking": reasoning, "id": reply_id, "timestamp": timestamp,
            })
            reply = {"content": content, "message_id": reply_id, "timestamp": timestamp}
            if reasoning:
                reply["reasoning"] = reasoning
            await self._notify_status("llm_reply", reply)
            self._pushed_preview_nl = content
            self._pushed_preview_msg_id = reply_id

        while round_count < self.MAX_ROUNDS:
            round_count += 1
            _nl_pushed_this_round = False
            _declared_result_refs: set[str] = set()
            flash_tool_call = None  # 每轮重置：Pro 无 TOOL_CALL 时 Flash 补调用的结果，standardize 失败分支区分来源用
            provider_tool_call = False  # Pro 直接输出的调用若格式无效，不得靠第二轮改写首轮正文
            self._state = SchedulerState.THINKING
            await self._notify_status("thinking", {"round": round_count})

            # ========== 决策层：使用 agent_tools 调用 LLM ==========
            try:
                # 主聊天始终使用当前体验档；内部 Flash 仅承担意图/参数等轻量职责。
                is_first_round = (round_count == 1)
                _vision_request = bool(_vision_active and _vision_image_parts)
                # 多模态主模型直接看图；纯文本 DS Pro 则整轮交给独立的
                # Flash Vision adapter。每个 adapter 自带 endpoint/key/model，
                # 禁止跨站按次覆盖凭据。
                adapter, model_tag = self._select_chat_adapter(_vision_request)
                _log_context_scheduler(f"第{round_count}轮 | 使用 {model_tag} 模型 | 开始调用...")
                print(f"[SCHEDULER] 第{round_count}轮 {model_tag} 调用开始: {user_message[:50]}...")
                if not adapter:
                    await self._push_llm_reply("LLM适配器未初始化")
                    return SchedulerResult(
                        final_response="LLM适配器未初始化",
                        tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE,
                        need_user_input=False,
                        thinking_chain=thinking_chain,
                        intermediate_messages=intermediate_messages,
                        image_description=image_description,
                    )

                # 固定工具目录、统一动作协议和长期边界由 Wrapper 的稳定
                # system 前缀统一持有。这里仅描述本轮阶段差异，避免每轮在
                # 历史之后重复一份完整操作手册并制造必然 miss 的长尾。
                dynamic_instruction_parts: List[str] = []
                if is_first_round:
                    dynamic_instruction_parts.append(
                        "\n\n【本轮工具阶段】固定前缀已经给出可用工具、动作协议与长期边界。"
                        "根据当前事实自然回复，想行动时按本轮格式写出动作。"
                        "工具动作可以与完整自然语言同时存在，真实执行状态以本轮回注记录为准。"
                    )
                    for scoped_tool in self.tools.values():
                        if getattr(scoped_tool, 'turn_scoped', False) and scoped_tool.visible_to_pro:
                            dynamic_instruction_parts.append("\n" + scoped_tool.pro_guide)
                    # Pre-tool 已自动执行 → 首轮直接基于真实结果完整回复，不再"预告一句 → TOOL_CALL"（2026-08-23 修复：原只有预告没分析）
                    if pre_tool_executed:
                        _pre_done = sorted({
                            str(tc.get("tool") or "") for tc in tool_calls
                            if isinstance(tc, dict) and tc.get("delivery", "model") != "ui_only"
                        })
                        dynamic_instruction_parts.append(
                            "\n\n【工具已自动尝试】上方工具执行回执已包含这些工具各自的执行状态与返回材料："
                            + ", ".join(name for name in _pre_done if name) + "。"
                            "请区分 success、partial 与 failure；失败不等于目标已经完成。"
                            "根据已取得的材料给人类伙伴一句完整、自然的回复，不要只说预告；"
                            "成功且材料足够的工具不要重复调用，失败或不足时仅在确有需要时补救；"
                            "若原始请求还明确要求了尚未执行的其他动作，必须继续输出对应的闭合工具动作行。"
                            "如果本轮直接收尾，在自然语言最后另起一行输出"
                            ' RESULTS_USED: ["实际使用过的工具名"]，必须列全上述工具；该行只用于系统校验，不会展示给人类伙伴。'
                        )
                    # Current capability facts are distinct from the runtime output contract.
                else:
                    if _vision_request:
                        dynamic_instruction_parts.append(
                            "本次工具返回的原图随下一条后端视觉材料提供，表达与工具动作按共用视觉输出合同返回。"
                        )
                    elif _result_finalization_only:
                        dynamic_instruction_parts.append(
                            "\n\n【最终答复阶段】所有需要的工具均已执行，上方工具执行回执包含真实结果。"
                            "本轮只能输出直接给人类伙伴的自然语言，禁止输出任何工具动作行，"
                            "禁止再说『我先查』『我再看看』等预告。"
                            "可见回复必须包含至少一个由现有结果支持的具体判断；"
                            "证据不足或失败时明确说不确定或失败。不逐字段播报，也不能省略结果。"
                            "在自然语言最后另起一行输出 RESULTS_USED: [\"实际使用过的工具名\"]，"
                            "必须列全所有回注给你的工具结果；该行只用于系统校验，不会展示给人类伙伴。"
                        )
                    else:
                        dynamic_instruction_parts.append(
                            "\n\n【后续轮次】工具已执行完毕，上方工具返回材料是执行结果。"
                            "\n先判断：还需要后续工具动作吗（包括同一工具的新目标或新参数）？"
                            "\n- 需要 → 按本轮格式提交 @工具名 自然语言动作@"
                            "\n- 不需要 → 直接用自然语言回复人类伙伴"
                            "\n\n回复注意：自然接着聊，不必逐项播报，但不能完全省略工具结果。"
                            "可见回复必须包含至少一个由最新结果支持的具体判断；证据不足或执行失败时明确说不确定或失败。"
                            "若本轮不再调用工具，在自然语言最后另起一行输出"
                            " RESULTS_USED: [\"实际使用过的工具名\"]，列全所有回注给你的结果；该行不会展示给人类伙伴。"
                            "你上一轮的回复人类伙伴已经看到了。"
                            "别重复预告，别提「系统反馈」。"
                            "没带工具动作行的预告不会执行任何工具，只会让人类伙伴干等一句空话。"
                        )
                    # 告知 Pro 哪些工具已执行，防止 NL 中重现信号词 → Flash 重复提取 → 浪费轮次
                    if tool_calls:
                        _turn_start = max((index for index, item in enumerate(messages)
                                           if item.get("role") == "user"), default=-1)
                        _visible_turn_text = [str(item.get("content") or "").strip()
                                              for item in messages[_turn_start + 1:]
                                              if item.get("role") == "assistant" and str(item.get("content") or "").strip()]
                        if _visible_turn_text:
                            dynamic_instruction_parts.append(
                                "【本轮续接锚点】你已经对人类伙伴显示了 "
                                f"{len(_visible_turn_text)} 段回复；这些 assistant 消息是已经说过的正文，不是草稿。"
                                "本次只补充尚未说出的内容。最近一段的末尾是：\n"
                                + _visible_turn_text[-1][-1200:]
                            )
                        _done = sorted(set(
                            tc.get("tool", "") for tc in tool_calls
                            if tc.get("status") in {"success", "completed", "ready"}
                        ))
                        if _done:
                            dynamic_instruction_parts.append(
                                f"以下工具已有成功执行记录，具体动作与结果见回执：{', '.join(_done)}。"
                                "成功记录不等于整个工具不可再用；后续动作仍遵守本轮执行限制。"
                            )
                        _not_done = sorted(set(
                            tc.get("tool", "") for tc in tool_calls
                            if tc.get("status") in {"failure", "failed", "error", "partial", "partial_success"}
                        ))
                        if _not_done:
                            dynamic_instruction_parts.append(
                                "以下工具本轮未完整成功：" + ", ".join(_not_done)
                                + "。不要表述为已经完成；是否补救取决于错误与当前需要。"
                            )
                        _required_refs = sorted(self._required_model_result_tools(tool_calls))
                        if _required_refs and not _vision_request:
                            dynamic_instruction_parts.append(
                                "【结果消费校验】若本轮输出最终自然语言，末行 RESULTS_USED 必须恰好覆盖："
                                + json.dumps(_required_refs, ensure_ascii=False)
                            )
                # Keep the K-self contract in the per-round dynamic tail. It
                # must not enter the stable system/cache prefix and must be
                # visible again after a tool round reaches its final reply.
                dynamic_instruction_parts.append(_OPEN_LOOP_SIDECAR_INSTRUCTION)
                dynamic_instruction_parts.append(_AFFECT_SELF_SIDECAR_INSTRUCTION)
                enhanced_system_prompt = (system_prompt or "")
                # 动态合同保留在当前轮尾部；最终 Pro 请求副本由独立适配器处理来源与缓存边界
                _llm_history = list(messages)
                _llm_history.append({
                    "role": "assistant", "name": "mirrow_inner_snapshot",
                    "content": "[当前能力状态]\n记账已有类型：" + get_ledger_type_options(),
                })
                if dynamic_instruction_parts:
                    _llm_history.append({
                        "role": "system",
                        "content": "\n\n".join(dynamic_instruction_parts),
                        "_material_kind": "runtime_contract",
                    })
                _vision_contract = build_vision_contract(
                    _vision_sources, allow_tools=not _result_finalization_only,
                ) if _vision_request else ""
                # 视觉轮：图片进多模态 user_input（图片必须在 user 消息，system 消息不支持图）
                _user_input_for_llm = user_message
                if _vision_request:
                    if not _turn_user_committed:
                        _vision_turn_text = user_message or "请结合图片内容回复"
                    else:
                        _vision_turn_text = (
                            "本轮工具返回了以下图片。"
                            "请结合上方原始请求与工具结果继续回复。"
                        )
                    _user_input_for_llm = [
                        *_vision_image_parts,
                        {"type": "text", "text": _vision_turn_text},
                        {"type": "text", "text": "【后端视觉返回格式】\n" + _vision_contract},
                    ]
                # 非视觉后续轮的当前 user 已在 messages 中；仅新增的工具图片需要
                # 作为一条合成 user 消息追加（供应商不允许 image 放 system）。
                if not _turn_user_committed and audio_input:
                    from voice_manager.native_input import attach_audio
                    _user_input_for_llm = attach_audio(_user_input_for_llm, audio_input)
                _append_user_input = (
                    not _turn_user_committed
                    or _vision_request
                )
                _tm_policy = get_trusted_media_policy()
                _need_trusted_visual = bool(
                    _vision_request and _tm_policy.visual_enabled and any(
                        (s.get("media_kind") == "camera" and _tm_policy.protect_camera)
                        or (s.get("media_kind") == "screenshot" and _tm_policy.protect_screenshots)
                        for s in _vision_sources
                    )
                )
                _need_trusted_audio = bool(
                    _tm_policy.audio_enabled and (
                        (not _turn_user_committed and audio_input and audio_input.get("parts"))
                        or any(
                            isinstance(m, dict) and m.get("role") == "user" and any(
                                isinstance(p, dict) and p.get("type") in {"input_audio", "audio", "audio_url", "input_audio_url"}
                                for p in (m.get("content") if isinstance(m.get("content"), list) else [])
                            )
                            for m in messages
                        )
                    )
                )
                _trusted_media_need = (
                    "both" if (_need_trusted_visual and _need_trusted_audio)
                    else "visual" if _need_trusted_visual
                    else "audio" if _need_trusted_audio
                    else None
                )
                begin_provider_attempt()
                result = await execute_main(self, adapter, vision=_vision_request,
                    trusted_media_kind=_trusted_media_need,
                    user_input=_user_input_for_llm,
                    conversation_history=_llm_history,
                    system_prompt=enhanced_system_prompt,
                    response_format=VISION_RESPONSE_FORMAT if _vision_request else None,
                    vision_expected_keys=[s["key"] for s in _vision_sources] if _vision_request else None,
                    append_user_input=_append_user_input,
                )
                # Establish the provider boundary before inspecting an error
                # for visual fallback.  All provider-derived channels are
                # stripped/captured before any downstream parser or keyword
                # path can consume them.
                result = _sanitize_provider_result(result)
                if result.get('audio_degraded'):
                    from voice_manager.native_input import transcript_fallback
                    _, messages = await transcript_fallback('', messages)
                if result.get("trusted_visual_blocked"):
                    if _vision_request:
                        from visual_dialogue import fail_visual_receipts
                        for _failed_visual in fail_visual_receipts(tool_calls):
                            await self._notify_status("tool_complete", _failed_visual)
                    blocked_msg = str(result.get("error") or "信任视觉渠道均不可用，已拦截实拍画面。")
                    await self._push_llm_reply(blocked_msg)
                    return SchedulerResult(final_response=blocked_msg, tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE, need_user_input=False,
                        thinking_chain=thinking_chain, intermediate_messages=intermediate_messages,
                        image_description=image_description, failure_reason="all_sources_unavailable")
                if result.get("routing_failed"):
                    await self._notify_status("routing_failure", {"reason": "all_sources_unavailable"})
                    return SchedulerResult(final_response="", tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE, need_user_input=False,
                        thinking_chain=thinking_chain, intermediate_messages=intermediate_messages,
                        image_description=image_description, failure_reason="all_sources_unavailable")
                if result.get("refusal"):
                    await self._notify_status("routing_refusal", {"reason": "model_refusal"})
                    return SchedulerResult(final_response="", tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE, need_user_input=False,
                        thinking_chain=thinking_chain, intermediate_messages=intermediate_messages,
                        image_description=image_description, failure_reason="model_refusal")
                # Flash 整批失败/结构无效时，才把同一批图片一次性交给 GLM。
                if result.get("error") and _vision_request and (not _need_trusted_visual or _tm_policy.visual_fallback == "fallback_current") and (
                    not manual_selection_active() or not main_supports_vision(self)
                ):
                    _log_context_scheduler(f"[VISION] 视觉模型 {model_tag} 失败: {result['error'][:100]} | 整批降级 GLM")
                    try:
                        from llm_client import call_llm_api_visual
                        _fallback_messages = build_visual_fallback_messages(
                            enhanced_system_prompt,
                            _llm_history,
                            _user_input_for_llm,
                            adapter=adapter, tools=self.tools,
                        )
                        begin_provider_attempt()
                        _fallback_raw = await call_llm_api_visual(
                            _fallback_messages,
                            "glm",
                            response_format=VISION_RESPONSE_FORMAT,
                        )
                        # The visual fallback is another provider boundary;
                        # parse only its cleaned content and retain metadata,
                        # never the raw sidecar-bearing body.
                        _fallback_raw = _sanitize_provider_result(_fallback_raw)
                        _fallback_envelope = parse_vision_envelope(
                            _fallback_raw.get("content", ""),
                            [s["key"] for s in _vision_sources],
                        )
                        if not _fallback_envelope:
                            raise ValueError("GLM 未返回有效的结构化视觉响应")
                        _fallback_calls = _fallback_envelope.get("tool_calls") or []
                        result = {
                            "content": _fallback_raw.get("content", ""),
                            "natural_language": _fallback_envelope["natural_language"],
                            "reasoning": _fallback_raw.get("reasoning", ""),
                            "tool_call": _fallback_calls[0] if _fallback_calls else None,
                            "tool_calls": _fallback_calls,
                            "vision_envelope": _fallback_envelope,
                            "error": None,
                        }
                    except Exception as _vision_exc:
                        _log_context_scheduler(f"[VISION] GLM 整批降级也失败: {_vision_exc}")
                # The fallback result above is newly constructed from the
                # cleaned envelope; run the idempotent boundary once more so
                # every provider path has the same contract.
                result = _sanitize_provider_result(result)
                _vision_envelope = result.get("vision_envelope") if isinstance(result, dict) else None
                if _vision_envelope:
                    from visual_dialogue import apply_visual_receipts
                    for _completed_visual in apply_visual_receipts(tool_calls, _vision_envelope):
                        await self._notify_status("tool_complete", _completed_visual)
                    if any(str(s.get("key") or "").startswith("user_image_") for s in _vision_sources):
                        image_description = storage_description(_vision_envelope)
                    # A successful envelope has consumed these images.  If its
                    # tool_calls cause another scheduler round, that round uses
                    # text/tool facts and must not pay to inspect them again.
                    _vision_active = False
                    _vision_image_parts = []
                    _vision_sources = []
                print(f"[SCHEDULER] 第{round_count}轮 {model_tag} 调用完成 | error={bool(result.get('error'))} | content_len={len(result.get('content', '') or '')}")

                if result.get("error"):
                    if _vision_request:
                        from visual_dialogue import fail_visual_receipts
                        _failed_visuals = fail_visual_receipts(tool_calls)
                        _failed_eyes = _failed_visuals[-1] if _failed_visuals else None
                        for _failed_visual in _failed_visuals:
                            await self._notify_status("tool_complete", _failed_visual)
                        _has_user_image = any(
                            str(source.get("key") or "").startswith("user_image_")
                            for source in _vision_sources
                        )
                        if _failed_eyes:
                            visible_failure = (
                                "图片已经取得，但这次没能可靠完成视觉分析。"
                                "可以展开对应工具记录查看已取得的图片。"
                            )
                        elif _has_user_image:
                            visible_failure = "图片已经收到了，但这次没能可靠完成视觉分析，我先不乱猜。"
                        else:
                            visible_failure = "画面已经取得，但这次没能可靠完成视觉分析，我先不乱猜。"
                        await self._push_llm_reply(visible_failure)
                        return SchedulerResult(
                            final_response=visible_failure,
                            tool_calls=tool_calls,
                            state=SchedulerState.COMPLETE,
                            need_user_input=False,
                            thinking_chain=thinking_chain,
                            intermediate_messages=intermediate_messages,
                            image_description=image_description,
                        )
                    await self._push_llm_reply(f"LLM调用失败：{result['error']}")
                    return SchedulerResult(
                        final_response=f"LLM调用失败：{result['error']}",
                        tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE,
                        need_user_input=False,
                        thinking_chain=thinking_chain,
                        intermediate_messages=intermediate_messages,
                        image_description=image_description,
                    )

                # 固定真实发给首轮模型的 user 内容，保证后续链路是
                # user → assistant 预览 → 工具结果 → 输出合同，而不是 user 被重放在末尾。
                if not _turn_user_committed:
                    _committed_user_content = result.get("request_user_content")
                    if _committed_user_content is None:
                        # 视觉 provider fallback 不经过 wrapper，保留同一份多模态输入即可。
                        _committed_user_content = _user_input_for_llm
                    messages.append({"role": "user", "content": _committed_user_content})
                    _turn_user_committed = True

                assistant_content = result["content"]
                if _vision_envelope:
                    messages.append(visual_receipt_message(_vision_envelope))
                natural_language = result.get("natural_language", "")
                if result.get("vision_envelope"):
                    # The raw provider content is a machine envelope and must
                    # never become a chat bubble or conversation message.
                    assistant_content = natural_language
                reasoning = result.get("reasoning", "")
                tool_call = result.get("tool_call")
                tool_calls_pro = [call for call in result.get("tool_calls") or []
                                  if self._call_in_turn_scope(call)]
                if isinstance(tool_call, list):
                    tool_call = [call for call in tool_call if self._call_in_turn_scope(call)] or None
                elif tool_call and not self._call_in_turn_scope(tool_call):
                    tool_call = tool_calls_pro[0] if tool_calls_pro else None
                provider_tool_call = tool_call is not None
                action_directives = result.get("action_directives", []) or []
                if _vision_envelope and _vision_envelope.get("action_blocks") and not _result_finalization_only:
                    from tool_action_protocol import read_action_blocks
                    try:
                        action_directives = read_action_blocks(_vision_envelope["action_blocks"], self.tools)
                    except ValueError as exc:
                        await _record_nonexecution("invalid_tool_call", {}, str(exc), status="rejected")
                        provider_tool_call = True
                if action_directives and not _result_finalization_only:
                    action_calls = await self._compile_tool_actions_with_flash(
                        action_directives, platform
                    )
                    if action_calls:
                        # Legacy TOOL_CALL remains input-compatible during the
                        # migration.  If a provider emits both protocols, keep
                        # both once and preserve the authored order per channel.
                        # A duplicate legacy image envelope can be malformed;
                        # the literal action is AI's authoritative picture brief.
                        signatures = {
                            json.dumps(item, ensure_ascii=False, sort_keys=True)
                            for item in tool_calls_pro if isinstance(item, dict)
                        }
                        for action_call in action_calls:
                            signature = json.dumps(action_call, ensure_ascii=False, sort_keys=True)
                            if signature not in signatures:
                                tool_calls_pro.append(action_call)
                                signatures.add(signature)
                        tool_call = tool_calls_pro if len(tool_calls_pro) > 1 else tool_calls_pro[0]
                        provider_tool_call = True
                # Result follow-ups carry a machine-checkable footer. Strip it
                # at the provider boundary so it can never leak into chat or
                # conversation history, while retaining the declarations for
                # deterministic finalization validation below.
                natural_language, _nl_refs = self._split_result_refs(natural_language)
                assistant_content, _raw_refs = self._split_result_refs(assistant_content)
                _declared_result_refs = _nl_refs | _raw_refs
                # Pro 输出多个 TOOL_CALL 时走多工具路径
                if len(tool_calls_pro) > 1:
                    tool_call = tool_calls_pro  # list → 触发下面的多工具路径
                # A single Pro TOOL_CALL used to suppress Flash entirely. For
                # an explicitly multi-action user turn this made UI-only calls
                # (tool/voice/control) terminate the round before the
                # omitted sibling action was ever planned. Only in that narrow
                # case, ask Flash for the complete batch and merge it with Pro's
                # authoritative call before executing anything.
                _explicit_categories = self._explicit_tool_categories(
                    user_message
                ) if is_first_round else set()
                _explicit_families = {
                    self._tool_plan_family(name) for name in _explicit_categories
                }
                _pro_family = (
                    self._tool_plan_family(str(tool_call.get("tool") or tool_call.get("name") or ""))
                    if isinstance(tool_call, dict) else ""
                )
                _missing_recoverable_explicit = any(
                    self._tool_plan_family(cat) != _pro_family
                    for cat in (_explicit_categories & RECOVERABLE_TOOLS)
                )
                if (not _result_finalization_only and isinstance(tool_call, dict)
                        and len(_explicit_families) >= 2 and _missing_recoverable_explicit):
                    try:
                        _completion_input = self._build_flash_context(
                            user_message=user_message,
                            pro_nl=natural_language or assistant_content or "",
                            reasoning=(reasoning or "")[-200:],
                            pro_tool_call=tool_call,
                        )
                        _completion = await self._extract_intent_with_flash(
                            _completion_input, platform
                        )
                        _completion_calls = _completion.get("tool_calls") or _completion.get("tool_call") or []
                        if isinstance(_completion_calls, dict):
                            _completion_calls = [_completion_calls]
                        _merged_calls = [tool_call]
                        _merged_names = {
                            self._tool_plan_family(str(tool_call.get("tool") or tool_call.get("name") or ""))
                        }
                        _merged_signatures = {
                            json.dumps(tool_call, ensure_ascii=False, sort_keys=True)
                        }
                        for _candidate in _completion_calls:
                            if not isinstance(_candidate, dict):
                                continue
                            _candidate_name = str(
                                _candidate.get("tool") or _candidate.get("name") or ""
                            )
                            # The broad completion pass may only fill tool
                            # families evidenced by the raw user turn.
                            if _candidate_name not in _explicit_categories:
                                continue
                            # Completion fills missing sibling actions; it must
                            # not reinterpret and duplicate Pro's existing call
                            # with slightly different parameters.
                            _candidate_family = self._tool_plan_family(_candidate_name)
                            if _candidate_family in _merged_names:
                                continue
                            _candidate_signature = json.dumps(
                                _candidate, ensure_ascii=False, sort_keys=True
                            )
                            if _candidate_signature in _merged_signatures:
                                continue
                            _merged_signatures.add(_candidate_signature)
                            _merged_names.add(_candidate_family)
                            _merged_calls.append(_candidate)
                        if len(_merged_calls) > 1:
                            tool_call = _merged_calls
                            tool_calls_pro = _merged_calls
                            _log_context_scheduler(
                                "显式多意图补全 | tools: "
                                + ",".join(str(item.get("tool") or item.get("name") or "?") for item in _merged_calls)
                            )
                    except Exception as _completion_exc:
                        _log_context_scheduler(
                            f"显式多意图补全失败，保留 Pro 原调用: {str(_completion_exc)[:160]}"
                        )
                if _result_finalization_only and tool_call:
                    _log_context_scheduler(
                        "结果最终答复阶段忽略模型重复 TOOL_CALL，仅保留自然语言通道"
                    )
                    tool_call = None
                    tool_calls_pro = []
                # 后续轮次若 NL 提取为空但无工具调用，直接取原始输出作为 NL
                if not natural_language and not tool_call and not is_first_round:
                    natural_language = assistant_content.strip()

                # 调试日志
                logger.info(f"[{model_tag}] Result: reasoning_len={len(reasoning) if reasoning else 0}, natural_language_len={len(natural_language) if natural_language else 0}")

                # 首轮推理链始终记录；后续轮次仅在无工具调用时记录（避免工具使用推理冗余）
                last_round_reasoning = reasoning if (reasoning and reasoning != assistant_content) else None
                if last_round_reasoning:
                    if is_first_round:
                        thinking_chain.append({
                            "content": reasoning,
                            "timestamp": now_iso()
                        })
                        logger.info(f"Added Pro reasoning to thinking_chain, total steps: {len(thinking_chain)}")
                    elif not tool_call:
                        thinking_chain.append({
                            "content": reasoning,
                            "timestamp": now_iso()
                        })
                        logger.info(f"Added reasoning to thinking_chain (non-first round, no tool_call), total steps: {len(thinking_chain)}")
                    else:
                        # 后续轮次有工具调用：仍跟踪 reasoning 但不入思考链（避免重复）
                        last_round_reasoning = reasoning

                logger.info(
                    "[%s] round=%s has_tool_call=%s natural_language_len=%s",
                    model_tag, round_count,
                    tool_call is not None,
                    len(natural_language) if natural_language else 0
                )

            except Exception as e:
                error_detail = str(e)
                logger.error(f"agent_tools execute error (round={round_count}): {error_detail}")
                await self._push_llm_reply(f"LLM调用失败：{error_detail}")
                return SchedulerResult(
                    final_response=f"LLM调用失败：{error_detail}",
                    tool_calls=tool_calls,
                    state=SchedulerState.COMPLETE,
                    need_user_input=False,
                    thinking_chain=thinking_chain,
                    intermediate_messages=intermediate_messages,
                    image_description=image_description,
                )

            # ========== 命令层：解析工具调用 ==========
            # 首轮门控（人类伙伴 2026-08-18 收窄方案）：reasoning 仅首轮、仅尾段参与工具识别，
            # 后续轮次 reasoning 完全不识别——CoT 全文（尤其探索性思考"要不要用 X 查一下"）
            # 被扫描会触发 Flash 补调用 → 误调用/级联多轮（降本更新后"多轮消息生成"根因）。
            # 后续轮次 Pro 的 TOOL_CALL 是权威工具路径，reasoning 不再兜底。
            _is_first_round = round_count == 1
            _reasoning_tail = (reasoning or "")[-150:] if _is_first_round and reasoning else ""
            if not tool_call:
                flash_tool_call = None
                nl_for_flash = natural_language or assistant_content or ""
                signal_hits = []
                signal_tools = set()
                candidate = None
                has_write_cue = False
                candidate_match = False
                should_flash = False
                if _is_first_round and not tool_calls and not _result_finalization_only and not provider_tool_call:
                    # ── 窄安全网（仅首轮未执行过工具时启用）：只兜持久化写入漏调 ──
                    signal_hits = [w for w in self._RESULT_SIGNAL_WORDS if w in (nl_for_flash or "")]
                    signal_tools = {self._SIGNAL_TOOL_MAP.get(w, "") for w in signal_hits} - {""}
                    candidate = detect_action_candidate(
                        user_text=user_message,
                        assistant_text=nl_for_flash,
                        reasoning_tail=_reasoning_tail,
                        conversation_history=conversation_history,
                    )
                    has_write_cue = self._has_recoverable_write_cue(user_message, nl_for_flash)
                    candidate_match = bool(
                        candidate
                        and candidate.should_review
                        and has_write_cue
                        and (set(candidate.reasons) & self._RECOVERY_CANDIDATE_REASONS)
                    )
                    should_flash = bool(signal_hits) or candidate_match
                if should_flash:
                    flash_input = self._build_flash_context(
                        user_message=user_message,
                        pro_nl=nl_for_flash,
                        reasoning=_reasoning_tail,
                        pro_tool_call=tool_call,
                        executed_tools=tool_calls if tool_calls else None,
                        signal_hits=signal_hits,
                        signal_tools=signal_tools,
                        think_hits=None,
                        candidate_reasons=list(candidate.reasons) if candidate else None,
                    )
                    trigger_reason = "signal" if signal_hits else "candidate"
                    print(f"[SCHEDULER] Flash 提取触发 | round={round_count} | trigger={trigger_reason} | NL: {nl_for_flash[:80]}")
                    extracted = await self._extract_intent_with_flash(flash_input, platform)
                    flash_tool_call = extracted.get("tool_calls") or extracted.get("tool_call")
                    if isinstance(flash_tool_call, dict):
                        flash_tool_call = [flash_tool_call]
                    if flash_tool_call and isinstance(flash_tool_call, list) and len(flash_tool_call) > 0:
                        tools_str = ",".join(tc.get("tool", "?") for tc in flash_tool_call)
                        _log_context_scheduler(f"Flash 提取工具意图 | tools: [{tools_str}]")

                # ── 提前过滤：白名单 / single_use / max_calls_per_round 工具超限则剔除 ──
                if flash_tool_call and isinstance(flash_tool_call, list):
                    _filtered = []
                    for _tc in flash_tool_call:
                        _tn = _tc.get("tool", "")
                        if not can_recover(_tn, self.tools, _tc.get("parameters")):
                            continue
                        if not self._call_in_turn_scope(_tc):
                            continue
                        _ti = self.tools.get(_tn)
                        if _ti:
                            _max = getattr(_ti, 'max_calls_per_round', 0)
                            _single = getattr(_ti, 'single_use', False)
                            _count = self._tool_limit_count(tool_calls, _tn, _ti)
                            if _max and _count >= _max:
                                _log_context_scheduler(f"Flash 提取过滤: {_tn} 已达上限({_count}/{_max})，跳过")
                                continue
                            if _single and _count > 0:
                                _log_context_scheduler(f"Flash 提取过滤: {_tn} 本轮已执行(single_use)，跳过")
                                continue
                        _filtered.append(_tc)
                    if _filtered:
                        flash_tool_call = _filtered
                    else:
                        flash_tool_call = None  # 全滤完了 → 走 COMPLETE

                if not flash_tool_call or (isinstance(flash_tool_call, list) and len(flash_tool_call) == 0):
                    nl_check = natural_language or assistant_content or ""
                    print(
                        f"[SCHEDULER] Flash 未触发 | round={round_count} "
                        f"signal={bool(signal_hits)} candidate={candidate_match} "
                        f"write_cue={has_write_cue} | NL: {nl_check[:80]}"
                    )
                    self._state = SchedulerState.COMPLETE
                    final_response = assistant_content or natural_language
                    # 清理内部格式标记（防止 TOOL_CALL / [voice:...] 泄漏到前端）
                    final_response = self._clean_frontend_content(final_response)
                    if not _silent_xhs_started(tool_calls):
                        final_response = _xhs_visible_fallback(final_response, tool_calls)
                    if not final_response and not _silent_xhs_started(tool_calls):
                        final_response = "嗯。"
                    _required_result_tools = self._required_model_result_tools(tool_calls)
                    _missing_result_refs = _required_result_tools - _declared_result_refs
                    _vision_grounded = bool(result.get("vision_envelope"))
                    if _required_result_tools and _missing_result_refs and not _vision_grounded:
                        _has_prior_reply = bool(
                            intermediate_messages or getattr(self, '_pushed_preview_nl', '')
                        )
                        final_response = self._recover_unverified_result_reply(
                            final_response, has_prior_reply=_has_prior_reply,
                        )
                        _log_context_scheduler(
                            "结果消费声明缺失，仅保留自然语言并记录诊断 | missing="
                            + ",".join(sorted(_missing_result_refs))
                        )
                    elif _result_finalization_only and self._is_hanging_tool_preview(final_response):
                        _has_prior_reply = bool(
                            intermediate_messages or getattr(self, '_pushed_preview_nl', '')
                        )
                        final_response = self._recover_unverified_result_reply(
                            final_response, has_prior_reply=_has_prior_reply,
                        )
                    pushed_preview = getattr(self, '_pushed_preview_nl', '')
                    should_push = bool(final_response)
                    if pushed_preview and final_response == pushed_preview:
                        # 完全相同的文本 → 不推送重复消息（前端已有实时气泡）
                        should_push = False
                        if final_response in _im_content_seen:
                            # 内容确已通过 intermediate_messages 持久化（trap 155 前提成立）→ 安全置空
                            final_response = ""
                        else:
                            # B1 修复：内容只推送过、从未落盘（IM append 被 reasoning 门控挡掉）。
                            # 原逻辑无条件置空会导致该内容双双丢失（前端气泡 reload 后消失）。
                            # 保留 final 供落盘，复用预览推送的 message_id 让前端按 ID 去重。
                            if getattr(self, '_pushed_preview_msg_id', ''):
                                self._last_push_message_id = self._pushed_preview_msg_id
                    elif pushed_preview:
                        # 用最长公共前缀替代精确 startswith：模型常微调几个字
                        # 导致"看到了...心率呢" vs "看到了...心率93" 无法精确匹配
                        common_len = 0
                        min_len = min(len(pushed_preview), len(final_response))
                        while common_len < min_len and pushed_preview[common_len] == final_response[common_len]:
                            common_len += 1
                        # 公共前缀足够长（≥10字且≥预览的50%）才剥离
                        # B2 修复：原第二析取支 common_len >= len*0.6 无最小长度下限，
                        # 短预览（如"好，让我看看~"8字）时几个字的公共前缀就触发剥离 → 误吞正文
                        if common_len >= 10 and common_len >= len(pushed_preview) * 0.5:
                            final_response = final_response[common_len:].lstrip('，。；！？、\n\r ')
                            if not final_response:
                                should_push = False
                    # ── 段落级 fuzzy 去重 ──
                    if should_push and final_response:
                        final_response = self._dedup_paragraphs(final_response, messages)
                        should_push = bool(final_response)
                    self._pushed_preview_nl = ''
                    self._pushed_preview_msg_id = ''
                    if should_push:
                        im_id = _mk_im_id(now_iso())
                        self._last_push_message_id = im_id  # 供 _persist_chat_result 取用
                        llm_reply_data = {"content": final_response, "message_id": im_id}
                        if last_round_reasoning:
                            llm_reply_data["reasoning"] = last_round_reasoning
                        await self._notify_status("llm_reply", llm_reply_data)
                    return SchedulerResult(
                        final_response=final_response,
                        tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE,
                        need_user_input=False,
                        thinking_chain=thinking_chain,
                        pending_intent_check=False,
                        intermediate_messages=intermediate_messages,
                        image_description=image_description,
                    )

                # 单元素数组 → 展开走单工具路径（消息推送时序正确）
                if isinstance(flash_tool_call, list) and len(flash_tool_call) == 1:
                    tool_call = flash_tool_call[0]
                else:
                    tool_call = flash_tool_call

            # ========== 多工具路径：Flash 返回数组时逐个执行 ==========
            if isinstance(tool_call, list):
                # Preserve an explicitly mixed first batch.  Once a prior
                # single XHS package has started this turn, later batches are
                # internal follow-up work instead of user-facing narration.
                _xhs_started_before_batch = _silent_xhs_started(tool_calls)
                prior_attempts = set(tool_call_attempts)
                round_model_records = []
                executed_any = False
                for tc in tool_call:
                    tc_dict = tc if isinstance(tc, dict) else {}
                    tc_params = tc_dict.get("parameters")
                    if isinstance(tc_params, dict):
                        self._normalize_tool_params(tc_dict.get("tool", ""), tc_params)
                    std = self.tool_standardizer.standardize(tc)
                    if not std.is_valid:
                        rejected_name = str(tc_dict.get("tool") or tc_dict.get("name") or "invalid_tool_call")
                        reason = f"工具请求无效，未执行：{std.error_message}"
                        rejected = await _record_nonexecution(rejected_name, tc_params, reason, status="rejected")
                        round_model_records.append(rejected)
                        executed_any = True
                        continue
                    t_name = std.tool_name
                    t_params = std.parameters
                    _multi_signature = _tool_call_signature(t_name, t_params)
                    if t_name not in self.tools:
                        reason = f"工具未注册，未执行：{t_name}"
                        rejected = await _record_nonexecution(t_name, t_params, reason, status="rejected")
                        round_model_records.append(rejected)
                        executed_any = True
                        continue
                    # single_use / max_calls_per_round 限流
                    tool_inst = self.tools.get(t_name)
                    _retryable_fail = self._is_retryable_failed_signature(
                        tool_inst, _multi_signature, tool_call_results, tool_call_attempts
                    )
                    if _multi_signature in tool_call_results and not _retryable_fail:
                        prev_res = tool_call_results[_multi_signature]
                        prev_status = "成功" if prev_res.get("success") else "失败"
                        prev_content = prev_res.get("content") or prev_res.get("error", "")
                        reason = f"工具 {t_name} 已用相同参数执行过（结果{prev_status}）：{prev_content}，重复调用已跳过"
                        skipped = await _record_nonexecution(t_name, t_params, reason, status="skipped")
                        round_model_records.append(skipped)
                        executed_any = True
                        continue
                    if tool_inst:
                        _max = getattr(tool_inst, 'max_calls_per_round', 0)
                        _single = getattr(tool_inst, 'single_use', False)
                        _count = self._tool_limit_count(tool_calls, t_name, tool_inst)
                        if _single and _count > 0:
                            reason = f"{t_name} 本轮已执行，重复计划已跳过"
                            skipped = await _record_nonexecution(t_name, t_params, reason, status="skipped")
                            round_model_records.append(skipped)
                            executed_any = True
                            continue
                        if _max and _count >= _max:
                            reason = f"{t_name} 已达到本轮调用上限（{_count}/{_max}），未再次执行"
                            skipped = await _record_nonexecution(t_name, t_params, reason, status="skipped")
                            round_model_records.append(skipped)
                            executed_any = True
                            continue
                    command = Command(
                        tool=t_name,
                        parameters=self._execution_tool_params(t_name, t_params, tc),
                    )
                    desc = tool_inst.get_user_facing_description(**t_params) if tool_inst else f"正在使用{t_name}"
                    await self._notify_status("tool_executing", {"tool": t_name, "parameters": t_params, "description": desc})
                    exec_r = await self._execute_command(command)
                    # Multi-tool execution must feed the same dedup authority as
                    # the single-tool path. Otherwise a later Pro round can ask
                    # for the identical call again and only hit the weaker
                    # single_use branch (or execute twice for non-single tools).
                    tool_call_attempts[_multi_signature] = tool_call_attempts.get(_multi_signature, 0) + 1
                    tool_call_results[_multi_signature] = exec_r
                    success = exec_r.get("success")
                    content = exec_r.get("content", "") or exec_r.get("error", "")
                    delivery = exec_r.get("delivery", "model")
                    record = {"tool": t_name, "parameters": t_params, "description": desc, "result": content, "success": success,
                              "status": execution_status(exec_r),
                              "delivery": delivery,
                              **({"extra_data": exec_r.get("extra_data")} if exec_r.get("extra_data") else {})}
                    if exec_r.get("error"):
                        record["error"] = exec_r["error"]
                    _append_tool_receipt(tool_calls, record)
                    _multi_images = (exec_r.get("extra_data") or {}).get("images") or []
                    if success and isinstance(_multi_images, list):
                        for _im in _multi_images:
                            if not isinstance(_im, dict) or not _im.get("image_url"):
                                continue
                            _key = reserve_vision_source_key(_im, [s["key"] for s in _vision_sources], f"{t_name}_{len(_vision_sources) + 1}")
                            _label = str(_im.get("label") or _key)
                            _bound = source_binding(_key, _label, _im)
                            _bound["media_kind"] = str(_im.get("media_kind") or _tool_media_kind(t_name, _key))
                            _vision_sources.append(_bound)
                            _vision_image_parts.extend(_vision_parts(
                                _im["image_url"], _key, _label,
                                batch_size=len(_multi_images),
                            ))
                        if _multi_images:
                            _vision_active = True
                    if not _multi_images:
                        await self._notify_status("tool_complete", record)
                    executed_any = True
                    if delivery != "ui_only":
                        round_model_records.append(record)
                    _log_context_scheduler(f"多工具执行 | tool: {t_name} | success: {success}")
                if round_model_records:
                    _std_fail_count = 0
                    _multi_im_ts = now_iso()  # 单一时间戳，IM 存储和 llm_reply 推送共用，避免 ID 不一致
                    # A model may express one package as an array. If every
                    # executable record is the same successful XHS package,
                    # retain the single-transaction boundary used below in
                    # the normal single-tool branch. Mixed batches continue
                    # to expose their shared natural-language response.
                    _all_xhs_batch = bool(round_model_records) and all(
                        record.get("tool") == "xiaohongshu"
                        for record in round_model_records
                    )
                    _silent_xhs_batch = _xhs_started_before_batch or _all_xhs_batch
                    clean_content = "" if _silent_xhs_batch else self._safe_nl(natural_language, assistant_content)
                    # Spoken text is durable even when the provider has no reasoning field.
                    if clean_content and clean_content not in _im_content_seen:
                        _im_content_seen.add(clean_content)
                        intermediate_messages.append({"content": clean_content, "thinking": last_round_reasoning, "id": _mk_im_id(_multi_im_ts), "timestamp": _multi_im_ts})
                    if clean_content:
                        # This receipt must be identical to the visible preview.
                        if not (messages and messages[-1].get("role") == "assistant"
                                and messages[-1].get("content") == clean_content):
                            messages.append({"role": "assistant", "content": clean_content})
                        _tools_done = ", ".join(record["tool"] for record in round_model_records)
                        messages.append({"role": "system", "content": self._build_tool_narrative(_tools_done, multi=True), "_material_kind": "tool_contract"})
                    messages.extend(tool_feedback_messages(round_model_records))
                    if _nl_pushed_this_round == False and clean_content:
                        pushed_preview = getattr(self, '_pushed_preview_nl', '')
                        if natural_language.strip() != pushed_preview.strip():
                            clean_multi_nl = clean_content  # 复用 _safe_nl 结果，与存储内容一致
                            llm_reply_data = {"content": clean_multi_nl, "message_id": _mk_im_id(_multi_im_ts)}
                            if last_round_reasoning:
                                llm_reply_data["reasoning"] = last_round_reasoning
                            await self._notify_status("llm_reply", llm_reply_data)
                            self._pushed_preview_nl = clean_multi_nl
                            self._pushed_preview_msg_id = _mk_im_id(_multi_im_ts)  # B1：记下推送 ID，final 落盘复用
                        _nl_pushed_this_round = True
                elif executed_any:
                    self._state = SchedulerState.COMPLETE
                    final_response = self._clean_frontend_content(
                        self._safe_nl(natural_language, assistant_content)
                    )
                    if not _silent_xhs_started(tool_calls):
                        final_response = _xhs_visible_fallback(final_response, tool_calls)
                    if not final_response and not _silent_xhs_started(tool_calls):
                        final_response = "嗯。"
                    if not _nl_pushed_this_round:
                        im_id = _mk_im_id(now_iso())
                        self._last_push_message_id = im_id
                        llm_reply_data = {"content": final_response, "message_id": im_id}
                        if last_round_reasoning:
                            llm_reply_data["reasoning"] = last_round_reasoning
                        await self._notify_status("llm_reply", llm_reply_data)
                    return SchedulerResult(
                        final_response=final_response,
                        tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE,
                        need_user_input=False,
                        thinking_chain=thinking_chain,
                        pending_intent_check=False,
                        intermediate_messages=intermediate_messages,
                        image_description=image_description,
                    )
                else:
                    self._state = SchedulerState.COMPLETE
                    final_response = assistant_content or natural_language
                    final_response = _xhs_visible_fallback(
                        self._clean_frontend_content(final_response), tool_calls
                    ) or "嗯。"
                    await self._push_llm_reply(final_response, last_round_reasoning)
                    return SchedulerResult(final_response=final_response, tool_calls=tool_calls, state=SchedulerState.COMPLETE, need_user_input=False, thinking_chain=thinking_chain, pending_intent_check=False, intermediate_messages=intermediate_messages, image_description=image_description)
                continue  # 跳回外层 while，进入后续轮次生成 follow-up

            # 有工具调用时，推送本轮的 natural_language 作为"预告"
            # 如 "好啊，让我看看摄像头~" ——这给用户即时反馈，不会造成静默等待
            # 注意：不要在这里推送，等标准化验证通过后再推送（避免格式错误时推送了无效预告）

            # ========== 标准化层：规范化工具调用 JSON ==========
            if isinstance(tool_call, dict):
                tc_params = tool_call.get("parameters")
                if isinstance(tc_params, dict):
                    self._normalize_tool_params(tool_call.get("tool", ""), tc_params)
            standardized = self.tool_standardizer.standardize(tool_call)
            if not standardized.is_valid:
                _attempted_name = (
                    str(tool_call.get("tool") or tool_call.get("name") or "invalid_tool_call")
                    if isinstance(tool_call, dict) else "invalid_tool_call"
                )
                _attempted_params = tool_call.get("parameters") if isinstance(tool_call, dict) else {}
                await _record_nonexecution(
                    _attempted_name,
                    _attempted_params if isinstance(_attempted_params, dict) else {},
                    f"工具请求无效，未执行：{standardized.error_message}",
                    status="rejected",
                )
                clean_err = self._clean_frontend_content(natural_language) or self._clean_frontend_content(assistant_content)
                if clean_err and not _nl_pushed_this_round:
                    rejected_ts = now_iso()
                    rejected_msg_id = _mk_im_id(rejected_ts)
                    self._last_push_message_id = rejected_msg_id
                    await self._notify_status("llm_reply", {
                        "content": clean_err,
                        "message_id": rejected_msg_id,
                    })
                    _nl_pushed_this_round = True
                # ── 2026-08-17：Flash 补调用失败 → 直接以 NL 收尾，不重生成（人类伙伴观点）──
                # Flash 只是"防编造"兜底（用户没要求工具），round=1 的 NL 已是完整回复。
                # standardize 失败说明兜底路径（Flash 提取 / 工具名直接命中）误判或参数不合法
                # → 放弃工具，避免 round=2 双消息 + 浪费一次 Pro。
                if flash_tool_call or provider_tool_call:
                    logger.info(
                        "工具调用 standardize 失败，放弃执行并以当前 NL 收尾 "
                        f"（source={'provider' if provider_tool_call else 'fallback'}; "
                        f"error={standardized.error_message}）"
                    )
                    # The visible NL is the final reply for this branch.  Do
                    # not also persist it as an intermediate message: that
                    # produced two SQL rows plus a third live bubble with
                    # different IDs whenever validation rejected a fallback.
                    return SchedulerResult(
                        final_response=clean_err or "嗯。", tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE, need_user_input=False,
                        thinking_chain=thinking_chain, pending_intent_check=False,
                        intermediate_messages=intermediate_messages,
                        image_description=image_description)
                attempted_tool = tool_call.get("tool", "") if isinstance(tool_call, dict) else ""
                if attempted_tool == _std_fail_tool:
                    _std_fail_count += 1
                else:
                    _std_fail_tool = attempted_tool
                    _std_fail_count = 1
                if _std_fail_count >= 2:
                    print(f"[SCHEDULER] 标准化连续失败 {_std_fail_count} 次 | tool={attempted_tool} | 放弃循环")
                    self._state = SchedulerState.COMPLETE
                    return SchedulerResult(
                        final_response=clean_err, tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE, need_user_input=False,
                        thinking_chain=thinking_chain, pending_intent_check=False,
                        intermediate_messages=intermediate_messages,
                        image_description=image_description)
                if clean_err and clean_err not in _im_content_seen:
                    _im_content_seen.add(clean_err)
                    intermediate_messages.append({"content": clean_err, "thinking": last_round_reasoning, "id": _mk_im_id(now_iso()), "timestamp": now_iso()})
                messages.append({"role": "assistant", "content": clean_err})
                messages.append({
                    "role": "system",
                    "_material_kind": "runtime_contract",
                    "content": (
                        f"工具调用格式有误：{standardized.error_message}。"
                        f"可用工具：{', '.join(name for name, tool in self.tools.items() if getattr(tool, 'visible_to_pro', True))}。"
                        "请保留原意，重新输出闭合的 @工具名 自然语言动作@；不要写 JSON 或参数名。"
                    )
                })
                continue

            # 标准化成功，重置失败计数
            _std_fail_count = 0

            tool_name = standardized.tool_name
            parameters = standardized.parameters
            _log_context_scheduler(f"工具调用 | 工具: {tool_name} | 参数: {parameters}")

            # 验证工具是否存在
            if tool_name not in self.tools:
                clean_content = self._safe_nl(natural_language, assistant_content)
                await publish_rejected_round_text(clean_content, last_round_reasoning)
                await _record_nonexecution(
                    tool_name, parameters, f"工具未注册，未执行：{tool_name}", status="rejected"
                )
                messages.append({"role": "assistant", "content": clean_content})
                messages.append({
                    "role": "system",
                    "_material_kind": "runtime_contract",
                    "content": f"工具 '{tool_name}' 未注册。可用工具：{', '.join(name for name, tool in self.tools.items() if getattr(tool, 'visible_to_pro', True))}。请用正确的工具名重试。"
                })
                continue

            tool_signature = _tool_call_signature(tool_name, parameters)

            # 检查重复调用（签名匹配）
            tool_instance = self.tools.get(tool_name)
            previous_result = tool_call_results.get(tool_signature)
            if previous_result and not self._is_retryable_failed_signature(
                tool_instance, tool_signature, tool_call_results, tool_call_attempts
            ):
                duplicate_result = previous_result.get("content") or previous_result.get("error", "")
                duplicate_status = "成功" if previous_result.get("success") else "失败"
                duplicate_summary = f"工具 {tool_name} 已用相同参数执行过（结果{duplicate_status}）：{duplicate_result}。"
                # A duplicate-call NL is normally another hanging preview
                # ("我先查下"). It was never a valid result response: do not
                # push, persist, or teach it back to the next model turn.
                messages.append({
                    "role": "system",
                    "_material_kind": "runtime_contract",
                    "content": (
                        duplicate_summary +
                        "下一轮进入最终答复阶段：直接根据现有结果回复人类伙伴，不得再调用任何工具。"
                    )
                })
                _result_finalization_only = True
                continue

            # 检查 single_use / max_calls_per_round 限流
            if tool_instance:
                _max = getattr(tool_instance, 'max_calls_per_round', 0)
                _single = getattr(tool_instance, 'single_use', False)
                _count = self._tool_limit_count(tool_calls, tool_name, tool_instance)
                already_executed = (_single and _count > 0) or (_max and _count >= _max)
                if already_executed:
                    _existing_record = next((
                        item for item in reversed(tool_calls)
                        if isinstance(item, dict) and item.get("tool") == tool_name
                    ), None)
                    _existing_result = ""
                    if _existing_record:
                        _existing_result = str(
                            _existing_record.get("result")
                            or _existing_record.get("error")
                            or ""
                        ).strip()
                    _limit_msg = (
                        f"工具 {tool_name} 已达到本轮调用上限（{_count}/{_max}），不要再重复调用。"
                        if (_max and _count >= _max)
                        else f"工具 {tool_name} 本轮已执行过，不要再重复调用。"
                    )
                    messages.append({
                        "role": "system",
                        "_material_kind": "runtime_contract",
                        "content": (
                            _limit_msg
                            + (f"现有真实结果：{_existing_result}。" if _existing_result else "")
                            + "下一轮进入最终答复阶段：直接根据现有结果回复人类伙伴，不得再调用任何工具。"
                        )
                    })
                    _result_finalization_only = True
                    continue

            # ========== 预告：推送自然语言（如"好啊让我看看"）==========
            # 在格式验证通过、工具存在、非重复调用之后才推送
            # 确保不推送无效调用的预告
            # 小红书是一个内部完成的行动包。它自己的编译、读帖和发布步骤
            # 不构成 AI 对人类伙伴说过的话，等待真实回执后再由下一轮决定是否表达。
            # 混合工具批次仍走各工具原有的可见预告规则。
            _silent_xhs_transaction = (
                tool_name == "xiaohongshu" or _silent_xhs_started(tool_calls)
            )
            if natural_language and not _nl_pushed_this_round and not _silent_xhs_transaction:
                pushed_preview = getattr(self, '_pushed_preview_nl', '')
                if natural_language.strip() != pushed_preview.strip():
                    clean_nl = self._clean_frontend_content(natural_language)
                    if clean_nl:
                        # 预生成 im_ ID，使实时 llm_reply 和 session 持久化共享同一 ID，前端按 ID 去重
                        _pending_im_ts = now_iso()
                        llm_reply_data = {"content": clean_nl, "message_id": _mk_im_id(_pending_im_ts)}
                        if last_round_reasoning:
                            llm_reply_data["reasoning"] = last_round_reasoning
                        await self._notify_status("llm_reply", llm_reply_data)
                        self._pushed_preview_nl = clean_nl  # 记下预览 NL，后续去重用
                        self._pushed_preview_msg_id = _mk_im_id(_pending_im_ts)  # B1：记下推送 ID，final 落盘复用
                    _nl_pushed_this_round = True

            # ========== 执行层：执行工具 ==========
            command = Command(
                tool=tool_name,
                parameters=self._execution_tool_params(tool_name, parameters, tool_call),
            )

            self._state = SchedulerState.TOOL_EXECUTING
            tool_instance = self.tools.get(tool_name)
            user_facing = tool_instance.get_user_facing_description(**parameters) if tool_instance else f"正在使用{tool_name}"
            await self._notify_status("tool_executing", {
                "tool": tool_name,
                "parameters": parameters,
                "description": user_facing
            })

            exec_result = await self._execute_command(command)
            tool_call_attempts[tool_signature] = tool_call_attempts.get(tool_signature, 0) + 1
            tool_call_results[tool_signature] = exec_result

            exec_success = exec_result.get("success")
            exec_content = exec_result.get("content", "")
            exec_error = exec_result.get("error", "")
            _log_context_scheduler(
                f"工具执行完成: {tool_name} | 成功: {exec_success} | "
                f"结果长度: {len(exec_content) if exec_content else 0}"
                + (f" | 错误: {exec_error[:200]}" if exec_error else "")
            )
            logger.info(
                "agent_tools round=%s executed tool=%s success=%s",
                round_count, tool_name, exec_success
            )

            tool_call_record = {
                "tool": tool_name,
                "parameters": parameters,
                "description": user_facing,
                "result": exec_content or exec_error,
                "success": exec_success,
                "status": execution_status(exec_result),
                "delivery": exec_result.get("delivery", "model"),
                **({"error": exec_error} if exec_error else {}),
                **({"extra_data": exec_result.get("extra_data")} if exec_result.get("extra_data") else {}),
            }
            _append_tool_receipt(tool_calls, tool_call_record)
            _defer_visual_complete = bool(
                (exec_result.get("extra_data") or {}).get("images")
            )
            if not _defer_visual_complete:
                await self._notify_status("tool_complete", tool_call_record)

            # UI-only：真实结果只进入工具挂载条和日志，本轮已有自然语言直接收尾。
            # 成功/失败均不回注模型，避免控制/提交型动作触发无意义的第二轮 Pro。
            if exec_result.get("delivery", "model") == "ui_only":
                self._state = SchedulerState.COMPLETE
                final_response = "" if _silent_xhs_transaction else self._safe_nl(natural_language, assistant_content)
                final_response = self._clean_frontend_content(final_response)
                pushed_id = getattr(self, "_pushed_preview_msg_id", "")
                if pushed_id:
                    self._last_push_message_id = pushed_id
                elif not _nl_pushed_this_round:
                    im_id = _mk_im_id(now_iso())
                    self._last_push_message_id = im_id
                    llm_reply_data = {"content": final_response, "message_id": im_id}
                    if last_round_reasoning:
                        llm_reply_data["reasoning"] = last_round_reasoning
                    await self._notify_status("llm_reply", llm_reply_data)
                self._pushed_preview_nl = ""
                self._pushed_preview_msg_id = ""
                return SchedulerResult(
                    final_response=final_response,
                    tool_calls=tool_calls,
                    state=SchedulerState.COMPLETE,
                    need_user_input=False,
                    thinking_chain=thinking_chain,
                    pending_intent_check=False,
                    intermediate_messages=intermediate_messages,
                    image_description=image_description,
                )

            # 只存纯净自然语言，不存 TOOL_CALL/NATURAL_LANGUAGE/语音标记 格式标记
            # reasoning 是可选附件，不是正文落盘条件；复用预览 ID 保持刷新前后同一条消息。
            clean_content = "" if _silent_xhs_transaction else self._safe_nl(natural_language, assistant_content)
            if clean_content and clean_content not in _im_content_seen:
                _im_content_seen.add(clean_content)
                im_ts = _pending_im_ts or now_iso()
                intermediate_messages.append({"id": _mk_im_id(im_ts), "content": clean_content, "thinking": last_round_reasoning, "timestamp": im_ts})
                _pending_im_ts = ""  # 消费后重置
            if clean_content:
                if not (messages and messages[-1].get("role") == "assistant"
                        and messages[-1].get("content") == clean_content):
                    messages.append({"role": "assistant", "content": clean_content})

            # A1：每个工具轮把"刚说过的话"和"工具结果"织成叙事注入（状态告知 + 二选一）
            # 原先只在首轮注入（is_first_round 门控）——round 2+ 的 Pro 不知道上一轮 NL 已推送、
            # 也不知道无 TOOL_CALL 的输出即最终回复，会输出悬空预告收场（2026-07-15 21:15 实锤）。
            # 门控与预览推送(:1956)的 if natural_language 对齐，保证"已推送"断言不撒谎。
            if clean_content:
                messages.append({"role": "system", "content": self._build_tool_narrative(tool_name), "_material_kind": "tool_contract"})

            messages.extend(tool_feedback_messages([tool_call_record]))

            # 工具产出图片 → 原始图累积进 _vision_image_parts（user 消息，flash-vision 看图）
            # 支持两种形态：单图 extra_data.image_base64（摄像头/截屏）｜多图 extra_data.images（eyes 三源）
            # 替代原"工具内 GLM 文本摘要 + Pro 读文字"两步（GLM 回退仍走工具内分析文本）
            _tool_extra = exec_result.get("extra_data") or {}
            _tool_images_meta = _tool_extra.get("images") or []
            if exec_success and _tool_images_meta and isinstance(_tool_images_meta, list):
                for _im in _tool_images_meta:
                    _u = _im.get("image_url") or ""
                    if _u:
                        _key = reserve_vision_source_key(_im, [s["key"] for s in _vision_sources], f"{tool_name}_{len(_vision_sources) + 1}")
                        _label = str(_im.get("label") or _key)
                        _bound = source_binding(_key, _label, _im)
                        _bound["media_kind"] = str(_im.get("media_kind") or _tool_media_kind(tool_name, _key))
                        _vision_sources.append(_bound)
                        _vision_image_parts.extend(_vision_parts(
                            _u, _key, _label,
                            batch_size=len(_tool_images_meta),
                        ))
                        _log_context_scheduler(
                            f"[VISION] {tool_name} 产图注入 | 来源: {_im.get('label', '?')} | 后续轮切 flash-vision"
                        )
                if _tool_images_meta:
                    _vision_active = True
            else:
                _tool_img_raw = _tool_extra.get("image_base64")
                if (
                    exec_success
                    and _tool_img_raw
                    and not _tool_extra.get("vision_analyzed", False)
                ):
                    _tool_img_url = _tool_img_raw if _tool_img_raw.startswith("data:") else f"data:image/jpeg;base64,{_tool_img_raw}"
                    _src_label = _TOOL_IMAGE_LABELS.get(tool_name, tool_name)
                    _src_key = f"{tool_name}_{len(_vision_sources) + 1}"
                    _vision_sources.append({"key": _src_key, "label": _src_label, "media_kind": _tool_media_kind(tool_name, _src_key)})
                    _vision_image_parts.extend(_vision_parts(_tool_img_url, _src_key, _src_label))
                    _vision_active = True
                    _log_context_scheduler(
                        f"[VISION] 工具 {tool_name} 产图注入 user 消息 | 来源标签: {_src_label} | 后续轮切 flash-vision"
                    )

        # 超过最大轮数
        if self._required_model_result_tools(tool_calls):
            self._state = SchedulerState.COMPLETE
            final_response = self._grounded_result_fallback(tool_calls)
            await self._push_llm_reply(final_response)
            return SchedulerResult(
                final_response=final_response,
                tool_calls=tool_calls,
                state=SchedulerState.COMPLETE,
                need_user_input=False,
                thinking_chain=thinking_chain,
                intermediate_messages=intermediate_messages,
                image_description=image_description,
            )
        self._state = SchedulerState.WAITING_USER
        await self._push_llm_reply("人类伙伴，已经试了好几次了，但还是没能完全搞定。你记得有空修一下bug。")
        return SchedulerResult(
            final_response="人类伙伴，已经试了好几次了，但还是没能完全搞定。你记得有空修一下bug。",
            tool_calls=tool_calls,
            state=SchedulerState.WAITING_USER,
            need_user_input=True,
            thinking_chain=thinking_chain,
            intermediate_messages=intermediate_messages,
            image_description=image_description,
        )


    async def _execute_direct_tool(
        self,
        tool_name: str,
        parameters: Dict[str, Any],
        tool_calls: List,
        thinking_chain: List
    ) -> SchedulerResult:
        """直接执行工具（用于明确的意图如天气查询、摄像头）"""
        try:
            command = Command(
                tool=tool_name,
                parameters=self._execution_tool_params(tool_name, parameters),
            )
            self._state = SchedulerState.TOOL_EXECUTING

            # 通知前端：正在执行工具
            tool_instance = self.tools.get(command.tool)
            user_facing = tool_instance.get_user_facing_description(**command.parameters) if tool_instance else f"正在使用{command.tool}"
            await self._notify_status("tool_executing", {
                "tool": command.tool,
                "parameters": command.parameters,
                "description": user_facing
            })

            # 记录到日志
            _log_context_scheduler(f"执行工具: {tool_name} | 参数: {parameters}")

            exec_result = await self._execute_command(command)

            # 记录执行结果
            _log_context_scheduler(
                f"工具执行完成: {tool_name} | 成功: {exec_result.get('success')} | "
                f"结果长度: {len(exec_result.get('content', '')) if exec_result.get('content') else 0}"
            )

            tool_call_record = {
                "tool": command.tool,
                "parameters": command.parameters,
                "description": user_facing,
                "result": exec_result.get("content") or exec_result.get("error", "")
            }
            _append_tool_receipt(tool_calls, tool_call_record)
            await self._notify_status("tool_complete", tool_call_record)

            if exec_result.get("success"):
                await self._push_llm_reply(exec_result.get("content", ""))
                return SchedulerResult(
                    final_response=exec_result.get("content", ""),
                    tool_calls=tool_calls,
                    state=SchedulerState.COMPLETE,
                    need_user_input=False,
                    thinking_chain=thinking_chain
                )
            await self._push_llm_reply(exec_result.get("error") or "工具执行失败，请稍后重试。")
            return SchedulerResult(
                final_response=exec_result.get("error") or "工具执行失败，请稍后重试。",
                tool_calls=tool_calls,
                state=SchedulerState.COMPLETE,
                need_user_input=False,
                thinking_chain=thinking_chain
            )
        except Exception as e:
            error_msg = f"工具执行异常: {str(e)}"
            _log_context_scheduler(f"ERROR: {error_msg}", "ERROR")
            logger.error(f"_execute_direct_tool error: {e}", exc_info=True)
            await self._push_llm_reply(f"工具执行失败：{error_msg}")
            return SchedulerResult(
                final_response=f"工具执行失败：{error_msg}",
                tool_calls=tool_calls,
                state=SchedulerState.COMPLETE,
                need_user_input=False,
                thinking_chain=thinking_chain
            )

    async def _process_legacy(
        self,
        user_message: str,
        conversation_history: List[Dict] = None,
        system_prompt: str = None, *, images=None, retained_images=None,
    ) -> SchedulerResult:
        """
        传统模式：使用意图识别处理消息（兼容旧逻辑）
        """
        self._state = SchedulerState.THINKING
        tool_calls = []
        messages = list(conversation_history or [])
        tool_call_attempts: Dict[str, int] = {}
        tool_call_results: Dict[str, Dict[str, Any]] = {}
        thinking_chain: List[Dict[str, str]] = []
        intermediate_messages: List[Dict[str, str]] = []

        # 构建系统提示
        base_system = self._build_system_prompt()
        if system_prompt:
            full_system = f"{system_prompt}\n\n{base_system}"
        else:
            full_system = base_system

        # 添加系统消息
        if not messages or messages[0].get("role") != "system":
            messages = [{"role": "system", "content": full_system}] + messages
        elif base_system not in messages[0].get("content", ""):
            messages[0] = dict(messages[0], content=messages[0]["content"] + "\n\n" + base_system)

        # 🆕 天气不再走 Pre-tool 直接路径——Sentinel WeatherSource 已将天气注入上下文

        image_description = None
        should_add_user_message = True
        if messages and len(messages) > 0:
            last_msg = messages[-1]
            if last_msg.get("role") == "user" and last_msg.get("content") == user_message:
                should_add_user_message = False
                logger.info("Skipping duplicate user message (already in conversation history)")

        if should_add_user_message:
            messages.append({"role": "user", "content": user_message})

        round_count = 0

        while round_count < self.MAX_ROUNDS:
            round_count += 1
            self._state = SchedulerState.THINKING
            await self._notify_status("thinking", {"round": round_count})

            # ========== 决策层：调用LLM ==========
            try:
                if round_count == 1 and (images or retained_images):
                    from visual_dialogue import generate_chat_attachment_reply
                    llm_response = await generate_chat_attachment_reply(messages, images, retained_images, allow_tools=True)
                    image_description = storage_description(llm_response['vision_envelope'])
                else:
                    llm_response = await self.call_llm(messages)
                assistant_content = llm_response.get("content", "")
                reasoning = llm_response.get("reasoning")
                if reasoning:
                    thinking_chain.append({
                        "content": reasoning,
                        "timestamp": now_iso()
                    })
                logger.info(
                    "behavior round=%s llm_output=%s",
                    round_count,
                    assistant_content[:500]
                )
            except Exception as e:
                error_detail = getattr(e, "detail", None) or str(e)
                await self._push_llm_reply(f"LLM调用失败：{error_detail}")
                return SchedulerResult(
                    image_description=image_description,
                    final_response=f"LLM调用失败：{error_detail}",
                    tool_calls=tool_calls,
                    state=SchedulerState.COMPLETE,
                    need_user_input=False,
                    thinking_chain=thinking_chain
                )

            from tool_action_protocol import extract_tool_actions, read_action_blocks, strip_tool_protocol_text
            names = [name for name, tool in self.tools.items() if getattr(tool, "visible_to_pro", True)]
            visual = llm_response.get("vision_envelope")
            if visual:
                try:
                    directives = read_action_blocks(visual.get("action_blocks", []), self.tools)
                except ValueError:
                    directives = []
                    visual = dict(visual, tool_calls=[{"tool": "invalid_tool_call", "parameters": None}])
                batch_text = assistant_content
            else:
                directives = [vars(item) for item in extract_tool_actions(assistant_content, names)]
                batch_text = strip_tool_protocol_text(assistant_content, names) if directives else ""
            batch = []
            if directives or (visual and visual.get("tool_calls")):
                compiled = (await self._compile_tool_actions_with_flash(directives)
                            if directives else visual["tool_calls"])
                for call in compiled:
                    checked = self.tool_standardizer.standardize(call)
                    batch.append(CommandParseResult(True, Command(
                        checked.tool_name, checked.parameters,
                        status=CommandStatus.VALID if checked.is_valid else CommandStatus.INVALID,
                        error_message=checked.error_message,
                    ), batch_text if not batch else ""))
            elif visual:
                # Only the explicit slots in a visual response select tools.
                batch.append(CommandParseResult(False, clean_content=assistant_content))
            else:
                batch.append(await self.command_parser.parse_async(assistant_content))
            batch_start = len(tool_calls)
            pushed_nl_id = ""
            for parse_result in batch:
                if not parse_result.command:
                    # 不是命令或命令无效，直接返回LLM响应
                    self._state = SchedulerState.COMPLETE
                    # 确保 final_response 不为空
                    final_response = parse_result.clean_content or assistant_content or "抱歉，我没有理解您的请求，请再说一次。"
                    await self._push_llm_reply(final_response)
                    return SchedulerResult(
                        image_description=image_description,
                        final_response=final_response,
                        tool_calls=tool_calls,
                        state=SchedulerState.COMPLETE,
                        need_user_input=False,
                        thinking_chain=thinking_chain
                    )

                command = parse_result.command
                tool_signature = _tool_call_signature(command.tool, command.parameters)

                # 处理无效命令
                if command.status != CommandStatus.VALID:
                    error_msg = command.error_message
                    _append_tool_receipt(tool_calls, {"tool": command.tool, "success": False, "status": "rejected",
                                                      "result": error_msg, "delivery": "model"})
                    await self._notify_status("tool_complete", tool_calls[-1])
                    messages.append({"role": "user", "content": f"系统反馈：命令解析错误：{error_msg}。请根据这个反馈继续处理用户请求。"})
                    continue

                previous_attempts = tool_call_attempts.get(tool_signature, 0)
                previous_result = tool_call_results.get(tool_signature)
                logger.info(
                    "behavior round=%s parsed_tool=%s parameters=%s previous_attempts=%s",
                    round_count,
                    command.tool,
                    command.parameters,
                    previous_attempts
                )

                # 同一个工具携带相同参数反复调用时，不再重复执行，而是要求模型直接基于已有结果回答。
                if previous_result:
                    duplicate_result = previous_result.get("content") or previous_result.get("error", "")
                    duplicate_status = "成功" if previous_result.get("success") else "失败"

                    messages.append({
                        "role": "assistant",
                        "content": parse_result.clean_content or f"[重复调用工具: {command.tool}]"
                    })
                    duplicate_feedback = (
                        f"系统反馈：工具 {command.tool} 使用相同参数已经执行过一次，且执行{duplicate_status}：{duplicate_result}。"
                        "不要再次调用相同工具和相同参数。"
                        "请直接根据现有结果回答用户；如果现有结果不足，请换一种方式帮助用户。"
                    )
                    duplicate_receipt = {"result": f"检测到重复调用，已跳过再次执行，沿用上次{duplicate_status}结果。"}
                    # 历史摘要／原文属于受隔离的系统材料，旧入口也不能把它
                    # 伪装成用户发言；普通工具继续沿用原有 user 反馈协议。
                    messages.append({
                        "role": (
                            "system"
                            if command.tool in {"bookshelf", "deep_recall", "fetch_source_details"}
                            else "user"
                        ),
                        "content": duplicate_feedback,
                    })
                    await self._notify_status("tool_complete", {
                        "tool": command.tool,
                        "parameters": command.parameters,
                        "description": f"正在使用{command.tool}",
                        **duplicate_receipt,
                    })
                    logger.warning(
                        "behavior round=%s duplicate tool=%s parameters=%s skipped=true",
                        round_count,
                        command.tool,
                        command.parameters
                    )
                    continue

                # ========== 执行层：执行命令 ==========
                # 先推送LLM的自然语言回复（如果有）
                if parse_result.clean_content:
                    await self._push_llm_reply(parse_result.clean_content)
                    pushed_nl_id = self._last_push_message_id

                self._state = SchedulerState.TOOL_EXECUTING
                tool_instance = self.tools.get(command.tool)
                user_facing = tool_instance.get_user_facing_description(**command.parameters) if tool_instance else f"正在使用{command.tool}"
                await self._notify_status("tool_executing", {
                    "tool": command.tool,
                    "parameters": command.parameters,
                    "description": user_facing
                })

                # 使用命令执行器执行
                exec_result = await self._execute_command(command)
                tool_call_attempts[tool_signature] = previous_attempts + 1
                tool_call_results[tool_signature] = exec_result
                logger.info(
                    "behavior round=%s executed tool=%s success=%s result=%s",
                    round_count,
                    command.tool,
                    exec_result.get("success"),
                    (exec_result.get("content") or exec_result.get("error") or "")[:300]
                )

                # 记录工具调用
                tool_call_record = {
                    "tool": command.tool,
                    "parameters": command.parameters,
                    "description": user_facing,
                    "result": exec_result.get("content") or exec_result.get("error", ""),
                    "success": exec_result.get("success", False),
                    "status": execution_status(exec_result),
                    **({"error": exec_result["error"]} if exec_result.get("error") else {}),
                    "delivery": exec_result.get("delivery", "model"),
                    "extra_data": exec_result.get("extra_data"),
                }
                _append_tool_receipt(tool_calls, tool_call_record)

                await self._notify_status("tool_complete", tool_call_record)

                if exec_result.get("delivery") == "ui_only":
                    continue
                # 更新消息历史
                messages.append({
                    "role": "assistant",
                    "content": parse_result.clean_content or f"[调用工具: {command.tool}]"
                })
                # 与主路径共享事实/合同分层，不把内部回执冒充人类伙伴发言。
                messages.extend(tool_feedback_messages([tool_call_record]))

            # 旧入口遵循同一结果交付合同：UI-only 结果止于挂载条，
            # 不作为下一轮模型输入，也不额外生成一条结果复述。
            if tool_calls[batch_start:] and all(row.get("delivery") == "ui_only" for row in tool_calls[batch_start:]):
                self._state = SchedulerState.COMPLETE
                final_response = self._clean_frontend_content(batch_text or batch[0].clean_content)
                if pushed_nl_id:
                    self._last_push_message_id = pushed_nl_id
                else:
                    sid = getattr(self, "_current_session_id", "")
                    im_id = f"msg_{sid}_{now_iso()}" if sid else f"msg_{now_iso()}"
                    self._last_push_message_id = im_id
                    await self._notify_status("llm_reply", {
                        "content": final_response,
                        "message_id": im_id,
                    })
                return SchedulerResult(
                    image_description=image_description,
                    final_response=final_response,
                    tool_calls=tool_calls,
                    state=SchedulerState.COMPLETE,
                    need_user_input=False,
                    thinking_chain=thinking_chain,
                    pending_intent_check=False,
                    intermediate_messages=intermediate_messages,
                )

        # 超过最大轮数
        self._state = SchedulerState.WAITING_USER
        await self._push_llm_reply("人类伙伴，已经试了好几次了，但还是没能完全搞定。你记得有空修一下bug。")
        return SchedulerResult(
            image_description=image_description,
            final_response="人类伙伴，已经试了好几次了，但还是没能完全搞定。你记得有空修一下bug。",
            tool_calls=tool_calls,
            state=SchedulerState.WAITING_USER,
            need_user_input=True,
            thinking_chain=thinking_chain,
            intermediate_messages=intermediate_messages
        )


# 全局调度器实例
_global_scheduler: Optional[BehaviorScheduler] = None


async def get_global_scheduler() -> BehaviorScheduler:
    """获取全局调度器实例"""
    global _global_scheduler
    if _global_scheduler is None:
        raise RuntimeError("调度器未初始化，请先调用 init_global_scheduler")
    return _global_scheduler


def init_global_scheduler(
    call_llm_func: Callable,
    glm_api_key: str = "",
    glm_api_url: str = "",
    glm_model: str = "glm-4v-flash",
    chrome_user_data: str = None,
    use_agent_tools: bool = True,
    llm_provider: str = "deepseek",
    llm_api_key: str = None,
    llm_base_url: str = None,
    llm_model: str = None,
    camera_device_name: str = "TIGA Device",
    final_reply_caller: Callable = None,
    # Pro 模型参数（首轮聊天+工具决策，支持 thinking）
    pro_api_key: str = None,
    pro_model: str = None,
    pro_base_url: str = None,
    pro_provider: str = None,
    pro_profile_id: str = "",
    pro_profile_label: str = "",
    pro_supports_vision: bool = False,
) -> BehaviorScheduler:
    """
    初始化全局调度器

    Args:
        call_llm_func: LLM调用函数（传统模式使用）
        glm_api_key: GLM API密钥
        glm_api_url: GLM API URL
        glm_model: GLM模型名
        chrome_user_data: Chrome用户数据目录
        use_agent_tools: 是否使用 LLM 适配器（Pro 对话 + Flash 意图提取）
        llm_provider: LLM提供商（deepseek/glm/ollama/openai）
        llm_api_key: LLM API密钥（Flash 意图提取 + 后续轮次）
        llm_base_url: LLM API URL（Flash）
        llm_model: LLM模型名（Flash）
        camera_device_name: 摄像头设备名称
    final_reply_caller: 已废弃，保留兼容（新流程首轮 Pro 已出 NL）
        pro_api_key: Pro API密钥（首轮聊天+工具决策）
        pro_model: Pro模型名（如 deepseek-v4-pro）
        pro_base_url: Pro API URL
        pro_provider: 主聊天模型 provider；与内部 Flash provider 相互独立
        pro_profile_id: 当前主聊天体验档的稳定 ID
        pro_profile_label: 前端可见标签
        pro_supports_vision: 当前主聊天模型是否直接接受图片

    Returns:
        BehaviorScheduler: 调度器实例
    """
    global _global_scheduler
    _global_scheduler = BehaviorScheduler(
        call_llm_func=call_llm_func,
        glm_api_key=glm_api_key,
        glm_api_url=glm_api_url,
        glm_model=glm_model,
        chrome_user_data=chrome_user_data,
        use_agent_tools=use_agent_tools,
        llm_provider=llm_provider,
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        camera_device_name=camera_device_name,
        final_reply_caller=final_reply_caller,
        pro_api_key=pro_api_key,
        pro_model=pro_model,
        pro_base_url=pro_base_url,
        pro_provider=pro_provider,
        pro_profile_id=pro_profile_id,
        pro_profile_label=pro_profile_label,
        pro_supports_vision=pro_supports_vision,
    )
    return _global_scheduler
