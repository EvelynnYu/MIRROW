import asyncio
import base64
import copy
import io
import tempfile
import unittest
from pathlib import Path
from PIL import Image

from lolita_wardrobe.card_format import CardDocument, CardPhotos
from lolita_wardrobe.card_library import (
    export_package,
    import_package,
    preview_package,
    remove_items,
    GroupChanged,
)
from lolita_wardrobe.wardrobe_db import WardrobeDB


def picture(color):
    out = io.BytesIO()
    Image.new("RGB", (12, 16), color).save(out, "PNG")
    return out.getvalue()


class CardPackageRoundTrip(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.db = WardrobeDB(str(base / "fixture.db"))
        self.peer = WardrobeDB(str(base / "peer.db"))
        for db in [self.db, self.peer]:
            await db.init()
            self.addAsyncCleanup(db.close)
        self.photos = CardPhotos(base / "wardrobe")
        self.peer_photos = CardPhotos(base / "peer-photos")
        self.photos.directory.mkdir()
        for name, color in [("bodice", "green"), ("skirt", "black"), ("cover", "gray")]:
            (self.photos.directory / (name + ".png")).write_bytes(picture(color))
        self.bodice = await self.db.add_item(
            dict(
                category="胸衣",
                image_path="/static/wardrobe/bodice.png",
                set_name="示例套装甲",
                name="",
                description="黑蕾丝领",
                primary_color="绿",
                package_color="墨绿",
                package_note="只穿上身",
                package_source="人台",
                wear_preferences={"private": "private marker"},
            )
        )
        self.skirt = await self.db.add_item(
            dict(
                category="SK",
                image_path="/static/wardrobe/skirt.png",
                set_name="示例套装甲",
            )
        )
        self.ids = [self.bodice["id"], self.skirt["id"]]
        await self.db.save_group(
            kind="set",
            name="示例套装甲",
            member_ids=self.ids,
            image_path="/static/wardrobe/cover.png",
        )

    def send(self, ids):
        return export_package(self.db.db_path, self.photos, ids)

    def receive(self, raw, ids):
        return import_package(
            self.peer.db_path, self.peer_photos, CardDocument(raw), ids
        )

    async def test_portable_images_fields_and_partial_set_then_completion(self):
        package = self.send(self.ids)
        self.assertNotIn("private marker", str(package))
        self.assertNotIn("/static/wardrobe/", str(package))
        self.assertEqual(len(package["images"]), 2)
        first = self.send(self.ids[:1])
        self.assertEqual(first["items"][0]["name"], "")
        self.assertEqual(set(first["groups"][0]["members"]), set(self.ids))
        self.assertEqual(len(first["images"]), 1)
        preview = preview_package(self.peer.db_path, CardDocument(package))
        self.assertFalse(any(i["existing"] for i in preview["items"]))
        res = self.receive(first, self.ids[:1])
        new_bodice = await self.peer.get_item(res["imported"][0])
        self.assertEqual(
            (
                new_bodice["name_from_set"],
                new_bodice["name"],
                new_bodice["description"],
            ),
            (True, "示例套装甲", "黑蕾丝领"),
        )
        self.assertEqual(
            (
                new_bodice["package_color"],
                new_bodice["package_note"],
                new_bodice["package_source"],
            ),
            ("墨绿", "只穿上身", "人台"),
        )
        self.assertTrue((await self.peer.list_groups())[0]["incomplete"])
        subset = export_package(self.peer.db_path, self.peer_photos, res["imported"])
        self.assertEqual(set(subset["groups"][0]["members"]), set(self.ids))
        await self.peer.update_item(res["imported"][0], {"package_note": "本地修改"})
        res2 = self.receive(package, self.ids)
        self.assertEqual(res2["skipped"], self.ids[:1])
        self.assertEqual(len(res2["imported"]), 1)
        self.assertFalse((await self.peer.list_groups())[0].get("incomplete", False))
        new_ids = [*res["imported"], *res2["imported"]]
        sent = export_package(self.peer.db_path, self.peer_photos, new_ids)
        self.assertEqual(sent["items"][0]["note"], "本地修改")
        self.assertEqual(sent["groups"][0]["id"], package["groups"][0]["id"])
        self.assertEqual(sent["images"], package["images"])
        self.assertEqual(self.receive(package, self.ids)["imported"], [])
        with self.assertRaises(GroupChanged):
            remove_items(
                self.peer.db_path, new_ids[:1], {"kind": "set", "name": "示例套装甲"}
            )
        self.assertEqual(len(await self.peer.list_items()), 2)
        await self.peer.delete_item(new_ids[0])
        self.assertTrue((await self.peer.list_groups())[0]["incomplete"])
        self.assertTrue(self.receive(package, self.ids[:1])["imported"])
        complete = (await self.peer.list_groups())[0]
        self.assertFalse(complete.get("incomplete", False))
        remove_items(
            self.peer.db_path, complete["member_ids"], {"kind": "set", "name": "示例套装甲"}
        )
        self.assertFalse(await self.peer.list_items())
        # Frozen chat evidence still owns the old image.
        self.assertEqual(
            self.peer_photos.read(new_bodice["image_path"])[0], picture("green")
        )

    async def test_corrupt_or_failing_import_creates_no_records_or_images(self):
        package = self.send(self.ids)
        for patch in ["bad-media", "relationship", "version"]:
            raw = copy.deepcopy(package)
            if patch == "bad-media":
                raw["images"][0]["base64"] = base64.b64encode(b"not an image").decode()
            elif patch == "relationship":
                raw["groups"][0]["members"] = []
            else:
                raw["version"] = 2
            with self.assertRaises(ValueError):
                self.receive(raw, self.ids)
        package["items"][1]["details"]["skirt_length"] = "not a valid garment length"
        with self.assertRaises(ValueError):
            self.receive(package, self.ids)
        self.assertFalse(await self.peer.list_items())
        self.assertFalse(list(self.peer_photos.directory.glob("*")))
        self.assertFalse(await self.peer.list_groups())

    async def test_no_cross_group_merge_and_simultaneous_retry(self):
        other = await self.peer.add_item(
            {"name": "独立来源", "category": "胸衣", "set_name": "示例套装甲"}
        )
        await self.peer.save_group(
            kind="set", name="示例套装甲", member_ids=[other["id"]], image_path=None
        )
        package = self.send(self.ids)
        first, second = await asyncio.gather(
            asyncio.to_thread(self.receive, package, self.ids),
            asyncio.to_thread(self.receive, package, self.ids),
        )
        self.assertEqual(
            sorted([len(first["imported"]), len(second["imported"])]), [0, 2]
        )
        self.assertEqual(
            {g["name"] for g in await self.peer.list_groups()},
            {"示例套装甲", "示例套装甲（2）"},
        )

    async def test_both_set_and_series_survive_transfer_and_group_rename(self):
        await self.db.update_item(
            self.ids[0], {"series_name": "深色系", "variant_label": "墨绿"}
        )
        package = self.send(self.ids)
        self.assertEqual(len(package["groups"]), 2)
        first_gid = package["items"][0]["also_in"][0]
        await self.db.save_group(
            kind="series",
            name="示例系列丁",
            previous_name="深色系",
            member_ids=self.ids[:1],
            image_path=None,
        )
        renamed = self.send(self.ids)
        self.assertEqual(first_gid, renamed["items"][0]["also_in"][0])
        received = self.receive(renamed, self.ids)
        stored = await self.peer.get_item(received["imported"][0])
        self.assertEqual(
            (stored["series_name"], stored["set_name"], stored["variant_label"]),
            ("示例系列丁", "示例套装甲", "墨绿"),
        )

    async def test_custom_set_order_round_trip_and_reset(self):
        group = (await self.db.list_groups())[0]
        self.assertEqual(group["member_ids"], self.ids[::-1])  # The skirt leads the older bodice.
        custom = dict(kind="set", name=group["name"], previous_name=group["name"], member_ids=self.ids)
        await self.db.save_group(**custom, manual_order=True, expected_members=group["member_ids"])
        self.assertEqual((await self.db.list_groups())[0]["member_ids"], self.ids)
        doc = self.send(self.ids)
        self.assertEqual(doc["groups"][0]["members"], self.ids)
        self.receive(doc, self.ids[1:])
        self.receive(doc, self.ids[:1])
        received = (await self.peer.list_groups())[0]
        actual = [row["package_id"] for row in await self.peer.get_items(received["member_ids"])]
        self.assertEqual(actual, self.ids)
        with self.assertRaises(ValueError):
            await self.db.save_group(**custom, expected_members=[])
        await self.db.save_group(**custom, manual_order=False)
        self.assertEqual((await self.db.list_groups())[0]["member_ids"], self.ids[::-1])
        await self.db.save_group(kind="set",name=group["name"],previous_name=group["name"],member_ids=[])
        self.assertFalse(await self.db.list_groups())
        self.assertEqual(len(await self.db.list_items()),2)

    async def test_export_refuses_missing_or_external_files(self):
        await self.db.update_item(
            self.ids[0], {"image_path": "/static/wardrobe/../private.png"}
        )
        with self.assertRaises(ValueError):
            self.send(self.ids)

    async def test_real_mcp_tools_exchange_with_same_package(self):
        import json
        from mcp.server.fastmcp import FastMCP
        from lolita_wardrobe.card_tools import register_card_tools

        mcp = FastMCP("isolated-wardrobe")
        register_card_tools(mcp, self.peer, self.peer.init, self.peer_photos.directory)
        empty = await mcp.call_tool("wardrobe_styling_candidates", {})
        self.assertEqual(json.loads(empty[0].text), [])


        async def call(name, **args):
            result = await mcp.call_tool(name, args)
            if isinstance(result, tuple):
                return result[1]
            if isinstance(result, dict):
                return result
            return json.loads(result[0].text)

        names = {tool.name for tool in await mcp.list_tools()}
        self.assertEqual(
            names,
            {"wardrobe_card_preview", "wardrobe_card_import", "wardrobe_card_export", "wardrobe_styling_candidates"},
        )
        packet = self.send(self.ids)
        entries = await call("wardrobe_card_preview", package=packet)
        self.assertEqual(len(entries["items"]), 2)
        result = await call("wardrobe_card_import", package=packet, item_ids=self.ids)
        sent = await call("wardrobe_card_export", item_ids=result["imported"])
        self.assertEqual(sent["images"], packet["images"])
        candidates = await mcp.call_tool("wardrobe_styling_candidates", {"fixed_item_ids":result["imported"][:1]})
        manifest = json.loads(candidates[0].text)
        self.assertEqual([i["id"] for i in manifest if i["fixed"]],result["imported"][:1])
        self.assertEqual(candidates[1].type,"image")
        self.assertEqual(candidates[1].mimeType,"image/jpeg")
