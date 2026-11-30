"""Borrow the existing local scorer only for new candidate construction."""
from .day_settlement_assembler import DaySettlementPlanAssembler, DaySettlementAssemblyError
from .day_settlement_candidates import DaySettlementCandidatePolicy


def assemble_candidates(db_path, *, active_date, completed_before_active_date,
                        source_namespace='mainline', candidate_policy=None,
                        source=None, semantic_scorer=None):
    policy = candidate_policy or DaySettlementCandidatePolicy.for_active_date(active_date)
    kwargs = dict(active_date=active_date, completed_before_active_date=completed_before_active_date,
                  source_namespace=source_namespace, candidate_policy=policy)
    if not policy.semantic_candidates or semantic_scorer is not None:
        return DaySettlementPlanAssembler(db_path, source=source, semantic_scorer=semantic_scorer).assemble(**kwargs)
    from .context_shadow import recall_service_snapshot
    try:
        with recall_service_snapshot() as (service, _):
            if service.semantic_index is None:
                raise DaySettlementAssemblyError('continuation_semantic_not_ready')
            source = source or service.source
            model_id = service.semantic_index.model_id
        def score(query, texts):
            # Borrow per scoring batch, not for the entire day's SQL/assembly.
            # A service refresh can proceed between targets without changing
            # the scoring model midway through one frozen inventory.
            with recall_service_snapshot() as (current, _):
                index = current.semantic_index
                if index is None or index.model_id != model_id:
                    raise DaySettlementAssemblyError('continuation_semantic_profile_changed')
                return index.score(query, texts)
        return DaySettlementPlanAssembler(db_path, source=source, semantic_scorer=score).assemble(**kwargs)
    except (RuntimeError, OSError, ValueError) as exc:
        raise DaySettlementAssemblyError('continuation_semantic_unavailable') from exc
