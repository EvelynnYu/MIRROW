"""Explicit operator-triggered single-issue retry for day-end failures."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cognition import books, brief, maintenance
from cognition.digestion_prompt import VERSION as DIGESTION_VERSION
from day_end_issues import listing as list_day_end_issues
from event_chronicle import get_global_chronicle
from llm_client import call_llm_flash_for_long_text
from memory_v2 import online_ingest
from shared_state import get_active_session_id, get_latest_persona_prompt
from social_feed import get_social_feed_store
from topic_end_social_feed import daily_diary_material, decide_daily_social_post

_BOOK_LANES = frozenset({"self", "interest", "other", "world"})
_SUPPORTED_RETRY_LANES = _BOOK_LANES | {"brief", "memory_v2", "social_feed_summary"}
_NON_RETRYABLE_CODE_HINTS: dict[str, str] = {
    "book_changes_pending": "已有词条待核对，不适合直接重试，需人工核查。",
    "brief_themes_pending": "认知简版还有主题待核对，不适合直接重试，需人工核查。",
    "candidate_review": "有效候选已处理，仅剩引用未通过项待核查，不适合直接重试。",
    "topic_annotation_review": "正文已完成，附加主题分类待复核，不适合直接重试。",
    "invalid_references": "候选来源引用缺失或无法定位，需人工复核，不适合直接重试。",
    "validation_rejected": "模型候选未通过来源或结构校验，需人工复核，不适合直接重试。",
    "output_result_unknown": "上次调用结果与计费状态未知，暂不开放一键重试，请先核查原返回。",
    "output_truncated": "上次输出触发长度上限，直接重试大概率再次截断并重复扣费，需先排查。",
    "output_retry_exhausted": "本阶段调用预算已用尽，直接重试会继续扣费，需先排查原因。",
    "local_storage_permission": "本地文件权限异常，需先检查本机权限；已保存的模型返回会在修复后复用。",
    "legacy_source_material_unresolved": "历史来源清单不一致，已暂停自动重建，需先人工核验。",
    "staging_error": "历史来源同步异常，需先核查原回执，不建议直接重试。",
}
_RETRY_CLEAR_KEYS = (
    "output",
    "plans",
    "pending_changes",
    "notes",
    "accepted",
    "error_code",
    "error_type",
)
_COMPLETED_DIGESTION_STATUSES = frozenset({"completed", "completed_with_rejections"})


def retry_policy(issue: dict[str, Any]) -> dict[str, Any]:
    """Return whether a day-end issue allows one-click retry and an operator hint."""
    if issue.get("resolved"):
        return {"retryable": False, "retry_hint": ""}
    lane = str(issue.get("lane") or "")
    code = str(issue.get("code") or "")
    if lane not in _SUPPORTED_RETRY_LANES:
        return {
            "retryable": False,
            "retry_hint": "该通道暂不支持面板一键重试，请检查日志或交给助手处理。",
        }
    if code in _NON_RETRYABLE_CODE_HINTS:
        return {
            "retryable": False,
            "retry_hint": _NON_RETRYABLE_CODE_HINTS[code],
        }
    if lane in _BOOK_LANES:
        hint = "仅重跑这一路并复用已成功的其他书；会发起一次模型调用（按当次计费）。"
    elif lane == "brief":
        hint = "仅刷新认知简版，不重跑三书；会发起模型调用（按当次计费）。"
    elif lane == "memory_v2":
        hint = "仅从失败批次续跑，已成功批次不重跑；新调用按当次计费。"
    else:
        hint = "仅重跑当日朋友圈收尾；若已有决定不调模型，否则按单次调用计费。"
    return {"retryable": True, "retry_hint": hint}


def _find_unresolved_issue(issue_id: str) -> dict[str, Any]:
    data = list_day_end_issues()
    for item in data.get("issues") or []:
        if item.get("id") == issue_id:
            if item.get("resolved"):
                raise ValueError("该日结问题已解决，无需重试。")
            return dict(item)
    raise LookupError(f"未找到日结问题: {issue_id}")


def _latest_daily_run(source_date: str) -> dict[str, Any] | None:
    daily_dir = maintenance.folder() / "daily_runs"
    if not daily_dir.exists():
        return None
    matches: list[tuple[int, str, str, dict[str, Any]]] = []
    for path in daily_dir.glob("*.json"):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(state, dict) or state.get("source_date") != source_date:
            continue
        is_active = 1 if (not state.get("superseded") and state.get("status") != "superseded") else 0
        matches.append((is_active, str(state.get("started_at") or ""), path.name, state))
    if not matches:
        return None
    matches.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    return matches[0][3]


def _locate_digestion_files(source_date: str, domain: str, daily_id: str) -> list[Path]:
    digestion_dir = maintenance.folder() / "digestion_runs"
    if not digestion_dir.exists():
        return []
    if daily_id:
        rid = maintenance.digest({"daily": daily_id, "book": domain, "contract": DIGESTION_VERSION})
        exact = digestion_dir / f"{rid}.json"
        if exact.exists():
            return [exact]
    matched: list[tuple[str, str, Path]] = []
    for path in digestion_dir.glob("*.json"):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(state, dict):
            continue
        if state.get("source_date") != source_date or state.get("domain") != domain:
            continue
        if state.get("status") in _COMPLETED_DIGESTION_STATUSES:
            continue
        matched.append((str(state.get("started_at") or ""), path.name, path))
    matched.sort(reverse=True)
    return [row[2] for row in matched]


def _material_snapshot_is_stale(domain: str, material: Any) -> bool:
    if not domain or domain not in books.DOMAINS or not isinstance(material, dict):
        return False
    frozen = material.get("snapshot")
    if not isinstance(frozen, list):
        return False
    frozen_sig = {
        (str(e.get("entry_id") or ""), str(e.get("name") or ""), str(e.get("revision") or ""))
        for e in frozen
        if isinstance(e, dict)
    }
    current_sig = {
        (str(e.get("entry_id") or ""), str(e.get("name") or ""), str(e.get("revision") or ""))
        for e in books.catalog(domain)
    }
    return frozen_sig != current_sig


def _archive_failed_digestion(path: Path) -> bool:
    with books.LOCK:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("status") in _COMPLETED_DIGESTION_STATUSES:
            return False
        domain = str(state.get("domain") or "")
        refresh_material = (state.get("error_code") == "revision_conflict") or _material_snapshot_is_stale(
            domain, state.get("material")
        )
        snapshot = {
            "archived_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": state.get("status"),
            "error_code": state.get("error_code"),
            "error_type": state.get("error_type"),
            "output": state.get("output"),
            "plans": state.get("plans"),
            "pending_changes": state.get("pending_changes"),
            "notes": state.get("notes"),
            "accepted": state.get("accepted"),
            "material_refreshed": refresh_material,
        }
        attempts = state.setdefault("previous_attempts", [])
        if not isinstance(attempts, list):
            attempts = []
            state["previous_attempts"] = attempts
        attempts.append(snapshot)
        for key in _RETRY_CLEAR_KEYS:
            state.pop(key, None)
        if refresh_material:
            state.pop("material", None)
        state["status"] = "retrying"
        books.atomic_text(path, json.dumps(state, ensure_ascii=False))
        return True


def _prepare_book_retry(date: str, lane: str) -> tuple[str, int]:
    domain = "self" if lane == "interest" else lane
    daily_run = _latest_daily_run(date)
    daily_id = str(daily_run.get("id") or "") if daily_run else ""
    session_id = str((daily_run or {}).get("session_id") or "") or get_active_session_id()
    if not session_id:
        raise ValueError(f"缺少 {date} 主会话信息，无法重试认知整理。")
    archived = 0
    for path in _locate_digestion_files(date, domain, daily_id):
        if _archive_failed_digestion(path):
            archived += 1
    return session_id, archived


async def retry_issue(issue_id: str) -> dict[str, Any]:
    """Explicitly retry an unresolved day-end issue and refresh issue state."""
    issue = await asyncio.to_thread(_find_unresolved_issue, issue_id)
    lane = str(issue.get("lane") or "")
    date = str(issue.get("date") or "")
    policy = retry_policy(issue)
    if not policy["retryable"]:
        raise ValueError(policy["retry_hint"] or f"该通道暂不支持一键重试: {lane}")

    if lane in _BOOK_LANES:
        session_id, archived_count = await asyncio.to_thread(_prepare_book_retry, date, lane)
        daily_result = await maintenance.run_for_date(date, session_id, call_llm_flash_for_long_text)
        summary: dict[str, Any] = {
            "status": (daily_result or {}).get("status", "completed")
            if isinstance(daily_result, dict)
            else "completed",
            "archived_attempts": archived_count,
        }
    elif lane == "brief":
        brief_result = await brief.refresh(call_llm_flash_for_long_text, source_date=date, force=True)
        summary = dict(brief_result) if isinstance(brief_result, dict) else {"status": str(brief_result)}
    elif lane == "memory_v2":
        cutoff = (datetime.fromisoformat(date).date() + timedelta(days=1)).isoformat()
        ingest_result = await online_ingest.ingest_completed_days_from_environment(
            completed_before_active_date=cutoff,
            trigger="explicit_issue_retry",
            explicit_retry=True,
            target_active_dates=[date],
        )
        summary = ingest_result.safe_dict()
    elif lane == "social_feed_summary":
        store = get_social_feed_store()
        existing = await store.get_daily_summary_decision(date)
        if existing is not None:
            summary = {"status": "already_decided", "action": existing.get("action")}
        else:
            entry = await asyncio.to_thread(get_global_chronicle().get_diary_entry_by_date, date)
            if entry is None or not str(entry.content or "").strip():
                raise ValueError(f"缺少 {date} 日记，无法重试朋友圈收尾。")
            material = daily_diary_material(entry, date)
            summary = await decide_daily_social_post(
                target_date=date,
                diary_content=entry.content,
                current_body_facts=material["current_body_facts"],
                diary_body_updated=material["body_updated"],
                persona_prompt=get_latest_persona_prompt() or "你是 AI。",
                flash_llm_func=call_llm_flash_for_long_text,
                store=store,
            )
    else:
        raise ValueError(f"该通道暂不支持一键重试: {lane}")

    await asyncio.to_thread(list_day_end_issues)
    return {
        "ok": True,
        "issue_id": issue_id,
        "lane": lane,
        "date": date,
        "result": summary,
    }
