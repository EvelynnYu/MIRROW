import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import {
  SKIP_LAUNCH_OVERLAY_KEY,
  consumeSkipNextLaunchOverlay,
  markSkipNextLaunchOverlay,
} from '../src/lib/launchOverlayBypass.ts';

const configSource = readFileSync(new URL('../src/config.ts', import.meta.url), 'utf8')
  .replaceAll('(import.meta as any).env', 'testEnv');
const policySource = readFileSync(new URL('../src/lib/autoRoutePolicy.ts', import.meta.url), 'utf8');

const autoRoutePolicy = (() => {
  const exports = {};
  vm.runInNewContext(
    ts.transpileModule(policySource, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
    { exports, URL },
  );
  return exports;
})();

const LAN_URL = 'http://192.168.1.10:8005';
const TAIL_URL = 'http://100.64.0.2:8005';

function createMobileConfig({ hint = { hasWifi: true, hasCellular: false, hasVpn: false }, reachable = [] } = {}) {
  const exports = {};
  const storageMap = new Map();
  let currentHint = hint;
  let currentReachable = new Set(reachable);
  const probedUrls = [];
  const win = {
    location: { hostname: 'localhost', protocol: 'http:' },
    localStorage: {
      getItem: k => storageMap.get(k) ?? null,
      setItem: (k, v) => storageMap.set(k, String(v)),
      removeItem: k => storageMap.delete(k),
    },
    setTimeout,
    clearTimeout,
    Capacitor: {
      getPlatform: () => 'android',
      isNativePlatform: () => true,
      Plugins: {
        MobileTool: {
          execute: async () => currentHint,
        },
      },
    },
  };
  const context = {
    exports,
    testEnv: {
      VITE_BACKEND_LAN_HOST: '192.168.1.10',
      VITE_BACKEND_HOST: '100.64.0.2',
      VITE_BACKEND_PORT: '8005',
    },
    require: (id) => {
      if (id === './lib/autoRoutePolicy') return autoRoutePolicy;
      throw new Error(`Unexpected require: ${id}`);
    },
    fetch: async (url) => {
      const target = String(url);
      probedUrls.push(target);
      const base = target.replace(/\/api\/system\/task-status$/, '');
      if (currentReachable.has(base)) {
        return { ok: true };
      }
      throw new Error('timeout');
    },
    AbortController,
    window: win,
    navigator: { userAgent: 'Android Mobile' },
  };
  vm.runInNewContext(ts.transpileModule(configSource, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
  return {
    api: exports,
    probedUrls,
    setHint: next => { currentHint = next; },
    setReachable: next => { currentReachable = new Set(next); },
  };
}

test('refreshMobileBackendEndpoint keeps current LAN endpoint when all probes time out on resume', async () => {
  const env = createMobileConfig({ reachable: [LAN_URL, TAIL_URL] });
  await env.api.initializeBackendEndpoint();
  assert.equal(env.api.getApiBase(), LAN_URL);

  env.setReachable([]);
  const changed = await env.api.refreshMobileBackendEndpoint();
  assert.equal(changed, false);
  assert.equal(env.api.getApiBase(), LAN_URL);
});

test('refreshMobileBackendEndpoint stays on reachable LAN even when Android temporarily drops hasWifi hint', async () => {
  const env = createMobileConfig({ reachable: [LAN_URL, TAIL_URL] });
  await env.api.initializeBackendEndpoint();
  assert.equal(env.api.getApiBase(), LAN_URL);

  env.setHint({ hasWifi: false, hasCellular: true, hasVpn: true });
  env.probedUrls.length = 0;
  const changed = await env.api.refreshMobileBackendEndpoint();
  assert.equal(changed, false);
  assert.equal(env.api.getApiBase(), LAN_URL);
  assert.deepEqual(env.probedUrls, [`${LAN_URL}/api/system/task-status`]);
});

test('refreshMobileBackendEndpoint switches LAN to Tailscale only when LAN is unreachable and Tailscale responds', async () => {
  const env = createMobileConfig({ reachable: [LAN_URL, TAIL_URL] });
  await env.api.initializeBackendEndpoint();
  assert.equal(env.api.getApiBase(), LAN_URL);

  env.setHint({ hasWifi: false, hasCellular: true, hasVpn: true });
  env.setReachable([TAIL_URL]);
  const changed = await env.api.refreshMobileBackendEndpoint();
  assert.equal(changed, true);
  assert.equal(env.api.getApiBase(), TAIL_URL);
});

test('refreshMobileBackendEndpoint upgrades Tailscale back to LAN when Wi-Fi returns', async () => {
  const env = createMobileConfig({
    hint: { hasWifi: false, hasCellular: true, hasVpn: true },
    reachable: [TAIL_URL],
  });
  await env.api.initializeBackendEndpoint();
  assert.equal(env.api.getApiBase(), TAIL_URL);

  env.setHint({ hasWifi: true, hasCellular: false, hasVpn: false });
  env.setReachable([LAN_URL, TAIL_URL]);
  const changed = await env.api.refreshMobileBackendEndpoint();
  assert.equal(changed, true);
  assert.equal(env.api.getApiBase(), LAN_URL);
});

test('launch overlay bypass flag is strictly one-shot and leaves cold start / manual reload intact', () => {
  const backing = new Map();
  const storage = {
    getItem: k => backing.get(k) ?? null,
    setItem: (k, v) => backing.set(k, String(v)),
    removeItem: k => backing.delete(k),
  };

  assert.equal(consumeSkipNextLaunchOverlay(storage), false);

  markSkipNextLaunchOverlay(storage);
  assert.equal(backing.get(SKIP_LAUNCH_OVERLAY_KEY), '1');

  assert.equal(consumeSkipNextLaunchOverlay(storage), true);
  assert.equal(backing.has(SKIP_LAUNCH_OVERLAY_KEY), false);
  assert.equal(consumeSkipNextLaunchOverlay(storage), false);
});
