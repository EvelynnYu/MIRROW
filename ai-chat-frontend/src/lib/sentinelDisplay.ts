/** 感知哨兵与生活记录的用户向语义映射，避免裸露代码字段或技术术语。 */

export type SourceGroupId = 'body' | 'place' | 'device';
export type SourceTone = 'live' | 'warn' | 'danger' | 'muted';

export interface SentinelSourceMeta {
  key: string;
  title: string;
  group: SourceGroupId;
  icon: string;
  cadence: string;
  description: string;
}

export const SOURCE_GROUP_META: ReadonlyArray<{ id: SourceGroupId; title: string; subtitle: string }> = [
  { id: 'body', title: '身体与节律', subtitle: '心率、步数与经期节奏' },
  { id: 'place', title: '出行与环境', subtitle: '当前方位与当地天气' },
  { id: 'device', title: '设备与在场', subtitle: '常用设备、使用时长与陪伴状态' },
];

export const SENTINEL_SOURCE_META: Record<string, SentinelSourceMeta> = {
  heart_rate: {
    key: 'heart_rate',
    title: '手环心率',
    group: 'body',
    icon: '♡',
    cadence: '每 5 分钟同步',
    description: '读取小米手环同步的实时与静息心率，用于判断放松、紧张或运动起伏。',
  },
  step_count: {
    key: 'step_count',
    title: '每日步数',
    group: 'body',
    icon: '👣',
    cadence: '每 5 分钟轮询',
    description: '统计今日步行活动与久坐停滞时长，帮助留意日常活动量是否偏少。',
  },
  period: {
    key: 'period',
    title: '生理期',
    group: 'body',
    icon: '✿',
    cadence: '日历联动',
    description: '同步日历中记录的生理期阶段，自动调整关怀语气与身体提醒。',
  },
  gps_location: {
    key: 'gps_location',
    title: '位置出行',
    group: 'place',
    icon: '◎',
    cadence: '每 10 分钟定位',
    description: '结合常用落脚点识别在家、通勤、户外或办公范围，不记录无关细节。',
  },
  weather: {
    key: 'weather',
    title: '当地天气',
    group: 'place',
    icon: '☀',
    cadence: '每日更新',
    description: '采集所在城市的气温、湿度、风力、紫外线与降水情况，提前提醒添衣或带伞。',
  },
  behavior_state: {
    key: 'behavior_state',
    title: '当前设备',
    group: 'device',
    icon: '◈',
    cadence: '实时感知',
    description: '综合电脑与手机的当前使用状态，判断你正在专心办公、刷手机还是暂离休息。',
  },
  screen_activity: {
    key: 'screen_activity',
    title: '屏幕活动',
    group: 'device',
    icon: '◈',
    cadence: '实时感知',
    description: '观察电脑屏幕是否处于亮屏活跃状态，避免在专注工作时频繁打扰。',
  },
  current_app: {
    key: 'current_app',
    title: '当前应用',
    group: 'device',
    icon: '◈',
    cadence: '实时感知',
    description: '识别正在使用的常用应用窗口类型，辅助理解当前是否方便对话。',
  },
  input_idle: {
    key: 'input_idle',
    title: '键鼠活跃',
    group: 'device',
    icon: '⌨',
    cadence: '实时感知',
    description: '区分本机键鼠操作与闲置时长（开启远程桌面或遇到系统权限隔离时会自动标注受限）。',
  },
  screen_time: {
    key: 'screen_time',
    title: '屏幕时长',
    group: 'device',
    icon: '◷',
    cadence: '每 10 分钟同步',
    description: '汇总当日手机累计使用时长与高频类别，夜深时适度提醒护眼休息。',
  },
  mirrow_visibility: {
    key: 'mirrow_visibility',
    title: '在线状态',
    group: 'device',
    icon: '✦',
    cadence: '实时心跳',
    description: '确认 MIRROW 窗口当前是否停留在前台与正常连接，确保陪伴消息能及时送达。',
  },
  user_status: {
    key: 'user_status',
    title: '生活状态',
    group: 'device',
    icon: '☁',
    cadence: '随时更新',
    description: '读取你手动切换的外出、睡眠、忙碌等状态标签，贴合你此刻的实际安排。',
  },
  mi_band: {
    key: 'mi_band',
    title: '小米手环同步',
    group: 'body',
    icon: '⌚',
    cadence: '定时同步',
    description: '通过手机接收小米手环的心率、步行与睡眠分期数据并同步至桌面。',
  },
  ambient_listening: {
    key: 'ambient_listening',
    title: '环境音陪伴',
    group: 'place',
    icon: '🎧',
    cadence: '按规则启用',
    description: '在非工作且允许的陪伴时段内轻声感知环境声音，工作和隐私时段始终静默关闭。',
  },
  wifi: {
    key: 'wifi',
    title: '家庭网络线索',
    group: 'place',
    icon: '📶',
    cadence: '网络切换更新',
    description: '辅助确认是否连接家庭 Wi-Fi，使室内外位置判断更稳妥。',
  },
  notifications: {
    key: 'notifications',
    title: '提醒通道',
    group: 'device',
    icon: '🔔',
    cadence: '即时送达',
    description: '管理健康预警与生活关怀消息向桌面端与手机端的投递状态。',
  },
  sensor_context: {
    key: 'sensor_context',
    title: '手机姿态与光感',
    group: 'device',
    icon: '☀',
    cadence: '每分钟轮询',
    description: '读取手机当前摆姿、晃动状态与前后环境光传感器照度（亮屏期间有效，遮挡会自动提示）。',
  },
};

