"""Offline regression tests for the 2026-12-25 public release module sync."""

from __future__ import annotations

import ast
import asyncio
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class Public202612SyncTests(unittest.TestCase):
    def test_auto_sleep_day_end_validation(self):
        import auto_sleep_day_end as asd

        cfg = asd.validate_auto_sleep_settings(
            {
                "enabled": True,
                "start_time": "22:30",
                "end_time": "05:00",
                "band_sleep_minutes": 15,
                "band_quiet_minutes": 20,
                "fallback_quiet_minutes": 0,
                "buffer_minutes": 10,
                "notify_mobile": True,
            }
        )
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["fallback_quiet_minutes"], 0)
        with self.assertRaises(ValueError):
            asd.validate_auto_sleep_settings({"start_time": "25:99"})
        with self.assertRaises(ValueError):
            asd.validate_auto_sleep_settings({"band_sleep_minutes": True})

    def test_outbound_privacy_redaction_and_trusted_media_policy(self):
        from api_sources import outbound_privacy, trusted_media

        fake_sk = "sk-" + "ExampleTokenValue123456"
        fake_aiza = "AIza" + "SyExampleKey1234567890abcd"
        fake_ya29 = "ya29." + "ExampleOAuthToken1234567890"
        fake_refresh = "1//" + "ExampleRefreshToken1234567890"
        fake_ghp = "ghp_" + "ExampleGitHubToken1234567890"
        fake_ghpat = "github_pat_" + "ExampleFineGrainedToken12345"
        fake_ip = "192.168" + ".12.34"
        fake_path = "D:" + "\\SampleFolder\\notes.txt"
        raw = (
            f"key={fake_sk} google={fake_aiza} oauth={fake_ya29} rt={fake_refresh} "
            f"gh={fake_ghp} pat={fake_ghpat} refresh_token=example1234&keep=ok "
            f"ip={fake_ip} file={fake_path} data:image/png;base64,AAAA"
        )

        with patch.object(outbound_privacy, "privacy_flag", return_value=True):
            redacted = outbound_privacy.redact_outbound_text(raw)
            self.assertIn("[凭据已隐藏]", redacted)
            for secret in (fake_sk, fake_aiza, fake_ya29, fake_refresh, fake_ghp, fake_ghpat, "example1234"):
                self.assertNotIn(secret, redacted)
            self.assertIn("&keep=ok", redacted)
            self.assertIn("[内网IP已隐藏]", redacted)
            self.assertIn("[本地路径]", redacted)
            self.assertIn("data:image/png;base64,AAAA", redacted)
            self.assertEqual(
                outbound_privacy.strip_delivery_branch_name("示例茶饮（中关村店）"),
                "示例茶饮",
            )

        with patch.object(outbound_privacy, "privacy_flag", return_value=False):
            self.assertEqual(outbound_privacy.redact_outbound_text(raw), raw)

        priv = trusted_media.PrivacyProtectionPolicy()
        media = trusted_media.TrustedMediaPolicy()
        self.assertTrue(priv.enabled and priv.outbound_pii_redact)
        self.assertTrue(media.trust_google_official and media.visual_fallback == "block")
        self.assertTrue(trusted_media.default_station_trusted("deepseek_direct"))
        self.assertFalse(trusted_media.default_station_trusted("custom_relay"))

    def test_cognition_and_wander_public_boundaries(self):
        dw_text = (ROOT / "cognition/digestion_writer.py").read_text(encoding="utf-8")
        self.assertIn("AI 三书单次消化", dw_text)
        self.assertNotIn("K 四书", dw_text)

        sr_text = (ROOT / "cognition/self_reflection_cognition.py").read_text(encoding="utf-8")
        self.assertIn("AI 漫想自省", sr_text)
        self.assertNotIn("K 漫想自省", sr_text)

        from cognition import digestion_prompt

        self.assertEqual(digestion_prompt.VERSION, "three-book-digestion-v1")
        self.assertNotIn("scp", digestion_prompt.BOOK_NAMES)
        self.assertNotIn("scp", digestion_prompt.FOCUS)
        self.assertNotIn("四本书", digestion_prompt.CONTRACT)

        from wander_manager.event_types import EventType

        names = {e.name for e in EventType}
        self.assertIn("POWER_SCHEDULE", names)
        self.assertIn("SELF_REFLECTION", names)
        self.assertFalse(names & {"VISIT_LOUNGE", "FEDERATED_ROOM_CHAT", "BROWSE_TAOBAO"})

    def test_workshop_crafting_validation(self):
        from workshop import crafting

        ok = crafting.prepare(
            {
                "title": "小卡片",
                "filename": "card.svg",
                "content": "<svg xmlns='http://www.w3.org/2000/svg'></svg>",
                "visibility": "public",
            }
        )
        self.assertEqual(ok["filename"], "card.svg")
        with self.assertRaises(ValueError):
            crafting.prepare({"title": "bad", "filename": "../escape.html", "content": "x"})
        with self.assertRaises(ValueError):
            crafting.prepare({"title": "bad", "filename": "x.exe", "content": "x"})

    def test_calendar_festivals_idempotent_upsert(self):
        from calendar_manager import database as cal_db
        from calendar_manager import festivals

        eid_a = festivals._system_event_id("festival", "0000-01-01", "元旦")
        eid_b = festivals._system_event_id("festival", "0000-01-01", "元旦")
        self.assertEqual(eid_a, eid_b)
        self.assertEqual(len(festivals.SOLAR_FESTIVALS), 9)
        self.assertEqual(len(festivals.IMPORTANT_SOLAR_TERMS), 10)

        with tempfile.TemporaryDirectory() as raw:
            db_path = Path(raw) / "calendar_test.db"
            opened: list[sqlite3.Connection] = []

            def fake_conn():
                conn = sqlite3.connect(db_path)
                conn.row_factory = sqlite3.Row
                opened.append(conn)
                return conn

            try:
                with patch.object(cal_db, "_get_conn", side_effect=fake_conn):
                    with cal_db._get_conn() as conn:
                        conn.execute(
                            """
                            CREATE TABLE calendar_events (
                                id TEXT PRIMARY KEY,
                                title TEXT NOT NULL,
                                description TEXT DEFAULT '',
                                event_type TEXT NOT NULL,
                                date_string TEXT NOT NULL,
                                creator TEXT DEFAULT '人类伙伴',
                                emotion TEXT DEFAULT '',
                                last_scanned_at TEXT,
                                is_active INTEGER DEFAULT 1,
                                created_at TEXT NOT NULL,
                                updated_at TEXT NOT NULL
                            )
                            """
                        )
                    rows = [("festival", "0000-01-01", "元旦", "公历新年伊始")]
                    first_count = festivals._upsert_system_events(rows)
                    second_count = festivals._upsert_system_events(rows)
                    self.assertEqual(first_count, 1)
                    self.assertEqual(second_count, 0)
            finally:
                for c in opened:
                    c.close()

    def test_raw_input_origin_imports_cleanly_on_non_windows(self):
        script = (
            "import ctypes, sys\n"
            "sys.platform = 'linux'\n"
            "if hasattr(ctypes, 'WINFUNCTYPE'):\n"
            "    delattr(ctypes, 'WINFUNCTYPE')\n"
            "from silicon_perception.collection import raw_input_origin as rio\n"
            "assert rio._windows_available() is False\n"
            "assert rio._WNDPROC is None\n"
            "tracker = rio.RawInputOriginTracker()\n"
            "assert tracker.start(wait_seconds=0.1) is False\n"
            "assert tracker.available is False\n"
            "assert tracker.startup_complete is True\n"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)

    def test_topic_end_backfill_missing_diaries_imports_asyncio(self):
        import topic_end_maintenance

        chronicle = SimpleNamespace(get_diary_entry_by_date=lambda _d: None)
        seen_dates: list[str] = []

        async def fake_ensure_diary(date_str, *_args, **_kwargs):
            seen_dates.append(date_str)
            return None, False

        async def noop_generate(*_args, **_kwargs):
            return None

        with patch("daily_close.ensure_diary", side_effect=fake_ensure_diary):
            generated = asyncio.run(
                topic_end_maintenance.backfill_missing_diaries(
                    chronicle=chronicle,
                    generate_diary=noop_generate,
                    flash_llm_func=noop_generate,
                    max_days=30,
                )
            )
        self.assertEqual(generated, 0)
        self.assertEqual(len(seen_dates), 30)

    def test_requirements_core_includes_semantic_memory_and_lunar(self):
        def pkg_names(path: Path) -> set[str]:
            names: set[str] = set()
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                req = line.split(";", 1)[0].strip()
                name = re.split(r"[<>=!~\[\s]", req, maxsplit=1)[0].strip().lower()
                if name:
                    names.add(name)
            return names

        core = pkg_names(ROOT / "requirements-core.txt")
        full = pkg_names(ROOT / "requirements.txt")
        for required in ("sentence-transformers", "numpy", "scikit-learn", "faiss-cpu", "lunar-python"):
            self.assertIn(required, core)
            self.assertIn(required, full)
        self.assertTrue(core <= full, f"Missing in requirements.txt: {sorted(core - full)}")
        for optional_hw in ("bleak", "sounddevice", "faster-whisper", "sherpa-onnx", "playwright", "pygame"):
            self.assertNotIn(optional_hw, core)
            self.assertIn(optional_hw, full)


if __name__ == "__main__":
    unittest.main()
