import React, { useEffect, useState } from 'react';
import { getApiBase } from '../config';

export interface AutoSleepDayEndConfig {
  enabled: boolean;
  start_time: string;
  end_time: string;
  band_sleep_minutes: number;
  band_quiet_minutes: number;
  fallback_quiet_minutes: number;
  buffer_minutes: number;
  notify_mobile: boolean;
}

const DEFAULT_CONFIG: AutoSleepDayEndConfig = {
  enabled: false,
  start_time: '22:30',
  end_time: '05:00',
  band_sleep_minutes: 15,
  band_quiet_minutes: 20,
  fallback_quiet_minutes: 60,
  buffer_minutes: 10,
  notify_mobile: true,
};

const isTime = (value: unknown): value is string => (
  typeof value === 'string' && /^([01]\d|2[0-3]):[0-5]\d$/.test(value.trim())
);

const normalizeInt = (value: unknown, fallback: number): number => {
  const num = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(num) ? Math.trunc(num) : fallback;
};

const normalizeConfig = (raw: unknown): AutoSleepDayEndConfig => {
  if (!raw || typeof raw !== 'object') return DEFAULT_CONFIG;
  const obj = raw as Partial<AutoSleepDayEndConfig>;
  return {
    enabled: typeof obj.enabled === 'boolean' ? obj.enabled : DEFAULT_CONFIG.enabled,
    start_time: isTime(obj.start_time) ? obj.start_time.trim() : DEFAULT_CONFIG.start_time,
    end_time: isTime(obj.end_time) ? obj.end_time.trim() : DEFAULT_CONFIG.end_time,
    band_sleep_minutes: normalizeInt(obj.band_sleep_minutes, DEFAULT_CONFIG.band_sleep_minutes),
    band_quiet_minutes: normalizeInt(obj.band_quiet_minutes, DEFAULT_CONFIG.band_quiet_minutes),
    fallback_quiet_minutes: normalizeInt(obj.fallback_quiet_minutes, DEFAULT_CONFIG.fallback_quiet_minutes),
    buffer_minutes: normalizeInt(obj.buffer_minutes, DEFAULT_CONFIG.buffer_minutes),
    notify_mobile: typeof obj.notify_mobile === 'boolean' ? obj.notify_mobile : DEFAULT_CONFIG.notify_mobile,
  };
};

