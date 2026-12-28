import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';

const nodeRequire = createRequire(import.meta.url);

function loadTsx(file, mocks) {
  const source = readFileSync(resolve(file), 'utf8');
  const code = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const mod = { exports: {} };
  const customRequire = id => (id in mocks ? mocks[id] : nodeRequire(id));
  new Function('exports', 'module', 'require', code)(mod.exports, mod, customRequire);
  return mod.exports;
}

const { WorkshopEventGroupCard } = loadTsx('src/components/WorkshopEventCard.tsx', {
  '../workshop/WorkshopGiftCard': { default: () => null },
  '../workshop/WorkshopBudget': { BudgetStatus: () => null },
  '../theme/MirrorIcon': { EventGlyph: () => React.createElement('span', { className: 'mock-glyph' }) },
});

test('WorkshopEventGroupCard uses workshop-event-steps class without inline fontSize', () => {
  const html = renderToStaticMarkup(
    React.createElement(WorkshopEventGroupCard, {
      compact: true,
      onOpen: () => {},
      activities: [
        {
          id: 'act-1',
          label: '工作坊·酝酿新想法',
          timestamp: '2026-12-25 12:46',
          reflection: '本轮感想摘要。',
        },
        {
          id: 'act-2',
          label: '工作坊·处理待办',
          timestamp: '2026-12-25 13:03',
          reflection: '第二轮感想摘要。',
        },
      ],
      cards: [
        {
          job_id: 'job-pub',
          title: '重庆雨夜小猫凭证',
          kind: 'ready',
          visibility: 'public',
          timestamp: '2026-12-25T12:44:12',
          revision: 1,
          summary: '交付已就绪',
        },
      ],
    }),
  );

  assert.ok(html.includes('class="workshop-event-steps"'));
  assert.ok(!html.includes('font-size:0.9em'));
  assert.ok(!html.includes('fontSize'));
  assert.ok(html.includes('class="workshop-event-action"'));
  assert.ok(html.includes('查看工单房间与当前进度'));
});

test('private WorkshopEventGroupCard hides action button behind privacy note', () => {
  const html = renderToStaticMarkup(
    React.createElement(WorkshopEventGroupCard, {
      compact: true,
      onOpen: () => {},
      cards: [
        {
          job_id: 'job-priv',
          title: 'AI 的保密工单',
          kind: 'ready',
          visibility: 'private',
          timestamp: '2026-12-25T12:44:12',
          revision: 1,
        },
      ],
    }),
  );

  assert.ok(html.includes('class="workshop-event-steps"'));
  assert.ok(html.includes('🔒 内容由 AI 保密，公开后可查看。'));
  assert.ok(!html.includes('class="workshop-event-action"'));
});

test('WorkshopEventGroupCard hides reflections for private cards or redacted activities', () => {
  const withMixedVisitCard = renderToStaticMarkup(
    React.createElement(WorkshopEventGroupCard, {
      compact: true,
      onOpen: () => {},
      activities: [
        {
          id: 'act-priv',
          label: '工作坊·继续未完成工单',
          timestamp: '2026-12-27 09:30',
          privateRedacted: true,
          reflection: '不应该展示的保密内容',
        },
      ],
      cards: [
        {
          job_id: '',
          title: 'AI 的工作坊来访',
          kind: 'visit_finished',
          timestamp: '2026-12-27T09:29:35',
          summary: '这次工作坊合作已暂停：工具或回应通路未完成。工单与现场保留。',
        },
      ],
    }),
  );

  assert.ok(!withMixedVisitCard.includes('不应该展示的保密内容'));
  assert.ok(withMixedVisitCard.includes('🔒 内容由 AI 保密，公开后可查看。'));
  assert.ok(!withMixedVisitCard.includes('class="workshop-event-action"'));

  const standaloneRedacted = renderToStaticMarkup(
    React.createElement(WorkshopEventGroupCard, {
      compact: true,
      onOpen: () => {},
      activities: [
        {
          id: 'act-priv-2',
          label: '工作坊·酝酿新想法',
          privateRedacted: true,
          reflection: '也不该展示',
        },
      ],
      cards: [],
    }),
  );
  assert.ok(!standaloneRedacted.includes('也不该展示'));
  assert.ok(standaloneRedacted.includes('🔒 内容由 AI 保密，公开后可查看。'));
});
