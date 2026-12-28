import { createPortal } from 'react-dom';
import { confirmDialog } from './ConfirmDialog';
import CalendarGrid from '../Calendar';
import PeriodManager from './PeriodManager';
import { TaskItemRow } from './TaskItemRow';
import { useMusicDialog } from './music/useMusicDialog';
import type { useCalendar } from '../hooks/useCalendar';
import './CalendarPanel.css';

export type CalendarPanelModel = Pick<
  ReturnType<typeof useCalendar>,
  | 'calendarViewMonth'
  | 'eventsByDay'
  | 'memorials'
  | 'handleCalendarMonthChange'
  | 'handleCalendarDateClick'
  | 'handlePeriodDrag'
  | 'deleteCalendarEvent'
  | 'handleCreatePeriodDay'
  | 'periodSummary'
  | 'periodSummaryLoading'
  | 'periodSummaryError'
  | 'periodSaving'
  | 'savePeriodRange'
  | 'removePeriodRange'
  | 'showEventForm'
  | 'selectedDateStr'
  | 'newEventForm'
  | 'setNewEventForm'
  | 'setShowEventForm'
  | 'createCalendarEvent'
  | 'showNewTaskForm'
  | 'setShowNewTaskForm'
  | 'tasks'
  | 'taskTab'
  | 'setTaskTab'
  | 'taskPage'
  | 'checkupPage'
  | 'setTaskPage'
  | 'setCheckupPage'
  | 'expandedTasks'
  | 'setExpandedTasks'
  | 'toggleTaskActive'
  | 'deleteTask'
  | 'skipTaskOnce'
  | 'newTaskForm'
  | 'setNewTaskForm'
  | 'createTask'
>;

