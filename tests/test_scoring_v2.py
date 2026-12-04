"""Regression tests for evidence-aware Lolita scoring v2."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from lolita_wardrobe.scoring.style_ontology import profile_from_item
from lolita_wardrobe.scoring.v2 import EvaluationIntent, assess_outfit, check_validity


def item(category: str, name: str, **values):
    result = {
        "id": name,
        "name": name,
        "category": category,
        "primary_color": None,
        "secondary_color": None,
        "pattern_colors": [],
        "style_tags": [],
    }
    result.update(values)
    return result


def sweet_profile(*, intensity="standard", themes=()):
    return {
        "families": {"sweet": 1.0},
        "themes": list(themes),
        "intensity": intensity,
        "formality": "daily" if intensity == "light" else "outing",
    }


class ValidityTests(unittest.TestCase):
    def test_multiple_main_pieces_are_invalid(self):
        report = check_validity([
            item("JSK", "jsk"),
            item("OP", "op"),
        ])
        self.assertEqual(report.status, "invalid")
        self.assertIn("多个互斥主体裙装", report.reasons[0])

    def test_sk_with_opaque_blouse_is_valid_apart_from_unknown_petticoat(self):
        report = check_validity([
            item("SK", "sk"),
            item("衬衫", "blouse"),
        ])
        self.assertEqual(report.status, "needs_confirmation")
        self.assertFalse(report.reasons)
        self.assertTrue(any("裙撑" in value for value in report.unknowns))

    def test_sk_with_sheer_inner_only_is_invalid(self):
        report = check_validity([
            item("SK", "sk"),
            item("内搭", "sheer", is_transparent_or_crop=True),
        ])
        self.assertEqual(report.status, "invalid")
        self.assertTrue(any("上半身覆盖" in value for value in report.reasons))

    def test_blouseless_jsk_is_not_assumed_wrong(self):
        unknown = check_validity([item("JSK", "jsk")])
        confirmed = check_validity([
            item("JSK", "jsk", blouseless_ok=True, petticoat_used=True),
        ])
        self.assertEqual(unknown.status, "needs_confirmation")
        self.assertEqual(confirmed.status, "valid")


class OntologyTests(unittest.TestCase):
    def test_light_is_intensity_not_a_fourth_family(self):
        profile = profile_from_item({
            "style_profile": sweet_profile(intensity="light", themes=("sailor",)),
        })
        self.assertEqual(profile.dominant_family(), "sweet")
        self.assertEqual(profile.intensity, "light")
        self.assertIn("sailor", profile.themes)

    def test_legacy_ornate_and_elo_do_not_create_fake_families(self):
        profile = profile_from_item({"style_tags": ["甜美", "华丽", "elo"]})
        self.assertEqual(set(profile.families), {"sweet"})
        self.assertEqual(profile.moods, {"ornate", "elegant"})


class ScoringTests(unittest.TestCase):
    def _light_coord(self):
        return [
            item(
                "OP", "navy-sailor-op",
                primary_color="蓝", secondary_color="白",
                style_profile=sweet_profile(intensity="light", themes=("sailor",)),
                motifs=["sailor"], decor_density="light",
                intended_petticoat_shape="a_line", skirt_capacity="low",
                petticoat_used=True, actual_petticoat_shape="a_line",
                actual_petticoat_volume="low", petticoat_visibility="hidden",
                saturation="中",
            ),
            item(
                "鞋", "white-shoes", primary_color="白",
                style_profile=sweet_profile(intensity="light", themes=("sailor",)),
                motifs=["sailor"], decor_density="light", saturation="低",
            ),
        ]

    def test_light_coord_is_not_penalized_for_missing_headwear_or_legwear(self):
        report = assess_outfit(
            self._light_coord(),
            EvaluationIntent(mode="light", occasion="通勤", explicit=True),
        )
        balance = next(axis for axis in report.axes if axis.key == "balance")
        head = next(c for c in balance.criteria if c.key == "head_balance")
        leg_foot = next(c for c in balance.criteria if c.key == "leg_foot")
        self.assertEqual(report.validity.status, "valid")
        self.assertGreaterEqual(head.awarded, 4)
        self.assertEqual(leg_foot.awarded, 4)

    def test_standard_profile_still_reports_missing_headwear(self):
        report = assess_outfit(
            self._light_coord(),
            EvaluationIntent(mode="standard", explicit=True),
        )
        balance = next(axis for axis in report.axes if axis.key == "balance")
        head = next(c for c in balance.criteria if c.key == "head_balance")
        self.assertEqual(head.status, "fail")

    def test_old_school_is_an_era_mode_not_a_family(self):
        report = assess_outfit(
            self._light_coord(),
            EvaluationIntent(mode="old_school", explicit=True),
        )
        self.assertIn("old_school", report.profile.era_modes)
        self.assertEqual(set(report.profile.families), {"sweet"})

    def test_bittersweet_is_not_treated_as_gothic_conflict(self):
        items = self._light_coord()
        items[0]["primary_color"] = "黑"
        items[0]["secondary_color"] = "粉"
        items[0]["style_profile"]["palette_modes"] = ["bittersweet"]
        items[1]["primary_color"] = "粉"
        report = assess_outfit(items, EvaluationIntent(mode="light", explicit=True))
        theme = next(axis for axis in report.axes if axis.key == "theme")
        family = next(c for c in theme.criteria if c.key == "family_bridge")
        self.assertNotEqual(family.status, "fail")
        self.assertEqual(report.profile.dominant_family(), "sweet")

    def test_intentional_contrast_from_main_print_is_supported(self):
        items = [
            item(
                "JSK", "red-green-print",
                primary_color="红", secondary_color="白", pattern_colors=["绿"],
                style_profile=sweet_profile(themes=("floral",)),
                intended_petticoat_shape="bell", actual_petticoat_shape="bell",
                skirt_capacity="medium", actual_petticoat_volume="medium",
                petticoat_visibility="hidden", blouseless_ok=True,
                petticoat_used=True, saturation="高", decor_density="medium",
            ),
            item("头饰", "green-bow", primary_color="绿", visual_volume="medium",
                 style_profile=sweet_profile(themes=("floral",)), decor_density="medium", saturation="中"),
            item("袜子", "white-socks", primary_color="白", saturation="低"),
            item("鞋", "red-shoes", primary_color="红", saturation="高"),
        ]
        report = assess_outfit(items, EvaluationIntent(mode="standard", explicit=True))
        color = next(axis for axis in report.axes if axis.key == "color")
        competition = next(c for c in color.criteria if c.key == "area_competition")
        self.assertEqual(competition.awarded, competition.max_points)

    def test_isolated_large_area_color_is_flagged(self):
        items = self._light_coord()
        items.insert(1, item("外搭", "red-cardigan", primary_color="红", sleeve_style="常规袖"))
        report = assess_outfit(items, EvaluationIntent(mode="light", explicit=True))
        color = next(axis for axis in report.axes if axis.key == "color")
        competition = next(c for c in color.criteria if c.key == "area_competition")
        self.assertLess(competition.awarded, competition.max_points)

    def test_missing_evidence_lowers_coverage_instead_of_becoming_failure(self):
        sparse = assess_outfit([
            item("OP", "plain-op", primary_color="黑"),
            item("鞋", "black-shoes", primary_color="黑"),
        ], EvaluationIntent(mode="light", explicit=True))
        self.assertEqual(sparse.validity.status, "needs_confirmation")
        self.assertLess(sparse.coverage, 1.0)
        self.assertTrue(any("裙撑" in value for value in sparse.unknowns))
        self.assertIsNotNone(sparse.score_range)

    def test_weather_does_not_participate_in_aesthetic_report(self):
        report = assess_outfit(self._light_coord(), EvaluationIntent(mode="light", explicit=True))
        payload = report.as_dict()
        self.assertNotIn("weather", payload)
        self.assertNotIn("temperature", payload)


if __name__ == "__main__":
    unittest.main()
