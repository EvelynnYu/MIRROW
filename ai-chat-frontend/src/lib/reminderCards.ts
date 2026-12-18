/** Display-only compatibility for old reminder cards. Stored history stays intact. */
type ReminderMessage = {
  id: string;
  content: string;
  timestamp?: Date | string;
  toolCalls?: unknown;
  tool_calls?: unknown;
};

const oldDecisionFooter = '仅结束这一次提醒，重复日程保留；这不是手机已响铃或被按掉的回执。';
const oldAlarmFooter = '这是手机回传的操作事实；按掉不等于完成任务，也不等于拒绝回应。';

function dateParts(value: Date | string | undefined): Record<string, string> | null {
  if (!value) return null;
  let date: Date;
  if (typeof value === 'string') {
    let raw = value.trim().replace(' ', 'T');
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) raw += 'T00:00:00';
    // Legacy naive timestamps were written in MIRROW's Shanghai local time.
    if (!/(Z|[+-]\d{2}:?\d{2})$/i.test(raw)) raw += '+08:00';
    raw = raw.replace(/(\.\d{3})\d+/, '$1');
    date = new Date(raw);
  } else {
    date = value;
  }
  if (!Number.isFinite(date.getTime())) return null;
  return Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: 'numeric', day: 'numeric',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).formatToParts(date).map(part => [part.type, part.value]));
}

export function reminderTime(value: Date | string | undefined): string {
  const p = dateParts(value);
  return p ? `${Number(p.month)}/${Number(p.day)} ${p.hour}:${p.minute}` : '未记录';
}

function reminderDate(value: string): string {
  const p = dateParts(value);
  return p ? `${p.year}.${Number(p.month)}.${Number(p.day)}` : '未记录';
}

function decisionMetadata(message: ReminderMessage): Record<string, unknown> {
  let calls = message.toolCalls || message.tool_calls;
  if (typeof calls === 'string') {
    try { calls = JSON.parse(calls); } catch { return {}; }
  }
  if (!Array.isArray(calls)) return {};
  for (const call of calls) {
    const data = call?.extra_data?.reminder_decision;
    if (data && typeof data === 'object' && !Array.isArray(data)) return data;
  }
  return {};
}

export function reminderCard(message: ReminderMessage): { title: string; details: string[] } {
  const [originalTitle = '', ...body] = message.content.split('\n');
  let title = originalTitle;
  const details = body.filter(line => line !== oldDecisionFooter && line !== oldAlarmFooter);
  const metadata = decisionMetadata(message);
  if (metadata.schema_version === 2) return { title, details };

  // Only decode our exact historical event identity, never infer a round from prose.
  const match = message.id.match(/^notification:reminder_decision:[^:]+:decision:(\d+)$/);
  if (match && title.includes('本次提醒')) {
    const number = Number(match[1]) + 1;
    const label = number <= 10 ? '一二三四五六七八九十'[number - 1] : String(number);
    title = title.replace('本次提醒', `第${label}次提醒${number > 1 ? '（复看）' : ''}`);
  }
  const oldTimeIndex = details.findIndex(line => line.startsWith('任务创建：'));
  if (oldTimeIndex !== -1) {
    const oldTime = details[oldTimeIndex];
    const created = String(metadata.task_created_at || oldTime.match(/^任务创建：(.+?)；/)?.[1] || '').trim();
    // Old cards only froze the first trigger, not the later review's start.
    // The event timestamp proves when the decision was recorded, so label it accordingly.
    const setting = created && created !== '未记录' ? `（设置于${reminderDate(created)}）` : '';
    details.splice(oldTimeIndex, 1);
    details.unshift(`处理时间：${reminderTime(message.timestamp)}${setting}`);
  }
  return { title, details: details.map(line => line.replace(
    /^(按掉时间：|回复预留至：)(\d{4}-\d{2}-\d{2}[T ][\d:.]+(?:Z|[+-]\d{2}:\d{2})?)/,
    (_whole, prefix: string, timestamp: string) => prefix + reminderTime(timestamp),
  )) };
}
