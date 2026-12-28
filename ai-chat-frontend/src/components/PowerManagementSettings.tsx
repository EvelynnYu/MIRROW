import { useCallback, useEffect, useState } from 'react';
import { getApiBase } from '../config';
import './PowerManagementSettings.css';

const USER_LABEL = (import.meta.env.VITE_USER_NAME || '').trim() || '人类伙伴';
const AI_LABEL = (import.meta.env.VITE_AI_NAME || '').trim() || 'AI';

interface PowerPolicy {
  enabled: boolean;
  window_start: string;
  window_end: string;
  sleep_mode: 'sleep' | 'hibernate';
  alarm_lead_minutes: number;
  periodic_reboot_enabled: boolean;
  periodic_reboot_days: number;
  overdue_reboot_idle_seconds?: number;
  last_real_reboot_at: string | null;
  safety_idle_seconds: number;
  wake_grace_minutes: number;
  wake_task_name: string;
  max_defer_minutes: number;
  default_sleep_time: string | null;
  default_wake_time: string | null;
}

interface PowerPlan {
  plan_id: string;
  window_key: string;
  status: string;
  sleep_at: string;
  requested_wake_at: string | null;
  effective_wake_at: string | null;
  wake_override_reason: string;
  wake_override_alarm_title: string;
  wake_override_alarm_at: string | null;
  note: string;
  source: string;
  defer_reason: string;
  deferred_until: string | null;
}

interface SleepSessionRecord {
  session_id: string;
  plan_id: string;
  window_key: string;
  sleep_mode: string;
  slept_at: string;
  requested_wake_at: string | null;
  effective_wake_at: string | null;
  actual_woke_at: string | null;
  wake_reason: string;
  wake_detail: string;
  alarm_title: string;
  alarm_at: string | null;
  notified: boolean;
  reboot_triggered: boolean;
  in_managed_window_on_wake: boolean;
}

interface UpcomingAlarm {
  alarm_id: string;
  title: string;
  trigger_at: string;
  kind: string;
  hard_alarm: boolean;
}

interface Readiness {
  platform?: string;
  supports_s3_sleep?: boolean;
  supports_s4_hibernate?: boolean;
  hybrid_sleep_enabled?: boolean | null;
  rtc_wake_policy?: string;
  unattended_sleep_timeout_seconds?: number | null;
  no_lock_screen?: boolean;
  auto_admin_logon?: boolean;
  system_boot_time?: string | null;
}

interface PowerStatusResponse {
  now: string;
  policy: PowerPolicy;
  in_managed_window: boolean;
  window_key: string;
  window_start: string;
  window_end: string;
  active_plan: PowerPlan | null;
  latest_session: SleepSessionRecord | null;
  upcoming_alarms: UpcomingAlarm[];
  system_boot_time: string | null;
  readiness?: Readiness;
}

const WAKE_REASON_LABELS: Record<string, string> = {
  scheduled: '按点自动醒来',
  alarm_early_wake: '闹钟提前叫醒',
  manual_early_wake: `${USER_LABEL}提前开机`,
  manual_no_wake_time: '手动开机（未设起床）',
  spurious_hardware_wake: '硬件杂波误唤醒',
  overdue_idle_reboot: '超期空闲自动重启',
  unexpected_resume: '意外恢复',
};

const PLAN_STATUS_LABELS: Record<string, string> = {
  scheduled: '已登记待休息',
  sleeping: '正在休息中',
  completed: '已完成',
  cancelled: '已取消',
  interrupted: '已提前结束',
  declined: '本次暂不睡',
};

function fmtTime(raw: string | null | undefined): string {
  if (!raw) return '未设置';
  const normalized = raw.replace('T', ' ');
  return normalized.length >= 16 ? normalized.slice(0, 16) : normalized;
}

