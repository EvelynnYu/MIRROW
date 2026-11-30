"""Share intact evidence across related targets; retain each request's receipt."""
import asyncio
import json
from collections import defaultdict

from . import habit_once as once, habit_local_contract as local, habit_review
from .habit_cycle_io import Pending, Transport, response
from .maintenance_sources import model_materials
from .prompt_request import CognitionPrompt
from memory_v2.day_settlement_checkpoint import _digest

MODE = 'habit-grouped-once-v1'
TARGET_BYTES = 600_000
EXTRACT = once.EXTRACT.replace(
    '返回 {"candidates":[{"t":1,"parts":[1,2],"sources":[1,2]}]}。t 是目标编号',
    '返回 {"candidates":[{"q":1,"t":1,"parts":[1,2],"sources":[1,2]}]}。q 是请求编号，t 是该请求的目标编号'
) + '\n同领域请求共用完整 messages；每项候选使用该请求 sources 内的编号，分别核验各个旧认识。\n'
REVIEW = once.REVIEW + '\n候选 q 对应 habit_review_requests；sources 使用该请求允许的消息编号。\n'


def material(requests, space, snapshot, source_date):
    ids = {mid for r in requests for mid in r['reference_ids']}
    selected = [row for row in space if row['id'] in ids]
    if len(selected) != len(ids):
        raise Pending('habit_group_source_missing')
    n_of = {row['id']: n for n, row in enumerate(selected, 1)}
    projected = local.material(requests, n_of, snapshot)
    for request, row in zip(requests, projected):
        for target, chosen in zip(row['targets'], local.choices(request, snapshot)):
            target.pop('text', None)
            target['parts'] = [{'part': n, 'text': text} for n, text in enumerate(chosen['units'], 1)]
    return {'source_date': source_date, 'messages': model_materials(selected),
            'habit_review_requests': projected}, selected


def groups(requests, space, snapshot, source_date, *, target_bytes=TARGET_BYTES):
    families = defaultdict(list)
    for request in requests:
        if not request.get('baseline_targets'):
            raise Pending('habit_discovery_belongs_to_other_lane')
        families[(request['subject_id'], request['dimension'])].append(request)
    result = []
    for family in sorted(families):
        pending = []
        for request in sorted(families[family], key=lambda r: r['id']):
            candidate = [*pending, request]
            payload, _ = material(candidate, space, snapshot, source_date)
            if pending and len(json.dumps(payload, ensure_ascii=False).encode('utf8')) > target_bytes:
                result.append(pending)
                pending = []
            pending.append(request)  # A complete request is never truncated to fit.
        if pending:
            result.append(pending)
    return result


def candidates(raw, requests, selected, snapshot):
    parsed, errors = [], defaultdict(list)
    rows = once.object_rows(raw, 'candidates')
    if len(rows) > 32:
        raise Pending('habit_candidate_limit')
    for index, row in enumerate(rows, 1):
        q = row.get('q') if isinstance(row, dict) else None
        if type(q) is not int or not 1 <= q <= len(requests):
            for q in range(1, len(requests) + 1):
                errors[q].append({'candidate': index, 'code': 'habit_candidate_request_invalid'})
            continue
        request = requests[q - 1]
        found, rejected = once.candidates({'candidates': [row]}, local.choices(request, snapshot), selected)
        for item in found:
            if any(selected[n - 1]['id'] not in request['reference_ids'] for n in item['sources']):
                rejected.append({'code': 'habit_reference_out_of_scope'})
                continue
            key = (q, item['t'], tuple(item['parts']))
            previous = next((c for c in parsed if (c['q'], c['t'], tuple(c['parts'])) == key), None)
            if previous:
                previous['sources'] = sorted(set(previous['sources']) | set(item['sources']))
            else:
                parsed.append({**item, 'candidate': index, 'q': q})
        errors[q].extend({**e, 'candidate': index} for e in rejected)
    return parsed, errors


