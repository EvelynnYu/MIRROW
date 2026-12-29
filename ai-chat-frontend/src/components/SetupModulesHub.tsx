import { useCallback, useEffect, useState } from 'react';
import { getApiBase } from '../config';
import './SetupModulesHub.css';

export type SemanticMirrorMode = 'auto' | 'hf-mirror' | 'official';

export interface SemanticMemoryStatus {
  packages_installed: boolean;
  faiss_available: boolean;
  model_name: string;
  model_downloaded: boolean;
  snapshot_path: string;
  memory_v2_enabled: boolean;
  semantic_recall_enabled: boolean;
  ready: boolean;
  state: 'ready' | 'downloading' | 'verifying' | 'needs_download' | 'needs_enable' | 'missing_packages' | 'error';
  progress_message: string;
  last_error: string;
  mirror: string;
  dimension: number | null;
}

export type SetupTarget =
  | 'settings:api'
  | 'settings:interaction'
  | 'settings:general'
  | 'view:machineLife'
  | 'modal:sentinel'
  | 'wizard:semantic_memory';

export interface SetupModuleItem {
  id: string;
  title: string;
  tier: string;
  status: string;
  summary: string;
  target: string;
  action_label: string;
}

export interface SetupStatusPayload {
  needs_onboarding: boolean;
  onboarding_completed: boolean;
  has_main_model: boolean;
  active_main_model_label: string;
  wander_enabled: boolean;
  sentinel_enabled: boolean;
  semantic_memory?: SemanticMemoryStatus;
  modules: SetupModuleItem[];
}

const STATUS_LABELS: Record<string, string> = {
  ready: '已就绪',
  off: '未开启',
  optional: '按需配置',
  needed: '待配置',
  needs_brain: '待配主大脑',
};

interface Props {
  fetchWanderStatus?: () => void;
  onNavigateTarget?: (target: SetupTarget) => void;
  onOpenWizard?: () => void;
  showToast?: (type: 'success' | 'error', msg: string) => void;
}

