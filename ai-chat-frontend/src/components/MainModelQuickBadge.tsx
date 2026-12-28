import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useMainChatModel, type MainChatModelProfile } from '../hooks/useMainChatModel';
import { mainChatSourceLabel } from './MainChatSourceDialog';
import { showToast } from './Toast';
import './MainModelQuickBadge.css';

interface Props {
  fallbackLabel: string;
  onOpenApiSettings?: () => void;
}

export default function MainModelQuickBadge({ fallbackLabel, onOpenApiSettings }: Props) {
  const { state, switching, switchProfile, loadError, retry } = useMainChatModel();
  const [open, setOpen] = useState(false);
  const [nightMode, setNightMode] = useState(false);
  const [position, setPosition] = useState<{ left: number; top: number; placement: 'top' | 'bottom' }>({
    left: 16,
    top: 100,
    placement: 'top',
  });
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const titleId = useId();

  const active = state?.profiles.find(profile => profile.id === state.active_profile_id);
  const activeLabel = active ? (active.group_label || active.label) : fallbackLabel;
  const activeTitle = active
    ? `当前主聊天大脑：${active.group_label || active.label}${active.source_label ? ` · ${active.source_label}` : ''}（点击快捷切换）`
    : '点击快捷切换主聊天大脑';

  useLayoutEffect(() => {
    if (!open || !triggerRef.current || typeof window === 'undefined') return;
    setNightMode(Boolean(triggerRef.current.closest('.app.night-mode')));

    const updatePosition = () => {
      const btn = triggerRef.current;
      const pop = popoverRef.current;
      if (!btn) return;
      const rect = btn.getBoundingClientRect();
      const popWidth = pop?.offsetWidth || 300;
      const popHeight = pop?.offsetHeight || 280;
      const margin = 8;
      const maxLeft = Math.max(margin, window.innerWidth - popWidth - margin);
      const left = Math.min(Math.max(margin, rect.left), maxLeft);
      const roomAbove = rect.top - margin;
      if (roomAbove >= popHeight + 8 || roomAbove >= window.innerHeight - rect.bottom) {
        const top = Math.max(margin, rect.top - popHeight - 8);
        setPosition({ left, top, placement: 'top' });
      } else {
        const top = Math.min(window.innerHeight - popHeight - margin, rect.bottom + 8);
        setPosition({ left, top, placement: 'bottom' });
      }
    };

    updatePosition();
    const raf = window.requestAnimationFrame(updatePosition);
    window.addEventListener('resize', updatePosition);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('resize', updatePosition);
    };
  }, [open, state, loadError]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (popoverRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus({ preventScroll: true });
      }
    };
    const onScroll = (event: Event) => {
      if (popoverRef.current && event.target instanceof Node && popoverRef.current.contains(event.target)) return;
      setOpen(false);
    };
    window.addEventListener('mousedown', onPointerDown, true);
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      window.removeEventListener('mousedown', onPointerDown, true);
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open]);

  const handleSelect = async (profile: MainChatModelProfile) => {
    if (switching) return;
    if (profile.id === state?.active_profile_id) {
      setOpen(false);
      return;
    }
    try {
      await switchProfile(profile.id);
      const sourceText = profile.source_label ? ` · ${profile.source_label}` : '';
      showToast('success', `主聊天已切到 ${profile.group_label || profile.label}${sourceText}`);
      setOpen(false);
    } catch (error) {
      showToast('error', error instanceof Error ? error.message : '切换主聊天模型失败');
    }
  };

  const groups = new Map<string, { label: string; profiles: MainChatModelProfile[] }>();
  (state?.profiles || [])
    .filter(profile => !profile.retired)
    .forEach(profile => {
      const id = profile.group_id || profile.id;
      if (!groups.has(id)) {
        groups.set(id, { label: profile.group_label || profile.label, profiles: [] });
      }
      groups.get(id)!.profiles.push(profile);
    });

  const availableGroups = Array.from(groups.entries())
    .map(([id, group]) => ({
      id,
      label: group.label,
      profiles: group.profiles.filter(p => p.available),
    }))
    .filter(group => group.profiles.length > 0);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className="main-model-quick-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        title={activeTitle}
        onClick={() => setOpen(current => !current)}
      >
        当前模型: <strong>{activeLabel}</strong>
        <span className="main-model-quick-caret" aria-hidden="true">▾</span>
      </button>

      {open && typeof document !== 'undefined' && createPortal(
        <div
          ref={popoverRef}
          className={`main-model-quick-popover${nightMode ? ' night-mode' : ''}`}
          role="dialog"
          aria-labelledby={titleId}
          data-placement={position.placement}
          style={{ position: 'fixed', left: `${position.left}px`, top: `${position.top}px` }}
        >
          <header className="main-model-quick-header">
            <span id={titleId}>切换主聊天大脑</span>
            <button
              type="button"
              className="main-model-quick-close"
              aria-label="关闭模型选择"
              onClick={() => setOpen(false)}
            >
              ×
            </button>
          </header>

          <div className="main-model-quick-body">
            {!state && !loadError && (
              <p className="main-model-quick-status" role="status">正在读取可用模型…</p>
            )}
            {loadError && (
              <div className="main-model-quick-status" role="alert">
                <span>{loadError}</span>
                <button type="button" className="main-model-quick-retry" onClick={() => void retry()}>
                  重试
                </button>
              </div>
            )}
            {state && availableGroups.length === 0 && (
              <p className="main-model-quick-status">
                暂无可用模型，请先前往 API 设置配置密钥。
              </p>
            )}
            {availableGroups.map(group => (
              <div key={group.id} className="main-model-quick-group">
                {group.profiles.length > 1 && (
                  <div className="main-model-quick-group-title">{group.label}</div>
                )}
                {group.profiles.map(profile => {
                  const isActive = profile.id === state?.active_profile_id;
                  const primaryText = group.profiles.length > 1
                    ? mainChatSourceLabel(profile)
                    : (profile.group_label || profile.label);
                  const secondaryText = group.profiles.length > 1
                    ? ''
                    : (profile.source_label || '');
                  return (
                    <button
                      key={profile.id}
                      type="button"
                      className={`main-model-quick-option${isActive ? ' active' : ''}`}
                      disabled={switching}
                      onClick={() => void handleSelect(profile)}
                    >
                      <span className="main-model-quick-option-copy">
                        <strong>{primaryText}</strong>
                        {secondaryText && <small>{secondaryText}</small>}
                      </span>
                      <span className="main-model-quick-check" aria-hidden="true">
                        {isActive ? '✓' : ''}
                      </span>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>

          {onOpenApiSettings && (
            <footer className="main-model-quick-footer">
              <button
                type="button"
                className="main-model-quick-settings-btn"
                onClick={() => {
                  setOpen(false);
                  onOpenApiSettings();
                }}
              >
                打开完整 API 设置 →
              </button>
            </footer>
          )}
        </div>,
        document.body,
      )}
    </>
  );
}
