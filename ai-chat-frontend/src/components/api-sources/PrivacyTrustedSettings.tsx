import { useMemo, useState } from 'react';
import type {
  ApiConfig,
  PrivacyProtectionPolicy,
  TrustedMediaChoice,
  TrustedMediaPolicy,
} from './apiSourcesApi';

const DEFAULT_PRIVACY: PrivacyProtectionPolicy = {
  enabled: true,
  mask_gps_address: true,
  mask_pc_window_title: true,
  mask_phone_notifications: true,
  mask_delivery_branch: true,
  outbound_pii_redact: true,
  strip_image_exif: true,
};

const DEFAULT_TRUSTED_MEDIA: TrustedMediaPolicy = {
  trust_google_official: true,
  visual_enabled: true,
  protect_camera: true,
  protect_screenshots: false,
  visual_sources: [
    'profile:google-vertex-gemini-4-helium',
    'profile:google-aistudio-gemini-4-helium',
    'profile:deepseek-flash',
  ],
  visual_fallback: 'block',
  audio_enabled: true,
  audio_sources: [
    'profile:google-vertex-gemini-4-helium',
    'profile:google-aistudio-gemini-4-helium',
  ],
  audio_fallback: 'transcript',
};

const PRIVACY_ITEMS: Array<{
  key: keyof Omit<PrivacyProtectionPolicy, 'enabled'>;
  title: string;
  hint: string;
}> = [
  {
    key: 'mask_gps_address',
    title: 'GPS 街道门牌与精确经纬度粗化',
    hint: '传给模型时只保留城市/状态标签（公司、在家、外出等）；关闭后恢复街道门牌和原始坐标。',
  },
  {
    key: 'mask_pc_window_title',
    title: '电脑活跃窗口标题脱敏',
    hint: '剥离文档名、聊天对象与网页标题，只保留应用或进程名称；关闭后传入原始窗口标题。',
  },
  {
    key: 'mask_phone_notifications',
    title: '手机敏感通知摘录屏蔽',
    hint: '隐藏短信、验证码、银行、物流取件与办公软件正文，仅保留时间、来源名称与分类。',
  },
  {
    key: 'mask_delivery_branch',
    title: '外卖点单去掉门店与分店后缀',
    hint: '上下文中仅保留品牌名（如瑞幸、麦当劳），不向模型传具体街区或分店名，下单功能不受影响。',
  },
  {
    key: 'outbound_pii_redact',
    title: '出站文本敏感信息兜底脱敏',
    hint: '发送前按规则掩码常见 18 位身份证、手机号、银行卡、常见凭据（sk-/AIza/GitHub Token/Bearer/refresh_token 等）、本机路径与内网 IP；属有限规则兜底，不覆盖任意自定义格式密钥。',
  },
  {
    key: 'strip_image_exif',
    title: '出站图片清除 EXIF / XMP 元数据',
    hint: '送往视觉通道或模型前移除拍摄设备型号、GPS 定位标签与文本注释块。',
  },
];

type Props = {
  config: ApiConfig;
  disabled: boolean;
  onChange: (next: ApiConfig) => void;
};

type ChainEditorProps = {
  title: string;
  hint: string;
  chain: string[];
  choices: TrustedMediaChoice[];
  isChoiceTrusted: (choice: TrustedMediaChoice) => boolean;
  disabled: boolean;
  onChangeChain: (next: string[]) => void;
};

