import { stripWikilinks } from '../utils';
import { useLedger } from '../hooks/useLedger';
import type { LedgerEntry } from '../hooks/useLedger';
import { formatLedgerStatus, formatLedgerType } from '../lib/sentinelDisplay';
import './LedgerPanel.css';

const KNOWN_TYPE_KEYS = ['promise_broken', 'hidden_truth', 'serious_flirt', 'wander_check'];

function formatDateLabel(raw: string) {
  if (!raw) return '';
  return raw.slice(0, 10);
}

function LedgerPanel({ onClose }: { onClose: () => void }) {
  const ledger = useLedger();
  const types = Array.from(
    new Set([
      ...KNOWN_TYPE_KEYS,
      ...ledger.ledgerTypes,
      ...ledger.ledgerEntries.map(entry => entry.debt_type),
    ].filter(Boolean)),
  );
  const totalPages = Math.max(1, Math.ceil(ledger.ledgerTotal / ledger.LEDGER_PAGE_SIZE));

  return (
    <>
      <div className="ledger-backdrop" onClick={onClose}>
        <section
          className="ledger-dialog"
          role="dialog"
          aria-modal="true"
          aria-label="记账本"
          onClick={event => event.stopPropagation()}
        >
          <header className="ledger-dialog-header">
            <div className="ledger-header-title">
              <span className="ledger-eyebrow">MIRROW · LEDGER</span>
              <div className="ledger-title-row">
                <h2>记账本</h2>
                <span className="ledger-count-pill">{ledger.ledgerTotal} 笔</span>
              </div>
            </div>
            <div className="ledger-header-actions">
              <button
                type="button"
                className="ledger-icon-btn"
                title="刷新账本"
                aria-label="刷新账本"
                disabled={ledger.busy || ledger.loading}
                onClick={() => void ledger.fetchLedger()}
              >
                ↻
              </button>
              <button
                type="button"
                className="ledger-icon-btn"
                title="关闭记账本"
                aria-label="关闭记账本"
                onClick={onClose}
              >
                ✕
              </button>
            </div>
          </header>

          <div className="ledger-toolbar">
            <div className="ledger-toolbar-top">
              <div className="ledger-segment" role="group" aria-label="账本视图切换">
                <button
                  type="button"
                  className="ledger-segment-btn"
                  aria-pressed={ledger.ledgerView === 'active'}
                  disabled={ledger.busy}
                  onClick={() => ledger.changeView('active')}
                >
                  还记着
                </button>
                <button
                  type="button"
                  className="ledger-segment-btn"
                  aria-pressed={ledger.ledgerView === 'history'}
                  disabled={ledger.busy}
                  onClick={() => ledger.changeView('history')}
                >
                  已归档历史
                </button>
              </div>
              <span className="ledger-toolbar-hint">
                {ledger.ledgerView === 'active' ? '待兑现或留念的小约定' : '已经划掉或归档的记忆'}
              </span>
            </div>

            <div className="ledger-filter-row" role="tablist" aria-label="账目类型筛选">
              <button
                type="button"
                className={`ledger-chip${ledger.ledgerFilter === '' ? ' active' : ''}`}
                disabled={ledger.busy}
                onClick={() => ledger.changeFilter('')}
              >
                全部类型
              </button>
              {types.map(typeKey => {
                const meta = formatLedgerType(typeKey);
                return (
                  <button
                    key={typeKey}
                    type="button"
                    className={`ledger-chip${ledger.ledgerFilter === typeKey ? ' active' : ''}`}
                    disabled={ledger.busy}
                    onClick={() => ledger.changeFilter(typeKey)}
                  >
                    {meta.icon} {meta.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="ledger-scroll-body">
            {ledger.error && (
              <div className="ledger-alert" role="alert">
                {ledger.error}
              </div>
            )}

            {ledger.loading ? (
              <div className="ledger-empty-state">
                <span className="ledger-empty-orb">📒</span>
                <strong>正在翻开账本…</strong>
              </div>
            ) : ledger.ledgerEntries.length === 0 ? (
              <div className="ledger-empty-state">
                <span className="ledger-empty-orb">✨</span>
                <strong>{ledger.ledgerView === 'active' ? '这一页干干净净，没有未销账' : '暂时还没有归档历史'}</strong>
                <p>{ledger.ledgerView === 'active' ? '彼此记在心上的小约定与趣事都会收在这里。' : '划掉或备注归档后的账目会安安静静留在历史里。'}</p>
              </div>
            ) : (
              <div className="ledger-cards">
                {ledger.ledgerEntries.map((entry: LedgerEntry) => {
                  const typeMeta = formatLedgerType(entry.debt_type);
                  return (
                    <article key={entry.id} className={`ledger-card${entry.comment ? ' disputed' : ''}`}>
                      <div className="ledger-card-top">
                        <div className="ledger-card-badges">
                          <span className={`ledger-type-pill tone-${typeMeta.tone}`}>
                            <span>{typeMeta.icon}</span>
                            <span>{typeMeta.label}</span>
                          </span>
                          {entry.status !== 'active' && (
                            <span className="ledger-status-pill">{formatLedgerStatus(entry.status)}</span>
                          )}
                        </div>
                        <time className="ledger-card-date">{formatDateLabel(entry.created)}</time>
                      </div>

                      <div className="ledger-card-body">{entry.content}</div>

                      {entry.comment && (
                        <div className="ledger-note-box comment">人类伙伴备注：{entry.comment}</div>
                      )}
                      {entry.settlement_note && (
                        <div className="ledger-note-box settled">销账留言：{entry.settlement_note}</div>
                      )}

                      {ledger.disputingEntry === entry.id && (
                        <div className="ledger-inline-drawer">
                          <input
                            className="ledger-inline-input"
                            aria-label="账目备注"
                            value={ledger.disputeComment}
                            onChange={event => ledger.setDisputeComment(event.target.value)}
                            maxLength={50}
                            placeholder="写一条短备注（50字内）"
                          />
                          <div className="ledger-inline-actions">
                            <button
                              type="button"
                              className="ledger-action-pill"
                              disabled={ledger.busy}
                              onClick={() => ledger.setDisputingEntry(null)}
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              className="ledger-save-btn"
                              disabled={ledger.busy}
                              onClick={() => void ledger.handleDisputeLedger(entry.id)}
                            >
                              保存备注
                            </button>
                          </div>
                        </div>
                      )}

                      {ledger.settlingEntry === entry.id && (
                        <div className="ledger-inline-drawer">
                          <input
                            className="ledger-inline-input"
                            aria-label="销账备注"
                            value={ledger.settlementNote}
                            onChange={event => ledger.setSettlementNote(event.target.value)}
                            maxLength={200}
                            placeholder="留一句话划掉这笔，也可以留空直接销账"
                          />
                          <div className="ledger-inline-actions">
                            <button
                              type="button"
                              className="ledger-action-pill"
                              disabled={ledger.busy}
                              onClick={() => ledger.setSettlingEntry(null)}
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              className="ledger-save-btn"
                              disabled={ledger.busy}
                              onClick={() => void ledger.handleSettleLedger(entry.id)}
                            >
                              确认销账
                            </button>
                          </div>
                        </div>
                      )}

                      <div className="ledger-card-actions">
                        <button
                          type="button"
                          className="ledger-action-pill"
                          onClick={() => void ledger.fetchDetail(entry.id)}
                        >
                          当时对话
                        </button>
                        {entry.status === 'active' && (
                          <>
                            <button
                              type="button"
                              className="ledger-action-pill primary"
                              disabled={ledger.busy}
                              onClick={() => {
                                ledger.setSettlingEntry(entry.id);
                                ledger.setSettlementNote('');
                                ledger.setDisputingEntry(null);
                              }}
                            >
                              划掉销账
                            </button>
                            <button
                              type="button"
                              className="ledger-action-pill"
                              disabled={ledger.busy}
                              onClick={() => {
                                ledger.setDisputingEntry(entry.id);
                                ledger.setDisputeComment(entry.comment || '');
                                ledger.setSettlingEntry(null);
                              }}
                            >
                              写备注
                            </button>
                          </>
                        )}
                        <button
                          type="button"
                          className="ledger-action-pill danger"
                          disabled={ledger.busy}
                          onClick={() => void ledger.handleDeleteLedger(entry.id)}
                        >
                          删除
                        </button>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>

          {ledger.ledgerTotal > ledger.LEDGER_PAGE_SIZE && (
            <footer className="ledger-pager">
              <button
                type="button"
                className="ledger-action-pill"
                disabled={ledger.ledgerPage === 0 || ledger.busy || ledger.loading}
                onClick={() => ledger.setLedgerPage(ledger.ledgerPage - 1)}
              >
                ‹ 上一页
              </button>
              <span>{ledger.ledgerPage + 1} / {totalPages}</span>
              <button
                type="button"
                className="ledger-action-pill"
                disabled={(ledger.ledgerPage + 1) * ledger.LEDGER_PAGE_SIZE >= ledger.ledgerTotal || ledger.busy || ledger.loading}
                onClick={() => ledger.setLedgerPage(ledger.ledgerPage + 1)}
              >
                下一页 ›
              </button>
            </footer>
          )}
        </section>
      </div>

      {(ledger.detailEntry || ledger.detailLoading) && (
        <div className="ledger-backdrop ledger-backdrop-detail" onClick={ledger.closeDetail}>
          <section
            className="ledger-dialog ledger-dialog-detail"
            role="dialog"
            aria-modal="true"
            aria-label="账目详情"
            onClick={event => event.stopPropagation()}
          >
            <header className="ledger-dialog-header">
              <div className="ledger-header-title">
                <span className="ledger-eyebrow">LEDGER DETAIL</span>
                <h2>账目详情与当时对话</h2>
              </div>
              <button
                type="button"
                className="ledger-icon-btn"
                title="关闭详情"
                aria-label="关闭详情"
                onClick={ledger.closeDetail}
              >
                ✕
              </button>
            </header>

            <div className="ledger-scroll-body">
              {ledger.detailLoading ? (
                <div className="ledger-empty-state">
                  <span className="ledger-empty-orb">📜</span>
                  <strong>正在读取当时对话…</strong>
                </div>
              ) : ledger.detailEntry && (() => {
                const entry = ledger.detailEntry.entry;
                const typeMeta = formatLedgerType(entry.debt_type);
                return (
                  <>
                    <div className="ledger-detail-summary">
                      <div className="ledger-card-top">
                        <span className={`ledger-type-pill tone-${typeMeta.tone}`}>
                          <span>{typeMeta.icon}</span>
                          <span>{typeMeta.label}</span>
                        </span>
                        <span className="ledger-detail-meta">
                          {formatLedgerStatus(entry.status)} · 记录于 {formatDateLabel(entry.created)}
                        </span>
                      </div>
                      <div className="ledger-card-body">{entry.content}</div>
                      {entry.comment && (
                        <div className="ledger-note-box comment">人类伙伴备注：{entry.comment}</div>
                      )}
                      {entry.status === 'settled' && (
                        <div className="ledger-note-box settled">
                          销账于 {formatDateLabel(entry.settled_at)}
                          {entry.settlement_note ? ` · ${entry.settlement_note}` : ''}
                        </div>
                      )}
                      {(entry.status === 'dormant' || entry.status === 'archived') && (
                        <div className="ledger-detail-meta">
                          早期记录保留原貌：这里保留了当时存下来的内容。
                        </div>
                      )}
                    </div>

                    <h3 className="ledger-replay-title">当时对话回放</h3>
                    {entry.context_messages?.length ? (
                      <div className="ledger-replay-list">
                        {entry.context_messages.map((msg, idx) => (
                          <div
                            key={idx}
                            className={`ledger-replay-bubble ${msg.role === 'user' ? 'user' : 'assistant'}`}
                          >
                            <span className="ledger-replay-speaker">
                              {msg.role === 'user' ? '人类伙伴' : msg.role === 'assistant' ? 'K' : '对话记录'}
                            </span>
                            <div>{stripWikilinks(msg.content)}</div>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="ledger-empty-state">
                        <p>这条账目暂未保存关联的上下文对话。</p>
                      </div>
                    )}
                  </>
                );
              })()}
            </div>
          </section>
        </div>
      )}
    </>
  );
}

export default LedgerPanel;
