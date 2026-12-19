"""Low-frequency continuation-only lane; no batch encoding or scene reconstruction."""
import asyncio
from .day_settlement import DAY_SETTLEMENT_VERSION
from .day_settlement_runner import day_settlement_prompt_version
from .day_settlement_experiment import FlashDaySettlementModelAdapter
from .continuation_pages import run_continuation_pages
from .episode_node_continuation import episode_nodes_enabled, run_episode_node_continuation


async def run_continuation_day(store, *, active_date, source_namespace="mainline", max_model_calls=1,
                               explicit_retry=False, model_call=None, completed_before_active_date=None,
                               source=None, semantic_scorer=None, local_only=False):
    receipt = store.get_day_settlement_receipt_for_day(source_namespace=source_namespace,
        active_date=active_date, settlement_version=DAY_SETTLEMENT_VERSION,
        prompt_version=day_settlement_prompt_version(active_date))
    if receipt is None:
        return {"status": "continuation_missing_day_receipt", "request_count": 0,
                "temporary_commit_valid": False}
    replan = {"status": "not_needed"}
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
    node_report = {"status": "disabled", "model_call_count": 0, "accepted_count": 0, "usage": {}}
    if not local_only and max_model_calls > 0 and result.successful and source is not None and episode_nodes_enabled():
        try:
            node_report = await run_episode_node_continuation(
                store,
                active_date=active_date,
                source=source,
                source_namespace=source_namespace,
                model_call=model_call,
                scorer=semantic_scorer,
                max_model_calls=max(1, max_model_calls - result.model_call_count)
                if result.model_call_count < max_model_calls
                else max_model_calls,
            )
        except Exception as exc:
            node_report = {
                "status": "error",
                "error_code": type(exc).__name__,
                "model_call_count": 0,
                "accepted_count": 0,
                "usage": {},
            }
    base_usage = adapter.safe_usage() if hasattr(adapter, "safe_usage") else {}
    node_usage = node_report.get("usage") or {}
    combined_usage = {
        key: int(base_usage.get(key) or 0) + int(node_usage.get(key) or 0)
        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
    }
    return {"status": "ok" if result.successful else "continuation_" + result.status,
            "temporary_commit_valid": result.committed_page_count > 0 or result.status == 'complete',
            "request_count": result.model_call_count + int(node_report.get("model_call_count") or 0),
            "continuation_report": result.safe_dict(),
            "node_continuation_report": node_report,
            "replan_report": replan,
            "usage": combined_usage}
