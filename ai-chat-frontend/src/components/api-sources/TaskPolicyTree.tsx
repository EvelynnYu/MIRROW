import { useState } from 'react';
import SourceChain from './SourceChain';
import TaskNodeDirectory from './TaskNodeDirectory';
import { type ApiConfig, type CategoryPolicy, type TaskCategory } from './apiSourcesApi';

type InheritTarget = '' | 'main' | 'dayend_deep' | 'memory_coding' | 'utility_fast';

const TIER_IDS = new Set(['dayend_deep', 'memory_coding', 'utility_fast']);

function firstFallbackSource(config: ApiConfig): string[] {
  const ready = config.stations
    .filter(s => s.enabled)
    .flatMap(s => s.models.filter(m => m.enabled).map(m => m.id));
  if (ready.includes('direct_flash')) return ['direct_flash'];
  if (ready.length) return [ready[0]];
  const anyModel = config.stations.flatMap(s => s.models)[0]?.id;
  return anyModel ? [anyModel] : ['direct_flash'];
}

const defaultPolicy = (config: ApiConfig, id: string): CategoryPolicy => {
  const chainKey = id === 'high' ? 'sentinel' : 'structured';
  const baseChain = config.chains[chainKey]?.length ? config.chains[chainKey] : firstFallbackSource(config);
  return {
    inherit_from: null,
    peak_enabled: false,
    constant: [...baseChain],
    peak: [],
    valley: null,
    schedule: 'official',
    windows: [{ start: '09:00', end: '12:00' }, { start: '14:00', end: '18:00' }],
    weekdays: [0, 1, 2, 3, 4],
    holiday_dates: [],
  };
};

function wouldCycle(sourceTier: string, targetTier: string, policies: Record<string, CategoryPolicy>): boolean {
  let cursor: string | null | undefined = targetTier;
  const seen = new Set([sourceTier]);
  while (cursor && cursor !== 'main') {
    if (seen.has(cursor)) return true;
    seen.add(cursor);
    cursor = policies[cursor]?.inherit_from ?? null;
  }
  return false;
}

