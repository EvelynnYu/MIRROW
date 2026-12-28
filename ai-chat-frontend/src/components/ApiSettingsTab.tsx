import { useEffect, useRef, useState } from 'react';
import MainChatModelSettings from './MainChatModelSettings';
import ExpressionModelSettings from './api-sources/ExpressionModelSettings';
import PrivacyTrustedSettings from './api-sources/PrivacyTrustedSettings';
import GoogleCreditPanel from './api-sources/GoogleCreditPanel';
import { showToast } from './Toast';
import TaskPolicyTree from './api-sources/TaskPolicyTree';
import WanderRoutes from './api-sources/WanderRoutes';
import SourceHealth from './api-sources/SourceHealth';
import StationPanel from './api-sources/StationPanel';
import ApiCallsMonitor from './monitor/ApiCallsMonitor';
import RoutingCoverage from './api-sources/RoutingCoverage';
import { apiRequest, newId, profileDefaults, type ApiConfig, type ModelSource, type Station } from './api-sources/apiSourcesApi';
import './api-sources/ApiSources.css';
import { credentialReady, sourceTestLabel, stationForSave, type SourceTestResult } from './api-sources/sourceCredentials';
import { useMainChatModel } from '../hooks/useMainChatModel';

export type ApiSettingsPage = 'expression' | 'wander' | 'tasks' | 'sources' | 'calls';

function hasAdvancedRouting(cfg: ApiConfig): boolean {
  const readyStationCount = cfg.stations.filter(s => s.enabled && credentialReady(s)).length;
  if (readyStationCount >= 2) return true;
  if (cfg.persona_expression?.mode && cfg.persona_expression.mode !== 'legacy') return true;
  const policies = Object.values(cfg.policies ?? {});
  if (policies.some(policy => policy.peak_enabled || policy.inherit_from !== 'main')) return true;
  if (Object.keys(cfg.overrides ?? {}).length > 0) return true;
  return false;
}

