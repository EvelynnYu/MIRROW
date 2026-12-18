import { stripWikilinks } from '../utils';
import { useLedger } from '../hooks/useLedger';
import type { LedgerEntry } from '../hooks/useLedger';

const TYPE_LABELS: Record<string, string> = {
  promise_broken: '💔 答应没做到', hidden_truth: '🫣 隐瞒被识破',
  serious_flirt: '💋 正经场合撩', wander_check: '📌 漫游核查',
};
const statusLabel = (entry: LedgerEntry) => ({
  active: '未销账', settled: '已销账', dormant: '旧移出记录', archived: '旧归档',
})[entry.status];

function LedgerPanel({ onClose }: { onClose: () => void }) {
  const l = useLedger();
  const types = [...new Set([...Object.keys(TYPE_LABELS), ...l.ledgerTypes, ...l.ledgerEntries.map(e => e.debt_type)])];
  return (
    <>
      <div className="ledger-overlay" onClick={onClose}>
        <div className="ledger-modal" onClick={e => e.stopPropagation()}>
          <div className="ledger-title">
            <span>📒 记账本</span>
            <button className="ledger-close-btn" onClick={onClose}>✕</button>
          </div>
          <div style={{ display: 'flex', gap: 8, marginBottom: 12, flexWrap: 'wrap' }}>
            <button aria-pressed={l.ledgerView === 'active'} disabled={l.busy} onClick={() => l.changeView('active')}>还记着</button>
            <button aria-pressed={l.ledgerView === 'history'} disabled={l.busy} onClick={() => l.changeView('history')}>历史</button>
            <select aria-label="账目类型" value={l.ledgerFilter} disabled={l.busy} onChange={e => l.changeFilter(e.target.value)}>
              <option value="">全部类型</option>
              {types.map(t => <option key={t} value={t}>{TYPE_LABELS[t] || t}</option>)}
            </select>
            <button disabled={l.busy || l.loading} onClick={() => void l.fetchLedger()}>刷新</button>
          </div>
          {l.error && <div role="alert" style={{ color: '#d55', marginBottom: 8 }}>{l.error}</div>}
          {l.loading ? <div className="ledger-empty">加载中…</div> : l.ledgerEntries.length === 0 ? (
            <div className="ledger-empty">{l.ledgerView === 'active' ? '暂无未销账' : '暂无历史记录'}</div>
          ) : (
            <div className="ledger-list">
              {l.ledgerEntries.map(e => (
                <div key={e.id} className={`ledger-item${e.comment ? ' disputed' : ''}`}>
                  <span className="ledger-type-label" title={TYPE_LABELS[e.debt_type] || e.debt_type}>{TYPE_LABELS[e.debt_type]?.split(' ')[0] || '📌'}</span>
                  <span className="ledger-content" title={e.content}>{e.content}</span>
                  <span className="ledger-date">{e.created.slice(0, 10)}</span>
                  {e.status !== 'active' && <span style={{ fontSize: '.75em' }}>{statusLabel(e)}</span>}
                  <button className="ledger-detail-btn" title="详情" onClick={() => void l.fetchDetail(e.id)}>🔍</button>
                  {e.status === 'active' && <>
                    <button title="销账" disabled={l.busy} onClick={() => { l.setSettlingEntry(e.id); l.setSettlementNote(''); l.setDisputingEntry(null); }}>✅</button>
                    <button title="备注 / 争议" disabled={l.busy} onClick={() => { l.setDisputingEntry(e.id); l.setDisputeComment(e.comment || ''); l.setSettlingEntry(null); }}>⚠️</button>
                  </>}
                  <button className="ledger-del-btn" title="删除" disabled={l.busy} onClick={() => void l.handleDeleteLedger(e.id)}>✕</button>
                  {e.comment && <div className="ledger-comment">人类伙伴：{e.comment}</div>}
                  {e.settlement_note && <div style={{ width: '100%', fontSize: '.85em', color: 'var(--text-secondary)' }}>销账：{e.settlement_note}</div>}
                  {l.disputingEntry === e.id && (
                    <div className="ledger-dispute-input" style={{ width: '100%', marginTop: 4 }}>
                      <input aria-label="账目备注" value={l.disputeComment} onChange={v => l.setDisputeComment(v.target.value)} maxLength={50} placeholder="备注（≤50字）" />
                      <button disabled={l.busy} onClick={() => void l.handleDisputeLedger(e.id)}>保存</button>
                      <button disabled={l.busy} onClick={() => l.setDisputingEntry(null)}>取消</button>
                    </div>
                  )}
                  {l.settlingEntry === e.id && (
                    <div style={{ width: '100%', marginTop: 4 }}>
                      <input aria-label="销账备注" value={l.settlementNote} onChange={v => l.setSettlementNote(v.target.value)} maxLength={200} placeholder="留句话吧，也可以直接划掉" style={{ width: '100%', boxSizing: 'border-box' }} />
                      <button disabled={l.busy} onClick={() => void l.handleSettleLedger(e.id)}>划掉这笔</button>
                      <button disabled={l.busy} onClick={() => l.setSettlingEntry(null)}>取消</button>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
          {l.ledgerTotal > l.LEDGER_PAGE_SIZE && (
            <div className="ledger-pagination">
              <button disabled={l.ledgerPage === 0 || l.busy || l.loading} onClick={() => l.setLedgerPage(l.ledgerPage - 1)}>‹ 上一页</button>
              <span>{l.ledgerPage + 1} / {Math.ceil(l.ledgerTotal / l.LEDGER_PAGE_SIZE)}</span>
              <button disabled={(l.ledgerPage + 1) * l.LEDGER_PAGE_SIZE >= l.ledgerTotal || l.busy || l.loading} onClick={() => l.setLedgerPage(l.ledgerPage + 1)}>下一页 ›</button>
            </div>
          )}
        </div>
      </div>
      {(l.detailEntry || l.detailLoading) && (
        <div className="ledger-overlay" onClick={l.closeDetail}>
          <div className="ledger-modal ledger-detail-modal" onClick={e => e.stopPropagation()}>
            <div className="ledger-title"><span>📝 账目详情</span><button className="ledger-close-btn" onClick={l.closeDetail}>✕</button></div>
            {l.detailLoading ? <div className="ledger-empty">加载中…</div> : l.detailEntry && (() => {
              const e = l.detailEntry.entry;
              return <div style={{ fontSize: '.85em', lineHeight: 1.6 }}>
                <div><strong>[{TYPE_LABELS[e.debt_type] || e.debt_type}]</strong> {e.content}</div>
                <div style={{ color: 'var(--text-secondary)', margin: '8px 0' }}>{statusLabel(e)} · 记录于 {e.created}</div>
                {e.comment && <div className="ledger-comment">人类伙伴备注：{e.comment}</div>}
                {e.status === 'settled' && <div>销账于 {e.settled_at}{e.settlement_note && <p>{e.settlement_note}</p>}</div>}
                {(e.status === 'dormant' || e.status === 'archived') && <p>旧机制未区分自动过期与手动处理，这里保留原记录。</p>}
                <div style={{ fontWeight: 600, marginTop: 12 }}>📜 当时对话</div>
                {e.context_messages?.length ? e.context_messages.map((msg, i) => (
                  <div key={i} style={{ marginTop: 6, paddingLeft: 8, borderLeft: '2px solid var(--border-color)' }}>
                    <span style={{ color: 'var(--text-secondary)' }}>{msg.role === 'user' ? '人类伙伴说' : msg.role === 'assistant' ? 'AI 回应' : msg.role}：</span>
                    {stripWikilinks(msg.content)}
                  </div>
                )) : <div>无存档上下文</div>}
              </div>;
            })()}
          </div>
        </div>
      )}
    </>
  );
}

export default LedgerPanel;