function MediaChainEditor({
  title,
  hint,
  chain,
  choices,
  isChoiceTrusted,
  disabled,
  onChangeChain,
}: ChainEditorProps) {
  const [pendingId, setPendingId] = useState('');
  const byId = useMemo(() => new Map(choices.map(item => [item.id, item])), [choices]);
  const remaining = useMemo(() => choices.filter(item => !chain.includes(item.id)), [choices, chain]);
  const selectedAdd = remaining.some(item => item.id === pendingId) ? pendingId : (remaining[0]?.id ?? '');

  const move = (index: number, delta: number) => {
    const target = index + delta;
    if (target < 0 || target >= chain.length) return;
    const next = [...chain];
    const [removed] = next.splice(index, 1);
    next.splice(target, 0, removed);
    onChangeChain(next);
  };

  return (
    <div className="api-source-chain">
      <h5>{title}</h5>
      <p>{hint}</p>
      <ol>
        {chain.map((id, index) => {
          const item = byId.get(id);
          const trusted = item ? isChoiceTrusted(item) : false;
          const warn = !item || !item.available || !trusted;
          const detailParts = item
            ? [
                trusted ? '受信任' : '未标记信任（运行时会跳过）',
                item.available ? '凭据就绪' : '未配置或已停用',
                item.billing_label,
                item.model,
              ].filter(Boolean)
            : ['配置项未在当前模型目录中'];
          return (
            <li key={id}>
              <span className="api-order">{index + 1}</span>
              <div className="api-source-caption">
                <strong>{item ? `${item.source_label} · ${item.label}` : id}</strong>
                <small className={warn ? 'api-warning' : ''}>{detailParts.join(' · ')}</small>
              </div>
              <div className="api-row-actions">
                <button
                  type="button"
                  disabled={disabled || index === 0}
                  onClick={() => move(index, -1)}
                  aria-label={`上移 ${item?.label ?? id}`}
                >
                  上移
                </button>
                <button
                  type="button"
                  disabled={disabled || index === chain.length - 1}
                  onClick={() => move(index, 1)}
                  aria-label={`下移 ${item?.label ?? id}`}
                >
                  下移
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => onChangeChain(chain.filter(entry => entry !== id))}
                >
                  移除
                </button>
              </div>
            </li>
          );
        })}
        {chain.length === 0 && (
          <li>
            <span className="api-order">-</span>
            <div className="api-source-caption">
              <strong className="api-warning">当前未配置顺位</strong>
              <small>触发该类媒体时将直接执行下方的降级策略。</small>
            </div>
          </li>
        )}
      </ol>
      <div className="api-add-source">
        <select
          disabled={disabled || remaining.length === 0}
          value={selectedAdd}
          onChange={event => setPendingId(event.target.value)}
        >
          {remaining.length === 0 ? (
            <option value="">没有可添加的候选渠道</option>
          ) : (
            remaining.map(item => (
              <option key={item.id} value={item.id}>
                {`[${isChoiceTrusted(item) ? '受信任' : '未信任'}${item.available ? '' : '·未就绪'}] ${item.source_label} · ${item.label}`}
              </option>
            ))
          )}
        </select>
        <div className="api-row-actions">
          <button
            type="button"
            disabled={disabled || !selectedAdd}
            onClick={() => {
              if (!selectedAdd || chain.includes(selectedAdd)) return;
              onChangeChain([...chain, selectedAdd]);
              setPendingId('');
            }}
          >
            添加到顺位
          </button>
        </div>
        <small>在「渠道管理」展开站点后可勾选「信任此渠道」；实际调用时按顺序跳过不可用或未信任来源。</small>
      </div>
    </div>
  );
}

