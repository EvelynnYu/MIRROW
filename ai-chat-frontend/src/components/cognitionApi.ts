import { getApiBase } from '../config';

export async function cognitionRequest(path: string, body?: unknown, method = 'POST', timeoutMs = 15000) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${getApiBase()}/api/cognition${path}`, {
      method: body === undefined ? 'GET' : method, signal: controller.signal,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail : '请求失败，请刷新核对'), { status: response.status });
    return data;
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw new Error('等待超时，结果未确认，请刷新核对后再操作');
    throw error;
  } finally { window.clearTimeout(timer); }
}

export type PeriodHorizon = 'week' | 'month' | 'quarter' | 'year';

export type PeriodProfileItem = {
  id: string;
  subject: 'human' | 'k' | 'shared';
  is_shared: boolean;
  dimension: string;
  dimension_label: string;
  item_kind: 'timeline' | 'continuity' | 'state_change';
  summary: string;
  importance: number;
  confidence: number;
};

export type PeriodBookLink = {
  domain: 'self' | 'other' | 'world';
  name: string;
  updated_at: string;
};

export type PeriodCard = {
  period_kind: PeriodHorizon;
  period_key: string;
  title: string;
  date_from: string;
  date_to: string;
  items: PeriodProfileItem[];
  stats: {
    sentinel?: {
      summary_days?: number;
      window_days?: number;
      steps?: { observed_days: number; avg: number; outing_days: number };
      sleep?: { observed_days: number; avg_hours: number; avg_score?: number };
      heart_rate?: { observed_days: number; avg: number };
      pc_active_min?: { observed_days: number; avg_min: number; caveat?: string };
      screen_time_total_min?: { observed_days: number; avg_min: number; caveat?: string };
    };
    habit_radar?: { complete_days?: number; dimensions?: Record<string, number> };
    wander?: { total_activities?: number; active_days?: number; by_cluster?: Record<string, number> };
  };
  book_updates: PeriodBookLink[];
};

export type PeriodProfileResponse = {
  subject_id: 'human' | 'k';
  period_kind: PeriodHorizon;
  available_counts: Record<PeriodHorizon, number>;
  periods: PeriodCard[];
};

export async function fetchProfilePeriods(
  subjectId: 'human' | 'k',
  kind: PeriodHorizon,
  limit = 60,
): Promise<PeriodProfileResponse> {
  const params = new URLSearchParams({ subject_id: subjectId, kind, limit: String(limit) });
  return cognitionRequest(`/profile/periods?${params.toString()}`);
}

export async function cognitionPendingCounts() {
  try { return await cognitionRequest('/maintenance/counts'); }
  catch (error) {
    // An installed app and its backend may be upgraded at different times.
    if ((error as { status?: number }).status !== 404) throw error;
    const data = await cognitionRequest('/maintenance');
    const counts: Record<string, number> = {};
    for (const item of data.records) if (['pending', 'applying'].includes(item.status)) {
      const domain = item.proposal.domain;
      counts[domain] = (counts[domain] || 0) + 1;
    }
    return { counts, complete: !data.damaged_records };
  }
}
