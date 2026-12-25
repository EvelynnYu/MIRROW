import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const at = value => new Date(`2026-11-17T${value}:00+08:00`);
const receipt = (event_id, completed_at = '09:01') => ({
  tool: 'manage_calendar', event_id, completed_at: at(completed_at).toISOString(),
  success: true, status: 'success', description: '记下日子', result: '已记下',
});
const message = (id, calls, time = '09:00') => ({
  id, role: 'assistant', content: '我来办。', timestamp: at(time), toolCalls: calls,
});

test('live receipt projection has one stable event across a repeated visual completion and a later authoritative reload', async () => {
  const server = await createServer({
    configFile: false,
    cacheDir: 'node_modules/.vite-tool-event-projection-tests',
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false }, appType: 'custom',
  });
  try {
    const { projectToolEventRows, replyTimestamp } = await server.ssrLoadModule('/src/lib/chatReceipts.ts');
    const id = 'tool_event:eyes-one';
    const first = receipt(id, '09:01');
    const completed = {...first, result: '三路画面已统一分析'};
    const live = projectToolEventRows([
      message('nl-one', [first]),
      message('nl-two', [completed], '09:02'),
    ]);
    const liveEvents = live.filter(row => row.role === 'event' && row.id === id);
    assert.equal(liveEvents.length, 1);
    assert.equal(liveEvents[0].toolCalls[0].result, '三路画面已统一分析');
    assert.equal(liveEvents[0].eventParentId, 'nl-one');
    assert.deepEqual(live.map(row => row.id), ['nl-one', id, 'nl-two']);

    const livePreview = {...message('preview', [first]), timestamp: replyTimestamp(at('09:00').toISOString())};
    const before = projectToolEventRows([livePreview]);
    const after = projectToolEventRows([
      {...livePreview, toolCalls: undefined, timestamp: new Date(livePreview.timestamp.toISOString())},
      {id, role: 'event', content: '', timestamp: at('09:01'), toolCalls: [first]},
    ]);
    assert.deepEqual(before.map(row => row.id), ['preview', id]);
    assert.deepEqual(after.map(row => row.id), before.map(row => row.id));
    assert.equal(replyTimestamp('invalid').toString() === 'Invalid Date', false);

    const reloaded = projectToolEventRows([
      {...message('nl-one', [completed]), timestamp: at('09:00')},
      {id, role: 'event', eventType: 'tool_event', eventParentId: 'nl-one',
        content: '', timestamp: at('09:01'), toolCalls: [completed]},
    ]);
    assert.equal(reloaded.filter(row => row.role === 'event' && row.id === id).length, 1);
    assert.equal(reloaded.find(row => row.id === id).toolCalls[0].result, '三路画面已统一分析');
  } finally {
    await server.close();
  }
});

test('media messages and pre-existing specialty receipts retain their own presentation path', async () => {
  const server = await createServer({
    configFile: false,
    cacheDir: 'node_modules/.vite-tool-event-projection-tests',
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false }, appType: 'custom',
  });
  try {
    const { projectToolEventRows } = await server.ssrLoadModule('/src/lib/chatReceipts.ts');
    const calendar = receipt('tool_event:calendar');
    const voice = {...receipt('tool_event:voice'), tool: 'send_voice'};
    const music = {...receipt('tool_event:music'), extra_data: {attachment_kind: 'music'}};
    const post = {...receipt('tool_event:post'), extra_data: {xhs_post_card: {title: '帖子'}}};
    const rows = projectToolEventRows([message('media-message', [voice, music, post, calendar])]);
    assert.equal(rows.length, 2);
    assert.equal(rows[0].id, 'media-message');
    assert.deepEqual(rows[0].toolCalls.map(call => call.event_id), ['tool_event:voice', 'tool_event:music', 'tool_event:post']);
    assert.equal(rows[1].id, calendar.event_id);
    assert.equal(rows[1].role, 'event');
  } finally {
    await server.close();
  }
});

