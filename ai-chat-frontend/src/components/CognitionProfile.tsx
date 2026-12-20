import { useEffect, useState } from 'react';
import { cognitionRequest } from './cognitionApi';
import PeriodArchiveReader from './PeriodArchiveReader';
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

function dateLabel(value?: string) {
  if (!value) return '未记录';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '' : parsed.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' });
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
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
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

  const capsule = profile?.capsules.find(item => item.subject_id === subject && item.scope === scope);
  const updated = profile?.generated_at && dateLabel(profile.generated_at);

  return (
    <section className="cognition-profile" aria-label="人物画像阅读">
      <header className="profile-header">
        <div>
          <h2>人物画像</h2>
          {subview === 'current' && updated && <time dateTime={profile?.generated_at}>更新于 {updated}</time>}
          {subview === 'periods' && <time>一周一记、一月一页，把真实经历沉淀成可翻阅的时光手记</time>}
        </div>
        <button disabled={loading && subview === 'current'} onClick={() => setGeneration(value => value + 1)}>
          {loading && subview === 'current' ? '读取中…' : '刷新'}
        </button>
      </header>

      <div className="profile-selectors">
        <div className="profile-top-controls">
          <nav aria-label="画像对象">
            {(['human', 'k'] as const).map(id => (
              <button key={id} aria-pressed={subject === id} onClick={() => setSubject(id)}>
                {profile?.subjects?.[id] || (id === 'human' ? '人类伙伴' : 'AI')}
              </button>
            ))}
          </nav>
          <nav className="profile-subview-tabs" aria-label="画像视图">
            <button aria-pressed={subview === 'current'} onClick={() => setSubview('current')}>当前画像</button>
            <button aria-pressed={subview === 'periods'} onClick={() => setSubview('periods')}>时光手记</button>
          </nav>
        </div>

        {subview === 'current' && (
          <nav aria-label="画像领域">
            {Object.entries(profile?.scopes || scopeNames).map(([id, label]) => (
              <button key={id} aria-pressed={scope === id} onClick={() => setScope(id)}>{label}</button>
            ))}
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
        <PeriodArchiveReader
          subject={subject}
          onSubjectChange={setSubject}
          onOpenSource={onOpenSource}
          embedded
          refreshKey={generation}
        />
      )}
    </section>
  );
}
