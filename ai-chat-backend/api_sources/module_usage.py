"""Day-level model usage and paged provider attempts, grouped by the recorded node."""
from datetime import date, datetime, time, timedelta, timezone

from .audit import DB_PATH, _ro_db
from .catalog import AUDIT_NODE_LABELS, NODE_DETAILS, NODE_LABELS, RETIRED_WANDER_NODES

MODULES = ("main", "wander", "sentinel")
PAGE_SIZE = 20
BEIJING = timezone(timedelta(hours=8))


def module_for(node):
    if node == "chat_final_reply":
        return "main"
    if node in RETIRED_WANDER_NODES:
        return "wander"
    return NODE_DETAILS.get(node, (None,))[0]


def snapshot(day: date, module=None, before="", path=DB_PATH):
    start = datetime.combine(day, time.min, BEIJING)
    bounds = (start.isoformat(timespec="milliseconds"), (start + timedelta(days=1)).isoformat(timespec="milliseconds"))
    period = "started_at >= ? AND started_at < ?"
    cards = {key: dict(calls=0, input_reports=0, output_reports=0, input_tokens=None, output_tokens=None) for key in MODULES}
    nodes = []
    attempts = []
    with _ro_db(path) as db:
        if db is None:
            return {"date": day.isoformat(), "cards": cards, "attempts": [], "next_cursor": None}
        for row in db.execute(f"""SELECT node, COUNT(*) calls, COUNT(input_tokens) input_reports,
                COUNT(output_tokens) output_reports, SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens
                FROM attempts WHERE {period} GROUP BY node""", bounds):
            family = module_for(row["node"])
            if family not in cards:
                continue
            card = cards[family]
            if family == module:
                nodes.append(row["node"])
            for field in card:
                if row[field] is not None:
                    card[field] = (card[field] or 0) + row[field]
        if nodes:
            where = period + " AND node IN (" + ",".join("?" for _ in nodes) + ")"
            args = [*bounds, *nodes]
            if before:
                where += " AND (started_at,id) < (SELECT started_at,id FROM attempts WHERE id=?)"
                args.append(before)
            for row in db.execute(f"""SELECT id,node,station_name,model,started_at,status,ordinal,error_code,
                    input_tokens,output_tokens,cached_input_tokens,cache_write_input_tokens FROM attempts WHERE {where}
                    ORDER BY started_at DESC,id DESC LIMIT ?""", [*args, PAGE_SIZE + 1]):
                attempts.append({**dict(row), "node_label": NODE_LABELS.get(row["node"]) or
                                 AUDIT_NODE_LABELS.get(row["node"]) or ("主聊天回复" if row["node"] == "chat_final_reply" else row["node"])})
    return {"date": day.isoformat(), "cards": cards, "attempts": attempts[:PAGE_SIZE],
            "next_cursor": attempts[PAGE_SIZE - 1]["id"] if len(attempts) > PAGE_SIZE else None}
