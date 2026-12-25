import { useEffect, useState } from 'react';
import SourceChain from './SourceChain';
import { apiRequest, type ApiConfig, type CallsSnapshot, type TaskGroup } from './apiSourcesApi';
import './WanderRoutes.css';

type Props = { config: ApiConfig; disabled: boolean; onChange: (value: ApiConfig) => void };
type Node = TaskGroup['nodes'][number];
const stages = [
  ['wander_plan', '活动规划', '想做什么，为什么此刻想去做。'],
  ['wander_node_review', '节点复核', '每一步之后留下感受，决定继续、换件事或收尾，也可以在这里决定分享。'],
  ['wander_self_reflection', '自省', '在自省活动里写下 AI 自己的想法。'],
  ['wander_settlement', '独立结算', '需要单独收尾时，整理活动回顾和留下的感想。复核已经写好的回顾会直接沿用。'],
  ['wander_timing_review', '时机复核', '到预计结束的时间，看看还想继续多久，还是就此停下。'],
  ['wander_message', '最终表达', '把想告诉人类伙伴的事写成消息。部分活动选材也会借用这条线路。'],
];
const sharedTools = ['intent_analysis', 'semantic_date_parse', 'behavior_tool_compiler'];
const personaInternalWanderNodes = new Set([
  'wander_plan', 'wander_node_review', 'wander_bookshelf_selection', 'wander_self_reflection',
  'wander_settlement', 'wander_timing_review', 'music_song_selection', 'wander_game_move',
]);
const personaPrimaryWanderNodes = new Set([
  'wander_message', 'wander_xhs_publication', 'wander_xhs_interactions',
]);

function LastSuccess({ node }: { node: string }) {
  const [text, setText] = useState('正在读取…');
  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({node, status: 'ok', days: '30'});
    void apiRequest<CallsSnapshot>('calls?' + query, {signal: controller.signal}).then(data => {
      const receipt = data.tasks.flatMap(task => task.attempts)
        .filter(a => a.node === node && a.status === 'ok')
        .sort((a,b) => b.started_at.localeCompare(a.started_at))[0];
      if (!controller.signal.aborted) setText(receipt
        ? [receipt.station_name, receipt.model, new Date(receipt.started_at).toLocaleString('zh-CN', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})].join(' · ')
        : '近 30 天暂无成功调用');
    }).catch(() => { if (!controller.signal.aborted) setText('暂时读不到调用记录'); });
    return () => controller.abort();
  }, [node]);
  return <p className="api-footnote" role="status">最近成功使用　{text}</p>;
}

