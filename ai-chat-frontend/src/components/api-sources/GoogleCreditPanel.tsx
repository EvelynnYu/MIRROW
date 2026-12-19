import { useCallback, useEffect, useRef, useState } from 'react';
import { showToast } from '../Toast';
import { apiRequest } from './apiSourcesApi';

type SpendBucket = {
  calls: number;
  input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  estimated_usd: number;
  unknown_usage_calls: number;
  last_call_at: string;
};

type ChannelInfo = {
  station_id: string;
  label: string;
  configured: boolean;
  missing_env: string[];
  location?: string;
};

type GoogleCreditSnapshot = {
  actual_balance_usd: number | null;
  calibrated_at: string;
  reserve_usd: number;
  hard_stop_enabled: boolean;
  note: string;
  updated_at: string;
  estimated_remaining_usd: number | null;
  blocked: boolean;
  block_reason: string;
  block_message: string;
  since_calibration: {
    total: SpendBucket;
    aistudio: SpendBucket;
    vertex: SpendBucket;
  };
  all_time: {
    total: SpendBucket;
    aistudio: SpendBucket;
    vertex: SpendBucket;
  };
  channels: {
    aistudio: ChannelInfo;
    vertex: ChannelInfo;
  };
  pricing: {
    model: string;
    input_per_m: number;
    cached_input_per_m: number;
    output_per_m: number;
  };
  pricing_by_model?: Record<string, {
    model: string;
    input_per_m: number;
    cached_input_per_m: number;
    output_per_m: number;
  }>;
  refreshed_at: string;
  actual_source_note: string;
};

const formatWhen = (iso: string) => {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
};

const formatUsd = (value: number | null, fallback = '未校准') => {
  if (value === null || !Number.isFinite(value)) return fallback;
  const fixed2 = value.toFixed(2);
  if (Math.abs(value - Number(fixed2)) >= 0.0001 && Math.abs(value) < 100) {
    return `$${value.toFixed(4)}`;
  }
  return `$${fixed2}`;
};

const formatTokens = (count: number) => count.toLocaleString('zh-CN');

