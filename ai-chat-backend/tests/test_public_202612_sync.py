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


class Public202612MusicSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_audio_track_scoped_cookie_and_preview_and_outer_fallback(self):
        import json
        from types import SimpleNamespace
        import pyncm
        from music_system.provider import NetEaseProvider

        # 1. Scoped MUSIC_U cookie leaves global session untouched
        with tempfile.TemporaryDirectory() as tmp:
            cookie_path = Path(tmp) / "music_cookies.json"
            cookie_path.write_text(json.dumps({"cookies": {"MUSIC_U": "scoped-token"}}), encoding="utf-8")
            provider = NetEaseProvider(cookie_path)
            global_session = pyncm.GetCurrentSession()
            seen = {}

            def fake_get_track_audio(song_ids):
                current = pyncm.GetCurrentSession()
                seen["same_as_global"] = current is global_session
                seen["music_u"] = current.cookies.get("MUSIC_U")
                seen["song_ids"] = song_ids
                return {"code": 200, "data": [{"id": song_ids[0], "url": "https://cdn.example/full.mp3", "freeTrialInfo": None}]}

            def fake_anon():
                raise AssertionError("Should not login anonymously when MUSIC_U cookie exists")

            with patch("pyncm.apis.track.GetTrackAudio", side_effect=fake_get_track_audio), \
                 patch("pyncm.apis.login.LoginViaAnonymousAccount", side_effect=fake_anon):
                result = await provider.audio_track("123456")

            self.assertFalse(seen["same_as_global"])
            self.assertEqual("scoped-token", seen["music_u"])
            self.assertEqual([123456], seen["song_ids"])
            self.assertIs(pyncm.GetCurrentSession(), global_session)
            self.assertIsNotNone(result)
            self.assertEqual("https://cdn.example/full.mp3", result["url"])
            self.assertFalse(result["is_preview"])
            self.assertIsNone(result["trial_start"])
            self.assertIsNone(result["trial_end"])
            self.assertEqual("pyncm", result["source"])

        # 2. Anonymous scoped session + freeTrialInfo marks official preview clip
        with tempfile.TemporaryDirectory() as tmp:
            provider = NetEaseProvider(Path(tmp) / "missing.json")
            global_session = pyncm.GetCurrentSession()
            seen = {"anon_calls": 0}

            def fake_anon():
                seen["anon_calls"] += 1
                seen["anon_same_as_global"] = pyncm.GetCurrentSession() is global_session

            def fake_get_track_audio(song_ids):
                return {"code": 200, "data": [{
                    "id": song_ids[0],
                    "url": "https://cdn.example/trial.mp3",
                    "freeTrialInfo": {"start": 30, "end": 60},
                }]}

            with patch("pyncm.apis.login.LoginViaAnonymousAccount", side_effect=fake_anon), \
                 patch("pyncm.apis.track.GetTrackAudio", side_effect=fake_get_track_audio):
                first = await provider.audio_track("778899")
                second = await provider.audio_track("778899")

            self.assertEqual(1, seen["anon_calls"])
            self.assertFalse(seen["anon_same_as_global"])
            self.assertIs(pyncm.GetCurrentSession(), global_session)
            self.assertTrue(first["is_preview"])
            self.assertEqual(30, first["trial_start"])
            self.assertEqual(60, first["trial_end"])
            self.assertEqual("pyncm_preview", first["source"])
            self.assertEqual("pyncm_preview", second["source"])

        # 3. Fallback to public outer URL or None
        with tempfile.TemporaryDirectory() as tmp:
            provider = NetEaseProvider(Path(tmp) / "missing.json")

            class _FakeClient:
                def __init__(self, resp):
                    self._resp = resp

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def head(self, *args, **kwargs):
                    return self._resp

            with patch("pyncm.apis.login.LoginViaAnonymousAccount"), \
                 patch("pyncm.apis.track.GetTrackAudio", return_value={"code": 200, "data": [{"url": None}]}):
                with patch("music_system.provider.httpx.AsyncClient",
                           return_value=_FakeClient(SimpleNamespace(status_code=302, headers={"Location": "https://m7.music.126.net/ok.mp3"}))):
                    hit = await provider.audio_track("5566")
                self.assertIsNotNone(hit)
                self.assertEqual("https://m7.music.126.net/ok.mp3", hit["url"])
                self.assertIsNone(hit["is_preview"])
                self.assertEqual("public_outer_url", hit["source"])

                with patch("music_system.provider.httpx.AsyncClient",
                           return_value=_FakeClient(SimpleNamespace(status_code=302, headers={"Location": "https://music.163.com/404"}))):
                    miss = await provider.audio_track("5566")
                self.assertIsNone(miss)

    async def test_analyze_melody_preview_reuse_upgrade_and_rollback(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from music_cochlea import enricher
        from music_cochlea.models import SongIdentity

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "melody_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            identity = SongIdentity(title="Test Song", artist="Test Artist")

            audio_calls = []
            get_calls = []
            subproc_calls = []
            modes = iter([
                {"song_id": "101", "url": "https://cdn.example/trial.mp3", "is_preview": True, "trial_start": 30, "trial_end": 60, "source": "pyncm_preview"},
                {"song_id": "101", "url": "https://cdn.example/trial.mp3", "is_preview": True, "trial_start": 30, "trial_end": 60, "source": "pyncm_preview"},
                {"song_id": "101", "url": "https://cdn.example/full.mp3", "is_preview": False, "trial_start": None, "trial_end": None, "source": "pyncm"},
            ])

            class _FakeProvider:
                async def audio_track(self, song_id):
                    audio_calls.append(song_id)
                    return next(modes)

            class _FakeClient:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, *args, **kwargs):
                    get_calls.append(url)
                    return SimpleNamespace(content=b"x" * 12000)

            async def _fake_subprocess(*cmd, **kwargs):
                sid = cmd[2]
                subproc_calls.append(sid)
                out = cache_dir / f"{sid}_preanalysis.json"
                is_full = len(subproc_calls) >= 2
                payload = {
                    "songId": sid,
                    "duration": 210.0 if is_full else 30.0,
                    "bpm": 118,
                    "key": "G major",
                    "key_confidence": 0.86,
                    "climax_sec": 125.0 if is_full else 12.0,
                    "structure": [{"start": 0.0, "end": 30.0, "label": "高潮/副歌"}],
                    "texture": {"harmonic_ratio": 0.72, "brightness_hz": 1850.0},
                    "structure_summary": (
                        "约 118 BPM · G major（匹配度 0.86） | 高潮约在 125.0s | 段落 前奏 0-15s -> 高潮/副歌 110-140s"
                        if is_full else
                        "约 118 BPM · G major（匹配度 0.86） | 高潮约在 12.0s | 段落 高潮/副歌 0-30s"
                    ),
                    "segments": [{"start": 0.0, "end": 15.0, "avgEnergy": 0.12}],
                }
                out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

                class _Proc:
                    returncode = 0

                    async def wait(self):
                        return 0

                return _Proc()

            provider = _FakeProvider()
            with patch("music_cochlea.enricher._melody_cache_dir", return_value=str(cache_dir)), \
                 patch("music_cochlea.enricher.httpx.AsyncClient", return_value=_FakeClient()), \
                 patch("music_cochlea.enricher.asyncio.create_subprocess_exec", side_effect=_fake_subprocess):
                flash = AsyncMock(return_value="明亮轻快的旋律线。")
                res1 = await enricher.analyze_melody(identity, flash_llm_func=flash, song_id=101, provider=provider)
                self.assertTrue(res1["is_preview"])
                self.assertEqual(30, res1["trial_start"])
                self.assertEqual(60, res1["trial_end"])
                self.assertIn("仅官方试听片段 30-60s，不含全曲结构", res1["structure_summary"])
                self.assertNotIn("高潮约在", res1["structure_summary"])
                self.assertNotIn("段落", res1["structure_summary"])
                self.assertTrue(res1["melody_summary"].startswith("【仅官方试听片段 30-60s，不含全曲结构】"))
                self.assertEqual(1, len(get_calls))

                res2 = await enricher.analyze_melody(identity, song_id=101, provider=provider)
                self.assertTrue(res2["is_preview"])
                self.assertEqual(1, len(get_calls))

                res3 = await enricher.analyze_melody(identity, song_id=101, provider=provider)
                self.assertFalse(res3["is_preview"])
                self.assertNotIn("trial_start", res3)
                self.assertIn("高潮约在 125.0s", res3["melody_summary"])
                self.assertEqual(2, len(get_calls))

                audio_calls_before = len(audio_calls)
                res4 = await enricher.analyze_melody(identity, song_id=101, provider=provider)
                self.assertFalse(res4["is_preview"])
                self.assertEqual(audio_calls_before, len(audio_calls))

        # Preserve preview cache when upgrade analysis fails
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "melody_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_file = cache_dir / "202_preanalysis.json"
            cache_file.write_text(json.dumps({
                "songId": "202", "duration": 30.0, "bpm": 96, "key": "C major",
                "is_preview": True, "trial_start": 15, "trial_end": 45,
                "structure_summary": "【仅官方试听片段 15-45s，不含全曲结构】约 96 BPM · C major",
            }, ensure_ascii=False), encoding="utf-8")

            class _FakeUpgradeProvider:
                async def audio_track(self, song_id):
                    return {"song_id": song_id, "url": "https://cdn.example/full.mp3", "is_preview": False}

            class _FakeUpgradeClient:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, *args, **kwargs):
                    return SimpleNamespace(content=b"y" * 12000)

            async def _failing_subprocess(*cmd, **kwargs):
                class _Proc:
                    returncode = 1

                    async def wait(self):
                        return 1

                return _Proc()

            with patch("music_cochlea.enricher._melody_cache_dir", return_value=str(cache_dir)), \
                 patch("music_cochlea.enricher.httpx.AsyncClient", return_value=_FakeUpgradeClient()), \
                 patch("music_cochlea.enricher.asyncio.create_subprocess_exec", side_effect=_failing_subprocess):
                res = await enricher.analyze_melody(
                    SongIdentity(title="UpgradeFail", artist="Artist"),
                    song_id=202,
                    provider=_FakeUpgradeProvider(),
                )
            self.assertTrue(res["is_preview"])
            saved = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertTrue(saved["is_preview"])

    async def test_materials_prepare_passes_service_provider_and_persists_preview(self):
        from unittest.mock import AsyncMock
        from music_system import materials
        from music_system.service import MusicService
        from music_system.store import MusicStore

        with tempfile.TemporaryDirectory() as tmp:
            store = MusicStore(Path(tmp) / "music.db")
            service = MusicService(store=store)
            service.store.save_material("303", {"lyrics": "line 1\nline 2"})
            fake_analyze = AsyncMock(return_value={
                "bpm": 100,
                "key": "D major",
                "is_preview": True,
                "trial_start": 30,
                "trial_end": 60,
                "melody_summary": "【仅官方试听片段 30-60s，不含全曲结构】约 100 BPM · D major",
            })
            with patch("music_system.materials.get_service", return_value=service), \
                 patch("music_cochlea.enricher._melody_cache_dir", return_value=tmp), \
                 patch("music_cochlea.enricher.analyze_melody", fake_analyze):
                prepared = await materials.prepare(
                    {"id": "303", "name": "Song", "artist": "Artist"},
                    analyze=True,
                )
            self.assertIs(fake_analyze.await_args.kwargs["provider"], service.provider)
            self.assertTrue(prepared["is_preview"])
            self.assertIn("仅官方试听片段 30-60s", prepared["melody_summary"])
            persisted = store.material("303")
            self.assertTrue(persisted["is_preview"])
            self.assertEqual(30, persisted["trial_start"])

    def test_legacy_netease_api_absent_and_music_modules_import_cleanly(self):
        import importlib
        import importlib.util
        import os
        import re

        legacy_name = "netease" + "_api"
        self.assertIsNone(importlib.util.find_spec(legacy_name))
        for mod_name in (
            "music_system.provider",
            "music_system.materials",
            "music_cochlea.enricher",
            "behavior_scheduler.cloud_music_tool",
        ):
            importlib.import_module(mod_name)

        import_pat = re.compile(r"(?:^|\s)(?:from|import)\s+" + legacy_name + r"\b")
        hits = []
        for base in [ROOT, ROOT.parent / "scripts"]:
            if not base.is_dir():
                continue
            for root_dir, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d not in {".venv", "venv", "__pycache__", "data"}]
                for name in files:
                    if not name.endswith(".py"):
                        continue
                    path = Path(root_dir) / name
                    text = path.read_text(encoding="utf-8", errors="ignore")
                    if import_pat.search(text):
                        hits.append(str(path))
        self.assertEqual([], hits)

    async def test_zero_pyncm_public_http_fallback(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from music_cochlea import enricher
        from music_cochlea.models import SongIdentity
        from music_system import materials
        from music_system.provider import NetEaseProvider
        from music_system.service import MusicService
        from music_system.store import MusicStore

        with tempfile.TemporaryDirectory() as tmp:
            cookie_path = Path(tmp) / "music_cookies.json"
            cookie_path.write_text(json.dumps({"cookies": {"MUSIC_U": "fallback-cookie"}}), encoding="utf-8")
            provider = NetEaseProvider(cookie_path)
            store = MusicStore(Path(tmp) / "music.db")
            service = MusicService(store=store, provider=provider)
            seen_cookies = []

            class _FakeClient:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, params=None, headers=None, cookies=None):
                    seen_cookies.append((url, cookies))
                    if "/api/search/get/web" in url:
                        return SimpleNamespace(json=lambda: {
                            "code": 200,
                            "result": {"songs": [{
                                "id": 1001, "name": "夜曲",
                                "artists": [{"name": "周杰伦"}],
                                "album": {"name": "十一月的萧邦", "picUrl": "https://p1.music.126.net/a.jpg"},
                                "duration": 226000,
                            }]},
                        })
                    if "/api/song/detail" in url:
                        return SimpleNamespace(json=lambda: {
                            "code": 200,
                            "songs": [{
                                "id": 1001, "name": "夜曲",
                                "ar": [{"name": "周杰伦"}],
                                "al": {"name": "十一月的萧邦", "picUrl": "https://p1.music.126.net/a.jpg"},
                                "dt": 226000,
                            }],
                        })
                    if "/api/song/lyric" in url:
                        return SimpleNamespace(json=lambda: {
                            "code": 200,
                            "lrc": {"lyric": "[00:01.00]一群嗜血的蚂蚁"},
                            "tlyric": {"lyric": ""},
                        })
                    return SimpleNamespace(json=lambda: {"code": 404})

                async def head(self, url, headers=None, cookies=None):
                    seen_cookies.append((url, cookies))
                    return SimpleNamespace(status_code=302, headers={"Location": "https://m7.music.126.net/1001.mp3"})

            no_pyncm = {
                "pyncm": None,
                "pyncm.apis": None,
                "pyncm.apis.cloudsearch": None,
                "pyncm.apis.track": None,
                "pyncm.apis.login": None,
            }
            with patch.dict(sys.modules, no_pyncm), \
                 patch("music_system.provider.httpx.AsyncClient", return_value=_FakeClient()), \
                 patch("music_cochlea.enricher.httpx.AsyncClient", return_value=_FakeClient()), \
                 patch("music_system.service.get_service", return_value=service), \
                 patch("music_system.materials.get_service", return_value=service), \
                 patch("music_cochlea.enricher._search_memories", AsyncMock(return_value=[])):
                searched = await provider.search("夜曲", limit=5)
                self.assertEqual(1, len(searched))
                self.assertEqual("1001", searched[0]["id"])
                self.assertEqual("夜曲", searched[0]["name"])
                self.assertEqual("周杰伦", searched[0]["artist"])

                detail = await provider.song("1001")
                self.assertEqual("1001", detail["id"])

                audio = await provider.audio_track("1001")
                self.assertEqual("https://m7.music.126.net/1001.mp3", audio["url"])
                self.assertIsNone(audio["is_preview"])
                self.assertEqual("public_outer_url", audio["source"])

                meta = await enricher.enrich_song(SongIdentity(title="夜曲", artist="周杰伦"))
                self.assertEqual(1001, meta.netease_song_id)
                self.assertIn("一群嗜血的蚂蚁", meta.lyrics)

                prepared = await materials.prepare({"id": "1001", "name": "夜曲", "artist": "周杰伦"}, analyze=False)
                self.assertIn("一群嗜血的蚂蚁", prepared["lyrics"])
                self.assertEqual("网易云公开歌词接口", prepared["source"])

            self.assertTrue(any(c == {"MUSIC_U": "fallback-cookie"} for _, c in seen_cookies))

    async def test_materials_and_cochlea_preview_upgrade_cooldown(self):
        import asyncio
        import time
        from unittest.mock import AsyncMock
        from music_cochlea import cochlea as cochlea_mod
        from music_cochlea.cache import SongCache
        from music_cochlea.enricher import PREVIEW_UPGRADE_COOLDOWN_SECONDS
        from music_cochlea.models import SongIdentity
        from music_system import materials
        from music_system.service import MusicService
        from music_system.store import MusicStore

        with tempfile.TemporaryDirectory() as tmp:
            store = MusicStore(Path(tmp) / "music.db")
            service = MusicService(store=store)
            store.save_material("404", {
                "lyrics": "l1",
                "melody_summary": "【仅官方试听片段 30-60s，不含全曲结构】约 98 BPM",
                "is_preview": True,
                "trial_start": 30,
                "trial_end": 60,
                "preview_checked_at": time.time() - 60,
            })
            song = {"id": "404", "name": "Song", "artist": "Artist"}
            calls = []

            async def fake_analyze(identity, song_id=None, provider=None, **_kwargs):
                calls.append(len(calls) + 1)
                if len(calls) == 1:
                    return {
                        "bpm": 98,
                        "key": "A minor",
                        "is_preview": True,
                        "trial_start": 30,
                        "trial_end": 60,
                        "preview_checked_at": time.time(),
                        "melody_summary": "【仅官方试听片段 30-60s，不含全曲结构】约 98 BPM",
                    }
                return {
                    "bpm": 98,
                    "key": "A minor",
                    "is_preview": False,
                    "melody_summary": "约 98 BPM · A minor | 高潮约在 110.0s",
                }

            with patch("music_system.materials.get_service", return_value=service), \
                 patch("music_cochlea.enricher._melody_cache_dir", return_value=tmp), \
                 patch("music_cochlea.enricher.analyze_melody", side_effect=fake_analyze):
                self.assertFalse(materials.schedule_analysis(song))
                res_cool = await materials.prepare(song, analyze=True)
                self.assertEqual(0, len(calls))
                self.assertTrue(res_cool["is_preview"])

                cur = store.material("404")
                cur["preview_checked_at"] = time.time() - (PREVIEW_UPGRADE_COOLDOWN_SECONDS + 10)
                store.save_material("404", cur)
                res_still_prev = await materials.prepare(song, analyze=True)
                self.assertEqual(1, len(calls))
                self.assertTrue(res_still_prev["is_preview"])

                self.assertFalse(materials.schedule_analysis(song))
                await materials.prepare(song, analyze=True)
                self.assertEqual(1, len(calls))

                service.provider._last_login_at = time.time() + 10.0
                self.assertTrue(materials.schedule_analysis(song))
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                await materials.stop()
                self.assertEqual(2, len(calls))
                upgraded = store.material("404")
                self.assertFalse(upgraded["is_preview"])
                self.assertEqual("约 98 BPM · A minor | 高潮约在 110.0s", upgraded["melody_summary"])
                self.assertNotIn("trial_start", upgraded)
                self.assertNotIn("preview_checked_at", upgraded)

                self.assertFalse(materials.schedule_analysis(song))
                await materials.prepare(song, analyze=True)
                self.assertEqual(2, len(calls))

            # MusicCochlea + SongCache cooldown & legacy preview upgrade
            import gc
            cache = SongCache(str(Path(tmp) / "cochlea.db"))
            ident = SongIdentity(title="PreviewSong", artist="Artist")
            cache.upsert_meta(ident.fingerprint, ident, lyrics="l1", netease_song_id=505)
            cache.upsert_melody_features(
                ident.fingerprint,
                bpm=95,
                key_name="C major",
                melody_summary="【仅官方试听片段 30-60s，不含全曲结构】约 95 BPM",
                is_preview=True,
                preview_checked_at=time.time() - 60,
            )

            class _DummyDetector:
                def __init__(self, **_kwargs):
                    pass

            with patch("music_cochlea.capture.SongDetector", _DummyDetector), \
                 patch("music_cochlea.commanded_playback.setup_commanded_playback", return_value=AsyncMock()), \
                 patch("music_cochlea.cochlea.SongCache", return_value=cache):
                mc = cochlea_mod.MusicCochlea()
            mc._running = True

            cochlea_calls = []

            async def fake_cochlea_analyze(identity, flash_llm_func=None, song_id=None, **_kwargs):
                cochlea_calls.append(song_id)
                return {
                    "bpm": 95,
                    "key": "C major",
                    "is_preview": False,
                    "melody_summary": "约 95 BPM · C major | 高潮约在 120.0s",
                }

            with patch.object(mc, "_try_push_node1_delayed", AsyncMock()), \
                 patch("music_cochlea.enricher._search_memories", AsyncMock(return_value=[])), \
                 patch("music_cochlea.enricher.analyze_melody", side_effect=fake_cochlea_analyze):
                await mc._on_new_song(ident)
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertEqual(0, len(cochlea_calls))

                conn = cache._get_conn()
                try:
                    with conn:
                        conn.execute(
                            "UPDATE song_meta SET melody_is_preview = 0, preview_checked_at = NULL WHERE fingerprint = ?",
                            (ident.fingerprint,),
                        )
                finally:
                    conn.close()
                mc._preview_upgrade_checked_at.clear()
                await mc._on_new_song(ident)
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertEqual([505], cochlea_calls)

                row = cache.get_meta(ident.fingerprint)
                self.assertEqual(0, row["melody_is_preview"])
                self.assertIsNone(row["preview_checked_at"])
                self.assertEqual("约 95 BPM · C major | 高潮约在 120.0s", row["melody_summary"])

                await mc._on_new_song(ident)
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertEqual([505], cochlea_calls)
            gc.collect()

    async def test_outer_url_mixed_preview_and_core_dependency_docs(self):
        import json
        from unittest.mock import AsyncMock
        from music_cochlea import enricher
        from music_cochlea.models import SongIdentity
        from music_system import materials
        from music_system.service import MusicService
        from music_system.store import MusicStore

        # 1. requirements-core & requirements both include librosa & matplotlib, README documents concrete pyncm fork & commit
        req_core = (ROOT / "requirements-core.txt").read_text(encoding="utf-8")
        req_full = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        for req_txt in (req_core, req_full):
            self.assertIn("librosa>=0.10.0", req_txt)
            self.assertIn("matplotlib>=3.7.0", req_txt)
        readme = (ROOT.parent / "README.md").read_text(encoding="utf-8")
        self.assertIn("https://github.com/lmc2007/pyncmfork", readme)
        self.assertIn("1.8.1", readme)
        self.assertIn("cd2c4e52a76a02259d322c8bbd56d050510fdd88", readme)

        # 2. Mixed preview records + public outer URL clip vs full-song detection
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "melody_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            identity = SongIdentity(title="OuterClip", artist="Artist")

            (cache_dir / "606_preanalysis.json").write_text(
                json.dumps({
                    "songId": "606", "duration": 30.0, "bpm": 102, "key": "C major",
                    "is_preview": False,
                    "structure_summary": "【仅官方试听片段 约 30s，不含全曲结构】约 102 BPM",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            self.assertTrue(enricher.is_preview_melody({
                "is_preview": False,
                "melody_summary": "【仅官方试听片段 30-60s，不含全曲结构】约 102 BPM",
            }))
            self.assertTrue(enricher.is_preview_melody({
                "is_preview": False,
                "structure_summary": "【仅官方试听片段 约 30s，不含全曲结构】约 102 BPM",
            }))

            tracks = iter([
                {"song_id": "606", "url": "https://m7.music.126.net/trial.mp3", "is_preview": None, "trial_start": None, "trial_end": None, "source": "public_outer_url"},
                {"song_id": "606", "url": "https://m7.music.126.net/full.mp3", "is_preview": None, "trial_start": None, "trial_end": None, "source": "public_outer_url"},
            ])
            subproc_calls = []

            class _FakeOuterProvider:
                async def audio_track(self, song_id):
                    return next(tracks)

                async def song(self, song_id):
                    return {"id": song_id, "duration": 210000}

            class _FakeClient:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, *args, **kwargs):
                    return SimpleNamespace(content=b"z" * 12000)

            async def _fake_subprocess(*cmd, **kwargs):
                sid = cmd[2]
                subproc_calls.append(sid)
                is_full = len(subproc_calls) >= 2
                payload = {
                    "songId": sid,
                    "duration": 205.0 if is_full else 30.0,
                    "bpm": 102,
                    "key": "C major",
                    "climax_sec": 120.0 if is_full else 12.0,
                    "structure": [{"start": 0.0, "end": 15.0, "label": "副歌"}],
                    "texture": {"harmonic_ratio": 0.7, "brightness_hz": 1800.0},
                    "structure_summary": (
                        "约 102 BPM · C major | 高潮约在 120.0s"
                        if is_full else
                        "约 102 BPM · C major | 高潮约在 12.0s"
                    ),
                    "segments": [{"start": 0.0, "end": 15.0, "avgEnergy": 0.1}],
                }
                (cache_dir / f"{sid}_preanalysis.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

                class _Proc:
                    returncode = 0

                    async def wait(self):
                        return 0

                return _Proc()

            provider = _FakeOuterProvider()
            with patch("music_cochlea.enricher._melody_cache_dir", return_value=str(cache_dir)), \
                 patch("music_cochlea.enricher.httpx.AsyncClient", return_value=_FakeClient()), \
                 patch("music_cochlea.enricher.asyncio.create_subprocess_exec", side_effect=_fake_subprocess):
                short_res = await enricher.analyze_melody(identity, song_id=606, provider=provider)
                self.assertTrue(short_res["is_preview"])
                self.assertIn("约 30s", short_res["melody_summary"])

                full_res = await enricher.analyze_melody(identity, song_id=606, provider=provider)
                self.assertFalse(full_res["is_preview"])
                self.assertIn("高潮约在 120.0s", full_res["melody_summary"])

            store = MusicStore(Path(tmp) / "music.db")
            service = MusicService(store=store)
            store.save_material("707", {
                "lyrics": "l1",
                "is_preview": False,
                "melody_summary": "【仅官方试听片段 30-60s，不含全曲结构】约 96 BPM",
            })
            song707 = {"id": "707", "name": "Mixed", "artist": "Artist", "duration": 200000}
            fake_analyze = AsyncMock(return_value={
                "bpm": 96,
                "key": "G major",
                "is_preview": False,
                "melody_summary": "约 96 BPM · G major | 高潮约在 100.0s",
            })
            with patch("music_system.materials.get_service", return_value=service), \
                 patch("music_cochlea.enricher._melody_cache_dir", return_value=str(cache_dir)), \
                 patch("music_cochlea.enricher.analyze_melody", fake_analyze):
                self.assertTrue(materials.schedule_analysis(song707))
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                await materials.stop()
                self.assertEqual(1, fake_analyze.await_count)
                self.assertEqual(200.0, fake_analyze.await_args.kwargs["expected_duration_sec"])
                upgraded = store.material("707")
                self.assertFalse(upgraded["is_preview"])
                self.assertIn("高潮约在 100.0s", upgraded["melody_summary"])


if __name__ == "__main__":
    unittest.main()
