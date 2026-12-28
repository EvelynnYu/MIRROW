import WorkshopGiftCard, { type GiftCard } from '../workshop/WorkshopGiftCard';
import { BudgetStatus } from '../workshop/WorkshopBudget';
import type { BudgetSummary } from '../workshop/types';
import { EventGlyph } from '../theme/MirrorIcon';
import type { WorkshopActivityNote } from '../lib/chatReceipts';

export type WorkshopCard = Partial<GiftCard> & {
  source?: string;
  invitation_message_id?: string;
  budget_summary?: BudgetSummary;
  visibility?: 'public' | 'private';
  job_id: string;
  title: string;
  kind: string;
  timestamp?: string;
  revision?: number;
  tokens?: number;
  token_cap?: number;
  summary?: string;
  reason?: string;
  plan?: string;
  brief?: string;
};

const TECHNICAL_KINDS = new Set([
  'budget_calibration',
  'usage_reconciled',
  'quality_queued',
  'quality_report',
  'desktop_waiting',
]);

const KIND_NAMES: Record<string, string> = {
  desktop_waiting: '等待桌面空闲',
  resource_approval: '批准预算',
  published: '已公开作品',
  inspiration_added: '补充了灵感',
  budget_calibration: '额度校准',
  accepted: '已接单',
  plan: '收到方案',
  confirmed: '已确认方案',
  ready: '交付就绪',
  quality_queued: '质检排队',
  quality_report: '质检报告',
  quality_blocked: '质检暂停等待',
  accepted_work: '已验收',
  budget_paused: '额度不足暂停',
  paused: '已暂停',
  failed: '执行暂停',
  recovery_required: '等待核对现场',
  modified: '补充新需求',
  canceled: '已取消',
  decision_required: '待回答问题',
  decision_answered: '已回复问题',
  visit_started: '开始来访',
  visit_finished: '来访结束',
  visit_failed: '来访未完成',
  visit_interrupted: '来访中断',
};

const HEADLINE_PRIORITY: Record<string, number> = {
  published: 80,
  accepted_work: 70,
  artifact_shared: 65,
  ready: 60,
  failed: 50,
  recovery_required: 50,
  quality_blocked: 50,
  budget_paused: 50,
  decision_required: 50,
  visit_failed: 50,
  visit_interrupted: 50,
  decision_answered: 40,
  modified: 40,
  inspiration_added: 40,
  confirmed: 40,
  plan: 40,
  accepted: 40,
  visit_finished: 20,
  visit_started: 10,
};

function cleanWorkshopText(raw?: string): string {
  if (!raw) return '';
  return raw
    .replace(/；现在可查看讨论、作品并补充灵感。?/g, '。')
    .replace(/。?浏览记录不代表验收或喜欢。?/g, '')
    .replace(/；?工单与现场保留。?/g, '')
    .replace(/；?实际动作按原记录保留。?/g, '')
    .replace(/；原方案保留在历史，新一轮方案由\s*(?:AI|你)\s*确认。?/g, '。')
    .replace(/，原验收作品保留，新方案仍由\s*(?:AI|你)\s*确认。?/g, '。')
    .replace(/；(?:空闲后|条件恢复后)自动续跑(?:，不追加额度)?。?/g, '。')
    .replace(/AI\s*的保密工单有进展[；，]?正文、讨论与作品暂未公开。?/g, '')
    .replace(/保密工单有进展，内容尚未公开。?/g, '')
    .replace(/本次尚未形成下一步决定[；，]?原方案与作品保留。?/g, '本次暂未决定下一步。')
    .replace(/\s+/g, ' ')
    .trim();
}

function formatClock(ts?: string): string {
  if (!ts) return '';
  const m = ts.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return m ? `${m[1].slice(5)} ${m[2]}` : ts;
}

function cardLabel(card: WorkshopCard): string {
  return KIND_NAMES[card.kind] || card.kind || '进度更新';
}

