import { useState, useEffect, useCallback, useRef } from 'react';
import { getApiBase } from '../config';

const LEDGER_PAGE_SIZE = 15;
export type LedgerView = 'active' | 'history';
export interface LedgerEntry {
  id: string; content: string; debt_type: string; created: string;
  status: 'active' | 'settled' | 'dormant' | 'archived';
  comment: string; settled_at: string; settlement_note: string;
  context_messages?: Array<{ role: string; content: string; timestamp?: string }>;
}

export function useLedger() {
  const [ledgerEntries, setLedgerEntries] = useState<LedgerEntry[]>([]);
  const [ledgerPage, setLedgerPage] = useState(0);
  const [ledgerTotal, setLedgerTotal] = useState(0);
  const [ledgerFilter, setLedgerFilter] = useState('');
  const [ledgerView, setLedgerView] = useState<LedgerView>('active');
  const [ledgerTypes, setLedgerTypes] = useState<string[]>([]);
  const [disputingEntry, setDisputingEntry] = useState<string | null>(null);
  const [disputeComment, setDisputeComment] = useState('');
  const [settlingEntry, setSettlingEntry] = useState<string | null>(null);
  const [settlementNote, setSettlementNote] = useState('');
  const [detailEntry, setDetailEntry] = useState<{ entry: LedgerEntry } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const listRequest = useRef(0);
  const detailRequest = useRef(0);

  const fetchLedger = useCallback(async (signal?: AbortSignal) => {
    const request = ++listRequest.current;
    setLoading(true);
    try {
      const params = new URLSearchParams({ limit: String(LEDGER_PAGE_SIZE), offset: String(ledgerPage * LEDGER_PAGE_SIZE), view: ledgerView });
      if (ledgerFilter) params.set('debt_type', ledgerFilter);
      const res = await fetch(`${getApiBase()}/api/ledger/entries?${params}`, { signal });
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (request !== listRequest.current) return;
      const total = data.total || 0;
      const lastPage = Math.max(0, Math.ceil(total / LEDGER_PAGE_SIZE) - 1);
      if (ledgerPage > lastPage) { setLedgerPage(lastPage); return; }
      setLedgerEntries(data.entries || []);
      setLedgerTotal(total);
      setLedgerTypes(data.types || []);
      setError('');
    } catch {
      if (request === listRequest.current && !signal?.aborted) setError('账本读取失败，请重试。');
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, [ledgerPage, ledgerFilter, ledgerView]);

  useEffect(() => {
    const controller = new AbortController();
    void fetchLedger(controller.signal);
    return () => controller.abort();
  }, [fetchLedger]);

  const changeView = (view: LedgerView) => {
    setLedgerView(view); setLedgerPage(0); setLedgerFilter('');
    setDisputingEntry(null); setSettlingEntry(null);
  };
  const changeFilter = (value: string) => { setLedgerFilter(value); setLedgerPage(0); };

  const mutate = async (entryId: string, suffix: string, method: string, body?: object) => {
    setBusy(true); setError('');
    try {
      const res = await fetch(`${getApiBase()}/api/ledger/entries/${entryId}${suffix}`, {
        method,
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
      });
      if (!res.ok) throw new Error();
      await fetchLedger();
      return true;
    } catch { setError('操作未成功，请重试。'); return false; }
    finally { setBusy(false); }
  };
  const handleDeleteLedger = (entryId: string) => mutate(entryId, '', 'DELETE');
  const handleSettleLedger = async (entryId: string) => {
    if (await mutate(entryId, '/settle', 'POST', { settlement_note: settlementNote })) {
      setSettlingEntry(null); setSettlementNote('');
    }
  };
  const handleDisputeLedger = async (entryId: string) => {
    if (await mutate(entryId, '/comment', 'PUT', { comment: disputeComment })) {
      setDisputingEntry(null); setDisputeComment('');
    }
  };
  const closeDetail = () => { detailRequest.current++; setDetailEntry(null); setDetailLoading(false); };
  const fetchDetail = async (entryId: string) => {
    const request = ++detailRequest.current;
    setDetailEntry(null); setDetailLoading(true);
    try {
      const res = await fetch(`${getApiBase()}/api/ledger/entries/${entryId}/detail`);
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (request === detailRequest.current) setDetailEntry(data);
    } catch {
      if (request === detailRequest.current) setError('详情读取失败，请重试。');
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  };

  return {
    ledgerEntries, ledgerPage, setLedgerPage, ledgerTotal, ledgerFilter, changeFilter,
    ledgerView, changeView, ledgerTypes, loading, busy, error,
    disputingEntry, setDisputingEntry, disputeComment, setDisputeComment,
    settlingEntry, setSettlingEntry, settlementNote, setSettlementNote,
    detailEntry, closeDetail, detailLoading, fetchLedger,
    handleDeleteLedger, handleSettleLedger, handleDisputeLedger, fetchDetail, LEDGER_PAGE_SIZE,
  };
}
