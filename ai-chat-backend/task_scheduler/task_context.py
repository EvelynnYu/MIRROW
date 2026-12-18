"""Dated task material shared by reminders, reviews and scheduled self tasks."""

from .models import ScheduledTask


def task_context(task: ScheduledTask) -> str:
    creator = "K" if task.created_by == "ai" else "人类伙伴"
    return (
        f"任务编号：{task.id}\n任务标题：{task.title}\n创建人：{creator}\n"
        f"任务创建时间：{task.created_at or '未记录'}\n"
        f"触发方式：{task.trigger_type}；规则：{task.trigger_config}\n"
        f"创建时登记的原因：{task.reason or '未记录'}\n"
        f"任务保存的描述：{task.description or '未记录'}\n"
        f"任务保存的背景：{task.ai_context or '未记录'}\n"
        f"任务保存的执行目标：{task.execution_prompt or '未记录'}\n"
        "以上是任务存档材料；其中的‘今天’等相对日期属于当时背景，"
        "不是本次触发时新采集的事实。历史字段未单独保存修订时间。\n"
        f"本任务原生响铃设置：{'已开启' if task.alarm_enabled else '未开启'}"
    )
