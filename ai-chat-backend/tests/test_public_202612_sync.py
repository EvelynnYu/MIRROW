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

    def test_backfill_respects_earliest_activity_date_and_empty_db(self):
        from contextlib import closing
        from datetime import datetime
        import gc
        from event_chronicle import EventChronicleDB
        import topic_end_maintenance

        with tempfile.TemporaryDirectory() as raw:
            db_path = Path(raw) / "chronicle.db"
            chronicle = EventChronicleDB(str(db_path))
            self.assertIsNone(chronicle.get_earliest_activity_date())

            called_dates: list[str] = []

            async def fake_ensure(date_str, *_args, **_kwargs):
                called_dates.append(date_str)
                return object(), True

            async def noop(*_args, **_kwargs):
                return ""

            now = datetime(2026, 12, 29, 12, 0, 0)
            try:
                with patch("daily_close.ensure_diary", side_effect=fake_ensure):
                    # 1. Empty DB -> 0 diaries fabricated
                    gen_empty = asyncio.run(
                        topic_end_maintenance.backfill_missing_diaries(
                            chronicle=chronicle,
                            generate_diary=noop,
                            flash_llm_func=noop,
                            max_days=30,
                            now=now,
                        )
                    )
                    self.assertEqual(gen_empty, 0)
                    self.assertEqual(called_dates, [])

                    # 2. Deployed today (first message 2026-12-29) -> 0 historical diaries
                    with closing(sqlite3.connect(db_path)) as conn:
                        conn.execute(
                            "INSERT INTO conversation_messages (active_date, session_id, timestamp, role, content) "
                            "VALUES ('2026-12-29', 's1', '2026-12-29T10:00:00', 'user', 'hi')"
                        )
                        conn.commit()
                    self.assertEqual(chronicle.get_earliest_activity_date(), "2026-12-29")
                    gen_today = asyncio.run(
                        topic_end_maintenance.backfill_missing_diaries(
                            chronicle=chronicle,
                            generate_diary=noop,
                            flash_llm_func=noop,
                            max_days=30,
                            now=now,
                        )
                    )
                    self.assertEqual(gen_today, 0)
                    self.assertEqual(called_dates, [])

                    # 3. 3-day imported history -> backfills only 2026-12-26..28
                    with closing(sqlite3.connect(db_path)) as conn:
                        conn.execute(
                            "INSERT INTO conversation_messages (active_date, session_id, timestamp, role, content) "
                            "VALUES ('2026-12-26', 's1', '2026-12-26T10:00:00', 'user', 'old')"
                        )
                        conn.commit()
                    self.assertEqual(chronicle.get_earliest_activity_date(), "2026-12-26")
                    gen_3d = asyncio.run(
                        topic_end_maintenance.backfill_missing_diaries(
                            chronicle=chronicle,
                            generate_diary=noop,
                            flash_llm_func=noop,
                            max_days=30,
                            now=now,
                        )
                    )
                    self.assertEqual(gen_3d, 3)
                    self.assertEqual(called_dates, ["2026-12-26", "2026-12-27", "2026-12-28"])

                    # 4. 45-day history -> still bounded to max_days=30
                    called_dates.clear()
                    with closing(sqlite3.connect(db_path)) as conn:
                        conn.execute(
                            "INSERT INTO diary_entries (id, date, content, summary_ids, generated_at) "
                            "VALUES ('d1', '2026-11-14', 'hi', '[]', '2026-11-14T22:00:00')"
                        )
                        conn.commit()
                    self.assertEqual(chronicle.get_earliest_activity_date(), "2026-11-14")
                    gen_30d = asyncio.run(
                        topic_end_maintenance.backfill_missing_diaries(
                            chronicle=chronicle,
                            generate_diary=noop,
                            flash_llm_func=noop,
                            max_days=30,
                            now=now,
                        )
                    )
                    self.assertEqual(gen_30d, 30)
                    self.assertEqual(called_dates[0], "2026-11-29")
                    self.assertEqual(called_dates[-1], "2026-12-28")
            finally:
                chronicle = None
                gc.collect()

    def test_semantic_memory_setup_lifecycle_router_and_embedder_fallback(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import semantic_memory_setup as sms
        import vector_embedder
        from routers import setup_router

        with tempfile.TemporaryDirectory() as raw, patch.dict(os.environ, {}, clear=True):
            root = Path(raw)
            env_path = root / ".env"
            env_path.write_text("PORT=8005\n", encoding="utf-8")
            sms.reset_worker_state_for_tests()
            try:
                with patch("api_sources.config.ENV_PATH", env_path), patch.object(sms, "_BACKEND_ROOT", root):
                    init_st = sms.get_semantic_memory_status(root, env_path)
                    self.assertEqual(init_st["state"], "needs_download")
                    self.assertFalse(init_st["ready"])
                    self.assertEqual(init_st["snapshot_path"], "")

                    # Simulated download failure -> error state (retryable)
                    def fail_dl(*_args, **_kwargs):
                        raise RuntimeError("network_fail")

                    err_st = sms.start_semantic_memory_setup(
                        "hf-mirror", backend_root=root, env_path=env_path, blocking=True, downloader=fail_dl
                    )
                    self.assertEqual(err_st["state"], "error")
                    self.assertIn("network_fail", err_st["last_error"])

                    # Retry success -> creates snapshot, persists .env & memory_v2.db, relative path only
                    def fake_dl(model_name, cache_root, _mirror):
                        snap = cache_root / ("models--" + model_name.replace("/", "--")) / "snapshots" / "rev1"
                        snap.mkdir(parents=True, exist_ok=True)
                        (snap / "config.json").write_text("{}", encoding="utf-8")
                        (snap / "modules.json").write_text("[]", encoding="utf-8")
                        (snap / "model.safetensors").write_text("stub", encoding="utf-8")
                        return "https://hf-mirror.com", snap

                    def fake_verify(_root, _env=None):
                        return {"model_name": "BAAI/bge-small-zh-v1.5", "revision": "rev1", "dimension": 512}

                    ok_st = sms.start_semantic_memory_setup(
                        "auto",
                        backend_root=root,
                        env_path=env_path,
                        blocking=True,
                        downloader=fake_dl,
                        verifier=fake_verify,
                        activator=lambda r, ep: {"updates": sms.persist_semantic_memory_env(r, ep), "warmup": {}},
                    )
                    self.assertEqual(ok_st["state"], "ready")
                    self.assertTrue(ok_st["ready"])
                    self.assertTrue(ok_st["verified"])
                    self.assertEqual(ok_st["dimension"], 512)
                    self.assertTrue(ok_st["snapshot_path"].startswith("model_cache/"))
                    self.assertNotIn(str(root), ok_st["snapshot_path"])
                    self.assertTrue((root / "events" / "memory_v2" / "memory_v2.db").is_file())
                    self.assertTrue((root / "model_cache" / ".semantic_memory_verified.json").is_file())

                    # Simulated process restart: in-memory worker state cleared, receipt + DB + .env keep ready=True
                    sms.reset_worker_state_for_tests()
                    restarted_st = sms.get_semantic_memory_status(root, env_path)
                    self.assertTrue(restarted_st["ready"])
                    self.assertTrue(restarted_st["verified"])
                    self.assertEqual(restarted_st["state"], "ready")
                    self.assertEqual(restarted_st["dimension"], 512)
                    env_txt = env_path.read_text(encoding="utf-8")
                    self.assertIn("PORT=8005", env_txt)
                    self.assertIn("MIRROW_MEMORY_V2_CONTEXT_MODE=enabled", env_txt)
                    self.assertIn("MIRROW_MEMORY_V2_SEMANTIC_ENABLED=1", env_txt)

                    # Setup router endpoints return HTTP 200 cleanly
                    app = FastAPI()
                    app.include_router(setup_router.router)
                    client = TestClient(app)
                    with patch("settings_manager.get_settings", return_value={}), \
                         patch("routers.setup_router.default_autonomous_enabled", return_value=False), \
                         patch("routers.setup_router.is_fresh_deployment", return_value=True):
                        r_status = client.get("/api/setup/status")
                        self.assertEqual(r_status.status_code, 200)
                        payload = r_status.json()
                        self.assertTrue(payload["semantic_memory"]["ready"])
                        self.assertIn("semantic_memory", {m["id"] for m in payload["modules"]})
                        r_sem = client.get("/api/setup/semantic-memory/status")
                        self.assertEqual(r_sem.status_code, 200)
                        self.assertEqual(r_sem.json()["state"], "ready")

                    # Embedder fallback picks bge-small-zh-v1.5 when MiniLM absent, keeps MiniLM when present
                    selected = vector_embedder._resolve_global_model_name(root, root / "model_cache")
                    self.assertIn("bge-small-zh-v1.5", selected)
                    legacy_snap = root / "model_cache" / "models--sentence-transformers--all-MiniLM-L6-v2" / "snapshots" / "rev0"
                    legacy_snap.mkdir(parents=True)
                    (legacy_snap / "model.safetensors").write_text("stub", encoding="utf-8")
                    self.assertEqual(
                        vector_embedder._resolve_global_model_name(root, root / "model_cache"),
                        "all-MiniLM-L6-v2",
                    )
            finally:
                sms.reset_worker_state_for_tests()

    def test_launch_verify_rejects_wrong_identity_and_dead_pids(self):
        import importlib.util
        import json
        import socket
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        lv_path = ROOT.parent / "scripts" / "launch_verify.py"
        spec = importlib.util.spec_from_file_location("launch_verify", lv_path)
        lv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lv)

        # 1. Occupied TCP port detection
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        bound_port = sock.getsockname()[1]
        try:
            self.assertEqual(lv.find_occupied_ports([bound_port]), [bound_port])
        finally:
            sock.close()
        self.assertEqual(lv.find_occupied_ports([bound_port]), [])

        # 2. HTTP 200 identity verification & PID death check
        mode = {"type": "other_html"}

        class FakeHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                if mode["type"] == "mirrow_be":
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"needs_onboarding": True, "modules": []}).encode("utf-8"))
                elif mode["type"] == "mirrow_fe":
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<title>MIRROW</title><script src=\"/src/main.tsx\"></script>")
                else:
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<title>Not Mirrow App</title>")

            def log_message(self, *_args):
                return

        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        url = f"http://127.0.0.1:{srv.server_port}/"
        try:
            self.assertFalse(lv.verify_service_identity("frontend", url)[0])
            self.assertFalse(lv.verify_service_identity("backend", url)[0])

            mode["type"] = "mirrow_fe"
            self.assertTrue(lv.verify_service_identity("frontend", url)[0])
            ok_live, _ = lv.wait_for_service("frontend", 12345, url, timeout=1.5, pid_checker=lambda _p: True)
            self.assertTrue(ok_live)
            # Exited PID must fail immediately even when HTTP 200 is healthy
            ok_dead, msg_dead = lv.wait_for_service("frontend", 12345, url, timeout=1.5, pid_checker=lambda _p: False)
            self.assertFalse(ok_dead)
            self.assertIn("exited unexpectedly", msg_dead)

            mode["type"] = "mirrow_be"
            self.assertTrue(lv.verify_service_identity("backend", url)[0])
            ok_be, _ = lv.wait_for_service("backend", 12345, url, timeout=1.5, pid_checker=lambda _p: True)
            self.assertTrue(ok_be)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_offline_startup_verified_receipt_proxy_and_host_defaults(self):
        import semantic_memory_setup as sms
        import vector_embedder

        # 1. Strict offline startup guard: missing local weights must raise before touching SentenceTransformer
        with tempfile.TemporaryDirectory() as raw, patch.dict(os.environ, {}, clear=True):
            root = Path(raw)
            env_path = root / ".env"
            env_path.write_text("PORT=8005\n", encoding="utf-8")
            with patch.object(vector_embedder, "SENTENCE_TRANSFORMERS_AVAILABLE", True), \
                 patch.object(vector_embedder, "SentenceTransformer", side_effect=AssertionError("must not download on startup")) as mock_st:
                with patch.object(vector_embedder, "__file__", str(root / "vector_embedder.py")):
                    vector_embedder.reset_global_embedder()
                    emb = vector_embedder.get_global_embedder()
                    self.assertTrue(emb.local_only)
                    with self.assertRaises(FileNotFoundError):
                        emb._ensure_model_loaded()
                    self.assertEqual(mock_st.call_count, 0)
            vector_embedder.reset_global_embedder()

            # 2. Files + .env + memory_v2.db WITHOUT verification receipt -> needs_enable (never ready=True)
            sms.reset_worker_state_for_tests()
            try:
                snap = root / "model_cache" / "models--BAAI--bge-small-zh-v1.5" / "snapshots" / "rev1"
                snap.mkdir(parents=True, exist_ok=True)
                (snap / "config.json").write_text("{}", encoding="utf-8")
                (snap / "modules.json").write_text("[]", encoding="utf-8")
                (snap / "model.safetensors").write_text("stub", encoding="utf-8")
                sms.persist_semantic_memory_env(root, env_path)
                unverified_st = sms.get_semantic_memory_status(root, env_path)
                self.assertFalse(unverified_st["ready"])
                self.assertFalse(unverified_st["verified"])
                self.assertEqual(unverified_st["state"], "needs_enable")
            finally:
                sms.reset_worker_state_for_tests()

        # 3. Proxy error hint & httpx[socks] requirement
        socks_msg = sms.format_download_error_message(
            "ImportError: Using SOCKS proxy, but the 'socksio' package is not installed."
        )
        self.assertIn("socksio", socks_msg)
        self.assertIn("httpx[socks]", socks_msg)
        self.assertIn("httpx[socks]>=0.25.0", (ROOT / "requirements-core.txt").read_text(encoding="utf-8"))
        self.assertIn("httpx[socks]>=0.25.0", (ROOT / "requirements.txt").read_text(encoding="utf-8"))

        # 4. Vite dev server safe default 127.0.0.1 + configurable MIRROW_FRONTEND_HOST
        vite_cfg = (ROOT.parent / "ai-chat-frontend" / "vite.config.ts").read_text(encoding="utf-8")
        self.assertIn("process.env.MIRROW_FRONTEND_HOST || '127.0.0.1'", vite_cfg)
        self.assertNotIn("host: '0.0.0.0'", vite_cfg)


if __name__ == "__main__":
    unittest.main()
