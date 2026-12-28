export const SKIP_LAUNCH_OVERLAY_KEY = 'mirrow.web.skip-launch-overlay';

function resolveSessionStorage(storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null) {
  if (storage) return storage;
  try {
    return typeof window !== 'undefined' ? window.sessionStorage : null;
  } catch {
    return null;
  }
}

/** Marks the next reload as a background route-switch refresh that skips the splash overlay once. */
export function markSkipNextLaunchOverlay(storage?: Pick<Storage, 'setItem'> | null): void {
  try {
    const target = storage ?? resolveSessionStorage();
    target?.setItem(SKIP_LAUNCH_OVERLAY_KEY, '1');
  } catch {
    /* Storage is optional. */
  }
}

/** Consumes the one-shot splash bypass flag so manual reloads and cold starts still show it. */
export function consumeSkipNextLaunchOverlay(storage?: Pick<Storage, 'getItem' | 'removeItem'> | null): boolean {
  try {
    const target = storage ?? resolveSessionStorage();
    if (!target) return false;
    const value = target.getItem(SKIP_LAUNCH_OVERLAY_KEY);
    target.removeItem(SKIP_LAUNCH_OVERLAY_KEY);
    return value === '1';
  } catch {
    return false;
  }
}
