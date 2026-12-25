import { useEffect, useState } from 'react';
import { apiRequest } from '../api-sources/apiSourcesApi';
import { sourceErrorLabels } from '../api-sources/sourceDiagnostics';
import { safeText } from './monitorModel';
import './ModuleUsageCards.css';

const labels = { main: '主大脑', wander: '漫想', sentinel: '哨兵' } as const;
type Module = keyof typeof labels;
type Card = { calls: number; input_reports: number; output_reports: number; input_tokens: number | null; output_tokens: number | null };
type Attempt = { id: string; started_at: string; node_label: string; station_name: string; model: string; ordinal: number;
  status: string; error_code: string; input_tokens: number | null; output_tokens: number | null;
  cached_input_tokens?: number | null; cache_write_input_tokens?: number | null };
type Snapshot = { date: string; cards: Record<Module, Card>; attempts: Attempt[]; next_cursor: string | null };
const format = (value: number | null | undefined) => value == null ? '—' : Math.round(value).toLocaleString('zh-CN');
const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });

export default function ModuleUsageCards({ date, intervalSeconds, statuses }: { date: string; intervalSeconds: number; statuses: Record<string, string> }) {
  const [totals, setTotals] = useState<Partial<Record<Module, boolean>>>({});
  const [opened, setOpened] = useState<Module | null>(null);
  const [cursors, setCursors] = useState<string[]>(['']);
  const [result, setResult] = useState<{ query: string; data: Snapshot } | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const params = new URLSearchParams();
  if (date) params.set('date', date);
  if (opened) params.set('module', opened);
  if (opened && cursors.length > 1) params.set('before', cursors[cursors.length - 1]);
  const query = params.toString();
  useEffect(() => {
    let active = true;
    let current: AbortController | null = null;
    const load = async () => {
      if (current) return;
      current = new AbortController();
      const controller = current;
      const timeout = window.setTimeout(() => controller.abort(), 20000);
      try {
        const data = await apiRequest<Snapshot>('calls/modules?' + query, {
          signal: controller.signal,
        });
        if (active) { setResult({ query, data }); setError(''); }
      } catch (cause) {
        if (active) setError(cause instanceof Error ? cause.message : '读取失败');
      } finally { window.clearTimeout(timeout); current = null; }
    };
    void load();
    const timer = intervalSeconds ? window.setInterval(() => { if (!document.hidden) void load(); }, intervalSeconds * 1000) : undefined;
    return () => { active = false; current?.abort(); window.clearInterval(timer); };
  }, [query, intervalSeconds, retry]);
  const data = result?.data;
  const detail = result?.query === query ? data : null;
  const toggle = (id: Module) => { setOpened(opened === id ? null : id); setCursors(['']); setError(''); };
  return <section className="module-usage" aria-label="模块 Token 用量">
    <h4>{date || data?.date || '今天'} · 模块用量</h4>
    {(Object.keys(labels) as Module[]).map(id => {
      const card = data?.cards[id];
      const total = !!totals[id];
      const usage = (kind: 'input' | 'output') => {
        if (!card) return '—';
        const sum = card[`${kind}_tokens`];
        return total ? format(card.calls ? sum : 0) : format(sum == null ? null : sum / card[`${kind}_reports`]);
      };
      return <div className="module-usage-card" key={id}>
        <div className="module-usage-top">
          <button className="module-usage-values" type="button" aria-pressed={total} aria-label={`${labels[id]}，${total ? '切换单次平均' : '查看当日总量'}`} onClick={() => setTotals(old => ({ ...old, [id]: !old[id] }))}>
            <span><strong>{labels[id]}</strong><small>{total ? '当日总量' : '单次平均'} · {card?.calls ?? '—'} 次</small></span>
            <span>输入<b>{usage('input')}</b></span><span>输出<b>{usage('output')}</b></span>
          </button>
          <button className="module-usage-more" type="button" aria-label={`${labels[id]}逐次调用`} aria-expanded={opened === id} onClick={() => toggle(id)}>⋯</button>
        </div>
        {card && (card.input_reports < card.calls || card.output_reports < card.calls) && <small className="module-usage-samples">已报用量 · 输入 {card.input_reports}/{card.calls} 次，输出 {card.output_reports}/{card.calls} 次</small>}
        {opened === id && <div className="module-usage-list">
          {!detail && <small>{error ? '明细未载入' : '正在读取明细…'}</small>}
          {detail && !detail.attempts.length && <small>没有调用记录</small>}
          {detail?.attempts.map(row => <article key={row.id}>
            <div><strong>{safeText(row.node_label)}</strong><time>{clock.format(new Date(row.started_at))}</time></div>
            <small>{safeText(row.station_name)} · {safeText(row.model)} · 第 {row.ordinal} 次尝试</small>
            <div><span>输入 {format(row.input_tokens)}　缓存 {format(row.cached_input_tokens)}{row.cache_write_input_tokens ? `（写 ${format(row.cache_write_input_tokens)}）` : ''}　输出 {format(row.output_tokens)}</span><span>{statuses[row.status] || safeText(row.status)}</span></div>
            {row.error_code && <small>{sourceErrorLabels[row.error_code] || safeText(row.error_code)}</small>}
          </article>)}
          {(cursors.length > 1 || detail?.next_cursor) && <div className="api-pagination">
            <button type="button" disabled={cursors.length < 2} onClick={() => setCursors(old => old.slice(0, -1))}>上一页</button>
            <span>第 {cursors.length} 页</span>
            <button type="button" disabled={!detail?.next_cursor} onClick={() => { if (detail?.next_cursor) setCursors([...cursors, detail.next_cursor]); }}>下一页</button>
          </div>}
        </div>}
      </div>;
    })}
    {error && <p role="status" className="api-error">用量读取失败 · {safeText(error)} <button type="button" onClick={() => setRetry(n => n + 1)}>重试</button></p>}
  </section>;
}
