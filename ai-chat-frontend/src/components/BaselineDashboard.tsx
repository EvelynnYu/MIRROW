/** 习惯基线 — K 对人类伙伴日常身体与生活节律的熟悉度 */

import { formatDeviationSeverity } from '../lib/sentinelDisplay';

export interface BaselineDimension {
  available?: boolean;
  sample_days?: number;
  summary?: string | number;
}

export interface BaselineDriftDim {
  days?: number;
  severity?: string;
}

export interface BaselineData {
  confidence?: number;
  cold_start?: boolean;
  dimensions?: Record<string, BaselineDimension>;
  trend_signals?: Record<string, string>;
  drift?: {
    dimensions?: Record<string, BaselineDriftDim>;
  };
}

interface Props {
  baseline: BaselineData | null;
  todaySteps: number;
  todayHr: number | null;
}

const DIM_LABELS: Record<string, { icon: string; label: string; unit: string }> = {
  steps: { icon: '👣', label: '每日步数', unit: '步/天' },
  heart_rate: { icon: '♡', label: '静息心率', unit: '次/分' },
  sleep: { icon: '☾', label: '睡眠时长', unit: '小时' },
  pc_active: { icon: '💻', label: '电脑活跃', unit: '小时/天' },
  reply_interval: { icon: '◔', label: '对话间隔', unit: '秒' },
  outing: { icon: '◎', label: '外出步行', unit: '步' },
  push_feedback: { icon: '✉', label: '提醒互动', unit: '%' },
};

const TREND_GLYPHS: Record<string, string> = {
  rising: '↗',
  falling: '↘',
  stable: '→',
  uncertain: '~',
};

function extractNum(s: unknown): number {
  if (typeof s === 'number') return s;
  if (typeof s !== 'string') return NaN;
  const match = s.match(/[\d.]+/);
  return match ? parseFloat(match[0]) : NaN;
}

export default function BaselineDashboard({ baseline, todaySteps, todayHr }: Props) {
  if (!baseline) {
    return <div className="sentinel-empty">正在读取习惯基线…</div>;
  }

  const { confidence, cold_start, dimensions, trend_signals, drift } = baseline;
  const dims = dimensions || {};
  const trends = trend_signals || {};
  const driftDims = drift?.dimensions || {};

  const pct = Math.min(100, Math.max(0, Math.round((confidence || 0) * 100)));
  const estDays = Math.max(1, Math.round(pct * 0.18));

  return (
    <div className="sentinel-list-stack" style={{ gap: 12 }}>
      <div className="sentinel-card">
        <div className="sentinel-card-head">
          <span className="sentinel-card-title">
            {cold_start ? '🌱 习惯熟悉中' : '✦ 已掌握日常节律'}
          </span>
          <span className={`sentinel-pill ${cold_start ? 'warn' : 'live'}`}>
            熟悉度 {pct}% · 约 {estDays} 天样本
          </span>
        </div>
        <div className="sentinel-progress-track">
          <div className="sentinel-progress-fill" style={{ width: `${pct}%` }} />
        </div>
        <p className="sentinel-subcopy">
          {cold_start
            ? '还在积累这几天的步行、心率与使用节奏，样本满 3 天后会越来越贴合你的作息。'
            : '已经记住你平时偏舒缓的节律轮廓，当今天出现明显不同步时才会轻声提醒。'}
        </p>
      </div>

      <div className="sentinel-source-grid">
        {Object.entries(DIM_LABELS).map(([key, meta]) => {
          const dim = dims[key];
          if (!dim || !dim.available) return null;
          const trend = trends[key];
          const driftDim = driftDims[key];

          const baselineVal = extractNum(dim.summary);
          let currentVal: number | null = null;
          let currentPct: number | null = null;
          if (key === 'steps' && todaySteps > 0) {
            currentVal = todaySteps;
            currentPct = !isNaN(baselineVal) && baselineVal > 0 ? Math.round((todaySteps / baselineVal) * 100) : null;
          } else if (key === 'heart_rate' && todayHr) {
            currentVal = Math.round(todayHr);
            currentPct = !isNaN(baselineVal) && baselineVal > 0 ? Math.round((todayHr / baselineVal) * 100) : null;
          }

          const tone = currentPct !== null
            ? (currentPct < 30 ? 'danger' : currentPct < 60 ? 'warn' : currentPct > 150 ? 'cyan' : 'live')
            : 'muted';

          return (
            <div key={key} className="sentinel-source-card" style={{ cursor: 'default' }}>
              <div className="sentinel-source-top">
                <div className="sentinel-source-ident">
                  <span className="sentinel-source-orb">{meta.icon}</span>
                  <span className="sentinel-source-name">{meta.label}</span>
                </div>
                {driftDim && <span className="sentinel-pill danger">节律漂移</span>}
              </div>
              <div className="sentinel-source-reading">
                平时约 {dim.summary} {meta.unit}
              </div>
              {currentVal !== null && (
                <div className="sentinel-source-foot">
                  <span>今日已达 {currentVal}</span>
                  {currentPct !== null && <span className={`sentinel-pill ${tone}`}>{currentPct}%</span>}
                </div>
              )}
              {trend && (
                <div className="sentinel-source-foot">
                  <span>{TREND_GLYPHS[trend.slice(0, 1) === '↗' ? 'rising' : trend.slice(0, 1) === '↘' ? 'falling' : 'stable']} {trend}</span>
                </div>
              )}
              {currentVal === null && !trend && (
                <div className="sentinel-source-foot">
                  <span>今日暂未更新</span>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {Object.keys(driftDims).length > 0 && (
        <div className="sentinel-quote-card">
          <strong>节律变化提示：</strong>
          {Object.entries(driftDims).map(([k, v]) => {
            const sev = formatDeviationSeverity(v?.severity);
            return `${DIM_LABELS[k]?.label || k}${sev.label}（持续约 ${v?.days || '?'} 天）`;
          }).join(' · ')}
        </div>
      )}

      {Object.keys(dims).length === 0 && (
        <div className="sentinel-empty">还在学习你的生活节奏，等满 3 天记录就会呈现 7 维画像。</div>
      )}
    </div>
  );
}
