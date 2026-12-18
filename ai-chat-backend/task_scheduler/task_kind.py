"""Shared compatibility classification for scheduled checkup execution/lifecycle."""
from .models import ScheduledTask


def is_checkup_task(task: ScheduledTask) -> bool:
    """Preserve the existing executor's checkup classification."""
    material = " ".join((task.title or "", task.execution_prompt or "", task.description or "", task.tool_name or "")).lower()
    return any(word in material for word in ("查岗", "检查状态", "看看人类伙伴", "睡了没", "在干嘛", "checkup"))
