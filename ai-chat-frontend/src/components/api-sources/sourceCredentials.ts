import type { Station } from './apiSourcesApi';

export function credentialReady(station: Pick<Station, 'protocol' | 'credential_ready' | 'key_configured'>): boolean {
  return station.credential_ready ?? !!station.key_configured;
}

export function credentialLabel(station: Pick<Station, 'protocol' | 'credential_ready' | 'key_configured'>, pendingKey = false): string {
  return pendingKey ? '待保存密钥' : credentialReady(station) ? '密钥已配置' : '缺少密钥';
}

export function stationForSave(station: Station, pendingKey?: string) {
  const stored = { ...station };
  delete stored.key_configured;
  delete stored.credential_kind;
  delete stored.credential_ready;
  delete stored.default_trusted;
  return { ...stored, ...(pendingKey ? { api_key: pendingKey } : {}) };
}

export type SourceTestResult = { status: string; error_code?: string; duration_ms?: number; http_status?: number; generation_tested?: boolean; test_kind?: string };

export function sourceTestLabel(result: SourceTestResult): string {
  const duration = result.duration_ms == null ? '' : ` · ${result.duration_ms} ms`;
  if (result.status !== 'ok') return `检查未通过 · ${result.error_code || result.status}${result.http_status ? ` · HTTP ${result.http_status}` : ''}`;
  if (result.generation_tested === false || result.test_kind === 'model_catalog') return `连接与型号目录检查通过 · 未验证生成${duration}`;
  return `连接与 JSON 校验通过${duration}`;
}
