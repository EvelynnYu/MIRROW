import type { MirrorIconName } from './MirrorIcon';

/**
 * 事件视觉注册表：eventType → 线条图标与色相。
 * 只决定外观；事件是否显示、进入上下文与删除仍由各自的投影规则负责。
 * 色相取自镜影色环：硅青、魂紫、余烬、汞银之间的过渡色，彼此可区分又不跳色。
 */
export type EventVisual = { icon: MirrorIconName; hue: string };

const VISUALS: Record<string, EventVisual> = {
  band_action: { icon: 'band', hue: '#1a9e7e' },
  checkup_observation: { icon: 'checkup', hue: '#5c7a99' },
  ambient_listening_observation: { icon: 'ambient', hue: '#4e84e8' },
  social_feed_update: { icon: 'social', hue: '#d4843e' },
  social_gift: { icon: 'gift', hue: '#c864a8' },
  wish_board_update: { icon: 'spark', hue: '#c864a8' },
  reminder_decision: { icon: 'reminder', hue: '#d4843e' },
  reminder_alarm: { icon: 'reminder', hue: '#d4843e' },
  music_library_event: { icon: 'music', hue: '#7d58e0' },
  wander_activity: { icon: 'wander', hue: '#12a9c4' },
  workshop_event: { icon: 'workshop', hue: '#d4843e' },
  tool_event: { icon: 'spark', hue: '#12a9c4' },
  essay: { icon: 'essay', hue: '#12a9c4' },
};

const FALLBACK: EventVisual = { icon: 'spark', hue: '#7d58e0' };

export function eventVisualFor(eventType?: string | null): EventVisual {
  return (eventType && VISUALS[eventType]) || FALLBACK;
}

/** 漫想或工具调用行对应的注册表事件类型与图标覆写，供 EventGlyph 使用。 */
export function toolVisualEvent(
  toolName?: string | null,
  activityType?: string | null,
  shelfKinds: string[] = [],
): { eventType: string; icon?: MirrorIconName } {
  const act = String(activityType || '').trim();
  const tool = String(toolName || '').trim().replace(/^[^\p{L}\p{N}_]+/u, '').trim();
  if (act === 'browse_bookmarks' || tool === 'bookshelf' || tool === 'deep_recall' || tool === 'fetch_source_details' || shelfKinds.length > 0) {
    return { eventType: 'wander_activity', icon: shelfKinds.length === 1 && shelfKinds[0] === 'essays' ? 'essay' : 'book' };
  }
  if (['user_tracking'].includes(act) || ['eyes', 'checkup_now', 'capture_camera', 'capture_screenshot', 'take_screenshot', '屏幕截取', 'GLM-4V场景分析'].includes(tool)) {
    return { eventType: 'checkup_observation' };
  }
  if (act === 'listen_music' || tool === 'cloud_music') return { eventType: 'music_library_event' };
  if (['manage_social_feed', '逛朋友圈', '打开了朋友圈', '打开了共域'].includes(tool) || act === 'browse_social_feed') {
    return { eventType: 'social_feed_update' };
  }
  if (['manage_calendar', 'create_scheduled_task', 'manage_scheduled_task', 'schedule_self_task'].includes(tool)) {
    return { eventType: 'reminder_decision' };
  }
  if (tool === 'band_touch') return { eventType: 'band_action' };
  if (['third_state_capability', 'browse_xiaohongshu', '小红书评论交接'].includes(tool)) return { eventType: 'social_feed_update' };
  if (['web_search', 'web_browser', 'browse_news'].includes(tool) || act === 'browse_news') return { eventType: 'wander_activity' };
  return { eventType: act ? 'wander_activity' : 'tool_event' };
}

/** 正文开头的单个 emoji 由线条图标代替；正文其余部分原样保留。 */
export function withoutLeadingEmoji(text: string): string {
  return text.replace(/^\s*(?:\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*\s*)/u, '');
}
