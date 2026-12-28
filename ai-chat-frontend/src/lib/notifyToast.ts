import { showToast } from '../components/Toast';

export type NotifyToastType = 'info' | 'success' | 'warning' | 'error';

/** Triggers an in-app non-blocking toast banner without coupling callers to App state. */
export function notifyToast(type: NotifyToastType, message: string): void {
  const toastType: 'success' | 'error' = type === 'success' ? 'success' : 'error';
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
    window.dispatchEvent(new CustomEvent('mirrow-toast', { detail: { type: toastType, rawType: type, message } }));
    return;
  }
  showToast(toastType, message);
}
