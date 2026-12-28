export type EndpointKind = 'lan' | 'tailscale' | 'other';

function parseIpv4(host: string): number[] | null {
  const parts = host.split('.');
  if (parts.length !== 4) return null;
  const nums: number[] = [];
  for (const part of parts) {
    if (!/^\d+$/.test(part)) return null;
    const val = Number(part);
    if (val < 0 || val > 255) return null;
    nums.push(val);
  }
  return nums;
}

export function classifyEndpoint(rawUrl: string): EndpointKind {
  if (!rawUrl) return 'other';
  try {
    const host = new URL(rawUrl.trim()).hostname.toLowerCase();
    if (!host) return 'other';
    if (host.endsWith('.ts.net')) return 'tailscale';
    const ip = parseIpv4(host);
    if (ip) {
      const [a, b] = ip;
      if (a === 100 && b >= 64 && b <= 127) return 'tailscale';
      if (a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31)) return 'lan';
    }
  } catch {
    return 'other';
  }
  return 'other';
}

export function orderMobileCandidates(
  candidates: string[],
  hint?: { hasWifi?: boolean; hasCellular?: boolean; hasVpn?: boolean },
): string[] {
  const unique = [...new Set(candidates.map(item => item.trim()).filter(Boolean))];
  if (unique.length <= 1 || !hint) return unique;

  const lan: string[] = [];
  const tailscale: string[] = [];
  const other: string[] = [];
  for (const item of unique) {
    const kind = classifyEndpoint(item);
    if (kind === 'lan') lan.push(item);
    else if (kind === 'tailscale') tailscale.push(item);
    else other.push(item);
  }

  if (hint.hasWifi) {
    return [...lan, ...tailscale, ...other];
  }
  if (hint.hasCellular || hint.hasVpn) {
    return [...tailscale, ...other, ...lan];
  }
  return unique;
}
