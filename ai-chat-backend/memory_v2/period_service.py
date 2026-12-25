"""Orchestration service for dual-subject multi-horizon Memory V2 periods."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .period_runner import (
    PeriodModelCall,
    plan_period_generation,
    run_period_generation,
)
from .periods import PeriodDateBasis, PeriodKind
from .store import MemoryV2Store


PERIOD_GENERATOR_VERSION = "period-v2-dual"
PERIOD_PROMPT_VERSION = "period-dual-p1"
DEFAULT_PERIOD_KINDS: tuple[PeriodKind, ...] = ("week", "month", "quarter", "year")
DEFAULT_PERIOD_SOURCE_IDS: tuple[str, ...] = ("direct_flash",)


async def managed_period_model_call(
    *,
    messages: list[dict[str, str]],
    schema_name: str,
    schema: dict[str, Any],
    max_tokens: int = 8192,
    source_ids: Sequence[str] | None = None,
) -> dict[str, Any] | str:
    """Invoke the configured memory_encoding queue without background-cost stalls."""

    from api_sources.config import resolve_chain
    from api_sources.runner import run_structured_once
    from llm_usage_scope import usage_scope
    from .source_notes_provider import _resolve_ordered_sources

    if source_ids is None:
        sources, timeout = await asyncio.to_thread(resolve_chain, "memory_encoding")
        if not sources:
            sources, timeout = await asyncio.to_thread(
                _resolve_ordered_sources,
                DEFAULT_PERIOD_SOURCE_IDS,
                route="memory_encoding",
            )
    else:
        sources, timeout = await asyncio.to_thread(
            _resolve_ordered_sources,
            tuple(source_ids),
            route="memory_encoding",
        )
        if not sources:
            sources, timeout = await asyncio.to_thread(resolve_chain, "memory_encoding")
    if not sources:
        raise RuntimeError("period_model_route_unconfigured")

    response_format = (
        {"type": "json_schema", "json_schema": {"name": schema_name, "schema": schema}}
        if schema_name
        else None
    )
    with usage_scope("memory_v2_period"):
        result = await run_structured_once(
            messages,
            temperature=0.0,
            max_tokens=max_tokens,
            route="memory_encoding",
            enable_thinking=False,
            sources=sources,
            timeout_seconds=max(180, int(timeout or 180)),
            json_mode=True,
            response_format=response_format,
            stop_on_output_error=False,
        )
    if result.status != "ok":
        raise RuntimeError(f"period_model_call_failed:{result.status}:{result.error}")
    if result.parsed is not None:
        return result.parsed
    return result.raw_content


async def run_due_period_updates(
    memory_db_path: str | Path,
    *,
    reference_date: str,
    namespace: str = "mainline",
    date_basis: PeriodDateBasis = "active_date",
    kinds: Sequence[PeriodKind] = DEFAULT_PERIOD_KINDS,
    max_candidates_per_kind: int | None = None,
    since_date: str | None = None,
    generator_version: str = PERIOD_GENERATOR_VERSION,
    prompt_version: str = PERIOD_PROMPT_VERSION,
    model_call: PeriodModelCall | None = None,
    facts_collector: Callable[[str, str], Mapping[str, Any]] | None = None,
    max_output_tokens: int = 8192,
) -> dict[str, Any]:
    """Generate any newly completed week/month/quarter/year summaries idempotently."""

    db_path = Path(memory_db_path).resolve()
    if not db_path.is_file():
        return {
            "status": "missing_db",
            "reference_date": reference_date,
            "counts_by_kind": {},
            "model_calls": 0,
            "committed_summary_ids": (),
            "blocked_by_kind": {},
            "errors_by_kind": {},
        }

    store = MemoryV2Store(db_path)
    caller = model_call or managed_period_model_call
    counts_by_kind: dict[str, dict[str, int]] = {}
    blocked_by_kind: dict[str, list[dict[str, str]]] = {}
    errors_by_kind: dict[str, str] = {}
    committed_ids: list[str] = []
    total_model_calls = 0

    for kind in kinds:
        plan = plan_period_generation(
            store,
            namespace=namespace,
            period_kind=kind,
            reference_date=reference_date,
            generator_version=generator_version,
            prompt_version=prompt_version,
            date_basis=date_basis,
            candidate_limit=max_candidates_per_kind,
            source_mode="direct_events",
            dual_subject=True,
            since_date=since_date,
        )
        if plan.blocked_periods:
            blocked_by_kind[kind] = [item.safe_dict() for item in plan.blocked_periods]
        if not plan.candidates:
            counts_by_kind[kind] = {
                "candidates": 0,
                "completed": 0,
                "current": plan.current_period_count,
                "model_calls": 0,
                "blocked": len(plan.blocked_periods),
            }
            continue
        try:
            run_result = await run_period_generation(
                store,
                plan,
                model_call=caller,
                max_output_tokens=max_output_tokens,
                facts_collector=facts_collector,
            )
        except Exception as exc:
            errors_by_kind[kind] = f"{type(exc).__name__}:{str(exc)[:120]}"
            counts_by_kind[kind] = {
                "candidates": len(plan.candidates),
                "completed": 0,
                "current": plan.current_period_count,
                "model_calls": 0,
                "blocked": len(plan.blocked_periods),
            }
            continue
        total_model_calls += run_result.model_call_count
        committed_ids.extend(run_result.period_summary_ids)
        counts_by_kind[kind] = {
            "candidates": run_result.candidate_count,
            "completed": run_result.completed_candidate_count,
            "current": plan.current_period_count + run_result.completed_candidate_count,
            "model_calls": run_result.model_call_count,
            "blocked": len(plan.blocked_periods),
        }

    if errors_by_kind:
        status = "partial_error" if committed_ids else "error"
    elif blocked_by_kind:
        status = "updated_with_blocked" if committed_ids else "blocked"
    else:
        status = "updated" if committed_ids else "up_to_date"

    return {
        "status": status,
        "reference_date": reference_date,
        "counts_by_kind": counts_by_kind,
        "model_calls": total_model_calls,
        "committed_summary_ids": tuple(committed_ids),
        "blocked_by_kind": blocked_by_kind,
        "errors_by_kind": errors_by_kind,
    }


__all__ = [
    "DEFAULT_PERIOD_KINDS",
    "DEFAULT_PERIOD_SOURCE_IDS",
    "PERIOD_GENERATOR_VERSION",
    "PERIOD_PROMPT_VERSION",
    "managed_period_model_call",
    "run_due_period_updates",
]
