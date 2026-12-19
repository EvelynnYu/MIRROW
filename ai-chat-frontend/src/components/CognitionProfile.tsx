import { useEffect, useState } from 'react';
import {
  cognitionRequest,
  fetchProfilePeriods,
  type PeriodCard,
  type PeriodHorizon,
  type PeriodProfileResponse,
} from './cognitionApi';
import './CognitionProfile.css';

type Source = {
  n?: number;
  domain: 'self' | 'other' | 'world';
  name: string;
  revision?: string;
  state?: 'current' | 'changed' | 'missing' | 'merged';
  redirect?: { domain: 'self' | 'other' | 'world'; name: string; entry_id: string; revision: string } | null;
};
type Point = {
  text: string;
  display_text?: string;
  references: number[];
  injection_available?: boolean;
  temporal?: { period: 'longstanding' | 'recent' | 'unspecified'; as_of?: string; review_after?: string };
};
type Profile = {
  status: 'current' | 'previous' | 'partial' | 'stale' | 'refreshing' | 'missing' | 'unavailable';
  subjects: Record<string, string>;
  generated_at?: string;
  sources: (Source & { n: number; revision: string; state: 'current' | 'changed' | 'missing' | 'merged' })[];
  scopes?: Record<string, string>;
  capsules: { subject_id: string; scope: string; points: Point[] }[];
};

const statusText: Record<Profile['status'], string> = {
  current: '',
  previous: '正在显示上一版画像',
  stale: '原书有更新，当前显示上一版',
  partial: '部分条目待更新',
  refreshing: '画像更新中',
  missing: '还没有画像',
  unavailable: '暂时无法读取画像',
};
const periods = [['longstanding', '长期认识'], ['recent', '近期认识'], ['unspecified', '时效未明确']] as const;
const bookNames: Record<'self' | 'other' | 'world', string> = { self: '自我书', other: '他者书', world: '世界书' };
const scopeNames: Record<string, string> = { general: '通识', writing: '写作', life_rhythm: '生活节律', music: '音乐', gaming: '游戏', social: '交往' };
const horizonTabs: [PeriodHorizon, string][] = [['week', '按周'], ['month', '按月'], ['quarter', '按季'], ['year', '按年']];
const wanderLabels: Record<string, string> = {
  music: '听歌',
  gaming: '游戏',
  reading: '阅读书柜',
  creation: '工坊创作',
  social_world: '社交见闻',
  care_reflection: '守护自省',
};

function dateLabel(value?: string) {
  if (!value) return '未记录';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '' : parsed.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' });
}

function renderStatsChips(card: PeriodCard, subject: 'human' | 'k') {
  const chips: { text: string; title?: string }[] = [];
  if (subject === 'human' && card.stats.sentinel) {
    const s = card.stats.sentinel;
    if (s.sleep) {
      const score = s.sleep.avg_score !== undefined ? ` · 评分${s.sleep.avg_score}` : '';
      chips.push({ text: `睡眠日均 ${s.sleep.avg_hours} 小时${score}`, title: `统计有效天数 ${s.sleep.observed_days} 天` });
    }
    if (s.steps) {
      chips.push({ text: `日均 ${s.steps.avg} 步 · 外出 ${s.steps.outing_days} 天`, title: `统计有效天数 ${s.steps.observed_days} 天` });
    }
    if (s.pc_active_min) {
      chips.push({ text: `电脑活跃均 ${s.pc_active_min.avg_min} 分钟`, title: s.pc_active_min.caveat });
    }
    if (s.screen_time_total_min) {
      chips.push({ text: `手机已记均 ${s.screen_time_total_min.avg_min} 分钟`, title: s.screen_time_total_min.caveat });
    }
  }
  if (subject === 'k' && card.stats.wander && (card.stats.wander.total_activities || 0) > 0) {
    const w = card.stats.wander;
    chips.push({ text: `自主漫想 ${w.total_activities} 次（活跃 ${w.active_days || 0} 天）` });
    const clusters = Object.entries(w.by_cluster || {})
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5);
    for (const [key, count] of clusters) {
      chips.push({ text: `${wanderLabels[key] || key} ${count} 次` });
    }
  }
  if (!chips.length) return null;
  return (
    <div className="period-stats-strip">
      {chips.map((chip, idx) => (
        <span key={idx} className="period-stat-chip" title={chip.title}>{chip.text}</span>
      ))}
    </div>
  );
}