def outcomes(raw, rows, requests, selected):
    accepted, rejected = once.judgments(raw, rows, selected)
    errors = defaultdict(list)
    q_of = {r['candidate']: r['q'] for r in rows}
    for error in rejected:
        for q in ([q_of[error['candidate']]] if error.get('candidate') in q_of else range(1, len(requests) + 1)):
            errors[q].append(error)
    result = []
    for row in accepted:
        if row['result'] == 'insufficient':
            # These are optional hints on a negative judgment, not adopted evidence.
            row = {**row, 'sources': [n for n in row['sources']
                   if selected[n - 1]['id'] in requests[row['q'] - 1]['reference_ids']]}
        if any(selected[n - 1]['id'] not in requests[row['q'] - 1]['reference_ids'] for n in row['sources']):
            errors[row['q']].append({'candidate': row['candidate'], 'code': 'habit_reference_out_of_scope'})
        else:
            result.append(row)
    return result, errors


def finish_request(request, q, results, errors, selected, snapshot):
    own = [e for e in selected if e['id'] in request['reference_ids']]
    n_of = {e['id']: n for n, e in enumerate(own, 1)}
    rows = [{**r, 'sources': [n_of[selected[n - 1]['id']] for n in r['sources']]}
            for r in results if r['q'] == q]
    report = once.report(request, rows, own, snapshot)
    if rows and not any(r['result'] == 'supported' for r in rows) and any(r['result'] == 'contradicted' for r in rows):
        references = sorted({n for r in rows if r['result'] == 'contradicted' for n in r['sources']})
        assessed = habit_review.report_assessment(json.dumps({'habit_reviews': [{'q': 1,
            'outcome': 'conflicting', 'claims': [], 'sources': references}]}), [request], own, snapshot)
        if assessed['rejections'] or len(assessed['reports']) != 1:
            raise Pending('habit_conflict_report_invalid')
        report = assessed['reports'][0]
    chosen = local.choices(request, snapshot)
    feedback = [{'target': chosen[r['t'] - 1]['target'], 'statement': r['statement'],
                 'reason': r['reason'], 'source_ids': [own[n - 1]['id'] for n in r['sources']]}
                for r in rows if r['result'] == 'contradicted']
    # Keep insufficient candidates and counterexamples available to the next delta.
    # An unlocated insufficiency retains the complete scoped material.
    context = ({e['id'] for e in own} if errors or any(r['result'] == 'insufficient' and not r['sources'] for r in rows)
               else {own[n - 1]['id'] for r in rows for n in r['sources']})
    decision = {'id': request['id'], 'approved': True, 'contract': once.MODE,
        'execution_mode': MODE, 'approval_origin': 'once_candidate_review',
        'reason_code': 'candidates_processed', 'candidate_results': rows,
        'execution_errors': errors, 'execution_complete': not errors,
        'completion_scope': 'submitted_candidates', 'review_context_source_ids': sorted(context),
        'revision_feedback': feedback}
    return report, decision


def prepare_pending_review(record, *, expected_digest, generation):
    """Explicit recovery selects missing review results; successful rows stay saved."""
    import re
    if _digest(record) != expected_digest or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', generation or ''):
        raise Pending('habit_pending_recovery_identity')
    if record.get('status') != 'pending' or 'review_pending' in record.get('stages', {}):
        raise Pending('habit_pending_recovery_unavailable')
    approved = {r['candidate'] for r in record.get('candidate_results', [])}
    missing = [r for r in record.get('candidates', []) if r['candidate'] not in approved]
    if not missing:
        raise Pending('habit_pending_recovery_requires_valid_candidate')
    record['pending_review'] = {'generation': generation,
        'binding': _digest({'candidates': record['candidates'], 'results': record.get('candidate_results', [])}),
        'candidate_ids': [r['candidate'] for r in missing]}


