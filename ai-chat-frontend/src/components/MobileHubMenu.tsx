import { useEffect, useRef } from 'react';
import { MirrorIcon, type MirrorIconName } from '../theme/MirrorIcon';

/**
 * Pages available from the mobile hub. Keep this union aligned with App's
 * top-level view state so the desktop navigation remains the source of truth.
 */
export type MobileView =
  | 'chat'
  | 'persona'
  | 'monitor'
  | 'affect'
  | 'memory'
  | 'events'
  | 'social'
  | 'machineLife'
  | 'workshop'
  | 'lounge'
  | 'worldbook'
  | 'selfbook';

type HubItem = {
  view: MobileView;
  icon: MirrorIconName;
  label: string;
  description: string;
};

const HUB_ITEMS: HubItem[] = [
  { view: 'chat', icon: 'chat', label: '聊天', description: '回到主聊天' },
  { view: 'persona', icon: 'persona', label: '人设卡', description: 'AI 的人格与头像' },
  { view: 'monitor', icon: 'monitor', label: '监控台', description: '感知与运行状态' },
  { view: 'affect', icon: 'affect', label: '心情', description: 'AI 当前与人类伙伴共振' },
  { view: 'memory', icon: 'memory', label: '记忆库', description: '记忆、待办与档案' },
  { view: 'events', icon: 'events', label: '事件纪', description: '日记与重要事件' },
  { view: 'machineLife', icon: 'machineLife', label: '机生活', description: '社交 · 游戏 · 媒体' },
  { view: 'selfbook', icon: 'selfbook', label: '认知书', description: '自我、他者与世界' },
];

export interface MobileHubMenuProps {
  open: boolean;
  view: MobileView;
  onNavigate: (view: MobileView) => void;
  onClose: () => void;
  onOpenTasks: () => void;

  onOpenSettings: () => void;
  onToggleDark: () => void;
  onToggleMusic: () => void;
  onTogglePhoneBrowse: () => void | Promise<void>;
  darkMode: boolean;
  phoneBrowseModePending?: boolean;
  musicMode: boolean;
  phoneBrowseMode: boolean;

}

function HubIcon({ name }: { name: MirrorIconName }) {
  return <span className="mobile-hub-item-icon" aria-hidden="true"><MirrorIcon name={name} size={20} /></span>;
}

/**
 * A mobile-only bottom sheet for page navigation and the controls that would
 * otherwise crowd the header. It deliberately owns no application state:
 * App keeps the same callbacks used by the desktop controls.
 */
export default function MobileHubMenu({
  open,
  view,
  onNavigate,
  onClose,
  onOpenTasks,
  onOpenSettings,
  onToggleDark,
  onToggleMusic,
  onTogglePhoneBrowse,
  darkMode,
  phoneBrowseModePending = false,
  musicMode,
  phoneBrowseMode,
}: MobileHubMenuProps) {
  const sheet = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return;
    const trigger = sheet.current?.parentElement?.querySelector<HTMLButtonElement>('.mobile-more-btn');
    sheet.current?.querySelector<HTMLButtonElement>('.mobile-hub-close')?.focus({ preventScroll: true });
    return () => { trigger?.focus({ preventScroll: true }); };
  }, [open]);

  if (!open) return null;

  const runAndClose = (action: () => void | Promise<void>) => {
    onClose();
    void action();
  };

  return (
    <>
      <div
        className="mobile-hub-backdrop"
        onClick={onClose}
        aria-hidden="true"
      />
      <section
        ref={sheet}
        onKeyDown={event => {
          if (event.key === 'Escape') {
            event.stopPropagation();
            onClose();
          }
          if (event.key !== 'Tab') return;
          const controls = event.currentTarget.querySelectorAll<HTMLButtonElement>('button:enabled');
          const first = controls[0];
          const last = controls[controls.length - 1];
          if (event.shiftKey && event.target === first || !event.shiftKey && event.target === last) {
            event.preventDefault();
            (event.shiftKey ? last : first)?.focus();
          }
        }}
        className="mobile-hub-menu"
        role="dialog"
        aria-modal="true"
        aria-label="MIRROW 手机中枢"
      >
        <div className="mobile-hub-grabber" aria-hidden="true" />
        <header className="mobile-hub-header">
          <div>
            <p className="mobile-hub-kicker">MIRROW · 手机中枢</p>
            <h2>去哪里，或要做什么？</h2>
          </div>
          <button
            type="button"
            className="mobile-hub-close"
            onClick={onClose}
            aria-label="关闭手机中枢"
          >
            ×
          </button>
        </header>

        <div className="mobile-hub-section-title">页面入口</div>
        <nav className="mobile-hub-grid" aria-label="页面入口">
          {HUB_ITEMS.map(item => (
            <button
              type="button"
              key={item.view}
              className={`mobile-hub-item${view === item.view || (item.view === 'machineLife' && ['social', 'lounge'].includes(view)) ? ' active' : ''}`}
              onClick={() => {
                onNavigate(item.view);
                onClose();
              }}
              aria-current={view === item.view ? 'page' : undefined}
            >
              <HubIcon name={item.icon} />
              <span className="mobile-hub-item-copy">
                <strong>{item.label}</strong>
                <small>{item.description}</small>
              </span>
            </button>
          ))}
        </nav>

        <div className="mobile-hub-section-title">快捷控制</div>
        <div className="mobile-hub-controls" aria-label="快捷控制">

          <button type="button" className="mobile-hub-control" onClick={() => runAndClose(onOpenTasks)}>
            <HubIcon name="tasks" />
            <span>任务</span>
          </button>
          <button type="button" className="mobile-hub-control" onClick={() => runAndClose(onOpenSettings)}>
            <HubIcon name="settings" />
            <span>设置</span>
          </button>
          <button
            type="button"
            className={`mobile-hub-control${darkMode ? ' active' : ''}`}
            onClick={() => runAndClose(onToggleDark)}
            aria-pressed={darkMode}
          >
            <HubIcon name="spark" />
            <span>{darkMode ? '深色中' : '深色'}</span>
          </button>
          <button
            type="button"
            className={`mobile-hub-control${musicMode ? ' active' : ''}`}
            onClick={() => runAndClose(onToggleMusic)}
            aria-pressed={musicMode}
          >
            <HubIcon name="music" />
            <span>{musicMode ? '一起听 · 中枢' : '音乐中枢'}</span>
          </button>
          <button
            type="button"
            className={`mobile-hub-control${phoneBrowseMode ? ' active' : ''}`}
            onClick={() => runAndClose(onTogglePhoneBrowse)}
            disabled={phoneBrowseModePending}
            aria-pressed={phoneBrowseMode}
          >
            <HubIcon name="phone" />
            <span>{phoneBrowseMode ? '刷手机中' : '刷手机'}</span>
          </button>
        </div>
      </section>
    </>
  );
}
