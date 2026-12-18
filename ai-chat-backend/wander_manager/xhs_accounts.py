"""Read-only account aliases for the dedicated XHS phone.

The bound publishing account belongs to AI.  The user's own account is a
separate public profile that AI may read; it is never a publishing target.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "events" / "xhs_browse_config.json"


def user_account_name() -> str:
    """Return the configured XHS display name for the user, or raise a fixed code."""
    if not CONFIG.exists():
        raise ValueError("user_account_not_configured")
    try:
        value = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("user_account_not_configured") from exc
    name = str((value or {}).get("user_account_name") or "").strip()
    if not name:
        raise ValueError("user_account_not_configured")
    return name


human_account_name = user_account_name
