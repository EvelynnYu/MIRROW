"""K 主动维护当前未闭合关注的轻量工具。"""

from typing import Any, Dict

from .base_tool import BaseTool, ToolResult, ToolStatus


class KeepInMindTool(BaseTool):
    name = "keep_in_mind"
    pro_guide = (
        '心里有件事想在这段时间一直留着——无论是牵挂人类伙伴的近况、还没落定的事，'
        '还是短期内想记住的念头、正在筹备推进的事，或特意想提醒自己坚持与留神的事——都可以用一句话记下来。'
        '它会出现在「你此刻仍挂在心里的事」里，陪着你跨过这几天的聊天与独处，直到你改写、延续、暂放到某时再想起，或事了时放下。'
        '改动或放下时带上原句即可。'
    )
    description = (
        "K这段时间想一直留在心上的短句——包括牵挂的人事、短期想记住的想法与念头、近期在推进筹备的事，以及提醒自己坚持或留神的事；"
        "会出现在接下来每轮上下文的「你此刻仍挂在心里的事」里，独立于定时提醒和长期资料。"
        "action='hold'记下新条目 / 'revise'改写 / 'reinforce'继续留着 / 'snooze'暂放到指定时间 / 'release'事了放下。"
    )
    flash_description = "心头留念——记下、改写、延续、暂放或放下这段时间放在心上的牵挂、念头或自我提醒"

    parameters_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["hold", "revise", "reinforce", "snooze", "release"],
                "description": "操作：hold记下新挂念，revise改写，reinforce继续留着，snooze暂放，release事了放下",
            },
            "content": {
                "type": "string",
                "description": "想在这段时间留在心上的一句话（牵挂、近期念头、筹备中的事或对自己的提醒）；hold/revise时使用",
            },
            "loop_id": {
                "type": "string",
                "description": "已有挂念的原句（不含“结束/修改”等动作词）或挂念编号；revise/reinforce/snooze/release时使用",
            },
            "wake_at": {
                "type": "string",
                "description": "再次浮现到心头的ISO日期时间；snooze时使用",
            },
        },
        "required": ["action"],
    }

    @property
    def input_schema(self) -> Dict[str, Any]:
        return self.parameters_schema

    def get_user_facing_description(self, **kwargs) -> str:
        return {
            "hold": "正在留住这个念头...",
            "revise": "正在整理这个念头...",
            "reinforce": "正在继续留住这个念头...",
            "snooze": "正在暂时放下这个念头...",
            "release": "正在放下这个念头...",
        }.get(kwargs.get("action", ""), "正在整理心里的挂念...")

    async def execute(self, **kwargs) -> ToolResult:
        from open_loops import get_open_loop_store

        action = kwargs.get("action", "")
        store = get_open_loop_store()
        try:
            if action != "hold":
                reference = kwargs.get("loop_id", "")
                if (
                    action in {"release", "reinforce", "snooze"}
                    and not str(reference or "").strip()
                    and str(kwargs.get("content") or "").strip()
                ):
                    reference = kwargs["content"]
                kwargs["loop_id"] = store.resolve_reference(reference)
            if action == "hold":
                item = store.hold(kwargs.get("content", ""))
                text = f"已记下挂念：{item['content']}"
            elif action == "revise":
                item = store.revise(kwargs.get("loop_id", ""), kwargs.get("content", ""))
                if not item:
                    raise ValueError("未找到要改写的挂念")
                text = f"已更新挂念：{item['content']}"
            elif action == "snooze":
                item = store.snooze(kwargs.get("loop_id", ""), kwargs.get("wake_at", ""))
                if not item:
                    raise ValueError("未找到可暂放的挂念")
                text = f"已暂放挂念至 {item['wake_at']}：{item['content']}"
            elif action == "reinforce":
                item = store.reinforce(kwargs.get("loop_id", ""))
                if not item:
                    raise ValueError("未找到可继续留着的挂念")
                text = f"已继续留着挂念：{item['content']}"
            elif action == "release":
                item = store.release(kwargs.get("loop_id", ""))
                if not item:
                    raise ValueError("未找到可放下的挂念")
                text = f"已放下挂念：{item['content']}"
            else:
                raise ValueError(f"未知操作: {action}")
            return ToolResult(
                status=ToolStatus.SUCCESS,
                content=text,
                extra_data={'open_loop_receipt': {
                    'action': action, 'content': item.get('content', ''),
                    'wake_at': item.get('wake_at', ''),
                }},
                delivery="ui_only",
            )
        except Exception as exc:
            return ToolResult(
                status=ToolStatus.ERROR,
                content="",
                error=str(exc),
                delivery="ui_only",
            )
