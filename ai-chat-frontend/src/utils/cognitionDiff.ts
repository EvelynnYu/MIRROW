export type DiffSegment = {
  kind: 'equal' | 'del' | 'ins';
  text: string;
};

export type DiffParagraph = {
  kind: 'equal' | 'del' | 'ins' | 'modified';
  segments: DiffSegment[];
};

export type CognitionDiffResult = {
  paragraphs: DiffParagraph[];
  addedChars: number;
  removedChars: number;
  identical: boolean;
};

export type UpdateMeta = {
  sourceTag: string;
  isSelfReflection: boolean;
  reasonText: string;
};

export type UpdateMetaInput = {
  source_kind?: string;
  manual_action?: string;
  reason?: string;
  proposal?: { domain?: string };
  plan?: { operation?: string };
};

const INLINE_DP_CELL_LIMIT = 250_000;
const PARAGRAPH_DP_CELL_LIMIT = 160_000;

function normalizeText(value: string): string {
  return String(value || '').replace(/\r\n?/g, '\n').trim();
}

function splitParagraphs(text: string): string[] {
  if (!text) return [];
  return text
    .split(/\n+/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function visibleCharCount(text: string): number {
  return text.replace(/\s+/g, '').length;
}

function tokenizeInline(text: string): string[] {
  return text.match(/[A-Za-z0-9_]+|[\s\S]/gu) ?? [];
}

function splitClauses(text: string): string[] {
  return (
    text.match(/[^。！？；，、.!?;,\n]*[。！？；，、.!?;,\n]+|[^。！？；，、.!?;,\n]+/g) ??
    (text ? [text] : [])
  );
}

function lcsMatchIndices(a: string[], b: string[]): Array<[number, number]> {
  const m = a.length;
  const n = b.length;
  if (!m || !n) return [];
  const cols = n + 1;
  const dp = new Int32Array((m + 1) * cols);

  for (let i = m - 1; i >= 0; i--) {
    const row = i * cols;
    const nextRow = (i + 1) * cols;
    for (let j = n - 1; j >= 0; j--) {
      if (a[i] === b[j]) {
        dp[row + j] = dp[nextRow + j + 1] + 1;
      } else {
        const down = dp[nextRow + j];
        const right = dp[row + j + 1];
        dp[row + j] = down >= right ? down : right;
      }
    }
  }

  const matches: Array<[number, number]> = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      matches.push([i, j]);
      i++;
      j++;
    } else if (dp[(i + 1) * cols + j] >= dp[i * cols + (j + 1)]) {
      i++;
    } else {
      j++;
    }
  }
  return matches;
}

function pushSegment(segments: DiffSegment[], kind: DiffSegment['kind'], text: string): void {
  if (!text) return;
  const prev = segments[segments.length - 1];
  if (prev && prev.kind === kind) {
    prev.text += text;
  } else {
    segments.push({ kind, text });
  }
}