def automatic_pending_review(record, rows, results, errors):
    """Use the same correction slot for known returned per-candidate failures."""
    if record.get('pending_review') or 'review_pending' in record.get('stages', {}):
        return
    eligible = {'habit_reference_out_of_scope', 'habit_reference_invalid',
                'habit_review_coverage', 'habit_review_result', 'habit_review_reason'}
    failed = {e.get('candidate') for values in errors.values() for e in values if e['code'] in eligible}
    completed = {r['candidate'] for r in results}
    pending = [r['candidate'] for r in rows if r['candidate'] in failed - completed]
    if pending:
        record['pending_review'] = {'generation': 'automatic-reference-repair-v2',
            'binding': _digest({'candidates': rows, 'results': results}), 'candidate_ids': pending}


async def run(state, requests, space, snapshot, checkpoint, *, source_date, run_id,
              transport=None, max_calls=96, max_provider_bytes=2000000, max_cost_cny=None):
    from .habit_review_cycle import fresh, unheld
    from .habit_cycle_recovery import attempts
    cycle = state.setdefault('habit_scoped_cycle', {'version': MODE, 'prompt_contract': once.MODE, 'components': {}})
    if cycle['version'] != MODE:
        raise Pending('cycle_version_changed')
    if max_cost_cny is not None:
        if max_cost_cny != '8.00' or cycle.get('cost_limit_cny', max_cost_cny) != max_cost_cny:
            raise Pending('cycle_cost_policy_invalid')
        cycle['cost_limit_cny'] = max_cost_cny
    elif cycle.get('cost_limit_cny') is not None:
        raise Pending('cycle_cost_policy_missing')
    transport = transport or Transport(max_output=8192)
    reports, decisions, deferred = [], [], []
    for requests_in_group in await asyncio.to_thread(groups, requests, space, snapshot, source_date):
        record = None
        try:
            payload, selected = await asyncio.to_thread(material, requests_in_group, space, snapshot, source_date)
            key = _digest([r['id'] for r in requests_in_group])
            prompt = CognitionPrompt(EXTRACT, payload, stage='habit_extract', source_date=source_date,
                                     run_id=run_id, canonical_payload=True)
            binding = _digest({'requests': requests_in_group, 'wire': prompt.wire()})
            record = cycle['components'].setdefault(key, {'binding': binding, 'stages': {},
                                                         'request_ids': [r['id'] for r in requests_in_group]})
            if record['binding'] != binding:
                raise Pending('cycle_input_changed')
            async def validate():
                for request in requests_in_group:
                    own = [e for e in selected if e['id'] in request['reference_ids']]
                    await asyncio.to_thread(fresh, request, own, snapshot)
                    unheld(request, {'report_lineage': [r for r in record.get('report_lineage', [])
                                                       if r['id'] == request['id']]}, own)
            await validate()
            if record.get('status') == 'completed':
                reports.extend(record['report_lineage'])
                decisions.extend(record['decisions'])
                continue
            raw = await response(cycle, record, 'extract', prompt, transport, checkpoint,
                                 max_calls=max_calls, max_bytes=max_provider_bytes)
            extraction_raw = raw
            rows, errors = candidates(raw, requests_in_group, selected, snapshot)
            from .habit_grouped_retry import extraction_drafts
            drafts = extraction_drafts(extraction_raw, errors, requests_in_group, selected, snapshot)
            record['candidates'] = rows
            results, review_errors = [], {}
            raw = {'reviews': []}
            if rows:
                review = CognitionPrompt(REVIEW, {**payload, 'candidates': rows}, stage='habit_claim_review',
                                         source_date=source_date, run_id=run_id, canonical_payload=True)
                raw = await response(cycle, record, 'review_initial', review, transport, checkpoint,
                                     max_calls=max_calls, max_bytes=max_provider_bytes)
                results, review_errors = outcomes(raw, rows, requests_in_group, selected)
                for q, values in review_errors.items():
                    errors[q].extend(values)
            first_rows, first_raw = list(rows), raw
            rows = [*rows, *drafts]
            record['candidates'] = rows
            automatic_pending_review(record, rows, results, errors)
            recovery = record.get('pending_review')
            if recovery:
                if recovery['binding'] != _digest({'candidates': rows, 'results': results}):
                    raise Pending('habit_pending_recovery_changed')
                pending = [r for r in rows if r['candidate'] in recovery['candidate_ids']]
                instruction = REVIEW
                retry_payload = {**payload, 'candidates': pending}
                if recovery['generation'] == 'automatic-reference-repair-v2':
                    from .habit_grouped_retry import material as retry_material
                    retry_payload = retry_material(payload, pending)
                    instruction += ('\n这是上次未完成候选的一次纠正。每项 sources 从其 q 对应请求的 sources 内选择；'
                        'messages 保留这些请求自己的完整来源和原编号，编号可以不连续。'
                        'previous_reviews 是待纠正判断，事实依据来自 messages。'
                        '候选全部内容与条件都有依据时才返回 supported；依据不足时返回 insufficient 及具体缺口。')
                    retry_payload['previous_reviews'] = [r for r in once.object_rows(raw, 'reviews')
                        if isinstance(r, dict) and r.get('candidate') in recovery['candidate_ids']]
                    retry_payload['review_errors'] = [e for values in errors.values() for e in values
                        if e.get('candidate') in recovery['candidate_ids']]
                retry = CognitionPrompt(instruction, retry_payload, stage='habit_claim_review',
                    source_date=source_date, run_id=run_id, canonical_payload=True)
                from llm_usage_scope import usage_metadata_scope
                try:
                    with usage_metadata_scope(cognition_recovery_generation=recovery['generation']):
                        raw = await response(cycle, record, 'review_pending', retry, transport, checkpoint,
                                             max_calls=max_calls, max_bytes=max_provider_bytes)
                    recovered, still_pending = outcomes(raw, pending, requests_in_group, selected)
                except Exception as exc:
                    # A failed correction leaves the first review's successful siblings usable.
                    record['correction_error'] = str(exc) if isinstance(exc, Pending) else type(exc).__name__
                else:
                    record.pop('correction_error', None)
                    results.extend(recovered)
                    # Extraction errors remain; only errors for rechecked candidates are replaced.
                    for q in list(errors):
                        errors[q] = [e for e in errors[q] if e.get('candidate') not in recovery['candidate_ids']]
                    for q, values in still_pending.items():
                        errors[q].extend(values)
                    from .habit_grouped_retry import resolve_unknown_candidates
                    errors = defaultdict(list, resolve_unknown_candidates(errors, first_raw, first_rows, recovered))
            await validate()
            final, accepted = [], []
            for q, request in enumerate(requests_in_group, 1):
                report, decision = finish_request(request, q, results, errors[q], selected, snapshot)
                final.append(report)
                accepted.append(decision)
                if errors[q]:
                    deferred.append({'id': request['id'], 'reason': 'habit_candidate_execution_failed', 'errors': errors[q]})
            record.update(status='pending' if any(errors.values()) else 'completed', candidate_results=results,
                          execution_errors=dict(errors), report_lineage=final, decisions=accepted)
            await validate()
            reports.extend(final)
            decisions.extend(accepted)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, Pending) else type(exc).__name__
            deferred.extend({'id': r['id'], 'reason': reason} for r in requests_in_group)
            if record is not None:
                record.update(status='pending', pending_reason=reason)
        finally:
            checkpoint()
    approved = [d['id'] for d in decisions]
    cycle.update(status='pending' if deferred else 'completed', approved_ids=approved, decisions=decisions,
                 deferred=deferred, model_calls_reserved=sum(s['output'].get('request_dispatched') is not False for s, _ in attempts(cycle)))
    state.update(habit_review_reports=reports, habit_review_approved_ids=approved, habit_review_decisions=decisions)
    checkpoint()
    return cycle
