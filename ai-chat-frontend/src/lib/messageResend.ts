import {getApiBase} from '../config';
import type {Message} from '../types';

export class ResendRequestError extends Error {
  readonly unconfirmed: boolean;
  constructor(message: string, unconfirmed = false) { super(message); this.unconfirmed = unconfirmed; }
}

export type ResendReceipt = {
  accepted: true;
  operation_id?: string;
  message: Omit<Message, 'timestamp' | 'role'> & {role: 'user'; timestamp: string};
  deleted_message_ids: string[];
  affected_event_types: string[];
};

export type RegenerationReceipt = ResendReceipt & {operation_id: string};

function validatedReceipt(body: ResendReceipt, sourceId: string, content: string | undefined, replacementId: string, regeneration = false) {
  if (body?.accepted !== true || body.message?.id !== (regeneration ? sourceId : replacementId)
    || (regeneration && body.operation_id !== replacementId) || body.message.role !== 'user'
    || typeof body.message.content !== 'string' || (content !== undefined && body.message.content !== (regeneration ? content : content.trim()))
    || !Number.isFinite(Date.parse(body.message.timestamp))
    || !Array.isArray(body.deleted_message_ids) || body.deleted_message_ids.includes(sourceId) === regeneration) {
    throw new ResendRequestError('重发结果暂未确认，请重试确认；编辑稿已保留', true);
  }
  return body;
}

export async function recoverResendReceipt(sessionId: string, sourceId: string, content: string | undefined, replacementId: string, regeneration = false) {
  const url = getApiBase() + '/api/messages/resend/receipt?session_id=' + encodeURIComponent(sessionId)
    + '&source_id=' + encodeURIComponent(sourceId) + '&replacement_id=' + encodeURIComponent(replacementId) + (regeneration ? '&regeneration=true' : '');
  for (let attempt = 0; attempt < 3; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 4000);
    try {
      const response = await fetch(url, {signal: controller.signal, cache: 'no-store'});
      if (!response.ok) return;
      const body = await response.json();
      if (body.accepted) return validatedReceipt(body, sourceId, content, replacementId, regeneration);
      if (!body.pending || attempt === 2) return;
    } catch {
      return;
    } finally { clearTimeout(timer); }
    await new Promise(resolve => setTimeout(resolve, 1500));
  }
}

/** Submit the edit once. A lost response may only trigger a read of that receipt. */
export async function requestMessageResend(sessionId: string, sourceId: string, content: string, replacementId: string): Promise<ResendReceipt> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(`${getApiBase()}/api/messages/resend`, {
      method: 'POST', signal: controller.signal, headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({session_id: sessionId, user_message_id: sourceId, replacement_message_id: replacementId, content}),
    });
    const body = await response.json();
    if (!response.ok) throw new ResendRequestError(typeof body.detail === 'string' ? body.detail : '重发未完成，编辑稿已保留', response.status >= 500);
    return validatedReceipt(body, sourceId, content, replacementId);
  } catch (error) {
    if (!(error instanceof ResendRequestError) || error.unconfirmed) {
      const recovered = await recoverResendReceipt(sessionId, sourceId, content, replacementId);
      if (recovered) return recovered;
    }
    if (error instanceof ResendRequestError) throw error;
    throw new ResendRequestError('连接中断或等待超时，请重试确认；编辑稿已保留', true);
  } finally { clearTimeout(timer); }
}

export async function requestReplyRegeneration(sessionId: string, sourceId: string, content: string, operationId: string, tailMessageId: string): Promise<RegenerationReceipt> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30000);
  try {
    const response = await fetch(`${getApiBase()}/api/messages/regenerate`, {
      method: 'POST', signal: controller.signal, headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({session_id: sessionId, user_message_id: sourceId, content, operation_id: operationId, tail_message_id: tailMessageId}),
    });
    const body = await response.json();
    if (!response.ok) throw new ResendRequestError(typeof body.detail === 'string' ? body.detail : '重新生成未完成', response.status >= 500);
    return validatedReceipt(body, sourceId, content, operationId, true) as RegenerationReceipt;
  } catch (error) {
    if (!(error instanceof ResendRequestError) || error.unconfirmed) {
      const recovered = await recoverResendReceipt(sessionId, sourceId, content, operationId, true);
      if (recovered) return recovered as RegenerationReceipt;
    }
    if (error instanceof ResendRequestError) throw error;
    throw new ResendRequestError('尚未收到重新生成的确认，可用同一次操作再确认', true);
  } finally { clearTimeout(timer); }
}
