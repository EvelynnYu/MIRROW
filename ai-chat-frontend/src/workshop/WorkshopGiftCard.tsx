import { useEffect, useRef, useState } from 'react';
import { getApiBase } from '../config';
import { browserLinkProps } from './browserLink';
import WorkshopArtifactFrame from './WorkshopArtifactFrame';
import './WorkshopGiftCard.css';
import WorkshopGiftViewer from './WorkshopGiftViewer';

export type GiftCard = { job_id:string; title:string; source?:string; text?:string; artifacts:{id:string; name:string; kind:string; revision:number; summary?:string}[] };
type GiftArtifact = GiftCard['artifacts'][number];

function GiftImage({id,title,apiBase}:{id:string;title:string;apiBase:string}) {
  const [failed,setFailed]=useState(false);
  return failed ? <span className="workshop-gift-unavailable">预览暂不可用，可打开作品重试</span>
    : <img src={`${apiBase}/api/workshop/artifacts/${id}/preview`} alt={title} loading="lazy" onError={()=>setFailed(true)} />;
}

function GiftHtmlPreview({ item, title, apiBase }: { item: GiftArtifact; title: string; apiBase: string }) {
  const root = useRef<HTMLSpanElement>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === 'undefined');
  const [loadedId, setLoadedId] = useState<string | null>(null);
  const [metrics, setMetrics] = useState({ width: 390, height: 312, scale: 1 });
  const loaded = loadedId === item.id;

  useEffect(() => {
    if (near || !root.current || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        setNear(true);
        observer.disconnect();
      }
    }, { rootMargin: '160px' });
    observer.observe(root.current);
    return () => observer.disconnect();
  }, [near]);

  useEffect(() => {
    const node = root.current;
    if (!node) return;
    const update = (width: number, height: number) => {
      if (width <= 0 || height <= 0) return;
      const virtualWidth = Math.max(390, width);
      const scale = width / virtualWidth;
      const frameHeight = Math.ceil(height / scale);
      setMetrics(prev => (
        prev.width === virtualWidth && prev.height === frameHeight && prev.scale === scale
          ? prev
          : { width: virtualWidth, height: frameHeight, scale }
      ));
    };
    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(entries => {
        const rect = entries[0]?.contentRect;
        if (rect) update(rect.width, rect.height);
      });
      observer.observe(node);
      return () => observer.disconnect();
    }
    const raf = window.requestAnimationFrame(() => {
      const rect = node.getBoundingClientRect();
      update(rect.width, rect.height);
    });
    return () => window.cancelAnimationFrame(raf);
  }, []);

  return (
    <span className={`workshop-gift-html-stage${loaded ? ' is-loaded' : ''}`} ref={root}>
      {!loaded && (
        <span className="workshop-gift-html-loading" aria-hidden="true">
          <b>◇</b>
          <span>{title || item.name}</span>
          <small>正在展开作品预览…</small>
        </span>
      )}
      {near && (
        <span
          className="workshop-gift-html-frame"
          style={{
            width: metrics.width,
            height: metrics.height,
            transform: `scale(${metrics.scale})`,
            transformOrigin: 'top left',
          }}
        >
          <WorkshopArtifactFrame
            artifact={{ ...item, summary: item.summary || '', checks: '' }}
            apiBase={apiBase}
            decorative
            onFrameLoad={() => setLoadedId(item.id)}
          />
        </span>
      )}
      <span className="workshop-gift-html-badge" aria-hidden="true">轻触进入 ↗</span>
    </span>
  );
}

function reportChatOpen(apiBase: string, artifactId: string) {
  if (!artifactId) return;
  const requestId = globalThis.crypto?.randomUUID?.() || `chat-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  void fetch(`${apiBase}/api/workshop/artifacts/${artifactId}/open`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Workshop-UI': 'settings' },
    body: JSON.stringify({ request_id: requestId, source: 'chat' }),
  }).catch(() => {});
}

export default function WorkshopGiftCard({card,onOpen,attachment=false,onOpenImage}:{card:GiftCard;onOpen:(id:string)=>void;attachment?:boolean;onOpenImage?:(src:string,filename?:string,alt?:string)=>void}) {
  const apiBase=getApiBase();
  const [opened,setOpened]=useState<GiftArtifact|null>(null);
  return <article className={`workshop-gift-card${attachment?' workshop-gift-attachment':''}`} aria-label={attachment?'AI 分享的作品':'工作坊交付记录'}>
    {!attachment && <header><small>工作坊交付记录</small><h3>{card.title}</h3></header>}
    {!attachment && card.text && <p className="workshop-gift-note">{card.text}</p>}
    <div className="workshop-gift-items">{card.artifacts.map(item=><div className="workshop-gift-item" key={item.id}>
      <a {...browserLinkProps()} className="workshop-gift-preview" href={`${apiBase}/api/workshop/artifacts/${item.id}/view`} aria-label={`打开 ${item.name}`} onClick={event=>{if(item.kind==='image' && onOpenImage){event.preventDefault();event.stopPropagation();reportChatOpen(apiBase, item.id);onOpenImage(`${apiBase}/api/workshop/artifacts/${item.id}/preview`,item.name,card.title);}else if(item.kind==='html'||item.kind==='text'){event.preventDefault();event.stopPropagation();reportChatOpen(apiBase, item.id);setOpened(item);}}}>
        {item.kind==='image'
          ? <GiftImage id={item.id} title={card.title} apiBase={apiBase}/>
          : item.kind==='html'
            ? <GiftHtmlPreview item={item} title={card.title} apiBase={apiBase}/>
            : <span className="workshop-gift-file"><b aria-hidden="true">◇</b><span>{item.kind==='text'?'打开小笺':'制作资料 · 非作品入口'}</span></span>}
      </a>
      <div className="workshop-gift-caption"><span>{item.kind==='image'?'轻触看大图':card.title}</span><a href={`${apiBase}/api/workshop/artifacts/${item.id}/download`}>保存</a></div>
    </div>)}</div>
    <details className="workshop-gift-details"><summary>关于这份作品</summary><p>{card.title}</p><button onClick={()=>onOpen(card.job_id)}>查看制作历史 / 补充灵感</button></details>
    {opened && <WorkshopGiftViewer item={opened} title={card.title} apiBase={apiBase} onClose={()=>setOpened(null)} onHistory={()=>{setOpened(null);onOpen(card.job_id);}}/>}
  </article>;
}
