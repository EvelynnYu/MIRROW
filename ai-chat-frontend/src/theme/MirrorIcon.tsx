import type { CSSProperties, SVGProps } from 'react';
import { eventVisualFor } from './eventVisuals';

/**
 * 镜影线条图标：统一 24 栅格、1.6 描边、圆角端点。
 * 颜色取 currentColor，由所在组件的色相决定；图标只承担识别，不承载状态。
 */
const PATHS = {
  chat: 'M4 5h16v11H9l-5 4z',
  persona: 'M5 4h14v6a7 7 0 01-14 0zM9 9h.01M15 9h.01M9.5 13c1.5 1.2 3.5 1.2 5 0',
  monitor: 'M3 12h4l2-6 4 12 2-6h6',
  affect: 'M12 3v2M5.6 5.6l1.4 1.4M3 12h2M17 7l1.4-1.4M8 12a4 4 0 017.5-2M8 19h9a3 3 0 000-6 4.5 4.5 0 00-8.6 1.2A2.4 2.4 0 008 19z',
  memory: 'M4 4h4v16H4zM10 4h4v16h-4zM16.5 5l3.6 1-3.8 14-3.6-1',
  events: 'M4 6h16v14H4zM4 10h16M8 3v5M16 3v5M8 14h3',
  machineLife: 'M12 9a3 3 0 110 6 3 3 0 010-6zM2.5 12c0-2.4 4.3-4.5 9.5-4.5s9.5 2.1 9.5 4.5-4.3 4.5-9.5 4.5S2.5 14.4 2.5 12z',
  selfbook: 'M12 6c-2-1.5-5-2-8-1.5V19c3-.5 6 0 8 1.5 2-1.5 5-2 8-1.5V4.5c-3-.5-6 0-8 1.5zM12 6v14.5',
  tasks: 'M9 6h11M9 12h11M9 18h11M4 6l1 1 2-2M4 12l1 1 2-2M4 18l1 1 2-2',
  settings: 'M4 7h10M18 7h2M4 17h4M12 17h8M14 4v6M8 14v6',
  music: 'M9 18V5l11-2v13M9 18a3 3 0 11-6 0 3 3 0 016 0zM20 16a3 3 0 11-6 0 3 3 0 016 0z',
  phone: 'M7 2h10v20H7zM11 18h2',
  wander: 'M12 3a9 9 0 110 18 9 9 0 010-18zM15.5 8.5l-2 5-5 2 2-5z',
  band: 'M8 3h8v4H8zM8 17h8v4H8zM7 7h10v10H7zM9.5 12h1.5l1-2 1.5 4 1-2h.5',
  checkup: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 110 6 3 3 0 010-6z',
  social: 'M12 9a3 3 0 110 6 3 3 0 010-6zM4 6a2 2 0 110 .01M20 18a2 2 0 110 .01M5.5 7.5l4 3M14.5 13.5l4 3',
  reminder: 'M6 16v-5a6 6 0 0112 0v5l2 2H4zM10 21a2 2 0 004 0',
  workshop: 'M14 4l6 6-3 3-6-6zM11 7l-7 7 3 3 7-7M17 17l3 3',
  ambient: 'M3 12h2M7 8v8M11 5v14M15 9v6M19 11v2',
  gift: 'M4 9h16v4H4zM6 13h12v8H6zM12 9v12M12 9c-1-3-5-4-5-1.5S10 9 12 9zM12 9c1-3 5-4 5-1.5S14 9 12 9z',
  book: 'M5 4h11a3 3 0 013 3v13H8a3 3 0 01-3-3zM5 17a3 3 0 013-3h11',
  image: 'M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5M15 9h.01',
  essay: 'M4 19h16M7 15l9.5-9.5a2 2 0 012.8 2.8L9.8 17.8 6 19z',
  spark: 'M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z',
  edit: 'M4 20h4l10.5-10.5a2.1 2.1 0 00-3-3L5 17v3zM13.5 8.5l3 3',
  star: 'M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.6l1-5.8-4.3-4.1 5.9-.9z',
  volume: 'M11 5L6 9H3v6h3l5 4V5zM15.5 8.5a5 5 0 010 7M18.5 6a8.5 8.5 0 010 12',
  pause: 'M8 6v12M16 6v12',
  loader: 'M12 3a9 9 0 11-6.4 2.6',
  heart: 'M12 20s-7.5-4.6-7.5-10a4.2 4.2 0 017.5-2.6A4.2 4.2 0 0119.5 10c0 5.4-7.5 10-7.5 10z',
  heartOff: 'M12 20s-7.5-4.6-7.5-10a4.2 4.2 0 017.5-2.6A4.2 4.2 0 0119.5 10c0 5.4-7.5 10-7.5 10zM12 7.5l-1.5 3.5 2.5 2-1.5 3.5',
  undo: 'M9 14L4 9l5-5M4 9h10.5a5.5 5.5 0 010 11H11',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6',
  dots: 'M5 12h.01M12 12h.01M19 12h.01',
  search: 'M11 4a7 7 0 100 14 7 7 0 000-14zM20 20l-4.2-4.2',
  ledger: 'M6 4h12a2 2 0 012 2v12a2 2 0 01-2 2H6a2 2 0 01-2-2V6a2 2 0 012-2zM9 4v16M12.5 9h4M12.5 13h4',
  shield: 'M12 3l7 3v5c0 4.6-3 8.4-7 10-4-1.6-7-5.4-7-10V6l7-3z',
} as const;

export type MirrorIconName = keyof typeof PATHS;

export function MirrorIcon({ name, size = 18, ...rest }: { name: MirrorIconName; size?: number } & SVGProps<SVGSVGElement>) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth={1.6}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false" {...rest}>
      <path d={PATHS[name]} />
    </svg>
  );
}

/** 事件行前的小徽记：图标与色相都来自事件视觉注册表，支持按需覆写图标。 */
export function EventGlyph({ eventType, icon }: { eventType?: string | null; icon?: MirrorIconName }) {
  const visual = eventVisualFor(eventType);
  return (
    <span className="mirror-event-glyph" style={{ '--ev-hue': visual.hue } as CSSProperties} aria-hidden="true">
      <MirrorIcon name={icon || visual.icon} size={12} />
    </span>
  );
}
