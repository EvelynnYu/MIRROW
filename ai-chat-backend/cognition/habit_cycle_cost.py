"""Optional generic usage-estimate budget; deployments own their pricing."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from .habit_cycle_io import NotDispatched
from .habit_batches import MAX_OUTPUT


def configured_rates(model_id):
    # Only the explicitly budgeted habit-review cycle needs local prices.
    try:
        rates = json.loads(os.environ.get('MIRROW_HABIT_MODEL_RATES_CNY', '{}'))[model_id]
        values = {key: Decimal(str(rates[key])) for key in ('input', 'cached_input', 'output')}
        if any(not x.is_finite() or x < 0 for x in values.values()):
            raise ValueError('invalid rate')
        return values
    except (KeyError, IndexError, TypeError, ValueError, InvalidOperation):
        raise NotDispatched('cycle_model_rates_unconfigured') from None


def reserve(cycle, transport, measurement):
    source = getattr(transport, 'source', {})
    from .habit_cycle_prompts import output_limit
    max_output = measurement.get('max_output_requested', MAX_OUTPUT)
    if (not source or type(max_output) is not int
            or max_output != output_limit(cycle.get('prompt_contract'))):
        raise NotDispatched('cycle_cost_source_not_supported')
    used = Decimal(0)
    from .habit_cycle_recovery import attempts
    for stage, explicitly_archived in attempts(cycle):
        output = stage['output']
        if output.get('request_dispatched') is False:
            continue
        if output.get('cost_estimate_cny') is None:
            if not explicitly_archived or not stage.get('cost_reserve_cny'):
                raise NotDispatched('cycle_cost_unknown_previous_attempt')
            used += Decimal(stage['cost_reserve_cny'])
        else:
            used += Decimal(output['cost_estimate_cny'])
    rates = configured_rates(source['model']['id'])
    amount = ((measurement['provider_bytes'] + 4096) * max(rates['input'], rates['cached_input'])
              + max_output * rates['output']) / 1000000
    if used + amount > Decimal(cycle['cost_limit_cny']):
        raise NotDispatched('cycle_cost_limit')
    return str(amount), datetime.now(timezone.utc).isoformat(), {key: str(v) for key, v in rates.items()}


def estimate(usage, started_at, finished_at=None, *, rates=None):
    if not rates:
        return None
    p, o, h = (usage.get(k) for k in ('prompt_tokens', 'completion_tokens', 'prompt_cache_hit_tokens'))
    if any(type(v) is not int or v < 0 for v in (p, o, h)) or h > p:
        return None
    try:
        start = datetime.fromisoformat(started_at)
        end = datetime.fromisoformat(finished_at or started_at)
        if start.tzinfo is None or end.tzinfo is None or end < start:
            return None
        start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None
    value = ((p-h)*Decimal(rates['input']) + h*Decimal(rates['cached_input']) + o*Decimal(rates['output'])) / 1000000
    return str(value)


def summary(cycle):
    known, reserved, unknown = Decimal(0), Decimal(0), 0
    from .habit_cycle_recovery import attempts
    for stage, _ in attempts(cycle):
        output = stage['output']
        if output.get('request_dispatched') is False:
            continue
        if output.get('cost_estimate_cny') is None:
            unknown += 1
            reserved += Decimal(stage.get('cost_reserve_cny', '0'))
        else:
            known += Decimal(output['cost_estimate_cny'])
    return {'limit_cny': cycle['cost_limit_cny'], 'known_usage_estimate_cny': str(known),
            'unknown_attempts': unknown, 'unknown_reserve_cny': str(reserved),
            'basis': 'usage_estimate_not_billed_cost'}
