"""Grouping never merges garment identities or makes a series into a set."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from lolita_wardrobe.wardrobe_db import WardrobeDB


class GroupsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=WardrobeDB(str(Path(self.temp.name)/'isolated.db'))
        await self.db.init()
        self.a=await self.db.add_item(dict(category='胸衣',image_path='/static/wardrobe/a.png'))
        self.b=await self.db.add_item(dict(category='SK',name='自己写的裙名',image_path='/static/wardrobe/b.png'))

    async def asyncTearDown(self):
        await self.db.close();self.temp.cleanup()

    async def test_series_preserves_individual_names_ids_photos_and_set_bonus_field(self):
        group=await self.db.save_group(kind='series',name='同系列',member_ids=[self.a['id'],self.b['id']],image_path=None)
        items=await self.db.get_items(group['member_ids'])
        self.assertEqual([i['image_path'] for i in items],[self.a['image_path'],self.b['image_path']])
        self.assertTrue(all(i['set_name'] is None for i in items))
        self.assertEqual(items[0]['name'],None)
        self.assertEqual(items[1]['name'],'自己写的裙名')
        self.assertEqual(len(await self.db.list_items()),2)

    async def test_merge_variants_keeps_destination_and_each_color_photo(self):
        items = [await self.db.add_item(dict(name='示例系列乙',category='衬衫',variant_label=color,
                     image_path=f'/static/wardrobe/{color}.png')) for color in ('生成色','白色','黑色')]
        destination = items[0]['id']
        for entry in items[1:]:
            await self.db.merge_into_series(entry['id'],destination)
        group = next(g for g in await self.db.list_groups() if g['name']=='示例系列乙')
        self.assertEqual(group['lead_item_id'],destination)
        self.assertEqual(set(group['member_ids']),{entry['id'] for entry in items})
        for entry in items:
            saved = await self.db.get_item(entry['id'])
            self.assertEqual((saved['image_path'],saved['variant_label']),(entry['image_path'],entry['variant_label']))

    async def test_set_cover_separate_inherited_rename_manual_name_untouched(self):
        group=await self.db.save_group(kind='set',name='示例套装甲',member_ids=[self.a['id'],self.b['id']],image_path='/static/wardrobe/cover.png')
        inherited=await self.db.get_item(self.a['id'])
        self.assertEqual(inherited['name'],'示例套装甲');self.assertTrue(inherited['name_from_set'])
        # Form sends unchanged inherited name together with another edit.
        await self.db.update_item(self.a['id'],dict(name='示例套装甲',variant_label='绿色'))
        renamed=await self.db.save_group(kind='set',name='示例套装甲新版',previous_name='示例套装甲',member_ids=group['member_ids'],image_path=group['image_path'])
        self.assertEqual(renamed['id'],group['id'])
        self.assertEqual((await self.db.get_item(self.a['id']))['name'],'示例套装甲新版')
        self.assertEqual((await self.db.get_item(self.b['id']))['name'],'自己写的裙名')
        self.assertEqual((await self.db.get_item(self.a['id']))['image_path'],self.a['image_path'])
        await self.db.update_item(self.a['id'],dict(name='手动胸衣'))
        await self.db.save_group(kind='set',name='最终',previous_name='示例套装甲新版',member_ids=group['member_ids'],image_path=None)
        self.assertEqual((await self.db.get_item(self.a['id']))['name'],'手动胸衣')

    async def test_missing_member_rolls_back_and_no_implicit_group_by_item_name(self):
        await self.db.update_item(self.a['id'],dict(name='示例系列乙'))
        await self.db.update_item(self.b['id'],dict(name='示例系列乙'))
        self.assertEqual(await self.db.list_groups(),[])
        with self.assertRaises(ValueError):
            await self.db.save_group(kind='set',name='不该保存',member_ids=[self.a['id'],'missing'],image_path=None)
        self.assertIsNone((await self.db.get_item(self.a['id']))['set_name'])
        self.assertEqual(await self.db.list_groups(),[])

    async def test_legacy_explicit_set_membership_not_guessed_and_removed_name_cleared(self):
        c=await self.db.add_item(dict(category='胸衣',set_name='旧套装',name=''))
        self.assertEqual(c['name'],'旧套装')
        groups=await self.db.list_groups()
        self.assertEqual(groups[0]['member_ids'],[c['id']]);self.assertIsNone(groups[0].get('image_path'))
        await self.db.save_group(kind='set',name='旧套装',member_ids=[self.b['id']],image_path=None)
        c=await self.db.get_item(c['id'])
        self.assertIsNone(c['set_name']);self.assertIsNone(c['name'])

    async def test_same_named_series_and_set_independent_and_rename_conflict_rejected(self):
        await self.db.save_group(kind='set',name='相同',member_ids=[self.a['id']],image_path=None)
        await self.db.save_group(kind='series',name='相同',member_ids=[self.b['id']],image_path=None)
        self.assertEqual({g['kind'] for g in await self.db.list_groups()},{'set','series'})
        await self.db.save_group(kind='set',name='已有',member_ids=[self.b['id']],image_path=None)
        with self.assertRaises(ValueError):
            await self.db.save_group(kind='set',name='已有',previous_name='相同',member_ids=[self.a['id']],image_path=None)
        self.assertEqual((await self.db.get_item(self.a['id']))['set_name'],'相同')
