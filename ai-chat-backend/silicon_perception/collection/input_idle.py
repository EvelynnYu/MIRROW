"""键鼠空闲数据源 — 以 Raw Input 区分本地物理与远程输入。

``GetLastInputInfo`` 没有输入来源信息，不能作为远程控制场景下的本地在场
证据。来源识别由 ``raw_input_origin`` 独立负责；本数据源只把已确认的本地
物理输入暴露为既有 ``input_idle_seconds``，并另行提供远程输入 idle。

Raw Input 尚未启动、没有收到过可分类事件或平台不可用时，idle 为 ``None``。
当 Windows UIPI 权限隔离或游戏反作弊（如 EAC）拦截后台 ``WM_INPUT`` 时，
借助只读的 ``GetLastInputInfo``、前台完整性探测与反作弊状态交叉识别受限
事实，清零陈旧的 ``input_idle_seconds`` 避免误报长时间空闲。
"""

import ctypes
import logging
import os
import sys
from ctypes import wintypes
from datetime import datetime
from typing import Callable, Optional, Tuple

from .base import DataSource, DataPoint
from .raw_input_origin import get_input_origin_tracker

logger = logging.getLogger(__name__)

_ERROR_ACCESS_DENIED = 5
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_INTEGRITY_LEVEL = 25
_SECURITY_MANDATORY_HIGH_RID = 0x3000
_SC_MANAGER_CONNECT = 0x0001
_SERVICE_QUERY_STATUS = 0x0004
_SERVICE_RUNNING = 0x00000004

_ANTICHEAT_SERVICES = (
    ("EasyAntiCheat_EOS", "EAC"),
    ("EasyAntiCheat", "EAC"),
    ("BEService", "BattlEye"),
    ("vgc", "Vanguard"),
    ("AntiCheatExpert Service", "ACE"),
    ("ACE-BASE", "ACE"),
)

_ANTICHEAT_PROCESSES = {
    "easyanticheat_eos.exe": "EAC",
    "easyanticheat.exe": "EAC",
    "start_protected_game.exe": "EAC",
    "beservice.exe": "BattlEye",
    "bedaisy.exe": "BattlEye",
    "vgc.exe": "Vanguard",
    "vgtray.exe": "Vanguard",
    "sguard64.exe": "ACE",
    "sguardsvc64.exe": "ACE",
}


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", _SID_AND_ATTRIBUTES)]


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


def _windows_available() -> bool:
    return sys.platform == "win32" and hasattr(ctypes, "WinDLL")


def _load_win32_apis():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    user32.GetLastInputInfo.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    kernel32.GetTickCount.argtypes = []
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

    advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    advapi32.OpenSCManagerW.restype = wintypes.HANDLE
    advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    advapi32.OpenServiceW.restype = wintypes.HANDLE
    advapi32.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
    advapi32.QueryServiceStatus.restype = wintypes.BOOL
    advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    advapi32.CloseServiceHandle.restype = wintypes.BOOL
    return user32, kernel32, advapi32


def get_system_input_idle_seconds() -> Optional[float]:
    """Read session-wide kernel input idle via ``GetLastInputInfo``.

    This value reflects any input in the Windows session (including remote HID
    and elevated/anti-cheat foregrounds) and does not identify device origin. It
    is used solely to detect Raw Input delivery blocks and guard pre-sleep
    safety, and must never be written into ``input_idle_seconds``.
    """

    if not _windows_available():
        return None
    try:
        user32, kernel32, _ = _load_win32_apis()
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        tick = int(kernel32.GetTickCount())
        delta_ms = (tick - int(lii.dwTime)) & 0xFFFFFFFF
        return max(0.0, delta_ms / 1000.0)
    except Exception:
        return None


