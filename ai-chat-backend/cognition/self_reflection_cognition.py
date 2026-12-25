"""Bounded, reversible self_book organization for Wander self-reflection.

Reads remain strictly read-only. Every mutation enforces read-before-write
revisions, mutual exclusion with daily cognition runs, atomic backups or
consolidation transactions, and ledger entries compatible with existing restore
paths.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import frontmatter

from . import autonomous, books, consolidation, maintenance, topics
from .brief import invalidate as invalidate_brief, schedule_refresh as schedule_brief_refresh

logger = logging.getLogger(__name__)

MAX_OPS_PER_REFLECTION = 8
MAX_MERGE_SOURCES = 5
MAX_SPLIT_NEW_ENTRIES = 3
MAX_READ_ENTRIES_PER_ROUND = 6
MAX_LOOKUP_ROUNDS = 5
MAX_BOOKSHELF_QUERIES_PER_ROUND = 3
FULL_READ_CHAR_LIMIT = 12000
VALID_SELF_CATEGORIES = frozenset({
    "习惯",
    "倾向与偏好",
    "认知与价值观",
    "自我认知",
    "能力与边界",
    "兴趣",
})
_ALLOWED_OPS = frozenset({"revise", "merge", "split", "archive"})


def daily_cognition_busy() -> bool:
    """Return True when daily cognition maintenance is actively running."""
    return bool(maintenance._run_lock.locked() or autonomous._lock.locked())


def self_book_index() -> str:
    """Compact index of active self_book entries; no full prose or merged pages."""
    with books.LOCK:
        entries = sorted(books.catalog("self", include_merged=False), key=lambda item: item["name"])
    if not entries:
        return "暂无现行自我书条目。"
    lines = []
    for entry in entries:
        core_tag = "[核心]" if entry.get("core") else ""
        category = entry.get("category") or "未分类"
        updated = str(entry.get("updated_at") or "")[:10] or "未知"
        kws = ",".join(str(k).strip() for k in (entry.get("keywords") or [])[:5] if str(k).strip()) or "无"
        lines.append(
            f"· {core_tag}《{entry['name']}》[{category}] · {len(entry['body'])}字 · 更新:{updated} · 关键词:{kws}"
        )
    return "\n".join(lines)


def read_self_entries(names: list[str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Read up to MAX_READ_ENTRIES_PER_ROUND active self_book entries by name.

    Entries within FULL_READ_CHAR_LIMIT return full text and record their
    current file revision so subsequent edits pass read-before-write CAS.
    Oversized entries (e.g. >8000 chars) return a read-only preview without
    recording an editable revision.
    """
    unique_names: list[str] = []
    seen_cf: set[str] = set()
    for raw in names or []:
        text = str(raw or "").strip()
        if text and text.casefold() not in seen_cf:
            seen_cf.add(text.casefold())
            unique_names.append(text)
        if len(unique_names) >= MAX_READ_ENTRIES_PER_ROUND:
            break

    with books.LOCK:
        all_entries = books.catalog("self", include_merged=True)
    active_exact = {e["name"]: e for e in all_entries if e.get("state") != "merged"}
    active_cf = {e["name"].casefold(): e for e in all_entries if e.get("state") != "merged"}
    merged_cf = {e["name"].casefold(): e for e in all_entries if e.get("state") == "merged"}

    items: list[dict[str, Any]] = []
    read_revisions: dict[str, str] = {}
    for name in unique_names:
        entry = active_exact.get(name) or active_cf.get(name.casefold())
        if entry is None:
            if name.casefold() in merged_cf:
                items.append({"name": name, "found": False, "error": "该旧条目已归并，请查现行目录中的目标条目"})
            else:
                items.append({"name": name, "found": False, "error": "未找到该现行自我书条目"})
            continue

        body = entry["body"]
        char_count = len(body)
        if char_count <= FULL_READ_CHAR_LIMIT:
            truncated = False
            display_body = body
            read_revisions[entry["name"]] = entry["revision"]
        else:
            truncated = True
            display_body = (
                body[:8000]
                + f"\n...(条目共{char_count}字，已截取前8000字；超长条目保留给日结兴趣通道整理，本次只读不直接改写)"
            )
        items.append({
            "name": entry["name"],
            "found": True,
            "category": entry.get("category") or "",
            "keywords": list(entry.get("keywords") or []),
            "aliases": list(entry.get("aliases") or []),
            "updated_at": str(entry.get("updated_at") or ""),
            "char_count": char_count,
            "core": bool(entry.get("core")),
            "truncated": truncated,
            "body": display_body,
        })
    return items, read_revisions


