"""Extract once, review candidates once, and retain each actual outcome."""
import asyncio
import json

from . import books, habit_batches as batch, habit_local_contract as local, habit_review
from .habit_cycle_io import Pending, Transport, response
from .prompt_request import CognitionPrompt
from memory_v2.day_settlement_checkpoint import _digest

MODE = 'habit-once-v1'
EXTRACT = '''阅读本轮材料，选择值得复核的既有认识。new_sources 标出新增材料，其余消息和完整旧栏目帮助理解情境。
targets 的 parts 按原顺序保留完整旧栏目，编号只用于定位。选择连续 parts，并结合整个栏目保留主体、条件、否定、时间和频率。
返回 {"candidates":[{"t":1,"parts":[1,2],"sources":[1,2]}]}。t 是目标编号，parts 是该目标内连续片段编号，sources 是 messages 的编号。
每项选择一条本轮有必要核验的具体认识及相关消息；相同选择合并来源。最多32项。
本轮没有候选时返回 {"candidates":[]}，本次整理即可结束。新的事实和书页修订由已有事实整理通道处理。
'''
REVIEW = '''逐项核验 candidates，阅读完整 messages 与 targets 的旧栏目语境。
返回 {"reviews":[{"candidate":1,"result":"supported|insufficient|contradicted","sources":[1,2],"reason":"具体依据或缺口"}]}，每个候选恰好一项。
supported：来源支持候选的全部内容与条件；insufficient：依据不足；contradicted：来源与候选冲突。
sources 可从本轮完整 messages 选择，补齐初提取遗漏的相关来源。supported 至少选择一条实际支持的消息。
逐项考虑说话人、计划与已发生、同次经历、适用条件及频率；完整旧栏目帮助确认候选保留了原意。
证据不足或冲突时记录原因，本项结束。审核只判断收到的候选。
'''


def object_rows(raw, key):
    from wander_manager.flash_structured import parse_json_object
    obj = parse_json_object(raw) if isinstance(raw, str) else raw
    rows = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(rows, list):
        raise Pending('habit_' + key + '_invalid')
    return rows


def numbers(values, size, *, required=False):
    if (not isinstance(values, list) or required and not values
            or any(type(n) is not int or not 1 <= n <= size for n in values)):
        raise ValueError('habit_reference_invalid')
    return list(dict.fromkeys(values))


def candidates(raw, targets, space):
    rows = object_rows(raw, 'candidates')
    if len(rows) > 32:
        raise Pending('habit_candidate_limit')
    result, errors, seen = [], [], {}
    for index, row in enumerate(rows, 1):
        try:
            t = row['t']
            numbers([t], len(targets), required=True)
            target = targets[t - 1]
            parts = row['parts']
            if not isinstance(parts, list) or not parts or any(type(n) is not int or n < 1 for n in parts):
                raise ValueError('habit_reference_invalid')
            # Keep every intervening original phrase when the model picks
            # separated pieces. The independent reviewer sees the whole span.
            parts = (list(range(1, len(target['units']) + 1)) if max(parts) > len(target['units'])
                     else list(range(min(parts), max(parts) + 1)))
            sources = numbers(row.get('sources', []), len(space))
            key = (t, tuple(parts))
            if key in seen:
                seen[key]['sources'] = sorted(set(seen[key]['sources']) | set(sources))
                continue
            item = {'candidate': index, 't': t, 'parts': parts,
                    'statement': ''.join(target['units'][n - 1] for n in parts), 'sources': sources}
            seen[key] = item
            result.append(item)
        except (ValueError, KeyError, TypeError):
            errors.append({'candidate': index, 'code': 'habit_candidate_reference_invalid'})
    return result, errors


def judgments(raw, rows, space):
    checks = object_rows(raw, 'reviews')
    expected = {r['candidate'] for r in rows}
    results, errors = [], []
    if any(not isinstance(r, dict) or type(r.get('candidate')) is not int
           or r['candidate'] not in expected for r in checks):
        errors.append({'code': 'habit_review_unknown_candidate'})
    for row in rows:
        matches = [r for r in checks if isinstance(r, dict)
                   and type(r.get('candidate')) is int and r['candidate'] == row['candidate']]
        try:
            if len(matches) != 1:
                raise ValueError('habit_review_coverage')
            check = matches[0]
            if check.get('result') not in {'supported', 'insufficient', 'contradicted'}:
                raise ValueError('habit_review_result')
            reason = check.get('reason')
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError('habit_review_reason')
            if check['result'] == 'insufficient':
                # No claim is adopted. Optional source hints cannot turn this
                # completed negative outcome into another semantic retry.
                hints = check.get('sources', [])
                refs = list(dict.fromkeys(n for n in hints if type(n) is int and 1 <= n <= len(space))) if isinstance(hints, list) else []
            else:
                refs = numbers(check.get('sources', []), len(space), required=True)
            results.append({**row, 'result': check['result'], 'sources': refs, 'reason': reason})
        except ValueError as exc:
            errors.append({'candidate': row['candidate'], 'code': str(exc)})
    return results, errors


