"""OS power abstraction, read-only Windows diagnostics, and resume monitor."""

from __future__ import annotations

import base64
import ctypes
import json
import locale
import logging
import re
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Protocol

logger = logging.getLogger(__name__)


class SystemPowerBackend(Protocol):
    def schedule_wake_timer(self, wake_at: datetime, task_name: str) -> dict[str, Any]: ...
    def cancel_wake_timer(self, task_name: str) -> dict[str, Any]: ...
    def enter_sleep(self, mode: str) -> dict[str, Any]: ...
    def keep_awake_after_resume(self) -> dict[str, Any]: ...
    def trigger_restart(self, delay_seconds: int = 25, reason: str = "") -> dict[str, Any]: ...
    def get_system_uptime_boot_time(self) -> Optional[datetime]: ...
    def inspect_readiness(self) -> dict[str, Any]: ...


class FakePowerBackend:
    """In-memory backend for unit and integration tests (zero OS side effects)."""

    def __init__(self, *, boot_time: Optional[datetime] = None):
        self.scheduled_timers: list[dict[str, Any]] = []
        self.cancelled_timers: list[str] = []
        self.sleep_calls: list[dict[str, Any]] = []
        self.keep_awake_calls: int = 0
        self.restart_calls: list[dict[str, Any]] = []
        self.boot_time: Optional[datetime] = boot_time
        self.recent_wake_source: dict[str, Any] = {"classification": "unknown"}
        self.readiness_payload: dict[str, Any] = {
            "platform": "windows",
            "supports_s3_sleep": True,
            "supports_s4_hibernate": True,
            "hybrid_sleep_enabled": True,
            "rtc_wake_policy": "enabled",
            "unattended_sleep_timeout_seconds": 0,
            "no_lock_screen": False,
            "auto_admin_logon": False,
            "wake_armed_devices": [],
            "notes": [],
        }
        self.on_enter_sleep: Optional[Callable[[str], None]] = None

    def schedule_wake_timer(self, wake_at: datetime, task_name: str) -> dict[str, Any]:
        entry = {"task_name": task_name, "wake_at": wake_at.isoformat(timespec="seconds")}
        self.scheduled_timers.append(entry)
        return {"ok": True, **entry}

    def cancel_wake_timer(self, task_name: str) -> dict[str, Any]:
        self.cancelled_timers.append(task_name)
        return {"ok": True, "task_name": task_name}

    def enter_sleep(self, mode: str) -> dict[str, Any]:
        self.sleep_calls.append({"mode": mode})
        if self.on_enter_sleep is not None:
            self.on_enter_sleep(mode)
        return {"ok": True, "mode": mode}

    def keep_awake_after_resume(self) -> dict[str, Any]:
        self.keep_awake_calls += 1
        return {"ok": True}

    def trigger_restart(self, delay_seconds: int = 25, reason: str = "") -> dict[str, Any]:
        entry = {"delay_seconds": delay_seconds, "reason": reason}
        self.restart_calls.append(entry)
        return {"ok": True, **entry}

    def get_system_uptime_boot_time(self) -> Optional[datetime]:
        return self.boot_time

    def inspect_readiness(self) -> dict[str, Any]:
        return dict(self.readiness_payload)

    def inspect_recent_wake_source(self, woke_at: datetime, window_seconds: int = 45) -> dict[str, Any]:
        return dict(self.recent_wake_source)


def _encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _decode_console(raw: bytes | str | None) -> str:
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw
    encodings = ["utf-8", locale.getpreferredencoding(False) or "mbcs", "gbk"]
    for enc in encodings:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _run_powershell(script: str, *, timeout: int = 15) -> subprocess.CompletedProcess[bytes]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", _encode_ps(script)],
        capture_output=True,
        timeout=timeout,
        check=False,
        creationflags=flags,
    )


