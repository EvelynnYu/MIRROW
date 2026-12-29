import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { getApiBase } from '../config';
import type { Persona } from '../types';
import type {
  SemanticMemoryStatus,
  SemanticMirrorMode,
  SetupStatusPayload,
} from './SetupModulesHub';
import './QuickSetupWizard.css';

type ProviderPreset = 'deepseek' | 'openai_compat' | 'glm' | 'ollama';

const PRESET_OPTIONS: Array<{
  id: ProviderPreset;
  title: string;
  hint: string;
  stationName: string;
  baseUrl: string;
  modelName: string;
}> = [
  {
    id: 'deepseek',
    title: 'DeepSeek 官方',
    hint: '填入官方 Key 即可直连对话',
    stationName: 'DeepSeek 官方',
    baseUrl: 'https://api.deepseek.com/v1',
    modelName: 'deepseek-chat',
  },
  {
    id: 'openai_compat',
    title: 'OpenAI 兼容中转站',
    hint: '填写中转站地址 + Key + 模型名',
    stationName: '我的主模型站点',
    baseUrl: '',
    modelName: '',
  },
  {
    id: 'glm',
    title: '智谱 GLM',
    hint: '国内直连，填智谱 API Key',
    stationName: '智谱 GLM',
    baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    modelName: 'glm-4-plus',
  },
  {
    id: 'ollama',
    title: '本地 Ollama（免 Key）',
    hint: '连接本机 11434 端口运行本地模型',
    stationName: '本地 Ollama',
    baseUrl: 'http://127.0.0.1:11434/v1',
    modelName: 'qwen2.5:14b',
  },
];

const DEFAULT_AI_NAME = 'AI';
const DEFAULT_AI_PROMPT =
  '你是真诚、细腻、愿意长久陪伴的对话伙伴，与对方在真实生活里自然交流与分享感受。';

interface Props {
  open: boolean;
  nightMode: boolean;
  initialPersona: Persona;
  setupStatus: SetupStatusPayload | null;
  onDismiss: () => void;
  onCompleted: () => Promise<void> | void;
  showToast?: (type: 'success' | 'error', msg: string) => void;
}

