/** 状态波动时间线 — 注意到你今天和平时不太一样的瞬间 */

import { formatDeviationSeverity } from '../lib/sentinelDisplay';

interface Deviation {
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

interface Props {
  data: { days: number; count: number; deviations: Deviation[]; compound_groups: Record<string, string[]> } | null;
}

const DIM_LABELS: Record<string, string> = {
  steps: '每日步数',
  heart_rate: '心率节奏',
  sleep: '睡眠时长',
  pc_active: '电脑使用',
  reply_interval: '回复间隔',
  outing: '外出步行',
  push_feedback: '提醒互动',
};

const DIR_LABELS: Record<string, string> = {
  high: '高于平时',
  low: '低于平时',
};

function fmtTs(ts: string) {
  try {
    const d = new Date(ts);
    return `${(d.getMonth() + 1).toString().padStart(2, '0')}/${d.getDate().toString().padStart(2, '0')} ${d.getHours().toString().padStart(2, '0')}:${d.getMinutes().toString().padStart(2, '0')}`;
  } catch {
    return ts?.slice(5, 16) || ts;
  }
}

export default function DeviationTimeline({ data }: Props) {
  if (!data || data.count === 0) {
    return <div className="sentinel-empty">近 7 天节律平稳，没有出现明显偏离 ✨</div>;
  }

  const { deviations, compound_groups } = data;
  const byDate: Record<string, Deviation[]> = {};
  for (const item of deviations) {
    const date = item.timestamp?.slice(0, 10) || '近期';
    if (!byDate[date]) byDate[date] = [];
    byDate[date].push(item);
  }

  return (
    <div className="sentinel-list-stack" style={{ gap: 12 }}>
      {Object.entries(byDate).map(([date, items]) => (
        <section key={date} className="sentinel-group">
          <div className="sentinel-group-head">
            <h4 className="sentinel-group-title">{date}</h4>
            <span className="sentinel-group-sub">{items.length} 条记录</span>
          </div>
          <div className="sentinel-list-stack">
            {items.map((d, i) => {
              const sev = formatDeviationSeverity(d.severity);
              const dimLabel = DIM_LABELS[d.dimension] || '生活节律';
              const dirLabel = DIR_LABELS[d.deviation_direction] || '有波动';
              const pct = d.baseline_mean > 0 ? Math.round(((d.current_value - d.baseline_mean) / d.baseline_mean) * 100) : 0;
              const related = d.compound_group_id ? compound_groups?.[d.compound_group_id] : undefined;
              const hasCompound = Boolean(related && related.length >= 2);

              return (
                <div key={i} className={`sentinel-timeline-item ${sev.tone}`}>
                  <div className="sentinel-timeline-top">
                    <span className={`sentinel-pill ${sev.tone}`}>
                      <span>{sev.icon}</span>
                      <span>{dimLabel} · {sev.label}</span>
                    </span>
                    <span className="sentinel-group-sub">{fmtTs(d.timestamp)}</span>
                  </div>
                  <div className="sentinel-subcopy" style={{ color: 'inherit' }}>
                    比平时{dirLabel}约 <strong>{Math.abs(pct)}%</strong>
                    {d.repeat_count > 1 ? ` · 同日重复关注 ${d.repeat_count} 次` : ''}
                  </div>
                  {hasCompound && related && (
                    <div className="sentinel-group-sub">
                      同时关联变化：{related.map(dim => DIM_LABELS[dim] || '节律').join('、')}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
