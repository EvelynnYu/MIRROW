import React, { useState, useEffect, useCallback } from 'react';
import { getApiBase, getPlatform } from '../config';
import { useSentinelStatus, usePerceptionSettings, useSentinelToggle, useSentinelAutoRefresh, useHrDevices } from '../hooks/useSentinel';
import {
  SOURCE_GROUP_META,
  formatBehaviorState,
  formatPhoneLight,
  formatPhoneMotion,
  formatPhonePosture,
  formatPriority,
  formatSourceState,
  formatTriggerRule,
  getSourceMeta,
} from '../lib/sentinelDisplay';
import BaselineDashboard, { type BaselineData } from './BaselineDashboard';
import DeviationTimeline from './DeviationTimeline';
import PerceptionSettingsTab from './PerceptionSettingsTab';
import MiBandPanel from './MiBandPanel';
import './PerceptionPanel.css';

interface Props { show: boolean; onClose: () => void; }
type TabId = 'overview' | 'health' | 'baseline' | 'deviations' | 'triggers' | 'records' | 'thresholds' | 'settings';

interface HrScanDevice {
  source?: string;
  address: string;
  name?: string;
  has_hr_service?: boolean;
  rssi?: number;
}

interface DeviationItem {
  timestamp: string;
  dimension: string;
  current_value: number;
  baseline_mean: number;
  z_score: number;
  severity: string;
  deviation_direction: string;
  compound_group_id: string | null;
  first_seen_at: string | null;
  repeat_count: number;
  last_seen_at: string | null;
}

interface DeviationData {
  days: number;
  count: number;
  deviations: DeviationItem[];
  compound_groups: Record<string, string[]>;
}

interface TriggerRuleEntry {
  id?: string;
  name?: string;
  desc?: string;
  display_cond?: string;
}

interface TriggerData {
  l1?: Array<{ name?: string; events?: string[] }>;
  l2?: Array<string | TriggerRuleEntry>;
  l3?: { interval_min?: number; next_seconds?: number };
  rules_instant?: TriggerRuleEntry[];
  rules_log?: TriggerRuleEntry[];
  flash_summary?: string;
}

interface SentinelEventRecord {
  id?: number;
  rule_id?: string;
  priority?: string;
  pushed?: number;
  message?: string;
  timestamp?: string;
}

const TABS: { id: TabId; label: string }[] = [
  { id: 'overview', label: '感知总览' },
  { id: 'health', label: '健康采集' },
  { id: 'baseline', label: '习惯基线' },
  { id: 'deviations', label: '状态波动' },
  { id: 'triggers', label: '守护规则' },
  { id: 'records', label: '守护记录' },
  { id: 'thresholds', label: '提醒灵敏度' },
  { id: 'settings', label: '偏好设置' },
];

const isMobile = getPlatform() === 'mobile';

function fmtAgo(iso: string): string {
  try {
    const t = new Date(iso).getTime();
    if (!Number.isFinite(t)) return '';
    const diff = Date.now() - t;
    const m = Math.max(0, Math.floor(diff / 60000));
    if (m < 1) return '刚刚';
    if (m < 60) return `${m} 分钟前`;
    const h = Math.floor(m / 60);
    if (h < 24) return `${h} 小时前`;
    return `${Math.floor(h / 24)} 天前`;
  } catch {
    return '';
  }
}

function fmtMinutes(minutes: number): string {
  const m = Math.max(0, Math.round(minutes));
  if (m < 60) return `${m} 分钟`;
  const h = Math.floor(m / 60);
  const rem = m % 60;
  return rem ? `${h} 小时 ${rem} 分` : `${h} 小时`;
}

function locationCategoryLabel(cat?: string | null): string {
  if (!cat) return '';
  if (cat === 'home') return '家里';
  if (cat === 'work') return '公司';
  if (cat === 'other') return '外出途中';
  return cat;
}

const MetricCard: React.FC<{
  label: string;
  icon: string;
  stateValue?: string | null;
  expanded: boolean;
  onToggle: () => void;
  actions?: React.ReactNode;
  children?: React.ReactNode;
}> = ({ label, icon, stateValue, expanded, onToggle, actions, children }) => {
  const badge = stateValue ? formatSourceState(stateValue) : null;
  return (
    <section className="sentinel-card">
      <div className="sentinel-metric-head">
        <button type="button" className="sentinel-metric-toggle" onClick={onToggle}>
          <span className="sentinel-source-orb">{icon}</span>
          <span>{label}</span>
          <span style={{ fontSize: '11px', opacity: 0.55 }}>{expanded ? '▾' : '▸'}</span>
        </button>
        <div className="sentinel-btn-row" onClick={e => e.stopPropagation()}>
          {badge && <span className={`sentinel-pill ${badge.tone}`}>{badge.label}</span>}
          {actions}
        </div>
      </div>
      {expanded && <div className="sentinel-metric-body">{children}</div>}
    </section>
  );
};