export function getSourceMeta(key: string): SentinelSourceMeta {
  return SENTINEL_SOURCE_META[key] || {
    key,
    title: '扩展感知项',
    group: 'device',
    icon: '◈',
    cadence: '按需同步',
    description: '用于补充日常生活节奏与环境状态参考。',
  };
}

export function formatSourceState(state?: string | null): { label: string; tone: SourceTone } {
  const s = (state || '').trim().toLowerCase();
  if (s === 'connected' || s === 'ok' || s === 'active' || s === 'ready') {
    return { label: '采集中', tone: 'live' };
  }
  if (s === 'connecting' || s === 'searching' || s === 'reconnecting' || s === 'syncing') {
    return { label: '连接中', tone: 'warn' };
  }
  if (s === 'disconnected' || s === 'stale' || s === 'idle' || s === 'paused') {
    return { label: '待连接', tone: 'warn' };
  }
  if (s === 'failed' || s === 'error') {
    return { label: '连接异常', tone: 'danger' };
  }
  if (s === 'unavailable' || s === 'disabled' || s === 'off') {
    return { label: '未启用', tone: 'muted' };
  }
  return { label: '待同步', tone: 'muted' };
}

const BEHAVIOR_STATE_LABELS: Record<string, string> = {
  pc_active: '使用电脑中',
  pc: '使用电脑中',
  mobile_active: '使用手机中',
  mobile: '使用手机中',
  dual_device: '电脑与手机双端活跃',
  dual: '电脑与手机双端活跃',
  away: '暂离设备',
  idle: '静置休息',
  rest: '休息中',
  resting: '休息中',
  active: '设备活跃中',
  sleeping: '睡眠休息中',
  sleep: '睡眠休息中',
};

export function formatBehaviorState(raw?: string | null): string {
  if (!raw) return '状态待确认';
  const trimmed = raw.trim();
  const mapped = BEHAVIOR_STATE_LABELS[trimmed.toLowerCase()];
  if (mapped) return mapped;
  return /^[a-z0-9_]+$/i.test(trimmed) ? '日常使用中' : trimmed;
}

export function formatPriority(priority?: string | null): { label: string; tone: SourceTone } {
  const p = (priority || '').trim().toLowerCase();
  if (p === 'critical') return { label: '紧急提醒', tone: 'danger' };
  if (p === 'high') return { label: '重点关注', tone: 'warn' };
  if (p === 'medium') return { label: '日常留意', tone: 'live' };
  return { label: '轻声记录', tone: 'muted' };
}

export interface TriggerRuleMeta {
  title: string;
  desc: string;
  level: string;
  icon: string;
}

