"""Isolated tests for explicit day-end issue retry dispatch and archival."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from cognition import books, digestion, maintenance
from cognition.digestion_prompt import VERSION as DIGESTION_VERSION
import day_end_issue_retry
import day_end_issues
from routers import system_router


class DayEndIssueRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_and_resolved_issues_reject_cleanly(self):
        with patch.object(
            day_end_issue_retry,
            "list_day_end_issues",
            return_value={"issues": [{"id": "done-1", "lane": "brief", "date": "2026-12-05", "resolved": True}]},
        ):
            with self.assertRaises(LookupError):
                await day_end_issue_retry.retry_issue("missing-1")
            with self.assertRaises(ValueError):
                await day_end_issue_retry.retry_issue("done-1")

            with self.assertRaises(HTTPException) as missing_exc:
                await system_router.retry_day_end_issue("missing-1")
            self.assertEqual(404, missing_exc.exception.status_code)

            with self.assertRaises(HTTPException) as resolved_exc:
                await system_router.retry_day_end_issue("done-1")
            self.assertEqual(409, resolved_exc.exception.status_code)

    async def test_three_book_retry_archives_failed_digestion_preserves_material_and_runs_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daily_dir = root / "daily_runs"
            digestion_dir = root / "digestion_runs"
            daily_dir.mkdir(parents=True)
            digestion_dir.mkdir(parents=True)

            date = "2026-12-05"
            daily_id = "daily-abc"
            (daily_dir / f"{daily_id}.json").write_text(
                json.dumps(
                    {
                        "id": daily_id,
                        "source_date": date,
                        "session_id": "sess-main",
                        "started_at": "2026-12-06T03:00:00+08:00",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            rid = maintenance.digest({"daily": daily_id, "book": "self", "contract": DIGESTION_VERSION})
            digestion_path = digestion_dir / f"{rid}.json"
            original_material = {"messages": [{"role": "user", "content": "raw evidence"}], "entries": []}
            digestion_path.write_text(
                json.dumps(
                    {
                        "id": rid,
                        "daily_id": daily_id,
                        "domain": "self",
                        "source_date": date,
                        "session_id": "sess-main",
                        "contract": DIGESTION_VERSION,
                        "status": "error",
                        "error_code": "invalid_json",
                        "error_type": "ProviderError",
                        "material": original_material,
                        "output": {"status": "error", "raw_text": "bad"},
                        "plans": [],
                        "pending_changes": [{"target": "E1"}],
                        "notes": ["old note"],
                        "accepted": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            issues = [{"id": "issue-interest", "lane": "interest", "date": date, "resolved": False}]
            run_mock = AsyncMock(return_value={"status": "completed", "lane_results": {"self": {"status": "completed"}}})
            list_mock = patch.object(day_end_issue_retry, "list_day_end_issues", return_value={"issues": issues})
            with list_mock, patch.object(maintenance, "folder", return_value=root), patch.object(
                maintenance, "run_for_date", run_mock
            ):
                resp = await system_router.retry_day_end_issue("issue-interest")

            self.assertTrue(resp["ok"])
            self.assertEqual("interest", resp["lane"])
            self.assertEqual(1, resp["result"]["archived_attempts"])
            run_mock.assert_awaited_once_with(
                date, "sess-main", day_end_issue_retry.call_llm_flash_for_long_text
            )

            updated = json.loads(digestion_path.read_text(encoding="utf-8"))
            self.assertEqual("retrying", updated["status"])
            self.assertEqual(original_material, updated["material"])
            for cleared in ("output", "plans", "pending_changes", "notes", "accepted", "error_code", "error_type"):
                self.assertNotIn(cleared, updated)
            self.assertEqual(1, len(updated["previous_attempts"]))
            archived = updated["previous_attempts"][0]
            self.assertEqual("error", archived["status"])
            self.assertEqual("invalid_json", archived["error_code"])
            self.assertEqual({"status": "error", "raw_text": "bad"}, archived["output"])

    async def test_brief_retry_calls_force_refresh(self):
        issues = [{"id": "issue-brief", "lane": "brief", "date": "2026-12-05", "resolved": False}]
        refresh_mock = AsyncMock(return_value={"status": "completed", "version": "cognition-brief-v24"})
        with patch.object(day_end_issue_retry, "list_day_end_issues", return_value={"issues": issues}), patch.object(
            day_end_issue_retry.brief, "refresh", refresh_mock
        ):
            resp = await day_end_issue_retry.retry_issue("issue-brief")

        self.assertTrue(resp["ok"])
        self.assertEqual("brief", resp["lane"])
        self.assertEqual("completed", resp["result"]["status"])
        refresh_mock.assert_awaited_once_with(
            day_end_issue_retry.call_llm_flash_for_long_text,
            source_date="2026-12-05",
            force=True,
        )

    async def test_memory_v2_retry_passes_explicit_retry_and_cutoff(self):
        class FakeResult:
            def safe_dict(self):
                return {"status": "completed", "processed_active_dates": ["2026-12-05"]}

        issues = [{"id": "issue-mv2", "lane": "memory_v2", "date": "2026-12-05", "resolved": False}]
        ingest_mock = AsyncMock(return_value=FakeResult())
        with patch.object(day_end_issue_retry, "list_day_end_issues", return_value={"issues": issues}), patch.object(
            day_end_issue_retry.online_ingest, "ingest_completed_days_from_environment", ingest_mock
        ):
            resp = await day_end_issue_retry.retry_issue("issue-mv2")

        self.assertTrue(resp["ok"])
        self.assertEqual("memory_v2", resp["lane"])
        self.assertEqual(["2026-12-05"], resp["result"]["processed_active_dates"])
        ingest_mock.assert_awaited_once_with(
            completed_before_active_date="2026-12-06",
            trigger="explicit_issue_retry",
            explicit_retry=True,
            target_active_dates=["2026-12-05"],
        )

    async def test_retry_policy_allows_transient_and_blocks_unsafe_or_unsupported(self):
        for issue in (
            {"lane": "self", "code": "book_no_changes_object", "resolved": False},
            {"lane": "world", "code": "request_timeout", "resolved": False},
            {"lane": "brief", "code": "brief_refresh_failed", "resolved": False},
            {"lane": "memory_v2", "code": "memory_encoding_failed", "resolved": False},
            {"lane": "social_feed_summary", "code": "call_failed", "resolved": False},
        ):
            policy = day_end_issue_retry.retry_policy(issue)
            self.assertTrue(policy["retryable"], issue)
            self.assertTrue(policy["retry_hint"], issue)

        for issue in (
            {"lane": "self", "code": "output_result_unknown", "resolved": False},
            {"lane": "world", "code": "output_truncated", "resolved": False},
            {"lane": "other", "code": "book_changes_pending", "resolved": False},
            {"lane": "brief", "code": "brief_themes_pending", "resolved": False},
            {"lane": "habit", "code": "habit_review_pending", "resolved": False},
            {"lane": "diary_generation", "code": "task_failed", "resolved": False},
        ):
            policy = day_end_issue_retry.retry_policy(issue)
            self.assertFalse(policy["retryable"], issue)
            self.assertTrue(policy["retry_hint"], issue)

        resolved_policy = day_end_issue_retry.retry_policy(
            {"lane": "self", "code": "book_no_changes_object", "resolved": True}
        )
        self.assertEqual({"retryable": False, "retry_hint": ""}, resolved_policy)

    async def test_retry_issue_rejects_blocked_codes_via_http_409(self):
        blocked = [
            {"id": "unknown-1", "lane": "self", "date": "2026-12-26", "code": "output_result_unknown", "resolved": False},
            {"id": "pending-1", "lane": "other", "date": "2026-12-26", "code": "book_changes_pending", "resolved": False},
        ]
        with patch.object(day_end_issue_retry, "list_day_end_issues", return_value={"issues": blocked}):
            for issue in blocked:
                with self.assertRaises(ValueError):
                    await day_end_issue_retry.retry_issue(issue["id"])
                with self.assertRaises(HTTPException) as exc_info:
                    await system_router.retry_day_end_issue(issue["id"])
                self.assertEqual(409, exc_info.exception.status_code)

    async def test_day_end_issues_listing_attaches_retry_policy_to_grouped_and_ungrouped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runs_dir = root / "data/cognition_maintenance/daily_runs"
            runs_dir.mkdir(parents=True)
            (runs_dir / "run_self.json").write_text(
                json.dumps(
                    {
                        "id": "root-self",
                        "source_date": "2026-12-26",
                        "book_contract": "three-book-digestion-v1",
                        "lanes": {"self": "error", "interest": "error"},
                        "lane_errors": {
                            "self": {"code": "book_no_changes_object"},
                            "interest": {"code": "book_no_changes_object"},
                        },
                        "completed_at": "2026-12-27T02:00:00+08:00",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (runs_dir / "run_habit_1.json").write_text(
                json.dumps(
                    {
                        "id": "root-h1",
                        "source_date": "2026-12-24",
                        "habit_review": {"completed": 0, "pending": 2},
                        "lanes": {"world": "completed"},
                        "completed_at": "2026-12-25T02:00:00+08:00",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (runs_dir / "run_habit_2.json").write_text(
                json.dumps(
                    {
                        "id": "root-h2",
                        "source_date": "2026-12-25",
                        "habit_review": {"completed": 0, "pending": 3},
                        "lanes": {"world": "completed"},
                        "completed_at": "2026-12-26T02:00:00+08:00",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.object(day_end_issues, "ROOT", root), patch(
                "memory_v2.online_ingest.configuration_from_environment", return_value=None
            ):
                result = day_end_issues.listing()

            by_label = {item["label"]: item for item in result["issues"]}
            self.assertIn("自我书（含兴趣）", by_label)
            self.assertTrue(by_label["自我书（含兴趣）"]["retryable"])
            self.assertIn("仅重跑这一路", by_label["自我书（含兴趣）"]["retry_hint"])
            self.assertIn("习惯复核待办", by_label)
            self.assertFalse(by_label["习惯复核待办"]["retryable"])
            self.assertIn("暂不支持", by_label["习惯复核待办"]["retry_hint"])

    async def test_archive_failed_digestion_refreshes_material_only_when_stale_or_revision_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_entries = [{"entry_id": "e1", "name": "作息偏好", "revision": "rev-new"}]

            stale_path = root / "stale.json"
            stale_path.write_text(
                json.dumps(
                    {
                        "id": "r-stale",
                        "domain": "self",
                        "status": "error",
                        "error_code": "call_failed",
                        "material": {"snapshot": [{"entry_id": "e1", "name": "作息偏好", "revision": "rev-old"}]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            conflict_path = root / "conflict.json"
            conflict_path.write_text(
                json.dumps(
                    {
                        "id": "r-conflict",
                        "domain": "self",
                        "status": "error",
                        "error_code": "revision_conflict",
                        "material": {"snapshot": live_entries},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            fresh_path = root / "fresh.json"
            fresh_path.write_text(
                json.dumps(
                    {
                        "id": "r-fresh",
                        "domain": "self",
                        "status": "error",
                        "error_code": "invalid_json",
                        "material": {"snapshot": live_entries, "messages": ["keep"]},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            with patch.object(books, "catalog", return_value=live_entries):
                self.assertTrue(day_end_issue_retry._archive_failed_digestion(stale_path))
                self.assertTrue(day_end_issue_retry._archive_failed_digestion(conflict_path))
                self.assertTrue(day_end_issue_retry._archive_failed_digestion(fresh_path))

            stale_state = json.loads(stale_path.read_text(encoding="utf-8"))
            self.assertNotIn("material", stale_state)
            self.assertTrue(stale_state["previous_attempts"][0]["material_refreshed"])

            conflict_state = json.loads(conflict_path.read_text(encoding="utf-8"))
            self.assertNotIn("material", conflict_state)
            self.assertTrue(conflict_state["previous_attempts"][0]["material_refreshed"])

            fresh_state = json.loads(fresh_path.read_text(encoding="utf-8"))
            self.assertIn("material", fresh_state)
            self.assertFalse(fresh_state["previous_attempts"][0]["material_refreshed"])

    async def test_digestion_run_rebuilds_material_when_cleared_for_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "digestion_runs").mkdir(parents=True)
            rid = maintenance.digest({"daily": "daily-1", "book": "self", "contract": DIGESTION_VERSION})
            path = root / "digestion_runs" / f"{rid}.json"
            path.write_text(
                json.dumps(
                    {
                        "id": rid,
                        "daily_id": "daily-1",
                        "domain": "self",
                        "source_date": "2026-12-26",
                        "session_id": "sess-main",
                        "contract": DIGESTION_VERSION,
                        "status": "retrying",
                        "items": ["item-already-committed"],
                        "previous_attempts": [{"status": "error", "error_code": "revision_conflict"}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            fresh_material = {
                "snapshot": [{"entry_id": "e1", "name": "作息偏好", "revision": "rev-new"}],
                "source_map": [],
                "payload": {},
                "messages": [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": '{"book":"self","fresh":true}'},
                ],
            }
            prepare_calls = 0

            def prepare():
                nonlocal prepare_calls
                prepare_calls += 1
                return fresh_material

            llm_mock = AsyncMock(return_value={"content": '{"changes": []}', "finish_reason": "stop"})
            with patch.object(maintenance, "folder", return_value=root), patch(
                "cognition.digestion_review.review", return_value=([], [], [], 0)
            ):
                result = await digestion.run(
                    "self",
                    llm_mock,
                    daily_id="daily-1",
                    source_date="2026-12-26",
                    session_id="sess-main",
                    prepare=prepare,
                )

            self.assertEqual(1, prepare_calls)
            self.assertEqual("completed", result["status"])
            self.assertEqual(fresh_material, result["material"])
            self.assertEqual(["item-already-committed"], result["items"])


if __name__ == "__main__":
    unittest.main()
