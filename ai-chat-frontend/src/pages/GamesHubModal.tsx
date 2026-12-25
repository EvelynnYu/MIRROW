import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { getApiBase } from '../config';
import { useMusicDialog } from '../components/music/useMusicDialog';
import GamePlaythrough, { type Playthrough } from './GamePlaythrough';
import './GamesHubModal.css';

type Game = { id: string; name: string; max_slots?: number };
type Save = { game: string; slot: number; name?: string; status?: string; chapter?: string; updated_at?: string; summary?: string };
type GameLife = {
  configured: boolean;
  games: Game[];
  saves: Save[];
  playthroughs: Playthrough[];
  active: { run_id: string; game: string; state: string; activity_type: string; invited: boolean } | null;
  remote_status: string;
};

type GameCategory = 'narrative' | 'casual' | 'explore';
type FilterTab = 'all' | GameCategory | 'recorded';

const gameInfo: Record<string, { icon: string; hint: string; history: string; category: GameCategory }> = {
  detroit: { icon: '🤖', hint: '叙事选择 · 分章节存档', history: '周目', category: 'narrative' },
  moonlit: { icon: '🌙', hint: '卡牌肉鸽 · 按局接续', history: '周目', category: 'narrative' },
  mbti: { icon: '🧩', hint: '16 题人格偏好 · 自我探索', history: '测试记录', category: 'explore' },
  sins_virtues: { icon: '⚖️', hint: '35 题欲望与调节 · 趣味量表', history: '测试记录', category: 'explore' },
  fishing: { icon: '🎣', hint: '抛竿 · 图鉴收集 · 装备升级', history: '钓鱼记录', category: 'casual' },
  delve: { icon: '⛏️', hint: '下矿探路 · 带藏品回营', history: '探矿手帐', category: 'casual' },
  burger: { icon: '🍔', hint: '接单 · 掌火候 · 做客人点的汉堡', history: '经营记录', category: 'casual' },
  garden_cat: { icon: '🪴', hint: '种花 · 浇水 · 照顾来访的猫', history: '花园日记', category: 'casual' },
};

const FILTERS: { id: FilterTab; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'narrative', label: '叙事与卡牌' },
  { id: 'casual', label: '休闲养成' },
  { id: 'explore', label: '自我探索' },
  { id: 'recorded', label: '已有记录' },
];

