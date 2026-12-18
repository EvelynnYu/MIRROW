import { recoverResendReceipt, type ResendReceipt } from './messageResend';

const key = 'mirrow.mobile.unsentResend';
type Intent = { sessionId: string; sourceId: string; replacementId: string; expires: number; regeneration?: boolean };

function readIntent(): Intent | undefined {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return;
    const intent: Intent = JSON.parse(raw);
    if (intent?.expires > Date.now() && intent.sessionId && intent.sourceId && intent.replacementId) return intent;
    localStorage.removeItem(key);
  } catch { /* Local storage can be unavailable in a web preview. */ }
}

export function rememberMobileResend(sessionId: string, sourceId: string, replacementId: string, regeneration = false) {
  if (!(window as any).Capacitor?.isNativePlatform?.()) return;
  try {
    localStorage.setItem(key, JSON.stringify({sessionId, sourceId, replacementId, ...(regeneration ? {regeneration: true} : {}), expires: Date.now() + 10 * 60_000}));
  } catch { /* The foreground send still works. */ }
}

export function forgetMobileResend(replacementId: string) {
  try {
    if (readIntent()?.replacementId === replacementId) localStorage.removeItem(key);
  } catch { /* Leave transport completion to the existing turn guard. */ }
}

/** Only the originating native WebView records intent, and only up to transport dispatch. */
export function watchMobileResend(sessionId: string, available: () => boolean, resume: (receipt: ResendReceipt) => void) {
  if (!sessionId || !(window as any).Capacitor?.isNativePlatform?.()) return;
  let disposed = false;
  let checking = false;
  let timer: ReturnType<typeof setTimeout>;
  const check = async () => {
    clearTimeout(timer);
    const intent = readIntent();
    if (disposed || checking || document.hidden || intent?.sessionId !== sessionId) return;
    checking = true;
    try {
      if (!available()) return;
      const receipt = intent.regeneration
        ? await recoverResendReceipt(sessionId, intent.sourceId, undefined, intent.replacementId, true)
        : await recoverResendReceipt(sessionId, intent.sourceId, undefined, intent.replacementId);
      if (receipt && !disposed && !document.hidden && available() && readIntent()?.replacementId === intent.replacementId) {
        resume(receipt);
      }
    } finally {
      checking = false;
      if (!disposed && !document.hidden && readIntent()?.sessionId === sessionId) timer = setTimeout(check, 8000);
    }
  };
  void check();
  window.addEventListener('online', check);
  window.addEventListener('focus', check);
  window.addEventListener('mirrow-resend-settled', check);
  document.addEventListener('visibilitychange', check);
  return () => {
    disposed = true;
    clearTimeout(timer);
    window.removeEventListener('online', check);
    window.removeEventListener('focus', check);
    window.removeEventListener('mirrow-resend-settled', check);
    document.removeEventListener('visibilitychange', check);
  };
}