def report(request, results, space, snapshot):
    selections = [{'t': r['t'], 'claim': r['statement'], 'evidence': [{'n': n} for n in r['sources']]}
                  for r in results if r['result'] == 'supported']
    raw = {'habit_reviews': [{'q': 1, 'outcome': 'supported_no_change' if selections else 'insufficient',
                             'claims': selections, 'sources': []}]}
    assessment = habit_review.report_assessment(json.dumps(raw), [request], space, snapshot)
    if assessment['rejections'] or len(assessment['reports']) != 1:
        raise Pending('habit_adopted_report_invalid')
    return assessment['reports'][0]


async def run(state, requests, space, snapshot, checkpoint, *, source_date, run_id,
              transport=None, max_calls=4, max_provider_bytes=2000000, max_cost_cny=None):
    from .habit_review_cycle import fresh, unheld
    from .habit_cycle_recovery import attempts
    cycle = state.setdefault('habit_scoped_cycle', {'version': MODE, 'prompt_contract': MODE, 'components': {}})
    if cycle['version'] != MODE:
        raise ValueError('cycle_version_changed')
    if max_cost_cny is not None:
        if max_cost_cny != '8.00' or cycle.get('cost_limit_cny', max_cost_cny) != max_cost_cny:
            raise ValueError('cycle_cost_policy_invalid')
        cycle['cost_limit_cny'] = max_cost_cny
    elif cycle.get('cost_limit_cny') is not None:
        raise ValueError('cycle_cost_policy_missing')
    transport = transport or Transport(max_output=8192)
    reports, approved, decisions, deferred = [], [], [], []
    for request in requests:
        rid, record = request['id'], None
        try:
            if (request.get('output_contract') != local.SPAN_VERSION
                    or request.get('evidence_selection_contract') != local.MESSAGE_EVIDENCE):
                raise Pending('habit_full_message_contract_required')
            chosen = local.choices(request, snapshot)
            base, selected = batch.component(request, space, snapshot, [], source_date=source_date,
                run_id=run_id, canonical_payload=True, extraction_contract=EXTRACT)
            payload = json.loads(base.payload_json)
            # Number the full target losslessly, without sending its prose twice.
            for row, target in zip(payload['habit_review_requests'][0]['targets'], chosen):
                row['parts'] = [{'part': n, 'text': text} for n, text in enumerate(target['units'], 1)]
                row.pop('text', None)
            prompt = CognitionPrompt(EXTRACT, payload, stage='habit_extract', source_date=source_date,
                                     run_id=run_id, canonical_payload=True)
            binding = _digest({'request': request, 'wire': prompt.wire(), 'targets': chosen})
            record = cycle['components'].setdefault(rid, {'binding': binding, 'stages': {}})
            if record['binding'] != binding:
                raise Pending('cycle_input_changed')
            await asyncio.to_thread(fresh, request, selected, snapshot)
            unheld(request, record, selected)
            if record.get('status') == 'completed' and record.get('decision'):
                final = report(request, record['candidate_results'], selected, snapshot)
                reports.append(final)
                approved.append(rid)
                decisions.append(record['decision'])
                continue
            raw = await response(cycle, record, 'extract', prompt, transport, checkpoint,
                                 max_calls=max_calls, max_bytes=max_provider_bytes)
            rows, errors = candidates(raw, chosen, selected)
            record['candidates'] = rows
            results = []
            if rows:
                review = CognitionPrompt(REVIEW, {**payload, 'candidates': rows}, stage='habit_claim_review',
                    source_date=source_date, run_id=run_id, canonical_payload=True)
                raw = await response(cycle, record, 'review_initial', review, transport, checkpoint,
                                     max_calls=max_calls, max_bytes=max_provider_bytes)
                results, review_errors = judgments(raw, rows, selected)
                errors.extend(review_errors)
            await asyncio.to_thread(fresh, request, selected, snapshot)
            final = report(request, results, selected, snapshot)
            record['report_lineage'] = [final]
            unheld(request, record, selected)
            record.update(status='pending' if errors else 'completed', final_report=final,
                          candidate_results=results, execution_errors=errors)
            reports.append(final)
            approved.append(rid)  # The accepted subset is valid even if a sibling needs recovery.
            decisions.append({'id': rid, 'approved': True, 'contract': MODE,
                'approval_origin': 'once_candidate_review', 'reason_code': 'candidates_processed',
                'candidate_results': results, 'execution_errors': errors,
                'execution_complete': not errors, 'completion_scope': 'submitted_candidates'})
            record['decision'] = decisions[-1]
            if errors:
                deferred.append({'id': rid, 'reason': 'habit_candidate_execution_failed', 'errors': errors})
        except Exception as exc:
            reason = str(exc) if isinstance(exc, Pending) else type(exc).__name__
            deferred.append({'id': rid, 'reason': reason})
            if record is not None:
                record.update(status='pending', pending_reason=reason)
        finally:
            checkpoint()
    cycle.update(status='pending' if deferred else 'completed', approved_ids=approved,
        decisions=decisions, deferred=deferred,
        model_calls_reserved=sum(s['output'].get('request_dispatched') is not False for s, _ in attempts(cycle)))
    state.update(habit_review_reports=reports, habit_review_approved_ids=approved, habit_review_decisions=decisions)
    checkpoint()
    return cycle