def _clean_string_list(value: Any, *, limit: int, item_limit: int) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value[:limit]:
        text = str(item or "").strip()[:item_limit]
        if text and text not in result:
            result.append(text)
    return result


def normalize_self_book_actions(
    raw_actions: Any,
    read_revisions: dict[str, str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate self_book_actions against read-before-write revisions and limits."""
    if raw_actions is None:
        return [], []
    if not isinstance(raw_actions, list):
        return [], ["self_book_actions:not_list"]

    rev_by_cf = {str(k).casefold(): (str(k), str(v)) for k, v in (read_revisions or {}).items()}
    actions: list[dict[str, Any]] = []
    rejections: list[str] = []
    touched: set[str] = set()

    for index, raw_item in enumerate(raw_actions):
        if len(actions) >= MAX_OPS_PER_REFLECTION:
            rejections.append("self_book_actions:limit_exceeded")
            break
        if not isinstance(raw_item, dict):
            rejections.append(f"self_book_actions[{index}]:not_object")
            continue

        op = str(raw_item.get("action") or raw_item.get("op") or raw_item.get("type") or "").strip().lower()
        if op not in _ALLOWED_OPS:
            rejections.append(f"self_book_actions[{index}]:invalid_action")
            continue

        reason = str(raw_item.get("reason") or "").strip()[:400]
        if not reason:
            rejections.append(f"self_book_actions[{index}]:missing_reason")
            continue

        evidence_refs = _clean_string_list(raw_item.get("evidence_refs"), limit=8, item_limit=160)
        has_keywords = "keywords" in raw_item and isinstance(raw_item.get("keywords"), list)
        keywords = _clean_string_list(raw_item.get("keywords"), limit=10, item_limit=40) if has_keywords else None
        raw_cat = str(raw_item.get("category") or "").strip()
        category = raw_cat if raw_cat in VALID_SELF_CATEGORIES else ""

        if op in {"revise", "archive"}:
            target_input = str(raw_item.get("target") or raw_item.get("name") or "").strip()
            resolved = rev_by_cf.get(target_input.casefold())
            if resolved is None:
                rejections.append(f"self_book_actions[{index}]:entry_not_read_before_write")
                continue
            target_name, target_rev = resolved
            if target_name.casefold() in touched:
                rejections.append(f"self_book_actions[{index}]:duplicate_target")
                continue
            action: dict[str, Any] = {
                "action": op,
                "target": target_name,
                "expected_revision": target_rev,
                "reason": reason,
                **({"evidence_refs": evidence_refs} if evidence_refs else {}),
            }
            if op == "revise":
                body = books.strip_log(str(raw_item.get("body") or ""))[:14000].strip()
                if not body:
                    rejections.append(f"self_book_actions[{index}]:missing_body")
                    continue
                action["body"] = body
                new_title = str(raw_item.get("new_title") or "").strip()[:60]
                if new_title and new_title != target_name:
                    try:
                        books.validate_name(new_title)
                        if new_title.casefold() != target_name.casefold() and new_title.casefold() in touched:
                            rejections.append(f"self_book_actions[{index}]:duplicate_target")
                            continue
                        action["new_title"] = new_title
                    except books.BookError:
                        rejections.append(f"self_book_actions[{index}]:invalid_new_title")
                        continue
                if category:
                    action["category"] = category
                if keywords is not None:
                    action["keywords"] = keywords
            touched.add(target_name.casefold())
            if action.get("new_title"):
                touched.add(action["new_title"].casefold())
            actions.append(action)
            continue

        if op == "merge":
            target_input = str(raw_item.get("target") or raw_item.get("target_name") or "").strip()
            resolved_target = rev_by_cf.get(target_input.casefold())
            if resolved_target is None:
                rejections.append(f"self_book_actions[{index}]:entry_not_read_before_write")
                continue
            target_name, target_rev = resolved_target
            raw_sources = raw_item.get("sources")
            if isinstance(raw_sources, str):
                raw_sources = [raw_sources]
            if not isinstance(raw_sources, list) or not raw_sources:
                rejections.append(f"self_book_actions[{index}]:missing_sources")
                continue
            resolved_sources: list[str] = []
            source_revisions: dict[str, str] = {target_name: target_rev}
            missing_read = False
            for src in raw_sources:
                src_text = str(src or "").strip()
                res_src = rev_by_cf.get(src_text.casefold())
                if res_src is None:
                    missing_read = True
                    break
                src_name, src_rev = res_src
                if src_name.casefold() != target_name.casefold() and src_name not in resolved_sources:
                    resolved_sources.append(src_name)
                    source_revisions[src_name] = src_rev
            if missing_read:
                rejections.append(f"self_book_actions[{index}]:entry_not_read_before_write")
                continue
            if not resolved_sources or 1 + len(resolved_sources) > MAX_MERGE_SOURCES:
                rejections.append(f"self_book_actions[{index}]:invalid_merge_sources")
                continue
            all_names = [target_name, *resolved_sources]
            if any(name.casefold() in touched for name in all_names):
                rejections.append(f"self_book_actions[{index}]:duplicate_target")
                continue
            body = books.strip_log(str(raw_item.get("body") or ""))[:14000].strip()
            if not body:
                rejections.append(f"self_book_actions[{index}]:missing_body")
                continue
            action = {
                "action": "merge",
                "target": target_name,
                "sources": resolved_sources,
                "expected_source_revisions": source_revisions,
                "body": body,
                "reason": reason,
                **({"evidence_refs": evidence_refs} if evidence_refs else {}),
            }
            new_title = str(raw_item.get("new_title") or "").strip()[:60]
            if new_title and new_title != target_name:
                try:
                    books.validate_name(new_title)
                    if (
                        new_title.casefold() not in {n.casefold() for n in all_names}
                        and new_title.casefold() in touched
                    ):
                        rejections.append(f"self_book_actions[{index}]:duplicate_target")
                        continue
                    action["new_title"] = new_title
                except books.BookError:
                    rejections.append(f"self_book_actions[{index}]:invalid_new_title")
                    continue
            if category:
                action["category"] = category
            if keywords is not None:
                action["keywords"] = keywords
            for name in all_names:
                touched.add(name.casefold())
            if action.get("new_title"):
                touched.add(action["new_title"].casefold())
            actions.append(action)
            continue

        # op == "split"
        target_input = str(
            raw_item.get("target") or raw_item.get("source") or raw_item.get("name") or ""
        ).strip()
        resolved = rev_by_cf.get(target_input.casefold())
        if resolved is None:
            rejections.append(f"self_book_actions[{index}]:entry_not_read_before_write")
            continue
        target_name, target_rev = resolved
        if target_name.casefold() in touched:
            rejections.append(f"self_book_actions[{index}]:duplicate_target")
            continue
        body = books.strip_log(str(raw_item.get("body") or ""))[:14000].strip()
        if not body:
            rejections.append(f"self_book_actions[{index}]:missing_body")
            continue
        new_title = str(raw_item.get("new_title") or "").strip()[:60]
        effective_new_title = ""
        if new_title and new_title != target_name:
            try:
                books.validate_name(new_title)
            except books.BookError:
                rejections.append(f"self_book_actions[{index}]:invalid_new_title")
                continue
            if new_title.casefold() != target_name.casefold() and new_title.casefold() in touched:
                rejections.append(f"self_book_actions[{index}]:duplicate_target")
                continue
            effective_new_title = new_title

        raw_new_entries = raw_item.get("new_entries")
        if (
            not isinstance(raw_new_entries, list)
            or not raw_new_entries
            or len(raw_new_entries) > MAX_SPLIT_NEW_ENTRIES
        ):
            rejections.append(f"self_book_actions[{index}]:invalid_split_entries")
            continue

        split_titles_cf: set[str] = {target_name.casefold()}
        if effective_new_title:
            split_titles_cf.add(effective_new_title.casefold())
        normalized_new_entries: list[dict[str, Any]] = []
        split_error: str | None = None
        for entry_raw in raw_new_entries:
            if not isinstance(entry_raw, dict):
                split_error = f"self_book_actions[{index}]:invalid_split_entries"
                break
            split_title = str(entry_raw.get("title") or entry_raw.get("name") or "").strip()[:60]
            try:
                books.validate_name(split_title)
            except books.BookError:
                split_error = f"self_book_actions[{index}]:invalid_split_title"
                break
            split_cf = split_title.casefold()
            if split_cf in touched or split_cf in split_titles_cf:
                split_error = f"self_book_actions[{index}]:duplicate_split_title"
                break
            split_body = books.strip_log(str(entry_raw.get("body") or ""))[:14000].strip()
            if not split_body:
                split_error = f"self_book_actions[{index}]:missing_split_body"
                break
            split_cat_raw = str(entry_raw.get("category") or "").strip()
            split_cat = split_cat_raw if split_cat_raw in VALID_SELF_CATEGORIES else ""
            has_split_kws = "keywords" in entry_raw and isinstance(entry_raw.get("keywords"), list)
            split_kws = (
                _clean_string_list(entry_raw.get("keywords"), limit=10, item_limit=40)
                if has_split_kws
                else None
            )
            split_titles_cf.add(split_cf)
            normalized_new_entries.append({
                "title": split_title,
                "body": split_body,
                **({"category": split_cat} if split_cat else {}),
                **({"keywords": split_kws} if split_kws is not None else {}),
            })
        if split_error is not None:
            rejections.append(split_error)
            continue

        action = {
            "action": "split",
            "target": target_name,
            "expected_revision": target_rev,
            "body": body,
            "new_entries": normalized_new_entries,
            "reason": reason,
            **({"new_title": effective_new_title} if effective_new_title else {}),
            **({"category": category} if category else {}),
            **({"keywords": keywords} if keywords is not None else {}),
            **({"evidence_refs": evidence_refs} if evidence_refs else {}),
        }
        touched.update(split_titles_cf)
        actions.append(action)

    return actions, rejections


def _find_by_receipt(receipt: str) -> dict[str, Any] | None:
    if not receipt:
        return None
    for path in sorted(books.folder("self").rglob("*.md")):
        if not path.resolve().is_relative_to(books.folder("self").resolve()):
            continue
        try:
            post = frontmatter.load(path)
            if receipt in (post.get("cognition_receipts") or []):
                return books._read(path, "self")
        except Exception:
            continue
    return None


def _write_ledger_record(
    *,
    rid_seed: dict[str, Any],
    operation: str,
    name: str,
    before_body: str,
    after_body: str,
    reason: str,
    evidence_refs: list[str],
    extra: dict[str, Any] | None = None,
) -> str:
    rid = maintenance.digest(rid_seed)
    stamp = datetime.now().astimezone().isoformat()
    record = {
        "id": rid,
        "status": "applied",
        "created_at": stamp,
        "completed_at": stamp,
        "source_date": stamp[:10],
        "source_kind": "self_reflection",
        "automatic": True,
        "proposal": {
            "domain": "self",
            "name": name,
            "target_entry": name,
            "body": after_body,
            "evidence": evidence_refs,
        },
        "plan": {
            "domain": "self",
            "name": name,
            "operation": operation,
            "before": before_body,
            "after": after_body,
        },
        "review": {},
        "reason": f"AI 漫想自省{operation}：{reason}",
        **(extra or {}),
    }
    maintenance.write(record)
    return rid


def _commit_revise(
    idx: int,
    action: dict[str, Any],
    *,
    receipt: str,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    existing = _find_by_receipt(receipt)
    if existing is not None:
        return {
            "index": idx,
            "action": "revise",
            "target": existing["name"],
            "status": "applied",
            "revision": existing["revision"],
            "mutated": False,
        }

    target = action["target"]
    path = books.locate("self", target)
    current = books._read(path, "self")
    if current.get("state") == "merged":
        raise books.BookError("该旧页已归并，请修改其现行目标")
    if current["revision"] != action.get("expected_revision"):
        raise books.RevisionConflict("词条在查阅后发生变化，保留新版本未覆盖")

    save_data: dict[str, Any] = {
        "revision": current["revision"],
        "body": action["body"],
        "core": current["core"],
    }
    if action.get("new_title"):
        save_data["name"] = action["new_title"]
    if action.get("category"):
        save_data["category"] = action["category"]
    if "keywords" in action:
        save_data["keywords"] = action["keywords"]

    updated = books.save(
        "self",
        target,
        save_data,
        receipt=receipt,
        editor="AI 漫想自省修订",
        provenance=provenance,
        notify=False,
    )
    ledger_id = _write_ledger_record(
        rid_seed={"self_reflection": receipt, "op": "revise", "target": target},
        operation="revise",
        name=updated["name"],
        before_body=current["body"],
        after_body=updated["body"],
        reason=action["reason"],
        evidence_refs=action.get("evidence_refs") or [],
        extra={"result_revision": updated["revision"]},
    )
    return {
        "index": idx,
        "action": "revise",
        "target": target,
        "final_name": updated["name"],
        "status": "applied",
        "revision": updated["revision"],
        "ledger_id": ledger_id,
        "mutated": True,
    }


def _commit_split(
    idx: int,
    action: dict[str, Any],
    *,
    receipt: str,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    target = action["target"]
    existing = _find_by_receipt(receipt)
    child_receipts = [f"{receipt}:split:{j}" for j in range(len(action["new_entries"]))]
    if existing is not None:
        created_names: list[str] = []
        mutated = False
        for item, child_receipt in zip(action["new_entries"], child_receipts):
            child_existing = _find_by_receipt(child_receipt)
            if child_existing is not None:
                created_names.append(child_existing["name"])
                continue
            child_data: dict[str, Any] = {
                "revision": "new",
                "body": item["body"],
                "subject_id": "k",
                "knower_id": "k",
                "kind": "self_reflection",
                **({"category": item["category"]} if item.get("category") else {}),
                **({"keywords": item["keywords"]} if "keywords" in item else {}),
            }
            created = books.save(
                "self",
                item["title"],
                child_data,
                receipt=child_receipt,
                editor="AI 漫想自省拆分",
                provenance={
                    **provenance,
                    "split_from": target,
                    "split_from_entry_id": existing["entry_id"],
                },
                notify=False,
            )
            created_names.append(created["name"])
            mutated = True
        return {
            "index": idx,
            "action": "split",
            "target": target,
            "final_name": existing["name"],
            "created": created_names,
            "status": "applied",
            "revision": existing["revision"],
            "mutated": mutated,
        }

    path = books.locate("self", target)
    current = books._read(path, "self")
    if current.get("state") == "merged":
        raise books.BookError("该旧页已归并，请拆分其现行目标")
    if current["revision"] != action.get("expected_revision"):
        raise books.RevisionConflict("词条在查阅后发生变化，保留新版本未覆盖")

    existing_names = {e["name"].casefold() for e in books.catalog("self", include_merged=True)}
    new_title = action.get("new_title")
    if new_title and new_title.casefold() != target.casefold() and new_title.casefold() in existing_names:
        raise books.BookError(f"拆分后原条目新标题《{new_title}》已存在，未执行拆分")
    for item in action["new_entries"]:
        title = item["title"]
        if title.casefold() in existing_names:
            raise books.BookError(f"拆分目标词条《{title}》已存在，未执行拆分")
        try:
            books.locate("self", title)
        except books.BookError:
            pass
        else:
            raise books.BookError(f"拆分目标词条《{title}》已存在，未执行拆分")

    save_data: dict[str, Any] = {
        "revision": current["revision"],
        "body": action["body"],
        "core": current["core"],
    }
    if new_title:
        save_data["name"] = new_title
    if action.get("category"):
        save_data["category"] = action["category"]
    if "keywords" in action:
        save_data["keywords"] = action["keywords"]

    split_titles = [item["title"] for item in action["new_entries"]]
    updated = books.save(
        "self",
        target,
        save_data,
        receipt=receipt,
        editor="AI 漫想自省拆分",
        provenance={**provenance, "split_created": split_titles},
        notify=False,
    )

    created_entries: list[dict[str, Any]] = []
    for item, child_receipt in zip(action["new_entries"], child_receipts):
        child_data: dict[str, Any] = {
            "revision": "new",
            "body": item["body"],
            "subject_id": "k",
            "knower_id": "k",
            "kind": "self_reflection",
            **({"category": item["category"]} if item.get("category") else {}),
            **({"keywords": item["keywords"]} if "keywords" in item else {}),
        }
        created = books.save(
            "self",
            item["title"],
            child_data,
            receipt=child_receipt,
            editor="AI 漫想自省拆分",
            provenance={
                **provenance,
                "split_from": target,
                "split_from_entry_id": current["entry_id"],
            },
            notify=False,
        )
        created_entries.append(created)

    after_parts = [f"【{updated['name']}】\n{updated['body']}"]
    after_parts.extend(f"【{c['name']}】\n{c['body']}" for c in created_entries)
    created_names = [c["name"] for c in created_entries]
    ledger_id = _write_ledger_record(
        rid_seed={"self_reflection": receipt, "op": "split", "target": target},
        operation="split",
        name=updated["name"],
        before_body=current["body"],
        after_body="\n\n---\n\n".join(after_parts),
        reason=action["reason"],
        evidence_refs=action.get("evidence_refs") or [],
        extra={
            "result_revision": updated["revision"],
            "split_from": target,
            "split_created": created_names,
        },
    )
    return {
        "index": idx,
        "action": "split",
        "target": target,
        "final_name": updated["name"],
        "created": created_names,
        "status": "applied",
        "revision": updated["revision"],
        "ledger_id": ledger_id,
        "mutated": True,
    }


def _commit_merge(
    idx: int,
    action: dict[str, Any],
    *,
    receipt: str,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    target_name = action["target"]
    source_names = action["sources"]
    all_names = [target_name, *source_names]
    loaded: dict[str, dict[str, Any]] = {}
    expected = action.get("expected_source_revisions") or {}

    for name in all_names:
        entry = books._read(books.locate("self", name), "self")
        if entry.get("state") == "merged":
            raise books.BookError(f"词条《{name}》已归并，不能重复合并")
        if entry["revision"] != expected.get(name):
            raise books.RevisionConflict(f"词条《{name}》在查阅后发生变化，未执行合并")
        loaded[name] = entry

    target_entry = loaded[target_name]
    source_entries = [loaded[name] for name in all_names]
    carried = topics.carry_annotations(target_entry.get("topics", []), target_entry["body"], action["body"])
    normalized_topics = topics.normalize(carried, action["body"])

    if "keywords" in action:
        merged_keywords = action["keywords"]
    else:
        merged_keywords = list(dict.fromkeys(
            kw for entry in source_entries for kw in (entry.get("keywords") or []) if kw
        ))

    target_data: dict[str, Any] = {
        "keywords": merged_keywords,
        "core": any(bool(entry.get("core")) for entry in source_entries),
    }
    if action.get("new_title"):
        target_data["name"] = action["new_title"]
    if action.get("category"):
        target_data["category"] = action["category"]
    elif target_entry.get("category"):
        target_data["category"] = target_entry["category"]

    plan = {
        "target": {
            "domain": "self",
            "name": target_entry["name"],
            "entry_id": target_entry["entry_id"],
            "revision": target_entry["revision"],
        },
        "target_data": target_data,
        "sources": [
            {
                "domain": "self",
                "name": entry["name"],
                "entry_id": entry["entry_id"],
                "revision": entry["revision"],
            }
            for entry in source_entries
        ],
        "after": action["body"],
        "topics": normalized_topics,
        "editor": "AI 漫想自省合并",
        "source_date": provenance.get("source_date") or "",
        "evidence_ids": action.get("evidence_refs") or [],
    }
    report = consolidation.publish([plan], {0})
    final_name = action.get("new_title") or target_name
    ledger_id = _write_ledger_record(
        rid_seed={"self_reflection": receipt, "op": "merge", "consolidation_id": report["id"]},
        operation="merge",
        name=final_name,
        before_body="\n\n---\n\n".join(f"【{e['name']}】\n{e['body']}" for e in source_entries),
        after_body=action["body"],
        reason=action["reason"],
        evidence_refs=action.get("evidence_refs") or [],
        extra={"consolidation_id": report["id"], "merged_sources": all_names},
    )
    return {
        "index": idx,
        "action": "merge",
        "target": target_name,
        "final_name": final_name,
        "sources": source_names,
        "consolidation_id": report["id"],
        "ledger_id": ledger_id,
        "status": "applied",
        "mutated": True,
    }


def _commit_archive(
    idx: int,
    action: dict[str, Any],
    *,
    receipt: str,
) -> dict[str, Any]:
    target = action["target"]
    expected_rev = action.get("expected_revision") or ""
    rid = maintenance.digest({"manual": "delete", "domain": "self", "name": target, "data": {"revision": expected_rev, "name": target}})
    rec_path = maintenance.record_path(rid)
    backup = books.ROOT / "data" / "cognition_deleted" / (rid + ".md")
    if rec_path.exists():
        old_record = maintenance.get(rid)
        if old_record.get("status") == "applied":
            return {
                "index": idx,
                "action": "archive",
                "target": target,
                "delete_id": rid,
                "status": "applied",
                "mutated": False,
            }

    path = books.locate("self", target)
    raw = path.read_text(encoding="utf-8")
    entry = books._read(path, "self")
    if entry.get("state") == "merged":
        raise books.BookError("该旧页已归并，无需再次归档")
    if entry.get("core"):
        raise books.BookError("核心自我条目不通过自省归档，可改为修订")
    if not expected_rev or books.revision(raw) != expected_rev:
        raise books.RevisionConflict("词条在查阅后发生变化，未归档")

    stamp = datetime.now().astimezone().isoformat()
    books.atomic_text(backup, raw)
    if not backup.exists() or books.revision(backup.read_text(encoding="utf-8")) != expected_rev:
        raise books.BookError("归档备份未核验，未移除词条")

    record = {
        "id": rid,
        "status": "manual_applying",
        "created_at": stamp,
        "source_date": stamp[:10],
        "source_kind": "self_reflection",
        "manual_action": "delete",
        "automatic": True,
        "original_path": path.relative_to(books.folder("self")).as_posix(),
        "proposal": {
            "domain": "self",
            "name": target,
            "target_entry": target,
            "body": "",
            "evidence": action.get("evidence_refs") or [],
        },
        "plan": {
            "domain": "self",
            "name": target,
            "revision": expected_rev,
            "operation": "delete",
            "before": entry["body"],
            "after": "",
        },
        "review": {},
        "reason": f"AI 漫想自省归档：{action['reason']}",
        "receipt": receipt,
    }
    maintenance.write(record)
    if path.exists():
        if books.revision(path.read_text(encoding="utf-8")) != expected_rev:
            raise books.RevisionConflict("词条在归档提交前发生变化，未移除")
        path.unlink()
    record.update(status="applied", completed_at=datetime.now().astimezone().isoformat())
    maintenance.write(record)
    return {
        "index": idx,
        "action": "archive",
        "target": target,
        "delete_id": rid,
        "status": "applied",
        "mutated": True,
    }


def commit_self_book_actions(
    node_id: str,
    actions: list[dict[str, Any]],
    *,
    activity_id: str = "",
    run_id: str = "",
) -> dict[str, Any]:
    """Commit validated self_book actions under books.LOCK with rollback backups."""
    if not actions:
        return {"status": "no_op", "results": [], "mutated": False}
    if daily_cognition_busy():
        return {"status": "deferred_daily_running", "results": [], "mutated": False}

    results: list[dict[str, Any]] = []
    any_mutated = False
    source_date = datetime.now().astimezone().strftime("%Y-%m-%d")

    with books.LOCK:
        for idx, action in enumerate(actions[:MAX_OPS_PER_REFLECTION]):
            op = action.get("action")
            receipt = f"self_reflection:{node_id}:{idx}"
            provenance = {
                "source": "wander_self_reflection",
                "node_id": node_id,
                "activity_id": activity_id,
                "run_id": run_id,
                "source_date": source_date,
                "reason": action.get("reason") or "",
                **({"evidence_refs": action["evidence_refs"]} if action.get("evidence_refs") else {}),
            }
            try:
                if op == "revise":
                    res = _commit_revise(idx, action, receipt=receipt, provenance=provenance)
                elif op == "split":
                    res = _commit_split(idx, action, receipt=receipt, provenance=provenance)
                elif op == "merge":
                    res = _commit_merge(idx, action, receipt=receipt, provenance=provenance)
                elif op == "archive":
                    res = _commit_archive(idx, action, receipt=receipt)
                else:
                    res = {"index": idx, "action": op, "status": "rejected", "error": "无效操作", "mutated": False}
            except (books.BookError, OSError, ValueError) as exc:
                res = {
                    "index": idx,
                    "action": op,
                    "target": action.get("target") or "",
                    "status": "rejected",
                    "error": str(exc) or type(exc).__name__,
                    "mutated": False,
                }
            any_mutated = any_mutated or bool(res.get("mutated"))
            results.append(res)

        if any_mutated:
            books.reload_domain("self")
            invalidate_brief()
            schedule_brief_refresh()

    return {"status": "committed", "results": results, "mutated": any_mutated}


def format_commit_receipt(results: list[dict[str, Any]]) -> str:
    """Format a compact 1-line human-readable receipt for mutated self_book commits."""
    parts: list[str] = []
    for r in results or []:
        if not isinstance(r, dict) or r.get("status") != "applied" or not r.get("mutated"):
            continue
        op = str(r.get("action") or "").strip().lower()
        target = str(r.get("target") or "").strip()
        final_name = str(r.get("final_name") or target).strip()
        if op == "revise":
            if final_name and target and final_name != target:
                parts.append(f"修订《{target}》→《{final_name}》")
            elif target or final_name:
                parts.append(f"修订《{target or final_name}》")
        elif op == "merge":
            sources = [str(s).strip() for s in (r.get("sources") or []) if str(s).strip()]
            if sources and final_name:
                parts.append(f"合并《{'》《'.join(sources)}》→《{final_name}》")
        elif op == "split":
            created = [str(c).strip() for c in (r.get("created") or []) if str(c).strip()]
            if target and final_name and created:
                parts.append(f"拆分《{target}》→《{final_name}》+《{'》《'.join(created)}》")
        elif op == "archive" and target:
            parts.append(f"归档《{target}》")
    return "自我书整理：" + "；".join(parts) if parts else ""


def commit_node_self_book(store: Any, node_id: str) -> list[dict[str, Any]]:
    """Idempotently commit self_book_actions persisted on a self-reflection node."""
    from wander_manager.event_types import EventType
    from wander_manager.runtime_models import NodeState, WanderNode, now_iso

    node_data = store.get_node(node_id)
    if node_data is None:
        raise ValueError("node not found")
    activity = store.get_activity(node_data["activity_id"])
    if activity is None:
        raise ValueError("activity not found")
    if EventType(activity["activity_type"]) != EventType.SELF_REFLECTION:
        raise ValueError("node is not a self-reflection activity")
    if node_data.get("execution_status") != "succeeded":
        raise ValueError("self-reflection generation has not succeeded")

    payload = dict(node_data.get("source_payload") or {})
    if payload.get("self_book_commit_status") in {"committed", "no_op"}:
        return list(payload.get("self_book_commit_results") or [])

    actions = payload.get("self_book_actions") or []
    if not isinstance(actions, list):
        actions = []
    outcome = commit_self_book_actions(
        node_id,
        actions,
        activity_id=str(activity.get("activity_id") or ""),
        run_id=str(activity.get("run_id") or ""),
    )
    receipt_summary = format_commit_receipt(outcome["results"])
    payload["self_book_commit_status"] = outcome["status"]
    payload["self_book_commit_results"] = outcome["results"]
    payload["self_book_mutation"] = bool(outcome["mutated"])
    payload["self_book_commit_summary"] = receipt_summary
    if outcome["mutated"]:
        payload["self_book_committed_at"] = now_iso()

    node_data["state"] = NodeState(node_data["state"])
    node = WanderNode(**node_data)
    node.source_payload = payload
    if receipt_summary:
        node.source_summary = f"完成一次自省（{receipt_summary}）"
    node.side_effect_refs = {
        **node.side_effect_refs,
        "self_book_commit_status": outcome["status"],
        "self_book_mutation": bool(outcome["mutated"]),
    }
    store.save_node(node)
    return list(outcome["results"])
