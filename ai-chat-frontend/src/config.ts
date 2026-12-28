/**
 * 动态后端地址计算
 *
 * Capacitor App：启动前探测家庭局域网与 Tailscale 两个候选端点。
 *   家庭局域网优先；不可达时回退 Tailscale。
 * 浏览器本地：127.0.0.1:8005
 * 浏览器远程（Tailscale）：使用当前 host + :8005
 *   — 不传 token，后端通过 Tailscale IP 认证（WireGuard 密码学保证 IP 不可伪造）
 *
 * 部署配置：Capacitor App 连接的 PC 地址/端口从 Vite 环境变量读取
 *   VITE_BACKEND_HOST / VITE_BACKEND_PORT（配 ai-chat-frontend/.env）
 *   留空回退到默认值，方便开源者改成自己的 Tailscale IP。
 */

const PC_TAILSCALE_IP = (import.meta as any).env?.VITE_BACKEND_HOST || '';
const PC_LAN_IP = (import.meta as any).env?.VITE_BACKEND_LAN_HOST || '';
const BACKEND_PORT = (import.meta as any).env?.VITE_BACKEND_PORT || '8005';
const ACTIVE_ENDPOINT_KEY = 'mirrow_active_backend';
const LAN_PROBE_TIMEOUT_MS = 3000;
const REMOTE_PROBE_TIMEOUT_MS = 5000;

import { classifyEndpoint, orderMobileCandidates } from './lib/autoRoutePolicy';

let activeMobileApiBase = PC_TAILSCALE_IP ? `http://${PC_TAILSCALE_IP}:${BACKEND_PORT}` : '';
let refreshInFlight: Promise<boolean> | null = null;

function isCapacitor(): boolean {
  // The web SDK also registers window.Capacitor (e.g. via MiBandPanel).
  // Its presence is not evidence of an Android/iOS native bridge.
  return (window as any).Capacitor?.isNativePlatform?.() === true;
}

/** 检测当前设备平台：pc | mobile。后端据此过滤可用工具。 */
export function getPlatform(): string {
  if (isCapacitor()) return 'mobile';
  if (/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) return 'mobile';
  return 'pc';
}

export function getApiBase(): string {
  if (isCapacitor()) {
    return activeMobileApiBase;
  }
  const host = window.location.hostname;
  if (host === '127.0.0.1' || host === 'localhost') {
    return `http://127.0.0.1:${BACKEND_PORT}`;
  }
  return `${window.location.protocol}//${host}:${BACKEND_PORT}`;
}

export function getWsBase(): string {
  if (isCapacitor()) {
    return activeMobileApiBase.replace(/^http/, 'ws');
  }
  const host = window.location.hostname;
  if (host === '127.0.0.1' || host === 'localhost') {
    return `ws://127.0.0.1:${BACKEND_PORT}`;
  }
  const wsProtocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
  return `${wsProtocol}://${host}:${BACKEND_PORT}`;
}

/** 手机端候选地址。只返回构建时配置的固定地址，不接受运行时任意主机。 */
export function getMobileBackendCandidates(): string[] {
  const values = [
    PC_LAN_IP ? `http://${PC_LAN_IP}:${BACKEND_PORT}` : '',
    PC_TAILSCALE_IP ? `http://${PC_TAILSCALE_IP}:${BACKEND_PORT}` : '',
  ];
  return [...new Set(values.filter(Boolean))];
}