// 日程管理弹窗（日历 + 周期记录 + 定时提醒/自动任务）。状态仍由 App 调一次 useCalendar() 传入。
function CalendarPanel({
  calendar,
  onClose,
  dark = false,
}: {
  calendar: CalendarPanelModel;
  onClose: () => void;
  dark?: boolean;
}) {
  const dialog = useMusicDialog(onClose);
  const {
    calendarViewMonth, eventsByDay, memorials,
    handleCalendarMonthChange, handleCalendarDateClick, handlePeriodDrag,
    deleteCalendarEvent, handleCreatePeriodDay,
    periodSummary, periodSummaryLoading, periodSummaryError, periodSaving,
    savePeriodRange, removePeriodRange,
    showEventForm, selectedDateStr, newEventForm, setNewEventForm, setShowEventForm, createCalendarEvent,
    showNewTaskForm, setShowNewTaskForm,
    tasks, taskTab, setTaskTab, taskPage, checkupPage, setTaskPage, setCheckupPage,
    expandedTasks, setExpandedTasks, toggleTaskActive, deleteTask, skipTaskOnce,
    newTaskForm, setNewTaskForm, createTask,
  } = calendar;

  const monthEventCount = Object.values(eventsByDay).reduce((sum, items) => sum + items.length, 0);
  const activeTaskCount = tasks.filter(task => task.is_active).length;
  const resolvedDark = dark || (typeof document !== 'undefined' && Boolean(document.querySelector('.app.night-mode')));

  const checkupTasksCount = tasks.filter(t => t.task_type === 'inconsistency' || t.task_type === 'self_task').length;
  const effectiveTaskTab = taskTab === 'checkup' && checkupTasksCount === 0 ? 'regular' : taskTab;
  const tabTasks = tasks.filter(t =>
    effectiveTaskTab === 'checkup'
      ? (t.task_type === 'inconsistency' || t.task_type === 'self_task')
      : (t.task_type !== 'inconsistency' && t.task_type !== 'self_task'),
  );
  const PAGE = 5;
  const totalPages = Math.max(1, Math.ceil(tabTasks.length / PAGE));
  const isCheckupTab = effectiveTaskTab === 'checkup';
  const page = isCheckupTab ? checkupPage : taskPage;
  const setPage = isCheckupTab ? setCheckupPage : setTaskPage;
  const currentPage = Math.min(page, totalPages - 1);
  const pageTasks = tabTasks.slice(currentPage * PAGE, (currentPage + 1) * PAGE);
  const activeInTabCount = tabTasks.filter(t => t.is_active).length;

  return createPortal(
    <div
      className={`cal-backdrop${resolvedDark ? ' calendar-dark' : ''}`}
      onMouseDown={event => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section ref={dialog} className="cal-dialog" role="dialog" aria-modal="true" aria-label="日程管理">
        <header className="cal-header">
          <div className="cal-header-title">
            <small className="cal-eyebrow">SCHEDULE · CALENDAR &amp; REMINDERS</small>
            <div className="cal-title-row">
              <h2>日程管理</h2>
              <span className="cal-stat-pill">本月 {monthEventCount} 项标记</span>
              <span className="cal-stat-pill violet">{activeTaskCount} 条活跃提醒</span>
              <button
                type="button"
                className="cal-stat-pill rose cal-stat-btn"
                onClick={() => {
                  setShowNewTaskForm(false);
                  setTaskTab('memorials');
                }}
              >
                {memorials.length} 个纪念日
              </button>
            </div>
          </div>
          <div className="cal-header-actions">
            <button
              type="button"
              className={`cal-new-btn${showNewTaskForm ? ' ghost' : ''}`}
              onClick={() => setShowNewTaskForm(!showNewTaskForm)}
            >
              {showNewTaskForm ? '‹ 返回列表' : '+ 新建提醒'}
            </button>
            <button type="button" className="cal-close" onClick={onClose} aria-label="关闭日程管理">×</button>
          </div>
        </header>

        <div className="cal-body">
          <div className="cal-pane-left">
            <div className="cal-card cal-calendar-card">
              <CalendarGrid
                year={calendarViewMonth.getFullYear()}
                month={calendarViewMonth.getMonth() + 1}
                eventsByDay={eventsByDay}
                onMonthChange={handleCalendarMonthChange}
                onDateClick={handleCalendarDateClick}
                onPeriodDrag={handlePeriodDrag}
                onDeleteEvent={deleteCalendarEvent}
                onCreatePeriodDay={handleCreatePeriodDay}
              />
              <div className="cal-legend">
                <div className="cal-legend-dots">
                  <span className="cal-legend-item"><span className="cal-legend-dot memorial" />纪念日</span>
                  <span className="cal-legend-item"><span className="cal-legend-dot festival" />节日</span>
                  <span className="cal-legend-item"><span className="cal-legend-dot solar-term" />节气</span>
                  <span className="cal-legend-item"><span className="cal-legend-dot period" />生理期</span>
                  <span className="cal-legend-item"><span className="cal-legend-dot rest" />休息日</span>
                </div>
                <span>点击新建 · 右键标记</span>
              </div>
            </div>

            <PeriodManager
              summary={periodSummary}
              loading={periodSummaryLoading}
              error={periodSummaryError}
              saving={periodSaving}
              onSaveRange={savePeriodRange}
              onRemoveRange={removePeriodRange}
            />
          </div>

          <div className="cal-pane-right">
            {!showNewTaskForm ? (
              <>
                <div className="cal-task-tabs" role="tablist" aria-label="日程任务与纪念日分组">
                  {(['regular', 'checkup', 'memorials'] as const).map(tab => {
                    const count =
                      tab === 'memorials'
                        ? memorials.length
                        : tab === 'checkup'
                        ? checkupTasksCount
                        : tasks.length - checkupTasksCount;
                    if (tab === 'checkup' && count === 0) return null;
                    const label =
                      tab === 'regular' ? '日程提醒' : tab === 'checkup' ? '自动任务' : '纪念日';
                    return (
                      <button
                        key={tab}
                        type="button"
                        role="tab"
                        aria-selected={effectiveTaskTab === tab}
                        className={`cal-task-tab${effectiveTaskTab === tab ? ' active' : ''}`}
                        onClick={() => setTaskTab(tab)}
                      >
                        <span>{label}</span>
                        <span className="cal-task-tab-badge">{count}</span>
                      </button>
                    );
                  })}
                </div>

                {effectiveTaskTab === 'memorials' ? (
                  memorials.length === 0 ? (
                    <div className="cal-empty-card">
                      <strong>暂无生效纪念日</strong>
                      <p>点击左侧日历任意日期，或让 AI 在对话里记下特别的日子。</p>
                    </div>
                  ) : (
                    <div className="cal-memorial-list">
                      {memorials.map(ev => {
                        const mmDd = ev.date_string.length >= 10 ? ev.date_string.slice(5) : ev.date_string;
                        const monthNum = parseInt(mmDd.split('-')[0] || '0', 10);
                        const originYear = ev.created_at && /^\d{4}/.test(ev.created_at) ? ev.created_at.slice(0, 4) : '';
                        return (
                          <div key={ev.id} className="cal-memorial-card">
                            <div className="cal-memorial-date">{mmDd}</div>
                            <div className="cal-memorial-main">
                              <div className="cal-memorial-title-row">
                                <strong>{ev.title}</strong>
                                <span className={`cal-memorial-creator ${ev.creator === 'AI' ? 'by-k' : 'by-user'}`}>
                                  {ev.creator === 'AI' ? 'AI创建' : '人类伙伴创建'}
                                </span>
                                {ev.emotion && <span className="cal-memorial-emotion">{ev.emotion}</span>}
                                {originYear && <span className="cal-memorial-year">记于 {originYear}</span>}
                              </div>
                              {ev.description && <p className="cal-memorial-desc">{ev.description}</p>}
                            </div>
                            <div className="cal-memorial-actions">
                              {monthNum >= 1 && monthNum <= 12 && (
                                <button
                                  type="button"
                                  className="cal-memorial-jump"
                                  onClick={() => handleCalendarMonthChange(calendarViewMonth.getFullYear(), monthNum)}
                                  title="跳转日历到该月"
                                >
                                  看该月
                                </button>
                              )}
                              <button
                                type="button"
                                className="cal-memorial-del"
                                onClick={async () => {
                                  if (await confirmDialog({ title: '删除纪念日', message: `确定要删除纪念日「${ev.title}」吗？`, confirmText: '删除', danger: true })) {
                                    void deleteCalendarEvent(ev.id);
                                  }
                                }}
                                title="删除该纪念日"
                              >
                                删除
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )
                ) : tabTasks.length === 0 ? (
                  <div className="cal-empty-card">
                    <strong>暂无定时任务</strong>
                    <p>AI 可以在对话中记下约定，也可以点击下方按钮手动添加。</p>
                    <button type="button" className="cal-btn-submit" onClick={() => setShowNewTaskForm(true)}>
                      + 新建定时任务
                    </button>
                  </div>
                ) : (
                  <>
                    <div className="cal-task-list">
                      {pageTasks.map(task => (
                        <TaskItemRow
                          key={task.id}
                          task={task}
                          onToggle={toggleTaskActive}
                          onDelete={deleteTask}
                          onSkipOnce={skipTaskOnce}
                          isCheckup={effectiveTaskTab === 'checkup'}
                          isExpanded={expandedTasks.has(task.id)}
                          onToggleExpand={() => setExpandedTasks(prev => {
                            const next = new Set(prev);
                            if (next.has(task.id)) next.delete(task.id);
                            else next.add(task.id);
                            return next;
                          })}
                        />
                      ))}
                    </div>

                    <div className="cal-pagination">
                      <button
                        type="button"
                        disabled={currentPage === 0}
                        onClick={() => setPage(Math.max(0, currentPage - 1))}
                      >
                        上一页
                      </button>
                      <span>{currentPage + 1} / {totalPages} 页 · 共 {tabTasks.length} 条（{activeInTabCount} 活跃）</span>
                      <button
                        type="button"
                        disabled={currentPage >= totalPages - 1}
                        onClick={() => setPage(Math.min(totalPages - 1, currentPage + 1))}
                      >
                        下一页
                      </button>
                    </div>
                  </>
                )}
              </>
            ) : (
              <div className="cal-form-card">
                <div className="cal-form-head">
                  <h4>新建定时任务</h4>
                </div>

                <label className="cal-field">
                  标题
                  <input
                    type="text"
                    value={newTaskForm.title}
                    onChange={e => setNewTaskForm(prev => ({ ...prev, title: e.target.value }))}
                    placeholder="如：提醒人类伙伴早点休息"
                  />
                </label>

                <div className="cal-form-row-2">
                  <label className="cal-field">
                    触发方式
                    <select
                      value={newTaskForm.trigger_type}
                      onChange={e => setNewTaskForm(prev => ({ ...prev, trigger_type: e.target.value as 'cron' | 'datetime' }))}
                    >
                      <option value="datetime">一次性时间</option>
                      <option value="cron">周期任务 (Cron)</option>
                    </select>
                  </label>
                  {newTaskForm.trigger_type === 'datetime' ? (
                    <label className="cal-field">
                      触发时间
                      <input
                        type="datetime-local"
                        value={newTaskForm.trigger_config.datetime || ''}
                        onChange={e => setNewTaskForm(prev => ({ ...prev, trigger_config: { datetime: e.target.value } }))}
                      />
                    </label>
                  ) : (
                    <label className="cal-field">
                      Cron 表达式
                      <input
                        type="text"
                        value={newTaskForm.trigger_config.cron || ''}
                        onChange={e => setNewTaskForm(prev => ({ ...prev, trigger_config: { cron: e.target.value } }))}
                        placeholder="0 23 * * *（每晚 23 点）"
                      />
                    </label>
                  )}
                </div>

                <div className="cal-field">
                  <span>通知方式</span>
                  <div className="cal-notify-pills">
                    <label className={`cal-notify-chip${newTaskForm.notify_method.includes('popup') ? ' selected' : ''}`}>
                      <input
                        type="checkbox"
                        checked={newTaskForm.notify_method.includes('popup')}
                        onChange={e => {
                          const methods = e.target.checked
                            ? [...newTaskForm.notify_method, 'popup']
                            : newTaskForm.notify_method.filter(m => m !== 'popup');
                          setNewTaskForm(prev => ({ ...prev, notify_method: methods }));
                        }}
                      />
                      桌面弹窗
                    </label>
                    <label className={`cal-notify-chip${newTaskForm.notify_method.includes('message') ? ' selected' : ''}`}>
                      <input
                        type="checkbox"
                        checked={newTaskForm.notify_method.includes('message')}
                        onChange={e => {
                          const methods = e.target.checked
                            ? [...newTaskForm.notify_method, 'message']
                            : newTaskForm.notify_method.filter(m => m !== 'message');
                          setNewTaskForm(prev => ({ ...prev, notify_method: methods }));
                        }}
                      />
                      聊天消息
                    </label>
                    <label className={`cal-notify-chip${newTaskForm.alarm_enabled ? ' selected' : ''}`}>
                      <input
                        type="checkbox"
                        checked={newTaskForm.alarm_enabled}
                        onChange={e => setNewTaskForm(prev => ({ ...prev, alarm_enabled: e.target.checked }))}
                      />
                      手机闹钟
                    </label>
                  </div>
                  {newTaskForm.alarm_enabled && (
                    <span className="cal-field-hint">到点响铃；按掉后 5 分钟仍未回复，AI 会再轻声提醒一次</span>
                  )}
                </div>

                <label className="cal-field">
                  提醒原因
                  <textarea
                    value={newTaskForm.reason}
                    onChange={e => setNewTaskForm(prev => ({ ...prev, reason: e.target.value }))}
                    placeholder="为什么设置这个提醒，如：人类伙伴最近容易忙过头忘休息"
                    rows={2}
                  />
                </label>

                <label className="cal-field">
                  AI 消息上下文
                  <textarea
                    value={newTaskForm.ai_context}
                    onChange={e => setNewTaskForm(prev => ({ ...prev, ai_context: e.target.value }))}
                    placeholder="触发时希望 AI 用怎样的语气与人类伙伴说话"
                    rows={2}
                  />
                </label>

                <label className="cal-field">
                  补充描述 / 预设消息
                  <textarea
                    value={newTaskForm.message_content}
                    onChange={e => setNewTaskForm(prev => ({ ...prev, message_content: e.target.value }))}
                    placeholder="可选：触发时附带的固定提示文本"
                    rows={2}
                  />
                </label>

                <div className="cal-form-actions">
                  <button type="button" className="cal-btn-cancel" onClick={() => setShowNewTaskForm(false)}>
                    取消
                  </button>
                  <button
                    type="button"
                    className="cal-btn-submit"
                    onClick={createTask}
                    disabled={!newTaskForm.title.trim()}
                  >
                    创建提醒
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>

        {showEventForm && (
          <div className="cal-event-overlay">
            <div className="cal-form-card">
              <div className="cal-form-head">
                <h4>{selectedDateStr} · 新建日历标记</h4>
                <button type="button" className="cal-close" onClick={() => setShowEventForm(false)} aria-label="取消新建事件">×</button>
              </div>
              <label className="cal-field">
                标题
                <input
                  type="text"
                  value={newEventForm.title}
                  onChange={e => setNewEventForm(prev => ({ ...prev, title: e.target.value }))}
                  placeholder="事件标题"
                />
              </label>
              <label className="cal-field">
                备注
                <textarea
                  value={newEventForm.description}
                  onChange={e => setNewEventForm(prev => ({ ...prev, description: e.target.value }))}
                  placeholder="备注（可选）"
                  rows={2}
                />
              </label>
              <div className="cal-form-row-2">
                <label className="cal-field">
                  类型
                  <select
                    value={newEventForm.event_type}
                    onChange={e => setNewEventForm(prev => ({ ...prev, event_type: e.target.value as 'memorial' | 'period' }))}
                  >
                    <option value="memorial">纪念日</option>
                    <option value="period">生理期（单日）</option>
                  </select>
                </label>
                <label className="cal-field">
                  创建人
                  <select
                    value={newEventForm.creator}
                    onChange={e => setNewEventForm(prev => ({ ...prev, creator: e.target.value as 'AI' | '人类伙伴' }))}
                  >
                    <option value="AI">AI</option>
                    <option value="人类伙伴">人类伙伴</option>
                  </select>
                </label>
              </div>
              <div className="cal-form-actions">
                <button type="button" className="cal-btn-cancel" onClick={() => setShowEventForm(false)}>取消</button>
                <button type="button" className="cal-btn-submit" onClick={createCalendarEvent} disabled={!newEventForm.title.trim()}>创建标记</button>
              </div>
            </div>
          </div>
        )}
      </section>
    </div>,
    document.body,
  );
}

export default CalendarPanel;
