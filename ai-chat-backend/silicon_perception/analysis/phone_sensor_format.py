"""手机姿态/运动/环境光传感器共享映射与格式化工具。

供 behavior_state、sentinel_summarizer 与 context_builder 共用，
保证新 6 档（含双光感/lux/遮挡）与旧版 APK 4 档输出口径一致且只陈述设备观测。
"""

from __future__ import annotations

import math
from typing import Any, Optional

POSTURE_CN = {
    "face_up": "平放朝上",
    "face_down": "扣放",
    "portrait": "竖屏",
    "portrait_upside_down": "倒竖屏",
    "landscape_left": "左横屏",
    "landscape_right": "右横屏",
    "landscape": "横屏",
    "tilted": "倾斜",
}

MOTION_CN = {
    "still": "静止",
    "slight": "轻微晃动",
    "moving": "移动中",
    "strong": "明显晃动",
}

LIGHT_CN = {
    "pitch_dark": "环境极暗",
    "dark": "环境昏暗",
    "dim": "室内偏暗",
    "indoor_soft": "室内灯光柔和",
    "indoor_bright": "室内明亮",
    "outdoor": "日光充足",
    "normal": "环境光线正常",
    "bright": "环境明亮",
}

DARK_LIGHT_LEVELS = frozenset({"pitch_dark", "dark", "dim"})


def format_lux(value: Any) -> Optional[str]:
    """将照度数值格式化为「约X lux」，无效或非正实数（含 bool）返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        lux = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lux) or lux < 0:
        return None
    if lux < 10:
        num = f"{lux:.1f}".rstrip("0").rstrip(".")
    else:
        num = str(int(round(lux)))
    return f"约{num} lux"


def format_light_observation(
    level: Optional[str],
    *,
    lux: Any = None,
    occluded: bool = False,
    source: Optional[str] = None,
    include_source: bool = False,
) -> str:
    """格式化手机环境光客观观测；未知档位返回空串。"""
    text = LIGHT_CN.get(str(level or ""))
    if not text:
        return ""
    details = []
    lux_text = format_lux(lux)
    if lux_text:
        details.append(lux_text)
    if include_source and source == "rear":
        details.append("后置光感")
    if occluded:
        details.append("传感器可能被遮挡")
    if details:
        return f"{text}（{'，'.join(details)}）"
    return text
