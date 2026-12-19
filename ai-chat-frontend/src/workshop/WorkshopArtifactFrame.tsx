import { useCallback, useEffect, useRef } from 'react';
import type { Artifact } from './types';

export default function WorkshopArtifactFrame({ artifact, apiBase, decorative = false, onFrameLoad }: {
  artifact: Artifact; apiBase: string; decorative?: boolean; onFrameLoad?: () => void;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const currentArtifact = useRef(artifact.id);
  const moodSupported = useRef(true);
  const requestId = useRef(0);
  const activeRequest = useRef<AbortController | null>(null);
  useEffect(() => {
    currentArtifact.current = artifact.id;
    moodSupported.current = true;
  }, [artifact.id]);
  const sendMood = useCallback(async () => {
    if (document.hidden || !moodSupported.current) return;
    const request = ++requestId.current;
    activeRequest.current?.abort();
    const controller = new AbortController();
    activeRequest.current = controller;
    const timeout = window.setTimeout(() => controller.abort(), 8000);
    let mood = { status: 'unavailable', family: null, checked_at: new Date().toISOString() };
    try {
      const response = await fetch(`${apiBase}/api/workshop/runtime/${artifact.id}/mood`, { cache: 'no-store', signal: controller.signal });
      if (response.status === 404) {
        if (currentArtifact.current === artifact.id) moodSupported.current = false;
        return;
      }
      if (response.ok) mood = await response.json();
    } catch { /* Clear a formerly available value when the connection is lost. */ }
    finally { window.clearTimeout(timeout); }
    if (request === requestId.current && currentArtifact.current === artifact.id) frame.current?.contentWindow?.postMessage({ type: 'mirrow-workshop-mood', version: 1, artifact_id: artifact.id, mood }, '*');
  }, [apiBase, artifact.id]);
  useEffect(() => {
    const timer = window.setInterval(() => { void sendMood(); }, 15000);
    const visible = () => { if (!document.hidden) void sendMood(); };
    document.addEventListener('visibilitychange', visible);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', visible); requestId.current += 1; activeRequest.current?.abort(); };
  }, [sendMood]);
  return <iframe
    ref={frame}
    title={decorative ? undefined : artifact.name}
    aria-hidden={decorative || undefined}
    tabIndex={decorative ? -1 : undefined}
    scrolling={decorative ? 'no' : undefined}
    sandbox="allow-scripts allow-forms"
    src={`${apiBase}/api/workshop/artifacts/${artifact.id}/preview`}
    onLoad={() => { onFrameLoad?.(); void sendMood(); }}
  />;
}
