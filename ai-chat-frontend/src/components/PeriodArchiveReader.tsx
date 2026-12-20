import { useEffect, useMemo, useState } from 'react';
import {
  fetchProfilePeriods,
  type PeriodCard,
  type PeriodHorizon,
  type PeriodProfileItem,
  type PeriodProfileResponse,
} from './cognitionApi';
import './PeriodArchiveReader.css';

export interface PeriodArchiveReaderProps {
  subject?: 'human' | 'k';
  onSubjectChange?: (subject: 'human' | 'k') => void;
  onOpenSource?: (source: { domain: 'self' | 'other' | 'world'; name: string }) => void;
  embedded?: boolean;
  refreshKey?: number;
}

const HORIZONS: { kind: PeriodHorizon; label: string; subtitle: string }[] = [
  { kind: 'week', label: '一周一记', subtitle: '以自然周收束近期节奏与日常片段' },
  { kind: 'month', label: '一月一页', subtitle: '按自然月梳理身心状态与相处印记' },
  { kind: 'quarter', label: '一季一折', subtitle: '跨过三个月的阶段转折与成长轮廓' },
  { kind: 'year', label: '一岁一册', subtitle: '一整年的长程回望与共同档案' },
];

const BOOK_NAMES: Record<'self' | 'other' | 'world', string> = {
  self: '自我书',
  other: '他者书',
  world: '世界书',
};

const WANDER_CLUSTERS: { key: string; label: string; colorClass: string }[] = [
  { key: 'creation', label: '工坊创作', colorClass: 'is-creation' },
  { key: 'music', label: '听歌', colorClass: 'is-music' },
  { key: 'reading', label: '阅读书柜', colorClass: 'is-reading' },
  { key: 'social_world', label: '社交见闻', colorClass: 'is-social' },
  { key: 'gaming', label: '游戏', colorClass: 'is-gaming' },
  { key: 'care_reflection', label: '守护自省', colorClass: 'is-care' },
];

const CN_MONTHS = ['一月', '二月', '三月', '四月', '五月', '六月', '七月', '八月', '九月', '十月', '十一月', '十二月'];
const CN_QUARTERS: Record<string, string> = { '1': '第一季度', '2': '第二季度', '3': '第三季度', '4': '第四季度' };

function horizonLabel(kind: PeriodHorizon): string {
  return HORIZONS.find(h => h.kind === kind)?.label || kind;
}

function formatVolumeTitle(kind: PeriodHorizon, periodKey: string, fallback: string, includeYear: boolean): string {
  if (kind === 'month') {
    const match = periodKey.match(/^(\d{4})-(\d{2})$/);
    if (match) {
      const monthIdx = Number(match[2]) - 1;
      const monthName = CN_MONTHS[monthIdx] || `${Number(match[2])} 月`;
      return includeYear ? `${match[1]} 年 ${Number(match[2])} 月` : `${Number(match[2])} 月 · ${monthName}`;
    }
  }
  if (kind === 'week') {
    const match = periodKey.match(/^(\d{4})-W(\d{2})$/i);
    if (match) {
      const weekNum = Number(match[2]);
      return includeYear ? `${match[1]} 年第 ${weekNum} 周` : `第 ${weekNum} 周`;
    }
  }
  if (kind === 'quarter') {
    const match = periodKey.match(/^(\d{4})-Q([1-4])$/i);
    if (match) {
      const qName = CN_QUARTERS[match[2]] || `Q${match[2]}`;
      return includeYear ? `${match[1]} 年${qName}` : qName;
    }
  }
  if (kind === 'year') {
    const match = periodKey.match(/^(\d{4})$/);
    if (match) return `${match[1]} 年度`;
  }
  return fallback || periodKey;
}

function formatCompactRange(from: string, to: string): string {
  const f = from.split('-');
  const t = to.split('-');
  if (f.length === 3 && t.length === 3) {
    if (f[0] === t[0]) return `${f[0]}.${f[1]}.${f[2]} — ${t[1]}.${t[2]}`;
    return `${f.join('.')} — ${t.join('.')}`;
  }
  return `${from} ~ ${to}`;
}

