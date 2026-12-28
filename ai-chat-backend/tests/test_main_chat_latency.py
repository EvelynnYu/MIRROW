"""Main-chat latency guards without providers or production writes."""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from affect.service import AffectService
from behavior_scheduler.scheduler import BehaviorScheduler
from context_builder.builder import ContextBuilder
from context_builder.recipes import Recipe, RecipeSection


class AffectProjectionReadTests(unittest.TestCase):
    def test_expired_history_skips_root_reads_but_live_roots_are_checked(self):
        def component(identity, timestamp):
            return {
                "component_id": identity, "status": "active",
                "initial_intensity": .8, "half_life_seconds": 3600,
                "last_reinforced_at": timestamp,
                "source_refs": [{"source_id": identity, "relation": "causal"}],
            }

        store = MagicMock()
        store.list_components.return_value = [
            component("old", "2026-10-01T12:00:00+08:00"),
            component("valid", "2026-10-08T12:00:00+08:00"),
            component("deleted", "2026-10-08T12:00:00+08:00"),
        ]
        store.get_source_revisions_batch.side_effect = lambda keys: {
            key: {"status": "active"} for key in keys if key[1] != "deleted"
        }
        service = AffectService(store=store)
        at = "2026-10-08T12:00:00+08:00"

        with patch("affect.service.reported_state", side_effect=lambda _db, _dir, comp, **_: dict(comp)):
            live = service._v2_components("k_self", now=at)
            self.assertEqual(["valid"], [item["component_id"] for item in live])
            checked_ids = {key[1] for key in store.get_source_revisions_batch.call_args.args[0]}
            self.assertEqual({"valid", "deleted"}, checked_ids)

            # Reinforcement still needs expired components with valid sources.
            all_valid = service._v2_components("k_self", now=at, include_expired=True)
            self.assertEqual({"old", "valid"}, {item["component_id"] for item in all_valid})


class SharedEmotionReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_projection_per_build_and_fresh_projection_on_next_build(self):
        service = MagicMock()
        service.get_v2_projection.side_effect = [
            {"renderer_self": "自身投影一", "renderer_resonance": "共振投影一"},
            {"renderer_self": "自身投影二", "renderer_resonance": "共振投影二"},
        ]
        builder = ContextBuilder("test-session")
        recipe = Recipe("emotion-test", "emotion-test", [
            RecipeSection("自身", "emotion_self"),
            RecipeSection("共振", "emotion_resonance"),
        ])
        with patch("affect.get_affect_service", return_value=service), patch.object(
            builder, "_finalize", side_effect=lambda: SimpleNamespace(stats={}),
        ):
            await builder._build_from_recipe(recipe, affect_context_mode="enabled", period_active=False)
            self.assertEqual(1, service.get_v2_projection.call_count)
            self.assertIn("自身投影一", builder._sections["emotion_self"])
            self.assertIn("共振投影一", builder._sections["emotion_resonance"])
            await builder._build_from_recipe(recipe, affect_context_mode="enabled", period_active=False)
            self.assertEqual(2, service.get_v2_projection.call_count)
            self.assertIn("自身投影二", builder._sections["emotion_self"])
            self.assertIn("共振投影二", builder._sections["emotion_resonance"])


class IntentCompilationTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_review_disables_extra_reasoning_and_preserves_tool_result(self):
        tools = [{"tool": "manage_ledger", "parameters": {"action": "list"}}]
        call = AsyncMock(return_value={"content": json.dumps({"tool_calls": tools})})
        scheduler = BehaviorScheduler.__new__(BehaviorScheduler)
        scheduler.tools = {"manage_ledger": SimpleNamespace(description="记账本")}
        with patch("llm_client.call_llm_api_flash", call), patch(
            "behavior_scheduler.scheduler.get_ledger_type_options", return_value="测试类型",
        ), patch("neuron_registry.neuron_trace", return_value=MagicMock()), patch(
            "behavior_scheduler.intent_evidence.intent_evidence", return_value="",
        ):
            result = await scheduler._extract_intent_with_flash("请复核记忆", "pc")
        self.assertIs(False, call.await_args.kwargs["enable_thinking"])
        self.assertEqual(1, call.await_args.kwargs["max_attempts"])
        self.assertEqual(tools, result["tool_calls"])


if __name__ == "__main__":
    unittest.main()