export default function TaskPolicyTree({ config, disabled, onChange }: {
  config: ApiConfig; disabled: boolean; onChange: (value: ApiConfig) => void;
}) {
  const [tabs, setTabs] = useState<Record<string, 'constant' | 'timed'>>({});
  const [periods, setPeriods] = useState<Record<string, 'peak' | 'valley'>>({});

  const changePolicy = (id: string, policy: CategoryPolicy) =>
    onChange({ ...config, policies: { ...config.policies, [id]: policy } });

  const defaults: TaskCategory[] = config.categories ?? [
    { id: 'high', label: '高缓存命中率', groups: config.groups.filter(g => ['expression', 'sentinel',  'wander_activity'].includes(g.id)) },
    { id: 'low', label: '低缓存命中率', groups: config.groups.filter(g => !['main_chat', 'expression', 'sentinel',  'wander_activity'].includes(g.id)) },
  ];
  const validCategoryIds = new Set(defaults.map(c => c.id));
  const isTierMode = defaults.some(c => TIER_IDS.has(c.id));

  const personaMode = config.persona_expression?.mode ?? 'legacy';
  const includePersonaInternal = config.persona_expression?.include_persona_internal ?? true;
  const coveredPersonaIds = new Set<string>([
    ...(config.expression_nodes?.map(n => n.id) ?? config.groups.find(g => g.id === 'expression')?.nodes.map(n => n.id) ?? []),
    ...(personaMode !== 'legacy'
      ? [
          ...(config.persona_expression_catalog?.primary_nodes.map(n => n.id) ?? []),
          ...(includePersonaInternal ? (config.persona_expression_catalog?.internal_nodes.map(n => n.id) ?? []) : []),
        ]
      : []),
  ]);

  const categories: TaskCategory[] = defaults
    .filter(c => c.id !== 'main')
    .map(category => ({
      ...category,
      groups: config.groups
        .map(group => ({
          ...group,
          nodes: group.nodes.filter(node => {
            if (coveredPersonaIds.has(node.id)) return false;
            const explicit = config.assignments?.[node.id] ?? config.assignments?.[group.id];
            const assigned = (explicit && validCategoryIds.has(explicit))
              ? explicit
              : defaults.find(c => c.groups.some(g => g.nodes.some(n => n.id === node.id)))?.id
                ?? node.default_category
                ?? defaults[defaults.length - 1]?.id
                ?? 'low';
            return assigned === category.id;
          }),
        }))
        .filter(group => group.nodes.length > 0),
    }));

  const directFlashReady = config.stations.some(
    s => s.enabled && s.models.some(m => m.id === 'direct_flash' && m.enabled),
  );

  const applyMinimalAllMain = () => {
    const tierNodeIds = new Set(categories.flatMap(c => c.groups.flatMap(g => g.nodes.map(n => n.id))));
    const nextOverrides = Object.fromEntries(
      Object.entries(config.overrides).filter(([nodeId]) => !tierNodeIds.has(nodeId)),
    );
    const nextPolicies = { ...(config.policies ?? {}) };
    for (const cat of categories) {
      const prev = nextPolicies[cat.id] ?? defaultPolicy(config, cat.id);
      nextPolicies[cat.id] = {
        ...prev,
        inherit_from: 'main',
        peak_enabled: false,
      };
    }
    onChange({
      ...config,
      policies: nextPolicies,
      overrides: nextOverrides,
      assignments: {},
    });
  };

  const availableCategories = categories.map(c => ({ id: c.id, label: c.label }));

  return (
    <div className="api-policy-tree">
      {isTierMode && (
        <div className="api-batch-switch" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
          <div style={{ flex: '1 1 260px' }}>
            <strong>5 档智力供应链</strong>
            <p>主大脑与人格表达在「主大脑与表达」页设置；下方按智力档位维护 3 条后台队列，开源部署可一键全跟随主大脑，只需配 1 个模型即可运行。</p>
          </div>
          <button type="button" disabled={disabled} onClick={applyMinimalAllMain}>
            一键极简（后台全部跟随主大脑）
          </button>
        </div>
      )}

      {categories.map(category => {
        const stored = config.policies?.[category.id];
        const policy = stored ?? defaultPolicy(config, category.id);
        const inheritFrom = policy.inherit_from ?? null;
        const tab = tabs[category.id] ?? 'constant';
        const period = periods[category.id] ?? 'peak';
        const active = tab === (policy.peak_enabled ? 'timed' : 'constant');
        const chain = tab === 'constant' ? policy.constant : period === 'peak' ? policy.peak : policy.valley ?? policy.constant;
        const updateChain = (value: string[]) => changePolicy(category.id, {
          ...policy,
          ...(tab === 'constant' ? { constant: value } : period === 'peak' ? { peak: value } : { valley: value }),
        });
        const tierNodeCount = category.groups.reduce((sum, g) => sum + g.nodes.length, 0);
        const stableId = directFlashReady ? 'direct_flash' : undefined;
        const statusSummary = !stored
          ? '沿用旧节点顺位'
          : inheritFrom === 'main'
            ? '跟随主大脑'
            : inheritFrom
              ? `跟随「${defaults.find(d => d.id === inheritFrom)?.label ?? inheritFrom}」`
              : policy.peak_enabled
                ? '峰谷策略生效'
                : '独立队列生效';

        return (
          <details className="api-task-category" key={category.id} open={isTierMode ? category.id === 'dayend_deep' : category.id === 'low'}>
            <summary>
              <strong>{category.label}（{tierNodeCount} 项）</strong>
              <small>{statusSummary}</small>
            </summary>

            {category.description && <p className="api-footnote" style={{ marginTop: 4 }}>{category.description}</p>}

            {isTierMode && (
              <label style={{ marginTop: 10 }}>
                供应方式
                <select
                  disabled={disabled}
                  value={(inheritFrom ?? '') as InheritTarget}
                  onChange={event => {
                    const nextTarget = (event.target.value || null) as CategoryPolicy['inherit_from'];
                    const baseConstant = policy.constant?.length ? policy.constant : firstFallbackSource(config);
                    changePolicy(category.id, {
                      ...policy,
                      constant: baseConstant,
                      inherit_from: nextTarget,
                      ...(nextTarget ? { peak_enabled: false } : {}),
                    });
                  }}
                >
                  <option value="">独立供应链队列</option>
                  <option value="main">跟随主大脑（极简，共用主聊天模型）</option>
                  {defaults
                    .filter(other => TIER_IDS.has(other.id) && other.id !== category.id)
                    .map(other => {
                      const targetMissing = !config.policies?.[other.id];
                      const cycles = wouldCycle(category.id, other.id, config.policies ?? {});
                      return (
                        <option key={other.id} value={other.id} disabled={targetMissing || cycles}>
                          跟随「{other.label}」{targetMissing ? '（该档未单独启用）' : cycles ? '（会形成循环）' : ''}
                        </option>
                      );
                    })}
                </select>
              </label>
            )}

            {inheritFrom ? (
              <p className="api-notice" role="status" style={{ marginTop: 10 }}>
                {inheritFrom === 'main'
                  ? `当前跟随「主聊天主大脑」：本档 ${tierNodeCount} 个节点会自动复用主聊天所选模型${directFlashReady ? '（末尾保留 DS Flash 稳定兜底）' : ''}，无需另配队列。`
                  : `当前跟随「${defaults.find(d => d.id === inheritFrom)?.label ?? inheritFrom}」的供应链队列。`}
              </p>
            ) : (
              <>
                <div style={{ marginTop: 10 }}>
                  <SourceChain
                    config={config}
                    value={policy.constant}
                    stableId={stableId}
                    disabled={disabled}
                    onChange={value => changePolicy(category.id, { ...policy, constant: value })}
                  />
                </div>

                <details className="api-advanced">
                  <summary>高级：峰谷分时策略与后台失败重试（{policy.peak_enabled ? '峰谷生效中' : '常驻统一'}）</summary>
                  <label className="api-check">
                    <input
                      type="checkbox"
                      disabled={disabled}
                      checked={policy.peak_enabled}
                      onChange={event => changePolicy(category.id, { ...policy, peak_enabled: event.target.checked })}
                    />
                    启用峰谷策略
                  </label>
                  {policy.peak_enabled && (
                    <>
                      <div className="api-policy-tabs" role="tablist" aria-label={`${category.label}策略`}>
                        {(['constant', 'timed'] as const).map(mode => (
                          <button
                            type="button"
                            role="tab"
                            key={mode}
                            aria-selected={tab === mode}
                            className={mode === (policy.peak_enabled ? 'timed' : 'constant') ? '' : 'api-policy-idle'}
                            onClick={() => setTabs(old => ({ ...old, [category.id]: mode }))}
                          >
                            {mode === 'constant' ? '常驻策略' : '峰谷策略'} · {mode === (policy.peak_enabled ? 'timed' : 'constant') ? '生效' : '未生效'}
                          </button>
                        ))}
                      </div>
                      <div className={`api-policy-page ${active ? '' : 'api-policy-inactive'}`}>
                        {tab === 'timed' && (
                          <>
                            <label>
                              当前配置时段
                              <select value={period} onChange={e => setPeriods(old => ({ ...old, [category.id]: e.target.value as 'peak' | 'valley' }))}>
                                <option value="peak">高峰线路</option>
                                <option value="valley">谷时段线路</option>
                              </select>
                            </label>
                            {period === 'valley' && (
                              <label className="api-check">
                                <input
                                  type="checkbox"
                                  checked={policy.valley === null}
                                  disabled={disabled}
                                  onChange={e => changePolicy(category.id, { ...policy, valley: e.target.checked ? null : [...policy.constant] })}
                                />
                                沿用常驻顺位
                              </label>
                            )}
                          </>
                        )}
                        <SourceChain
                          config={config}
                          value={chain}
                          stableId={stableId}
                          disabled={disabled || (tab === 'timed' && period === 'valley' && policy.valley === null)}
                          onChange={updateChain}
                        />
                        {tab === 'timed' && (
                          <>
                            <label>
                              时间规则
                              <select
                                value={policy.schedule}
                                disabled={disabled}
                                onChange={e => changePolicy(category.id, { ...policy, schedule: e.target.value as 'official' | 'custom' })}
                              >
                                <option value="official">官方工作日峰谷（含已登记节假日）</option>
                                <option value="custom">自定义时段</option>
                              </select>
                            </label>
                            {policy.schedule === 'official' ? (
                              <p className="api-footnote">工作日 09–12、14–18 为高峰；未知假期年份沿用常驻。</p>
                            ) : (
                              <>
                                <div className="api-policy-weekdays">
                                  {['一', '二', '三', '四', '五', '六', '日'].map((day, index) => (
                                    <label className="api-check" key={day}>
                                      <input
                                        type="checkbox"
                                        checked={policy.weekdays.includes(index)}
                                        disabled={disabled}
                                        onChange={e => changePolicy(category.id, {
                                          ...policy,
                                          weekdays: e.target.checked ? [...policy.weekdays, index] : policy.weekdays.filter(n => n !== index),
                                        })}
                                      />
                                      {day}
                                    </label>
                                  ))}
                                </div>
                                {policy.windows.map((window, index) => (
                                  <div className="api-policy-window" key={index}>
                                    <input
                                      type="time"
                                      aria-label={`时段${index + 1}开始`}
                                      value={window.start}
                                      disabled={disabled}
                                      onChange={e => changePolicy(category.id, {
                                        ...policy,
                                        windows: policy.windows.map((w, n) => (n === index ? { ...w, start: e.target.value } : w)),
                                      })}
                                    />
                                    <span>至</span>
                                    <input
                                      type="time"
                                      aria-label={`时段${index + 1}结束`}
                                      value={window.end}
                                      disabled={disabled}
                                      onChange={e => changePolicy(category.id, {
                                        ...policy,
                                        windows: policy.windows.map((w, n) => (n === index ? { ...w, end: e.target.value } : w)),
                                      })}
                                    />
                                    <button
                                      type="button"
                                      disabled={disabled}
                                      onClick={() => changePolicy(category.id, {
                                        ...policy,
                                        windows: policy.windows.filter((_, n) => n !== index),
                                      })}
                                    >
                                      移除
                                    </button>
                                  </div>
                                ))}
                                <button
                                  type="button"
                                  disabled={disabled || policy.windows.length >= 12}
                                  onClick={() => changePolicy(category.id, {
                                    ...policy,
                                    windows: [...policy.windows, { start: '09:00', end: '12:00' }],
                                  })}
                                >
                                  ＋ 时段
                                </button>
                                <label>
                                  排除日期（每行 YYYY-MM-DD）
                                  <textarea
                                    value={policy.holiday_dates.join('\n')}
                                    disabled={disabled}
                                    onChange={e => changePolicy(category.id, {
                                      ...policy,
                                      holiday_dates: e.target.value.split('\n').filter(Boolean),
                                    })}
                                  />
                                </label>
                              </>
                            )}
                          </>
                        )}
                      </div>
                    </>
                  )}
                  <p className="api-footnote">内部节点按顺位处理连接失败、空返回和拒答；取消立即停止。日结与记忆沿用各自恢复边界，不重复提交。</p>
                  <div className="api-field-grid">
                    <label>最多轮数<input type="number" min={1} max={3} value={policy.retry_rounds ?? 3} disabled={disabled} onChange={e => changePolicy(category.id, { ...policy, retry_rounds: Number(e.target.value) })} /></label>
                    <label>首次冷却（秒）<input type="number" min={1} max={300} value={policy.retry_delay_seconds ?? 10} disabled={disabled} onChange={e => changePolicy(category.id, { ...policy, retry_delay_seconds: Number(e.target.value) })} /></label>
                    <label>阶段有效期（秒）<input type="number" min={30} max={86400} value={policy.expiry_seconds ?? 3600} disabled={disabled} onChange={e => changePolicy(category.id, { ...policy, expiry_seconds: Number(e.target.value) })} /></label>
                  </div>
                </details>
              </>
            )}

            <details className="api-advanced">
              <summary>高级：查看包含的 {tierNodeCount} 个节点或设单节点例外（平时无需改动）</summary>
              <TaskNodeDirectory
                config={config}
                category={category}
                policy={policy}
                stored={!!stored}
                availableCategories={availableCategories}
                stableId={stableId}
                disabled={disabled}
                onChange={onChange}
              />
            </details>
          </details>
        );
      })}
      <p className="api-footnote">主大脑与人格表达在第一页设置；修改队列顺位后点上方「保存配置」，从下一次任务生效。</p>
    </div>
  );
}