export default function PrivacyTrustedSettings({ config, disabled, onChange }: Props) {
  const privacy: PrivacyProtectionPolicy = { ...DEFAULT_PRIVACY, ...(config.privacy_protection ?? {}) };
  const media: TrustedMediaPolicy = {
    ...DEFAULT_TRUSTED_MEDIA,
    ...(config.trusted_media ?? {}),
    visual_sources: config.trusted_media?.visual_sources ?? DEFAULT_TRUSTED_MEDIA.visual_sources,
    audio_sources: config.trusted_media?.audio_sources ?? DEFAULT_TRUSTED_MEDIA.audio_sources,
  };
  const catalog = config.trusted_media_catalog;

  const updatePrivacy = (patch: Partial<PrivacyProtectionPolicy>) => {
    onChange({ ...config, privacy_protection: { ...privacy, ...patch } });
  };

  const updateMedia = (patch: Partial<TrustedMediaPolicy>) => {
    onChange({ ...config, trusted_media: { ...media, ...patch } });
  };

  const liveStationTrusted = (stationId: string, fallbackTrusted: boolean): boolean => {
    if (stationId === 'google_vertex_official' || stationId === 'google_aistudio_official') {
      return media.trust_google_official;
    }
    const found =
      config.stations.find(s => s.id === stationId)
      ?? (stationId === 'deepseek_direct'
        ? config.stations.find(s => s.id === 'deepseek_expression')
        : undefined);
    if (found && found.trusted !== undefined && found.trusted !== null) {
      return Boolean(found.trusted);
    }
    return fallbackTrusted;
  };

  const active = catalog?.active_main_profile;
  const activeTrusted = active
    ? liveStationTrusted(active.station_id ?? '', Boolean(active.trusted))
    : false;
  const trustedStationCount =
    config.stations.filter(s => s.enabled && liveStationTrusted(s.id, Boolean(s.default_trusted ?? s.trusted))).length
    + (media.trust_google_official ? 2 : 0);

  const visualChoices = useMemo(
    () => (catalog?.choices ?? []).filter(item => item.supports_vision || media.visual_sources.includes(item.id)),
    [catalog, media.visual_sources],
  );
  const audioChoices = useMemo(
    () => (catalog?.choices ?? []).filter(item => item.supports_audio || media.audio_sources.includes(item.id)),
    [catalog, media.audio_sources],
  );

  return (
    <div className="api-privacy-settings">
      <div className="api-task-group">
        <div className="api-group-header">
          <div className="api-group-icon" aria-hidden="true">🛡</div>
          <div>
            <h4>中转站隐私脱敏策略</h4>
            <p>
              默认开启，用于在走第三方中转站时降低 GPS 住址、窗口标题、手机通知、本地路径等个人信息暴露；
              如果后续全部切回官方直连渠道，可以关闭总开关以恢复完整细节来提升推理质量。
            </p>
          </div>
        </div>

        <label className="api-check api-privacy-master">
          <input
            type="checkbox"
            disabled={disabled}
            checked={privacy.enabled}
            onChange={event => updatePrivacy({ enabled: event.target.checked })}
          />
          <span>
            <strong>启用中转站隐私脱敏总开关</strong>
            <small>{privacy.enabled ? '当前按下方已勾选规则执行脱敏' : '总开关已关闭：以下脱敏规则全部旁路，传给模型原始细节'}</small>
          </span>
        </label>

        <div className={`api-privacy-grid ${privacy.enabled ? '' : 'api-privacy-muted'}`}>
          {PRIVACY_ITEMS.map(item => (
            <label key={item.key} className="api-privacy-item">
              <input
                type="checkbox"
                disabled={disabled || !privacy.enabled}
                checked={privacy[item.key]}
                onChange={event => updatePrivacy({ [item.key]: event.target.checked })}
              />
              <span>
                <strong>{item.title}</strong>
                <small>{item.hint}</small>
              </span>
            </label>
          ))}
        </div>
      </div>

      <div className="api-task-group">
        <div className="api-group-header">
          <div className="api-group-icon" aria-hidden="true">🔒</div>
          <div>
            <h4>原声与摄像头隐私媒体信任路由</h4>
            <p>
              默认推荐 <strong>Vertex Helium → AI Studio Helium → DeepSeek 官方 Flash</strong>。
              当触发实拍画面或原生语音而当前主模型走未标记信任的渠道时，会自动切换到下方信任顺位并直接由该模型完成本轮回复；
              聊天里你主动上传的照片由你自行把关，不强制改线。
            </p>
          </div>
        </div>

        <div className="api-privacy-status">
          <div>
            <span>当前主聊天大脑：</span>
            <strong>{active?.label ?? '未读到激活配置'}</strong>
            {active?.station_name ? <small>{active.station_name}</small> : null}
          </div>
          <div className="api-privacy-badges">
            <span className={`api-badge ${activeTrusted ? 'trusted' : ''}`}>
              {activeTrusted ? '主渠道已信任' : '主渠道未标记信任'}
            </span>
            <span className="api-badge ready">已启用信任渠道 {trustedStationCount} 个</span>
          </div>
        </div>

        <label className="api-check">
          <input
            type="checkbox"
            disabled={disabled}
            checked={media.trust_google_official}
            onChange={event => updateMedia({ trust_google_official: event.target.checked })}
          />
          <span>默认信任 Google 官方直连（Vertex AI 赠金与 AI Studio 赠金通道）</span>
        </label>

        <div className="api-privacy-subsection">
          <label className="api-check">
            <input
              type="checkbox"
              disabled={disabled}
              checked={media.visual_enabled}
              onChange={event => updateMedia({ visual_enabled: event.target.checked })}
            />
            <span>
              <strong>视觉隐私路由（自动接管实拍并继续生成 AI 的回复）</strong>
            </span>
          </label>
          <div className="api-privacy-toggles">
            <label className="api-check">
              <input
                type="checkbox"
                disabled={disabled || !media.visual_enabled}
                checked={media.protect_camera}
                onChange={event => updateMedia({ protect_camera: event.target.checked })}
              />
              <span>保护摄像头画面（桌面 / 手机摄像头、eyes 工具实拍）</span>
            </label>
            <label className="api-check">
              <input
                type="checkbox"
                disabled={disabled || !media.visual_enabled}
                checked={media.protect_screenshots}
                onChange={event => updateMedia({ protect_screenshots: event.target.checked })}
              />
              <span>同时保护电脑 / 手机截屏</span>
            </label>
          </div>
          <MediaChainEditor
            title="视觉信任顺位"
            hint="触发受保护画面且当前主线路不信任或无视觉能力时，按此顺位同步切走并写出真实回复模型回执。"
            chain={media.visual_sources}
            choices={visualChoices}
            isChoiceTrusted={item => liveStationTrusted(item.station_id, item.trusted)}
            disabled={disabled || !media.visual_enabled}
            onChangeChain={visual_sources => updateMedia({ visual_sources })}
          />
          <div className="api-privacy-radios">
            <span>当所有视觉信任渠道都不可用时：</span>
            <label className="api-check">
              <input
                type="radio"
                name="visual_fallback"
                disabled={disabled}
                checked={media.visual_fallback === 'block'}
                onChange={() => updateMedia({ visual_fallback: 'block' })}
              />
              <span>拒绝发往普通中转站（最安全，推荐）</span>
            </label>
            <label className="api-check">
              <input
                type="radio"
                name="visual_fallback"
                disabled={disabled}
                checked={media.visual_fallback === 'fallback_current'}
                onChange={() => updateMedia({ visual_fallback: 'fallback_current' })}
              />
              <span>回退给当前线路继续处理</span>
            </label>
          </div>
        </div>

        <div className="api-privacy-subsection">
          <label className="api-check">
            <input
              type="checkbox"
              disabled={disabled}
              checked={media.audio_enabled}
              onChange={event => updateMedia({ audio_enabled: event.target.checked })}
            />
            <span>
              <strong>原声隐私路由（原生音频输入直达信任渠道）</strong>
            </span>
          </label>
          <MediaChainEditor
            title="原声信任顺位"
            hint="当你在聊天里直接发送语音，而当前主大脑不支持原生音频或未标记信任时，自动按此顺位接入信任的原生听觉模型。"
            chain={media.audio_sources}
            choices={audioChoices}
            isChoiceTrusted={item => liveStationTrusted(item.station_id, item.trusted)}
            disabled={disabled || !media.audio_enabled}
            onChangeChain={audio_sources => updateMedia({ audio_sources })}
          />
          <div className="api-privacy-radios">
            <span>当所有原声信任渠道都不可用时：</span>
            <label className="api-check">
              <input
                type="radio"
                name="audio_fallback"
                disabled={disabled}
                checked={media.audio_fallback === 'transcript'}
                onChange={() => updateMedia({ audio_fallback: 'transcript' })}
              />
              <span>改由本地 SenseVoice 转写为文字发送（推荐）</span>
            </label>
            <label className="api-check">
              <input
                type="radio"
                name="audio_fallback"
                disabled={disabled}
                checked={media.audio_fallback === 'block'}
                onChange={() => updateMedia({ audio_fallback: 'block' })}
              />
              <span>直接拒绝本条原声发送</span>
            </label>
            <label className="api-check">
              <input
                type="radio"
                name="audio_fallback"
                disabled={disabled}
                checked={media.audio_fallback === 'fallback_current'}
                onChange={() => updateMedia({ audio_fallback: 'fallback_current' })}
              />
              <span>尝试交由当前主线路（若支持音频）</span>
            </label>
          </div>
        </div>
      </div>
    </div>
  );
}
