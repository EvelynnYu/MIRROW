import { getApiBase } from '../../config';
import { credentialReady } from './sourceCredentials';

export type ModelSource = { id: string; label: string; model: string; profile: string; json_mode: string; thinking: string; system_role: string; sampling: boolean; enabled: boolean; roles?: string[]; allowed_nodes?: string[]; attempt_timeout_seconds?: number | null };
export type Station = { id: string; name: string; base_url: string; protocol: string; key_env: string; key_configured?: boolean; credential_kind?: 'api_key' | string; credential_ready?: boolean; trusted?: boolean | null; default_trusted?: boolean; enabled: boolean; models: ModelSource[] };
export type PrivacyProtectionPolicy = { enabled: boolean; mask_gps_address: boolean; mask_pc_window_title: boolean; mask_phone_notifications: boolean; mask_delivery_branch: boolean; outbound_pii_redact: boolean; strip_image_exif: boolean };
export type TrustedMediaPolicy = { trust_google_official: boolean; visual_enabled: boolean; protect_camera: boolean; protect_screenshots: boolean; visual_sources: string[]; visual_fallback: 'block' | 'fallback_current'; audio_enabled: boolean; audio_sources: string[]; audio_fallback: 'transcript' | 'block' | 'fallback_current' };
export type TrustedMediaChoice = { id: string; kind: 'profile' | 'station_model'; label: string; group_id: string; group_label: string; source_label: string; billing_label: string; station_id: string; station_name: string; model: string; family: string; available: boolean; trusted: boolean; supports_vision: boolean; supports_audio: boolean };
export type TrustedMediaCatalog = { active_main_profile?: { id: string; label: string; station_id?: string; station_name?: string; trusted?: boolean; supports_vision?: boolean; supports_audio?: boolean } | null; trusted_station_count: number; choices: TrustedMediaChoice[] };
export type TaskGroup = { id: string; label: string; description: string; prefix_family?: string; prefer_official_flash?: boolean; nodes: { id: string; label: string; description?: string; function_family?: string; function_label?: string; default_category?: string; single_source?: boolean }[] };
export type CategoryPolicy = { inherit_from?: 'main' | 'dayend_deep' | 'memory_coding' | 'utility_fast' | null; peak_enabled: boolean; constant: string[]; peak: string[]; valley: string[] | null; schedule: 'official' | 'custom'; windows: {start: string; end: string}[]; weekdays: number[]; holiday_dates: string[]; retry_rounds?: number; retry_delay_seconds?: number; expiry_seconds?: number };
export type TaskCategory = {id: string; label: string; description?: string; groups: TaskGroup[]};
export type ExpressionNode = { id: string; label: string; description: string; source_id: string | null; model: string | null; source_name: string | null };
export type PersonaExpressionPolicy = {
  mode: 'legacy' | 'unified' | 'separate';
  secondary_source_id: string | null;
  fallback_source_ids: string[];
  include_persona_internal: boolean;
  fallback_to_stable_flash: boolean;
};
export type PersonaChoice = {
  id: string;
  kind: 'profile' | 'station_model';
  label: string;
  group_id: string;
  group_label: string;
  source_label: string;
  billing_label: string;
  station_id?: string;
  station_name?: string;
  model: string;
  family: string;
  available: boolean;
};
export type PersonaNodeStatus = {
  id: string;
  label: string;
  description: string;
  source_id: string | null;
  model: string | null;
  model_label: string | null;
  source_name: string | null;
  managed_by_persona: boolean;
};
export type PersonaExpressionCatalog = {
  active_main_profile: {
    id: string;
    label: string;
    model: string;
    group_id?: string;
    group_label?: string;
    source_label?: string;
    billing_label?: string;
    available: boolean;
  } | null;
  choices: PersonaChoice[];
  primary_nodes: PersonaNodeStatus[];
  internal_nodes: PersonaNodeStatus[];
};
export type ApiConfig = { expression_nodes?: ExpressionNode[]; persona_expression?: PersonaExpressionPolicy; persona_expression_catalog?: PersonaExpressionCatalog; privacy_protection?: PrivacyProtectionPolicy; trusted_media?: TrustedMediaPolicy; trusted_media_catalog?: TrustedMediaCatalog; stations: Station[]; chains: Record<string, string[]>; overrides: Record<string, string[]>; timeout_seconds: number; revision: string; groups: TaskGroup[]; profiles: Record<string, string>; policies?: Record<string, CategoryPolicy>; assignments?: Record<string,string>; categories?: TaskCategory[]; stable_sources?: Record<string,string> };
export type Attempt = { id: string; task_id: string; category: string; node: string; station_id: string; station_name: string; source_id: string; model: string; ordinal: number; started_at: string; ended_at: string | null; duration_ms: number | null; status: string; error_code: string; finish_reason?: string | null; http_status: number; trace_id: string; input_tokens: number | null; output_tokens: number | null; cached_input_tokens?: number | null; cache_write_input_tokens?: number | null };
export type CallSummary = { category: string; node: string; station_id: string; station_name: string; source_id: string; model: string; calls: number; success: number; failures: number; refusals: number; running: number; input_tokens: number | null; output_tokens: number | null; cached_input_tokens?: number | null; cache_reported_input_tokens?: number | null };
export type CallsSnapshot = { summary: CallSummary[]; tasks: { id: string; status: string; attempts: Attempt[] }[]; total_tasks: number; page: number; page_size: number; updated_at: string; nodes: string[]; node_labels?: Record<string, string>; category_labels?: Record<string, string>; stations?: { id: string; name: string }[] };

export async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`${getApiBase()}/api/api-sources/${path}`, { ...options, cache: 'no-store', signal: options.signal ?? AbortSignal.timeout(20000), headers: { 'Content-Type': 'application/json', ...options.headers } });
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '配置字段有误，请检查后重试');
  return body as T;
}

export const sourceOptions = (config: ApiConfig) => config.stations.flatMap(station => station.models.map(model => ({ id: model.id, label: `${station.name} · ${model.label}`, hint: model.model, allowedNodes: model.allowed_nodes, disabled: !station.enabled || !model.enabled || !credentialReady(station), station })));
export const newId = (prefix: string) => `${prefix}_${crypto.randomUUID().replaceAll('-', '').slice(0, 16)}`;

export const profileDefaults = (profile: string): Pick<ModelSource, 'json_mode' | 'thinking' | 'system_role' | 'sampling'> => ({
  json_mode: profile === 'generic' ? 'prompt' : 'json_object',
  thinking: ['siliconflow-qwen', 'siliconflow-deepseek', 'qwen', 'deepseek', 'glm'].includes(profile) ? 'off' : 'default',
  system_role: profile === 'gpt-reasoning' ? 'developer' : 'system',
  sampling: profile !== 'gpt-reasoning',
});