function diffInlinePair(beforePara: string, afterPara: string): {
  segments: DiffSegment[];
  addedChars: number;
  removedChars: number;
} {
  const baseA = tokenizeInline(beforePara);
  const baseB = tokenizeInline(afterPara);

  let prefixLen = 0;
  const minLen = Math.min(baseA.length, baseB.length);
  while (prefixLen < minLen && baseA[prefixLen] === baseB[prefixLen]) {
    prefixLen++;
  }

  let suffixLen = 0;
  while (
    suffixLen < minLen - prefixLen &&
    baseA[baseA.length - 1 - suffixLen] === baseB[baseB.length - 1 - suffixLen]
  ) {
    suffixLen++;
  }

  const prefixText = baseA.slice(0, prefixLen).join('');
  const suffixText = suffixLen ? baseA.slice(baseA.length - suffixLen).join('') : '';
  const midA = baseA.slice(prefixLen, baseA.length - suffixLen);
  const midB = baseB.slice(prefixLen, baseB.length - suffixLen);

  let tokensA = midA;
  let tokensB = midB;
  if (tokensA.length * tokensB.length > INLINE_DP_CELL_LIMIT) {
    tokensA = splitClauses(midA.join(''));
    tokensB = splitClauses(midB.join(''));
    if (tokensA.length * tokensB.length > INLINE_DP_CELL_LIMIT) {
      const segments: DiffSegment[] = [];
      let removedChars = 0;
      let addedChars = 0;
      if (prefixText) pushSegment(segments, 'equal', prefixText);
      const delText = midA.join('');
      const insText = midB.join('');
      if (delText) {
        pushSegment(segments, 'del', delText);
        removedChars += visibleCharCount(delText);
      }
      if (insText) {
        pushSegment(segments, 'ins', insText);
        addedChars += visibleCharCount(insText);
      }
      if (suffixText) pushSegment(segments, 'equal', suffixText);
      return { segments, addedChars, removedChars };
    }
  }

  const segments: DiffSegment[] = [];
  if (prefixText) pushSegment(segments, 'equal', prefixText);

  const matches = lcsMatchIndices(tokensA, tokensB);
  let cursorA = 0;
  let cursorB = 0;
  let removedChars = 0;
  let addedChars = 0;

  for (const [mi, mj] of matches) {
    if (mi > cursorA) {
      const delText = tokensA.slice(cursorA, mi).join('');
      pushSegment(segments, 'del', delText);
      removedChars += visibleCharCount(delText);
    }
    if (mj > cursorB) {
      const insText = tokensB.slice(cursorB, mj).join('');
      pushSegment(segments, 'ins', insText);
      addedChars += visibleCharCount(insText);
    }
    pushSegment(segments, 'equal', tokensA[mi]);
    cursorA = mi + 1;
    cursorB = mj + 1;
  }

  if (cursorA < tokensA.length) {
    const delText = tokensA.slice(cursorA).join('');
    pushSegment(segments, 'del', delText);
    removedChars += visibleCharCount(delText);
  }
  if (cursorB < tokensB.length) {
    const insText = tokensB.slice(cursorB).join('');
    pushSegment(segments, 'ins', insText);
    addedChars += visibleCharCount(insText);
  }
  if (suffixText) pushSegment(segments, 'equal', suffixText);

  return { segments, addedChars, removedChars };
}

export function diffCognitionText(before: string, after: string): CognitionDiffResult {
  const normBefore = normalizeText(before);
  const normAfter = normalizeText(after);

  if (normBefore === normAfter) {
    const paras = splitParagraphs(normAfter);
    return {
      paragraphs: paras.map((p) => ({ kind: 'equal', segments: [{ kind: 'equal', text: p }] })),
      addedChars: 0,
      removedChars: 0,
      identical: true,
    };
  }

  const parasBefore = splitParagraphs(normBefore);
  const parasAfter = splitParagraphs(normAfter);

  if (!parasBefore.length) {
    const paragraphs: DiffParagraph[] = parasAfter.map((p) => ({
      kind: 'ins',
      segments: [{ kind: 'ins', text: p }],
    }));
    return {
      paragraphs,
      addedChars: parasAfter.reduce((sum, p) => sum + visibleCharCount(p), 0),
      removedChars: 0,
      identical: false,
    };
  }

  if (!parasAfter.length) {
    const paragraphs: DiffParagraph[] = parasBefore.map((p) => ({
      kind: 'del',
      segments: [{ kind: 'del', text: p }],
    }));
    return {
      paragraphs,
      addedChars: 0,
      removedChars: parasBefore.reduce((sum, p) => sum + visibleCharCount(p), 0),
      identical: false,
    };
  }

  const matches =
    parasBefore.length * parasAfter.length <= PARAGRAPH_DP_CELL_LIMIT
      ? lcsMatchIndices(parasBefore, parasAfter)
      : [];

  const paragraphs: DiffParagraph[] = [];
  let addedChars = 0;
  let removedChars = 0;

  const flushGap = (delSlice: string[], insSlice: string[]) => {
    const pairCount = Math.min(delSlice.length, insSlice.length);
    for (let k = 0; k < pairCount; k++) {
      const inline = diffInlinePair(delSlice[k], insSlice[k]);
      paragraphs.push({ kind: 'modified', segments: inline.segments });
      addedChars += inline.addedChars;
      removedChars += inline.removedChars;
    }
    for (let k = pairCount; k < delSlice.length; k++) {
      const p = delSlice[k];
      paragraphs.push({ kind: 'del', segments: [{ kind: 'del', text: p }] });
      removedChars += visibleCharCount(p);
    }
    for (let k = pairCount; k < insSlice.length; k++) {
      const p = insSlice[k];
      paragraphs.push({ kind: 'ins', segments: [{ kind: 'ins', text: p }], });
      addedChars += visibleCharCount(p);
    }
  };

  let curA = 0;
  let curB = 0;
  for (const [mi, mj] of matches) {
    if (mi > curA || mj > curB) {
      flushGap(parasBefore.slice(curA, mi), parasAfter.slice(curB, mj));
    }
    paragraphs.push({ kind: 'equal', segments: [{ kind: 'equal', text: parasBefore[mi] }] });
    curA = mi + 1;
    curB = mj + 1;
  }

  if (curA < parasBefore.length || curB < parasAfter.length) {
    flushGap(parasBefore.slice(curA), parasAfter.slice(curB));
  }

  return {
    paragraphs,
    addedChars,
    removedChars,
    identical: false,
  };
}

