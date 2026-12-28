import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import './ConfirmDialog.css';

export interface ConfirmDialogOptions {
  title?: string;
  message: string;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
  signal?: AbortSignal;
}

interface NormalizedOptions {
  title: string;
  message: string;
  confirmText: string;
  cancelText: string;
  danger: boolean;
}

interface QueuedConfirm {
  options: NormalizedOptions;
  resolve: (confirmed: boolean) => void;
  cleanupSignal?: () => void;
}

function normalizeOptions(input: string | ConfirmDialogOptions): { options: NormalizedOptions; signal?: AbortSignal } {
  if (typeof input === 'string') {
    return {
      options: {
        title: '请确认',
        message: input,
        confirmText: '确定',
        cancelText: '取消',
        danger: false,
      },
    };
  }
  return {
    options: {
      title: input.title || '请确认',
      message: input.message,
      confirmText: input.confirmText || '确定',
      cancelText: input.cancelText || '取消',
      danger: Boolean(input.danger),
    },
    signal: input.signal,
  };
}

let _dispatchQueue: (() => void) | null = null;
let _cancelActiveIf: ((item: QueuedConfirm) => void) | null = null;
const _pendingQueue: QueuedConfirm[] = [];

/**
 * Show a non-blocking confirmation modal matching MIRROW's theme.
 * Falls back to `window.confirm` if `<ConfirmDialogHost />` is not mounted.
 */
export function confirmDialog(options: string | ConfirmDialogOptions): Promise<boolean> {
  const { options: normalized, signal } = normalizeOptions(options);
  if (signal?.aborted) {
    return Promise.resolve(false);
  }
  if (!_dispatchQueue) {
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
      return Promise.resolve(window.confirm(normalized.message));
    }
    return Promise.resolve(false);
  }
  return new Promise<boolean>((resolve) => {
    let settled = false;
    const item: QueuedConfirm = {
      options: normalized,
      resolve: (confirmed: boolean) => {
        if (settled) return;
        settled = true;
        item.cleanupSignal?.();
        resolve(confirmed);
      },
    };
    if (signal) {
      const onAbort = () => {
        const index = _pendingQueue.indexOf(item);
        if (index >= 0) {
          _pendingQueue.splice(index, 1);
          item.resolve(false);
        } else {
          _cancelActiveIf?.(item);
        }
      };
      signal.addEventListener('abort', onAbort, { once: true });
      item.cleanupSignal = () => signal.removeEventListener('abort', onAbort);
    }
    _pendingQueue.push(item);
    _dispatchQueue?.();
  });
}

export function ConfirmDialogHost({ nightMode = false }: { nightMode?: boolean }) {
  const [active, setActive] = useState<QueuedConfirm | null>(null);
  const titleId = useId();
  const descId = useId();
  const cancelBtnRef = useRef<HTMLButtonElement>(null);
  const confirmBtnRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const activeRef = useRef<QueuedConfirm | null>(null);
  activeRef.current = active;

  const pump = useCallback(() => {
    if (activeRef.current || _pendingQueue.length === 0) return;
    const next = _pendingQueue.shift() || null;
    if (next) {
      activeRef.current = next;
      setActive(next);
    }
  }, []);

  const finish = useCallback((confirmed: boolean) => {
    const current = activeRef.current;
    if (!current) return;
    activeRef.current = null;
    setActive(null);
    const prev = previousFocusRef.current;
    previousFocusRef.current = null;
    current.resolve(confirmed);
    queueMicrotask(() => {
      if (prev && typeof prev.focus === 'function' && prev.isConnected) {
        prev.focus({ preventScroll: true });
      }
      pump();
    });
  }, [pump]);

  useEffect(() => {
    _dispatchQueue = pump;
    _cancelActiveIf = (item: QueuedConfirm) => {
      if (activeRef.current === item) finish(false);
    };
    pump();
    return () => {
      if (_dispatchQueue === pump) {
        _dispatchQueue = null;
      }
      _cancelActiveIf = null;
      if (activeRef.current) {
        activeRef.current.resolve(false);
        activeRef.current = null;
      }
      while (_pendingQueue.length > 0) {
        _pendingQueue.shift()?.resolve(false);
      }
    };
  }, [pump, finish]);

  useEffect(() => {
    if (!active) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    const focusTimer = window.setTimeout(() => {
      const target = active.options.danger ? cancelBtnRef.current : confirmBtnRef.current;
      target?.focus({ preventScroll: true });
    }, 0);
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        finish(false);
        return;
      }
      if (event.key === 'Tab') {
        const cancelBtn = cancelBtnRef.current;
        const confirmBtn = confirmBtnRef.current;
        if (!cancelBtn || !confirmBtn) return;
        if (event.shiftKey && document.activeElement === cancelBtn) {
          event.preventDefault();
          confirmBtn.focus();
        } else if (!event.shiftKey && document.activeElement === confirmBtn) {
          event.preventDefault();
          cancelBtn.focus();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener('keydown', onKeyDown, true);
    };
  }, [active, finish]);

  if (!active || typeof document === 'undefined') return null;

  const { title, message, confirmText, cancelText, danger } = active.options;

  return createPortal(
    <div
      className={`ms-confirm-overlay${nightMode ? ' night-mode' : ''}`}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) finish(false);
      }}
    >
      <section
        className="ms-confirm-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
      >
        <header className="ms-confirm-header">
          <h3 id={titleId}>{title}</h3>
          <button
            type="button"
            className="ms-confirm-close"
            aria-label="关闭确认框"
            onClick={() => finish(false)}
          >
            ×
          </button>
        </header>
        <p id={descId} className="ms-confirm-message">{message}</p>
        <footer className="ms-confirm-actions">
          <button
            ref={cancelBtnRef}
            type="button"
            className="ms-confirm-btn cancel"
            onClick={() => finish(false)}
          >
            {cancelText}
          </button>
          <button
            ref={confirmBtnRef}
            type="button"
            className={`ms-confirm-btn ${danger ? 'danger' : 'primary'}`}
            onClick={() => finish(true)}
          >
            {confirmText}
          </button>
        </footer>
      </section>
    </div>,
    document.body,
  );
}
