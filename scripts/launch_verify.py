"""Port availability, live-PID liveness, and MIRROW HTTP identity checks for startup scripts."""
from __future__ import annotations

import argparse
import ctypes
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Callable


def is_pid_alive(pid: int) -> bool:
    """Return True only when PID exists and has not exited or become a zombie."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = getattr(ctypes, "windll", None)
        if kernel32 is None:
            return False
        k32 = kernel32.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)

    proc_stat = f"/proc/{pid}/stat"
    if os.path.isfile(proc_stat):
        try:
            stat_text = open(proc_stat, "r", encoding="utf-8", errors="ignore").read()
            rparen = stat_text.rfind(")")
            if rparen != -1:
                state_fields = stat_text[rparen + 2 :].split()
                if state_fields and state_fields[0] == "Z":
                    return False
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        return False


def find_occupied_ports(ports: list[int], host: str = "127.0.0.1") -> list[int]:
    """Return subset of TCP ports on host that are already accepting connections."""
    occupied: list[int] = []
    for port in ports:
        try:
            with socket.create_connection((host, int(port)), timeout=0.5):
                occupied.append(int(port))
        except OSError:
            continue
    return occupied


def verify_service_identity(kind: str, url: str) -> tuple[bool, str]:
    """Verify HTTP 200 AND confirm the response belongs to MIRROW, not an unrelated app."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=2.0) as resp:
            if resp.status != 200:
                return False, f"unexpected HTTP {resp.status}"
            body = resp.read(65536).decode("utf-8", errors="ignore")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)

    if kind == "backend":
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return False, "response on backend port is not MIRROW JSON"
        if not isinstance(payload, dict) or "needs_onboarding" not in payload or not isinstance(payload.get("modules"), list):
            return False, "HTTP 200 endpoint does not match MIRROW /api/setup/status schema"
        return True, "ok"

    if kind == "frontend":
        if "<title>MIRROW</title>" not in body or "/src/main.tsx" not in body:
            return False, "HTTP 200 page on frontend port is not MIRROW Vite frontend"
        return True, "ok"

    return False, f"unknown service kind: {kind}"


def wait_for_service(
    kind: str,
    pid: int,
    url: str,
    *,
    timeout: float = 35.0,
    interval: float = 0.5,
    pid_checker: Callable[[int], bool] = is_pid_alive,
    probe: Callable[[str, str], tuple[bool, str]] = verify_service_identity,
) -> tuple[bool, str]:
    """Wait until both the spawned PID remains alive and MIRROW identity responds HTTP 200."""
    deadline = time.monotonic() + max(0.5, float(timeout))
    last_reason = "no response yet"
    while time.monotonic() < deadline:
        if not pid_checker(pid):
            return False, f"MIRROW {kind} (PID {pid}) exited unexpectedly (port may be occupied or startup failed)."
        ok, reason = probe(kind, url)
        if ok:
            if not pid_checker(pid):
                return False, f"MIRROW {kind} (PID {pid}) exited while another service answered on {url}."
            return True, "ok"
        last_reason = reason
        time.sleep(interval)
    return False, f"Timed out waiting for MIRROW {kind} (PID {pid}) at {url}: {last_reason}"


def _terminate_proc(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def launch_windows(
    *,
    backend_dir: str,
    frontend_dir: str,
    venv_python: str,
    backend_url: str = "http://127.0.0.1:8005/api/setup/status",
    frontend_url: str = "http://127.0.0.1:5173",
) -> int:
    """Check ports, spawn Windows console processes, verify PID + identity, then open browser."""
    occupied = find_occupied_ports([8005, 5173])
    if occupied:
        ports_str = ", ".join(str(p) for p in occupied)
        print(f"[ERROR] Port(s) {ports_str} already in use on 127.0.0.1. Stop existing processes before launching MIRROW.", file=sys.stderr)
        return 1

    creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    npm_cmd = shutil.which("npm.cmd") or shutil.which("npm") or "npm.cmd"
    backend_proc: subprocess.Popen | None = None
    frontend_proc: subprocess.Popen | None = None
    try:
        backend_proc = subprocess.Popen([venv_python, "main.py"], cwd=backend_dir, creationflags=creation_flags)
        ok_be, msg_be = wait_for_service("backend", backend_proc.pid, backend_url, timeout=45.0)
        if not ok_be:
            print(f"[ERROR] {msg_be}", file=sys.stderr)
            _terminate_proc(backend_proc)
            return 1

        frontend_host = (os.environ.get("MIRROW_FRONTEND_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        frontend_proc = subprocess.Popen(
            [npm_cmd, "run", "dev", "--", "--host", frontend_host],
            cwd=frontend_dir,
            creationflags=creation_flags,
        )
        ok_fe, msg_fe = wait_for_service("frontend", frontend_proc.pid, frontend_url, timeout=30.0)
        if not ok_fe:
            print(f"[ERROR] {msg_fe}", file=sys.stderr)
            _terminate_proc(frontend_proc)
            _terminate_proc(backend_proc)
            return 1

        print(f"[OK] MIRROW verified running (backend PID {backend_proc.pid}, frontend PID {frontend_proc.pid}).")
        print(f"     Opening {frontend_url} ...")
        try:
            subprocess.Popen(["cmd", "/c", "start", "", frontend_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return 0
    except Exception as exc:
        print(f"[ERROR] Failed to launch MIRROW: {exc}", file=sys.stderr)
        _terminate_proc(frontend_proc)
        _terminate_proc(backend_proc)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify MIRROW launch ports, PIDs, and service identities.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ports = sub.add_parser("check-ports")
    p_ports.add_argument("--ports", nargs="+", type=int, default=[8005, 5173])

    p_wait = sub.add_parser("wait-service")
    p_wait.add_argument("--kind", choices=["backend", "frontend"], required=True)
    p_wait.add_argument("--pid", type=int, required=True)
    p_wait.add_argument("--url", required=True)
    p_wait.add_argument("--timeout", type=float, default=35.0)

    p_win = sub.add_parser("launch-windows")
    p_win.add_argument("--backend-dir", required=True)
    p_win.add_argument("--frontend-dir", required=True)
    p_win.add_argument("--venv-python", required=True)

    args = parser.parse_args(argv)
    if args.command == "check-ports":
        occupied = find_occupied_ports(args.ports)
        if occupied:
            print(
                f"[ERROR] Port(s) {', '.join(str(p) for p in occupied)} already in use on 127.0.0.1.",
                file=sys.stderr,
            )
            return 1
        return 0

    if args.command == "wait-service":
        ok, msg = wait_for_service(args.kind, args.pid, args.url, timeout=args.timeout)
        if not ok:
            print(f"[ERROR] {msg}", file=sys.stderr)
            return 2
        return 0

    if args.command == "launch-windows":
        return launch_windows(
            backend_dir=args.backend_dir,
            frontend_dir=args.frontend_dir,
            venv_python=args.venv_python,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
