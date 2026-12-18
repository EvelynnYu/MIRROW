import { useEffect, useRef, useState } from 'react';
import { composeMusic, openMusic } from './api';
import './music.css';
import DayEndIssues from '../DayEndIssues';
import { MirrorIcon } from '../../theme/MirrorIcon';

export default function ConversationQuickTools({
  onSearch,
  revealToken,
  inHeader = false,
}: {
  onSearch: () => void;
  revealToken?: string | null;
  inHeader?: boolean;
}) {
  const [visible, setVisible] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const [menu, setMenu] = useState(false);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (inHeader) {
      const down = (e: PointerEvent) => {
        const el = e.target instanceof Element ? e.target : null;
        if (el && !root.current?.contains(el)) setMenu(false);
      };
      const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(false); };
      document.addEventListener('pointerdown', down, true);
      window.addEventListener('keydown', esc);
      return () => {
        document.removeEventListener('pointerdown', down, true);
        window.removeEventListener('keydown', esc);
      };
    }
    let start: { x: number; y: number; time: number } | null = null;
    const down = (e: PointerEvent) => { start = { x: e.clientX, y: e.clientY, time: Date.now() }; };
    const up = (e: PointerEvent) => {
      const el = e.target instanceof Element ? e.target : null;
      if (!el || !start || Math.hypot(e.clientX - start.x, e.clientY - start.y) > 7 || Date.now() - start.time > 350 || window.getSelection()?.toString()) return;
      if (root.current?.contains(el) || el.closest('.day-end-issues-trigger,.day-end-issues-overlay')) return;
      setExpanded(false); setMenu(false);
      if (el.closest('[data-conversation-surface]') && !el.closest('button,a,input,textarea,select,[role="button"],.message,.music-card,.message-search-panel')) setVisible(v => !v);
    };
    document.addEventListener('pointerdown', down); document.addEventListener('pointerup', up);
    return () => { document.removeEventListener('pointerdown', down); document.removeEventListener('pointerup', up); };
  }, [inHeader]);

  useEffect(() => {
    if (inHeader || !revealToken) return;
    const id = requestAnimationFrame(() => setVisible(true));
    return () => cancelAnimationFrame(id);
  }, [inHeader, revealToken]);

  if (inHeader) {
    return <div ref={root} className="music-quick in-header">
      <button type="button" className="ms-header-tool-btn" onClick={() => { setMenu(false); onSearch(); }} aria-label="搜索消息" title="搜索消息">
        <MirrorIcon name="search" size={16} />
      </button>
      <button type="button" className={`ms-header-tool-btn${menu ? ' active' : ''}`} onClick={() => setMenu(v => !v)} aria-label="音乐快捷菜单" title="音乐与歌单" aria-expanded={menu}>
        <MirrorIcon name="music" size={16} />
      </button>
      <DayEndIssues inline />
      {menu && <div className="music-quick-menu">
        <button type="button" onClick={() => { composeMusic(); setMenu(false); }}>分享一首歌 <span>制作歌曲小卡片</span></button>
        <button type="button" onClick={() => { openMusic('player'); setMenu(false); }}>正在一起听 <span>播放与安静陪听</span></button>
        <button type="button" onClick={() => { openMusic('playlists'); setMenu(false); }}>我的歌单 <span>选一张，慢慢听</span></button>
        <button type="button" onClick={() => { openMusic('shared'); setMenu(false); }}>共享歌库 <span>找回寄过的歌与次数</span></button>
        <button type="button" onClick={() => { openMusic('home'); setMenu(false); }}>打开音乐中枢 <span>歌单与听歌经历</span></button>
      </div>}
    </div>;
  }

  return <><div ref={root} className={'music-quick' + (!visible ? ' concealed' : '')}>
    <button className="music-dot" onClick={() => setExpanded(v => !v)} aria-label="展开搜索与音乐" aria-expanded={expanded} tabIndex={visible ? 0 : -1}><span /></button>
    {visible && expanded && <div className="music-quick-rail"><button aria-label="搜索消息" onClick={() => { onSearch(); setExpanded(false); }}>🔍</button><button aria-label="音乐快捷菜单" aria-expanded={menu} onClick={() => setMenu(v => !v)}>🎶</button></div>}
    {visible && expanded && menu && <div className="music-quick-menu">
      <button onClick={() => { composeMusic(); setExpanded(false); }}>分享一首歌 <span>制作歌曲小卡片</span></button>
      <button onClick={() => { openMusic('player'); setExpanded(false); }}>正在一起听 <span>播放与安静陪听</span></button>
      <button onClick={() => { openMusic('playlists'); setExpanded(false); }}>我的歌单 <span>选一张，慢慢听</span></button>
      <button onClick={() => { openMusic('shared'); setExpanded(false); }}>共享歌库 <span>找回寄过的歌与次数</span></button>
      <button onClick={() => { openMusic('home'); setExpanded(false); }}>打开音乐中枢 <span>歌单与听歌经历</span></button>
    </div>}
  </div><DayEndIssues expanded={visible && expanded} /></>;
}
