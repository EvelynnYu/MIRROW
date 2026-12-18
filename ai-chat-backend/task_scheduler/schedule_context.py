"""Current schedules: one factual, read-only projection for every AI entrance."""
from datetime import datetime

from .reminder_presentation import LOCAL_TIMEZONE, local_datetime, schedule_label


def render_tasks(tasks, *, now=None):
    now = now or datetime.now(LOCAL_TIMEZONE)
    now = now.astimezone(LOCAL_TIMEZONE) if now.tzinfo else now.replace(tzinfo=LOCAL_TIMEZONE)
    rows = sorted(tasks, key=lambda t: (t.trigger_type != 'datetime',
                  str((t.trigger_config or {}).get('datetime') or t.created_at), t.id))
    lines = [f'当前查岗与提醒排期（{now:%Y-%m-%d %H:%M}）：']
    if not rows:
        return '\n'.join(lines + ['当前没有活跃的定时任务。'])
    autonomous = sum(t.task_type == 'self_task' for t in rows)
    lines.append(f'共 {len(rows)} 项；自主任务（含查岗）{autonomous} 项，其他提醒 {len(rows)-autonomous} 项。')
    for task in rows:
        kind = '自主任务（含查岗）' if task.task_type == 'self_task' else '提醒'
        when = schedule_label({'trigger_type': task.trigger_type, 'trigger_config': task.trigger_config})
        status = '进行中'
        if task.trigger_type == 'datetime':
            at = local_datetime((task.trigger_config or {}).get('datetime'))
            last = local_datetime(task.last_triggered_at)
            if not at:
                status = '缺少有效触发时间'
            elif last and last.replace(tzinfo=LOCAL_TIMEZONE) >= at.replace(tzinfo=LOCAL_TIMEZONE):
                status = '已触发，任务库仍登记活跃；执行是否结束另见回执'
            elif at and at.replace(tzinfo=LOCAL_TIMEZONE) < now:
                status = '计划时间已过，任务库仍登记活跃'
        skip_at = getattr(task, 'skip_occurrence', '') or ''
        if skip_at and task.trigger_type == 'cron':
            try:
                skip_pretty = datetime.strptime(skip_at, '%Y-%m-%dT%H:%M').strftime('%Y-%m-%d %H:%M')
            except ValueError:
                skip_pretty = skip_at
            status += f'；{skip_pretty} 那一次已按"取消一次"跳过，之后照常'
        lines.append(f'- 任务编号：{task.id}｜{kind}｜{task.title}\n  {when}；{status}')
        goal = task.reason or task.description
        if goal:
            lines.append(f'  当时缘由：{goal}')
        if getattr(task, 'notify_method', None):
            from behavior_scheduler.receipt_text import notification_methods
            lines.append('  提醒方式：' + notification_methods(task.notify_method))
        if task.alarm_enabled:
            lines.append('  手机原生响铃已开启')
    return '\n'.join(lines)


def current_schedule_context():
    from .database import list_tasks
    try:
        return render_tasks(list_tasks(include_inactive=False))
    except Exception:
        return '当前查岗与提醒排期：暂时不可读取。'
