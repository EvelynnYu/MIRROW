import { useMemo } from 'react';
import { diffCognitionText } from '../utils/cognitionDiff';

export default function CognitionDiffView({ before, after }: { before: string; after: string }) {
  const diff = useMemo(() => diffCognitionText(before, after), [before, after]);
  const hasBefore = !!before.trim();
  const hasAfter = !!after.trim();

  let statusLabel: 'identical' | 'new' | 'removed' | 'changed' = 'changed';
  if (diff.identical) statusLabel = 'identical';
  else if (!hasBefore && hasAfter) statusLabel = 'new';
  else if (hasBefore && !hasAfter) statusLabel = 'removed';

  return (
    <div className="cognition-diff-view">
      <div className="cognition-diff-stats" role="status">
        {statusLabel === 'identical' && <span>正文无文字变化（仅更新分类、标题或元信息）</span>}
        {statusLabel === 'new' && <span className="diff-stat-ins">新增条目 · +{diff.addedChars} 字</span>}
        {statusLabel === 'removed' && <span className="diff-stat-del">已归档 / 移除 · −{diff.removedChars} 字</span>}
        {statusLabel === 'changed' && (
          diff.addedChars === 0 && diff.removedChars === 0 ? (
            <span>仅调整段落或空格格式</span>
          ) : (
            <>
              <span className="diff-stat-del">−{diff.removedChars} 字</span>
              <span className="diff-stat-ins">+{diff.addedChars} 字</span>
            </>
          )
        )}
      </div>

      <div className="cognition-diff-body">
        {diff.paragraphs.map((para, pIdx) => (
          <p className={`cognition-diff-para is-${para.kind}`} key={pIdx}>
            {para.segments.map((seg, sIdx) => {
              if (seg.kind === 'del') {
                return (
                  <del className="cognition-diff-del" key={sIdx}>
                    {seg.text}
                  </del>
                );
              }
              if (seg.kind === 'ins') {
                return (
                  <ins className="cognition-diff-ins" key={sIdx}>
                    {seg.text}
                  </ins>
                );
              }
              return <span key={sIdx}>{seg.text}</span>;
            })}
          </p>
        ))}
      </div>
    </div>
  );
}