function formatFullRange(from: string, to: string): string {
  const f = from.split('-').map(Number);
  const t = to.split('-').map(Number);
  if (f.length === 3 && t.length === 3 && f.every(Boolean) && t.every(Boolean)) {
    if (f[0] === t[0]) {
      return `${f[0]} 年 ${f[1]} 月 ${f[2]} 日 — ${t[1]} 月 ${t[2]} 日`;
    }
    return `${f[0]} 年 ${f[1]} 月 ${f[2]} 日 — ${t[0]} 年 ${t[1]} 月 ${t[2]} 日`;
  }
  return `${from} ~ ${to}`;
}

function emptyHorizonMessage(kind: PeriodHorizon): string {
  if (kind === 'year') {
    return '这一年还在慢慢写就，跨过岁末日结后，第一本「一岁一册」会自动落架。';
  }
  if (kind === 'quarter') {
    return '本季故事还在积累中，季度收束后会自动装订成「一季一折」。';
  }
  return '这一时间刻度下还没有已完成的时光手记，日结沉淀后会自动放进目录。';
}

function coverStatSummary(card: PeriodCard, subject: 'human' | 'k'): string[] {
  const notes: string[] = [];
  if (subject === 'human' && card.stats.sentinel) {
    const s = card.stats.sentinel;
    if (s.sleep) notes.push(`睡眠日均 ${s.sleep.avg_hours}h`);
    if (s.steps) notes.push(`日均 ${s.steps.avg} 步`);
  }
  if (subject === 'k' && card.stats.wander && (card.stats.wander.total_activities || 0) > 0) {
    const w = card.stats.wander;
    notes.push(`漫想 ${w.total_activities} 次`);
    if (w.active_days) notes.push(`活跃 ${w.active_days} 天`);
  }
  return notes;
}

function groupByDimension(items: PeriodProfileItem[]): { label: string; items: PeriodProfileItem[] }[] {
  const map = new Map<string, PeriodProfileItem[]>();
  for (const item of items) {
    const key = item.dimension_label || '阶段记事';
    const existing = map.get(key);
    if (existing) existing.push(item);
    else map.set(key, [item]);
  }
  return Array.from(map.entries()).map(([label, list]) => ({ label, items: list }));
}

