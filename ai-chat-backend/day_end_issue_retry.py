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


def _archive_failed_digestion(path: Path) -> bool:
    with books.LOCK:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("status") in _COMPLETED_DIGESTION_STATUSES:
            return False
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
        }
        attempts = state.setdefault("previous_attempts", [])
        if not isinstance(attempts, list):
            attempts = []
            state["previous_attempts"] = attempts
        attempts.append(snapshot)
        for key in _RETRY_CLEAR_KEYS:
            state.pop(key, None)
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
