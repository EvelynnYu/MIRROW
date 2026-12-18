import { useState } from 'react';
import type { ApiConfig, PersonaChoice, PersonaExpressionPolicy, PersonaNodeStatus } from './apiSourcesApi';
import { expressionChoices as choices, expressionAvailable, expressionSource, selectExpression } from './expressionSwitch';

const DEFAULT_POLICY: PersonaExpressionPolicy = {
  mode: 'legacy',
  secondary_source_id: null,
  fallback_source_ids: [],
  include_persona_internal: true,
  fallback_to_stable_flash: false,
};

const FAMILY_ORDER = ['Gemini', 'OpenAI', 'DeepSeek', 'GLM', '其他'] as const;

function choiceSummary(choice: PersonaChoice): string {
  const parts = [choice.source_label];
  if (choice.billing_label) parts.push(choice.billing_label);
  else if (choice.model) parts.push(choice.model);
  return parts.filter(Boolean).join(' · ');
}

function LegacyExpressionSettings({ config, disabled, onChange }: {
  config: ApiConfig; disabled: boolean; onChange: (value: ApiConfig) => void;
}) {
  const nodes = config.expression_nodes ?? [];
  const routes = nodes.map(node => node.id);
  const selectedIds = new Set(nodes.map(node => config.overrides[node.id]?.[0] ?? node.source_id));
  const uniform = selectedIds.size === 1 ? [...selectedIds][0] : null;
  const select = (sourceId: string, targets: string[]) => onChange(selectExpression(config, sourceId, targets));
  const options = choices.map(choice => ({ ...choice, quote: undefined as string | undefined }));
  return <>
    {!nodes.length && <p role="status">后端尚未提供表达节点，请更新后重新载入配置。</p>}
    {!!nodes.length && <div className="api-batch-switch">
      <strong>一键统一最终表达</strong>
      <p>适用于全部 {nodes.length} 项表达，保存后生效。</p>
      <div className="api-expression-choices" aria-label="统一最终表达模型">{options.map(choice => <button
        type="button" key={choice.id} disabled={disabled || !expressionAvailable(config, choice.id, routes)}
        onClick={() => select(choice.id, routes)}>
        全部用 {choice.label}
        {choice.quote && <small>{choice.quote}</small>}
      </button>)}</div>
      <p role="status">当前配置：{uniform ? choices.find(c => c.id === uniform)?.label ?? '其他来源' : '各节点分别选择'}</p>
    </div>}
    <div className="api-expression-grid">{nodes.map(node => {
      const selected = config.overrides[node.id]?.[0] ?? node.source_id;
      return <details className="api-expression-card" key={node.id}>
        <summary><strong>{node.label}</strong> <small>{selected && expressionSource(config, selected).station?.name || node.source_name || '未配置'} · {selected && expressionSource(config, selected).model?.label || node.model || '待选择'}</small></summary>
        <div className="api-expression-choices" role="radiogroup" aria-label={node.label}>
          {options.map(choice => {
            const available = expressionAvailable(config, choice.id, [node.id]);
            return <button type="button" role="radio" aria-checked={selected === choice.id} key={choice.id}
              disabled={disabled || !available} onClick={() => select(choice.id, [node.id])}>
              {choice.label}
              {choice.quote && <small>{choice.quote}</small>}{!available && <small>来源未就绪</small>}
            </button>;
          })}
        </div>
      </details>;
    })}</div>
  </>;
}

