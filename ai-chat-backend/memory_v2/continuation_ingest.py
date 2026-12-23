"""Low-frequency continuation-only lane; no batch encoding or scene reconstruction."""
import asyncio
import os
from .day_settlement import DAY_SETTLEMENT_VERSION
from .day_settlement_runner import day_settlement_prompt_version
from .day_settlement_experiment import FlashDaySettlementModelAdapter
from .continuation_pages import run_continuation_pages
from .episode_node_continuation import episode_nodes_enabled, run_episode_node_continuation

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_NODE_OK_STATUSES = frozenset(
    {
        "disabled",
        "completed",
        "partial",
        "cached",
        "no_nodes",
        "no_pairs",
        "budget_exhausted",
        "scorer_unavailable",
    }
)


def legacy_continuation_enabled() -> bool:
    """Legacy continuation_pages writes are retired by default unless explicitly enabled."""
    raw = os.environ.get("MIRROW_MEMORY_V2_LEGACY_CONTINUATION", "0").strip().casefold()
    return raw in _TRUE_VALUES


async def run_continuation_day(store, *, active_date, source_namespace="mainline", max_model_calls=1,
                               explicit_retry=False, model_call=None, completed_before_active_date=None,
                               source=None, semantic_scorer=None, local_only=False):
    replan = {"status": "not_needed"}
    run_legacy = bool(local_only or legacy_continuation_enabled())
    if run_legacy:
        receipt = store.get_day_settlement_receipt_for_day(source_namespace=source_namespace,
            active_date=active_date, settlement_version=DAY_SETTLEMENT_VERSION,
            prompt_version=day_settlement_prompt_version(active_date))
        if receipt is None:
            return {"status": "continuation_missing_day_receipt", "request_count": 0,
                    "temporary_commit_valid": False}
        if not local_only and completed_before_active_date is not None and active_date in await asyncio.to_thread(
                store.list_continuation_replan_dates, source_namespace=source_namespace,
                before_active_date=completed_before_active_date, target_active_dates=(active_date,),
                routine_only=not explicit_retry):
            from .continuation_replan import prepare_continuation_replan
            try:
                replan = await asyncio.to_thread(prepare_continuation_replan, store, active_date=active_date,
                    source_namespace=source_namespace, completed_before_active_date=completed_before_active_date,
                    source=source, semantic_scorer=semantic_scorer)
            except Exception as exc:
                return {"status": "continuation_replan_error", "request_count": 0, "temporary_commit_valid": False,
                        "error_code": type(exc).__name__}
        adapter = model_call or FlashDaySettlementModelAdapter(usage_tag="memory_v2_continuation_pages", authority_source=source)
        result = await run_continuation_pages(store, settlement_id=receipt["id"], model_call=adapter,
                                            max_model_calls=0 if local_only else max_model_calls,
                                            explicit_retry=explicit_retry, local_only=local_only)
        base_usage = dict(adapter.safe_usage() or {}) if hasattr(adapter, "safe_usage") else {}
        legacy_report = result.safe_dict()
        legacy_calls = int(result.model_call_count)
        legacy_ok = bool(result.successful)
        legacy_status = str(result.status)
        legacy_committed = result.committed_page_count > 0 or result.status == "complete"
    else:
        base_usage = {}
        legacy_report = {"status": "disabled", "model_call_count": 0, "committed_page_count": 0}
        legacy_calls = 0
        legacy_ok = True
        legacy_status = "disabled"
        legacy_committed = False

    node_report = {
        "status": "disabled",
        "model_call_count": 0,
        "unknown_call_count": 0,
        "accepted_count": 0,
        "usage": {},
    }
    remaining_calls = max(0, int(max_model_calls) - legacy_calls)
    if not local_only and legacy_ok and source is not None and episode_nodes_enabled():
        try:
            node_report = await run_episode_node_continuation(
                store,
                active_date=active_date,
                source=source,
                source_namespace=source_namespace,
                model_call=model_call,
                scorer=semantic_scorer,
                max_model_calls=remaining_calls,
                explicit_retry=explicit_retry,
            )
        except Exception as exc:
            dispatched = getattr(exc, "request_dispatched", None) is True
            node_report = {
                "status": "dispatch_unknown" if dispatched else "error",
                "error_code": type(exc).__name__,
                "request_dispatched": dispatched,
                "model_call_count": 1 if dispatched else 0,
                "unknown_call_count": 1 if dispatched else 0,
                "accepted_count": 0,
                "usage": {},
            }
    node_usage = node_report.get("usage") or {}
    combined_usage = {
        key: int(base_usage.get(key) or 0) + int(node_usage.get(key) or 0)
        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
    }
    node_status = str(node_report.get("status") or "error")
    unknown_calls = int(node_report.get("unknown_call_count") or 0)
    total_calls = legacy_calls + int(node_report.get("model_call_count") or 0)
    if not legacy_ok:
        top_status = "continuation_" + legacy_status
    elif node_status not in _NODE_OK_STATUSES:
        top_status = "node_continuation_" + node_status
    else:
        top_status = "ok"
    return {"status": top_status,
            "temporary_commit_valid": legacy_committed if run_legacy else (node_status in _NODE_OK_STATUSES),
            "request_count": total_calls,
            "total_model_call_count": total_calls,
            "unknown_call_count": unknown_calls,
            "continuation_report": legacy_report,
            "node_continuation_report": node_report,
            "replan_report": replan,
            "usage": combined_usage}