function RouteRow({ config, disabled, onChange, node, group, title, description }: Props & {
  node: Node; group: TaskGroup; title?: string; description?: string;
}) {
  const [open, setOpen] = useState(false);
  const override = config.overrides[node.id];
  const category = config.assignments?.[node.id]
    ?? config.assignments?.[group.id]
    ?? config.categories?.find(c => c.groups.some(g => g.nodes.some(n => n.id === node.id)))?.id
    ?? node.default_category;
  const policy = category ? config.policies?.[category] : undefined;
  const expression = config.expression_nodes?.some(n => n.id === node.id);
  const stableId = policy || expression ? 'direct_flash' : undefined;
  const choices = config.stations.flatMap(station => station.models.map(model => ({station, model})));
  const eligible = new Set(choices.filter(({model}) => {
    if (model.allowed_nodes?.length && !model.allowed_nodes.includes(node.id)) return false;
    if (model.roles?.length) return model.roles.includes(expression ? 'expression' : 'internal');
    return !expression || /deepseek.*flash/i.test(model.model);
  }).map(({model}) => model.id));
  const inherited: [string, string[]][] = policy?.peak_enabled
    ? [['常驻', policy.constant], ['高峰', policy.peak], ['谷时', policy.valley ?? policy.constant]]
    : [['继承顺位', policy?.constant ?? config.chains[group.id] ?? []]];
  function label(id: string) {
    const source = choices.find(({model}) => model.id === id);
    return source ? source.station.name + ' · ' + source.model.model : id;
  }
  function setChain(value?: string[]) {
    const overrides = {...config.overrides};
    if (value) overrides[node.id] = value;
    else delete overrides[node.id];
    onChange({...config, overrides});
  }
  const personaMode = config.persona_expression?.mode ?? 'legacy';
  const includeInternal = config.persona_expression?.include_persona_internal ?? true;
  const managedByPersona = personaMode !== 'legacy' && (
    personaPrimaryWanderNodes.has(node.id) || (includeInternal && personaInternalWanderNodes.has(node.id))
  );
  const catalogNode = managedByPersona
    ? [...(config.persona_expression_catalog?.primary_nodes ?? []), ...(config.persona_expression_catalog?.internal_nodes ?? [])].find(n => n.id === node.id)
    : undefined;
  const preview = (override ?? inherited[0][1]).filter(id => eligible.has(id));
  const summaryLabel = managedByPersona
    ? `由统一入口接管${catalogNode?.model ? ` · 首选 ${catalogNode.source_name || ''} · ${catalogNode.model_label || catalogNode.model}` : '（保存后按统一模式生效）'}`
    : !override && policy?.peak_enabled ? '继承峰谷顺位' : preview.length ? '首选 ' + label(preview[0]) : '暂无可选来源';
  return <details className="wander-route" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary><strong>{title ?? node.label.replace(/^漫想 · /,'')}</strong>
      <small>{summaryLabel}</small></summary>
    {open && <div className="wander-route-body">
      <p>{description ?? node.description}</p>
      {managedByPersona && <p className="api-notice">当前节点已由“主大脑与表达 → 人格化表达统一设置”接管。以下原有顺位配置仍保留，切回“按原逐项配置”或取消统一内部节点时自动恢复。</p>}
      <LastSuccess node={node.id}/>
      {override ? <>
        <SourceChain config={config} value={override} eligibleIds={eligible} stableId={stableId} disabled={disabled} onChange={setChain}/>
        <button type="button" disabled={disabled} onClick={() => setChain()}>改为继承顺位</button>
      </> : inherited.map(([name, ids]) => {
        const chain = ids.filter(id => eligible.has(id) && id !== stableId);
        if (stableId) chain.push(stableId);
        return <div className="wander-route-period" key={name}>
          <strong>{name}</strong><p>{chain.map(label).join(' → ') || '尚未配置'}</p>
          <button type="button" disabled={disabled || !chain.length} onClick={() => setChain(chain)}>以此顺位单独调整</button>
        </div>;
      })}
    </div>}
  </details>;
}

export default function WanderRoutes(props: Props) {
  const nodes = props.config.groups.flatMap(group => group.nodes.map(node => ({node, group})));
  const mainIds = new Set(stages.map(([id]) => id));
  const personaMode = props.config.persona_expression?.mode ?? 'legacy';
  const includeInternal = props.config.persona_expression?.include_persona_internal ?? true;
  return <section className="api-section wander-routes" aria-label="漫想供应顺位">
    {personaMode !== 'legacy' && <p className="api-notice" role="status">
      当前已启用「{personaMode === 'unified' ? '一键全统一（跟随主聊天大脑）' : '主聊与次级分开设置'}」：{includeInternal ? '漫想表达与 8 项漫想内部人格节点' : '漫想最终表达与小红书表达'}均由“主大脑与表达”页统一入口接管。
    </p>}
    {stages.map(([id, title, description]) => {
      const entry = nodes.find(({node}) => node.id === id);
      return entry && <RouteRow key={id} {...props} {...entry} title={title} description={description}/>;
    })}
    {[
      {title:'具体活动', entries:nodes.filter(({node}) => node.function_family === 'wander' && !mainIds.has(node.id))},
      {title:'共用的意图与工具判断', entries:nodes.filter(({node}) => sharedTools.includes(node.id))},
    ].map(({title,entries}) => <details key={title} className="wander-route-group">
      <summary>{title}<small>{entries.length} 项</small></summary>
      {entries.map(entry => <RouteRow key={entry.node.id} {...entry} {...props}/>)}
    </details>)}
  </section>;
}