def _get_process_integrity_rid(kernel32, advapi32, pid: int) -> Tuple[Optional[int], int]:
    hproc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not hproc:
        return None, ctypes.get_last_error()
    try:
        htok = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(hproc, _TOKEN_QUERY, ctypes.byref(htok)):
            return None, ctypes.get_last_error()
        try:
            buf_size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(
                htok, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(buf_size))
            if buf_size.value == 0:
                return None, ctypes.get_last_error()
            buf = ctypes.create_string_buffer(buf_size.value)
            ret = wintypes.DWORD(0)
            if not advapi32.GetTokenInformation(
                htok, _TOKEN_INTEGRITY_LEVEL, buf, buf_size, ctypes.byref(ret)):
                return None, ctypes.get_last_error()
            tml = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
            cnt_ptr = advapi32.GetSidSubAuthorityCount(tml.Label.Sid)
            if not cnt_ptr or cnt_ptr.contents.value == 0:
                return None, 0
            rid_ptr = advapi32.GetSidSubAuthority(tml.Label.Sid, cnt_ptr.contents.value - 1)
            if not rid_ptr:
                return None, 0
            return int(rid_ptr.contents.value), 0
        finally:
            kernel32.CloseHandle(htok)
    finally:
        kernel32.CloseHandle(hproc)


def is_foreground_process_elevated() -> bool:
    """Return True when the foreground window belongs to a higher-integrity process."""

    if not _windows_available():
        return False
    try:
        user32, kernel32, advapi32 = _load_win32_apis()
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False
        self_rid, _ = _get_process_integrity_rid(kernel32, advapi32, os.getpid())
        target_rid, err = _get_process_integrity_rid(kernel32, advapi32, pid.value)
        if target_rid is None:
            return err == _ERROR_ACCESS_DENIED
        if self_rid is None:
            return target_rid >= _SECURITY_MANDATORY_HIGH_RID
        return target_rid > self_rid
    except Exception:
        return False


def detect_running_anticheat() -> Optional[str]:
    """Detect active kernel/service anti-cheat when Raw Input delivery appears blocked."""

    if _windows_available():
        try:
            _, _, advapi32 = _load_win32_apis()
            scm = advapi32.OpenSCManagerW(None, None, _SC_MANAGER_CONNECT)
            if scm:
                try:
                    status = _SERVICE_STATUS()
                    for svc_name, label in _ANTICHEAT_SERVICES:
                        h_svc = advapi32.OpenServiceW(scm, svc_name, _SERVICE_QUERY_STATUS)
                        if not h_svc:
                            continue
                        try:
                            if advapi32.QueryServiceStatus(h_svc, ctypes.byref(status)):
                                if status.dwCurrentState == _SERVICE_RUNNING:
                                    return label
                        finally:
                            advapi32.CloseServiceHandle(h_svc)
                finally:
                    advapi32.CloseServiceHandle(scm)
        except Exception:
            pass

    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").strip().lower()
            if name in _ANTICHEAT_PROCESSES:
                return _ANTICHEAT_PROCESSES[name]
    except Exception:
        pass
    return None


def assess_input_origin_restriction(
    state,
    *,
    system_idle: Optional[float],
    foreground_elevated: bool = False,
    anticheat_detector: Optional[Callable[[], Optional[str]]] = None,
) -> Tuple[bool, Optional[str]]:
    """Determine whether Windows UIPI or game anti-cheat is blocking Raw Input."""

    if not (state and state.available) or system_idle is None:
        return False, None
    if getattr(state, "resume_suppressed", False):
        return False, None

    last_packet_age = getattr(state, "last_packet_age", None)
    listening_seconds = getattr(state, "listening_seconds", None)
    raw_gap = last_packet_age if last_packet_age is not None else listening_seconds

    discrepancy = raw_gap is not None and (raw_gap - system_idle) >= 15.0
    uipi_immediate = (
        bool(foreground_elevated)
        and system_idle < 120.0
        and (raw_gap is None or (raw_gap - system_idle) >= 2.0)
    )
    if not (discrepancy or uipi_immediate):
        return False, None

    anticheat = anticheat_detector() if callable(anticheat_detector) else None
    if anticheat and foreground_elevated:
        reason = f"{anticheat}反作弊及管理员权限隔离"
    elif anticheat:
        reason = f"{anticheat}反作弊限制"
    elif foreground_elevated:
        reason = "管理员权限隔离(UIPI)"
    else:
        reason = "前台权限隔离或反作弊限制"
    return True, reason


