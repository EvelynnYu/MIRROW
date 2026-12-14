"""MIRROW adapter layer over the standalone ``windows_power_mcp`` package."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

USER_NAME = os.getenv("MIRROW_USER_NAME", "人类伙伴").strip() or "人类伙伴"
AI_NAME = os.getenv("MIRROW_AI_NAME", "AI").strip() or "AI"

from .bridge import (
    get_power_manager,
    is_wander_power_option_available,
    power_opportunity_fact,
    start_power_manager,
    stop_power_manager,
)

__all__ = [
    "AI_NAME",
    "USER_NAME",
    "get_power_manager",
    "is_wander_power_option_available",
    "power_opportunity_fact",
    "start_power_manager",
    "stop_power_manager",
]