export default function QuickSetupWizard({
  open,
  nightMode,
  initialPersona,
  setupStatus,
  onDismiss,
  onCompleted,
  showToast,
}: Props) {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [userName, setUserName] = useState('');
  const [aiName, setAiName] = useState(DEFAULT_AI_NAME);
  const [aiPrompt, setAiPrompt] = useState(DEFAULT_AI_PROMPT);
  const [preset, setPreset] = useState<ProviderPreset>('deepseek');
  const [stationName, setStationName] = useState('DeepSeek 官方');
  const [baseUrl, setBaseUrl] = useState('https://api.deepseek.com/v1');
  const [apiKey, setApiKey] = useState('');
  const [modelName, setModelName] = useState('deepseek-chat');
  const [followMainBackground, setFollowMainBackground] = useState(true);
  const [wanderEnabled, setWanderEnabled] = useState(false);
  const [sentinelEnabled, setSentinelEnabled] = useState(false);
  const [semanticStatus, setSemanticStatus] = useState<SemanticMemoryStatus | null>(null);
  const [semanticMirror, setSemanticMirror] = useState<SemanticMirrorMode>('auto');
  const [semanticStarting, setSemanticStarting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return;
    setStep(1);
    setError('');
    setApiKey('');
    const existingName = (initialPersona?.name || '').trim();
    const existingPrompt = (initialPersona?.systemPrompt || '').trim();
    setAiName(existingName && existingName !== 'AI助手' && existingName !== 'AI' ? existingName : DEFAULT_AI_NAME);
    setAiPrompt(existingPrompt || DEFAULT_AI_PROMPT);
    setWanderEnabled(setupStatus ? Boolean(setupStatus.wander_enabled) : false);
    setSentinelEnabled(setupStatus ? Boolean(setupStatus.sentinel_enabled) : false);
    setSemanticStatus(setupStatus?.semantic_memory ?? null);
  }, [open, initialPersona, setupStatus]);

  useEffect(() => {
    if (!open || step !== 3) return;
    let cancelled = false;
    void fetch(`${getApiBase()}/api/setup/semantic-memory/status`, { cache: 'no-store' })
      .then(res => (res.ok ? res.json() : null))
      .then((data: SemanticMemoryStatus | null) => {
        if (!cancelled && data) setSemanticStatus(data);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [open, step]);

  useEffect(() => {
    if (!open) return;
    const state = semanticStatus?.state;
    if (state !== 'downloading' && state !== 'verifying') return;
    let stopped = false;
    const timer = window.setInterval(() => {
      void fetch(`${getApiBase()}/api/setup/semantic-memory/status`, { cache: 'no-store' })
        .then(res => (res.ok ? res.json() : null))
        .then((data: SemanticMemoryStatus | null) => {
          if (stopped || !data) return;
          setSemanticStatus(data);
          if (data.ready && data.state === 'ready') {
            window.dispatchEvent(new Event('mirrow-setup-changed'));
            showToast?.('success', '本地语义记忆已下载、校验并启用');
          }
        })
        .catch(() => {});
    }, 1500);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [open, semanticStatus?.state, showToast]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !saving) {
        event.preventDefault();
        onDismiss();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, saving, onDismiss]);

  if (!open) return null;

  const hasMainModel = Boolean(setupStatus?.has_main_model);
  const isLocalUrl = (() => {
    try {
      const host = new URL(baseUrl.trim()).hostname.toLowerCase();
      return host === '127.0.0.1' || host === 'localhost' || host === '::1';
    } catch {
      return false;
    }
  })();

  const applyPreset = (id: ProviderPreset) => {
    const chosen = PRESET_OPTIONS.find(p => p.id === id) || PRESET_OPTIONS[0];
    setPreset(id);
    setStationName(chosen.stationName);
    setBaseUrl(chosen.baseUrl);
    setModelName(chosen.modelName);
    setError('');
  };

  const validateStep2 = (): boolean => {
    const hasAnyInput = Boolean(apiKey.trim() || (preset === 'ollama' && modelName.trim()) || (isLocalUrl && modelName.trim()));
    if (!hasAnyInput) {
      if (hasMainModel) return true;
      // Allow skipping API only if user explicitly dismisses; in step 2 remind clearly unless already ready or Ollama.
      if (!apiKey.trim() && preset !== 'ollama' && !isLocalUrl) {
        setError('请填入 API Key，或选择「本地 Ollama（免 Key）」，也可点击左下角先跳过。');
        return false;
      }
    }
    if (!baseUrl.trim() || !/^https?:\/\//i.test(baseUrl.trim())) {
      setError('请填写以 http:// 或 https:// 开头的接口地址');
      return false;
    }
    if (!modelName.trim()) {
      setError('请填写模型名称（例如 deepseek-chat 或站点支持的型号）');
      return false;
    }
    setError('');
    return true;
  };

  const goNext = () => {
    if (step === 1) {
      setError('');
      setStep(2);
      return;
    }
    if (step === 2) {
      if (validateStep2()) setStep(3);
    }
  };

  const handleSetupSemanticMemory = async () => {
    if (semanticStarting) return;
    setSemanticStarting(true);
    try {
      const res = await fetch(`${getApiBase()}/api/setup/semantic-memory/setup`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mirror: semanticMirror }),
      });
      const data = (await res.json().catch(() => null)) as SemanticMemoryStatus | null;
      if (!res.ok || !data) {
        throw new Error('启动语义模型初始化失败');
      }
      setSemanticStatus(data);
      if (data.ready) {
        window.dispatchEvent(new Event('mirrow-setup-changed'));
        showToast?.('success', '本地语义记忆已就绪');
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '启动语义模型初始化失败');
    } finally {
      setSemanticStarting(false);
    }
  };

  const semanticState = semanticStatus?.state ?? 'needs_download';
  const semanticBusy = semanticStarting || semanticState === 'downloading' || semanticState === 'verifying';
  const semanticBadgeText =
    semanticState === 'ready'
      ? '已就绪'
      : semanticState === 'downloading'
        ? '下载中'
        : semanticState === 'verifying'
          ? '校验中'
          : semanticState === 'needs_enable'
            ? '待启用'
            : semanticState === 'error'
              ? '出错可重试'
              : semanticState === 'missing_packages'
                ? '缺依赖'
                : '待下载启用';
  const semanticButtonText =
    semanticState === 'downloading'
      ? '正在下载模型…'
      : semanticState === 'verifying'
        ? '正在校验向量计算…'
        : semanticState === 'needs_enable'
          ? '立即校验并启用'
          : semanticState === 'error'
            ? '重试下载并启用'
            : '一键下载、校验并启用';

  const handleFinish = async () => {
    if (saving) return;
    setError('');
    const shouldConfigureModel = Boolean(apiKey.trim() || ((preset === 'ollama' || isLocalUrl) && modelName.trim()));
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {
        user_name: userName.trim(),
        ai_name: aiName.trim(),
        ai_prompt: aiPrompt.trim(),
        follow_main_background: followMainBackground,
        wander_enabled: wanderEnabled,
        sentinel_enabled: sentinelEnabled,
      };
      if (shouldConfigureModel) {
        payload.provider_preset = preset;
        payload.station_name = stationName.trim();
        payload.base_url = baseUrl.trim();
        payload.api_key = apiKey.trim();
        payload.model_name = modelName.trim();
      }
      const res = await fetch(`${getApiBase()}/api/setup/quick-apply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : '保存快速配置失败');
      }
      window.dispatchEvent(new Event('mirrow-main-chat-model-changed'));
      window.dispatchEvent(new Event('mirrow-setup-changed'));
      await onCompleted();
      showToast?.('success', '快速配置已完成，可以开始聊天了');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存快速配置失败');
    } finally {
      setSaving(false);
    }
  };

  return createPortal(
    <div className="quick-setup-backdrop" onClick={() => { if (!saving) onDismiss(); }}>
      <section
        className={`quick-setup-dialog${nightMode ? ' night-mode' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label="MIRROW 快速启用向导"
        onClick={event => event.stopPropagation()}
      >
        <header className="quick-setup-header">
          <div>
            <span className="quick-setup-eyebrow">MIRROW · QUICK SETUP</span>
            <h3>3 步完成初始配置</h3>
            <p>先用 1 组主模型快速开聊，漫想、手环等扩展都可以以后再慢慢加。</p>
          </div>
          <button
            type="button"
            className="quick-setup-close"
            disabled={saving}
            onClick={onDismiss}
            aria-label="关闭快速启用向导"
          >
            ×
          </button>
        </header>

        <div className="quick-setup-steps" role="tablist" aria-label="向导步骤">
          <button type="button" className={`quick-setup-step-pill${step === 1 ? ' active' : ''}`} onClick={() => setStep(1)}>
            1 · 认识彼此
          </button>
          <button type="button" className={`quick-setup-step-pill${step === 2 ? ' active' : ''}`} onClick={() => setStep(2)}>
            2 · 接通大模型
          </button>
          <button type="button" className={`quick-setup-step-pill${step === 3 ? ' active' : ''}`} onClick={() => setStep(3)}>
            3 · 记忆与自主开关
          </button>
        </div>

        <div className="quick-setup-body">
          {step === 1 && (
            <>
              <label className="quick-setup-field">
                你的称呼（可选）
                <input
                  value={userName}
                  maxLength={60}
                  onChange={event => setUserName(event.target.value)}
                  placeholder="例如你的昵称"
                />
              </label>
              <label className="quick-setup-field">
                AI 伙伴名字
                <input
                  value={aiName}
                  maxLength={60}
                  onChange={event => setAiName(event.target.value)}
                  placeholder="例如 AI"
                />
              </label>
              <label className="quick-setup-field">
                基础人设设定
                <textarea
                  rows={4}
                  maxLength={4000}
                  value={aiPrompt}
                  onChange={event => setAiPrompt(event.target.value)}
                />
                <small>稍后随时可以在顶部「人设卡」里细调形象、头像和完整设定。</small>
              </label>
            </>
          )}

          {step === 2 && (
            <>
              {hasMainModel && (
                <div className="quick-setup-ready-banner" role="status">
                  已检测到可用主大脑（{setupStatus?.active_main_model_label || '已就绪'}）。如果只是调整人设或开关，可直接点「下一步」保留现有线路。
                </div>
              )}
              <div className="quick-setup-presets" role="group" aria-label="常用模型服务商预设">
                {PRESET_OPTIONS.map(opt => (
                  <button
                    key={opt.id}
                    type="button"
                    className={`quick-setup-preset${preset === opt.id ? ' active' : ''}`}
                    onClick={() => applyPreset(opt.id)}
                  >
                    <strong>{opt.title}</strong>
                    <small>{opt.hint}</small>
                  </button>
                ))}
              </div>
              <label className="quick-setup-field">
                站点名称（仅方便你辨认）
                <input
                  value={stationName}
                  maxLength={100}
                  onChange={event => setStationName(event.target.value)}
                />
              </label>
              <label className="quick-setup-field">
                接口地址（Base URL）
                <input
                  type="url"
                  value={baseUrl}
                  onChange={event => setBaseUrl(event.target.value)}
                  placeholder="https://api.example.com/v1"
                />
              </label>
              <label className="quick-setup-field">
                API Key{preset === 'ollama' || isLocalUrl ? '（本地模型可留空）' : ''}
                <input
                  type="password"
                  autoComplete="new-password"
                  value={apiKey}
                  onChange={event => setApiKey(event.target.value)}
                  placeholder={preset === 'ollama' || isLocalUrl ? '本地接口可不填' : '粘贴密钥，仅保存在本地 .env'}
                />
              </label>
              <label className="quick-setup-field">
                模型名（Model ID）
                <input
                  value={modelName}
                  maxLength={200}
                  onChange={event => setModelName(event.target.value)}
                  placeholder="例如 deepseek-chat / gpt-4o"
                />
              </label>
              <label className="quick-setup-check">
                <input
                  type="checkbox"
                  checked={followMainBackground}
                  onChange={event => setFollowMainBackground(event.target.checked)}
                />
                <span>让记忆、日记与后台结构化任务统一跟随这个主大脑（新人推荐勾选；日后随时可在「设置 → API 配置」细分成省钱档位）</span>
              </label>
            </>
          )}

          {step === 3 && (
            <>
              <div className="quick-setup-toggle-card">
                <label className="quick-setup-check">
                  <input
                    type="checkbox"
                    checked={wanderEnabled}
                    onChange={event => setWanderEnabled(event.target.checked)}
                  />
                  <span><strong>开启「漫想模式」</strong>（新部署默认关闭）</span>
                </label>
                <small>开启后，空闲时 AI 会自主翻看书柜、听歌、逛逛并把经历记在漫想日志里。会定期消耗后台模型额度，建议聊熟后再从设置首页开启。</small>
              </div>
              <div className="quick-setup-toggle-card">
                <label className="quick-setup-check">
                  <input
                    type="checkbox"
                    checked={sentinelEnabled}
                    onChange={event => setSentinelEnabled(event.target.checked)}
                  />
                  <span><strong>开启「硅基感知（哨兵）」</strong>（新部署默认关闭）</span>
                </label>
                <small>关注窗口、天气和手机同步的健康信息并生成轻提醒。会消耗少量后台分析调用，可在设置首页随时一键开启。</small>
              </div>
              <div className="quick-setup-semantic-card">
                <div className="quick-setup-semantic-head">
                  <strong>🧠 本地语义记忆（{semanticStatus?.model_name || 'BAAI/bge-small-zh-v1.5'}）</strong>
                  <span className={`quick-setup-pill ${semanticStatus?.ready ? 'ready' : semanticState === 'error' || semanticState === 'missing_packages' ? 'err' : semanticBusy ? 'busy' : 'warn'}`}>
                    {semanticBadgeText}
                  </span>
                </div>
                <small className="quick-setup-semantic-desc">
                  {semanticStatus?.ready
                    ? `已完成离线向量校验${semanticStatus.dimension ? `（${semanticStatus.dimension} 维）` : ''}，记忆库与上下文语义召回已开启。`
                    : semanticStatus?.progress_message
                      ? semanticStatus.progress_message
                      : '首次使用需下载约 95 MB 中文语义权重并完成离线校验，随后将自动写入 .env 并开启本地语义记忆召回。'}
                </small>
                {semanticStatus?.last_error && semanticState === 'error' && (
                  <p className="quick-setup-semantic-err">{semanticStatus.last_error}</p>
                )}
                {!semanticStatus?.ready && (
                  <div className="quick-setup-semantic-controls">
                    <select
                      aria-label="语义模型下载源"
                      className="quick-setup-select"
                      value={semanticMirror}
                      disabled={semanticBusy}
                      onChange={event => setSemanticMirror(event.target.value as SemanticMirrorMode)}
                    >
                      <option value="auto">自动选源（优先 hf-mirror 国内镜像）</option>
                      <option value="hf-mirror">国内镜像（hf-mirror.com）</option>
                      <option value="official">HuggingFace 官方源</option>
                    </select>
                    <button
                      type="button"
                      className="quick-setup-btn primary"
                      disabled={semanticBusy || semanticState === 'missing_packages'}
                      onClick={() => void handleSetupSemanticMemory()}
                    >
                      {semanticButtonText}
                    </button>
                  </div>
                )}
              </div>
              <div className="quick-setup-note">
                <strong>手环、游戏厅与语音在哪里配？</strong>
                <br />
                • 开启核心功能后，相关工具与状态都会在对话与各页面中直接接入；
                <br />
                • <b>小米手环配对、天气定位、CedarToy 游戏账号、语音设置</b> 都集中列在 <b>「设置（⚙️）→ 常规与对话 → 功能与扩展就绪状态」</b>，需要哪项再点进去按提示补即可；
                <br />
                • 一键脚本默认已装全主聊天、<b>记忆库本地语义检索</b>与<b>公农历双轨日历</b>核心依赖；摄像头、本地麦克风/离线语音声纹、蓝牙手环、Playwright 浏览器自动化与 Windows 媒体控制等可选硬件/系统扩展，可按需运行 <b>pip install -r ai-chat-backend/requirements.txt</b> 安装。
              </div>
            </>
          )}

          {error && <p className="quick-setup-error" role="alert">{error}</p>}
        </div>

        <footer className="quick-setup-footer">
          <button type="button" className="quick-setup-btn ghost" disabled={saving} onClick={onDismiss}>
            暂不配置，先看看
          </button>
          <div className="quick-setup-footer-actions">
            {step > 1 && (
              <button
                type="button"
                className="quick-setup-btn"
                disabled={saving}
                onClick={() => { setError(''); setStep((step - 1) as 1 | 2); }}
              >
                上一步
              </button>
            )}
            {step < 3 ? (
              <button type="button" className="quick-setup-btn primary" disabled={saving} onClick={goNext}>
                下一步
              </button>
            ) : (
              <button type="button" className="quick-setup-btn primary" disabled={saving} onClick={() => void handleFinish()}>
                {saving ? '正在保存…' : '完成并进入 MIRROW'}
              </button>
            )}
          </div>
        </footer>
      </section>
    </div>,
    document.body,
  );
}