function pickHeadlineCard(cards: WorkshopCard[]): WorkshopCard {
  const meaningful = cards.filter(c => !TECHNICAL_KINDS.has(c.kind));
  const pool = meaningful.length ? meaningful : cards;
  let bestIdx = 0;
  let bestScore = -1;
  pool.forEach((c, idx) => {
    const score = (HEADLINE_PRIORITY[c.kind] ?? 25) * 100 + idx;
    if (score > bestScore) {
      bestScore = score;
      bestIdx = idx;
    }
  });
  return pool[bestIdx] || cards[cards.length - 1];
}

export function WorkshopEventGroupCard({
  cards,
  onOpen,
  compact = false,
  activities,
  fallbackReflection,
}: {
  cards: WorkshopCard[];
  onOpen: (id: string) => void;
  compact?: boolean;
  activities?: WorkshopActivityNote[];
  fallbackReflection?: string;
}) {
  const activityList: WorkshopActivityNote[] = activities?.length
    ? activities
    : (fallbackReflection?.trim() ? [{ id: 'activity', label: '工作坊活动', reflection: fallbackReflection.trim() }] : []);
  if (!cards.length && !activityList.length) return null;
  if (cards.length === 1 && !compact && !activityList.length) {
    return <WorkshopEventCard card={cards[0]} onOpen={onOpen} />;
  }
  const meaningful = cards.filter(c => !TECHNICAL_KINDS.has(c.kind));
  const listCards = meaningful.length ? meaningful : cards;
  const headline = listCards.length ? pickHeadlineCard(listCards) : undefined;
  const publicTitleCard = [...listCards].reverse().find(c => c.visibility !== 'private' && c.title && !c.title.includes('来访') && c.title !== 'AI 的保密工单');
  const displayTitle = publicTitleCard?.title || headline?.title || '工作坊进展';
  const targetJobCard = [...listCards].reverse().find(c => c.job_id);
  const hasPrivateCard = listCards.some(c => c.visibility === 'private');
  const hasPrivateActivity = activityList.some(a => a.privateRedacted);
  const allPrivate = listCards.length > 0 && listCards.every(c => c.visibility === 'private' || !c.job_id);
  const visibleActivities = (allPrivate || hasPrivateCard)
    ? []
    : activityList.filter(a => !a.privateRedacted);
  const headlineSummary = headline ? cleanWorkshopText(headline.summary || headline.reason) : '';
  const hasReflections = visibleActivities.some(a => Boolean(a.reflection?.trim()));

  let summaryText = '';
  if (!headline) {
    summaryText = activityList[0]?.label || '工作坊活动';
  } else if (listCards.length === 1 && headline.kind === 'visit_finished' && !headline.job_id && activityList.length === 1 && activityList[0]?.label) {
    summaryText = activityList[0].label;
  } else {
    const countSuffix = activityList.length > 1
      ? `（${activityList.length} 趟工作坊，共 ${listCards.length} 条进度）`
      : (listCards.length > 1 ? `（共 ${listCards.length} 条进度）` : '');
    summaryText = `${displayTitle} · ${cardLabel(headline)}${countSuffix}`;
  }

  return (
    <div className="lounge-event-row">
      <details className="social-gift-event">
        <summary className="lounge-event-trigger">
          <span className="lounge-event-icon" aria-hidden="true"><EventGlyph eventType="workshop_event" /></span>
          <span className="lounge-event-copy">{summaryText}</span>
        </summary>
        {visibleActivities.length === 1
          ? (visibleActivities[0].reflection && <p>{visibleActivities[0].reflection}</p>)
          : visibleActivities.map((act, idx) => (
            act.reflection ? (
              <p key={act.id || idx}>
                <strong>{formatClock(act.timestamp) ? `${formatClock(act.timestamp)} ` : ''}{act.label || '工作坊活动'}：</strong>
                {act.reflection}
              </p>
            ) : null
          ))}
        {!hasReflections && headlineSummary && <p>{headlineSummary}</p>}
        {listCards.length > 0 && (
          <ul className="workshop-event-steps">
            {listCards.map((c, idx) => {
              const detail = c.visibility === 'private' ? '' : cleanWorkshopText(c.summary || c.reason);
              const clock = formatClock(c.timestamp);
              const stepTitle = c.visibility === 'private' || !headline || c.title === headline.title || c.title?.includes('来访') ? '' : `${c.title} · `;
              return (
                <li key={`${c.job_id}-${c.kind}-${c.timestamp || idx}`}>
                  {clock ? `${clock} ` : ''}{stepTitle}{cardLabel(c)}
                  {c.revision ? ` v${c.revision}` : ''}
                  {detail ? `：${detail}` : ''}
                </li>
              );
            })}
          </ul>
        )}
        {(allPrivate && (targetJobCard?.visibility === 'private' || hasPrivateActivity)) || (!listCards.length && hasPrivateActivity)
          ? <p>🔒 内容由 AI 保密，公开后可查看。</p>
          : <button type="button" className="workshop-event-action" onClick={() => onOpen(targetJobCard?.job_id || '')}>{targetJobCard?.job_id ? '查看工单房间与当前进度' : '打开工作坊'}</button>}
      </details>
    </div>
  );
}

