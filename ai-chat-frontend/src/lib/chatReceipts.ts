import type { Message, ToolCallRecord } from '../types';

type WorkshopCardLike = {
  kind?: string;
  job_id?: string;
  visibility?: string;
  source?: string;
  invitation_message_id?: string;
  artifacts?: unknown[];
  [key: string]: unknown;
};

export type WorkshopActivityNote = {
  id: string;
  label: string;
  timestamp?: string;
  reflection?: string;
  privateRedacted?: boolean;
};

/** Live NL and persisted events share the server clock, not device receipt time. */
export function replyTimestamp(timestamp?: string): Date {
  const value = timestamp ? new Date(timestamp) : null;
  return value && Number.isFinite(value.getTime()) ? value : new Date();
}

/** The reminder and task sockets can deliver the same occurrence in either order. */
export function mergeReplyMetadata(current: Message, incoming: Message): Message {
  if (current.id !== incoming.id) return current;
  const modelSource = current.modelSource || incoming.modelSource;
  const thinkingChain = current.thinkingChain?.length ? current.thinkingChain : incoming.thinkingChain || current.thinkingChain;
  return modelSource === current.modelSource && thinkingChain === current.thinkingChain
    ? current : { ...current, modelSource, thinkingChain };
}

/** Stream updates own chat rows, not concurrently arriving persisted pushes. */
export function mergeStreamNotifications(current: Message[], incoming: Message[]): Message[] {
  const notices = new Map(current.filter(m => m.role === 'notification' || m.role === 'event'
    || (m.role === 'assistant' && (m.isReminder || m.isWander || m.isSentinel || m.isMusicCochlea
      || m.id.startsWith('wander_workshop_share_'))))
    .map(m => [m.id, m]));
  const merged = incoming.map(m => {
    const notice = notices.get(m.id);
    return notice ? mergeReplyMetadata(notice, m) : m;
  });
  const ids = new Set(merged.map(m => m.id));
  for (const notice of notices.values()) if (!ids.has(notice.id)) merged.push(notice);
  return merged.sort((a,b) => a.timestamp.getTime() - b.timestamp.getTime());
}

export const hiddenBandReceipt = (call: ToolCallRecord) => call.tool === 'band_touch'
  && Boolean(call.extra_data?.band_notice_id || call.extra_data?.ui_receipt_pending);

/** Resolve only this turn's provisional records; never deduplicate by note text. */
export function settleBandReceipts(messages: Message[], completed?: ToolCallRecord[]): Message[] {
  const bands = (completed || []).filter(call => call.tool === 'band_touch');
  const used = new Set<number>();
  const key = (call: ToolCallRecord) => JSON.stringify(['action','note','pattern'].map(name => call.parameters?.[name] ?? null));
  return messages.map(message => ({...message, toolCalls: message.toolCalls?.map(call => {
    if (call.tool !== 'band_touch' || !call.extra_data?.ui_receipt_pending) return call;
    const index = bands.findIndex((candidate,index) => !used.has(index) && key(candidate) === key(call));
    const final = bands[index];
    if (index >= 0) used.add(index);
    const extra = {...call.extra_data};
    delete extra.ui_receipt_pending;
    return final ? {...final} : {...call, extra_data: extra};
  })}));
}

export function receiptOnlyRow(message: Message): boolean {
  return message.role === 'assistant' && !message.content?.trim()
    && !message.images?.length && !message.voiceAttachment && !message.longTextCard
    && !message.thinkingChain?.length && !message.reasoning_content
    && (Boolean(message.toolCalls?.length) || message.uiReceiptCarrier === true)
    && (message.toolCalls || []).every(call => call.tool === 'band_touch');
}

export const hiddenReceiptRow = (message: Message) => receiptOnlyRow(message)
  && (message.toolCalls || []).every(hiddenBandReceipt);

function workshopCardFrom(row: Message): WorkshopCardLike | null {
  const etype = row.eventType || (row as any).event_type;
  if (etype !== 'workshop_event') return null;
  const calls = row.toolCalls || (row as any).tool_calls || [];
  for (const call of calls) {
    const card = call?.extra_data?.workshop;
    if (card && typeof card === 'object') return card as WorkshopCardLike;
  }
  return null;
}

