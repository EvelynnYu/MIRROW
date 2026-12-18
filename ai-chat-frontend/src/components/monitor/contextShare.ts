import type { ContextMessage, Inspection, ProviderUsage } from './contextTypes';

const PRIVATE_INGREDIENTS = new Set([
  'persona',
  'persona_anchor',
  'active_evolutions',
  'cognitive_core',
  'other_core',
  'other_details',
  'cognition_brief',
  'self_book',
  'self_awareness',
  'yesterday',
  'yesterday_related',
  'day_before_diary',
  'gap_diaries',
  'conversation_messages',
  'push_conversation_history',
  'memories',
  'open_loops',
  'emotion_self',
  'emotion_resonance',
  'today_timeline',
  'ledger',
  'weather',
  'push_current_state',
  'wander_runtime',
  'music_cochlea',
  'voice_cochlea',
  'social_feed_reminder',
  'world_book',
]);

const CONTRACT_MARKER = '【MIRROW 本轮任务与输出合同';

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback for non-HTTPS LAN access or restricted clipboard permissions.
    }
  }
  if (typeof document === 'undefined') return false;
  const textarea = document.createElement('textarea');
  textarea.value = text;
  textarea.setAttribute('readonly', 'true');
  textarea.style.position = 'fixed';
  textarea.style.left = '-9999px';
  textarea.style.top = '0';
  textarea.style.opacity = '0';
  document.body.appendChild(textarea);
  try {
    textarea.focus();
    textarea.select();
    textarea.setSelectionRange(0, text.length);
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    document.body.removeChild(textarea);
  }
}

export function formatCacheHitRate(usage?: ProviderUsage | null): string {
  if (!usage?.available) return '—';
  const hit = usage.cache_hit_tokens;
  const prompt = usage.prompt_tokens;
  if (typeof hit !== 'number') return '—';
  if (typeof prompt === 'number' && prompt > 0) {
    const pct = Math.round((hit / prompt) * 100);
    return `${hit.toLocaleString()} (${pct}%)`;
  }
  return hit.toLocaleString();
}

export function formatUsageBrief(usage?: ProviderUsage | null): string {
  if (!usage?.available) return '未返回实际 Token';
  const parts: string[] = [];
  if (typeof usage.prompt_tokens === 'number') {
    parts.push(`输入 ${usage.prompt_tokens.toLocaleString()}`);
  }
  if (typeof usage.cache_hit_tokens === 'number' && usage.cache_hit_tokens > 0) {
    parts.push(`命中 ${formatCacheHitRate(usage)}`);
  }
  if (typeof usage.completion_tokens === 'number') {
    parts.push(`输出 ${usage.completion_tokens.toLocaleString()}`);
  }
  if (parts.length === 0 && typeof usage.total_tokens === 'number') {
    parts.push(`总计 ${usage.total_tokens.toLocaleString()}`);
  }
  return parts.length ? parts.join(' · ') : '已返回空用量';
}

function contentToString(content: unknown): string {
  return typeof content === 'string' ? content : JSON.stringify(content, null, 2) ?? '';
}

export function formatMessagesPlainText(messages: ContextMessage[]): string {
  return messages
    .map((message, index) => {
      const sectionTag = message.section ? ` · ${message.section}` : '';
      return `=== #${index + 1} [${message.role}]${sectionTag} ===\n${contentToString(message.content)}`;
    })
    .join('\n\n');
}

function maskResidualSecrets(text: string): string {
  return text
    .replace(/\bBearer\s+\S+/gi, '[凭据已隐藏]')
    .replace(/\bsk-[A-Za-z0-9_-]{6,}/g, '[凭据已隐藏]')
    .replace(/(?:https?|wss?):\/\/[^\s<>"'\])]+/gi, '[地址已隐藏]')
    .replace(/\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b/g, '[地址已隐藏]');
}

export function sanitizeMessagesForShare(
  messages: ContextMessage[],
  snapshot: Inspection,
  asJson: boolean,
): string {
  const privateSections = (snapshot.sections || []).filter(
    section => PRIVATE_INGREDIENTS.has(section.ingredient) && typeof section.text === 'string' && section.text.trim().length > 0,
  );
  const sectionByIngredient = new Map(
    (snapshot.sections || []).map(section => [section.ingredient, section]),
  );

  const sanitized = messages.map(message => {
    const raw = contentToString(message.content);
    let masked = raw;

    if (message.role === 'user' || message.role === 'assistant') {
      const markerIdx = raw.indexOf(CONTRACT_MARKER);
      if (markerIdx >= 0) {
        const prefix = markerIdx > 0 ? `[已脱敏：前置材料（原 ${markerIdx} 字符）]\n\n` : '';
        masked = prefix + raw.slice(markerIdx);
      } else {
        masked = `[已脱敏：${message.role} 消息（原 ${raw.length} 字符）]`;
      }
    } else {
      let replacedAny = false;
      for (const sec of privateSections) {
        if (sec.text && masked.includes(sec.text)) {
          const placeholder = `[已脱敏：${sec.name}（${sec.ingredient}，原 ${sec.text.length} 字符）]`;
          masked = masked.split(sec.text).join(placeholder);
          replacedAny = true;
        }
      }
      if (!replacedAny && message.section && PRIVATE_INGREDIENTS.has(message.section)) {
        const meta = sectionByIngredient.get(message.section);
        const label = meta?.name || message.section;
        masked = `[已脱敏：${label}（${message.section}，原 ${raw.length} 字符）]`;
      }
    }

    masked = maskResidualSecrets(masked);
    const next: ContextMessage = { ...message, content: masked };
    if (typeof next.reasoning_content === 'string' && next.reasoning_content.length > 0) {
      next.reasoning_content = `[已脱敏：reasoning_content（原 ${next.reasoning_content.length} 字符）]`;
    }
    return next;
  });

  if (asJson) {
    const stripped = sanitized.map(message =>
      Object.fromEntries(Object.entries(message).filter(([key]) => !['section', 'layer'].includes(key))),
    );
    return JSON.stringify(stripped, null, 2);
  }
  return formatMessagesPlainText(sanitized);
}