async function endpointIsReachable(apiBase: string, timeoutMs: number): Promise<boolean> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${apiBase}/api/system/task-status`, {
      method: 'GET',
      cache: 'no-store',
      signal: controller.signal,
      headers: { 'X-Client-Platform': 'mobile' },
    });
    return response.ok;
  } catch {
    return false;
  } finally {
    window.clearTimeout(timer);
  }
}

async function readNativeRouteHint(): Promise<{ hasWifi?: boolean; hasCellular?: boolean; hasVpn?: boolean } | undefined> {
  const plugin = (window as any).Capacitor?.Plugins?.MobileTool;
  if (!plugin?.execute) return undefined;
  let timer = 0;
  try {
    const hint = await Promise.race([
      plugin.execute({ tool: 'get_network_route_hint', params: '{}' }),
      new Promise<null>(resolve => {
        timer = window.setTimeout(() => resolve(null), 350);
      }),
    ]);
    if (hint && typeof hint === 'object' && ('hasWifi' in hint || 'hasCellular' in hint || 'hasVpn' in hint)) {
      return {
        hasWifi: Boolean(hint.hasWifi),
        hasCellular: Boolean(hint.hasCellular),
        hasVpn: Boolean(hint.hasVpn),
      };
    }
  } catch {
    return undefined;
  } finally {
    if (timer) window.clearTimeout(timer);
  }
  return undefined;
}

async function pickBestReachable(candidates: string[], tailCandidate: string): Promise<string | null> {
  if (!candidates.length) return null;
  if (candidates.length === 1) {
    const ok = await endpointIsReachable(candidates[0], candidates[0] === tailCandidate ? REMOTE_PROBE_TIMEOUT_MS : LAN_PROBE_TIMEOUT_MS);
    return ok ? candidates[0] : null;
  }
  return new Promise(resolve => {
    const states: Array<boolean | null> = candidates.map(() => null);
    let settled = false;
    const tryResolve = () => {
      if (settled) return;
      for (let i = 0; i < candidates.length; i++) {
        if (states[i] === true) {
          settled = true;
          resolve(candidates[i]);
          return;
        }
        if (states[i] === null) {
          return;
        }
      }
      if (states.every(item => item === false)) {
        settled = true;
        resolve(null);
      }
    };
    candidates.forEach((candidate, idx) => {
      const timeoutMs = candidate === tailCandidate ? REMOTE_PROBE_TIMEOUT_MS : LAN_PROBE_TIMEOUT_MS;
      void endpointIsReachable(candidate, timeoutMs).then(ok => {
        states[idx] = ok;
        tryResolve();
      });
    });
  });
}

async function prepareOrderedCandidates(): Promise<{ candidates: string[]; tailCandidate: string }> {
  const rawCandidates = getMobileBackendCandidates();
  const tailCandidate = PC_TAILSCALE_IP ? `http://${PC_TAILSCALE_IP}:${BACKEND_PORT}` : '';
  const hint = await readNativeRouteHint();
  const candidates = orderMobileCandidates(rawCandidates, hint);
  return { candidates, tailCandidate };
}

function saveActiveEndpoint(url: string): void {
  try {
    window.localStorage?.setItem(ACTIVE_ENDPOINT_KEY, url);
  } catch {
    /* localStorage may be absent in restricted WebViews or test VMs. */
  }
}

/** 必须在导入 App 及其 API 模块前调用，避免模块级 API_BASE 捕获旧端点。 */
export async function initializeBackendEndpoint(): Promise<void> {
  if (!isCapacitor()) return;

  const { candidates, tailCandidate } = await prepareOrderedCandidates();
  const reachable = await pickBestReachable(candidates, tailCandidate);
  if (reachable) {
    activeMobileApiBase = reachable;
    saveActiveEndpoint(reachable);
    return;
  }

  // 探测同时超时时不要复用上次的家庭 LAN 地址：出门后它必然不可达。
  // 选远程端点继续有界重试；若没有远程配置才保留唯一候选。
  activeMobileApiBase = tailCandidate || candidates[0] || '';
}

/** 网络切换后重新选择地址。调用方在变化时重载 WebView，刷新已缓存 API_BASE 的模块。 */
export async function refreshMobileBackendEndpoint(): Promise<boolean> {
  if (!isCapacitor()) return false;
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    const previous = activeMobileApiBase;
    const { candidates, tailCandidate } = await prepareOrderedCandidates();

    if (previous && classifyEndpoint(previous) === 'lan' && candidates.includes(previous) && candidates[0] !== previous) {
      if (await endpointIsReachable(previous, LAN_PROBE_TIMEOUT_MS)) {
        return false;
      }
    }

    const reachable = await pickBestReachable(candidates, tailCandidate);
    if (!reachable || reachable === previous) {
      return false;
    }
    activeMobileApiBase = reachable;
    saveActiveEndpoint(reachable);
    return true;
  })().finally(() => {
    refreshInFlight = null;
  });
  return refreshInFlight;
}
