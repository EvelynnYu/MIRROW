import { useCallback, useEffect, useRef } from 'react';
import type { Artifact } from './types';

export default function WorkshopArtifactFrame({ artifact, apiBase, decorative = false, onFrameLoad }: {
  artifact: Artifact; apiBase: string; decorative?: boolean; onFrameLoad?: () => void;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const currentArtifact = useRef(artifact.id);
  const moodSupported = useRef(true);
  const storageSupported = useRef(true);
  const requestId = useRef(0);
  const activeRequest = useRef<AbortController | null>(null);
  useEffect(() => {
    currentArtifact.current = artifact.id;
    moodSupported.current = true;
    storageSupported.current = true;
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
  const sendStorage = useCallback(async (reqId = 'init') => {
    if (!storageSupported.current) return;
    const targetId = artifact.id;
    let payload: { data?: Record<string, unknown>; updated_at?: string | null; ok: boolean; error?: string } = { data: {}, updated_at: null, ok: false };
    try {
      const response = await fetch(`${apiBase}/api/workshop/runtime/${targetId}/storage`, { cache: 'no-store' });
      if (response.status === 404) {
        if (currentArtifact.current === targetId) storageSupported.current = false;
        return;
      }
      if (response.ok) {
        const body = await response.json();
        payload = { ok: true, data: body?.data || {}, updated_at: body?.updated_at ?? null };
      } else {
        payload.error = 'storage_read_failed';
      }
    } catch {
      payload.error = 'storage_network_error';
    }
    if (currentArtifact.current === targetId) {
      frame.current?.contentWindow?.postMessage({
        type: 'mirrow-workshop-storage',
        version: 1,
        artifact_id: targetId,
        request_id: reqId,
        ok: payload.ok,
        data: payload.data || {},
        updated_at: payload.updated_at ?? null,
        ...(payload.error ? { error: payload.error } : {}),
      }, '*');
    }
  }, [apiBase, artifact.id]);
  useEffect(() => {
    const onMessage = async (event: MessageEvent) => {
      if (event.source !== frame.current?.contentWindow || !event.data || event.data.version !== 1) return;
      const type = event.data.type;
      if (type !== 'mirrow-workshop-storage-get' && type !== 'mirrow-workshop-storage-set' && type !== 'mirrow-workshop-storage-clear') return;
      const targetId = artifact.id;
      const reqId = typeof event.data.request_id === 'string' ? event.data.request_id : '';
      if (type === 'mirrow-workshop-storage-get') {
        await sendStorage(reqId);
        return;
      }
      if (decorative) {
        frame.current?.contentWindow?.postMessage({
          type: 'mirrow-workshop-storage', version: 1, artifact_id: targetId,
          request_id: reqId, ok: false, data: {}, updated_at: null, error: 'readonly_preview',
        }, '*');
        return;
      }
      if (!storageSupported.current) return;
      let reply: Record<string, unknown> = {
        type: 'mirrow-workshop-storage', version: 1, artifact_id: targetId,
        request_id: reqId, ok: false, data: {}, updated_at: null,
      };
      try {
        const response = await fetch(`${apiBase}/api/workshop/runtime/${targetId}/storage`, type === 'mirrow-workshop-storage-set'
          ? { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Workshop-Runtime': 'storage' }, body: JSON.stringify({ data: event.data.data }) }
          : { method: 'DELETE', headers: { 'X-Workshop-Runtime': 'storage' } });
        if (response.status === 404) {
          if (currentArtifact.current === targetId) storageSupported.current = false;
          reply.error = 'storage_not_enabled';
        } else if (response.ok) {
          const saved = await response.json();
          reply = { ...reply, ok: true, data: saved?.data || {}, updated_at: saved?.updated_at ?? null };
        } else {
          const err = await response.json().catch(() => ({}));
          reply.error = (err && typeof err.detail === 'string') ? err.detail : 'storage_save_failed';
        }
      } catch {
        reply.error = 'storage_network_error';
      }
      if (currentArtifact.current === targetId) frame.current?.contentWindow?.postMessage(reply, '*');
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [apiBase, artifact.id, decorative, sendStorage]);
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
    onLoad={() => { onFrameLoad?.(); void sendMood(); void sendStorage('init'); }}
  />;
}
