"""Consumer-safe in-place compaction for cognition_maintenance receipts.

Preserves original IDs, file mtimes (``st_mtime_ns``), source coverage, habit
book progress, habit discovery baselines, pending queues, errors, and
completion receipts while stripping proven-redundant prompt/snapshot dumps from
completed runs.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "completed_with_rejections"})

RUNS_STRIP_KEYS: tuple[str, ...] = (
    "habit_scoped_cycle",
    "historical_observations",
    "habit_cycle_material",
    "snapshot",
    "habit_report_repair",
    "historical_suggestions_not_evidence",
)
RUNS_EXTRACTION_KEEP_KEYS: tuple[str, ...] = (
    "habit_mode",
    "habit_cycle_policy",
    "factual_source_contract",
    "factual_topic_contract",
    "_compacted",
)
SUBJECTIVE_STRIP_KEYS: tuple[str, ...] = (
    "extraction_material",
    "snapshot",
    "space",
    "findings",
    "contracts",
)


def atomic_write_preserving_mtime(path: Path, text: str, atime_ns: int, mtime_ns: int) -> None:
    """Atomically overwrite ``path`` while preserving its exact nanosecond timestamps."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".compact-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.utime(temp_name, ns=(atime_ns, mtime_ns))
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def collect_protected_feedback_run_ids(maintenance_root: Path) -> set[str]:
    """Protect any runs referenced by habit_reviews carrying revision_feedback."""
    protected: set[str] = set()
    reviews_dir = maintenance_root / "habit_reviews"
    if not reviews_dir.is_dir():
        return protected
    for path in reviews_dir.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("revision_feedback") and data.get("run_id"):
            protected.add(str(data["run_id"]))
    return protected


def _compact_world_or_self_run(
    data: dict[str, Any],
    *,
    file_stem: str,
    protected_run_ids: set[str],
) -> tuple[dict[str, Any] | None, str]:
    if data.get("status") not in TERMINAL_STATUSES:
        return None, "non_terminal"
    pending_habits = int((data.get("habit_review") or {}).get("pending") or 0)
    if pending_habits > 0:
        return None, "pending_habits"
    run_id = str(data.get("id") or file_stem)
    if run_id in protected_run_ids:
        return None, "protected_feedback"

    out = dict(data)
    changed = False

    em = out.get("extraction_material")
    if isinstance(em, dict):
        if any(k not in RUNS_EXTRACTION_KEEP_KEYS for k in em):
            kept = {k: em[k] for k in RUNS_EXTRACTION_KEEP_KEYS[:-1] if k in em}
            kept["_compacted"] = True
            out["extraction_material"] = kept
            changed = True

    for key in RUNS_STRIP_KEYS:
        if key in out:
            out.pop(key)
            changed = True

    if not changed:
        return None, "already_compact"

    out["_compacted_v1"] = True
    return out, "compacted"


