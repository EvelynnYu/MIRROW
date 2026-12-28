"""Low-frequency manual maintenance entrypoint for archive & cache compaction.

Default mode is ``--dry-run`` (strictly read-only). Pass ``--apply`` after a
normal backup to compact eligible Wander decisions, terminal cognition
receipts, and unreachable derived vectors in ``semantic_text_cache``.
Never mutates authoritative conversation messages, event boxes, diaries,
episode nodes, cognition books, or open loops.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    env_path = BACKEND_ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)


def _run_wander_compaction(*, dry_run: bool, keep_recent_days: int) -> dict[str, Any]:
    from wander_manager.runtime_compaction import compact_wander_decisions

    db_path = Path(
        os.environ.get("MIRROW_WANDER_DB", str(BACKEND_ROOT / "events" / "wander_runtime.db"))
    ).resolve()
    if not db_path.is_file():
        return {"skipped": True, "reason": "wander_db_missing", "db_path": str(db_path)}
    return compact_wander_decisions(db_path, keep_recent_days=keep_recent_days, dry_run=dry_run)


def _run_cognition_compaction(*, dry_run: bool) -> dict[str, Any]:
    from cognition import maintenance
    from cognition.receipt_compaction import compact_cognition_receipts

    root = maintenance.folder()
    if not root.is_dir():
        return {"skipped": True, "reason": "cognition_maintenance_missing", "maintenance_root": str(root)}
    return compact_cognition_receipts(root, dry_run=dry_run)


def _preview_semantic_prune(shadow: Any) -> dict[str, Any]:
    index = shadow.semantic_index
    reachable = shadow.collect_reachable_semantic_cache_texts()
    with index._lock:
        reachable_digests = {
            index._effective_text_digest(text)
            for text in reachable
            if text
        }
        before_count = int(
            index._connection.execute("SELECT COUNT(*) FROM semantic_text_cache").fetchone()[0]
        )
        doc_count = int(
            index._connection.execute("SELECT COUNT(*) FROM semantic_documents").fetchone()[0]
        )
        index._connection.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _reachable_semantic_digests "
            "(text_digest TEXT PRIMARY KEY)"
        )
        index._connection.execute("DELETE FROM _reachable_semantic_digests")
        if reachable_digests:
            index._connection.executemany(
                "INSERT OR IGNORE INTO _reachable_semantic_digests(text_digest) VALUES (?)",
                ((digest,) for digest in reachable_digests),
            )
        prune_count = int(
            index._connection.execute(
                "SELECT COUNT(*) FROM semantic_text_cache "
                "WHERE model_id != ? "
                "   OR text_digest IN (SELECT text_digest FROM semantic_documents) "
                "   OR text_digest NOT IN (SELECT text_digest FROM _reachable_semantic_digests)",
                (index.model_id,),
            ).fetchone()[0]
        )
        index._connection.execute("DELETE FROM _reachable_semantic_digests")
    return {
        "dry_run": True,
        "reachable_texts": len(reachable),
        "semantic_documents": doc_count,
        "before_count": before_count,
        "deleted_count": prune_count,
        "after_count": before_count - prune_count,
    }


def _run_semantic_prune(*, dry_run: bool) -> dict[str, Any]:
    from memory_v2.context_shadow import MemoryV2ContextShadow, _configured_paths
    from memory_v2.semantic_profile import discover_local_semantic_profile, open_local_semantic_index

    cfg = _configured_paths()
    memory_paths = (
        cfg.memory_paths
        if cfg is not None
        else (BACKEND_ROOT / "events" / "memory_v2_diagnostics.db",)
    )
    authority_path = (
        cfg.authority_path
        if cfg is not None
        else (BACKEND_ROOT / "events" / "event_chronicle.db")
    )
    lexical_cache = (
        cfg.lexical_cache_path
        if cfg is not None
        else (BACKEND_ROOT / ".tmp" / "memory_v2_context_shadow_fts.db")
    )
    if any(not p.is_file() for p in memory_paths) or not authority_path.is_file():
        return {"skipped": True, "reason": "memory_dbs_missing"}
    if dry_run and not lexical_cache.is_file():
        return {"skipped": True, "reason": "lexical_cache_missing_in_dry_run"}

    try:
        profile = discover_local_semantic_profile(BACKEND_ROOT, environ=os.environ)
    except FileNotFoundError:
        return {"skipped": True, "reason": "semantic_snapshot_missing"}
    if not profile.vector_cache_path.is_file():
        return {"skipped": True, "reason": "semantic_cache_missing", "cache_path": str(profile.vector_cache_path)}

    semantic_index = open_local_semantic_index(profile, allow_rebuild=not dry_run)
    shadow = MemoryV2ContextShadow(
        memory_paths,
        authority_path,
        lexical_cache,
        semantic_index=semantic_index,
        semantic_setup_status="configured",
        canonical_sessions_only=True,
    )
    try:
        if dry_run:
            result = _preview_semantic_prune(shadow)
            result["cache_path"] = str(profile.vector_cache_path)
            return result
        pruned = shadow.prune_semantic_text_cache(vacuum_incremental=True)
        return {
            "dry_run": False,
            "cache_path": str(profile.vector_cache_path),
            **pruned,
        }
    finally:
        shadow.close()


def run_maintenance(*, dry_run: bool = True, keep_recent_days: int = 7) -> dict[str, Any]:
    """Run all three consumer-safe compaction/prune routines."""
    _load_env()
    return {
        "dry_run": dry_run,
        "keep_recent_days": keep_recent_days,
        "wander": _run_wander_compaction(dry_run=dry_run, keep_recent_days=keep_recent_days),
        "cognition": _run_cognition_compaction(dry_run=dry_run),
        "semantic_cache": _run_semantic_prune(dry_run=dry_run),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manual MIRROW memory/receipt maintenance compaction.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview compaction counts without writes (default).")
    mode.add_argument("--apply", action="store_true", help="Apply in-place compaction and pruning.")
    parser.add_argument("--keep-recent-days", type=int, default=7, help="Keep recent Wander decision days uncompacted.")
    args = parser.parse_args(argv)
    dry_run = not args.apply
    report = run_maintenance(dry_run=dry_run, keep_recent_days=args.keep_recent_days)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
