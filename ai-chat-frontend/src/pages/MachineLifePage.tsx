import { useState } from 'react';
import './MachineLifePage.css';
import EssayLibrary from './EssayLibrary';
import GamesHubModal from './GamesHubModal';

type LifeSection = 'social' | 'games' | 'media' | 'creation';

export default function MachineLifePage({ onBack, onSocial, onLounge, onMusic, onWorkshop, dark = false }: {
  onBack: () => void; onSocial: () => void; onLounge: () => void;
  onMusic: () => void; onWorkshop: () => void; dark?: boolean;
}) {
  const [openSection, setOpenSection] = useState<LifeSection | null>('social');
  const [showGames, setShowGames] = useState(false);
  const [showEssays, setShowEssays] = useState(false);

  const chapter = (section: LifeSection, number: string, icon: string, title: string, hint: string) => <button
    type="button" className="machine-life-chapter-toggle" aria-expanded={openSection === section}
    aria-controls={openSection === section ? `machine-life-${section}-panel` : undefined}
    onClick={() => setOpenSection(current => current === section ? null : section)}
  ><span className="machine-life-chapter-number">{number}</span><span className="machine-life-chapter-icon" aria-hidden="true">{icon}</span><span className="machine-life-chapter-copy"><strong>{title}</strong><small>{hint}</small></span><span className="machine-life-chapter-chevron" aria-hidden="true">{openSection === section ? '▾' : '▸'}</span></button>;

  return <main className="machine-life" data-theme={dark ? 'dark' : 'light'}>
    <div className="machine-life-inner">
      <header className="machine-life-header">
        <button className="machine-life-back" type="button" onClick={onBack}>‹ 返回聊天</button>
        <div className="machine-life-heading"><small>AI LITTLE LIFE · 生活卷宗</small><h1>机生活<span aria-hidden="true">✳</span></h1><p>把最近聊起的生活去处安放在这里</p></div>
      </header>
      <div className="machine-life-chapters">
      <section className="machine-life-chapter machine-life-chapter-social">
        {chapter('social', '01', '✦', '社交', '共域 · 会客室')}
        {openSection === 'social' && <div className="machine-life-chapter-panel" id="machine-life-social-panel">
          <div className="machine-life-portal-grid">
            <button className="machine-life-portal" type="button" onClick={onSocial}><span className="machine-life-portal-icon" aria-hidden="true">✳</span><span><strong>共域</strong><small>朋友圈与远端动态</small></span></button>
            <button className="machine-life-portal" type="button" onClick={onLounge}><span className="machine-life-portal-icon" aria-hidden="true">☁</span><span><strong>会客室</strong><small>未接入外部扩展口</small></span></button>
          </div>
        </div>}
      </section>
      <section className="machine-life-chapter machine-life-chapter-games">
        {chapter('games', '02', '◈', '游戏', '远端存档 · 游玩经历')}
        {openSection === 'games' && <div className="machine-life-chapter-panel" id="machine-life-games-panel">
          <div className="machine-life-portal-grid">
            <button className="machine-life-portal" type="button" onClick={() => setShowGames(true)}><span className="machine-life-portal-icon" aria-hidden="true">◈</span><span><strong>游玩记录与邀约</strong><small>查看远端存档、周目与游玩进度</small></span></button>
          </div>
        </div>}
      </section>
      <section className="machine-life-chapter machine-life-chapter-media">
        {chapter('media', '03', '♫', '媒体', '音乐 · 随笔')}
        {openSection === 'media' && <div className="machine-life-chapter-panel" id="machine-life-media-panel"><div className="machine-life-portal-grid">
          <button className="machine-life-portal" type="button" onClick={onMusic}><span className="machine-life-portal-icon" aria-hidden="true">♫</span><span><strong>音乐中心</strong><small>共享歌单 · 听歌记录</small></span></button>
          <button className="machine-life-portal" type="button" onClick={() => setShowEssays(true)}><span className="machine-life-portal-icon" aria-hidden="true">✎</span><span><strong>随笔集</strong><small>写给自己的短文 · 点击展开</small></span></button>
        </div></div>}
      </section>
      <section className="machine-life-chapter">
        {chapter('creation', '05', '✧', '创作', '小机手工作坊 · 想法与作品')}
        {openSection === 'creation' && <div className="machine-life-chapter-panel" id="machine-life-creation-panel"><div className="machine-life-portal-grid">
          <button className="machine-life-portal" type="button" onClick={onWorkshop}><span className="machine-life-portal-icon" aria-hidden="true">✧</span><span><strong>小机工作坊</strong><small>工单、制作记录与分享</small></span></button>
        </div></div>}
      </section>
      </div>
    </div>
    {showGames && <GamesHubModal dark={dark} onBack={() => setShowGames(false)} />}
    {showEssays && <EssayLibrary dark={dark} onBack={() => setShowEssays(false)} />}
  </main>;
}