export const TRIGGER_RULE_META: Record<string, TriggerRuleMeta> = {
  hr_surge: { title: '心率明显抬升', desc: '5 分钟内心率较前一阶段明显上升（+20 次/分），留意情绪波动或开始运动。', level: '日常变化', icon: '📈' },
  hr_drop: { title: '心率快速回落', desc: '5 分钟内心率迅速回落（-20 次/分），可能是突然放松或手环佩戴松动。', level: '日常变化', icon: '📉' },
  hr_sustained_high: { title: '持续偏高心率', desc: '连续 3 次采样心率偏高（超过 105 次/分），可能处于紧张、运动或身体不适中。', level: '日常变化', icon: '💓' },
  steps_burst: { title: '步数快速增加', desc: '短时间步数明显上升，说明刚起身外出或开始活动。', level: '日常变化', icon: '🚶' },
  steps_stagnant: { title: '久坐未起身活动', desc: '超过 30 分钟步数几乎没有变化，会轻声提醒站起来伸展喝口水。', level: '日常变化', icon: '🪑' },
  gps_category_change: { title: '常去地点切换', desc: '在家、公司与外出场景之间发生切换，及时配合通勤与天气提醒。', level: '日常变化', icon: '📍' },
  gps_moved: { title: '位置显著移动', desc: '位置移动超过 500 米，判断当前处于出行或通勤途中。', level: '日常变化', icon: '🚇' },
  behavior_state_change: { title: '使用设备切换', desc: '在电脑、手机与暂离状态间切换，让对话和提醒跟着注意力走。', level: '日常变化', icon: '🔄' },
  app_session_long: { title: '长时间持续使用', desc: '同一电脑窗口连续专注超过 3 小时，防止过度沉浸忘记休息。', level: '日常变化', icon: '💻' },
  status_change_silent: { title: '状态切换后安静时段', desc: '切换状态后保持安静超过 3 分钟，不打断你的节奏。', level: '日常变化', icon: '🫧' },
  C1: { title: '静息异常高心率守护', desc: '静息超过 5 分钟时心率仍高于 120 次/分，立即发起高优先健康确认。', level: '紧急守护', icon: '🛡️' },
  C2: { title: '非外出心率剧烈波动', desc: '2 分钟内心率波动超过 40 次/分且不在外出时段，立即发起异常关切。', level: '紧急守护', icon: '🚨' },
};

export function formatTriggerRule(id: string, fallbackName?: string, fallbackDesc?: string): TriggerRuleMeta {
  const hit = TRIGGER_RULE_META[id];
  if (hit) return hit;
  const cleanName = fallbackName && !/^[a-z0-9_]+$/i.test(fallbackName) ? fallbackName : '日常守护规则';
  const cleanDesc = fallbackDesc && !/^[a-z0-9_]+$/i.test(fallbackDesc) ? fallbackDesc : '持续观察生活节奏与状态边界。';
  return { title: cleanName, desc: cleanDesc, level: '守护规则', icon: '✧' };
}

const AMBIENT_REASON_LABELS: Record<string, string> = {
  recent_local_pc_input: '近期有本机键鼠操作',
  no_recent_local_pc_input: '近期没有本机键鼠操作',
  remote_pc_input_not_local_presence: '最近是远程操控，不视为在电脑旁',
  pc_input_origin_unavailable: '电脑在场线索暂不可用',
  pc_microphone_not_selected: '尚未选择电脑麦克风',
  pc_microphone_unavailable: '所选电脑麦克风不可用',
  phone_source_lease_unsupported: '手机版本暂不支持双端自动切换',
  phone_source_lease_unavailable: '无法确认手机麦克风切换状态',
  pc_microphone_start_failed: '电脑麦克风启动失败',
  PortAudioError: '电脑麦克风打开失败，已回到手机采集',
  pc_mic_silent: '电脑麦克风持续无声，已切回手机',
  pc_mic_overflow: '电脑麦克风输入不稳定，已切回手机',
  work_hours: '工作日工作时段自动静默保护中',
  privacy_window: '当前处于隐私保护时段',
  mode_off: '已在设置中关闭',
  away: '当前暂离设备，允许轻声感知',
  active: '当前设备活跃，允许感知',
  rest: '当前处于休息状态',
  idle_threshold_met: '已超过未回复门槛，允许评估',
  waiting_idle: '正在对话间隙，暂缓采集',
  allowed: '当前允许感知',
};