const AutoSleepDayEndSettings: React.FC = () => {
  const [draft, setDraft] = useState<AutoSleepDayEndConfig>(DEFAULT_CONFIG);
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<{ kind: 'idle' | 'saved' | 'error'; message?: string }>({ kind: 'idle' });

  useEffect(() => {
    let cancelled = false;
    fetch(`${getApiBase()}/api/settings`)
      .then(res => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then(data => {
        if (cancelled) return;
        setDraft(normalizeConfig(data?.auto_sleep_day_end));
        setLoaded(true);
      })
      .catch(() => {
        if (!cancelled) setLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const save = async () => {
    setSaving(true);
    setStatus({ kind: 'idle' });
    const payload = normalizeConfig(draft);
    try {
      const response = await fetch(`${getApiBase()}/api/settings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: 'auto_sleep_day_end', value: payload }),
      });
      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        setStatus({ kind: 'error', message: errData?.detail || '保存失败，请检查设置项' });
        setSaving(false);
        return;
      }
      setDraft(payload);
      setStatus({ kind: 'saved', message: '已保存' });
    } catch {
      setStatus({ kind: 'error', message: '网络异常，未能保存到后端' });
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="settings-section covenant-settings">
      <h4>入睡自动开启日结</h4>
      <label className="toggle">
        <input
          type="checkbox"
          checked={draft.enabled}
          disabled={!loaded}
          onChange={event => {
            setDraft({ ...draft, enabled: event.target.checked });
            setStatus({ kind: 'idle' });
          }}
        />
        <span className="toggle-slider"></span>
        在夜间时段识别到入睡时自动开启今日日结
      </label>

      <div className="covenant-time-range" style={{ marginTop: '0.65rem' }}>
        <label>
          夜间识别开始
          <input
            className="setting-input"
            type="time"
            value={draft.start_time}
            disabled={!loaded}
            onChange={event => {
              setDraft({ ...draft, start_time: event.target.value });
              setStatus({ kind: 'idle' });
            }}
          />
        </label>
        <span>至</span>
        <label>
          夜间识别结束
          <input
            className="setting-input"
            type="time"
            value={draft.end_time}
            disabled={!loaded}
            onChange={event => {
              setDraft({ ...draft, end_time: event.target.value });
              setStatus({ kind: 'idle' });
            }}
          />
        </label>
      </div>

      <div className="setting-row">
        <label htmlFor="auto-sleep-band-min">手环连续睡眠（分钟）</label>
        <input
          id="auto-sleep-band-min"
          className="setting-input"
          type="number"
          min={5}
          max={120}
          step={1}
          value={draft.band_sleep_minutes}
          disabled={!loaded}
          onChange={event => {
            setDraft({ ...draft, band_sleep_minutes: Number(event.target.value) });
            setStatus({ kind: 'idle' });
          }}
        />
      </div>

      <div className="setting-row">
        <label htmlFor="auto-sleep-band-quiet">手环模式静默（分钟）</label>
        <input
          id="auto-sleep-band-quiet"
          className="setting-input"
          type="number"
          min={5}
          max={120}
          step={1}
          value={draft.band_quiet_minutes}
          disabled={!loaded}
          onChange={event => {
            setDraft({ ...draft, band_quiet_minutes: Number(event.target.value) });
            setStatus({ kind: 'idle' });
          }}
        />
      </div>

      <div className="setting-row">
        <label htmlFor="auto-sleep-fallback-quiet">无手环静默兜底（分钟，0关闭）</label>
        <input
          id="auto-sleep-fallback-quiet"
          className="setting-input"
          type="number"
          min={0}
          max={240}
          step={1}
          value={draft.fallback_quiet_minutes}
          disabled={!loaded}
          onChange={event => {
            setDraft({ ...draft, fallback_quiet_minutes: Number(event.target.value) });
            setStatus({ kind: 'idle' });
          }}
        />
      </div>

      <div className="setting-row">
        <label htmlFor="auto-sleep-buffer">缓冲撤销期（分钟）</label>
        <input
          id="auto-sleep-buffer"
          className="setting-input"
          type="number"
          min={1}
          max={60}
          step={1}
          value={draft.buffer_minutes}
          disabled={!loaded}
          onChange={event => {
            setDraft({ ...draft, buffer_minutes: Number(event.target.value) });
            setStatus({ kind: 'idle' });
          }}
        />
      </div>

      <label className="toggle" style={{ marginTop: '0.5rem' }}>
        <input
          type="checkbox"
          checked={draft.notify_mobile}
          disabled={!loaded}
          onChange={event => {
            setDraft({ ...draft, notify_mobile: event.target.checked });
            setStatus({ kind: 'idle' });
          }}
        />
        <span className="toggle-slider"></span>
        进入缓冲期时向手机推送系统通知提醒
      </label>

      <p className="help-text">
        优先结合手环连续睡眠与设备静默；未戴手环时仅在家或已登记室内落脚点持续静默达兜底时长后触发。00:00 前延至 00:00 闭日，缓冲期内发消息或亮屏使用手机会自动取消。开启后，电源托管会在识别窗内等待闭日完成再休眠电脑。
      </p>

      <div className="covenant-save-row">
        <button type="button" className="btn-primary" onClick={save} disabled={saving || !loaded}>
          {saving ? '保存中…' : '保存入睡日结设置'}
        </button>
        {status.kind === 'saved' && <span className="covenant-save-status">{status.message}</span>}
        {status.kind === 'error' && <span className="covenant-save-status warning">{status.message}</span>}
      </div>
    </div>
  );
};

export default AutoSleepDayEndSettings;