def _compact_subjective_run(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if data.get("status") not in TERMINAL_STATUSES:
        return None, "non_terminal"
    out = dict(data)
    changed = False
    for key in SUBJECTIVE_STRIP_KEYS:
        if key in out:
            out.pop(key)
            changed = True
    if not changed:
        return None, "already_compact"
    out["_compacted_v1"] = True
    return out, "compacted"


def _compact_digestion_run(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if data.get("status") not in TERMINAL_STATUSES:
        return None, "non_terminal"
    if "material" not in data:
        return None, "already_compact"
    out = dict(data)
    material = out.pop("material")
    source_count = len(material.get("source_map", [])) if isinstance(material, dict) else 0
    message_count = len(material.get("messages", [])) if isinstance(material, dict) else 0
    out["material_summary"] = {
        "compacted": True,
        "source_count": source_count,
        "message_count": message_count,
    }
    out["_compacted_v1"] = True
    return out, "compacted"


def _compact_other_run(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    if data.get("status") not in TERMINAL_STATUSES:
        return None, "non_terminal"
    out = dict(data)
    changed = False
    analysis = out.get("analysis")
    if isinstance(analysis, dict) and "snapshot" in analysis:
        out["analysis"] = {k: v for k, v in analysis.items() if k != "snapshot"}
        changed = True
    discovery = out.get("habit_discovery")
    if isinstance(discovery, dict) and "observations" in discovery:
        out["habit_discovery"] = {k: v for k, v in discovery.items() if k != "observations"}
        changed = True
    if not changed:
        return None, "already_compact"
    out["_compacted_v1"] = True
    return out, "compacted"


def compact_receipt_payload(
    subdir: str,
    data: dict[str, Any],
    *,
    file_stem: str = "",
    protected_run_ids: set[str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Return a compacted payload or None if the receipt must stay untouched."""
    if not isinstance(data, dict):
        return None, "invalid_shape"
    if subdir == "runs":
        return _compact_world_or_self_run(
            data,
            file_stem=file_stem,
            protected_run_ids=protected_run_ids or set(),
        )
    if subdir == "subjective_runs":
        return _compact_subjective_run(data)
    if subdir == "digestion_runs":
        return _compact_digestion_run(data)
    if subdir == "other_runs":
        return _compact_other_run(data)
    raise ValueError(f"unsupported receipt directory: {subdir}")


def compact_cognition_receipts(
    maintenance_root: str | Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely compact completed receipt dumps in place while preserving timestamps."""
    root = Path(maintenance_root)
    if not root.is_dir():
        raise FileNotFoundError(f"cognition_maintenance dir not found: {root}")

    protected_run_ids = collect_protected_feedback_run_ids(root)
    by_dir: dict[str, dict[str, int]] = {}
    total_compacted = 0
    total_before_bytes = 0
    total_after_bytes = 0

    for subdir in ("runs", "subjective_runs", "digestion_runs", "other_runs"):
        folder = root / subdir
        stats: dict[str, int] = {
            "files": 0,
            "compacted": 0,
            "non_terminal": 0,
            "pending_habits": 0,
            "protected_feedback": 0,
            "already_compact": 0,
            "unreadable": 0,
            "before_bytes": 0,
            "after_bytes": 0,
        }
        if not folder.is_dir():
            by_dir[subdir] = stats
            continue

        for path in sorted(folder.glob("*.json")):
            st = path.stat()
            stats["files"] += 1
            stats["before_bytes"] += st.st_size
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stats["unreadable"] += 1
                stats["after_bytes"] += st.st_size
                continue

            compacted, reason = compact_receipt_payload(
                subdir,
                data,
                file_stem=path.stem,
                protected_run_ids=protected_run_ids,
            )
            if compacted is None:
                stats[reason] = stats.get(reason, 0) + 1
                stats["after_bytes"] += st.st_size
                continue

            encoded = json.dumps(compacted, ensure_ascii=False)
            new_size = len(encoded.encode("utf-8"))
            if not dry_run:
                atomic_write_preserving_mtime(path, encoded, st.st_atime_ns, st.st_mtime_ns)
                new_stat = path.stat()
                if new_stat.st_mtime_ns != st.st_mtime_ns:
                    os.utime(path, ns=(new_stat.st_atime_ns, st.st_mtime_ns))
                new_size = path.stat().st_size

            stats["compacted"] += 1
            stats["after_bytes"] += new_size
            total_compacted += 1

        total_before_bytes += stats["before_bytes"]
        total_after_bytes += stats["after_bytes"]
        by_dir[subdir] = stats

    return {
        "maintenance_root": str(root),
        "dry_run": bool(dry_run),
        "protected_feedback_run_ids": sorted(protected_run_ids),
        "compacted_files": total_compacted,
        "before_bytes": total_before_bytes,
        "after_bytes": total_after_bytes,
        "by_dir": by_dir,
    }


__all__ = [
    "RUNS_EXTRACTION_KEEP_KEYS",
    "RUNS_STRIP_KEYS",
    "SUBJECTIVE_STRIP_KEYS",
    "TERMINAL_STATUSES",
    "atomic_write_preserving_mtime",
    "collect_protected_feedback_run_ids",
    "compact_cognition_receipts",
    "compact_receipt_payload",
]
