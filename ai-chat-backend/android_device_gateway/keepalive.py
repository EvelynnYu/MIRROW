"""Lightweight background keepalive for wireless ADB without waking the screen."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from typing import Optional

from .discovery import (
    dedupe_ready_serials,
    device_rows,
    discovery_allowed,
    is_wireless_route,
    reconnect_once,
    remember_wireless_endpoint,
)
from .gateway import _GLOBAL_LEASE_MANAGER

logger = logging.getLogger(__name__)


def _default_interval_seconds() -> float:
    raw = os.getenv("MIRROW_ADB_KEEPALIVE_SECONDS", "120")
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 120.0


def _run_adb(*args: str, timeout: float = 3.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["adb", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None


class WirelessAdbKeepalive:
    """Periodically probe wireless ADB and silently reconnect when idle."""

    def __init__(self, *, interval_seconds: float | None = None, initial_delay_seconds: float = 10.0) -> None:
        self.interval_seconds = _default_interval_seconds() if interval_seconds is None else max(0.0, float(interval_seconds))
        self.initial_delay_seconds = max(0.0, float(initial_delay_seconds))
        self._task: Optional[asyncio.Task[None]] = None
        self._last_state: str = ""

    def tick_once(self) -> str:
        """Run one non-intrusive probe/reconnect cycle; never wakes the display."""
        if _GLOBAL_LEASE_MANAGER.busy:
            return "busy"
        proc = _run_adb("devices", timeout=3.0)
        if proc is None or proc.returncode != 0:
            return "adb_unavailable"
        rows = device_rows(proc.stdout or "")
        ready = dedupe_ready_serials(rows)
        if len(ready) == 1:
            serial = ready[0]
            if is_wireless_route(serial):
                remember_wireless_endpoint(serial)
                state_proc = _run_adb("-s", serial, "get-state", timeout=3.0)
                ok = bool(state_proc and state_proc.returncode == 0 and "device" in (state_proc.stdout or "").lower())
                if ok:
                    if self._last_state != "connected":
                        logger.info("wireless_adb_keepalive state=connected")
                        self._last_state = "connected"
                    return "ok"
            else:
                return "ok"
        if not any(state.lower() == "device" for _, state in rows) and discovery_allowed(rows):
            if reconnect_once():
                if self._last_state != "connected":
                    logger.info("wireless_adb_keepalive state=reconnected")
                    self._last_state = "connected"
                return "reconnected"
            if self._last_state != "disconnected":
                logger.debug("wireless_adb_keepalive state=disconnected")
                self._last_state = "disconnected"
            return "disconnected"
        return "skipped"

    async def _loop(self) -> None:
        try:
            if self.initial_delay_seconds > 0:
                await asyncio.sleep(self.initial_delay_seconds)
            while True:
                await asyncio.to_thread(self.tick_once)
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            raise

    def start(self) -> None:
        if self.interval_seconds <= 0:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="wireless_adb_keepalive")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=2.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass


_KEEPALIVE = WirelessAdbKeepalive()


def get_wireless_keepalive() -> WirelessAdbKeepalive:
    return _KEEPALIVE
