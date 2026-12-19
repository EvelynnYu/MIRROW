import React, { useState, useEffect, useRef } from 'react';
import { getApiBase } from '../config';
import type { PerceptionSettings } from '../hooks/useSentinel';
import { searchCities } from '../data/china-cities';
import { formatAmbientReason } from '../lib/sentinelDisplay';
import GpsPlaceSettings from './GpsPlaceSettings';

interface Props {
  settings: PerceptionSettings;
  saveSettings: (s: PerceptionSettings) => Promise<boolean> | void;
  showToast: (m: string) => void;
}

type AmbientThresholds = {
  idle_minutes: number;
  immediate_chars: number;
  timed_min_chars: number;
  timed_seconds: number;
  cooldown_seconds: number;
};

const defaultAmbientThresholds: AmbientThresholds = {
  idle_minutes: 10,
  immediate_chars: 500,
  timed_min_chars: 80,
  timed_seconds: 120,
  cooldown_seconds: 180,
};

type AmbientStatus = {
  capture?: { allowed?: boolean; reason?: string };
  source?: { selected?: string; reason?: string };
  voice_identity?: { available?: boolean; samples?: unknown[] };
};

export const PerceptionSettingsTab: React.FC<Props> = ({ settings, saveSettings, showToast }) => {
  const weather = settings.weather || { city: '', auto_refresh_location: false };
  const [cityInput, setCityInput] = useState(weather.city || '');
  const [showCityList, setShowCityList] = useState(false);
  const [locating, setLocating] = useState(false);
  const cityBoxRef = useRef<HTMLDivElement>(null);

  const [schedule, setSchedule] = useState({ work_start: '', work_end: '', lunch_start: '', lunch_end: '' });
  const [wfhToday, setWfhToday] = useState(false);
  const [ambientMode, setAmbientMode] = useState<'off' | 'smart' | 'on'>('smart');
  const [ambientStatus, setAmbientStatus] = useState<AmbientStatus | null>(null);
  const [ambientBusy, setAmbientBusy] = useState(false);
  const [ambientThresholds, setAmbientThresholds] = useState<AmbientThresholds>(defaultAmbientThresholds);
  const [ambientThresholdBusy, setAmbientThresholdBusy] = useState(false);
  const [pcMicrophones, setPcMicrophones] = useState<Array<{ name: string; sample_rate: number }>>([]);
  const [pcMicrophone, setPcMicrophone] = useState('');
  const [pcMicrophoneBusy, setPcMicrophoneBusy] = useState(false);

  useEffect(() => {
    fetch(`${getApiBase()}/api/settings`).then(r => r.json()).then(d => {
      if (d.user_schedule) setSchedule(d.user_schedule);
      if (['off', 'smart', 'on'].includes(d.ambient_listening_mode)) setAmbientMode(d.ambient_listening_mode);
      if (d.ambient_listening_thresholds) setAmbientThresholds({ ...defaultAmbientThresholds, ...d.ambient_listening_thresholds });
      if (typeof d.ambient_pc_microphone === 'string') setPcMicrophone(d.ambient_pc_microphone);
    }).catch(() => {});
    fetch(`${getApiBase()}/api/sentinel/wfh`).then(r => r.json()).then(d => setWfhToday(!!d.wfh_today)).catch(() => {});
    const refresh = () => fetch(`${getApiBase()}/api/ambient-listening/status`)
      .then(r => r.json()).then(setAmbientStatus).catch(() => {});
    refresh();
    const timer = window.setInterval(refresh, 10000);
    fetch(`${getApiBase()}/api/ambient-listening/microphones`).then(r => r.json())
      .then(d => { setPcMicrophones(d.items || []); setPcMicrophone(d.selected || ''); }).catch(() => {});
    return () => window.clearInterval(timer);
  }, []);

  const setPcMic = async (name: string) => {
    setPcMicrophoneBusy(true);
    try {
      const r = await fetch(`${getApiBase()}/api/ambient-listening/microphone`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      if (!r.ok) throw new Error('保存失败');
      const data = await r.json();
      setPcMicrophone(data.selected || '');
      showToast(name ? '已选定电脑优先麦克风，在电脑旁时会自动切换' : '已恢复仅使用手机采集');
    } catch { showToast('❌ 电脑麦克风设置失败'); }
    finally { setPcMicrophoneBusy(false); }
  };

  const setAmbient = async (mode: 'off' | 'smart' | 'on') => {
    setAmbientBusy(true);
    try {
      const r = await fetch(`${getApiBase()}/api/ambient-listening/mode`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      });
      if (!r.ok) throw new Error('保存失败');
      const data = await r.json();
      setAmbientMode(mode);
      setAmbientStatus((old: AmbientStatus | null) => ({ ...(old || {}), capture: data.capture }));
      showToast(mode === 'off' ? '环境陪伴感知已关闭' : mode === 'on' ? '已开启环境感知（隐私时段仍优先静默）' : '已切换为智能管理');
    } catch { showToast('❌ 环境监听设置失败'); }
    finally { setAmbientBusy(false); }
  };

  const saveAmbientThresholds = async () => {
    setAmbientThresholdBusy(true);
    try {
      const r = await fetch(`${getApiBase()}/api/ambient-listening/thresholds`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(ambientThresholds),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data?.detail || '保存失败');
      setAmbientThresholds(data.thresholds);
      showToast('✅ 感知触发条件已保存');
    } catch (e) {
      showToast(`❌ ${e instanceof Error ? e.message : '保存失败'}`);
    } finally {
      setAmbientThresholdBusy(false);
    }
  };

  const toggleWfh = async () => {
    const next = !wfhToday;
    setWfhToday(next);
    try {
      await fetch(`${getApiBase()}/api/sentinel/wfh`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: next }),
      });
      showToast(next ? '✅ 已标记今天居家办公，不会误提醒去公司' : '已恢复日常通勤判断');
    } catch { setWfhToday(!next); showToast('❌ 设置失败'); }
  };

  useEffect(() => {
    const h = (e: MouseEvent) => { if (cityBoxRef.current && !cityBoxRef.current.contains(e.target as Node)) setShowCityList(false); };
    document.addEventListener('mousedown', h);
    return () => document.removeEventListener('mousedown', h);
  }, []);

  const saveWeather = (patch: Partial<{ city: string; auto_refresh_location: boolean }>) => {
    saveSettings({ ...settings, weather: { city: weather.city, auto_refresh_location: weather.auto_refresh_location, ...patch } });
  };

  const pickCity = (name: string) => {
    setCityInput(name);
    setShowCityList(false);
    saveWeather({ city: name });
    showToast(`✅ 天气城市已设为 ${name}`);
  };

  const locateCity = async () => {
    setLocating(true);
    try {
      const r = await fetch(`${getApiBase()}/api/sentinel/weather/locate`, { method: 'POST' });
      const d = await r.json();
      if (d.success && d.city) {
        setCityInput(d.city);
        saveWeather({ city: d.city });
        showToast(`✅ 已定位到 ${d.city}`);
      } else {
        showToast(`❌ ${d.error || '暂时无法确认所在城市'}`);
      }
    } catch {
      showToast('❌ 定位失败，请检查网络连接');
    }
    setLocating(false);
  };

  const saveSchedule = async () => {
    try {
      await fetch(`${getApiBase()}/api/settings`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: 'user_schedule', value: schedule }),
      });
      showToast('✅ 作息时间已保存');
    } catch { showToast('❌ 保存失败'); }
  };

  const cityResults = searchCities(cityInput, 30);
  const captureAllowed = Boolean(ambientStatus?.capture?.allowed);
  const captureReasonText = formatAmbientReason(ambientStatus?.capture?.reason);
  const sourceReasonText = formatAmbientReason(ambientStatus?.source?.reason);

  return (
    <div className="sentinel-list-stack" style={{ gap: 12 }}>
      <section className="sentinel-card">
        <div className="sentinel-card-head">
          <h4 className="sentinel-card-title">🎧 环境陪伴感知</h4>
          <span className={`sentinel-pill ${captureAllowed ? 'live' : 'warn'}`}>
            {captureAllowed ? '允许感知' : '当前静默'}
          </span>
        </div>
        <p className="sentinel-subcopy">工作日上班时段、隐私时段与系统权限保护始终优先；开启后也不会越过这些静默保护。</p>

        <div className="sentinel-field-grid cols-3">
          {([['off', '关闭'], ['smart', '智能管理'], ['on', '打开']] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`sentinel-btn${ambientMode === key ? ' active' : ''}`}
              disabled={ambientBusy}
              onClick={() => setAmbient(key)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="sentinel-subcopy" style={{ color: 'inherit' }}>
          主机状态：{captureAllowed ? '当前处于可感知时段' : '当前保持静默'}
          {captureReasonText ? ` · ${captureReasonText}` : ''}
        </div>
        <p className="sentinel-subcopy">
          智能模式下会在暂离或安静间隙后轻声感知；仅读取麦克风，不采集系统内放声音，主机收到后手机端临时片段会自动清理。
        </p>

        <div className="sentinel-metric-body">
          <label className="sentinel-field">
            <span className="sentinel-label">电脑优先麦克风（不选则只使用手机采集）</span>
            <select
              className="sentinel-select"
              value={pcMicrophone}
              disabled={pcMicrophoneBusy}
              onChange={e => setPcMic(e.target.value)}
            >
              <option value="">仅用手机采集</option>
              {pcMicrophone && !pcMicrophones.some(mic => mic.name === pcMicrophone) && (
                <option value={pcMicrophone}>上次选用的设备（当前未连接）</option>
              )}
              {pcMicrophones.map(mic => <option key={mic.name} value={mic.name}>{mic.name}</option>)}
            </select>
          </label>
          <div className="sentinel-subcopy">
            当前收音设备：{ambientStatus?.source?.selected === 'pc' ? '电脑麦克风'
              : ambientStatus?.source?.selected === 'paused' ? '已暂停' : '手机麦克风'}
            {sourceReasonText ? ` · ${sourceReasonText}` : ''}
          </div>
        </div>

        <details className="sentinel-details">
          <summary>感知灵敏与间隔设置</summary>
          <div className="sentinel-list-stack" style={{ marginTop: 8 }}>
            <div className="sentinel-field-grid">
              {([
                ['idle_minutes', '对话间隔门槛（分钟）', 1, 240],
                ['immediate_chars', '充足内容字数', 20, 10000],
                ['timed_min_chars', '保底最少字数', 1, 10000],
                ['timed_seconds', '保底等待时长（秒）', 10, 3600],
                ['cooldown_seconds', '两次评估冷却（秒）', 10, 3600],
              ] as const).map(([key, label, min, max]) => (
                <label key={key} className="sentinel-field">
                  <span className="sentinel-label">{label}</span>
                  <input
                    type="number"
                    min={min}
                    max={max}
                    className="sentinel-input"
                    value={ambientThresholds[key]}
                    onChange={e => setAmbientThresholds(old => ({ ...old, [key]: Number(e.target.value) }))}
                  />
                </label>
              ))}
            </div>
            <div className="sentinel-btn-row">
              <button type="button" className="sentinel-btn primary" disabled={ambientThresholdBusy} onClick={saveAmbientThresholds}>
                {ambientThresholdBusy ? '保存中…' : '保存感知阈值'}
              </button>
            </div>
          </div>
        </details>

        {ambientStatus?.voice_identity?.available === false && (
          <p className="sentinel-subcopy">说话人声纹尚未开启识别，会保持中立记录，不会随意猜测是谁在说话。</p>
        )}
        {ambientStatus?.voice_identity?.available === true && (
          <p className="sentinel-subcopy">
            已录入 {ambientStatus.voice_identity.samples?.length || 0} 份声音样本，可在「认知书 → 他者书」里管理声纹。
          </p>
        )}
      </section>

      <section className="sentinel-card">
        <div className="sentinel-card-head">
          <h4 className="sentinel-card-title">☀ 天气关注城市</h4>
          <span className={`sentinel-pill ${weather.city ? 'cyan' : 'warn'}`}>
            {weather.city || '尚未设置'}
          </span>
        </div>
        <div ref={cityBoxRef} className="sentinel-place-dropdown">
          <div style={{ display: 'flex', gap: 8 }}>
            <input
              type="text"
              className="sentinel-input"
              placeholder="搜索城市名称（如：杭州、上海）"
              value={cityInput}
              onChange={e => { setCityInput(e.target.value); setShowCityList(true); }}
              onFocus={() => setShowCityList(true)}
            />
            <button type="button" className="sentinel-btn" style={{ whiteSpace: 'nowrap' }} onClick={locateCity} disabled={locating}>
              {locating ? '定位中…' : '自动定位'}
            </button>
          </div>
          {showCityList && (
            <div className="sentinel-city-menu">
              {cityResults.length === 0 ? (
                <div className="sentinel-subcopy" style={{ padding: '8px 11px' }}>未找到匹配城市，可直接输入城市名保存</div>
              ) : cityResults.map(c => (
                <button key={c.province + c.name} type="button" className="sentinel-city-item" onClick={() => pickCity(c.name)}>
                  <span>{c.name}</span>
                  <span style={{ opacity: 0.6 }}>{c.province}</span>
                </button>
              ))}
            </div>
          )}
        </div>
        <button
          type="button"
          className="sentinel-toggle-row"
          onClick={() => saveWeather({ auto_refresh_location: !weather.auto_refresh_location })}
        >
          <div>
            <div style={{ fontSize: '12.5px', fontWeight: 600 }}>打开应用时自动更新城市天气</div>
            <div className="sentinel-subcopy">出差或旅行换城市时，会自动同步当地气候</div>
          </div>
          <span className={`sentinel-toggle-switch${weather.auto_refresh_location ? ' on' : ''}`}>
            {weather.auto_refresh_location ? '已开启' : '未开启'}
          </span>
        </button>
      </section>

      <section className="sentinel-card">
        <h4 className="sentinel-card-title">⌂ 家与办公地点</h4>
        <p className="sentinel-subcopy">搭配家庭 Wi-Fi 线索与定位范围，让居家与外出判断更温柔准确。</p>
        <div className="sentinel-field-grid">
          {(['home_lat', 'home_lng', 'work_lat', 'work_lng'] as const).map(k => (
            <label key={k} className="sentinel-field">
              <span className="sentinel-label">{{ home_lat: '家 · 纬度', home_lng: '家 · 经度', work_lat: '公司 · 纬度', work_lng: '公司 · 经度' }[k]}</span>
              <input
                type="number"
                step="0.0001"
                className="sentinel-input"
                value={settings.gps[k] ?? ''}
                onChange={e => saveSettings({ ...settings, gps: { ...settings.gps, [k]: parseFloat(e.target.value) || null } })}
              />
            </label>
          ))}
          <label className="sentinel-field">
            <span className="sentinel-label">家识别范围（米）</span>
            <input
              type="number"
              className="sentinel-input"
              value={settings.gps.home_radius_m}
              onChange={e => saveSettings({ ...settings, gps: { ...settings.gps, home_radius_m: parseInt(e.target.value) || 200 } })}
            />
          </label>
          <label className="sentinel-field">
            <span className="sentinel-label">公司识别范围（米）</span>
            <input
              type="number"
              className="sentinel-input"
              value={settings.gps.work_radius_m}
              onChange={e => saveSettings({ ...settings, gps: { ...settings.gps, work_radius_m: parseInt(e.target.value) || 200 } })}
            />
          </label>
        </div>
      </section>

      <GpsPlaceSettings
        places={settings.gps.places || []}
        showToast={showToast}
        onSave={async places => (await saveSettings({ ...settings, gps: { ...settings.gps, places } })) === true}
      />

      <section className="sentinel-card">
        <h4 className="sentinel-card-title">🕒 日常作息时段</h4>
        <p className="sentinel-subcopy">用于理解工作与午休节奏，避免在你休息或忙碌时突然打扰。</p>
        <div className="sentinel-field-grid">
          {(['work_start', 'work_end', 'lunch_start', 'lunch_end'] as const).map(f => (
            <label key={f} className="sentinel-field">
              <span className="sentinel-label">{{ work_start: '上班开始', work_end: '下班时间', lunch_start: '午休开始', lunch_end: '午休结束' }[f]}</span>
              <input
                type="time"
                className="sentinel-input"
                value={schedule[f]}
                onChange={e => setSchedule(p => ({ ...p, [f]: e.target.value }))}
              />
            </label>
          ))}
        </div>
        <div className="sentinel-btn-row">
          <button type="button" className="sentinel-btn primary" onClick={saveSchedule}>保存作息设置</button>
        </div>
        <button type="button" className="sentinel-toggle-row" onClick={toggleWfh}>
          <div>
            <div style={{ fontSize: '12.5px', fontWeight: 600 }}>今天居家办公</div>
            <div className="sentinel-subcopy">勾选后今天不会误提醒怎么还没去公司，明天会自动复原</div>
          </div>
          <span className={`sentinel-toggle-switch${wfhToday ? ' on' : ''}`}>
            {wfhToday ? '居家日' : '正常作息'}
          </span>
        </button>
      </section>
    </div>
  );
};

export default PerceptionSettingsTab;
