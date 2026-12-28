import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { Capacitor } from '@capacitor/core';

const source = readFileSync(new URL('../src/config.ts', import.meta.url), 'utf8')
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
function config(capacitor, userAgent = 'Desktop browser') {
  const exports = {};
  const context = {
    exports, testEnv: { VITE_BACKEND_HOST: 'mobile-backend.invalid' },
    require: (id) => {
      if (id === './lib/autoRoutePolicy') return autoRoutePolicy;
      throw new Error(`Unexpected module require: ${id}`);
    },
    window: { location: { hostname: 'localhost', protocol: 'http:' }, Capacitor: capacitor },
    navigator: { userAgent },
  };
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
  return { api: exports, window: context.window };
}
test('loading Capacitor web SDK must not switch desktop endpoint or platform', async () => {
  const { api, window } = config(undefined);
  await api.initializeBackendEndpoint();
  window.Capacitor = { getPlatform: () => 'web', isNativePlatform: () => false };
  assert.equal(api.getPlatform(), 'pc');
  assert.equal(api.getApiBase(), 'http://127.0.0.1:8005');
  assert.equal(api.getWsBase(), 'ws://127.0.0.1:8005');
  await api.initializeBackendEndpoint(); // Desktop must never probe native endpoints.
});
test('native Android keeps native endpoint even with localhost WebView origin', () => {
  const { api } = config({ getPlatform: () => 'android', isNativePlatform: () => true });
  assert.equal(api.getPlatform(), 'mobile');
  assert.equal(api.getApiBase(), 'http://mobile-backend.invalid:8005');
  assert.equal(api.getWsBase(), 'ws://mobile-backend.invalid:8005');
});
test('installed Capacitor web runtime is correctly classified', () => {
  assert.equal(Capacitor.isNativePlatform(), false);
  const { api } = config(Capacitor);
  assert.equal(api.getPlatform(), 'pc');
  assert.equal(api.getApiBase(), 'http://127.0.0.1:8005');
});
test('mobile browser keeps browser endpoint; presence of SDK is not a native bridge', () => {
  const { api } = config({ getPlatform: () => 'web', isNativePlatform: () => false }, 'Android Mobile');
  assert.equal(api.getPlatform(), 'mobile');
  assert.equal(api.getApiBase(), 'http://127.0.0.1:8005');
});