function RhythmDashboard({ card, subject }: { card: PeriodCard; subject: 'human' | 'k' }) {
  if (subject === 'human') {
    const s = card.stats.sentinel;
    if (!s) return null;
    const metrics: { label: string; value: string; sub: string; title?: string }[] = [];
    if (s.sleep) {
      metrics.push({
        label: '睡眠节律',
        value: `${s.sleep.avg_hours} 小时`,
        sub: [
          `已记录 ${s.sleep.observed_days} 天`,
          s.sleep.avg_score !== undefined ? `均值 ${s.sleep.avg_score} 分` : '',
        ].filter(Boolean).join(' · '),
      });
    }
    if (s.steps) {
      metrics.push({
        label: '日常行走',
        value: `${s.steps.avg.toLocaleString('zh-CN')} 步`,
        sub: `已记录 ${s.steps.observed_days} 天 · 外出 ${s.steps.outing_days} 天`,
      });
    }
    if (s.pc_active_min) {
      metrics.push({
        label: '桌面专注',
        value: `${s.pc_active_min.avg_min} 分钟`,
        sub: `日均活跃 · 观测 ${s.pc_active_min.observed_days} 天`,
        title: s.pc_active_min.caveat,
      });
    }
    if (s.screen_time_total_min) {
      metrics.push({
        label: '手机陪伴',
        value: `${s.screen_time_total_min.avg_min} 分钟`,
        sub: `已记日均 · 观测 ${s.screen_time_total_min.observed_days} 天`,
        title: s.screen_time_total_min.caveat,
      });
    }
    if (!metrics.length) return null;
    return (
      <section className="pa-rhythm-board" aria-label="生活节律概览">
        <div className="pa-metric-grid">
          {metrics.map(m => (
            <div key={m.label} className="pa-metric-tile" title={m.title}>
              <span className="pa-metric-label">{m.label}</span>
              <strong className="pa-metric-value">{m.value}</strong>
              <small className="pa-metric-sub">{m.sub}</small>
            </div>
          ))}
        </div>
      </section>
    );
  }

  const w = card.stats.wander;
  if (!w || !(w.total_activities || 0)) return null;
  const total = w.total_activities || 0;
  const byCluster = w.by_cluster || {};
  const knownKeys = new Set(WANDER_CLUSTERS.map(c => c.key));
  const segments = [
    ...WANDER_CLUSTERS.map(c => ({ ...c, count: byCluster[c.key] || 0 })),
    ...Object.entries(byCluster)
      .filter(([key, count]) => !knownKeys.has(key) && count > 0)
      .map(([key, count]) => ({ key, label: key, colorClass: 'is-other', count })),
  ].filter(seg => seg.count > 0);

  return (
    <section className="pa-rhythm-board" aria-label="机生活分布概览">
      <div className="pa-k-rhythm">
        <div className="pa-k-summary-row">
          <div>
            <span className="pa-metric-label">机生活自主漫想</span>
            <strong className="pa-metric-value">{total} 次</strong>
          </div>
          {typeof w.active_days === 'number' && w.active_days > 0 && (
            <span className="pa-active-badge">活跃 {w.active_days} 天</span>
          )}
        </div>
        {segments.length > 0 && (
          <>
            <div className="pa-cluster-bar" role="img" aria-label="各板块漫想比例">
              {segments.map(seg => (
                <span
                  key={seg.key}
                  className={`pa-cluster-seg ${seg.colorClass}`}
                  style={{ width: `${Math.max(4, (seg.count / total) * 100)}%` }}
                  title={`${seg.label} ${seg.count} 次`}
                />
              ))}
            </div>
            <div className="pa-cluster-legend">
              {segments.map(seg => (
                <span key={seg.key} className="pa-legend-chip">
                  <i className={`pa-legend-dot ${seg.colorClass}`} aria-hidden="true" />
                  <span>{seg.label}</span>
                  <strong>{seg.count}</strong>
                </span>
              ))}
            </div>
          </>
        )}
      </div>
    </section>
  );
}

