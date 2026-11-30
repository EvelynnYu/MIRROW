"""One durable attempt per cycle stage; successful transport is not approval."""
from . import habit_batches as batch
from .habit_claim_review import ROUTE as REVIEW_ROUTE
from memory_v2.day_settlement_checkpoint import _digest


class Pending(ValueError):
    pass


class NotDispatched(Pending):
    """Only explicit local preflight failures, before calling the HTTP runner."""


class OutputError(Pending):
    """A known returned output failure, eligible only for the existing repair slot."""
    def __init__(self, raw, code):
        super().__init__(code)
        self.raw = raw
        self.details = {'code': code}


def compatible_json_return(output):
    """Reuse a complete saved response when local text parsing succeeds."""
    if (output.get('provider_status') != 'json_parse_error'
            or output.get('error_code') != 'content_is_not_json_object'
            or output.get('request_dispatched') is False
            or type(output.get('http_status')) is not int
            or not 200 <= output['http_status'] < 300
            or output.get('finish_reason') not in (None, '', 'stop')):
        return None
    from wander_manager.flash_structured import parse_json_object
    value = parse_json_object(output.get('raw'))
    if value is None:
        return None
    import json
    return json.dumps(value, ensure_ascii=False)


def returned_output(output, cycle, *, saved=False):
    compatible = compatible_json_return(output)
    if compatible is not None:
        output['format_compatibility'] = {'version': 'json-text-v1',
            'raw_digest': _digest(output['raw']), 'parsed_digest': _digest(compatible)}
        from .habit_cycle_recovery import reviewed_return
        return reviewed_return(output, fallback=compatible)
    from .habit_cycle_prompts import VERSION
    if cycle.get('prompt_contract') == VERSION and output.get('finish_reason') == 'content_filter':
        raise Pending('cycle_provider_not_ok')
    if (cycle.get('prompt_contract') == VERSION and output.get('request_dispatched') is not False
            and isinstance(output.get('raw'), str) and output['raw']
            and type(output.get('http_status')) is int and 200 <= output['http_status'] < 300):
        if (output.get('provider_status') == 'validation_error'
                and output.get('error_code') == 'output_incomplete'
                and output.get('finish_reason') in {'length', 'MAX_TOKENS', 'incomplete'}):
            raise OutputError(output['raw'], 'cycle_output_incomplete')
        if (output.get('provider_status') == 'json_parse_error'
                and output.get('error_code') == 'content_is_not_json_object'):
            raise OutputError(output['raw'], 'cycle_output_json')
    if output.get('provider_status') != 'ok' or 'raw' not in output:
        raise Pending('cycle_saved_output_unavailable' if saved else 'cycle_provider_not_ok')
    if not output['raw'] or output.get('request_dispatched') is False:
        raise Pending('cycle_provider_not_ok')
    from .habit_cycle_recovery import reviewed_return
    return reviewed_return(output)


class Transport(batch.Transport):
    def __init__(self, source=None, *, max_output=batch.MAX_OUTPUT):
        self.explicit_source = source
        self.max_output = max_output

    def measure(self, prompt):
        from api_sources.single_source import resolve_single_source
        self.source = self.explicit_source or resolve_single_source(
            REVIEW_ROUTE if prompt.stage == 'habit_claim_review' else batch.ROUTE, require_ready=False)
        return super().measure(prompt)

    async def __call__(self, prompt, measured):
        from api_sources.runner import run_structured_once
        from llm_client import LLM_LONG_TIMEOUT
        from llm_usage_scope import usage_metadata_scope
        try:
            if self.explicit_source is None:
                from api_sources.single_source import resolve_single_source
                resolve_single_source(REVIEW_ROUTE if prompt.stage == 'habit_claim_review' else batch.ROUTE)
            if self.measure(prompt) != measured:
                raise ValueError('changed')
        except Exception as exc:
            raise NotDispatched('cycle_local_preflight_failed') from exc
        route = REVIEW_ROUTE if prompt.stage == 'habit_claim_review' else batch.ROUTE
        with usage_metadata_scope(**prompt.transport_metadata(), cognition_run_id=prompt.run_id,
                                  source_date=prompt.source_date):
            return await run_structured_once(prompt.wire()[1], sources=[self.source], route=route,
                task_id='habit-scoped-cycle-'+measured['provider_hash'][:20], max_tokens=self.max_output,
                temperature=1.0, request_timeout=LLM_LONG_TIMEOUT,
                timeout_seconds=int(LLM_LONG_TIMEOUT.read or 600), json_mode=True,
                response_format=None, enable_thinking=None, stop_on_output_error=True, inspect_provider=False)


