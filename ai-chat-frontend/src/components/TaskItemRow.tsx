/** 单条任务行卡片（折叠式） */
import { cronToChinese } from '../utils';
import type { TaskItem } from '../types';

export function TaskItemRow({ task, onToggle, onDelete, onSkipOnce, isCheckup, isExpanded, onToggleExpand }: {
  task: TaskItem; onToggle: (t: TaskItem) => void | Promise<void>; onDelete: (id: string) => void | Promise<void>;
  onSkipOnce?: (id: string) => void | Promise<void>; isCheckup?: boolean;
  isExpanded: boolean; onToggleExpand: () => void;
}) {
  const isSelfTask = task.task_type === 'self_task';
  const isInconsistency = task.task_type === 'inconsistency';
  const glyph = isSelfTask ? '⚙' : isInconsistency ? '◎' : task.created_by === 'ai' ? '✦' : '◇';
  const scheduleSummary = task.trigger_type === 'cron'
    ? cronToChinese(task.trigger_config.cron || '')
    : (task.trigger_config.datetime ? task.trigger_config.datetime.replace('T', ' ').slice(0, 16) : '待定时');

  return (
    <div className={`task-item${!task.is_active ? ' task-inactive' : ''}${isCheckup ? ' task-checkup' : ''}`}>
      <button
        type="button"
        className="task-item-bar"
        aria-expanded={isExpanded}
        onClick={onToggleExpand}
      >
        <span className="cal-task-glyph" aria-hidden="true">{glyph}</span>
        <span className="cal-task-copy">
          <span className="task-item-bar-title">{task.title}</span>
          <span className="cal-task-bar-sub">
            {scheduleSummary} · {task.created_by === 'ai' ? 'AI 创建' : '人类伙伴创建'}
          </span>
        </span>
        {task.is_ai_generated && <span className="task-ai-badge">AI</span>}
        {!task.is_active && <span className="task-item-bar-inactive">已停用</span>}
        <span className={`cal-task-chevron${isExpanded ? ' open' : ''}`} aria-hidden="true">›</span>
      </button>

      {isExpanded && (
        <div className="task-item-detail">
          {task.reason && <div className="task-reason">原因：{task.reason}</div>}
          {task.execution_prompt && <div className="task-ai-context">上下文：{task.execution_prompt}</div>}
          <div className="task-meta">
            <span className="task-trigger">
              {task.trigger_type === 'cron'
                ? `周期 · ${cronToChinese(task.trigger_config.cron || '')}`
                : `时间 · ${task.trigger_config.datetime || '-'}`}
            </span>
            {!isCheckup && (
              <span className="task-method">
                {task.notify_method.map(m => (m === 'popup' ? '弹窗' : '消息')).join(' / ')}
                {task.alarm_enabled ? ' · 闹钟' : ''}
              </span>
            )}
            {isSelfTask && task.tool_name && <span className="task-checkup-tool" title="将调用的工具">{task.tool_name}</span>}
            {isInconsistency && <span className="task-checkup-tool" title="系统查岗">查岗守护</span>}
            <span className="task-creator">{task.created_by === 'ai' ? 'AI 创建' : '人类伙伴创建'}</span>
          </div>
          {task.last_triggered_at && !isSelfTask && (
            <div className="task-last-triggered">上次触发：{new Date(task.last_triggered_at).toLocaleString()}</div>
          )}
          {task.trigger_type === 'cron' && task.skip_occurrence && task.is_active && (
            <div className="task-last-triggered">
              已跳过下一次：{new Date(task.skip_occurrence).toLocaleString()}（之后照常）
            </div>
          )}
          <div className="task-item-actions">
            {task.trigger_type === 'cron' && (
              <label className="task-toggle-label">
                <input type="checkbox" checked={task.is_active} onChange={() => onToggle(task)} />
                <span>{task.is_active ? '已启用' : '已停用'}</span>
              </label>
            )}
            <div className="cal-task-action-btns">
              {task.trigger_type === 'cron' && task.is_active && onSkipOnce && (
                <button
                  type="button"
                  className="task-skip-btn"
                  onClick={(e) => { e.stopPropagation(); onSkipOnce(task.id); }}
                  title="只跳过下一次触发，任务保留，之后照常提醒"
                >
                  跳过下一次
                </button>
              )}
              <button
                type="button"
                className="task-delete-btn"
                onClick={(e) => { e.stopPropagation(); onDelete(task.id); }}
                title={isSelfTask ? '取消自动任务' : '删除'}
              >
                删除
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