export function formatAmbientReason(reason?: string | null): string {
  if (!reason) return '';
  const trimmed = reason.trim();
  const mapped = AMBIENT_REASON_LABELS[trimmed];
  if (mapped) return mapped;
  return /^[a-z0-9_.\-:]+$/i.test(trimmed) ? '按隐私与作息规则动态控制' : trimmed;
}

export function formatDeviationSeverity(severity?: string | null): { label: string; icon: string; tone: SourceTone } {
  const s = (severity || '').trim().toLowerCase();
  if (s === 'severe' || s === 'high') return { label: '显著偏离', icon: '●', tone: 'danger' };
  if (s === 'moderate' || s === 'medium') return { label: '明显波动', icon: '●', tone: 'warn' };
  return { label: '轻度波动', icon: '●', tone: 'live' };
}

export const LEDGER_TYPE_LABELS: Record<string, { label: string; icon: string; tone: 'rose' | 'violet' | 'cyan' | 'amber' }> = {
  promise_broken: { label: '答应没做到', icon: '♡', tone: 'rose' },
  hidden_truth: { label: '隐瞒被识破', icon: '✧', tone: 'violet' },
  serious_flirt: { label: '正经场合撩', icon: '💋', tone: 'amber' },
  wander_check: { label: '漫想核查', icon: '◈', tone: 'cyan' },
};

export function formatLedgerType(debtType?: string | null): { label: string; icon: string; tone: 'rose' | 'violet' | 'cyan' | 'amber' } {
  const key = (debtType || '').trim();
  if (LEDGER_TYPE_LABELS[key]) return LEDGER_TYPE_LABELS[key];
  if (!key || /^[a-z0-9_]+$/i.test(key)) {
    return { label: '生活记账', icon: '◈', tone: 'cyan' };
  }
  return { label: key, icon: '◈', tone: 'cyan' };
}

export function formatLedgerStatus(status?: string | null): string {
  if (status === 'active') return '还记着';
  if (status === 'settled') return '已销账';
  if (status === 'dormant') return '旧移出记录';
  if (status === 'archived') return '已归档';
  return '已记录';
}

const PHONE_POSTURE_LABELS: Record<string, string> = {
  face_up: '平放朝上',
  face_down: '扣放',
  portrait: '竖屏',
  portrait_upside_down: '倒竖屏',
  landscape_left: '左横屏',
  landscape_right: '右横屏',
  landscape: '横屏',
  tilted: '倾斜',
};

const PHONE_MOTION_LABELS: Record<string, string> = {
  still: '静止',
  slight: '轻微晃动',
  moving: '移动中',
  strong: '明显晃动',
};

const PHONE_LIGHT_LABELS: Record<string, string> = {
  pitch_dark: '环境极暗',
  dark: '环境昏暗',
  dim: '室内偏暗',
  indoor_soft: '室内灯光柔和',
  indoor_bright: '室内明亮',
  outdoor: '日光充足',
  normal: '环境光线正常',
  bright: '环境明亮',
};

export function formatPhonePosture(posture?: string | null): string {
  if (!posture) return '';
  return PHONE_POSTURE_LABELS[posture] || posture;
}

export function formatPhoneMotion(motion?: string | null): string {
  if (!motion) return '';
  return PHONE_MOTION_LABELS[motion] || motion;
}

export function formatPhoneLight(
  level?: string | null,
  opts?: {
    lux?: number | null;
    source?: string | null;
    occluded?: boolean | null;
  },
): string {
  if (!level) return '';
  const base = PHONE_LIGHT_LABELS[level];
  if (!base) return '';
  const details: string[] = [];
  const lux = opts?.lux;
  if (typeof lux === 'number' && Number.isFinite(lux) && lux >= 0) {
    const luxText = lux < 10 ? String(Number(lux.toFixed(1))) : String(Math.round(lux));
    details.push(`约 ${luxText} lux`);
  }
  if (opts?.source === 'rear') details.push('后置光感');
  if (opts?.occluded) details.push('传感器可能被遮挡');
  return details.length ? `${base}（${details.join('，')}）` : base;
}