export default function GoogleCreditPanel() {
  const [data, setData] = useState<GoogleCreditSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [actualInput, setActualInput] = useState('');
  const [reserveInput, setReserveInput] = useState('0.50');
  const [hardStop, setHardStop] = useState(true);
  const [noteInput, setNoteInput] = useState('');
  const [formEdited, setFormEdited] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const syncForm = (snapshot: GoogleCreditSnapshot) => {
    setActualInput(snapshot.actual_balance_usd == null ? '' : String(snapshot.actual_balance_usd));
    setReserveInput(String(snapshot.reserve_usd ?? 0.5));
    setHardStop(!!snapshot.hard_stop_enabled);
    setNoteInput(snapshot.note || '');
    setFormEdited(false);
  };

  const loadSnapshot = useCallback(async (forceRefresh = false) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError('');
    try {
      const path = forceRefresh ? 'google-credit?refresh=true' : 'google-credit';
      const snapshot = await apiRequest<GoogleCreditSnapshot>(path, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setData(snapshot);
      if (!formEdited || forceRefresh) {
        syncForm(snapshot);
      }
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : 'Google 赠金余额读取失败');
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoading(false);
      }
    }
  }, [formEdited]);

  useEffect(() => {
    void loadSnapshot(false);
    return () => abortRef.current?.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const saveCalibration = async () => {
    if (saving) return;
    const trimmedActual = actualInput.trim();
    const actualVal = trimmedActual === '' ? null : Number(trimmedActual);
    const reserveVal = Number(reserveInput.trim() || '0.5');
    if (actualVal !== null && (!Number.isFinite(actualVal) || actualVal < 0 || actualVal > 100000)) {
      setError('实际余额需填写 0 到 100000 之间的美元数值，或留空清除校准');
      return;
    }
    if (!Number.isFinite(reserveVal) || reserveVal < 0 || reserveVal > 100000) {
      setError('保护下限需填写 0 到 100000 之间的美元数值');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const updated = await apiRequest<GoogleCreditSnapshot>('google-credit', {
        method: 'PUT',
        body: JSON.stringify({
          actual_balance_usd: actualVal,
          reserve_usd: reserveVal,
          hard_stop_enabled: hardStop,
          note: noteInput.trim(),
          recalibrate: actualVal !== null,
        }),
      });
      setData(updated);
      syncForm(updated);
      showToast('success', '已保存 Google 官方赠金校准与保护设置');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存校准失败');
    } finally {
      setSaving(false);
    }
  };

  const renderChannelRow = (key: 'aistudio' | 'vertex') => {
    if (!data) return null;
    const info = data.channels[key];
    const spend = data.since_calibration[key];
    return (
      <div className="google-credit-channel" key={key}>
        <div className="google-credit-channel-head">
          <strong>{info.label}</strong>
          <span className={`api-badge${info.configured ? ' ready' : ''}`}>
            {info.configured ? '已配置' : '未配置'}
          </span>
        </div>
        <small>
          {info.configured
            ? `已校准后：${spend.calls} 次 · 估算 ${formatUsd(spend.estimated_usd, '$0.00')} · 输入 ${formatTokens(spend.input_tokens)}（缓存 ${formatTokens(spend.cached_input_tokens)}）/ 输出 ${formatTokens(spend.output_tokens)} token`
            : `需在后端 .env 填写：${info.missing_env.join('、')}`}
        </small>
      </div>
    );
  };

  return (
    <div className="google-credit-panel">
      <div className="api-section-title">
        <div>
          <h4>Google 官方赠金余额（AI Studio + Vertex 共用）</h4>
          <p>主聊天走官方 `gemini-4-carbon` / `gemini-helium` 时自动按量合并扣减，不占后台或次级表达额度。</p>
        </div>
        <button type="button" disabled={loading || saving} onClick={() => void loadSnapshot(true)}>
          {loading ? '刷新中…' : '余额刷新'}
        </button>
      </div>

      {error && <p className="api-error" role="alert">{error}</p>}
      {!data && loading && <p className="api-footnote" role="status">正在读取 Google 官方赠金账本…</p>}

      {data && (
        <>
          <div className="credit-quotas google-credit-metrics" aria-live="polite">
            <div>
              <strong>{formatUsd(data.estimated_remaining_usd)}</strong>
              <span>当前预估余额</span>
              <small>
                {data.blocked
                  ? '已触及保护下限，官方线路已暂停'
                  : data.estimated_remaining_usd === null
                    ? '先录入一次实际余额即可自动估算'
                    : data.hard_stop_enabled
                      ? `保护下限 ${formatUsd(data.reserve_usd, '$0.50')}`
                      : '仅统计估算，未启用自动停用'}
              </small>
            </div>
            <div>
              <strong>{formatUsd(data.actual_balance_usd, '未录入')}</strong>
              <span>实际余额（已校准）</span>
              <small>{data.calibrated_at ? `校准于 ${formatWhen(data.calibrated_at)}` : '请在核对控制台后校准'}</small>
            </div>
            <div>
              <strong>{formatUsd(data.since_calibration.total.estimated_usd, '$0.00')}</strong>
              <span>{data.calibrated_at ? '校准后合并消耗' : '累计合并估算消耗'}</span>
              <small>
                共 {data.since_calibration.total.calls} 次调用
                {data.since_calibration.total.unknown_usage_calls > 0
                  ? ` · ${data.since_calibration.total.unknown_usage_calls} 次缺 token 用量`
                  : ''}
              </small>
            </div>
          </div>

          {data.blocked && <p className="api-error" role="status">{data.block_message}</p>}

          <div className="google-credit-channels">
            {renderChannelRow('aistudio')}
            {renderChannelRow('vertex')}
          </div>

          <details className="api-advanced" open={data.actual_balance_usd === null}>
            <summary>校准实际余额 / 保护设置</summary>
            <div className="api-field-grid google-credit-form">
              <label>
                当前实际余额（美元）
                <input
                  type="number"
                  min={0}
                  max={100000}
                  step="0.01"
                  placeholder="例如 10.00（留空清除校准）"
                  value={actualInput}
                  disabled={saving}
                  onChange={e => { setActualInput(e.target.value); setFormEdited(true); }}
                />
              </label>
              <label>
                防超支保护下限（美元）
                <input
                  type="number"
                  min={0}
                  max={100000}
                  step="0.05"
                  value={reserveInput}
                  disabled={saving}
                  onChange={e => { setReserveInput(e.target.value); setFormEdited(true); }}
                />
              </label>
              <label className="api-wide">
                备注（可选）
                <input
                  type="text"
                  maxLength={120}
                  placeholder="例如：12 月 Pro 赠金 + 预充"
                  value={noteInput}
                  disabled={saving}
                  onChange={e => { setNoteInput(e.target.value); setFormEdited(true); }}
                />
              </label>
            </div>
            <label className="api-check">
              <input
                type="checkbox"
                checked={hardStop}
                disabled={saving}
                onChange={e => { setHardStop(e.target.checked); setFormEdited(true); }}
              />
              当前预估余额低于保护下限时，自动暂停 AI Studio 与 Vertex 官方线路（防超支扣卡）
            </label>
            <div className="google-credit-actions">
              <button type="button" className="api-primary" disabled={saving} onClick={() => void saveCalibration()}>
                {saving ? '保存中…' : '保存校准'}
              </button>
              <small>刷新时间：{formatWhen(data.refreshed_at)}</small>
            </div>
          </details>

          <p className="api-footnote">
            {data.actual_source_note} 计费按官方标准价估算：`gemini-4-carbon` 输入 ${data.pricing.input_per_m} / 缓存读 ${data.pricing.cached_input_per_m} / 输出 ${data.pricing.output_per_m}
            {data.pricing_by_model?.['gemini-helium']
              ? `；\`gemini-helium\` 输入 $${data.pricing_by_model['gemini-helium'].input_per_m} / 缓存读 $${data.pricing_by_model['gemini-helium'].cached_input_per_m} / 输出 $${data.pricing_by_model['gemini-helium'].output_per_m}`
              : ''}
            {' '}每百万 token。
          </p>
        </>
      )}
    </div>
  );
}
