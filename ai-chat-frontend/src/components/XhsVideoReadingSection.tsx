import React, { useEffect, useState } from 'react';
import { getApiBase } from '../config';

export interface VideoReadingConfig {
  enabled: boolean;
  frames_enabled: boolean;
  frame_preset: 'economy' | 'standard' | 'detailed';
  max_duration_seconds: number;
  audio_analysis_enabled: boolean;
  diandian_enabled: boolean;
}

interface TokenEstimate {
  enabled: boolean;
  channels: string[];
  image_count_min: number;
  image_count_max: number;
  vision_tokens_min: number;
  vision_tokens_max: number;
  text_tokens_min: number;
  text_tokens_max: number;
  total_tokens_min: number;
  total_tokens_max: number;
  summary_label: string;
  note: string;
}

interface ToolStatus {
  ffmpeg_available: boolean;
  scrcpy_available: boolean;
  faster_whisper_available: boolean;
  librosa_available: boolean;
  audio_separator_available: boolean;
  audio_capture_note: string;
}

const DEFAULT_CONFIG: VideoReadingConfig = {
  enabled: false,
  frames_enabled: true,
  frame_preset: 'standard',
  max_duration_seconds: 60,
  audio_analysis_enabled: false,
  diandian_enabled: false,
};

const PRESET_ESTIMATES: Record<VideoReadingConfig['frame_preset'], [number, number, number, number]> = {
  economy: [2, 3, 600, 2300],
  standard: [6, 8, 1800, 6120],
  detailed: [10, 14, 3600, 11900],
};

function computeLocalEstimate(cfg: VideoReadingConfig): TokenEstimate {
  if (!cfg.enabled || (!cfg.frames_enabled && !cfg.diandian_enabled)) {
    return {
      enabled: false,
      channels: [],
      image_count_min: 0,
      image_count_max: 0,
      vision_tokens_min: 0,
      vision_tokens_max: 0,
      text_tokens_min: 0,
      text_tokens_max: 0,
      total_tokens_min: 0,
      total_tokens_max: 0,
      summary_label: '未开启（0 tokens，跳过视频）',
      note: '保持跳过视频；现有图文浏览行为与消耗完全不变。',
    };
  }
  let imgMin = 0;
  let imgMax = 0;
  let visMin = 0;
  let visMax = 0;
  let txtMin = 0;
  let txtMax = 0;
  const channels: string[] = [];
  if (cfg.frames_enabled) {
    const [iMin, iMax, vMin, vMax] = PRESET_ESTIMATES[cfg.frame_preset];
    imgMin = iMin;
    imgMax = iMax;
    visMin = vMin;
    visMax = vMax;
    channels.push('本地抽帧');
    if (cfg.audio_analysis_enabled) {
      txtMin += 200;
      txtMax += 700;
      channels.push('音轨/配乐分析');
    }
  }
  if (cfg.diandian_enabled) {
    txtMin += 250;
    txtMax += 600;
    channels.push('问点点摘要');
  }
  const totalMin = visMin + txtMin;
  const totalMax = visMax + txtMax;
  const imgPart = imgMax > 0 ? `，${imgMin}–${imgMax} 张图` : '，仅文本（0 张视觉图）';
  return {
    enabled: true,
    channels,
    image_count_min: imgMin,
    image_count_max: imgMax,
    vision_tokens_min: visMin,
    vision_tokens_max: visMax,
    text_tokens_min: txtMin,
    text_tokens_max: txtMax,
    total_tokens_min: totalMin,
    total_tokens_max: totalMax,
    summary_label: `约 ${totalMin.toLocaleString()}–${totalMax.toLocaleString()} tokens / 条${imgPart}`,
    note: '按常见视觉底座估算；同视频与同配置会命中本地缓存，重复查看不再重新读取。',
  };
}

interface Props {
  showToast?: (type: string, msg: string) => void;
}