export default function WorkshopEventCard({ card, onOpen }: { card: WorkshopCard; onOpen: (id: string) => void }) {
  if (card.kind === 'artifact_shared' && card.visibility === 'public' && card.artifacts?.length) return <WorkshopGiftCard card={card as GiftCard} onOpen={onOpen} />;
  // The confirmed shortcut already has a user message. Keep its lifecycle in
  // backend history while failures and actual work-order progress stay visible.
  if (card.source === 'ui_action' && card.invitation_message_id &&
      ['visit_started', 'visit_finished'].includes(card.kind)) return null;
  if (card.kind === 'cabinet_visited') {
    return (
      <div className="lounge-event-row">
        <details className="social-gift-event">
          <summary className="lounge-event-trigger">
            <span className="lounge-event-icon" aria-hidden="true"><EventGlyph eventType="workshop_event" /></span>
            <span className="lounge-event-copy">作品柜 · 人类伙伴来参观了</span>
          </summary>
          <p>{cleanWorkshopText(card.summary)}</p>
          <button onClick={() => onOpen('')}>打开工作坊</button>
        </details>
      </div>
    );
  }
  const detail = cleanWorkshopText(card.summary || card.reason);
  if (card.kind.startsWith('visit_')) {
    return (
      <div className="lounge-event-row">
        <details className="social-gift-event">
          <summary className="lounge-event-trigger">
            <span className="lounge-event-icon" aria-hidden="true"><EventGlyph eventType="workshop_event" /></span>
            <span className="lounge-event-copy">工作坊 · {cardLabel(card)}</span>
          </summary>
          <p>{card.timestamp}</p>
          {detail && <p>{detail}</p>}
          <button onClick={() => onOpen(card.job_id || '')}>{card.job_id ? '查看工单房间与当前进度' : '打开工作坊'}</button>
        </details>
      </div>
    );
  }
  return (
    <div className="lounge-event-row">
      <details className="social-gift-event">
        <summary className="lounge-event-trigger">
          <span className="lounge-event-icon" aria-hidden="true"><EventGlyph eventType="workshop_event" /></span>
          <span className="lounge-event-copy">{card.title} · {cardLabel(card)}</span>
        </summary>
        <p>{card.timestamp}{card.revision ? ` · v${card.revision}` : ''}</p>
        {card.budget_summary ? <BudgetStatus budget={card.budget_summary} /> : card.tokens != null && <p>{card.tokens} / {card.token_cap} tokens</p>}
        {detail && <p>{detail}</p>}
        {card.brief && <p>工单原话节选：{card.brief.slice(0, 600)}</p>}
        {card.plan && <p style={{ whiteSpace: 'pre-wrap' }}>{card.plan}</p>}
        {card.visibility === 'private' ? <p>🔒 内容由 AI 保密，公开后可查看。</p> : <button onClick={() => onOpen(card.job_id)}>查看工单房间与当前进度</button>}
      </details>
    </div>
  );
}