export default function SetupModulesHub({
  fetchWanderStatus,
  onNavigateTarget,
  onOpenWizard,
  showToast,
}: Props) {
  const [status, setStatus] = useState<SetupStatusPayload | null>(null);
  const [wanderEnabled, setWanderEnabled] = useState(true);
  const [sentinelEnabled, setSentinelEnabled] = useState(true);
  const [wanderBusy, setWanderBusy] = useState(false);
  const [sentinelBusy, setSentinelBusy] = useState(false);

  const load = useCallback(async () => {
    const base = getApiBase();
    try {
      const res = await fetch(`${base}/api/setup/status`, { cache: 'no-store' });
      if (res.ok) {
        const data = (await res.json()) as SetupStatusPayload;
        setStatus(data);
        setWanderEnabled(Boolean(data.wander_enabled));
        setSentinelEnabled(Boolean(data.sentinel_enabled));
        return;
      }
    } catch {
      /* Fallback to existing settings endpoints if backend hasn't reloaded yet. */
    }
    try {
      const [settingsRes, sentinelRes] = await Promise.all([
        fetch(`${base}/api/settings`, { cache: 'no-store' }),
        fetch(`${base}/api/sentinel/status`, { cache: 'no-store' }),
      ]);
      if (settingsRes.ok) {
        const s = await settingsRes.json();
        if (typeof s.wander_enabled === 'boolean') setWanderEnabled(s.wander_enabled);
      }
      if (sentinelRes.ok) {
        const sp = await sentinelRes.json();
        if (typeof sp.enabled === 'boolean') setSentinelEnabled(sp.enabled);
      }
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    void load();
    const onChanged = () => {
      void load();
    };
    window.addEventListener('mirrow-setup-changed', onChanged);
    window.addEventListener('mirrow-main-chat-model-changed', onChanged);
    return () => {
      window.removeEventListener('mirrow-setup-changed', onChanged);
      window.removeEventListener('mirrow-main-chat-model-changed', onChanged);
    };
  }, [load]);

  const toggleWander = async () => {
    if (wanderBusy) return;
    const next = !wanderEnabled;
    setWanderEnabled(next);
    setWanderBusy(true);
    try {
      const res = await fetch(`${getApiBase()}/api/settings`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: 'wander_enabled', value: next }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await fetch(`${getApiBase()}/api/wander/${next ? 'start' : 'stop'}`, { method: 'POST' });
      fetchWanderStatus?.();
      window.dispatchEvent(new Event('mirrow-setup-changed'));
      showToast?.('success', next ? '漫想模式已开启' : '漫想模式已关闭');
    } catch {
      setWanderEnabled(!next);
      showToast?.('error', '漫想开关设置失败，请重试');
    } finally {
      setWanderBusy(false);
    }
  };

  const toggleSentinel = async () => {
    if (sentinelBusy) return;
    const previous = sentinelEnabled;
    setSentinelEnabled(!previous);
    setSentinelBusy(true);
    try {
      const res = await fetch(`${getApiBase()}/api/sentinel/toggle`, { method: 'POST' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (typeof data.enabled === 'boolean') {
        setSentinelEnabled(data.enabled);
      }
      window.dispatchEvent(new Event('mirrow-setup-changed'));
      showToast?.('success', (data.enabled ?? !previous) ? '硅基感知已开启' : '硅基感知已暂停');
    } catch {
      setSentinelEnabled(previous);
      showToast?.('error', '硅基感知开关设置失败，请重试');
    } finally {
      setSentinelBusy(false);
    }
  };

  const modules = status?.modules ?? [];
  const readyCount = modules.filter(m => m.status === 'ready').length;

  return (
    <section className="setup-home-card" aria-label="核心模块开关与部署总览">
      <div className="setup-home-head">
        <div>
          <h4>核心功能开关</h4>
          <p>控制自主漫想与环境感知；新环境建议先聊顺主模型后再按需打开。</p>
        </div>
        {onOpenWizard && (
          <button type="button" className="setup-home-wizard-btn" onClick={onOpenWizard}>
            🚀 快速配置向导
          </button>
        )}
      </div>

      <div className="setup-switch-list">
        <div className="setup-switch-row">
          <div className="setup-switch-copy">
            <div className="setup-switch-title-row">
              <strong>💭 漫想模式（自主活动）</strong>
              <span className={`setup-pill ${wanderEnabled ? 'ready' : 'off'}`}>
                {wanderEnabled ? '已开启' : '已关闭'}
              </span>
            </div>
            <small>空闲时 AI 会自己翻书、听歌或逛逛并决定是否分享给你（会调用后台模型）。</small>
          </div>
          <label className="toggle" aria-label="漫想模式总开关">
            <input type="checkbox" checked={wanderEnabled} disabled={wanderBusy} onChange={() => void toggleWander()} />
            <span className="toggle-slider"></span>
          </label>
        </div>

        <div className="setup-switch-row">
          <div className="setup-switch-copy">
            <div className="setup-switch-title-row">
              <strong>🛰️ 硅基感知（哨兵模式）</strong>
              <span className={`setup-pill ${sentinelEnabled ? 'ready' : 'off'}`}>
                {sentinelEnabled ? '已开启' : '已关闭'}
              </span>
            </div>
            <small>采集桌面窗口、天气或手机健康状态并按条件轻提醒（关闭可省额度与权限配置）。</small>
          </div>
          <label className="toggle" aria-label="硅基感知总开关">
            <input type="checkbox" checked={sentinelEnabled} disabled={sentinelBusy} onChange={() => void toggleSentinel()} />
            <span className="toggle-slider"></span>
          </label>
        </div>
      </div>

      <div className="setup-home-footer">
        {onNavigateTarget && (
          <button
            type="button"
            className="setup-home-link-btn"
            onClick={() => onNavigateTarget('settings:interaction')}
          >
            详细感知、频率与刷手机设置 →
          </button>
        )}
      </div>

      {modules.length > 0 && (
        <details className="setup-readiness-details">
          <summary>
            功能与扩展就绪状态（{readyCount} / {modules.length} 已就绪 · 含手环 / 语音 / 游戏厅直达）
          </summary>
          <div className="setup-readiness-grid">
            {modules.map(item => (
              <div className="setup-module-card" key={item.id}>
                <div className="setup-module-top">
                  <strong>{item.title}</strong>
                  <span className={`setup-pill ${item.status}`}>
                    {STATUS_LABELS[item.status] || item.status}
                  </span>
                </div>
                <small>{item.summary}</small>
                {(item.target === 'wizard:semantic_memory' ? onOpenWizard : onNavigateTarget) && (
                  <div className="setup-module-actions">
                    <button
                      type="button"
                      className="setup-module-btn"
                      onClick={() => {
                        if (item.target === 'wizard:semantic_memory') {
                          onOpenWizard?.();
                        } else {
                          onNavigateTarget?.(item.target as SetupTarget);
                        }
                      }}
                    >
                      {item.action_label}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </section>
  );
}