export const XhsVideoReadingSection: React.FC<Props> = ({ showToast }) => {
  const [config, setConfig] = useState<VideoReadingConfig>(DEFAULT_CONFIG);
  const [estimate, setEstimate] = useState<TokenEstimate>(() => computeLocalEstimate(DEFAULT_CONFIG));
  const [tools, setTools] = useState<ToolStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const toast = (type: string, msg: string) => {
    if (showToast) showToast(type, msg);
  };

  useEffect(() => {
    let cancelled = false;
    fetch(`${getApiBase()}/api/xhs-posts/video-config`, { cache: 'no-store' })
      .then(r => (r.ok ? r.json() : null))
      .then(data => {
        if (cancelled || !data?.config) return;
        setConfig(data.config);
        setEstimate(data.estimate || computeLocalEstimate(data.config));
        if (data.tools) setTools(data.tools);
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const persistConfig = async (next: VideoReadingConfig) => {
    const prev = config;
    setConfig(next);
    setEstimate(computeLocalEstimate(next));
    setSaving(true);
    try {
      const res = await fetch(`${getApiBase()}/api/xhs-posts/video-config`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(next),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (data?.config) setConfig(data.config);
      if (data?.estimate) setEstimate(data.estimate);
      if (data?.tools) setTools(data.tools);
      toast('success', '✅ 小红书视频阅读设置已保存');
    } catch {
      setConfig(prev);
      setEstimate(computeLocalEstimate(prev));
      toast('error', '❌ 保存视频阅读设置失败');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="settings-section">
      <h4>🎬 小红书视频阅读（双通道）</h4>
      <p className="help-text">
        默认关闭，不影响现有图文浏览与回复。开启后，AI 看你的主页、搜索指定作者或刷首页/话题时都能读取视频，并按开启的通道分别标注来源注入。
      </p>

      <label className="toggle" style={{ marginTop: '0.4rem' }}>
        <input
          type="checkbox"
          checked={config.enabled}
          disabled={loading || saving}
          onChange={e => void persistConfig({ ...config, enabled: e.target.checked })}
        />
        <span className="toggle-slider"></span>
        开启小红书视频阅读（不限主页与次数）
      </label>

      {config.enabled && (
        <div style={{ marginTop: '0.75rem', display: 'flex', flexDirection: 'column', gap: '0.65rem' }}>
          {/* 通道一：本地抽帧与音轨 */}
          <div style={{ padding: '0.6rem 0.75rem', borderRadius: '8px', border: '1px solid rgba(128,128,128,0.22)' }}>
            <label className="toggle">
              <input
                type="checkbox"
                checked={config.frames_enabled}
                disabled={loading || saving}
                onChange={e => void persistConfig({ ...config, frames_enabled: e.target.checked })}
              />
              <span className="toggle-slider"></span>
              通道一：本地抽帧看画面（不依赖外部大模型直传视频）
            </label>

            {config.frames_enabled && (
              <div style={{ marginTop: '0.5rem', paddingLeft: '0.25rem', display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
                <label className="help-text" style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  抽帧精度
                  <select
                    value={config.frame_preset}
                    disabled={loading || saving}
                    onChange={e => void persistConfig({ ...config, frame_preset: e.target.value as VideoReadingConfig['frame_preset'] })}
                  >
                    <option value="economy">省流 2×2 拼图（2–3 张图 · 低消耗）</option>
                    <option value="standard">标准关键帧（6–8 张图 · 均衡）</option>
                    <option value="detailed">精细关键帧（10–14 张图 · 高细节）</option>
                  </select>
                </label>

                <label className="help-text" style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  单条最长截取
                  <select
                    value={String(config.max_duration_seconds)}
                    disabled={loading || saving}
                    onChange={e => void persistConfig({ ...config, max_duration_seconds: Number(e.target.value) })}
                  >
                    {![30, 60, 120, 180, 300].includes(config.max_duration_seconds) && (
                      <option value={String(config.max_duration_seconds)}>
                        前 {config.max_duration_seconds} 秒
                      </option>
                    )}
                    <option value="30">前 30 秒</option>
                    <option value="60">前 1 分钟（默认）</option>
                    <option value="120">前 2 分钟</option>
                    <option value="180">前 3 分钟</option>
                    <option value="300">前 5 分钟</option>
                  </select>
                </label>

                <label className="toggle">
                  <input
                    type="checkbox"
                    checked={config.audio_analysis_enabled}
                    disabled={loading || saving}
                    onChange={e => void persistConfig({ ...config, audio_analysis_enabled: e.target.checked })}
                  />
                  <span className="toggle-slider"></span>
                  音轨人声转写（Whisper）与配乐结构分析（本地零 API 费用）
                </label>
                {config.audio_analysis_enabled && tools && (
                  <p className="help-text" style={{ margin: 0 }}>
                    {tools.audio_capture_note}
                  </p>
                )}
              </div>
            )}
          </div>

          {/* 通道二：问点点 AI 摘要 */}
          <div style={{ padding: '0.6rem 0.75rem', borderRadius: '8px', border: '1px solid rgba(128,128,128,0.22)' }}>
            <label className="toggle">
              <input
                type="checkbox"
                checked={config.diandian_enabled}
                disabled={loading || saving}
                onChange={e => void persistConfig({ ...config, diandian_enabled: e.target.checked })}
              />
              <span className="toggle-slider"></span>
              通道二：问小红书内置助手「点点」（官方半屏浮层，不发私信）
            </label>
          </div>
        </div>
      )}

      {/* 预估 Token 花销 */}
      <div
        style={{
          marginTop: '0.65rem',
          padding: '0.55rem 0.75rem',
          borderRadius: '8px',
          background: 'rgba(128,128,128,0.08)',
          fontSize: '0.88em',
        }}
      >
        <div><strong>单条视频预估花销：</strong>{estimate.summary_label}</div>
        {estimate.enabled && (
          <div className="help-text" style={{ marginTop: '0.25rem', marginBottom: 0 }}>
            视觉约 {estimate.vision_tokens_min.toLocaleString()}–{estimate.vision_tokens_max.toLocaleString()} tokens
            + 文本约 {estimate.text_tokens_min.toLocaleString()}–{estimate.text_tokens_max.toLocaleString()} tokens。
            {estimate.note}
          </div>
        )}
        {!estimate.enabled && (
          <div className="help-text" style={{ marginTop: '0.25rem', marginBottom: 0 }}>{estimate.note}</div>
        )}
      </div>
    </div>
  );
};

export default XhsVideoReadingSection;