test('workshop events collapse per activity and consecutively while preserving public gift cards', async () => {
  const server = await createServer({
    configFile: false,
    cacheDir: 'node_modules/.vite-tool-event-projection-tests',
    optimizeDeps: { noDiscovery: true },
    server: { middlewareMode: true, hmr: false }, appType: 'custom',
  });
  try {
    const { projectToolEventRows } = await server.ssrLoadModule('/src/lib/chatReceipts.ts');
    const ws = (id, time, kind, jobId = '598a4c5d6ba3485bb61c260134c4055f', extra = {}) => ({
      id: `notification:workshop_event:${id}`,
      role: 'event',
      eventType: 'workshop_event',
      content: `工作坊 · ${kind}`,
      timestamp: at(time),
      toolCalls: [{ tool: 'workshop', extra_data: { workshop: { job_id: jobId, title: 'AI 的保密工单', kind, visibility: 'private', ...extra } } }],
    });
    const act = (id, time, desc = '工作坊·处理待办') => ({
      id: `activity_event_${id}`,
      role: 'event',
      eventType: 'wander_activity',
      content: '去工作坊推进工单。',
      timestamp: at(time),
      toolCalls: [{ tool: `🛠️ ${desc}`, description: desc }],
    });

    const todayRows = projectToolEventRows([
      ws('e1', '12:31', 'accepted'),
      ws('e2', '12:34', 'recovery_required'),
      ws('e3', '12:34', 'visit_finished', ''),
      act('a1', '12:35', '工作坊·酝酿新想法'),
      ws('e4', '12:51', 'visit_finished', ''),
      act('a2', '12:52'),
      ws('e5', '12:54', 'plan'),
      ws('e6', '13:08', 'confirmed'),
      ws('e7', '13:14', 'ready'),
      ws('e8', '13:15', 'visit_finished', ''),
      act('a3', '13:15'),
    ]);
    assert.equal(todayRows.length, 1);
    assert.equal(todayRows[0].eventType, 'wander_workshop_activity');
    assert.equal(todayRows[0].notificationMetadata.workshopEvents.length, 8);
    assert.equal(todayRows[0].notificationMetadata.workshopActivities.length, 3);

    const workshopShareRow = {
      id: 'wander_workshop_share_1',
      role: 'assistant',
      content: '给你做了小灯',
      timestamp: at('10:06'),
      toolCalls: [{ tool: 'workshop', extra_data: { workshop: { job_id: 'job1223', kind: 'artifact_shared', visibility: 'public', artifacts: [{ id: 'a', name: 'x.html' }] } } }],
    };
    const shareRows = projectToolEventRows([
      ws('m1', '09:37', 'accepted', 'job1223'),
      ws('m2', '09:40', 'plan', 'job1223'),
      ws('m3', '09:41', 'visit_finished', ''),
      act('ma1', '09:41', '工作坊·酝酿新想法'),
      ws('m4', '09:43', 'visit_finished', ''),
      ws('m5', '09:43', 'plan', 'job1223'),
      act('ma2', '09:44'),
      ws('m6', '09:59', 'confirmed', 'job1223'),
      ws('m7', '10:04', 'ready', 'job1223'),
      ws('m8', '10:05', 'accepted_work', 'job1223', { visibility: 'public' }),
      ws('m9', '10:05', 'published', 'job1223', { visibility: 'public' }),
      workshopShareRow,
      ws('m10', '10:06', 'visit_finished', 'job1223'),
      act('ma3', '10:06'),
    ]);
    assert.equal(shareRows.length, 2);
    assert.equal(shareRows[0].id, 'wander_workshop_share_1');
    assert.equal(shareRows[1].eventType, 'wander_workshop_activity');
    assert.equal(shareRows[1].notificationMetadata.workshopActivities.length, 3);
    assert.equal(shareRows[1].notificationMetadata.workshopEvents.length, 10);

    const interrupted = projectToolEventRows([
      ws('i1', '11:00', 'accepted', 'jobX'),
      act('ia1', '11:01'),
      { id: 'wander_music', role: 'event', eventType: 'wander_activity', content: '听了一首歌', timestamp: at('11:05'), toolCalls: [{ tool: '💭 自己听歌', description: '听歌' }] },
      ws('i2', '11:10', 'plan', 'jobX'),
      act('ia2', '11:11'),
    ]);
    assert.equal(interrupted.length, 3);
    assert.deepEqual(interrupted.map(r => r.eventType), ['wander_workshop_activity', 'wander_activity', 'wander_workshop_activity']);

    const gift = {
      id: 'notification:workshop_event:gift',
      role: 'event',
      eventType: 'workshop_event',
      content: '分享礼物',
      timestamp: at('14:03'),
      toolCalls: [{ tool: 'workshop', extra_data: { workshop: { job_id: 'job2', title: '小灯', kind: 'artifact_shared', visibility: 'public', artifacts: [{ id: 'art1', name: 'index.html' }] } } }],
    };
    const standalone = projectToolEventRows([
      ws('s1', '14:00', 'accepted', 'job2'),
      ws('s2', '14:01', 'plan', 'job2'),
      ws('s3', '14:02', 'confirmed', 'job2'),
      gift,
    ]);
    assert.equal(standalone.length, 2);
    assert.equal(standalone[0].notificationMetadata.workshopGroup.length, 3);
    assert.equal(standalone[1].id, gift.id);
  } finally {
    await server.close();
  }
});
