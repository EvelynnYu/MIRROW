import { useMainChatModel } from '../hooks/useMainChatModel';
import './EmptyChatOnboarding.css';

interface Props {
  onStartSession: () => void;
  onOpenApiSources: () => void;
  onOpenPersona: () => void;
  onOpenSetupWizard?: () => void;
}

export default function EmptyChatOnboarding({
  onStartSession,
  onOpenApiSources,
  onOpenPersona,
  onOpenSetupWizard,
}: Props) {
  const { state, loadError, retry } = useMainChatModel();
  const active = state?.profiles.find(profile => profile.id === state.active_profile_id);
  const firstAvailable = state?.profiles.find(profile => !profile.retired && profile.available);
  const readyProfile = active?.available ? active : firstAvailable;
  const isReady = Boolean(readyProfile);

  return (
    <div className="empty-session-welcome">
      <section className="empty-session-card" aria-label="初次见面引导">
        <span className="empty-session-eyebrow">MIRROW · 初次见面</span>
        <h3>欢迎来到这里</h3>
        <p className="empty-session-lead">
          先确认主聊天模型已接通，再开启第一段对话。对话和记忆会从这里自然长出来。
        </p>

        <div className="empty-onboarding-steps">
          <div className={`empty-onboarding-step${isReady ? ' ready' : ''}`}>
            <div className="empty-onboarding-step-head">
              <span className="empty-onboarding-badge">1 · 接通大脑</span>
              <span className={`empty-onboarding-status${isReady ? ' ready' : ''}`}>
                {!state && !loadError ? '检查中…' : isReady ? '已就绪' : '待配置'}
              </span>
            </div>
            {readyProfile ? (
              <p className="empty-onboarding-detail">
                当前可用：<strong>{readyProfile.group_label || readyProfile.label}</strong>
                {readyProfile.source_label ? `（${readyProfile.source_label}）` : ''}
              </p>
            ) : loadError ? (
              <div className="empty-onboarding-detail">
                <span>{loadError}</span>
                <button type="button" className="empty-onboarding-inline-btn" onClick={() => void retry()}>
                  重试
                </button>
              </div>
            ) : (
              <p className="empty-onboarding-detail">
                填入任意一家兼容站点 Key（或启用本地接口），保存后即可直接开聊。
              </p>
            )}
            <div className="empty-onboarding-actions">
              <button type="button" className="empty-onboarding-config-btn" onClick={onOpenApiSources}>
                {isReady ? '切换模型或管理来源' : '去配置 API Key →'}
              </button>
              {!isReady && onOpenSetupWizard && (
                <button type="button" className="empty-onboarding-secondary-btn" onClick={onOpenSetupWizard}>
                  🚀 3 步快速配置向导
                </button>
              )}
            </div>
          </div>

          <div className="empty-onboarding-step">
            <div className="empty-onboarding-step-head">
              <span className="empty-onboarding-badge">2 · 开始第一句话</span>
            </div>
            <p className="empty-onboarding-detail">
              建立第一个主会话，或者先设置彼此的称呼与头像。
            </p>
            <div className="empty-onboarding-actions">
              <button type="button" className="empty-session-start-btn" onClick={onStartSession}>
                开始第一次对话
              </button>
              <button type="button" className="empty-onboarding-secondary-btn" onClick={onOpenPersona}>
                设置头像与人设
              </button>
            </div>
          </div>
        </div>

        <small className="empty-onboarding-footnote">
          也可以直接在下方输入框发送第一句话，系统会自动创建默认会话。
        </small>
      </section>
    </div>
  );
}
