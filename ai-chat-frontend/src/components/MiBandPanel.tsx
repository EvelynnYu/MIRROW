import { useEffect, useState, useRef } from 'react';
import { Capacitor, registerPlugin } from '@capacitor/core';
import { getApiBase } from '../config';

interface BandStatus {
  device_name?: string;
  state?: string;
  auth_key_configured?: boolean;
  configured?: boolean;
  authenticated?: boolean;
  battery?: number;
  last_sync_at?: number;
  next_sync_at?: number;
  error?: string;
  day_interval: number;
  night_interval: number;
  night_start: string;
  night_end: string;
}

interface BandData {
  available?: boolean;
  heart_rate?: number;
  steps?: number;
  synced_at?: string;
}

interface NativeBand {
  execute(args: Record<string, unknown>): Promise<{ success: boolean; content?: string; data: BandStatus | null }>;
  scan(): Promise<{ devices: { address: string; name: string }[]; message: string }>;
  configure(args: { address: string; name: string }): Promise<void>;
}

const native = registerPlugin<NativeBand>('MiBand');

function bandStateLabel(raw?: string | null) {
  const s = (raw || '').toLowerCase();
  if (s === 'connected' || s === 'authenticated' || s === 'ready') return { label: '已连接', tone: 'live' as const };
  if (s === 'connecting' || s === 'scanning') return { label: '连接中', tone: 'warn' as const };
  return { label: '待连接', tone: 'muted' as const };
}

