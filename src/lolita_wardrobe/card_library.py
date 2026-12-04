"""Database transactions for portable clothing cards. Both MCP and HTTP use this module."""

import base64
from contextlib import closing, contextmanager
import json
import sqlite3
from uuid import uuid4

from .order_identity import photo_source, separate_purchase
from .group_order import ordered_members
from .card_format import DETAIL_FIELDS, FORMAT, check, details, identifier
from .wardrobe_db import (
    WardrobeDB,
    COLORS_10,
    implicit_group_id,
    now_iso,
    validate_item_data,
)

KINDS = {"set": "set_name", "series": "series_name"}


@contextmanager
def connection(path, write=False):
    with closing(sqlite3.connect(path, timeout=20)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db


def _ids(values):
    check(
        isinstance(values, list)
        and bool(values)
        and all(identifier(v) for v in values),
        "请选择至少一件有效的衣物",
    )
    check(len(values) == len(set(values)), "所选单品有重复")
    return values


def _select(db, ids, column="id"):
    # Parameter counts stay bounded even for a complete catalog.
    rows = {}
    for start in range(0, len(ids), 400):
        part = ids[start : start + 400]
        places = ",".join("?" for _ in part)
        for row in db.execute(
            f"SELECT * FROM items WHERE {column} IN ({places})", part
        ):
            key = row["id"] if column == "id" else (row["package_id"] or row["id"])
            rows[key] = dict(row)
    return rows


def _namespace(db):
    return db.execute(
        "SELECT value FROM schema_meta WHERE key='group_namespace'"
    ).fetchone()[0]


def _local_members(db, kind, name):
    return list(
        db.execute(
            f"SELECT id,coalesce(package_id,id) AS share_id,category FROM items WHERE {KINDS[kind]}=? ORDER BY created_at,rowid",
            (name,),
        )
    )


def _group(db, namespace, kind, name):
    meta = db.execute(
        "SELECT * FROM wardrobe_groups WHERE kind=? AND name=?", (kind, name)
    ).fetchone()
    if meta:
        return dict(meta)
    return {
        "id": implicit_group_id(namespace, kind, name),
        "kind": kind,
        "name": name,
        "image_path": None,
    }


def _mark_missing(db, gid, ids):
    db.executemany(
        "INSERT OR IGNORE INTO wardrobe_missing_members(group_id,item_share_id) VALUES(?,?)",
        [(gid, i) for i in ids],
    )


def export_package(path, photos, item_ids):
    ids = _ids(item_ids)
    images, items, groups = {}, [], {}

    def asset(public_path):
        if public_path not in images:
            data, _, mime = photos.read(public_path)
            images[public_path] = {
                "id": f"image{len(images) + 1}",
                "mime": mime,
                "base64": base64.b64encode(data).decode("ascii"),
            }
        return images[public_path]["id"]

    with connection(path) as db:
        selected = _select(db, ids)
        check(len(selected) == len(ids), "有衣物已删除，请刷新后重选")
        namespace = _namespace(db)
        for iid in ids:
            row = selected[iid]
            value = {k: row.get(k) for k in DETAIL_FIELDS if row.get(k) is not None}
            if "description" in value:
                value["description"] = separate_purchase(value["description"])[0]
            for key in ("style_tags", "pattern_colors", "motifs", "material_language"):
                if key in value:
                    try:
                        value[key] = json.loads(value[key])
                    except (TypeError, ValueError):
                        value.pop(key)
            for key in ("is_transparent_or_crop", "blouseless_ok", "covers_torso"):
                if key in value:
                    value[key] = bool(value[key])
            record = {
                "id": row["package_id"] or iid,
                "name": "" if row["name_from_set"] else row["name"] or "",
                "category": row["category"],
                "color": row["package_color"] or row["primary_color"] or "",
                "source": photo_source(row["package_source"]) or "",
                "note": row["package_note"] or "",
                "photo": asset(row["image_path"]),
                "group": None,
                "details": value,
            }
            affiliations = []
            for kind, field in KINDS.items():
                name = row.get(field)
                if not name:
                    continue
                key = (kind, name)
                if key not in groups:
                    group = _group(db, namespace, kind, name)
                    preferred = json.loads(group.get("member_order") or "[]")
                    members = [r["share_id"] for r in ordered_members(kind, _local_members(db, kind, name), preferred)]
                    missing = [
                        r[0]
                        for r in db.execute(
                            "SELECT item_share_id FROM wardrobe_missing_members WHERE group_id=? ORDER BY item_share_id",
                            (group["id"],),
                        )
                    ]
                    available = set(members + missing)
                    groups[key] = {
                        "id": group["id"],
                        "type": kind,
                        "name": name,
                        "cover": None,
                        "members": list(dict.fromkeys([i for i in preferred if i in available] + members + missing)),
                        **({"manual_order": True} if preferred else {}),
                    }
                affiliations.append(groups[key]["id"])
            if affiliations:
                record["group"] = affiliations[0]
                if len(affiliations) > 1:
                    record["also_in"] = affiliations[1:]
            items.append(record)
    return {
        "format": FORMAT,
        "version": 1,
        "items": items,
        "groups": list(groups.values()),
        "images": list(images.values()),
    }


def preview_package(path, doc):
    with connection(path) as db:
        present = _select(db, list(doc.items), "coalesce(package_id,id)")
    entries = []
    for i in doc.items.values():
        group = doc.groups.get(i["group"])
        entries.append(
            {
                "id": i["id"],
                "name": i["name"],
                "category": i["category"],
                "color": i["color"],
                "group_name": group["name"] if group else "",
                "existing": i["id"] in present,
            }
        )
    return {"version": 1, "items": entries, "groups": list(doc.groups.values())}


def _receive_group(db, namespace, g, stamp):
    kind, gid = g["type"], g["id"]
    previous = db.execute("SELECT * FROM wardrobe_groups WHERE id=?", (gid,)).fetchone()
    if previous:
        check(previous["kind"] == kind, "同一分组编号出现了不同类型")
        return previous["name"]
    base = g["name"].strip()
    name = base
    n = 1
    while True:
        meta = _group(db, namespace, kind, name)
        if meta["id"] == gid or not (
            _local_members(db, kind, name)
            or db.execute(
                "SELECT 1 FROM wardrobe_groups WHERE kind=? AND name=?", (kind, name)
            ).fetchone()
        ):
            break
        n += 1
        suffix = f"（{n}）"
        name = base[: 100 - len(suffix)] + suffix
    db.execute(
        "INSERT INTO wardrobe_groups(id,kind,name,member_order,updated_at) VALUES(?,?,?,?,?)",
        (gid, kind, name, json.dumps(g["members"]) if g.get("manual_order") is True and kind == "set" else None, stamp),
    )
    return name


def import_package(path, photos, doc, item_ids):
    ids = _ids(item_ids)
    check(all(i in doc.items for i in ids), "所选单品不在这份文件中")
    created = []
    with connection(path, write=True) as db:
        try:
            existing = _select(db, ids, "coalesce(package_id,id)")
            stamp = now_iso()
            namespace = _namespace(db)
            assets = {}

            def asset(id_):
                if id_ not in assets:
                    assets[id_] = photos.save(doc.media[id_], created)
                return assets[id_]

            groups = {}
            imported = []
            for external_id in ids:
                if external_id in existing:
                    continue
                i = doc.items[external_id]
                data = details(i)
                data.update(
                    category=i["category"],
                    name=i["name"] or None,
                    package_color=i["color"],
                    package_source=photo_source(i["source"]),
                    description=separate_purchase(data.get("description"))[0] or None,
                    package_note=i["note"],
                )
                if i["color"] in COLORS_10 and not data.get("primary_color"):
                    data["primary_color"] = i["color"]
                for gid in doc.memberships(i):
                    g = doc.groups[gid]
                    if gid not in groups:
                        groups[gid] = _receive_group(db, namespace, g, stamp)
                    data[KINDS[g["type"]]] = groups[gid]
                if not data["name"] and data.get("set_name"):
                    data.update(name=data["set_name"], name_from_set=True)
                errors = validate_item_data(data)
                check(not errors, "；".join(errors))
                local = uuid4().hex[:12]
                data.update(
                    image_path=asset(i["photo"]),
                    id=local,
                    package_id=external_id,
                    updated_at=stamp,
                    created_at=stamp,
                )
                columns = list(data)
                db.execute(
                    f"INSERT INTO items({','.join(columns)}) VALUES({','.join('?' for _ in columns)})",
                    [WardrobeDB._encode_field(k, data[k]) for k in columns],
                )
                imported.append(local)
            for gid, name in groups.items():
                g = doc.groups[gid]
                current = {r["share_id"] for r in _local_members(db, g["type"], name)}
                _mark_missing(db, gid, set(g["members"]) - current)
                db.executemany(
                    "DELETE FROM wardrobe_missing_members WHERE group_id=? AND item_share_id=?",
                    [(gid, id_) for id_ in current],
                )
            db.commit()
        except BaseException:
            # Keep the write lock through cleanup so a concurrent importer cannot reuse a rolled-back file.
            for file in created:
                file.unlink(missing_ok=True)
            raise
    return {"imported": imported, "skipped": [key for key in ids if key in existing]}


class GroupChanged(ValueError):
    pass


def remove_items(path, item_ids, group=None, missing_ok=False):
    ids = _ids(item_ids)
    with connection(path, write=True) as db:
        if group is not None:
            check(
                isinstance(group, dict)
                and group.get("kind") in ("set", "series")
                and isinstance(group.get("name"), str),
                "请选择有效分组",
            )
            actual = {r["id"] for r in _local_members(db, group["kind"], group["name"])}
            if actual != set(ids):
                raise GroupChanged("分组成员已变化，请刷新后再删除")
        selected = _select(db, ids)
        if not missing_ok and len(selected) != len(ids):
            raise GroupChanged("有衣物已删除，请刷新后重选")
        if not selected:
            return {"deleted": []}
        namespace = _namespace(db)
        affected = {}
        for row in selected.values():
            for kind, field in KINDS.items():
                if row[field]:
                    key = (kind, row[field])
                    affected.setdefault(key, []).append(row["package_id"] or row["id"])
        db.executemany("DELETE FROM items WHERE id=?", [(id_,) for id_ in selected])
        for (kind, name), removed in affected.items():
            g = _group(db, namespace, kind, name)
            if _local_members(db, kind, name):
                if not db.execute(
                    "SELECT 1 FROM wardrobe_groups WHERE id=?", (g["id"],)
                ).fetchone():
                    db.execute(
                        "INSERT INTO wardrobe_groups(id,kind,name,updated_at) VALUES(?,?,?,?)",
                        (g["id"], kind, name, now_iso()),
                    )
                _mark_missing(db, g["id"], removed)
            else:
                db.execute(
                    "DELETE FROM wardrobe_missing_members WHERE group_id=?", (g["id"],)
                )
                db.execute("DELETE FROM wardrobe_groups WHERE id=?", (g["id"],))
    return {"deleted": [i for i in ids if i in selected]}
