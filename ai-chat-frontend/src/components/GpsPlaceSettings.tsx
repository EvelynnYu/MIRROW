import { useEffect, useState } from 'react';
import { getApiBase } from '../config';
import type { RegisteredPlace } from '../hooks/useSentinel';

type Draft = Omit<RegisteredPlace, 'lat' | 'lng' | 'radius_m'> & { lat: string; lng: string; radius_m: string };
interface Props {
  places: RegisteredPlace[];
  onSave: (places: RegisteredPlace[]) => Promise<boolean>;
  showToast: (message: string) => void;
}
const environmentNames = { indoor: '室内落脚处', outdoor: '户外地点', unknown: '室内外混合场所' };

export default function GpsPlaceSettings({ places, onSave, showToast }: Props) {
  const [saved, setSaved] = useState(places);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { setSaved(places); }, [places]);

  const edit = (place?: RegisteredPlace) => {
    setError('');
    setDraft(place ? { ...place, lat: String(place.lat), lng: String(place.lng), radius_m: String(place.radius_m) }
      : { id: `place_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`, name: '', lat: '', lng: '', radius_m: '200', environment: 'indoor' });
  };
  const commit = async (next: RegisteredPlace[]) => {
    setBusy(true); setError('');
    try {
      if (!await onSave(next)) throw new Error('保存失败，请重试');
      setSaved(next); setDraft(null); showToast('落脚处已保存');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存失败');
    } finally { setBusy(false); }
  };
  const saveDraft = () => {
    if (!draft) return;
    const name = draft.name.trim(), lat = Number(draft.lat), lng = Number(draft.lng), radius = Number(draft.radius_m);
    const hasControlChar = Array.from(name).some(ch => ch.charCodeAt(0) < 32);
    if (!name || name.length > 40 || hasControlChar) { setError('请填写单行地点名称（最多40字）'); return; }
    if (!draft.lat.trim() || !draft.lng.trim() || !Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) { setError('请填写有效的纬度和经度'); return; }
    if (!Number.isFinite(radius) || radius < 20 || radius > 2000) { setError('识别半径为20–2000米'); return; }
    const place: RegisteredPlace = { id: draft.id, name, lat, lng, radius_m: radius, environment: draft.environment };
    const next = saved.some(item => item.id === place.id) ? saved.map(item => item.id === place.id ? place : item) : [...saved, place];
    void commit(next);
  };
  const fillCurrentLocation = async () => {
    setBusy(true); setError('');
    try {
      const response = await fetch(`${getApiBase()}/api/sentinel/gps/test`, { method: 'POST' });
      const result = await response.json();
      if (!response.ok || !result.success || !Number.isFinite(result.lat) || !Number.isFinite(result.lng)) throw new Error('当前定位不可用，请确认手机连接与定位权限');
      setDraft(old => old ? { ...old, lat: String(result.lat), lng: String(result.lng) } : old);
    } catch (reason) { setError(reason instanceof Error ? reason.message : '定位失败'); }
    finally { setBusy(false); }
  };

  return (
    <section aria-label="固定落脚处" className="sentinel-card">
      <div className="sentinel-card-head">
        <h4 className="sentinel-card-title">◎ 固定落脚处</h4>
        {!draft && (
          <button type="button" className="sentinel-btn" disabled={busy} onClick={() => edit()}>
            ＋ 添加落脚处
          </button>
        )}
      </div>
      <p className="sentinel-subcopy">登记常去的室内或户外地点，帮助更准确地区分居家、做客与出行途中。</p>
      {saved.length === 0 && <p className="sentinel-subcopy">尚未登记；其他外出地点会默认保留为未指定室内外。</p>}
      <div className="sentinel-list-stack">
        {saved.map(place => (
          <div key={place.id} className="sentinel-rule-row" style={{ alignItems: 'center', justifyContent: 'space-between' }}>
            <div style={{ minWidth: 0, flex: 1 }}>
              <strong>{place.name}</strong>
              <span>{environmentNames[place.environment]} · 半径 {place.radius_m} 米</span>
            </div>
            <div className="sentinel-btn-row">
              <button type="button" className="sentinel-btn" disabled={busy} onClick={() => edit(place)} aria-label={`编辑${place.name}`}>编辑</button>
              <button type="button" className="sentinel-btn" disabled={busy} onClick={() => void commit(saved.filter(item => item.id !== place.id))} aria-label={`移除${place.name}`}>移除</button>
            </div>
          </div>
        ))}
      </div>
      {draft && (
        <fieldset disabled={busy} className="sentinel-metric-body" style={{ border: 'none', padding: 0, margin: 0 }}>
          <legend className="sentinel-label" style={{ marginBottom: 6 }}>
            {saved.some(place => place.id === draft.id) ? '编辑落脚处' : '新增落脚处'}
          </legend>
          <div className="sentinel-list-stack">
            <label className="sentinel-field">
              <span className="sentinel-label">名称</span>
              <input className="sentinel-input" value={draft.name} maxLength={40} placeholder="例如：家、茶室、常去的咖啡店" onChange={event => setDraft({ ...draft, name: event.target.value })} />
            </label>
            <label className="sentinel-field">
              <span className="sentinel-label">地点环境</span>
              <select className="sentinel-select" value={draft.environment} onChange={event => setDraft({ ...draft, environment: event.target.value as RegisteredPlace['environment'] })}>
                <option value="indoor">室内落脚处</option>
                <option value="outdoor">户外地点</option>
                <option value="unknown">室内外混合场所</option>
              </select>
            </label>
            <div className="sentinel-field-grid">
              <label className="sentinel-field">
                <span className="sentinel-label">纬度</span>
                <input type="number" step="any" className="sentinel-input" value={draft.lat} onChange={event => setDraft({ ...draft, lat: event.target.value })} />
              </label>
              <label className="sentinel-field">
                <span className="sentinel-label">经度</span>
                <input type="number" step="any" className="sentinel-input" value={draft.lng} onChange={event => setDraft({ ...draft, lng: event.target.value })} />
              </label>
            </div>
            <label className="sentinel-field">
              <span className="sentinel-label">识别半径（米）</span>
              <input type="number" min={20} max={2000} className="sentinel-input" value={draft.radius_m} onChange={event => setDraft({ ...draft, radius_m: event.target.value })} />
            </label>
            <div className="sentinel-btn-row">
              <button type="button" className="sentinel-btn" onClick={() => void fillCurrentLocation()}>使用手机当前位置</button>
              <button type="button" className="sentinel-btn primary" onClick={saveDraft}>保存落脚处</button>
              <button type="button" className="sentinel-btn" onClick={() => { setDraft(null); setError(''); }}>取消</button>
            </div>
          </div>
        </fieldset>
      )}
      {error && <p role="alert" className="sentinel-subcopy" style={{ color: '#c2415a' }}>{error}</p>}
      {busy && <p role="status" className="sentinel-subcopy">处理中…</p>}
    </section>
  );
}
