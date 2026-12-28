"""Due cross-day material digests incrementally in decoupled, capacity-bounded batches."""
from datetime import date, timedelta
from . import books, habit_book_progress as progress
from .habit_context_sources import DEFAULT_NEIGHBOR_RADIUS
from .maintenance_sources import merge_evidence

CHECKPOINT_DAYS = (7, 28)
LATER_INTERVAL_DAYS = 30
HABIT_BATCH_CHAR_BUDGET = 150_000


def checkpoint(first_date, source_date):
    first, current = date.fromisoformat(first_date), date.fromisoformat(source_date)
    elapsed = (current - first).days
    if elapsed < CHECKPOINT_DAYS[0]:
        return None
    if elapsed < CHECKPOINT_DAYS[1]:
        offset = CHECKPOINT_DAYS[0]
    elif elapsed < CHECKPOINT_DAYS[1] + LATER_INTERVAL_DAYS:
        offset = CHECKPOINT_DAYS[1]
    else:
        offset = CHECKPOINT_DAYS[1] + ((elapsed - CHECKPOINT_DAYS[1]) // LATER_INTERVAL_DAYS) * LATER_INTERVAL_DAYS
    return {'checkpoint_day': offset, 'due_date': (first + timedelta(days=offset)).isoformat()}


def collect_leads(source_date, session_id):
    from .habit_evidence import leads as chat
    from .device_habit_evidence import leads as device
    return [*chat(source_date, session_id, review_days=1, window_days=0),
            *device(source_date, review_days=1, window_days=0)]


def prepare(source_date, session_id, *, leads=None, history=None, snapshot=None, context_reader=None):
    from .habit_baseline import targets
    from .habit_context_sources import collect
    from .habit_frequency_evidence import select
    from memory_v2.conversation_source import ConversationSource
    history = progress.history(source_date, session_id) if history is None else history
    snapshot = {d: books.catalog(d) for d in ('self', 'other', 'world')} if snapshot is None else snapshot
    leads = collect_leads(source_date, session_id) if leads is None else leads
    if context_reader is None:
        def context_reader(ids):
            source = ConversationSource(books.ROOT / 'events/event_chronicle.db', canonical_sessions_only=True)
            return collect(source, ids, session_id, source_date, neighbor_radius=DEFAULT_NEIGHBOR_RADIUS)
    packets, waiting, retained = [], 0, 0
    for lead in leads:
        subject = lead['subject_id']
        dimension = lead.get('lead_dimension') or lead.get('device_field')
        if not dimension:
            raise books.BookError('跨日行为材料缺少领域')
        rows = [{**row, 'identity_basis': row.get('identity_basis') or
                 ('producer_device_observation' if row.get('source_kind') == 'sentinel_day_fact'
                  else 'validated_canonical_chat')}
                for row in lead.get('evidence', []) if row.get('active_date') and row['active_date'] < source_date]
        schedule = [r for r in rows if 'schedule_evidence_ids' not in lead or r['id'] in lead['schedule_evidence_ids']]
        if not schedule:
            continue
        bound = targets(snapshot, subject, dimension)
        domains = {t['domain'] for t in bound} | {
            domain for domain, person, area in history if (person, area) == (subject, dimension)}
        if not domains:
            domains = {'self' if subject == 'k' else 'other'}
        observed = {r['id']: books.revision(r['text']) for r in rows}
        for domain in sorted(domains):
            previous = history.get(progress.key(domain, subject, dimension), [])
            first = min([r['active_date'] for r in schedule] + [r['first_material_date'] for r in previous])
            due = checkpoint(first, source_date)
            last_checkpoint, consumed = progress.completed(previous)
            if not due or due['checkpoint_day'] <= last_checkpoint:
                waiting += 1
                continue
            if progress.unfinished(previous):
                retained += 1
                continue
            changed = [r for r in rows if observed[r['id']] != consumed.get(r['id'])]
            # Legacy proofs also contain adjacent context; those are not deleted
            # observations. Only compare removals within the new observation ledger.
            old_integrated = [r for r in previous if r['origin'] == progress.MODE and r['status'] == 'completed']
            removed = sorted(set(old_integrated[-1]['observed_sources']) - set(observed)) if old_integrated else []
            prior_records = {mid: row for record in old_integrated
                             for mid, row in record.get('observation_records', {}).items()}
            if not changed and not removed:
                waiting += 1
                continue
            anchors = [r['id'] for r in changed if r.get('source_kind', 'private_chat') == 'private_chat']
            context, coverage = context_reader(anchors) if anchors else ([], {})
            known = {r['id']: r for r in changed}
            if any(r['id'] in known and any(r.get(k) != known[r['id']].get(k)
                   for k in ('text', 'speaker', 'timestamp', 'active_date')) for r in context):
                raise books.BookError('跨日行为来源在读取期间变化')
            evidence = merge_evidence(changed, [r for r in context if r['id'] not in known])
            packets.append({'domain': domain, 'subject_id': subject, 'dimension': dimension,
                'first_material_date': first, **due, 'previous_checkpoint_day': last_checkpoint,
                'targets': [{k: t[k] for k in ('entry_id', 'section')} for t in bound if t['domain'] == domain],
                'observed_sources': observed, 'changed_source_ids': [r['id'] for r in changed],
                'removed_source_ids': removed, 'evidence': evidence, 'context_coverage': coverage,
                'withdrawn_observations': [{**prior_records.get(mid, {'id': mid}),
                    'source_status': '原观察已从当前有效材料中撤回，保留旧记录供辨认变化'} for mid in removed],
                'frequency_evidence': select(lead.get('frequency_evidence', []), evidence),
                'status': 'pending'})
    return {'version': progress.MODE, 'packets': packets, 'waiting_groups': waiting,
            'retained_failed_groups': retained}


def _row_budget_chars(row):
    return len(str(row.get('text', ''))) + 80


def _split_oversized_day_units(day_rows, packet, day):
    """Group one day's evidence into contiguous local context units when possible."""
    ordered = sorted(day_rows, key=lambda r: (r.get('timestamp', ''), r['id']))
    window_rank = {}
    for w_idx, win in enumerate(packet.get('context_coverage', {}).get('windows', [])):
        if win.get('active_date') and win.get('active_date') != day:
            continue
        for sid in win.get('source_ids', []):
            window_rank.setdefault(sid, w_idx)
    if not window_rank:
        return [[row] for row in ordered]
    units = []
    unit_index_by_window = {}
    for row in ordered:
        w_idx = window_rank.get(row['id'])
        if w_idx is None:
            units.append([row])
        elif w_idx in unit_index_by_window:
            units[unit_index_by_window[w_idx]].append(row)
        else:
            unit_index_by_window[w_idx] = len(units)
            units.append([row])
    return units


def _split_oversized_day(day, day_rows, packet, effective_budget):
    """Split a single day exceeding effective_budget without dropping rows or IDs."""
    units = _split_oversized_day_units(day_rows, packet, day)
    chunks = []
    current_rows = []
    current_chars = 0

    def flush():
        nonlocal current_rows, current_chars
        if current_rows:
            chunks.append([(day, current_rows)])
            current_rows = []
            current_chars = 0

    for unit in units:
        unit_chars = sum(_row_budget_chars(r) for r in unit)
        if unit_chars <= effective_budget:
            if current_rows and current_chars + unit_chars > effective_budget:
                flush()
            current_rows.extend(unit)
            current_chars += unit_chars
            continue
        for row in unit:
            row_chars = _row_budget_chars(row)
            if current_rows and current_chars + row_chars > effective_budget:
                flush()
            if row_chars > effective_budget:
                flush()
                chunks.append([(day, [row])])
            else:
                current_rows.append(row)
                current_chars += row_chars
    flush()
    return chunks


def partition_packet(packet, *, max_chars=None, reserved_chars=0):
    """Split a due habit packet into whole-day chronological batches within budget."""
    budget = HABIT_BATCH_CHAR_BUDGET if max_chars is None else max_chars
    if budget <= 0:
        raise ValueError('max_chars must be positive')
    reserve = min(max(0, int(reserved_chars)), budget // 2) if budget >= 10_000 else 0
    effective_budget = max(1, budget - reserve)
    evidence = list(packet.get('evidence', []))
    removed_ids = list(packet.get('removed_source_ids', []))
    withdrawn = list(packet.get('withdrawn_observations', []))
    if not evidence:
        return [{'batch_index': 1, 'batch_count': 1, 'batch_dates': [], 'date_range': '',
                 'evidence': [], 'changed_source_ids': [], 'frequency_evidence': [],
                 'removed_source_ids': removed_ids, 'withdrawn_observations': withdrawn,
                 'status': 'pending'}]
    by_day = {}
    for row in evidence:
        by_day.setdefault(row.get('active_date') or '', []).append(row)
    day_groups = sorted(by_day.items(), key=lambda pair: pair[0])
    chunks, current_days, current_chars = [], [], 0
    for day, day_rows in day_groups:
        day_chars = sum(_row_budget_chars(r) for r in day_rows)
        if day_chars > effective_budget:
            if current_days:
                chunks.append(current_days)
                current_days, current_chars = [], 0
            chunks.extend(_split_oversized_day(day, day_rows, packet, effective_budget))
            continue
        if current_days and current_chars + day_chars > effective_budget:
            chunks.append(current_days)
            current_days, current_chars = [], 0
        current_days.append((day, day_rows))
        current_chars += day_chars
    if current_days:
        chunks.append(current_days)
    total = len(chunks)
    changed_order = list(packet.get('changed_source_ids', []))
    freq_rows = list(packet.get('frequency_evidence', []))
    batches = []
    for index, chunk in enumerate(chunks, 1):
        dates = [day for day, _ in chunk if day]
        batch_ev = sorted((r for _, day_rows in chunk for r in day_rows),
                          key=lambda r: (r.get('timestamp', ''), r['id']))
        ev_ids = {r['id'] for r in batch_ev}
        date_range = '' if not dates else (dates[0] if len(dates) == 1 else f'{dates[0]}~{dates[-1]}')
        batches.append({
            'batch_index': index,
            'batch_count': total,
            'batch_dates': dates,
            'date_range': date_range,
            'evidence': batch_ev,
            'changed_source_ids': [mid for mid in changed_order if mid in ev_ids],
            'frequency_evidence': [row for row in freq_rows if row.get('source_message_id') in ev_ids],
            'removed_source_ids': removed_ids if index == 1 else [],
            'withdrawn_observations': withdrawn if index == 1 else [],
            'status': 'pending',
        })
    return batches


def attach(material, packets):
    """Use the book's single source namespace; no per-request citation numbering."""
    from .habit_frequency_evidence import model_rows
    n_of = {row['id']: n for n, row in enumerate(material['source_map'], 1)}
    views = []
    for p in packets:
        batch_count = p.get('batch_count', 1)
        scope = (
            f'本次跨日观察按日期顺序分批送入（当前为第 {p["batch_index"]}/{batch_count} 批）；'
            '结合 entries 既有认识增量理解，旧来源仍保存在历史中。'
            if batch_count > 1 else
            '本次节点新增或修订的观察及完整对话语境；既有认识在 entries，旧来源仍保存在历史中。'
        )
        view = {
            **{k: p[k] for k in ('subject_id', 'dimension', 'first_material_date', 'due_date',
                                 'checkpoint_day', 'previous_checkpoint_day')},
            'sources': [n_of[r['id']] for r in p['evidence']],
            'new_or_changed_sources': [n_of[mid] for mid in p['changed_source_ids']],
            'withdrawn_observation_count': len(p.get('removed_source_ids', [])),
            'withdrawn_observations': p.get('withdrawn_observations', []),
            'frequency_evidence': model_rows(p.get('frequency_evidence', []), n_of),
            'material_scope': scope,
        }
        if 'batch_index' in p:
            view['batch'] = {
                'index': p['batch_index'],
                'count': batch_count,
                'date_range': p.get('date_range', ''),
            }
        views.append(view)
    material['payload']['cross_day_observations'] = views


def counts(state):
    packets = state['habit_context']['packets']
    done = sum(p['status'] == 'completed' for p in packets)
    state['habit_review'] = {'completed': done, 'pending': len(packets) - done}
    state['habit_complete'] = done == len(packets)