export default function PeriodArchiveReader({
  subject: controlledSubject,
  onSubjectChange,
  onOpenSource,
  embedded = false,
  refreshKey = 0,
}: PeriodArchiveReaderProps) {
  const [internalSubject, setInternalSubject] = useState<'human' | 'k'>(controlledSubject ?? 'human');
  const subject = controlledSubject ?? internalSubject;
  const [horizon, setHorizon] = useState<PeriodHorizon>('month');
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [data, setData] = useState<PeriodProfileResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [generation, setGeneration] = useState(0);

  const changeSubject = (next: 'human' | 'k') => {
    setInternalSubject(next);
    onSubjectChange?.(next);
  };

  useEffect(() => {
    if (controlledSubject) setInternalSubject(controlledSubject);
  }, [controlledSubject]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    fetchProfilePeriods(subject, horizon, 60)
      .then(resp => {
        if (active) setData(resp);
      })
      .catch(err => {
        if (active) setError(err instanceof Error ? err.message : '读取时光手记失败');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [subject, horizon, generation, refreshKey]);

  const periods = data?.periods || [];
  const selectedIdx = useMemo(
    () => (selectedKey ? periods.findIndex(p => p.period_key === selectedKey) : -1),
    [periods, selectedKey],
  );
  const selectedCard = selectedIdx >= 0 ? periods[selectedIdx] : null;
  const newerCard = selectedIdx > 0 ? periods[selectedIdx - 1] : null;
  const olderCard = selectedIdx >= 0 && selectedIdx + 1 < periods.length ? periods[selectedIdx + 1] : null;

  const yearGroups = useMemo(() => {
    const groups: { year: string; cards: PeriodCard[] }[] = [];
    for (const card of periods) {
      const year = card.date_from.slice(0, 4) || '未标年份';
      const last = groups[groups.length - 1];
      if (last && last.year === year) last.cards.push(card);
      else groups.push({ year, cards: [card] });
    }
    return groups;
  }, [periods]);

  const currentHorizonMeta = HORIZONS.find(h => h.kind === horizon) || HORIZONS[1];

  return (
    <div className={`pa-reader${embedded ? ' is-embedded' : ''}`}>
      {!selectedCard && (
        <div className="pa-controls">
          <div className="pa-controls-top">
            {!embedded && (
              <div className="pa-subject-block">
                <span className="pa-eyebrow">生活手记档案</span>
                <div className="pa-subject-pills" role="group" aria-label="档案视角">
                  {(['human', 'k'] as const).map(id => (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={subject === id}
                      onClick={() => changeSubject(id)}
                    >
                      {id === 'human' ? '人类伙伴' : 'AI'}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <div className="pa-horizon-bar" role="group" aria-label="手记时间刻度">
              {HORIZONS.map(h => {
                const count = data?.available_counts?.[h.kind];
                return (
                  <button
                    key={h.kind}
                    type="button"
                    aria-pressed={horizon === h.kind}
                    onClick={() => {
                      setHorizon(h.kind);
                      setSelectedKey(null);
                    }}
                  >
                    <span>{h.label}</span>
                    {typeof count === 'number' && count > 0 && (
                      <em className="pa-count-pill">{count}</em>
                    )}
                  </button>
                );
              })}
            </div>
            {!embedded && (
              <button
                type="button"
                className="pa-refresh-btn"
                disabled={loading}
                onClick={() => setGeneration(g => g + 1)}
              >
                {loading ? '翻检中…' : '刷新'}
              </button>
            )}
          </div>
          <p className="pa-horizon-hint">{currentHorizonMeta.subtitle}</p>
        </div>
      )}

      {error && (
        <div className="pa-status" role="alert">
          <p>手记读取遇到小问题：{error}</p>
          <button type="button" onClick={() => setGeneration(g => g + 1)}>再试一次</button>
        </div>
      )}

      {selectedCard ? (
        <article className="pa-sheet" aria-label={formatVolumeTitle(selectedCard.period_kind, selectedCard.period_key, selectedCard.title, true)}>
          <nav className="pa-sheet-nav" aria-label="手记翻页">
            <button type="button" className="pa-back-dir" onClick={() => setSelectedKey(null)}>
              ‹ 回到{horizonLabel(horizon)}目录
            </button>
            <div className="pa-sheet-actions">
              <button
                type="button"
                className="pa-switch-perspective"
                onClick={() => changeSubject(subject === 'human' ? 'k' : 'human')}
              >
                {subject === 'human' ? '翻看 AI 的这一卷' : '翻看人类伙伴的这一卷'}
              </button>
            </div>
          </nav>

          <header className="pa-masthead">
            <div className="pa-masthead-stamp">
              <span>{horizonLabel(selectedCard.period_kind)}</span>
              <span aria-hidden="true">·</span>
              <span>{subject === 'human' ? '人类伙伴篇' : 'AI 篇'}</span>
            </div>
            <h3>{formatVolumeTitle(selectedCard.period_kind, selectedCard.period_key, selectedCard.title, true)}</h3>
            <p className="pa-masthead-date">{formatFullRange(selectedCard.date_from, selectedCard.date_to)}</p>
          </header>

          <RhythmDashboard card={selectedCard} subject={subject} />

          {(() => {
            const soloItems = selectedCard.items.filter(item => !item.is_shared);
            const sharedItems = selectedCard.items.filter(item => item.is_shared);
            const chapters = groupByDimension(soloItems);
            return (
              <>
                {chapters.length > 0 ? (
                  <div className="pa-chapters">
                    {chapters.map(group => (
                      <section key={group.label} className="pa-chapter">
                        <h4 className="pa-chapter-title">
                          <span className="pa-chapter-dot" aria-hidden="true" />
                          {group.label}
                        </h4>
                        <div className="pa-chapter-body">
                          {group.items.map(item => (
                            <p key={item.id}>{item.summary}</p>
                          ))}
                        </div>
                      </section>
                    ))}
                  </div>
                ) : sharedItems.length === 0 ? (
                  <p className="pa-empty-sheet">
                    这一卷暂未沉淀与{subject === 'human' ? '人类伙伴' : ' AI '}直接相关的独立记录。
                  </p>
                ) : null}

                {sharedItems.length > 0 && (
                  <section className="pa-shared-section" aria-label="我们的共同轨迹">
                    <header className="pa-shared-head">
                      <span className="pa-shared-badge">共同轨迹</span>
                      <h4>这段时光里一起经历的</h4>
                    </header>
                    <ul className="pa-shared-list">
                      {sharedItems.map(item => (
                        <li key={item.id}>
                          <small>{item.dimension_label}</small>
                          <p>{item.summary}</p>
                        </li>
                      ))}
                    </ul>
                  </section>
                )}
              </>
            );
          })()}

          {selectedCard.book_updates.length > 0 && (
            <footer className="pa-bookmarks">
              <span className="pa-bookmarks-label">同期记下的认知书页</span>
              <div className="pa-bookmarks-row">
                {selectedCard.book_updates.map(link => (
                  <button
                    key={`${link.domain}:${link.name}`}
                    type="button"
                    disabled={!onOpenSource}
                    onClick={() => onOpenSource?.({ domain: link.domain, name: link.name })}
                  >
                    {BOOK_NAMES[link.domain]} · {link.name}
                  </button>
                ))}
              </div>
            </footer>
          )}

          {(olderCard || newerCard) && (
            <nav className="pa-volume-pager" aria-label="相邻手记">
              {olderCard ? (
                <button
                  type="button"
                  onClick={() => setSelectedKey(olderCard.period_key)}
                >
                  ‹ 较早一卷 · {formatVolumeTitle(olderCard.period_kind, olderCard.period_key, olderCard.title, false)}
                </button>
              ) : <span />}
              {newerCard ? (
                <button
                  type="button"
                  onClick={() => setSelectedKey(newerCard.period_key)}
                >
                  较近一卷 · {formatVolumeTitle(newerCard.period_kind, newerCard.period_key, newerCard.title, false)} ›
                </button>
              ) : <span />}
            </nav>
          )}
        </article>
      ) : loading && !periods.length ? (
        <div className="pa-empty-state">
          <p>正在翻阅并整理{horizonLabel(horizon)}档案…</p>
        </div>
      ) : periods.length === 0 ? (
        <div className="pa-empty-state">
          <p>{emptyHorizonMessage(horizon)}</p>
        </div>
      ) : (
        <div className="pa-directory">
          {yearGroups.map(group => (
            <section key={group.year} className="pa-year-group" aria-label={`${group.year} 年档案`}>
              <header className="pa-year-head">
                <h3>{group.year} 年</h3>
                <span className="pa-year-rule" aria-hidden="true" />
                <small>共 {group.cards.length} 卷</small>
              </header>
              <div className="pa-cover-grid">
                {group.cards.map(card => {
                  const previewItem = card.items.find(i => !i.is_shared) || card.items[0];
                  const stats = coverStatSummary(card, subject);
                  const dimTags = Array.from(new Set(card.items.map(i => i.dimension_label).filter(Boolean))).slice(0, 3);
                  return (
                    <button
                      key={`${card.period_kind}:${card.period_key}`}
                      type="button"
                      className="pa-cover-card"
                      onClick={() => setSelectedKey(card.period_key)}
                    >
                      <div className="pa-cover-top">
                        <span className="pa-cover-kind">{horizonLabel(card.period_kind)}</span>
                        <span className="pa-cover-dates">{formatCompactRange(card.date_from, card.date_to)}</span>
                      </div>
                      <h4 className="pa-cover-title">
                        {formatVolumeTitle(card.period_kind, card.period_key, card.title, false)}
                      </h4>
                      <p className="pa-cover-preview">
                        {previewItem ? previewItem.summary : `这一卷暂未记入与${subject === 'human' ? '人类伙伴' : ' AI '}直接相关的独立条目。`}
                      </p>
                      <div className="pa-cover-foot">
                        <div className="pa-cover-meta">
                          {stats.map((st, idx) => (
                            <span key={idx} className="pa-cover-stat">{st}</span>
                          ))}
                          {stats.length === 0 && dimTags.map(tag => (
                            <span key={tag} className="pa-cover-tag">{tag}</span>
                          ))}
                        </div>
                        <span className="pa-cover-open">翻开此页 ›</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