export function formatUpdateMeta(item: UpdateMetaInput): UpdateMeta {
  const sourceKind = String(item.source_kind || '').trim();
  const manualAction = String(item.manual_action || '').trim();
  const op = String(item.plan?.operation || '').trim();
  const rawReason = String(item.reason || '').trim();
  const domain = String(item.proposal?.domain || '').trim();

  let sourceTag = '认知整理';
  let isSelfReflection = false;

  if (sourceKind === 'self_reflection') {
    isSelfReflection = true;
    if (op === 'revise') sourceTag = '漫想自省 · 修订';
    else if (op === 'merge') sourceTag = '漫想自省 · 合并';
    else if (op === 'split') sourceTag = '漫想自省 · 拆分';
    else if (op === 'delete' || manualAction === 'delete') sourceTag = '漫想自省 · 归档';
    else sourceTag = '漫想自省';
  } else if (sourceKind === 'manual' || manualAction === 'edit') {
    sourceTag = '手动编辑';
  } else if (manualAction === 'delete') {
    sourceTag = '手动删除';
  } else if (sourceKind === 'interest_daily') {
    sourceTag = '日结 · 兴趣';
  } else if (sourceKind === 'music') {
    sourceTag = '听歌整理';
  } else if (sourceKind === 'private_chat') {
    sourceTag = '日结消化';
  } else if (sourceKind === 'wander_candidates') {
    sourceTag = '旧漫想候选';
  } else if (rawReason.startsWith('AI 三书单次消化') || rawReason.startsWith('AI 四书单次消化')) {
    sourceTag = '认知日结';
  } else if (rawReason.includes('存量整理')) {
    sourceTag = '存量整理';
  } else if (domain === 'world') {
    sourceTag = '世界书演变';
  }

  const cleaned = rawReason
    .replace(/^(?:AI\s*)?漫想自省(?:revise|merge|split|archive|delete|归档|修订|合并|拆分)?[：:]\s*/i, '')
    .trim();

  const boilerplate =
    !cleaned ||
    cleaned === 'AI 自主更新' ||
    cleaned === 'AI 三书单次消化；已检查格式、目标与版本' ||
    cleaned === 'AI 三书单次消化';

  return {
    sourceTag,
    isSelfReflection,
    reasonText: boilerplate ? '' : cleaned,
  };
}
