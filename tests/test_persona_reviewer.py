"""Contract checks for the one-call visual reviewer."""

from __future__ import annotations

import os
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from lolita_wardrobe.persona_reviewer import (
    RUBRIC,
    build_persona_review_prompt,
    normalize_persona_review,
    review_outfit_with_persona,
    _parse_json,
)


def model_review() -> dict:
    return {
        "validity": "needs_confirmation",
        "coverage": 0.72,
        "score_range": [70, 90],
        "first_impression": "红色裙摆和鞋子有呼应。",
        "favorite": "鞋子的红色。",
        "concern": "裙撑尚未确认。",
        "suggestion": "试试拍一张完整上身照。",
        "unknowns": ["裙撑形状"],
        "breakdown": {
            key: {"score": maximum, "comment": f"{label}依据"}
            for key, label, maximum in RUBRIC
        },
    }


class PersonaReviewerTests(unittest.TestCase):
    def test_light_mode_and_actual_items_are_in_prompt(self):
        prompt = build_persona_review_prompt(
            [{"name": "红色 JSK", "category": "JSK"}],
            mode="light", occasion="散步", reviewer_name="评审者", reviewer_persona="语气温柔",
        )
        self.assertIn("红色 JSK", prompt)
        self.assertIn("轻 Lo", prompt)
        self.assertIn("廓形与结构 30", prompt)
        self.assertIn("未知直接算成零", prompt)

    def test_total_is_derived_from_five_bounded_axes(self):
        raw = model_review()
        raw["breakdown"]["color"]["score"] = 99
        raw["score_range"] = [20, 30]
        result = normalize_persona_review(raw)
        self.assertEqual(result["score"], 100)
        self.assertEqual(result["breakdown"]["color"]["score"], 25)
        self.assertEqual(result["score_range"], [20, 100])

    def test_missing_axis_is_rejected_instead_of_silently_becoming_zero(self):
        raw = model_review()
        del raw["breakdown"]["silhouette"]
        with self.assertRaisesRegex(ValueError, "五项依据"):
            normalize_persona_review(raw)

    def test_missing_outer_json_brace_is_repaired_without_changing_values(self):
        raw = json.dumps(model_review(), ensure_ascii=False)
        self.assertEqual(_parse_json(raw[:-1]), model_review())


class PersonaRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_contains_every_selected_image_and_no_extra_tool(self):
        captured = {}

        class FakeResponse:
            def raise_for_status(self):
                pass

            def json(self):
                import json
                return {"choices": [{"message": {"content": json.dumps(model_review(), ensure_ascii=False)}}]}

        class FakeClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, *, json, headers):
                captured["payload"] = json
                return FakeResponse()

        with patch("lolita_wardrobe.persona_reviewer.httpx.AsyncClient", FakeClient):
            result = await review_outfit_with_persona(
                items=[{"name": "JSK", "category": "JSK"}, {"name": "鞋", "category": "鞋"}],
                images=[("JSK", "data:image/png;base64,AA=="), ("鞋", "data:image/png;base64,BB==")],
                mode="light", occasion=None, reviewer_name="评审者", reviewer_persona="细致",
                api_key="test", api_url="https://example.invalid", model="test-model",
            )
        content = captured["payload"]["messages"][1]["content"]
        self.assertEqual(sum(part["type"] == "image_url" for part in content), 2)
        self.assertEqual(captured["payload"]["max_tokens"], 2400)
        self.assertNotIn("thinking", captured["payload"])
        self.assertEqual(captured["payload"]["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", captured["payload"])
        self.assertEqual(result["score"], 100)


if __name__ == "__main__":
    unittest.main()
