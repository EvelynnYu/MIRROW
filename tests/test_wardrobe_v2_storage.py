import os
import sqlite3
import sys
import tempfile
import unittest


SRC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from lolita_wardrobe.scoring.v2_injection import build_assessment_event
from lolita_wardrobe.wardrobe_db import CURRENT_SCHEMA_VERSION, WardrobeDB


class WardrobeMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "wardrobe.db")

    async def asyncTearDown(self):
        db = getattr(self, "db", None)
        if db:
            await db.close()
        self.temp_dir.cleanup()

    async def test_legacy_schema_is_upgraded_idempotently_and_keeps_rows(self):
        con = sqlite3.connect(self.db_path)
        con.executescript(
            """
            CREATE TABLE items (
                id TEXT PRIMARY KEY,
                name TEXT,
                category TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO items VALUES ('legacy-1', '旧记录', 'JSK', 't0', 't0');
            """
        )
        con.commit()
        con.close()

        self.db = WardrobeDB(self.db_path)
        await self.db.init()
        await self.db.init()

        item = await self.db.get_item("legacy-1")
        self.assertEqual(item["name"], "旧记录")
        con = sqlite3.connect(self.db_path)
        columns = {row[1] for row in con.execute("PRAGMA table_info(items)")}
        version = con.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()[0]
        con.close()
        self.assertTrue({"saturation", "set_name", "style_profile", "field_evidence"} <= columns)
        self.assertEqual(version, str(CURRENT_SCHEMA_VERSION))

    async def test_v2_fields_round_trip_partial_update_and_batch_order(self):
        self.db = WardrobeDB(self.db_path)
        await self.db.init()
        first = await self.db.add_item(
            {
                "name": "轻甜 JSK",
                "category": "JSK",
                "style_profile": {
                    "families": {"sweet": 0.9},
                    "themes": ["floral"],
                },
                "motifs": ["rose"],
                "decor_density": "light",
                "intended_petticoat_shape": "bell",
                "skirt_capacity": "medium",
                "blouseless_ok": True,
                "field_evidence": {
                    "decor_density": {"source": "vision", "confidence": 0.8}
                },
            }
        )
        second = await self.db.add_item(
            {
                "name": "钟形裙撑",
                "category": "裙撑",
                "foundation_role": "petticoat",
                "petticoat_shape": "bell",
                "petticoat_volume": "medium",
            }
        )

        self.assertEqual(first["style_profile"]["families"]["sweet"], 0.9)
        self.assertIs(first["blouseless_ok"], True)
        updated = await self.db.update_item(
            first["id"], {"description": "日常轻量搭配", "decor_density": None}
        )
        self.assertEqual(updated["name"], "轻甜 JSK")
        self.assertEqual(updated["description"], "日常轻量搭配")
        self.assertIsNone(updated["decor_density"])

        ordered = await self.db.get_items([second["id"], first["id"], second["id"]])
        self.assertEqual([item["id"] for item in ordered], [second["id"], first["id"], second["id"]])


class AssessmentEventTests(unittest.TestCase):
    def test_chat_handoff_is_bounded_and_excludes_image_and_database_details(self):
        event = build_assessment_event(
            {
                "version": "2.0",
                "validity": {"status": "needs_confirmation", "reasons": []},
                "provisional_score": 82,
                "score_range": [74, 88],
                "coverage": 0.84,
                "profile": {"families": {"classic": 0.8}},
                "strengths": ["色彩呼应成立"],
                "adjustments": [],
                "unknowns": ["裙撑形状未确认"],
            },
            [{
                "id": "synthetic-item",
                "name": "测试裙",
                "category": "JSK",
                "image_path": "/static/private.jpg",
                "field_evidence": {"hidden": "raw"},
            }],
            mode="light",
            occasion="通勤",
            assessment_id="session-test",
        )
        serialized = str(event)
        self.assertEqual(event["initiated_by"], "用户")
        self.assertEqual(event["items"], [{"name": "测试裙", "category": "JSK"}])
        self.assertNotIn("synthetic-item", serialized)
        self.assertNotIn("private.jpg", serialized)
        self.assertNotIn("field_evidence", serialized)


if __name__ == "__main__":
    unittest.main()