export default function PowerManagementSettings() {
  const [status, setStatus] = useState<PowerStatusResponse | null>(null);
  const [draft, setDraft] = useState<PowerPolicy | null>(null);
  const [history, setHistory] = useState<SleepSessionRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [acting, setActing] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const loadAll = useCallback(async () => {
    setError('');
    try {
      const [statusRes, histRes] = await Promise.all([
        fetch(`${getApiBase()}/api/power-management/status`, { cache: 'no-store' }),
        fetch(`${getApiBase()}/api/power-management/history?limit=20`, { cache: 'no-store' }),
      ]);
      if (!statusRes.ok) throw new Error(`读取状态失败 (HTTP ${statusRes.status})`);
      const statusJson = (await statusRes.json()) as PowerStatusResponse;
      setStatus(statusJson);
      setDraft(statusJson.policy);
      if (histRes.ok) {
        const histJson = (await histRes.json()) as { items?: SleepSessionRecord[] };
        setHistory(Array.isArray(histJson.items) ? histJson.items : []);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : '读取电源托管状态失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const savePolicy = async (patch?: Partial<PowerPolicy>) => {
    const target = patch ? { ...draft, ...patch } : draft;
    if (!target) return;
    setSaving(true);
    setNotice('');
    setError('');
    try {
      const res = await fetch(`${getApiBase()}/api/power-management/policy`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          enabled: target.enabled,
          window_start: target.window_start,
          window_end: target.window_end,
          sleep_mode: target.sleep_mode,
          alarm_lead_minutes: Number(target.alarm_lead_minutes),
          periodic_reboot_enabled: target.periodic_reboot_enabled,
          periodic_reboot_days: Number(target.periodic_reboot_days),
          safety_idle_seconds: Number(target.safety_idle_seconds),
          default_sleep_time: target.default_sleep_time || '',
          default_wake_time: target.default_sleep_time ? (target.default_wake_time || '') : '',
        }),
      });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.detail || `保存失败 (HTTP ${res.status})`);
      setNotice('设置已保存');
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : '保存设置失败');
    } finally {
      setSaving(false);
    }
  };

  const triggerPlanNow = async () => {
    setActing(true);
    setNotice('');
    setError('');
    try {
      const res = await fetch(`${getApiBase()}/api/power-management/trigger-plan`, { method: 'POST' });
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(data?.detail || `触发失败 (HTTP ${res.status})`);
      setNotice(
        data?.status === 'queued_after_active_activity'
          ? `${AI_LABEL} 正在漫想活动中，已排入结算后的间隔再激活电源托管规划。`
          : `已激活一次电源托管规划，等待 ${AI_LABEL} 决定睡眠与起床时间。`
      );
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : '触发规划失败');
    } finally {
      setActing(false);
    }
  };

  const cancelCurrentPlan = async () => {
    setActing(true);
    setNotice('');
    setError('');
    try {
      const res = await fetch(`${getApiBase()}/api/power-management/schedule`, { method: 'DELETE' });
      if (!res.ok) throw new Error(`取消失败 (HTTP ${res.status})`);
      setNotice('已取消当前电源睡眠计划与唤醒定时器。');
      await loadAll();
    } catch (e) {
      setError(e instanceof Error ? e.message : '取消失败');
    } finally {
      setActing(false);
    }
  };

  if (loading && !status) {
    return <section className="power-settings"><p role="status">正在读取自主电源托管状态…</p></section>;
  }

  const activePlan = status?.active_plan ?? null;
  const latestSession = status?.latest_session ?? null;
  const readiness = status?.readiness;
  const readinessWarnings: string[] = [];
  if (readiness) {
    if (typeof readiness.unattended_sleep_timeout_seconds === 'number' && readiness.unattended_sleep_timeout_seconds > 0) {
      readinessWarnings.push(`无人参与自动回睡尚未关闭（当前 ${readiness.unattended_sleep_timeout_seconds} 秒），唤醒后可能自动再次睡下`);
    }
    if (readiness.rtc_wake_policy && /disabl|关闭|禁用/i.test(readiness.rtc_wake_policy)) {
      readinessWarnings.push('RTC 唤醒定时器当前为关闭状态，按点自动醒来可能无法触发');
    }
    if (status?.policy.sleep_mode === 'sleep' && readiness.hybrid_sleep_enabled === true) {
      readinessWarnings.push('混合睡眠已开启，S3 睡眠定时唤醒在部分主板上容易受影响');
    }
  }

  return (
    <section className="power-settings">
      <div className="power-header-row">
        <div>
          <h3>自主电源托管</h3>
          <p className="help-text">
            在设定的托管时段内，{AI_LABEL} 会在漫想中自主决定何时让电脑睡眠/休眠、何时自动醒来（也可以留空由{USER_LABEL}手动开机），并与闹钟及哨兵苏醒联动。
          </p>
        </div>
        <button type="button" className="btn-secondary" onClick={() => void loadAll()} disabled={saving || acting}>
          刷新
        </button>
      </div>

      {error && <div className="power-banner power-banner-error" role="alert">{error}</div>}
      {notice && <div className="power-banner power-banner-ok" role="status">{notice}</div>}
      {readinessWarnings.length > 0 && (
        <div className="power-banner power-banner-warn" role="status">
          <strong>检测到本机电源配置待调整：</strong>
          <ul>
            {readinessWarnings.map((warning, idx) => <li key={idx}>{warning}</li>)}
          </ul>
          <small>详情见页底「本机电源环境（只读检测）」。</small>
        </div>
      )}

      {/* 当前状态与生效计划 */}
      <div className="settings-section power-card">
        <div className="power-card-head">
          <h4>当前托管与睡眠计划</h4>
          <span className={`power-pill ${status?.in_managed_window ? 'active' : ''}`}>
            {status?.policy.enabled
              ? (status.in_managed_window ? '托管时段进行中' : '当前在时段外')
              : '已关闭'}
          </span>
        </div>

        <div className="power-grid-meta">
          <div>
            <small>托管窗口</small>
            <strong>{status ? `${fmtTime(status.window_start)} ~ ${fmtTime(status.window_end)}` : '--'}</strong>
          </div>
          <div>
            <small>最近一次唤醒时间</small>
            <strong>{latestSession?.actual_woke_at ? fmtTime(latestSession.actual_woke_at) : '尚无记录'}</strong>
            {latestSession?.wake_reason && (
              <span className="power-sub">{WAKE_REASON_LABELS[latestSession.wake_reason] || latestSession.wake_reason}</span>
            )}
          </div>
          <div>
            <small>系统上次真启动</small>
            <strong>{fmtTime(status?.system_boot_time)}</strong>
          </div>
        </div>

        {activePlan ? (
          <div className="power-active-plan">
            <div className="power-plan-row">
              <span>计划状态：<strong>{PLAN_STATUS_LABELS[activePlan.status] || activePlan.status}</strong>{activePlan.source === 'default_schedule' ? '（每日默认休息计划）' : ''}</span>
              <span>计划睡下：<strong>{fmtTime(activePlan.sleep_at)}</strong></span>
              <span>{AI_LABEL} 设定起床：<strong>{activePlan.requested_wake_at ? fmtTime(activePlan.requested_wake_at) : '未设（手动开机）'}</strong></span>
              <span>实际系统唤醒：<strong>{activePlan.effective_wake_at ? fmtTime(activePlan.effective_wake_at) : '未设'}</strong></span>
            </div>
            {activePlan.wake_override_reason === 'alarm_early_wake' && (
              <p className="power-note">
                已按闹钟「{activePlan.wake_override_alarm_title}」（{fmtTime(activePlan.wake_override_alarm_at)}）自动提前 {status?.policy.alarm_lead_minutes ?? 5} 分钟叫醒。
              </p>
            )}
            {activePlan.defer_reason && (
              <p className="power-note">安全顺延原因：{activePlan.defer_reason}（延后至 {fmtTime(activePlan.deferred_until)}）</p>
            )}
            {activePlan.note && <p className="power-note">{AI_LABEL} 的备注：{activePlan.note}</p>}
          </div>
        ) : (
          <p className="help-text">当前没有待执行的睡眠计划。</p>
        )}

        <div className="power-actions">
          <button
            type="button"
            className="btn-primary"
            disabled={acting || !status?.policy.enabled || !status?.in_managed_window}
            onClick={() => void triggerPlanNow()}
          >
            立即请 {AI_LABEL} 规划一次
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={acting || !activePlan || activePlan.status !== 'scheduled'}
            onClick={() => void cancelCurrentPlan()}
          >
            取消当前计划
          </button>
        </div>
      </div>

      {/* 规则配置 */}
      {draft && (
        <div className="settings-section power-card">
          <h4>托管规则设置</h4>
          <label className="toggle">
            <input
              type="checkbox"
              checked={draft.enabled}
              onChange={e => {
                const next = { ...draft, enabled: e.target.checked };
                setDraft(next);
                void savePolicy({ enabled: e.target.checked });
              }}
            />
            <span className="toggle-slider"></span>
            开启自主电源托管
          </label>
          <p className="help-text">
            进入托管时段时若空闲或在漫想间隔，会立即激活一次「电源托管计划」；若正在漫想活动中，则等结算进入间隔后再激活。
          </p>

          <div className="power-form-grid">
            <label>
              <span>托管开始时间</span>
              <input
                className="setting-input"
                type="time"
                value={draft.window_start}
                onChange={e => setDraft({ ...draft, window_start: e.target.value })}
              />
            </label>
            <label>
              <span>托管结束时间（支持跨午夜）</span>
              <input
                className="setting-input"
                type="time"
                value={draft.window_end}
                onChange={e => setDraft({ ...draft, window_end: e.target.value })}
              />
            </label>
            <label>
              <span>每日默认入睡时间（可选，留空则保持原样由 {AI_LABEL} 自主规划）</span>
              <div className="power-time-row">
                <input
                  className="setting-input"
                  type="time"
                  value={draft.default_sleep_time || ''}
                  onChange={e => setDraft({ ...draft, default_sleep_time: e.target.value || null })}
                />
                {draft.default_sleep_time && (
                  <button
                    type="button"
                    className="btn-secondary power-clear-btn"
                    onClick={() => setDraft({ ...draft, default_sleep_time: null, default_wake_time: null })}
                  >
                    清空
                  </button>
                )}
              </div>
            </label>
            <label>
              <span>每日默认起床时间（可选，留空为手动开机）</span>
              <div className="power-time-row">
                <input
                  className="setting-input"
                  type="time"
                  disabled={!draft.default_sleep_time}
                  value={draft.default_wake_time || ''}
                  onChange={e => setDraft({ ...draft, default_wake_time: e.target.value || null })}
                />
                {draft.default_wake_time && (
                  <button
                    type="button"
                    className="btn-secondary power-clear-btn"
                    onClick={() => setDraft({ ...draft, default_wake_time: null })}
                  >
                    清空
                  </button>
                )}
              </div>
            </label>
            <label>
              <span>电脑休息方式</span>
              <select
                className="setting-input"
                value={draft.sleep_mode}
                onChange={e => setDraft({ ...draft, sleep_mode: e.target.value as 'sleep' | 'hibernate' })}
              >
                <option value="sleep">S3 睡眠（零写盘护 SSD，秒醒）</option>
                <option value="hibernate">S4 休眠（完全断电，防停电）</option>
              </select>
            </label>
            <label>
              <span>闹钟提前唤醒（分钟）</span>
              <input
                className="setting-input"
                type="number"
                min={0}
                max={60}
                value={draft.alarm_lead_minutes}
                onChange={e => setDraft({ ...draft, alarm_lead_minutes: Number(e.target.value) })}
              />
            </label>
            <label>
              <span>睡前键鼠空闲保护（秒）</span>
              <input
                className="setting-input"
                type="number"
                min={0}
                max={3600}
                value={draft.safety_idle_seconds}
                onChange={e => setDraft({ ...draft, safety_idle_seconds: Number(e.target.value) })}
              />
            </label>
            <label>
              <span>定期自动真重启周期（天）</span>
              <input
                className="setting-input"
                type="number"
                min={1}
                max={90}
                disabled={!draft.periodic_reboot_enabled}
                value={draft.periodic_reboot_days}
                onChange={e => setDraft({ ...draft, periodic_reboot_days: Number(e.target.value) })}
              />
            </label>
          </div>

          <label className="toggle" style={{ marginTop: '0.8rem' }}>
            <input
              type="checkbox"
              checked={draft.periodic_reboot_enabled}
              onChange={e => setDraft({ ...draft, periodic_reboot_enabled: e.target.checked })}
            />
            <span className="toggle-slider"></span>
            按点自动醒来时，每隔 {draft.periodic_reboot_days} 天执行一次真重启清理系统
          </label>
          <p className="help-text">
            只在按设定时间正常醒来时触发（不打断{USER_LABEL}提前开机或即将响铃的闹钟）；若满周期未重启，则在托管时段内连续空闲满 20 分钟且无任务/闹钟时自动补执行一次。上次记录重启：{fmtTime(draft.last_real_reboot_at)}。
          </p>

          <div className="power-actions">
            <button type="button" className="btn-primary" disabled={saving} onClick={() => void savePolicy()}>
              {saving ? '保存中…' : '保存托管规则'}
            </button>
          </div>
        </div>
      )}

      {/* 醒来记录与作息看板 */}
      <div className="settings-section power-card">
        <h4>作息与醒来记录</h4>
        <p className="help-text">展示每次实际睡下、原定起床、实际醒来时间与唤醒归因（包含 {AI_LABEL} 是否触发了哨兵提醒）。</p>
        {history.length === 0 ? (
          <p className="help-text">暂无睡眠与醒来记录。</p>
        ) : (
          <div className="power-history-list">
            {history.map(item => (
              <div className="power-history-item" key={item.session_id}>
                <div className="power-history-top">
                  <strong>{WAKE_REASON_LABELS[item.wake_reason] || item.wake_reason || '未完成'}</strong>
                  <span className="power-badge">
                    {item.sleep_mode === 'reboot' ? '定期真重启' : item.sleep_mode === 'sleep' ? 'S3 睡眠' : 'S4 休眠'}
                    {item.reboot_triggered && item.sleep_mode !== 'reboot' ? ' · 已真重启' : ''}
                    {item.notified && item.sleep_mode !== 'reboot' ? ' · 已交哨兵' : ''}
                  </span>
                </div>
                {item.sleep_mode === 'reboot' ? (
                  <div className="power-history-times">
                    <span>触发时间：{fmtTime(item.slept_at)}</span>
                    <span>重启完成：{fmtTime(item.actual_woke_at)}</span>
                    <span>状态：<strong>已触发系统重启</strong></span>
                  </div>
                ) : (
                  <div className="power-history-times">
                    <span>睡下：{fmtTime(item.slept_at)}</span>
                    <span>设定起床：{item.requested_wake_at ? fmtTime(item.requested_wake_at) : '未设置'}</span>
                    <span>实际醒来：<strong>{item.actual_woke_at ? fmtTime(item.actual_woke_at) : '睡眠中'}</strong></span>
                  </div>
                )}
                {item.alarm_title && (
                  <small className="power-sub">关联闹钟：{item.alarm_title}（{fmtTime(item.alarm_at)}）</small>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 只读本机电源环境 & MCP 开源信息 */}
      <div className="settings-section power-card">
        <h4>本机电源环境（只读检测）与独立 MCP</h4>
        {readiness ? (
          <div className="power-readiness-grid">
            <span>S3 睡眠支持：{readiness.supports_s3_sleep ? '支持' : '不支持'}</span>
            <span>S4 休眠支持：{readiness.supports_s4_hibernate ? '支持' : '不支持'}</span>
            <span>RTC 唤醒定时器：{readiness.rtc_wake_policy || '未知'}</span>
            <span>
              无人参与自动回睡：
              {readiness.unattended_sleep_timeout_seconds === null || readiness.unattended_sleep_timeout_seconds === undefined
                ? '未知'
                : readiness.unattended_sleep_timeout_seconds === 0
                  ? '已关闭（不会自动回睡）'
                  : `${readiness.unattended_sleep_timeout_seconds} 秒（建议设为 0）`}
            </span>
            <span>混合睡眠：{readiness.hybrid_sleep_enabled === null ? '未知' : readiness.hybrid_sleep_enabled ? '已开启' : '已关闭'}</span>
            <span>跳过上滑锁屏：{readiness.no_lock_screen ? '已跳过' : '未跳过'}</span>
            <span>自动登录桌面：{readiness.auto_admin_logon ? '已开启' : '未开启'}</span>
          </div>
        ) : (
          <p className="help-text">未取得环境检测信息。</p>
        )}
        <p className="help-text" style={{ marginTop: '0.6rem' }}>
          核心调度与 Windows 唤醒已解耦至根目录独立包 <code>windows_power_mcp</code>（零私有依赖，可独立作为 MCP Server 运行与开源）。
        </p>
      </div>
    </section>
  );
}