export default function MiBandPanel() {
  const [status, setStatus] = useState<BandStatus | null>(null);
  const [data, setData] = useState<BandData | null>(null);
  const [devices, setDevices] = useState<{ address: string; name: string }[]>([]);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const scheduleLoaded = useRef(false);
  const [schedule, setSchedule] = useState({ day_interval: 5, night_interval: 20, night_start: '02:00', night_end: '08:00' });
  const isNative = Capacitor.isNativePlatform();

  const refresh = async () => {
    const response = await fetch(`${getApiBase()}/api/health/mi-band`);
    if (response.ok) setData((await response.json()) as BandData);
    if (isNative) {
      const result = await native.execute({ action: 'status' });
      setStatus(result.data);
      if (!scheduleLoaded.current && result.data) {
        const { day_interval, night_interval, night_start, night_end } = result.data;
        setSchedule({ day_interval, night_interval, night_start, night_end });
        scheduleLoaded.current = true;
      }
    }
  };

  useEffect(() => {
    let active = true;
    const syncOnce = async () => {
      try {
        const response = await fetch(`${getApiBase()}/api/health/mi-band`);
        if (response.ok && active) setData((await response.json()) as BandData);
        if (isNative) {
          const result = await native.execute({ action: 'status' });
          if (!active) return;
          setStatus(result.data);
          if (!scheduleLoaded.current && result.data) {
            const { day_interval, night_interval, night_start, night_end } = result.data;
            setSchedule({ day_interval, night_interval, night_start, night_end });
            scheduleLoaded.current = true;
          }
        }
      } catch {
        if (active) setMessage('手机端手环连接服务未就绪，可在手机 MIRROW 中查看与同步');
      }
    };
    void syncOnce();
    const timer = window.setInterval(() => { void syncOnce(); }, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [isNative]);

  const run = async (job: () => Promise<void>) => {
    setBusy(true); setMessage('');
    try { await job(); await refresh(); }
    catch (err: unknown) { setMessage(err instanceof Error ? err.message : '操作失败'); }
    finally { setBusy(false); }
  };

  const action = (value: string, extra = {}) => run(async () => {
    const result = await native.execute({ action: value, ...extra });
    setMessage(result.content || (result.success ? '已提交' : '未执行'));
  });

  const formatTime = (value?: number) => (value ? new Date(value * 1000).toLocaleString() : '尚无记录');
  const stBadge = bandStateLabel(status?.state);

  return (
    <section className="sentinel-card" aria-label="小米手环 7">
      <div className="sentinel-card-head">
        <h4 className="sentinel-card-title">⌚ 小米手环 7</h4>
        <span className={`sentinel-pill ${stBadge.tone}`}>{isNative ? stBadge.label : '已同步查看'}</span>
      </div>
      <p className="sentinel-subcopy">手机负责蓝牙接收手环心率与睡眠分期并同步给 MIRROW，与手机自身计步分开记录。</p>

      {isNative ? (
        <>
          <div className="sentinel-subcopy" style={{ color: 'inherit' }}>
            {status?.device_name || '尚未选择手环'} · 密钥{status?.auth_key_configured ? '已配置' : '未配置'}
            {typeof status?.battery === 'number' && status.battery >= 0 ? ` · 电量 ${status.battery}%` : ''}
          </div>
          <div className="sentinel-group-sub">
            上次同步：{formatTime(status?.last_sync_at)} · 下次计划：{formatTime(status?.next_sync_at)}
          </div>
          {status?.error && <div role="status" className="sentinel-subcopy" style={{ color: '#c2415a' }}>{status.error}</div>}
          <div className="sentinel-btn-row">
            <button type="button" className="sentinel-btn" disabled={busy} onClick={() => run(async () => { const r = await native.scan(); setDevices(r.devices); setMessage(r.message); })}>
              扫描 / 授权
            </button>
            {['connect', 'disconnect', 'sync', 'realtime_start', 'realtime_stop'].map((x, i) => (
              <button
                key={x}
                type="button"
                className="sentinel-btn"
                disabled={busy || !status?.configured}
                onClick={() => action(x)}
              >
                {['连接', '断开', '同步历史', '开启实时心率', '关闭实时心率'][i]}
              </button>
            ))}
          </div>
          {devices.map(d => (
            <button
              key={d.address}
              type="button"
              className="sentinel-btn"
              disabled={busy}
              onClick={() => run(async () => { await native.configure(d); setMessage('已保存本机配置，正在连接'); })}
            >
              {d.name || '手环'} · 尾号 {d.address.slice(-5)} · 选择并填写密钥
            </button>
          ))}
          <details className="sentinel-details">
            <summary>同步计划与手环提醒测试</summary>
            <div className="sentinel-list-stack" style={{ marginTop: 8 }}>
              <p className="sentinel-subcopy">实时心率与历史同步不可同时开启，同步历史前请先关闭实时心率。</p>
              <div className="sentinel-field-grid">
                {(['day_interval', 'night_interval'] as const).map(k => (
                  <label key={k} className="sentinel-field">
                    <span className="sentinel-label">{k === 'day_interval' ? '白天同步频率' : '夜间同步频率'}</span>
                    <select className="sentinel-select" value={schedule[k]} onChange={e => setSchedule({ ...schedule, [k]: Number(e.target.value) })}>
                      {[-1, 1, 5, 10, 20, 30, 60].map(n => <option value={n} key={n}>{n === -1 ? '暂停' : `每 ${n} 分钟`}</option>)}
                    </select>
                  </label>
                ))}
                {(['night_start', 'night_end'] as const).map(k => (
                  <label key={k} className="sentinel-field">
                    <span className="sentinel-label">{k === 'night_start' ? '夜间开始时间' : '夜间结束时间'}</span>
                    <input type="time" className="sentinel-input" value={schedule[k]} onChange={e => setSchedule({ ...schedule, [k]: e.target.value })} />
                  </label>
                ))}
              </div>
              <div className="sentinel-btn-row">
                <button type="button" className="sentinel-btn primary" disabled={busy} onClick={() => action('schedule', schedule)}>保存同步计划</button>
                <button type="button" className="sentinel-btn" disabled={busy || !status?.authenticated} onClick={() => action('vibrate', { pattern: 'single' })}>轻震测试</button>
              </div>
              <div className="sentinel-field">
                <input className="sentinel-input" aria-label="手环测试纸条" placeholder="向手环发送一段短纸条（80字内）" maxLength={80} value={note} onChange={e => setNote(e.target.value)} />
                <div className="sentinel-btn-row" style={{ marginTop: 4 }}>
                  <button type="button" className="sentinel-btn" disabled={busy || !note.trim() || !status?.authenticated} onClick={() => action('note', { pattern: 'single', note })}>发送测试纸条</button>
                </div>
              </div>
            </div>
          </details>
        </>
      ) : (
        <p className="sentinel-subcopy">手环蓝牙连接请在手机 MIRROW App 中配对与同步；当前页面可查看最近同步结果。</p>
      )}

      {message && <div role="status" className="sentinel-subcopy" style={{ color: 'var(--ms-cyan-deep)' }}>{message}</div>}

      <details className="sentinel-details">
        <summary>已同步数据摘要与说明</summary>
        <div className="sentinel-list-stack" style={{ marginTop: 8 }}>
          {data?.available ? (
            <div className="sentinel-glance-strip">
              <div className="sentinel-glance-box">
                <span>手环心率</span>
                <strong>{data.heart_rate != null ? `${Math.round(data.heart_rate)} 次/分` : '—'}</strong>
              </div>
              <div className="sentinel-glance-box">
                <span>手环步数</span>
                <strong>{data.steps != null ? `${data.steps} 步` : '—'}</strong>
              </div>
              <div className="sentinel-glance-box">
                <span>同步时间</span>
                <strong>{data.synced_at ? String(data.synced_at).slice(11, 16) : '最近已收'}</strong>
              </div>
            </div>
          ) : (
            <p className="sentinel-subcopy">尚未收到手环同步数据。</p>
          )}
          <p className="sentinel-subcopy">血氧、压力等进阶指标目前未开启读取；睡眠数据来自手环历史分期，仅作回顾参考。</p>
        </div>
      </details>
    </section>
  );
}
