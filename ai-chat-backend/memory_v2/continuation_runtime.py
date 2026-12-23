"""Borrow the existing local scorer only for new candidate construction."""
from contextlib import contextmanager
import sys
import time

from .day_settlement_assembler import DaySettlementPlanAssembler, DaySettlementAssemblyError
from .day_settlement_candidates import DaySettlementCandidatePolicy

_WARMING_WAIT_SECONDS = 90.0
_WARMING_POLL_INTERVAL = 0.25


@contextmanager
def _borrow_recall_snapshot(*, wait_seconds=None, poll_interval=None):
    """Borrow the shadow recall service, waiting briefly if it is warming."""
    from .context_shadow import RecallIndexWarming, recall_service_snapshot, wait_for_recall_warmup

    resolved_wait = _WARMING_WAIT_SECONDS if wait_seconds is None else wait_seconds
    resolved_poll = _WARMING_POLL_INTERVAL if poll_interval is None else poll_interval
    deadline = time.monotonic() + max(0.0, resolved_wait)
    while True:
        cm = recall_service_snapshot()
        try:
            value = cm.__enter__()
        except RecallIndexWarming:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            step = min(remaining, resolved_poll)
            if not wait_for_recall_warmup(step):
                time.sleep(step)
            continue
        try:
            yield value
        except BaseException:
            if not cm.__exit__(*sys.exc_info()):
                raise
        else:
            cm.__exit__(None, None, None)
        return


def assemble_candidates(db_path, *, active_date, completed_before_active_date,
                        source_namespace='mainline', candidate_policy=None,
                        source=None, semantic_scorer=None):
    policy = candidate_policy or DaySettlementCandidatePolicy.for_active_date(active_date)
    kwargs = dict(active_date=active_date, completed_before_active_date=completed_before_active_date,
                  source_namespace=source_namespace, candidate_policy=policy)
    if not policy.semantic_candidates or semantic_scorer is not None:
        return DaySettlementPlanAssembler(db_path, source=source, semantic_scorer=semantic_scorer).assemble(**kwargs)
    try:
        with _borrow_recall_snapshot() as (service, _):
            if service.semantic_index is None:
                raise DaySettlementAssemblyError('continuation_semantic_not_ready')
            source = source or service.source
            model_id = service.semantic_index.model_id
        def score(query, texts):
            # Borrow per scoring batch, not for the entire day's SQL/assembly.
            # A service refresh can proceed between targets without changing
            # the scoring model midway through one frozen inventory.
            with _borrow_recall_snapshot() as (current, _):
                index = current.semantic_index
                if index is None or index.model_id != model_id:
                    raise DaySettlementAssemblyError('continuation_semantic_profile_changed')
                return index.score(query, texts)
        return DaySettlementPlanAssembler(db_path, source=source, semantic_scorer=score).assemble(**kwargs)
    except (RuntimeError, OSError, ValueError) as exc:
        raise DaySettlementAssemblyError('continuation_semantic_unavailable') from exc
