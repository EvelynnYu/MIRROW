"""Tests for the zero-dependency built-in Web Settings UI."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from windows_power_mcp.service import PowerManagementService
from windows_power_mcp.store import PowerStore
from windows_power_mcp.web_ui import create_ui_server
from windows_power_mcp.win_backend import FakePowerBackend


class WebUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 12, 14, 1, 5, 0)
        self.store = PowerStore(Path(self.tmp.name) / "power.db")
        self.store.initialize()
        self.backend = FakePowerBackend(boot_time=self.now - timedelta(days=1))
        self.service = PowerManagementService(
            self.store,
            backend=self.backend,
            clock=lambda: self.now,
            enable_wake_monitor=False,
            tick_interval_seconds=60.0,
        )
        self.server = create_ui_server(self.service, host="127.0.0.1", port=0, start_service=False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)
        self.tmp.cleanup()

    def _req(self, path: str, *, method: str = "GET", body: dict | None = None):
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if raw is not None else {}
        req = Request(f"{self.base}{path}", data=raw, method=method, headers=headers)
        with urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")

    def test_html_page_and_api_roundtrip(self):
        code, ctype, html = self._req("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("Windows 自主电源托管", html)
        self.assertIn("每日默认入睡时间", html)
        self.assertIn("无人参与自动回睡", html)

        # Initial status
        code, _, raw_st = self._req("/api/status")
        self.assertEqual(code, 200)
        st = json.loads(raw_st)
        self.assertFalse(st["policy"]["enabled"])
        self.assertEqual(st["readiness"]["unattended_sleep_timeout_seconds"], 0)

        # Update policy + default daily rest schedule
        code, _, raw_upd = self._req(
            "/api/policy",
            method="PUT",
            body={
                "enabled": True,
                "window_start": "01:00",
                "window_end": "09:00",
                "default_sleep_time": "02:30",
                "default_wake_time": "08:00",
                "sleep_mode": "sleep",
            },
        )
        self.assertEqual(code, 200)
        upd = json.loads(raw_upd)
        self.assertTrue(upd["policy"]["enabled"])
        self.assertEqual(upd["policy"]["default_sleep_time"], "02:30")
        self.assertEqual(upd["default_schedule"]["plan"]["source"], "default_schedule")

        # Manual override + cancel
        code, _, raw_sched = self._req(
            "/api/schedule",
            method="POST",
            body={"sleep_at": "03:00", "wake_at": None, "note": "manual test"},
        )
        self.assertEqual(code, 200)
        sched = json.loads(raw_sched)
        self.assertEqual(sched["plan"]["source"], "web_ui")
        self.assertIsNone(sched["plan"]["effective_wake_at"])

        code, _, raw_del = self._req("/api/schedule", method="DELETE")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw_del)["cancelled_count"], 1)

        # Out-of-window default_sleep_time returns 400
        with self.assertRaises(HTTPError) as ctx:
            self._req(
                "/api/policy",
                method="PUT",
                body={"window_start": "01:00", "window_end": "09:00", "default_sleep_time": "12:00"},
            )
        self.assertEqual(ctx.exception.code, 400)

        # History endpoint
        code, _, raw_hist = self._req("/api/history")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw_hist)["items"], [])


if __name__ == "__main__":
    unittest.main()