function isFoldableWorkshopCard(card: WorkshopCardLike | null): card is WorkshopCardLike {
  if (!card) return false;
  if (card.kind === 'artifact_shared' && card.visibility === 'public' && Array.isArray(card.artifacts) && card.artifacts.length > 0) {
    return false;
  }
  if (card.kind === 'cabinet_visited') return false;
  if (card.source === 'ui_action' && card.invitation_message_id && ['visit_started', 'visit_finished'].includes(String(card.kind || ''))) {
    return false;
  }
  return true;
}

function isWorkshopWanderActivity(row: Message): boolean {
  const etype = row.eventType || (row as any).event_type;
  if (etype !== 'wander_activity') return false;
  const calls = row.toolCalls || (row as any).tool_calls || [];
  if (calls.some((call: ToolCallRecord) => /工作坊|workshop/i.test(`${call?.description || ''} ${call?.tool || ''}`))) {
    return true;
  }
  return String(row.content || '').includes('工作坊');
}

function msgTimeMs(row: Message): number {
  const raw = row.timestamp instanceof Date ? row.timestamp.getTime() : new Date(row.timestamp as any).getTime();
  return Number.isFinite(raw) ? raw : 0;
}

function localTimestampString(row: Message): string | undefined {
  const raw: unknown = row.timestamp;
  if (raw instanceof Date && Number.isFinite(raw.getTime())) {
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${raw.getFullYear()}-${pad(raw.getMonth() + 1)}-${pad(raw.getDate())} ${pad(raw.getHours())}:${pad(raw.getMinutes())}`;
  }
  return typeof raw === 'string' && raw.trim() ? raw : undefined;
}

function workshopActivityNoteFrom(row: Message): WorkshopActivityNote {
  const calls = row.toolCalls || (row as any).tool_calls || [];
  const workshopCall = calls.find((c: ToolCallRecord) => /工作坊|workshop/i.test(`${c?.tool || ''} ${c?.description || ''}`)) || calls[0];
  const rawLabel = String(workshopCall?.description || workshopCall?.tool || '工作坊活动')
    .replace(/^[^\p{L}\p{N}\u4e00-\u9fff]+/u, '')
    .replace(/\s*·\s*完成了\s*\d+\s*次.*$/, '')
    .trim();
  const privateRedacted = Boolean(workshopCall?.extra_data?.workshop_private_redacted);
  const reflection = privateRedacted ? '' : (String(row.content || '').trim() || String(workshopCall?.result || '').trim());
  return {
    id: row.id,
    label: rawLabel || '工作坊活动',
    timestamp: localTimestampString(row),
    ...(reflection ? { reflection } : {}),
    ...(privateRedacted ? { privateRedacted: true } : {}),
  };
}

function isCabinetBrowseActivity(row: Message, events: WorkshopCardLike[]): boolean {
  const calls = row.toolCalls || (row as any).tool_calls || [];
  if (calls.some((c: ToolCallRecord) => /欣赏历史作品|作品柜|cabinet/i.test(`${c?.tool || ''} ${c?.description || ''}`))) {
    return true;
  }
  return events.length > 0 && events.every(c => c.kind === 'cabinet_visited');
}

function workshopJobIds(events: WorkshopCardLike[]): Set<string> {
  const ids = new Set<string>();
  for (const card of events) {
    const jobId = typeof card?.job_id === 'string' ? card.job_id.trim() : '';
    if (jobId) ids.add(jobId);
  }
  return ids;
}

function workshopEventsOf(row: Message): WorkshopCardLike[] {
  return Array.isArray(row.notificationMetadata?.workshopEvents)
    ? row.notificationMetadata.workshopEvents as WorkshopCardLike[] : [];
}

function workshopActivitiesOf(row: Message): WorkshopActivityNote[] {
  return Array.isArray(row.notificationMetadata?.workshopActivities)
    ? row.notificationMetadata.workshopActivities as WorkshopActivityNote[] : [];
}

/** Group continuous workshop progress cards into their wander activity or into one card. */
function joinWorkshopActivities(rows: Message[]): Message[] {
  const hiddenIds = new Set<string>();
  const attached = new Map<string, WorkshopCardLike[]>();
  const MAX_GAP_MS = 1_800_000;

  for (let i = 0; i < rows.length; i++) {
    const row = rows[i];
    if (!isWorkshopWanderActivity(row)) continue;
    const collected: { id: string; card: WorkshopCardLike }[] = [];
    let anchorMs = msgTimeMs(row);
    for (let j = i - 1; j >= 0; j--) {
      const prev = rows[j];
      if (hiddenIds.has(prev.id)) continue;
      const etype = prev.eventType || (prev as any).event_type;
      if (prev.role === 'user') break;
      if (prev.role === 'assistant') {
        if (prev.id.startsWith('wander_workshop_share_')) continue;
        break;
      }
      if (etype === 'wander_activity' || etype === 'wander_workshop_activity') break;
      if (etype !== 'workshop_event') continue;
      const card = workshopCardFrom(prev);
      if (!isFoldableWorkshopCard(card)) break;
      const prevMs = msgTimeMs(prev);
      const sameJob = Boolean(card.job_id && collected.some(item => item.card.job_id && item.card.job_id === card.job_id));
      if (anchorMs && prevMs && Math.abs(anchorMs - prevMs) > MAX_GAP_MS && !sameJob) break;
      collected.unshift({ id: prev.id, card });
      if (prevMs) anchorMs = prevMs;
    }
    if (collected.length > 0) {
      collected.forEach(item => hiddenIds.add(item.id));
      attached.set(row.id, collected.map(item => item.card));
    }
  }

  const afterPassA = rows
    .filter(row => !hiddenIds.has(row.id))
    .map(row => {
      const events = attached.get(row.id);
      if (!events) return row;
      return {
        ...row,
        eventType: 'wander_workshop_activity',
        notificationMetadata: {
          ...(row.notificationMetadata || {}),
          workshopEvents: events,
          workshopActivities: [workshopActivityNoteFrom(row)],
        },
      };
    });

  const consumedIndices = new Set<number>();
  const mergedRows = new Map<number, Message>();
  for (let i = 0; i < afterPassA.length; i++) {
    if (consumedIndices.has(i) || mergedRows.has(i)) continue;
    const head = afterPassA[i];
    if ((head.eventType || (head as any).event_type) !== 'wander_workshop_activity') continue;
    const headEvents = workshopEventsOf(head);
    if (isCabinetBrowseActivity(head, headEvents)) continue;

    const runIndices: number[] = [i];
    const runEvents: WorkshopCardLike[] = [...headEvents];
    const runActivities: WorkshopActivityNote[] = [...workshopActivitiesOf(head)];
    const runJobIds = workshopJobIds(headEvents);
    let tailMs = msgTimeMs(head);

    for (let j = i + 1; j < afterPassA.length; j++) {
      const cand = afterPassA[j];
      if (cand.role === 'assistant' && cand.id.startsWith('wander_workshop_share_')) continue;
      if ((cand.eventType || (cand as any).event_type) !== 'wander_workshop_activity') break;
      const candEvents = workshopEventsOf(cand);
      if (isCabinetBrowseActivity(cand, candEvents)) break;
      const candJobIds = workshopJobIds(candEvents);
      const candMs = msgTimeMs(cand);
      let compatible = false;
      if (runJobIds.size > 0 && candJobIds.size > 0) {
        compatible = [...candJobIds].some(id => runJobIds.has(id));
      } else {
        compatible = !tailMs || !candMs || Math.abs(candMs - tailMs) <= MAX_GAP_MS;
      }
      if (!compatible) break;

      runIndices.push(j);
      runEvents.push(...candEvents);
      runActivities.push(...workshopActivitiesOf(cand));
      candJobIds.forEach(id => runJobIds.add(id));
      if (candMs) tailMs = candMs;
    }

    if (runIndices.length > 1) {
      const lastIdx = runIndices[runIndices.length - 1];
      const lastRow = afterPassA[lastIdx];
      runIndices.slice(0, -1).forEach(idx => consumedIndices.add(idx));
      mergedRows.set(lastIdx, {
        ...lastRow,
        notificationMetadata: {
          ...(lastRow.notificationMetadata || {}),
          workshopEvents: runEvents,
          workshopActivities: runActivities,
        },
      });
    }
  }

  const afterPassA2 = afterPassA
    .map((row, idx) => (consumedIndices.has(idx) ? null : (mergedRows.get(idx) || row)))
    .filter((row): row is Message => row !== null);

  const grouped: Message[] = [];
  let idx = 0;
  while (idx < afterPassA2.length) {
    const cur = afterPassA2[idx];
    const curCard = workshopCardFrom(cur);
    if (!isFoldableWorkshopCard(curCard)) {
      grouped.push(cur);
      idx++;
      continue;
    }
    const run: { row: Message; card: WorkshopCardLike }[] = [{ row: cur, card: curCard }];
    let j = idx + 1;
    while (j < afterPassA2.length) {
      const nxt = afterPassA2[j];
      if (nxt.role === 'user' || (nxt.role === 'assistant' && !nxt.id.startsWith('wander_workshop_share_'))) break;
      const nxtCard = workshopCardFrom(nxt);
      if (!isFoldableWorkshopCard(nxtCard)) break;
      const dt = Math.abs(msgTimeMs(nxt) - msgTimeMs(run[run.length - 1].row));
      const sameJob = Boolean(curCard.job_id && nxtCard.job_id && curCard.job_id === nxtCard.job_id);
      if (!sameJob && dt > MAX_GAP_MS) break;
      run.push({ row: nxt, card: nxtCard });
      j++;
    }
    if (run.length === 1) {
      grouped.push(cur);
    } else {
      const last = run[run.length - 1].row;
      grouped.push({
        ...last,
        notificationMetadata: { ...(last.notificationMetadata || {}), workshopGroup: run.map(item => item.card) },
      });
    }
    idx = j;
  }
  return grouped;
}

/** Derive visible event rows from the one authoritative message/toolCalls copy.
 *
 * `eventParentId` remains provenance for the UI/details layer only.  It must
 * not make the projected row a child for deletion or layout purposes.
 */
export function projectToolEventRows(messages: Message[]): Message[] {
  const persistedEventIds = new Set(messages
    .filter(m => m.role === 'event' || (m.role === 'notification' && m.eventType === 'tool_event'))
    .map(m => m.id));
  const seen = new Set(persistedEventIds);
  const projectedEvents = new Map<string, Message>();
  const rows: Message[] = [];
  for (const message of messages) {
    if (message.role === 'event') {
      rows.push(message);
      continue;
    }
    if (message.role !== 'assistant') {
      rows.push(message);
      continue;
    }
    const retained: ToolCallRecord[] = [];
    for (const call of message.toolCalls || []) {
      const eventId = typeof call.event_id === 'string' ? call.event_id : '';
      const occurred = typeof call.completed_at === 'string' ? new Date(call.completed_at) : null;
      const extra = call.extra_data || {};
      const specialized = call.tool === 'send_voice'
        || call.tool === 'ambient_event_link' || call.tool === 'band_touch'
        || Boolean(extra.lounge_visit || extra.music_card || extra.attachment_kind === 'music'
          || extra.xhs_comment || extra.xhs_post_card);
      if (!eventId.startsWith('tool_event:') || !occurred || Number.isNaN(occurred.getTime()) || specialized) {
        retained.push(call);
        continue;
      }
      const provisional = projectedEvents.get(eventId);
      if (provisional && !persistedEventIds.has(eventId)) {
        provisional.toolCalls = [call];
      } else if (!seen.has(eventId)) {
        seen.add(eventId);
        const row: Message = {
          id: eventId,
          role: 'event',
          eventType: 'tool_event',
          content: '',
          timestamp: occurred,
          eventParentId: message.id,
          toolCalls: [call],
        };
        projectedEvents.set(eventId, row);
        rows.push(row);
      }
    }
    const extracted = retained.length !== (message.toolCalls || []).length;
    const carrier = !extracted
      ? message : { ...message, toolCalls: retained.length ? retained : undefined };
    if (!extracted || carrier.role !== 'assistant' || carrier.content?.trim() || carrier.images?.length
      || carrier.voiceAttachment || carrier.longTextCard || carrier.thinkingChain?.length
      || carrier.reasoning_content || carrier.toolCalls?.length) {
      rows.push(carrier);
    }
  }
  return joinWorkshopActivities(rows.sort((a, b) => a.timestamp.getTime() - b.timestamp.getTime()));
}