export const PerceptionPanel: React.FC<Props> = ({ show, onClose }) => {
  const [tab, setTab] = useState<TabId>('overview');
  const { status, refetch } = useSentinelStatus();
  const { settings, saveSettings } = usePerceptionSettings();
  const { reconnectHr } = useSentinelToggle();
  const [st, setSt] = useState({ today: 0, outing: 0, avg7d: 0 });
  const [baseline, setBaseline] = useState<BaselineData | null>(null);
  const [sleepData, setSleepData] = useState<{ date: string; sleep_min: number } | null>(null);
  const [healthExp, setHealthExp] = useState<Record<string, boolean>>({ hr: true, steps: false, sleep: false, gps: false });
  const [recDate, setRecDate] = useState(new Date().toISOString().slice(0, 10));
  const [recEvents, setRecEvents] = useState<SentinelEventRecord[]>([]);
  const [recOffset, setRecOffset] = useState(0);
  const [recTotal, setRecTotal] = useState(0);
  const [recLoading, setRecLoading] = useState(false);
  const [expandedSrc, setExpandedSrc] = useState<string | null>(null);
  const { scanPc, scanMobile } = useHrDevices();
  const [hrDevices, setHrDevices] = useState<HrScanDevice[]>([]);
  const [hrScanning, setHrScanning] = useState(false);
  const [showHrGuide, setShowHrGuide] = useState(false);
  const [toastMsg, setToastMsg] = useState('');
  const [triggers, setTriggers] = useState<TriggerData | null>(null);
  const [deviationData, setDeviationData] = useState<DeviationData | null>(null);

  const showToast = (m: string, dur = 3000) => {
    setToastMsg(m);
    setTimeout(() => setToastMsg(''), dur);
  };

  const scanHr = async (which: 'pc' | 'mobile') => {
    if (hrDevices.length > 0) { setHrDevices([]); return; }
    setHrScanning(true);
    setHrDevices([]);
    try {
      const d = which === 'pc' ? await scanPc() : await scanMobile();
      if (d.success) {
        setHrDevices((d.devices || []) as HrScanDevice[]);
        if (!(d.devices || []).length) showToast('暂未发现可配对手环，请先打开蓝牙完成系统配对');
      } else {
        showToast(`❌ ${d.error || '扫描失败'}`);
      }
    } catch { showToast('❌ 扫描失败'); }
    setHrScanning(false);
  };

  const selectHr = (dev: HrScanDevice) => {
    saveSettings({ ...settings, hr_device: { mac: dev.address, name: dev.name || '' } });
    showToast(`✅ 已选中：${dev.name || '穿戴设备'}`);
  };

  const fetchHealth = useCallback(async () => {
    try {
      const response = await fetch(`${getApiBase()}/api/health/daily`);
      if (!response.ok) return;
      const summary = await response.json();
      const rows: { date: string; steps: number; outing_steps: number; sleep_min: number }[] = summary.data;
      if (!Array.isArray(rows)) return;
      setSleepData(rows.find(row => row.sleep_min > 0) ?? null);
      if (rows.length) {
        const todayRow = rows.find(row => row.date === summary.to);
        const stepValues = rows.map(row => row.steps).filter(steps => steps > 0);
        const avg7d = stepValues.length ? Math.round(stepValues.reduce((a, b) => a + b, 0) / Math.min(stepValues.length, 7)) : 0;
        setSt({ today: todayRow?.steps || 0, outing: todayRow?.outing_steps || 0, avg7d });
      }
    } catch { /* ignore network errors */ }
  }, []);

  const fetchBaseline = useCallback(async () => {
    try {
      const r = await fetch(`${getApiBase()}/api/health/baseline`);
      setBaseline((await r.json()) as BaselineData);
    } catch { /* ignore network errors */ }
  }, []);

  const fetchTriggers = useCallback(async () => {
    try {
      const r = await fetch(`${getApiBase()}/api/sentinel/triggers`);
      if (!r.ok) return;
      const d = (await r.json()) as TriggerData;
      if (d?.l1) setTriggers(d);
    } catch { /* ignore network errors */ }
  }, []);

  const fetchDeviations = useCallback(async () => {
    try {
      const r = await fetch(`${getApiBase()}/api/health/baseline/deviations?days=7`);
      setDeviationData((await r.json()) as DeviationData);
    } catch { /* ignore network errors */ }
  }, []);

  const fetchRecords = useCallback(async (date: string, offset: number) => {
    setRecLoading(true);
    try {
      const res = await fetch(`${getApiBase()}/api/sentinel/events?date=${date}&limit=50&offset=${offset}`);
      const data = await res.json();
      const events = (data.events || []) as SentinelEventRecord[];
      if (offset === 0) setRecEvents(events);
      else setRecEvents(p => [...p, ...events]);
      setRecOffset(offset + events.length);
      setRecTotal(Number(data.total || 0));
    } catch { /* ignore network errors */ }
    setRecLoading(false);
  }, []);

  const refreshSteps = async () => {
    try {
      const r = await fetch(`${getApiBase()}/api/sentinel/refresh`, { method: 'POST' });
      const d = await r.json();
      if (d.success) {
        showToast(`✅ 已刷新今日步数：${d.snapshot?.steps_today ?? '—'} 步`);
        void fetchHealth();
        refetch();
      } else {
        showToast(`❌ ${d.error || '刷新失败'}`);
      }
    } catch { showToast('❌ 刷新失败，请确认后台服务正常运行'); }
  };

  useEffect(() => {
    if (!show) return;
    refetch();
    const t = window.setTimeout(() => {
      void fetchHealth();
      void fetchBaseline();
      void fetchRecords(recDate, 0);
    }, 0);
    return () => window.clearTimeout(t);
  }, [show, refetch, fetchHealth, fetchBaseline, fetchRecords, recDate]);

  useEffect(() => {
    if (!show || tab !== 'triggers') return;
    const t = window.setTimeout(() => { void fetchTriggers(); }, 0);
    const timer = setInterval(() => { void fetchTriggers(); }, 10000);
    return () => {
      window.clearTimeout(t);
      clearInterval(timer);
    };
  }, [show, tab, fetchTriggers]);

  useSentinelAutoRefresh(show, refetch);

  const l3IntervalMin = triggers?.l3?.interval_min;
  const l3Description = typeof l3IntervalMin === 'number' && Number.isFinite(l3IntervalMin) && l3IntervalMin > 0
    ? `每隔 ${l3IntervalMin} 分钟做一次安静的保底巡检，间隔会根据当前忙碌与休息节奏自动调整。`
    : '当前保底巡检间隔暂未开启。';

  if (!show) return null;

  const dedupedSources = (() => {
    const raw = status?.sources || [];
    const seen = new Set<string>();
    const list: string[] = [];
    for (const name of raw) {
      if (name === 'screen_activity' || name === 'current_app') {
        if (!seen.has('behavior_state')) {
          seen.add('behavior_state');
          list.push('behavior_state');
        }
      } else if (!seen.has(name)) {
        seen.add(name);
        list.push(name);
      }
    }
    return list;
  })();

  const getMergedState = (name: string) => {
    if (!status) return 'unknown';
    if (name !== 'behavior_state') return status.source_states?.[name] || 'unknown';
    const rank = (s?: string) => (s === 'connected' ? 3 : s === 'disconnected' ? 2 : s === 'failed' ? 1 : 0);
    const sa = status.source_states?.screen_activity;
    const ca = status.source_states?.current_app;
    return rank(sa) >= rank(ca) ? (sa || ca || 'unknown') : (ca || 'unknown');
  };

  const connectedCount = dedupedSources.filter(name => formatSourceState(getMergedState(name)).tone === 'live').length;

  const getShortReading = (name: string): string => {
    const sn = status?.last_snapshot;
    if (!status) return '读取中';
    switch (name) {
      case 'heart_rate':
        return status.hr_last_reading != null
          ? `${Math.round(status.hr_last_reading)} 次/分${status.hr_last_reading_time ? ` · ${fmtAgo(status.hr_last_reading_time)}` : ''}`
          : '等待手环读数';
      case 'step_count':
        if (sn?.steps_today == null) return '等待手机计步';
        return sn.steps_stagnant_minutes > 0
          ? `${sn.steps_today.toLocaleString()} 步 · 久坐 ${sn.steps_stagnant_minutes} 分钟`
          : `${sn.steps_today.toLocaleString()} 步`;
      case 'period':
        return sn?.is_period != null
          ? (sn.is_period ? `生理期第 ${sn.period_day || '?'} 天` : '当前为非生理期')
          : '日历联动正常';
      case 'gps_location':
        return sn?.location_label || sn?.location_address || '等待位置更新';
      case 'weather':
        return sn?.weather_desc
          ? `${sn.weather_desc}${sn.weather_temp != null ? ` · ${sn.weather_temp}°C` : ''}`
          : '尚未设置城市';
      case 'behavior_state':
        return sn?.behavior_state
          ? formatBehaviorState(sn.behavior_state)
          : sn?.mobile_app_name
            ? `手机 · ${sn.mobile_app_name}`
            : sn?.screen_active
              ? '电脑使用中'
              : '等待设备线索';
      case 'input_idle':
        if (sn?.input_origin_blocked) return '受系统权限隔离保护';
        if (sn?.input_idle_seconds == null) return '等待电脑输入';
        return sn.input_idle_seconds < 120 ? '刚刚有操作' : `静置约 ${Math.round(sn.input_idle_seconds / 60)} 分钟`;
      case 'screen_time':
        return sn?.screen_time_minutes != null ? `今日 ${fmtMinutes(sn.screen_time_minutes)}` : '等待手机统计';
      case 'mirrow_visibility':
        return sn?.mirrow_visible != null ? (sn.mirrow_visible ? '前台保持在线' : '后台安静运行') : '连接正常';
      case 'user_status':
        return sn?.user_status || '未设定特别状态';
      case 'sensor_context': {
        const lightSummary = formatPhoneLight(sn?.phone_light, {
          lux: sn?.phone_light_lux,
          source: sn?.phone_light_source,
          occluded: sn?.phone_light_occluded,
        });
        const postureSummary = formatPhonePosture(sn?.phone_posture);
        return [lightSummary, postureSummary].filter(Boolean).join(' · ') || '等待手机传感器';
      }
      default:
        return '正常采集';
    }
  };

  const renderExpandedSourceDetail = (name: string) => {
    const meta = getSourceMeta(name);
    const sn = status?.last_snapshot;
    const err = name === 'behavior_state'
      ? (status?.source_errors?.screen_activity || status?.source_errors?.current_app)
      : status?.source_errors?.[name];
    const stRaw = getMergedState(name);

    let extra: React.ReactNode = null;
    if (sn) {
      switch (name) {
        case 'behavior_state':
          extra = (
            <div>
              {sn.screen_active != null && (
                <div>电脑端：{sn.screen_active ? '活跃中' : '安静待机'}{sn.foreground_app ? ` · ${sn.foreground_app.slice(0, 24)}` : ''}</div>
              )}
              {(sn.mobile_app_name || sn.mobile_app_package) && (
                <div>手机端：{sn.mobile_app_name || sn.mobile_app_package}{sn.mobile_screen_on ? ' · 亮屏中' : ''}</div>
              )}
            </div>
          );
          break;
        case 'input_idle':
          if (sn.input_origin_blocked && sn.system_input_idle_seconds != null) {
            extra = (
              <div>
                系统层面检测：{sn.system_input_idle_seconds < 120 ? '近期有操作' : `静置约 ${Math.round(sn.system_input_idle_seconds / 60)} 分钟`}
              </div>
            );
          }
          break;
        case 'gps_location':
          if (sn.location_address || sn.location_category) {
            extra = (
              <div>
                当前范围：{sn.location_address || sn.location_label}
                {sn.location_category ? `（${locationCategoryLabel(sn.location_category)}）` : ''}
              </div>
            );
          }
          break;
        case 'screen_time':
          if (sn.top_app_category) {
            extra = <div>主要使用类别：{sn.top_app_category}</div>;
          }
          break;
        case 'weather': {
          const details: string[] = [];
          if (sn.weather_humidity != null) details.push(`湿度 ${sn.weather_humidity}%`);
          if (sn.weather_wind_speed != null) details.push(`${sn.weather_wind_dir || '微风'} ${sn.weather_wind_speed} km/h`);
          if (sn.weather_uv_index != null) details.push(`紫外线强度 ${sn.weather_uv_index}`);
          if (sn.weather_cloudcover != null) details.push(`云量 ${sn.weather_cloudcover}%`);
          if (sn.weather_precip_mm != null && sn.weather_precip_mm > 0) details.push(`降水 ${sn.weather_precip_mm} mm`);
          if (sn.weather_visibility != null) details.push(`能见度 ${sn.weather_visibility} km`);
          if (details.length) extra = <div>{details.join(' · ')}</div>;
          break;
        }
        case 'sensor_context': {
          const lightText = formatPhoneLight(sn.phone_light, {
            lux: sn.phone_light_lux,
            source: sn.phone_light_source,
            occluded: sn.phone_light_occluded,
          });
          const postureText = formatPhonePosture(sn.phone_posture);
          const motionText = formatPhoneMotion(sn.phone_motion);
          const channelLux: string[] = [];
          if (sn.phone_light_front_lux != null) channelLux.push(`前置 ${sn.phone_light_front_lux} lux`);
          if (sn.phone_light_rear_lux != null) channelLux.push(`后置 ${sn.phone_light_rear_lux} lux`);
          if (lightText || postureText || motionText) {
            extra = (
              <div>
                {lightText && <div>环境光线：{lightText}</div>}
                {channelLux.length > 0 && <div>通道读数：{channelLux.join(' · ')}</div>}
                {(postureText || motionText) && (
                  <div>手机状态：{[postureText, motionText].filter(Boolean).join(' · ')}</div>
                )}
              </div>
            );
          }
          break;
        }
      }
    }

    return (
      <div className="sentinel-source-detail">
        {extra}
        <div className="sentinel-source-desc">{meta.description}</div>
        {err && (stRaw === 'failed' || stRaw === 'disconnected') && (
          <div style={{ color: '#c2415a' }}>当前连接提示：{err}</div>
        )}
      </div>
    );
  };

  const snap = status?.last_snapshot;
  const glanceHr = status?.hr_last_reading != null ? `${Math.round(status.hr_last_reading)} bpm` : '待连接';
  const glanceSteps = snap?.steps_today != null ? `${snap.steps_today.toLocaleString()} 步` : '—';
  const glanceWeather = snap?.weather_temp != null
    ? `${snap.weather_temp}°C${snap.weather_desc ? ` · ${snap.weather_desc}` : ''}`
    : (snap?.weather_desc || '待设置');

  const pushDeferValue = (settings as unknown as { push_defer_seconds?: number }).push_defer_seconds ?? 120;

  return (
    <div className="sentinel-backdrop" onClick={onClose}>
      <section
        className="sentinel-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="感知哨兵"
        onClick={event => event.stopPropagation()}
      >
        <header className="sentinel-header">
          <div className="sentinel-header-title">
            <span className="sentinel-eyebrow">MIRROW · SENTINEL</span>
            <div className="sentinel-title-row">
              <h2>感知哨兵</h2>
              <span className={`sentinel-pill ${status?.running ? 'live' : 'muted'}`}>
                <i className="sentinel-live-dot" />
                <span>{status?.running ? '守护运行中' : '已暂停'}</span>
              </span>
              {status && (
                <span className="sentinel-pill cyan">
                  已接入 {connectedCount}/{dedupedSources.length} 项
                </span>
              )}
            </div>
          </div>
          <button type="button" className="sentinel-close-btn" title="关闭感知哨兵" aria-label="关闭感知哨兵" onClick={onClose}>
            ✕
          </button>
        </header>

        {toastMsg && (
          <div className={`sentinel-toast${toastMsg.startsWith('❌') ? ' error' : ''}`} role="status">
            {toastMsg}
          </div>
        )}

        <nav className="sentinel-tabbar" aria-label="感知功能分区">
          {TABS.map(item => (
            <button
              key={item.id}
              type="button"
              className={`sentinel-tab${tab === item.id ? ' active' : ''}`}
              onClick={() => {
                setTab(item.id);
                if (item.id === 'records') void fetchRecords(recDate, 0);
                if (item.id === 'health') void fetchHealth();
                if (item.id === 'baseline') void fetchBaseline();
                if (item.id === 'deviations') void fetchDeviations();
                if (item.id === 'triggers') void fetchTriggers();
              }}
            >
              {item.label}
            </button>
          ))}
        </nav>

        <div className="sentinel-scroll-body">
          {tab === 'overview' && !status && (
            <div className="sentinel-empty">正在读取感知哨兵状态…</div>
          )}

          {tab === 'overview' && status && (
            <>
              <div className="sentinel-hero-card">
                <div className="sentinel-hero-head">
                  <div>
                    <div className="sentinel-hero-title">
                      {status.running ? 'K 正在安静留意你的日常节奏' : '生活感知目前处于休眠状态'}
                    </div>
                    <div className="sentinel-hero-sub">
                      每 {status.tick_interval} 秒轻声巡检一次 · 今日轻声提醒 {status.recent_alerts?.length || 0} 次
                    </div>
                  </div>
                  <span className="sentinel-pill violet">共 {dedupedSources.length} 类维度</span>
                </div>

                <div className="sentinel-glance-strip">
                  <div className="sentinel-glance-box">
                    <span>最近心率</span>
                    <strong>{glanceHr}</strong>
                  </div>
                  <div className="sentinel-glance-box">
                    <span>今日步数</span>
                    <strong>{glanceSteps}</strong>
                  </div>
                  <div className="sentinel-glance-box">
                    <span>所在天气</span>
                    <strong>{glanceWeather}</strong>
                  </div>
                </div>
              </div>

              {SOURCE_GROUP_META.map(group => {
                const items = dedupedSources.filter(name => getSourceMeta(name).group === group.id);
                if (!items.length) return null;
                return (
                  <section key={group.id} className="sentinel-group">
                    <div className="sentinel-group-head">
                      <h3 className="sentinel-group-title">{group.title}</h3>
                      <span className="sentinel-group-sub">{group.subtitle}</span>
                    </div>
                    <div className="sentinel-source-grid">
                      {items.map(name => {
                        const meta = getSourceMeta(name);
                        const stateInfo = formatSourceState(getMergedState(name));
                        const expanded = expandedSrc === name;
                        return (
                          <button
                            key={name}
                            type="button"
                            className={`sentinel-source-card${expanded ? ' expanded' : ''}`}
                            aria-expanded={expanded}
                            onClick={() => setExpandedSrc(expanded ? null : name)}
                          >
                            <div className="sentinel-source-top">
                              <div className="sentinel-source-ident">
                                <span className="sentinel-source-orb">{meta.icon}</span>
                                <span className="sentinel-source-name">{meta.title}</span>
                              </div>
                              <span className={`sentinel-source-state ${stateInfo.tone}`}>
                                <i />
                                <span>{stateInfo.label}</span>
                              </span>
                            </div>
                            <div className="sentinel-source-reading">{getShortReading(name)}</div>
                            <div className="sentinel-source-foot">
                              <span>{meta.cadence}</span>
                              <span>{expanded ? '收起 ▴' : '说明 ▾'}</span>
                            </div>
                            {expanded && renderExpandedSourceDetail(name)}
                          </button>
                        );
                      })}
                    </div>
                  </section>
                );
              })}

              <button type="button" className="sentinel-footer-link" onClick={() => setTab('triggers')}>
                查看全部主动关怀触发规则 →
              </button>
            </>
          )}

          {tab === 'health' && (
            <div className="sentinel-list-stack" style={{ gap: 12 }}>
              <MiBandPanel />

              <MetricCard
                label="手环心率"
                icon="♡"
                stateValue={status?.hr_connection || 'unknown'}
                expanded={healthExp.hr}
                onToggle={() => setHealthExp(p => ({ ...p, hr: !p.hr }))}
                actions={(
                  <button
                    type="button"
                    className="sentinel-btn"
                    onClick={async () => {
                      const result = await reconnectHr();
                      showToast(result?.success ? '✅ 心率已刷新' : `❌ 刷新失败：${result?.error || '设备暂未响应'}`);
                      setTimeout(() => { refetch(); }, 3000);
                    }}
                  >
                    刷新读数
                  </button>
                )}
              >
                {status?.hr_last_reading != null ? (
                  <div className="sentinel-big-num">
                    {Math.round(status.hr_last_reading)}
                    <small>次/分{status.hr_last_reading_time ? ` · 采集于 ${fmtAgo(status.hr_last_reading_time)}` : ''}</small>
                  </div>
                ) : (
                  <p className="sentinel-subcopy">暂未读到心率；当电脑未直连手环时，将由手机端每 5 分钟自动接管同步。</p>
                )}

                <div className="sentinel-subcopy" style={{ color: 'inherit' }}>
                  当前设备：{settings.hr_device?.mac
                    ? <strong>{settings.hr_device.name || '已配对手环'}（尾号 {settings.hr_device.mac.slice(-5)}）</strong>
                    : '尚未选定手环，请先扫描配对'}
                </div>

                <div className="sentinel-btn-row">
                  {isMobile ? (
                    <button type="button" className="sentinel-btn" disabled={hrScanning} onClick={() => void scanHr('mobile')}>
                      查看手机已配对设备
                    </button>
                  ) : (
                    <button type="button" className="sentinel-btn" disabled={hrScanning} onClick={() => void scanHr('pc')}>
                      扫描周边穿戴设备
                    </button>
                  )}
                  <button
                    type="button"
                    className="sentinel-btn"
                    onClick={async () => {
                      const r = await reconnectHr();
                      showToast(r?.success ? `✅ 连接成功${r.heart_rate ? ` · ${Math.round(r.heart_rate)} 次/分` : ''}` : `❌ ${r?.error || '连接失败'}`, 8000);
                      setTimeout(refetch, 2000);
                    }}
                  >
                    测试连接
                  </button>
                </div>

                {hrScanning && <p className="sentinel-subcopy">正在搜索附近的蓝牙穿戴设备（约需 6 秒）…</p>}

                {hrDevices.map(d => (
                  <button
                    key={(d.source || '') + d.address}
                    type="button"
                    className={`sentinel-btn${settings.hr_device?.mac === d.address ? ' active' : ''}`}
                    style={{ justifyContent: 'space-between', display: 'flex', width: '100%' }}
                    onClick={() => selectHr(d)}
                  >
                    <span>{d.has_hr_service ? '♡ ' : ''}{d.name || '穿戴设备'}</span>
                    <span style={{ opacity: 0.65 }}>{d.address.slice(-8)}{d.rssi != null ? ` · 信号 ${d.rssi}` : ''}</span>
                  </button>
                ))}

                <button type="button" className="sentinel-subcopy" style={{ border: 'none', background: 'transparent', textAlign: 'left', cursor: 'pointer', padding: 0 }} onClick={() => setShowHrGuide(!showHrGuide)}>
                  配对说明 {showHrGuide ? '▴' : '▾'}
                </button>
                {showHrGuide && (
                  <ol className="sentinel-subcopy" style={{ paddingLeft: 18, margin: 0 }}>
                    <li>在手环配套 App 中开启「心率广播」功能。</li>
                    <li>在手机或电脑的系统蓝牙设置中先完成一次配对，确保能拿到稳定的设备地址。</li>
                    <li>回到此处扫描选中设备，轻点「测试连接」确认成功读出心率数值。</li>
                  </ol>
                )}
              </MetricCard>

              <MetricCard
                label="每日步数"
                icon="👣"
                stateValue={status?.source_states?.step_count || 'unknown'}
                expanded={healthExp.steps}
                onToggle={() => {
                  setHealthExp(p => ({ ...p, steps: !p.steps }));
                  void fetchHealth();
                  void fetchBaseline();
                }}
                actions={<button type="button" className="sentinel-btn" onClick={() => void refreshSteps()}>刷新</button>}
              >
                {st.today > 0 || status?.source_states?.step_count === 'connected' ? (
                  <>
                    <div className="sentinel-big-num">{st.today.toLocaleString()}<small>步</small></div>
                    <div className="sentinel-subcopy">
                      外出步行 {st.outing.toLocaleString()} 步 · 近 7 日均值 {st.avg7d.toLocaleString()} 步
                    </div>
                    {baseline?.dimensions?.steps?.available && st.today > 0 && (() => {
                      const bs = baseline.dimensions.steps;
                      const bm = parseFloat(String(bs.summary ?? ''));
                      const ratio = !isNaN(bm) && bm > 0 ? Math.round((st.today / bm) * 100) : 100;
                      const label = ratio < 30 ? '今日偏少' : ratio < 60 ? '略低于平时' : ratio > 150 ? '今天很充实' : '节律平稳';
                      return (
                        <div className="sentinel-subcopy" style={{ color: 'inherit' }}>
                          平时基准：{bs.summary} · 已达平时 {ratio}%（{label}）
                        </div>
                      );
                    })()}
                    {baseline && !baseline.dimensions?.steps?.available && (
                      <p className="sentinel-subcopy">正在积累更多天数的步行样本，满 3 天后将显示平时参考线。</p>
                    )}
                  </>
                ) : (
                  <p className="sentinel-subcopy">等待手机连接后自动同步今日步数。</p>
                )}
              </MetricCard>

              <MetricCard
                label="睡眠回顾"
                icon="☾"
                expanded={healthExp.sleep}
                onToggle={() => setHealthExp(p => ({ ...p, sleep: !p.sleep }))}
              >
                {sleepData ? (
                  <div className="sentinel-big-num">
                    {Math.floor(sleepData.sleep_min / 60)} 小时 {sleepData.sleep_min % 60} 分钟
                    <small>{sleepData.date}</small>
                  </div>
                ) : (
                  <p className="sentinel-subcopy">最近 30 天暂无记录到睡眠时长数据。</p>
                )}
              </MetricCard>

              <MetricCard
                label="位置与出行"
                icon="◎"
                stateValue={status?.source_states?.gps_location || 'unknown'}
                expanded={healthExp.gps}
                onToggle={() => setHealthExp(p => ({ ...p, gps: !p.gps }))}
                actions={(
                  <button
                    type="button"
                    className="sentinel-btn"
                    onClick={async () => {
                      try {
                        const r = await fetch(`${getApiBase()}/api/sentinel/gps/test`, { method: 'POST' });
                        const d = await r.json();
                        showToast(d.success ? `✅ 当前位于：${d.address || locationCategoryLabel(d.category) || '已确认位置'}` : `❌ ${d.error || '定位连接失败'}`);
                        refetch();
                      } catch { showToast('❌ 定位连接失败'); }
                    }}
                  >
                    刷新定位
                  </button>
                )}
              >
                {status?.last_snapshot?.location_address || status?.last_snapshot?.location_place_name ? (
                  <>
                    <div style={{ fontSize: '14px', fontWeight: 650 }}>
                      ◎ {status.last_snapshot.location_label || status.last_snapshot.location_address}
                    </div>
                    {status.last_snapshot.location_address && (
                      <p className="sentinel-subcopy">{status.last_snapshot.location_address}</p>
                    )}
                    <p className="sentinel-subcopy">每 10 分钟自动更新方位；可在「偏好设置」登记家里、公司和常去落脚处。</p>
                  </>
                ) : (
                  <p className="sentinel-subcopy">{status?.last_snapshot?.location_label || '暂未获取到位置信息，请确认手机定位授权'}</p>
                )}
              </MetricCard>
            </div>
          )}

          {tab === 'baseline' && (
            <BaselineDashboard baseline={baseline} todaySteps={st.today} todayHr={status?.last_snapshot?.heart_rate ?? null} />
          )}

          {tab === 'deviations' && (
            <DeviationTimeline data={deviationData} />
          )}

          {tab === 'triggers' && (
            !triggers ? (
              <div className="sentinel-empty">正在读取主动关怀规则…</div>
            ) : (
              <div className="sentinel-list-stack" style={{ gap: 12 }}>
                <div className="sentinel-glance-strip">
                  <div className="sentinel-glance-box">
                    <span>日常变化感知</span>
                    <strong>{triggers.l1?.length || 0} 组</strong>
                  </div>
                  <div className="sentinel-glance-box">
                    <span>健康紧急守护</span>
                    <strong>{triggers.l2?.length || 0} 条</strong>
                  </div>
                  <div className="sentinel-glance-box">
                    <span>定时安心巡检</span>
                    <strong>{triggers.l3?.next_seconds && triggers.l3.next_seconds > 0 ? `${Math.ceil(triggers.l3.next_seconds / 60)} 分钟后` : '待安排'}</strong>
                  </div>
                </div>

                <section className="sentinel-group">
                  <div className="sentinel-group-head">
                    <h4 className="sentinel-group-title">日常变化感知</h4>
                    <span className="sentinel-group-sub">发现明显起落或久坐时温和留意</span>
                  </div>
                  <div className="sentinel-list-stack">
                    {(triggers.l1 || [])
                      .flatMap(src => (Array.isArray(src?.events) ? src.events.map(ev => ({ ev, name: src.name || '' })) : []))
                      .map(({ ev }, i) => {
                        if (typeof ev !== 'string') return null;
                        const info = formatTriggerRule(ev);
                        return (
                          <div key={ev + i} className="sentinel-rule-row">
                            <span>{info.icon}</span>
                            <div>
                              <strong>{info.title}</strong>
                              <span>{info.desc}</span>
                            </div>
                          </div>
                        );
                      })}
                  </div>
                </section>

                <section className="sentinel-group">
                  <div className="sentinel-group-head">
                    <h4 className="sentinel-group-title">健康紧急守护</h4>
                    <span className="sentinel-group-sub">静息异常波动时第一时间关切确认</span>
                  </div>
                  <div className="sentinel-list-stack">
                    {(triggers.l2 || []).map((t, i) => {
                      const id = typeof t === 'string' ? t : t?.id || '';
                      const info = formatTriggerRule(
                        id,
                        typeof t === 'object' ? t?.name : undefined,
                        typeof t === 'object' ? t?.desc : undefined,
                      );
                      return (
                        <div key={id || i} className="sentinel-rule-row">
                          <span>{info.icon}</span>
                          <div>
                            <strong>{info.title}</strong>
                            <span>{info.desc}</span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </section>

                <section className="sentinel-group">
                  <div className="sentinel-group-head">
                    <h4 className="sentinel-group-title">定时安心巡检</h4>
                    <span className="sentinel-group-sub">长时间静默时的保底问候节奏</span>
                  </div>
                  <div className="sentinel-rule-row">
                    <span>⏰</span>
                    <div>
                      <strong>安安静静守望间隔</strong>
                      <span>{l3Description}</span>
                    </div>
                  </div>
                </section>

                {triggers.rules_instant && triggers.rules_instant.length > 0 && (
                  <section className="sentinel-group">
                    <div className="sentinel-group-head">
                      <h4 className="sentinel-group-title">异常即时关注</h4>
                      <span className="sentinel-group-sub">达到预警阈值时立刻送达关心</span>
                    </div>
                    <div className="sentinel-list-stack">
                      {triggers.rules_instant.map((r, idx) => (
                        <div key={r.id || idx} className="sentinel-rule-row">
                          <span>🚨</span>
                          <div>
                            <strong>{r.name}</strong>
                            <span>{r.display_cond}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {triggers.rules_log && triggers.rules_log.length > 0 && (
                  <section className="sentinel-group">
                    <div className="sentinel-group-head">
                      <h4 className="sentinel-group-title">长期趋势观察</h4>
                      <span className="sentinel-group-sub">安静记录变化用于对照，不主动打扰</span>
                    </div>
                    <div className="sentinel-list-stack">
                      {triggers.rules_log.map((r, idx) => (
                        <div key={r.id || idx} className="sentinel-rule-row">
                          <span>📋</span>
                          <div>
                            <strong>{r.name}</strong>
                            <span>{r.display_cond}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {triggers.flash_summary && (
                  <div className="sentinel-quote-card">
                    <strong>近期守护摘要：</strong>{triggers.flash_summary}
                  </div>
                )}
              </div>
            )
          )}

          {tab === 'records' && (
            <div className="sentinel-list-stack" style={{ gap: 10 }}>
              <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                <input
                  type="date"
                  className="sentinel-input"
                  value={recDate}
                  onChange={e => { setRecDate(e.target.value); void fetchRecords(e.target.value, 0); }}
                />
                <span className="sentinel-pill muted">{recEvents.length} / {recTotal} 条</span>
              </div>

              {recLoading && recEvents.length === 0 ? (
                <div className="sentinel-empty">正在翻看当日记录…</div>
              ) : recEvents.length === 0 ? (
                <div className="sentinel-empty">这一天平平静静，没有触发特殊关心记录。</div>
              ) : (
                <div className="sentinel-list-stack">
                  {recEvents.map((e, i) => {
                    const pushed = e.pushed === 1;
                    const pInfo = formatPriority(e.priority);
                    const ruleInfo = e.rule_id ? formatTriggerRule(e.rule_id) : null;
                    return (
                      <div key={e.id ?? i} className={`sentinel-timeline-item ${pushed ? pInfo.tone : 'muted'}`}>
                        <div className="sentinel-timeline-top">
                          <span className={`sentinel-pill ${pushed ? pInfo.tone : 'muted'}`}>
                            {pInfo.label} · {pushed ? '已发起提醒' : '仅记录未打扰'}
                          </span>
                          <span className="sentinel-group-sub">{e.timestamp?.slice(11, 16)}</span>
                        </div>
                        <div style={{ fontSize: '13px', lineHeight: 1.5 }}>
                          {e.message || ruleInfo?.title || '日常节奏提醒'}
                        </div>
                      </div>
                    );
                  })}
                  {recEvents.length < recTotal && (
                    <button type="button" className="sentinel-btn" disabled={recLoading} onClick={() => void fetchRecords(recDate, recOffset)}>
                      {recLoading ? '读取中…' : '查看更多记录'}
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          {tab === 'thresholds' && (
            <div className="sentinel-list-stack" style={{ gap: 12 }}>
              <section className="sentinel-card">
                <h4 className="sentinel-card-title">久坐停滞提醒（分钟）</h4>
                <div className="sentinel-field-grid cols-3">
                  {(['at_work_min', 'outdoor_min', 'at_home_min'] as const).map(k => (
                    <label key={k} className="sentinel-field">
                      <span className="sentinel-label">{{ at_work_min: '上班时', outdoor_min: '外出时', at_home_min: '在家时' }[k]}</span>
                      <input
                        type="number"
                        min={5}
                        className="sentinel-input"
                        value={settings.step_stagnation[k]}
                        onChange={e => saveSettings({
                          ...settings,
                          step_stagnation: { ...settings.step_stagnation, [k]: parseInt(e.target.value) || 30 },
                        })}
                      />
                    </label>
                  ))}
                </div>
              </section>

              <section className="sentinel-card">
                <h4 className="sentinel-card-title">心率关注区间（次/分）</h4>
                <div className="sentinel-field-grid">
                  {(['critical_high', 'sustained_high', 'abnormal_low', 'surge_delta'] as const).map(k => (
                    <label key={k} className="sentinel-field">
                      <span className="sentinel-label">{{ critical_high: '紧急警戒上限', sustained_high: '持续偏高标准', abnormal_low: '偏低提醒下限', surge_delta: '短时骤升幅度' }[k]}</span>
                      <input
                        type="number"
                        min={20}
                        max={200}
                        className="sentinel-input"
                        value={settings.heart_rate[k]}
                        onChange={e => saveSettings({
                          ...settings,
                          heart_rate: { ...settings.heart_rate, [k]: parseInt(e.target.value) || 50 },
                        })}
                      />
                    </label>
                  ))}
                </div>
              </section>

              <section className="sentinel-card">
                <h4 className="sentinel-card-title">夜间护眼留意时段（时）</h4>
                <div className="sentinel-field-grid">
                  <label className="sentinel-field">
                    <span className="sentinel-label">深夜开始时间</span>
                    <input
                      type="number"
                      min={0}
                      max={6}
                      className="sentinel-input"
                      value={settings.screen.late_night_start_hour}
                      onChange={e => saveSettings({
                        ...settings,
                        screen: { ...settings.screen, late_night_start_hour: parseInt(e.target.value) || 0 },
                      })}
                    />
                  </label>
                  <label className="sentinel-field">
                    <span className="sentinel-label">凌晨结束时间</span>
                    <input
                      type="number"
                      min={0}
                      max={12}
                      className="sentinel-input"
                      value={settings.screen.late_night_end_hour}
                      onChange={e => saveSettings({
                        ...settings,
                        screen: { ...settings.screen, late_night_end_hour: parseInt(e.target.value) || 6 },
                      })}
                    />
                  </label>
                </div>
              </section>

              <section className="sentinel-card">
                <h4 className="sentinel-card-title">防打扰与冷却节奏（秒）</h4>
                <div className="sentinel-list-stack">
                  <label className="sentinel-field">
                    <span className="sentinel-label">正在聊天时顺延提醒（秒）</span>
                    <input
                      type="number"
                      min={30}
                      max={600}
                      className="sentinel-input"
                      value={pushDeferValue}
                      onChange={e => saveSettings({
                        ...settings,
                        push_defer_seconds: parseInt(e.target.value) || 120,
                      } as typeof settings)}
                    />
                  </label>
                  <div className="sentinel-field-grid cols-3">
                    {(['critical_sec', 'high_sec', 'medium_sec'] as const).map(k => (
                      <label key={k} className="sentinel-field">
                        <span className="sentinel-label">{{ critical_sec: '紧急间隔', high_sec: '重点间隔', medium_sec: '日常间隔' }[k]}</span>
                        <input
                          type="number"
                          min={60}
                          max={86400}
                          className="sentinel-input"
                          value={settings.cooldowns[k]}
                          onChange={e => saveSettings({
                            ...settings,
                            cooldowns: { ...settings.cooldowns, [k]: parseInt(e.target.value) || 3600 },
                          })}
                        />
                      </label>
                    ))}
                  </div>
                </div>
              </section>
            </div>
          )}

          {tab === 'settings' && (
            <PerceptionSettingsTab settings={settings} saveSettings={saveSettings} showToast={showToast} />
          )}
        </div>
      </section>
    </div>
  );
};
