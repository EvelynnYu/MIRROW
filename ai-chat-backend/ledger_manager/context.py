"""Small read-only projection of outstanding ledger entries for chat context."""
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from .manager import DB_PATH


def build_ledger_context(db_path: Path | None = None, limit: int = 5, *, scope: str | None = None) -> str:
    if scope is None:
        if db_path is None:
            from context_builder.context_settings import get_chat_ledger_scope
            scope = get_chat_ledger_scope()
        else:
            scope = "all"
    if scope == "off":
        return ""
    path = Path(db_path) if db_path is not None else DB_PATH
    if not path.exists():
        return ""
    try:
        # Context construction never initializes/migrates the DB or touches rows.
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN")
            total = conn.execute("SELECT COUNT(*) FROM ledger_entries WHERE status='active'").fetchone()[0]
            capped = max(1, min(limit, 5))
            if scope == "recent_7d":
                cutoff = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
                recent_total = conn.execute(
                    "SELECT COUNT(*) FROM ledger_entries WHERE status='active' AND substr(created, 1, 10) >= ?",
                    (cutoff,),
                ).fetchone()[0]
                rows = conn.execute(
                    "SELECT id, content, debt_type, created, comment FROM ledger_entries "
                    "WHERE status='active' AND substr(created, 1, 10) >= ? "
                    "ORDER BY created DESC, id DESC LIMIT ?",
                    (cutoff, capped),
                ).fetchall()
            else:
                recent_total = total
                rows = conn.execute(
                    "SELECT id, content, debt_type, created, comment FROM ledger_entries "
                    "WHERE status='active' ORDER BY created DESC, id DESC LIMIT ?",
                    (capped,),
                ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return "## 未销账\n来源：记账本；当前读取失败，未销账状态未知。"
    if not total:
        return ""
    older_count = max(0, total - recent_total)
    if not rows:
        return f"## 未销账\n来源：记账本；近 7 天暂无新增未销，共有 {total} 笔更早未销账，可按需用记账工具查看。"
    from context_builder.provider_event_humanizer import format_local_clock

    _TYPE_LABELS = {
        "promise_broken": "违约",
        "hidden_truth": "隐瞒",
        "serious_flirt": "撩完就跑",
    }
    lines = ["## 未销账", f"来源：记账本；共{total}笔未销，以下为最近记录的{len(rows)}笔。其余条目与完整上下文保存在账本中。"]
    for row in rows:
        clock = format_local_clock(row['created'], seconds=False) or row['created']
        dtype = _TYPE_LABELS.get(str(row['debt_type'] or ''), str(row['debt_type'] or ''))
        lines.append(f"- [{row['id']}] {clock} [{dtype}] {row['content']}")
        if row['comment']:
            lines.append(f"  人类伙伴备注：{row['comment']}")
    if older_count > 0:
        lines.append(f"另有 {older_count} 笔 7 天前的未销账，可按需用记账工具查看。")
    return "\n".join(lines)