export default function CognitionProfile({
  initialSubject = 'human',
  onOpenSource,
}: {
  initialSubject?: string;
  onOpenSource: (source: Source) => void;
}) {
  const [subject, setSubject] = useState<'human' | 'k'>(initialSubject === 'k' ? 'k' : 'human');
  const [subview, setSubview] = useState<'current' | 'periods'>('current');
  const [scope, setScope] = useState('general');
  const [horizon, setHorizon] = useState<PeriodHorizon>('month');
  const [profile, setProfile] = useState<Profile | null>(null);
  const [periodData, setPeriodData] = useState<PeriodProfileResponse | null>(null);
  const [error, setError] = useState('');
  const [periodError, setPeriodError] = useState('');
  const [loading, setLoading] = useState(true);
  const [periodLoading, setPeriodLoading] = useState(false);
  const [generation, setGeneration] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    cognitionRequest('/brief/inspection')
      .then(data => { if (active) setProfile(data); })
      .catch(e => { if (active) setError(e.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [generation]);

  useEffect(() => {
    if (subview !== 'periods') return;
    let active = true;
    setPeriodLoading(true);
    setPeriodError('');
    fetchProfilePeriods(subject, horizon)
      .then(data => { if (active) setPeriodData(data); })
      .catch(e => { if (active) setPeriodError(e.message); })
      .finally(() => { if (active) setPeriodLoading(false); });
    return () => { active = false; };
  }, [subview, subject, horizon, generation]);

  const capsule = profile?.capsules.find(item => item.subject_id === subject && item.scope === scope);
  const updated = profile?.generated_at && dateLabel(profile.generated_at);
  const currentLoading = subview === 'current' ? loading : periodLoading;

  return (
    <section className="cognition-profile" aria-label="人物画像阅读">
      <header className="profile-header">
        <div>
          <h2>人物画像</h2>
          {subview === 'current' && updated && <time dateTime={profile?.generated_at}>更新于 {updated}</time>}
          {subview === 'periods' && <time>基于记忆库已完成周期与真实经历沉淀，不代替单日原话</time>}
        </div>
        <button disabled={currentLoading} onClick={() => setGeneration(value => value + 1)}>
          {currentLoading ? '读取中…' : '刷新'}
        </button>
      </header>

      <div className="profile-selectors">
        <div className="profile-top-controls">
          <nav aria-label="画像对象">
            {(['human', 'k'] as const).map(id => (
              <button key={id} aria-pressed={subject === id} onClick={() => setSubject(id)}>
                {profile?.subjects?.[id] || (id === 'human' ? '人类伙伴' : 'K')}
              </button>
            ))}
          </nav>
          <nav className="profile-subview-tabs" aria-label="画像视图">
            <button aria-pressed={subview === 'current'} onClick={() => setSubview('current')}>当前画像</button>
            <button aria-pressed={subview === 'periods'} onClick={() => setSubview('periods')}>时期演变</button>
          </nav>
        </div>

        {subview === 'current' && (
          <nav aria-label="画像领域">
            {Object.entries(profile?.scopes || scopeNames).map(([id, label]) => (
              <button key={id} aria-pressed={scope === id} onClick={() => setScope(id)}>{label}</button>
            ))}
          </nav>
        )}

        {subview === 'periods' && (
          <nav aria-label="时间跨度">
            {horizonTabs.map(([kind, label]) => {
              const count = periodData?.available_counts?.[kind];
              return (
                <button key={kind} aria-pressed={horizon === kind} onClick={() => setHorizon(kind)}>
                  {label}{typeof count === 'number' && count > 0 ? ` · ${count}` : ''}
                </button>
              );
            })}
          </nav>
        )}
      </div>

      {subview === 'current' && (
        <>
          {error && (
            <p className="profile-status" role="alert">
              {profile ? '刷新失败，已保留上次画像。' : '画像读取失败。'}{error}
            </p>
          )}
          {profile && (
            <>
              {profile.status !== 'current' && <p className="profile-status" role="status">{statusText[profile.status]}</p>}
              {!['missing', 'unavailable'].includes(profile.status) && (capsule?.points.length ? periods.map(([period, label]) => {
                const points = capsule.points.filter(point => (point.temporal?.period || 'unspecified') === period);
                return points.length > 0 && (
                  <section className="profile-period" key={period} aria-label={label}>
                    <h3>{label}</h3>
                    {points.map(point => (
                      <article className="profile-point" key={JSON.stringify([subject, scope, point.text, point.references])}>
                        <p>{point.display_text ?? point.text}</p>
                        {point.injection_available === false && <small>原书已修订，待更新</small>}
                        {period === 'recent' && point.temporal?.as_of && (
                          <small>观察截至 {point.temporal.as_of}{point.temporal.review_after && ` · 复核日 ${point.temporal.review_after}`}</small>
                        )}
                        <details>
                          <summary>
                            <span className="profile-source-show">来源书页</span>
                            <span className="profile-source-hide">收起来源</span>
                          </summary>
                          <ul>
                            {point.references.map(n => {
                              const source = profile.sources.find(item => item.n === n);
                              return (
                                <li key={n}>
                                  {source ? (
                                    <>
                                      <button
                                        disabled={source.state === 'missing'}
                                        onClick={() => onOpenSource(source.redirect ? { ...source, ...source.redirect } : source)}
                                      >
                                        {bookNames[source.domain]} · {source.name}
                                      </button>
                                      {source.state !== 'current' && (
                                        <small>
                                          {source.state === 'changed' ? '原书已修订' : source.state === 'merged' ? '已转到归并后的书页' : '书页已不可用'}
                                        </small>
                                      )}
                                    </>
                                  ) : <span>暂时找不到来源</span>}
                                </li>
                              );
                            })}
                          </ul>
                        </details>
                      </article>
                    ))}
                  </section>
                );
              }) : <p className="profile-empty">暂无{(profile.scopes || scopeNames)[scope] || scope}条目</p>)}
            </>
          )}
        </>
      )}

      {subview === 'periods' && (
        <>
          {periodError && (
            <p className="profile-status" role="alert">时期记录读取失败：{periodError}</p>
          )}
          {periodLoading && !periodData ? (
            <p className="profile-empty">正在读取已完成周期记录…</p>
          ) : periodData && periodData.periods.length > 0 ? (
            <div className="period-timeline">
              {periodData.periods.map(card => (
                <article className="profile-point period-card" key={`${card.period_kind}:${card.period_key}`}>
                  <header className="period-card-head">
                    <h3>{card.title}</h3>
                    <span className="period-date-range">{card.date_from} ~ {card.date_to}</span>
                  </header>
                  {renderStatsChips(card, subject)}
                  {card.items.length > 0 ? (
                    <ul className="period-items-list">
                      {card.items.map(item => (
                        <li key={item.id}>
                          <div className="period-item-tags">
                            <span className="period-tag">{item.dimension_label}</span>
                            {item.is_shared && <span className="period-tag shared">共同经历</span>}
                          </div>
                          <p>{item.summary}</p>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="period-card-empty">该周期暂未沉淀与{subject === 'human' ? '人类伙伴' : 'K'}直接相关的独立阶段条目。</p>
                  )}
                  {card.book_updates.length > 0 && (
                    <footer className="period-book-links">
                      <span className="period-links-label">同期认知变更</span>
                      <div className="period-links-row">
                        {card.book_updates.map(link => (
                          <button
                            key={`${link.domain}:${link.name}`}
                            type="button"
                            onClick={() => onOpenSource({ domain: link.domain, name: link.name })}
                          >
                            {bookNames[link.domain]} · {link.name}
                          </button>
                        ))}
                      </div>
                    </footer>
                  )}
                </article>
              ))}
            </div>
          ) : (
            <p className="profile-empty">
              {horizon === 'year'
                ? '当前自然年尚未结束，年末日结时会自动生成年度演变总览。'
                : '当前跨度下暂无已完成并沉淀的周期记录。'}
            </p>
          )}
        </>
      )}
    </section>
  );
}
