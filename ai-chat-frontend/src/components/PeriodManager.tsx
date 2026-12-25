import { useState } from 'react';

export type PeriodSummary = {
  periods: Array<{ start: string; end: string; days: number; ongoing: boolean }>;
  sample_count: number;
  average_days: number | null;
  single_days: number | null;
  today: string;
};

type Props = {
  summary: PeriodSummary | null;
  loading: boolean;
  error: string;
  saving: boolean;
  onSaveRange: (range: { start: string; end: string }) => Promise<boolean>;
  onRemoveRange: (range: { start: string; end: string }) => Promise<boolean>;
};

export default function PeriodManager({ summary, loading, error, saving, onSaveRange, onRemoveRange }: Props) {
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const validRange = Boolean(start && end && start <= end);
  const submit = async () => {
    if (!validRange) return;
    if (await onSaveRange({ start, end })) {
      setStart('');
      setEnd('');
    }
  };
  const removeSelected = async () => {
    if (!validRange) return;
    if (await onRemoveRange({ start, end })) {
      setStart('');
      setEnd('');
    }
  };

  return (
    <section className="period-manager" aria-label="生理期管理">
      <div className="period-manager-heading">
        <div>
          <h4>生理期</h4>
          <p>记录日期供聊天在相关话题中参考，不会主动提醒。</p>
        </div>
        {loading && <span className="period-manager-state">读取中</span>}
      </div>
      {error && <p className="period-manager-error">{error}</p>}
      {!loading && !error && summary && (
        <div className="period-summary">
          {(() => {
            const latestStarted = summary.periods.find(period => period.start <= summary.today);
            const latestText = latestStarted ? `最近一次开始于 ${latestStarted.start}。` : '还没有已开始的记录。';
            const statistic = summary.sample_count === 0 ? '还没有已过去的连续标记可统计。' : summary.average_days !== null
              ? `最近 ${summary.sample_count} 次已过去的连续标记，平均持续 ${summary.average_days} 天。`
              : `最近一次已过去的连续标记为 ${summary.single_days} 天。`;
            return `${latestText}${statistic}`;
          })()}
        </div>
      )}
      <div className="period-range-form">
        <label>开始<input type="date" value={start} max={end || undefined} onChange={e => setStart(e.target.value)} /></label>
        <label>结束<input type="date" value={end} min={start || undefined} onChange={e => setEnd(e.target.value)} /></label>
        <button type="button" className="task-form-submit" disabled={!validRange || saving} onClick={submit}>
          {saving ? '保存中' : '保存这段'}
        </button>
        <button type="button" className="period-range-remove" disabled={!validRange || saving} onClick={removeSelected}>
          移除这段
        </button>
      </div>
      {!loading && !error && summary?.periods.length === 0 && <p className="period-manager-empty">保存一段连续日期后，它会显示在这里。</p>}
      <div className="period-history">
        {summary?.periods.map(period => (
          <div className="period-history-item" key={`${period.start}-${period.end}`}>
            <span>{period.start}{period.start === period.end ? '' : ` 至 ${period.end}`}</span>
            <span className="period-history-meta">{period.start > summary.today ? '未来标记' : period.ongoing ? '进行中' : `标记 ${period.days} 天`}</span>
            <button type="button" disabled={saving} onClick={() => onRemoveRange({ start: period.start, end: period.end })}>移除</button>
          </div>
        ))}
      </div>
    </section>
  );
}
