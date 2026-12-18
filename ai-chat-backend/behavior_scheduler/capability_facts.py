"""Factual, read-only projection of the already initialized body registry.

Registration is not availability, an execution receipt, or a grant to another
channel. Parameters, instructions, handlers and configuration stay private.
"""
from collections.abc import Mapping


async def build_lounge_body_facts() -> str:
    from .scheduler import get_global_scheduler

    try:
        scheduler = await get_global_scheduler()
    except RuntimeError:
        registry = None
    else:
        registry = getattr(scheduler, "tools", None)
    if isinstance(registry, Mapping):
        names = sorted(name for name, tool in tuple(registry.items())
                       if isinstance(name, str) and name.isidentifier()
                       and getattr(tool, "visible_to_pro", True))
        snapshot = ("主聊天调度器当前已注册的公开能力名称："
                    + ("、".join(names) if names else "本次快照没有公开条目") + "。")
    else:
        snapshot = "本次未取得主聊天调度器的能力注册快照，当前注册情况未知。"
    return ("[当前身体能力事实]\n来源：本机已初始化的主聊天运行注册表；"
            "时效：本次上下文构建时读取。\n" + snapshot
            + "\n注册表记录接口已接入；它不是设备在线状态、执行成功回执，"
              "也不能确定过去某项开发任务的完成日期。"
              "当前会客与留言板生成通道只有交流输出，没有这些能力的工具执行通道。")