export default function ExpressionModelSettings({ config, disabled, onChange }: {
  config: ApiConfig; disabled: boolean; onChange: (value: ApiConfig) => void;
}) {
  const [fallbackDraft, setFallbackDraft] = useState('');
  const policy: PersonaExpressionPolicy = config.persona_expression ?? DEFAULT_POLICY;
  const catalog = config.persona_expression_catalog;
  const allChoices = catalog?.choices ?? [];
  const activeMain = catalog?.active_main_profile ?? null;

  const updatePolicy = (patch: Partial<PersonaExpressionPolicy>) => {
    const next: PersonaExpressionPolicy = { ...policy, ...patch };
    if (next.mode === 'separate' && !next.secondary_source_id) {
      const mainRef = activeMain ? `profile:${activeMain.id}` : '';
      const defaultChoice = allChoices.find(c => c.id === mainRef && c.available) ?? allChoices.find(c => c.available) ?? allChoices[0];
      if (defaultChoice) {
        next.secondary_source_id = defaultChoice.id;
      }
    }
    if (next.mode === 'separate' && next.secondary_source_id) {
      next.fallback_source_ids = next.fallback_source_ids.filter(id => id !== next.secondary_source_id);
    }
    onChange({ ...config, persona_expression: next });
  };

  const selectedSecondary = allChoices.find(c => c.id === policy.secondary_source_id) ?? null;
  const groupedChoices = FAMILY_ORDER
    .map(family => ({ family, items: allChoices.filter(c => c.family === family) }))
    .filter(group => group.items.length > 0);

  const addableFallbacks = allChoices.filter(
    c => !policy.fallback_source_ids.includes(c.id) && !(policy.mode === 'separate' && c.id === policy.secondary_source_id),
  );

  const moveFallback = (index: number, delta: number) => {
    const next = [...policy.fallback_source_ids];
    [next[index], next[index + delta]] = [next[index + delta], next[index]];
    updatePolicy({ fallback_source_ids: next });
  };

  const removeFallback = (id: string) => {
    updatePolicy({ fallback_source_ids: policy.fallback_source_ids.filter(item => item !== id) });
  };

  const addFallback = () => {
    if (!fallbackDraft || policy.fallback_source_ids.length >= 8) return;
    updatePolicy({ fallback_source_ids: [...policy.fallback_source_ids, fallbackDraft] });
    setFallbackDraft('');
  };

  const effectivePrimaryLabel = policy.mode === 'unified'
    ? (activeMain ? `${activeMain.group_label || activeMain.label} · ${activeMain.source_label || ''} · ${activeMain.model}` : '未选中主聊天大脑')
    : policy.mode === 'separate'
      ? (selectedSecondary ? `${selectedSecondary.group_label || selectedSecondary.label} · ${choiceSummary(selectedSecondary)}` : '尚未选择次级底模')
      : '';

  const renderPreviewRows = (rows: PersonaNodeStatus[], isInternal: boolean) => rows.map(node => {
    const covered = policy.mode !== 'legacy' && (!isInternal || policy.include_persona_internal);
    const currentDisplay = covered
      ? effectivePrimaryLabel
      : node.managed_by_persona
        ? '保存后恢复沿用原漫想／内部任务顺位'
        : `${node.source_name || '未配置'} · ${node.model_label || node.model || '待选择'}`;
    return <li key={node.id}>
      <div>
        <strong>{node.label}</strong>
        <span className={covered ? 'api-badge ready' : 'api-badge'}>{covered ? '统一入口' : '沿用原策略'}</span>
      </div>
      <small>{currentDisplay}</small>
    </li>;
  });

  return <div className="api-expression-settings">
    <div className="api-section-title">
      <div>
        <h4>人格化表达统一设置</h4>
        <p>把漫想、哨兵、提醒与共域等带 AI 人格的表达收口到一个设置口，可一键跟随主聊，也可与主聊分开统一指定。</p>
      </div>
    </div>

    <div className="api-persona-modes" role="radiogroup" aria-label="人格化表达供应模式">
      <button type="button" role="radio" aria-checked={policy.mode === 'unified'} disabled={disabled}
        className={`api-persona-mode-card${policy.mode === 'unified' ? ' selected' : ''}`}
        onClick={() => updatePolicy({ mode: 'unified' })}>
        <strong>一键全统一（跟随主聊天大脑）</strong>
        <span>切换上方主聊天大脑时，全部次级人格化表达自动同步切换。</span>
        <small>当前主大脑：{activeMain ? `${activeMain.group_label || activeMain.label}（${activeMain.source_label || activeMain.model}）` : '未配置'}</small>
      </button>

      <button type="button" role="radio" aria-checked={policy.mode === 'separate'} disabled={disabled}
        className={`api-persona-mode-card${policy.mode === 'separate' ? ' selected' : ''}`}
        onClick={() => updatePolicy({ mode: 'separate' })}>
        <strong>主聊与次级分开设置（次级统一一个口）</strong>
        <span>主聊天继续用上方主大脑，所有次级人格化表达统一走这里选定的单一底模。</span>
        <small>当前次级：{selectedSecondary ? `${selectedSecondary.group_label || selectedSecondary.label}（${selectedSecondary.source_label}）` : '点击展开选定底模'}</small>
      </button>

      <button type="button" role="radio" aria-checked={policy.mode === 'legacy'} disabled={disabled}
        className={`api-persona-mode-card${policy.mode === 'legacy' ? ' selected' : ''}`}
        onClick={() => updatePolicy({ mode: 'legacy' })}>
        <strong>按原逐项配置</strong>
        <span>保留各节点原有政策大类与单独覆盖顺位。</span>
        <small>适合精细拆分不同功能的场景</small>
      </button>
    </div>

    {policy.mode === 'separate' && <div className="api-batch-switch">
      <strong>次级人格化表达统一底模</strong>
      <p>选中后，全部纳入范围的次级表达与批注都会首选这一条底模（保存配置后生效）。</p>
      {groupedChoices.map(({ family, items }) => <div key={family} className="api-persona-family">
        <h5>{family}</h5>
        <div className="api-expression-choices" role="radiogroup" aria-label={`次级表达 ${family}`}>
          {items.map(choice => <button type="button" role="radio" key={choice.id}
            aria-checked={policy.secondary_source_id === choice.id}
            disabled={disabled || !choice.available}
            onClick={() => updatePolicy({ secondary_source_id: choice.id })}>
            {choice.group_label || choice.label}
            <small>{choiceSummary(choice)}</small>
            {!choice.available && <small>来源未就绪</small>}
          </button>)}
        </div>
      </div>)}
    </div>}

    {policy.mode !== 'legacy' && <div className="api-batch-switch">
      <label className="api-check">
        <input type="checkbox" checked={policy.include_persona_internal} disabled={disabled}
          onChange={e => updatePolicy({ include_persona_internal: e.target.checked })} />
        <span>同时统一漫想／哨兵的 {catalog?.internal_nodes.length ?? 11} 个内部人格判断节点</span>
      </label>
      <p>包含漫想规划、节点复核、书柜选材、自省、结算、时机复核、选歌、游戏落子与哨兵首层等内部人格节点。关闭后仅统一对外表达，内部节点恢复沿用原顺位。</p>

      <div className="api-persona-fallbacks">
        <strong>可选同系备用顺位（最多 8 项）</strong>
        <p>主选择超时或故障时依次尝试；留空则只走主选择。</p>
        {!!policy.fallback_source_ids.length && <div className="api-source-chain"><ol>
          {policy.fallback_source_ids.map((id, index) => {
            const item = allChoices.find(c => c.id === id);
            const quote = '';
            return <li key={id}>
              <span className="api-order">{index + 1}</span>
              <div className="api-source-caption">
                <strong>{item ? `${item.group_label || item.label} · ${item.source_label}${quote ? ` · ${quote}` : ''}` : id}</strong>
                <small>{item?.model ?? '未知来源'}</small>
                {item && !item.available && <small className="api-warning">当前未就绪，运行时跳过</small>}
              </div>
              <div className="api-row-actions">
                <button type="button" disabled={disabled || index === 0} onClick={() => moveFallback(index, -1)} aria-label="上移备用">↑</button>
                <button type="button" disabled={disabled || index === policy.fallback_source_ids.length - 1} onClick={() => moveFallback(index, 1)} aria-label="下移备用">↓</button>
                <button type="button" disabled={disabled} onClick={() => removeFallback(id)} aria-label="移除备用">×</button>
              </div>
            </li>;
          })}
        </ol></div>}
        {policy.fallback_source_ids.length < 8 && <div className="api-add-source">
          <label>选择备用来源
            <select value={fallbackDraft} disabled={disabled} onChange={e => setFallbackDraft(e.target.value)}>
              <option value="">请选择一个同系或备用模型</option>
              {addableFallbacks.map(c => {
                const quote = '';
                return <option key={c.id} value={c.id} disabled={!c.available}>
                  [{c.family}] {c.group_label || c.label} · {c.source_label}{quote ? ` · ${quote}` : ''}{!c.available ? '（未就绪）' : ''}
                </option>;
              })}
            </select>
          </label>
          <div className="api-row-actions">
            <button type="button" disabled={disabled || !fallbackDraft} onClick={addFallback}>添加备用</button>
          </div>
        </div>}
      </div>

      <label className="api-check">
        <input type="checkbox" checked={policy.fallback_to_stable_flash} disabled={disabled}
          onChange={e => updatePolicy({ fallback_to_stable_flash: e.target.checked })} />
        <span>备用全部失败时允许最终兜底到 DS 官方 Flash</span>
      </label>
      <p>默认不勾选，避免切换 Gemini 等底模后因上游波动静默串味回退到 DeepSeek。</p>

      {catalog && <details className="api-advanced api-persona-preview">
        <summary>查看当前接管范围与预期生效节点（对外 {catalog.primary_nodes.length} 项 ＋ 内部人格 {catalog.internal_nodes.length} 项）</summary>
        <div className="api-switch-preview">
          <h5>对外人格化表达（{catalog.primary_nodes.length} 项）</h5>
          <ul>{renderPreviewRows(catalog.primary_nodes, false)}</ul>
          <h5>漫想／哨兵内部人格判断（{catalog.internal_nodes.length} 项）</h5>
          <ul>{renderPreviewRows(catalog.internal_nodes, true)}</ul>
        </div>
      </details>}
    </div>}

    {policy.mode === 'legacy' && <LegacyExpressionSettings config={config} disabled={disabled} onChange={onChange} />}

    <p className="api-footnote">纯工具编译、记忆编码与客观摘要继续走“内部任务”策略。</p>
  </div>;
}
