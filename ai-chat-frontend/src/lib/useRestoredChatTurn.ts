import { useEffect, type RefObject } from 'react';
import { getSession, getChatTurnStatus } from '../sessionApi';

/** A restored window only takes its own input token after a running receipt. */
export function useRestoredChatTurn({ sessionId, localSending, beginInputActivity, endInputActivity, reloadSessionRef }: {
  sessionId: string;
  localSending: RefObject<boolean>;
  beginInputActivity: (kind: string, label: string) => string;
  endInputActivity: (token: string) => void;
  reloadSessionRef: RefObject<() => void>;
}) {
  useEffect(() => {
    if (!sessionId) return;
    let disposed = false, checking = false;
    let token = '', id = '';
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      if (checking || disposed || document.hidden || localSending.current) return;
      clearTimeout(timer);
      checking = true;
      try {
        if (!id) {
          const last = (await getSession(sessionId, { limit: 1 }))?.messages.at(-1);
          if (disposed || localSending.current || last?.role !== 'user') return;
          id = last.id;
        }
        const status = await getChatTurnStatus(sessionId, id);
        if (disposed || localSending.current) return;
        if (status === 'running') {
          if (!token) token = beginInputActivity('restored_turn', '正在回复…');
        } else {
          if (token) endInputActivity(token);
          token = '';
          id = '';
          if (status === 'completed') reloadSessionRef.current();
        }
      } catch {
        // An offline read cannot acquire a token or end a confirmed running turn.
      } finally {
        checking = false;
        if (!disposed && token) timer = setTimeout(check, 3000);
      }
    };
    void check();
    window.addEventListener('focus', check);
    document.addEventListener('visibilitychange', check);
    return () => {
      disposed = true;
      clearTimeout(timer);
      if (token) endInputActivity(token);
      window.removeEventListener('focus', check);
      document.removeEventListener('visibilitychange', check);
    };
  }, [sessionId, localSending, beginInputActivity, endInputActivity, reloadSessionRef]);
}
