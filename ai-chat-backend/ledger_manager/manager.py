"""
记账本 - 核心管理器
存储: events/ledger.db SQLite
"""
import json
import sqlite3, os, uuid, logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any

from .models import LedgerEntry, LedgerStats

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "events" / "ledger.db"

def _get_ledger_ctx_cap() -> int:
    """获取记账本上下文捕获字符帽，0=无限制"""
    try:
        from truncation_config import get_truncation_limit
        cap = get_truncation_limit("ledger_ctx_cap")
        return cap if cap > 0 else 10**9  # 0=无限制
    except Exception:
        return 3000


class LedgerManager:
    """记账本管理器（单例）"""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path is not None else DB_PATH
        self._conn: Optional[sqlite3.Connection] = None

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            os.makedirs(self.db_path.parent, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._init_table()
        return self._conn

    def _init_table(self):
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS ledger_entries (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                debt_type TEXT NOT NULL DEFAULT 'promise_broken',
                source_context TEXT DEFAULT '',
                wander_event_id TEXT,
                created TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            )
        """)
        # 新增 comment 列（兼容旧 DB）
        try:
            self._conn.execute(
                "ALTER TABLE ledger_entries ADD COLUMN comment TEXT DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass  # 列已存在
        # 新增 session_id 列（上下文恢复能力）
        try:
            self._conn.execute(
                "ALTER TABLE ledger_entries ADD COLUMN session_id TEXT DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass
        # 新增 last_active 列（衰减跟踪）
        try:
            self._conn.execute(
                "ALTER TABLE ledger_entries ADD COLUMN last_active TEXT DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass
        # 新增 settled_at 列（手动销账时间戳）
        try:
            self._conn.execute(
                "ALTER TABLE ledger_entries ADD COLUMN settled_at TEXT DEFAULT ''"
            )
        except sqlite3.OperationalError:
            pass
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(ledger_entries)")}
        if "settlement_note" not in columns:
            self._conn.execute("ALTER TABLE ledger_entries ADD COLUMN settlement_note TEXT DEFAULT ''")
        self._conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_status ON ledger_entries(status)
        """)
        self._conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_type ON ledger_entries(debt_type)
        """)
        self._conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_created ON ledger_entries(created)
        """)
        # 记忆上下文表
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS ledger_memory (
                id TEXT PRIMARY KEY,
                entry_id TEXT NOT NULL REFERENCES ledger_entries(id),
                session_id TEXT NOT NULL,
                messages_snapshot TEXT NOT NULL,
                created TEXT NOT NULL
            )
        """)
        self._conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_memory_entry ON ledger_memory(entry_id)
        """)
        self._conn.commit()

    def add(self, content: str, debt_type: str = "promise_broken",
            source_context: str = "", wander_event_id: str = None,
            session_id: str = "", before_context: list = None) -> LedgerEntry:
        """记一笔。可选存储对话上下文。返回创建的条目。"""
        conn = self._get_conn()
        entry_id = f"ledger_{uuid.uuid4().hex[:12]}"
        created = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        conn.execute(
            "INSERT INTO ledger_entries (id, content, debt_type, source_context, wander_event_id, created, status, session_id, last_active) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (entry_id, content, debt_type, source_context, wander_event_id, created, session_id or "", created)
        )
        # 存储对话上下文：session_id 有值但 before_context 为空时自动捕获
        if session_id:
            if before_context is None:
                before_context = self._capture_context(session_id)
                if before_context:
                    logger.info(f"Ledger 上下文自动捕获: session={session_id}, msgs={len(before_context)}")
            if before_context:
                self._store_memory_context(entry_id, session_id, before_context, created)
        conn.commit()
        return LedgerEntry(
            id=entry_id, content=content, debt_type=debt_type,
            source_context=source_context, wander_event_id=wander_event_id,
            created=created, status="active", session_id=session_id or "", last_active=created
        )

    def _store_memory_context(self, entry_id: str, session_id: str,
                              messages: list, created: str):
        """存储账目关联的对话上下文。"""
        # 字符帽截断
        truncated = []
        total_chars = 0
        for msg in reversed(messages):
            msg_chars = len(msg.get("content", ""))
            if total_chars + msg_chars > _get_ledger_ctx_cap() and truncated:
                break
            truncated.insert(0, msg)
            total_chars += msg_chars
        memory_id = f"lmem_{uuid.uuid4().hex[:12]}"
        self._conn.execute(
            "INSERT INTO ledger_memory (id, entry_id, session_id, messages_snapshot, created) "
            "VALUES (?, ?, ?, ?, ?)",
            (memory_id, entry_id, session_id, json.dumps(truncated, ensure_ascii=False), created)
        )

    def _capture_context(self, session_id: str, char_limit: int = None) -> list:
        """从对话日志捕获最近消息作为上下文。失败返回空列表。"""
        if char_limit is None:
            char_limit = _get_ledger_ctx_cap()
        try:
            from event_chronicle import get_global_chronicle
            chronicle = get_global_chronicle()
            messages = chronicle.get_messages_by_session_id(session_id, limit=100)
            if not messages:
                return []
            # 字符帽截断（取最近消息）
            truncated = []
            total_chars = 0
            for msg in reversed(messages):
                msg_chars = len(msg.get("content", ""))
                if total_chars + msg_chars > char_limit and truncated:
                    break
                truncated.insert(0, msg)
                total_chars += msg_chars
            return truncated
        except Exception:
            return []

    def get_entries_by_wander_id(self, wander_event_id: str) -> List[LedgerEntry]:
        """按 wander_event_id 查询已有条目（用于去重）。"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM ledger_entries WHERE wander_event_id=?",
            (wander_event_id,)
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def get_entry_with_context(self, entry_id: str) -> Optional[dict]:
        """只读展开未销、已销和旧历史；删除条目不可见。"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM ledger_entries WHERE id=? AND status IN ('active','settled','dormant','archived')",
            (entry_id,)
        ).fetchone()
        if not row:
            return None
        entry = self._row_to_entry(row)
        # 查询上下文
        mem_row = conn.execute(
            "SELECT messages_snapshot FROM ledger_memory WHERE entry_id=? ORDER BY created DESC LIMIT 1",
            (entry_id,)
        ).fetchone()
        context_msgs = []
        if mem_row:
            try:
                context_msgs = json.loads(mem_row["messages_snapshot"])
            except json.JSONDecodeError:
                pass
        # 缺失快照保持缺失；会话末尾不代表这笔账发生时的对话。
        return {
            "entry": entry,
            "context_messages": context_msgs,
        }

    def update_comment(self, entry_id: str, comment: str) -> bool:
        """更新用户备注。返回是否成功。"""
        conn = self._get_conn()
        comment = (comment or "")[:50]  # 截断到 50 字，防 None
        cur = conn.execute(
            "UPDATE ledger_entries SET comment=? WHERE id=? AND status='active'",
            (comment, entry_id)
        )
        conn.commit()
        return cur.rowcount > 0

    def _row_to_entry(self, row) -> LedgerEntry:
        """Row 对象转 LedgerEntry。"""
        return LedgerEntry(
            id=row["id"], content=row["content"], debt_type=row["debt_type"],
            source_context=row["source_context"] or "",
            wander_event_id=row["wander_event_id"],
            created=row["created"], status=row["status"],
            comment=row["comment"] if "comment" in row.keys() else "",
            session_id=row["session_id"] if "session_id" in row.keys() else "",
            last_active=row["last_active"] if "last_active" in row.keys() else "",
            settled_at=row["settled_at"] if "settled_at" in row.keys() else "",
            settlement_note=row["settlement_note"] or "",
        )

    def get_latest_entry(self) -> Optional[LedgerEntry]:
        """获取最近一条活跃条目。返回 None 表示账本为空。"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM ledger_entries WHERE status='active' ORDER BY created DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        return self._row_to_entry(row)

    def get_stats(self, debt_type: str) -> LedgerStats:
        """查询某类型的频次统计。"""
        conn = self._get_conn()
        now = datetime.now()
        seven_days_ago = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")

        # 7天内次数
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM ledger_entries WHERE debt_type=? AND created >= ? AND status='active'",
            (debt_type, seven_days_ago)
        ).fetchone()
        count_7d = row["cnt"]

        # 总次数
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM ledger_entries WHERE debt_type=? AND status='active'",
            (debt_type,)
        ).fetchone()
        count_total = row["cnt"]

        # 排名：按各类型总次数排序
        all_types = conn.execute(
            "SELECT debt_type, COUNT(*) as cnt FROM ledger_entries WHERE status='active' GROUP BY debt_type ORDER BY cnt DESC"
        ).fetchall()
        total_types = len(all_types)
        rank = next((i + 1 for i, r in enumerate(all_types) if r["debt_type"] == debt_type), total_types)

        # 最近5条
        recent = conn.execute(
            "SELECT content, created FROM ledger_entries WHERE debt_type=? AND status='active' ORDER BY created DESC LIMIT 5",
            (debt_type,)
        ).fetchall()
        recent_entries = [f"[{r['created'][:10]}] {r['content'][:60]}" for r in recent]

        return LedgerStats(
            debt_type=debt_type, count_7d=count_7d, count_total=count_total,
            rank=rank, total_types=total_types, recent_entries=recent_entries
        )

    @staticmethod
    def _entry_filter(debt_type=None, view="active", keyword=""):
        statuses = {
            "active": ("active",),
            "history": ("settled", "dormant", "archived"),
            "all": ("active", "settled", "dormant", "archived"),
        }
        if view not in statuses:
            raise ValueError("未知账本视图")
        values = list(statuses[view])
        clauses = ["status IN (" + ",".join("?" for _ in values) + ")"]
        if debt_type:
            clauses.append("debt_type=?")
            values.append(debt_type)
        if keyword:
            clauses.append("instr(content, ?) > 0")
            values.append(keyword)
        return " AND ".join(clauses), values

    def list_entries(self, debt_type: str = None, limit: int = 20, offset: int = 0,
                     view: str = "active", keyword: str = "") -> List[LedgerEntry]:
        """按视图查询；搜索先于分页，读账不改变状态。"""
        where, values = self._entry_filter(debt_type, view, keyword)
        rows = self._get_conn().execute(
            f"SELECT * FROM ledger_entries WHERE {where} ORDER BY created DESC, id DESC LIMIT ? OFFSET ?",
            (*values, max(1, min(limit, 100)), max(0, offset)),
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def count_entries(self, debt_type: str = None, view: str = "active", keyword: str = "") -> int:
        where, values = self._entry_filter(debt_type, view, keyword)
        row = self._get_conn().execute(
            f"SELECT COUNT(*) AS cnt FROM ledger_entries WHERE {where}", values,
        ).fetchone()
        return row["cnt"]

    def get_all_stats(self) -> Dict[str, Any]:
        """获取所有类型的统计概览。"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT debt_type, COUNT(*) as cnt FROM ledger_entries WHERE status='active' GROUP BY debt_type ORDER BY cnt DESC"
        ).fetchall()
        total = sum(r["cnt"] for r in rows)
        return {
            "total_entries": total,
            "type_breakdown": [{"debt_type": r["debt_type"], "count": r["cnt"]} for r in rows]
        }

    def get_distinct_types(self, view: str = "active") -> List[str]:
        """获取指定视图的全部类型，不受当前页影响。"""
        conn = self._get_conn()
        where, values = self._entry_filter(view=view)
        rows = conn.execute(
            f"SELECT DISTINCT debt_type FROM ledger_entries WHERE {where} ORDER BY debt_type", values,
        ).fetchall()
        return [r["debt_type"] for r in rows]

    def update(self, entry_id: str, content: str = None, debt_type: str = None) -> Optional[LedgerEntry]:
        """更新条目内容或类型。返回更新后的条目，不存在则返回 None。"""
        conn = self._get_conn()
        existing = conn.execute(
            "SELECT * FROM ledger_entries WHERE id=? AND status='active'", (entry_id,)
        ).fetchone()
        if not existing:
            return None
        new_content = content if content is not None else existing["content"]
        new_type = debt_type if debt_type is not None else existing["debt_type"]
        conn.execute(
            "UPDATE ledger_entries SET content=?, debt_type=? WHERE id=?",
            (new_content, new_type, entry_id)
        )
        conn.commit()
        return self._row_to_entry(conn.execute(
            "SELECT * FROM ledger_entries WHERE id=?", (entry_id,)
        ).fetchone())

    def delete(self, entry_id: str = "", content_keyword: str = "", delete_last: bool = False) -> tuple[bool, Optional[str]]:
        """独立软删除；保留原文与快照，读取永不复活。"""
        conn = self._get_conn()
        if not entry_id:
            if delete_last:
                entry = self.get_latest_entry()
            elif content_keyword:
                matches = self.list_entries(keyword=content_keyword, limit=2)
                if len(matches) != 1:
                    return False, None
                entry = matches[0]
            else:
                return False, None
            if not entry:
                return False, None
            entry_id = entry.id
        row = conn.execute(
            "SELECT content FROM ledger_entries WHERE id=? AND status IN ('active','settled','dormant','archived')",
            (entry_id,),
        ).fetchone()
        if not row:
            return False, None
        conn.execute("UPDATE ledger_entries SET status='deleted' WHERE id=?", (entry_id,))
        conn.commit()
        return True, row["content"]

    def settle(self, entry_id: str, settlement_note: str = "") -> bool:
        """明确销账；旧历史不猜改为已销，同一笔重复结算保留原收尾。"""
        conn = self._get_conn()
        note = (settlement_note or "").strip()
        if len(note) > 200:
            raise ValueError("销账备注最多200字")
        cur = conn.execute(
            "UPDATE ledger_entries SET status='settled', settled_at=?, settlement_note=? "
            "WHERE id=? AND status='active'",
            (datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), note, entry_id),
        )
        conn.commit()
        return cur.rowcount > 0


# 全局单例
_ledger_manager: Optional[LedgerManager] = None


def get_global_ledger_manager() -> LedgerManager:
    global _ledger_manager
    if _ledger_manager is None:
        _ledger_manager = LedgerManager()
    return _ledger_manager
