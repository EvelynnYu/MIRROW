import SourceChain from './SourceChain';
import {sourceOptions} from './apiSourcesApi';
import type {ApiConfig, CategoryPolicy, TaskCategory} from './apiSourcesApi';

export default function TaskNodeDirectory({
  config, category, policy, stored, disabled, onChange,
  availableCategories = [{id: 'high', label: '高缓存命中率'}, {id: 'low', label: '低缓存命中率'}],
  stableId = 'direct_flash',
}: {
  config: ApiConfig; category: TaskCategory; policy: CategoryPolicy; stored: boolean;
  disabled: boolean; onChange: (value: ApiConfig) => void;
  availableCategories?: Array<{id: string; label: string}>;
  stableId?: string;
}) {
  const familyOf = (node: TaskCategory['groups'][number]['nodes'][number], label: string) => node.function_label ?? label.split(' · ')[0];
  const functions = [...new Set(category.groups.flatMap(group => group.nodes.map(node => familyOf(node, group.label))))];
  const tierSingleInherited = category.id === 'dayend_deep' && stored;
  return <div className="api-category-nodes">{functions.map(name => <details key={name}>
    <summary>{name}</summary>
    {category.groups.map(group => {
      const nodes = group.nodes.filter(node => familyOf(node, group.label) === name);
      if (!nodes.length) return null;
      return <details className="api-node-list" key={group.id}>
        <summary>{group.label} · {nodes.length} 节点</summary>
        <p className="api-footnote">{group.description}</p>
        <label>所属档位（本处节点）<select value={category.id} disabled={disabled} onChange={event => {
          const assignments = {...config.assignments};
          nodes.forEach(node => { assignments[node.id] = event.target.value; });
          onChange({...config, assignments});
        }}>{availableCategories.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
        {nodes.map(node => <details className="api-node" key={node.id}>
          <summary><span>{node.label}</span><small>{node.single_source ? (config.overrides[node.id] ? '独立单来源' : tierSingleInherited ? '跟随深度日结首选（单源）' : '独立单来源（未指定）') : config.overrides[node.id] ? '独立顺位' : stored ? '继承本档队列' : '现有任务组顺位'}</small></summary>
          <p className="api-node-description">{node.description ?? group.description}</p>
          {node.single_source ? <label>复审来源（无自动回退）<select disabled={disabled} value={config.overrides[node.id]?.[0] ?? ''} onChange={event => {
            const overrides = {...config.overrides};
            if (event.target.value) overrides[node.id] = [event.target.value];
            else delete overrides[node.id];
            onChange({...config, overrides});
          }}><option value="">{tierSingleInherited ? '默认：跟随深度日结首选（单源不自动回退）' : '待配置，复审暂停'}</option>{sourceOptions(config).map(source => {
            const model = source.station.models.find(item => item.id === source.id)!;
            const roles = model.roles?.length ? model.roles : ['internal'];
            return <option key={source.id} value={source.id} disabled={source.disabled || !roles.includes('internal') || (!!model.allowed_nodes?.length && !model.allowed_nodes.includes(node.id))}>{source.label}</option>;
          })}</select></label> : <><label className="api-check"><input type="checkbox" disabled={disabled} checked={!!config.overrides[node.id]} onChange={event => {
            const overrides = {...config.overrides};
            if (event.target.checked) overrides[node.id] = [...(stored ? (policy.constant?.length ? policy.constant : ['direct_flash']) : config.chains[group.id] ?? policy.constant)];
            else delete overrides[node.id];
            onChange({...config, overrides});
          }}/>独立常驻顺位</label>
          {config.overrides[node.id] && <SourceChain config={config} value={config.overrides[node.id]} stableId={stableId} disabled={disabled} onChange={value => onChange({...config, overrides:{...config.overrides, [node.id]:value}})}/>}</>}
        </details>)}
      </details>;
    })}
  </details>)}</div>;
}