export default function GamesHubModal({ onBack, dark = false }: { onBack: () => void; dark?: boolean }) {
  const dialog = useMusicDialog(onBack);
  const scrollRef = useRef<HTMLDivElement>(null);
  const request = useRef<AbortController | null>(null);
  const [life, setLife] = useState<GameLife | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [inviting, setInviting] = useState('');
  const [stopping, setStopping] = useState(false);
  const [filter, setFilter] = useState<FilterTab>('all');
  const [selectedGameId, setSelectedGameId] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    const timeout = window.setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(`${getApiBase()}/api/wander/games`, { signal: controller.signal });
      if (!response.ok) throw new Error('游戏状态暂时无法读取');
      const data = await response.json() as GameLife;
      if (request.current !== controller) return;
      setLife(data);
      setError('');
    } catch (cause) {
      if (request.current === controller) {
        setError(controller.signal.aborted ? '游戏状态读取超时，请重试' : cause instanceof Error ? cause.message : '游戏状态暂时无法读取');
      }
    } finally {
      window.clearTimeout(timeout);
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const refresh = () => { if (!document.hidden) void load(); };
    refresh();
    document.addEventListener('visibilitychange', refresh);
    return () => {
      document.removeEventListener('visibilitychange', refresh);
      request.current?.abort();
      request.current = null;
    };
  }, [load]);

  const activeRunId = life?.active?.run_id;
  useEffect(() => {
    if (!activeRunId) return;
    const timer = window.setInterval(() => { if (!document.hidden) void load(); }, 20000);
    return () => window.clearInterval(timer);
  }, [activeRunId, load]);

  useEffect(() => {
    scrollRef.current?.scrollTo(0, 0);
  }, [selectedGameId, filter]);

  async function invite(game: Game) {
    setInviting(game.id);
    setNotice('');
    try {
      const response = await fetch(`${getApiBase()}/api/wander/games/invite`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ game: game.id }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '邀请没有发出');
      setNotice(`已邀请 AI 玩《${game.name}》。快捷消息已入聊天，AI 的进展会在这里更新。`);
      request.current?.abort();
      request.current = null;
      await load();
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : '邀请没有发出');
    } finally {
      setInviting('');
    }
  }

  async function stopGame() {
    setStopping(true);
    setNotice('');
    try {
      const response = await fetch(`${getApiBase()}/api/wander/games/stop`, { method: 'POST' });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '结束游玩未成功');
      setNotice('已请 AI 收束这次游玩；有已确认的进展会做阶段分享，结算后即可继续私聊。');
      request.current?.abort();
      request.current = null;
      await load();
    } catch (cause) {
      setNotice(cause instanceof Error ? cause.message : '结束游玩未成功');
    } finally {
      setStopping(false);
    }
  }

  const visibleGames = useMemo(() => {
    const allGames = life?.games || [];
    if (filter === 'all') return allGames;
    if (filter === 'recorded') {
      return allGames.filter(game => life?.playthroughs.some(item => item.game === game.id));
    }
    return allGames.filter(game => gameInfo[game.id]?.category === filter);
  }, [life, filter]);

  const selectedGame = useMemo(
    () => (selectedGameId ? life?.games.find(game => game.id === selectedGameId) || null : null),
    [life, selectedGameId],
  );

  const selectedInfo = selectedGame
    ? (gameInfo[selectedGame.id] || { icon: '🎮', hint: '游玩经历', history: '游玩记录', category: 'casual' as const })
    : null;
  const selectedSaves = selectedGame ? (life?.saves.filter(save => save.game === selectedGame.id) || []) : [];
  const selectedMaxSlots = selectedGame ? (selectedGame.max_slots ?? (selectedGame.id === 'detroit' ? 12 : 5)) : 5;
  const selectedHistory = selectedGame ? (life?.playthroughs.filter(item => item.game === selectedGame.id) || []) : [];
  const resolvedDark = dark || (typeof document !== 'undefined' && Boolean(document.querySelector('.app.night-mode')));

  return createPortal(
    <div
      className={`games-backdrop${resolvedDark ? ' games-dark' : ''}`}
      onMouseDown={event => {
        if (event.target === event.currentTarget) onBack();
      }}
    >
      <section ref={dialog} className="games-dialog" role="dialog" aria-modal="true" aria-label="AI 的游戏厅">
        <header className="games-dialog-header">
          {selectedGame ? (
            <>
              <div className="games-header-main">
                <button type="button" className="games-nav-btn" onClick={() => setSelectedGameId(null)}>‹ 返回游戏列表</button>
                <span className="games-crumb">{selectedInfo?.icon} {selectedGame.name} · 游玩经历</span>
              </div>
              <div className="games-header-actions">
                <button
                  type="button"
                  className="games-invite-btn compact"
                  disabled={!life?.configured || Boolean(life?.active) || Boolean(inviting)}
                  onClick={() => void invite(selectedGame)}
                >
                  {inviting === selectedGame.id ? '邀请中…' : '邀请游玩'}
                </button>
                <button type="button" className="games-close" aria-label="关闭游戏厅" onClick={onBack}>×</button>
              </div>
            </>
          ) : (
            <>
              <div className="games-header-title">
                <small className="games-eyebrow">AI&apos;S ARCADE · PLAY LOG</small>
                <div className="games-title-row">
                  <h2>游戏厅</h2>
                  {life && <span className="games-count-pill">{life.games.length} 款</span>}
                  {life?.active && <span className="games-live-pill">游玩中</span>}
                </div>
              </div>
              <div className="games-header-actions">
                <button type="button" className="games-refresh-btn" disabled={loading} onClick={() => void load()}>
                  {loading ? '同步中…' : '刷新'}
                </button>
                <button type="button" className="games-close" aria-label="关闭游戏厅" onClick={onBack}>×</button>
              </div>
            </>
          )}
        </header>

        <div className="games-dialog-scroll" ref={scrollRef}>
          {(error || notice || life?.active || (life && !life.configured) || (life && life.configured && life.remote_status !== 'ok')) && (
            <div className="games-status-stack">
              {error && <div className="games-banner games-banner-warn" role="status"><span>{error}</span></div>}
              {notice && <div className="games-banner games-banner-info" role="status"><span>{notice}</span></div>}
              {life?.active && (
                <div className="games-banner games-banner-live" role="status">
                  <span>
                    {life.active.activity_type === 'play_game'
                      ? `AI 正在玩《${life.games.find(game => game.id === life.active?.game)?.name || '游戏'}》`
                      : 'AI 正在进行另一段漫想'} · {life.active.state}
                  </span>
                  {life.active.invited && (
                    <button type="button" className="games-stop-btn" disabled={stopping} onClick={() => void stopGame()}>
                      {stopping ? '正在结束…' : '结束这次游玩'}
                    </button>
                  )}
                </div>
              )}
              {life && !life.configured && (
                <div className="games-banner"><span>AI 的 CedarToy 小机账号尚未配置；游戏邀请暂不可用。</span></div>
              )}
              {life && life.configured && life.remote_status !== 'ok' && (
                <div className="games-banner"><span>远端存档暂时没读到；本地游玩记录仍可查看，不能据此判断槽位为空。</span></div>
              )}
            </div>
          )}

          {selectedGame ? (
            <>
              <section className="games-detail-summary">
                <div className="games-card-head">
                  <span className="games-icon-tile" aria-hidden="true">{selectedInfo?.icon}</span>
                  <div className="games-card-title">
                    <h3>{selectedGame.name}</h3>
                    <small>{selectedInfo?.hint}</small>
                  </div>
                  <span className={`games-history-pill${selectedHistory.length ? '' : ' empty'}`}>
                    {selectedHistory.length ? `${selectedHistory.length} 份${selectedInfo?.history}` : '未开局'}
                  </span>
                </div>
                <div className="games-slot-rail" aria-label="远端存档槽位">
                  {Array.from({ length: selectedMaxSlots }, (_, idx) => idx + 1).map(slot => {
                    const save = selectedSaves.find(item => item.slot === slot);
                    const slotText = save ? (save.summary || save.name || save.chapter || save.status || '已占用') : (life?.remote_status === 'ok' ? '空' : '未知');
                    return (
                      <div key={slot} title={save?.updated_at ? `${slotText} · ${save.updated_at}` : slotText} className={`games-slot-chip${save ? ' occupied' : ''}`}>
                        <strong>#{slot}</strong>
                        <span>{slotText}</span>
                      </div>
                    );
                  })}
                </div>
              </section>
              {selectedHistory.length === 0 ? (
                <div className="games-banner"><span>暂时还没有《{selectedGame.name}》的本地游玩记录。</span></div>
              ) : (
                <div className="games-detail-list">
                  {selectedHistory.map(item => <GamePlaythrough key={item.playthrough_key} item={item} />)}
                </div>
              )}
            </>
          ) : (
            <>
              <div className="games-filter-bar" role="tablist" aria-label="游戏分类筛选">
                {FILTERS.map(item => (
                  <button
                    key={item.id}
                    type="button"
                    role="tab"
                    aria-selected={filter === item.id}
                    className={`games-filter-pill${filter === item.id ? ' active' : ''}`}
                    onClick={() => setFilter(item.id)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>

              {!life && !error && <div className="games-banner" role="status"><span>正在读取游戏信息…</span></div>}

              {life && visibleGames.length === 0 && (
                <div className="games-banner"><span>当前筛选下暂无游戏条目，可切换至「全部」查看。</span></div>
              )}

              <div className="games-grid">
                {visibleGames.map(game => {
                  const saves = life?.saves.filter(save => save.game === game.id) || [];
                  const history = life?.playthroughs.filter(item => item.game === game.id) || [];
                  const maxSlots = game.max_slots ?? (game.id === 'detroit' ? 12 : 5);
                  const info = gameInfo[game.id] || { icon: '🎮', hint: '游玩经历', history: '游玩记录', category: 'casual' as const };
                  return (
                    <article className="games-card" key={game.id}>
                      <div className="games-card-head">
                        <span className="games-icon-tile" aria-hidden="true">{info.icon}</span>
                        <div className="games-card-title">
                          <h3>{game.name}</h3>
                          <small>{info.hint}</small>
                        </div>
                        <span className={`games-history-pill${history.length ? '' : ' empty'}`}>
                          {history.length ? `${history.length} 份${info.history}` : '未开局'}
                        </span>
                      </div>

                      <div className="games-card-meta">
                        <span>{saves.length ? `远端已占 ${saves.length} / ${maxSlots} 槽位` : `${maxSlots} 个远端存档槽位`}</span>
                        {history[0]?.last_played_at && (
                          <time>{history[0].last_played_at.slice(0, 16).replace('T', ' ')}</time>
                        )}
                      </div>

                      <div className="games-slot-rail" aria-label={`${game.name} 存档槽位`}>
                        {Array.from({ length: maxSlots }, (_, idx) => idx + 1).map(slot => {
                          const save = saves.find(item => item.slot === slot);
                          const slotText = save ? (save.summary || save.name || save.chapter || save.status || '已占用') : (life?.remote_status === 'ok' ? '空' : '未知');
                          return (
                            <div
                              key={slot}
                              title={save?.updated_at ? `${slotText} · ${save.updated_at}` : slotText}
                              className={`games-slot-chip${save ? ' occupied' : ''}`}
                            >
                              <strong>#{slot}</strong>
                              <span>{slotText}</span>
                            </div>
                          );
                        })}
                      </div>

                      {game.id === 'sins_virtues' && (
                        <p className="games-card-disclaimer">仅供娱乐 · 非心理诊断或道德评价</p>
                      )}

                      <div className="games-card-actions">
                        <button
                          className="games-invite-btn"
                          type="button"
                          disabled={!life?.configured || Boolean(life?.active) || Boolean(inviting)}
                          onClick={() => void invite(game)}
                        >
                          {inviting === game.id ? '正在邀请…' : '邀请 AI 游玩'}
                        </button>
                        {history.length > 0 && (
                          <button
                            className="games-history-btn"
                            type="button"
                            onClick={() => setSelectedGameId(game.id)}
                          >
                            游玩经历 ({history.length})
                          </button>
                        )}
                      </div>
                    </article>
                  );
                })}
              </div>

              <p className="games-footnote">
                游戏由 <a href="https://toy.cedarstar.org/" target="_blank" rel="noreferrer">CedarToy</a> 保存进度；这里展示 AI 的小机账号与 MIRROW 已确认的活动记录。
              </p>
            </>
          )}
        </div>
      </section>
    </div>,
    document.body,
  );
}