class WindowsPowerBackend:
    """Real Windows power adapter using Task Scheduler WakeToRun and SetSuspendState."""

    def schedule_wake_timer(self, wake_at: datetime, task_name: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "windows_only"}
        safe_name = str(task_name or "WindowsPowerMCP_WakeTimer").strip()[:120]
        at_iso = wake_at.strftime("%Y-%m-%dT%H:%M:%S")
        script = (
            f"$taskName = {_ps_quote(safe_name)};\n"
            f"$at = [datetime]::ParseExact({_ps_quote(at_iso)}, 'yyyy-MM-ddTHH:mm:ss', $null);\n"
            "$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit 0';\n"
            "$trigger = New-ScheduledTaskTrigger -Once -At $at;\n"
            "$settings = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable;\n"
            "Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null;\n"
        )
        proc = _run_powershell(script, timeout=15)
        if proc.returncode != 0:
            err = _decode_console(proc.stderr) or _decode_console(proc.stdout) or f"exit_{proc.returncode}"
            return {
                "ok": False,
                "error": err.strip()[:300],
            }
        return {"ok": True, "task_name": safe_name, "wake_at": at_iso}

    def cancel_wake_timer(self, task_name: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "windows_only"}
        safe_name = str(task_name or "WindowsPowerMCP_WakeTimer").strip()[:120]
        script = f"Unregister-ScheduledTask -TaskName {_ps_quote(safe_name)} -Confirm:$false -ErrorAction SilentlyContinue | Out-Null;"
        proc = _run_powershell(script, timeout=15)
        if proc.returncode != 0:
            err = _decode_console(proc.stderr) or _decode_console(proc.stdout) or f"exit_{proc.returncode}"
            return {
                "ok": False,
                "error": err.strip()[:300],
            }
        return {"ok": True, "task_name": safe_name}

    def enter_sleep(self, mode: str) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "windows_only"}
        hibernate = 1 if str(mode).strip().lower() == "hibernate" else 0
        ok = bool(ctypes.windll.powrprof.SetSuspendState(hibernate, 0, 0))
        return {"ok": ok, "mode": "hibernate" if hibernate else "sleep"}

    def keep_awake_after_resume(self) -> dict[str, Any]:
        """Reset Windows unattended sleep timer right after an unattended timer wake."""
        if sys.platform != "win32":
            return {"ok": False, "error": "windows_only"}
        prev = int(ctypes.windll.kernel32.SetThreadExecutionState(0x00000001))
        return {"ok": bool(prev), "previous_state": prev}

    def trigger_restart(self, delay_seconds: int = 25, reason: str = "") -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "windows_only"}
        delay = max(5, min(600, int(delay_seconds)))
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = ["shutdown.exe", "/r", "/t", str(delay)]
        if reason:
            cmd.extend(["/c", str(reason)[:200]])
        proc = subprocess.run(cmd, capture_output=True, timeout=10, check=False, creationflags=flags)
        if proc.returncode != 0:
            err = _decode_console(proc.stderr) or _decode_console(proc.stdout) or f"exit_{proc.returncode}"
            return {"ok": False, "error": err.strip()[:300]}
        return {"ok": True, "delay_seconds": delay}

    def get_system_uptime_boot_time(self) -> Optional[datetime]:
        if sys.platform != "win32":
            return None
        try:
            millis = int(ctypes.windll.kernel32.GetTickCount64())
            return (datetime.now() - timedelta(milliseconds=millis)).replace(microsecond=0)
        except Exception:
            return None

    def inspect_readiness(self) -> dict[str, Any]:
        """Pure read-only system power readiness check (never modifies OS settings)."""
        if sys.platform != "win32":
            return {"platform": sys.platform, "supported": False, "notes": ["Windows only"]}

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        notes: list[str] = []

        def _run_cmd(args: list[str]) -> str:
            try:
                proc = subprocess.run(args, capture_output=True, timeout=6, check=False, creationflags=flags)
                return _decode_console(proc.stdout)
            except Exception as exc:
                notes.append(f"{args[0]} error: {type(exc).__name__}")
                return ""

        avail = _run_cmd(["powercfg", "/a"])
        supported_part = avail
        for marker in ("没有以下睡眠状态", "are not available on this system"):
            if marker in avail:
                supported_part, _, _ = avail.partition(marker)
                break
        supports_s3 = "(S3)" in supported_part
        supports_s4 = ("休眠" in supported_part) or ("Hibernate" in supported_part)

        rtc_out = _run_cmd(["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", "RTCWAKE"])
        rtc_policy = "unknown"
        for line in rtc_out.splitlines():
            if "0x00000001" in line and ("当前" in line or "Current" in line):
                rtc_policy = "enabled"
                break
            if "0x00000002" in line and ("当前" in line or "Current" in line):
                rtc_policy = "important_only"
                break
            if "0x00000000" in line and ("当前" in line or "Current" in line):
                rtc_policy = "disabled"
                break

        hybrid_out = _run_cmd(["powercfg", "/q", "SCHEME_CURRENT", "SUB_SLEEP", "HYBRIDSLEEP"])
        hybrid_enabled: Optional[bool] = None
        for line in hybrid_out.splitlines():
            if "0x00000001" in line and ("当前" in line or "Current" in line):
                hybrid_enabled = True
                break
            if "0x00000000" in line and ("当前" in line or "Current" in line):
                hybrid_enabled = False
                break

        unattend_out = _run_cmd(["powercfg", "/qh", "SCHEME_CURRENT", "SUB_SLEEP", "7bc4a2f9-d8fc-4469-b07b-33eb785aaca0"])
        unattended_sleep_timeout: Optional[int] = None
        for marker in (("当前交流", "Current AC"), ("当前", "Current")):
            for line in unattend_out.splitlines():
                if any(tok in line for tok in marker):
                    match = re.search(r"0x([0-9a-fA-F]+)", line)
                    if match:
                        unattended_sleep_timeout = int(match.group(1), 16)
                        break
            if unattended_sleep_timeout is not None:
                break
        if isinstance(unattended_sleep_timeout, int) and unattended_sleep_timeout > 0:
            notes.append(
                f"UNATTENDSLEEP is {unattended_sleep_timeout}s; set to 0 to prevent Windows from re-sleeping after unattended timer wake."
            )

        wake_armed = [
            line.strip()
            for line in _run_cmd(["powercfg", "/devicequery", "wake_armed"]).splitlines()
            if line.strip() and line.strip().upper() != "NONE"
        ]

        no_lock_screen = False
        auto_admin_logon = False
        try:
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Policies\Microsoft\Windows\Personalization") as k:
                    val, _ = winreg.QueryValueEx(k, "NoLockScreen")
                    no_lock_screen = bool(int(val))
            except OSError:
                pass
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon") as k:
                    val, _ = winreg.QueryValueEx(k, "AutoAdminLogon")
                    auto_admin_logon = str(val).strip() == "1"
            except OSError:
                pass
        except ImportError:
            pass

        boot_time = self.get_system_uptime_boot_time()
        return {
            "platform": "windows",
            "supports_s3_sleep": supports_s3,
            "supports_s4_hibernate": supports_s4,
            "hybrid_sleep_enabled": hybrid_enabled,
            "rtc_wake_policy": rtc_policy,
            "unattended_sleep_timeout_seconds": unattended_sleep_timeout,
            "no_lock_screen": no_lock_screen,
            "auto_admin_logon": auto_admin_logon,
            "wake_armed_devices": wake_armed,
            "system_boot_time": boot_time.isoformat(timespec="seconds") if boot_time else None,
            "notes": notes,
        }

    def inspect_recent_wake_source(self, woke_at: datetime, window_seconds: int = 45) -> dict[str, Any]:
        """Inspect recent Power-Troubleshooter + Kernel-Power 566 events around wake time."""
        if sys.platform != "win32":
            return {"classification": "unknown"}
        span = max(10, min(300, int(window_seconds)))
        utc_woke = woke_at.astimezone(timezone.utc) if woke_at.tzinfo else woke_at.astimezone().astimezone(timezone.utc)
        t0 = (utc_woke - timedelta(seconds=span)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        t1 = (utc_woke + timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%S.999Z")
        xpath = (
            "*[System[((Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1) "
            "or (Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=566)) "
            f"and TimeCreated[@SystemTime>='{t0}' and @SystemTime<='{t1}']]]"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                ["wevtutil.exe", "qe", "System", "/q:" + xpath, "/f:xml", "/e:Events", "/uni:true"],
                capture_output=True,
                timeout=5,
                check=False,
                creationflags=flags,
            )
        except Exception as exc:
            logger.debug("inspect_recent_wake_source failed: %s", exc)
            return {"classification": "unknown"}
        if proc.returncode != 0 or not proc.stdout:
            return {"classification": "unknown"}

        text = proc.stdout.decode("utf-16", errors="replace").lstrip("\ufeff").strip()
        if not text:
            return {"classification": "unknown"}
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return {"classification": "unknown"}

        ns = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
        pt_type: Optional[int] = None
        kp_reasons: list[int] = []
        for ev in root.findall("e:Event", ns):
            prov_el = ev.find("e:System/e:Provider", ns)
            eid_el = ev.find("e:System/e:EventID", ns)
            prov = prov_el.attrib.get("Name", "") if prov_el is not None else ""
            eid = (eid_el.text or "").strip() if eid_el is not None else ""
            data_map = {
                d.attrib.get("Name", ""): (d.text or "").strip()
                for d in ev.findall("e:EventData/e:Data", ns)
            }
            if prov == "Microsoft-Windows-Power-Troubleshooter" and eid == "1":
                val = data_map.get("WakeSourceType", "")
                if val:
                    try:
                        pt_type = int(val)
                    except ValueError:
                        pass
            elif prov == "Microsoft-Windows-Kernel-Power" and eid == "566":
                val = data_map.get("Reason", "")
                if val:
                    try:
                        kp_reasons.append(int(val))
                    except ValueError:
                        pass

        classification = _classify_os_wake_events(pt_type, kp_reasons)
        return {
            "classification": classification,
            "pt_wake_source_type": pt_type,
            "kp566_reasons": kp_reasons,
        }


def _classify_os_wake_events(pt_wake_source_type: Optional[int], kp566_reasons: list[int] | tuple[int, ...]) -> str:
    """Classify Windows wake evidence conservatively; ambiguous cases remain 'unknown'."""
    reasons = set(kp566_reasons or ())
    if 32 in reasons or 5 in reasons:
        return "human_input"
    if pt_wake_source_type == 8:
        return "timer"
    if pt_wake_source_type == 0 and 1 in reasons:
        return "spurious_unknown"
    return "unknown"


class WakeMonitor:
    """Detect OS resume from sleep/hibernate via clock jump and WM_POWERBROADCAST."""

    def __init__(
        self,
        on_resume: Callable[[datetime], None],
        *,
        jump_threshold_seconds: float = 75.0,
        poll_interval_seconds: float = 5.0,
        enable_win32_window: bool = True,
    ):
        self._on_resume = on_resume
        self._jump_threshold = float(jump_threshold_seconds)
        self._poll_interval = float(poll_interval_seconds)
        self._enable_win32_window = enable_win32_window
        self._stop_event = threading.Event()
        self._clock_thread: Optional[threading.Thread] = None
        self._win_thread: Optional[threading.Thread] = None
        self._last_trigger_mono = 0.0
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._clock_thread is not None and self._clock_thread.is_alive():
            return
        self._stop_event.clear()
        self._clock_thread = threading.Thread(target=self._clock_watch_loop, name="PowerWakeClockMonitor", daemon=True)
        self._clock_thread.start()
        if self._enable_win32_window and sys.platform == "win32":
            self._win_thread = threading.Thread(target=self._win32_message_loop, name="PowerWakeWin32Monitor", daemon=True)
            self._win_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._clock_thread and self._clock_thread.is_alive():
            self._clock_thread.join(timeout=2.0)
        if self._win_thread and self._win_thread.is_alive():
            self._win_thread.join(timeout=2.0)

    def _emit_resume(self, source: str) -> None:
        now_mono = time.monotonic()
        with self._lock:
            if now_mono - self._last_trigger_mono < 10.0:
                return
            self._last_trigger_mono = now_mono
        logger.info("Power WakeMonitor detected resume via %s", source)
        try:
            self._on_resume(datetime.now().replace(microsecond=0))
        except Exception:
            logger.exception("Power WakeMonitor callback failed")

    def _clock_watch_loop(self) -> None:
        prev_wall = time.time()
        prev_mono = time.monotonic()
        while not self._stop_event.wait(self._poll_interval):
            cur_wall = time.time()
            cur_mono = time.monotonic()
            wall_delta = cur_wall - prev_wall
            mono_delta = cur_mono - prev_mono
            if (wall_delta - mono_delta) >= self._jump_threshold:
                self._emit_resume("wall_clock_jump")
            prev_wall = cur_wall
            prev_mono = cur_mono

    def _win32_message_loop(self) -> None:
        try:
            import ctypes.wintypes as wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            WM_POWERBROADCAST = 0x0218
            PBT_APMRESUMESUSPEND = 0x0007
            PBT_APMRESUMEAUTOMATIC = 0x0012
            HWND_MESSAGE = ctypes.c_void_p(-3)

            WNDPROC = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t,
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            def _wnd_proc(hwnd, msg, wparam, lparam):
                if msg == WM_POWERBROADCAST and wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
                    self._emit_resume("WM_POWERBROADCAST")
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            wnd_proc_ref = WNDPROC(_wnd_proc)
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"WindowsPowerMCPWake_{threading.get_ident()}"
            wc = WNDCLASSW()
            wc.lpfnWndProc = wnd_proc_ref
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            atom = user32.RegisterClassW(ctypes.byref(wc))
            if not atom:
                return
            hwnd = user32.CreateWindowExW(0, cls_name, "", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
            if not hwnd:
                return
            msg = wintypes.MSG()
            while not self._stop_event.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, 1):
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                self._stop_event.wait(0.5)
            user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(cls_name, hinst)
        except Exception:
            logger.debug("Win32 WakeMonitor message loop exited", exc_info=True)
