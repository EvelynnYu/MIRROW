"""New overlay categories never fabricate main/foundation/torso evidence."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from lolita_wardrobe.wardrobe_db import CLOTHING_CATEGORIES, SCORING_CATEGORIES, validate_item_data, WardrobeDB
from lolita_wardrobe.scoring.v2_structure import check_validity, main_items, find_petticoat, silhouette_axis
from lolita_wardrobe.scoring.v2_coordination import _zone
from lolita_wardrobe.persona_reviewer import build_persona_review_prompt


class OverlayTests(unittest.TestCase):
    def test_all_four_categories_are_valid_and_scoreable(self):
        for cat in ('腰封','胸衣','围裙','罩裙'):
            self.assertIn(cat, CLOTHING_CATEGORIES)
            self.assertIn(cat, SCORING_CATEGORIES)
            self.assertEqual(validate_item_data({'category':cat,'name':None}), [])
            self.assertFalse(main_items([{'category':cat}]))
            self.assertIsNone(find_petticoat([{'category':cat}]))

    def test_overlay_does_not_make_a_second_main_or_sleeve_problem(self):
        items = [{'category':'OP','petticoat_used':True}, {'category':'腰封'}, {'category':'罩裙'}]
        self.assertEqual(check_validity(items).status, 'valid')
        axis = silhouette_axis(items)
        self.assertIn('没有需要检查的外层袖管', str(axis))

    def test_waist_and_skirt_overlays_cannot_replace_top_even_if_bad_attribute(self):
        for cat in ('腰封','围裙','罩裙'):
            items = [{'category':'SK','petticoat_used':True}, {'category':cat,'covers_torso':True}]
            self.assertEqual(check_validity(items).status, 'invalid')

    def test_bustier_coverage_requires_explicit_evidence(self):
        for coverage, expected in [(None,'needs_confirmation'),(False,'invalid'),(True,'valid')]:
            result = check_validity([{'category':'SK','petticoat_used':True}, {'category':'胸衣','covers_torso':coverage}])
            self.assertEqual(result.status, expected)

    def test_fitted_bustier_is_not_an_outer_layer_for_a_dress(self):
        for category in ('JSK','OP'):
            result=check_validity([{'category':category,'petticoat_used':True,'blouseless_ok':True}, {'category':'胸衣','covers_torso':True}])
            self.assertEqual(result.status,'invalid')
            self.assertTrue(any('紧身胸衣' in reason for reason in result.reasons))
        result=check_validity([{'category':'SK','petticoat_used':True}, {'category':'胸衣'}, {'category':'衬衫'}])
        self.assertEqual(result.status,'valid')

    def test_color_zones_include_overlays_without_making_them_main(self):
        self.assertEqual(_zone({'category':'腰封'}),'upper')
        self.assertEqual(_zone({'category':'胸衣'}),'upper')
        self.assertEqual(_zone({'category':'围裙'}),'main')
        self.assertEqual(_zone({'category':'罩裙'}),'main')

    def test_inner_legacy_default_is_not_coverage_evidence(self):
        skirt = {'category':'SK','petticoat_used':True}
        for default in (None, 0, False):
            result=check_validity([skirt,{'category':'内搭','is_transparent_or_crop':default}])
            self.assertEqual(result.status,'needs_confirmation')
        self.assertEqual(check_validity([skirt,{'category':'内搭','covers_torso':True}]).status,'valid')
        self.assertEqual(check_validity([skirt,{'category':'内搭','covers_torso':False}]).status,'invalid')

    def test_reviewer_gets_target_note_for_combination_reference(self):
        prompt = build_persona_review_prompt([{'category':'胸衣','description':'只选绿色胸衣，不包含黑裙'}],mode='standard',occasion=None,reviewer_name='评审者',reviewer_persona='细致')
        self.assertIn('只选绿色胸衣，不包含黑裙',prompt)
        self.assertIn('不是额外互斥的主体裙装',prompt)


class OverlayDBTests(unittest.IsolatedAsyncioTestCase):
    async def test_add_edit_filter_stats_roundtrip_only_in_temporary_db(self):
        with tempfile.TemporaryDirectory() as folder:
            db=WardrobeDB(str(Path(folder)/'test.db'))
            try:
                await db.init()
                for cat in ('腰封','胸衣','围裙','罩裙'):
                    saved=await db.add_item({'category':cat,'name':None,'image_path':'/static/wardrobe/test.png'})
                    self.assertIsNone(saved['name'])
                    await db.update_item(saved['id'],{'name':'自己补的名字'})
                    self.assertEqual((await db.list_items(category=cat))[0]['name'],'自己补的名字')
            finally:
                await db.close()


if __name__=='__main__':
    unittest.main()
