import { useSyncExternalStore } from 'react';
import { Capacitor, registerPlugin, type PluginListenerHandle } from '@capacitor/core';

export interface IncomingSharedImage {
  name: string;
  mimeType: string;
  dataUrl: string;
}

export interface IncomingShareDraft {
  shareId: string;
  text: string;
  images: IncomingSharedImage[];
}

const mobile = registerPlugin<{
  execute(args: { tool: string; params: string }): Promise<{ has_share?: boolean; share?: IncomingShareDraft }>;
  addListener(name: 'incomingShare', listener: () => void): Promise<PluginListenerHandle>;
  addListener(
    name: 'networkRouteChanged',
    listener: (event: { hasWifi?: boolean; hasCellular?: boolean; hasVpn?: boolean; preferredUrl?: string; reason?: string }) => void,
  ): Promise<PluginListenerHandle>;
}>('MobileTool');

let draft: IncomingShareDraft | null = null;
const subscribers = new Set<() => void>();

export function setIncomingShareDraft(value: IncomingShareDraft | null): void {
  draft = value;
  subscribers.forEach(fn => fn());
}

export function useIncomingShareDraft(): IncomingShareDraft | null {
  return useSyncExternalStore(
    fn => {
      subscribers.add(fn);
      return () => { subscribers.delete(fn); };
    },
    () => draft,
  );
}

export async function consumeNativeIncomingShare(): Promise<IncomingShareDraft | null> {
  if (!Capacitor.isNativePlatform()) return null;
  try {
    const res = await mobile.execute({ tool: 'consume_incoming_share', params: '{}' });
    const share = res?.has_share && res.share ? res.share : null;
    if (share && (share.text?.trim() || share.images?.length)) {
      const normalized: IncomingShareDraft = {
        shareId: share.shareId || `share_${Date.now()}`,
        text: String(share.text || ''),
        images: Array.isArray(share.images) ? share.images : [],
      };
      setIncomingShareDraft(normalized);
      return normalized;
    }
  } catch {
    return null;
  }
  return null;
}

export function subscribeIncomingShareEvents(onShare: (share: IncomingShareDraft) => void): () => void {
  if (!Capacitor.isNativePlatform()) return () => {};
  const listener = mobile.addListener('incomingShare', () => {
    void consumeNativeIncomingShare().then(share => {
      if (share) onShare(share);
    });
  });
  return () => { void listener.then(handle => handle.remove()); };
}

export function subscribeNativeNetworkRouteChanged(
  onChanged: (event: { hasWifi?: boolean; hasCellular?: boolean; hasVpn?: boolean; preferredUrl?: string; reason?: string }) => void,
): () => void {
  if (!Capacitor.isNativePlatform()) return () => {};
  const listener = mobile.addListener('networkRouteChanged', event => {
    onChanged(event || {});
  });
  return () => { void listener.then(handle => handle.remove()); };
}

export function dataUrlToImageFile(item: IncomingSharedImage, index: number): File | null {
  try {
    const parts = item.dataUrl.split(',');
    if (parts.length < 2) return null;
    const header = parts[0];
    const b64 = parts.slice(1).join(',');
    const mimeMatch = /^data:([^;]+);base64$/i.exec(header);
    const mime = mimeMatch?.[1] || item.mimeType || 'image/jpeg';
    const raw = atob(b64);
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) {
      bytes[i] = raw.charCodeAt(i);
    }
    const safeName = item.name?.trim() || `shared_${index + 1}.jpg`;
    return new File([bytes], safeName, { type: mime });
  } catch {
    return null;
  }
}