export default function ApiSettingsTab({
  sourcesOnly = false,
  initialPage,
}: {
  sourcesOnly?: boolean;
  initialPage?: ApiSettingsPage;
} = {}) {
  const [config, setConfig] = useState<ApiConfig | null>(null);
  const [page, setPage] = useState<ApiSettingsPage>(sourcesOnly ? 'sources' : (initialPage || 'expression'));
  const [simpleMode, setSimpleMode] = useState<boolean | null>(null);
  useEffect(() => {
    if (!sourcesOnly && initialPage) {
      setPage(initialPage);
    }
  }, [sourcesOnly, initialPage]);
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [testing, setTesting] = useState('');
  const [testResults, setTestResults] = useState<Record<string, string>>({});
  const [confirmReload, setConfirmReload] = useState(false);
  const inFlight = useRef(false);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;
  const { state: mainModelState } = useMainChatModel();
  useEffect(() => {
    const controller = new AbortController();
    let mounted = true;
    const timeout = window.setTimeout(() => controller.abort(), 20000);
    void apiRequest<ApiConfig>('config', { signal: controller.signal })
      .then(result => {
        if (!mounted) return;
        setConfig(result);
        setSimpleMode(current => current === null ? (!sourcesOnly && !hasAdvancedRouting(result)) : current);
      })
      .catch(cause => { if (mounted) setError(controller.signal.aborted ? '后端响应超时，请重新读取。' : cause instanceof Error ? cause.message : '读取失败'); })
      .finally(() => window.clearTimeout(timeout));
    return () => { mounted = false; window.clearTimeout(timeout); controller.abort(); };
  }, [sourcesOnly]);

  useEffect(() => {
    const syncMainModel = () => {
      if (inFlight.current) return;
      void apiRequest<ApiConfig>('config')
        .then(latest => {
          setConfig(current => {
            if (!current || !dirtyRef.current) return latest;
            return { ...current, persona_expression_catalog: latest.persona_expression_catalog };
          });
        })
        .catch(() => undefined);
    };
    window.addEventListener('mirrow-main-chat-model-changed', syncMainModel);
    return () => window.removeEventListener('mirrow-main-chat-model-changed', syncMainModel);
  }, []);

  const change = (next: ApiConfig) => { setConfig(next); setDirty(true); setError(''); setTestResults({}); };
  const updateStation = (id: string, changes: Partial<Station>) => {
    if (config) change({ ...config, stations: config.stations.map(station => station.id === id ? { ...station, ...changes } : station) });
  };
  const updateModel = (station: Station, id: string, changes: Partial<ModelSource>) => updateStation(station.id, { models: station.models.map(model => model.id === id ? { ...model, ...changes } : model) });
  const save = async () => {
    if (!config || inFlight.current) return;
    inFlight.current = true; setBusy(true); setError('');
    try {
      const body = { revision: config.revision, timeout_seconds: config.timeout_seconds, chains: config.chains, overrides: config.overrides,
        policies: config.policies ?? {}, assignments: config.assignments ?? {},
        persona_expression: config.persona_expression ?? { mode: 'legacy', secondary_source_id: null, fallback_source_ids: [], include_persona_internal: true, fallback_to_stable_flash: false },
        ...(config.privacy_protection ? { privacy_protection: config.privacy_protection } : {}),
        ...(config.trusted_media ? { trusted_media: config.trusted_media } : {}),
        stations: config.stations.map(station => stationForSave(station, keys[station.id])) };
      const saved = await apiRequest<ApiConfig>('config', { method: 'PUT', body: JSON.stringify(body) });
      setConfig(saved); setKeys({}); setDirty(false); setTestResults({});
      window.dispatchEvent(new Event('mirrow-main-chat-model-changed'));
      showToast('success', 'API 配置已保存，从下一次任务或聊天生效');
    } catch (cause) { setError(cause instanceof Error ? cause.message : '保存失败'); }
    finally { setBusy(false); inFlight.current = false; }
  };
  const reload = async () => {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true);
    try {
      const loaded = await apiRequest<ApiConfig>('config');
      setConfig(loaded);
      setSimpleMode(current => current === null ? (!sourcesOnly && !hasAdvancedRouting(loaded)) : current);
      setKeys({}); setDirty(false); setError(''); setTestResults({}); setConfirmReload(false);
    }
    catch (cause) { setError(cause instanceof Error ? cause.message : '读取失败'); }
    finally { setBusy(false); inFlight.current = false; }
  };
  const test = async (id: string) => {
    if (inFlight.current) return;
    inFlight.current = true; setTesting(id);
    try {
      const result = await apiRequest<SourceTestResult>(`test/${encodeURIComponent(id)}`, { method: 'POST', signal: AbortSignal.timeout(35000) });
      setTestResults(old => ({ ...old, [id]: sourceTestLabel(result) }));
    } catch (cause) { setTestResults(old => ({ ...old, [id]: cause instanceof Error ? cause.message : '测试失败' })); }
    finally { setTesting(''); inFlight.current = false; }
  };
  const modelInUse = (id: string) => config && (
    [...Object.values(config.chains), ...Object.values(config.overrides), ...Object.values(config.policies??{}).flatMap(p=>[p.constant,p.peak,p.valley??[]])].some(chain => chain.includes(id))
    || config.persona_expression?.secondary_source_id === id
    || (config.persona_expression?.fallback_source_ids?.includes(id) ?? false)
    || (config.trusted_media?.visual_sources?.includes(id) ?? false)
    || (config.trusted_media?.audio_sources?.includes(id) ?? false)
  );
  const addStation = () => {
    if (!config) return;
    const id = newId('relay');
    change({ ...config, stations: [...config.stations, { id, name: '新中转站', base_url: 'https://', protocol: 'openai-chat', key_env: `MIRROW_RELAY_KEY_${id.toUpperCase()}`, enabled: true, models: [] }] });
  };
  const applyMinimalFromSimple = () => {
    if (!config) return;
    const categories = (config.categories ?? []).filter(c => c.id !== 'main');
    const tierNodeIds = new Set(categories.flatMap(c => c.groups.flatMap(g => g.nodes.map(n => n.id))));
    const nextOverrides = Object.fromEntries(
      Object.entries(config.overrides).filter(([nodeId]) => !tierNodeIds.has(nodeId)),
    );
    const nextPolicies = { ...(config.policies ?? {}) };
    for (const cat of categories) {
      const chainKey = cat.id === 'high' ? 'sentinel' : 'structured';
      const baseChain = config.chains[chainKey]?.length ? config.chains[chainKey] : ['direct_flash'];
      const prev = nextPolicies[cat.id] ?? {
        inherit_from: null,
        peak_enabled: false,
        constant: [...baseChain],
        peak: [],
        valley: null,
        schedule: 'official' as const,
        windows: [{ start: '09:00', end: '12:00' }, { start: '14:00', end: '18:00' }],
        weekdays: [0, 1, 2, 3, 4],
        holiday_dates: [],
      };
      nextPolicies[cat.id] = { ...prev, inherit_from: 'main', peak_enabled: false };
    }
    change({
      ...config,
      policies: nextPolicies,
      overrides: nextOverrides,
      assignments: {},
    });
    showToast('success', '已设好「后台全跟随主大脑」，记得点击上方「保存配置」生效');
  };

  const renderSourcesSection = () => config && (
    <section className="api-section"><SourceHealth revision={config.revision}/><div className="api-section-title"><div><h4>模型来源列表</h4><p>配置 API 站点与密钥，再管理各个站点的模型顺位。</p></div><button type="button" disabled={busy || !!testing} onClick={addStation}>＋ 中转站</button></div>
      {config.stations.map(station => <StationPanel key={station.id} station={station} pendingKey={!!keys[station.id]}>
        <fieldset disabled={busy || !!testing}><div className="api-field-grid"><label>站点名称<input value={station.name} onChange={event => updateStation(station.id, { name: event.target.value })} maxLength={100}/></label><label>接口协议<select value={station.protocol} onChange={event => updateStation(station.id, { protocol: event.target.value })}><option value="openai-chat">OpenAI Chat 兼容</option><option value="openai-responses">OpenAI Responses 兼容</option><option value="gemini-native">Gemini 原生</option></select></label><label className="api-wide">接口地址<input type="url" value={station.base_url} placeholder="https://api.example.com/v1" onChange={event => updateStation(station.id, { base_url: event.target.value })}/></label><label className="api-wide">API Key<input type="password" autoComplete="new-password" value={keys[station.id] ?? ''} placeholder={station.key_configured ? '已配置；留空保留，填写则替换' : '填写该站点的密钥'} onChange={event => { setKeys(old => ({ ...old, [station.id]: event.target.value })); setDirty(true); }}/></label></div>
          <details className="api-advanced"><summary>后端配置与站点操作</summary><label>密钥环境变量<input value={station.key_env} onChange={event => updateStation(station.id, { key_env: event.target.value })}/></label><label className="api-check"><input type="checkbox" checked={station.enabled} onChange={event => updateStation(station.id, { enabled: event.target.checked })}/>启用这个站点</label><label className="api-check"><input type="checkbox" checked={!!station.trusted} onChange={event => updateStation(station.id, { trusted: event.target.checked })}/>信任此渠道（允许传输原声与摄像头画面；{station.default_trusted ? '官方／本机默认信任' : '中转站默认不信任'}）</label><button type="button" disabled={station.models.some(model => modelInUse(model.id))} onClick={() => change({ ...config, stations: config.stations.filter(item => item.id !== station.id) })}>移除站点</button><small>顺位正在使用的站点需先从对应列表移除。</small></details>
          <div className="api-model-list">{station.models.map(model => <div className="api-model" key={model.id}><div className="api-model-header"><strong>{model.label}</strong><button type="button" disabled={dirty || !credentialReady(station) || !station.enabled || !model.enabled} onClick={() => void test(model.id)}>{testing === model.id ? '检查中…' : station.id === 'openai_official' ? '检查连接与型号' : '生成测试（计费）'}</button></div><div className="api-field-grid"><label>显示名称<input value={model.label} onChange={event => updateModel(station, model.id, { label: event.target.value })}/></label><label>模型名<input value={model.model} placeholder="站点要求的完整 model 名" onChange={event => updateModel(station, model.id, { model: event.target.value })}/></label><label className="api-wide">模型适配<select value={model.profile} onChange={event => updateModel(station, model.id, { profile: event.target.value, ...profileDefaults(event.target.value) })}>{Object.entries(config.profiles).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label></div>
            <details className="api-advanced"><summary>高级适配与模型操作</summary><div className="api-field-grid"><label>该来源等待上限（秒）<input type="number" min={5} max={600} placeholder="沿用任务设置" value={model.attempt_timeout_seconds ?? ''} onChange={event => updateModel(station, model.id, { attempt_timeout_seconds: event.target.value === '' ? null : Number(event.target.value) })}/><small>留空沿用任务设置；有效等待时间不超过任务自身上限。</small></label><label>结构化输出<select value={model.json_mode} onChange={event => updateModel(station, model.id, { json_mode: event.target.value })}><option value="prompt">提示词 JSON ＋本地校验</option><option value="json_object">原生 JSON Object ＋本地校验</option></select></label><label>思考模式<select disabled={station.protocol !== 'openai-chat' || !['qwen', 'siliconflow-qwen', 'siliconflow-deepseek', 'deepseek', 'glm'].includes(model.profile)} value={model.thinking} onChange={event => updateModel(station, model.id, { thinking: event.target.value })}><option value="default">按模型默认</option><option value="off">关闭</option><option value="on">开启</option></select><small>仅已支持的 Chat 适配发送开关；其他协议保留模型默认。</small></label><label>系统说明角色<select value={model.system_role} onChange={event => updateModel(station, model.id, { system_role: event.target.value })}><option value="system">system</option><option value="developer">developer</option><option value="user">并入 user，保留说明</option></select></label></div><label className="api-check"><input type="checkbox" checked={model.sampling} onChange={event => updateModel(station, model.id, { sampling: event.target.checked })}/>发送采样参数</label><label className="api-check"><input type="checkbox" checked={model.enabled} onChange={event => updateModel(station, model.id, { enabled: event.target.checked })}/>启用这个模型</label><button type="button" disabled={!!modelInUse(model.id)} onClick={() => updateStation(station.id, { models: station.models.filter(item => item.id !== model.id) })}>移除模型</button></details>
            {testResults[model.id] && <p className="api-test-result" role="status">{testResults[model.id]}</p>}
          </div>)}</div><button type="button" className="api-add" onClick={() => updateStation(station.id, { models: [...station.models, { id: newId('model'), label: '新模型', model: '', profile: 'generic', ...profileDefaults('generic'), enabled: true }] })}>＋ 添加模型</button>
        </fieldset></StationPanel>)}
      <p className="api-footnote">API 密钥只保存在后端 .env；页面仅显示是否配置。目录检查不生成内容；生成测试会发送独立请求，并计入调用记录。</p>
    </section>
  );

  const activeMainProfile = mainModelState?.profiles.find(p => p.id === mainModelState.active_profile_id);
  const activeMainLabel = activeMainProfile ? (activeMainProfile.group_label || activeMainProfile.label) : '尚未选择';
  const isSimple = !sourcesOnly && simpleMode === true;
  const isSimpleRouting = config ? !hasAdvancedRouting(config) : false;

  return <div className="api-settings">
    <header className="api-settings-heading"><h3>API 配置</h3></header>
    {!sourcesOnly && config && (
      <div className="api-overview-bar">
        <div className="api-overview-copy">
          <span>当前主大脑：<strong>{activeMainLabel}</strong></span>
          <span className="api-overview-pill">{isSimpleRouting ? '极简单源' : '自定义分档'}</span>
        </div>
        <button type="button" onClick={() => setSimpleMode(!isSimple)}>
          {isSimple ? '展开高级分档与监控 →' : '切换简洁视图'}
        </button>
      </div>
    )}
    {config && <div className="api-save-bar"><span>{dirty ? '有未保存的修改' : '与后端配置同步'}</span><div><button type="button" disabled={busy || !!testing} onClick={() => dirty ? setConfirmReload(true) : void reload()}>重新载入 .env</button><button type="button" className="api-primary" disabled={!dirty || busy || !!testing} onClick={() => void save()}>{busy ? '保存中…' : '保存配置'}</button></div></div>}
    {!sourcesOnly && !isSimple && <div className="api-policy-tabs" role="tablist" aria-label="API设置页面">{([['expression','主大脑与表达'],['wander','漫想'],['tasks','内部任务'],['sources','模型来源'],['calls','线路记录']] as const).map(([id,label])=><button key={id} type="button" role="tab" aria-selected={page===id} onClick={()=>setPage(id)}>{label}</button>)}</div>}
    {confirmReload && <div className="api-notice" role="status">重新载入会放弃本页未保存的修改。<button type="button" disabled={busy} onClick={() => void reload()}>放弃并载入</button><button type="button" onClick={() => setConfirmReload(false)}>继续编辑</button></div>}
    {error && <p className="api-error" role="alert">{error}</p>}
    {!sourcesOnly && !isSimple && page === 'expression' && <>
      <section className="api-section"><MainChatModelSettings/></section>
      <section className="api-section"><GoogleCreditPanel/></section>
    </>}
    {!config && <p role="status">{error ? <button type="button" onClick={() => void reload()}>重新读取</button> : '正在读取线路配置…'}</p>}
    {config && isSimple && (
      <div className="api-simple-stack">
        {renderSourcesSection()}
        <section className="api-section"><MainChatModelSettings/></section>
        <section className="api-section api-simple-policy">
          <div className="api-section-title">
            <div>
              <h4>后台模型快速策略</h4>
              <p>只配置了一个主力站点时，可让记忆、日记和工具后台队列全部跟随主大脑，省心开聊。</p>
            </div>
            <button type="button" disabled={busy || !!testing} onClick={applyMinimalFromSimple}>
              一键极简（后台全部跟随主大脑）
            </button>
          </div>
          <div className="api-simple-policy-footer">
            <button type="button" onClick={() => setSimpleMode(false)}>
              需要按任务分档或查看调用账单？展开完整设置 →
            </button>
          </div>
        </section>
      </div>
    )}
    {config && !isSimple && <>
    {page==='wander' && <WanderRoutes config={config} disabled={busy || !!testing} onChange={change}/>}
    {page==='sources' && renderSourcesSection()}
    {page==='expression'&&<>
      <section className="api-section"><ExpressionModelSettings config={config} disabled={busy || !!testing} onChange={change}/></section>
      <section className="api-section"><PrivacyTrustedSettings config={config} disabled={busy || !!testing} onChange={change}/></section>
    </>}
    {page==='tasks'&&<section className="api-section"><div className="api-section-title"><div><h4>后台模型供应链（按智力档位）</h4><p>按智力档位统一供应队列（深度日结 / 记忆编码 / 轻量工具）；开源部署可一键跟随主大脑，必要时再展开单节点例外。</p></div></div>
      <TaskPolicyTree config={config} disabled={busy || !!testing} onChange={change}/>
      <RoutingCoverage/>
      <label className="api-timeout">单个来源等待上限<select disabled={busy || !!testing} value={config.timeout_seconds} onChange={event => change({ ...config, timeout_seconds: Number(event.target.value) })}>{[30, 60, 90, 120, 180, 300, 600, ...(![30, 60, 90, 120, 180, 300, 600].includes(config.timeout_seconds) ? [config.timeout_seconds] : [])].map(value => <option key={value} value={value}>{value} 秒</option>)}</select></label><p className="api-footnote">正在运行的任务保留开始时的来源快照。整条链的等待预算按启用来源数计算；列表耗尽会如实报告失败。</p>
    </section>}
    {page==='calls'&&<section className="api-section"><p className="api-footnote">独立 API 诊断，不进入聊天、记忆或上下文。空返回与明确拒绝分别统计。</p>{page==='calls'&&<ApiCallsMonitor/>}</section>}
    </>}
  </div>;
}
