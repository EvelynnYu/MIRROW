"""查岗/提醒复查的 LLM 消息生成器。

任务调度器只关心复查阶段和结果；本模块负责把这些事实组织成
``REMINDER_PUSH`` 上下文并调用轻量模型，避免启动主文件承载生成细节。
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def create_recheck_llm_generator(
    *,
    persona_provider: Callable[[], Optional[str]],
    session_id_provider: Callable[[], Optional[str]],
):
    """创建与 ``TaskManager`` 回调签名一致的复查生成器。"""

    async def generate(
        original_message: str,
        task_title: str,
        reason: str,
        ai_context: str,
        stage: int,
        reminder_type: str = "task",
    ) -> dict[str, str]:
        extra = ""
        if reason:
            extra += f"\n任务历史创建原因：{reason}"
        if ai_context:
            extra += f"\n存档背景与本次流程回执：{ai_context}"

        if reminder_type == "inconsistency":
            task_info = f"查岗复查（第{stage}次）：你之前去问了：\"{original_message}\"{extra}"
            scenario = "查岗"
        else:
            task_info = f"提醒复查（第{stage}次）：你之前发了提醒：\"{original_message}\"（标题：{task_title}）{extra}"
            scenario = ""

        # 失败时仍保留人设和复查事实，不能因为上下文构建失败而丢失人格连续性。
        try:
            persona_text = persona_provider() or ""
        except Exception:
            persona_text = ""
        messages = []
        built_result = None
        try:
            from context_builder import ContextBuilder

            build_kwargs = {
                "persona": persona_text,
                "mood": "",
                "task_info": task_info,
                "context_query": task_info,
                "session_id": session_id_provider() or "",
            }
            if scenario:
                build_kwargs["_scenario"] = scenario
            result = await ContextBuilder.build("REMINDER_PUSH", **build_kwargs)
            from context_builder.assembly import assemble_context_result
            messages = assemble_context_result(result)
            built_result = result
        except Exception as exc:
            logger.warning(f"复查 REMINDER_PUSH 构建失败，回退裸拼: {exc}")

        if not messages:
            persona = f"\n你的人设：{persona_text}" if persona_text else ""
            messages = [{
                "role": "system",
                "content": f"{persona}{extra}\n{task_info}",
            }]

        from .reminder_decision import DECISION_CONTRACT, parse_decision
        from proactive_band_touch import output_instruction
        from proactive_checkup import output_instruction as checkup_instruction
        from context_builder.channel_projection import backend_turn
        if built_result is None:
            from .schedule_context import current_schedule_context
            messages.append(backend_turn(current_schedule_context()))
        messages.append(backend_turn(DECISION_CONTRACT + output_instruction() + '\n' + checkup_instruction()
            + '本入口将查岗与排期动作写入 task_action 字符串。'
            + "\n本次是复看，不是第一次到点。当前仍未收到结束此事件的回复；"
              "具体闹钟动作以本次流程回执为准。旧‘不一致’类型是触发来源，不是当前核验结论。"))
        from llm_client import call_llm_api_flash
        from neuron_registry import neuron_trace

        with neuron_trace("reminder_recheck_generator", recipe="REMINDER_PUSH", model="Flash") as trace:
            trace.set_input(messages)
            response = await call_llm_api_flash(messages, temperature=0.7, enable_thinking=True, usage_tag="reminder_recheck", json_mode=True)
            raw_message = (
                str(response.get("content") or "")
                if isinstance(response, dict)
                else str(response or "")
            )
            decision = parse_decision(raw_message)
            reasoning = str(response.get("reasoning") or "") if isinstance(response, dict) else ""
            trace.set_output(decision["message"])

        if built_result is not None:
            try:
                from context_builder import commit_context_result
                commit_context_result(built_result)
            except Exception:
                pass

        return {
            **decision,
            "thinking": reasoning.strip(),
            "model_source": response.get("model_source") if isinstance(response, dict) else None,
        }

    return generate