async def response(cycle, record, name, prompt, transport, checkpoint, *, max_calls, max_bytes):
    stages = record.setdefault('stages', {})
    wire = prompt.wire()
    binding = _digest(wire)
    saved = stages.get(name)
    measurement = transport.measure(prompt)
    if saved is not None:
        if saved['binding'] != binding or saved['measurement'] != measurement:
            raise Pending('cycle_stage_identity_changed')
        output = saved.get('output', {})
        if output and output.get('request_dispatched') is not False:
            if 'raw' not in output:
                raise Pending('cycle_saved_output_unavailable')
            if _digest(output['raw']) != output.get('raw_digest'):
                raise Pending('cycle_saved_output_changed')
            result = returned_output(output, cycle, saved=True)
            if output.get('format_compatibility'):
                checkpoint()
            return result
    from .habit_cycle_recovery import attempts
    used = sum(s['output'].get('request_dispatched') is not False for s, _ in attempts(cycle))
    if used >= max_calls:
        raise Pending('cycle_call_limit')
    if measurement['provider_bytes'] > max_bytes:
        raise Pending('cycle_complete_material_exceeds_limit')
    cost = None
    if cycle.get('cost_limit_cny') is not None:
        from .habit_cycle_cost import reserve
        cost = reserve(cycle, transport, measurement)
    if saved is None:
        saved = stages[name] = {'binding': binding, 'measurement': measurement, 'wire': wire}
    elif 'output' in saved:
        saved.setdefault('not_dispatched_history', []).append(saved['output'])
    saved['output'] = {'status': 'started'}
    if cost is not None:
        saved.update(cost_reserve_cny=cost[0], cost_started_at=cost[1], cost_rates_cny=cost[2])
    checkpoint()  # Claim before awaiting: cancellation is also an unknown send.
    try:
        from llm_usage_scope import usage_metadata_scope
        with usage_metadata_scope(cognition_recovery_generation=saved.get('recovery_generation', '')):
            result = await transport(prompt, measurement)
    except NotDispatched:
        saved['output'] = {'status': 'not_dispatched', 'request_dispatched': False,
                           'error_type': 'local_preflight_failed'}
        checkpoint()
        raise
    saved['output'] = {'status': 'returned', 'provider_status': result.status,
        'raw': result.raw_content, 'raw_digest': _digest(result.raw_content),
        'usage': result.usage, 'http_status': result.http_status,
        'request_dispatched': getattr(result, 'request_dispatched', None)}
    # Fixed diagnostics only; arbitrary provider error bodies stay out of this record.
    reason = getattr(result, 'finish_reason', None)
    code = getattr(result, 'error', None)
    if reason in {'stop', 'length', 'MAX_TOKENS', 'incomplete', 'content_filter'}:
        saved['output']['finish_reason'] = reason
    if code in {'output_incomplete', 'content_is_not_json_object', 'model_refusal', 'model_returned_no_content'}:
        saved['output']['error_code'] = code
    if cost is not None:
        from datetime import datetime, timezone
        from .habit_cycle_cost import estimate
        saved['cost_finished_at'] = datetime.now(timezone.utc).isoformat()
        saved['output']['cost_estimate_cny'] = estimate(result.usage or {}, saved['cost_started_at'], saved['cost_finished_at'], rates=saved.get('cost_rates_cny'))
    checkpoint()  # Parse errors never cause a second request.
    result = returned_output(saved['output'], cycle)
    if saved['output'].get('format_compatibility'):
        checkpoint()
    return result