class InputIdleSource(DataSource):
    """键鼠空闲检测 — 本地物理输入和远程输入分开计时。"""

    name = "input_idle"

    def __init__(
        self,
        tracker=None,
        system_idle_reader: Optional[Callable[[], Optional[float]]] = None,
        foreground_elevated_probe: Optional[Callable[[], bool]] = None,
        anticheat_probe: Optional[Callable[[], Optional[str]]] = None,
    ):
        # tracker 与探测函数注入仅供聚焦测试/平台适配；生产默认使用进程级单例。
        self._tracker = tracker or get_input_origin_tracker()
        self._system_idle_reader = system_idle_reader or get_system_input_idle_seconds
        self._foreground_elevated_probe = foreground_elevated_probe or is_foreground_process_elevated
        self._anticheat_probe = anticheat_probe or detect_running_anticheat

    async def start(self):
        """启动 Raw Input 消息窗口；不等待第一笔输入。"""
        try:
            self._tracker.start()
        except Exception as exc:
            logger.warning("Raw Input 启动失败: %s", exc)

    async def stop(self):
        """释放 Raw Input 消息窗口。"""
        try:
            self._tracker.stop()
        except Exception:
            logger.debug("Raw Input 停止失败", exc_info=True)

    async def read(self) -> DataPoint:
        # read 也调用 start，兼容未经过 Sentinel.start() 的独立使用场景。
        try:
            self._tracker.start(wait_seconds=0.25)
        except Exception as exc:
            logger.debug("Raw Input 读取前启动失败: %s", exc)

        try:
            state = self._tracker.snapshot()
        except Exception as exc:
            logger.warning("Raw Input 状态读取失败: %s", exc)
            state = None

        try:
            system_idle = self._system_idle_reader()
        except Exception:
            system_idle = None

        try:
            fg_elevated = bool(self._foreground_elevated_probe())
        except Exception:
            fg_elevated = False

        blocked, block_reason = assess_input_origin_restriction(
            state,
            system_idle=system_idle,
            foreground_elevated=fg_elevated,
            anticheat_detector=self._anticheat_probe,
        )

        physical = None if blocked else (state.physical_input_idle if state else None)
        remote = None if blocked else (state.remote_input_idle if state else None)
        available = bool(state and state.available)
        data = {
            # 既有字段：只代表本地物理输入 idle；受限时置 None 避免误报长空闲。
            "input_idle_seconds": round(physical, 1) if physical is not None else None,
            "physical_input_idle": round(physical, 1) if physical is not None else None,
            "physical_input_idle_seconds": round(physical, 1) if physical is not None else None,
            "remote_input_idle": round(remote, 1) if remote is not None else None,
            "remote_input_idle_seconds": round(remote, 1) if remote is not None else None,
            "physical_available": available,
            "input_origin_available": available,
            "last_input_origin": state.last_origin.value if state and state.last_origin else None,
            "input_origin_blocked": blocked,
            "input_origin_block_reason": block_reason,
            "system_input_idle_seconds": round(system_idle, 1) if system_idle is not None else None,
        }
        return DataPoint(
            source=self.name,
            data=data,
            # 这是对来源状态的实时读取时间；具体事件时间在 tracker 内以
            # monotonic 记录，避免系统时钟回拨影响 idle。
            captured_at=datetime.now().isoformat(),
        )

    @staticmethod
    def _get_idle_seconds() -> Optional[float]:
        """兼容旧调用方的接口。

        旧的 ``GetLastInputInfo`` 结果无法区分 UU 虚拟 HID，不再作为本地
        键鼠活动返回。调用方如需当前本地 idle，应读取本数据源的快照字段。
        """
        return None

    @property
    def connection_state(self) -> str:
        """Raw Input 注册成功即表示来源通道可用。"""
        try:
            return "connected" if self._tracker.available else "failed"
        except Exception:
            return "failed"


__all__ = [
    "InputIdleSource",
    "assess_input_origin_restriction",
    "get_system_input_idle_seconds",
]
